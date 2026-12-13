"""Release Radar: upcoming hype releases found on the wider internet, not just in the Discord groups.

One grounded research-model search per run lists UK-relevant card and
collectible releases due in the next 90 days with RRP, hype and an expected resale range. The products are
unreleased, so there are NO sold prices and none are looked up: the estimate comes from pre-order asks, Japanese
prices, sell-out speed and how comparable releases resold. eBay UK asking prices are added for free.
Schedule: weekly (RADAR_INTERVAL_HOURS), looking 90 days ahead and reporting when pre-orders open, so a weekly
sweep gives notice before the drop. Each run's real cost is measured from the AI budget; if runs prove dear the
gap grows so the radar never uses more than RADAR_BUDGET_SHARE (15%) of the month's AI budget.
Items are stored as Raffle rows with source="radar" so they share the profit maths, the close sweep and alerts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from app.models import RadarRun, Raffle
from app.services.ai_budget import AIBudgetExceeded
from app.services.ebay_uk import fetch_ebay_uk_active_asks
from app.services.raffles import LONDON, REASONS_SCHEMA, _median, _num, apply_verdict
from app.services.research import extract_json_object

logger = logging.getLogger("resell-intel.radar")

MAX_ITEMS = 15
_URL_OK = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def radar_hash(title: str, release: str) -> str:
    return hashlib.sha256(f"radar:{_norm(title)}:{release}".encode()).hexdigest()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _release_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


class ReleaseRadar:
    def __init__(self, settings, session_factory, engine, raffle_scanner) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.engine = engine  # MarketResearchEngine: budgeted grounded calls
        self.raffles = raffle_scanner  # reuse profit() and _maybe_notify()
        self.stats: dict[str, int] = {}
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def _bump(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    def _prompt(self, today: date) -> str:
        horizon = today + timedelta(days=90)
        return f"""Today is {today.isoformat()}. You find RESELL opportunities for a UK reseller.
Use Google Search to list the most hyped UK-available trading card and collectible releases due between
{today.isoformat()} and {horizon.isoformat()}: Pokemon TCG (sets, Elite Trainer Boxes, Pokemon Center exclusives,
premium collections), One Piece, Disney Lorcana, Magic: The Gathering, plus LEGO or other collectibles only if
strongly hyped. No trainers/sneakers, no event tickets.
These products are NOT released yet, so there are NO sold prices. Do NOT quote sold prices. Base the resale
estimate on pre-order asking prices (eBay UK, StockX, Cardmarket), Japanese-version prices, how fast pre-orders
sold out, print-run/allocation news and how comparable past releases resold in their first month. Be conservative.
Pre-order windows matter most: Pokemon Center UK exclusives and big-retailer pre-orders can sell out within days of
opening. For each item give the date UK pre-orders open (or "open now"), so the reseller can be ready in advance.
Only include items with a real chance of reselling above UK RRP. At most {MAX_ITEMS} items.

Return ONLY a raw JSON object:
{{"releases": [{{"title": "exact product name", "product_type": "ETB / booster box / collection / set",
 "game": "Pokemon", "release_date": "YYYY-MM-DD", "retailer": "where to buy or pre-order in the UK",
 "buy_url": "UK retailer or pre-order page, else empty", "preorders_open": "YYYY-MM-DD, open now, or unknown",
 "rrp_gbp": 49.99,
 "est_resale_low_gbp": 70.0, "est_resale_high_gbp": 95.0, "hype": "high|medium|low",
 "reasons": {REASONS_SCHEMA}}}]}}"""

    # -- one sweep ------------------------------------------------------------------------------------------
    async def run(self) -> RadarRun:
        async with self._lock:
            return await self._run()

    async def _run(self) -> RadarRun:
        today = datetime.now(LONDON).date()
        if not self.engine.can_search():
            return self._record("deferred", 0, "search budget paused; will retry")
        spent_before = self._spent()
        try:
            text, sources = await self.engine._generate_grounded(
                model=self.settings.gemini_research_model, prompt=self._prompt(today), use_search=True
            )
        except AIBudgetExceeded as exc:
            return self._record("deferred", 0, str(exc)[:300])
        except Exception as exc:
            logger.info("Release radar search failed: %s", exc)
            self._bump("failed")
            return self._record("failed", 0, str(exc)[:300])
        cost = max(self._spent() - spent_before, 0.0)
        releases = extract_json_object(text).get("releases") or []
        stored: list[Raffle] = []
        bar = self.raffles.profit_bar()
        for item in releases[:MAX_ITEMS]:
            if not isinstance(item, dict):
                continue
            row = await self._store(item, today, sources, bar)
            if row is not None:
                stored.append(row)
        for row in stored:
            await self.raffles._maybe_notify(row)
        self._bump("runs")
        return self._record("ok", len(stored), "", cost)

    async def _store(self, item: dict[str, Any], today: date, sources: list[dict], bar: float) -> Raffle | None:
        title = str(item.get("title") or "").strip()[:300]
        day = _release_day(item.get("release_date"))
        if not title or day is None or day < today:
            return None
        low, high = _num(item.get("est_resale_low_gbp")), _num(item.get("est_resale_high_gbp"))
        if low and high and high < low:
            low, high = high, low
        hype = str(item.get("hype") or "").lower().strip()
        url = str(item.get("buy_url") or "").strip()
        count, asks = None, []
        try:  # free demand hint: ASKING prices only, never sold
            count, asks = await fetch_ebay_uk_active_asks(title)
        except Exception as exc:
            logger.debug("eBay asks lookup failed for %r: %s", title, exc)
        dedup = radar_hash(title, day.isoformat())
        release_end = datetime(day.year, day.month, day.day, 23, 59, tzinfo=LONDON).astimezone(timezone.utc)
        with self.session_factory() as db:
            row = db.execute(select(Raffle).where(Raffle.dedup_hash == dedup)).scalar_one_or_none()
            if row is None:
                row = Raffle(dedup_hash=dedup, source="radar")
                db.add(row)
            row.title = title
            row.retailer = str(item.get("retailer") or "").strip()[:160]
            row.entry_url = url[:2000] if _URL_OK.match(url) else ""
            row.channel_name = str(item.get("game") or "").strip()[:160]
            preorder = str(item.get("preorders_open") or "").strip()[:40]
            kind = str(item.get("product_type") or "").strip()[:120]
            if preorder and preorder.lower() != "unknown":
                kind = f"{kind} · pre-orders {'open now' if 'open' in preorder.lower() else 'open ' + preorder}".lstrip(" ·")
            row.raw_text = kind[:200]
            row.release_date = day.isoformat()
            row.closes_at = release_end  # leaves "upcoming" once it is out
            row.retail_price_gbp = _num(item.get("rrp_gbp"))
            row.est_resale_low_gbp, row.est_resale_high_gbp = low, high or low
            row.hype = hype if hype in ("high", "medium", "low") else ""
            row.sources_json = json.dumps(sources[:8])
            row.ask_count, row.ask_median_gbp = count, _median(asks)
            row.valuation_state = "valued" if low else "failed"
            row.status = "open"
            row.created_at = datetime.now(timezone.utc)  # refreshed each run so the 7-day sweep keeps it
            row.est_profit_gbp = self.raffles.profit(row)
            apply_verdict(row, item, bar)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    def _record(self, status: str, items: int, note: str, cost: float = 0.0) -> RadarRun:
        with self.session_factory() as db:
            run = RadarRun(status=status, items=items, note=note, cost_usd=round(cost, 4))
            db.add(run)
            db.commit()
            db.refresh(run)
            db.expunge(run)
        return run

    # -- cost-aware schedule ---------------------------------------------------------------------------------
    def _budget(self):
        return getattr(self.engine, "budget", None)

    def _spent(self) -> float:
        budget = self._budget()
        return float(budget.status().get("spent_usd_month") or 0.0) if budget is not None else 0.0

    def _month_budget(self) -> float:
        budget = self._budget()
        return budget.month_budget() if budget is not None else self.settings.ai_monthly_budget_usd

    def run_cost_estimate(self) -> float:
        """Average measured cost of the last 3 successful runs (a cautious $0.15, ~4 searches, before any are measured)."""
        with self.session_factory() as db:
            costs = [
                c for c in db.execute(
                    select(RadarRun.cost_usd).where(RadarRun.status == "ok").order_by(RadarRun.ran_at.desc()).limit(3)
                ).scalars() if c and c > 0
            ]
        return sum(costs) / len(costs) if costs else 0.15

    def interval_hours(self) -> float:
        """Weekly; longer only if that would take the radar past its share of the monthly budget."""
        minimum = float(self.settings.radar_interval_hours)
        month = self._month_budget()
        if month <= 0:  # uncapped
            return minimum
        allowance = month * self.settings.radar_budget_share
        runs_per_month = max(allowance / max(self.run_cost_estimate(), 0.001), 0.5)
        return max(minimum, 30 * 24 / runs_per_month)

    # -- schedule -------------------------------------------------------------------------------------------
    def last_run(self, *, ok_only: bool = False) -> RadarRun | None:
        with self.session_factory() as db:
            query = select(RadarRun).order_by(RadarRun.ran_at.desc()).limit(1)
            if ok_only:
                query = query.where(RadarRun.status == "ok")
            run = db.execute(query).scalar_one_or_none()
            if run is not None:
                db.expunge(run)
            return run

    def due(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        latest = self.last_run()
        if latest is not None and latest.status == "failed" and now - _aware(latest.ran_at) < timedelta(hours=6):
            return False  # an API error: don't hammer it every hour
        last = self.last_run(ok_only=True)
        if last is None:
            return True
        return now - _aware(last.ran_at) >= timedelta(hours=self.interval_hours())

    async def _loop(self) -> None:
        await asyncio.sleep(120)  # let the app settle after a deploy
        while True:
            try:
                if self.due():
                    await self.run()
            except Exception as exc:
                logger.warning("Release radar loop failed: %s", exc)
            await asyncio.sleep(3600)

    async def start(self) -> None:
        if self.settings.radar_enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="release-radar")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        last = self.last_run()
        ok = self.last_run(ok_only=True)
        with self.session_factory() as db:
            upcoming = len(db.execute(select(Raffle.id).where(Raffle.source == "radar", Raffle.status == "open")).all())
        next_run = None
        if ok is not None:
            next_run = (_aware(ok.ran_at) + timedelta(hours=self.interval_hours())).isoformat()
        return {
            "enabled": self.settings.radar_enabled,
            "last_run": last.ran_at.isoformat() if last else None,
            "last_status": last.status if last else None,
            "upcoming": upcoming,
            "next_run": next_run,
            "interval_hours": round(self.interval_hours(), 1),
            "est_cost_per_run_usd": round(self.run_cost_estimate(), 3),
            "last_cost_usd": ok.cost_usd if ok else None,
            **self.stats,
        }
