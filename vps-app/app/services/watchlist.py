"""Watchlist: tell a user the moment something they named is posted, with no AI call and no price lookup.

A watch is a keyword ("prismatic evolutions etb"), a set or model number ("76178") or a product link, with an
optional target price. Every post the forwarder or the deal feeds send in is checked against the active watches
before any channel filter, so a watch reaches all the channels, not just the ones the AI budget covers.
Second-hand, single-card and footwear posts are still left out.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import WatchItem
from app.services.monitor_embed import read_monitor_post, retailer_name
from app.services.product_memory import post_title

logger = logging.getLogger("resell-intel.watchlist")

MAX_ITEMS_PER_USER = 50
REPEAT_HOURS = 12  # the same watch + the same page alerts once in this long
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_PRICE_RE = re.compile(r"£\s*(\d[\d,]*(?:\.\d{1,2})?)")
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_/]{2,29}$")


def detect_kind(term: str) -> str:
    """"url" for a link, "sku" for one code with a digit in it (76178, WH-1000XM5), else "keyword"."""
    term = (term or "").strip()
    if term.lower().startswith(("http://", "https://")):
        return "url"
    if _SKU_RE.match(term) and any(ch.isdigit() for ch in term):
        return "sku"
    return "keyword"


def _page(url: str) -> str:
    """host + path with no scheme, www, query or trailing slash: two addresses of the same page compare equal."""
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}".lower()


def term_matches(kind: str, term: str, title: str, text: str, urls: list[str]) -> bool:
    term = (term or "").strip()
    if not term:
        return False
    if kind == "url":
        want = _page(term)
        return bool(want) and any(_page(u) == want for u in urls)
    haystack = f"{title}\n{text[:600]}".lower()
    if kind == "sku":
        code = re.escape(term.lower())
        return re.search(rf"(?<![a-z0-9]){code}(?![a-z0-9])", haystack) is not None
    words = _TOKEN_RE.findall(term.lower())
    have = set(_TOKEN_RE.findall(haystack))
    return bool(words) and all(w in have for w in words)


@dataclass
class WatchHit:
    item_id: int
    user_id: int
    term: str
    target_price_gbp: float | None
    title: str
    price_gbp: float | None
    was_price_gbp: float | None
    url: str
    shop: str
    channel_name: str


class Watchlist:
    def __init__(self, session_factory: sessionmaker[Session],
                 notify: Callable[[WatchHit], Awaitable[Any]] | None = None) -> None:
        self.session_factory = session_factory
        self.notify = notify
        self._items: list[tuple[int, int, str, str, float | None]] | None = None  # id, user, kind, term, target
        self._loaded_at = 0.0
        self._recent: dict[tuple[int, str], float] = {}
        self.stats = {"checked": 0, "hits": 0, "over_target": 0}

    def invalidate(self) -> None:
        self._items = None

    def _active(self) -> list[tuple[int, int, str, str, float | None]]:
        if self._items is None or time.monotonic() - self._loaded_at > 300:
            try:
                with self.session_factory() as db:
                    rows = db.execute(select(WatchItem).where(WatchItem.active.is_(True))).scalars().all()
                    self._items = [(r.id, r.user_id, r.kind, r.term, r.target_price_gbp) for r in rows]
            except Exception as exc:
                logger.debug("Could not load the watchlist: %s", exc)
                self._items = self._items or []
            self._loaded_at = time.monotonic()
        return self._items

    def check(self, text: str, urls: list[str], channel_name: str = "") -> list[WatchHit]:
        """Hits for one post. Records each on its watch row; the caller sends the alerts."""
        items = self._active()
        if not items:
            return []
        self.stats["checked"] += 1
        post = read_monitor_post(text, urls)
        title = (post.title if post is not None and post.title else "") or post_title(text) or text[:160]
        price = post.price if post is not None else None
        if price is None:
            m = _PRICE_RE.search(text)
            price = float(m.group(1).replace(",", "")) if m else None
        url = (post.product_url if post is not None else "") or (urls[0] if urls else "")
        shop = (post.retailer if post is not None else "") or (retailer_name(url) if url else "")
        hits: list[WatchHit] = []
        now = time.monotonic()
        for item_id, user_id, kind, term, target in items:
            if not term_matches(kind, term, title, text, urls):
                continue
            if target is not None and (price is None or price > target + 0.005):
                self.stats["over_target"] += 1
                continue
            key = (item_id, _page(url) or title.lower()[:80])
            if now - self._recent.get(key, -1e9) < REPEAT_HOURS * 3600:
                continue
            self._recent[key] = now
            if len(self._recent) > 5000:
                self._recent = {k: v for k, v in self._recent.items() if now - v < REPEAT_HOURS * 3600}
            hits.append(WatchHit(item_id, user_id, term, target, title[:300], price,
                                 post.was_price if post is not None else None, url, shop[:160], channel_name))
        if hits:
            self.stats["hits"] += len(hits)
            self._record(hits)
        return hits

    def _record(self, hits: list[WatchHit]) -> None:
        try:
            with self.session_factory() as db:
                for hit in hits:
                    row = db.get(WatchItem, hit.item_id)
                    if row is None:
                        continue
                    row.hits = (row.hits or 0) + 1
                    row.last_hit_at = datetime.now(timezone.utc)
                    row.last_hit_title, row.last_hit_price_gbp = hit.title, hit.price_gbp
                    row.last_hit_url, row.last_hit_shop = hit.url, hit.shop
                db.commit()
        except Exception as exc:
            logger.debug("Could not record a watchlist hit: %s", exc)

    def status(self) -> dict[str, Any]:
        return {"active": len(self._active()), **self.stats}


def hit_alert(hit: WatchHit) -> tuple[str, str]:
    """(title, body) of the push for one hit: what, how much, against the target, where."""
    price = f"£{hit.price_gbp:.2f}" if hit.price_gbp is not None else "price not shown"
    title = f"WATCHLIST HIT: {hit.term[:40]} - {price}" + (f" at {hit.shop}" if hit.shop else "")
    lines = [hit.title]
    money = price
    if hit.target_price_gbp is not None:
        money += f" (your target £{hit.target_price_gbp:.2f})"
    if hit.was_price_gbp and hit.price_gbp and hit.was_price_gbp > hit.price_gbp:
        money += f" · RRP £{hit.was_price_gbp:.2f} ({(1 - hit.price_gbp / hit.was_price_gbp) * 100:.0f}% off)"
    lines.append(money)
    if hit.channel_name:
        lines.append(f"Seen in #{hit.channel_name}")
    return title, "\n".join(lines)
