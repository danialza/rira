"""Settings + Activity API for the RiRA app window (Electron `renderer/app.html`).

Only whitelisted, non-secret switches are editable here; API keys stay in `.env` / RiRA Studio.
Every change is written to `.env` (comments kept) and applied immediately (hot reload).
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from orchestrator.activity import activity_log
from orchestrator.adapters import memory_adapter, voice_adapter
from orchestrator.adapters.incidents import incidents_adapter
from orchestrator.config import load_settings, upsert_env_keys

router = APIRouter()

OPENAI_VOICES = [
    ("marin", "Marin — newest, warm & natural (recommended)"),
    ("cedar", "Cedar — newest, calm & deep"),
    ("coral", "Coral — bright, friendly"),
    ("sage", "Sage — soft, thoughtful"),
    ("shimmer", "Shimmer — light, upbeat"),
    ("nova", "Nova — energetic"),
    ("alloy", "Alloy — neutral"),
    ("ash", "Ash — clear, confident"),
    ("ballad", "Ballad — expressive"),
    ("echo", "Echo — soft male"),
    ("fable", "Fable — storyteller"),
    ("onyx", "Onyx — deep male"),
    ("verse", "Verse — dynamic"),
]
EDGE_VOICES_EN = [
    ("en-US-AvaMultilingualNeural", "Ava (US) — warm, multilingual"),
    ("en-US-AndrewMultilingualNeural", "Andrew (US) — friendly, multilingual"),
    ("en-US-EmmaMultilingualNeural", "Emma (US) — cheerful, multilingual"),
    ("en-US-BrianMultilingualNeural", "Brian (US) — casual, multilingual"),
    ("en-GB-SoniaNeural", "Sonia (UK)"),
    ("en-GB-RyanNeural", "Ryan (UK)"),
]
EDGE_VOICES_FA = [
    ("fa-IR-DilaraNeural", "دلارا (زن)"),
    ("fa-IR-FaridNeural", "فرید (مرد)"),
]

# key -> definition rendered by the app window
SETTINGS_SCHEMA: list[dict[str, Any]] = [
    # ---- Voice (ElevenLabs first; OpenAI TTS is not used unless picked explicitly) ----
    {"key": "VOICE_TTS", "group": "voice", "label": "Voice engine", "type": "select",
     "options": [("elevenlabs", "ElevenLabs (RiRA's voice)"),
                 ("edge", "Free neural voice (Microsoft) — offline-safe backup"), ("say", "macOS say (offline)")],
     "help": "If ElevenLabs is unavailable, RiRA falls back to the free neural voice, then macOS say."},
    {"key": "ELEVEN_VOICE_EN", "group": "voice", "label": "ElevenLabs voice — English", "type": "select",
     "options": [], "dynamic": "eleven_voices", "preview": "elevenlabs"},
    {"key": "ELEVEN_TTS_MODEL_EN", "group": "voice", "label": "ElevenLabs model — English", "type": "select",
     "options": [("eleven_v3_conversational", "Eleven v3 Conversational — natural dialogue, half the credits"),
                 ("eleven_v3", "Eleven v3 — most expressive"),
                 ("eleven_flash_v2_5", "Flash v2.5 — lowest latency"),
                 ("eleven_multilingual_v2", "Multilingual v2 — stable")]},
    {"key": "ELEVEN_VOICE_FA", "group": "voice", "label": "ElevenLabs voice — Persian (eleven_v3)", "type": "select",
     "options": [], "dynamic": "eleven_voices", "preview": "elevenlabs", "preview_lang": "fa"},
    {"key": "EDGE_VOICE_EN", "group": "voice", "label": "Backup neural voice — English", "type": "select",
     "options": EDGE_VOICES_EN, "preview": "edge"},
    {"key": "EDGE_VOICE_FA", "group": "voice", "label": "Backup neural voice — Persian", "type": "select",
     "options": EDGE_VOICES_FA, "preview": "edge", "preview_lang": "fa"},
    {"key": "VOICE_AUTO_STOP", "group": "voice", "label": "Send when I stop talking", "type": "select",
     "options": [("on", "On — press ⌥ Space once, RiRA sends after a short pause"),
                 ("off", "Off — press ⌥ Space again to send")]},
    {"key": "VOICE_END_SILENCE_MS", "group": "voice", "label": "Pause that ends a sentence", "type": "select",
     "options": [("700", "Short — 0.7 s (snappy)"), ("1000", "Normal — 1.0 s"), ("1500", "Patient — 1.5 s (slow speakers)")]},
    {"key": "DEFAULT_VOICE_LANG", "group": "voice", "label": "Default reply language", "type": "select",
     "options": [("en", "English"), ("fa", "فارسی")],
     "help": "Speech recognition always auto-detects; this only sets the default reply language."},
    # ---- Mac control ----
    {"key": "MAC_CONTROL", "group": "mac", "label": "Let RiRA control this Mac", "type": "select",
     "options": [("on", "On — H holo-desktop drives mouse & keyboard"), ("off", "Off — never touch my Mac")]},
    {"key": "CURSOR_HALO", "group": "mac", "label": "Glow while RiRA is driving", "type": "select",
     "options": [("on", "On — violet glow around screen, active app & pointer"), ("off", "Off")]},
    {"key": "H_AGENT_DESKTOP", "group": "mac", "label": "H desktop agent", "type": "select",
     "options": [("rira-mac", "rira-mac — RiRA's custom agent (platform.hcompany.ai/agents)"),
                 ("h/holo-desktop", "h/holo-desktop — H's stock agent")]},
    # ---- Behaviour ----
    {"key": "AGENT_RUNNER", "group": "behaviour", "label": "Web agent runner", "type": "select",
     "options": [("auto", "Auto — H cloud browsers when the key is set"), ("h", "Always H"),
                 ("replay", "Replay — offline rehearsal, no H credits"), ("browser", "Local Chrome (Playwright)")]},
    {"key": "INCIDENTS", "group": "behaviour", "label": "Incidents", "type": "select",
     "options": [("auto", "Real — incident.io + Slack"), ("mock", "Local only (no Slack posts)")]},
    {"key": "LIVE_VIEW", "group": "behaviour", "label": "Live view windows", "type": "select",
     "options": [("window", "Show H live view windows"), ("off", "Hide")]},
    {"key": "LIVE_VIEW_SIZE", "group": "behaviour", "label": "Live view size", "type": "select",
     "options": [("large", "Large — about half the screen each (best on stage)"),
                 ("medium", "Medium — about a third of the screen"), ("small", "Small — 420×300 thumbnail")]},
    {"key": "MEMORY", "group": "behaviour", "label": "Memory", "type": "select",
     "options": [("cognee", "Cognee (Cloud when connected)"), ("simple", "Local JSON memory")]},
    {"key": "LLM_ROUTER_MODEL", "group": "behaviour", "label": "Understanding model", "type": "select",
     "options": [("gpt-5.4-mini", "gpt-5.4-mini — fast & accurate (~1s)"), ("gpt-5.4-nano", "gpt-5.4-nano — fastest"),
                 ("gpt-4.1-mini", "gpt-4.1-mini"), ("gpt-4o-mini", "gpt-4o-mini")]},
]
_SCHEMA_BY_KEY = {d["key"]: d for d in SETTINGS_SCHEMA}


def _current_values() -> dict[str, str]:
    cfg = load_settings()
    return {
        "VOICE_TTS": cfg.voice_tts if cfg.voice_tts in ("elevenlabs", "edge", "say") else "elevenlabs",
        "ELEVEN_VOICE_EN": cfg.eleven_voice_en,
        "ELEVEN_TTS_MODEL_EN": cfg.eleven_tts_model_en,
        "ELEVEN_VOICE_FA": cfg.eleven_voice_fa,
        "EDGE_VOICE_EN": cfg.edge_voice_en,
        "EDGE_VOICE_FA": cfg.edge_voice_fa,
        "VOICE_AUTO_STOP": cfg.voice_auto_stop,
        "VOICE_END_SILENCE_MS": str(cfg.voice_end_silence_ms),
        "DEFAULT_VOICE_LANG": cfg.default_voice_lang,
        "MAC_CONTROL": cfg.mac_control,
        "CURSOR_HALO": cfg.cursor_halo,
        "H_AGENT_DESKTOP": cfg.h_agent_desktop,
        "AGENT_RUNNER": cfg.agent_runner,
        "INCIDENTS": cfg.incidents,
        "LIVE_VIEW": cfg.live_view,
        "LIVE_VIEW_SIZE": cfg.live_view_size,
        "MEMORY": cfg.memory,
        "LLM_ROUTER_MODEL": cfg.llm_router_model,
    }


def _status() -> dict[str, Any]:
    cfg = load_settings()
    blocked_for = max(0.0, voice_adapter._eleven_blocked_until - time.monotonic())  # noqa: SLF001
    return {
        "h_company": bool(cfg.hai_api_key),
        "public_demo_url": not any(x in cfg.demo_base_url for x in ("127.0.0.1", "localhost")),
        "openai": bool(cfg.openai_api_key),
        "elevenlabs": bool(cfg.elevenlabs_api_key),
        "elevenlabs_blocked": blocked_for > 0,
        "memory": memory_adapter.status().get("mode"),
        "incidents": incidents_adapter.status().get("mode"),
    }


_ELEVEN_VOICES_CACHE: dict[str, Any] = {"ts": 0.0, "key": "", "items": []}
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9]{10,40}$")


async def _eleven_voice_options() -> list[tuple[str, str]]:
    """The voices on the user's ElevenLabs account (premade + their own), cached for 10 minutes."""
    cfg = load_settings()
    if not cfg.elevenlabs_api_key:
        return []
    cache = _ELEVEN_VOICES_CACHE
    if cache["items"] and cache["key"] == cfg.elevenlabs_api_key and time.time() - cache["ts"] < 600:
        return cache["items"]
    try:
        async with httpx.AsyncClient(timeout=8.0) as http:
            r = await http.get(
                "https://api.elevenlabs.io/v2/voices",
                headers={"xi-api-key": cfg.elevenlabs_api_key},
                params={"page_size": 100},
            )
            r.raise_for_status()
            items = []
            for v in r.json().get("voices", []):
                lab = v.get("labels") or {}
                extra = " · ".join(x for x in (lab.get("gender"), lab.get("accent")) if x)
                items.append((v["voice_id"], f"{v.get('name', v['voice_id'])}" + (f" ({extra})" if extra else "")))
        cache.update(ts=time.time(), key=cfg.elevenlabs_api_key, items=items)
        return items
    except Exception:
        return cache["items"]


async def _payload() -> dict[str, Any]:
    eleven = await _eleven_voice_options()
    values = _current_values()
    schema = []
    for d in SETTINGS_SCHEMA:
        opts = list(d.get("options", []))
        if d.get("dynamic") == "eleven_voices":
            opts = list(eleven)
            if values.get(d["key"]) and values[d["key"]] not in {v for v, _ in opts}:
                opts.insert(0, (values[d["key"]], f"Current ({values[d['key']]})"))
        schema.append({**d, "options": [{"value": v, "label": label} for v, label in opts]})
    return {"ok": True, "values": values, "schema": schema, "status": _status()}


class SettingsUpdate(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


class VoicePreview(BaseModel):
    engine: str = "openai"
    voice: str | None = None
    lang: str = "en"
    text: str | None = None


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    return await _payload()


@router.get("/settings/client")
async def get_client_settings() -> dict[str, Any]:
    """Tiny, network-free subset the Electron app polls (voice auto-stop, glow, demo links)."""
    from orchestrator.config import demo_local_url

    cfg = load_settings()
    local = demo_local_url()
    return {
        "VOICE_AUTO_STOP": cfg.voice_auto_stop,
        "VOICE_END_SILENCE_MS": cfg.voice_end_silence_ms,
        "CURSOR_HALO": cfg.cursor_halo,
        "LIVE_VIEW_SIZE": cfg.live_view_size,
        "links": {
            "order": f"{local}/shop/orders/{cfg.default_order_id}",
            "shop": f"{local}/shop",
            "admin": f"{local}/admin2009",
            "desk": f"http://{cfg.orchestrator_host}:{cfg.orchestrator_port}/mock/desk",
            "studio": f"http://{cfg.orchestrator_host}:{cfg.orchestrator_port}/console",
        },
    }


@router.post("/settings")
async def update_settings(body: SettingsUpdate) -> dict[str, Any]:
    updates: dict[str, str] = {}
    for key, raw in body.values.items():
        spec = _SCHEMA_BY_KEY.get(key)
        if spec is None:
            raise HTTPException(status_code=400, detail=f"'{key}' is not editable here")
        value = " ".join(str(raw).split())  # one line, no tabs/newlines
        if "#" in value:
            raise HTTPException(status_code=400, detail=f"'{key}': '#' is not allowed (starts a comment in .env)")
        if spec.get("dynamic") == "eleven_voices":
            if not _VOICE_ID_RE.match(value):
                raise HTTPException(status_code=400, detail=f"'{key}': not an ElevenLabs voice id")
        elif spec["type"] == "select" and value not in {v for v, _ in spec["options"]}:
            raise HTTPException(status_code=400, detail=f"'{key}': unsupported value '{value}'")
        if len(value) > int(spec.get("max", 120)):
            raise HTTPException(status_code=400, detail=f"'{key}': too long")
        updates[key] = value
    if updates:
        upsert_env_keys(updates)
        load_settings(reload_env=True)
    return await _payload()


@router.post("/settings/voice-preview")
async def voice_preview(body: VoicePreview) -> dict[str, Any]:
    """Play exactly the chosen engine + voice (no silent fallback), so the user hears what they picked."""
    cfg = load_settings()
    lang = "fa" if body.lang == "fa" else "en"
    is_fa = lang == "fa"
    text = (body.text or "").strip()[:200] or (
        "سلام! من ریرا هستم. این صدای جدید من است." if is_fa
        else "Hey! I'm RiRA. This is how I'll sound from now on — ready when you are."
    )
    voice = (body.voice or "").strip() or None
    try:
        if body.engine == "elevenlabs":
            if not cfg.elevenlabs_api_key:
                return {"ok": False, "error": "No ELEVENLABS_API_KEY in .env.", "status": _status()}
            audio = await voice_adapter._tts_elevenlabs(text, is_fa=is_fa, cfg=cfg, voice_override=voice)  # noqa: SLF001
        elif body.engine == "edge":
            audio = await voice_adapter._tts_edge_neural(text, is_fa=is_fa, cfg=cfg, voice_override=voice)  # noqa: SLF001
        elif body.engine == "say":
            audio = await voice_adapter._tts_macos_say(text)  # noqa: SLF001
        else:
            audio = await voice_adapter.synthesize(text, lang=lang)
    except Exception as exc:
        detail = str(getattr(getattr(exc, "response", None), "text", "") or exc)
        if "detected_unusual_activity" in detail:
            msg = ("ElevenLabs has disabled Free-tier access on this account (unusual activity: VPN / shared "
                   "venue Wi-Fi). Activate the hackathon Creator voucher (or any paid plan) on elevenlabs.io — "
                   "the same API key then works immediately.")
        else:
            msg = f"{type(exc).__name__}: {detail[:200]}"
        return {"ok": False, "error": msg, "status": _status()}
    return {"ok": bool(audio), "audio_url": audio, "status": _status()}


@router.get("/activity")
async def get_activity(limit: int = 100) -> dict[str, Any]:
    return {"ok": True, "items": activity_log.list(limit=max(1, min(limit, 200)))}


@router.delete("/activity")
async def clear_activity() -> dict[str, Any]:
    activity_log.clear()
    return {"ok": True}
