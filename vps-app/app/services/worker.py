"""Fastest-first LIFO asyncio worker pool for real-time Discord deal research & instant category alerts."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from collections import Counter
from datetime import datetime, timedelta, timezone
from weakref import WeakValueDictionary

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AppSettings, BacklogLead, ChannelDay, Deal, SoldComp, User
from app.schemas import NormalizedLead
from app.services.normalizer import (
    PRICE_SIGNAL_REGEX,
    CATEGORY_LABELS,
    classify_deal_category,
    leave_for_others,
    take_for_all,
    is_second_hand,
    is_single_card,
    is_unsealed_lego,
)
from app.services import ebay_uk
from app.services.notifier import send_deal_notifications
from app.services.ai_budget import AIBudgetExceeded, NoSalesFound
from app.services.blocked_log import BlockedLog
from app.services.alert_speed import AlertSpeed, parse_posted, seconds_left, still_buyable
from app.services.alert_tier import HIGH, alert_tier
from app.services.card_box import box_min_roi
from app.services.fast_price import read_plain_post
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED, is_strict
from app.services.gems import is_gem
from app.services.lanes import NO_EDGE, UNSAID
from app.services.new_release import NO_ANSWER
from app.services.mutes import is_muted, users_who_muted
from app.services.monitor_embed import first_shop_url, honest_retailer, is_shop_url, read_monitor_post, retailer_name
from app.services.product_memory import REPEAT_DRAW, post_title
from app.services.lego import names_lego_set, number_in_post
from app.services.raffles import LONDON, SALES_SAY_NO, _shop_page, _told_name, invitation_told, parse_closes_at, preorder_note, profit_range
from app.services.valuation import judge_deal
from app.services.payouts import FeeConfig as _FeeConfig, compute_payout_matrix as _compute_payout_matrix
from app.services.research import MarketResearchEngine, calculate_uk_roi

from app.services.prefilter import is_bulky
from app.services.sales_speed import Known
from app.services.stock_words import says_none_left

logger = logging.getLogger("resell-intel.worker")



def _new_settings_row(env_settings: Settings, user_id: int | None) -> AppSettings:
    return AppSettings(
        user_id=user_id,
        min_roi_pct=env_settings.default_min_roi_pct,
        min_net_profit_gbp=env_settings.default_min_net_profit_gbp,
        platform_fee_pct=env_settings.default_platform_fee_pct,
        default_shipping_gbp=env_settings.default_shipping_gbp,
        ignored_channels=env_settings.default_ignored_channels,
        notify_high_roi=True,
        notify_categories="",
        ebay_business_fee_pct=env_settings.default_ebay_business_fee_pct,
        ebay_business_order_fee_gbp=env_settings.default_ebay_business_order_fee_gbp,
        ebay_regulatory_fee_pct=env_settings.default_ebay_regulatory_fee_pct,
        stockx_fee_pct=env_settings.default_stockx_fee_pct,
        stockx_processing_pct=env_settings.default_stockx_processing_pct,
        stockx_shipping_gbp=env_settings.default_stockx_shipping_gbp,
        default_cashback_pct=0.0,
        notify_min_tier="watchlist",
        notify_fast_sellers_only=False,
        sniper_min_profit_gbp=30.0,
        sniper_min_roi_pct=35.0,
        sniper_min_sold_30d=10,
        sniper_require_high_confidence=True,
        packaging_gbp=0.0,
        min_roi_box_pct=env_settings.default_min_roi_box_pct,
    )


def get_admin_user_id(db: Session) -> int | None:
    return db.execute(
        select(User.id).where(User.is_admin.is_(True)).order_by(User.id.asc()).limit(1)
    ).scalar_one_or_none()


def get_or_create_runtime_settings(db: Session, env_settings: Settings, user_id: int | None = None) -> AppSettings:
    """Return a user's AppSettings (creating defaults). With no user_id, returns the admin's (global feed) settings."""
    if user_id is None:
        user_id = get_admin_user_id(db)
    row = None
    if user_id is not None:
        row = db.execute(select(AppSettings).where(AppSettings.user_id == user_id)).scalar_one_or_none()
    else:
        row = db.execute(
            select(AppSettings).where(AppSettings.user_id.is_(None)).order_by(AppSettings.id.asc()).limit(1)
        ).scalar_one_or_none()
    if row is None:
        row = _new_settings_row(env_settings, user_id)
        if user_id is not None:
            admin_row = db.execute(
                select(AppSettings).join(User, User.id == AppSettings.user_id).where(User.is_admin.is_(True))
                .order_by(User.id.asc()).limit(1)
            ).scalar_one_or_none()
            if admin_row is not None:
                # New users inherit the global ignored-channel list for display only
                row.ignored_channels = admin_row.ignored_channels
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def raise_profit_bar_once(db: Session, env_settings: Settings) -> AppSettings:
    """One-off: lift the shared feed's old £15 default profit bar to the new default (£30).

    Only touches the value while it is still exactly the old default, and only once (a marker file next to
    version.json), so a bar the admin sets later is never overwritten.
    """
    row = get_or_create_runtime_settings(db, env_settings)
    marker = Path(env_settings.version_file_path).with_name(".profit-bar-raised")
    try:
        if marker.exists() or env_settings.default_min_net_profit_gbp <= 15.0:
            return row
        if row.min_net_profit_gbp == 15.0:
            row.min_net_profit_gbp = env_settings.default_min_net_profit_gbp
            db.commit()
            logger.info("Shared feed profit bar raised to £%.2f", row.min_net_profit_gbp)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not record the profit-bar change: %s", exc)
    return row


def snapshot_settings(row: AppSettings) -> AppSettings:
    """Detached copy so long-running async research never holds a DB session."""
    cols = [c.key for c in AppSettings.__table__.columns]
    return AppSettings(**{k: getattr(row, k) for k in cols})


def should_notify_deal(deal: Deal, runtime_settings: AppSettings) -> tuple[bool, str]:
    """Determine if a deal triggers an instant push alert based on a user's notification preferences."""
    if not getattr(deal, "qualified", True):
        return False, ""  # disqualified (red) deals never alert, whatever the category toggles say
    if getattr(runtime_settings, "notify_fast_sellers_only", False):
        from app.services.sales_speed import speed_of

        speed = speed_of(deal)
        if speed is not None and speed["rating"] == "slow":
            return False, ""
    best_net = deal.best_exit_net_gbp if deal.best_exit_net_gbp is not None else deal.net_profit_gbp
    min_net = runtime_settings.min_net_profit_gbp if runtime_settings.min_net_profit_gbp is not None else 15.0
    if getattr(deal, "is_gem", False) and (best_net or 0) >= min_net:
        # Gems go out even when this user's category/high-ROI toggles would mute them
        return True, "💎 Gem"
    if runtime_settings.notify_high_roi:
        best_net = deal.best_exit_net_gbp if deal.best_exit_net_gbp is not None else deal.net_profit_gbp
        best_roi = deal.best_exit_roi_pct if deal.best_exit_roi_pct is not None else deal.net_roi_pct
        min_net = runtime_settings.min_net_profit_gbp if runtime_settings.min_net_profit_gbp is not None else 15.0
        min_roi = box_min_roi(runtime_settings, deal.title or "") if runtime_settings.min_roi_pct is not None else 25.0
        passes_user_gate = (
            (deal.buy_price_gbp or 0) > 0
            and (deal.avg_sold_price_gbp or 0) > 0
            and (best_net or 0) >= min_net
            and (best_roi or 0) >= min_roi
        )
        # Each user's own ROI/profit gate, evaluated on the best exit platform's net (not the global qualified flag)
        if passes_user_gate:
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


def is_unsealed_lego_extract(extracted) -> bool:
    """The AI's reading of a lead says it's used/opened/loose LEGO (only sealed LEGO is tracked)."""
    parts = [getattr(extracted, "title", "") or ""]
    parts += [f"{i.name} {i.condition}" for i in (getattr(extracted, "items", None) or [])]
    return is_unsealed_lego(" ".join(parts))


_USED_CONDITION = re.compile(r"^\s*(?:very\s+)?good\b|\bfair\b|\bsatisfactory\b|\bacceptable\b|\blike\s+new\b",
                             re.IGNORECASE)


def is_second_hand_extract(extracted) -> bool:
    """The AI's reading says it's a second-hand listing (Vinted/Depop link, used/pre-owned/refurbished condition)."""
    if extracted is None:
        return False
    items = getattr(extracted, "items", None) or []
    text = " ".join([getattr(extracted, "title", "") or ""] + [f"{i.name} {i.condition}" for i in items])
    if is_second_hand(text, [getattr(extracted, "buy_url", "") or ""]):
        return True
    return any(_USED_CONDITION.search(i.condition or "") for i in items)


def is_single_card_extract(extracted) -> bool:
    """The AI's reading is a single/graded trading card (sealed TCG product is fine)."""
    if extracted is None:
        return False
    items = getattr(extracted, "items", None) or []
    text = " ".join([getattr(extracted, "title", "") or ""] + [f"{i.name or ''} {i.condition or ''}" for i in items])
    return is_single_card(text, [getattr(extracted, "buy_url", "") or ""])


def apply_monitor_post(analysis, lead_text: str, lead_urls: list[str], runtime) -> bool:
    """Make Buy Now a real shop page at the post's price. False when the post has nothing to buy (eBay/Vinted only).

    Monitors put the product page in the embed's URL: field and the price in Price:. The AI sometimes picks an eBay
    listing or "eBay Solds" helper link as where to buy and quotes the retail price against it.
    """
    extracted = analysis.extracted
    post = read_monitor_post(lead_text, lead_urls)
    shop = (post.product_url if post else "") or first_shop_url(lead_text, lead_urls)
    if not is_shop_url(extracted.buy_url or ""):
        if shop:
            extracted.buy_url = shop
            extracted.retailer = (post.retailer if post and post.retailer else "") or retailer_name(shop)
        elif extracted.buy_url:
            return False  # only an eBay/Vinted listing: price data, not a buy (no link at all = in-store, kept)
    if post and post.price and analysis.roi.buy_price_gbp and \
            abs(post.price - analysis.roi.buy_price_gbp) > 0.10 * post.price:
        from app.services.postage import with_postage

        runtime = with_postage(runtime, getattr(extracted, "title", ""), post.price, getattr(extracted, "category", ""))
        roi = calculate_uk_roi(
            buy_price_gbp=post.price, avg_sold_price_gbp=analysis.roi.avg_sold_price_gbp,
            fee_pct=runtime.platform_fee_pct, shipping_gbp=runtime.default_shipping_gbp,
            min_roi_pct=runtime.min_roi_pct, min_net_profit_gbp=runtime.min_net_profit_gbp,
            cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0,
        )
        analysis.roi = roi
        analysis.payout = _compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp,
                                                 _FeeConfig.from_settings(runtime), cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0)
    return True


def build_deal_from_analysis(analysis, *, lead_meta: dict, owner_user_id: int | None = None) -> Deal:
    extracted, research, roi = analysis.extracted, analysis.research, analysis.roi
    category, source_platform = classify_deal_category(
        lead_meta.get("channel_name", ""),
        title=extracted.title,
        buy_url=extracted.buy_url,
        llm_category=extracted.category,
    )
    best = analysis.payout.best
    deal = Deal(
        owner_user_id=owner_user_id,
        guild_name=lead_meta.get("guild_name", ""),
        channel_name=lead_meta.get("channel_name", ""),
        channel_id=lead_meta.get("channel_id", ""),
        raw_text=lead_meta.get("raw_text", ""),
        posted_at=lead_meta.get("posted_at"),
        category=category,
        source_platform=source_platform,
        title=extracted.title[:300],
        brand=extracted.brand[:120],
        sku=extracted.sku[:120],
        retailer=honest_retailer(extracted.retailer, extracted.buy_url)[:160],
        buy_url=extracted.buy_url,
        buy_price_gbp=roi.buy_price_gbp,
        stock_urgency=extracted.stock_urgency[:64],
        avg_sold_price_gbp=roi.avg_sold_price_gbp,
        fee_pct_used=roi.fee_pct,
        fee_amount_gbp=roi.fee_amount_gbp,
        shipping_gbp=roi.shipping_gbp,
        net_profit_gbp=roi.net_profit_gbp,
        net_roi_pct=roi.net_roi_pct,
        cashback_gbp=getattr(roi, "cashback_gbp", 0.0) or 0.0,
        qualified=roi.qualified,
        disqualification_reason=roi.disqualification_reason,
        value_driver=research.value_driver,
        sell_through_velocity=research.sell_through_velocity,
        risk_liquidity_notes=research.risk_liquidity_notes,
        retail_availability=research.retail_availability,
        model_used=research.model_used[:120],
        sources_json=json.dumps(research.sources),
        payout_matrix_json=json.dumps(analysis.payout.rows_as_dicts()),
        best_exit_platform=best.platform if best else "",
        best_exit_net_gbp=best.net_profit_gbp if best else None,
        best_exit_roi_pct=best.roi_pct if best else None,
        active_listings_count=analysis.saturation.active_count,
        sold_90d_count=analysis.saturation.sold_90d_count,
        saturation_label=analysis.saturation.label,
        sold_30d_count=research.sold_30d_count,
        saturation_source=analysis.saturation.source,
        image_url=(extracted.image_url or "")[:2000],
        identified_from_image=bool(extracted.used_image),
        price_basis=research.price_basis[:16],
        price_basis_note=research.price_basis_note,
        search_query=(extracted.search_query or "")[:200],
        comps_rejected=research.comps_rejected,
        bundle_items_json=json.dumps([
            {
                "name": i.name, "brand": i.brand, "identifier": i.identifier, "quantity": i.quantity,
                "condition": i.condition, "search_query": i.search_query, "est_price_gbp": i.est_price_gbp,
                "price_source": i.price_source, "subtotal_gbp": i.subtotal_gbp,
                "verified_sales": sum(1 for c in i.comps if c.url and "/itm/" in c.url),
            }
            for i in research.bundle_items
        ]),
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
                image_url=comp.image_url,
            )
        )
    if research.price_confidence:  # worked out from all its sales, of which only some are kept with the deal
        for name in ("value_low_gbp", "value_market_gbp", "value_high_gbp", "comps_used", "price_confidence", "confidence_score",
                     "confidence_note"):
            setattr(deal, name, getattr(research, name))
    else:
        judge_deal(deal)
    deal.is_gem = is_gem(deal)
    return deal


# Columns a re-run may overwrite; ids, ownership, Discord source, workflow and link-check state are kept
_REANALYZE_KEEP = {"live_market_json", "vinted_price_gbp", "before_move_json", 
    "id", "owner_user_id", "guild_name", "channel_name", "channel_id", "raw_text", "ingested_at", "posted_at", "status",
    "actual_buy_gbp", "actual_sell_gbp", "realized_profit_gbp", "notified_at",
    "link_status", "link_status_detail", "link_checked_at", "link_dead_since", "link_dead_strikes", "link_unknown_streak", "page_answer_json",
    "also_at_json", "price_signal", "seen_in", "cart_url",
}


def lead_from_deal(deal: Deal) -> NormalizedLead:
    """Rebuild the lead a stored deal came from, so research can be run again with today's pipeline."""
    urls = [deal.buy_url] if deal.buy_url else []
    return NormalizedLead(
        guild_name=deal.guild_name, channel_name=deal.channel_name, channel_id=deal.channel_id,
        timestamp=(deal.ingested_at or datetime.now(timezone.utc)).isoformat(),
        unified_text=deal.raw_text or deal.title, urls=urls, canonical_url=urls[0] if urls else None,
        dedup_hash=f"reanalyze-{deal.id}", item_fingerprint=f"reanalyze:{deal.id}",
        image_urls=[deal.image_url] if deal.image_url else [],
    )


async def reanalyze_deal(
    research_engine: MarketResearchEngine,
    session_factory: sessionmaker[Session],
    env_settings: Settings,
    deal_id: str,
) -> tuple[bool, str]:
    """Run research again for one deal and update the row in place (same id, so user state & ledger stay linked)."""
    with session_factory() as db:
        deal = db.get(Deal, deal_id)
        if deal is None:
            return False, "Deal not found."
        lead = lead_from_deal(deal)
        meta = {"guild_name": deal.guild_name, "channel_name": deal.channel_name, "channel_id": deal.channel_id,
                "raw_text": deal.raw_text}
        owner_user_id = deal.owner_user_id
        runtime = snapshot_settings(get_or_create_runtime_settings(db, env_settings, owner_user_id))

    try:
        analysis = await research_engine.analyze_lead(lead, runtime)
    except NoSalesFound as exc:
        return False, f"{exc.why[0].upper()}{exc.why[1:]}, so nothing was changed."
    if analysis is None:
        return False, "Research couldn't identify a priced product from this listing any more."

    fresh = build_deal_from_analysis(analysis, lead_meta=meta, owner_user_id=owner_user_id)
    with session_factory() as db:
        deal = db.get(Deal, deal_id)
        if deal is None:
            return False, "Deal was deleted while re-analysing."
        old_image = deal.image_url
        for column in Deal.__table__.columns:
            if column.key not in _REANALYZE_KEEP:
                setattr(deal, column.key, getattr(fresh, column.key))
        if not deal.image_url:
            deal.image_url = old_image  # Discord photo links expire; keep the one we had
        deal.comps.clear()
        for comp in fresh.comps:
            deal.comps.append(SoldComp(marketplace=comp.marketplace, sold_date=comp.sold_date, condition=comp.condition,
                                       price_gbp=comp.price_gbp, title=comp.title, url=comp.url, image_url=comp.image_url))
        db.commit()
    logger.info("Re-analysed deal %s: sold £%.2f, net £%.2f (%.1f%% ROI)", deal_id, fresh.avg_sold_price_gbp,
                fresh.net_profit_gbp, fresh.net_roi_pct)
    return True, f"Re-analysed: sold value £{fresh.avg_sold_price_gbp:.2f}, net £{fresh.net_profit_gbp:.2f} ({fresh.net_roi_pct:.1f}% ROI)."


# Deals answered from memory: say why they matter in the push title (they sell out in minutes)
HOT_REASONS = {"Restock": "🔥 Winner back in stock", "Hot list": "🔭 Radar product in stock"}


async def dispatch_user_notifications(
    deal: Deal,
    env_settings: Settings,
    session_factory: sessionmaker[Session],
    *,
    only_user_id: int | None = None,
    market=None,
    already_told=None,
) -> bool:
    """Evaluate each user's alert preferences and send FCM + ntfy to matching users. Returns True if any sent."""
    with session_factory() as db:
        users = db.execute(select(User).order_by(User.id.asc())).scalars().all()
        targets: list[tuple[User, AppSettings, str]] = []
        try:
            muted = users_who_muted(db, deal)
            db.commit()
        except Exception:  # better one alert too many than none at all
            logger.exception("Could not read the muted products")
            db.rollback()
            muted = set()
        for user in users:
            if user.id in muted:
                continue
            if only_user_id is not None and user.id != only_user_id:
                continue
            if deal.owner_user_id is not None and deal.owner_user_id != user.id:
                continue
            user_settings = snapshot_settings(get_or_create_runtime_settings(db, env_settings, user.id))
            notify_now, reason = should_notify_deal(deal, user_settings)
            if notify_now and reason == "High ROI Flip":
                reason = HOT_REASONS.get(deal.stock_urgency or "", reason)
            min_tier = (getattr(user_settings, "notify_min_tier", "") or "").lower()
            if notify_now and min_tier == HIGH and alert_tier(deal).name != HIGH:
                notify_now = False  # this user only wants HIGH PRIORITY alerts
            if notify_now and min_tier == "sniper":
                from app.services.alert_tier import is_sniper

                if not is_sniper(deal, user_settings):
                    notify_now = False  # this user only wants SNIPER Instant-Buy alerts
            if notify_now and already_told is not None and already_told(user.id, deal.title, deal.buy_url or "", deal.buy_price_gbp):
                notify_now = False  # an auto-watchlist alert for this deal, profit included, went out moments ago
            if notify_now:
                targets.append((user, user_settings, reason))

    late = market  # the market check still to do once the alerts are out
    if targets:
        # The stock check and the market check run side by side, in whatever is left of the 10 seconds
        left = seconds_left(deal)
        look = None
        if market is not None and left >= 1.0:
            look, late = asyncio.create_task(market.look(deal, min(left, 3.0))), None
        if not await still_buyable(deal, env_settings, session_factory, timeout=min(4.0, max(left, 1.5))):
            if look is not None:
                look.cancel()
            return False  # the shop has already sold out: no buzz for something that cannot be bought
        if look is not None:
            deal = market.apply(deal, await look)
            if alert_tier(deal).name != HIGH:  # the last look found it sells slowly
                targets = [t for t in targets if (getattr(t[1], "notify_min_tier", "") or "") != HIGH]
            from app.services.alert_tier import is_sniper

            targets = [t for t in targets if (getattr(t[1], "notify_min_tier", "") or "").lower() != "sniper" or is_sniper(deal, t[1])]

    # Auto-pin Sniper Tier hits for 72h second-wave restock alerts (zero extra CompsAPI spend)
    try:
        from app.services.alert_tier import is_sniper
        from app.services.restock_pins import pin_deal

        for user, user_settings, _reason in targets:
            if is_sniper(deal, user_settings):
                pin_deal(session_factory, deal.id, user.id, auto=True)
    except Exception:
        logger.debug("Auto-pinning Sniper hit failed for deal %s", deal.id, exc_info=True)

    results = await asyncio.gather(*(send_deal_notifications(
        deal, env_settings, session_factory=session_factory, alert_reason=reason, user=user, user_settings=user_settings,
    ) for user, user_settings, reason in targets), return_exceptions=True)
    if late is not None:
        await late.enrich(deal)
    for failed in (r for r in results if isinstance(r, BaseException)):
        logger.error("Sending an alert failed: %s", type(failed).__name__)
    return any(any(r.values()) for r in results if isinstance(r, dict))


_SECRETISH = re.compile(r"(key|token|secret|authorization)[=:]\s*\S+", re.I)


def _safe_error(exc: Exception) -> str:
    """Error class + short message for /health, with anything key-like masked."""
    text = _SECRETISH.sub(r"\1=***", str(exc))
    text = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "***", text)
    return f"{exc.__class__.__name__}: {text[:160]}"


RETRY_SECONDS = 30.0  # a failed eBay lookup gets one more go this soon, not at the hourly check
# No eBay price, for a reason that says nothing against the offer: a very deep cut is told without one (services/price_cuts.py)
UNPRICED = {OVER_CAP, RESERVED, "not_priced_too_cheap", "not_priced_no_ebay", "not_priced_odd_prices", "not_priced_unclear_post"}


class ChannelActivity:
    """Per-channel counts: in memory since the last restart, and per UTC day in the database (kept 30 days) so a
    quiet channel can be told apart from one whose posts we filter out."""

    FLUSH_SECONDS = 60.0

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self.names: dict[str, str] = {}
        self.counts: dict[str, Counter] = {}
        self.session_factory = session_factory
        self._pending: dict[str, Counter] = {}
        self._last_flush = time.monotonic()
        self.missed_prices: dict[str, list[list[str]]] = {}  # channel key -> price lines we could not read (since restart)
        self.last_left_out: dict[str, dict] = {}  # channel key -> the most recent post we left out (since restart)

    def record(self, channel_id: str, channel_name: str, what: str) -> None:
        key = str(channel_id or channel_name or "?")[:32]
        if key not in self.counts and len(self.counts) >= 2000:
            return  # bounded memory
        self.names[key] = (channel_name or "")[:80]
        self.counts.setdefault(key, Counter())[what] += 1
        if self.session_factory is not None:
            self._pending.setdefault(key, Counter())[what[:40]] += 1
            if time.monotonic() - self._last_flush >= self.FLUSH_SECONDS:
                self.flush()

    def note_left_out(self, channel_id: str, channel_name: str, reason: str, title: str, why: str = "") -> None:
        """Remember the latest left-out post per channel, so "why wasn't I told about X" can be answered."""
        key = str(channel_id or channel_name or "?")[:32]
        if key in self.last_left_out or len(self.last_left_out) < 2000:
            self.last_left_out[key] = {"reason": reason[:40], "title": (title or "")[:140], "why": why[:80],
                                       "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def note_price(self, channel_id: str, channel_name: str, text: str, urls: list[str]) -> None:
        """Could we read this post's price? Counted per channel, with how the unread ones write it."""
        found = read_monitor_post(text, urls)
        if (found and found.price) or read_plain_post(text, urls):
            self.record(channel_id, channel_name, "price_read")
            return
        if not PRICE_SIGNAL_REGEX.search(text):
            self.record(channel_id, channel_name, "price_not_in_post")
            return
        self.record(channel_id, channel_name, "price_missed")
        lines = [re.sub(r"https?://\S+|<[@#][^>]*>", "…", line).strip()[:120] for line in text.splitlines()
                 if PRICE_SIGNAL_REGEX.search(re.sub(r"https?://\S+", "", line))][:4]
        key = str(channel_id or channel_name or "?")[:32]
        kept = self.missed_prices.setdefault(key, []) if len(self.missed_prices) < 500 else []
        if lines and lines not in kept:
            kept.append(lines)
            del kept[:-4]

    def flush(self) -> None:
        """Add the counts gathered since the last flush to today's rows. Never raises."""
        self._last_flush = time.monotonic()
        pending, self._pending = self._pending, {}
        if not pending or self.session_factory is None:
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            with self.session_factory() as db:
                for key, counter in pending.items():
                    row = db.get(ChannelDay, (day, key))
                    if row is None:
                        row = ChannelDay(day=day, channel_key=key, counts_json="{}")
                        db.add(row)
                    row.name = self.names.get(key, "")[:120]
                    merged = Counter(json.loads(row.counts_json or "{}"))
                    merged.update(counter)
                    row.counts_json = json.dumps(dict(merged))
                cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
                db.execute(delete(ChannelDay).where(ChannelDay.day < cutoff))
                db.commit()
        except Exception as exc:
            logger.debug("Could not save channel activity: %s", exc)

    def history(self, days: int = 7) -> dict[str, Counter]:
        """{channel key: counts} over the last ``days`` days (including what is not flushed yet)."""
        self.flush()
        out: dict[str, Counter] = {}
        if self.session_factory is None:
            return out
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(days, 1) - 1)).strftime("%Y-%m-%d")
        try:
            with self.session_factory() as db:
                for row in db.execute(select(ChannelDay).where(ChannelDay.day >= cutoff)).scalars():
                    out.setdefault(row.channel_key, Counter()).update(json.loads(row.counts_json or "{}"))
        except Exception as exc:
            logger.debug("Could not read channel activity: %s", exc)
        return out

    def top(self, limit: int = 25) -> list[dict]:
        rows = [
            {"id": k, "name": self.names.get(k, ""), "received": c["received"], "queued": c["queued"], "deals": c["deals"]}
            for k, c in self.counts.items()
        ]
        rows.sort(key=lambda r: (r["deals"], r["queued"], r["received"]), reverse=True)
        return rows[:limit]

    def busiest(self, limit: int = 25) -> list[dict]:
        rows = self.top(limit=len(self.counts))
        rows.sort(key=lambda r: r["received"], reverse=True)
        return rows[:limit]


def pipeline_status(pool: "DealWorkerPool") -> dict:
    return {**dict(pool.stats), "last_deal_at": pool.last_deal_at or None,
            "last_error": pool.last_error or None, "last_error_at": pool.last_error_at or None}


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
        self.speed = AlertSpeed(session_factory)
        from app.services.fast_price import FastPrice

        self.fast_price = FastPrice(settings)
        self.ask_estimator = None  # AskEstimator, set in main.py
        self.search_log = None  # SearchLog, set in main.py
        self.settings = settings
        self.research_engine = research_engine
        self.concurrency = max(1, concurrency)
        # LIFO guarantees brand-new Discord drops jump straight to the front instead of waiting behind older spikes
        self.queue: asyncio.LifoQueue[NormalizedLead] = asyncio.LifoQueue(maxsize=1000)
        self._tasks: list[asyncio.Task] = []
        self._draw_pages: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._one_cut = asyncio.Lock()  # one big price cut at a time (process_lead)
        self._running = False
        # Since boot: ingest outcomes + analysis results, shown on /health (no log access needed)
        self.stats: Counter = Counter()
        self.channels = ChannelActivity(session_factory)
        self.blocked = BlockedLog(session_factory)
        self.last_error: str = ""
        self.last_error_at: str = ""
        self.last_deal_at: str = ""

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
            # Drop the OLDEST backlog item to make room for the newest drop. LifoQueue.get_nowait() would pop the
            # newest item, so remove index 0 of the underlying list directly and balance the unfinished-task count.
            try:
                dropped = self.queue._queue.pop(0)  # type: ignore[attr-defined]
                self.queue.task_done()
                logger.warning("Queue full; dropped oldest backlog lead from #%s", getattr(dropped, "channel_name", "?"))
                self.queue.put_nowait(lead)
                return True
            except Exception:
                logger.error("Deal worker queue is full; dropping lead from #%s", lead.channel_name)
                return False

    async def process_lead(self, lead: NormalizedLead) -> Deal | None:
        """Analyze one lead, persist Deal + SoldComps, then dispatch per-user instant alerts."""
        deal = None
        try:
            cuts = getattr(self, "price_cuts", None)
            lead.big_cut = cuts is not None and lead.kind == "deal" and not self.settings.deal_ai_enabled and cuts.worth_a_look(lead)
            if lead.big_cut:
                async with self._one_cut:  # two channels post one offer in the same second: the second one waits, and finds what the first one found
                    lead.big_cut = cuts.worth_a_look(lead)  # (not when it was told meanwhile)
                    deal = await self._process_lead(lead)
            else:
                deal = await self._process_lead(lead)
            return deal
        finally:
            if self.search_log is not None:  # what its searches bought, noted once the alert is out
                guard = self.fast_price.guard
                self.search_log.add_lead(lead, deal, guard.is_favoured if guard is not None else None)

    async def _process_lead(self, lead: NormalizedLead) -> Deal | None:
        with self.session_factory() as db:
            settings_snapshot = snapshot_settings(get_or_create_runtime_settings(db, self.settings))

        if names_lego_set(lead.unified_text) and not number_in_post(lead.unified_text, list(lead.urls or [])) and not lead.image_urls:
            # sets share names (two Daily Bugles: £70 and £425), so without its number there is no price and no alert
            self.stats["lego_without_set_number"] += 1
            self.blocked.add(lead.channel_name, "lego_no_set_number", post_title(lead.unified_text), lead.unified_text)
            lead.no_profit = True
            return None
        memory = getattr(self, "product_memory", None)
        known = memory.handle(lead, settings_snapshot) if memory is not None else None
        if known is not None:  # checked recently: no AI call
            self.stats[f"memory_{known.action}"] += 1
            if known.deal is None:
                lead.no_profit = True
                if known.known is not None:
                    await self._tell_price_cut(lead, known.known)
                return None
            with self.session_factory() as db:
                self._settle(db, lead)
                db.commit()
            return await self._announce(known.deal)

        analysis = await self.fast_price.price(lead, settings_snapshot, self.speed)  # eBay sales only, no AI
        if analysis is None and not lead.no_profit and lead.too_few_sales and self.ask_estimator is not None:
            analysis = self.ask_estimator.price(lead, settings_snapshot)  # what the other shops ask, labelled as such
            self.stats["priced_from_shops"] += int(analysis is not None)
        if analysis is None and not self.settings.deal_ai_enabled:
            if lead.lookup_failed and not lead.retried:
                again = lead.model_copy(update={"retried": True, "lookup_failed": False, "searches": 0, "cut_search": False})
                asyncio.get_running_loop().call_later(RETRY_SECONDS, self.enqueue_nowait, again)
                self.stats["lookup_retried"] += 1
            elif not lead.no_profit:
                ours = is_strict(lead.channel_name)  # a shop watcher's listing: nobody needs to look at it by hand
                again_later = ours and (lead.lookup_failed or lead.not_priced in (OVER_CAP, RESERVED))
                if again_later:
                    self._put_back(lead)
                elif lead.not_priced in (OVER_CAP, RESERVED, NO_EDGE, UNSAID):
                    with self.session_factory() as db:
                        leave_for_others(db, lead)  # a proven channel may still search for the same offer, or a post that says more about it
                heads_up, told = getattr(self, "new_release", None), ""
                if heads_up is not None and not ours and lead.kind == "deal" and (lead.not_priced in NO_ANSWER or lead.unsettled):
                    told = await heads_up.consider(lead)
                    self.stats["new_release_told"] += bool(told)
                if not told and not again_later and (lead.not_priced in UNPRICED or lead.too_few_sales or lead.seen_sales
                                                      or lead.big_cut and not ours and not lead.searched and lead.not_priced in (UNSAID, NO_EDGE)):  # (a perfume that does not say its size)
                    told = await self._tell_price_cut(lead)  # no search was left for it, or eBay did not settle it
                if lead.not_priced and (told or lead.not_priced != "not_priced_too_cheap" and not ours):
                    self.blocked.add(lead.channel_name, lead.not_priced, post_title(lead.unified_text), lead.unified_text,
                                     f"told the user, {told}" if told else
                                     f"searched: {lead.sold_query or lead.searched}" if lead.sold_query or lead.searched else "")
                if (lead.not_priced != DEAD_END or lead.far_below) and not ours:  # the hourly check had it the first time, at another price
                    self._leave_for_claude(lead)  # no AI: Claude's hourly check gets the few eBay can't settle
            elif lead.seen_sales:
                await self._tell_price_cut(lead)  # what it sold for leaves less than the bar: £9 each may still do
            return None
        if analysis is None:
            started = time.monotonic()
            try:
                analysis = await self.research_engine.analyze_lead(lead, settings_snapshot)
            except NoSalesFound:  # as without the AI
                self._leave_for_claude(lead)
            self.speed.record_stage("ai_check", time.monotonic() - started)
        if analysis is None:
            return None
        if is_unsealed_lego_extract(getattr(analysis, "extracted", None)):
            self.stats["unsealed_lego"] += 1
            return None
        from app.services.local_marketplace import is_birmingham_fb_marketplace

        if is_second_hand_extract(getattr(analysis, "extracted", None)) and not is_birmingham_fb_marketplace(
            lead.channel_name, lead.unified_text, list(lead.urls or [])
        ):
            self.stats["second_hand"] += 1  # brand-new stock only (except Birmingham FB Marketplace)
            return None
        if is_bulky(getattr(getattr(analysis, "extracted", None), "title", "") or ""):
            self.stats["bulky"] += 1  # small, easily posted items only
            return None
        if is_single_card_extract(getattr(analysis, "extracted", None)):
            self.stats["single_card"] += 1  # no single Pokémon/TCG cards (sealed is fine)
            return None
        if not apply_monitor_post(analysis, lead.unified_text, list(lead.urls or []), settings_snapshot):
            self.stats["no_buy_link"] += 1  # only an eBay/Vinted listing: nothing to buy at this price
            return None

        deal = build_deal_from_analysis(
            analysis,
            lead_meta={
                "guild_name": lead.guild_name,
                "channel_name": lead.channel_name,
                "channel_id": lead.channel_id,
                "raw_text": lead.unified_text,
                "posted_at": parse_posted(lead.timestamp),
            },
        )
        deal.price_signal = (getattr(lead, "price_signal", "") or "")[:160]
        with self.session_factory() as db:
            db.add(deal)
            self._settle(db, lead)
            db.commit()
            db.refresh(deal)
            _ = deal.comps  # eager-load before detaching
        deal.cut_search = lead.cut_search  # not a column: its last look (market_check.py) is counted where its search was

        logger.info(
            "Analyzed deal %s [%s/%s] (%s) | Buy £%.2f -> Sold £%.2f | Net £%.2f (%.1f%% ROI) | Best %s £%s | %s | Qualified=%s",
            deal.id,
            deal.category,
            deal.source_platform,
            deal.title[:45],
            deal.buy_price_gbp,
            deal.avg_sold_price_gbp,
            deal.net_profit_gbp,
            deal.net_roi_pct,
            deal.best_exit_platform,
            deal.best_exit_net_gbp,
            deal.saturation_label or "saturation n/a",
            deal.qualified,
        )

        deal = await self._announce(deal)
        if not deal.qualified and not deal.notified_at:
            await self._tell_price_cut(lead, Known.of(deal))
        return deal

    async def _tell_price_cut(self, lead: NormalizedLead, known: Known | None = None) -> str:
        """£9 on an £8 mug is under the profit bar, and still wanted: one can buy ten of them (services/price_cuts.py)."""
        cuts = getattr(self, "price_cuts", None)
        if cuts is None or lead.kind != "deal" or known is not None and known.sold_for <= 0:
            return ""
        told = await cuts.consider(lead, known)
        self.stats["price_cut_told"] += bool(told)
        return told

    @staticmethod
    def _settle(db: Session, lead: NormalizedLead) -> None:
        """The offer has its price. From a channel that could not search for it, it may still wait for the hourly check: one alert
        is enough."""
        db.execute(update(BacklogLead).where(BacklogLead.status == "pending", BacklogLead.dedup_hash.in_([lead.dedup_hash, *lead.extra_hashes]))
                   .values(status="skipped", resolved_at=datetime.now(timezone.utc), note="priced since"))
        take_for_all(db, lead)

    def _put_back(self, lead: NormalizedLead) -> None:
        """A shop's listing that never got its search goes back in the shop watchers' queue."""
        for watcher in (getattr(self, "shop_watch", None), getattr(self, "merchant_feeds", None)):
            if watcher is not None and watcher.put_back(list(lead.urls or [])):
                return

    def _checked(self, lead: NormalizedLead) -> None:
        """Tell the shop watchers their listing had its check, unless its search failed and is about to be tried again."""
        for watcher in (getattr(self, "shop_watch", None), getattr(self, "merchant_feeds", None)):
            if watcher is not None and is_strict(lead.channel_name) and (lead.retried or not lead.lookup_failed):
                watcher.finished(list(lead.urls or []))

    def _leave_for_claude(self, lead: NormalizedLead) -> None:
        backlog = getattr(self, "backlog", None)
        if backlog is None or lead.kind == "draw":  # the raffle scanner keeps that post, and the hourly check would tell it as an ordinary deal
            return
        from app.services.free_screen import parse_price, search_phrase

        post = read_monitor_post(lead.unified_text, list(lead.urls or []))  # it knows which is the new price in "£189.99 → £115.00"
        buy, query = post and post.price or parse_price(lead.unified_text), search_phrase(lead.unified_text)
        if buy and buy >= self.settings.backlog_unscreened_min_buy_gbp and len(query) >= 6 \
                and backlog.offer(lead, buy_price=buy, query=query, est_profit=None):
            self.stats["left_for_claude"] += 1

    def tidy_waiting(self) -> None:
        """At a start: clear waiting posts that today's rules would not have kept. It spends no searches. (Until 23 Dec every
        start also priced up to 60 waiting posts again, so a day with several updates used its searches on old posts.)"""
        backlog = getattr(self, "backlog", None)
        if backlog is not None and not self.settings.deal_ai_enabled:
            self.stats["recheck_cleared"] += backlog.tidy()

    async def _announce(self, deal: Deal) -> Deal:
        # Row is committed (dashboard already shows it) before any push goes out
        started = time.monotonic()
        watchlist, auto_watch = getattr(self, "watchlist", None), getattr(self, "auto_watch", None)
        sent = await dispatch_user_notifications(deal, self.settings, self.session_factory, market=getattr(self, "market_check", None),
                                                 already_told=watchlist.already_told if watchlist is not None else None)
        if auto_watch is not None:
            auto_watch.consider(deal.id)  # after the alert, which is also when its sales were last counted
        if sent:
            self.speed.record_stage("checks_and_send", time.monotonic() - started)
            with self.session_factory() as db:
                stored = db.get(Deal, deal.id)
                if stored is not None:
                    stored.notified_at = datetime.now(timezone.utc)
                    db.commit()
                    deal.notified_at = stored.notified_at
        return deal

    def _page_lock(self, lead: NormalizedLead) -> asyncio.Lock:
        """One draw or invitation at a time for each page of a shop."""
        return self._draw_pages.setdefault(_shop_page(lead.canonical_url), asyncio.Lock()) if lead.canonical_url else asyncio.Lock()

    async def _raffle(self, lead: NormalizedLead) -> None:
        """Two monitors post one invitation in the same second: the second one waits, and is left out when the first was told."""
        async with self._page_lock(lead):
            with self.session_factory() as db:
                if invitation_told(db, lead, lead.shown_price or None):
                    self.stats["invitation_told_meanwhile"] += 1
                    return
                people = db.scalars(select(User.id)).all()
                if lead.by_invitation and people and all(is_muted(db, who, _told_name(lead.unified_text), lead.canonical_url or "") for who in people):
                    self.stats["invitation_muted"] += 1  # nobody would hear of it, so it costs no estimate and leaves no card
                    return
            await self._draw(lead)

    async def _draw(self, lead: NormalizedLead) -> None:
        """A raffle or launch draw. When the post names a hyped product and its price, eBay's sales are asked first."""
        scanner, deal = getattr(self, "raffle_scanner", None), None
        if lead.twin is not None:
            lead.twin.kind, closes = "draw", parse_closes_at(lead.unified_text)
            lead.twin.price_signal = ("🎟️ By invitation: ask for one on the shop's page, it is free" if lead.by_invitation else "🎟️ Launch draw: enter on the shop's page") + (
                f" before {closes.astimezone(LONDON):%H:%M on %-d %b}" if closes else ". You pay only if you are chosen" if lead.by_invitation else ". Winning is not certain")
            lead.twin.price_signal += preorder_note(lead.unified_text)
            lead.twin.shown_price, lead.twin.repeat_price = lead.shown_price, lead.repeat_price
            deal = await self.process_lead(lead.twin)
            self.stats["raffle_priced_on_ebay" if deal else "raffle_no_ebay_price"] += 1
            if lead.twin.not_priced == REPEAT_DRAW:
                return
            saved = lead.twin.saved_sales
            if saved is not None and scanner is not None and (not lead.repeat_price or scanner.worth_entering(saved)):  # (no second card to say "a loss")
                deal = saved
        if scanner is not None and lead.repeat_price and (
                lead.twin is not None and lead.twin.not_priced in SALES_SAY_NO if deal is None else deal.net_profit_gbp < scanner.profit_bar()):
            scanner.said_no_since(lead)
        if scanner is not None and lead.repeat_price and deal is None:
            if lead.twin is None or lead.twin.not_priced not in SALES_SAY_NO and not lead.twin.lookup_failed:  # (eBay is asked again in 30 seconds)
                await scanner.price_known(lead)
            return
        if scanner is None:
            return
        found = scanner.priced(lead, deal) if deal is not None else await scanner.process(lead)
        if deal is not None:
            await scanner.tell_priced(found, deal)
        self.stats["raffle_ok" if found else "raffle_skipped"] += 1
        if found is None and not says_none_left(lead.unified_text):  # no raffle after all: an ordinary offer
            if lead.twin is not None and not lead.twin.no_profit and lead.twin.not_priced != DEAD_END:
                self._leave_for_claude(lead.twin.model_copy(update={"kind": "deal", "price_signal": ""}))
            await self._tell_price_cut((lead.twin or lead).model_copy(update={"kind": "deal", "price_signal": ""}))
        if found is None or not found.notified_at:  # nobody was told: keep it for the daily check of what was left out
            title = found.title if found else post_title(lead.unified_text)
            self.blocked.add(lead.channel_name, "raffle_no_alert" if found else "raffle_unclear", title, lead.unified_text,
                             f"{found.recommendation or 'no verdict'}, profit {profit_range(found)}" if found else "")

    async def _draw_again(self, lead: NormalizedLead) -> Deal | None:
        """The second eBay lookup of a draw whose first one had failed: its card on the Raffles page does not know what it sells for."""
        scanner = getattr(self, "raffle_scanner", None)
        async with self._page_lock(lead):
            if scanner is not None and scanner.told_with_profit(lead):
                lead.not_priced = REPEAT_DRAW
                deal = None
            else:
                deal = await self.process_lead(lead)
            if scanner is not None:
                found = deal or lead.saved_sales
                await scanner.priced_later(lead, found)
                if lead.repeat_price and (lead.not_priced in SALES_SAY_NO if found is None else found.net_profit_gbp < scanner.profit_bar()):
                    scanner.said_no_since(lead)
                if lead.repeat_price and deal is None and lead.not_priced not in (REPEAT_DRAW, *SALES_SAY_NO):
                    await scanner.price_known(lead)  # no sales there after all
        return deal

    async def _worker_loop(self, worker_id: int) -> None:
        while self._running:
            try:
                lead = await self.queue.get()
            except asyncio.CancelledError:
                break

            try:
                if getattr(lead, "kind", "deal") == "raffle":
                    await self._raffle(lead)
                    continue
                deal = await (self._draw_again(lead) if lead.kind == "draw" else self.process_lead(lead))
                self._checked(lead)
                if deal is None:
                    self.stats["analysis_skipped"] += 1
                else:
                    self.stats["analysis_ok"] += 1
                    self.channels.record(lead.channel_id, lead.channel_name, "deals")
                    self.last_deal_at = datetime.now(timezone.utc).isoformat()
            except AIBudgetExceeded as exc:
                # Over today's AI allowance: expected, not an error (the admin gets one push a day about it)
                self.stats[f"analysis_skipped_budget_{exc.kind}"] += 1
                hook = getattr(self, "on_budget_skip", None)
                if hook is not None:
                    try:
                        if hook(lead):  # free eBay screen; promising leads wait for Claude's hourly catch-up
                            self.stats["budget_skip_rescreened"] += 1
                    except Exception as hook_exc:
                        logger.debug("Budget-skip hook failed: %s", hook_exc)
            except Exception as exc:
                self.stats["analysis_failed"] += 1
                self.last_error = _safe_error(exc)
                self.last_error_at = datetime.now(timezone.utc).isoformat()
                logger.exception("Worker %d failed processing lead from #%s: %s", worker_id, lead.channel_name, exc)
            finally:
                self.queue.task_done()
