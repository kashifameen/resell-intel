"""How fast a product sells on eBay UK: sales in the last 30 days, from the sold results the price check already paid for.

A big margin on something that sells once a month is money stuck on a shelf, so a slow seller is never HIGH PRIORITY.
Unknown (no dated sales to count) is kept apart from slow: it changes nothing and is never shown as a number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Iterable

from sqlalchemy import select

from app.services.card_box import newly_out

DAYS = 30
FAST_FROM = 10
STEADY_FROM = 3
PAGE_FULL = 60  # one search shows this many sales: a full page means "at least"
LABELS = {"fast": "fast seller", "steady": "steady seller", "slow": "slow seller", "new": "new release"}


def _day(text: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%d %b %Y"):
        try:
            return datetime.strptime((text or "").strip()[:11].strip(), fmt).date()
        except ValueError:
            continue
    return None


def sold_in_30_days(sales: Iterable[Any], today: date | None = None) -> int | None:
    """Sales of this product in the last 30 days, or None when no sale carries a date.

    A listing with several copies sold comes as one row with its 90-day total, so it counts for a third of it."""
    since = (today or datetime.now(timezone.utc).date()) - timedelta(days=DAYS)
    dated = [(day, max(1, int(getattr(s, "units", 1) or 1))) for s in sales if (day := _day(s.sold_date)) is not None]
    if not dated:
        return None
    return sum(max(1, round(units / 3)) for day, units in dated if day >= since)


def rating(count: int | None) -> str:
    if count is None:
        return ""
    return "fast" if count >= FAST_FROM else "steady" if count >= STEADY_FROM else "slow"


@dataclass(frozen=True)
class Known:
    """What eBay's sales said about a product that makes less than the user's bar."""
    sold_for: float
    in_30_days: int | None = None  # sales, where they could be counted
    sure: str = ""  # "high", "medium" or "low": how sure that price is
    real: bool = True  # False: worked out from what shops ask, or by an AI, in part or in full: the app has not seen people pay it

    @classmethod
    def of(cls, deal: Any) -> "Known":
        return cls(deal.avg_sold_price_gbp or 0.0, deal.sold_30d_count, deal.price_confidence or "", deal.price_basis == "verified")

    @property
    def sells(self) -> bool:
        return self.real and self.sure in ("high", "medium") and self.in_30_days is not None and rating(self.in_30_days) != "slow"


def count_text(count: int) -> str:
    return f"{count}{'+' if count >= PAGE_FULL else ''} sold in 30 days"


def is_new_release(deal: Any) -> bool:
    """A sealed hobby box or the like that only began to sell in the last three weeks: a low count says nothing yet."""
    try:
        return newly_out(deal.title or "", [_day(c.sold_date) for c in deal.comps or []], datetime.now(timezone.utc).date())
    except Exception:  # detached row whose sold prices were never loaded
        return False


def speed_of(deal: Any) -> dict | None:
    """{"rating", "label", "text"} for a deal whose sales could be counted, else None."""
    count = getattr(deal, "sold_30d_count", None)
    if count is None:
        return None
    name = rating(count)
    if name == "slow" and is_new_release(deal):
        name = "new"
    return {"rating": name, "label": LABELS[name], "text": count_text(count)}


def sales_line(deal: Any) -> str:
    """"eBay median £110.00 · 14 sold in 30 days (fast seller) · last £113.75 on 19 Dec"."""
    speed = speed_of(deal)
    if speed is None:
        return deal.last_sold_line
    parts = [f"{speed['text']} ({speed['label']})"]
    prices = [c.price_gbp for c in deal.comps if c.price_gbp]
    if prices:
        parts.insert(0, f"eBay median £{median(prices):.2f}")
    dated = [(day, c.price_gbp) for c in deal.comps if (day := _day(c.sold_date)) is not None]
    if dated:
        day, price = max(dated)
        parts.append(f"last £{price:.2f} on {day.day} {day:%b}")
    return " · ".join(parts)


def backfill(session_factory) -> int:
    """Count the sales stored with recent quick checks made before this existed, so their cards and restocks have a
    speed too. Runs at each start; does nothing once they are counted."""
    from app.models import Deal

    done = 0
    with session_factory() as db:
        for deal in db.execute(select(Deal).where(
                Deal.sold_30d_count.is_(None), Deal.model_used.like("%(fast check, no AI)%"),
                Deal.ingested_at >= datetime.now(timezone.utc) - timedelta(days=14)).limit(500)).scalars():
            count = sold_in_30_days(deal.comps, deal.ingested_at.date())
            if count is not None:
                deal.sold_30d_count, done = count, done + 1
        db.commit()
    return done
