"""Does StockX have real UK prices for sealed cards and collectibles? One test of five searches, run on the VPS where
the key is (user, 23 Dec). It never runs a second time.

The answer (23 Dec): no. With the UK filter all three sold searches came back empty and live asks were in dollars, so
StockX is no longer offered as a way to sell (services/payouts.py). The full result is at GET /api/sold-compare, "stockx".
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from typing import Any

from app.services.compsapi import ACTIVE_URL, SOLD_URL, CompsApi

logger = logging.getLogger("resell-intel.stockx-check")

UK_SOLD = {"source": "stockx", "market": "uk", "native_price": "1", "days": "90", "size": "60"}
PROBES: list[tuple[str, str, dict[str, str]]] = [
    ("sold UK", SOLD_URL, {**UK_SOLD, "q": "prismatic evolutions elite trainer box"}),
    ("sold UK", SOLD_URL, {**UK_SOLD, "q": "pokemon 151 booster bundle"}),
    ("sold UK", SOLD_URL, {**UK_SOLD, "q": "one piece booster box"}),
    ("sold everywhere", SOLD_URL, {"source": "stockx", "native_price": "1", "days": "90", "size": "60",
                                   "q": "prismatic evolutions elite trainer box"}),
    ("asking now UK", ACTIVE_URL, {"source": "stockx", "market": "uk", "native_price": "1", "per_page": "60",
                                   "q": "prismatic evolutions elite trainer box"}),
]
RAW_KEYS = ("lowest_ask", "highest_bid", "num_asks", "num_bids", "last_sale", "sales_72h", "currency", "region", "market", "order_type")


def _row(item: dict[str, Any]) -> dict[str, Any]:
    keys = ("title", "price", "currency", "native_price", "native_currency", "last_sold", "location", "condition")
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    return {**{k: str(item[k])[:120] for k in keys if item.get(k) is not None},
            **{f"raw_{k}": str(raw[k])[:60] for k in RAW_KEYS if raw.get(k) is not None}}


def summarise(body: dict[str, Any] | None) -> dict[str, Any]:
    if body is None:
        return {"answered": False}
    items = [i for i in body["items"] if isinstance(i, dict)]
    return {"answered": True, "rows": len(items), "currencies": dict(Counter(
        str(i.get("native_currency") or i.get("currency") or "?").upper() for i in items)),
        "source_status": body.get("sources") or body.get("live_status"),
        "titles": dict(Counter(str(i.get("title") or "")[:100] for i in items).most_common(8)),
        "sample": [_row(i) for i in items[:12]]}


class StockxCheck:
    def __init__(self, api: CompsApi) -> None:
        self.api = api
        self.path = api.path.with_name("stockx_check.json")
        self._task: asyncio.Task | None = None

    def report(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "not run"}

    def start(self) -> None:
        if self.api.enabled and self.report()["state"] == "not run" and self._task is None:
            self._task = asyncio.create_task(self._run(), name="stockx-check")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        await self.api.refresh_quota()
        if not self.api.paid_plan:
            return
        self._write({"state": "started"})  # written first: a restart half-way must not spend the searches again
        probes = []
        for name, url, params in PROBES:
            started = time.monotonic()
            body = await self.api._get(url, params)
            probes.append({"what": name, "query": params["q"], **summarise(body),
                           "seconds": round(time.monotonic() - started, 1), "error": self.api.last_error or None})
            self._write({"state": "running", "probes": probes})
        self._write({"state": "done", "finished_at": self.api._now().isoformat(), "probes": probes})

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")
