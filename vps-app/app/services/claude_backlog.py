"""Claude as the backup valuer while Gemini's daily allowance is used up.

While the AI budget is paused, a lead that still looks profitable on free eBay sold prices is kept here instead of
being dropped. Claude's hourly scheduled run reads them (GET /api/backlog), researches sold prices itself and writes
its valuations as JSON into a GitHub issue. The app polls that issue (no key needed: only repository collaborators
can edit it) and turns each valuation into a normal deal, with the same profit maths and alerts as a Gemini one.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import BacklogLead, Deal
from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.price_basis import classify_single, verified_median
from app.services.release_radar import feed_payload
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

logger = logging.getLogger("resell-intel.backlog")

MAX_VALUATIONS = 40
MAX_COMPS = 12


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _num(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _url(value: Any) -> str:
    text = str(value or "").strip()
    return text[:2000] if text.startswith(("https://", "http://")) else ""


class ClaudeBacklog:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        *,
        ai_paused: Callable[[], bool] = lambda: False,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.ai_paused = ai_paused
        self._task: asyncio.Task | None = None
        self.feed: dict[str, Any] = {"etag": "", "updated_at": "", "checked_at": None, "imported_at": None, "error": ""}

    # ---- backlog -------------------------------------------------------------------------------------------
    def offer(self, lead: NormalizedLead, *, buy_price: float, query: str, est_profit: float | None) -> bool:
        """Keep a lead for Claude. False if it is already waiting or the backlog is full.

        est_profit is the free eBay screen's estimate, or None when eBay couldn't be read ("unscreened").
        Screened leads always outrank unscreened ones; among unscreened, the newest are kept.
        """
        if not self.settings.backlog_enabled:
            return False
        self.expire()
        with self.session_factory() as db:
            exists = db.execute(
                select(BacklogLead.id).where(BacklogLead.dedup_hash == lead.dedup_hash, BacklogLead.status == "pending")
            ).first()
            if exists:
                return False
            pending = db.execute(select(BacklogLead.id).where(BacklogLead.status == "pending")).all()
            if len(pending) >= max(self.settings.backlog_max_pending, 0):
                # full: make room only if this one ranks above the weakest waiting lead
                # (SQLite sorts NULL first ascending, so unscreened leads, oldest first, are the weakest)
                weakest = db.execute(
                    select(BacklogLead).where(BacklogLead.status == "pending")
                    .order_by(BacklogLead.est_profit_gbp.asc(), BacklogLead.created_at.asc()).limit(1)
                ).scalar_one_or_none()
                if weakest is None:
                    return False
                if weakest.est_profit_gbp is not None and (est_profit is None or weakest.est_profit_gbp >= est_profit):
                    return False
                weakest.status, weakest.resolved_at, weakest.note = "expired", datetime.now(timezone.utc), "backlog full"
            db.add(BacklogLead(
                dedup_hash=lead.dedup_hash[:64],
                guild_name=lead.guild_name[:160],
                channel_name=lead.channel_name[:160],
                channel_id=lead.channel_id[:64],
                raw_text=(lead.unified_text or "")[:4000],
                buy_url=_url(lead.canonical_url or (lead.urls[0] if lead.urls else "")),
                image_url=_url(lead.image_urls[0] if lead.image_urls else ""),
                search_query=query[:200],
                buy_price_gbp=round(buy_price, 2),
                est_profit_gbp=round(est_profit, 2) if est_profit is not None else None,
            ))
            db.commit()
        return True

    def expire(self) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(self.settings.backlog_expire_hours, 1))
        with self.session_factory() as db:
            res = db.execute(
                update(BacklogLead)
                .where(BacklogLead.status == "pending", BacklogLead.created_at < cutoff)
                .values(status="expired", resolved_at=datetime.now(timezone.utc), note="not valued in time")
            )
            db.commit()
            return res.rowcount or 0

    def pending(self, limit: int = 25) -> list[dict[str, Any]]:
        self.expire()
        with self.session_factory() as db:
            rows = db.execute(
                select(BacklogLead).where(BacklogLead.status == "pending")
                .order_by(BacklogLead.est_profit_gbp.desc(), BacklogLead.created_at.desc()).limit(max(1, min(limit, 100)))
            ).scalars().all()
            return [
                {
                    "id": r.id,
                    "channel": r.channel_name,
                    "text": r.raw_text[:800],
                    "buy_url": r.buy_url,
                    "search_query": r.search_query,
                    "buy_price_gbp": r.buy_price_gbp,
                    "est_profit_gbp": r.est_profit_gbp,
                    "screened": r.est_profit_gbp is not None,  # False: eBay couldn't be read, research it fully
                    "seen_at": _aware(r.created_at).isoformat(),
                }
                for r in rows
            ]

    # ---- valuations from Claude ----------------------------------------------------------------------------
    def _analysis(self, row: BacklogLead, v: dict, runtime) -> LeadAnalysis | None:
        buy = _num(v.get("buy_price_gbp")) or row.buy_price_gbp
        avg = _num(v.get("avg_sold_price_gbp"))
        title = str(v.get("title") or row.search_query).strip()
        if not buy or not avg or not title:
            return None
        comps = []
        for c in (v.get("comps") or [])[:MAX_COMPS]:
            if not isinstance(c, dict) or not _num(c.get("price_gbp")):
                continue
            comps.append(SoldCompItem(
                marketplace=str(c.get("marketplace") or "eBay UK")[:40],
                sold_date=str(c.get("sold_date") or "Recent")[:40],
                condition=str(c.get("condition") or "New")[:40],
                price_gbp=round(float(c["price_gbp"]), 2),
                title=str(c.get("title") or "")[:300],
                url=_url(c.get("url")),
            ))
        real_median, _ = verified_median(comps)
        if real_median is not None:
            avg = real_median  # sales the user can open beat a stated average
        sources = [{"title": str(s.get("title") or s.get("url"))[:200], "url": _url(s.get("url"))}
                   for s in (v.get("sources") or [])[:8] if isinstance(s, dict) and _url(s.get("url"))]
        extracted = ExtractedLead(
            is_product_lead=True,
            title=title[:300],
            brand=str(v.get("brand") or "Unknown")[:120],
            sku=str(v.get("sku") or "N/A")[:120],
            buy_price_gbp=buy,
            retailer=str(v.get("retailer") or "Unknown Retailer")[:160],
            buy_url=_url(v.get("buy_url")) or row.buy_url,
            search_query=row.search_query,
            category=str(v.get("category") or "")[:40],
            image_url=row.image_url,
        )
        basis, basis_note = classify_single(comps, query=row.search_query, model="Claude")
        research = MarketResearchResult(
            avg_sold_price_gbp=round(avg, 2),
            comps=comps,
            value_driver=str(v.get("notes") or "")[:2000],
            sell_through_velocity=str(v.get("velocity") or "")[:500],
            risk_liquidity_notes=str(v.get("risks") or "")[:2000],
            sources=sources,
            model_used="Claude (hourly catch-up while Gemini was paused)",
            price_basis=basis,
            price_basis_note=basis_note,
        )
        roi = calculate_uk_roi(
            buy_price_gbp=buy,
            avg_sold_price_gbp=research.avg_sold_price_gbp,
            fee_pct=runtime.platform_fee_pct,
            shipping_gbp=runtime.default_shipping_gbp,
            min_roi_pct=runtime.min_roi_pct,
            min_net_profit_gbp=runtime.min_net_profit_gbp,
        )
        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime), cashback_pct=0.0)
        return LeadAnalysis(extracted, research, roi, payout, SaturationResult())

    async def import_valuations(self, payload: dict) -> dict[str, int]:
        from app.services.worker import (  # local: worker imports research, keep this module light
            build_deal_from_analysis, dispatch_user_notifications, get_or_create_runtime_settings, snapshot_settings,
        )

        counts = {"deals": 0, "skipped": 0, "ignored": 0}
        with self.session_factory() as db:
            runtime = snapshot_settings(get_or_create_runtime_settings(db, self.settings))
        for v in (payload.get("valuations") or [])[:MAX_VALUATIONS]:
            if not isinstance(v, dict):
                continue
            try:
                lead_id = int(v.get("id"))
            except (TypeError, ValueError):
                counts["ignored"] += 1
                continue
            with self.session_factory() as db:
                row = db.get(BacklogLead, lead_id)
                if row is None or row.status != "pending":
                    counts["ignored"] += 1  # unknown, or already handled by an earlier poll
                    continue
                analysis = None if str(v.get("verdict") or "").lower() == "skip" else self._analysis(row, v, runtime)
                now = datetime.now(timezone.utc)
                if analysis is None:
                    row.status, row.resolved_at = "skipped", now
                    row.note = str(v.get("notes") or "not a priced product")[:500]
                    db.commit()
                    counts["skipped"] += 1
                    continue
                deal = build_deal_from_analysis(analysis, lead_meta={
                    "guild_name": row.guild_name, "channel_name": row.channel_name,
                    "channel_id": row.channel_id, "raw_text": row.raw_text,
                })
                db.add(deal)
                db.flush()
                row.status, row.resolved_at, row.deal_id = "valued", now, deal.id
                db.commit()
                db.refresh(deal)
                _ = deal.comps
                db.expunge(deal)
            counts["deals"] += 1
            try:
                if await dispatch_user_notifications(deal, self.settings, self.session_factory):
                    with self.session_factory() as db:
                        stored = db.get(Deal, deal.id)
                        if stored is not None:
                            stored.notified_at = datetime.now(timezone.utc)
                            db.commit()
            except Exception as exc:  # the deal is stored either way
                logger.warning("Backlog deal %s alert failed: %s", deal.id, exc)
        logger.info("Claude valuations imported: %s", counts)
        return counts

    # ---- GitHub issue feed ---------------------------------------------------------------------------------
    async def _fetch_issue(self) -> tuple[int, dict | None, str]:
        url = f"https://api.github.com/repos/{self.settings.radar_feed_repo}/issues/{self.settings.backlog_feed_issue}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "resell-intel-backlog"}
        if self.feed["etag"]:
            headers["If-None-Match"] = self.feed["etag"]
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code == 304:
            return 304, None, self.feed["etag"]
        if resp.status_code != 200:
            return resp.status_code, None, ""
        return 200, resp.json(), resp.headers.get("ETag", "")

    async def poll_feed(self) -> dict[str, int] | None:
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
        self.feed["updated_at"] = updated
        payload = feed_payload(str(issue.get("body") or ""))
        if not payload or not payload.get("valuations"):
            return None
        result = await self.import_valuations(payload)
        self.feed["imported_at"] = datetime.now(timezone.utc).isoformat()
        return result

    async def _loop(self) -> None:
        await asyncio.sleep(45)
        while True:
            try:
                await self.poll_feed()
            except Exception as exc:
                logger.warning("Valuation feed poll failed: %s", exc)
            await asyncio.sleep(max(60, int(self.settings.radar_feed_poll_seconds)))

    async def start(self) -> None:
        if self.settings.backlog_enabled and self.settings.backlog_feed_issue and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="claude-backlog-feed")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        with self.session_factory() as db:
            rows = db.execute(
                select(BacklogLead.status).where(
                    (BacklogLead.status == "pending") | (BacklogLead.resolved_at >= since)
                )
            ).scalars().all()
        counts = {s: rows.count(s) for s in ("pending", "valued", "skipped", "expired")}
        feed = {k: v for k, v in self.feed.items() if k != "etag"}
        return {"enabled": self.settings.backlog_enabled, "ai_paused": bool(self.ai_paused()), "last_24h": counts, "feed": feed}
