"""Zero-Waste Late-Day CompsAPI Sweep (21:00–23:30 UTC).

Uses expiring daily CompsAPI searches in the final 2.5 hours before midnight UTC to price the
highest-potential held-back posts from the last 12 hours, while strictly keeping an emergency
buffer (default 5 searches) for proven live channels.

Guarantees:
- Only runs when ``settings.late_sweep_enabled`` is True and UTC time is within 21:00–23:30.
- Strictly preserves ``EMERGENCY_BUFFER`` (5) searches: ``available = left_today - EMERGENCY_BUFFER``.
- Can NEVER push daily usage over the CompsAPI cap or starve proven channels.
- Performs a quick honest stock/link check (respecting robots.txt & honest User-Agent) before
  spending a search so dead/sold-out links are skipped.
- Strictly preserves brand-new UK retail guardrails (no second-hand, single cards, footwear, tickets, bulky).
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select

from app.models import BlockedPost
from app.schemas import NormalizedLead
from app.services.fast_pass import BORDERLINE_REASONS, _violates_guardrails, fast_pass_reason, parse_discount_pct
from app.services.link_checker import DEAD_STATUSES, classify_buy_link
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import URL_REGEX
from app.services.prefilter import is_bulky
from app.services.user_agent import PAGE_READER

logger = logging.getLogger("resell-intel.late-sweep")


async def _honest_check_url(url: str) -> tuple[str, str]:
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, headers={"User-Agent": PAGE_READER}) as client:
        res = await classify_buy_link(url, client)
    return res.status, res.detail


WINDOW_START_MIN = 21 * 60  # 21:00 UTC
WINDOW_END_MIN = 23 * 60 + 30  # 23:30 UTC
EMERGENCY_BUFFER = 5  # always leave at least 5 searches for live proven channels
LOOKBACK_HOURS = 24  # 24h so morning hyped trainers held back as searches_kept_for_winners are not lost
MAX_PER_RUN = 5
POLL_SECONDS = 900  # 15 minutes
SWEEP_REASONS = tuple(r for r in BORDERLINE_REASONS if r != "no_margin_at_rrp")


def in_sweep_window(now: datetime | None = None) -> bool:
    """True when UTC clock is inside 21:00–23:30 inclusive."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    mins = ts.hour * 60 + ts.minute
    return WINDOW_START_MIN <= mins <= WINDOW_END_MIN


def _is_hyped_trainer_post(title: str, text: str, url: str) -> bool:
    """Hyped adult sneaker drops (never ordinary shoes, kids' pairs, second-hand, Vinted, or Euro-only posts)."""
    from app.services import streetwear
    from app.services.fast_pass import _TICKET_RE
    from app.services.normalizer import is_second_hand, is_single_card
    from app.services.trainer_pricing import is_euro_post

    combined = f"{title} {text} {url}"
    if (
        "vinted" in combined.lower()
        or is_second_hand(combined)
        or is_single_card(combined)
        or _TICKET_RE.search(combined)
        or is_euro_post(text, url)
    ):
        return False
    return streetwear.kind_of(title) == streetwear.SNEAKERS and streetwear.is_hyped(title)


class LateDaySweep:
    def __init__(
        self,
        session_factory,
        settings,
        worker_pool,
        comps_api=None,
        *,
        trainer_cache=None,
        link_checker: Callable[[str], Any] = _honest_check_url,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.worker_pool = worker_pool
        self.comps_api = comps_api
        self.trainer_cache = trainer_cache
        self._check_url = link_checker
        self._clock = clock
        self._swept: set[str] = set()
        self._swept_day = ""
        self._task: asyncio.Task | None = None
        self.stats: Counter = Counter()

    def _roll_day(self, now: datetime) -> None:
        day = now.strftime("%Y-%m-%d")
        if day != self._swept_day:
            self._swept.clear()
            self._swept_day = day

    def available_budget(self) -> int:
        """Expiring searches available for late-day sweep without touching the 5-search emergency buffer."""
        comps = self.comps_api
        if comps is None or not getattr(comps, "paid_plan", False):
            return 0
        return max(0, int(comps.left_today()) - EMERGENCY_BUFFER)

    def pick_candidates(self, now: datetime | None = None, *, limit: int = 15) -> list[dict[str, Any]]:
        """Select highest-value held-back posts from the last 24 hours; hyped trainers go first."""
        from app.services import streetwear
        from app.services.trainer_pricing import is_euro_post

        ts = now or self._clock()
        self._roll_day(ts)
        cutoff = ts - timedelta(hours=LOOKBACK_HOURS)
        out: list[dict[str, Any]] = []
        seen_fp: set[str] = set()

        with self.session_factory() as db:
            rows = db.execute(
                select(BlockedPost)
                .where(BlockedPost.reason.in_(SWEEP_REASONS), BlockedPost.last_at >= cutoff)
                .order_by(BlockedPost.last_at.desc())
                .limit(250)
            ).scalars().all()

        for r in rows:
            if r.fingerprint in self._swept or r.fingerprint in seen_fp:
                continue
            title = r.title or ""
            text = r.text or ""
            post = read_monitor_post(text)
            url = post.product_url if post else ""
            if not url:
                urls = URL_REGEX.findall(text)
                url = urls[0] if urls else ""
            if not url or is_bulky(title) or is_euro_post(text, url) or streetwear.is_ordinary_shoe(title):
                continue
            hyped_trainer = _is_hyped_trainer_post(title, text, url)
            if not hyped_trainer and _violates_guardrails(title, text, url):
                continue
            seen_fp.add(r.fingerprint)
            buy_p = post.price if post else None
            was_p = post.was_price if post else None
            disc = parse_discount_pct(text, buy_price=buy_p, was_price=was_p)
            fp = fast_pass_reason(title, text=text, url=url, buy_price=buy_p, was_price=was_p)
            score = (200 if hyped_trainer else 0) + (100 if fp else 0) + disc * 1.5 + (min(buy_p or 0.0, 200.0) / 10.0)
            out.append({
                "id": r.id,
                "fingerprint": r.fingerprint,
                "channel": r.channel,
                "title": title,
                "text": text,
                "url": url,
                "buy_price_gbp": buy_p,
                "discount_pct": disc,
                "fast_pass": fp,
                "hyped_trainer": hyped_trainer,
                "score": score,
            })

        out.sort(key=lambda c: c["score"], reverse=True)
        return out[:limit]

    async def run_once(self, now: datetime | None = None, *, max_per_run: int = MAX_PER_RUN) -> dict[str, Any]:
        """Run one sweep cycle. Strictly respects window, toggle, emergency buffer, and stock check."""
        ts = now or self._clock()
        self._roll_day(ts)
        if not getattr(self.settings, "late_sweep_enabled", True):
            return {"queued": 0, "skipped_dead": 0, "reason": "disabled"}
        if not in_sweep_window(ts):
            return {"queued": 0, "skipped_dead": 0, "reason": "outside_window"}

        avail = self.available_budget()
        # Worst-case 2 searches per lead (initial + shorter fallback): divide by 2 so EMERGENCY_BUFFER is never breached
        safe_slots = avail // 2
        if safe_slots <= 0:
            self.stats["buffer_protected"] += 1
            return {"queued": 0, "skipped_dead": 0, "reason": "buffer_protected"}

        want = min(safe_slots, max(1, max_per_run))
        candidates = self.pick_candidates(ts, limit=want * 3)
        queued = skipped_dead = 0

        for cand in candidates:
            if queued >= want or self.available_budget() < 2:
                break
            # Quick honest stock/link check before spending an expiring CompsAPI credit
            try:
                status, _detail = await self._check_url(cand["url"])
            except Exception:
                status = "unchecked"
            if status in DEAD_STATUSES:
                skipped_dead += 1
                self._swept.add(cand["fingerprint"])
                self.stats["skipped_dead"] += 1
                continue

            urls = URL_REGEX.findall(cand["text"]) or [cand["url"]]
            lead = NormalizedLead(
                guild_name="Late-Day Sweep",
                channel_name=cand["channel"],
                channel_id="",
                message_id=f"sweep-{cand['id']}",
                timestamp=ts.isoformat(),
                unified_text=cand["text"] or cand["title"],
                urls=urls,
                dedup_hash=f"sweep-{cand['fingerprint']}",
                item_fingerprint=f"sweep-{cand['fingerprint']}",
            )
            ok = self.worker_pool.enqueue_nowait(lead)
            self._swept.add(cand["fingerprint"])
            if ok:
                queued += 1
                self.stats["queued"] += 1

        # Part 2f: Check new trainer releases with no sales yet once the day after release,
        # only if the UK shop still has stock and spare budget remains above EMERGENCY_BUFFER.
        rechecked = 0
        if self.trainer_cache is not None and queued < want and self.available_budget() >= 2:
            for row in self.trainer_cache.due_for_day_after_recheck(today=ts.date()):
                if queued >= want or self.available_budget() < 2:
                    break
                if not row.uk_shop_url or not row.last_uk_price_gbp:
                    self.trainer_cache.mark_rechecked(row.shoe_key)
                    continue
                try:
                    status, _detail = await self._check_url(row.uk_shop_url)
                except Exception:
                    status = "unchecked"
                if status in DEAD_STATUSES:
                    self.trainer_cache.mark_rechecked(row.shoe_key)
                    rechecked += 1
                    skipped_dead += 1
                    self.stats["recheck_oos"] += 1
                    continue
                lead = NormalizedLead(
                    guild_name="Day-After Release Check",
                    channel_name="sneaker-recheck",
                    channel_id="",
                    message_id=f"recheck-{row.shoe_key}",
                    timestamp=ts.isoformat(),
                    unified_text=f"Title: {row.title}\nPrice: £{row.last_uk_price_gbp:.2f}\nURL: {row.uk_shop_url}",
                    urls=[row.uk_shop_url],
                    dedup_hash=f"recheck-{row.shoe_key}-{ts.strftime('%Y%m%d')}",
                    item_fingerprint=f"recheck-{row.shoe_key}",
                )
                if self.worker_pool.enqueue_nowait(lead):
                    self.trainer_cache.mark_rechecked(row.shoe_key)
                    rechecked += 1
                    queued += 1
                    self.stats["rechecked"] += 1

        return {"queued": queued, "skipped_dead": skipped_dead, "rechecked": rechecked, "available_after": self.available_budget()}

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Late-day sweep tick failed: %s", exc)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(getattr(self.settings, "late_sweep_enabled", True)),
            "in_window": in_sweep_window(self._clock()),
            "buffer": EMERGENCY_BUFFER,
            "available_now": self.available_budget(),
            "stats": dict(self.stats),
        }
