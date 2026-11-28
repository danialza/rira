"""Adapter registry selecting H Cloud, Real Browser (Playwright/Live Web), or Replay dynamically."""

from __future__ import annotations

import logging
import urllib.parse

from orchestrator.adapters.base import AgentRunner, RunResult
from orchestrator.adapters.incidents import incidents_adapter
from orchestrator.adapters.llm import llm_adapter
from orchestrator.adapters.memory import memory_adapter
from orchestrator.adapters.runner_browser import RealWebBrowserRunner
from orchestrator.adapters.runner_h import HAgentRunner
from orchestrator.adapters.runner_replay import ReplayAgentRunner
from orchestrator.adapters.tickets import tickets_adapter
from orchestrator.adapters.voice import voice_adapter
from orchestrator.config import load_settings

logger = logging.getLogger("milo.adapters")

_h_runner = HAgentRunner()
_browser_runner = RealWebBrowserRunner()
_replay_runner = ReplayAgentRunner()


def _is_localhost_url(url: str) -> bool:
    if not url:
        return False
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _is_demo_shop_url(url: str, demo_base_url: str) -> bool:
    if not url:
        return False
    u = url.rstrip("/").lower()
    d = demo_base_url.rstrip("/").lower()
    return u.startswith(d) or "/shop/orders/" in u or "/admin2009" in u


def get_agent_runner(target_url: str = "") -> AgentRunner:
    """Smart runner selector:
    - `h`: Always use H Company Cloud Agents API (`hai-agents`)
    - `browser`: Always use RealWebBrowserRunner (Playwright Chrome + Live HTTP Web Inspector)
    - `replay`: Always use deterministic ReplayAgentRunner
    - `auto` (default):
        1. If `HAI_API_KEY` is configured -> `HAgentRunner` (for BOTH real websites & demo shop!)
        2. Else if `target_url` is any real website outside `demo_app` -> `RealWebBrowserRunner`!
        3. Else (`demo_app` without `HAI_API_KEY`) -> `ReplayAgentRunner` (fast local rehearsal)
    """
    cfg = load_settings()
    mode = cfg.agent_runner

    if mode == "h":
        return _h_runner
    if mode == "browser":
        return _browser_runner
    if mode == "replay":
        return _replay_runner

    if cfg.hai_api_key:
        if _is_localhost_url(target_url):
            logger.warning(
                "Target URL '%s' is localhost (unreachable from H Cloud Browsers). "
                "Start `cloudflared tunnel --url http://localhost:8001` and set DEMO_BASE_URL in .env! "
                "Using local fallback runner for this localhost session.",
                target_url,
            )
        else:
            return _h_runner
    if target_url and not _is_demo_shop_url(target_url, cfg.demo_base_url):
        return _browser_runner
    return _replay_runner


__all__ = [
    "AgentRunner",
    "RealWebBrowserRunner",
    "RunResult",
    "get_agent_runner",
    "incidents_adapter",
    "llm_adapter",
    "memory_adapter",
    "tickets_adapter",
    "voice_adapter",
]
