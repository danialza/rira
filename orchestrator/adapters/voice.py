"""4-Tier Natural Voice Adapter (English-First Conversational + Persian Bilingual):

TTS Cascade (all MP3 outputs SHA-256 disk-cached -> 0 repeat credits & <2ms stage playback!):
1. ElevenLabs Conversational (`Jessica` warm conversational voice + `eleven_v3_conversational` at 0.5x credit cost for EN, `eleven_v3` for FA, natural `voice_settings`)
2. OpenAI `gpt-4o-mini-tts` (`nova` conversational voice)
3. `edge-tts` Studio Neural Conversational (`en-US-AvaMultilingualNeural` / `fa-IR-DilaraNeural` — $0.00 FREE, immune to shared hackathon Wi-Fi / VPN Free-tier blocks!)
4. macOS `say` (`Flo` / `Daniel` WAV fallback for airplane-mode offline)

STT Cascade (accepts 16kHz WAV from Notch Avatar):
1. ElevenLabs `scribe_v1`
2. OpenAI `gpt-4o-transcribe` / `whisper-1`
3. Free Cloud Web Speech STT (`SpeechRecognition` on WAV — $0.00, works with zero API keys!)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from orchestrator.config import ROOT_DIR, load_settings

logger = logging.getLogger("rira.voice")

DEFAULT_FREE_SAFE_VOICE_EN = "cgSgspJ2msm6clMCkdW9"  # Premade "Jessica - Playful, Bright, Warm" (conversational)
DEFAULT_FREE_SAFE_VOICE_FA = "JBFqnCBsd6RMkjVDRZzb"  # Premade "George"
TTS_CACHE_DIR = ROOT_DIR / "orchestrator" / "tools" / "tts_cache"


def _has_persian_chars(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


class VoiceAdapter:
    def __init__(self) -> None:
        self._eleven_blocked_until: float = 0.0
        self._eleven_block_reason: str = ""

    def cache_stats(self) -> dict[str, Any]:
        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        clips = list(TTS_CACHE_DIR.glob("*.mp3"))
        return {
            "cached_clips": len(clips),
            "cache_dir": str(TTS_CACHE_DIR.relative_to(ROOT_DIR)),
        }

    def _note_eleven_response_block(self, status_code: int, body_text: str) -> None:
        if status_code in (401, 403) and "detected_unusual_activity" in body_text:
            # The Free-tier abuse flag stays on for hours: retrying every 90s only added a failed
            # round-trip before each line. Skip ElevenLabs for 30 min (Settings "Test voice" re-checks).
            self._eleven_blocked_until = time.monotonic() + 1800.0
            self._eleven_block_reason = (
                "ElevenLabs Free Tier IP guard active (VPN or shared hackathon venue Wi-Fi). "
                "Turn off VPN or redeem the 1-month Hackathon Creator voucher — using free Neural Ava voice ($0) seamlessly!"
            )

    async def check_elevenlabs_quota(self, api_key_override: str | None = None) -> dict[str, Any]:
        """Probe ElevenLabs API key, credit balance, and Free-tier shared-Wi-Fi/VPN status."""
        cfg = load_settings()
        key = (api_key_override or cfg.elevenlabs_api_key).strip()
        if not key:
            return {"configured": False, "ok": False, "active_engine": "edge-neural-free"}

        headers = {"xi-api-key": key}
        async with httpx.AsyncClient(timeout=10.0) as http:
            try:
                r = await http.get("https://api.elevenlabs.io/v1/user/subscription", headers=headers)
                if r.status_code == 200:
                    d = r.json()
                    used = int(d.get("character_count", 0))
                    limit = int(d.get("character_limit", 10000))
                    tier = d.get("tier", "free")
                    # Clear cooldown if user upgraded tier from free -> creator/starter!
                    if tier != "free":
                        self._eleven_blocked_until = 0.0
                        self._eleven_block_reason = ""
                    ip_guarded = time.monotonic() < self._eleven_blocked_until
                    return {
                        "configured": True,
                        "ok": True,
                        "tier": tier,
                        "credits_used": used,
                        "credits_limit": limit,
                        "credits_remaining": max(0, limit - used),
                        "ip_guarded": ip_guarded,
                        "active_engine": "edge-neural-free" if ip_guarded else "elevenlabs-conversational",
                        "note": self._eleven_block_reason if ip_guarded else None,
                        **self.cache_stats(),
                    }
                r_models = await http.get("https://api.elevenlabs.io/v1/models", headers=headers)
                if r_models.status_code == 200:
                    return {
                        "configured": True,
                        "ok": True,
                        "tier": "scoped-key",
                        "credits_used": None,
                        "credits_limit": 10000,
                        "credits_remaining": None,
                        "active_engine": "elevenlabs-conversational",
                        **self.cache_stats(),
                    }
                return {"configured": True, "ok": False, "error": f"HTTP {r.status_code}: {r.text[:160]}"}
            except Exception as exc:
                return {"configured": True, "ok": False, "error": str(exc)}

    async def transcribe(self, audio_bytes: bytes, mime_type: str = "audio/wav", lang_hint: str | None = None) -> str:
        cfg = load_settings()
        provider = cfg.voice_stt
        # Auto-detect the spoken language unless the client pins one. DEFAULT_VOICE_LANG only picks the
        # reply language: forcing `language_code=en` made Scribe/Whisper mangle Persian speech ("بله").
        effective_lang = lang_hint if lang_hint in ("en", "fa") else None

        # 1) ElevenLabs scribe_v1 (skipped immediately during cooldown if VPN/Wi-Fi Free-tier IP guard fired)
        use_eleven = (
            cfg.elevenlabs_api_key
            and time.monotonic() >= self._eleven_blocked_until
            and (provider in ("auto", "elevenlabs") or (provider == "openai" and not cfg.openai_api_key))
        )
        if use_eleven:
            try:
                return await self._stt_elevenlabs(audio_bytes, mime_type, effective_lang, cfg)
            except Exception as exc:
                logger.warning("ElevenLabs STT unavailable (%s), falling back", exc)

        # 2) OpenAI Whisper / gpt-4o-transcribe
        if cfg.openai_api_key and provider in ("auto", "openai", "elevenlabs"):
            try:
                return await self._stt_openai(audio_bytes, mime_type, effective_lang, cfg)
            except Exception as exc:
                logger.warning("OpenAI STT failed (%s), falling back", exc)

        # 3) Zero-Key Free WAV STT (`SpeechRecognition` — works out of the box when Notch Avatar sends WAV!)
        if "wav" in mime_type.lower() or audio_bytes[:4] == b"RIFF":
            try:
                free_lang = effective_lang or (cfg.default_voice_lang if cfg.default_voice_lang in ("en", "fa") else "en")
                text = await self._stt_free_wav(audio_bytes, free_lang)
                if text:
                    return text
            except Exception as exc:
                logger.warning("Free WAV STT fallback failed: %s", exc)

        raise RuntimeError(
            "Speech recognition unavailable (if on VPN/venue Wi-Fi with ElevenLabs Free tier, turn off VPN or redeem the Creator coupon)."
        )

    async def _stt_free_wav(self, wav_bytes: bytes, lang: str) -> str:
        def _recognize() -> str:
            import speech_recognition as sr  # type: ignore

            recognizer = sr.Recognizer()
            with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
                audio_data = recognizer.record(source)
            lang_code = "fa-IR" if lang == "fa" else "en-GB"
            return str(recognizer.recognize_google(audio_data, language=lang_code)).strip()

        return await asyncio.to_thread(_recognize)

    async def _stt_elevenlabs(
        self, audio_bytes: bytes, mime_type: str, lang_hint: str | None, cfg
    ) -> str:
        ext = "wav" if ("wav" in mime_type or audio_bytes[:4] == b"RIFF") else ("webm" if "webm" in mime_type else "mp3")
        data: dict[str, str] = {
            "model_id": cfg.eleven_stt_model or "scribe_v1",
            "tag_audio_events": "false",
        }
        if lang_hint in ("fa", "en"):
            data["language_code"] = lang_hint

        async with httpx.AsyncClient(timeout=25.0) as http:
            resp = await http.post(
                "https://api.elevenlabs.io/v1/speech-to-text",
                headers={"xi-api-key": cfg.elevenlabs_api_key},
                data=data,
                files={"file": (f"turn.{ext}", audio_bytes, mime_type)},
            )
            if resp.status_code >= 400:
                self._note_eleven_response_block(resp.status_code, resp.text)
            resp.raise_for_status()
            payload = resp.json()
            return (payload.get("text") or "").strip()

    async def _stt_openai(
        self, audio_bytes: bytes, mime_type: str, lang_hint: str | None, cfg
    ) -> str:
        ext = "webm" if "webm" in mime_type else ("wav" if "wav" in mime_type else "mp3")
        for model_name in ("gpt-4o-transcribe", "whisper-1"):
            data: dict[str, str] = {"model": model_name}
            if lang_hint in ("fa", "en"):
                data["language"] = lang_hint
            async with httpx.AsyncClient(timeout=30.0) as http:
                resp = await http.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                    data=data,
                    files={"file": (f"turn.{ext}", audio_bytes, mime_type)},
                )
                if resp.status_code < 400:
                    return (resp.json().get("text") or "").strip()
        resp.raise_for_status()
        return ""

    async def synthesize(
        self,
        text: str,
        *,
        lang: str = "en",
        english_fallback: str | None = None,
        engine: str | None = None,
        voice: str | None = None,
    ) -> str | None:
        """Synthesize speech and return a data:audio/...;base64,... URL for the Electron avatar.

        `engine` / `voice` override VOICE_TTS and the configured voice (used by the Settings preview).
        Order: the chosen engine first, then ElevenLabs -> OpenAI -> edge-tts -> macOS say as fallbacks.
        """
        cfg = load_settings()
        is_fa = lang == "fa" or _has_persian_chars(text)
        provider = (engine or cfg.voice_tts or "auto").lower()
        # An explicit ElevenLabs preview from Settings always re-checks, even inside the block window.
        eleven_ok = bool(cfg.elevenlabs_api_key) and (
            engine == "elevenlabs" or time.monotonic() >= self._eleven_blocked_until
        )

        # ElevenLabs is RiRA's voice. OpenAI TTS is used ONLY when explicitly chosen (VOICE_TTS=openai);
        # if ElevenLabs is unavailable the fallback is the free Microsoft neural voice, then macOS say.
        order: list[str] = []
        if provider in ("elevenlabs", "openai", "edge", "say"):
            order.append(provider)
        order += ["elevenlabs", "edge", "say"]
        for eng in dict.fromkeys(order):
            if provider == "say" and eng != "say":
                continue
            try:
                if eng == "elevenlabs" and eleven_ok:
                    return await self._tts_elevenlabs(text, is_fa=is_fa, cfg=cfg, voice_override=voice if provider == "elevenlabs" else None)
                if eng == "openai" and cfg.openai_api_key:
                    return await self._tts_openai(text, cfg=cfg, voice_override=voice if provider == "openai" else None)
                if eng == "edge":
                    return await self._tts_edge_neural(text, is_fa=is_fa, cfg=cfg, voice_override=voice if provider == "edge" else None)
                if eng == "say":
                    spoken_text = (english_fallback or text) if is_fa else text
                    return await self._tts_macos_say(spoken_text)
            except Exception as exc:
                logger.warning("%s TTS failed (%s), trying the next engine", eng, exc)
        return None

    async def _tts_elevenlabs(self, text: str, *, is_fa: bool, cfg, voice_override: str | None = None) -> str:
        clean_text = text.strip()
        voice_id = voice_override or (
            (cfg.eleven_voice_fa or DEFAULT_FREE_SAFE_VOICE_FA)
            if is_fa
            else (cfg.eleven_voice_en or DEFAULT_FREE_SAFE_VOICE_EN)
        )

        # Credit & Naturalness Optimization:
        # - English: `eleven_v3_conversational` (0.5 credits/char = HALF price + natural human dialogue prosody!)
        # - Persian: `eleven_v3` (required for Persian support)
        if is_fa:
            model_id = cfg.eleven_tts_model or "eleven_v3"
            if model_id in ("eleven_multilingual_v2", "eleven_flash_v2_5", "eleven_turbo_v2_5"):
                model_id = "eleven_v3"
        else:
            model_id = cfg.eleven_tts_model_en or "eleven_v3_conversational"

        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha256(f"11labs|{voice_id}|{model_id}|{clean_text}".encode("utf-8")).hexdigest()[:24]
        cache_file = TTS_CACHE_DIR / f"{cache_key}.mp3"
        if cache_file.exists() and cache_file.stat().st_size > 256:
            b64_cached = base64.b64encode(cache_file.read_bytes()).decode("ascii")
            return f"data:audio/mpeg;base64,{b64_cached}"

        # Tuned conversational voice_settings (warmer inflection & natural breathing, 0 extra credit cost)
        voice_settings = {
            "stability": 0.42,
            "similarity_boost": 0.78,
            "style": 0.18,
            "use_speaker_boost": True,
        }

        async with httpx.AsyncClient(timeout=25.0) as http:
            resp = await http.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                params={"output_format": "mp3_44100_128"},
                headers={
                    "xi-api-key": cfg.elevenlabs_api_key,
                    "Accept": "audio/mpeg",
                    "Content-Type": "application/json",
                },
                json={"text": clean_text, "model_id": model_id, "voice_settings": voice_settings},
            )
            if resp.status_code >= 400:
                self._note_eleven_response_block(resp.status_code, resp.text)
            if (
                resp.status_code in (400, 404, 422)
                and "detected_unusual_activity" not in resp.text
                and model_id != "eleven_flash_v2_5"
                and not is_fa
            ):
                resp = await http.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{DEFAULT_FREE_SAFE_VOICE_EN}",
                    params={"output_format": "mp3_44100_128"},
                    headers={
                        "xi-api-key": cfg.elevenlabs_api_key,
                        "Accept": "audio/mpeg",
                        "Content-Type": "application/json",
                    },
                    json={"text": clean_text, "model_id": "eleven_flash_v2_5", "voice_settings": voice_settings},
                )
            resp.raise_for_status()
            mp3_bytes = resp.content
            # A success means the account is usable again (e.g. Creator voucher applied): lift any block.
            self._eleven_blocked_until = 0.0
            self._eleven_block_reason = ""
            if len(mp3_bytes) > 256:
                cache_file.write_bytes(mp3_bytes)
            b64 = base64.b64encode(mp3_bytes).decode("ascii")
            return f"data:audio/mpeg;base64,{b64}"

    async def _tts_edge_neural(self, text: str, *, is_fa: bool, cfg, voice_override: str | None = None) -> str:
        """Studio-grade Microsoft Neural conversational TTS ($0.00 cost, SHA-256 cached, works on shared Wi-Fi)."""
        import edge_tts  # type: ignore

        clean_text = text.strip()
        voice_name = voice_override or (cfg.edge_voice_fa if is_fa else cfg.edge_voice_en)
        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha256(f"edge|{voice_name}|{clean_text}".encode("utf-8")).hexdigest()[:24]
        cache_file = TTS_CACHE_DIR / f"{cache_key}.mp3"
        if cache_file.exists() and cache_file.stat().st_size > 256:
            b64_cached = base64.b64encode(cache_file.read_bytes()).decode("ascii")
            return f"data:audio/mpeg;base64,{b64_cached}"

        comm = edge_tts.Communicate(clean_text, voice=voice_name, rate="+2%")
        chunks: list[bytes] = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        mp3_bytes = b"".join(chunks)
        if len(mp3_bytes) <= 256:
            raise RuntimeError("edge-tts returned empty audio stream")
        cache_file.write_bytes(mp3_bytes)
        b64 = base64.b64encode(mp3_bytes).decode("ascii")
        return f"data:audio/mpeg;base64,{b64}"

    async def _tts_openai(self, text: str, *, cfg, voice_override: str | None = None) -> str:
        """OpenAI gpt-4o-mini-tts with a steerable speaking style (`instructions`), disk-cached like the others."""
        clean_text = text.strip()
        model = cfg.openai_tts_model or "gpt-4o-mini-tts"
        voice = voice_override or cfg.openai_tts_voice or "marin"
        style = cfg.openai_tts_style if model.startswith("gpt-") else ""
        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha256(f"openai|{model}|{voice}|{style}|{clean_text}".encode("utf-8")).hexdigest()[:24]
        cache_file = TTS_CACHE_DIR / f"{cache_key}.mp3"
        if cache_file.exists() and cache_file.stat().st_size > 256:
            return "data:audio/mpeg;base64," + base64.b64encode(cache_file.read_bytes()).decode("ascii")

        body: dict[str, Any] = {"model": model, "voice": voice, "input": clean_text, "response_format": "mp3"}
        if style:
            body["instructions"] = style
        async with httpx.AsyncClient(timeout=30.0) as http:
            resp = await http.post(
                "https://api.openai.com/v1/audio/speech",
                headers={
                    "Authorization": f"Bearer {cfg.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
            resp.raise_for_status()
            mp3_bytes = resp.content
        if len(mp3_bytes) > 256:
            cache_file.write_bytes(mp3_bytes)
        return "data:audio/mpeg;base64," + base64.b64encode(mp3_bytes).decode("ascii")

    async def _tts_macos_say(self, text: str) -> str | None:
        if not shutil.which("say") or not shutil.which("afconvert"):
            return None

        def _render_wav() -> bytes | None:
            with tempfile.TemporaryDirectory() as tmpdir:
                aiff_path = Path(tmpdir) / "milo.aiff"
                wav_path = Path(tmpdir) / "milo.wav"
                import subprocess

                r1 = subprocess.run(
                    ["say", "-v", "Flo (English (US))", "-o", str(aiff_path), text],
                    capture_output=True,
                    timeout=15,
                )
                if r1.returncode != 0 or not aiff_path.exists():
                    r1 = subprocess.run(["say", "-o", str(aiff_path), text], capture_output=True, timeout=15)
                if r1.returncode != 0 or not aiff_path.exists():
                    return None
                r2 = subprocess.run(
                    ["afconvert", "-f", "WAVE", "-d", "LEI16@22050", str(aiff_path), str(wav_path)],
                    capture_output=True,
                    timeout=15,
                )
                if r2.returncode != 0 or not wav_path.exists():
                    return None
                return wav_path.read_bytes()

        try:
            wav_bytes = await asyncio.to_thread(_render_wav)
            if not wav_bytes:
                return None
            b64 = base64.b64encode(wav_bytes).decode("ascii")
            return f"data:audio/wav;base64,{b64}"
        except Exception as exc:
            logger.warning("macOS say fallback failed: %s", exc)
            return None


voice_adapter = VoiceAdapter()
