"""The most to bid on an eBay auction, from sold prices the app already has. It never asks for a new one.

    kept      = sold price - eBay's selling fee - postage and packaging to your buyer
    most      = the lower of  kept - your minimum profit  and  kept / (1 + your minimum ROI)
    max bid   = most - what the seller asks for postage to you

``market`` works from the sold median, ``safe`` from the 25th percentile (three sales in four brought more than that). The minimum
profit and ROI are the auction ones in Settings: £15 and 25% to begin with, and both must be met.

eBay's Buyer Protection fee on a private seller's auction needs no line of its own: it is inside the bid you type.

Where the sold prices come from (``PriceBook``): deals priced from real eBay UK sales in the last 60 days, and the user's own
holdings valued the same way. An AI estimate, an asking price or a shop's RRP is never one, so a product with none of these has no
max bid rather than a made-up one.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Callable, Iterable

from sqlalchemy import or_, select

from app.models import Deal, LedgerEntry
from app.schemas import SoldCompItem
from app.services.lego import _NOT_THE_SET_RE, is_accessory, is_lego_set, number_in, sale_is_of
from app.services.postage import with_postage
from app.services.price_basis import VERIFIED
from app.services.product_key import comparable, product_key
from app.services.same_item import _worn, is_multi, is_same_item, norm, title_tokens
from app.services.valuation import FEW, STALE_DAYS
from app.services.watchlist import term_matches

MOST_PRICES = 6000  # of the newest deals; a page must not wait for more
FRESH_FOR = timedelta(minutes=10)  # how long one reading of the database serves
A_LITTLE_OLDER = timedelta(days=21)  # a price from three sales or more, this much older, beats a newer one from one or two


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


# ---- the sums ----------------------------------------------------------------------------------------------------------
def pennies_down(value: float) -> float:
    """A bid a penny over the limit is over the limit."""
    return math.floor(round(value * 100, 4)) / 100


@dataclass(frozen=True)
class MaxBid:
    """What one sold price allows. ``most`` is the whole cost, postage to you included; 0 when no bid leaves enough."""

    sold: float
    fee: float
    postage_out: float  # to your buyer, with packaging
    kept: float
    most: float

    def bid(self, postage_in: float = 0.0) -> float:
        return max(0.0, pennies_down(self.most - postage_in))

    def profit(self, bid: float, postage_in: float = 0.0) -> float:
        return round(self.kept - bid - postage_in, 2)

    def roi_pct(self, bid: float, postage_in: float = 0.0) -> float:
        cost = bid + postage_in
        return round((self.kept - cost) / cost * 100, 1) if cost > 0 else 0.0


def max_bid(sold: float, runtime, title: str, category: str = "") -> MaxBid:
    """``runtime``: the user's settings. The parcel is sized by what the item sells for, so a big LEGO set is not posted as a small one."""
    sized = with_postage(runtime, title, sold, category)
    fee = round(sold * sized.platform_fee_pct / 100, 2)
    kept = round(sold - fee - sized.default_shipping_gbp, 2)
    most = min(kept - runtime.auction_min_profit_gbp, kept / (1 + runtime.auction_min_roi_pct / 100))
    return MaxBid(sold=round(sold, 2), fee=fee, postage_out=sized.default_shipping_gbp, kept=kept, most=max(0.0, pennies_down(most)))


@dataclass(frozen=True)
class Bids:
    """Both answers for one product."""

    market: MaxBid
    safe: MaxBid


def bids_for(market: float, low: float, runtime, title: str, category: str = "") -> Bids:
    return Bids(market=max_bid(market, runtime, title, category), safe=max_bid(min(low, market), runtime, title, category))


# ---- is it the same product? -------------------------------------------------------------------------------------------
_BLIND_BOX_RE = re.compile(r"\bpop\s?mart\b|\blabubus?\b|\bblind\s*box(?:es)?\b|\bsonny\s+angels?\b|\bskull\s?panda\b|\bsmiski\b|\bmystery\s+figures?\b", re.IGNORECASE)
_WHOLE_SET_RE = re.compile(
    r"\b(?:whole|full|complete|entire|sealed)\s+(?:set|case|box\s+set|series|display|tray)\b|\bset\s+of\s+\d+|\b(?:case|box|tray|display)\s+of\s+\d+"
    r"|\b(?:[2-9]|\d\d)\s*(?:x\s*)?(?:pcs?|pieces?|(?:blind\s*)?boxes|figures?|blind\s*box(?:es)?)\b|\bwhole\s+(?:box|display)\b|\bdisplay\s+(?:box|case)\b", re.IGNORECASE)
_JUST_ONE_RE = re.compile(r"\bsingles?\b|\bblind\s*box\b|\b(?:1|one)\s*(?:x\s*)?(?:pc|piece|box|figure)\b|\b(?:x\s*1|1\s*x)\b|\bindividual\b|\brandom\b|\bconfirmed\b|\bsecret\b|\bchase\b", re.IGNORECASE)


def blind_box_part(title: str) -> str:
    """"set" for a whole set of blind boxes, "one" for a single one, "?" when it does not say, "" for anything else. A set of twelve
    sells for ten times what one box does, under nearly the same title."""
    if not _BLIND_BOX_RE.search(title or ""):
        return ""
    return "set" if _WHOLE_SET_RE.search(title) else "one" if _JUST_ONE_RE.search(title) else "?"


_LEGO_BOX_TALK_RE = re.compile(r"\b(?:new|sealed|brand\s+new|factory\s+sealed)(?:\s*(?:&|and|\+|,|-|/)?\s*(?:in|sealed|unopened|unused|boxed))*\s+(?:original\s+|sealed\s+)?box(?:ed)?\b", re.IGNORECASE)


# Parts of a set, sold under its number. "with 9 minifigures" is the whole set; "7541 pieces" is how big it is
_LEGO_PART_RE = re.compile(
    r"(?<!with )(?<!with \d )(?<!with \d\d )(?<!incl )(?<!includes )(?<!including )(?<!inc )(?<!all )(?<!and )(?<!& )\bminifig(?:ure)?s?\b(?!\s+(?:included|incl))|\bbags?\s*(?:no\.?\s*|#\s*)?\d+\b|\bonly\b"
    r"|(?<!\d )(?<!\d\d )\b(?:pieces?|parts?|bricks?)\b(?!\s*count)|\b(?:canopy|cockpit|torsos?|helmets?|capes?|weapons?|tiles?|baseplates?|hull|wheels?|figures?|polybags?|gwp|magazine)\b", re.IGNORECASE)
_PIECE_COUNT_RE = re.compile(r"\b\d[\d,]{2,5}\s*(?:pcs?|pieces?|parts|bricks)\b", re.IGNORECASE)  # "10001 pieces" is no second set number
_PROMO_RE = re.compile(r"(?<!with )(?<!and )(?<!includes )(?<!& )(?<!\+ )\b(?:promo(?:tional)?|code|stamped)\s+cards?\b", re.IGNORECASE)


def _part_words(title: str) -> set[str]:
    return {re.sub(r"[\s\d#.]+", "", m.lower()).rstrip("s") for m in _LEGO_PART_RE.findall(title)}


def same_product(ours: str, theirs: str, condition: str = "") -> bool:
    """An auction's title names exactly the product whose sold price we have. Strict: a wrong yes costs money, a wrong no a chance.

    LEGO goes by its set number alone, and only for the set itself. Anything else has to pass both of the app's own tests, the
    second one both ways round."""
    if blind_box_part(ours) != blind_box_part(theirs):
        return False
    if _PROMO_RE.search(theirs) and not _PROMO_RE.search(ours) or _worn(norm(theirs)):
        return False  # the card out of the box; a dented or opened one, which the sold prices of new ones do not fit
    if is_lego_set(ours) or is_lego_set(theirs):
        theirs = _PIECE_COUNT_RE.sub(" ", theirs)
        number = number_in(ours) if is_lego_set(ours) else ""
        return bool(number and is_lego_set(theirs) and sale_is_of(number, theirs) and not _NOT_THE_SET_RE.search(ours)
                    and not is_accessory(theirs) and not is_accessory(ours) and is_multi(theirs) == is_multi(ours)
                    and not _part_words(theirs) - _part_words(ours) and comparable(ours, _LEGO_BOX_TALK_RE.sub(" ", theirs)))
    sale = SoldCompItem(title=theirs, price_gbp=1.0, condition=condition)
    return is_same_item(ours, sale) and comparable(ours, theirs) and comparable(theirs, ours)


# ---- the prices we have ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class KnownPrice:
    title: str
    key: str
    market: float  # sold median
    low: float  # 25th percentile
    sales: int
    on: datetime
    sold_30d: int | None = None
    category: str = ""
    words: frozenset[str] = frozenset()

    def age_days(self, now: datetime) -> int:
        return max(0, (now - self.on).days)


class PriceBook:
    """Every product with a real eBay UK sold price, as one user may see it. Reads the database at most every ten minutes."""

    def __init__(self, session_factory, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.session_factory, self._now = session_factory, now
        self._books: dict[int, tuple[datetime, list[KnownPrice], dict[str, list[KnownPrice]]]] = {}
        self._keys: dict[tuple[str, str], tuple[str, frozenset[str]]] = {}
        self._lock = Lock()

    def forget(self) -> None:
        self._books.clear()

    def _key(self, title: str, url: str = "") -> tuple[str, frozenset[str]]:
        known = self._keys.get((title, url))
        if known is None:
            if len(self._keys) > 20_000:
                self._keys.clear()
            known = self._keys[(title, url)] = product_key(title, url), title_tokens(title)
        return known

    def _read(self, user_id: int) -> Iterable[KnownPrice]:
        since = self._now() - timedelta(days=STALE_DAYS)
        with self.session_factory() as db:
            deals = db.execute(
                select(Deal.title, Deal.buy_url, Deal.value_market_gbp, Deal.value_low_gbp, Deal.comps_used, Deal.ingested_at, Deal.sold_30d_count, Deal.category)
                .where(Deal.ingested_at >= since, Deal.price_basis == VERIFIED, Deal.value_market_gbp > 0, Deal.value_low_gbp > 0, Deal.status != "passed",
                       Deal.bundle_items_json == "[]", or_(Deal.owner_user_id.is_(None), Deal.owner_user_id == user_id))
                .order_by(Deal.ingested_at.desc()).limit(MOST_PRICES)).all()
            held = db.execute(
                select(LedgerEntry.title, LedgerEntry.value_market_gbp, LedgerEntry.value_low_gbp, LedgerEntry.value_comps, LedgerEntry.valued_at, LedgerEntry.value_sold_30d)
                .where(LedgerEntry.user_id == user_id, LedgerEntry.valued_at >= since, LedgerEntry.valued_at == LedgerEntry.value_checked_at,
                       LedgerEntry.value_market_gbp > 0, LedgerEntry.value_low_gbp > 0, LedgerEntry.value_comps > 0)).all()
        for title, url, market, low, sales, on, sold_30d, category in deals:
            yield self._known(title, url or "", market, low, sales, on, sold_30d, category or "")
        for title, market, low, sales, on, sold_30d in held:
            yield self._known(title, "", market, low, sales, on, sold_30d, "")

    def _known(self, title, url, market, low, sales, on, sold_30d, category) -> KnownPrice:
        key, words = self._key(title, url)
        if key.startswith("lego:") and key[5:] not in title:
            title = f"{title} {key[5:]}"  # the shop gave the set's number in its link only
        return KnownPrice(title=title, key=key, market=market, low=min(low, market), sales=sales or 0, on=_aware(on), sold_30d=sold_30d, category=category, words=words)

    def prices(self, user_id: int) -> list[KnownPrice]:
        """One price for each product, the best we have: the newest, unless that rests on one or two sales and a slightly older one does not."""
        return self._book(user_id)[0]

    def _book(self, user_id: int) -> tuple[list[KnownPrice], dict[str, list[KnownPrice]]]:
        with self._lock:
            read = self._books.get(user_id)
            if read is None or self._now() - read[0] > FRESH_FOR:
                best: dict[str, KnownPrice] = {}
                for p in sorted(self._read(user_id), key=lambda p: p.on, reverse=True):
                    name = p.key or " ".join(p.title.lower().split())
                    known = best.get(name)
                    if known is None or known.sales < FEW <= p.sales and known.on - p.on <= A_LITTLE_OLDER:
                        best[name] = p
                by_key: dict[str, list[KnownPrice]] = {}
                for p in best.values():
                    if p.key:
                        by_key.setdefault(p.key, []).append(p)
                read = self._books[user_id] = self._now(), list(best.values()), by_key
            return read[1], read[2]

    def price_of(self, user_id: int, title: str, condition: str = "") -> KnownPrice | None:
        """The sold price of the product this title names, or None when we have none or cannot be sure which one it is."""
        title = " ".join((title or "").split())
        if len(title) < 4:
            return None
        prices, by_key = self._book(user_id)
        key, words = self._key(title)
        for p in by_key.get(key, ()) if key else ():
            if same_product(p.title, title, condition):
                return p
        if key.startswith("lego:"):
            return None
        # another shop's words for it. Nearly all the words of the name we know must be there, or the full test below fails anyway
        near = [p for p in prices if p.key != key and len(p.words & words) >= max(2, 0.6 * len(p.words))]
        found = [p for p in sorted(near, key=lambda p: -len(p.words & words))[:40] if same_product(p.title, title, condition)]
        if not found:
            return None
        cheapest = min(found, key=lambda p: p.low)
        return cheapest  # two names we took for different products both fit: the lower price can only make the bid too low

    def price_of_entry(self, user_id: int, item) -> tuple[KnownPrice, int] | None:
        """The price behind a watchlist entry, and how many products it could be. An entry typed by hand ("labubu whole set") may fit
        several: the cheapest of them is given, so that its max bid is never too high for the others."""
        prices, by_key = self._book(user_id)
        if item.product_key and by_key.get(item.product_key):
            return min(by_key[item.product_key], key=lambda p: p.low), 1
        for title in dict.fromkeys(t for t in (item.note, item.term if item.kind != "url" else "") if t):
            if p := self.price_of(user_id, title):
                return p, 1
        if item.kind not in ("keyword", "sku") or item.source or len(item.term.strip()) < 4:
            return None
        fits = [p for p in prices if term_matches(item.kind, item.term, p.title, "", [])]
        return (min(fits, key=lambda p: p.low), len(fits)) if fits else None
