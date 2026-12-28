"""The auction hunter: brand-new eBay UK auctions that stand well under what the item sells for.

Auctions come in two ways, neither of which opens eBay: the user's own saved-search e-mails (services/auction_mail.py) and, when the
admin switches it on, a small capped Apify check (services/apify_auctions.py). Every minute this

  1. finds out which product each new one is (services/max_bid.py: strict, and only against products with a real eBay UK sold price)
     and leaves out what the app does not deal in: used, opened, single cards, footwear, tickets, accessories, Buy It Now
  2. runs the Apify check when one is due
  3. tells the user about an auction that ends within 2 hours at least 30% under its Safe Max Bid
  4. sends one list a day, from 08:00

What may be bid is worked out when it is shown or announced, so a changed setting counts at once. The bid itself is as old as the last
time somebody told us, and everything here says how old that is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select

from app.models import Auction, User, WatchItem
from app.services.apify_auctions import ApifyAuctions, Target
from app.services.auction_mail import store
from app.services.lego import is_accessory, is_lego_set, number_in
from app.services.links import MOST_WORDS, ebay_auctions_url
from app.services.max_bid import Bids, KnownPrice, PriceBook, bids_for, extra_words, less_than_the_product
from app.services.normalizer import is_second_hand, is_single_card, is_unsealed_lego, why_excluded
from app.services.postage import packaging_cost, with_postage
from app.services.same_item import _NOT_USED_RE, search_words
from app.services.typo_hunt import typo_query
from app.services.valuation import FEW
from app.services.watchlist import term_matches

logger = logging.getLogger("resell-intel.auctions")

UK = ZoneInfo("Europe/London")
TICK_SECONDS = 60
LOOK_AGAIN = timedelta(hours=6)  # a product may have got its first sold price since
NO_PRICE = "no eBay sold price on file yet"
NOT_THE_SET = "not clearly the whole LEGO set"

ENDING_SOON, FEW_BIDS = timedelta(hours=6), 3
WELL_UNDER = 0.8  # of what the whole thing may cost at the safe price
ALERT_WITHIN, ALERT_UNDER = timedelta(hours=2), 0.7  # ends that soon, and the bid is at most this part of the Safe Max Bid
VERY_CHEAP = 0.2  # of what it sells for: when it is nearly over, more often a part or an empty box than luck, whatever its title says
TOO_LATE = timedelta(minutes=3)  # nobody gets there in time
FRESH_BID = timedelta(minutes=45)  # a bid this new needs no last look
OLD_BID = timedelta(hours=24)  # ... and one this old is no ground for an alert
LOW_SCORE, LOW_PCT = 25, 97.0  # a seller's ratings, and the part of them that is positive
DIGEST_FROM, DIGEST_TO, DIGEST_MOST = 8, 21, 6  # UK hours; auctions in one list
KEEP_ENDED, KEEP_LEFT_OUT, KEEP_UNKNOWN, KEEP_DISMISSED = timedelta(days=2), timedelta(days=3), timedelta(days=10), timedelta(days=30)  # an auction runs for ten days at most
MOST_TARGETS = 14  # products one Apify check asks about
TRY_AGAIN, DIGEST_AGAIN = timedelta(minutes=5), timedelta(minutes=15)  # after a message that reached nobody

Alert = Callable[[int, str, str, bool], Awaitable[bool]]  # user, title, body, urgent


def aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


# ---- what we do not deal in ------------------------------------------------------------------------------------------------
_NOT_NEW_RE = re.compile(r"\bused\b|pre-?owned|refurb|for\s+parts|open(?:ed)?\s+box|\bopened\b|new\s*\(?\s*other|new\s+without|with\s+defects|worn", re.IGNORECASE)
_NEW_CUE_RE = re.compile(r"\b(?:new|sealed|unopened|bnib|bnisb|bnwt|bnip|misb|nib|nisb|unused|factory\s+sealed)\b", re.IGNORECASE)
_OPENED_RE = re.compile(r"\b(?:as|like|nearly|almost|practically|virtually)[\s-]+new\b|\bseals?\s+(?:is\s+|are\s+|has\s+been\s+)?(?:broken|cut|split|torn|opened|removed)\b|\b(?:broken|split|torn|cut)\s+seals?\b"
                        r"|\b(?:no|not|non|without|missing|w/o|minus)[\s-]+(?:(?:the|any|its|factory|original|outer|plastic)\s+){0,2}(?:shrink(?:[\s-]?wrap\w*)?|cellophane|cello|film|wrap(?:p(?:er|ing|ed))?|seals?|sealed)\b|\bshrink(?:[\s-]?wrap)?\s+(?:is\s+|has\s+been\s+)?removed\b|\bunwrapped\b", re.IGNORECASE)
_PART_RE = re.compile(r"\b(?:box|case|instructions?|manual|sleeve|poster|code|insert|card)\s+only\b|\bempty\s+(?:box|tin|case|packaging)\b|\bno\s+(?:box|game|disc|figures?|minifig\w*)\b|\bspares?\s+(?:or|and|&|/)\s+repairs?\b"
                      r"|\b(?:light(?:ing)?|led)\s+kits?\b|\b(?:display|wall)\s+(?:stand|mount|bracket)\b|\b(?:replacement|compatible)\b|\bfaulty\b|\bdamaged\b|\bjob\s*lot\b", re.IGNORECASE)


def why_left_out(title: str, condition: str = "", kind: str = "") -> str:
    """Why this listing is not one for us, in the words the page shows, or ""."""
    if kind == "fixed":
        return "Buy It Now, not an auction"
    if _NOT_NEW_RE.search(condition or ""):
        return f"not brand new ({condition.lower()})"
    said = _NOT_USED_RE.sub(" ", title.lower())  # "Brand New Never Used"
    if is_second_hand(said) or is_unsealed_lego(said) or _OPENED_RE.search(title):
        return "used or opened"
    if is_single_card(title):
        return "a single card"
    if why := why_excluded(title, [], any_shoes=False):
        return "footwear" if why == "looks like shoes" else "footwear or tickets"
    if _PART_RE.search(title) or is_accessory(title):
        return "an accessory or a part, not the item"
    return ""


# ---- what one is worth -----------------------------------------------------------------------------------------------------
def off_peak(ends_at: datetime | None) -> str:
    """Why few people will be watching when it ends, or "": 00:00-07:00 on any day, 09:00-16:00 from Monday to Friday, UK time."""
    if ends_at is None:
        return ""
    at = aware(ends_at).astimezone(UK)
    if at.hour < 7:
        return "Ends overnight"
    return "Ends in working hours" if at.weekday() < 5 and 9 <= at.hour < 16 else ""


def uk_time(at: datetime, now: datetime) -> str:
    """"today 19:32", "tomorrow 03:10", "Sat 27 Dec 19:32"."""
    at, now = aware(at).astimezone(UK), now.astimezone(UK)
    days = (at.date() - now.date()).days
    return f"{('today', 'tomorrow')[days] if days in (0, 1) else f'{at:%a} {at.day} {at:%b}'} {at:%H:%M}"


def ago(then: datetime, now: datetime) -> str:
    minutes = max(0, int((now - aware(then)).total_seconds() // 60))
    return f"{minutes} min ago" if minutes < 60 else f"{minutes // 60} h ago" if minutes < 48 * 60 else f"{minutes // 1440} days ago"


@dataclass
class Look:
    """One auction as it stands, with the user's own settings."""

    row: Auction
    bids: Bids | None  # None: no sold price, only the user's own target
    postage: float
    postage_guessed: bool
    safe_bid: float
    market_bid: float
    total: float | None  # the bid now, and postage
    profit: float | None = None  # at the bid now, sold at the median
    profit_safe: float | None = None
    under_pct: int | None = None  # how far the bid is under the Safe Max Bid
    signals: list[str] = field(default_factory=list)  # why it may go cheap
    flags: list[str] = field(default_factory=list)  # look twice
    doubtful: bool = False  # one of the flags is about the seller or the item itself: no alert, and further down the list
    very_cheap: bool = False  # for one that is nearly over
    sleeper: bool = False
    ends_in: timedelta | None = None
    ends: str = ""
    seen: str = ""
    own_target: float | None = None
    score: int = 0

    @property
    def worth_it(self) -> bool:
        """Still under the most that may be bid; a bid nobody told us counts as such."""
        return self.market_bid > 0 and (self.row.price_gbp is None or self.row.price_gbp <= self.market_bid)

    @property
    def safely(self) -> bool:
        return self.safe_bid > 0 and self.row.price_gbp is not None and self.row.price_gbp <= self.safe_bid


def look_at(row: Auction, runtime, now: datetime, own_target: float | None = None) -> Look:
    product = row.product or row.title
    size = with_postage(runtime, product, row.market_gbp, row.category)
    guessed = row.postage_gbp is None
    postage = round(size.default_shipping_gbp - packaging_cost(runtime), 2) if guessed else row.postage_gbp
    bids = bids_for(row.market_gbp, row.low_gbp or row.market_gbp, runtime, product, row.category) if row.market_gbp else None
    if bids is not None:
        safe, market = bids.safe.bid(postage), bids.market.bid(postage)
    else:
        safe = market = round(max(0.0, (own_target or 0) - postage), 2)
    total = None if row.price_gbp is None else round(row.price_gbp + postage, 2)
    out = Look(row=row, bids=bids, postage=postage, postage_guessed=guessed, safe_bid=safe, market_bid=market, total=total, own_target=None if bids else own_target, seen=ago(row.seen_at, now))
    if total is not None and bids is not None:
        out.profit, out.profit_safe = bids.market.profit(row.price_gbp, postage), bids.safe.profit(row.price_gbp, postage)
    if total is not None and safe > 0:
        out.under_pct = round((1 - row.price_gbp / safe) * 100)
    ends_at = aware(row.ends_at)
    if ends_at is not None:
        out.ends_in, out.ends = ends_at - now, uk_time(ends_at, now)

    # look twice
    if row.seller_score is not None and row.seller_score < LOW_SCORE:
        out.flags.append(f"New seller: {row.seller_score} rating{'' if row.seller_score == 1 else 's'}")
        out.doubtful = True
    if row.seller_pct is not None and row.seller_pct < LOW_PCT and row.seller_score != 0:
        out.flags.append(f"Only {row.seller_pct:g}% positive ratings")
        out.doubtful = True
    if not _NEW_CUE_RE.search(f"{row.title} {row.condition}"):
        out.flags.append("Does not say new or sealed")
        out.doubtful = True
    more = extra_words(row.product, row.title) if row.product else ()
    if more:
        out.flags.append(f"The title also says: {', '.join(more[:4])}. Check it is the whole item")
        out.doubtful = out.doubtful or len(more) > 1
    if row.title_cut:
        out.flags.append("The e-mail cut its title short: read all of it on eBay")
    if row.kind != "auction":
        out.flags.append("The e-mail does not say whether it is an auction")
    if bids is not None and row.sales < FEW:
        out.flags.append(f"Rests on {row.sales or 'very few'} sold price{'' if row.sales == 1 else 's'}")
    if now - aware(row.seen_at) > OLD_BID:
        out.flags.append(f"The bid is from {out.seen}")

    # why it may go cheap
    soon = out.ends_in is not None and timedelta(0) < out.ends_in <= ENDING_SOON
    out.very_cheap = soon and total is not None and total < VERY_CHEAP * ((row.low_gbp or row.market_gbp) if bids is not None else own_target or 0)
    if out.very_cheap:
        out.flags.append("Very cheap for one that is nearly over: look at the photos first")
        out.doubtful = out.doubtful or bool(more)
    few = row.bids is not None and row.bids <= FEW_BIDS
    well_under = total is not None and safe > 0 and total <= WELL_UNDER * (safe + postage)
    if soon and few and well_under:
        out.signals.append("Ends soon, few bids")
    elif soon:
        out.signals.append("Ends soon")
    if quiet := off_peak(ends_at):
        out.signals.append(quiet)
    out.sleeper = soon and few and well_under and not out.doubtful and row.kind == "auction" and bids is not None
    out.score = _score(out, soon, few, well_under, bool(quiet), now)
    return out


def _score(look: Look, soon: bool, few: bool, well_under: bool, quiet: bool, now: datetime) -> int:
    """0-100: how likely it is to end cheap, and how sure we are of the item."""
    row = look.row
    points = 0.5 * max(0, min(100, look.under_pct or 0))
    points += 30 if soon and few and well_under else 10 if few and well_under else 0
    points += 15 if quiet else 0
    points += 5 if (row.seller_score or 0) >= 100 and (row.seller_pct or 0) >= 98 else 0
    points -= 25 if look.doubtful else 0
    points -= 10 if row.title_cut or row.kind != "auction" else 0
    points -= 10 if row.sales < FEW else 0
    points -= 10 if now - aware(row.seen_at) > OLD_BID else 0
    points -= 5 if row.priced_on is not None and now - aware(row.priced_on) > timedelta(days=30) else 0
    return max(0, min(100, round(points)))


# ---- the watchlist's products ----------------------------------------------------------------------------------------------
_PRIORITY = ((re.compile(r"\bblack\s+library\b|\blimited\s+(?:edition|press|run)\b|\bnumbered\b|\bspecial\s+edition\b|\bsigned\s+edition\b|\bcollector'?s?\s+edition\b", re.IGNORECASE), 4.0),
             (re.compile(r"\bvinyl\b|\b\d?lp\b|\brsd\b|\brecord\s+store\s+day\b", re.IGNORECASE), 3.0),
             (re.compile(r"\b(?:ssd|hdd|hard\s+drive|gpu|graphics\s+card|headphones|console|switch|playstation|airpods|iphone|ipad|router|cpu|processor)\b", re.IGNORECASE), 2.0))


@dataclass
class Hunt:
    """A watchlist entry as something to look for by hand."""

    item: WatchItem
    title: str
    words: str  # the search
    url: str
    typo_url: str = ""
    typo_words: str = ""
    price: KnownPrice | None = None
    could_be: int = 0  # products a hand-typed entry fits; the price is the cheapest one's
    bids: Bids | None = None
    own_target: float | None = None

    @property
    def safe_total(self) -> float:
        return self.bids.safe.most if self.bids else 0.0

    @property
    def market_total(self) -> float:
        return self.bids.market.most if self.bids else 0.0


def hunt_words(item: WatchItem) -> str:
    """What to type into eBay for a watchlist entry. A set number finds LEGO best; what the user typed is left as it is."""
    title = item.note or (item.term if item.kind != "url" else "")
    if is_lego_set(title) and (number := number_in(title)):
        return f"lego {number}"
    if item.kind in ("keyword", "sku") and not item.source:
        return " ".join(item.term.split())[:MOST_WORDS]
    return (search_words(title) or title)[:MOST_WORDS].strip() if title else ""


def saved_searches(hunts: list[Hunt], most: int = 25) -> list[tuple[str, str]]:
    """(name, address) of the searches to save on eBay: LEGO sets together, as many to a search as fit, the rest one by one."""
    out, numbers = [], []
    for h in hunts:
        if m := re.fullmatch(r"lego (\d{4,6})", h.words):
            numbers.append(m.group(1))
    group: list[str] = []
    for number in [*dict.fromkeys(numbers), ""]:
        if group and (not number or len(f"lego ({','.join([*group, number])})") > MOST_WORDS):
            words = f"lego ({','.join(group)})" if len(group) > 1 else f"lego {group[0]}"
            out.append((f"LEGO {', '.join(group)}", ebay_auctions_url(words)))
            group = []
        if number:
            group.append(number)
    others = dict.fromkeys(h.words for h in hunts if h.words and not re.fullmatch(r"lego \d{4,6}", h.words))
    return (out + [(words, ebay_auctions_url(words)) for words in others])[:most]


# ---- the background job ----------------------------------------------------------------------------------------------------
class AuctionHunter:
    """``admins``: the users whose watchlists the Apify check works from, and whose e-mailed auctions it completes."""

    def __init__(self, settings, session_factory, book: PriceBook, poll: ApifyAuctions, runtime_for: Callable[[Any, int], Any], admins: Callable[[Any], list[int]],
                 alert: Alert | None = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.session_factory, self.book, self.poll = settings, session_factory, book, poll
        self.runtime_for, self.admins, self.alert, self._now = runtime_for, admins, alert, now
        self.stats: Counter[str] = Counter()
        self._task: asyncio.Task | None = None
        self._busy = asyncio.Lock()
        self._cleaned: datetime | None = None
        self._undelivered: dict[tuple[int, str], datetime] = {}  # (user, item number or "list"): when the last try reached nobody

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="auction-hunter")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.poll.stop()

    async def _run(self) -> None:
        await asyncio.sleep(45)
        while True:
            with contextlib.suppress(Exception):
                await self.tick()
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self) -> None:
        if not (self.settings.auctions_enabled or self.settings.apify_auctions_enabled):
            return
        async with self._busy:
            for step in (self._clean, self._match, self._check, self._tell_ending, self._tell_daily):
                try:
                    await step()
                except Exception:
                    self.stats["failed"] += 1
                    logger.exception("Auction hunter: %s failed", step.__name__)

    # ---- which product is it? ----------------------------------------------------------------------------------------------
    async def _match(self) -> None:
        while await asyncio.to_thread(self.match_some):
            await asyncio.sleep(0)

    def match_some(self, most: int = 40) -> int:
        """Name the product of auctions nobody has looked at, and look again at those that had no price some hours ago."""
        now = self._now()
        with self.session_factory() as db:
            rows = db.scalars(select(Auction).where(
                or_(Auction.checked_at.is_(None), Auction.checked_at < now - LOOK_AGAIN), or_(Auction.ends_at.is_(None), Auction.ends_at > now), Auction.dismissed.is_(False))
                .order_by(Auction.checked_at.is_not(None), Auction.id.desc()).limit(most)).all()
            watched: dict[int, list[WatchItem]] = {}
            for row in rows:
                if row.user_id not in watched:
                    watched[row.user_id] = list(db.scalars(_active(row.user_id)))
                self._name(row, watched[row.user_id], now)
            db.commit()
        self.stats["looked_at"] += len(rows)
        return len(rows)

    def _name(self, row: Auction, watched: list[WatchItem], now: datetime) -> None:
        title = full_title(row)
        row.checked_at, row.left_out = now, why_left_out(title, row.condition, row.kind)
        row.product, row.category, row.market_gbp, row.low_gbp, row.sales, row.sold_30d, row.priced_on, row.watch_item_id = "", "", None, None, 0, None, None, None
        if row.left_out:
            return
        price = self.book.price_of(row.user_id, title, row.condition)
        if price is not None:
            row.product, row.category, row.sales, row.sold_30d, row.priced_on = price.title[:300], price.category[:64], price.sales, price.sold_30d, price.on
            row.market_gbp, row.low_gbp = price.market, price.low
        for item in watched:
            if (price is not None and price.key and item.product_key == price.key) or item.kind in ("keyword", "sku") and term_matches(item.kind, item.term, title, "", []):
                own = bool(item.target_price_gbp and not item.source)
                if price is None and own and less_than_the_product(item.term, title):
                    continue  # their price is for the whole thing
                if own or row.watch_item_id is None:
                    row.watch_item_id = item.id
                if own:
                    break
        if price is None:
            if self.book.known_set(row.user_id, title):
                row.left_out = NOT_THE_SET
            elif not any(i.id == row.watch_item_id and i.target_price_gbp and not i.source for i in watched):
                row.left_out = NO_PRICE

    async def _clean(self) -> None:
        now = self._now()
        if self._cleaned is None or now - self._cleaned > timedelta(hours=1):
            self._cleaned = now
            self._undelivered = {k: at for k, at in self._undelivered.items() if now - at < timedelta(hours=3)}
            self.stats["removed"] += await asyncio.to_thread(self.clean)

    def clean(self) -> int:
        now = self._now()
        with self.session_factory() as db:
            gone = db.execute(delete(Auction).where(or_(
                Auction.ends_at.is_not(None) & (Auction.ends_at < now - KEEP_ENDED),
                (Auction.left_out != "") & Auction.dismissed.is_(False) & (Auction.seen_at < now - KEEP_LEFT_OUT),
                Auction.ends_at.is_(None) & Auction.dismissed.is_(False) & (Auction.seen_at < now - KEEP_UNKNOWN),
                Auction.seen_at < now - KEEP_DISMISSED))).rowcount
            db.commit()
        return gone or 0

    # ---- Apify -------------------------------------------------------------------------------------------------------------
    async def _check(self) -> None:
        if not self.poll.due():
            return
        users, targets, missing = await asyncio.to_thread(self.wanted)
        if not users:
            return
        found, looked, asked = await self.poll.check(targets, missing)
        await asyncio.to_thread(self._keep, users, found, looked, asked)
        await self._match()

    def wanted(self) -> tuple[list[int], list[Target], list[str]]:
        """What the check should ask: the admins' watchlists, best first, and the e-mailed auctions of which we know too little."""
        now = self._now()
        with self.session_factory() as db:
            users = self.admins(db)
            scored: list[tuple[float, int, Target]] = []
            for user_id in users:
                runtime = self.runtime_for(db, user_id)
                for item in db.scalars(_active(user_id)):
                    hunt = self._hunt(item, runtime)
                    if hunt is None or hunt.bids is None or hunt.market_total < 2:
                        continue
                    days = 14.0 if item.auctions_checked_at is None else min(14.0, (now - aware(item.auctions_checked_at)).total_seconds() / 86400)
                    scored.append((priority(item, hunt) + 2 * days, item.id, Target(query=hunt.words, most=hunt.market_total, title=hunt.title, items=(item.id,))))
            scored.sort(key=lambda s: (-s[0], s[1]))
            targets: dict[str, Target] = {}
            for _, _, new in scored:  # two entries for one product, or one on two watchlists, are one search
                known = targets.get(new.query.lower())
                targets[new.query.lower()] = new if known is None else replace(known, most=max(known.most, new.most), items=known.items + new.items)
            missing = db.scalars(select(Auction.item_number).where(
                Auction.user_id.in_(users or [0]), self._wanted_source(), Auction.left_out == "", Auction.dismissed.is_(False), Auction.checked_at.is_not(None), Auction.market_gbp > 0,
                Auction.details_asked_at.is_(None), Auction.kind != "fixed", or_(Auction.ends_at.is_(None), Auction.price_gbp.is_(None)),
                or_(Auction.ends_at.is_(None), Auction.ends_at > now)).order_by(Auction.seen_at.desc()).limit(40)).all()
        return users, list(targets.values())[:MOST_TARGETS], list(dict.fromkeys(missing))[:20]

    def _keep(self, users: list[int], found, looked: list[int], asked: list[str]) -> None:
        """What was found for a watchlist is for every admin; an auction asked about by its number only for those who have it already."""
        now = self._now()
        with self.session_factory() as db:
            for listing, target in found:
                have = users if target else db.scalars(select(Auction.user_id).where(Auction.user_id.in_(users), Auction.item_number == listing.number)).all()
                for user_id in have:
                    self.stats["new_from_apify"] += store(db, user_id, [listing], source="apify", search=target.query if target else "", seen_at=now)
                db.flush()
            for item in db.scalars(select(WatchItem).where(WatchItem.id.in_(looked or [0]))):
                item.auctions_checked_at = now
            for row in db.scalars(select(Auction).where(Auction.user_id.in_(users), Auction.item_number.in_(asked or [""]))):
                row.details_asked_at = now
            db.commit()

    # ---- telling the user ----------------------------------------------------------------------------------------------------
    def _wanted_source(self):
        """The two switches are apart: what came by e-mail is not announced while that one is off."""
        return Auction.source != ("" if self.settings.auctions_enabled else "email")

    def looks(self, db, user_id: int, runtime) -> list[Look]:
        """Every auction that may still be won for less than it is worth, the one that ends first on top, those of unknown end last."""
        now = self._now()
        targets = {i.id: i.target_price_gbp for i in db.scalars(_active(user_id)) if i.target_price_gbp and not i.source}
        rows = db.scalars(select(Auction).where(Auction.user_id == user_id, self._wanted_source(), Auction.left_out == "", Auction.dismissed.is_(False), Auction.checked_at.is_not(None),
                                                or_(Auction.ends_at.is_(None), Auction.ends_at > now))).all()
        found = [x for x in (look_at(row, runtime, now, targets.get(row.watch_item_id)) for row in rows) if x.worth_it]
        return sorted(found, key=lambda x: (x.row.ends_at is None, aware(x.row.ends_at) or now, -x.score))

    def _users(self, db) -> list[int]:
        return list(db.scalars(select(Auction.user_id).join(User, User.id == Auction.user_id).where(Auction.dismissed.is_(False)).distinct()))

    async def _tell_ending(self) -> None:
        if self.alert is None:
            return
        for user_id, number in await asyncio.to_thread(self._ending):
            tried = self._undelivered.get((user_id, number))
            if tried is not None and self._now() - tried < TRY_AGAIN:
                continue
            gone = tried is None and await self._last_look(user_id, number)  # a message that did not go out must not cost another result
            look = await asyncio.to_thread(self._one_ending, user_id, number)
            if look is None:
                continue
            row = look.row
            bids = "no bids" if row.bids == 0 else f"{row.bids} bid{'' if row.bids == 1 else 's'}" if row.bids is not None else "bids not known"
            minutes = max(1, int(look.ends_in.total_seconds() // 60))
            left = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
            more = f" Its title also says: {', '.join(words[:4])}." if row.product and (words := extra_words(row.product, row.title)) else ""
            more += " Very cheap this late: look at the photos first." if look.very_cheap else ""
            more += " It was not found just now, so it may be over already." if gone else ""
            body = (f"“{row.title[:90]}”{more}\n£{row.price_gbp:,.2f} + {_postage(look)}, {bids}, seen {look.seen}. Ends {look.ends} (in {left}).\n"  # a phone shows the first 240 letters
                    f"Bid up to £{look.safe_bid:,.2f} to be safe, £{look.market_bid:,.2f} at most. £{look.profit:,.2f} profit at this price.")
            if not await self.alert(user_id, f"Auction ending: {row.product or row.title}"[:110], body, True, row.id):
                self.stats["alerts_not_sent"] += 1
                self._undelivered[(user_id, number)] = self._now()
                continue
            self.stats["alerts"] += 1
            await asyncio.to_thread(self._mark, [row.id], "alerted_at")

    def _is_alert(self, look: Look, now: datetime) -> bool:
        row = look.row
        return (look.bids is not None and row.kind == "auction" and row.price_gbp is not None and not look.doubtful and not row.title_cut
                and look.ends_in is not None and TOO_LATE < look.ends_in <= ALERT_WITHIN and now - aware(row.seen_at) <= OLD_BID
                and look.safe_bid > 0 and row.price_gbp <= ALERT_UNDER * look.safe_bid)

    def _ending(self) -> list[tuple[int, str]]:
        now, out = self._now(), []
        with self.session_factory() as db:
            for user_id in self._users(db):
                runtime = self.runtime_for(db, user_id)
                if runtime.auction_alerts:
                    out += [(user_id, x.row.item_number) for x in self.looks(db, user_id, runtime) if x.row.alerted_at is None and self._is_alert(x, now)]
        return out

    async def _last_look(self, user_id: int, number: str) -> bool:
        """The bid as it is now, for one result of the day's cap; without that, the last one we know has to do. True when it was asked for
        and not there: ended early by its seller, or eBay could not be read, so that is said and no reason to keep quiet."""
        def known() -> tuple[list[int], datetime | None]:
            with self.session_factory() as db:
                return self.admins(db), aware(db.scalar(select(Auction.seen_at).where(Auction.user_id == user_id, Auction.item_number == number)))

        admins, seen_at = await asyncio.to_thread(known)
        if user_id not in admins or seen_at is None or self._now() - seen_at < FRESH_BID or self.poll.room(last_look=True) < 1:
            return False
        rows = await self.poll.look_at([number])
        if rows:  # for every admin who has it: it must not be paid for twice
            await asyncio.to_thread(self._keep, admins, [(row, None) for row in rows], [], [])
            await self._match()
        return rows == []

    def _one_ending(self, user_id: int, number: str) -> Look | None:
        with self.session_factory() as db:
            look = next((x for x in self.looks(db, user_id, self.runtime_for(db, user_id)) if x.row.item_number == number), None)
            if look is None or not self._is_alert(look, self._now()):
                return None
            db.expunge(look.row)
            return look

    async def _tell_daily(self) -> None:
        now = self._now().astimezone(UK)
        if self.alert is None or not DIGEST_FROM <= now.hour < DIGEST_TO:
            return
        for user_id, title, body, ids in await asyncio.to_thread(self._digests, f"{now:%Y-%m-%d}"):
            tried = self._undelivered.get((user_id, "list"))
            if tried is not None and self._now() - tried < DIGEST_AGAIN:
                continue
            if not await self.alert(user_id, title, body, False):
                self.stats["digests_not_sent"] += 1
                self._undelivered[(user_id, "list")] = self._now()
                continue
            self.stats["digests"] += 1
            await asyncio.to_thread(self._mark, ids, "digested_at", user_id, f"{now:%Y-%m-%d}")

    def _digests(self, day: str) -> list[tuple[int, str, str, list[int]]]:
        now, out = self._now(), []
        with self.session_factory() as db:
            for user_id in self._users(db):
                runtime = self.runtime_for(db, user_id)
                if not runtime.auction_digest or runtime.auction_digest_day == day:
                    continue
                best = [x for x in self.looks(db, user_id, runtime) if x.safely and not x.doubtful and (x.ends_in is None or x.ends_in > TOO_LATE)
                        and (x.row.digested_at is None or x.ends_in is not None and x.ends_in <= timedelta(hours=26) and now - aware(x.row.digested_at) > timedelta(hours=20))]
                if not best:
                    continue
                best = sorted(best, key=lambda x: (-x.score, aware(x.row.ends_at) or now + timedelta(days=99)))
                lines = [_digest_line(x, now) for x in best[:DIGEST_MOST]]
                if len(best) > DIGEST_MOST:
                    lines.append(f"and {len(best) - DIGEST_MOST} more")
                out.append((user_id, f"{len(best)} eBay auction{'' if len(best) == 1 else 's'} under your max bid", "\n".join(lines), [x.row.id for x in best]))
        return out

    def _mark(self, ids: list[int], name: str, user_id: int | None = None, day: str = "") -> None:
        with self.session_factory() as db:
            for row in db.scalars(select(Auction).where(Auction.id.in_(ids))):
                setattr(row, name, self._now())
            if day:
                self.runtime_for(db, user_id).auction_digest_day = day
            db.commit()

    # ---- the page ------------------------------------------------------------------------------------------------------------
    def _hunt(self, item: WatchItem, runtime) -> Hunt | None:
        words = hunt_words(item)
        if not words:
            return None
        found = self.book.price_of_entry(item.user_id, item)
        title = item.note or (found[0].title if found and found[1] == 1 else item.term)
        hunt = Hunt(item=item, title=title, words=words, url="", own_target=item.target_price_gbp if not item.source else None)
        if found:
            hunt.price, hunt.could_be = found
            hunt.bids = bids_for(hunt.price.market, hunt.price.low, runtime, hunt.price.title, hunt.price.category)
        most = max(hunt.market_total, hunt.own_target or 0)
        hunt.url, hunt.typo_words = ebay_auctions_url(words, most), typo_query(words)
        hunt.typo_url = ebay_auctions_url(hunt.typo_words, most) if hunt.typo_words else ""
        return hunt

    def hunts(self, db, user_id: int, runtime) -> list[Hunt]:
        """Every watchlist entry that can be searched for: those with a max bid first, by what they could make."""
        found = [h for h in (self._hunt(i, runtime) for i in db.scalars(_active(user_id))) if h is not None and not (h.bids is not None and h.market_total <= 0 and h.item.source)]
        found.sort(key=lambda h: (h.bids is None, -priority(h.item, h), h.title.lower()))
        return list({h.words.lower(): h for h in reversed(found)}.values())[::-1]

    def left_out(self, db, user_id: int) -> list[tuple[str, int]]:
        return [(why, n) for why, n in db.execute(select(Auction.left_out, func.count()).where(Auction.user_id == user_id, Auction.left_out != "", Auction.dismissed.is_(False))
                                                  .group_by(Auction.left_out).order_by(func.count().desc())).all()]

    def status(self) -> dict[str, Any]:
        """For /health, which anyone may read: numbers only, never a product or a user."""
        now = self._now()
        with self.session_factory() as db:
            live = db.scalar(select(func.count()).select_from(Auction).where(Auction.left_out == "", Auction.dismissed.is_(False), Auction.checked_at.is_not(None),
                                                                           or_(Auction.ends_at.is_(None), Auction.ends_at > now))) or 0
            last = db.scalar(select(func.max(Auction.seen_at)).where(Auction.source == "email"))
        return {"enabled": bool(self.settings.auctions_enabled), "tracked": live, "last_email_at": aware(last).isoformat() if last else None, **self.stats, "apify": self.poll.status()}


def _postage(look: Look) -> str:
    return "free postage" if look.postage == 0 else f"{'about ' if look.postage_guessed else ''}£{look.postage:,.2f} postage"


def _digest_line(look: Look, now: datetime) -> str:
    """In the seller's own words: a title cut short may hide that it is only a part."""
    row = look.row
    seen = "now" if now - aware(row.seen_at) <= FRESH_BID else look.seen
    look_twice = ["title cut short, read it on eBay"] * row.title_cut + ["may not be an auction"] * (row.kind != "auction") + ["very cheap: look at the photos first"] * look.very_cheap
    return (f"• {row.title[:70]}{'…' if row.title_cut or len(row.title) > 70 else ''}: £{row.price_gbp:,.2f} {seen}, bid up to £{look.safe_bid:,.2f}"
            + (f", ends {look.ends}" if look.ends else ", see eBay for its end") + (f" ({'; '.join(look_twice)})" if look_twice else ""))


def _active(user_id: int):
    return select(WatchItem).where(WatchItem.user_id == user_id, WatchItem.active.is_(True), WatchItem.dismissed.is_(False)).order_by(WatchItem.id)


def full_title(row: Auction) -> str:
    """The title, with what an e-mail cut off as far as the search tells: eBay finds only listings that have every word of it."""
    if not row.title_cut or not row.searched_for or re.search(r"[(),\"*]|(?:^|\s)-", row.searched_for):
        return row.title
    have = row.title.lower()
    return f"{row.title} {' '.join(w for w in row.searched_for.split() if w.lower() not in have)}".strip()


def priority(item: WatchItem, hunt: Hunt) -> float:
    """How much a product deserves one of the few checks: what goes up in price, and what there is to earn."""
    title = f"{hunt.title} {item.note}"
    points = 5.0 if item.source == "retiring" else 3.0 if is_lego_set(title) else 0.0
    points = max([points, *(p for pattern, p in _PRIORITY if pattern.search(title))])
    if hunt.bids is not None:
        points += min(6.0, max(0.0, hunt.bids.safe.kept - hunt.bids.safe.most) / 10)  # the profit at the highest safe bid
        points += min(3.0, (hunt.price.sold_30d or 0) / 10)
    return points
