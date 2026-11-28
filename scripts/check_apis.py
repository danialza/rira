#!/usr/bin/env python3
"""Morning 10-second preflight checker for RiRA APIs, SDK signatures, and macOS permissions.

Usage: python scripts/check_apis.py [--live]   (--live calls H `list_agents`; no session, no tokens)
"""

from __future__ import annotations

import inspect
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orchestrator.config import load_settings  # noqa: E402


def badge(ok: bool, warn: bool = False) -> str:
    if ok:
        return "✅ PASS"
    return "⚠️ WARN" if warn else "❌ FAIL"


def main() -> int:
    cfg = load_settings(reload_env=True)
    print("\n=== RiRA Morning Preflight & API Readiness Check ===\n")
    print(
        f"Active Switches: AGENT_RUNNER={cfg.agent_runner} (H_MAX_CONCURRENT={cfg.h_max_concurrent}) | "
        f"VOICE_STT={cfg.voice_stt} | VOICE_TTS={cfg.voice_tts} | MEMORY={cfg.memory} | "
        f"TICKETS={cfg.tickets} | INCIDENTS={cfg.incidents} | LLM={cfg.llm}\n"
    )

    # 1) H Agents SDK & Public URL Check
    try:
        import hai_agents  # type: ignore

        client_cls = getattr(hai_agents, "Client", None)
        sig_str = (
            str(inspect.signature(client_cls.start_session))
            if client_cls and hasattr(client_cls, "start_session")
            else "start_session not found"
        )
        print(f"{badge(True)} hai-agents SDK installed — start_session{sig_str}")
    except ImportError:
        print(
            f"{badge(False, warn=cfg.agent_runner != 'h')} hai-agents SDK not installed yet "
            "(OK for AGENT_RUNNER=replay; run `pip install hai-agents` before switching to `h`)."
        )

    uses_h = cfg.agent_runner == "h" or (cfg.agent_runner == "auto" and bool(cfg.hai_api_key))
    if uses_h:
        print(f"{badge(bool(cfg.hai_api_key))} HAI_API_KEY configured: {bool(cfg.hai_api_key)}")
        is_local = any(h in cfg.demo_base_url for h in ("127.0.0.1", "localhost"))
        print(
            f"{badge(not is_local)} DEMO_BASE_URL={cfg.demo_base_url} "
            + ("(MUST be public tunnel URL for H cloud browsers!)" if is_local else "(Public URL ready)")
        )
        if not is_local:
            try:
                import httpx

                r = httpx.get(f"{cfg.demo_base_url}/health", timeout=6.0)
                print(f"{badge(r.status_code == 200)} Public demo app reachable: {cfg.demo_base_url}/health -> {r.status_code}")
            except Exception as exc:
                print(f"{badge(False)} Public demo app NOT reachable ({exc}) — is cloudflared running?")

    if "--live" in sys.argv and cfg.hai_api_key:
        # Cheap key check: lists agents, starts NO session, spends no tokens.
        try:
            from orchestrator.adapters.runner_h import list_agents_blocking

            names = list_agents_blocking()
            print(f"{badge(True)} H API key works — {len(names)} agents visible")
            for wanted in (cfg.h_agent_visual, cfg.h_agent_text):
                print(f"{badge(wanted in names, warn=True)}   agent '{wanted}' listed: {wanted in names}")
        except Exception as exc:
            print(f"{badge(False)} H API live check failed: {type(exc).__name__}: {exc}")

    # 2) ElevenLabs 10,000-Credit Guard & Persian Model Check
    if cfg.elevenlabs_api_key or cfg.voice_tts in ("auto", "elevenlabs") or cfg.voice_stt in ("auto", "elevenlabs"):
        print(
            f"{badge(bool(cfg.elevenlabs_api_key), warn=cfg.voice_tts == 'auto')} ELEVENLABS_API_KEY configured: {bool(cfg.elevenlabs_api_key)}"
        )
        persian_ok = cfg.eleven_tts_model == "eleven_v3"
        print(
            f"{badge(persian_ok)} ELEVEN_TTS_MODEL={cfg.eleven_tts_model} (FA) | ELEVEN_TTS_MODEL_EN={cfg.eleven_tts_model_en} (0.5x credit EN)"
        )
        if "--live" in sys.argv and cfg.elevenlabs_api_key:
            import asyncio
            from orchestrator.adapters.voice import voice_adapter

            q = asyncio.run(voice_adapter.check_elevenlabs_quota())
            rem = q.get("credits_remaining")
            lim = q.get("credits_limit")
            print(
                f"{badge(bool(q.get('ok')))} ElevenLabs live check: "
                + (
                    f"{rem:,} / {lim:,} credits remaining ({q.get('tier')}) · {q.get('cached_clips', 0)} cached clips"
                    if rem is not None
                    else str(q.get("note") or q.get("error"))
                )
            )

    # 3) Cognee Cloud / Local Cognee & OpenAI
    has_cognee_cloud = bool(cfg.cognee_service_url and cfg.cognee_api_key)
    print(
        f"{badge(has_cognee_cloud, warn=True)} Cognee Cloud configured: {has_cognee_cloud} "
        + (
            f"({cfg.cognee_service_url}, dataset={cfg.cognee_dataset})"
            if has_cognee_cloud
            else "(Claim free tokens at https://platform.cognee.ai/onboarding or connect via /console!)"
        )
    )
    if "--live" in sys.argv and has_cognee_cloud:
        try:
            import httpx

            r_cog = httpx.get(
                f"{cfg.cognee_service_url.rstrip('/')}/api/v1/datasets",
                headers={"X-Api-Key": cfg.cognee_api_key},
                follow_redirects=True,
                timeout=8.0,
            )
            print(f"{badge(r_cog.status_code == 200)} Cognee Cloud X-Api-Key auth probe -> HTTP {r_cog.status_code}")
        except Exception as exc:
            print(f"{badge(False)} Cognee Cloud live probe failed: {exc}")

    has_llm_key = bool(cfg.openai_api_key and cfg.llm_api_key)
    print(
        f"{badge(has_llm_key, warn=(cfg.llm == 'mock' or has_cognee_cloud))} OPENAI_API_KEY & LLM_API_KEY synced: {has_llm_key}"
    )
    if cfg.memory == "cognee" or has_cognee_cloud:
        try:
            import cognee  # type: ignore  # noqa: F401

            print(f"{badge(True)} cognee package installed")
        except ImportError:
            print(f"{badge(False)} MEMORY=cognee but `cognee` is not installed (will auto-fallback to SimpleMemory)")

    # 4) incident.io HTTP Alert Source / API check
    has_inc_alert = bool(cfg.incidentio_alert_url and cfg.incidentio_alert_token)
    has_inc_api = bool(cfg.incidentio_api_key)
    print(
        f"{badge(has_inc_alert or has_inc_api, warn=True)} incident.io configured: {has_inc_alert or has_inc_api} "
        + ("(HTTP Alert Source v2 -> Slack active!)" if has_inc_alert else ("(REST API v2)" if has_inc_api else "(using MiniIncident stand-in)"))
    )

    # 5) macOS screencapture check
    snap = Path("/tmp/rira_preflight_check.png")
    try:
        r = subprocess.run(["screencapture", "-x", str(snap)], capture_output=True, timeout=5)
        ok_snap = r.returncode == 0 and snap.exists() and snap.stat().st_size > 5000
        size_kb = round(snap.stat().st_size / 1024, 1) if snap.exists() else 0
        print(
            f"{badge(ok_snap, warn=True)} macOS screencapture ({size_kb} KB) — "
            "Verify VS Code window (not blank wallpaper) is visible in /tmp/rira_preflight_check.png!"
        )
    except Exception as exc:
        print(f"{badge(False, warn=True)} screencapture test skipped/failed: {exc}")

    print("\nPreflight check complete.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
