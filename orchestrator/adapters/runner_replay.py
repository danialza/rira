"""Replay / Local stand-in runner for offline testing & stage emergency fallback.

Important:
- Exercises the EXACT same confirmation callback (`confirm_callback`), session_started events,
  and real HTTP interactions against `demo_app` (/shop + /admin2009) so the entire demo loop
  can be tested locally before `HAI_API_KEY` is added.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from typing import Any, Awaitable, Callable

import httpx

from orchestrator.adapters.base import RunResult
from orchestrator.config import load_settings


class ReplayAgentRunner:
    def __init__(self) -> None:
        self._cancelled: set[str] = set()
        self.step_delay: float = float(os.getenv("REPLAY_STEP_DELAY", "1.2"))

    async def run(
        self,
        *,
        instructions: str,
        start_url: str,
        mode: str = "visual",
        agent: str = "h/web-surfer-pro",
        answer_format: type | dict[str, Any] | None = None,
        tools: list[Callable[..., Any]] = (),
        confirm_callback: Callable[[str], Awaitable[bool]] | None = None,
        progress_callback: Callable[[str], Awaitable[None]] | None = None,
        vault_id: str | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        timeout_s: int = 180,
    ) -> RunResult:
        cfg = load_settings()
        sid = f"replay-{uuid.uuid4().hex[:8]}"
        view_url = start_url or cfg.demo_base_url
        share_url = f"{cfg.demo_base_url}/shop/orders/{cfg.default_order_id}#replay-{sid}"

        if on_event is not None:
            await on_event(
                {
                    "type": "session_started",
                    "session_id": sid,
                    "view_url": view_url,
                    "mode": mode,
                }
            )

        def _check_cancelled() -> None:
            if sid in self._cancelled:
                raise asyncio.CancelledError(f"Replay session {sid} cancelled")

        lower_inst = instructions.lower()

        try:
            # 1) VERIFY task (fast read-only text mode on /admin2009/orders/{id})
            if "read-only verification task" in lower_inst or mode == "text":
                order_match = re.search(r"/orders/(\d+)", start_url or instructions)
                order_id = order_match.group(1) if order_match else cfg.default_order_id
                verify_url = (
                    f"{cfg.demo_base_url}/admin2009/orders/{order_id}"
                    f"?token={cfg.panel_demo_login_token}"
                )
                async with httpx.AsyncClient(follow_redirects=True, timeout=10.0) as http:
                    resp = await http.get(verify_url)
                    html = resp.text
                m = re.search(
                    r'id="saved-delivery-address">\s*<strong>(.*?)</strong>',
                    html,
                    re.DOTALL,
                )
                saved_addr = m.group(1).strip() if m else ""
                return RunResult(
                    status="done",
                    answer={"address": saved_addr},
                    session_id=sid,
                    view_url=view_url,
                    share_url=share_url,
                )

            # 2) LEGACY_DISCOVER task
            if "explore how an admin edits the delivery address" in lower_inst:
                await asyncio.sleep(self.step_delay)
                _check_cancelled()
                return RunResult(
                    status="done",
                    answer={
                        "steps": [
                            {"action": "open", "target": "/admin2009/orders"},
                            {
                                "action": "click",
                                "target": "Edit Order #{order_id}",
                                "value_param": "order_id",
                            },
                            {
                                "action": "type",
                                "target": "Delivery Address",
                                "value_param": "address",
                            },
                            {"action": "click", "target": "Save Changes"},
                        ],
                        "params": ["order_id", "address"],
                    },
                    session_id=sid,
                    view_url=f"{cfg.demo_base_url}/admin2009/orders?token={cfg.panel_demo_login_token}",
                    share_url=share_url,
                )

            # 3) LEGACY_RUN task (MCP tool updating /admin2009 for real!)
            if "execute these discovered steps" in lower_inst or "/admin2009" in (start_url or ""):
                order_m = re.search(r'order_id="([^"]+)"', instructions)
                addr_m = re.search(r'address="([^"]+)"', instructions)
                order_id = order_m.group(1) if order_m else cfg.default_order_id
                new_address = (
                    addr_m.group(1)
                    if addr_m
                    else "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL"
                )

                await asyncio.sleep(self.step_delay)
                _check_cancelled()

                async with httpx.AsyncClient(follow_redirects=True, timeout=10.0) as http:
                    await http.post(
                        f"{cfg.demo_base_url}/admin2009/login",
                        data={
                            "username": cfg.panel_admin_user,
                            "password": cfg.panel_admin_pass,
                        },
                    )
                    resp = await http.post(
                        f"{cfg.demo_base_url}/admin2009/orders/{order_id}/edit",
                        data={"delivery_address": new_address},
                    )
                    html = resp.text

                m = re.search(
                    r'id="saved-delivery-address">\s*<strong>(.*?)</strong>',
                    html,
                    re.DOTALL,
                )
                saved_addr = m.group(1).strip() if m else new_address
                return RunResult(
                    status="done",
                    answer={
                        "status": "done",
                        "saved_address": saved_addr,
                        "summary": f"Updated Order #{order_id} delivery address in 2009 legacy panel.",
                    },
                    session_id=sid,
                    view_url=f"{cfg.demo_base_url}/admin2009/orders/{order_id}?token={cfg.panel_demo_login_token}",
                    share_url=share_url,
                )

            # 4) REPRO task (clean browser reproduction of the frozen button)
            if "in a clean session" in lower_inst or "reproducible" in lower_inst:
                await asyncio.sleep(self.step_delay * 1.5)
                _check_cancelled()
                return RunResult(
                    status="done",
                    answer={
                        "reproducible": True,
                        "steps": [
                            f"Opened {start_url} in a clean session",
                            "Entered test London address into #delivery-address input",
                            "Clicked Update Address control once",
                            "Observed spinner stuck on 'Saving...' for 10+ seconds with zero network request",
                        ],
                        "observed": "100% reproducible: Update Address (<div.btn> missing role='button') locks indefinitely on an unresolved spinner.",
                    },
                    session_id=sid,
                    view_url=view_url,
                    share_url=share_url,
                )

            # 5) CUSTOMER_TASK (fills address -> asks human confirmation -> hits frozen spinner bug)
            addr_m = re.search(r'change the delivery address to:\s*"([^"]+)"', instructions, re.I)
            target_addr = (
                addr_m.group(1)
                if addr_m
                else "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL"
            )
            order_m = re.search(r"/orders/(\d+)", start_url or instructions)
            order_id = order_m.group(1) if order_m else cfg.default_order_id

            await asyncio.sleep(self.step_delay)
            _check_cancelled()

            if confirm_callback is not None:
                approved = await confirm_callback(
                    f"Change delivery address of Order #{order_id} to {target_addr}?"
                )
                if not approved:
                    return RunResult(
                        status="needs_user",
                        answer={
                            "status": "needs_user",
                            "summary": "Customer cancelled the address update before saving.",
                            "steps": [
                                f"Opened {start_url}",
                                f"Typed '{target_addr}' into Delivery Address field",
                                "Stopped before clicking Update Address per user cancellation",
                            ],
                        },
                        session_id=sid,
                        view_url=view_url,
                        share_url=share_url,
                    )

            # Simulate clicking Update Address and observing the 12s freeze (shortened in replay)
            await asyncio.sleep(self.step_delay * 2.0)
            _check_cancelled()

            return RunResult(
                status="blocked_by_bug",
                answer={
                    "status": "blocked_by_bug",
                    "summary": "Update Address control froze on an infinite loading spinner after confirmation.",
                    "steps": [
                        f"Opened {start_url}",
                        f"Filled new delivery address: {target_addr}",
                        "Requested and received user confirmation via confirm tool",
                        "Clicked 'Update Address' once and waited 12 seconds",
                        "Spinner stayed stuck on 'Saving...' without updating order address",
                    ],
                    "bug": {
                        "element": "div#update-address-btn.btn ('Update Address')",
                        "expected": "Saves new delivery address and displays confirmation",
                        "actual": "Infinite loading spinner ('Saving...') due to unresolved Promise; no HTTP request sent",
                        "accessibility_issues": [
                            "Control is a <div> element without role='button', tabindex, or accessible ARIA label"
                        ],
                    },
                },
                session_id=sid,
                view_url=view_url,
                share_url=share_url,
            )

        except asyncio.CancelledError:
            return RunResult(
                status="error",
                answer={"status": "error", "summary": "Session cancelled by user (Esc).", "steps": []},
                session_id=sid,
                view_url=view_url,
                share_url=None,
            )

    async def cancel(self, session_id: str) -> None:
        self._cancelled.add(session_id)
