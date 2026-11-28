"""Proactive incident handler: turns Milo red and launches clean-browser bug reproduction immediately."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from orchestrator.config import load_settings
from orchestrator.hub import hub
from orchestrator.prompts import REPRO_SCHEMA, REPRO_TEMPLATE

logger = logging.getLogger("milo.on_incident")


async def _run_proactive_repro(order_id: str, test_address: str) -> dict[str, Any]:
    cfg = load_settings()
    start_url = f"{cfg.demo_base_url}/shop/orders/{order_id}"
    instructions = REPRO_TEMPLATE.format(
        demo_base_url=cfg.demo_base_url,
        order_id=order_id,
        test_address=test_address,
    )
    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url=start_url,
        mode="visual",
        agent=cfg.h_agent_visual,
        answer_format=REPRO_SCHEMA,
        view_slot="left",
        view_title="Clean Browser Repro (SEV-2)",
        timeout_s=90,
    )
    hub.last_repro_view_url = res.view_url or start_url
    ans = res.answer or {}
    if res.status == "error" or "reproducible" not in ans:
        # Never claim "already reproduced" when the repro session failed.
        payload = {
            "reproducible": False,
            "repro_failed": True,
            "steps": ans.get("steps") or [],
            "observed": ans.get("summary") or "Repro session did not return a result.",
        }
    else:
        payload = dict(ans)
    payload["share_url"] = res.share_url
    payload["view_url"] = hub.last_repro_view_url
    hub.cached_repro_result = payload
    logger.info("Proactive REPRO finished: reproducible=%s", payload.get("reproducible"))
    return payload


async def trigger_on_incident(
    incident: dict[str, Any],
    *,
    order_id: str = "1042",
    test_address: str = "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL",
    run_repro: bool = True,
) -> None:
    """Switch Milo to pulsing red developer incident state and kick off REPRO in background.

    `run_repro=False` for incidents on arbitrary real websites: the REPRO prompt targets the demo shop.
    """
    hub.current_act = "developer"
    await hub.set_state("incident")
    await hub.send_incident(incident)

    if run_repro and (hub.repro_task is None or hub.repro_task.done()):
        task = asyncio.create_task(_run_proactive_repro(order_id, test_address))
        hub.coordinator.track_task(task)
        hub.repro_task = task
