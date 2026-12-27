"""How quickly posts become alerts, and a last stock check before a phone is buzzed.

The user (21 Dec): "I'm often receiving alerts that have already sold by the time I click it". Every deal now keeps the
time of the ORIGINAL post (`Deal.posted_at`), so the age is honest and each leg of the journey can be measured.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from statistics import median

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import BacklogLead, Deal
from app.services.link_checker import DEAD_STATUSES, LinkCheck, apply_check, classify_buy_link, for_deal
from app.services.safe_web import safe_client

logger = logging.getLogger("resell-intel.alert-speed")

USER_AGENT = "stock-check/1.0 (+personal deal tracker; one request before an alert)"
FRESH = timedelta(minutes=5)  # shops' pages lag a restock by a minute or two: only a definite "sold out" stops these
STALE = timedelta(minutes=30)  # older than this without confirmed stock: still sent, but not as an urgent buzz


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def parse_posted(value: str | None, now: datetime | None = None) -> datetime | None:
    """The post's own time in UTC; None when missing or unreadable, never in the future."""
    try:
        when = _utc(datetime.fromisoformat((value or "").strip().replace("Z", "+00:00")))
    except ValueError:
        return None
    now = now or datetime.now(timezone.utc)
    return min(when.astimezone(timezone.utc), now)


def age_text(posted: datetime | None, now: datetime | None = None) -> str:
    posted = _utc(posted)
    if posted is None:
        return ""
    s = max(0, int(((now or datetime.now(timezone.utc)) - posted).total_seconds()))
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    return f"{round(s / 3600)}h ago" if s < 129600 else f"{round(s / 86400)}d ago"


def stock_confirmed(deal: Deal, now: datetime | None = None) -> bool:
    """The shop's own page said "in stock" within the last 10 minutes."""
    checked = _utc(deal.link_checked_at)
    return bool(deal.link_status == "live" and checked and (deal.link_status_detail or "").lower().startswith("in stock")
                and (now or datetime.now(timezone.utc)) - checked < timedelta(minutes=10))


def is_stale(deal: Deal, now: datetime | None = None) -> bool:
    posted, now = _utc(deal.posted_at), now or datetime.now(timezone.utc)
    return posted is not None and now - posted > STALE and not stock_confirmed(deal, now)


TARGET_SECONDS = 10.0  # post in the channel -> alert on the phone (user, 21 Dec)
SENDING_SECONDS = 1.5  # kept back for the push itself


def seconds_left(deal: Deal, now: datetime | None = None) -> float:
    """What is left of the 10 seconds for last checks. A post that is minutes old anyway gets the full checks."""
    posted = _utc(deal.posted_at)
    age = ((now or datetime.now(timezone.utc)) - posted).total_seconds() if posted is not None else 0.0
    return 4.0 if age > 120 else TARGET_SECONDS - SENDING_SECONDS - age


stats: Counter = Counter()


async def still_buyable(deal: Deal, settings, session_factory: sessionmaker[Session],
                        client: httpx.AsyncClient | None = None, timeout: float = 4.0) -> bool:
    """One quick look at the shop page just before alerting. False = it has gone, so don't alert.

    A shop that refuses or is slow counts as unknown and never blocks an alert.
    """
    if not getattr(settings, "alert_stock_check_enabled", True) or deal.owner_user_id is not None or not deal.buy_url:
        return True
    owns, client = client is None, client or safe_client(3.0)
    try:
        result = await asyncio.wait_for(
            classify_buy_link(deal.buy_url, client, deal.buy_price_gbp, user_agent=USER_AGENT), timeout=timeout)
    except Exception as exc:  # a failed check must never cost an alert
        result = LinkCheck("unknown", f"network: {type(exc).__name__}")
    finally:
        if owns:
            await client.aclose()
    result = for_deal(deal, result)
    if result.status in ("unknown", "skip"):
        stats["could_not_check"] += 1
        return True
    now = datetime.now(timezone.utc)
    dead = result.status in DEAD_STATUSES
    posted = _utc(deal.posted_at)
    if dead and not result.certain and posted is not None and now - posted < FRESH:
        stats["fresh_page_says_out"] += 1  # most likely the page has not caught up with the restock yet
        return True
    with session_factory() as db:
        stored = db.get(Deal, deal.id)
        for row in (r for r in (deal, stored) if r is not None):
            apply_check(row, result, now)
        db.commit()
    stats["already_gone" if dead else "in_stock" if stock_confirmed(deal, now) else "page_reachable"] += 1
    if dead:
        logger.info("Deal %s not alerted: %s (%s)", deal.id, result.status, result.detail)
    return not dead


async def page_says_gone(url: str, text: str, price: float | None, posted: datetime | None, settings, client: httpx.AsyncClient | None = None, timeout: float = 4.0) -> bool:
    """The same quick look for an alert that has no card of its own (services/price_cuts.py)."""
    if not getattr(settings, "alert_stock_check_enabled", True):
        return False
    owns, client = client is None, client or safe_client(3.0)
    try:
        result = await asyncio.wait_for(classify_buy_link(url, client, price, user_agent=USER_AGENT), timeout=timeout)
        result = for_deal(Deal(raw_text=text, buy_url=url), result)
    except Exception:  # a failed check must never cost an alert
        return False
    finally:
        if owns:
            await client.aclose()
    fresh = posted is not None and datetime.now(timezone.utc) - _utc(posted) < FRESH
    return result.status in DEAD_STATUSES and (result.certain or not fresh)


def _summary(seconds) -> dict | None:
    values = sorted(seconds)
    if not values:
        return None
    return {"count": len(values), "median_s": round(median(values), 1),
            "slowest_10pct_s": round(values[min(len(values) - 1, int(len(values) * 0.9))], 1)}


class AlertSpeed:
    """In-memory stage timings since restart, plus post-to-alert times from the database."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.discord_lag: deque[float] = deque(maxlen=2000)
        self.stages: dict[str, deque[float]] = {}

    def record_received(self, timestamp: str) -> None:
        now = datetime.now(timezone.utc)
        posted = parse_posted(timestamp, now)
        if posted is not None:
            self.discord_lag.append((now - posted).total_seconds())

    def record_stage(self, name: str, seconds: float) -> None:
        self.stages.setdefault(name, deque(maxlen=500)).append(seconds)

    def status(self, days: int = 7) -> dict:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        routes: dict[str, list[float]] = {}
        with self.session_factory() as db:
            for posted, sent, guild, model in db.execute(
                select(Deal.posted_at, Deal.notified_at, Deal.guild_name, Deal.model_used)
                .where(Deal.posted_at.is_not(None), Deal.notified_at.is_not(None), Deal.notified_at >= cutoff)
            ):
                route = "rechecked" if (model or "").endswith("(re-check)") else "claude_hourly" if (model or "").startswith("Claude (hourly") else \
                    "hotukdeals" if guild == "HotUKDeals" else "discord"
                routes.setdefault(route, []).append((_utc(sent) - _utc(posted)).total_seconds())
            waits = [(_utc(done) - _utc(made)).total_seconds() for made, done in db.execute(
                select(BacklogLead.created_at, BacklogLead.resolved_at)
                .where(BacklogLead.status == "valued", BacklogLead.resolved_at >= cutoff, BacklogLead.guild_name != "Claude"))]
        return {
            "discord_to_app": _summary(self.discord_lag),
            "stages": {k: _summary(v) for k, v in self.stages.items()},
            "post_to_alert_7d": {k: _summary(v) for k, v in routes.items()},
            "discord_within_10s_pct": round(100 * sum(s <= TARGET_SECONDS for s in routes["discord"]) / len(routes["discord"]))
            if routes.get("discord") else None,
            "claude_hourly_wait_7d": _summary(waits),
            "stock_check": dict(stats),
        }
