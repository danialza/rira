"""General-purpose real-website execution flow (`universal_web_task`).

Allows Milo to work on ANY live website in the world (Wikipedia, GitHub, Hacker News, Gov.uk,
docs, e-commerce, or whatever URL is currently open in Chrome/Brave/Safari on the user's Mac),
in Persian or English, with live step updates, human-in-the-loop confirmation, Cognee memory,
and automatic bug/accessibility ticket creation if a site breaks!
"""

from __future__ import annotations

import asyncio
import re
import urllib.parse
from typing import Any

from orchestrator.adapters import incidents_adapter, llm_adapter, memory_adapter, tickets_adapter
from orchestrator.config import load_settings
from orchestrator.flows.on_incident import trigger_on_incident
from orchestrator.hub import hub
from orchestrator.macos_context import get_active_browser_tab_sync
from orchestrator.prompts import UNIVERSAL_WEB_TASK_SCHEMA, UNIVERSAL_WEB_TASK_TEMPLATE

KNOWN_SITES: dict[str, str] = {
    "wikipedia": "https://en.wikipedia.org",
    "ویکی‌پدیا": "https://fa.wikipedia.org",
    "ویکیپدیا": "https://fa.wikipedia.org",
    "hacker news": "https://news.ycombinator.com",
    "hackernews": "https://news.ycombinator.com",
    "هکر نیوز": "https://news.ycombinator.com",
    "github": "https://github.com",
    "گیت‌هاب": "https://github.com",
    "گیتهاب": "https://github.com",
    "gov.uk": "https://www.gov.uk",
    "دولت بریتانیا": "https://www.gov.uk",
    "bbc": "https://www.bbc.co.uk/news",
    "بی‌بی‌سی": "https://www.bbc.com/persian",
    "google": "https://www.google.com",
    "گوگل": "https://www.google.com",
    "python": "https://www.python.org",
    "arxiv": "https://arxiv.org",
    "stackoverflow": "https://stackoverflow.com",
    "npm": "https://www.npmjs.com",
    "pypi": "https://pypi.org",
}

_BACKGROUND_TASKS: set[asyncio.Task] = set()

CURRENT_TAB_HINTS = (
    "this page",
    "this site",
    "current tab",
    "open tab",
    "this form",
    "این سایت",
    "همین سایت",
    "این صفحه",
    "همین صفحه",
    "تب باز",
    "این فرم",
)


async def resolve_real_target_url(
    raw_text: str,
    routed_url: str | None,
    goal_english: str,
) -> tuple[str, str]:
    """Return (resolved_https_url, human_source_label)."""
    # 1) Explicit https:// or domain in raw text
    url_m = re.search(r"(https?://[^\s\"'<>]+)", raw_text)
    if url_m:
        u = url_m.group(1).rstrip(".,)")
        return u, urllib.parse.urlparse(u).netloc

    # 2) User explicitly refers to the currently open browser tab on macOS!
    lower_raw = raw_text.lower()
    if routed_url == "CURRENT_TAB" or any(h in lower_raw for h in CURRENT_TAB_HINTS):
        tab = await asyncio.to_thread(get_active_browser_tab_sync)
        if tab.get("url"):
            return str(tab["url"]), f"active {tab.get('browser')} tab ({tab.get('title') or tab['url']})"

    # 3) Router-provided canonical URL
    if routed_url and routed_url.startswith(("http://", "https://")):
        return routed_url, urllib.parse.urlparse(routed_url).netloc

    # 4) Known site keyword match (Persian or English)
    for key, site_url in KNOWN_SITES.items():
        if key in lower_raw or key in goal_english.lower():
            # Smart Wikipedia direct article search if topic included!
            if "wikipedia.org" in site_url:
                q_clean = re.sub(
                    r"\b(wikipedia|rira|milo|search|find|about|summary|summarize|on|in|the|for|me|please|go|to)\b"
                    r"|ویکی‌پدیا|ویکیپدیا|ریرا|ری‌را|میلو|برو|توی|سایت|درباره|بگو|خلاصه|[,،.!?؟]",
                    " ",
                    raw_text,
                    flags=re.IGNORECASE,
                )
                q_clean = " ".join(q_clean.split())
                if len(q_clean) > 2:
                    encoded = urllib.parse.quote(q_clean)
                    return f"{site_url}/w/index.php?search={encoded}", "Wikipedia"
            return site_url, urllib.parse.urlparse(site_url).netloc

    # 5) Domain-like token in text (e.g. "booking.com", "trainline.com", "hcompany.ai")
    dom_m = re.search(r"\b([a-z0-9-]+\.(?:com|org|io|ai|co\.uk|gov\.uk|net|dev|app)(?:/[^\s]*)?)\b", lower_raw)
    if dom_m:
        dom = dom_m.group(1)
        return f"https://{dom}", dom.split("/")[0]

    # 6) Default: live DuckDuckGo web search so Milo can answer or navigate to ANY topic on the internet!
    q = urllib.parse.quote(goal_english or raw_text)
    return f"https://html.duckduckgo.com/html/?q={q}", "Live Web Search"


async def _localize_spoken_response(summary_en: str, target_lang: str) -> str:
    if target_lang != "fa":
        return summary_en
    if any("\u0600" <= c <= "\u06ff" for c in summary_en):
        return summary_en
    translated = await llm_adapter.chat_json(
        "Translate the assistant's web result into natural, concise spoken Persian (Farsi) in 1-3 sentences. "
        'Return JSON: {"persian": "..."}',
        summary_en,
    )
    if translated and translated.get("persian"):
        return str(translated["persian"])
    return f"نتیجه بررسی وب: {summary_en}"


async def run_universal_web_task(
    *,
    raw_transcript: str,
    goal_english: str,
    language: str = "en",
    target_url: str | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    cfg = load_settings()
    await hub.set_state("working")

    resolved_url, source_label = await resolve_real_target_url(
        raw_transcript, target_url, goal_english
    )

    # Pull any relevant user memory from Cognee / SimpleMemory
    mem = await memory_adapter.search(goal_english or raw_transcript, timeout_s=4.0)
    mem_snippets = "; ".join((mem.get("results") or [])[:2])[:500]

    instructions = UNIVERSAL_WEB_TASK_TEMPLATE.format(
        start_url=resolved_url,
        goal=goal_english or raw_transcript,
        memory_context=mem_snippets or "None",
    )

    async def _confirm_cb(action_summary: str) -> bool:
        async def _prompt_ui(confirm_id: str, summary: str) -> None:
            await hub.set_state("confirm")
            if language == "fa":
                fa_text = await _localize_spoken_response(
                    f"Please confirm before I proceed: {summary}", "fa"
                )
            else:
                fa_text = summary
            await hub.broadcast(
                {
                    "type": "confirm_request",
                    "id": confirm_id,
                    "text": fa_text,
                    "english": summary,
                }
            )
            await hub.speak(fa_text, lang=language, english_caption=summary)

        approved = await hub.coordinator.ask_user_confirmation(
            action_summary,
            on_prompt=_prompt_ui,
            timeout_s=60.0,
        )
        if approved:
            await hub.set_state("working")
        return approved

    async def _progress_cb(step_note: str) -> None:
        await hub.send_caption(step_note, step_note)

    # Choose fast `text` mode when H API is active and task is purely read-only, or `visual` so live pane opens!
    exec_mode = "text" if (read_only and cfg.hai_api_key and cfg.live_view == "off") else "visual"

    session_task = asyncio.create_task(
        hub.run_session_with_limiter(
            instructions=instructions,
            start_url=resolved_url,
            mode=exec_mode,
            answer_format=UNIVERSAL_WEB_TASK_SCHEMA,
            confirm_callback=_confirm_cb,
            progress_callback=_progress_cb,
            view_slot="left",
            view_title=f"RiRA Live Web — {source_label[:36]}",
            timeout_s=180,
        )
    )
    hub.coordinator.track_task(session_task)

    if language == "fa":
        await hub.speak(
            f"دارم روی {source_label} بررسی و انجامش می‌دم.",
            lang="fa",
            english_caption=f"Working on {source_label} now...",
        )
    else:
        await hub.speak(
            f"Opening {source_label} now.",
            lang="en",
            english_caption=f"Opening {source_label} now.",
        )

    result = await session_task
    ans = result.answer or {}
    status = ans.get("status") or result.status
    summary_en = ans.get("summary") or "Completed web task."

    # Store episodic memory in the background: Cognee's cognify() takes 10-60s and must not delay the answer.
    if status != "error":
        mem_task = asyncio.create_task(
            memory_adapter.add_documents(
                [f"Web task on {resolved_url}: Goal='{goal_english}'. Result='{summary_en}'"],
                reset_first=False,
            )
        )
        _BACKGROUND_TASKS.add(mem_task)
        mem_task.add_done_callback(_BACKGROUND_TASKS.discard)

    if status == "error":
        await hub.set_state("idle")
        spoken = await _localize_spoken_response(
            f"Sorry, the browser session failed: {summary_en[:160]}", language
        )
        await hub.speak(spoken, lang=language, english_caption=summary_en)
        return {"status": "error", "url": resolved_url, "answer": ans}

    if status == "blocked_by_bug":
        bug = ans.get("bug") or {}
        a11y = bug.get("accessibility_issues") or ans.get("accessibility_issues") or []
        domain_tag = re.sub(r"[^a-z0-9-]+", "-", urllib.parse.urlparse(resolved_url).netloc.lower()).strip("-") or "web-bug"
        ticket = await tickets_adapter.create(
            order_id="WEB",
            customer_name="Live Mac User",
            tag=f"bug-{domain_tag}",
            title=f"Broken UI on {source_label}: {summary_en[:80]}",
            steps=ans.get("steps") or [f"Opened {resolved_url}"],
            accessibility_issues=a11y,
            share_url=result.share_url or result.view_url,
            screenshot=result.screenshot,
        )
        await hub.send_ticket(ticket)

        if int(ticket.get("recent_tag_count", 0)) >= cfg.incident_threshold:
            inc = await incidents_adapter.declare(
                title=f"SEV-2: Repeated UI failure on {source_label}",
                tag=f"bug-{domain_tag}",
                summary=summary_en,
                ticket_count=int(ticket["recent_tag_count"]),
                share_url=result.share_url,
                commit_hint=None,
            )
            await trigger_on_incident(inc, run_repro=False)

        spoken = await _localize_spoken_response(
            f"That control on {source_label} appears broken: {summary_en}. I filed ticket {ticket['id']} with diagnostics.",
            language,
        )
        await hub.speak(spoken, lang=language, english_caption=summary_en)
        return {"status": "blocked_by_bug", "url": result.view_url or resolved_url, "answer": ans, "ticket": ticket}

    if status == "needs_user":
        await hub.set_state("idle")
        spoken = await _localize_spoken_response(summary_en, language)
        await hub.speak(spoken, lang=language, english_caption=summary_en)
        return {"status": "needs_user", "url": result.view_url or resolved_url, "answer": ans}

    await hub.set_state("success")
    spoken = await _localize_spoken_response(summary_en, language)
    await hub.speak(spoken, lang=language, english_caption=summary_en)
    return {
        "status": "done",
        "url": result.view_url or resolved_url,
        "source": source_label,
        "answer": ans,
        "spoken": spoken,
    }
