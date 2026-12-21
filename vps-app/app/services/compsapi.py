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
from typing import Any

import httpx

from app.config import Settings
from app.schemas import SoldCompItem

logger = logging.getLogger("resell-intel.compsapi")

SOLD_URL = "https://api.compsapi.com/v1/sold"
ACTIVE_URL = "https://api.compsapi.com/v1/active"
FREE_QUOTA = 100
PAID_FROM = 1000  # a monthly quota this size means a paid plan
PAGE = 60  # sales per search: one search costs the same whatever the size
USAGE_URL = "https://api.compsapi.com/v1/usage"  # free call: shows a plan change straight away
REFRESH_SECONDS = 600
TRIAL_ROUND = 3  # 1-2: price test, 21 Dec. 3: are Vinted, StockX, their AI junk filter and live listings worth using?
PROBES = [("eBay UK sold, AI labels", SOLD_URL, {"q": q, "site": "UK", "native_price": "1", "condition": "new", "size": "60",
                                                   "match": "strict", "ai": "1"})
          for q in ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokemon 151 Booster Bundle", "LEGO 10316 Rivendell",
                    "Apple AirPods Pro 2nd Generation", "Nintendo Switch 2 Pro Controller", "Riftbound Unleashed Booster Box")]
PROBES += [("eBay UK live", ACTIVE_URL, {"q": q, "site": "UK", "condition": "new", "format": "bin", "sort": "price_asc",
                                          "match": "strict", "per_page": "60"})
           for q in ("Pokemon Prismatic Evolutions Elite Trainer Box", "LEGO 21348 Dungeons Dragons",
                     "Nintendo Switch 2 Pro Controller")]
PROBES += [("Vinted UK sold", SOLD_URL, {"source": "vinted", "market": "uk", "q": q, "native_price": "1", "size": "60"})
           for q in ("Pokemon Elite Trainer Box", "LEGO 10316", "Pokemon Booster Bundle", "Diesel jeans", "Jellycat",
                     "North Face Nuptse")]
PROBES += [("StockX sold", SOLD_URL, {"source": "stockx", "q": q, "size": "40"})
           for q in ("Pokemon Prismatic Evolutions Elite Trainer Box", "LEGO Rivendell")]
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


def is_accessory(item: Any) -> bool:
    """Their AI label says it is a case, part or empty box. Its "lot" label is ignored: it calls single bundles lots."""
    label = item.get("ai") if isinstance(item, dict) else None
    return isinstance(label, dict) and label.get("kind") in ("accessory", "parts", "box_only", "digital", "replica") \
        and (label.get("confidence") or 0) >= 0.9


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
        self._save(data)

    def _save(self, data: dict[str, Any]) -> None:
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

    def has_spare(self) -> bool:
        """Over 40% of today's share left: enough for posts that would otherwise only get the free check."""
        return self.paid_plan and self.left_today() > 0.4 * (self.left_today() + self._load()["today"])

    # ---- lookup ----------------------------------------------------------------------------------------------
    async def fetch(self, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        """One request, if today's share allows it."""
        return await self._get(url, params) if self.enabled and self.left_today() > 0 else None

    async def _get(self, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        if time.monotonic() < self._paused_until:
            return None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        try:
            resp = await self._client.get(url, headers={"X-API-Key": self.settings.compsapi_key}, params=params)
            self._record(resp)
            if resp.status_code != 200:
                self._count(f"http_{resp.status_code}")
                self.last_error = {401: "key not accepted", 403: "key expired or blocked", 429: "limit reached"}.get(
                    resp.status_code, f"HTTP {resp.status_code}")
                self._paused_until = time.monotonic() + PAUSE_SECONDS.get(resp.status_code, 0)
                return None
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            self._count("failed")
            self.last_error = type(exc).__name__
            return None
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            self._count("bad_response")
            return None
        self._count("ok")
        self.last_error = ""
        return body

    async def _search(self, query: str) -> list[SoldCompItem] | None:
        body = await self._get(SOLD_URL, {
            "q": query[:300], "site": "UK", "native_price": "1", "condition": "new", "days": "90", "size": str(PAGE),
            "match": "strict", "ai": "1"})
        if body is None:
            return None
        return [c for c in (read_sale(i) for i in body["items"] if not is_accessory(i)) if c is not None]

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
            try:
                body = resp.json()  # the plan is in the reply, not only in the headers
                quota, used = int(body.get("monthly_quota") or 0), int(body.get("monthly_used") or 0)
            except (ValueError, TypeError, AttributeError):
                return
            if quota > 0:
                self._save({**self._load(), "quota": quota, "used": used})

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
        await self.refresh_quota()
        if not self.paid_plan:  # 17 searches: too many for the free plan
            return
        probes = []
        for kind, url, params in PROBES:
            started = time.monotonic()
            body = await self._get(url, params) or {"items": [], "error": self.last_error}
            probes.append({
                "kind": kind, "q": params["q"], "seconds": round(time.monotonic() - started, 1), "error": body.get("error"),
                "count": len(body["items"]), "total": body.get("total_active"),
                "rows": [{"title": str(i.get("title"))[:110], "gbp": i.get("native_price") if url == SOLD_URL else i.get("price"),
                          "usd": i.get("price") if url == SOLD_URL else None, "currency": i.get("native_currency") or i.get("currency"),
                          "condition": i.get("condition"), "sold": str(i.get("last_sold") or "")[:10], "ship": i.get("shipping"),
                          "from": i.get("location"), "ai": i.get("ai")} for i in body["items"] if isinstance(i, dict)]})
        self.trial_path.write_text(json.dumps({
            "state": "done", "round": TRIAL_ROUND, "finished_at": self._now().isoformat(), "probes": probes}), encoding="utf-8")

    def status(self) -> dict[str, Any]:
        if not self.enabled:
            return {"enabled": False}
        data = self._load()
        return {"enabled": True, "month_used": data["used"], "month_quota": data["quota"], "left_today": self.left_today(),
                "asked_first": self.paid_plan, "last_error": self.last_error or None,
                "test": self.trial_report().get("state"), **self.stats}
