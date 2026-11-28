"""H Agents API runner (hai-agents SDK >= 1.7) with thread-safe confirm bridge and live agent_view_url.

Verified against the installed `hai-agents` 1.7.1 SDK (see PROGRESS_HANDOFF.md):
- `Client()` reads HAI_API_KEY from env.
- `client.start_session(agent=..., messages=..., tools=[Tool...], overrides={...}, max_time_s=...)`
  returns a `SessionHandle` (has `.id`, `.get()`, `.cancel()`, `.wait_for_completion(timeout_seconds=...)`).
- There is NO `answer_format=` / `mode=` / `vault_id=` / `start_url=` kwarg. They are set through
  `overrides` keyed by dotted path, e.g. `{"agent.environments[kind=web].start_url": "https://..."}`
  and `{"agent.answer_format": <json schema dict>}`.
- `handle.get().agent_view_url` is the live view URL; `client.sessions.share_session(id).share_url`
  is the public replay link.
- `SessionRunResult.status` is a TrajectoryStatus ("completed", "failed", "timed_out", "interrupted", ...)
  and `.answer` is the raw answer (dict or JSON string) when no pydantic schema is used.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import logging
import threading
from typing import Any, Awaitable, Callable

from orchestrator.adapters.base import RunResult
from orchestrator.config import load_settings

logger = logging.getLogger("milo.runner_h")

_FAILED_STATUSES = {"failed", "timed_out", "interrupted"}

# H agents whose environment lives on THIS Mac (host=user_device): the SDK starts a local bridge in
# this process that drives the real mouse/keyboard. Cancelling must also hit H's local kill switch.
_LOCAL_DEVICE_AGENTS = ("holo-desktop", "holo-code")


def _is_local_device_agent(agent: Any) -> bool:
    """True for agents whose environment is this Mac: H's stock ones and RiRA's custom `H_AGENT_DESKTOP`
    (e.g. `rira-mac`, which is NOT named holo-*: missing it meant ⌘⇧. never tripped the local kill switch)."""
    if not isinstance(agent, str):
        return False
    if any(name in agent for name in _LOCAL_DEVICE_AGENTS) or agent == "rira-mac":
        return True
    return agent == load_settings().h_agent_desktop


def _release_local_bridges() -> None:
    """The SDK keeps an idle desktop bridge polling H after the session ends (and holding the desktop lock,
    so `holo` CLI gets DesktopBusyError). Stop it once no device session is running."""
    try:
        from hai_agents_local.manager import stop_bridges

        stop_bridges()
    except Exception as exc:
        logger.debug("stop_bridges failed: %s", exc)


def _request_local_desktop_stop() -> None:
    """Same as `holo local stop`: the local bridge stops driving the Mac within ~0.25s."""
    try:
        from hai_agents_local.killswitch import request_stop

        request_stop()
    except Exception as exc:
        logger.warning("local desktop kill switch failed: %s", exc)


def make_confirm_tool(
    loop: asyncio.AbstractEventLoop,
    ask_user_coro: Callable[[str], Awaitable[bool]],
):
    """Bridge synchronous hai-agents worker thread -> FastAPI async WebSocket without deadlocking."""
    try:
        from hai_agents import tool
    except ImportError as exc:
        raise RuntimeError(
            "Package 'hai-agents' is not installed. Run `pip install hai-agents` or set AGENT_RUNNER=replay."
        ) from exc

    @tool(
        name="confirm",
        description=(
            "Ask the human user for yes/no confirmation. Call this ONCE right before clicking any button "
            "that saves, submits, updates, sends, deletes or buys. Proceed only if the result says APPROVED."
        ),
    )
    def confirm(action_summary: str) -> str:
        fut = asyncio.run_coroutine_threadsafe(ask_user_coro(action_summary), loop)
        try:
            approved = bool(fut.result(timeout=75))
        except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
            fut.cancel()
            approved = False
        except Exception as exc:  # never crash the SDK tool loop
            logger.warning("confirm tool bridge failed: %s", exc)
            approved = False
        return (
            "APPROVED — the user said yes. Proceed now."
            if approved
            else "CANCELLED — the user did not approve. Do NOT click it; stop and report status=needs_user."
        )

    return confirm


def make_progress_tool(
    loop: asyncio.AbstractEventLoop,
    progress_coro: Callable[[str], Awaitable[None]],
):
    from hai_agents import tool

    @tool(
        name="report_progress",
        description="Send a short 1-sentence live status update to the user while navigating.",
    )
    def report_progress(step_note: str) -> str:
        asyncio.run_coroutine_threadsafe(progress_coro(step_note), loop)
        return "OK"

    return report_progress


def _unwrap_nested_json_fields(d: dict[str, Any]) -> dict[str, Any]:
    """Unwrap single-level nested JSON string values returned by fast models (e.g. `{"address": "{\"address\": \"...\"}"}`)."""
    out = dict(d)
    for k, v in list(out.items()):
        if isinstance(v, str):
            sv = v.strip()
            if sv.startswith("{") and sv.endswith("}"):
                try:
                    inner = json.loads(sv)
                    if isinstance(inner, dict):
                        if k in inner and isinstance(inner[k], str):
                            out[k] = inner[k]
                        for ik, iv in inner.items():
                            out.setdefault(ik, iv)
                except json.JSONDecodeError:
                    pass
    return out


def _coerce_answer(raw: Any) -> dict[str, Any] | None:
    """Turn the SDK's raw answer (dict | JSON string | pydantic | None) into a dict."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return _unwrap_nested_json_fields(raw)
    if hasattr(raw, "model_dump"):
        try:
            return _unwrap_nested_json_fields(raw.model_dump())
        except Exception:
            pass
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("```"):
            s = s.strip("`")
            s = s[s.find("{") :] if "{" in s else s
        if "{" in s and "}" in s:
            try:
                parsed = json.loads(s[s.find("{") : s.rfind("}") + 1])
                if isinstance(parsed, dict):
                    return _unwrap_nested_json_fields(parsed)
            except json.JSONDecodeError:
                pass
        return {"summary": raw}
    return {"summary": str(raw)}


def _build_overrides(
    *,
    start_url: str,
    mode: str,
    vault_id: str | None,
    answer_format: Any,
    level: int,
) -> dict[str, Any]:
    """Level 0 = all overrides; each higher level drops the riskiest one (in case the server rejects it)."""
    ov: dict[str, Any] = {}
    if isinstance(answer_format, dict) and level <= 3:
        ov["agent.answer_format"] = answer_format
    if start_url.startswith(("http://", "https://")) and level <= 2:
        ov["agent.environments[kind=web].start_url"] = start_url
    if vault_id and level <= 1:
        ov["agent.environments[kind=web].vault_id"] = vault_id
    if mode == "text" and level == 0:
        ov["agent.environments[kind=web].mode"] = {"type": "text"}
    return ov


class HAgentRunner:
    """Production runner for H Company Agents API (with EU/US region failover & mid-run steering)."""

    def __init__(self) -> None:
        self._handles: dict[str, Any] = {}
        self._device_sids: set[str] = set()
        self._client: Any | None = None
        self._client_key: str = ""
        self._client_base: str = ""

    def _build_client(self, api_key: str, base_url: str = "") -> Any:
        from hai_agents import Client

        kwargs: dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        return Client(**kwargs)

    def _get_client(self) -> Any:
        cfg = load_settings()
        if not cfg.hai_api_key:
            raise RuntimeError("HAI_API_KEY is empty in .env! Add HAI_API_KEY or switch AGENT_RUNNER=replay.")
        if (
            self._client is not None
            and self._client_key == cfg.hai_api_key
            and (not cfg.hai_api_base_url or self._client_base == cfg.hai_api_base_url)
        ):
            return self._client
        self._client = self._build_client(cfg.hai_api_key, cfg.hai_api_base_url)
        self._client_key = cfg.hai_api_key
        self._client_base = cfg.hai_api_base_url
        return self._client

    def _try_switch_eu_us_on_403(self) -> Any | None:
        """Kickoff Slide 14: HTTP 403 happens when key belongs to US region while calling EU (or vice versa)."""
        cfg = load_settings()
        if cfg.hai_api_base_url or not cfg.hai_api_key:
            return None
        from hai_agents.environment import HaiAgentsEnvironment

        alt_url = (
            HaiAgentsEnvironment.US.value
            if self._client_base != HaiAgentsEnvironment.US.value
            else HaiAgentsEnvironment.EU.value
        )
        logger.warning("H API returned 403; auto-switching region endpoint to %s", alt_url)
        self._client = self._build_client(cfg.hai_api_key, alt_url)
        self._client_key = cfg.hai_api_key
        self._client_base = alt_url
        return self._client

    def _create_session_blocking(
        self,
        *,
        agent: Any,
        prompt: str,
        sdk_tools: list[Any],
        start_url: str,
        mode: str,
        vault_id: str | None,
        answer_format: Any,
        timeout_s: int,
    ) -> Any:
        client = self._get_client()
        last_exc: Exception | None = None
        switched_region = False
        level = 0
        while level < 5:
            # Inline Agent dicts (e.g. Early-Access Workstation) carry their own environments/answer_format directly.
            overrides = (
                {}
                if isinstance(agent, dict)
                else _build_overrides(
                    start_url=start_url, mode=mode, vault_id=vault_id, answer_format=answer_format, level=level
                )
            )
            kwargs: dict[str, Any] = {
                "agent": agent,
                "messages": prompt,
                "max_time_s": float(timeout_s),
                "queue": True,  # Queue briefly instead of failing with HTTP 429 if a prior session is still closing
            }
            if overrides:
                kwargs["overrides"] = overrides
            if sdk_tools:
                kwargs["tools"] = sdk_tools
            try:
                handle = client.start_session(**kwargs)
                if level:
                    logger.warning("H session created with reduced overrides (level %s): %s", level, list(overrides))
                return handle
            except Exception as exc:
                name = type(exc).__name__
                status_code = getattr(exc, "status_code", None)
                last_exc = exc
                if status_code == 403 and not switched_region:
                    alt = self._try_switch_eu_us_on_403()
                    if alt is not None:
                        # Retry the same override level on the other region (400/422 there still degrade normally).
                        client = alt
                        switched_region = True
                        continue
                is_validation_rejection = (not isinstance(agent, dict)) and (
                    status_code in (400, 422)
                    or (status_code is None and name in ("BadRequestError", "UnprocessableEntityError"))
                )
                if not is_validation_rejection:
                    raise
                logger.warning("H create_session rejected (%s/%s) at override level %s: %s", name, status_code, level, exc)
                level += 1
        assert last_exc is not None
        raise last_exc

    async def _poll_view_url(
        self,
        handle: Any,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None,
        mode: str,
    ) -> str | None:
        for _ in range(12):
            try:
                sess = await asyncio.to_thread(handle.get)
                url = getattr(sess, "agent_view_url", None)
                if url:
                    if on_event is not None:
                        await on_event({"type": "view_url", "session_id": handle.id, "view_url": url, "mode": mode})
                    return url
                status = getattr(getattr(sess, "status", None), "status", None)
                if status in _FAILED_STATUSES or status == "completed":
                    return None
            except Exception as exc:
                logger.debug("agent_view_url poll failed: %s", exc)
            await asyncio.sleep(1.0)
        return None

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
        loop = asyncio.get_running_loop()
        sid: str | None = None
        view_url: str | None = None
        view_task: asyncio.Task | None = None
        try:
            sdk_tools = list(tools)
            if confirm_callback is not None:
                sdk_tools.append(make_confirm_tool(loop, confirm_callback))
            if progress_callback is not None:
                sdk_tools.append(make_progress_tool(loop, progress_callback))

            full_prompt = instructions
            if start_url and start_url not in instructions:
                full_prompt = f"Start URL: {start_url}\n\n{instructions}"
            if isinstance(answer_format, dict):
                # Belt and braces: the schema is also sent as `agent.answer_format`.
                full_prompt += "\n\nReturn ONLY a JSON object matching this schema:\n" + json.dumps(answer_format)

            create_fut = loop.run_in_executor(
                None,
                functools.partial(
                    self._create_session_blocking,
                    agent=agent,
                    prompt=full_prompt,
                    sdk_tools=sdk_tools,
                    start_url=start_url or "",
                    mode=mode,
                    vault_id=vault_id,
                    answer_format=answer_format,
                    timeout_s=timeout_s,
                ),
            )
            try:
                handle = await asyncio.shield(create_fut)
            except asyncio.CancelledError:
                # Esc / reset while the session was being created: cancel it as soon as it exists.
                def _cancel_when_created(f: "asyncio.Future[Any]") -> None:
                    if not f.cancelled() and f.exception() is None:
                        threading.Thread(target=f.result().cancel, daemon=True).start()

                create_fut.add_done_callback(_cancel_when_created)
                raise
            sid = handle.id
            self._handles[sid] = handle
            if _is_local_device_agent(agent):
                self._device_sids.add(sid)
            if on_event is not None:
                await on_event({"type": "session_started", "session_id": sid, "view_url": None, "mode": mode})
            view_task = asyncio.create_task(self._poll_view_url(handle, on_event, mode))

            # Give client-side polling +20s headroom beyond server `max_time_s` so when H wraps up
            # at `max_time_s` ("answers with what it has"), the client receives the answer instead of timing out first.
            res = await asyncio.to_thread(handle.wait_for_completion, timeout_seconds=float(timeout_s) + 20.0)

            if view_task.done() and not view_task.cancelled():
                view_url = view_task.result()

            share_url = None
            try:
                shared = await asyncio.to_thread(self._get_client().sessions.share_session, sid)
                share_url = getattr(shared, "share_url", None)
                if isinstance(share_url, str) and share_url.startswith("/"):
                    base_host = (self._client_base or "https://agp.eu.hcompany.ai").rstrip("/")
                    share_url = f"{base_host}{share_url}"
            except Exception as exc:
                logger.warning("share_session(%s) failed: %s", sid, exc)

            raw_status = str(getattr(res, "status", "") or "")
            parsed = _coerce_answer(getattr(res, "answer", None)) or {}
            if raw_status in _FAILED_STATUSES or getattr(res, "pending_approvals", None):
                err = getattr(res, "error", None) or f"H session ended with status '{raw_status}'"
                parsed = {**parsed, "status": "error", "summary": parsed.get("summary") or str(err)}
                parsed.setdefault("steps", [])
                status = "error"
            else:
                status = str(parsed.get("status") or "done")

            return RunResult(
                status=status,
                answer=parsed,
                session_id=sid,
                view_url=view_url,
                share_url=share_url,
                screenshot=None,
            )
        except asyncio.CancelledError:
            if _is_local_device_agent(agent):
                _request_local_desktop_stop()
            if sid:
                h = self._handles.get(sid)
                if h is not None:
                    threading.Thread(target=h.cancel, daemon=True).start()
            raise
        except Exception as exc:
            logger.exception("H session execution failed: %s", exc)
            if sid:
                await self.cancel(sid)
            return RunResult(
                status="error",
                answer={"status": "error", "summary": f"{type(exc).__name__}: {exc}", "steps": []},
                session_id=sid,
                view_url=view_url,
                share_url=None,
                screenshot=None,
            )
        finally:
            if view_task is not None and not view_task.done():
                view_task.cancel()
            if sid:
                self._handles.pop(sid, None)
                if sid in self._device_sids:
                    self._device_sids.discard(sid)
                    if not self._device_sids:
                        threading.Thread(target=_release_local_bridges, daemon=True).start()

    async def cancel(self, session_id: str) -> None:
        if session_id in self._device_sids:
            _request_local_desktop_stop()  # stop the mouse/keyboard first, then tell H
        handle = self._handles.get(session_id)

        def _do_cancel() -> None:
            try:
                if handle is not None:
                    handle.cancel()
                elif self._client is not None:
                    self._client.sessions.cancel_session(session_id)
            except Exception as exc:
                logger.warning("cancel(%s) failed: %s", session_id, exc)

        await asyncio.to_thread(_do_cancel)

    async def steer(self, session_id: str, message: str) -> bool:
        """Kickoff Slide 11 ('Watch it live and redirect it mid-run'): send a steering message to an active H session."""
        handle = self._handles.get(session_id)
        if handle is None:
            return False

        def _do_send() -> bool:
            try:
                handle.send_message(message)
                return True
            except Exception as exc:
                logger.warning("steer(%s) failed: %s", session_id, exc)
                return False

        return await asyncio.to_thread(_do_send)


def list_agents_blocking() -> list[str]:
    """Used by scripts/check_apis.py --live to verify the key and agent names (with EU/US auto-detect)."""
    from hai_agents import Client
    from hai_agents.environment import HaiAgentsEnvironment

    cfg = load_settings()
    kwargs: dict[str, Any] = {"api_key": cfg.hai_api_key} if cfg.hai_api_key else {}
    if cfg.hai_api_base_url:
        kwargs["base_url"] = cfg.hai_api_base_url
    client = Client(**kwargs)
    try:
        page = client.agents.list_agents()
    except Exception as exc:
        if getattr(exc, "status_code", None) == 403 and not cfg.hai_api_base_url:
            client = Client(api_key=cfg.hai_api_key, base_url=HaiAgentsEnvironment.US.value)
            page = client.agents.list_agents()
        else:
            raise
    items = getattr(page, "items", None) or getattr(page, "data", None) or []
    names: list[str] = []
    for a in items:
        n = getattr(a, "name", None) or (a.get("name") if isinstance(a, dict) else None)
        if n:
            names.append(str(n))
    return names
