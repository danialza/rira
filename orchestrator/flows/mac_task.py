"""Do things on the user's OWN Mac with H Company's desktop agent (`h/holo-desktop`).

How it works: a normal H session is created for `h/holo-desktop`, whose environment is
`host=user_device`. The hai-agents SDK sees that and starts a local bridge inside this orchestrator
process (`hai-agents[desktop]`): the bridge takes screenshots of this Mac and performs the agent's
mouse/keyboard actions here, while H's Holo model decides what to do. The session has a normal
H replay link.

Safety:
- The agent must call RiRA's `confirm` tool (orange card, voice "yes") before anything irreversible.
- ⌘⇧. (or /stop) cancels the H session AND trips H's local kill switch (`holo local stop`).
- Plain Esc is NOT armed during Mac control: the agent itself presses Esc in apps, and a synthesized
  Esc would hit RiRA's global Esc shortcut and abort its own task. H's double-Esc kill switch still works
  if Input Monitoring is granted.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from orchestrator.config import load_settings
from orchestrator.hub import hub
from orchestrator.macos_context import get_active_browser_tab_sync, get_frontmost_app_sync
from orchestrator.prompts import MAC_TASK_SCHEMA, MAC_TASK_TEMPLATE

logger = logging.getLogger("rira.mac_task")


def _check_mac_permissions() -> str | None:
    """None when this process may drive the Mac; otherwise a short human explanation."""
    try:
        from hai_agents_local.desktop import ensure_macos_input_permissions
    except ImportError:
        return "the H desktop driver is not installed (pip install 'hai-agents[desktop]')"
    try:
        ensure_macos_input_permissions(prompt=False)
    except PermissionError as exc:
        text = str(exc)
        missing = text.split("Missing permissions: ", 1)[-1].split(". Grant", 1)[0]
        return f"macOS permission missing: {missing}"
    except Exception as exc:  # pyobjc not importable etc.
        return f"could not check macOS permissions ({type(exc).__name__})"
    return None


async def _say(text_en: str, text_fa: str, is_fa: bool) -> None:
    await hub.speak(text_fa if is_fa else text_en, lang="fa" if is_fa else "en", english_caption=text_en)


async def run_mac_task(*, raw_transcript: str, goal_english: str | None = None, language: str = "en") -> dict[str, Any]:
    cfg = load_settings()
    is_fa = language == "fa"
    goal = (goal_english or raw_transcript).strip()

    if cfg.mac_control == "off":
        await _say(
            "Mac control is switched off in RiRA's settings, so I won't touch your Mac.",
            "کنترل مک در تنظیمات ریرا خاموش است؛ به مک دست نمی‌زنم.",
            is_fa,
        )
        return {"status": "unavailable", "summary": "Mac control is off (Settings → Mac control)."}

    if not (cfg.hai_api_key and cfg.agent_runner in ("auto", "h")):
        await _say(
            "I can only drive your Mac through H's desktop agent, and that needs HAI_API_KEY with AGENT_RUNNER=auto.",
            "برای کار روی مک به کلید H نیاز دارم؛ الان فعال نیست.",
            is_fa,
        )
        return {"status": "unavailable", "reason": "H key / runner"}

    problem = await asyncio.to_thread(_check_mac_permissions)
    if problem:
        await hub.set_state("idle")
        await _say(
            f"I can't control this Mac yet: {problem}. Grant it in System Settings, Privacy and Security, "
            "to the app that runs RiRA, then restart RiRA.",
            "اجازه‌ی کنترل مک را ندارم. در تنظیمات مک، بخش Privacy & Security، دسترسی Accessibility و Screen Recording را بدهید.",
            is_fa,
        )
        return {"status": "needs_user", "reason": problem}

    # Live-view windows are always-on-top and NOT click-through: they would cover what the agent must click.
    await hub.send_session_view("close", None, "")
    await hub.set_state("desktop")

    front, tab = await asyncio.gather(
        asyncio.to_thread(get_frontmost_app_sync),
        asyncio.to_thread(get_active_browser_tab_sync, ""),
    )
    tab_desc = f"{tab.get('title')} — {tab.get('url')}" if tab.get("url") else "none"
    instructions = MAC_TASK_TEMPLATE.format(
        goal=goal,
        raw=raw_transcript,
        front_app=front.get("app_name") or "unknown",
        window_title=front.get("window_title") or "",
        browser_tab=tab_desc,
        response_lang="Persian (Farsi)" if is_fa else "English",
    )

    async def _confirm_cb(action_summary: str) -> bool:
        async def _prompt_ui(confirm_id: str, summary: str) -> None:
            await hub.set_state("confirm")
            q_en = f"On your Mac: {summary} — should I go ahead?"
            await hub.broadcast({"type": "confirm_request", "id": confirm_id, "text": q_en, "english": q_en})
            await _say(q_en, f"روی مک: {summary} — انجامش بدم؟", is_fa)

        approved = await hub.coordinator.ask_user_confirmation(action_summary, on_prompt=_prompt_ui, timeout_s=60.0)
        await hub.set_state("desktop")
        return approved

    async def _progress_cb(note: str) -> None:
        await hub.send_caption(note, note)

    await _say(
        "On it — I'm taking over your screen for this. Press Command Shift Period to stop me.",
        "باشه، الان کنترل صفحه‌ی مک رو می‌گیرم. برای توقف Command Shift نقطه رو بزن.",
        is_fa,
    )

    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url="",
        mode="visual",
        agent=cfg.h_agent_desktop,
        answer_format=MAC_TASK_SCHEMA,
        confirm_callback=_confirm_cb,
        progress_callback=_progress_cb,
        view_slot=None,
        view_title="RiRA — your Mac (H holo-desktop)",
        timeout_s=240,
    )
    ans = res.answer or {}
    status = str(ans.get("status") or res.status)
    summary = str(ans.get("summary") or "").strip()

    if status == "done":
        await hub.set_state("success")
        await hub.speak(summary or ("Done." if not is_fa else "انجام شد."), lang="fa" if is_fa else "en",
                        english_caption=summary or "Done.")
    elif status == "needs_user":
        await hub.set_state("idle")
        await _say(
            summary or "I stopped because this step needs you.",
            summary or "این مرحله را باید خودتان انجام دهید؛ متوقف شدم.",
            is_fa,
        )
    else:
        await hub.set_state("idle")
        detail = summary[:160]
        if "Permission" in detail or "Accessibility" in detail or "Screen Recording" in detail:
            msg_en = "macOS blocked me from controlling the screen. Grant Accessibility and Screen Recording to the app running RiRA, then restart it."
        elif "DesktopBusy" in detail:
            msg_en = "Another H desktop agent is already driving this Mac. Stop it first (holo local stop)."
        else:
            msg_en = f"Sorry, I couldn't finish that on your Mac. ({detail})"
        await _say(msg_en, "متأسفم، نتوانستم این کار را روی مک تمام کنم.", is_fa)

    return {
        "status": status,
        "summary": summary,
        "steps": ans.get("steps") or [],
        "session_id": res.session_id,
        "share_url": res.share_url,
    }
