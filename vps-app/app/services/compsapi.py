"""eBay UK sold prices from CompsAPI (compsapi.com), a paid service with 100 free searches a month (user, 21 Dec).

The key is pasted by the admin in Settings -> Integrations, never in .env or the repo. Saving it runs a one-off test on
the same six products as the Apify comparison (6 searches), shown at /api/sold-compare. On the free plan it fills in
when Apify's allowance is out; once the account is on a paid plan (seen from the quota header) it is asked first.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

import httpx

from app.config import Settings
from app.schemas import SoldCompItem

logger = logging.getLogger("resell-intel.compsapi")

SOLD_URL = "https://api.compsapi.com/v1/sold"
FREE_QUOTA = 100
PAID_FROM = 1000  # a monthly quota this size means a paid plan
PAGE = 60  # sales per search: one search costs the same whatever the size
USAGE_URL = "https://api.compsapi.com/v1/usage"  # free call: shows a plan change straight away
REFRESH_SECONDS = 600
TRIAL_ROUND = 2  # 1: all six products. 2: the ones that were mostly accessories, with match=strict
PAUSE_SECONDS = {401: 3600, 403: 3600, 429: 120}


def read_sale(item: Any) -> SoldCompItem | None:
    """A sale in pounds. "price" is US dollars on every site, so a row without a pound price is never used."""
    if not isinstance(item, dict) or str(item.get("native_currency") or "").upper() != "GBP":
        return None
    try:
        price = float(item.get("native_price") or 0)
    except (TypeError, ValueError):
        return None
    item_id = "".join(c for c in str(item.get("item_id") or "") if c.isdigit())
    if price <= 0 or not item_id:
        return None
    return SoldCompItem(
        marketplace="eBay UK", sold_date=str(item.get("last_sold") or "Recent")[:10],
        condition=str(item.get("condition") or "New")[:60],  # accepted offers come at the price really paid
        price_gbp=round(price, 2), title=str(item.get("title") or "")[:280],
        url=f"https://www.ebay.co.uk/itm/{item_id}", image_url=str(item.get("image_url") or item.get("image") or "")[:500])


class CompsApi:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None, now=None) -> None:
        self.settings = settings
        self._client = http_client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.path = Path(settings.version_file_path).with_name("compsapi_usage.json")
        self.trial_path = self.path.with_name("compsapi_trial.json")
        self.stats: dict[str, int] = {}
        self.last_error = ""
        self._paused_until = 0.0
        self._refreshed = 0.0
        self._task: asyncio.Task | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.compsapi_key)

    @property
    def paid_plan(self) -> bool:
        return self.enabled and self._load()["quota"] >= PAID_FROM

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    # ---- allowance: the month's searches spread over the days left -------------------------------------------
    def _load(self) -> dict[str, Any]:
        now = self._now()
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get("month") != month:
            data = {"month": month, "quota": data.get("quota", FREE_QUOTA), "used": 0, "day": day, "today": 0}
        if data["day"] != day:
            data.update(day=day, today=0)
        return data

    def _record(self, resp: httpx.Response, search: bool = True) -> None:
        data = self._load()
        if search and resp.status_code == 200:  # failed searches are free
            data["used"] += 1
            data["today"] += 1
        for key, header in (("quota", "X-Quota-Monthly"), ("used", "X-Quota-Used")):
            value = resp.headers.get(header, "")
            if value.isdigit():
                data[key] = int(value)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not record CompsAPI usage: %s", exc)

    def left_today(self) -> int:
        data, now = self._load(), self._now()
        days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
        left = max(0, data["quota"] - data["used"])
        return min(left, max(0, int((left + data["today"]) / days_left) - data["today"]))

    # ---- lookup ----------------------------------------------------------------------------------------------
    async def _search(self, query: str) -> list[SoldCompItem] | None:
        if time.monotonic() < self._paused_until:
            return None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        try:
            resp = await self._client.get(
                SOLD_URL, headers={"X-API-Key": self.settings.compsapi_key},
                params={"q": query[:300], "site": "UK", "native_price": "1", "condition": "new", "days": "90",
                        "size": str(PAGE), "match": "strict"})
            self._record(resp)
            if resp.status_code != 200:
                self._count(f"http_{resp.status_code}")
                self.last_error = {401: "key not accepted", 403: "key expired or blocked", 429: "limit reached"}.get(
                    resp.status_code, f"HTTP {resp.status_code}")
                self._paused_until = time.monotonic() + PAUSE_SECONDS.get(resp.status_code, 0)
                return None
            items = resp.json().get("items")
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            self._count("failed")
            self.last_error = type(exc).__name__
            return None
        if not isinstance(items, list):
            self._count("bad_response")
            return None
        self._count("ok")
        self.last_error = ""
        return [c for c in (read_sale(i) for i in items) if c is not None]

    async def sold_comps(self, query: str) -> list[SoldCompItem] | None:
        """Recent UK sales of new items, or None when off, out of today's share or failed."""
        query = " ".join((query or "").split())
        if not self.enabled or len(query) < 4:
            return None
        if self.left_today() <= 0:
            await self.refresh_quota()  # a new paid plan is noticed without waiting for tomorrow
        if self.left_today() <= 0:
            self._count("skipped_allowance")
            return None
        return await self._search(query)

    async def refresh_quota(self) -> None:
        if self._refreshed and time.monotonic() - self._refreshed < REFRESH_SECONDS:
            return
        self._refreshed = time.monotonic()
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        try:
            resp = await self._client.get(USAGE_URL, headers={"X-API-Key": self.settings.compsapi_key})
        except httpx.HTTPError:
            return
        if resp.status_code == 200:
            self._record(resp, search=False)

    # ---- one-off test ----------------------------------------------------------------------------------------
    def trial_report(self) -> dict[str, Any]:
        try:
            return json.loads(self.trial_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "running" if self._task and not self._task.done() else "waiting for a key"}

    def start_trial(self) -> None:
        """Called at start-up and when the key is saved; a finished test is not repeated."""
        self._paused_until = 0.0
        if self.enabled and self.trial_report().get("round") != TRIAL_ROUND and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._trial(), name="compsapi-trial")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()

    async def _trial(self) -> None:
        from app.services.fast_price import is_same_item
        from app.services.price_basis import realistic_price
        from app.services.sold_compare import PRODUCTS

        before = self.trial_report()
        rows = []
        for product in PRODUCTS if before.get("state") != "done" else [r["product"] for r in before["rows"]
                                                                       if r["matched"] * 2 < r["returned"]]:
            started = time.monotonic()
            sales = await self._search(product)
            if sales is None:
                logger.info("CompsAPI test stopped: %s", self.last_error)
                return  # not saved, so it runs again when the key is saved again or at the next start
            matches = [c for c in sales if is_same_item(product, c)]
            rows.append({
                "product": product, "seconds": round(time.monotonic() - started, 1), "returned": len(sales),
                "matched": len(matches), "price": realistic_price([c.price_gbp for c in matches])[0] or None,
                "sales": [{"title": c.title[:110], "price": c.price_gbp, "sold": c.sold_date, "match": c in matches}
                          for c in sales[:12]]})
        self.trial_path.write_text(json.dumps({
            "state": "done", "round": TRIAL_ROUND, "first_round": before if before.get("state") == "done" else None,
            "finished_at": self._now().isoformat(), "median_s": median([r["seconds"] for r in rows] or [0]),
            "returned": sum(r["returned"] for r in rows), "matched": sum(r["matched"] for r in rows), "rows": rows,
        }), encoding="utf-8")

    def status(self) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False}
        data = self._load()
        return {"enabled": True, "month_used": data["used"], "month_quota": data["quota"], "left_today": self.left_today(),
                "asked_first": self.paid_plan, "last_error": self.last_error or None,
                "test": self.trial_report().get("state"), **self.stats}
