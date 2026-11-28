"""Developer & Desktop Screen Intelligence:
1. `run_where_are_we()`: Current incident + real macOS screen + Git commits + Cognee graph briefing.
2. `run_screen_assist(question, language)`: General-purpose live macOS screen, active app/tab, and real local Git repo assistant!
"""

from __future__ import annotations

import re
from typing import Any

from orchestrator.adapters import incidents_adapter, llm_adapter, memory_adapter
from orchestrator.hub import hub
from orchestrator.macos_context import gather_live_mac_context
from orchestrator.mock_desk.store import desk_store
import logging

from orchestrator.prompts import GENERAL_SCREEN_ASSIST_PROMPT

logger = logging.getLogger("rira.where_are_we")


async def run_where_are_we() -> dict[str, Any]:
    open_incidents = incidents_adapter.list_open()
    has_active_incident = len(open_incidents) > 0

    mac_ctx, mem = await _gather_ctx_and_memory(
        query="OrderSettings commit address freeze accessibility",
        prefer_demo_repo=has_active_incident,
    )

    git_log = mac_ctx["git"].get("recent_commits", "")
    recent_tickets = desk_store.list_tickets()[:3]
    top_commit_match = re.search(r"^([0-9a-f]{7,10})\b", git_log)
    commit_hash = top_commit_match.group(1) if top_commit_match else "0bab676"

    if not has_active_incident:
        # No incident open -> give a real developer workspace status from their actual Mac!
        return await run_screen_assist(
            question="Where are we right now? Summarize my active window, open repo/branch, recent git commits, and any open tickets.",
            language="en",
            preloaded_ctx=mac_ctx,
        )

    repro = hub.cached_repro_result or {}
    if repro.get("reproducible"):
        repro_state = "I've already reproduced it in a clean browser"
    elif repro.get("repro_failed"):
        repro_state = "my clean-browser repro didn't finish"
    else:
        repro_state = "I'm reproducing it right now in a clean cloud browser"
    backend_id = mem.get("backend")
    mem_label = (
        "Cognee Cloud"
        if backend_id == "cognee_cloud"
        else ("Cognee" if backend_id == "cognee" else "memory")
    )
    inc_label = open_incidents[0]["severity"]
    hit_count = open_incidents[0]["ticket_count"]

    context_block = (
        f"Frontmost macOS App: {mac_ctx['frontmost_app']} | Window Title: {mac_ctx['window_title']}\n"
        f"Active Browser Tab: {mac_ctx['browser_tab']}\n"
        f"Git Repo ({mac_ctx['git'].get('repo_name')} on {mac_ctx['git'].get('branch')}):\n{git_log}\n\n"
        f"Memory findings (backend={mem.get('backend')}; call it '{mem_label}' when speaking):\n"
        + "\n".join(mem.get("results", []))
        + f"\n\nOpen Incidents: {open_incidents}\n"
        f"Recent Tickets: {[t['title'] for t in recent_tickets]}\n"
        f"Clean Browser Repro status: {repro_state}. Details: {repro or 'pending'}\n"
        "Note: If screenshot lacks IDE text, mention `OrderSettings.tsx`."
    )

    # Only "where you are" comes from the screenshot (vision LLM, 1 short sentence). The incident facts,
    # commit, memory backend and repro status are stitched from data: in a real run the free-form answer
    # said "an incident just fired in Cognee Cloud" and dropped the repro status.
    screen_clause = await llm_adapter.vision_answer(
        SCREEN_CLAUSE_PROMPT,
        f"Frontmost app: {mac_ctx['frontmost_app']} | Window title: {mac_ctx['window_title']}\n"
        f"Active browser tab: {mac_ctx['browser_tab']}",
        mac_ctx["screenshot_png"],
        max_tokens=40,
    )
    screen_clause = _clean_clause(screen_clause) or (
        "You're in OrderSettings.tsx."
        if "OrderSettings" in (mac_ctx.get("window_title") or "")
        else f"You're in {mac_ctx['frontmost_app'] or 'your editor'}."
    )
    spoken_answer = (
        f"{screen_clause} A {inc_label} just fired: {hit_count} customers hit a frozen Update Address spinner. "
        f"{mem_label[:1].upper()}{mem_label[1:]} links it to commit {commit_hash} in OrderSettings.tsx — it awaits a promise that never "
        f"resolves — plus a div with no button role. {repro_state}. "
        "Want me to unblock their orders through the legacy admin panel?"
    )
    logger.debug("where-are-we context: %s", context_block)

    hub.awaiting_unblock_approval = True
    await hub.speak(spoken_answer, lang="en", english_caption=spoken_answer)

    return {
        "answer": spoken_answer,
        "commit_hash": commit_hash,
        "frontmost_app": mac_ctx["frontmost_app"],
        "window_title": mac_ctx["window_title"],
        "memory_backend": mem.get("backend"),
        "screenshot_captured": bool(mac_ctx["screenshot_png"]),
        "repro_cached": hub.cached_repro_result is not None,
    }


SCREEN_CLAUSE_PROMPT = (
    "You see a developer's Mac screenshot plus the frontmost app/window. Reply with ONE short spoken sentence "
    "(max 12 words) that starts with \"You're\" and says where they are right now: the app and, if visible, "
    "the file or page. No incident talk, no advice. Example: \"You're in VS Code, in OrderSettings.tsx.\""
)


def _clean_clause(text: str | None) -> str:
    if not text:
        return ""
    s = " ".join(str(text).split()).strip().strip('"').strip("'")
    s = re.split(r"(?<=[.!?])\s", s, maxsplit=1)[0]
    if not s.lower().startswith(("you're", "you are")) or len(s) > 140:
        return ""
    return s if s.endswith((".", "!", "?")) else s + "."


async def _gather_ctx_and_memory(query: str, prefer_demo_repo: bool = False):
    import asyncio

    return await asyncio.gather(
        gather_live_mac_context(include_screenshot=True, prefer_demo_repo=prefer_demo_repo),
        memory_adapter.search(query, timeout_s=8.0),
    )


async def run_screen_assist(
    *,
    question: str,
    language: str = "en",
    preloaded_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect the user's REAL live Mac screen, frontmost app, active Chrome/Safari tab, and Git repo."""
    await hub.set_state("working")
    mac_ctx = preloaded_ctx or await gather_live_mac_context(include_screenshot=True, prefer_demo_repo=False)
    mem = await memory_adapter.search(question, timeout_s=6.0)

    lang_label = "Persian (Farsi)" if language == "fa" else "English"
    sys_prompt = GENERAL_SCREEN_ASSIST_PROMPT.format(response_lang=lang_label)

    context_text = (
        f"User Question: {question}\n"
        f"Frontmost macOS App: {mac_ctx['frontmost_app'] or 'Unknown'}\n"
        f"Window Title: {mac_ctx['window_title'] or 'Unknown'}\n"
        f"Active Browser Tab: {mac_ctx['browser_tab']}\n"
        f"Local Git Repo ({mac_ctx['git'].get('repo_path')}):\n"
        f"  Branch: {mac_ctx['git'].get('branch')}\n"
        f"  Status:\n{mac_ctx['git'].get('status')}\n"
        f"  Recent Commits:\n{mac_ctx['git'].get('recent_commits')}\n"
        f"Memory Context:\n" + "\n".join((mem.get("results") or [])[:3])
    )

    answer = await llm_adapter.vision_answer(
        sys_prompt,
        context_text,
        mac_ctx["screenshot_png"],
        max_tokens=300,
    )

    if not answer:
        app_str = mac_ctx["frontmost_app"] or "macOS"
        win_str = f" ({mac_ctx['window_title']})" if mac_ctx["window_title"] else ""
        tab_url = mac_ctx["browser_tab"].get("url")
        repo_name = mac_ctx["git"].get("repo_name", "")
        branch = mac_ctx["git"].get("branch", "")
        if language == "fa":
            answer = (
                f"الان در برنامه {app_str}{win_str} هستید"
                + (f" و تب فعال مرورگر روی {tab_url} باز است." if tab_url else ".")
                + (f" ریپوی فعال گیت {repo_name} روی شاخه {branch} است." if repo_name else "")
            )
        else:
            answer = (
                f"You're currently in {app_str}{win_str}"
                + (f" with active browser tab {tab_url}." if tab_url else ".")
                + (f" Active Git repo is {repo_name} on branch {branch}." if repo_name else "")
            )

    await hub.set_state("idle")
    await hub.speak(answer, lang=language, english_caption=answer)
    return {
        "answer": answer,
        "frontmost_app": mac_ctx["frontmost_app"],
        "window_title": mac_ctx["window_title"],
        "browser_tab": mac_ctx["browser_tab"],
        "git": mac_ctx["git"],
        "screenshot_captured": bool(mac_ctx["screenshot_png"]),
    }
