"""eBay UK sold prices via Apify, kept inside the free plan.

scrape.badger/ebay-sold-items-scraper is asked first: in the 21 Dec test (sold_compare.py) it returned the same sales
as caffein.dev at half the price, a little faster, and can ask for new items only. caffein.dev is the backup.

Used only when the home connection can't read eBay, and only for leads the AI has already accepted as real priced
products (so the monthly allowance goes on the leads most likely to be deals). The free Apify plan gives $5 a
month. The allowance is counted in $0.004 units (one caffein.dev result; a scrape.badger result is half a unit), so
APIFY_MONTHLY_RESULTS=1200 is $4.80. The month's
remaining allowance is spread over the days left and released hourly, so it never runs out early in the month.

APIFY_TOKEN goes in the VPS .env; with it unset this is off.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import calendar

import httpx

from app.config import Settings
from app.schemas import SoldCompItem

logger = logging.getLogger("resell-intel.apify")

ACTOR = "caffein.dev~ebay-sold-listings"
RUN_URL = "https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
CHEAP_ACTOR = "scrape.badger~ebay-sold-items-scraper"
UNITS = {CHEAP_ACTOR: 0.5, ACTOR: 1.0}  # allowance units per result
TIMEOUTS = {CHEAP_ACTOR: 45, ACTOR: 120}


class ApifySold:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None, now=None) -> None:
        self.settings = settings
        self._client = http_client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.path = Path(settings.version_file_path).with_name("apify_usage.json")
        self.stats: dict[str, int] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.settings.apify_token) and self.settings.apify_monthly_results > 0

    def _count(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n

    # ---- allowance -----------------------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        now = self._now()
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get("month") != month:
            data = {"month": month, "results": 0, "day": day, "today": 0, "before_today": 0}
        if data.get("day") != day:
            data.update(day=day, today=0, before_today=float(data.get("results", 0)), auctions_today=0, auction_runs_today=0)
        return data

    def _save(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            part = self.path.with_suffix(".tmp")  # a half-written count would read as "nothing used yet"
            part.write_text(json.dumps(data), encoding="utf-8")
            part.replace(self.path)
        except OSError as exc:
            logger.warning("Could not record Apify usage: %s", exc)

    def allowance(self) -> dict[str, Any]:
        data = self._load()
        now = self._now()
        days_in_month = calendar.monthrange(now.year, now.month)[1]
        days_left = days_in_month - now.day + 1
        cap = self.settings.apify_monthly_results
        today_total = max(0.0, (cap - data["before_today"]) / days_left)
        released = today_total * (now.hour + 1) / 24  # hourly, so mornings can't spend the whole day
        return {
            "month_used": int(data["results"]), "month_cap": cap, "today_used": int(data["today"]),
            "today_allowance": round(today_total, 1), "released_so_far": round(released, 1),
            "can_spend": data["today"] + self._check_units() <= released and data["results"] < cap,
            "checks_left_today": max(0, int((min(today_total, cap - data["before_today"]) - data["today"]) / self._check_units())),
        }

    def can_spend_sold(self) -> bool:
        """True when Apify has allowance for an overflow sold-price check (reserving 30% for auctions when enabled)."""
        if not self.enabled:
            return False
        plan = self.allowance()
        if not plan["can_spend"]:
            return False
        if getattr(self.settings, "apify_auctions_enabled", False):
            data = self._load()
            sold_month = max(0.0, float(data.get("results", 0)) - float(data.get("auctions_month", 0)))
            if sold_month + self._check_units() > float(plan["month_cap"]) * 0.70:
                return False
        return True

    def _check_units(self) -> float:
        return max(1, self.settings.apify_results_per_check) * UNITS[CHEAP_ACTOR]

    def _spend(self, n: float) -> None:
        data = self._load()
        data["results"] = float(data["results"]) + n
        data["today"] = float(data["today"]) + n
        self._save(data)

    # ---- the auctions' share of it (services/apify_auctions.py) ----------------------------------------------
    def auction_use(self) -> dict[str, Any]:
        """Results that auctions took today and this month, and what is left of the whole allowance for today."""
        data, plan = self._load(), self.allowance()
        return {"today": int(data.get("auctions_today", 0)), "month": int(data.get("auctions_month", 0)), "runs_today": int(data.get("auction_runs_today", 0)),
                "last_check": str(data.get("auction_check", "")),
                "room": max(0, int(min(plan["month_cap"] - data["results"], plan["today_allowance"] - data["today"])))}

    def take_for_auctions(self, results: int, runs: int = 0) -> bool:
        """Count these results before they are asked for (or give some back: a negative number). False when that could not be written
        down, and then nothing may be asked: a count that is not kept is no cap."""
        data = self._load()
        for name in ("results", "today", "auctions_today", "auctions_month"):
            data[name] = max(0, data.get(name, 0) + results)
        data["auction_runs_today"] = data.get("auction_runs_today", 0) + runs
        self._save(data)
        return self._load().get("auctions_today", 0) == data["auctions_today"]

    def note_auction_check(self, slot: str) -> None:
        data = self._load()
        data["auction_check"] = slot
        self._save(data)

    # ---- lookup --------------------------------------------------------------------------------------------
    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=150.0)
        return self._client

    async def sold_comps(self, query: str) -> list[SoldCompItem] | None:
        """Recent UK sold listings for query, or None when off, out of allowance or failed (nothing charged then)."""
        query = " ".join((query or "").split())
        if not self.enabled or len(query) < 4:
            return None
        if not self.allowance()["can_spend"]:
            self._count("skipped_allowance")
            return None
        items = await self._run(CHEAP_ACTOR, query)
        if items is None:
            self._count("used_backup")
            items = await self._run(ACTOR, query)
        if items is None:
            return None
        comps = [c for c in (self._comp(i) for i in items) if c is not None]
        self._count("ok")
        self._count("results", len(items))
        return comps

    @staticmethod
    def _payload(actor: str, query: str, count: int) -> dict[str, Any]:
        if actor == CHEAP_ACTOR:
            return {"mode": "Search Sold & Completed", "query": query[:120], "domain": "co.uk", "condition": "new",
                    "max_items": count}
        return {
            "keywords": [query[:120]],
            "ebaySite": "ebay.co.uk",
            "count": count,
            "daysToScrape": 90,
            "itemLocation": "domestic",
            "exactMatch": False,
            "includeCompletedListings": True,
        }

    async def _run(self, actor: str, query: str) -> list | None:
        """The tool's rows (charged to the allowance), or None when it failed."""
        count = max(1, self.settings.apify_results_per_check)
        try:
            client = await self._http()
            resp = await client.post(
                RUN_URL.format(actor=actor),
                params={"timeout": str(TIMEOUTS[actor]), "memory": "1024", "maxItems": str(count)},
                headers={"Authorization": f"Bearer {self.settings.apify_token}"},  # header, never in a logged URL
                json=self._payload(actor, query, count),
            )
            if resp.status_code not in (200, 201):
                self._count(f"http_{resp.status_code}")
                logger.info("Apify %s returned HTTP %d for %r", actor, resp.status_code, query)
                return None
            items = resp.json()
        except Exception as exc:
            self._count("failed")
            logger.info("Apify %s failed for %r: %s", actor, query, exc)
            return None
        if not isinstance(items, list):
            self._count("bad_response")
            return None
        self._spend(len(items) * UNITS[actor])  # every returned record is charged
        return items[:count]

    @staticmethod
    def _comp(item: dict) -> SoldCompItem | None:
        if not isinstance(item, dict):
            return None
        try:
            price = float(str(item.get("soldPrice") or item.get("price") or "").replace(",", "").replace("£", ""))
        except ValueError:
            return None
        if price <= 0 or str(item.get("soldCurrency") or item.get("currency") or "GBP").upper() not in ("GBP", "£"):
            return None
        best_offer = bool(item.get("isBestOfferAccepted")) or item.get("listingType") == "best_offer_accepted" \
            or "offer accepted" in str(item.get("buying_format") or "").lower()
        url = str(item.get("url") or "")
        return SoldCompItem(
            marketplace="eBay UK",
            sold_date=str(item.get("endedAt") or item.get("sold_date") or "Recent")[:40],
            # eBay hides accepted Best Offers: the price shown is the asking price, so say so
            condition=(str(item.get("condition") or "")[:40] + (" · Best Offer (asking price)" if best_offer else "")).strip(" ·"),
            price_gbp=round(price, 2),
            title=str(item.get("title") or "")[:280],
            url=url.split("?")[0] if url.startswith("https://www.ebay.co.uk/itm/") else url[:500],
            image_url=str(item.get("thumbnailUrl") or item.get("image") or "")[:500],
        )

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled, **(self.allowance() if self.enabled else {}), **self.stats}
