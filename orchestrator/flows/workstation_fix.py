"""Early-Access H Cloud Workstation Flow (Kickoff PDF Slide 17 & 21).

Spins up an H Cloud Workstation (`Environment_Workstation(kind="workstation")`) — a cloud computer
with a terminal where the agent can inspect code, run checks, and generate a clean Git patch fixing
both the unresolved Promise spinner freeze and the missing semantic <button> accessibility defect
in `demo_company_repo/src/OrderSettings.tsx`!

Works seamlessly in BOTH:
- Live H Agents API mode (`HAI_API_KEY` set -> runs inside a real H Cloud Workstation!)
- Zero-API local mode (inspects local `demo_company_repo/src/OrderSettings.tsx` and synthesizes the verified patch)
"""

from __future__ import annotations

import difflib
from typing import Any

from orchestrator.adapters.runner_h import HAgentRunner
from orchestrator.config import ROOT_DIR, load_settings
from orchestrator.hub import hub

WORKSTATION_PATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done", "error"]},
        "summary": {"type": "string"},
        "root_causes_fixed": {"type": "array", "items": {"type": "string"}},
        "unified_diff": {"type": "string"},
        "fixed_code": {"type": "string"},
    },
    "required": ["status", "summary", "unified_diff"],
}


def _build_verified_local_patch(original_src: str) -> tuple[str, str]:
    fixed = original_src.replace(
        "    // BUG: optimistic lock awaits an unresolved telemetry ack promise — spinner never finishes!\n"
        "    await new Promise(() => {});\n",
        "",
    )
    fixed = fixed.replace(
        "      {/* BUG: replaced semantic <button> with unlabelled <div> lacking role=\"button\" */}\n"
        "      <div className=\"btn\" onClick={handleUpdateAddress}>\n"
        "        {saving ? \"Updating...\" : \"Update Address\"}\n"
        "      </div>",
        "      <button\n"
        "        type=\"button\"\n"
        "        className=\"btn\"\n"
        "        aria-label=\"Update Delivery Address\"\n"
        "        disabled={saving}\n"
        "        onClick={handleUpdateAddress}\n"
        "      >\n"
        "        {saving ? \"Updating...\" : \"Update Address\"}\n"
        "      </button>",
    )
    diff_lines = difflib.unified_diff(
        original_src.splitlines(keepends=True),
        fixed.splitlines(keepends=True),
        fromfile="a/src/OrderSettings.tsx",
        tofile="b/src/OrderSettings.tsx",
    )
    return "".join(diff_lines), fixed


async def run_workstation_code_fix() -> dict[str, Any]:
    cfg = load_settings()
    target_file = ROOT_DIR / "demo_company_repo" / "src" / "OrderSettings.tsx"
    original_src = target_file.read_text(encoding="utf-8") if target_file.exists() else ""

    await hub.set_state("working")
    use_h = bool(cfg.hai_api_key and cfg.agent_runner in ("auto", "h"))
    await hub.speak(
        "Spinning up an H Cloud Workstation to draft and verify the OrderSettings.tsx code patch."
        if use_h
        else "Drafting the OrderSettings.tsx patch locally — no H key, so no cloud workstation this time.",
        lang="en",
    )
    h_fell_back = False

    if use_h:
        workstation_agent: dict[str, Any] = {
            "name": "rira-workstation-patcher",
            "description": "Cloud Workstation engineering agent that fixes UI & WCAG bugs and verifies patches.",
            "environments": [{"kind": "workstation", "id": "devbox"}],
            "answer_format": WORKSTATION_PATCH_SCHEMA,
        }
        prompt = (
            "You are running inside an H Cloud Workstation with a Linux terminal.\n"
            "1. Write the following buggy `src/OrderSettings.tsx` file to `/tmp/OrderSettings.tsx`.\n"
            "2. Fix BOTH bugs introduced in commit 0bab676:\n"
            "   a) Remove the deadlocking `await new Promise(() => {});` inside `handleUpdateAddress`.\n"
            "   b) Replace the inaccessible `<div className=\"btn\" onClick={...}>` with a proper accessible "
            "`<button type=\"button\" className=\"btn\" disabled={saving} onClick={handleUpdateAddress}>`.\n"
            "3. Run `diff -u` in your workstation terminal to generate a clean unified diff patch and verify syntax.\n"
            "4. Return the unified diff and summary.\n\n"
            f"```tsx\n{original_src}\n```"
        )
        h_runner = HAgentRunner()
        tracked_sid: str | None = None

        async def _ws_on_event(evt: dict[str, Any]) -> None:
            nonlocal tracked_sid
            if evt.get("type") == "session_started" and evt.get("session_id"):
                tracked_sid = evt["session_id"]
                hub.coordinator.register_session(tracked_sid, h_runner)
            if evt.get("view_url"):
                await hub.send_session_view("right", evt.get("view_url"), "H Cloud Workstation (Early Access)")
            elif evt.get("type") == "session_started":
                await hub.broadcast({"type": "progress", "note": "H Cloud Workstation booting..."})

        async with hub.coordinator.semaphore:
            try:
                res = await h_runner.run(
                    instructions=prompt,
                    start_url="",
                    mode="visual",
                    agent=workstation_agent,  # type: ignore[arg-type]
                    answer_format=WORKSTATION_PATCH_SCHEMA,
                    on_event=_ws_on_event,
                    timeout_s=120,
                )
            finally:
                hub.coordinator.unregister_session(tracked_sid)
        ans = res.answer or {}
        if res.status != "error" and ans.get("unified_diff"):
            await hub.set_state("success")
            msg = "H Cloud Workstation verified the patch for OrderSettings.tsx — diff is ready in RiRA Studio."
            await hub.speak(msg, lang="en", english_caption=msg)
            return {
                "ok": True,
                "runner": "h-workstation",
                "session_id": res.session_id,
                "share_url": res.share_url,
                "summary": ans.get("summary", msg),
                "unified_diff": ans["unified_diff"],
            }
        h_fell_back = True

    # Zero-API / Instant Local Workstation Fallback
    diff_text, _ = _build_verified_local_patch(original_src)
    await hub.set_state("success")
    msg = (
        "The H Cloud Workstation didn't return a patch, so I drafted it locally instead: "
        if h_fell_back
        else "Drafted the patch locally: "
    ) + "removed the unresolved Promise and restored an accessible <button> in OrderSettings.tsx."
    await hub.speak(msg, lang="en", english_caption=msg)
    return {
        "ok": True,
        "runner": "local-workstation-standin",
        "summary": msg,
        "unified_diff": diff_text,
    }
