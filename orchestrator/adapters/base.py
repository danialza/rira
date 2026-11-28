"""Adapter interfaces and protocols for Milo."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


@dataclass
class RunResult:
    status: str                  # done | blocked_by_bug | needs_user | error
    answer: dict[str, Any] | None
    session_id: str | None
    view_url: str | None         # session.agent_view_url or live target URL
    share_url: str | None        # public replay URL for Zendesk & incident.io
    screenshot: bytes | None = None


def image_mime(data: bytes | None) -> str:
    """Sniff PNG vs JPEG (screenshots are downscaled to JPEG for speed)."""
    if data and data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "image/png"


class AgentRunner(Protocol):
    async def run(
        self,
        *,
        instructions: str,
        start_url: str,
        mode: str = "visual",    # "visual" (Holo4 / Playwright) | "text" (fast read-only)
        agent: str = "h/web-surfer-pro",
        answer_format: type | dict[str, Any] | None = None,
        tools: list[Callable[..., Any]] = (),
        confirm_callback: Callable[[str], Awaitable[bool]] | None = None,
        progress_callback: Callable[[str], Awaitable[None]] | None = None,
        vault_id: str | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        timeout_s: int = 180,
    ) -> RunResult: ...

    async def cancel(self, session_id: str) -> None: ...
