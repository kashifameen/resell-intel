"""Price history per product, across every shop, to spot an error price or a real clearance.

Every monitor post with a price and a shop link adds one point, and so does every in-stock listing the shop watchers read.
Each point carries the product's own key (services/product_key.py: LEGO set number, model number or normalised name),
so a price can be compared with:

* the same page before ("drop"): at least ``price_drop_pct`` (30%) under the average of what this page charged;
* the other shops ("shops"): that far under the average of two or more shops that roughly agree with each other, and
  under what they charge today, so a price cut everywhere is not taken for one shop's bargain;
* the RRP ("rrp"): that far under a price that at least two shops give as the full price, and nobody else is cheaper.

Those three are strong signals and work on a page never seen before. A shop's own "was" price alone ("clearance") is
weaker, because shops inflate them: it is shown but does not change any filter. Titles are compared as well as keys, so
another version, language or an accessory never counts as the same product.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import PriceDrop, PricePoint
from app.services.product_key import comparable, product_key
from app.services.safe_web import split_url
from app.services.shop_list import known_shop, only_an_address

logger = logging.getLogger("resell-intel.price-history")

WINDOW_DAYS = 60
KEEP_DAYS = 120
MIN_EARLIER_POINTS = 2
SAME_PRICE_GAP = timedelta(hours=6)  # the same price again within this long is not a new point
SAME_LISTING_GAP = timedelta(days=7)  # a shop's list is read every hour, so an unchanged price is noted once a week
SHOPS_AGREE = 1.6  # averages further apart than this are not all the same product, or not all normal prices
RRP_AGREE = 0.05
TOO_GOOD = 0.1  # a tenth of the usual price is a different thing (a part, a deposit), not a bargain
FLAG_AGAIN_DAYS = 30
STRONG = ("drop", "shops", "rrp")


def page_key(url: str) -> str:
    parts = split_url(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    return hashlib.sha1(f"{host}{path}".encode()).hexdigest() if host and path else ""


_SAME_SHOP = {"theentertainer": "thetoyshop", "entertainer": "thetoyshop", "johnlewispartners": "johnlewis", "smythstoys": "smyths",
              "amazoncouk": "amazon", "smythstoyssuperstores": "smyths", "sports": "sportsdirect", "marksspencer": "marksandspencer",
              "curryspcworld": "currys", "bm": "bmstores", "disney": "disneystore", "shopdisney": "disneystore",
              }  # one shop under two names: its own, and the one in its web address


def shop_id(name: str) -> str:
    """"Smyths Toys UK (via HotUKDeals)" and "Smyths" are one shop."""
    name = re.sub(r"\(.*?\)", " ", (name or "").lower())
    name = re.sub(r"^(?:www\.)|\.(?:co\.uk|com|net|uk)\b", "", name.strip())
    words = [w for w in re.findall(r"[a-z0-9]+", name)]
    while len(words) > 1 and words[-1] in ("uk", "toys", "online", "store", "shop", "direct", "gb", "ltd"):
        words.pop()
    name = "".join(words)
    return _SAME_SHOP.get(name, name)


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _before_this_price(points: list[tuple[float, datetime]], price: float) -> list[tuple[float, datetime]]:
    """A page's earlier prices, newest first, without those already at today's price: it is not part of its own average."""
    start = next((i for i, (p, _) in enumerate(points) if abs(p - price) > 0.005), len(points))
    return points[start:]


def _enough(points: list[tuple[float, datetime]], now: datetime) -> int:
    """How many earlier prices make a usual price at a shop we read every hour. An unchanged price is only noted once a week,
    so one that has stood for a day is enough there."""
    return 1 if points and now - points[-1][1] >= timedelta(days=1) else MIN_EARLIER_POINTS


@dataclass
class PriceSignal:
    kind: str  # "drop", "shops", "rrp" or "clearance": see the top of the file
    pct: float
    reference_gbp: float
    points: int = 0

    @property
    def strong(self) -> bool:
        return self.kind in STRONG

    @property
    def text(self) -> str:
        if self.kind == "drop":
            return f"📉 {self.pct:.0f}% under its usual £{self.reference_gbp:.2f} ({self.points} earlier price{'s' if self.points != 1 else ''})"
        if self.kind == "shops":
            return f"📉 {self.pct:.0f}% under the £{self.reference_gbp:.2f} average at {self.points} other shops"
        if self.kind == "rrp":
            return f"📉 {self.pct:.0f}% under the £{self.reference_gbp:.2f} RRP, cheapest of {self.points} shops"
        return f"🏷 {self.pct:.0f}% off the shop's £{self.reference_gbp:.2f}"


@dataclass
class _Seen:
    """One stored price of a product, as compared across shops."""

    title: str
    shop: str
    price: float
    was: float | None
    when: datetime
    page: str = ""


class PriceHistory:
    def __init__(self, session_factory: sessionmaker[Session], drop_pct: float = 30.0) -> None:
        self.session_factory = session_factory
        self.drop_pct = drop_pct
        self.stats = {"points": 0, "drops": 0, "clearances": 0, "under_other_shops": 0, "under_rrp": 0}
        self._writes = 0
        # Shop pages that sell a small and a big version: which of the two the price is for depends on what is in stock, so it
        # is compared with nothing. Filled in at every read of the shop's list
        self.mixed: set[str] = set()

    # ---- one post --------------------------------------------------------------------------------------------
    def observe(self, url: str, title: str, shop: str, price: float | None, was_price: float | None = None,
                now: datetime | None = None, shop_post: bool = False, unclear: bool = False) -> PriceSignal | None:
        """Record this price for its page and say whether it is a drop or a clearance. ``unclear``: the post contradicts its title, so the
        price is no other shop's price for that product. Never raises."""
        key = page_key(url)
        if not key or not price or price <= 0:
            return None
        now, shop = now or datetime.now(timezone.utc), known_shop(url) or shop
        mixed = key in self.mixed
        try:
            product = "" if mixed or unclear else product_key(title, url)
            with self.session_factory() as db:
                earlier = db.execute(
                    select(PricePoint).where(PricePoint.key == key, PricePoint.seen_at >= now - timedelta(days=WINDOW_DAYS))
                    .order_by(PricePoint.seen_at.desc()).limit(60)
                ).scalars().all()
                elsewhere = self._seen(db, [product], now).get(product, []) if product else []
                before = [] if mixed else _before_this_price([(p.price_gbp, _aware(p.seen_at)) for p in earlier], price)
                signal = self._signal(price, was_price, before, self._across(title, shop, price, was_price, elsewhere, key)[0],
                                      enough=_enough(before, now) if shop_post else MIN_EARLIER_POINTS)
                last = earlier[0] if earlier else None
                if last is None or abs(last.price_gbp - price) > 0.005 or now - _aware(last.seen_at) > SAME_PRICE_GAP:
                    db.add(PricePoint(key=key, title=(title or "")[:300], shop=(shop or "")[:160], price_gbp=price,
                                      was_price_gbp=was_price, seen_at=now, product_key=product))
                    self.stats["points"] += 1
                    self._tidy(db, now)
                if signal is not None and signal.strong:
                    self._remember_drop(db, key, product, title, shop, url, price, signal, now)
                db.commit()
        except Exception as exc:
            logger.debug("Price history failed: %s", exc)
            return None
        self._count(signal)
        return signal

    def _signal(self, price: float, was_price: float | None, earlier: list[tuple[float, datetime]],
                across: PriceSignal | None = None, enough: int = MIN_EARLIER_POINTS) -> PriceSignal | None:
        if len(earlier) >= enough:
            usual = sum(p for p, _ in earlier) / len(earlier)
            pct = (1 - price / usual) * 100 if usual > 0 else 0
            if pct >= self.drop_pct:
                return PriceSignal("drop", pct, usual, len(earlier))
        if across is not None:
            return across
        if was_price and was_price > price:
            pct = (1 - price / was_price) * 100
            if pct >= self.drop_pct:
                return PriceSignal("clearance", pct, was_price)
        return None

    # ---- the same product at other shops ---------------------------------------------------------------------
    @staticmethod
    def _seen(db: Session, products: list[str], now: datetime) -> dict[str, list[_Seen]]:
        """product key -> its stored prices in the window, newest first."""
        out: dict[str, list[_Seen]] = defaultdict(list)
        products = [p for p in products if p]
        for i in range(0, len(products), 400):
            rows = db.execute(
                select(PricePoint.product_key, PricePoint.title, PricePoint.shop, PricePoint.price_gbp, PricePoint.was_price_gbp,
                       PricePoint.seen_at, PricePoint.key)
                .where(PricePoint.product_key.in_(products[i:i + 400]), PricePoint.seen_at >= now - timedelta(days=WINDOW_DAYS))
                .order_by(PricePoint.seen_at.desc()).limit(6000)).all()
            for product, title, shop, price, was, when, page in rows:
                out[product].append(_Seen(title, shop, price, was, _aware(when), page))
        return out

    def _across(self, title: str, shop: str, price: float, was: float | None, seen: list[_Seen],
                page: str = "") -> tuple[PriceSignal | None, float | None]:
        """(signal, the other shops' average) for one listing. The average is None without two shops that agree."""
        here = shop_id(shop)
        others: dict[str, list[_Seen]] = defaultdict(list)
        owner: dict[str, str] = {}  # one page posted under two shop names is still one shop
        for s in seen:
            name = owner.setdefault(s.page, shop_id(s.shop))
            if s.page != page and name != here and comparable(title, s.title):
                others[name].append(s)
        if not others:
            return None, None
        averages = sorted(sum(s.price for s in rows) / len(rows) for rows in others.values())
        while len(averages) >= 2 and averages[-1] > averages[0] * SHOPS_AGREE:
            averages.pop()  # the dearest does not agree with the rest: leave it out, never the cheapest
        usual = sum(averages) / len(averages) if len(averages) >= 2 else None
        now_elsewhere = [rows[0].price for rows in others.values()]
        if usual and price >= usual * TOO_GOOD:
            today = min(usual, median(now_elsewhere))
            if (pct := (1 - price / today) * 100) >= self.drop_pct:
                return PriceSignal("shops", pct, today, len(averages)), usual
        # a full price two shops agree on, this one included, and nobody else cheaper today
        full = {here: max(price, was or 0), **{name: max(max(s.price, s.was or 0) for s in rows) for name, rows in others.items()}}
        rrp = max((v for name, v in full.items()
                   if any(abs(v - w) <= v * RRP_AGREE for other, w in full.items() if other != name)), default=0)
        if rrp and price >= rrp * TOO_GOOD and price <= min(now_elsewhere) * 1.001 and (pct := (1 - price / rrp) * 100) >= self.drop_pct:
            return PriceSignal("rrp", pct, rrp, len(others) + 1), usual
        return None, usual

    def elsewhere(self, title: str, shop: str, now: datetime | None = None) -> dict[str, float]:
        """What the other shops last asked for this very product: {shop: price}."""
        out: dict[str, float] = {}
        product = product_key(title)
        if product:
            with self.session_factory() as db:
                for s in self._seen(db, [product], now or datetime.now(timezone.utc))[product]:  # newest first
                    if shop_id(s.shop) != shop_id(shop) and comparable(title, s.title):
                        out.setdefault(shop_id(s.shop), s.price)
        return out

    def asks(self, title: str, shop: str, days: int = 30, now: datetime | None = None) -> list[dict]:
        """The other shops' newest price for this very product in the last ``days``: [{"shop", "price", "was", "days"}], one each.
        Only shops the app knows: anyone can put up a page that "asks" £200."""
        now, out = now or datetime.now(timezone.utc), {}
        product, here = product_key(title), shop_id(shop)
        if not product:
            return []
        with self.session_factory() as db:
            rows = self._seen(db, [product], now)[product]  # newest first
        for s in rows:
            name = "" if only_an_address(s.shop) else shop_id(s.shop)
            if name and name != here and name not in out and now - s.when <= timedelta(days=days) and comparable(title, s.title):
                out[name] = {"shop": s.shop or name, "price": s.price, "was": s.was, "days": (now - s.when).days}
        return list(out.values())

    # ---- a shop's whole list ---------------------------------------------------------------------------------
    def observe_shop(self, shop: str, products: list[dict], now: datetime | None = None
                     ) -> tuple[dict[str, PriceSignal], dict[str, float]]:
        """Record a shop's in-stock list. Returns the listings newly found far under their own usual price, the other shops
        or the RRP, and the other shops' average price where it is known; both by product page. Runs in a thread. Never raises.

        All the comparing is done before anything is written, so the database is only locked for the moment that takes."""
        now = now or datetime.now(timezone.utc)
        signals: dict[str, PriceSignal] = {}
        usual: dict[str, float] = {}
        try:
            listed = [(p, page_key(p["url"]), "" if p.get("mixed") else product_key(p["title"], p["url"])) for p in products if p.get("price")]
            for p, key, _ in listed:
                (self.mixed.add if p.get("mixed") else self.mixed.discard)(key)
            pages: dict[str, list[tuple[float, datetime]]] = defaultdict(list)  # this shop's own pages, newest price first
            with self.session_factory() as db:
                keys = [key for _, key, _ in listed]
                for i in range(0, len(keys), 400):
                    for key, price, when in db.execute(
                            select(PricePoint.key, PricePoint.price_gbp, PricePoint.seen_at)
                            .where(PricePoint.key.in_(keys[i:i + 400]), PricePoint.seen_at >= now - timedelta(days=WINDOW_DAYS))
                            .order_by(PricePoint.seen_at.desc())).all():
                        pages[key].append((price, _aware(when)))
                seen = self._seen(db, sorted({product for _, _, product in listed}), now)
            points: list[PricePoint] = []
            drops: list[tuple] = []
            done: set[str] = set()
            for p, key, product in listed:
                if key in done:
                    continue
                done.add(key)
                before = pages[key][0] if key in pages else None
                if before is None or abs(before[0] - p["price"]) > 0.005 or now - before[1] > SAME_LISTING_GAP:
                    points.append(PricePoint(key=key, title=p["title"][:300], shop=shop[:160], price_gbp=p["price"],
                                             was_price_gbp=p.get("was"), seen_at=now, product_key=product))
                signal, average = self._across(p["title"], shop, p["price"], p.get("was"), seen.get(product, []), key) if product else (None, None)
                if average:
                    usual[p["url"]] = average
                earlier = [] if p.get("mixed") else _before_this_price(pages.get(key, []), p["price"])
                own = self._signal(p["price"], None, earlier, signal, enough=_enough(earlier, now))
                if own is not None:
                    drops.append((key, product, p["title"], shop, p["url"], p["price"], own, now))
            with self.session_factory() as db:
                db.add_all(points)
                for drop in drops:
                    if self._remember_drop(db, *drop):
                        signals[drop[4]] = drop[6]
                        self._count(drop[6])
                self._tidy(db, now, every=1)
                db.commit()
            self.stats["points"] += len(points)
        except Exception as exc:
            logger.warning("Could not record %s's prices: %s", shop, exc)
            return {}, {}
        return signals, usual

    def _count(self, signal: PriceSignal | None) -> None:
        if signal is not None:
            self.stats[{"drop": "drops", "shops": "under_other_shops", "rrp": "under_rrp"}.get(signal.kind, "clearances")] += 1

    def _tidy(self, db: Session, now: datetime, every: int = 500) -> None:
        self._writes += 1
        if self._writes % every == 0:
            db.execute(delete(PricePoint).where(PricePoint.seen_at < now - timedelta(days=KEEP_DAYS)))
            db.execute(delete(PriceDrop).where(PriceDrop.seen_at < now - timedelta(days=WINDOW_DAYS)))

    @staticmethod
    def _remember_drop(db: Session, key: str, product: str, title: str, shop: str, url: str, price: float, signal: PriceSignal,
                       now: datetime) -> bool:
        """True when this page was not already flagged at about this price."""
        row = db.get(PriceDrop, key)
        if row is not None and price > row.price_gbp * 0.95 and now - _aware(row.seen_at) < timedelta(days=FLAG_AGAIN_DAYS):
            return False
        if row is None:
            row = PriceDrop(key=key)
            db.add(row)
        row.product_key, row.title, row.shop, row.url = product, (title or "")[:300], (shop or "")[:160], url[:2000]
        row.price_gbp, row.usual_gbp, row.why, row.seen_at = price, signal.reference_gbp, signal.text[:200], now
        return True

    # ---- reading ---------------------------------------------------------------------------------------------
    def recent_drops(self, limit: int = 12, days: int = 7) -> list[PriceDrop]:
        try:
            with self.session_factory() as db:
                return list(db.execute(select(PriceDrop).where(PriceDrop.seen_at >= datetime.now(timezone.utc) - timedelta(days=days))
                                       .order_by(PriceDrop.seen_at.desc()).limit(limit)).scalars().all())
        except Exception:
            return []

    def fill_in_keys(self, batch: int = 400) -> int:
        """Work out the product key of points stored before there was one. Returns how many this call did."""
        with self.session_factory() as db:
            rows = db.execute(select(PricePoint).where(PricePoint.product_key.is_(None)).limit(batch)).scalars().all()
            for row in rows:
                row.product_key = product_key(row.title)
            db.commit()
            return len(rows)

    def recent(self, url: str, limit: int = 12) -> list[PricePoint]:
        key = page_key(url)
        if not key:
            return []
        try:
            with self.session_factory() as db:
                return list(db.execute(select(PricePoint).where(PricePoint.key == key)
                                       .order_by(PricePoint.seen_at.desc()).limit(limit)).scalars().all())
        except Exception:
            return []

    def count(self, url: str) -> int:
        """How many stored prices this product page has (0 when none or no link)."""
        key = page_key(url)
        if not key:
            return 0
        try:
            with self.session_factory() as db:
                return int(db.execute(select(func.count(PricePoint.id)).where(PricePoint.key == key)).scalar_one())
        except Exception:
            return 0

    def status(self) -> dict:
        return dict(self.stats)
