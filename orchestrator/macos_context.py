"""Live macOS Desktop, Browser Tab, Screen Capture, and Git Workspace Context Inspector.

Enables Milo to operate on the user's REAL open apps, active Chrome/Brave/Safari URLs,
live screen contents, and real local Git repositories — not just the demo storefront.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.config import ROOT_DIR, load_settings

logger = logging.getLogger("milo.macos_context")

LIVE_SCREENSHOT_PATH = Path("/tmp/milo_live_screen.png")

SUPPORTED_CHROMIUM_BROWSERS = (
    "Google Chrome",
    "Brave Browser",
    "Arc",
    "Microsoft Edge",
)


def _run_osascript(script: str, timeout_s: float = 1.8) -> str:
    try:
        res = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception as exc:
        logger.debug("osascript call skipped/failed: %s", exc)
    return ""


def get_frontmost_app_sync() -> dict[str, str]:
    """Return {'app_name': ..., 'window_title': ...} for the user's active macOS app (ignoring Milo's Electron overlay)."""
    script = """
    tell application "System Events"
        set frontApp to first application process whose frontmost is true
        set appName to name of frontApp
        if appName is "Electron" then
            set otherApps to (every application process whose visible is true and name is not "Electron" and name is not "Finder")
            if (count of otherApps) > 0 then
                set frontApp to item 1 of otherApps
                set appName to name of frontApp
            end if
        end if
        set winTitle to ""
        try
            set winTitle to name of front window of frontApp
        end try
        return appName & "|||" & winTitle
    end tell
    """
    out = _run_osascript(script)
    if "|||" in out:
        app_name, win_title = out.split("|||", 1)
        return {"app_name": app_name.strip(), "window_title": win_title.strip()}
    return {"app_name": out.strip(), "window_title": ""}


def get_active_browser_tab_sync(preferred_app: str = "") -> dict[str, str | None]:
    """Read the active tab URL & title from Chrome, Brave, Arc, or Safari on macOS."""
    candidates: list[str] = []
    if preferred_app in SUPPORTED_CHROMIUM_BROWSERS or preferred_app == "Safari":
        candidates.append(preferred_app)
    for b in (*SUPPORTED_CHROMIUM_BROWSERS, "Safari"):
        if b not in candidates:
            candidates.append(b)

    for browser in candidates:
        # First check if the browser process is currently running so we NEVER launch closed browsers!
        running_check = _run_osascript(
            f'tell application "System Events" to (name of processes) contains "{browser}"',
            timeout_s=1.0,
        )
        if running_check.lower() != "true":
            continue

        if browser == "Safari":
            script = """
            tell application "Safari"
                if (count of windows) > 0 then
                    set tUrl to URL of current tab of front window
                    set tName to name of current tab of front window
                    return tUrl & "|||" & tName
                end if
            end tell
            """
        else:
            script = f"""
            tell application "{browser}"
                if (count of windows) > 0 then
                    set tUrl to URL of active tab of front window
                    set tName to title of active tab of front window
                    return tUrl & "|||" & tName
                end if
            end tell
            """
        out = _run_osascript(script)
        if "|||" in out:
            url, title = out.split("|||", 1)
            url = url.strip()
            if url.startswith(("http://", "https://")):
                return {
                    "browser": browser,
                    "url": url,
                    "title": title.strip(),
                }

    return {"browser": None, "url": None, "title": None}


def capture_macos_screen_sync(dest: Path = LIVE_SCREENSHOT_PATH, max_px: int = 1600) -> bytes | None:
    """Full-screen capture, downscaled to a ~200-400 KB JPEG.

    A raw Retina PNG is 5-10 MB; base64-uploading that to the vision LLM costs several seconds on
    stage Wi-Fi. `sips` (built into macOS) resizes + converts in ~0.2s. Falls back to the raw PNG.
    """
    try:
        r = subprocess.run(
            ["/usr/sbin/screencapture", "-x", str(dest)],
            capture_output=True,
            timeout=5.0,
        )
        if not (r.returncode == 0 and dest.exists() and dest.stat().st_size > 1024):
            return None
        small = dest.with_suffix(".small.jpg")
        try:
            r2 = subprocess.run(
                [
                    "/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "72",
                    "-Z", str(max_px), str(dest), "--out", str(small),
                ],
                capture_output=True,
                timeout=5.0,
            )
            if r2.returncode == 0 and small.exists() and small.stat().st_size > 1024:
                return small.read_bytes()
        except Exception as exc:
            logger.debug("sips downscale failed, sending raw PNG: %s", exc)
        return dest.read_bytes()
    except Exception as exc:
        logger.debug("screencapture failed: %s", exc)
    return None


def resolve_git_repo_sync(window_title: str = "", prefer_demo_on_incident: bool = False) -> Path:
    """Locate the developer's active Git repository from .env, IDE window title, or fallback."""
    cfg = load_settings()
    demo_repo = ROOT_DIR / "demo_company_repo"

    if prefer_demo_on_incident and demo_repo.exists():
        return demo_repo

    if cfg.workspace_repo_path:
        custom = Path(cfg.workspace_repo_path).expanduser()
        if (custom / ".git").exists():
            return custom

    # Parse VS Code / Cursor / Xcode window title (e.g. "app.py — my-project")
    if window_title:
        parts = [p.strip() for p in window_title.replace(" - ", " — ").split("—") if p.strip()]
        home = Path.home()
        search_roots = [ROOT_DIR.parent, home, home / "Projects", home / "Code", home / "Developer", home / "Desktop"]
        for segment in reversed(parts):
            for base in search_roots:
                try:
                    candidate = base / segment
                    if (candidate / ".git").exists():
                        return candidate
                except Exception:
                    continue

    if (ROOT_DIR / ".git").exists():
        return ROOT_DIR
    return demo_repo


def collect_git_telemetry_sync(repo_path: Path) -> dict[str, str]:
    if not repo_path.exists() or not (repo_path / ".git").exists():
        return {"repo_path": str(repo_path), "branch": "", "status": "", "recent_commits": ""}

    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }

    def _git(*args: str) -> str:
        try:
            r = subprocess.run(
                ["git", "-C", str(repo_path), *args],
                capture_output=True,
                text=True,
                env=env,
                timeout=4.0,
            )
            return r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            return ""

    return {
        "repo_path": str(repo_path),
        "repo_name": repo_path.name,
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "status": _git("status", "-sb"),
        "recent_commits": _git("log", "--oneline", "-5"),
    }


async def gather_live_mac_context(*, include_screenshot: bool = True, prefer_demo_repo: bool = False) -> dict[str, Any]:
    """Gather frontmost app, active browser tab URL, screenshot, and real Git state concurrently."""
    front_task = asyncio.to_thread(get_frontmost_app_sync)
    snap_task = (
        asyncio.to_thread(capture_macos_screen_sync)
        if include_screenshot
        else asyncio.sleep(0, result=None)
    )
    front_info, screenshot_png = await asyncio.gather(front_task, snap_task)

    browser_tab, repo_path = await asyncio.gather(
        asyncio.to_thread(get_active_browser_tab_sync, front_info.get("app_name", "")),
        asyncio.to_thread(
            resolve_git_repo_sync,
            front_info.get("window_title", ""),
            prefer_demo_repo,
        ),
    )
    git_info = await asyncio.to_thread(collect_git_telemetry_sync, repo_path)

    return {
        "frontmost_app": front_info.get("app_name", ""),
        "window_title": front_info.get("window_title", ""),
        "browser_tab": browser_tab,
        "git": git_info,
        "screenshot_png": screenshot_png,
    }
