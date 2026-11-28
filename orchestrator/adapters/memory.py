"""3-Tier Memory Adapter:
1. Cognee Cloud (`https://platform.cognee.ai/onboarding` — managed tenant via `cognee.serve` / `CloudClient` with free cloud tokens!)
2. Cognee Local Knowledge Graph (`cognee` 1.6.11 `SearchType.GRAPH_COMPLETION` when `MEMORY=cognee` + `LLM_API_KEY`)
3. SimpleMemory Instant JSON Stand-in (0ms offline fallback)
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

from orchestrator.config import ENV_PATH, ROOT_DIR, load_settings, upsert_env_keys

logger = logging.getLogger("rira.memory")

COGNEE_ONBOARDING_URL = "https://platform.cognee.ai/onboarding"
SIMPLE_MEMORY_PATH = ROOT_DIR / "orchestrator" / "tools" / "simple_memory_store.json"


class SimpleMemoryBackend:
    """Fast local JSON memory with identical interface to CogneeMemory."""

    def __init__(self, store_path: Path = SIMPLE_MEMORY_PATH) -> None:
        self.store_path = store_path
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.store_path.exists():
            self._write_default_seed()

    def _write_default_seed(self) -> None:
        docs: list[dict[str, str]] = []
        customers_path = ROOT_DIR / "seed" / "customers.json"
        if customers_path.exists():
            for c in json.loads(customers_path.read_text(encoding="utf-8")):
                docs.append(
                    {
                        "kind": "customer_profile",
                        "text": (
                            f"Customer {c['name']} (id={c['customer_id']}, language={c['preferred_language']}): "
                            f"active order #{c['active_order_id']}. "
                            f"New delivery address: {c['new_delivery_address']}. "
                            f"Previous address: {c['old_address']}."
                        ),
                    }
                )
        prior_path = ROOT_DIR / "seed" / "prior_tickets.json"
        if prior_path.exists():
            for t in json.loads(prior_path.read_text(encoding="utf-8")):
                docs.append(
                    {
                        "kind": "prior_ticket",
                        "text": (
                            f"Ticket {t['id']} ({t['tag']}) on Order #{t['order_id']}: {t['title']}. "
                            f"Accessibility: {'; '.join(t.get('accessibility_issues', []))}."
                        ),
                    }
                )
        docs.append(
            {
                "kind": "git_commit_graph",
                "text": (
                    "Git commit 0bab676 in demo_company_repo/src/OrderSettings.tsx "
                    "('Refactor OrderSettings button styling and optimistic telemetry gate') "
                    "introduced `await new Promise(() => {})` inside handleUpdateAddress causing the "
                    "Update Address button spinner to freeze indefinitely, and replaced semantic <button> "
                    "with <div className='btn'> lacking role='button'."
                ),
            }
        )
        self.store_path.write_text(json.dumps(docs, indent=2, ensure_ascii=False), encoding="utf-8")

    async def add_documents(self, texts: list[str], reset_first: bool = False) -> None:
        existing: list[dict[str, str]] = []
        if not reset_first and self.store_path.exists():
            try:
                existing = json.loads(self.store_path.read_text(encoding="utf-8"))
            except Exception:
                existing = []
        for t in texts:
            existing.append({"kind": "ingested", "text": t})
        self.store_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")

    async def search(self, query: str, limit: int = 4) -> list[str]:
        if not self.store_path.exists():
            self._write_default_seed()
        docs = json.loads(self.store_path.read_text(encoding="utf-8"))
        q_tokens = set(re.findall(r"[a-z0-9\u0600-\u06ff]+", query.lower()))
        scored: list[tuple[int, str]] = []
        for item in docs:
            text = item.get("text", "")
            t_tokens = set(re.findall(r"[a-z0-9\u0600-\u06ff]+", text.lower()))
            overlap = len(q_tokens & t_tokens)
            scored.append((overlap, text))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        matches = [txt for score, txt in scored if score > 0][:limit]
        return matches if matches else [d.get("text", "") for d in docs[:limit]]


def _cloud_allowed(cfg) -> bool:
    """MEMORY=simple / off is an explicit opt-out, even when Cognee Cloud credentials are present."""
    return cfg.memory not in ("simple", "off", "mock")


async def _import_cognee_off_loop() -> Any:
    """`import cognee` takes ~2s (more on a cold disk). Never pay that on the event loop mid-demo."""
    mod = sys.modules.get("cognee")
    if mod is None:
        mod = await asyncio.to_thread(importlib.import_module, "cognee")
    return mod


def prewarm_cognee_import_blocking() -> None:
    """Called once from a worker thread at orchestrator startup when a Cognee backend is configured."""
    try:
        importlib.import_module("cognee")
        importlib.import_module("cognee.api.v1.serve.cloud_client")
    except Exception as exc:  # optional dependency
        logger.info("Cognee prewarm skipped: %s", exc)


def _normalize_cognee_service_url(raw_url: str) -> str:
    url = (raw_url or "").strip().rstrip("/")
    url = re.sub(r"/api/v1/?$", "", url)
    return url


def _format_cognee_result(r: Any) -> str:
    """Normalize local `SearchResult` objects, `CloudClient` JSON dicts/lists, and strings."""
    if r is None:
        return ""
    if isinstance(r, str):
        return r.strip()
    if isinstance(r, dict):
        for k in ("search_result", "text", "answer", "content", "summary", "chunk_text"):
            if k in r and r[k]:
                val = r[k]
                if isinstance(val, (list, tuple)):
                    return "\n".join(_format_cognee_result(v) for v in val if v)
                return str(val).strip()
        return json.dumps(r, ensure_ascii=False)
    val = getattr(r, "search_result", None)
    if val is not None:
        if isinstance(val, (list, tuple)):
            return "\n".join(_format_cognee_result(v) for v in val if v)
        return str(val).strip()
    if isinstance(r, (list, tuple)):
        return "\n".join(_format_cognee_result(v) for v in r if v)
    return str(r).strip()


class MemoryAdapter:
    """Unified Memory adapter supporting Cognee Cloud, Local Cognee Graph, and SimpleMemory."""

    def __init__(self) -> None:
        self.simple = SimpleMemoryBackend()
        self._cognee_configured_key: str | None = None
        self._cloud_client: Any | None = None
        self._cloud_sig: tuple[str, str, int] | None = None

    def _resolve_cloud_creds(self, cfg) -> tuple[str, str]:
        """Return (service_url, api_key) from .env or saved `~/.cognee/cloud_credentials.json`."""
        if not _cloud_allowed(cfg):
            return "", ""
        url = _normalize_cognee_service_url(cfg.cognee_service_url)
        key = cfg.cognee_api_key.strip()
        if url and key:
            return url, key
        if cfg.memory in ("cognee", "cognee_cloud", "cloud") and "cognee" in sys.modules:
            # Only consult saved CLI credentials once Cognee is already imported (status() must stay instant).
            try:
                from cognee.api.v1.serve.credentials import load_credentials

                saved = load_credentials()
                if saved and saved.service_url and saved.api_key:
                    return _normalize_cognee_service_url(saved.service_url), saved.api_key
            except Exception:
                pass
        return "", ""

    def status(self) -> dict[str, Any]:
        cfg = load_settings()
        cloud_url, cloud_key = self._resolve_cloud_creds(cfg)
        if cloud_url and cloud_key and cfg.memory != "off":
            mode = "cognee_cloud"
        elif cfg.memory == "cognee" and (cfg.llm_api_key or cfg.openai_api_key):
            mode = "cognee_local"
        else:
            mode = "simple"
        return {
            "mode": mode,
            "configured_switch": cfg.memory,
            "service_url": cloud_url or None,
            "has_cloud_api_key": bool(cloud_key),
            "dataset": cfg.cognee_dataset,
            "onboarding_url": COGNEE_ONBOARDING_URL,
        }

    async def _get_cloud_client(self, service_url: str, api_key: str) -> Any:
        loop_id = id(asyncio.get_running_loop())
        sig = (service_url, api_key, loop_id)
        if self._cloud_client is not None and self._cloud_sig == sig:
            return self._cloud_client
        if self._cloud_client is not None:
            try:
                await self._cloud_client.close()
            except Exception:
                pass
        await _import_cognee_off_loop()
        await asyncio.to_thread(importlib.import_module, "cognee.api.v1.serve.cloud_client")
        from cognee.api.v1.serve.cloud_client import CloudClient
        from cognee.api.v1.serve.state import set_remote_client

        client = CloudClient(service_url, api_key)
        set_remote_client(client)
        self._cloud_client = client
        self._cloud_sig = sig
        return client

    async def connect_cloud(self, service_url: str, api_key: str) -> dict[str, Any]:
        """Validate Cognee Cloud tenant URL + API key via `cognee.serve()` and save to `.env`."""
        clean_url = _normalize_cognee_service_url(service_url)
        clean_key = (api_key or "").strip()
        if not clean_url or not clean_key:
            raise ValueError("Both Cognee Cloud Tenant Service URL and API Key are required.")
        if "platform.cognee.ai" in clean_url.lower() and "/onboarding" in clean_url.lower():
            raise ValueError(
                "That URL is the web onboarding dashboard. In platform.cognee.ai, open Connect -> Connection "
                "and copy your Tenant API URL (e.g. https://<your-tenant>.aws.cognee.ai)."
            )

        cognee = await _import_cognee_off_loop()

        client = await cognee.serve(url=clean_url, api_key=clean_key)
        self._cloud_client = client
        self._cloud_sig = (clean_url, clean_key, id(asyncio.get_running_loop()))

        upsert_env_keys(
            {
                "COGNEE_SERVICE_URL": clean_url,
                "COGNEE_API_KEY": clean_key,
                "MEMORY": "cognee",
            }
        )
        load_settings(reload_env=True)
        return {
            "ok": True,
            "mode": "cognee_cloud",
            "service_url": clean_url,
            "tenant_id": getattr(client, "tenant_id", "") or None,
            "dataset": load_settings().cognee_dataset,
        }

    def _prepare_cognee_env(self, cfg) -> None:
        key = cfg.llm_api_key or cfg.openai_api_key
        if key:
            os.environ["LLM_API_KEY"] = key
            os.environ.setdefault("OPENAI_API_KEY", key)
        # Keep Cognee's databases inside the project (gitignored), not inside site-packages.
        os.environ.setdefault("SYSTEM_ROOT_DIRECTORY", str(ROOT_DIR / ".cognee_system"))
        os.environ.setdefault("DATA_ROOT_DIRECTORY", str(ROOT_DIR / ".cognee_data"))

    def _get_cognee(self, cfg):
        """Import Cognee once and push local config explicitly."""
        self._prepare_cognee_env(cfg)
        import cognee

        key = cfg.llm_api_key or cfg.openai_api_key
        if self._cognee_configured_key != key:
            try:
                if key:
                    cognee.config.set_llm_api_key(key)
                    cognee.config.set_embedding_api_key(key)
                cognee.config.set_llm_provider(os.getenv("LLM_PROVIDER", "openai") or "openai")
                cognee.config.set_llm_model(os.getenv("COGNEE_LLM_MODEL", "") or cfg.llm_fast_model)
                cognee.config.system_root_directory(str(ROOT_DIR / ".cognee_system"))
                cognee.config.data_root_directory(str(ROOT_DIR / ".cognee_data"))
            except Exception as exc:
                logger.warning("Cognee config setters failed (continuing with env): %s", exc)
            self._cognee_configured_key = key
        return cognee

    async def add_documents(self, texts: list[str], reset_first: bool = False) -> dict[str, Any]:
        cfg = load_settings()
        await self.simple.add_documents(texts, reset_first=reset_first)

        # Tier 1: Cognee Cloud (auto-activates when COGNEE_SERVICE_URL + COGNEE_API_KEY are set!)
        cloud_url, cloud_key = self._resolve_cloud_creds(cfg)
        if cloud_url and cloud_key and cfg.memory != "off":
            try:
                client = await self._get_cloud_client(cloud_url, cloud_key)
                dataset = cfg.cognee_dataset
                if reset_first:
                    try:
                        await client.forget(dataset=dataset)
                    except Exception:
                        pass
                await client.add(texts, dataset_name=dataset)
                await client.cognify(datasets=[dataset])
                return {
                    "backend": "cognee_cloud",
                    "service_url": cloud_url,
                    "dataset": dataset,
                    "ingested": len(texts),
                }
            except Exception as exc:
                logger.warning("Cognee Cloud ingestion failed, falling back: %s", exc)
                if cfg.memory != "cognee":
                    return {"backend": "simple_fallback", "error": str(exc), "ingested": len(texts)}

        # Tier 2: Local Cognee Graph
        if cfg.memory == "cognee":
            try:
                cognee = await asyncio.to_thread(self._get_cognee, cfg)

                if reset_first and hasattr(cognee, "prune"):
                    try:
                        await cognee.prune.prune_data()
                        await cognee.prune.prune_system(metadata=True)
                    except Exception:
                        pass
                for text in texts:
                    await cognee.add(text, dataset_name=cfg.cognee_dataset)
                await cognee.cognify([cfg.cognee_dataset])
                return {"backend": "cognee", "dataset": cfg.cognee_dataset, "ingested": len(texts)}
            except Exception as exc:
                logger.warning("Cognee ingestion failed, stored in SimpleMemory fallback: %s", exc)
                return {"backend": "simple_fallback", "error": str(exc), "ingested": len(texts)}

        return {"backend": "simple", "ingested": len(texts)}

    async def search(self, query: str, timeout_s: float | None = None) -> dict[str, Any]:
        """Search Cognee Cloud -> Local Cognee Graph -> SimpleMemory (`timeout_s` caps latency)."""
        cfg = load_settings()
        simple_hits = await self.simple.search(query)

        # Tier 1: Cognee Cloud (`POST /api/v1/search` with `GRAPH_COMPLETION` + `CHUNKS` warmup fallback)
        cloud_url, cloud_key = self._resolve_cloud_creds(cfg)
        if cloud_url and cloud_key and cfg.memory != "off":
            try:

                async def _cloud_query() -> list[str]:
                    # Import + client creation count against `timeout_s` too (first call after a cold start).
                    await _import_cognee_off_loop()
                    from cognee import SearchType

                    client = await self._get_cloud_client(cloud_url, cloud_key)
                    raw = await client.search(
                        query,
                        search_type=SearchType.GRAPH_COMPLETION,
                        datasets=[cfg.cognee_dataset],
                        top_k=5,
                    )
                    out = [_format_cognee_result(r) for r in (raw or [])]
                    out = [x for x in out if x]
                    if not out:
                        # If cloud graph is still warming up right after onboarding, pull semantic chunks!
                        raw_chunks = await client.search(
                            query,
                            search_type=SearchType.CHUNKS,
                            datasets=[cfg.cognee_dataset],
                            top_k=5,
                        )
                        out = [x for x in (_format_cognee_result(r) for r in (raw_chunks or [])) if x]
                    return out

                formatted = await (
                    asyncio.wait_for(_cloud_query(), timeout=timeout_s) if timeout_s else _cloud_query()
                )
                if formatted:
                    return {
                        "backend": "cognee_cloud",
                        "service_url": cloud_url,
                        "results": formatted,
                        "supporting_facts": simple_hits,
                    }
            except Exception as exc:
                logger.warning("Cognee Cloud search failed, falling back: %s", exc)

        # Tier 2: Local Cognee Graph — only when Cognee Cloud is NOT the configured backend. With Cloud set,
        # the local graph is empty, so trying it just added another timeout before the customer flow could start.
        if cfg.memory == "cognee" and (cfg.llm_api_key or cfg.openai_api_key) and not (cloud_url and cloud_key):
            try:
                cognee = await asyncio.to_thread(self._get_cognee, cfg)
                from cognee import SearchType

                coro = cognee.search(
                    query_text=query,
                    query_type=SearchType.GRAPH_COMPLETION,
                )
                results = await (asyncio.wait_for(coro, timeout=timeout_s) if timeout_s else coro)
                formatted = [_format_cognee_result(r) for r in (results or [])]
                formatted = [f for f in formatted if f.strip()]
                if formatted:
                    return {
                        "backend": "cognee",
                        "results": formatted,
                        "supporting_facts": simple_hits,
                    }
            except Exception as exc:
                logger.warning("Cognee search failed, returning SimpleMemory hits: %s", exc)

        return {
            "backend": "simple",
            "results": simple_hits,
            "supporting_facts": simple_hits,
        }


memory_adapter = MemoryAdapter()
