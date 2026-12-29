"""Release Radar: upcoming hype releases found on the wider internet, not just in the Discord groups.

One grounded research-model search per run lists UK-relevant card and
collectible releases due in the next 90 days with RRP, hype and an expected resale range. The products are
unreleased, so there are NO sold prices and none are looked up: the estimate comes from pre-order asks, Japanese
prices, sell-out speed and how comparable releases resold. eBay UK asking prices are added for free.
Schedule: weekly (RADAR_INTERVAL_HOURS), looking 90 days ahead and reporting when pre-orders open, so a weekly
sweep gives notice before the drop. Each run's real cost is measured from the AI budget; if runs prove dear the
gap grows so the radar never uses more than RADAR_BUDGET_SHARE (15%) of the month's AI budget.
Items are stored as Raffle rows with source="radar" so they share the profit maths, the close sweep and alerts.

Import mode (the default): the built-in Gemini loop is off (RADAR_ENABLED=false) and a daily Claude research run
POSTs its findings to /api/radar/import (X-API-Key = INGEST_SECRET). Imported releases go through the same
store/verdict/eBay-asks/alert path; imported web raffles become source="web" rows in the raffles list. No AI spend.
Key-free feed: the run can instead write the same JSON into a GitHub issue (RADAR_FEED_ISSUE); the app polls it
every 5 minutes with an ETag and imports when it changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select

from app.models import RadarRun, Raffle
from app.services.ai_budget import AIBudgetExceeded
from app.services.ebay_uk import fetch_ebay_uk_active_asks
from app.services.raffles import LONDON, REASONS_SCHEMA, _median, _num, apply_verdict, preorder_label
from app.services.research import extract_json_object

logger = logging.getLogger("resell-intel.radar")

_FENCE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)
_WRAPPED_LINK_RE = re.compile(r'"`+ ?(https?://[^\s"`]+) ?`+"')  # "```` https://... ````" (25 Dec): the link itself is fine


def feed_payload(issue_body: str) -> dict | None:
    """The JSON object inside the issue's ```json fenced block."""
    match = _FENCE.search(issue_body or "")
    if not match:
        return None
    text = _WRAPPED_LINK_RE.sub(r'"\1"', match.group(1))
    try:
        data = json.loads(text)
    except ValueError:
        return _salvage(text)
    return data if isinstance(data, dict) else None


def _salvage(text: str) -> dict | None:
    """One badly typed entry must not cost the whole batch: every list's readable entries, minus the broken ones."""
    decoder, out, pos, damaged = json.JSONDecoder(strict=False), {}, 0, 0
    while (head := re.compile(r'"(\w+)"\s*:\s*\[\s*\{').search(text, pos)) is not None:
        items, start = [], head.end() - 1
        line = text[text.rfind("\n", 0, start) + 1:start]
        next_entry = re.compile(rf"\n{line}(?=\{{)") if not line.strip() else None
        while True:
            try:
                item, pos = decoder.raw_decode(text, start)
                items.append(item)
                more = re.compile(r"\s*,\s*(?=\{)").match(text, pos)
                if more is None:
                    break
                start = more.end()
            except ValueError:
                damaged += 1
                skip = next_entry.search(text, start) if next_entry else None
                if skip is None:
                    pos = len(text)
                    break
                start = skip.end()
        out.setdefault(head.group(1), items)
    if damaged:
        logger.warning("Claude results: skipped %d badly typed entries, kept %d", damaged, sum(map(len, out.values())))
    return out if any(out.values()) else None


MAX_ITEMS = 15
MAX_IMPORT_ITEMS = 40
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


def _parse_dt(value: Any) -> datetime | None:
    """ISO date-time; a naive value is UK local time."""
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=LONDON)
    return parsed.astimezone(timezone.utc)


_ISO_RE = re.compile(r"20\d\d-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?", re.IGNORECASE)


_OPEN_NOW_RE = re.compile(r"\b(?:open now|now open|(?:currently|already) open|open already)\b")
_OPEN_RE = re.compile(r"(?:yes,? )?(?:uk )?(?:pre-?orders? )?(?:(?:are|is) )?open\b(?P<later> (?:from|on|in|around|about|late|early|mid|soon|next|by)\b)?")


def read_preorder(value: Any) -> tuple[str, str]:
    """When UK pre-orders open, as (state, what the card says). The state is "open", "YYYY-MM-DD", "YYYY-MM-DDTHH:MM" (UK
    time) or "" when no date is known."""
    said = " ".join(str(value or "").split())[:100]
    low, today = said.lower(), datetime.now(LONDON).date().isoformat()
    if not said or re.match(r"(?:unknown|tb[ac]|n/?a|none)\b", low):
        return "", ""
    dates = [(m.start(), m[0]) for m in _ISO_RE.finditer(said) if _release_day(m[0])]
    until = re.search(r"\b(?:until|till|to)\b", low)
    starts = [d for at, d in dates if until is None or at < until.start()]
    ends = [d for at, d in dates if until is not None and at > until.start()]
    opened = _OPEN_RE.match(low)
    running = opened and (bool(ends) and ends[0][:10] >= today and not (starts and starts[0][:10] >= today) if dates else not opened["later"])
    if not re.search(r"\bnot\b", low) and (_OPEN_NOW_RE.search(low) or running):
        return "open", "pre-orders open now"
    if not dates:
        return "", f"pre-orders {'' if low.startswith('open') else 'open '}{said[:40]}"
    first = (starts or ends)[0]
    when = _parse_dt(first) if len(first) > 10 else None
    state = f"{when.astimezone(LONDON):%Y-%m-%dT%H:%M}" if when else first
    state = state.removesuffix("T00:00")  # midnight is what an unknown time looks like
    return state, f"pre-orders {'opened' if state[:10] < today else 'open'} {preorder_label(state)}"


def _hashes(items: list[Any]) -> set[str]:
    return {radar_hash(str(i.get("title") or "").strip()[:300], day.isoformat()) for i in items
            if isinstance(i, dict) and (day := _release_day(i.get("release_date"))) is not None}


def _clean_sources(value: Any) -> list[dict]:
    out = []
    for src in value if isinstance(value, list) else []:
        if isinstance(src, dict) and _URL_OK.match(str(src.get("url") or "").strip()):
            out.append({"title": str(src.get("title") or "")[:120], "url": str(src["url"]).strip()[:2000]})
    return out[:8]


class ReleaseRadar:
    def __init__(self, settings, session_factory, engine, raffle_scanner) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.engine = engine  # MarketResearchEngine: budgeted grounded calls
        self.raffles = raffle_scanner  # reuse profit() and _maybe_notify()
        self.stats: dict[str, int] = {}
        self.auto_watch = None  # AutoWatch: puts upcoming hobby boxes on the watchlist (set in main.py)
        self.retiring = None  # RetiringLego: takes the retiring LEGO sets a research list names (set in main.py)
        self.drops = None  # DropCalendar: takes the list's "drops", what goes on sale at a set time (set in main.py)
        self._task: asyncio.Task | None = None
        self._feed_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.feed: dict[str, Any] = {"etag": "", "updated_at": "", "checked_at": None, "imported_at": None, "error": ""}

    def _bump(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    def _prompt(self, today: date) -> str:
        horizon = today + timedelta(days=90)
        return f"""Today is {today.isoformat()}. You find RESELL opportunities for a UK reseller.
Use Google Search to list the most hyped UK-available trading card and collectible releases due between
{today.isoformat()} and {horizon.isoformat()}: Pokemon TCG (sets, Elite Trainer Boxes, Pokemon Center exclusives,
premium collections), One Piece, Disney Lorcana, Magic: The Gathering, sealed Topps, Bowman, Panini and Upper Deck hobby
boxes (Marvel, Star Wars, Formula 1, football), plus LEGO, sneakers and streetwear drops (Palace, Supreme, Travis Scott x Jordan)
or other collectibles only if strongly hyped. No ordinary shoes or clothes, no event tickets, no single cards.
These products are NOT released yet, so there are NO sold prices. Do NOT quote sold prices. Base the resale
estimate on pre-order asking prices (eBay UK, StockX, Cardmarket), Japanese-version prices, how fast pre-orders
sold out, print-run/allocation news and how comparable past releases resold in their first month. Be conservative.
Pre-order windows matter most: Pokemon Center UK exclusives and big-retailer pre-orders can sell out within days of
opening, and Topps UK opens its pre-orders three to five weeks before release, often for one hour only. For each item give the
date UK pre-orders open, with the UK time if it is known (or "open now"), so the reseller can be ready in advance.
Only include items with a real chance of reselling above UK RRP. At most {MAX_ITEMS} items.

Return ONLY a raw JSON object:
{{"releases": [{{"title": "exact product name", "product_type": "ETB / booster box / collection / set",
 "game": "Pokemon", "release_date": "YYYY-MM-DD", "retailer": "where to buy or pre-order in the UK",
 "buy_url": "UK retailer or pre-order page, else empty", "preorders_open": "YYYY-MM-DD, YYYY-MM-DDTHH:MM (UK time), open now, or unknown",
 "availability": "in stock | sold out (no UK shop has it today) | not on sale yet | unknown",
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
        named = _hashes(releases[:MAX_ITEMS])
        for item in releases[:MAX_ITEMS]:
            if not isinstance(item, dict):
                continue
            row = await self._store(item, today, sources, bar, named)
            if row is not None:
                stored.append(row)
        for row in stored:
            await self.raffles._maybe_notify(row)
        self._bump("runs")
        return self._record("ok", len(stored), "", cost)

    async def _store(self, item: dict[str, Any], today: date, sources: list[dict], bar: float, named: set[str]) -> Raffle | None:
        """``named`` holds the hashes of everything in this batch: a card one of them owns is not taken over by another."""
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
            if row is None:  # a release date that moved is the same product: one card, and one alert
                row = next((r for r in db.execute(select(Raffle).where(Raffle.source == "radar", Raffle.status == "open")).scalars()
                            if _norm(r.title) == _norm(title) and r.dedup_hash not in named), None)
                if row is not None:
                    row.dedup_hash = dedup
            if row is None:
                row = Raffle(dedup_hash=dedup, source="radar")
                db.add(row)
            row.title = title
            row.retailer = str(item.get("retailer") or "").strip()[:160]
            row.entry_url = url[:2000] if _URL_OK.match(url) else ""
            row.channel_name = str(item.get("game") or "").strip()[:160]
            state, said = read_preorder(item.get("preorders_open"))
            if not said and (row.preorder_state or "")[:2] == "20":  # a run that found no date does not undo one that did
                state, said = read_preorder(row.preorder_state)
            row.raw_text = " · ".join(part for part in (str(item.get("product_type") or "").strip()[:120], said) if part)[:200]
            row.preorder_state = state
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
            row.est_profit_gbp, row.est_profit_high_gbp = self.raffles.profit(row), self.raffles.profit(row, high=True)
            was_sold_out = row.recommendation == "restock"
            apply_verdict(row, item, bar)
            if was_sold_out and row.recommendation == "enter" and read_preorder(item.get("preorders_open"))[0] == "open":
                row.preorder_alert_at = None  # it can be bought again: the pre-order reminder tells it once more
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    # -- import from an outside research run (Claude) ---------------------------------------------------------
    async def import_items(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Store releases/raffles researched elsewhere. Same rules as a Gemini run: future dates, http(s) links only."""
        async with self._lock:
            today = datetime.now(LONDON).date()
            shared = _clean_sources(payload.get("sources"))
            bar = self.raffles.profit_bar()
            stored: list[Raffle] = []
            counts = {"releases": 0, "raffles": 0, "skipped": 0}
            items = payload.get("releases") or []
            if not isinstance(items, list):
                items = []
            named = _hashes(items[:MAX_IMPORT_ITEMS])
            for item in items[:MAX_IMPORT_ITEMS]:
                if not isinstance(item, dict):
                    counts["skipped"] += 1
                    continue
                sources = _clean_sources(item.get("sources")) or shared
                if str(item.get("kind") or "").lower() == "raffle":
                    row = await self._store_raffle(item, sources, bar)
                    key = "raffles"
                else:
                    row = await self._store(item, today, sources, bar, named)
                    key = "releases"
                if row is None:
                    counts["skipped"] += 1
                    continue
                counts[key] += 1
                stored.append(row)
            for row in stored:
                await self.raffles._maybe_notify(row)
            await self.raffles.remind_preorders()
            watched = self.auto_watch.add_releases(stored) if self.auto_watch is not None else 0
            if self.retiring is not None and self.settings.retiring_lego_enabled and payload.get("retiring"):
                from app.services.retiring_lego import imported

                watched += await self.retiring.take_in_research(imported(payload["retiring"]))
            dated = await self.drops.take_in_research(payload["drops"]) if self.drops is not None and payload.get("drops") else 0
            origin = str(payload.get("origin") or "external research").strip()[:60]
            note = f"imported by {origin}: {counts['releases']} releases, {counts['raffles']} raffles" + (f", {watched} on the watchlist" if watched else "") \
                + (f", {dated} in the drop calendar" if dated else "")
            run = self._record("imported", len(stored), note)
            self._bump("imports")
            return {"status": "ok", "run_id": run.id, **counts, "drops": dated,
                    "stored": [{"id": r.id, "title": r.title, "source": r.source, "verdict": r.recommendation,
                                "est_profit_gbp": r.est_profit_gbp} for r in stored]}

    async def _store_raffle(self, item: dict[str, Any], sources: list[dict], bar: float) -> Raffle | None:
        """An open raffle/ballot found on the web: shown in the raffles list until it closes."""
        title = str(item.get("title") or "").strip()[:300]
        closes = _parse_dt(item.get("closes_at"))
        now = datetime.now(timezone.utc)
        if not title or closes is None or closes <= now:
            return None
        low, high = _num(item.get("est_resale_low_gbp")), _num(item.get("est_resale_high_gbp"))
        if low and high and high < low:
            low, high = high, low
        hype = str(item.get("hype") or "").lower().strip()
        url = str(item.get("entry_url") or item.get("buy_url") or "").strip()
        day = _release_day(item.get("release_date"))
        dedup = hashlib.sha256(f"web-raffle:{_norm(title)}:{_norm(str(item.get('retailer') or ''))}:{closes.date()}".encode()).hexdigest()
        with self.session_factory() as db:
            row = db.execute(select(Raffle).where(Raffle.dedup_hash == dedup)).scalar_one_or_none()
            if row is None:
                row = Raffle(dedup_hash=dedup, source="web")
                db.add(row)
            row.title = title
            row.retailer = str(item.get("retailer") or "").strip()[:160]
            row.entry_url = url[:2000] if _URL_OK.match(url) else ""
            row.channel_name = ""
            row.raw_text = str(item.get("product_type") or "").strip()[:200]
            row.release_date = day.isoformat() if day else ""
            row.closes_at = closes
            row.retail_price_gbp = _num(item.get("rrp_gbp"))
            row.est_resale_low_gbp, row.est_resale_high_gbp = low, high or low
            row.hype = hype if hype in ("high", "medium", "low") else ""
            row.sources_json = json.dumps(sources[:8])
            row.valuation_state = "valued" if low else "failed"
            row.status = "open"
            row.created_at = now
            row.est_profit_gbp, row.est_profit_high_gbp = self.raffles.profit(row), self.raffles.profit(row, high=True)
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

    # -- key-free GitHub issue feed ----------------------------------------------------------------------------
    async def _fetch_issue(self) -> tuple[int, dict | None, str]:
        url = f"https://api.github.com/repos/{self.settings.radar_feed_repo}/issues/{self.settings.radar_feed_issue}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "issue-feed-reader/1.0"}
        if self.feed["etag"]:
            headers["If-None-Match"] = self.feed["etag"]
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code == 304:
            return 304, None, self.feed["etag"]
        if resp.status_code != 200:
            return resp.status_code, None, ""
        return 200, resp.json(), resp.headers.get("ETag", "")

    async def poll_feed(self) -> dict[str, Any] | None:
        """One poll: import the issue's JSON if it changed since the last import."""
        self.feed["checked_at"] = datetime.now(timezone.utc).isoformat()
        try:
            code, issue, etag = await self._fetch_issue()
        except Exception as exc:
            self.feed["error"] = str(exc)[:200]
            return None
        if code == 304:
            return None
        if code != 200 or not isinstance(issue, dict):
            self.feed["error"] = f"GitHub HTTP {code}"
            return None
        self.feed["etag"], self.feed["error"] = etag, ""
        updated = str(issue.get("updated_at") or "")
        if updated and updated == self.feed["updated_at"]:
            return None
        payload = feed_payload(str(issue.get("body") or ""))
        self.feed["updated_at"] = updated
        if not payload or not any(payload.get(part) for part in ("releases", "retiring", "drops")):
            return None  # any of its lists is worth an import: one with only "retiring" or "drops" used to be marked as read and lost
        payload.setdefault("origin", "daily research (GitHub feed)")
        result = await self.import_items(payload)
        self.feed["imported_at"] = datetime.now(timezone.utc).isoformat()
        return result

    async def _feed_loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                if self.settings.radar_feed_enabled:
                    await self.poll_feed()
            except Exception as exc:
                logger.warning("Radar feed poll failed: %s", exc)
            await asyncio.sleep(max(60, int(self.settings.radar_feed_poll_seconds)))

    @property
    def on(self) -> bool:
        """The built-in search. It is a web search, so it needs both switches."""
        return self.settings.radar_enabled and self.settings.ai_web_search_enabled

    async def start(self) -> None:
        if self.on and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="release-radar")
        if self.settings.radar_feed_issue and self._feed_task is None:
            self._feed_task = asyncio.create_task(self._feed_loop(), name="release-radar-feed")

    async def stop(self) -> None:
        for name in ("_task", "_feed_task"):
            task = getattr(self, name)
            if task is not None:
                task.cancel()
                setattr(self, name, None)

    def status(self) -> dict[str, Any]:
        last = self.last_run()
        ok = self.last_run(ok_only=True)
        with self.session_factory() as db:
            upcoming = len(db.execute(select(Raffle.id).where(Raffle.source == "radar", Raffle.status == "open")).all())
        next_run = None
        if ok is not None and self.on:
            next_run = (_aware(ok.ran_at) + timedelta(hours=self.interval_hours())).isoformat()
        return {
            "enabled": self.on,
            "mode": "gemini" if self.on else "import",
            "last_run": last.ran_at.isoformat() if last else None,
            "last_status": last.status if last else None,
            "upcoming": upcoming,
            "next_run": next_run,
            "interval_hours": round(self.interval_hours(), 1),
            "est_cost_per_run_usd": round(self.run_cost_estimate(), 3),
            "last_cost_usd": ok.cost_usd if ok else None,
            "feed": {"issue": self.settings.radar_feed_issue, "checked_at": self.feed["checked_at"],
                     "imported_at": self.feed["imported_at"], "error": self.feed["error"]},
            **self.stats,
        }
