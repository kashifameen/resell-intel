"""One-week look at the sneaker channels (user, 21 Dec: "log the sneaker channels for a week").

Counts which products the sneaker monitor and checkout-log channels mention. Nothing here reaches the feed, the AI
or alerts: what is worth buying is decided by services/streetwear.py, not by this log. Only product names, shop hosts and prices are kept, never who posted.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import SneakerMention
from app.schemas import IngestPayload

logger = logging.getLogger("resell-intel.sneaker-log")

_PRODUCT_FIELD_RE = re.compile(r"^\s*(?:product|item|name|shoe|sku\s*name)\s*:?\s*$", re.IGNORECASE)
_PRICE_FIELD_RE = re.compile(r"price", re.IGNORECASE)
_PRICE_RE = re.compile(r"(?:£|GBP\s?)\s?(\d{1,4}(?:\.\d{1,2})?)|(\d{1,4}(?:\.\d{1,2})?)\s?(?:£|GBP)")
_GENERIC_TITLE_RE = re.compile(r"success|checkout|checked\s+out|cook|copped|order\s+placed", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\[\]]{1,500})\]\([^)]{0,2000}\)")
_SPACE_RE = re.compile(r"\s+")


def is_sneaker_channel(category_name: str) -> bool:
    """The group's two sneaker hubs (monitors, checkout logs, chat). The Vinted second-hand shoe channels are not."""
    return "sneaker" in (category_name or "").lower()


def _clean(text: str) -> str:
    return _SPACE_RE.sub(" ", _MD_LINK_RE.sub(r"\1", text or "")).strip(" *_`|")[:160]


def product_of(payload: IngestPayload) -> tuple[str, str, float | None]:
    """(product name, shop host, price in pounds) from a monitor or checkout-log post; name "" when there is none."""
    name, host, price = "", "", None
    for embed in payload.embeds:
        for field in embed.fields:
            if not name and _PRODUCT_FIELD_RE.match(field.name):
                name = _clean(field.value)
            if price is None and _PRICE_FIELD_RE.search(field.name):
                m = _PRICE_RE.search(field.value)
                if m:
                    price = float(m.group(1) or m.group(2))
        title = _clean(embed.title)
        if not name and title and not _GENERIC_TITLE_RE.search(title):
            name = title
        if not host and embed.url:
            try:
                host = (urlparse(embed.url).netloc or "").lower().removeprefix("www.")[:80]
            except ValueError:
                host = ""
    return name, host, price


_OF_MEMBERS_RE = re.compile(r"checkout|success|order|purchase|\bwins?\b|cook|copp|flex|pickup|chat|general|\blogs?\b", re.IGNORECASE)  # channels where people, or their bots, write


class SneakerLog:
    def __init__(self, session_factory: sessionmaker[Session], settings) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.stats = {"logged": 0, "no_product": 0}

    def active(self, now: datetime | None = None) -> bool:
        until = (getattr(self.settings, "sneaker_log_until", "") or "").strip()
        return bool(until) and (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d") <= until

    def observe(self, payload: IngestPayload) -> bool:
        """Count one post. Never raises; returns True when it was logged."""
        if not self.active() or not is_sneaker_channel(payload.category_name):
            return False
        try:
            name, host, price = product_of(payload)
            if not name:
                self.stats["no_product"] += 1
                return False
            key, channel = name.lower()[:160], (payload.channel_name or "")[:80]
            now = datetime.now(timezone.utc)
            with self.session_factory() as db:
                row = db.execute(select(SneakerMention).where(
                    SneakerMention.product_key == key, SneakerMention.channel_name == channel)).scalar_one_or_none()
                if row is None:
                    row = SneakerMention(product_key=key, channel_name=channel, title=name, count=0, first_seen=now)
                    db.add(row)
                row.count += 1
                row.last_seen = now
                row.shop_host = host or row.shop_host or ""
                if price is not None:
                    row.price_gbp = price
                db.commit()
            self.stats["logged"] += 1
            return True
        except Exception as exc:  # a look-only log must never break ingest
            logger.warning("Sneaker log failed: %s", exc)
            return False

    def report(self, limit: int = 300) -> dict:
        """Products by total mentions, with the channels that mentioned them. A log of orders may have a member's name in the line, and one member
        can order three times: what only such a log wrote, or fewer than three posts, is shown in this app's own words, or not at all. A name that a
        shop's monitor posted word for word is the shop's own."""
        from app.services.demand import goods_in, order_name
        from app.services.streetwear import described

        with self.session_factory() as db:
            rows = db.execute(select(SneakerMention)).scalars().all()
        products: dict[str, dict] = {}
        for r in rows:
            p = products.setdefault(r.product_key, {"title": r.title, "mentions": 0, "checkouts": 0, "channels": {},
                                                    "shop": "", "price_gbp": None, "first_seen": None, "last_seen": None})
            p["mentions"] += r.count
            if "checkout" in r.channel_name or "success" in r.channel_name:
                p["checkouts"] += r.count
            p["channels"][r.channel_name] = r.count
            p["shop"] = p["shop"] or r.shop_host
            p["price_gbp"] = r.price_gbp if r.price_gbp is not None else p["price_gbp"]
            first, last = r.first_seen.isoformat(timespec="minutes"), r.last_seen.isoformat(timespec="minutes")
            p["first_seen"] = min(p["first_seen"] or first, first)
            p["last_seen"] = max(p["last_seen"] or last, last)
        for p in products.values():
            p["title"] = goods_in(order_name(p["title"])) if p["mentions"] >= 3 and any(not _OF_MEMBERS_RE.search(name) for name in p["channels"]) else described(p["title"])
        ranked = sorted((p for p in products.values() if p["title"]), key=lambda p: (p["checkouts"], p["mentions"]), reverse=True)
        return {"active": self.active(), "until": getattr(self.settings, "sneaker_log_until", ""),
                "since_restart": dict(self.stats), "products_total": len(products), "products": ranked[:limit]}
