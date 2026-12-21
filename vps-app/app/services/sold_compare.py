"""One-off side-by-side test of Apify eBay UK sold-price tools (user, 21 Dec: "run them both concurrently then compare").

Runs once per ROUND on the VPS, where the Apify token lives: every tool gets the same products at the same moment.
Costs about $0.35 of the free plan, each run is capped, and the spend is taken off the app's own monthly allowance.
Results: GET /api/sold-compare. Prices here are never used for deals.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

import httpx

from app.schemas import SoldCompItem
from app.services.fast_price import is_same_item
from app.services.price_basis import realistic_price

logger = logging.getLogger("resell-intel.sold-compare")

ROUND = 1
PER_SEARCH = 5
PRODUCTS = (
    "Pokemon Prismatic Evolutions Elite Trainer Box",
    "Pokemon 151 Booster Bundle Sealed",
    "LEGO 10316 Rivendell",
    "LEGO 21348 Dungeons and Dragons",
    "Apple AirPods Pro 2nd Generation",
    "Nintendo Switch 2 Pro Controller",
)
# name: (dollars per result, dollars per run, input for one search)
TOOLS: dict[str, tuple[float, float, Any]] = {
    "caffein.dev~ebay-sold-listings": (0.004, 0.0, lambda q: {
        "keywords": [q], "ebaySite": "ebay.co.uk", "count": PER_SEARCH, "daysToScrape": 90,
        "itemLocation": "domestic", "exactMatch": False, "includeCompletedListings": True}),
    "topapi~ebay-sold-listings-scraper": (0.00099, 0.0, lambda q: {
        "keywords": [q], "ebaySite": "ebay.co.uk", "itemCondition": "new", "itemLocation": "domestic",
        "daysToScrape": 180, "maxItems": PER_SEARCH}),
    "azzouzana~ebay-sold-comps-scraper": (0.0006, 0.005, lambda q: {
        "target": q, "marketplace": "EBAY-GB", "condition": "new", "maxItems": PER_SEARCH, "sortBy": "ended_recently"}),
    "scrape.badger~ebay-sold-items-scraper": (0.002, 0.0, lambda q: {
        "mode": "Search Sold & Completed", "query": q, "domain": "co.uk", "condition": "new", "max_items": PER_SEARCH}),
    "compsniper~compsniper-ebay-sold-listings": (0.002, 0.0, lambda q: {
        "keywords": [q], "ebaySite": "ebay.co.uk", "itemCondition": "new", "count": PER_SEARCH}),
}


def _first(item: dict, *keys: str) -> Any:
    for key in keys:
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("value") or value.get("amount") or value.get("extracted")
        if value not in (None, "", []):
            return value
    return ""


def read_item(item: Any) -> tuple[SoldCompItem, str] | None:
    """(sale, currency) from any of the tools' row shapes, or None when there is no price or title."""
    if not isinstance(item, dict):
        return None
    raw = str(_first(item, "soldPrice", "sale_price", "price", "finalPrice", "salePrice"))
    try:
        price = float("".join(c for c in raw if c.isdigit() or c == "."))
    except ValueError:
        return None
    title = str(_first(item, "title", "name"))
    if price <= 0 or not title:
        return None
    currency = str(_first(item, "soldCurrency", "currency", "currencyCode")) or ("GBP" if "£" in raw else "")
    return SoldCompItem(
        marketplace="eBay UK", price_gbp=round(price, 2), title=title[:280],
        sold_date=str(_first(item, "endedAt", "soldDate", "sold_date", "date_sold", "soldPeriod", "endDate"))[:40] or "?",
        condition=str(_first(item, "condition", "conditionText"))[:60],
        url=str(_first(item, "url", "itemUrl", "item_link", "link")).split("?")[0][:500],
    ), currency


class SoldCompare:
    def __init__(self, apify, client: httpx.AsyncClient | None = None) -> None:
        self.apify = apify
        self._client = client
        self.path = Path(apify.path).with_name("sold_compare.json")
        self._task: asyncio.Task | None = None

    def report(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "not run"}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")

    async def start(self) -> None:
        if self.apify.enabled and self.report().get("round") != ROUND:
            self._save({"round": ROUND, "state": "running"})  # written first: a restart never pays for it twice
            self._task = asyncio.create_task(self._guarded(), name="sold-compare")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _guarded(self) -> None:
        try:
            await self.run()
        except Exception as exc:
            logger.warning("Sold-price tool comparison failed: %s", type(exc).__name__)
            self._save({**self.report(), "state": "failed", "error": type(exc).__name__})

    async def _one(self, client: httpx.AsyncClient, tool: str, product: str) -> dict[str, Any]:
        per_result, per_run, make_input = TOOLS[tool]
        started = time.monotonic()
        row: dict[str, Any] = {"tool": tool, "product": product, "returned": 0, "matched": 0, "price": None}
        try:
            resp = await client.post(
                f"https://api.apify.com/v2/acts/{tool}/run-sync-get-dataset-items",
                params={"timeout": "90", "memory": "1024", "maxItems": str(PER_SEARCH), "maxTotalChargeUsd": "0.05"},
                headers={"Authorization": f"Bearer {self.apify.settings.apify_token}"}, json=make_input(product))
            row["seconds"] = round(time.monotonic() - started, 1)
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {**row, "seconds": round(time.monotonic() - started, 1), "error": type(exc).__name__}
        if resp.status_code not in (200, 201) or not isinstance(body, list):
            kind = (body.get("error") or {}).get("type", "") if isinstance(body, dict) else ""
            return {**row, "error": f"HTTP {resp.status_code} {kind}".strip()[:120]}
        sales = [s for s in (read_item(i) for i in body) if s]
        matches = [c for c, cur in sales if cur.upper() in ("GBP", "£", "") and is_same_item(product, c)]
        row.update(
            returned=len(body), cost_usd=round(per_run + per_result * len(body), 5), matched=len(matches),
            price=realistic_price([c.price_gbp for c in matches])[0] or None,
            currencies=sorted({cur for _, cur in sales}), fields=sorted(body[0])[:40] if body and isinstance(body[0], dict) else [],
            sales=[{"title": c.title[:110], "price": c.price_gbp, "sold": c.sold_date, "condition": c.condition,
                    "url": c.url, "match": c in matches} for c, _ in sales])
        return row

    async def run(self) -> None:
        client = self._client or httpx.AsyncClient(timeout=120.0)
        rows: list[dict[str, Any]] = []
        try:
            for product in PRODUCTS:  # all tools at once per product; the free plan allows five runs together
                rows += await asyncio.gather(*(self._one(client, tool, product) for tool in TOOLS))
                self._save({"round": ROUND, "state": "running", "rows": rows})
        finally:
            cost = sum(r.get("cost_usd", 0) for r in rows)
            if cost:
                self.apify._spend(round(cost / 0.004))  # in the app's own units, so the free $5 isn't overrun
            if self._client is None:
                await client.aclose()
        summary = {}
        for tool in TOOLS:
            mine = [r for r in rows if r["tool"] == tool]
            summary[tool] = {
                "searches": len(mine), "failed": sum(1 for r in mine if r.get("error")),
                "median_s": round(median(r["seconds"] for r in mine), 1), "returned": sum(r["returned"] for r in mine),
                "matched": sum(r["matched"] for r in mine), "priced_3plus": sum(1 for r in mine if r["matched"] >= 3),
                "cost_usd": round(sum(r.get("cost_usd", 0) for r in mine), 4),
                "prices": {r["product"]: r["price"] for r in mine}}
        self._save({"round": ROUND, "state": "done", "finished_at": datetime.now(timezone.utc).isoformat(),
                    "summary": summary, "rows": rows})
