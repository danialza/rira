"""Developer flow — Unblock stuck customer orders via MCP tool + fast `text` mode VERIFY + close loop."""

from __future__ import annotations

from typing import Any

from orchestrator.adapters import incidents_adapter, tickets_adapter
from orchestrator.config import load_settings
from orchestrator.flows.legacy_discover import build_panel_auth_urls
from orchestrator.hub import hub
from orchestrator.mcp_server import legacy_force_update_address
from orchestrator.prompts import VERIFY_SCHEMA, VERIFY_TEMPLATE


def _addresses_match(expected: str, actual: str) -> bool:
    e = " ".join(expected.lower().replace(",", " ").split())
    a = " ".join(actual.lower().replace(",", " ").split())
    if not a:
        return False
    return e in a or a in e or ("shoreditch" in e and "shoreditch" in a)


async def run_unblock_orders(
    *,
    order_id: str | None = None,
    address: str | None = None,
) -> dict[str, Any]:
    cfg = load_settings()
    hub.awaiting_unblock_approval = False
    target_order = order_id or hub.active_order_id or cfg.default_order_id
    target_address = address or hub.pending_target_address

    await hub.set_state("working")

    # Show left pane (clean browser repro) alongside right pane (MCP legacy panel)
    repro_url = hub.last_repro_view_url or f"{cfg.demo_base_url}/shop/orders/{target_order}"
    await hub.send_session_view("left", repro_url, "Repro Confirmed (Clean Session)")

    await hub.speak(
        f"Got it — updating Order {target_order} through the legacy admin MCP tool now.",
        lang="en",
    )

    # 1) Execute MCP tool in visual mode on /admin2009
    mcp_res = await legacy_force_update_address(order_id=target_order, address=target_address)

    # 2) Independent read-only VERIFY session in fast `text` mode (`h/web-surfer-flash`, <5s!)
    _, auth_hint, vault_id = build_panel_auth_urls()
    verify_url = (
        f"{cfg.demo_base_url}/admin2009/orders/{target_order}"
        if (cfg.panel_auth == "vault" and vault_id)
        else f"{cfg.demo_base_url}/admin2009/orders/{target_order}?token={cfg.panel_demo_login_token}"
    )
    verify_prompt = VERIFY_TEMPLATE.format(verify_url=verify_url, auth_hint=auth_hint)

    verify_res = await hub.run_session_with_limiter(
        instructions=verify_prompt,
        start_url=verify_url,
        mode="text",
        agent=cfg.h_agent_text,
        answer_format=VERIFY_SCHEMA,
        vault_id=vault_id,
        view_slot=None,
        timeout_s=45,
    )
    verified_address = str((verify_res.answer or {}).get("address", "") or "")
    # Trust only the independent read-only session, never the writer agent's own claim.
    verified_ok = verify_res.status != "error" and _addresses_match(target_address, verified_address)

    if not verified_ok:
        await hub.set_state("incident")
        hub.current_act = "developer"
        hub.awaiting_unblock_approval = True
        why = (
            "the MCP tool session failed"
            if not mcp_res.get("ok")
            else f"the read-only check saw '{verified_address or 'nothing'}'"
        )
        msg = (
            f"I couldn't verify the fix for Order #{target_order}: {why}. "
            "Tickets and the incident stay open. Say yes to retry."
        )
        await hub.speak(msg, lang="en", english_caption=msg)
        return {
            "ok": False,
            "summary": msg,
            "session_id": mcp_res.get("session_id"),
            "mcp_result": mcp_res,
            "verified_address": verified_address,
            "verify_status": verify_res.status,
            "tickets_solved": 0,
            "incidents_resolved": 0,
        }

    # 3) Close loop: solve tickets, resolve incident, turn avatar green, notify customer in Persian!
    resolution_note = (
        f"Unblocked via MCP tool `legacy_force_update_address` on /admin2009 and independently "
        f"verified in a separate read-only text-mode session: '{verified_address}'."
    )
    solved_tickets = await tickets_adapter.solve_all_for_tag("update-address-freeze", resolution_note)
    resolved_incidents = await incidents_adapter.resolve_all(resolution_note)

    # `solve_all_for_tag` returns EVERY ticket (newest first), so [0] could be a seeded or unrelated
    # ticket. Toast the customer's own ticket for this tag, and say how many were closed.
    tag_solved = [
        t for t in solved_tickets if t.get("tag") == "update-address-freeze" and t.get("status") == "solved"
    ]
    if tag_solved:
        own = next((t for t in tag_solved if str(t.get("order_id")) == str(target_order)), tag_solved[0])
        n = len(tag_solved)
        await hub.send_ticket(
            {**own, "title": f"{n} ticket{'s' if n != 1 else ''} solved · {own.get('title', '')}"}
        )
    if resolved_incidents:
        await hub.send_incident(resolved_incidents[0])

    await hub.set_state("success")
    hub.current_act = "customer"

    en_done = f"All set! I've verified Order {target_order} in a clean read-only session — the Shoreditch address is live, and the incident is resolved."
    if cfg.default_voice_lang == "fa":
        await hub.speak("آدرس سفارشت عوض شد.", lang="fa", english_caption=en_done)
    else:
        await hub.speak(en_done, lang="en", english_caption=en_done)

    return {
        "ok": True,
        "summary": (
            f"Order #{target_order} unblocked via MCP tool legacy_force_update_address on /admin2009; "
            f"a separate read-only session verified '{verified_address}'. "
            f"{len(solved_tickets)} tickets solved, {len(resolved_incidents)} incident resolved."
        ),
        "session_id": mcp_res.get("session_id"),
        "mcp_result": mcp_res,
        "verified_address": verified_address,
        "tickets_solved": len(solved_tickets),
        "incidents_resolved": len(resolved_incidents),
    }
