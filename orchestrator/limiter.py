"""Concurrency limiter for H sessions + non-deadlocking human confirmation broker + emergency stop."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass
class PendingConfirm:
    confirm_id: str
    summary: str
    event: asyncio.Event = field(default_factory=asyncio.Event)
    approved: bool = False


class SessionCoordinator:
    """Manages H_MAX_CONCURRENT semaphore, active sessions, confirm gates, and global Esc stop."""

    def __init__(self, max_concurrent: int = 2) -> None:
        self.max_concurrent = max_concurrent
        self.semaphore = asyncio.Semaphore(max_concurrent)
        self.active_sessions: dict[str, Any] = {}  # session_id -> runner instance
        self.active_tasks: set[asyncio.Task] = set()
        self.pending_confirms: dict[str, PendingConfirm] = {}
        self.stop_generation: int = 0

    def register_session(self, session_id: str, runner: Any) -> None:
        if session_id:
            self.active_sessions[session_id] = runner

    def unregister_session(self, session_id: str | None) -> None:
        if session_id:
            self.active_sessions.pop(session_id, None)

    def track_task(self, task: asyncio.Task) -> asyncio.Task:
        self.active_tasks.add(task)
        task.add_done_callback(self.active_tasks.discard)
        return task

    def has_pending_confirm(self) -> bool:
        return len(self.pending_confirms) > 0

    def latest_confirm_id(self) -> str | None:
        if not self.pending_confirms:
            return None
        return next(reversed(self.pending_confirms.keys()))

    async def ask_user_confirmation(
        self,
        summary: str,
        on_prompt: Callable[[str, str], Awaitable[None]],
        timeout_s: float = 60.0,
    ) -> bool:
        """Called from worker thread via run_coroutine_threadsafe or async flow; never blocks event loop."""
        confirm_id = f"cfm-{uuid.uuid4().hex[:8]}"
        pending = PendingConfirm(confirm_id=confirm_id, summary=summary)
        self.pending_confirms[confirm_id] = pending
        try:
            await on_prompt(confirm_id, summary)
            await asyncio.wait_for(pending.event.wait(), timeout=timeout_s)
            return pending.approved
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending_confirms.pop(confirm_id, None)

    def resolve_confirmation(self, confirm_id: str | None, approved: bool) -> PendingConfirm | None:
        target_id = confirm_id if (confirm_id and confirm_id in self.pending_confirms) else self.latest_confirm_id()
        if not target_id or target_id not in self.pending_confirms:
            return None
        pending = self.pending_confirms[target_id]
        pending.approved = approved
        pending.event.set()
        return pending

    async def steer_active_session(self, message: str, session_id: str | None = None) -> dict[str, Any]:
        """Redirect a running session mid-flight (Kickoff Slide 11: 'Watch it live and redirect it mid-run')."""
        if not self.active_sessions:
            return {"ok": False, "detail": "No active session currently running"}
        sid = session_id if (session_id and session_id in self.active_sessions) else next(reversed(self.active_sessions.keys()))
        runner = self.active_sessions.get(sid)
        steer_fn = getattr(runner, "steer", None)
        if callable(steer_fn):
            sent = await steer_fn(sid, message)
            return {"ok": bool(sent), "session_id": sid, "message": message}
        return {"ok": False, "session_id": sid, "detail": f"Runner {type(runner).__name__} does not support live steering"}

    async def stop_all(self) -> dict[str, Any]:
        """Emergency Esc stop: reject pending confirmations, cancel active H sessions & background tasks."""
        self.stop_generation += 1

        cancelled_confirms = list(self.pending_confirms.keys())
        for pending in list(self.pending_confirms.values()):
            pending.approved = False
            pending.event.set()
        self.pending_confirms.clear()

        sessions_snapshot = list(self.active_sessions.items())
        self.active_sessions.clear()
        for sid, runner in sessions_snapshot:
            try:
                await runner.cancel(sid)
            except Exception:
                pass

        # Never cancel the task that is calling stop_all() (e.g. a voice/text "reset" turn),
        # otherwise the caller dies at its next await and the reset never finishes.
        current = asyncio.current_task()
        tasks_snapshot = [t for t in self.active_tasks if not t.done() and t is not current]
        for task in tasks_snapshot:
            task.cancel()

        return {
            "cancelled_sessions": [sid for sid, _ in sessions_snapshot],
            "cancelled_confirms": cancelled_confirms,
            "cancelled_tasks": len(tasks_snapshot),
        }
