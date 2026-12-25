"""What a shop's gift cards and cashback take off the price: raw profit, and "stacked" profit with them counted.

Each user keeps a table of the shops they buy from (Settings, "Gift cards and cashback"): a gift-card discount, a cashback
rate, or both. Nothing is guessed: a shop that is not in the table gets the "every other shop" rate, which is 0 by default.

Raw profit is the one everything is decided by. A deal is only HIGH PRIORITY on its stacked profit when the user switches
that on, because a rate can end the day before a drop and cashback can be refused.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from app.services.safe_web import host_of
from app.services.shop_list import known_shop

MAX_PCT = 50.0
STALE_DAYS = 30  # rates change often, so an old one is marked
CACHE_SECONDS = 60

_DROP_WORDS = {"the", "uk", "co", "com", "ltd", "limited", "plc", "store", "shop", "online", "official", "partners", "and", "toys", "pc", "world", "gb"}
_TLDS = {"co", "uk", "com", "net", "org", "eu", "shop", "store", "io", "www", "gb"}
_ALIASES = {"ms": "marksspencer", "marksandspencer": "marksspencer", "jl": "johnlewis", "waitrosejohnlewis": "johnlewis", "sainsburystu": "sainsburys",
            "tuclothing": "sainsburys", "bandm": "bm", "bq": "diy", "smythstoys": "smyths", "smythssuperstores": "smyths", "smyth": "smyths", "hof": "houseoffraser", "amzn": "amazon",
            # one shop under another name than the one it has in shop_list
            "gamesworkshop": "warhammer", "gamesworkshopwarhammer": "warhammer", "warhammergamesworkshop": "warhammer", "blacklibrary": "warhammer",
            "ninjakitchen": "ninja", "sharkclean": "shark", "mynintendo": "nintendo",
            "zatugames": "zatu", "playstationdirect": "playstation", "assairecords": "assai", "endclothing": "end", "goldsborobooks": "goldsboro"}


def shop_key(name: str) -> str:
    """One key for "Argos", "argos.co.uk", "https://www.argos.co.uk/product/1" and "Argos UK". An address the app knows goes by the shop's
    name: a rate saved for "The Perfume Shop" was not found for a link to theperfumeshop.com, nor one for "Games Workshop" for warhammer.com."""
    text = "".join(c for c in unicodedata.normalize("NFKD", re.sub("[™®©]", "", name or "")) if not unicodedata.combining(c))  # "Pokémon Center"
    text, words = text.strip().lower().replace("'", "").replace("’", ""), []
    if "://" in text or re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", text):
        link = text if "://" in text else f"//{text}"
        words = [w for w in host_of(link).split(".") if w not in _TLDS][-1:]
        text = "" if words in (["sharkclean"], ["ninjakitchen"]) else known_shop(link).lower()  # one shop in shop_list, but each has its own rates
    if text:
        words = re.findall(r"[a-z0-9]+", text)
        words = [w for w in words if w not in _DROP_WORDS] or words
    key = "".join(words).replace("-", "")
    return _ALIASES.get(key, key)[:60]


@dataclass(frozen=True)
class Rate:
    shop: str
    gift_pct: float = 0.0
    gift_via: str = ""
    cashback_pct: float = 0.0
    cashback_via: str = ""

    @property
    def pct(self) -> float:
        """Both together: the cashback is paid on what is left after the gift-card discount."""
        return round((1 - (1 - self.gift_pct / 100) * (1 - self.cashback_pct / 100)) * 100, 2)

    @property
    def label(self) -> str:
        parts = [f"{via or kind} {pct:g}%" for pct, via, kind in (
            (self.gift_pct, self.gift_via, "gift card"), (self.cashback_pct, self.cashback_via, "cashback")) if pct > 0]
        return " + ".join(parts)

    @property
    def shop_key(self) -> str:
        return shop_key(self.shop)


# Offered in Settings to save typing. Nobody looked these rates up: they count for nothing until the user saves them
EXAMPLES = (Rate("Argos", gift_pct=4.0, gift_via="JamDoughnut"), Rate("John Lewis", gift_pct=5.0, gift_via="EverUp"),
            Rate("Currys", cashback_pct=3.0, cashback_via="TopCashback"))


def examples_for(shops: list[str]) -> list[Rate]:
    """The suggestions for shops that are not in the user's table yet."""
    have = {shop_key(shop) for shop in shops}
    return [rate for rate in EXAMPLES if rate.shop_key not in have]


@dataclass(frozen=True)
class Stack:
    """The same deal without and with the discount."""

    raw_net: float
    raw_roi: float
    net: float
    roi: float
    saving: float  # per unit
    pct: float
    label: str


@dataclass
class _Book:
    rates: dict[str, Rate] = field(default_factory=dict)
    other_pct: float = 0.0  # every other shop
    high_on_stacked: bool = False
    read_at: float = 0.0


class Discounts:
    """Each user's table, remembered for a minute. ``scorer()`` is the user whose settings price the shared deals."""

    def __init__(self, session_factory, scorer=None) -> None:
        self.session_factory, self._scorer = session_factory, scorer
        self._books: dict[int, _Book] = {}
        self._notes: dict[int, str] = {}
        self._lock = threading.Lock()

    def forget(self) -> None:
        with self._lock:
            self._books.clear()

    def say(self, user_id: int, note: str) -> None:
        """For the next look at Settings: which line of the table made way for another."""
        self._notes[user_id] = note

    def note(self, user_id: int) -> str:
        return self._notes.pop(user_id, "")

    def _book(self, user_id: int | None) -> _Book:
        from app.models import AppSettings, RetailerDiscount
        from app.services.worker import get_admin_user_id

        known = self._books.get(user_id or 0)
        if known is not None and time.monotonic() - known.read_at < CACHE_SECONDS:
            return known
        with self.session_factory() as db:
            who = user_id or get_admin_user_id(db)
            row = db.execute(select(AppSettings.default_cashback_pct, AppSettings.high_priority_on_stacked)
                             .where(AppSettings.user_id == who)).first()
            # Of two lines for one shop the one under the shop's own name counts, and else the one looked up last
            rates = sorted(db.execute(select(RetailerDiscount).where(RetailerDiscount.user_id == who)).scalars(),
                           key=lambda r: (r.shop_key == shop_key(r.shop), r.checked_at.timestamp() if r.checked_at else 0.0))
            book = _Book({shop_key(r.shop) or r.shop_key: Rate(r.shop, r.gift_pct, r.gift_via, r.cashback_pct, r.cashback_via) for r in rates},
                         float(row[0] or 0) if row else 0.0, bool(row[1]) if row else False, time.monotonic())
        with self._lock:
            self._books[user_id or 0] = book
        return book

    def rate_for(self, deal: Any, user_id: int | None = None) -> Rate | None:
        """The rate for this deal's shop: by the shop's own address first, as its name can be written many ways."""
        book = self._book(user_id)
        for name in (getattr(deal, "buy_url", ""), getattr(deal, "retailer", "")):
            if (key := shop_key(name or "")) and (rate := book.rates.get(key)) is not None:
                return rate
        return Rate("every other shop", cashback_pct=book.other_pct) if book.other_pct > 0 else None

    def stack(self, deal: Any, user_id: int | None = None, best_exit: bool = False) -> Stack | None:
        """Raw and stacked profit on one unit, or None when nothing comes off at this shop. The stored profit already has the
        "every other shop" cashback of whoever it was priced for in it, so that comes out first."""
        inside = float(getattr(deal, "cashback_gbp", 0) or 0)
        rate, buy = self.rate_for(deal, user_id), float(getattr(deal, "buy_price_gbp", 0) or 0)
        saving = round(buy * rate.pct / 100, 2) if rate else 0.0
        if buy <= 0 or (saving <= 0 and inside <= 0):
            return None
        net = deal.net_profit_gbp
        if best_exit and getattr(deal, "best_exit_net_gbp", None) is not None:
            net = deal.best_exit_net_gbp
        raw = round(float(net or 0) - inside, 2)
        stacked, cost = round(raw + saving, 2), max(buy - saving, 0.01)
        return Stack(raw, round(raw / buy * 100, 1), stacked, round(stacked / cost * 100, 1), saving, rate.pct if rate else 0.0, rate.label if rate else "")

    def counted_for_priority(self, deal: Any) -> float:
        """How much of the discount may count when a deal is ranked: nothing, unless its owner switched that on."""
        owner = getattr(deal, "owner_user_id", None)
        if not self._book(owner).high_on_stacked:
            return 0.0
        found = self.stack(deal, owner)
        return found.saving if found else 0.0


def is_old(checked_at: datetime | None, now: datetime | None = None) -> bool:
    if checked_at is None:
        return True
    checked_at = checked_at.replace(tzinfo=timezone.utc) if checked_at.tzinfo is None else checked_at
    return (now or datetime.now(timezone.utc)) - checked_at > timedelta(days=STALE_DAYS)


BOOK: Discounts | None = None  # set by main.py


def stack_of(deal: Any, user_id: int | None = None, best_exit: bool = False) -> Stack | None:
    return BOOK.stack(deal, user_id, best_exit) if BOOK is not None else None


def stack_line(deal: Any, user_id: int | None = None) -> str:
    """"Stacked profit £18.40 (37% ROI) with JamDoughnut 4%", which an alert says beside the raw profit."""
    found = stack_of(deal, user_id, best_exit=True)
    return f"Stacked profit £{found.net:.2f} ({found.roi:.0f}% ROI) with {found.label}" if found and found.saving > 0 else ""


def hit_line(hit: Any) -> str:
    """The same for a watchlist alert (watchlist.WatchHit), which always has a price but only on the app's own entries a profit."""
    if BOOK is None or not hit.price_gbp:
        return ""
    try:
        rate = BOOK.rate_for(SimpleNamespace(buy_url=hit.url, retailer=hit.shop), hit.user_id)
    except Exception:  # a database hiccup must never stop an alert
        return ""
    saving = round(hit.price_gbp * rate.pct / 100, 2) if rate else 0.0
    if saving <= 0:
        return ""
    return f"With {rate.label}: about £{hit.price_gbp - saving:.2f}" + (f", stacked profit £{hit.profit_gbp + saving:.2f}" if hit.profit_gbp is not None else "")
