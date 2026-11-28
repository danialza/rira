"""FastMCP Server turning ANY no-API web portal (including /admin2009) into callable MCP tools."""

from __future__ import annotations

import json
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP  # mcp 1.x
except ImportError:
    try:
        # mcp 2.x renamed FastMCP -> MCPServer (same @tool(name=, description=) decorator, .run(), .list_tools()).
        from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore[no-redef]
    except ImportError:
        FastMCP = None  # type: ignore[assignment,misc]

if FastMCP is None:
    class FastMCP:  # type: ignore[no-redef]
        def __init__(self, name: str) -> None:
            self.name = name

        def tool(self, **_kwargs):
            def _decorator(fn):
                return fn
            return _decorator

        def run(self) -> None:
            raise RuntimeError("Install `mcp` package (`pip install mcp`) to run standalone MCP stdio server.")

from orchestrator.config import load_settings
from orchestrator.flows.legacy_discover import (
    STEPS_OUT_PATH,
    TOOLS_DIR,
    build_panel_auth_urls,
    list_all_learned_tools,
)
from orchestrator.hub import hub
from orchestrator.prompts import LEGACY_RUN_SCHEMA, LEGACY_RUN_TEMPLATE

mcp = FastMCP("rira-web-portal-mcp")
_REGISTERED_TOOL_NAMES: set[str] = {"legacy_force_update_address", "run_learned_portal_tool", "list_portal_tools"}
_STANDALONE_STDIO_MODE: bool = False


async def _try_delegate_to_running_orchestrator(tool_name: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """When invoked as an external stdio MCP server (e.g. from a desktop assistant or IDE), forward to
    the running Milo Orchestrator (:8000) if reachable so the live Notch Avatar & shared semaphore react!
    """
    if not _STANDALONE_STDIO_MODE:
        return None
    cfg = load_settings()
    orch_base = f"http://{cfg.orchestrator_host}:{cfg.orchestrator_port}"
    try:
        import httpx

        async with httpx.AsyncClient(timeout=160.0) as http:
            ping = await http.get(f"{orch_base}/health", timeout=0.6)
            if ping.status_code >= 300:
                return None
            resp = await http.post(
                f"{orch_base}/mcp/run",
                json={"tool_name": tool_name, "params": params},
            )
            if resp.status_code < 300:
                return resp.json().get("result")
    except Exception:
        return None
    return None


def load_discovered_steps(tool_name: str = "legacy_force_update_address") -> dict[str, Any]:
    path = TOOLS_DIR / f"{tool_name}.steps.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if STEPS_OUT_PATH.exists() and tool_name == "legacy_force_update_address":
        return json.loads(STEPS_OUT_PATH.read_text(encoding="utf-8"))
    return {
        "tool_name": "legacy_force_update_address",
        "panel_url": "/admin2009",
        "params": ["order_id", "address"],
        "steps": [
            {"action": "open", "target": "/admin2009/orders"},
            {"action": "click", "target": "Edit Order #{order_id}", "value_param": "order_id"},
            {"action": "type", "target": "Delivery Address", "value_param": "address"},
            {"action": "click", "target": "Save Changes"},
        ],
    }


@mcp.tool(
    name="legacy_force_update_address",
    description="Update an order's delivery address inside the legacy 2009 HTML backoffice (/admin2009) which has no REST API.",
)
async def legacy_force_update_address(
    order_id: str, address: str, *, allow_delegate: bool = True
) -> dict[str, Any]:
    if allow_delegate:
        delegated = await _try_delegate_to_running_orchestrator(
            "legacy_force_update_address", {"order_id": order_id, "address": address}
        )
        if delegated is not None:
            return delegated

    cfg = load_settings()
    doc = load_discovered_steps("legacy_force_update_address")
    steps = doc.get("steps", [])
    login_url, auth_hint, vault_id = build_panel_auth_urls()

    instructions = LEGACY_RUN_TEMPLATE.format(
        login_url=login_url,
        auth_hint=auth_hint,
        steps_json=json.dumps(steps),
        params_json=json.dumps({"order_id": order_id, "address": address}),
        order_id=order_id,
        address=address,
    )

    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url=login_url,
        mode="visual",
        agent=cfg.h_agent_visual,
        answer_format=LEGACY_RUN_SCHEMA,
        vault_id=vault_id,
        view_slot="right",
        view_title="MCP Tool: legacy_force_update_address (/admin2009)",
        timeout_s=150,
    )
    ans = res.answer or {}
    return {
        "ok": res.status != "error",
        "order_id": order_id,
        "saved_address": ans.get("saved_address", address),
        "session_id": res.session_id,
        "view_url": res.view_url,
        "share_url": res.share_url,
    }


@mcp.tool(
    name="list_portal_tools",
    description="List all web portal workflows that RiRA has dynamically learned and compiled into MCP tools.",
)
async def list_portal_tools() -> list[dict[str, Any]]:
    return list_all_learned_tools()


@mcp.tool(
    name="run_learned_portal_tool",
    description="Execute any learned no-API web portal MCP tool by name with a JSON dictionary of parameters.",
)
async def run_learned_portal_tool(
    tool_name: str, params: dict[str, Any], *, allow_delegate: bool = True
) -> dict[str, Any]:
    if tool_name == "legacy_force_update_address":
        return await legacy_force_update_address(
            order_id=str(params.get("order_id", "1042")),
            address=str(params.get("address", "")),
            allow_delegate=allow_delegate,
        )

    if allow_delegate:
        delegated = await _try_delegate_to_running_orchestrator(tool_name, params)
        if delegated is not None:
            return delegated

    cfg = load_settings()
    doc = load_discovered_steps(tool_name)
    panel_url = doc.get("panel_url") or cfg.demo_base_url
    if panel_url.startswith("/"):
        panel_url = f"{cfg.demo_base_url}{panel_url}"
    vault_id = cfg.h_vault_id if (cfg.panel_auth == "vault" and cfg.h_vault_id) else None

    instructions = LEGACY_RUN_TEMPLATE.format(
        login_url=panel_url,
        auth_hint="use H Vault credentials if prompted" if vault_id else "active session",
        steps_json=json.dumps(doc.get("steps", [])),
        params_json=json.dumps(params, ensure_ascii=False),
        order_id=params.get("order_id", ""),
        address=params.get("address", ""),
    )

    res = await hub.run_session_with_limiter(
        instructions=instructions,
        start_url=panel_url,
        mode="visual",
        agent=cfg.h_agent_visual,
        answer_format=LEGACY_RUN_SCHEMA,
        vault_id=vault_id,
        view_slot="right",
        view_title=f"MCP Tool: {tool_name}",
        timeout_s=150,
    )
    return {
        "ok": res.status != "error",
        "tool_name": tool_name,
        "result": res.answer,
        "view_url": res.view_url,
        "share_url": res.share_url,
    }


def register_dynamic_steps_tool(doc: dict[str, Any]) -> None:
    tname = doc.get("tool_name", "")
    if not tname or tname in _REGISTERED_TOOL_NAMES:
        return
    _REGISTERED_TOOL_NAMES.add(tname)
    desc = doc.get("description") or f"Learned portal workflow on {doc.get('panel_url')}"

    @mcp.tool(name=tname, description=desc)
    async def _dynamic_runner(params_json: str = "{}") -> dict[str, Any]:
        parsed = json.loads(params_json) if isinstance(params_json, str) else params_json
        return await run_learned_portal_tool(tname, parsed)


for _existing_doc in list_all_learned_tools():
    register_dynamic_steps_tool(_existing_doc)


if __name__ == "__main__":
    _STANDALONE_STDIO_MODE = True
    mcp.run()
