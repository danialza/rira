"""Tickets adapter: Zendesk REST API v2 + MiniDesk local stand-in."""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from orchestrator.adapters.base import image_mime
from orchestrator.config import load_settings
from orchestrator.mock_desk.store import desk_store

logger = logging.getLogger("milo.tickets")


class TicketsAdapter:
    async def create(
        self,
        *,
        order_id: str,
        customer_name: str,
        tag: str,
        title: str,
        steps: list[str],
        accessibility_issues: list[str],
        share_url: str | None = None,
        screenshot: bytes | None = None,
    ) -> dict[str, Any]:
        cfg = load_settings()
        local_id = desk_store.next_ticket_id()
        external_id: str | None = None

        if cfg.tickets == "zendesk" and cfg.zendesk_subdomain and cfg.zendesk_api_token:
            try:
                external_id = await self._create_zendesk_ticket(
                    cfg=cfg,
                    title=title,
                    tag=tag,
                    steps=steps,
                    accessibility_issues=accessibility_issues,
                    share_url=share_url,
                    screenshot=screenshot,
                )
                local_id = f"ZD-{external_id}"
            except Exception as exc:
                logger.warning("Zendesk create failed, falling back to MiniDesk: %s", exc)

        record = desk_store.insert_ticket(
            ticket_id=local_id,
            external_id=external_id,
            order_id=order_id,
            customer_name=customer_name,
            tag=tag,
            title=title,
            steps=steps,
            accessibility_issues=accessibility_issues,
            share_url=share_url,
            has_screenshot=bool(screenshot),
        )
        recent_count = desk_store.count_recent_tickets_by_tag(tag, cfg.incident_window_min)
        record["recent_tag_count"] = recent_count
        return record

    async def _create_zendesk_ticket(
        self,
        *,
        cfg,
        title: str,
        tag: str,
        steps: list[str],
        accessibility_issues: list[str],
        share_url: str | None,
        screenshot: bytes | None,
    ) -> str:
        base = f"https://{cfg.zendesk_subdomain}.zendesk.com/api/v2"
        auth = (f"{cfg.zendesk_email}/token", cfg.zendesk_api_token)
        upload_tokens: list[str] = []

        async with httpx.AsyncClient(timeout=20.0, auth=auth) as http:
            if screenshot:
                mime = image_mime(screenshot)
                ext = "jpg" if mime == "image/jpeg" else "png"
                up = await http.post(
                    f"{base}/uploads.json?filename=rira_frozen_ui_{uuid.uuid4().hex[:6]}.{ext}",
                    content=screenshot,
                    headers={"Content-Type": mime},
                )
                if up.status_code < 300:
                    tok = up.json().get("upload", {}).get("token")
                    if tok:
                        upload_tokens.append(tok)

            body_lines = [
                "Automated UI Bug Report captured live by RiRA (H Cloud Session):",
                "",
                "Steps Executed:",
                *[f"  {idx + 1}. {s}" for idx, s in enumerate(steps)],
            ]
            if accessibility_issues:
                body_lines.extend(["", "Accessibility Issues Detected:", *[f"  - {a}" for a in accessibility_issues]])
            if share_url:
                body_lines.extend(["", f"H Session Replay URL: {share_url}"])

            comment_obj: dict[str, Any] = {"body": "\n".join(body_lines)}
            if upload_tokens:
                comment_obj["uploads"] = upload_tokens

            resp = await http.post(
                f"{base}/tickets.json",
                json={
                    "ticket": {
                        "subject": title,
                        "tags": [tag, "rira-agent", "ui-freeze"],
                        "priority": "high",
                        "comment": comment_obj,
                    }
                },
            )
            resp.raise_for_status()
            return str(resp.json()["ticket"]["id"])

    async def solve_all_for_tag(self, tag: str, note: str) -> list[dict[str, Any]]:
        cfg = load_settings()
        tickets = desk_store.list_tickets()
        if cfg.tickets == "zendesk" and cfg.zendesk_subdomain and cfg.zendesk_api_token:
            base = f"https://{cfg.zendesk_subdomain}.zendesk.com/api/v2"
            auth = (f"{cfg.zendesk_email}/token", cfg.zendesk_api_token)
            async with httpx.AsyncClient(timeout=15.0, auth=auth) as http:
                for t in tickets:
                    ext = t.get("external_id")
                    if t.get("tag") == tag and ext and str(ext).isdigit():
                        try:
                            await http.put(
                                f"{base}/tickets/{ext}.json",
                                json={
                                    "ticket": {
                                        "status": "solved",
                                        "comment": {"body": note, "public": True},
                                    }
                                },
                            )
                        except Exception as exc:
                            logger.warning("Zendesk solve(%s) failed: %s", ext, exc)

        return desk_store.solve_tickets_by_tag_or_id(tag=tag, note=note)


tickets_adapter = TicketsAdapter()
