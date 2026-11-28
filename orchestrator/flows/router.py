"""General-purpose bilingual (Persian & English) voice/text router.

Routes seamlessly across:
- ANY real website task (`universal_web_task` — explicit URL, known site, active Chrome/Safari tab, or live web search)
- Live macOS screen / IDE / terminal assistance (`screen_assist`)
- Developer incident + Git + Cognee briefing (`where_are_we`)
- Dynamic Portal -> MCP tool learning & execution (`learn_mcp_tool`, `run_mcp_tool`)
- Customer → developer demo flow (`customer_update_address`, `unblock_orders`, `confirm_yes/no`, `reset_demo`)
"""

from __future__ import annotations

import re
from typing import Any

from orchestrator.adapters import incidents_adapter, llm_adapter
from orchestrator.config import load_settings
from orchestrator.flows.general_task import CURRENT_TAB_HINTS, KNOWN_SITES
from orchestrator.hub import hub
from orchestrator.prompts import ROUTER_SYSTEM_PROMPT

YES_WORDS = {
    "بله",
    "آره",
    "اره",
    "حتما",
    "حتماً",
    "تایید",
    "تأیید",
    "اوکی",
    "بزن",
    "درسته",
    "انجام بده",
    "yes",
    "yep",
    "yeah",
    "sure",
    "confirm",
    "approved",
    "do it",
    "go ahead",
    "please do",
    "unblock",
}

NO_WORDS = {
    "نه",
    "خیر",
    "لغو",
    "کنسل",
    "نکن",
    "متوقف",
    "no",
    "nope",
    "cancel",
    "stop",
    "abort",
}


def _has_persian(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[.,!؟?،؛:\"'()]+", " ", text.lower())
    return " ".join(cleaned.split())


def _matches_affirmative(norm: str) -> bool:
    tokens = set(norm.split())
    if tokens & YES_WORDS:
        return True
    return any(phrase in norm for phrase in ("do it", "go ahead", "انجام بده", "تغییر بده"))


def _matches_negative(norm: str) -> bool:
    tokens = set(norm.split())
    return bool(tokens & NO_WORDS)


def _mentions_external_web_target(raw: str, norm: str) -> bool:
    if re.search(r"https?://", raw, re.I):
        return True
    # Match domains on the raw text: `_normalize` turns "amazon.com" into "amazon com".
    if re.search(r"\b[a-z0-9-]+\.(?:com|org|io|ai|co\.uk|gov\.uk|net|dev|app)\b", raw.lower()):
        return True
    if any(k in norm for k in KNOWN_SITES):
        return True
    if any(h in norm for h in CURRENT_TAB_HINTS):
        return True
    return False


# The demo shop's name as people say it / as STT spells it ("Open my order on NorthStar and change the address").
DEMO_SHOP_ALIASES = (
    "northstar",
    "north star",
    "north-star",
    "نورث استار",
    "نورث‌استار",
    "نورثاستار",
    "نورث‌ استار",
    "نورس استار",
)
_ORDER_OR_ADDRESS_RE = re.compile(r"\b(order|orders|address|delivery|shipping)\b|سفارش|آدرس|ادرس")


def _mentions_demo_shop(norm: str) -> bool:
    return any(a in norm for a in DEMO_SHOP_ALIASES)


_STAGE_ADDRESS_PHRASES = (
    "آدرس تحویل سفارشم",
    "آدرس سفارشم",
    "سفارش ۱۰۴۲",
    "سفارش 1042",
    "change my delivery address",
    "delivery address on my order",
    "order 1042",
)

_MAC_HINTS = (
    "on my mac",
    "on my computer",
    "on my laptop",
    "on my desktop",
    "in finder",
    "روی مک",
    "مک من",
    "مکم",
    "روی کامپیوتر",
    "روی لپ تاپ",
    "روی لپتاپ",
)
_MAC_APP_RE = re.compile(
    r"\b(open|launch|start|quit|close)\s+(the\s+)?(app\s+)?(finder|notes|calendar|reminders|music|spotify|slack|"
    r"terminal|calculator|textedit|system settings|preview|mail|messages|vs ?code|xcode|photos)\b"
)

_VALID_INTENTS = {
    "universal_web_task",
    "screen_assist",
    "where_are_we",
    "learn_mcp_tool",
    "run_mcp_tool",
    "customer_update_address",
    "unblock_orders",
    "steer_session",
    "confirm_yes",
    "confirm_no",
    "reset_demo",
    "mac_task",
    "show_demo_page",
}


_SHOW_VERB_RE = re.compile(r"\b(show|open|display|bring up|pull up|let me see)\b")
_SHOW_FA_RE = re.compile(r"(نشون بده|نشان بده|باز کن|بیار|ببینم)")
_CHANGE_RE = re.compile(r"\b(change|update|edit|fix|modify|unblock)\b|عوض|تغییر|درست کن")


def _demo_page_request(norm: str) -> str | None:
    """'show me the order' / 'سفارش رو نشون بده' -> 'order'; admin panel -> 'admin'; tickets -> 'desk'."""
    if not (_SHOW_VERB_RE.search(norm) or _SHOW_FA_RE.search(norm)) or _CHANGE_RE.search(norm):
        return None
    if re.search(r"\b(admin ?panel|admin2009|legacy panel|backoffice)\b|پنل", norm):
        return "admin"
    if re.search(r"\b(tickets?|incidents?|desk)\b|تیکت|حادثه", norm):
        return "desk"
    if re.search(r"\b(order|orders|1042)\b|سفارش|۱۰۴۲", norm):
        return "order"
    if re.search(r"\b(shop|store|storefront)\b|فروشگاه", norm):
        return "shop"
    return None


def _llm_configured() -> bool:
    cfg = load_settings()
    return (cfg.llm == "openai" and bool(cfg.openai_api_key)) or cfg.llm == "bedrock"


async def _llm_route(raw: str, lang: str) -> dict[str, Any] | None:
    llm_res = await llm_adapter.chat_json(
        ROUTER_SYSTEM_PROMPT,
        f"Current act: {hub.current_act}. Pending unblock question: {hub.awaiting_unblock_approval}.\nUser Command: {raw}",
        model=load_settings().llm_router_model,
    )
    if not llm_res or llm_res.get("intent") not in _VALID_INTENTS:
        return None
    if llm_res.get("intent") in ("confirm_yes", "confirm_no") and not hub.coordinator.has_pending_confirm():
        return None  # nothing to confirm: fall back to the keyword routes
    llm_res.setdefault("language", lang)
    llm_res.setdefault("goal_english", raw)
    llm_res.setdefault("english_translation", raw)
    return llm_res


def _customer_address_route(raw: str, norm: str, is_fa: bool, lang: str) -> dict[str, Any]:
    order_m = re.search(r"\b(10\d{2})\b", norm)
    return {
        "intent": "customer_update_address",
        "english_translation": ("RiRA, I want to change the delivery address on my order." if is_fa else raw),
        "language": lang,
        "order_id": order_m.group(1) if order_m else None,
        "new_address": None,
    }


async def route_transcript(transcript: str, explicit_url: str | None = None) -> dict[str, Any]:
    raw = transcript.strip()
    norm = _normalize(raw)
    is_fa = _has_persian(raw)
    lang = "fa" if is_fa else "en"

    # 1) Highest priority: active @tool confirm gate waiting on yes/no!
    if hub.coordinator.has_pending_confirm():
        if _matches_negative(norm):
            return {
                "intent": "confirm_no",
                "english_translation": "No, cancel.",
                "language": lang,
            }
        if _matches_affirmative(norm):
            return {
                "intent": "confirm_yes",
                "english_translation": "Yes, confirm.",
                "language": lang,
            }

    # 1.5) Mid-run live session steering (Kickoff Slide 11: "Watch it live and redirect it mid-run")
    if hub.current_state in ("working", "desktop") and hub.coordinator.active_sessions and not explicit_url:
        if norm.startswith(("actually ", "instead ", "redirect ", "wait instead", "در عوض", "به جاش")):
            return {
                "intent": "steer_session",
                "goal_english": raw,
                "english_translation": raw,
                "language": lang,
            }

    # 2) Developer flow: RiRA asked to unblock OR an incident is actively open and user says "Yes"!
    if (hub.awaiting_unblock_approval or incidents_adapter.list_open()) and _matches_affirmative(norm) and not explicit_url and len(norm.split()) <= 4:
        return {
            "intent": "unblock_orders",
            "english_translation": raw if not is_fa else "Yes, unblock their orders.",
            "language": lang,
        }

    # 2.5) A bare yes/no/stop with nothing waiting must never start a cloud-browser search for "yes".
    if not explicit_url and len(norm.split()) <= 3 and (_matches_affirmative(norm) or _matches_negative(norm)):
        busy = bool(hub.coordinator.active_sessions) or hub.current_state in ("working", "desktop")
        if _matches_negative(norm) and busy:
            return {"intent": "stop_all", "english_translation": "Stop.", "language": lang}
        return {"intent": "nothing_pending", "english_translation": raw, "language": lang}

    # 3) Explicit Target URL provided from Console / API -> always universal_web_task (unless learning MCP)
    if explicit_url and explicit_url.strip():
        if any(k in norm for k in ("mcp", "learn tool", "یاد بگیر", "ابزار")):
            return {
                "intent": "learn_mcp_tool",
                "goal_english": raw,
                "english_translation": raw,
                "language": lang,
                "target_url": explicit_url.strip(),
                "tool_name": None,
            }
        return {
            "intent": "universal_web_task",
            "goal_english": raw,
            "english_translation": raw,
            "language": lang,
            "target_url": explicit_url.strip(),
            "read_only": False,
        }

    # 4) Reset command
    if norm in ("ریست", "reset", "reset demo") or "ریست دمو" in norm:
        return {
            "intent": "reset_demo",
            "english_translation": "Reset demo state.",
            "language": lang,
        }

    # 5) Dynamic MCP tool learning on any portal
    if any(
        phrase in norm
        for phrase in (
            "turn into an mcp",
            "turn this into an mcp",
            "as an mcp tool",
            "learn mcp",
            "تبدیل به ابزار mcp",
            "تبدیل به ام سی پی",
            "یاد بگیر و ابزار",
        )
    ):
        return {
            "intent": "learn_mcp_tool",
            "goal_english": raw,
            "english_translation": raw,
            "language": lang,
            "target_url": "CURRENT_TAB" if any(h in norm for h in CURRENT_TAB_HINTS) else None,
            "tool_name": None,
        }

    # 6) Developer incident / status check ("Where are we?")
    if any(
        k in norm
        for k in (
            "where are we",
            "what just fired",
            "کجای کاریم",
            "چه اتفاقی افتاد",
        )
    ):
        return {
            "intent": "where_are_we",
            "english_translation": "RiRA, where are we and what just fired?" if is_fa else raw,
            "language": lang,
        }

    # 6.3) Customer flow with the site named: "Open my order on NorthStar and change the delivery address".
    # Must win before the LLM, which would otherwise guess a real northstar.com website.
    if _mentions_demo_shop(norm) and _ORDER_OR_ADDRESS_RE.search(norm) and _CHANGE_RE.search(norm):
        return _customer_address_route(raw, norm, is_fa, lang)

    # 6.4) "Show me the order / admin panel / tickets" -> open that demo page on THIS screen (no agent).
    has_external_site = _mentions_external_web_target(raw, norm)
    page = _demo_page_request(norm)
    if page and not has_external_site:
        return {
            "intent": "show_demo_page",
            "page": page,
            "english_translation": raw if not is_fa else f"Show the {page} page.",
            "language": lang,
        }

    # 6.5) Exact customer-flow phrases skip the LLM round-trip (latency); everything else that is
    # not an exact command above is classified by the LLM when a key is configured.
    if not has_external_site and any(k in norm for k in _STAGE_ADDRESS_PHRASES):
        return _customer_address_route(raw, norm, is_fa, lang)

    llm_tried = False
    if _llm_configured():
        llm_tried = True
        llm_res = await _llm_route(raw, lang)
        if llm_res:
            return llm_res

    # ---- Keyword fallbacks (no LLM key, or the LLM call failed) ----

    # 7) General Mac Screen / IDE / Error visual assistant
    if any(
        k in norm
        for k in (
            "on my screen",
            "looking at",
            "this error",
            "explain this code",
            "روی صفحه‌م",
            "روی صفحه من",
            "روی صفحه",
            "این ارور",
            "این خطا",
            "چی می‌بینی",
            "چی میبینی",
        )
    ):
        return {
            "intent": "screen_assist",
            "goal_english": raw,
            "english_translation": raw,
            "language": lang,
        }

    # 8) Unblock stuck NorthStar orders via legacy 2009 MCP tool
    if any(
        k in norm
        for k in (
            "unblock their orders",
            "unblock orders",
            "legacy admin panel",
            "admin2009",
            "سفارش‌ها رو باز کن",
            "پنل قدیمی",
        )
    ):
        return {
            "intent": "unblock_orders",
            "english_translation": "Unblock stuck orders via the legacy admin panel." if is_fa else raw,
            "language": lang,
        }

    # 9) NorthStar Demo Shop Order #1042 shortcut ONLY if no external website is mentioned!
    # Without an LLM key this keyword step is the only way into the customer flow, so accept natural phrasings
    # ("I want to change the delivery address on my order", "update my shipping address", ...).
    wants_address_change = bool(
        re.search(r"\b(change|update|edit|fix|correct|modify|new)\b.*\baddress\b", norm)
        or re.search(r"\baddress\b.*\b(change|update|edit|fix|correct|modify)", norm)
        or ("آدرس" in norm and re.search(r"(عوض|تغییر|اصلاح|آپدیت|جدید)", norm))
    )
    if not has_external_site and wants_address_change:
        return _customer_address_route(raw, norm, is_fa, lang)

    # 10) Do something on the user's own Mac (H `h/holo-desktop` via the local bridge)
    if any(k in norm for k in _MAC_HINTS) or _MAC_APP_RE.search(norm):
        return {
            "intent": "mac_task",
            "goal_english": raw,
            "english_translation": raw,
            "language": lang,
        }

    if not llm_tried:
        llm_res = await _llm_route(raw, lang)
        if llm_res:
            return llm_res

    # 11) Clean offline fallback: treat any open command as a universal web task!
    return {
        "intent": "universal_web_task",
        "goal_english": raw,
        "english_translation": raw,
        "language": lang,
        "target_url": "CURRENT_TAB" if any(h in norm for h in CURRENT_TAB_HINTS) else None,
        "read_only": True,
    }
