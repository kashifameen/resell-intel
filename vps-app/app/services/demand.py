"""How many people bought it: orders in the group's checkout logs, counted per shoe or garment and day.

The logs of the members' checkout tools name every order that went through. Dozens of orders for one shoe within a day say that people who
resell expect money in it, before eBay has a single sale of it. Free, and nothing else says it as early (user, 28 Dec: "populate all
sections if they have good resell value"). Only the name of the goods is kept, never who ordered. The count opens a price check
(streetwear.edge); it never says what the thing is worth.

A log may write a member's name into the product's line. So what is shown (``top``, GET /api/wear-orders, which anybody can read) is either
the title of a shop's own post of the same thing or only the words this app knows: maker, model, kind, colour. Never the log's text. And what
an order is counted under is stored as a fingerprint, from which nobody can read a name.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from threading import Lock

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import WearOrder, WearOrderPost
from app.schemas import IngestPayload
from app.services import streetwear
from app.services.sneaker_log import product_of

logger = logging.getLogger("resell-intel.demand")

DAYS = 2  # today and yesterday
KEEP_DAYS = 14
_LOG_RE = re.compile(r"\bcheck-?outs?\b.*\blogs?\b", re.IGNORECASE)
_SEVERAL_RE = re.compile(r"^\W*(\d{1,2})\s*x\s+|\s+x\s*(\d{1,2})\W*$", re.IGNORECASE)  # "2x Jordan Hydro XI"
# Whose order it was: "kash_reseller bagged Nike ...", "New order for John Smith: Nike ...", "(bought by @kash)", "- kash#1234", an address
_PARTS_RE = re.compile(r"\s+[-–—|]{1,2}\s+|\s*\|\s*|\s*[()\[\]]\s*")  # "Nike Kobe 6 Protro Coals - John Smith"
_A_JORDAN_RE = re.compile(r"\s+[-–—|]+\s+jordan\s+[a-z]+\s*$", re.IGNORECASE)  # behind a Nike's name: somebody called Jordan Brown
_WHO_RE = re.compile(r"^[^(\[]{0,60}?\b(?:bagged|copped|secured|checked\s+out|bought|ordered|purchased|cooked|got)\b(?!\s+(?:by|for)\b)\s*:?\s+(?=\S)|^[^:]{0,60}\border\s+(?:for|by|from)\s+[^:]{1,60}:\s*|"
                     r"[(\[]?\s*\b(?:bought|ordered|purchased|copped|secured|bagged|checked\s+out)?\s*\b(?:by|for)\s+[@<][^)\]]*[)\]]?|<[@#!&]+\d+>|(?:[-|·]\s*)?\S+#\d{4}\b|\S+@\S+|(?<!\S)@\S+", re.IGNORECASE)


def is_order_log(channel_name: str) -> bool:
    return bool(_LOG_RE.search(re.sub(r"[^a-z]+", "-", (channel_name or "").lower())))


def order_name(name: str) -> str:
    """What was ordered, without who ordered it, "2x" before it and the size behind it."""
    name = streetwear.without_size(_SEVERAL_RE.sub("", _WHO_RE.sub(" ", name or "").strip(" -|"))).strip()
    return name if (cut := _A_JORDAN_RE.search(name)) is None or not keys(name[:cut.start()]) else name[:cut.start()]


def goods_in(name: str) -> str:
    """The part of a line that names the goods by itself, or the whole of it: "John Smith | Nike Kobe 6 Protro Coals"."""
    whole = streetwear.read(name)
    same = (part for part in _PARTS_RE.split(name) if part and (said := streetwear.read(part)).makers == whole.makers and said.models == whole.models and said.kind == whole.kind and _names(part))
    return next(same, name)


def _print_of(key: str) -> str:
    return hashlib.blake2b(key.encode(), digest_size=12).hexdigest()


def keys(title: str) -> set[str]:
    return {_print_of(k) for k in _names(title)}


def _names(title: str) -> set[str]:
    """What this shoe or garment is counted under: its style code, and its name. Where it has a name of its own the colour is left out:
    one log writes "Palace Oakley Fleece Black Camo", the next only the fleece."""
    if not streetwear.kind_of(title) or not streetwear.names_one(title):
        return set()
    said = streetwear.read(title)
    own = streetwear.own_words(said) if said.shoes or len(said.makers) == 1 else []  # a collaboration's fleece is one thing in every colour
    line = [*said.makers, *said.models, *said.heights, *said.versions, said.kind, *(said.ages & {"gs", "ps", "td", "kids"}), *own]
    if said.shoes and not own:
        line += said.colours
    out = {"name " + " ".join(sorted({w for w in line if w}))} if own or said.colours or len(said.makers) > 1 else set()
    return {k for k in out | {f"code {style}{colour}".lower() for style, colour in said.codes if colour}}


class Demand:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.stats = {"orders": 0, "other_goods": 0}
        self._counts: dict[tuple[str, str], int] | None = None  # (day, key) -> orders, of the last DAYS days
        self._named: set[str] = set()  # keys that carry a shop's title already
        self._lock = Lock()

    @staticmethod
    def _days(now: datetime) -> list[str]:
        return [(now - timedelta(days=n)).strftime("%Y-%m-%d") for n in range(DAYS)]

    def _load(self, now: datetime) -> dict[tuple[str, str], int]:
        if self._counts is None:
            with self.session_factory() as db:
                rows = db.execute(select(WearOrder.day, WearOrder.product_key, WearOrder.count).where(WearOrder.day.in_(self._days(now)))).all()
            self._counts = {(day, key): count for day, key, count in rows}
        return self._counts

    def observe(self, payload: IngestPayload, now: datetime | None = None) -> bool:
        """Count one post of a checkout log, with every order in it. Never raises; True when one was of a shoe or garment that says which it is."""
        if not is_order_log(payload.channel_name):
            return False
        now = now or datetime.now(timezone.utc)
        try:
            orders = [name for embed in payload.embeds if (name := order_name(product_of(payload.model_copy(update={"embeds": [embed]}))[0]))]
            found = [(name, keys(name) | keys(goods_in(name))) for name in orders]
            self.stats["other_goods"] += sum(not k for _, k in found)
            if not (found := [(name, k) for name, k in found if k]):
                return False
            day = now.strftime("%Y-%m-%d")
            with self._lock, self.session_factory() as db:
                counts = self._load(now)
                if payload.message_id:
                    if db.get(WearOrderPost, payload.message_id[:64]) is not None:
                        return False  # the forwarder sent it twice
                    db.add(WearOrderPost(message_id=payload.message_id[:64], day=day))
                new_day = not any(d == day for d, _ in counts)
                shown = {key: streetwear.described(goods_in(name))[:160] for name, its_keys in found for key in its_keys}
                for key, orders in Counter(key for _, its_keys in found for key in its_keys).items():  # a pair for each of two people is one row
                    row = db.get(WearOrder, (day, key))
                    if row is None:
                        row = WearOrder(day=day, product_key=key, title=shown[key], count=0)
                        db.add(row)
                    row.count += orders
                    counts[(day, key)] = row.count
                if new_day:
                    db.execute(delete(WearOrder).where(WearOrder.day < (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")))
                    db.execute(delete(WearOrderPost).where(WearOrderPost.day < (now - timedelta(days=DAYS)).strftime("%Y-%m-%d")))
                    self._counts, self._named = {k: v for k, v in counts.items() if k[0] in self._days(now)}, set()
                db.commit()
            self.stats["orders"] += len(found)
            return True
        except Exception as exc:  # a count must never break ingest
            self._counts = None  # it may be ahead of what was stored
            logger.warning("Order count failed: %s", exc.__class__.__name__)
            return False

    def in_a_shop(self, title: str, now: datetime | None = None) -> None:
        """A shop's own post of something that was ordered: from now on the count is shown under its title. Never raises."""
        now = now or datetime.now(timezone.utc)
        if _WHO_RE.search(title or ""):
            return  # "kash_reseller secured Palace Oakley Fleece": a member's post with the shop's link
        try:
            with self._lock:
                counts = self._load(now)
                mine = [k for k in keys(title) if k not in self._named and any((day, k) in counts for day in self._days(now))]
                if not mine:
                    return
                with self.session_factory() as db:
                    for row in db.execute(select(WearOrder).where(WearOrder.product_key.in_(mine), WearOrder.day.in_(self._days(now)))).scalars():
                        row.title = streetwear.without_size(title)[:160]
                    db.commit()
                self._named |= set(mine)
        except Exception as exc:
            logger.warning("An order could not be given its title: %s", exc.__class__.__name__)

    def bought(self, title: str, now: datetime | None = None) -> int:
        """Orders of this one, today and yesterday."""
        now = now or datetime.now(timezone.utc)
        try:
            with self._lock:
                counts = self._load(now)
                return max((sum(counts.get((day, key), 0) for day in self._days(now)) for key in keys(title)), default=0)
        except Exception as exc:
            logger.warning("Order count could not be read: %s", exc.__class__.__name__)
            return 0

    def top(self, limit: int = 30, now: datetime | None = None) -> list[dict]:
        """The most ordered shoes and clothes of today and yesterday, each once."""
        with self.session_factory() as db:
            rows = db.execute(select(WearOrder).where(WearOrder.day.in_(self._days(now or datetime.now(timezone.utc))))).scalars().all()
        by_key: dict[str, dict] = {}
        for r in rows:
            one = by_key.setdefault(r.product_key, {"title": r.title, "orders": 0})
            one["orders"] += r.count
        best: dict[str, dict] = {}
        for one in by_key.values():
            if one["title"] not in best or best[one["title"]]["orders"] < one["orders"]:
                best[one["title"]] = one
        return sorted(best.values(), key=lambda one: -one["orders"])[:limit]
