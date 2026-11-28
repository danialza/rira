"""Activity log: every request sent to RiRA (voice or text), its route, status and result.

Shown live in the RiRA app window (Activity tab) over the WebSocket (`{"type": "activity", "item": ...}`)
and via `GET /activity`. Persisted to orchestrator/tools/activity_log.json (last 200 items).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Any

from orchestrator.config import ROOT_DIR

logger = logging.getLogger("rira.activity")

ACTIVITY_PATH = ROOT_DIR / "orchestrator" / "tools" / "activity_log.json"
MAX_ITEMS = 200

_INTENT_LABELS = {
    "universal_web_task": "Web task (H cloud browser)",
    "mac_task": "On your Mac (H holo-desktop)",
    "screen_assist": "Screen question",
    "where_are_we": "Where are we?",
    "customer_update_address": "Customer · Update address",
    "unblock_orders": "Developer · Unblock via MCP",
    "learn_mcp_tool": "Learn MCP tool",
    "run_mcp_tool": "Run MCP tool",
    "steer_session": "Redirect running session",
    "confirm_yes": "Confirm · Yes",
    "confirm_no": "Confirm · No",
    "reset_demo": "Reset demo",
    "stop_all": "Stop",
    "nothing_pending": "Nothing to confirm",
    "show_demo_page": "Show demo page",
}


def _find(obj: Any, *keys: str) -> Any:
    """First non-empty value for any of `keys` in a result dict (also one level down in result/answer)."""
    if not isinstance(obj, dict):
        return None
    for k in keys:
        if obj.get(k):
            return obj[k]
    for nested in ("result", "answer", "mcp_result"):
        inner = obj.get(nested)
        if isinstance(inner, dict):
            for k in keys:
                if inner.get(k):
                    return inner[k]
    return None


class ActivityLog:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        try:
            if ACTIVITY_PATH.exists():
                self._items = json.loads(ACTIVITY_PATH.read_text(encoding="utf-8"))[-MAX_ITEMS:]
                for it in self._items:  # anything "running" from a previous process never finished
                    if it.get("status") == "running":
                        it["status"] = "interrupted"
                    if it.get("intent") in _INTENT_LABELS:  # labels may have been renamed since
                        it["intent_label"] = _INTENT_LABELS[it["intent"]]
        except Exception as exc:
            logger.warning("activity log unreadable, starting empty: %s", exc)
            self._items = []

    def _save(self) -> None:
        try:
            ACTIVITY_PATH.parent.mkdir(parents=True, exist_ok=True)
            ACTIVITY_PATH.write_text(json.dumps(self._items[-MAX_ITEMS:], ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as exc:
            logger.warning("activity log save failed: %s", exc)

    def start(self, *, source: str, transcript: str, routed: dict[str, Any]) -> dict[str, Any]:
        intent = str(routed.get("intent") or "universal_web_task")
        item = {
            "id": uuid.uuid4().hex[:10],
            "ts": time.time(),
            "source": source,  # "voice" | "text"
            "transcript": transcript,
            "english": routed.get("english_translation") or transcript,
            "language": routed.get("language") or "en",
            "intent": intent,
            "intent_label": _INTENT_LABELS.get(intent, intent),
            "status": "running",
            "summary": "",
            "duration_s": None,
            "share_url": None,
            "view_url": None,
            "session_id": None,
        }
        with self._lock:
            self._items.append(item)
            self._items = self._items[-MAX_ITEMS:]
            self._save()
        return dict(item)

    def finish(self, item_id: str, *, status: str, result: Any = None, summary: str = "") -> dict[str, Any] | None:
        with self._lock:
            item = next((it for it in reversed(self._items) if it["id"] == item_id), None)
            if item is None:
                return None
            item["status"] = status
            item["duration_s"] = round(time.time() - float(item["ts"]), 1)
            text = summary or _find(result, "summary", "answer", "detail", "note") or ""
            item["summary"] = str(text)[:600]
            sid = _find(result, "session_id")
            item["session_id"] = sid
            item["share_url"] = _find(result, "share_url")
            item["view_url"] = (
                f"https://platform.hcompany.ai/agents/sessions/{sid}"
                if isinstance(sid, str) and len(sid) > 20 and not sid.startswith("replay")
                else None
            )
            self._save()
            return dict(item)

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(it) for it in reversed(self._items[-limit:])]

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._save()


def status_from_result(result: Any) -> str:
    """Normalise the many flow result shapes into done / error / cancelled / needs_user / blocked_by_bug."""
    if not isinstance(result, dict):
        return "done"
    st = str(result.get("status") or "").lower()
    if st in ("done", "error", "cancelled", "needs_user", "blocked_by_bug", "unavailable"):
        return st
    if result.get("ok") is False:
        return "error"
    inner = result.get("result")
    if isinstance(inner, dict):
        st = str(inner.get("status") or "").lower()
        if st in ("done", "error", "needs_user"):
            return st
        if inner.get("ok") is False:
            return "error"
    return "done"


activity_log = ActivityLog()
