"""A last look at the market for winners, just before the alert: what they cost on eBay UK right now, and what they
really sell for on Vinted UK. Two CompsAPI requests at the same time, paid plan only, never holding an alert for long.
A winner priced without a sales count (by the hourly check, say) gets a third, so a slow seller is never HIGH PRIORITY.

Before this the Vinted route assumed eBay's price, which often overstated it (Vinted has no seller fee, so it usually
came out as "best"). StockX was tried on 21 and 23 Dec and left out: no UK sales, prices in US dollars.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from app.models import Deal
from app.schemas import SoldCompItem
from app.services import ebay_uk
from app.services.compsapi import ACTIVE_URL, SOLD_URL, CompsApi
from app.services.payouts import FeeConfig, compute_payout_matrix, net_profit_for_platform, EBAY_PRIVATE
from app.services.price_basis import ASK_ESTIMATE, realistic_of
from app.services.sales_speed import sold_in_30_days
from app.services.same_item import agreeing, same_items, search_words

logger = logging.getLogger("resell-intel.market-check")

TIMEOUT_SECONDS = 3.0
FRESH_HOURS = 6
MIN_VINTED = 3
PAGE = 60


def _comp(item: dict[str, Any], price: float, where: str) -> SoldCompItem:
    return SoldCompItem(marketplace=where, sold_date=str(item.get("last_sold") or "now")[:10], price_gbp=round(price, 2),
                        condition=str(item.get("condition") or "New").replace("_", " ")[:60],
                        title=str(item.get("title") or "")[:280], url=str(item.get("url") or "")[:500])


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def live_on_ebay(title: str, items: list[Any]) -> tuple[int, float | None]:
    """How many sellers in the UK have this new right now, and the cheapest price including postage."""
    offers = []
    for item in items:
        if not isinstance(item, dict) or item.get("currency") != "GBP" or "Kingdom" not in str(item.get("location") or ""):
            continue
        price, postage = _number(item.get("price")), _number(item.get("shipping"))
        if price and price > 0 and postage is not None:
            offers.append(_comp(item, price + postage, "eBay UK"))
    same = agreeing(title, offers)
    return len(same), min((c.price_gbp for c in same), default=None)


def sold_on_vinted(title: str, items: list[Any]) -> tuple[int, float | None]:
    """How many recent new-condition Vinted UK sales match, and their usual price (None under three)."""
    sales = []
    for item in items:
        if not isinstance(item, dict) or str(item.get("native_currency") or "").upper() != "GBP" \
                or not str(item.get("condition") or "").startswith("new"):
            continue
        price = _number(item.get("native_price"))
        if price and price > 0:
            sales.append(_comp(item, price, "Vinted UK"))
    same = agreeing(title, sales)
    return len(same), (realistic_of(same)[0] if len(same) >= MIN_VINTED else None)


class MarketCheck:
    def __init__(self, api: CompsApi, settings, session_factory) -> None:
        self.api, self.settings, self.session_factory = api, settings, session_factory
        self.guard = None  # SearchGuard: these searches count towards the channel's day (set in main.py)
        self.log = None  # SearchLog: what every search was for (set in main.py)
        self.stats: Counter = Counter()

    def _due(self, deal: Deal) -> bool:
        if deal.price_basis == ASK_ESTIMATE:  # that price is free because eBay had just been asked and could not say
            return False
        if not (deal.qualified and self.api.paid_plan and self._room(deal) >= 2) or getattr(self.api, "paused", False) \
                or deal.bundle_items or deal.owner_user_id is not None:
            return False
        checked = deal.live_market.get("checked_at")
        try:
            return not checked or datetime.now(timezone.utc) - datetime.fromisoformat(checked) > timedelta(hours=FRESH_HOURS)
        except ValueError:
            return True

    def _room(self, deal: Deal) -> int:
        """Searches this look may use. An unproven shop never uses the ones kept for the others, not even for a winner."""
        if self.guard is not None and self.guard.never(deal.channel_name or ""):
            return 0
        left = self.api.left_today()
        held = self.guard is not None and self.guard.is_held(deal.channel_name or "")
        return min(left, self.guard.room_for_extras()) if held else left

    async def enrich(self, deal: Deal) -> Deal:
        return self.apply(deal, await self.look(deal))

    async def look(self, deal: Deal, timeout: float = TIMEOUT_SECONDS) -> dict[str, Any] | None:
        """Both lookups. None when not due, too slow or failed: an alert is never lost or held up by this."""
        try:
            return await asyncio.wait_for(self._look(deal), timeout) if self._due(deal) else None
        except asyncio.TimeoutError:
            self.stats["too_slow"] += 1
        except Exception:
            self.stats["failed"] += 1
            logger.exception("Market check failed for deal %s", deal.id)
        return None

    async def _look(self, deal: Deal) -> dict[str, Any] | None:
        query = search_words(deal.title)
        if len(query) < 4:
            return None
        known = ebay_uk.is_cached(query)
        count_sales = self._count_missing(deal) and (known or self._room(deal) >= 3)
        if self.guard is not None:
            self.guard.note(deal.channel_name or "", 2 + (count_sales and not known), title=deal.title, url=deal.buy_url or "",
                            big_cut=getattr(deal, "cut_search", False))  # (set in worker.py)
        if self.log is not None:
            self.log.add(deal.channel_name or "", deal.title, 2 + (count_sales and not known), "last_look", deal_id=deal.id)

        # Each request starts at once, in the same step as the check above: winners that arrive together must see each
        # other's searches, or between them they would use the ones kept for the best posts
        def start(request):
            return asyncio.Task(request, loop=asyncio.get_running_loop(), eager_start=True)

        live, vinted, sold_30d = await asyncio.gather(
            start(self.api.fetch(ACTIVE_URL, {  # the price floor keeps accessories from filling the page
                "q": query, "site": "UK", "condition": "new", "format": "bin", "sort": "price_asc", "match": "strict",
                "per_page": str(PAGE), "min_price": f"{deal.avg_sold_price_gbp * 0.5:.2f}"})),
            start(self.api.fetch(SOLD_URL, {
                "source": "vinted", "market": "uk", "q": query, "native_price": "1", "days": "60", "size": str(PAGE)})),
            start(self._sold_30d(deal, query, count_sales)))
        found: dict[str, Any] = {"checked_at": datetime.now(timezone.utc).isoformat()}
        if sold_30d is not None:
            found["sold_30d"] = sold_30d
        if live is not None:
            found["ebay_live"], found["ebay_lowest"] = live_on_ebay(deal.title, live["items"])
        if vinted is not None:
            found["vinted_sales"], found["vinted_price"] = sold_on_vinted(deal.title, vinted["items"])
        if len(found) == 1:
            self.stats["no_answer"] += 1
            return None
        return found

    @staticmethod
    def _count_missing(deal: Deal) -> bool:
        return deal.sold_30d_count is None and deal.stock_urgency != "Hot list" and not (deal.price_basis_note or "").startswith("On the release radar")

    async def _sold_30d(self, deal: Deal, query: str, wanted: bool = True) -> int | None:
        """Recent sales of a winner nobody counted yet. A new release has none to count, and no match at all says more
        about the title than about the product, so both stay unknown rather than slow."""
        if not wanted or not self._count_missing(deal):
            return None
        sales, ok = await ebay_uk.fetch_ebay_uk_sold_comps_checked(query, max_items=PAGE, paid_fallback=True)
        return sold_in_30_days(same_items(deal.title, sales)) if ok else None

    def apply(self, deal: Deal, found: dict[str, Any] | None) -> Deal:
        """The deal with today's market saved on it, or the same deal when there is nothing to add."""
        if not found:
            return deal
        try:
            return self._save(deal.id, found) or deal
        except Exception:
            self.stats["failed"] += 1
            logger.exception("Saving the market check failed for deal %s", deal.id)
            return deal

    def _save(self, deal_id: str, found: dict[str, Any]) -> Deal | None:
        vinted_price = found.get("vinted_price")
        from app.services.postage import with_postage
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        with self.session_factory() as db:
            deal = db.get(Deal, deal_id)
            if deal is None:
                return None
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
            cfg = FeeConfig.from_settings(with_postage(runtime, deal.title, deal.buy_price_gbp, deal.category))
            if found.get("ebay_lowest"):
                found["profit_at_lowest"] = net_profit_for_platform(
                    EBAY_PRIVATE, buy_gbp=deal.buy_price_gbp, sell_gbp=found["ebay_lowest"], cfg=cfg,
                    cashback_gbp=deal.cashback_gbp or 0.0)
            deal.live_market_json = json.dumps(found)
            if found.get("sold_30d") is not None:
                deal.sold_30d_count = found["sold_30d"]
            if "vinted_sales" in found:
                deal.vinted_price_gbp = vinted_price
            payout = compute_payout_matrix(
                deal.buy_price_gbp, deal.avg_sold_price_gbp, cfg, getattr(runtime, "default_cashback_pct", 0.0) or 0.0,
                vinted_price_gbp=deal.vinted_price_gbp)
            best = payout.best
            deal.payout_matrix_json = json.dumps(payout.rows_as_dicts())
            deal.best_exit_platform = best.platform if best else ""
            deal.best_exit_net_gbp = best.net_profit_gbp if best else None
            deal.best_exit_roi_pct = best.roi_pct if best else None
            db.commit()
            db.refresh(deal)
            _ = deal.comps  # loaded before detaching
        self.stats["checked"] += 1
        self.stats["vinted_priced"] += int(vinted_price is not None)
        self.stats["ebay_live_found"] += int(bool(found.get("ebay_live")))
        return deal
