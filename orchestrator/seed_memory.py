"""Seeds Cognee Knowledge Graph (and SimpleMemory) with:
1. Customer Sara's profile & new Shoreditch address
2. Two prior 'Update Address' spinner freeze tickets
3. `git log -p -3` diff from `demo_company_repo` showing commit 0bab676 in OrderSettings.tsx
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from typing import Any

from orchestrator.adapters.memory import memory_adapter
from orchestrator.config import ROOT_DIR


def _get_git_patch_history() -> str:
    repo_dir = ROOT_DIR / "demo_company_repo"
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_dir), "log", "-p", "-3"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:
        pass
    return (
        "commit 0bab676: Refactor OrderSettings button styling and optimistic telemetry gate "
        "in src/OrderSettings.tsx — added `await new Promise(() => {})` freezing Update Address spinner "
        "and replaced <button> with <div className='btn'> missing role='button'."
    )


async def seed_all_memory(reset_first: bool = True) -> dict[str, Any]:
    customers = json.loads((ROOT_DIR / "seed" / "customers.json").read_text(encoding="utf-8"))
    prior_tickets = json.loads((ROOT_DIR / "seed" / "prior_tickets.json").read_text(encoding="utf-8"))
    git_diff_text = _get_git_patch_history()

    doc_1_customers = "CUSTOMER PROFILES:\n" + json.dumps(customers, indent=2, ensure_ascii=False)
    doc_2_tickets = (
        "RECENT CUSTOMER SUPPORT TICKETS (update-address-freeze cluster):\n"
        + json.dumps(prior_tickets, indent=2, ensure_ascii=False)
    )
    doc_3_git = (
        "GIT REPOSITORY RECENT COMMITS & DIFFS (northstar-shop-web / OrderSettings.tsx):\n"
        + git_diff_text
    )

    res = await memory_adapter.add_documents(
        [doc_1_customers, doc_2_tickets, doc_3_git],
        reset_first=reset_first,
    )
    return res


if __name__ == "__main__":
    result = asyncio.run(seed_all_memory(reset_first=True))
    print("Memory seed complete:", json.dumps(result, indent=2))
