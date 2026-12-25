"""Live eBay UK auctions through Apify, inside a hard daily cap. Off until the admin switches it on.

topapi/ebay-listings-scraper is asked, which reads eBay's official API with its own keys. We never open eBay ourselves, and we tell
the tool to use no proxies: when it cannot read eBay plainly it is to come back with nothing.

The cap. Every listing it returns counts as one of the 1,200 Apify results a month that the sold-price checks share, and auctions may
take at most ``auction_results_per_day`` of them (20 to begin with, about 600 a month). The most a run can return is counted BEFORE it is
asked for and corrected when it answers. When it does not answer, or when the count cannot be written down, the results stay counted or
nothing is asked. So the worst that can go wrong is that the day ends early. No CompsAPI search is ever made.

Three uses, in this order:
  * auctions the user's saved-search e-mails named without saying when they end or what the bid is
  * the watchlist's best products, each asked for auctions ending within 24 hours, those not looked at for longest first
  * a last look at an auction before its "ends within 2 hours" alert goes out (a fifth of the day is kept for these)
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.services.apify_sold import RUN_URL, ApifySold
from app.services.auction_mail import Listing

logger = logging.getLogger("resell-intel.auctions")

UK = ZoneInfo("Europe/London")
MOST_PER_DAY, MOST_CHECKS = 40, 4  # what Settings accepts: 40 a day is the whole month's allowance
CHECK_HOURS = {1: (17,), 2: (7, 17), 3: (7, 13, 19), 4: (7, 12, 17, 22)}  # UK time
FOR_LAST_LOOKS = 0.2  # of the day's results
PER_PRODUCT = 5  # results one product may take
MOST_RUNS = 30  # a day; a run that finds nothing costs nothing, but it is still a request to somebody's service
RUNS_KEPT = 8  # ... of these, for last looks: checks that find nothing would use up all of them by five o'clock
WITHIN_HOURS = 24
TIMEOUT = 90  # seconds
REFUSED = (401, 402, 403, 404, 429)  # it never ran. A run that ran and failed answers 400, and may have been charged
COST_CEILING = "0.05"  # dollars a run may cost at the very most; five results with their pages cost under one cent

# Never the product itself. Left out by the tool, so they use up nothing of the cap
_LEAVE_OUT = ("light kit", "lighting", "led", "instructions", "manual", "empty", "stand", "custom", "compatible", "sticker", "stickers", "replacement", "spares", "sleeves", "joblot")
_ABROAD_RE = re.compile(r"\b(?:china|hong\s*kong|united\s+states|usa|germany|france|italy|spain|poland|japan|korea|netherlands|belgium|australia|canada|taiwan|singapore|india|ireland,\s*republic|lithuania|latvia|ukraine)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Target:
    """One product to look for: what to search, and the highest bid worth making."""

    query: str
    most: float
    title: str
    items: tuple[int, ...] = ()  # the watchlist entries it stands for


class ApifyAuctions:
    def __init__(self, settings: Settings, apify: ApifySold, limits: Callable[[], tuple[int, int]], http_client: httpx.AsyncClient | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        """``limits``: results and checks a day, as the admin has set them."""
        self.settings, self.apify, self.limits = settings, apify, limits
        self._client, self._owns = http_client, http_client is None
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.stats: Counter[str] = Counter()
        self.last_problem = ""
        self._ran = False  # whether the last thing asked for may have run (and been charged), answer or not
        self._failed: Counter[str] = Counter()  # item numbers in runs that failed

    @property
    def enabled(self) -> bool:
        return bool(self.settings.apify_auctions_enabled and self.apify.enabled and self.per_day > 0)

    @property
    def per_day(self) -> int:
        return max(0, min(MOST_PER_DAY, int(self.limits()[0] or 0)))

    @property
    def checks(self) -> int:
        return max(1, min(MOST_CHECKS, int(self.limits()[1] or 1)))

    async def stop(self) -> None:
        if self._owns and self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---- the cap ---------------------------------------------------------------------------------------------------------
    def room(self, last_look: bool = False) -> int:
        """Results that may still be asked for now."""
        if not self.enabled:
            return 0
        use = self.apify.auction_use()
        if use["runs_today"] >= MOST_RUNS - (0 if last_look else RUNS_KEPT):
            return 0
        kept_back = 0 if last_look else math.ceil(self.per_day * FOR_LAST_LOOKS) if self.per_day > 1 else 0
        return max(0, min(self.per_day - kept_back - use["today"], use["room"]))

    def slot(self) -> str:
        """The check that is due by now, "2026-12-25 17", or "" before the day's first."""
        now = self._now().astimezone(UK)
        due = [h for h in CHECK_HOURS[self.checks] if h <= now.hour]
        return f"{now:%Y-%m-%d} {due[-1]:02d}" if due else ""

    def due(self) -> bool:
        slot = self.slot() if self.enabled else ""
        return bool(slot) and slot > self.apify.auction_use()["last_check"]

    def share(self) -> tuple[int, int]:
        """What this check may use, results and runs: the later ones of the day get as much."""
        now = self._now().astimezone(UK)
        left = sum(1 for h in CHECK_HOURS[self.checks] if h > now.hour) + 1
        return math.ceil(self.room() / left), math.ceil(max(0, MOST_RUNS - RUNS_KEPT - self.apify.auction_use()["runs_today"]) / left)

    # ---- asking ----------------------------------------------------------------------------------------------------------
    async def check(self, targets: list[Target], missing: list[str]) -> tuple[list[tuple[Listing, Target | None]], list[int], list[str]]:
        """One check: the auctions found, the watchlist entries that were looked for, and the numbers in ``missing`` (from e-mails) that
        were asked about."""
        self.apify.note_auction_check(self.slot())  # first: a crash half way must not start it again and again
        (left, runs), found, looked, asked = self.share(), [], [], []
        if missing and left > 0:
            asked, runs, self._ran = missing[:max(1, left // 2)], runs - 1, False
            rows = await self.look_at(asked, last_look=False)
            if rows is None:  # once more next time, but not for ever: one bad number may be what makes the whole group fail
                self._failed.update(asked if self._ran else [])
                asked = [n for n in asked if self._failed[n] > 1]
            else:
                found += [(row, None) for row in rows]
            left -= len(rows or ())
        for target in targets:
            if left <= 0 or runs <= 0:
                break
            runs, self._ran = runs - 1, False
            rows = await self._ask(self._search(target, min(left, PER_PRODUCT)), min(left, PER_PRODUCT), last_look=False)
            if rows is None:  # switched off, out of allowance or not answering: nothing more now
                looked += target.items if self._ran else ()  # ... and the others first next time, or one that always fails would keep them all waiting
                break
            looked += target.items
            left -= len(rows)
            found += [(row, target) for row in map(self.listing, rows) if row is not None]
        self.stats["checks"] += 1
        self.stats["found"] += len(found)
        return found, looked, asked

    async def look_at(self, numbers: list[str], last_look: bool = True) -> list[Listing] | None:
        """These auctions as they stand now. None when they could not be asked for."""
        numbers = [n for n in dict.fromkeys(numbers) if re.fullmatch(r"\d{9,15}", n)][:self.room(last_look)]
        if not numbers:
            return None
        rows = await self._ask({"itemUrls": numbers}, len(numbers), last_look)
        return None if rows is None else [row for row in map(self.listing, rows) if row is not None and row.number in numbers]

    @staticmethod
    def _search(target: Target, count: int) -> dict[str, Any]:
        own = target.title.lower()
        return {"keywords": [target.query[:100]], "itemCondition": "new", "conditionId": "1000", "buyingFormat": "auction", "maxPrice": max(1, math.floor(target.most)),
                "sortBy": "endingSoonest", "endingWithinHours": WITHIN_HOURS, "itemLocation": "domestic", "locatedIn": "GB", "titleMustMatchQuery": True,
                "excludeKeywords": [w for w in _LEAVE_OUT if w not in own], "includePartialMatches": False, "maxItemsPerSearch": count, "maxPages": 1}

    async def _ask(self, what: dict[str, Any], count: int, last_look: bool) -> list[dict] | None:
        """At most ``count`` rows, or None when nothing was or could be asked."""
        if count <= 0 or count > self.room(last_look):
            return None
        if not self.apify.take_for_auctions(count, runs=1):
            self.last_problem = "stop: the count of results could not be written down, so nothing is asked"
            logger.warning("Auction check: %s", self.last_problem)
            return None
        self.stats["runs"] += 1
        self._ran = True
        body = {"ebaySite": "ebay.co.uk", "includeItemDetails": True, "includeSummary": False, "maxItems": count, "proxyConfiguration": {"useApifyProxy": False}, **what}
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=TIMEOUT + 30.0)
            resp = await self._client.post(RUN_URL.format(actor=self.settings.apify_auction_actor), json=body,
                                           params={"timeout": str(TIMEOUT), "memory": "1024", "maxItems": str(count), "maxTotalChargeUsd": COST_CEILING},
                                           headers={"Authorization": f"Bearer {self.settings.apify_token}"})  # never in the address, which gets logged
            rows = resp.json() if resp.status_code in (200, 201) else None
        except Exception as exc:  # it may have run and been charged: the results stay counted
            self.stats["no_answer"] += 1
            self.last_problem = f"Apify did not answer ({type(exc).__name__})"
            logger.info("Auction check: %s", self.last_problem)
            return None
        if not isinstance(rows, list):
            self.stats[f"http_{resp.status_code}"] += 1
            self.last_problem = f"Apify answered HTTP {resp.status_code}"
            if resp.status_code in REFUSED:
                self.apify.take_for_auctions(-count)
                self._ran = False
            logger.info("Auction check: %s", self.last_problem)
            return None
        self.last_problem = ""
        if len(rows) != count:  # what came is what is charged, more than asked for included
            self.apify.take_for_auctions(len(rows) - count)
        self.stats["results"] += len(rows)
        return [r for r in rows if isinstance(r, dict)]

    # ---- its answer ------------------------------------------------------------------------------------------------------
    def listing(self, row: dict[str, Any]) -> Listing | None:
        """One of its rows. None for anything that is not in pounds, not in the UK or has no number."""
        number = str(row.get("itemId") or "")
        if not re.fullmatch(r"\d{9,15}", number) or str(row.get("currency") or "GBP").upper() != "GBP" or _ABROAD_RE.search(str(row.get("itemLocation") or "")):
            return None
        price = _amount(row.get("currentBid"))
        kind = str(row.get("listingType") or "").lower()
        return Listing(
            number=number, title=" ".join(str(row.get("title") or "").split())[:300], price_gbp=price if price is not None else _amount(row.get("price")), postage_gbp=_amount(row.get("shippingCost")),
            bids=_whole(row.get("bidCount")), ends_at=self._ends(row), seller=str(row.get("sellerUsername") or "")[:80], seller_score=_whole(row.get("sellerFeedbackScore")),
            seller_pct=_amount(row.get("sellerFeedbackPercentage")), condition="Brand New" if str(row.get("conditionId") or "") == "1000" else str(row.get("condition") or "")[:60],
            kind="auction" if "auction" in kind else "fixed" if kind else "")

    def _ends(self, row: dict[str, Any]) -> datetime | None:
        text = str(row.get("listingEndsAt") or "")
        try:
            ends = datetime.fromisoformat(text.replace("Z", "+00:00"))
            ends = ends if ends.tzinfo else ends.replace(tzinfo=timezone.utc)
        except ValueError:
            left = _amount(row.get("timeLeftSeconds"))
            if left is None:
                return None
            ends = self._now() + timedelta(seconds=min(left, 40 * 86400))
        return ends.astimezone(timezone.utc)

    # ---- /health and Settings ----------------------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        use = self.apify.auction_use() if self.apify.enabled else {"today": 0, "month": 0, "runs_today": 0}
        return {"enabled": self.enabled, "today_used": use["today"], "today_cap": self.per_day, "month_used": use["month"], "runs_today": use["runs_today"],
                "checks_a_day": self.checks, "last_problem": self.last_problem, **self.stats}


def _amount(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).replace(",", "").replace("£", "").replace("%", "").strip())
    except ValueError:
        return None
    return round(number, 2) if math.isfinite(number) and 0 <= number < 1_000_000 else None


def _whole(value: Any) -> int | None:
    number = _amount(value)
    return int(number) if number is not None else None
