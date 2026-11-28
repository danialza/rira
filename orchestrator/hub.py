"""WebSocket state hub, stage state machine, and guarded H session dispatcher."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from fastapi import WebSocket

from orchestrator.adapters import RunResult, get_agent_runner, voice_adapter
from orchestrator.config import load_settings, settings
from orchestrator.limiter import SessionCoordinator

logger = logging.getLogger("rira.hub")


class OrchestratorHub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.coordinator = SessionCoordinator(max_concurrent=settings.h_max_concurrent)

        # Live demo state
        self.current_state: str = "idle"
        self.current_act: str = "customer"  # "customer" (Act 1, FA) | "developer" (Act 2, EN)
        self.awaiting_unblock_approval: bool = False
        self.active_order_id: str = settings.default_order_id
        self.pending_target_address: str = (
            "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL"
        )
        self.cached_repro_result: dict[str, Any] | None = None
        self.last_repro_view_url: str | None = None
        self.repro_task: asyncio.Task | None = None

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        await ws.send_json({"type": "state", "state": self.current_state})

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def set_state(self, state: str) -> None:
        self.current_state = state
        await self.broadcast({"type": "state", "state": state})

    async def send_caption(self, original: str, english: str | None = None) -> None:
        await self.broadcast(
            {
                "type": "caption",
                "original": original,
                "english": english or original,
            }
        )

    async def speak(
        self,
        text: str,
        *,
        lang: str = "en",
        english_caption: str | None = None,
    ) -> None:
        await self.send_caption(text, english_caption or text)
        audio_url = await voice_adapter.synthesize(
            text,
            lang=lang,
            english_fallback=english_caption or text,
        )
        await self.broadcast(
            {
                "type": "speak",
                "text": text,
                "lang": lang,
                "audio_url": audio_url,
            }
        )

    async def send_session_view(
        self, slot: str, url: str | None, title: str = "RiRA Cloud Session"
    ) -> None:
        cfg = load_settings()
        if cfg.live_view == "off":
            return
        await self.broadcast(
            {
                "type": "session_view",
                "slot": slot,      # "left" | "right" | "close"
                "url": url,
                "title": title,
                "mode": cfg.live_view,
            }
        )

    async def send_ticket(self, ticket: dict[str, Any]) -> None:
        await self.broadcast(
            {
                "type": "ticket",
                "id": ticket.get("id"),
                "title": ticket.get("title"),
                "status": ticket.get("status", "open"),
                "share_url": ticket.get("share_url"),
            }
        )

    async def send_incident(self, incident: dict[str, Any]) -> None:
        await self.broadcast(
            {
                "type": "incident",
                "id": incident.get("id"),
                "title": incident.get("title"),
                "status": incident.get("status", "open"),
                "severity": incident.get("severity", "SEV-2"),
            }
        )

    async def run_session_with_limiter(
        self,
        *,
        instructions: str,
        start_url: str,
        mode: str = "visual",
        agent: str | None = None,
        answer_format: dict[str, Any] | None = None,
        confirm_callback: Callable[[str], Awaitable[bool]] | None = None,
        progress_callback: Callable[[str], Awaitable[None]] | None = None,
        vault_id: str | None = None,
        view_slot: str | None = "left",
        view_title: str = "H Cloud Browser",
        timeout_s: int = 180,
    ) -> RunResult:
        cfg = load_settings()
        runner = get_agent_runner(start_url)
        chosen_agent = agent or (cfg.h_agent_text if mode == "text" else cfg.h_agent_visual)
        tracked_sid: str | None = None
        stop_gen_at_start = self.coordinator.stop_generation

        async def _default_progress(step_note: str) -> None:
            await self.broadcast({"type": "progress", "note": step_note})
            if progress_callback is not None:
                await progress_callback(step_note)

        async def _on_event(evt: dict[str, Any]) -> None:
            nonlocal tracked_sid
            etype = evt.get("type")
            if etype == "session_started":
                sid = evt.get("session_id")
                if sid:
                    tracked_sid = sid
                    self.coordinator.register_session(sid, runner)
                    if self.coordinator.stop_generation != stop_gen_at_start:
                        # Esc was pressed while the session was being created: cancel it right away.
                        await runner.cancel(sid)
            # H sends `view_url` (agent_view_url) a moment after start; replay/browser runners put it on
            # session_started. Never fall back to start_url for H: that would show the real site, not the agent.
            if etype in ("session_started", "view_url"):
                v_url = evt.get("view_url")
                if view_slot and mode == "visual" and v_url:
                    await self.send_session_view(view_slot, v_url, view_title)

        async with self.coordinator.semaphore:
            try:
                res = await runner.run(
                    instructions=instructions,
                    start_url=start_url,
                    mode=mode,
                    agent=chosen_agent,
                    answer_format=answer_format,
                    confirm_callback=confirm_callback,
                    progress_callback=_default_progress,
                    vault_id=vault_id,
                    on_event=_on_event,
                    timeout_s=timeout_s,
                )
                return res
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a runner bug/network error must not crash the whole stage flow
                logger.exception("Runner %s failed: %s", type(runner).__name__, exc)
                return RunResult(
                    status="error",
                    answer={"status": "error", "summary": f"{type(exc).__name__}: {exc}", "steps": []},
                    session_id=tracked_sid,
                    view_url=None,
                    share_url=None,
                )
            finally:
                self.coordinator.unregister_session(tracked_sid)

    def reset_runtime_state(self) -> None:
        cfg = load_settings()
        if cfg.h_max_concurrent != self.coordinator.max_concurrent:
            self.coordinator.max_concurrent = cfg.h_max_concurrent
            self.coordinator.semaphore = asyncio.Semaphore(cfg.h_max_concurrent)
        self.current_state = "idle"
        self.current_act = "customer"
        self.awaiting_unblock_approval = False
        self.active_order_id = cfg.default_order_id
        self.pending_target_address = (
            "Flat 4B, 82 Great Eastern St, Shoreditch, London EC2A 3JL"
        )
        self.cached_repro_result = None
        self.last_repro_view_url = None
        if self.repro_task and not self.repro_task.done():
            self.repro_task.cancel()
        self.repro_task = None


hub = OrchestratorHub()
