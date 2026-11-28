"""Dynamic Portal -> MCP Tool Discovery (`orchestrator/flows/legacy_discover.py`).

Works on BOTH:
1. Any real website / internal web portal (CRM, router admin, Django admin, Retool, CMS, or active Chrome tab),
   learning its navigation & form controls safely without clicking destructive buttons and saving `tools/<name>.steps.json`.
2. The 2009 legacy backoffice (`/admin2009`) for the stage story (`run_legacy_discover`).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from orchestrator.config import ROOT_DIR, load_settings
from orchestrator.hub import hub
from orchestrator.macos_context import get_active_browser_tab_sync
from orchestrator.prompts import (
    DYNAMIC_PORTAL_DISCOVER_TEMPLATE,
    LEGACY_DISCOVER_SCHEMA,
    LEGACY_DISCOVER_TEMPLATE,
)

TOOLS_DIR = ROOT_DIR / "orchestrator" / "tools"
STEPS_OUT_PATH = TOOLS_DIR / "legacy_force_update_address.steps.json"


def build_panel_auth_urls() -> tuple[str, str, str | None]:
    cfg = load_settings()
    if cfg.panel_auth == "vault" and cfg.h_vault_id:
        return (
            f"{cfg.demo_base_url}/admin2009/login",
            "use the provided H Vault credentials",
            cfg.h_vault_id,
        )
    return (
        f"{cfg.demo_base_url}/admin2009/orders?token={cfg.panel_demo_login_token}",
        # Safety rule (MILO_PLAN §10): never put a password in an agent prompt. The token link signs in.
        "the link above is already signed in via a one-time demo token; never type any password",
        None,
    )


def list_all_learned_tools() -> list[dict[str, Any]]:
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    tools: list[dict[str, Any]] = []
    for f in sorted(TOOLS_DIR.glob("*.steps.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            tools.append(data)
        except Exception:
            continue
    return tools


async def run_legacy_discover() -> dict[str, Any]:
    cfg = load_settings()
    login_url, auth_hint, vault_id = build_panel_auth_urls()
    instructions = LEGACY_DISCOVER_TEMPLATE.format(
        login_url=login_url,
        auth_hint=auth_hint,
    )
    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url=login_url,
        mode="visual",
        agent=cfg.h_agent_visual,
        answer_format=LEGACY_DISCOVER_SCHEMA,
        vault_id=vault_id,
        view_slot="right",
        view_title="Discovering 2009 Legacy Panel -> MCP",
        timeout_s=150,
    )
    discovered = res.answer or {}
    output_doc = {
        "tool_name": "legacy_force_update_address",
        "description": "Update an order's delivery address inside the legacy 2009 HTML backoffice (/admin2009).",
        "panel_url": "/admin2009",
        "discovered_by": cfg.h_agent_visual,
        "params": discovered.get("params", ["order_id", "address"]),
        "steps": discovered.get("steps", []),
    }
    if output_doc["steps"]:
        STEPS_OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        STEPS_OUT_PATH.write_text(json.dumps(output_doc, indent=2), encoding="utf-8")
    return output_doc


async def discover_portal_as_mcp_tool(
    *,
    portal_url: str | None,
    capability: str,
    tool_name: str | None = None,
    language: str = "en",
) -> dict[str, Any]:
    """Explore ANY real web portal URL (or active Chrome/Safari tab) and compile it into a reusable MCP tool."""
    cfg = load_settings()
    await hub.set_state("working")

    resolved_url = (portal_url or "").strip()
    if not resolved_url or resolved_url == "CURRENT_TAB":
        tab = await asyncio.to_thread(get_active_browser_tab_sync)
        resolved_url = str(tab.get("url") or "")
    if not resolved_url:
        resolved_url = f"{cfg.demo_base_url}/admin2009"
    if not resolved_url.startswith(("http://", "https://")):
        resolved_url = f"https://{resolved_url}"

    clean_name = re.sub(r"[^a-z0-9_]+", "_", (tool_name or capability).lower()).strip("_")[:42]
    if not clean_name.startswith(("portal_", "mcp_", "legacy_")):
        clean_name = f"portal_{clean_name}"

    vault_id = cfg.h_vault_id if (cfg.panel_auth == "vault" and cfg.h_vault_id) else None
    auth_hint = "use H Vault credentials if prompted, otherwise inspect visible UI" if vault_id else "inspect visible portal UI"

    instructions = DYNAMIC_PORTAL_DISCOVER_TEMPLATE.format(
        portal_url=resolved_url,
        auth_hint=auth_hint,
        capability=capability,
    )

    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url=resolved_url,
        mode="visual",
        agent=cfg.h_agent_visual,
        answer_format=LEGACY_DISCOVER_SCHEMA,
        vault_id=vault_id,
        view_slot="right",
        view_title=f"Learning MCP Tool: {clean_name}",
        timeout_s=150,
    )
    ans = res.answer or {}
    raw_steps = ans.get("steps") or []
    if raw_steps and isinstance(raw_steps[0], dict):
        steps = raw_steps
        params = ans.get("params") or [
            s["value_param"] for s in steps if isinstance(s, dict) and s.get("value_param")
        ] or ["input_value"]
    else:
        # Build structured MCP steps from live DOM inputs discovered on the page!
        steps = [{"action": "open", "target": resolved_url}]
        params = []
        for idx, inp in enumerate((ans.get("inputs") or [])[:4]):
            pname = re.sub(r"[^a-z0-9_]+", "_", (inp.get("name") or f"field_{idx + 1}").lower()).strip("_") or f"field_{idx + 1}"
            params.append(pname)
            steps.append({"action": "type", "target": inp.get("name") or inp.get("tag", "input"), "value_param": pname})
        if not params:
            params = ["query"]
            steps.append({"action": "type", "target": "search_or_input", "value_param": "query"})

    doc = {
        "tool_name": clean_name,
        "description": f"Learned web portal workflow on {resolved_url}: {capability}",
        "panel_url": resolved_url,
        "discovered_by": cfg.h_agent_visual if cfg.hai_api_key else "rira-browser-inspector",
        "params": params,
        "steps": steps,
    }
    out_file = TOOLS_DIR / f"{clean_name}.steps.json"
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")

    # Dynamically register into live FastMCP server!
    from orchestrator.mcp_server import register_dynamic_steps_tool

    register_dynamic_steps_tool(doc)

    await hub.set_state("success")
    msg_en = f"Learned new MCP tool '{clean_name}' with parameters ({', '.join(params)})."
    if language == "fa":
        await hub.speak(
            f"ابزار جدید ام‌سی‌پی با نام {clean_name} از روی سایت یاد گرفته و ثبت شد.",
            lang="fa",
            english_caption=msg_en,
        )
    else:
        await hub.speak(msg_en, lang="en", english_caption=msg_en)
    return doc
