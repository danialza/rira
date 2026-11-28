#!/usr/bin/env python3
"""Automated CLI rehearsal of the full 3-minute RiRA closed-loop demo against running servers."""

from __future__ import annotations

import asyncio
import time
import httpx

ORCH = "http://127.0.0.1:8000"
SHOP = "http://127.0.0.1:8001"


async def rehearse() -> None:
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=60.0) as http:
        print("1) [0.0s] Resetting stage state (POST /demo/reset)...")
        r = await http.post(f"{ORCH}/demo/reset")
        print("   ->", r.json())

        print("\n2) Act 1 (Customer — Persian): 'ریرا، می‌خوام آدرس تحویل سفارشم رو عوض کنم'")
        await http.post(
            f"{ORCH}/text/turn",
            json={"text": "ریرا، می‌خوام آدرس تحویل سفارشم رو عوض کنم"},
        )

        # Wait until RiRA asks for confirmation
        for _ in range(30):
            await asyncio.sleep(0.4)
            st = (await http.get(f"{ORCH}/health")).json()["state"]
            if st == "confirm":
                break
        print("   -> Avatar turned ORANGE (confirm). Saying 'بله'...")
        await http.post(f"{ORCH}/text/turn", json={"text": "بله"})

        # Wait until incident state triggers
        for _ in range(40):
            await asyncio.sleep(0.5)
            st = (await http.get(f"{ORCH}/health")).json()["state"]
            if st == "incident":
                break
        desk = (await http.get(f"{ORCH}/mock/desk/data")).json()
        print(
            f"   -> Bug caught! Tickets={len(desk['tickets'])}, Open Incidents={len(desk['incidents'])}, Avatar=RED"
        )

        print("\n3) Act 2 (Developer — English): 'RiRA, where are we and what just fired?'")
        w = await http.post(f"{ORCH}/debug/where-are-we?wait=true")
        print("   -> RiRA:", w.json()["result"]["answer"])

        print("\n4) Developer approves: 'Yes' -> MCP legacy_force_update_address + fast text VERIFY...")
        u = await http.post(f"{ORCH}/debug/unblock?wait=true")
        print("   -> Unblock result:", u.json()["result"])

        poll = (await http.get(f"{SHOP}/shop/internal/poll/1042")).json()
        elapsed = time.perf_counter() - t0
        print(f"\n✅ Rehearsal complete in {elapsed:.1f}s!")
        print(f"   Order #1042 live storefront address: {poll['delivery_address']} (via {poll['updated_via']})")


if __name__ == "__main__":
    asyncio.run(rehearse())
