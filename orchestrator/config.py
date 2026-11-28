"""Centralized configuration loader reading .env and preparing SDK environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # Graceful fallback before venv install
    def load_dotenv(dotenv_path=None, override: bool = False) -> bool:  # type: ignore[misc]
        if dotenv_path and Path(dotenv_path).exists():
            for raw_line in Path(dotenv_path).read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                val = v.split("#", 1)[0].strip().strip("'\"")
                if override or k.strip() not in os.environ:
                    os.environ[k.strip()] = val
            return True
        return False

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"

# Variables set in the shell before launch (e.g. `AGENT_RUNNER=replay ./scripts/start_all.sh` as the stage
# emergency fallback) must keep winning over `.env` — also across Cmd+Shift+R hot reloads.
_SHELL_ENV_KEYS: frozenset[str] = frozenset(os.environ)
# Keys that currently come from `.env` (so a key deleted from `.env` disappears on the next hot reload).
_FILE_ENV_KEYS: set[str] = set()

# Cognee loads the nearest `.env` with override=True on import, which silently undid shell overrides
# and hot-reload changes. Point it at an empty file instead; this module already loaded `.env`, and
# memory.py pushes Cognee's keys/models explicitly through `cognee.config`.
if not os.environ.get("COGNEE_ENV_FILE"):
    try:
        _cognee_empty_env = ROOT_DIR / ".cognee_system" / "no-dotenv-reload.env"
        _cognee_empty_env.parent.mkdir(parents=True, exist_ok=True)
        _cognee_empty_env.touch(exist_ok=True)
        os.environ["COGNEE_ENV_FILE"] = str(_cognee_empty_env)
    except OSError:
        pass


def _apply_env_file() -> None:
    """Load `.env` into os.environ: file beats previously loaded file values, never beats shell variables."""
    vals = _read_explicit_env_file_keys()
    try:
        from dotenv import dotenv_values

        vals = {k: (v or "") for k, v in dotenv_values(ENV_PATH).items()} if ENV_PATH.exists() else {}
    except ImportError:
        pass
    for k in list(_FILE_ENV_KEYS):
        if k not in vals and k not in _SHELL_ENV_KEYS:
            os.environ.pop(k, None)
    _FILE_ENV_KEYS.clear()
    for k, v in vals.items():
        if k in _SHELL_ENV_KEYS:
            continue
        os.environ[k] = v
        _FILE_ENV_KEYS.add(k)


def _read_explicit_env_file_keys() -> dict[str, str]:
    """Return non-commented key=value pairs defined in .env file on disk."""
    out: dict[str, str] = {}
    if not ENV_PATH.exists():
        return out
    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.split("#", 1)[0].strip().strip("'\"")
    return out


def upsert_env_keys(updates: dict[str, str]) -> None:
    """Safely update or append key=value entries in `.env` and `os.environ` without losing comments."""
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in remaining:
                new_lines.append(f"{k}={remaining.pop(k)}")
                continue
        new_lines.append(line)
    for k, v in remaining.items():
        new_lines.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    for k, v in updates.items():
        os.environ[k] = v


def _is_explicit(key: str) -> bool:
    return key in _SHELL_ENV_KEYS or key in _FILE_ENV_KEYS


def _sync_sdk_env(from_reload: bool = False) -> None:
    """Keep OPENAI_API_KEY <-> LLM_API_KEY (Cognee) in sync; derived copies follow their source on reload."""
    del from_reload  # explicit-vs-derived is tracked by _SHELL_ENV_KEYS / _FILE_ENV_KEYS now
    openai_key = os.getenv("OPENAI_API_KEY", "").strip() if _is_explicit("OPENAI_API_KEY") else ""
    llm_key = os.getenv("LLM_API_KEY", "").strip() if _is_explicit("LLM_API_KEY") else ""

    if not llm_key:
        if openai_key:
            os.environ["LLM_API_KEY"] = openai_key
        else:
            os.environ.pop("LLM_API_KEY", None)
    if not openai_key:
        if llm_key:
            os.environ["OPENAI_API_KEY"] = llm_key
        elif not _is_explicit("OPENAI_API_KEY"):
            os.environ.pop("OPENAI_API_KEY", None)


_apply_env_file()
_sync_sdk_env()


@dataclass
class Settings:
    # Provider switches
    agent_runner: str = "auto"         # auto | h | browser | replay
    voice_stt: str = "auto"            # auto | elevenlabs | openai | mock
    voice_tts: str = "auto"            # auto | elevenlabs | openai | say
    memory: str = "simple"             # cognee | simple
    tickets: str = "mock"              # zendesk | mock
    incidents: str = "auto"            # auto | incidentio | mock
    llm: str = "openai"                # openai | bedrock | mock
    live_view: str = "window"          # window | embed | off
    live_view_size: str = "large"      # small (420x300) | medium (~36% width) | large (~46% width)
    panel_auth: str = "token"          # vault | token
    ghost_cursor: str = "off"          # on | off

    # Server ports & real workspace context
    orchestrator_host: str = "127.0.0.1"
    orchestrator_port: int = 8000
    demo_base_url: str = "http://127.0.0.1:8001"
    workspace_repo_path: str = ""      # optional path to developer's real local Git repo
    browser_headless: bool = False     # False = show real Chrome window acting live when runner=browser

    # H Company
    hai_api_key: str = ""
    hai_api_base_url: str = ""         # optional: defaults to EU (agp.eu.hcompany.ai) with auto-failover to US on 403
    h_max_concurrent: int = 3          # Kickoff Slide 18: 3 parallel sessions by default (mentors raise to 10+)
    h_vault_id: str = ""
    h_agent_visual: str = "h/web-surfer-pro"
    h_agent_text: str = "h/web-surfer-flash"
    h_agent_desktop: str = "h/holo-desktop"  # H's own agent for THIS Mac (host=user_device, local bridge)

    # ElevenLabs & Natural Neural Voice (English-first conversational default!)
    default_voice_lang: str = "en"     # en | fa | auto
    elevenlabs_api_key: str = ""
    eleven_stt_model: str = "scribe_v1"
    eleven_tts_model: str = "eleven_v3"
    eleven_tts_model_en: str = "eleven_v3_conversational"  # 0.5 credits/char conversational model!
    eleven_voice_fa: str = "JBFqnCBsd6RMkjVDRZzb"
    eleven_voice_en: str = "cgSgspJ2msm6clMCkdW9"          # Jessica — Playful, Bright, Warm (conversational)
    edge_voice_en: str = "en-US-AvaMultilingualNeural"     # Free studio-grade neural conversational fallback
    edge_voice_fa: str = "fa-IR-DilaraNeural"
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "marin"        # newest natural OpenAI voices: marin, cedar
    openai_tts_style: str = (
        "Warm, friendly and natural, like a helpful friend sitting next to you. Relaxed conversational pace, "
        "light smile in the voice, clear pronunciation. Never robotic."
    )

    # RiRA app behaviour
    mac_control: str = "on"                # on | off — let RiRA drive this Mac (H holo-desktop)
    cursor_halo: str = "on"                # on | off — violet glow around screen, active app and pointer
    voice_auto_stop: str = "on"            # on | off — send the voice turn by itself when the user pauses
    voice_end_silence_ms: int = 1000       # pause length that ends a sentence

    # OpenAI / Cognee Cloud & Local / Bedrock
    cognee_api_key: str = ""
    cognee_service_url: str = ""
    cognee_dataset: str = "rira_memory"
    openai_api_key: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o"
    llm_fast_model: str = "gpt-4o-mini"
    llm_router_model: str = "gpt-5.4-mini"  # intent router: 5/5 correct at ~1.0s vs ~2.1s for gpt-4o-mini
    aws_region: str = "eu-west-2"
    bedrock_model_id: str = "anthropic.claude-3-5-sonnet-20241022-v2:0"

    # Zendesk
    zendesk_subdomain: str = ""
    zendesk_email: str = ""
    zendesk_api_token: str = ""

    # incident.io (REST API v2 OR Basic-plan HTTP Alert Events v2 webhook!)
    incidentio_api_key: str = ""
    incidentio_severity_id: str = ""
    incidentio_mode: str = "standard"
    incidentio_alert_url: str = ""
    incidentio_alert_token: str = ""

    # Demo panel & incident rules
    panel_demo_login_token: str = "milo-demo-admin-token-2026"
    panel_admin_user: str = "admin"
    panel_admin_pass: str = "admin2009"
    incident_threshold: int = 3
    incident_window_min: int = 30
    default_customer_id: str = "sara"
    default_order_id: str = "1042"


def demo_local_url() -> str:
    """Server-to-server URL of demo_app on this Mac (reset / state checks must not depend on the public tunnel)."""
    host = os.getenv("DEMO_APP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    port = os.getenv("DEMO_APP_PORT", "8001").strip() or "8001"
    return f"http://{host}:{port}"


def load_settings(reload_env: bool = False) -> Settings:
    if reload_env:
        _apply_env_file()
    _sync_sdk_env(from_reload=reload_env)
    return Settings(
        agent_runner=os.getenv("AGENT_RUNNER", "auto").strip().lower(),
        voice_stt=os.getenv("VOICE_STT", "auto").strip().lower(),
        voice_tts=os.getenv("VOICE_TTS", "auto").strip().lower(),
        memory=os.getenv("MEMORY", "simple").strip().lower(),
        tickets=os.getenv("TICKETS", "mock").strip().lower(),
        incidents=os.getenv("INCIDENTS", "auto").strip().lower(),
        llm=os.getenv("LLM", "openai").strip().lower(),
        live_view=os.getenv("LIVE_VIEW", "window").strip().lower(),
        live_view_size=os.getenv("LIVE_VIEW_SIZE", "large").strip().lower() or "large",
        panel_auth=os.getenv("PANEL_AUTH", "token").strip().lower(),
        ghost_cursor=os.getenv("GHOST_CURSOR", "off").strip().lower(),
        orchestrator_host=os.getenv("ORCHESTRATOR_HOST", "127.0.0.1").strip(),
        orchestrator_port=int(os.getenv("ORCHESTRATOR_PORT", "8000")),
        demo_base_url=os.getenv("DEMO_BASE_URL", "http://127.0.0.1:8001").strip().rstrip("/"),
        workspace_repo_path=os.getenv("WORKSPACE_REPO_PATH", "").strip(),
        browser_headless=os.getenv("BROWSER_HEADLESS", "false").strip().lower() in ("1", "true", "yes"),
        hai_api_key=os.getenv("HAI_API_KEY", "").strip(),
        hai_api_base_url=os.getenv("HAI_API_BASE_URL", "").strip(),
        h_max_concurrent=max(1, int(os.getenv("H_MAX_CONCURRENT", "3"))),
        h_vault_id=os.getenv("H_VAULT_ID", "").strip(),
        h_agent_visual=os.getenv("H_AGENT_VISUAL", "h/web-surfer-pro").strip(),
        h_agent_text=os.getenv("H_AGENT_TEXT", "h/web-surfer-flash").strip(),
        h_agent_desktop=os.getenv("H_AGENT_DESKTOP", "h/holo-desktop").strip() or "h/holo-desktop",
        default_voice_lang=os.getenv("DEFAULT_VOICE_LANG", "en").strip().lower() or "en",
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
        eleven_stt_model=os.getenv("ELEVEN_STT_MODEL", "scribe_v1").strip(),
        eleven_tts_model=os.getenv("ELEVEN_TTS_MODEL", "eleven_v3").strip(),
        eleven_tts_model_en=os.getenv("ELEVEN_TTS_MODEL_EN", "eleven_v3_conversational").strip() or "eleven_v3_conversational",
        eleven_voice_fa=os.getenv("ELEVEN_VOICE_FA", "JBFqnCBsd6RMkjVDRZzb").strip() or "JBFqnCBsd6RMkjVDRZzb",
        eleven_voice_en=os.getenv("ELEVEN_VOICE_EN", "cgSgspJ2msm6clMCkdW9").strip() or "cgSgspJ2msm6clMCkdW9",
        edge_voice_en=os.getenv("EDGE_VOICE_EN", "en-US-AvaMultilingualNeural").strip() or "en-US-AvaMultilingualNeural",
        edge_voice_fa=os.getenv("EDGE_VOICE_FA", "fa-IR-DilaraNeural").strip() or "fa-IR-DilaraNeural",
        openai_tts_model=os.getenv("OPENAI_TTS_MODEL", "gpt-4o-mini-tts").strip() or "gpt-4o-mini-tts",
        openai_tts_voice=os.getenv("OPENAI_TTS_VOICE", "marin").strip() or "marin",
        openai_tts_style=os.getenv("OPENAI_TTS_STYLE", "").strip() or Settings.openai_tts_style,
        mac_control=os.getenv("MAC_CONTROL", "on").strip().lower() or "on",
        cursor_halo=os.getenv("CURSOR_HALO", "on").strip().lower() or "on",
        voice_auto_stop=os.getenv("VOICE_AUTO_STOP", "on").strip().lower() or "on",
        voice_end_silence_ms=int(os.getenv("VOICE_END_SILENCE_MS", "1000").strip() or "1000"),
        cognee_api_key=os.getenv("COGNEE_API_KEY", "").strip(),
        cognee_service_url=os.getenv("COGNEE_SERVICE_URL", "").strip().rstrip("/"),
        cognee_dataset=os.getenv("COGNEE_DATASET", "rira_memory").strip() or "rira_memory",
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        llm_api_key=(os.getenv("LLM_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o").strip(),
        llm_fast_model=os.getenv("LLM_FAST_MODEL", "gpt-4o-mini").strip(),
        llm_router_model=os.getenv("LLM_ROUTER_MODEL", "gpt-5.4-mini").strip() or "gpt-5.4-mini",
        aws_region=os.getenv("AWS_REGION", "eu-west-2").strip(),
        bedrock_model_id=os.getenv(
            "BEDROCK_MODEL_ID", "anthropic.claude-3-5-sonnet-20241022-v2:0"
        ).strip(),
        zendesk_subdomain=os.getenv("ZENDESK_SUBDOMAIN", "").strip(),
        zendesk_email=os.getenv("ZENDESK_EMAIL", "").strip(),
        zendesk_api_token=os.getenv("ZENDESK_API_TOKEN", "").strip(),
        incidentio_api_key=os.getenv("INCIDENTIO_API_KEY", "").strip(),
        incidentio_severity_id=os.getenv("INCIDENTIO_SEVERITY_ID", "").strip(),
        incidentio_mode=os.getenv("INCIDENTIO_MODE", "standard").strip(),
        incidentio_alert_url=os.getenv("INCIDENTIO_ALERT_URL", "").strip(),
        incidentio_alert_token=os.getenv("INCIDENTIO_ALERT_TOKEN", "").strip(),
        panel_demo_login_token=os.getenv(
            "PANEL_DEMO_LOGIN_TOKEN", "milo-demo-admin-token-2026"
        ).strip(),
        panel_admin_user=os.getenv("PANEL_ADMIN_USER", "admin").strip(),
        panel_admin_pass=os.getenv("PANEL_ADMIN_PASS", "admin2009").strip(),
        incident_threshold=int(os.getenv("INCIDENT_THRESHOLD", "3")),
        incident_window_min=int(os.getenv("INCIDENT_WINDOW_MIN", "30")),
        default_customer_id=os.getenv("DEFAULT_CUSTOMER_ID", "sara").strip(),
        default_order_id=os.getenv("DEFAULT_ORDER_ID", "1042").strip(),
    )


settings = load_settings()
