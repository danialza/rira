"""SQLite backing store for MiniDesk (Zendesk stand-in) & MiniIncident (incident.io stand-in)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DESK_DIR = Path(__file__).resolve().parent
DB_PATH = DESK_DIR / "mock_desk.sqlite"
PRIOR_TICKETS_PATH = ROOT_DIR / "seed" / "prior_tickets.json"


class MockDeskStore:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self._ensure_initialized()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_initialized(self) -> None:
        if not self.db_path.exists():
            self.reset()
            return
        with self._conn() as conn:
            has_t = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tickets'"
            ).fetchone()
            if not has_t:
                self.reset()

    def reset(self) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.executescript(
                """
                DROP TABLE IF EXISTS tickets;
                DROP TABLE IF EXISTS incidents;

                CREATE TABLE tickets (
                    id TEXT PRIMARY KEY,
                    external_id TEXT,
                    order_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    accessibility_json TEXT NOT NULL DEFAULT '[]',
                    share_url TEXT,
                    has_screenshot INTEGER NOT NULL DEFAULT 0,
                    created_ts REAL NOT NULL,
                    resolution_note TEXT
                );

                CREATE TABLE incidents (
                    id TEXT PRIMARY KEY,
                    external_id TEXT,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    summary TEXT NOT NULL,
                    ticket_count INTEGER NOT NULL DEFAULT 3,
                    share_url TEXT,
                    commit_hint TEXT,
                    created_ts REAL NOT NULL,
                    resolution_note TEXT
                );
                """
            )
            if PRIOR_TICKETS_PATH.exists():
                prior = json.loads(PRIOR_TICKETS_PATH.read_text(encoding="utf-8"))
                for item in prior:
                    created_ts = now - float(item.get("minutes_ago", 10)) * 60.0
                    conn.execute(
                        """
                        INSERT INTO tickets (
                            id, external_id, order_id, customer_name, tag, title, status,
                            steps_json, accessibility_json, share_url, has_screenshot, created_ts
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item["id"],
                            item["id"],
                            item.get("order_id", "1000"),
                            item.get("customer_name", "Customer"),
                            item.get("tag", "update-address-freeze"),
                            item["title"],
                            item.get("status", "open"),
                            json.dumps(item.get("steps", [])),
                            json.dumps(item.get("accessibility_issues", [])),
                            item.get("share_url"),
                            0,
                            created_ts,
                        ),
                    )
            conn.commit()

    def insert_ticket(
        self,
        *,
        ticket_id: str,
        order_id: str,
        customer_name: str,
        tag: str,
        title: str,
        steps: list[str],
        accessibility_issues: list[str],
        share_url: str | None = None,
        has_screenshot: bool = False,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tickets (
                    id, external_id, order_id, customer_name, tag, title, status,
                    steps_json, accessibility_json, share_url, has_screenshot, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)
                """,
                (
                    ticket_id,
                    external_id or ticket_id,
                    order_id,
                    customer_name,
                    tag,
                    title,
                    json.dumps(steps),
                    json.dumps(accessibility_issues),
                    share_url,
                    1 if has_screenshot else 0,
                    now,
                ),
            )
            conn.commit()
        return self.get_ticket(ticket_id) or {"id": ticket_id, "title": title, "status": "open"}

    def next_ticket_id(self, prefix: str = "TKT") -> str:
        """Globally unique local ticket id (never collides with seeded TKT-101/102 across tags)."""
        with self._conn() as conn:
            rows = conn.execute("SELECT id FROM tickets WHERE id LIKE ?", (f"{prefix}-%",)).fetchall()
        nums = []
        for r in rows:
            tail = str(r["id"]).rsplit("-", 1)[-1]
            if tail.isdigit():
                nums.append(int(tail))
        return f"{prefix}-{max(nums, default=100) + 1}"

    def count_recent_tickets_by_tag(self, tag: str, window_min: int = 30) -> int:
        cutoff = time.time() - window_min * 60.0
        with self._conn() as conn:
            # Include open seeded prior tickets (TKT-101/TKT-102) even if the server sat idle >30m before pitching!
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM tickets
                WHERE tag = ?
                  AND (created_ts >= ? OR (id IN ('TKT-101', 'TKT-102') AND status = 'open'))
                """,
                (tag, cutoff),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def solve_tickets_by_tag_or_id(
        self, *, tag: str | None = None, ticket_id: str | None = None, note: str = ""
    ) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if tag:
                conn.execute(
                    "UPDATE tickets SET status = 'solved', resolution_note = ? WHERE tag = ?",
                    (note, tag),
                )
            elif ticket_id:
                conn.execute(
                    "UPDATE tickets SET status = 'solved', resolution_note = ? WHERE id = ? OR external_id = ?",
                    (note, ticket_id, ticket_id),
                )
            conn.commit()
        return self.list_tickets()

    def get_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            return self._format_ticket(dict(row)) if row else None

    def list_tickets(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM tickets ORDER BY created_ts DESC").fetchall()
            return [self._format_ticket(dict(r)) for r in rows]

    def _format_ticket(self, row: dict[str, Any]) -> dict[str, Any]:
        row["steps"] = json.loads(row.pop("steps_json", "[]"))
        row["accessibility_issues"] = json.loads(row.pop("accessibility_json", "[]"))
        return row

    def insert_incident(
        self,
        *,
        incident_id: str,
        severity: str,
        title: str,
        tag: str,
        summary: str,
        ticket_count: int,
        share_url: str | None = None,
        commit_hint: str | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incidents (
                    id, external_id, severity, title, tag, status, summary,
                    ticket_count, share_url, commit_hint, created_ts
                ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    external_id or incident_id,
                    severity,
                    title,
                    tag,
                    summary,
                    ticket_count,
                    share_url,
                    commit_hint,
                    now,
                ),
            )
            conn.commit()
        return self.get_incident(incident_id) or {
            "id": incident_id,
            "title": title,
            "severity": severity,
            "status": "open",
        }

    def resolve_incidents(self, *, incident_id: str | None = None, note: str = "") -> list[dict[str, Any]]:
        with self._conn() as conn:
            if incident_id:
                conn.execute(
                    "UPDATE incidents SET status = 'resolved', resolution_note = ? WHERE id = ? OR external_id = ?",
                    (note, incident_id, incident_id),
                )
            else:
                conn.execute(
                    "UPDATE incidents SET status = 'resolved', resolution_note = ? WHERE status != 'resolved'",
                    (note,),
                )
            conn.commit()
        return self.list_incidents()

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            return dict(row) if row else None

    def list_incidents(self, only_open: bool = False) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if only_open:
                rows = conn.execute(
                    "SELECT * FROM incidents WHERE status = 'open' ORDER BY created_ts DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM incidents ORDER BY created_ts DESC"
                ).fetchall()
            return [dict(r) for r in rows]


desk_store = MockDeskStore()
