"""RiRA Orchestrator FastAPI server — Universal real-web & macOS companion + 3-minute hackathon closed loop."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from orchestrator.adapters import incidents_adapter, memory_adapter, voice_adapter
from orchestrator.adapters.memory import prewarm_cognee_import_blocking
from orchestrator.adapters.runner_h import list_agents_blocking
from orchestrator.config import demo_local_url, load_settings, settings, upsert_env_keys
from orchestrator.flows.customer_task import run_customer_task
from orchestrator.flows.general_task import run_universal_web_task
from orchestrator.activity import activity_log, status_from_result
from orchestrator.flows.mac_task import run_mac_task
from orchestrator.settings_api import router as settings_router
from orchestrator.flows.legacy_discover import (
    discover_portal_as_mcp_tool,
    list_all_learned_tools,
    run_legacy_discover,
)
from orchestrator.flows.on_incident import trigger_on_incident
from orchestrator.flows.router import route_transcript
from orchestrator.flows.unblock_orders import run_unblock_orders
from orchestrator.flows.where_are_we import run_screen_assist, run_where_are_we
from orchestrator.flows.workstation_fix import run_workstation_code_fix
from orchestrator.hub import hub
from orchestrator.macos_context import gather_live_mac_context
from orchestrator.mcp_server import run_learned_portal_tool
from orchestrator.mock_desk.store import desk_store
from orchestrator.seed_memory import seed_all_memory

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("rira.main")

app = FastAPI(title="RiRA Universal Orchestrator", version="2.1.0")

# Only this Mac may drive RiRA. Before, CORS "*" let ANY website open in the presenter's browser call
# /text/turn (run H sessions on your account), read /mac/context (active tab URL, git log), rewrite keys via
# /apis/configure, or approve a pending confirm over /ws. Allowed callers: no Origin (Electron renderer
# fetch, curl, MCP stdio bridge), `file://` (Electron WebSocket), and pages served from localhost.
_LOCAL_ORIGIN_RE = re.compile(r"^(file://.*|https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?)$", re.IGNORECASE)


def _origin_allowed(origin: str | None) -> bool:
    return not origin or bool(_LOCAL_ORIGIN_RE.match(origin.strip()))


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=_LOCAL_ORIGIN_RE.pattern,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(settings_router)  # /settings, /settings/voice-preview, /activity (RiRA app window)


@app.middleware("http")
async def _reject_foreign_origins(request: Request, call_next):
    if not _origin_allowed(request.headers.get("origin")):
        return JSONResponse({"ok": False, "detail": "Cross-origin requests are not allowed"}, status_code=403)
    return await call_next(request)


@app.on_event("startup")
async def _prewarm_optional_backends() -> None:
    # `import cognee` blocks ~2s; do it in a thread now instead of inside Act 1's first memory lookup.
    if memory_adapter.status().get("mode") in ("cognee_cloud", "cognee_local"):
        asyncio.get_running_loop().run_in_executor(None, prewarm_cognee_import_blocking)

ORCH_DIR = Path(__file__).resolve().parent
DESK_HTML_PATH = ORCH_DIR / "mock_desk" / "desk.html"
CONSOLE_HTML_PATH = ORCH_DIR / "console.html"


class TextTurnRequest(BaseModel):
    text: str
    target_url: str | None = None


class ConfirmPayload(BaseModel):
    approved: bool = True


class LearnMcpRequest(BaseModel):
    portal_url: str | None = "CURRENT_TAB"
    capability: str
    tool_name: str | None = None


class RunMcpRequest(BaseModel):
    tool_name: str
    params: dict[str, Any] = Field(default_factory=dict)


class SteerRequest(BaseModel):
    message: str
    session_id: str | None = None


class CogneeCloudConnectRequest(BaseModel):
    service_url: str
    api_key: str
    seed_now: bool = True


class MemoryQueryRequest(BaseModel):
    query: str


class LiveApiConfigRequest(BaseModel):
    hai_api_key: str | None = None
    demo_base_url: str | None = None
    elevenlabs_api_key: str | None = None
    cognee_service_url: str | None = None
    cognee_api_key: str | None = None
    openai_api_key: str | None = None
    seed_cognee: bool = True


_TUNNEL_PROC: asyncio.subprocess.Process | None = None
_TUNNEL_URL: str | None = None
_TUNNEL_DRAIN_TASK: asyncio.Task | None = None


_UNLOGGED_INTENTS = {"confirm_yes", "confirm_no", "nothing_pending"}


async def _run_logged(routed: dict[str, Any], transcript: str, source: str) -> Any:
    """Dispatch a turn and record it in the Activity log (live in the RiRA app window)."""
    if routed.get("intent") in _UNLOGGED_INTENTS:
        return await _dispatch_routed_intent(routed, transcript)
    item = activity_log.start(source=source, transcript=transcript, routed=routed)
    await hub.broadcast({"type": "activity", "item": item})
    status, result = "error", None
    try:
        result = await _dispatch_routed_intent(routed, transcript)
        status = status_from_result(result)
        return result
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception as exc:
        result = {"summary": f"{type(exc).__name__}: {exc}"}
        raise
    finally:
        done = activity_log.finish(item["id"], status=status, result=result)
        if done:
            try:
                await hub.broadcast({"type": "activity", "item": done})
            except Exception:
                pass


async def _dispatch_routed_intent(routed: dict[str, Any], raw_transcript: str) -> Any:
    intent = routed.get("intent", "universal_web_task")
    english_sub = routed.get("english_translation") or raw_transcript
    lang = routed.get("language", "en")
    await hub.send_caption(raw_transcript, english_sub)

    if intent == "confirm_yes":
        hub.coordinator.resolve_confirmation(None, True)
        return {"intent": intent}

    if intent == "confirm_no":
        hub.coordinator.resolve_confirmation(None, False)
        return {"intent": intent}

    if intent == "steer_session":
        steer_res = await hub.coordinator.steer_active_session(
            routed.get("goal_english") or raw_transcript
        )
        note = (
            f"Redirected live session: {raw_transcript}"
            if steer_res.get("ok")
            else steer_res.get("detail", "No active session to steer.")
        )
        await hub.send_caption(note, note)
        return {"intent": intent, **steer_res}

    if intent == "reset_demo":
        return await perform_full_stage_reset()

    if intent == "stop_all":
        return await emergency_stop()

    if intent == "show_demo_page":
        return await show_demo_page(str(routed.get("page") or "order"), lang)

    if intent == "nothing_pending":
        msg_en = "There's nothing waiting for a yes or no right now — tell me what you'd like me to do."
        if lang == "fa":
            await hub.speak("الان چیزی منتظر تأیید نیست؛ بگو چه کاری انجام بدم.", lang="fa", english_caption=msg_en)
        else:
            await hub.speak(msg_en, lang="en")
        return {"intent": intent}

    if intent == "customer_update_address":
        return await run_customer_task(
            order_id=routed.get("order_id"),
            explicit_address=routed.get("new_address"),
            language=lang,
        )

    if intent == "where_are_we":
        return await run_where_are_we()

    if intent == "screen_assist":
        return await run_screen_assist(
            question=raw_transcript,
            language=lang,
        )

    if intent == "unblock_orders":
        return await run_unblock_orders()

    if intent == "mac_task":
        return await run_mac_task(
            raw_transcript=raw_transcript,
            goal_english=routed.get("goal_english") or raw_transcript,
            language=lang,
        )

    if intent == "learn_mcp_tool":
        return await discover_portal_as_mcp_tool(
            portal_url=routed.get("target_url"),
            capability=routed.get("goal_english") or raw_transcript,
            tool_name=routed.get("tool_name"),
            language=lang,
        )

    if intent == "run_mcp_tool":
        tname = routed.get("tool_name") or "legacy_force_update_address"
        params = routed.get("tool_params") or {}
        await hub.set_state("working")
        res = await run_learned_portal_tool(tname, params)
        await hub.set_state("success" if res.get("ok") else "idle")
        return res

    # Default & general-purpose: execute on ANY real website!
    return await run_universal_web_task(
        raw_transcript=raw_transcript,
        goal_english=routed.get("goal_english") or raw_transcript,
        language=lang,
        target_url=routed.get("target_url"),
        read_only=bool(routed.get("read_only", False)),
    )


_DEMO_PAGE_SPEECH = {
    "order": ("Here's Order {order} — the live storefront page.", "این صفحه‌ی سفارش {order} است."),
    "shop": ("Here's the NorthStar shop.", "این فروشگاه است."),
    "admin": ("Here's the 2009 admin panel — no API, just HTML.", "این پنل ادمین قدیمی ۲۰۰۹ است."),
    "desk": ("Here are the tickets and the incident.", "این تیکت‌ها و incident است."),
}


async def show_demo_page(page: str, lang: str = "en") -> dict[str, Any]:
    """Open a demo page in the presenter's default browser (local URLs: always fast, no tunnel, no agent)."""
    cfg = load_settings()
    local = demo_local_url()
    orch = f"http://{cfg.orchestrator_host}:{cfg.orchestrator_port}"
    urls = {
        "order": f"{local}/shop/orders/{hub.active_order_id or cfg.default_order_id}",
        "shop": f"{local}/shop",
        "admin": f"{local}/admin2009/orders/{hub.active_order_id or cfg.default_order_id}?token={cfg.panel_demo_login_token}",
        "desk": f"{orch}/mock/desk",
    }
    page = page if page in urls else "order"
    proc = await asyncio.create_subprocess_exec("/usr/bin/open", urls[page])
    await proc.wait()
    en, fa = _DEMO_PAGE_SPEECH[page]
    order = hub.active_order_id or cfg.default_order_id
    if lang == "fa":
        await hub.speak(fa.format(order=order), lang="fa", english_caption=en.format(order=order))
    else:
        await hub.speak(en.format(order=order), lang="en")
    return {"status": "done", "summary": f"Opened {page}: {urls[page].split('?')[0]}"}


@app.get("/health")
async def health() -> dict[str, Any]:
    cfg = load_settings()
    mem_st = memory_adapter.status()
    inc_st = incidents_adapter.status()
    is_local_demo = any(x in cfg.demo_base_url for x in ("127.0.0.1", "localhost"))
    return {
        "ok": True,
        "app": "RiRA",
        "state": hub.current_state,
        "act": hub.current_act,
        "h_max_concurrent": cfg.h_max_concurrent,
        "hai_region": cfg.hai_api_base_url or "auto (EU -> US failover on 403)",
        "has_hai_key": bool(cfg.hai_api_key),
        "demo_base_url": cfg.demo_base_url,
        "demo_url_is_public": not is_local_demo,
        "has_elevenlabs_key": bool(cfg.elevenlabs_api_key),
        "tts_cache": voice_adapter.cache_stats(),
        "memory_status": mem_st,
        "incidents_status": inc_st,
        "learned_mcp_tools": [t.get("tool_name") for t in list_all_learned_tools()],
        "providers": {
            "agent_runner": "h" if (cfg.agent_runner in ("auto", "h") and cfg.hai_api_key) else cfg.agent_runner,
            "voice_stt": "elevenlabs" if (cfg.voice_stt in ("auto", "elevenlabs") and cfg.elevenlabs_api_key) else cfg.voice_stt,
            "voice_tts": "elevenlabs" if (cfg.voice_tts in ("auto", "elevenlabs") and cfg.elevenlabs_api_key) else cfg.voice_tts,
            "memory": mem_st["mode"],
            "tickets": cfg.tickets,
            "incidents": inc_st["mode"],
            "llm": cfg.llm,
            "live_view": cfg.live_view,
            "panel_auth": cfg.panel_auth,
        },
    }


@app.get("/mac/context")
async def mac_live_context() -> dict[str, Any]:
    """Live inspection of frontmost macOS app, active Chrome/Brave/Safari tab URL, and local Git repo."""
    cfg = load_settings()
    ctx = await gather_live_mac_context(include_screenshot=False)
    ctx.pop("screenshot_png", None)
    ctx["runner_mode"] = (
        "h (H Cloud Browsers)"
        if (cfg.agent_runner == "h" or (cfg.agent_runner == "auto" and cfg.hai_api_key))
        else f"{cfg.agent_runner} (Real Browser / Live Web)"
    )
    return ctx


@app.get("/console", response_class=HTMLResponse)
async def live_command_console() -> HTMLResponse:
    return HTMLResponse(CONSOLE_HTML_PATH.read_text(encoding="utf-8"))


@app.get("/apis/status")
async def get_live_apis_status(probe_live: bool = False) -> dict[str, Any]:
    """Return status of H Company, ElevenLabs (including 10,000 credit meter), and Cognee Cloud."""
    cfg = load_settings(reload_env=True)
    is_local_demo = any(x in cfg.demo_base_url for x in ("127.0.0.1", "localhost"))
    eleven_info = (
        await voice_adapter.check_elevenlabs_quota()
        if (probe_live and cfg.elevenlabs_api_key)
        else {"configured": bool(cfg.elevenlabs_api_key), **voice_adapter.cache_stats()}
    )
    h_info: dict[str, Any] = {
        "configured": bool(cfg.hai_api_key),
        "max_concurrent": cfg.h_max_concurrent,
        "demo_base_url": cfg.demo_base_url,
        "demo_url_is_public": not is_local_demo,
        "cloudflared_installed": bool(shutil.which("cloudflared")),
    }
    if probe_live and cfg.hai_api_key:
        try:
            agents = await asyncio.to_thread(list_agents_blocking)
            h_info["ok"] = True
            h_info["agents_count"] = len(agents)
        except Exception as exc:
            h_info["ok"] = False
            h_info["error"] = str(exc)

    return {
        "ok": True,
        "h_company": h_info,
        "elevenlabs": eleven_info,
        "cognee": memory_adapter.status(),
        "openai_configured": bool(cfg.openai_api_key),
    }


@app.post("/apis/configure")
async def configure_live_apis(body: LiveApiConfigRequest) -> dict[str, Any]:
    """Save pasted H Company, ElevenLabs, Cognee Cloud, Tunnel URL, and OpenAI keys to `.env` & validate live."""
    updates: dict[str, str] = {}
    if body.hai_api_key and body.hai_api_key.strip():
        updates["HAI_API_KEY"] = body.hai_api_key.strip()
        updates["AGENT_RUNNER"] = "auto"
    if body.demo_base_url and body.demo_base_url.strip():
        updates["DEMO_BASE_URL"] = body.demo_base_url.strip().rstrip("/")
    if body.elevenlabs_api_key and body.elevenlabs_api_key.strip():
        updates["ELEVENLABS_API_KEY"] = body.elevenlabs_api_key.strip()
        updates["VOICE_STT"] = "auto"
        updates["VOICE_TTS"] = "auto"
    if body.openai_api_key and body.openai_api_key.strip():
        updates["OPENAI_API_KEY"] = body.openai_api_key.strip()

    if updates:
        upsert_env_keys(updates)
        load_settings(reload_env=True)
        hub.reset_runtime_state()

    cognee_result: dict[str, Any] | None = None
    if body.cognee_service_url and body.cognee_api_key and body.cognee_service_url.strip() and body.cognee_api_key.strip():
        cognee_result = await memory_adapter.connect_cloud(
            body.cognee_service_url.strip(),
            body.cognee_api_key.strip(),
        )
        if body.seed_cognee:
            task = asyncio.create_task(seed_all_memory(reset_first=False))
            hub.coordinator.track_task(task)
            cognee_result["seeding_started"] = True

    status_summary = await get_live_apis_status(probe_live=True)
    if cognee_result is not None:
        status_summary["cognee_connect"] = cognee_result
    await hub.send_caption("⚡ Live API configuration updated & verified", "⚡ Live API configuration updated & verified")
    return status_summary


@app.post("/apis/test-voice")
async def test_persian_and_english_voice(lang: str = "en") -> dict[str, Any]:
    """Test natural conversational voice synthesis (cached on disk after first play -> 0 repeat credits!)."""
    if lang == "fa":
        await hub.speak(
            "سلام! صدای فارسی ریرا آماده و کش شده است.",
            lang="fa",
            english_caption="Hello! RiRA's Persian voice is live and cached.",
        )
    else:
        await hub.speak(
            "Hey there! I'm RiRA — your live Mac and cloud browser companion, ready whenever you are.",
            lang="en",
        )
    return {"ok": True, "quota": await voice_adapter.check_elevenlabs_quota()}


@app.post("/apis/tunnel/start")
async def start_public_demo_tunnel() -> dict[str, Any]:
    """Auto-start a `cloudflared` tunnel for `:8001` so H Cloud Browsers can reach `/shop` & `/admin2009`."""
    global _TUNNEL_PROC, _TUNNEL_URL, _TUNNEL_DRAIN_TASK
    if _TUNNEL_URL and _TUNNEL_PROC and _TUNNEL_PROC.returncode is None:
        return {"ok": True, "tunnel_url": _TUNNEL_URL, "reused": True}

    cf_bin = shutil.which("cloudflared")
    if not cf_bin:
        raise HTTPException(
            status_code=400,
            detail=(
                "`cloudflared` is not installed yet. Run `brew install cloudflared && cloudflared tunnel --url http://127.0.0.1:8001` "
                "(or `ssh -R 80:127.0.0.1:8001 nokey@localhost.run`) in a terminal and paste the https:// URL into DEMO_BASE_URL."
            ),
        )

    proc = await asyncio.create_subprocess_exec(
        cf_bin,
        "tunnel",
        "--url",
        demo_local_url(),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _TUNNEL_PROC = proc
    found_url: str | None = None

    async def _scan_stderr() -> str | None:
        assert proc.stderr is not None
        for _ in range(45):
            line_bytes = await proc.stderr.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8", errors="ignore")
            m = re.search(r"(https://[a-z0-9-]+\.trycloudflare\.com)", line)
            if m:
                return m.group(1)
        return None

    try:
        found_url = await asyncio.wait_for(_scan_stderr(), timeout=12.0)
    except asyncio.TimeoutError:
        found_url = None

    if not found_url:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        _TUNNEL_PROC = None
        raise HTTPException(status_code=504, detail="Timed out waiting for trycloudflare.com URL from cloudflared.")

    # Keep draining cloudflared's log pipe. If nobody reads it, the 64 KB pipe buffer fills up during the
    # demo, cloudflared blocks on write and the public tunnel (H's only way to the shop) freezes.
    async def _drain_tunnel_log() -> None:
        assert proc.stderr is not None
        while await proc.stderr.readline():
            pass

    _TUNNEL_DRAIN_TASK = asyncio.create_task(_drain_tunnel_log())

    _TUNNEL_URL = found_url
    upsert_env_keys({"DEMO_BASE_URL": found_url})
    load_settings(reload_env=True)
    return {"ok": True, "tunnel_url": found_url}


@app.get("/memory/status")
async def get_memory_status() -> dict[str, Any]:
    return {"ok": True, **memory_adapter.status()}


@app.post("/memory/connect-cloud")
async def connect_cognee_cloud(body: CogneeCloudConnectRequest) -> dict[str, Any]:
    """Connect RiRA directly to a Cognee Cloud tenant (`https://platform.cognee.ai/onboarding`) and optionally seed the graph."""
    try:
        conn = await memory_adapter.connect_cloud(body.service_url, body.api_key)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    seeded_in_bg = False
    if body.seed_now:
        task = asyncio.create_task(seed_all_memory(reset_first=False))
        hub.coordinator.track_task(task)
        seeded_in_bg = True
    await hub.send_caption(
        f"☁️ Connected to Cognee Cloud ({conn['service_url']})",
        f"☁️ Connected to Cognee Cloud ({conn['service_url']})",
    )
    return {**conn, "seeding_started": seeded_in_bg}


@app.post("/memory/query")
async def query_memory_graph(body: MemoryQueryRequest) -> dict[str, Any]:
    res = await memory_adapter.search(body.query, timeout_s=12.0)
    return {"ok": True, **res}


@app.get("/mcp/tools")
async def get_mcp_tools() -> dict[str, Any]:
    return {"ok": True, "tools": list_all_learned_tools()}


@app.post("/mcp/learn")
async def api_learn_mcp_tool(body: LearnMcpRequest) -> dict[str, Any]:
    doc = await discover_portal_as_mcp_tool(
        portal_url=body.portal_url,
        capability=body.capability,
        tool_name=body.tool_name,
        language="en",
    )
    return {"ok": True, "tool": doc}


@app.post("/mcp/run")
async def api_run_mcp_tool(body: RunMcpRequest) -> dict[str, Any]:
    await hub.set_state("working")
    res = await run_learned_portal_tool(body.tool_name, body.params, allow_delegate=False)
    await hub.set_state("success" if res.get("ok") else "idle")
    return {"ok": True, "result": res}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    if not _origin_allowed(ws.headers.get("origin")):
        await ws.close(code=1008)  # policy violation: a foreign web page must not approve confirms
        return
    await hub.connect(ws)
    try:
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")
            if mtype == "listening":
                await hub.set_state("listening" if msg.get("active") else hub.current_state)
            elif mtype == "confirm_reply":
                hub.coordinator.resolve_confirmation(msg.get("id"), bool(msg.get("approved")))
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        hub.disconnect(ws)


@app.post("/voice/turn")
async def voice_turn(
    audio: UploadFile = File(...),
    lang_hint: str | None = Form(default=None),
) -> dict[str, Any]:
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")

    # No hint -> STT auto-detects (Persian customer in Act 1, English developer in Act 2).
    effective_hint = lang_hint if lang_hint in ("en", "fa") else None

    try:
        transcript = await voice_adapter.transcribe(
            audio_bytes,
            mime_type=audio.content_type or "audio/webm",
            lang_hint=effective_hint,
        )
    except Exception as exc:
        logger.error("STT failed: %s", exc)
        if not hub.coordinator.has_pending_confirm():
            await hub.set_state("idle")
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not transcript:
        if not hub.coordinator.has_pending_confirm():
            await hub.set_state("idle")
        return {"ok": False, "transcript": ""}

    routed = await route_transcript(transcript)
    task = asyncio.create_task(_run_logged(routed, transcript, "voice"))
    hub.coordinator.track_task(task)
    return {"ok": True, "transcript": transcript, "routed": routed}


@app.post("/text/turn")
async def text_turn(body: TextTurnRequest, wait: bool = False) -> dict[str, Any]:
    """Run any Persian or English command on any real website or Mac screen (`?wait=true` awaits result)."""
    routed = await route_transcript(body.text, explicit_url=body.target_url)
    if wait:
        res = await _run_logged(routed, body.text, "text")
        return {"ok": True, "transcript": body.text, "routed": routed, "result": res}
    task = asyncio.create_task(_run_logged(routed, body.text, "text"))
    hub.coordinator.track_task(task)
    return {"ok": True, "transcript": body.text, "routed": routed}


@app.post("/confirm/{confirm_id}")
async def confirm_endpoint(confirm_id: str, body: ConfirmPayload) -> dict[str, Any]:
    resolved = hub.coordinator.resolve_confirmation(
        None if confirm_id == "latest" else confirm_id,
        body.approved,
    )
    if not resolved:
        return {"ok": False, "detail": "No pending confirmation found"}
    return {"ok": True, "confirm_id": resolved.confirm_id, "approved": body.approved}


@app.post("/steer")
async def steer_live_session(body: SteerRequest) -> dict[str, Any]:
    """Redirect an active H Cloud or Playwright session mid-run (Kickoff Slide 11)."""
    msg = body.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Empty steering message")
    res = await hub.coordinator.steer_active_session(msg, body.session_id)
    if res.get("ok"):
        await hub.send_caption(f"↪ Redirected mid-run: {msg}", f"↪ Redirected mid-run: {msg}")
    return res


@app.post("/stop")
async def emergency_stop() -> dict[str, Any]:
    """Esc key handler: cancels all active H / Playwright browser sessions & pending confirmations."""
    summary = await hub.coordinator.stop_all()
    await hub.send_session_view("close", None, "")
    await hub.set_state("idle")
    return {"ok": True, **summary}


async def perform_full_stage_reset() -> dict[str, Any]:
    cfg = load_settings(reload_env=True)
    await hub.coordinator.stop_all()
    hub.reset_runtime_state()
    desk_store.reset()

    # Reset the shop over localhost first: the public tunnel may be down or slow, and a reset that
    # silently skips the shop leaves Order #1042 green (already fixed) for the next run.
    shop_reset_ok = False
    async with httpx.AsyncClient(timeout=3.0) as http:
        for base in dict.fromkeys((demo_local_url(), cfg.demo_base_url)):
            try:
                r = await http.post(f"{base}/internal/reset")
                if r.status_code < 300:
                    shop_reset_ok = True
                    break
            except Exception as exc:
                logger.warning("Could not reach demo_app /internal/reset at %s: %s", base, exc)

    await hub.send_session_view("close", None, "")
    await hub.set_state("idle")
    await hub.broadcast({"type": "reset"})
    return {
        "ok": True,
        "shop_reset": shop_reset_ok,
        "tickets_seeded": len(desk_store.list_tickets()),
        "incidents_open": len(desk_store.list_incidents(only_open=True)),
    }


@app.post("/demo/reset")
async def demo_reset() -> dict[str, Any]:
    return await perform_full_stage_reset()


@app.post("/webhooks/incident")
async def incident_webhook(request: Request) -> dict[str, Any]:
    payload = await request.json()
    inc_data = payload.get("incident") or payload
    inc_record = {
        "id": inc_data.get("reference") or inc_data.get("id", "INC-LIVE"),
        "title": inc_data.get("name") or inc_data.get("title", "SEV-2 UI Freeze"),
        "severity": "SEV-2",
        "status": "open",
    }
    await trigger_on_incident(inc_record)
    return {"ok": True}


@app.get("/mock/desk", response_class=HTMLResponse)
async def mock_desk_ui() -> HTMLResponse:
    return HTMLResponse(DESK_HTML_PATH.read_text(encoding="utf-8"))


@app.get("/mock/desk/data")
async def mock_desk_data() -> dict[str, Any]:
    return {
        "tickets": desk_store.list_tickets(),
        "incidents": desk_store.list_incidents(),
    }


@app.post("/debug/live-view-preview")
async def debug_live_view_preview(seconds: float = 8.0) -> dict[str, Any]:
    """Open the left + right live-view windows on local demo pages (size / layout check), then close them."""
    cfg = load_settings()
    local = demo_local_url()

    async def _show() -> None:
        await hub.send_session_view("left", f"{local}/shop/orders/{cfg.default_order_id}", "Live view (left) — preview")
        await hub.send_session_view("right", f"{local}/admin2009", "Live view (right) — preview")
        await asyncio.sleep(max(2.0, min(seconds, 60.0)))
        await hub.send_session_view("close", None, "")

    hub.coordinator.track_task(asyncio.create_task(_show()))
    return {"ok": True, "seconds": seconds, "size": cfg.live_view_size}


@app.post("/debug/halo-preview")
async def debug_halo_preview(seconds: float = 6.0) -> dict[str, Any]:
    """Show the 'RiRA is driving your Mac' glow for a few seconds (rehearsal / screenshot), no H session."""
    async def _pulse() -> None:
        # Cycles the glow's three looks: driving (violet) → waiting for your OK (amber) → done (green flash).
        total = max(3.0, min(seconds, 30.0))
        await hub.set_state("desktop")
        await asyncio.sleep(total * 0.5)
        await hub.set_state("confirm")
        await asyncio.sleep(total * 0.3)
        await hub.set_state("desktop")
        await asyncio.sleep(total * 0.2)
        await hub.set_state("success")
        await asyncio.sleep(2.5)
        await hub.set_state("idle")

    hub.coordinator.track_task(asyncio.create_task(_pulse()))
    return {"ok": True, "seconds": seconds}


@app.post("/debug/{flow_name}")
async def debug_run_flow(flow_name: str, wait: bool = False) -> dict[str, Any]:
    async def _runner() -> Any:
        if flow_name == "customer":
            return await run_customer_task()
        if flow_name == "incident":
            inc = {
                "id": "INC-DBG",
                "title": "SEV-2: Update Address button frozen",
                "severity": "SEV-2",
                "status": "open",
                "ticket_count": 3,
            }
            await trigger_on_incident(inc)
            return inc
        if flow_name == "where-are-we":
            return await run_where_are_we()
        if flow_name == "unblock":
            return await run_unblock_orders()
        if flow_name == "discover":
            return await run_legacy_discover()
        if flow_name == "workstation-fix":
            return await run_workstation_code_fix()
        if flow_name == "seed-memory":
            return await seed_all_memory(reset_first=True)
        raise ValueError(f"Unknown debug flow: {flow_name}")

    if flow_name not in (
        "customer",
        "incident",
        "where-are-we",
        "unblock",
        "discover",
        "workstation-fix",
        "seed-memory",
    ):
        raise HTTPException(status_code=404, detail=f"Unknown flow '{flow_name}'")

    if wait:
        res = await _runner()
        return {"ok": True, "flow": flow_name, "result": res}

    task = asyncio.create_task(_runner())
    hub.coordinator.track_task(task)
    return {"ok": True, "flow": flow_name, "started_in_background": True}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "orchestrator.main:app",
        host=settings.orchestrator_host,
        port=settings.orchestrator_port,
        reload=False,
    )
