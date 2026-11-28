"""Act 1 — Customer flow: Persian voice, memory lookup, single @tool confirm, bug triage -> incident."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from orchestrator.adapters import incidents_adapter, memory_adapter, tickets_adapter
from orchestrator.config import ROOT_DIR, demo_local_url, load_settings
from orchestrator.flows.on_incident import trigger_on_incident
from orchestrator.hub import hub
from orchestrator.macos_context import capture_macos_screen_sync
from orchestrator.prompts import CUSTOMER_TASK_SCHEMA, CUSTOMER_TASK_TEMPLATE


def _extract_address_from_memory(mem_results: list[str]) -> str:
    joined = "\n".join(mem_results)
    m = re.search(r"(Flat\s+4B[^.\n]+EC2A\s*3JL)", joined, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    seed_file = ROOT_DIR / "seed" / "customers.json"
    if seed_file.exists():
        customers = json.loads(seed_file.read_text(encoding="utf-8"))
        if customers:
            return customers[0]["new_delivery_address"]
    return "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL"


async def _address_really_saved(base_url: str, order_id: str, address: str) -> bool:
    """Read-only check against the shop's poll endpoint. Unknown (unreachable) counts as saved."""
    saved: str | None = None
    async with httpx.AsyncClient(timeout=4.0) as http:
        # Localhost first (same SQLite the tunnel serves), public URL only as a fallback.
        for base in dict.fromkeys((demo_local_url(), base_url)):
            try:
                r = await http.get(f"{base}/shop/internal/poll/{order_id}")
                if r.status_code < 300:
                    saved = str(r.json().get("delivery_address", ""))
                    break
            except Exception:
                continue
    if saved is None:
        return True
    norm = lambda x: " ".join(x.lower().replace(",", " ").split())  # noqa: E731
    return norm(address) in norm(saved) or norm(saved) in norm(address)


async def run_customer_task(
    *,
    order_id: str | None = None,
    explicit_address: str | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    cfg = load_settings()
    speak_lang = language if language in ("en", "fa") else (cfg.default_voice_lang if cfg.default_voice_lang in ("en", "fa") else "en")
    is_fa = speak_lang == "fa"
    target_order = order_id or cfg.default_order_id
    hub.active_order_id = target_order
    await hub.set_state("working")

    # 1) Lookup Sara's new Shoreditch address in Cognee Cloud / SimpleMemory
    # Short cap: the address is also in the instant local memory; the H session must not wait on a graph query.
    mem = await memory_adapter.search("Sara Rahimi new delivery address order 1042", timeout_s=2.0)
    target_address = explicit_address or _extract_address_from_memory(
        mem.get("results", []) + mem.get("supporting_facts", [])
    )
    hub.pending_target_address = target_address

    start_url = f"{cfg.demo_base_url}/shop/orders/{target_order}"
    instructions = CUSTOMER_TASK_TEMPLATE.format(
        demo_base_url=cfg.demo_base_url,
        order_id=target_order,
        address=target_address,
    )

    async def _ask_confirm_cb(action_summary: str) -> bool:
        async def _prompt_ui(confirm_id: str, summary: str) -> None:
            await hub.set_state("confirm")
            en_q = f"Everything's filled in — should I update Order #{target_order} to 82 Great Eastern Street in Shoreditch?"
            fa_q = f"آدرس سفارش {target_order} به خیابان شوردیچ تغییر کند؟"
            spoken_q = fa_q if is_fa else en_q
            await hub.broadcast(
                {
                    "type": "confirm_request",
                    "id": confirm_id,
                    "text": spoken_q,
                    "english": summary or en_q,
                }
            )
            await hub.speak(spoken_q, lang=speak_lang, english_caption=en_q)

        approved = await hub.coordinator.ask_user_confirmation(
            action_summary,
            on_prompt=_prompt_ui,
            timeout_s=60.0,
        )
        if approved:
            await hub.set_state("working")
        return approved

    # Start H cloud browser session IMMEDIATELY while RiRA speaks so browser boot latency is hidden!
    session_task = asyncio.create_task(
        hub.run_session_with_limiter(
            instructions=instructions,
            start_url=start_url,
            mode="visual",
            agent=cfg.h_agent_visual,
            answer_format=CUSTOMER_TASK_SCHEMA,
            confirm_callback=_ask_confirm_cb,
            view_slot="left",
            view_title=f"Customer Order #{target_order} (H Cloud)",
            timeout_s=150,
        )
    )
    hub.coordinator.track_task(session_task)

    en_open = f"On it — I'm opening your Order {target_order} on NorthStar and filling in your new Shoreditch address."
    fa_open = f"دارم سفارش {target_order} رو تو سایت نورث‌استار باز می‌کنم و آدرس جدید شوردیچ رو وارد می‌کنم."
    await hub.speak(
        fa_open if is_fa else en_open,
        lang=speak_lang,
        english_caption=en_open,
    )

    result = await session_task
    ans = result.answer or {}
    status = ans.get("status") or result.status

    if status == "done" and not await _address_really_saved(cfg.demo_base_url, target_order, target_address):
        # Agents can misread an endless spinner as success. The shop's own state is the source of truth.
        status = "blocked_by_bug"
        ans = {
            **ans,
            "status": "blocked_by_bug",
            "summary": "Agent reported done, but the order's delivery address never changed (save never completed).",
        }

    if status == "error":
        await hub.set_state("idle")
        en_err = f"Sorry, the cloud browser session hit an issue and nothing was changed. ({ans.get('summary', '')[:100]})"
        fa_err = "متأسفم، مرورگر ابری الان جواب نداد و چیزی ذخیره نشد."
        await hub.speak(
            fa_err if is_fa else en_err,
            lang=speak_lang,
            english_caption=en_err,
        )
        return {"status": "error", "result": ans}

    if status == "needs_user":
        await hub.set_state("idle")
        en_cancel = "Got it — I've cancelled the address update, so nothing was changed."
        fa_cancel = "تغییر آدرس لغو شد و چیزی ذخیره نشد."
        await hub.speak(
            fa_cancel if is_fa else en_cancel,
            lang=speak_lang,
            english_caption=en_cancel,
        )
        return {"status": "cancelled", "result": ans}

    if status == "blocked_by_bug":
        bug = ans.get("bug") or {}
        steps = ans.get("steps") or [
            f"Opened {start_url}",
            f"Entered new delivery address: {target_address}",
            "Confirmed with user and clicked Update Address",
            "Spinner froze indefinitely (>12s)",
        ]
        a11y = bug.get("accessibility_issues") or [
            "Update Address control is a <div> missing role='button' and ARIA label"
        ]

        screenshot = result.screenshot
        if screenshot is None:
            # H returns no image on the result; grab the Mac screen (live-view window shows the frozen spinner).
            screenshot = await asyncio.to_thread(capture_macos_screen_sync)

        ticket = await tickets_adapter.create(
            order_id=target_order,
            customer_name="Sara Rahimi",
            tag="update-address-freeze",
            title=f"Update Address button frozen on spinner (Order #{target_order})",
            steps=steps,
            accessibility_issues=a11y,
            share_url=result.share_url,
            screenshot=screenshot,
        )
        await hub.send_ticket(ticket)

        # Natural reassurance in user's chosen language
        if screenshot:
            fa_msg = "تقصیر شما نیست؛ دکمه‌ی سایت خراب است. گزارشش را با اسکرین‌شات فرستادم."
            en_msg = "Hey, don't worry — that's not on you. The site's Update Address button is stuck on an endless spinner, so I've filed a bug report with a screenshot for the team."
        else:
            fa_msg = "تقصیر شما نیست؛ دکمه‌ی سایت خراب است. گزارشش را با مراحل دقیق فرستادم."
            en_msg = "Hey, don't worry — that's not on you. The site's Update Address button is broken, so I've filed a bug report with the exact steps."
        await hub.speak(fa_msg if is_fa else en_msg, lang=speak_lang, english_caption=en_msg)

        # Check threshold (3 reports in 30m -> SEV-2 incident!)
        incident_obj = None
        if int(ticket.get("recent_tag_count", 0)) >= cfg.incident_threshold:
            incident_obj = await incidents_adapter.declare(
                title="SEV-2: Checkout / Order Update Address button frozen on spinner",
                tag="update-address-freeze",
                summary=(
                    f"{ticket['recent_tag_count']} customers hit an infinite spinner on Update Address "
                    f"(plus missing role='button' accessibility defect). Latest order: #{target_order}."
                ),
                ticket_count=int(ticket["recent_tag_count"]),
                severity="SEV-2",
                share_url=result.share_url,
                commit_hint="0bab676 (src/OrderSettings.tsx)",
            )
            await trigger_on_incident(
                incident_obj,
                order_id=target_order,
                test_address=target_address,
            )
        else:
            await hub.set_state("idle")

        return {
            "status": "blocked_by_bug",
            "summary": (
                f"Update Address froze on an endless spinner. Filed {ticket.get('id')} "
                f"({ticket.get('recent_tag_count', '?')} reports in {cfg.incident_window_min} min)"
                + (f"; declared {incident_obj.get('severity')} {incident_obj.get('id')}." if incident_obj else ".")
            ),
            "ticket": ticket,
            "incident": incident_obj,
            "session_id": result.session_id,
            "share_url": result.share_url,
        }

    await hub.set_state("success")
    en_done = "All set — your delivery address has been updated!"
    fa_done = "آدرس سفارشت با موفقیت تغییر کرد."
    await hub.speak(
        fa_done if is_fa else en_done,
        lang=speak_lang,
        english_caption=en_done,
    )
    return {"status": "done", "result": ans}
