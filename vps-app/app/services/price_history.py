"""Price history per product page, to spot an error price or a real clearance.

Every monitor post with a price and a shop link adds one point. A new price is a *price drop* when it is at least
``price_drop_pct`` (30%) under the average of what we saw for the same page before, and a *clearance* when it is
that far under the shop's own "was" price. A price drop is the strong signal: the shop itself was charging more
last week. A "was" price alone is weaker (shops inflate them), so it is shown but does not change any filter.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import PricePoint

logger = logging.getLogger("resell-intel.price-history")

WINDOW_DAYS = 60
KEEP_DAYS = 120
MIN_EARLIER_POINTS = 2
SAME_PRICE_GAP = timedelta(hours=6)  # the same price again within this long is not a new point


def page_key(url: str) -> str:
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    return hashlib.sha1(f"{host}{path}".encode()).hexdigest() if host and path else ""


@dataclass
class PriceSignal:
    kind: str  # "drop" (under its own average) or "clearance" (under the shop's was-price)
    pct: float
    reference_gbp: float
    points: int = 0

    @property
    def text(self) -> str:
        if self.kind == "drop":
            return f"📉 {self.pct:.0f}% under its usual £{self.reference_gbp:.2f} ({self.points} earlier prices)"
        return f"🏷 {self.pct:.0f}% off the shop's £{self.reference_gbp:.2f}"


class PriceHistory:
    def __init__(self, session_factory: sessionmaker[Session], drop_pct: float = 30.0) -> None:
        self.session_factory = session_factory
        self.drop_pct = drop_pct
        self.stats = {"points": 0, "drops": 0, "clearances": 0}
        self._writes = 0

    def observe(self, url: str, title: str, shop: str, price: float | None, was_price: float | None = None,
                now: datetime | None = None) -> PriceSignal | None:
        """Record this price for its page and say whether it is a drop or a clearance. Never raises."""
        key = page_key(url)
        if not key or not price or price <= 0:
            return None
        now = now or datetime.now(timezone.utc)
        try:
            with self.session_factory() as db:
                earlier = db.execute(
                    select(PricePoint).where(PricePoint.key == key, PricePoint.seen_at >= now - timedelta(days=WINDOW_DAYS))
                    .order_by(PricePoint.seen_at.desc()).limit(60)
                ).scalars().all()
                signal = self._signal(price, was_price, [p.price_gbp for p in earlier])
                last = earlier[0] if earlier else None
                last_seen = last.seen_at.replace(tzinfo=timezone.utc) if last and last.seen_at.tzinfo is None else (last.seen_at if last else None)
                if last is None or abs(last.price_gbp - price) > 0.005 or now - last_seen > SAME_PRICE_GAP:
                    db.add(PricePoint(key=key, title=(title or "")[:300], shop=(shop or "")[:160], price_gbp=price,
                                      was_price_gbp=was_price, seen_at=now))
                    self.stats["points"] += 1
                    self._writes += 1
                    if self._writes % 500 == 0:
                        db.execute(delete(PricePoint).where(PricePoint.seen_at < now - timedelta(days=KEEP_DAYS)))
                    db.commit()
        except Exception as exc:
            logger.debug("Price history failed: %s", exc)
            return None
        if signal is not None:
            self.stats["drops" if signal.kind == "drop" else "clearances"] += 1
        return signal

    def _signal(self, price: float, was_price: float | None, earlier: list[float]) -> PriceSignal | None:
        if len(earlier) >= MIN_EARLIER_POINTS:
            usual = sum(earlier) / len(earlier)
            pct = (1 - price / usual) * 100 if usual > 0 else 0
            if pct >= self.drop_pct:
                return PriceSignal("drop", pct, usual, len(earlier))
        if was_price and was_price > price:
            pct = (1 - price / was_price) * 100
            if pct >= self.drop_pct:
                return PriceSignal("clearance", pct, was_price)
        return None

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
