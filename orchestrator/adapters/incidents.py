"""Incidents adapter:
1. incident.io HTTP Alert Events API v2 (`POST /v2/alert_events/http/{source_id}` — works on Free Basic & all plans, auto-creates Slack incident channels via Alert Route and resolves via deduplication_key!)
2. incident.io Organization REST API v2 (`INCIDENTIO_API_KEY` on Team/Pro plans)
3. MiniIncident local stand-in (`/mock/desk` always synced in parallel!)
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from orchestrator.config import load_settings
from orchestrator.mock_desk.store import desk_store

logger = logging.getLogger("rira.incidents")


class IncidentsAdapter:
    def status(self) -> dict[str, Any]:
        cfg = load_settings()
        if cfg.incidents != "mock" and cfg.incidentio_alert_url and cfg.incidentio_alert_token:
            return {
                "mode": "incidentio_alert_webhook",
                "configured": True,
                "alert_url": cfg.incidentio_alert_url,
                "dashboard_url": "https://app.incident.io/riraglobal/dashboard",
            }
        if cfg.incidents != "mock" and cfg.incidentio_api_key:
            return {
                "mode": "incidentio_api",
                "configured": True,
                "dashboard_url": "https://app.incident.io/riraglobal/dashboard",
            }
        return {"mode": "mock", "configured": False}

    async def declare(
        self,
        *,
        title: str,
        tag: str,
        summary: str,
        ticket_count: int,
        severity: str = "SEV-2",
        share_url: str | None = None,
        commit_hint: str | None = "0bab676 (OrderSettings.tsx)",
    ) -> dict[str, Any]:
        cfg = load_settings()
        local_id = f"INC-{uuid.uuid4().hex[:4].upper()}"
        external_id: str | None = None

        # Path 1: incident.io HTTP Alert Events v2 (works on Free Basic plan -> auto-creates Slack incident!)
        if cfg.incidents in ("auto", "incidentio") and cfg.incidentio_alert_url and cfg.incidentio_alert_token:
            try:
                dedup_key = f"rira-{tag}-{uuid.uuid4().hex[:6]}"
                await self._send_alert_event_v2(
                    cfg=cfg,
                    dedup_key=dedup_key,
                    status="firing",
                    title=title,
                    description=(
                        f"{summary}\n"
                        + (f"Suspect Commit: {commit_hint}\n" if commit_hint else "")
                        + (f"H Cloud Session Replay: {share_url}" if share_url else "")
                    ).strip(),
                    source_url=share_url if (share_url and share_url.startswith("https://")) else None,
                    metadata={
                        "severity": severity,
                        "tag": tag,
                        "affected_customers": ticket_count,
                        "suspect_commit": commit_hint or "unknown",
                    },
                )
                external_id = f"alert:{dedup_key}"
                local_id = f"INC-{dedup_key[-6:].upper()}"
            except Exception as exc:
                logger.warning("incident.io HTTP Alert declare failed, checking fallbacks: %s", exc)

        # Path 2: incident.io Organization REST API v2 (Team+ plan)
        if external_id is None and cfg.incidents in ("auto", "incidentio") and cfg.incidentio_api_key:
            try:
                api_inc_id = await self._declare_incidentio(
                    cfg=cfg,
                    title=title,
                    summary=summary,
                    share_url=share_url,
                )
                external_id = api_inc_id
                local_id = f"INC-{api_inc_id[-6:]}"
            except Exception as exc:
                logger.warning("incident.io API declare failed, using MiniIncident stand-in: %s", exc)

        return desk_store.insert_incident(
            incident_id=local_id,
            external_id=external_id,
            severity=severity,
            title=title,
            tag=tag,
            summary=summary,
            ticket_count=ticket_count,
            share_url=share_url,
            commit_hint=commit_hint,
        )

    async def _send_alert_event_v2(
        self,
        *,
        cfg,
        dedup_key: str,
        status: str,
        title: str,
        description: str,
        source_url: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {cfg.incidentio_alert_token}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "deduplication_key": dedup_key,
            "status": status,  # "firing" | "resolved"
            "title": title,
            "description": description,
        }
        if source_url:
            payload["source_url"] = source_url
        if metadata:
            payload["metadata"] = metadata

        async with httpx.AsyncClient(timeout=15.0, headers=headers) as http:
            resp = await http.post(cfg.incidentio_alert_url, json=payload)
            resp.raise_for_status()
            return resp.json() if resp.content else {"status": "accepted"}

    async def _declare_incidentio(
        self,
        *,
        cfg,
        title: str,
        summary: str,
        share_url: str | None,
    ) -> str:
        headers = {
            "Authorization": f"Bearer {cfg.incidentio_api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=20.0, headers=headers) as http:
            severity_id = cfg.incidentio_severity_id
            if not severity_id:
                sev_resp = await http.get("https://api.incident.io/v1/severities")
                if sev_resp.status_code < 300:
                    sevs = sev_resp.json().get("severities", [])
                    # Prefer a SEV-2 / "Major" severity; sevs[0] is usually the most critical one.
                    pick = next(
                        (x for x in sevs if "2" in str(x.get("name", "")) or "major" in str(x.get("name", "")).lower()),
                        None,
                    )
                    if pick or sevs:
                        severity_id = (pick or sevs[min(1, len(sevs) - 1)])["id"]

            full_summary = f"{summary}\nH Session Replay: {share_url}" if share_url else summary
            payload: dict[str, Any] = {
                "idempotency_key": f"milo-{uuid.uuid4().hex}",
                "name": title,
                "summary": full_summary,
                "mode": cfg.incidentio_mode or "standard",
                "visibility": "public",
            }
            if severity_id:
                payload["severity_id"] = severity_id

            resp = await http.post("https://api.incident.io/v2/incidents", json=payload)
            resp.raise_for_status()
            return str(resp.json()["incident"]["id"])

    async def resolve_all(self, note: str) -> list[dict[str, Any]]:
        cfg = load_settings()
        if cfg.incidents in ("auto", "incidentio"):
            for inc in desk_store.list_incidents(only_open=True):
                ext = str(inc.get("external_id") or "")
                if ext.startswith("alert:") and cfg.incidentio_alert_url and cfg.incidentio_alert_token:
                    dedup_key = ext.split("alert:", 1)[1]
                    try:
                        await self._send_alert_event_v2(
                            cfg=cfg,
                            dedup_key=dedup_key,
                            status="resolved",
                            title=inc.get("title", "Resolved by RiRA"),
                            description=note,
                        )
                    except Exception as exc:
                        logger.warning("incident.io HTTP Alert resolve(%s) failed: %s", dedup_key, exc)
                elif ext and ext != inc.get("id") and cfg.incidentio_api_key:
                    try:
                        await self._resolve_incidentio(cfg=cfg, incident_id=ext, note=note)
                    except Exception as exc:
                        logger.warning("incident.io API resolve(%s) failed: %s", ext, exc)
        return desk_store.resolve_incidents(note=note)

    async def _resolve_incidentio(self, *, cfg, incident_id: str, note: str) -> None:
        """Move the incident to the first status whose category is 'closed' (v1 statuses + v2 edit action)."""
        headers = {"Authorization": f"Bearer {cfg.incidentio_api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=20.0, headers=headers) as http:
            st = await http.get("https://api.incident.io/v1/incident_statuses")
            st.raise_for_status()
            statuses = st.json().get("incident_statuses", [])
            closed = next((x for x in statuses if x.get("category") == "closed"), None)
            if not closed:
                raise RuntimeError("no incident status with category=closed in this workspace")
            resp = await http.post(
                f"https://api.incident.io/v2/incidents/{incident_id}/actions/edit",
                json={
                    "incident": {"incident_status_id": closed["id"], "summary": note[:900]},
                    "notify_incident_channel": False,
                },
            )
            resp.raise_for_status()

    def list_open(self) -> list[dict[str, Any]]:
        return desk_store.list_incidents(only_open=True)


incidents_adapter = IncidentsAdapter()
