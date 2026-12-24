"""Which channels are worth their searches, when the profitable drops land, and what other rules would have done.

Everything here is read from the app's own database. Nothing is searched, asked or fetched: a replay of last month under
other limits costs nothing.

The app keeps every deal it priced. What each paid search was for is only kept since services/search_log.py exists. Before
that it is worked out: one search for a deal priced from eBay sales, two for a winner's last look, and one for a post in the
fortnight's log of posts that found no usable sales. The page says from which day on the counts are complete.

An alert here is one the admin's own Alerts page lets out: a deal over the bar is not enough.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.models import BlockedPost, Deal, LedgerEntry, MutedProduct, SearchEvent, SoldComp
from app.services.alert_tier import HIGH, alert_tier
from app.services.card_box import is_release_box, newly_out
from app.services.dead_links import FIGURES
from app.services.gems import is_gem
from app.services.mutes import key_of
from app.services.price_basis import VERIFIED
from app.services.sales_speed import STEADY_FROM
from app.services.search_guard import HOLDINGS, OVER_CAP, RESERVED, WEEKLY_CHECK, bucket, is_strict
from app.services.search_log import HOLDING, LAST_LOOK, NO_PRICE, PRICED, REFUSED, WON
from app.services.valuation import LOW, floor_net, sale_day
from app.services.worker import get_admin_user_id

UK = ZoneInfo("Europe/London")
PERIODS = (7, 14, 30, 90)
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
LOOK = 2  # searches in a winner's last look (services/market_check.py)
FAST_CHECK, REUSED = "eBay UK sold listings (fast", "Saved price"
BY_NUMBERS = ("Net profit £", "Net ROI ", "Net loss of £")  # not a win only because of its profit; anything else is not for sale again
NO_ANSWER, TOO_THIN = "not_priced_no_ebay", "no_margin_at_rrp"  # eBay never answered, so nothing was paid; dropped on arrival
STOCK_CHECK = timedelta(minutes=15)  # sold out this soon after it came in: the check before the alert found it
MAX_DEALS = 40_000
CACHE_SECONDS = 60
NAMES = {HOLDINGS: "Your own stock, priced again", WEEKLY_CHECK: "Weekly release check"}


def utc(when: datetime) -> datetime:
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)


@dataclass(slots=True)
class Priced:
    """A deal, with what the rules look at."""

    id: str
    title: str
    net: float  # the lower of the usual route and the best one: an alert needs both over the bar
    roi: float
    sold_30d: int | None
    is_new: bool  # a release box that has only just begun to sell: a low count says nothing yet
    score: int  # price confidence, 0 to 100
    box: bool
    replayable: bool  # it was a win, or it only missed on its numbers
    won: bool
    solid: bool  # a proven winner
    drop_at: datetime  # when it was posted, UK time
    high: bool = True  # HIGH PRIORITY, once it is over the bar
    gem: bool = False
    category: str = ""
    held: bool = False  # muted by the admin, or already sold out: no alert under any rules


@dataclass(slots=True)
class Check:
    """One post whose product had its price looked up, or was refused a search."""

    at: datetime
    channel: str
    searches: int
    outcome: str
    favoured: bool = False
    look: int = 0
    reason: str = ""
    title: str = ""
    reused: bool = False  # priced from what an earlier check had found
    deal: Priced | None = None


@dataclass
class History:
    since: datetime
    checks: list[Check] = field(default_factory=list)
    counted_from: datetime | None = None  # searches and dead ends are complete from here on
    recorded_from: datetime | None = None  # and written down one by one from here on
    unproven_shops: set[str] = field(default_factory=set)
    sent: int = 0  # deals an alert really went out for
    dropped: int = 0  # posts that could not reach the profit bar of that day, so they never became a deal

    @property
    def wins(self) -> list[Check]:
        return [c for c in self.checks if c.deal is not None and c.deal.won]

    @property
    def complete(self) -> bool:
        return self.counted_from is not None and self.counted_from <= self.since + timedelta(hours=24)


def _dropped(posted: datetime | None, came_in: datetime) -> datetime:
    """When it was posted. A feed can carry a post from days ago: then the moment it reached the app counts."""
    came_in = utc(came_in)
    if posted is not None and timedelta(0) <= came_in - utc(posted) <= timedelta(hours=12):
        came_in = utc(posted)
    return came_in.astimezone(UK)


def _just_released(db, rows: Iterable[Any]) -> set[str]:
    few = {r.id: r for r in rows if r.sold_30d_count is not None and is_release_box(r.title or "")}
    days, ids = defaultdict(list), list(few)
    for n in range(0, len(ids), 500):
        for deal_id, sold in db.execute(select(SoldComp.deal_id, SoldComp.sold_date).where(SoldComp.deal_id.in_(ids[n:n + 500]))):
            days[deal_id].append(sale_day(sold))
    return {i for i, r in few.items() if newly_out(r.title, days[i], utc(r.ingested_at).date())}


def _as_alerted(row: Any) -> SimpleNamespace:
    """The deal with the figures it had when it came in, where a move to a dearer shop has written over them."""
    deal = SimpleNamespace(**row._mapping)
    before = json.loads(deal.before_move_json or "{}")
    vars(deal).update({k: before[k] for k in FIGURES if k in before})
    return deal


def _alert_facts(deal: SimpleNamespace, fresh: bool, muted: Callable[[Any], bool]) -> dict:
    """What decides on an alert besides the bars: its tier, whether it is a gem, and whether it was held back anyway."""
    sold_out = deal.qualified and deal.notified_at is None and deal.link_status in ("sold", "expired") and deal.link_dead_since is not None \
        and utc(deal.link_dead_since) - utc(deal.ingested_at) <= STOCK_CHECK
    over = SimpleNamespace(**{**vars(deal), "qualified": True, "link_status": "", "comps": [None] * deal.prices,
                              **({"sold_30d_count": None, "stock_urgency": "Hot list"} if fresh else {})})  # new today, whatever the date is now
    over.is_gem = bool(deal.is_gem or not deal.qualified and is_gem(over))  # only a winner is ever marked as one
    return {"high": alert_tier(over).name == HIGH, "gem": over.is_gem, "category": deal.category or "", "held": bool(sold_out or muted(deal))}


def _muted(db) -> Callable[[Any], bool]:
    rows = db.execute(select(MutedProduct.product_key, MutedProduct.created_at, MutedProduct.until).where(MutedProduct.user_id == get_admin_user_id(db))).all()
    if not rows:
        return lambda deal: False
    keys = {key: (utc(start), utc(end)) for key, start, end in rows}
    return lambda deal: (span := keys.get(key_of(deal.title, deal.buy_url))) is not None and span[0] <= utc(deal.ingested_at) < span[1]


def load(session_factory, days: int, *, is_favoured: Callable[[str, str], bool] = lambda channel, title: False,
         is_held: Callable[[str], bool] = is_strict, now: datetime | None = None) -> History:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    history = History(since)
    with session_factory() as db:
        first = db.execute(select(func.min(SearchEvent.at))).scalar_one()
        recorded = history.recorded_from = utc(first) if first is not None else None
        rows = [_as_alerted(r) for r in db.execute(
            select(Deal.id, Deal.title, Deal.channel_name, Deal.posted_at, Deal.ingested_at, Deal.net_profit_gbp, Deal.net_roi_pct,
                   Deal.best_exit_net_gbp, Deal.best_exit_roi_pct, Deal.avg_sold_price_gbp, Deal.value_low_gbp, Deal.sold_30d_count,
                   Deal.confidence_score, Deal.price_confidence, Deal.price_basis, Deal.model_used, Deal.qualified, Deal.disqualification_reason,
                   func.instr(Deal.live_market_json, '"checked_at"').label("looked"), Deal.owner_user_id, Deal.confidence_note, Deal.buy_price_gbp, Deal.cashback_gbp,
                   Deal.stock_urgency, Deal.link_status, Deal.link_dead_since, Deal.also_at_json, Deal.seen_in, Deal.is_gem, Deal.price_signal, Deal.retailer,
                   Deal.buy_url, Deal.category, Deal.saturation_label, Deal.notified_at, Deal.before_move_json,
                   select(func.count()).where(SoldComp.deal_id == Deal.id).scalar_subquery().label("prices"))
            .where(Deal.ingested_at >= since, Deal.owner_user_id.is_(None), Deal.status != "passed", Deal.source_platform != "vinted")
            .order_by(Deal.ingested_at.desc()).limit(MAX_DEALS))]
        events = db.execute(select(SearchEvent.at, SearchEvent.channel, SearchEvent.title, SearchEvent.searches, SearchEvent.outcome, SearchEvent.reason,
                                   SearchEvent.deal_id, SearchEvent.favoured).where(SearchEvent.at >= since)).all()
        before = min(recorded, now) if recorded is not None else now
        blocked, oldest = [], None
        if before > since:
            oldest = db.execute(select(func.min(BlockedPost.day))).scalar_one()
            blocked = db.execute(select(BlockedPost.last_at, BlockedPost.channel, BlockedPost.title, BlockedPost.reason, BlockedPost.why)
                                 .where(BlockedPost.last_at >= since, BlockedPost.last_at < before,
                                        (BlockedPost.why.startswith("searched:") & (BlockedPost.reason != NO_ANSWER)) | BlockedPost.reason.in_((OVER_CAP, RESERVED)))).all()
        history.dropped = db.execute(select(func.count()).where(BlockedPost.reason == TOO_THIN, BlockedPost.last_at >= since)).scalar_one()
        history.sent = sum(r.notified_at is not None for r in rows)
        new, muted = _just_released(db, rows), _muted(db)
        sold_well = {i for (i,) in db.execute(select(LedgerEntry.deal_id).where(LedgerEntry.realized_profit_gbp > 0, LedgerEntry.deal_id.is_not(None)))}

    searched: dict[str, tuple[int, bool]] = {}
    looks: Counter = Counter()
    for e in events:
        if e.deal_id and e.outcome == LAST_LOOK:
            looks[e.deal_id] += e.searches
        elif e.deal_id:
            n, favoured = searched.get(e.deal_id, (0, False))
            searched[e.deal_id] = (n + e.searches, favoured or e.favoured)
    known = set()
    for r in rows:
        at, channel = utc(r.ingested_at), bucket(r.channel_name or "")
        counted = recorded is not None and at >= recorded
        speed, fresh = r.sold_30d_count, r.id in new
        net = min(r.net_profit_gbp, r.best_exit_net_gbp if r.best_exit_net_gbp is not None else r.net_profit_gbp)
        roi = min(r.net_roi_pct, r.best_exit_roi_pct if r.best_exit_roi_pct is not None else r.net_roi_pct)
        real = r.price_basis == VERIFIED and (r.price_confidence or LOW) != LOW and floor_net(r) > 0
        replayable = bool(r.qualified) or (r.disqualification_reason or "").startswith(BY_NUMBERS)
        deal = Priced(r.id, r.title, float(net or 0), float(roi or 0), speed, fresh, int(r.confidence_score or 0), is_release_box(r.title or ""),
                      replayable, bool(r.qualified), r.id in sold_well or (real and (fresh or speed is None or speed >= STEADY_FROM)),
                      _dropped(r.posted_at, r.ingested_at), **(_alert_facts(r, fresh, muted) if replayable else {}))
        used, favoured = searched.get(r.id, (0, False))
        look = looks.get(r.id, 0)
        if not counted and r.id not in searched:
            used = int((r.model_used or "").startswith(FAST_CHECK))
            look = look or LOOK * bool(r.looked)
        known.add(r.id)
        history.checks.append(Check(at, channel, used, WON if r.qualified else PRICED, favoured or (r.id not in searched and is_favoured(channel, r.title)), look,
                                    title=r.title, reused=(r.model_used or "").startswith(REUSED), deal=deal))
    for e in events:
        if e.deal_id not in known or not e.deal_id:  # no deal came of it, or the deal has been taken off since
            history.checks.append(Check(utc(e.at), e.channel, e.searches, e.outcome, e.favoured, reason=e.reason, title=e.title))
    for b in blocked:
        channel, refused = bucket(b.channel), b.reason in (OVER_CAP, RESERVED)
        history.checks.append(Check(utc(b.last_at), channel, 0 if refused else 1, REFUSED if refused else NO_PRICE, is_favoured(channel, b.title), reason=b.reason, title=b.title))
    history.checks.sort(key=lambda c: c.at)
    history.unproven_shops = {c.channel for c in history.checks if is_strict(c.channel) and is_held(c.channel)}
    starts = [datetime.combine(date.fromisoformat(oldest), datetime.min.time(), timezone.utc)] if oldest else []
    starts += [recorded] if recorded is not None else []
    history.counted_from = max(since, min(starts)) if starts else None
    return history


# ---- channels ------------------------------------------------------------------------------------------------------
@dataclass
class ChannelRow:
    name: str
    searches: int = 0
    looked_up: int = 0  # posts a search was used for
    dead_ends: int = 0
    wins: int = 0
    free_wins: int = 0  # known from an earlier check, so no search was needed
    refused: int = 0
    profit: float = 0.0
    proven: bool = False
    cap: int | None = None

    @property
    def label(self) -> str:
        return NAMES.get(self.name, f"#{self.name}" if self.name else "Unknown channel")

    @property
    def per_100(self) -> float | None:
        return round((self.wins - self.free_wins) / self.searches * 100, 1) if self.searches else None

    @property
    def dead_share(self) -> float | None:
        return round(self.dead_ends / self.looked_up * 100, 1) if self.looked_up else None

    @property
    def average(self) -> float | None:
        return round(self.profit / self.wins, 2) if self.wins else None


def channels(history: History) -> tuple[ChannelRow, list[ChannelRow]]:
    """The total and one line for each channel, best first. From the day on that dead ends were kept, or a channel would look
    better the further back one goes."""
    total, rows = ChannelRow(""), {}
    for c in history.checks:
        if history.counted_from is not None and c.at < history.counted_from:
            continue
        row = rows.setdefault(c.channel, ChannelRow(c.channel))
        for r in (row, total):
            r.searches += c.searches + c.look
            if c.outcome == REFUSED:
                r.refused += 1
            elif c.outcome not in (LAST_LOOK, HOLDING):
                r.looked_up += c.searches > 0
                r.dead_ends += c.searches > 0 and c.outcome == NO_PRICE
            if c.deal is not None and c.deal.won:
                r.wins += 1
                r.free_wins += c.searches == 0
                r.profit += c.deal.net
    kept = [r for r in rows.values() if r.searches or r.wins or r.refused]
    kept.sort(key=lambda r: (-(r.per_100 or 0), -r.wins, -r.searches, r.name))
    return total, kept


# ---- when the drops land -------------------------------------------------------------------------------------------
def heatmap(history: History, channel: str = "") -> dict:
    """Profitable drops by weekday and hour, UK time: {"cells": [[{"n", "profit"} × 24] × 7], "max", "total", "best"}."""
    cells = [[{"n": 0, "profit": 0.0} for _ in range(24)] for _ in range(7)]
    for c in history.wins:
        if channel and c.channel != channel:
            continue
        cell = cells[c.deal.drop_at.weekday()][c.deal.drop_at.hour]
        cell["n"] += 1
        cell["profit"] = round(cell["profit"] + c.deal.net, 2)
    ranked = sorted(((cell["n"], cell["profit"], d, h) for d, row in enumerate(cells) for h, cell in enumerate(row) if cell["n"]), reverse=True)
    return {"cells": cells, "max": ranked[0][0] if ranked else 0, "total": sum(r[0] for r in ranked),
            "best": [{"day": DAY_NAMES[d], "hour": h, "n": n, "profit": p} for n, p, d, h in ranked[:3]]}


# ---- what if -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Rules:
    min_profit: float
    min_roi: float
    min_speed: int = 0  # sales in 30 days
    min_confidence: int = 0
    cap_proven: int = 40  # searches an hour for each channel
    cap_other: int = 10
    box_roi: float | None = None  # the lower minimum for new sealed hobby boxes
    shop_cap: int = 5
    fixed: tuple[tuple[str, int], ...] = ()  # channels with a limit of their own
    # the admin's Alerts page
    high_only: bool = False
    every_flip: bool = True  # "Instant alerts for high ROI flips"
    categories: frozenset[str] = frozenset()

    def cap_for(self, check: Check, unproven_shops: set[str]) -> int:
        for name, own in self.fixed:
            if name == check.channel:
                return own
        if check.channel in unproven_shops:
            return min(self.shop_cap, self.cap_other)
        return self.cap_proven if check.favoured else self.cap_other

    def lets_through(self, deal: Priced) -> bool:
        need = min(self.min_roi, self.box_roi) if deal.box and self.box_roi is not None else self.min_roi
        return deal.replayable and deal.net >= self.min_profit and deal.roi >= need and deal.score >= self.min_confidence and (
            self.min_speed <= 0 or deal.is_new or (deal.sold_30d or 0) >= self.min_speed)

    def tells(self, deal: Priced) -> bool:
        """Whether a deal over the bar is also an alert (worker.should_notify_deal and dispatch_user_notifications)."""
        return not deal.held and (deal.high or not self.high_only) and (self.every_flip or deal.gem or deal.category in self.categories)


@dataclass
class Outcome:
    alerts: list[Check] = field(default_factory=list)
    proven: int = 0
    used: int = 0
    really_used: int = 0
    not_searched: int = 0  # posts the limits would have left out
    missed_wins: int = 0  # of those, how many were wins
    more_searched: int = 0  # posts that were refused, and would have had their search
    no_count: int = 0  # left out only because nobody counted their sales
    quiet: int = 0  # over the bar, but the Alerts page, a mute or an empty shelf holds the alert back
    busiest_day: int = 0

    @property
    def saved(self) -> int:
        return self.really_used - self.used

    @property
    def average(self) -> float | None:
        return round(sum(c.deal.net for c in self.alerts) / len(self.alerts), 2) if self.alerts else None

    @property
    def profit(self) -> float:
        return round(sum(c.deal.net for c in self.alerts), 2)


def replay(history: History, rules: Rules, today: Rules | None = None) -> Outcome:
    """Go through the period post by post, as if these had been the rules. A post that was over the limit only gets its search
    where the limit is higher than ``today``'s."""
    today = today or rules
    out, spent, a_day, never_seen = Outcome(), defaultdict(deque), Counter(), set()
    shops = history.unproven_shops

    def room(check: Check) -> bool:
        recent = spent[check.channel]
        while recent and check.at - recent[0][0] >= timedelta(hours=1):
            recent.popleft()
        return sum(n for _, n in recent) < rules.cap_for(check, shops)

    def use(check: Check, searches: int, *, counts: bool = True) -> None:
        out.used += searches
        a_day[check.at.date()] += searches
        if counts and searches:
            spent[check.channel].append((check.at, searches))

    for c in history.checks:
        out.really_used += c.searches + c.look
        if c.outcome in (LAST_LOOK, HOLDING):
            use(c, c.searches, counts=False)
            continue
        if c.outcome == REFUSED:
            if c.reason == OVER_CAP and rules.cap_for(c, shops) > today.cap_for(c, shops) and room(c):  # what it would have found nobody knows, so it only counts as a search
                use(c, 1)
                out.more_searched += 1
            continue
        needs, name = c.searches, c.title.lower()
        if c.reused and name in never_seen:
            needs = 1  # its price was known from a check these rules would not have made
        if needs and not room(c):
            out.not_searched += 1
            out.missed_wins += c.deal is not None and rules.lets_through(c.deal) and rules.tells(c.deal)
            never_seen.add(name)
            continue
        never_seen.discard(name)
        use(c, needs)
        if c.deal is None:
            continue
        if rules.lets_through(c.deal):
            use(c, c.look or (LOOK if not c.deal.won and c.searches else 0), counts=False)
            if not rules.tells(c.deal):
                out.quiet += 1
                continue
            out.alerts.append(c)
            out.proven += c.deal.solid
        elif rules.min_speed > 0 and c.deal.sold_30d is None and rules.tells(c.deal) and replace(rules, min_speed=0).lets_through(c.deal):
            out.no_count += 1
    out.busiest_day = max(a_day.values(), default=0)
    return out


def compare(history: History, rules: Rules, today: Rules, show: int = 6) -> dict:
    """The replay next to today's rules, with the best deals that come and go."""
    new, now = replay(history, rules, today), replay(history, today)
    mine, theirs = {c.deal.id for c in new.alerts}, {c.deal.id for c in now.alerts}

    def best(alerts: list[Check], unless: set[str]) -> tuple[list[Check], int]:
        rows = sorted((c for c in alerts if c.deal.id not in unless), key=lambda c: -c.deal.net)
        return rows[:show], len(rows)

    lost, lost_count = best(now.alerts, mine)
    gained, gained_count = best(new.alerts, theirs)
    return {"new": new, "now": now, "lost": lost, "lost_count": lost_count, "gained": gained, "gained_count": gained_count, "same": rules == today,
            "dropped": history.dropped if rules.min_profit < today.min_profit else 0}


class Analytics:
    """Remembers the last few periods for a minute, so moving a slider does not read the database again."""

    def __init__(self, session_factory, guard, log=None) -> None:
        self.session_factory, self.guard, self.log = session_factory, guard, log
        self._kept: dict[int, tuple[float, History]] = {}
        self._lock = threading.Lock()

    def history(self, days: int) -> History:
        with self._lock:
            kept = self._kept.get(days)
            if kept is not None and time.monotonic() - kept[0] < CACHE_SECONDS:
                return kept[1]
            if self.log is not None:
                self.log.flush()
            history = load(self.session_factory, days, is_favoured=self.guard.is_favoured, is_held=self.guard.is_held)
            self._kept = {d: k for d, k in self._kept.items() if time.monotonic() - k[0] < CACHE_SECONDS}
            self._kept[days] = (time.monotonic(), history)
            return history

    def forget(self) -> None:
        with self._lock:
            self._kept.clear()

    def todays_rules(self, runtime) -> Rules:
        s = self.guard.settings
        return Rules(min_profit=float(runtime.min_net_profit_gbp or 0), min_roi=float(runtime.min_roi_pct or 0), box_roi=getattr(runtime, "min_roi_box_pct", None),
                     cap_proven=s.search_cap_favoured, cap_other=s.search_cap_other, shop_cap=s.shop_search_cap, fixed=tuple(sorted(self.guard.caps.items())),
                     high_only=(runtime.notify_min_tier or "") == HIGH, every_flip=bool(runtime.notify_high_roi), categories=frozenset(runtime.notify_category_set))

    def table(self, history: History) -> tuple[ChannelRow, list[ChannelRow]]:
        total, rows = channels(history)
        for r in rows:
            r.proven, r.cap = self.guard.is_proven(r.name), self.guard.caps.get(r.name)
        return total, rows
