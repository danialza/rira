"""Vision & Intent LLM adapter: OpenAI (gpt-4o / gpt-4o-mini), AWS Bedrock, and deterministic offline fallback."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from typing import Any

import httpx

from orchestrator.adapters.base import image_mime
from orchestrator.config import load_settings

logger = logging.getLogger("milo.llm")


def _openai_sampling(model: str) -> dict[str, Any]:
    # GPT-5.x reasoning models reject `temperature`; "none" effort keeps classification ~1s.
    return {"reasoning_effort": "none"} if model.startswith("gpt-5") else {"temperature": 0.1}


class LLMAdapter:
    async def chat_json(
        self, system_prompt: str, user_prompt: str, model: str | None = None
    ) -> dict[str, Any] | None:
        cfg = load_settings()
        if cfg.llm == "openai" and cfg.openai_api_key:
            # `model` (e.g. the router's gpt-5.4-mini) first, then the configured fast model as a fallback.
            for candidate in dict.fromkeys(m for m in (model, cfg.llm_fast_model) if m):
                try:
                    async with httpx.AsyncClient(timeout=22.0) as http:
                        resp = await http.post(
                            "https://api.openai.com/v1/chat/completions",
                            headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                            json={
                                "model": candidate,
                                "response_format": {"type": "json_object"},
                                "messages": [
                                    {"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt},
                                ],
                                **_openai_sampling(candidate),
                            },
                        )
                        resp.raise_for_status()
                        content = resp.json()["choices"][0]["message"]["content"]
                        return json.loads(content)
                except Exception as exc:
                    logger.warning("OpenAI chat_json (%s) failed: %s", candidate, exc)

        if cfg.llm == "bedrock":
            try:
                txt = await self._bedrock_converse(system_prompt, user_prompt, image_png=None, cfg=cfg)
                m = re.search(r"\{.*\}", txt, re.DOTALL)
                if m:
                    return json.loads(m.group(0))
            except Exception as exc:
                logger.warning("Bedrock chat_json failed, using fallback: %s", exc)

        return None

    async def vision_answer(
        self, system_prompt: str, context_text: str, screenshot_png: bytes | None, max_tokens: int = 260
    ) -> str | None:
        cfg = load_settings()
        if cfg.llm == "openai" and cfg.openai_api_key:
            try:
                user_content: list[dict[str, Any]] = [{"type": "text", "text": context_text}]
                if screenshot_png:
                    b64 = base64.b64encode(screenshot_png).decode("ascii")
                    mime = image_mime(screenshot_png)
                    user_content.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "auto"},
                        }
                    )
                async with httpx.AsyncClient(timeout=28.0) as http:
                    resp = await http.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                        json={
                            "model": cfg.llm_model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_content},
                            ],
                            "temperature": 0.2,
                            "max_tokens": max_tokens,
                        },
                    )
                    resp.raise_for_status()
                    return resp.json()["choices"][0]["message"]["content"].strip()
            except Exception as exc:
                logger.warning("OpenAI vision_answer failed, using fallback: %s", exc)

        if cfg.llm == "bedrock":
            try:
                return await self._bedrock_converse(system_prompt, context_text, screenshot_png, cfg=cfg)
            except Exception as exc:
                logger.warning("Bedrock vision_answer failed, using fallback: %s", exc)

        return None

    async def vision_json(
        self, system_prompt: str, user_text: str, screenshot_png: bytes | None
    ) -> dict[str, Any] | None:
        cfg = load_settings()
        if cfg.llm == "openai" and cfg.openai_api_key:
            try:
                user_content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
                if screenshot_png:
                    b64 = base64.b64encode(screenshot_png).decode("ascii")
                    mime = image_mime(screenshot_png)
                    user_content.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "auto"},
                        }
                    )
                async with httpx.AsyncClient(timeout=30.0) as http:
                    resp = await http.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                        json={
                            "model": cfg.llm_model,
                            "response_format": {"type": "json_object"},
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_content},
                            ],
                            "temperature": 0.1,
                            "max_tokens": 500,
                        },
                    )
                    resp.raise_for_status()
                    raw = resp.json()["choices"][0]["message"]["content"]
                    return json.loads(raw)
            except Exception as exc:
                logger.warning("OpenAI vision_json failed: %s", exc)

        if cfg.llm == "bedrock":
            try:
                raw = await self._bedrock_converse(system_prompt, user_text, screenshot_png, cfg=cfg)
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    return json.loads(m.group(0))
            except Exception as exc:
                logger.warning("Bedrock vision_json failed: %s", exc)

        return None

    async def _bedrock_converse(
        self, system_prompt: str, user_text: str, image_png: bytes | None, *, cfg
    ) -> str:
        def _call() -> str:
            import boto3

            client = boto3.client("bedrock-runtime", region_name=cfg.aws_region)
            content: list[dict[str, Any]] = [{"text": user_text}]
            if image_png:
                fmt = "jpeg" if image_mime(image_png) == "image/jpeg" else "png"
                content.append({"image": {"format": fmt, "source": {"bytes": image_png}}})
            resp = client.converse(
                modelId=cfg.bedrock_model_id,
                system=[{"text": system_prompt}],
                messages=[{"role": "user", "content": content}],
                inferenceConfig={"maxTokens": 300, "temperature": 0.2},
            )
            blocks = resp["output"]["message"]["content"]
            return " ".join(b.get("text", "") for b in blocks).strip()

        return await asyncio.to_thread(_call)


llm_adapter = LLMAdapter()
