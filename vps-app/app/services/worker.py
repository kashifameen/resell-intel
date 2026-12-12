"""Fastest-first LIFO asyncio worker pool for real-time Discord deal research & instant category alerts."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AppSettings, Deal, SoldComp
from app.schemas import NormalizedLead
from app.services.normalizer import CATEGORY_LABELS, classify_deal_category
from app.services.notifier import send_deal_notifications
from app.services.research import MarketResearchEngine

logger = logging.getLogger("resell-intel.worker")


def get_or_create_runtime_settings(db: Session, env_settings: Settings) -> AppSettings:
    row = db.get(AppSettings, 1)
    if row is None:
        row = AppSettings(
            id=1,
            min_roi_pct=env_settings.default_min_roi_pct,
            min_net_profit_gbp=env_settings.default_min_net_profit_gbp,
            platform_fee_pct=env_settings.default_platform_fee_pct,
            default_shipping_gbp=env_settings.default_shipping_gbp,
            ignored_channels=env_settings.default_ignored_channels,
            notify_high_roi=True,
            notify_categories="",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def should_notify_deal(deal: Deal, runtime_settings: AppSettings) -> tuple[bool, str]:
    """Determine if a deal triggers an instant push alert based on user notification preferences."""
    if runtime_settings.notify_high_roi and deal.qualified:
        return True, "High ROI Flip"

    wanted = runtime_settings.notify_category_set
    if not wanted:
        return False, ""

    if deal.category in wanted:
        _, label = CATEGORY_LABELS.get(deal.category, ("📦", deal.category))
        return True, f"New {label} Alert"

    if "vinted" in wanted and deal.source_platform == "vinted":
        return True, "New Vinted Alert"

    return False, ""


class DealWorkerPool:
    """Async LIFO (newest-first) worker pool so fresh Discord drops are analyzed in seconds."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        research_engine: MarketResearchEngine,
        concurrency: int = 6,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.research_engine = research_engine
        self.concurrency = max(1, concurrency)
        # LIFO guarantees brand-new Discord drops jump straight to the front instead of waiting behind older spikes
        self.queue: asyncio.LifoQueue[NormalizedLead] = asyncio.LifoQueue(maxsize=1000)
        self._tasks: list[asyncio.Task] = []
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        for idx in range(self.concurrency):
            task = asyncio.create_task(self._worker_loop(idx), name=f"deal-worker-{idx}")
            self._tasks.append(task)
        logger.info("Started %d newest-first background deal research workers.", self.concurrency)

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("Stopped background deal research workers.")

    def enqueue_nowait(self, lead: NormalizedLead) -> bool:
        try:
            self.queue.put_nowait(lead)
            return True
        except asyncio.QueueFull:
            # Drop the oldest backlog item to make room for the newest drop
            try:
                self.queue.get_nowait()
                self.queue.task_done()
                self.queue.put_nowait(lead)
                return True
            except Exception:
                logger.error("Deal worker queue is full; dropping lead from #%s", lead.channel_name)
                return False

    async def process_lead(self, lead: NormalizedLead) -> Deal | None:
        """Analyze one lead, persist Deal + SoldComps, and dispatch instant alerts if matched."""
        with self.session_factory() as db:
            runtime_settings = get_or_create_runtime_settings(db, self.settings)
            settings_snapshot = AppSettings(
                id=1,
                min_roi_pct=runtime_settings.min_roi_pct,
                min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
                platform_fee_pct=runtime_settings.platform_fee_pct,
                default_shipping_gbp=runtime_settings.default_shipping_gbp,
                ignored_channels=runtime_settings.ignored_channels,
                notify_high_roi=runtime_settings.notify_high_roi,
                notify_categories=runtime_settings.notify_categories,
            )

        analysis = await self.research_engine.analyze_lead(lead, settings_snapshot)
        if analysis is None:
            return None

        extracted, research, roi = analysis
        category, source_platform = classify_deal_category(
            lead.channel_name,
            title=extracted.title,
            buy_url=extracted.buy_url,
            llm_category=extracted.category,
        )

        with self.session_factory() as db:
            deal = Deal(
                guild_name=lead.guild_name,
                channel_name=lead.channel_name,
                channel_id=lead.channel_id,
                raw_text=lead.unified_text,
                category=category,
                source_platform=source_platform,
                title=extracted.title[:300],
                brand=extracted.brand[:120],
                sku=extracted.sku[:120],
                retailer=extracted.retailer[:160],
                buy_url=extracted.buy_url,
                buy_price_gbp=roi.buy_price_gbp,
                stock_urgency=extracted.stock_urgency[:64],
                avg_sold_price_gbp=roi.avg_sold_price_gbp,
                fee_pct_used=roi.fee_pct,
                fee_amount_gbp=roi.fee_amount_gbp,
                shipping_gbp=roi.shipping_gbp,
                net_profit_gbp=roi.net_profit_gbp,
                net_roi_pct=roi.net_roi_pct,
                qualified=roi.qualified,
                disqualification_reason=roi.disqualification_reason,
                value_driver=research.value_driver,
                sell_through_velocity=research.sell_through_velocity,
                risk_liquidity_notes=research.risk_liquidity_notes,
                retail_availability=research.retail_availability,
                model_used=research.model_used[:120],
                sources_json=json.dumps(research.sources),
                status="new",
            )
            for comp in research.comps:
                deal.comps.append(
                    SoldComp(
                        marketplace=comp.marketplace,
                        sold_date=comp.sold_date,
                        condition=comp.condition,
                        price_gbp=comp.price_gbp,
                        title=comp.title,
                        url=comp.url,
                    )
                )

            db.add(deal)
            db.commit()
            db.refresh(deal)

            logger.info(
                "Analyzed deal %s [%s/%s] (%s) | Buy £%.2f -> Sold £%.2f | Net £%.2f (%.1f%% ROI) | Qualified=%s",
                deal.id,
                deal.category,
                deal.source_platform,
                deal.title[:45],
                deal.buy_price_gbp,
                deal.avg_sold_price_gbp,
                deal.net_profit_gbp,
                deal.net_roi_pct,
                deal.qualified,
            )

            notify_now, alert_reason = should_notify_deal(deal, settings_snapshot)
            if notify_now:
                notif_results = await send_deal_notifications(
                    deal,
                    self.settings,
                    session_factory=self.session_factory,
                    alert_reason=alert_reason,
                )
                if any(notif_results.values()):
                    deal.notified_at = datetime.now(timezone.utc)
                    db.commit()

            return deal

    async def _worker_loop(self, worker_id: int) -> None:
        while self._running:
            try:
                lead = await self.queue.get()
            except asyncio.CancelledError:
                break

            try:
                await self.process_lead(lead)
            except Exception as exc:
                logger.exception("Worker %d failed processing lead from #%s: %s", worker_id, lead.channel_name, exc)
            finally:
                self.queue.task_done()
