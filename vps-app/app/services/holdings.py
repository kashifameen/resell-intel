"""Held stock: what is bought and not sold yet, what it is worth on eBay UK now, and when to sell it.

A holding is an unsold line of the ledger, so there is one list of purchases and nothing is entered twice.

* Values cost nothing where they can: a deal in the app for the same product already has fresh sold prices.
* Otherwise each product is searched once a week, late in the day, with searches nobody else used: never one from the 60%
  reserve, never one kept for the shops, never the last few, and at most ten a day (``HoldingsCheck``).
* When the price crosses what the user wants to sell at, they get one alert. A price we are not sure of says so and why.
* One point a day of what it all cost and would bring in after fees, for the chart.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models import Deal, LedgerEntry, PortfolioPoint, User
from app.services import ebay_uk
from app.services.lego import names_lego_set, names_two_sets, number_in, number_in_post, post_is_accessory
from app.services.payouts import EBAY_BUSINESS, EBAY_PRIVATE, FeeConfig, net_profit_for_platform
from app.services.postage import with_postage
from app.services.price_basis import AI_ESTIMATE, is_verified_url
from app.services.product_key import comparable, plain_title, product_key
from app.services.purchase_match import is_of, still_of
from app.services.sales_speed import LABELS, count_text, rating, sold_in_30_days
from app.services.same_item import agreeing, is_multi, names_product, same_count, same_items, search_words
from app.services.search_guard import HOLDINGS
from app.services.tax import uk_day
from app.services.valuation import CONFIDENCE_LABELS, LOW, Valuation, value_sales

logger = logging.getLogger("resell-intel.holdings")
UK = ZoneInfo("Europe/London")

TICK_SECONDS = 15 * 60
SILENT_HOURS = 2  # after no answer from the price service
CLEAR_OF_TARGET = 0.97  # it must fall this far below the target before a new crossing is news
QUIET_FROM, QUIET_TO = 23, 8  # UK time: selling can wait until the morning
TELL_FOR = timedelta(hours=24)  # an alert that cannot be sent is tried again this long
NO_SALES = "no matching eBay UK sales in the last 90 days"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


# ---- the sums ----------------------------------------------------------------------------------------------------------
def exit_platform(entry: LedgerEntry) -> str:
    """Values are eBay prices, so they are worked out at eBay's costs whatever other site it may be sold on."""
    return EBAY_BUSINESS if entry.target_exit_platform == EBAY_BUSINESS else EBAY_PRIVATE


def fees_for(entry: LedgerEntry, runtime, category: str = "") -> FeeConfig:
    return FeeConfig.from_settings(with_postage(runtime, entry.title, entry.actual_buy_gbp, category))


def unit_net(entry: LedgerEntry, price: float, cfg: FeeConfig) -> float:
    """Profit on one unit sold at ``price``, after fees, postage, packaging and cashback."""
    return net_profit_for_platform(exit_platform(entry), buy_gbp=entry.unit_cost_gbp, sell_gbp=price, cfg=cfg)


def target_price(entry: LedgerEntry, cfg: FeeConfig) -> float | None:
    """The sale price that meets the target: the price itself, or the one that leaves the wanted ROI after all costs."""
    if entry.target_sell_gbp:
        return round(entry.target_sell_gbp, 2)
    if entry.target_roi_pct is None:
        return None
    wanted = entry.unit_cost_gbp * entry.target_roi_pct / 100
    # the profit is a straight line in the price, so two points of it give the price
    at_0, at_100 = (unit_net(entry, p, cfg) for p in (0.0, 100.0))
    kept = (at_100 - at_0) / 100
    return round((wanted - at_0) / kept, 2) if kept > 0 else None


@dataclass
class Holding:
    entry: LedgerEntry
    price: float | None  # what one is worth now
    unit_profit: float | None
    target: float | None
    now: datetime

    @property
    def units(self) -> int:
        return max(1, self.entry.quantity_bought)

    @property
    def cost(self) -> float:
        return round(self.entry.unit_cost_gbp * self.units, 2)

    @property
    def profit(self) -> float | None:
        return None if self.unit_profit is None else round(self.unit_profit * self.units, 2)

    @property
    def value(self) -> float:
        """What it would bring in after fees and postage. Without a price it counts for what it cost."""
        return round(self.cost + (self.profit or 0.0), 2)

    @property
    def roi_pct(self) -> float | None:
        return None if self.profit is None or self.cost <= 0 else round(self.profit / self.cost * 100, 1)

    @property
    def at_target(self) -> bool:
        return bool(self.target and self.price and self.price >= self.target)

    @property
    def progress_pct(self) -> int:
        return min(100, int(round(self.price / self.target * 100))) if self.target and self.price else 0

    @property
    def days_held(self) -> int:
        return max(0, (self.now - (aware(self.entry.bought_at) or self.now)).days)

    @property
    def confidence(self) -> str:
        return CONFIDENCE_LABELS.get(self.entry.value_confidence, "") if self.price else ""

    @property
    def value_age_days(self) -> int | None:
        return None if self.entry.valued_at is None else max(0, (self.now - aware(self.entry.valued_at)).days)

    @property
    def speed(self) -> dict | None:
        count = self.entry.value_sold_30d
        return None if count is None else {"rating": rating(count), "label": LABELS[rating(count)], "text": count_text(count)}


@dataclass
class Portfolio:
    rows: list[Holding] = field(default_factory=list)

    @property
    def units(self) -> int:
        return sum(h.units for h in self.rows)

    @property
    def unpriced_units(self) -> int:
        return sum(h.units for h in self.rows if h.price is None)

    @property
    def cost(self) -> float:
        return round(sum(h.cost for h in self.rows), 2)

    @property
    def value(self) -> float:
        return round(sum(h.value for h in self.rows), 2)

    @property
    def profit(self) -> float:
        return round(self.value - self.cost, 2)

    @property
    def roi_pct(self) -> float | None:
        cost = sum(h.cost for h in self.rows if h.price is not None)
        return round(self.profit / cost * 100, 1) if cost > 0 else None

    @property
    def ready(self) -> list[Holding]:
        return [h for h in self.rows if h.at_target]


def held_entries(db, user_id: int | None = None) -> list[LedgerEntry]:
    """Everything bought and not sold, newest first (of one user, or of all)."""
    query = select(LedgerEntry).where((LedgerEntry.sold_at.is_(None)) | (LedgerEntry.actual_sell_gbp.is_(None)))
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    return list(db.execute(query.order_by(LedgerEntry.bought_at.desc(), LedgerEntry.id.desc())).scalars())


def _categories(db, entries: Iterable[LedgerEntry]) -> dict[str, str]:
    ids = list({e.deal_id for e in entries if e.deal_id})
    out: dict[str, str] = {}
    for start in range(0, len(ids), 400):
        out.update(db.execute(select(Deal.id, Deal.category).where(Deal.id.in_(ids[start:start + 400]))).all())
    return out


def portfolio(db, user_id: int, runtime, entries: list[LedgerEntry] | None = None, now: datetime | None = None) -> Portfolio:
    entries = held_entries(db, user_id) if entries is None else entries
    category, rows = _categories(db, entries), []
    for e in entries:
        cfg = fees_for(e, runtime, category.get(e.deal_id or "", ""))
        price = e.value_gbp or None
        rows.append(Holding(e, price, unit_net(e, price, cfg) if price else None, target_price(e, cfg), now or _now()))
    return Portfolio(rows)


# ---- putting a value on it ---------------------------------------------------------------------------------------------
def put_value(entry: LedgerEntry, v: Valuation, when: datetime, sold_30d: int | None = None) -> None:
    entry.value_gbp, entry.value_low_gbp, entry.value_market_gbp, entry.value_high_gbp = v.price, v.low, v.market, v.high
    entry.value_comps, entry.value_confidence, entry.value_note = v.count, v.confidence, v.why[:300]
    entry.value_sold_30d, entry.valued_at = sold_30d, when


def value_from_deal(entry: LedgerEntry, deal: Deal) -> bool:
    """Use the price a deal of the same product already has, when it is newer than what we know and rests on more than a guess."""
    when = aware(deal.ingested_at)
    if not deal.avg_sold_price_gbp or deal.price_basis == AI_ESTIMATE or deal.bundle_items or when is None:
        return False
    if entry.valued_at is not None and entry.value_gbp:
        age = when - aware(entry.valued_at)
        if age <= timedelta(0) or (deal.price_confidence == LOW and entry.value_confidence not in ("", LOW) and age < timedelta(days=7)):
            return False  # older, or a shakier price than a good one of this week
    price = deal.avg_sold_price_gbp
    put_value(entry, Valuation(price=price, low=deal.value_low_gbp or price, market=deal.value_market_gbp or price,
                               high=deal.value_high_gbp or price, count=deal.comps_used or 0,
                               confidence=deal.price_confidence or LOW,
                               reasons=[deal.confidence_note] if deal.confidence_note else []), when, deal.sold_30d_count)
    return True


def query_for(entry: LedgerEntry, buy_url: str = "") -> tuple[str, str, str]:
    """(eBay search, title to judge the sales by, why it cannot be searched). LEGO goes by its set number and nothing else."""
    title = plain_title(entry.title)
    if is_multi(title) or names_two_sets(title):
        return "", title, "it names several products, so no single price fits"
    if post_is_accessory(f"Title: {title}"):
        return "", title, "it is an accessory made for another product, which would be priced as that product"
    if names_lego_set(title):
        number = number_in(title, f"lego {entry.sku}") or number_in_post(f"Title: {title}", [buy_url] if buy_url else [])
        if not number:
            return "", title, "its LEGO set number is missing: add it to the name"
        return f"lego {number}", title if number in title else f"{title} {number}", ""
    if not names_product(title):
        return "", title, "the name is too short to be sure which product it is: add the model or set"
    return search_words(title), title, ""


def value_from_sales(title: str, sales: list[Any]) -> tuple[Valuation | None, int | None]:
    """(valuation, sales in 30 days) of a holding from one search's results, or (None, None) when none of them is this product."""
    usable = [c for c in sales if c.price_gbp > 0 and is_verified_url(c.url) and same_count(title, c.title)]
    matches = agreeing(title, usable)[:30]
    if not matches:
        return None, None
    return value_sales(title, matches), sold_in_30_days(same_items(title, usable))


# ---- the weekly check --------------------------------------------------------------------------------------------------
Alert = Callable[[int, str, str, bool], Awaitable[bool]]


class HoldingsCheck:
    def __init__(self, settings, session_factory, comps, guard, runtime_for: Callable[[Any, int], Any],
                 alert: Alert | None = None, now: Callable[[], datetime] = _now) -> None:
        self.settings, self.session_factory, self.comps, self.guard = settings, session_factory, comps, guard
        self.log = None  # SearchLog: what every search was for (set in main.py)
        self.runtime_for, self.alert, self._now = runtime_for, alert, now
        self.stats: Counter = Counter()
        self.waiting = 0  # products due for a search
        self._keys: dict[tuple[str, str], str] = {}
        self._silent_until: datetime | None = None
        self._unanswered: Counter = Counter()  # searches that got no answer: next time the other products go first
        self._task: asyncio.Task | None = None
        self._busy = asyncio.Lock()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="holdings-check")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        await asyncio.sleep(60)
        while True:
            with contextlib.suppress(Exception):
                await self.tick()
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self) -> None:
        async with self._busy:
            for step in (self._free, self._search, self._tell, self._draw):
                try:
                    await step()
                except Exception:
                    self.stats["failed"] += 1
                    logger.exception("Holdings check: %s failed", step.__name__)

    # ---- free: prices the app already has --------------------------------------------------------------------------------
    async def _free(self) -> None:
        self.stats["valued_free"] += await asyncio.to_thread(self.value_free)

    def value_free(self, only: int | None = None) -> int:
        """Take the price of the newest deal for the same product. ``only``: just this ledger line (it was just added)."""
        done = 0
        with self.session_factory() as db:
            entries = [e for e in held_entries(db) if only is None or e.id == only]
            if not entries:
                return 0
            for e in entries:
                if e.deal_id and (own := db.get(Deal, e.deal_id)) is not None and self._is(e, own):
                    done += value_from_deal(e, own)
            keys = defaultdict(list)
            for e in entries:
                if key := product_key(e.title):
                    keys[key].append(e)
            since = self._now() - timedelta(days=self.settings.holdings_refresh_days)
            if keys:
                rows = db.execute(select(Deal.id, Deal.title, Deal.buy_url, Deal.owner_user_id, Deal.ingested_at).where(
                    Deal.ingested_at >= since, Deal.avg_sold_price_gbp > 0, Deal.status != "passed",
                    Deal.price_basis != AI_ESTIMATE).order_by(Deal.ingested_at.desc()).limit(3000)).all()
                for row in rows:
                    for e in keys.get(self._key(row.title, row.buy_url), ()):
                        if row.owner_user_id not in (None, e.user_id) or not comparable(e.title, row.title) \
                                or (e.valued_at is not None and aware(e.valued_at) >= aware(row.ingested_at)):
                            continue
                        done += value_from_deal(e, db.get(Deal, row.id))
            self._mark_targets(db, entries, first_look=only is not None)
            db.commit()
        return done

    def _is(self, entry: LedgerEntry, deal: Deal) -> bool:
        """The line may be linked to a deal of something like it (order e-mails), or have been renamed since."""
        if entry.source == "email":  # nobody chose that link: older versions of the app made it on names that were only alike
            return is_of(entry.title, deal, entry.sku)
        return still_of(entry.title, deal, entry.sku)

    async def first_look(self, entry_id: int, *, target: bool = True) -> None:
        """Price a line that was just added or changed from the app's own deals, off the event loop. A target that is met already
        is on the user's screen, so only a later crossing is an alert. The line is saved by now, so a problem here is not one of
        the form: answered with an error, it would be sent again and added twice."""
        def work() -> None:
            self.value_free(only=entry_id)
            if target:
                with self.session_factory() as db:
                    if (entry := db.get(LedgerEntry, entry_id)) is not None:
                        self.target_changed(db, entry)
                        db.commit()

        try:
            await asyncio.to_thread(work)
        except Exception:
            logger.exception("Holding %s is saved, but could not be priced yet", entry_id)

    def _key(self, title: str, url: str) -> str:
        if len(self._keys) > 6000:
            self._keys.clear()
        if (title, url) not in self._keys:
            self._keys[(title, url)] = product_key(title, url or "")
        return self._keys[(title, url)]

    # ---- paid: what is left over, once a week each -----------------------------------------------------------------------
    def allowance(self) -> int:
        """How many searches may go to held stock at this moment."""
        s, comps = self.settings, self.comps
        if not s.holdings_refresh_enabled or comps is None or not (comps.enabled and comps.paid_plan) or comps.paused:
            return 0
        if self._now().hour < s.holdings_refresh_from_hour or (self._silent_until and self._now() < self._silent_until):
            return 0
        return max(0, min(s.holdings_searches_a_day - self.guard.used_by(HOLDINGS), comps.spare() - s.holdings_leave_spare))

    def due(self) -> dict[str, list[tuple[int, str]]]:
        """{search: [(ledger line, title to judge by)]} for what has no price younger than a week, longest waiting first."""
        old = self._now() - timedelta(days=self.settings.holdings_refresh_days)
        out: dict[str, list[tuple[int, str]]] = defaultdict(list)
        with self.session_factory() as db:
            entries = held_entries(db)
            if self.settings.holdings_admins_only:
                admins = set(db.execute(select(User.id).where(User.is_admin.is_(True))).scalars())
                entries = [e for e in entries if e.user_id in admins]

            def last(e: LedgerEntry) -> datetime:
                return max(filter(None, (aware(e.valued_at), aware(e.value_checked_at))), default=datetime.min.replace(tzinfo=timezone.utc))

            waiting = [e for e in sorted(entries, key=last) if last(e) < old]
            urls = dict(db.execute(select(Deal.id, Deal.buy_url).where(Deal.id.in_([e.deal_id for e in waiting if e.deal_id][:400]))).all())
            changed = False
            for e in waiting:
                query, title, why_not = query_for(e, urls.get(e.deal_id or "", ""))
                if query:
                    out[query].append((e.id, title))
                elif not e.value_gbp and e.value_note != f"not priced: {why_not}"[:300]:
                    e.value_note, changed = f"not priced: {why_not}"[:300], True
            if changed:
                db.commit()
        return dict(out)

    async def _search(self) -> None:
        due = await asyncio.to_thread(self.due)
        self.waiting = len(due)
        for query, wanted in sorted(due.items(), key=lambda item: self._unanswered[item[0]]):
            known = ebay_uk.is_cached(query)
            if not known and self.allowance() <= 0:
                break
            if not known:
                self.guard.note(HOLDINGS, 1, spare=True)  # counted first: other searches start while this one waits
                if self.log is not None:
                    self.log.add(HOLDINGS, query, 1, "holding")
            sales = await ebay_uk.sold_from_compsapi(query)
            if sales is None:  # it may have been charged, so it stays counted
                self.stats["no_answer"] += 1
                self._unanswered[query] += 1
                self._silent_until = self._now() + timedelta(hours=SILENT_HOURS)
                break
            self.stats["searched"] += not known
            self._unanswered.pop(query, None)
            self.waiting -= 1
            await asyncio.to_thread(self._store, wanted, sales)

    def _store(self, wanted: list[tuple[int, str]], sales: list[Any]) -> None:
        now = self._now()
        with self.session_factory() as db:
            entries = []
            for entry_id, title in wanted:
                e = db.get(LedgerEntry, entry_id)
                if e is None or e.is_sold:
                    continue
                v, sold_30d = value_from_sales(title, sales)
                e.value_checked_at = now
                if v is not None:
                    put_value(e, v, now, sold_30d)
                    self.stats["valued"] += 1
                else:
                    e.value_confidence, e.value_note = LOW if e.value_gbp else "", NO_SALES
                    self.stats["no_sales"] += 1
                entries.append(e)
            self._mark_targets(db, entries)
            db.commit()

    # ---- targets ---------------------------------------------------------------------------------------------------------
    def _mark_targets(self, db, entries: list[LedgerEntry], first_look: bool = False) -> None:
        """Note which holdings crossed their target since the last price. ``first_look``: the user is on the page and sees it."""
        now, runtimes, category = self._now(), {}, _categories(db, entries)
        for e in entries:
            if not e.value_gbp or (e.target_sell_gbp is None and e.target_roi_pct is None):
                e.target_hit_at = e.target_told_at = None
                continue
            if e.user_id not in runtimes:
                runtimes[e.user_id] = self.runtime_for(db, e.user_id)
            target = target_price(e, fees_for(e, runtimes[e.user_id], category.get(e.deal_id or "", "")))
            if target is None:
                continue
            if e.value_gbp >= target:
                if e.target_hit_at is None:
                    e.target_hit_at, e.target_told_at = now, now if first_look else None
            elif e.value_gbp < target * CLEAR_OF_TARGET:
                e.target_hit_at = e.target_told_at = None

    def target_changed(self, db, entry: LedgerEntry) -> None:
        """The user set a new target: whether it is met already is on their screen, so only a later crossing is an alert."""
        entry.target_hit_at = entry.target_told_at = None
        self._mark_targets(db, [entry], first_look=True)

    async def _tell(self) -> None:
        hour = self._now().astimezone(UK).hour
        if self.alert is None or hour >= QUIET_FROM or hour < QUIET_TO:
            return
        since = self._now() - TELL_FOR
        with self.session_factory() as db:
            entries = [e for e in held_entries(db) if e.target_hit_at is not None and e.target_told_at is None and aware(e.target_hit_at) >= since]
            by_user = defaultdict(list)
            for e in entries:
                by_user[e.user_id].append(e)
            texts = []
            for user_id, own in by_user.items():
                try:
                    texts += [(h.entry.id, user_id, *alert_text(h)) for h in portfolio(db, user_id, self.runtime_for(db, user_id), own, now=self._now()).rows if h.at_target]
                except (ValueError, OverflowError):  # an impossible amount in one ledger must not cost the others their alerts
                    logger.exception("Holdings of user %s cannot be worked out", user_id)
        for entry_id, user_id, title, body, sure in texts:
            try:
                told = await self.alert(user_id, title, body, sure, entry_id)
            except Exception:  # one person's settings must not cost the others the alert
                logger.exception("Holdings alert failed for user %s", user_id)
                told = False
            if not told:
                self.stats["alerts_not_sent"] += 1
                continue
            self.stats["alerts"] += 1
            with self.session_factory() as db:
                if (e := db.get(LedgerEntry, entry_id)) is not None:
                    e.target_told_at = self._now()
                    db.commit()

    # ---- the chart -------------------------------------------------------------------------------------------------------
    async def _draw(self) -> None:
        await asyncio.to_thread(self.draw)

    def draw(self) -> int:
        """Today's point for everyone who holds stock, and a last one at zero for who has just sold everything."""
        day, done = uk_day(self._now()).isoformat(), 0
        with self.session_factory() as db:
            by_user = defaultdict(list)
            for e in held_entries(db):
                by_user[e.user_id].append(e)
            for user_id in db.execute(select(PortfolioPoint.user_id).distinct()).scalars():
                by_user.setdefault(user_id, [])
            for user_id, own in by_user.items():
                last = db.execute(select(PortfolioPoint).where(PortfolioPoint.user_id == user_id)
                                  .order_by(PortfolioPoint.day.desc()).limit(1)).scalar_one_or_none()
                if not own and (last is None or (last.units == 0 and last.day != day)):
                    continue
                try:
                    p = portfolio(db, user_id, self.runtime_for(db, user_id), own, now=self._now())
                except (ValueError, OverflowError):
                    p = None
                if p is None or not all(math.isfinite(v or 0) for v in (p.cost, p.value)):
                    logger.warning("Holdings of user %s cannot be worked out: an impossible amount", user_id)
                    continue  # must not stop everyone else's chart
                point = last if last is not None and last.day == day else PortfolioPoint(user_id=user_id, day=day)
                point.units, point.unpriced_units, point.cost_gbp, point.value_gbp = p.units, p.unpriced_units, p.cost, p.value
                db.add(point)
                done += 1
            db.commit()
        return done

    def status(self) -> dict[str, Any]:
        """Counts only: what anyone holds or what it is worth is never shown on /health."""
        return {"enabled": self.settings.holdings_refresh_enabled, "waiting_for_a_search": self.waiting,
                "searches_today": self.guard.used_by(HOLDINGS), **dict(self.stats)}


def alert_text(h: Holding) -> tuple[str, str, bool]:
    """(title, body, sure). A price we are not sure of asks for a look before listing."""
    e, sure = h.entry, h.entry.value_confidence != LOW
    title = f"{'Time to sell' if sure else 'Check first: may be time to sell'}: {e.title}"
    made = f"Selling {'it' if h.units == 1 else f'all {h.units}'} now would make about £{h.profit:.2f}" + (f" ({h.roi_pct:.0f}% ROI)" if h.roi_pct is not None else "")
    body = f"eBay UK price £{h.price:.2f}, your target £{h.target:.2f}. {made} after fees and postage."
    if h.speed:
        body += f" {h.speed['text']} ({h.speed['label']})."
    if not sure:
        body += f" Low confidence: {e.value_note or 'few sales to go by'}."
    return title, body, sure


def points(db, user_id: int, days: int = 365) -> list[dict[str, Any]]:
    since = (_now() - timedelta(days=days)).date().isoformat()
    rows = db.execute(select(PortfolioPoint).where(PortfolioPoint.user_id == user_id, PortfolioPoint.day >= since)
                      .order_by(PortfolioPoint.day.asc())).scalars()
    return [{"day": p.day, "cost": p.cost_gbp, "value": p.value_gbp, "profit": round(p.value_gbp - p.cost_gbp, 2), "units": p.units,
             "unpriced": p.unpriced_units} for p in rows]
