"""SQLAlchemy ORM models for deals, sold comps, deduplication, devices, and runtime settings."""

from __future__ import annotations

import json
import re

import secrets
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def generate_report_id() -> str:
    return secrets.token_urlsafe(8)


def generate_forwarding_token() -> str:
    # Lowercase alphanumeric so it is a valid email local-part (<token>@orders.kashjelly.vip)
    return secrets.token_hex(10)


def web_link(value: str | None) -> str:
    """A link from a post, a feed or an AI becomes a button on a page: http(s) or nothing, never "javascript:…"."""
    value = (value or "").strip()
    return value if value.lower().startswith(("https://", "http://")) else ""


class User(Base):
    """Dashboard account. Discord deals are shared; ledger, settings, devices and mail are per-user."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    forwarding_token: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, default=generate_forwarding_token, nullable=False
    )
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ms_oid: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    # Forwarding inbox: latest Gmail "confirm forwarding" code/link, and when a receipt last arrived
    forwarding_verification: Mapped[str] = mapped_column(Text, default="", nullable=False)
    forwarding_verification_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # raised to end every session there is


class AppSettings(Base):
    """Singleton runtime configuration editable from /settings & /alerts without restarts."""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=True)
    min_roi_pct: Mapped[float] = mapped_column(Float, default=25.0, nullable=False)
    min_net_profit_gbp: Mapped[float] = mapped_column(Float, default=15.0, nullable=False)
    platform_fee_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    default_shipping_gbp: Mapped[float] = mapped_column(Float, default=4.50, nullable=False)
    ignored_channels: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # Notification Preferences (mobile app /settings & /alerts)
    notify_high_roi: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notify_categories: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ntfy_topic: Mapped[str] = mapped_column(String(160), default="", nullable=False)

    # selling-route UK Payout Matrix fee configuration
    ebay_business_fee_pct: Mapped[float] = mapped_column(Float, default=12.8, nullable=False)
    ebay_business_order_fee_gbp: Mapped[float] = mapped_column(Float, default=0.30, nullable=False)
    ebay_regulatory_fee_pct: Mapped[float] = mapped_column(Float, default=0.35, nullable=False)
    stockx_fee_pct: Mapped[float] = mapped_column(Float, default=9.5, nullable=False)
    stockx_processing_pct: Mapped[float] = mapped_column(Float, default=3.0, nullable=False)
    stockx_shipping_gbp: Mapped[float] = mapped_column(Float, default=4.00, nullable=False)
    default_cashback_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    notify_min_tier: Mapped[str] = mapped_column(String(16), default="watchlist", nullable=False)  # "watchlist", "high", or "sniper"
    notify_fast_sellers_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # skip slow eBay movers (<3 sold/30d)
    sniper_min_profit_gbp: Mapped[float] = mapped_column(Float, default=30.0, nullable=False)
    sniper_min_roi_pct: Mapped[float] = mapped_column(Float, default=35.0, nullable=False)
    sniper_min_sold_30d: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    sniper_require_high_confidence: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    packaging_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # box, tape, label per sale
    min_roi_box_pct: Mapped[float] = mapped_column(Float, default=8.0, nullable=False)  # new sealed hobby boxes (services/card_box.py)
    high_priority_on_stacked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # services/stacking.py

    # eBay auctions (services/max_bid.py, services/auctions.py): what a bid must leave after all costs, and what to be told about
    auction_min_profit_gbp: Mapped[float] = mapped_column(Float, default=15.0, nullable=False)
    auction_min_roi_pct: Mapped[float] = mapped_column(Float, default=25.0, nullable=False)
    auction_digest: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auction_alerts: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # ends within 2 hours, 30% under the safe bid
    auction_digest_day: Mapped[str] = mapped_column(String(10), default="", nullable=False)  # the last UK day that had its digest
    # the admin's only: how much of the shared Apify allowance auctions may use (services/apify_auctions.py)
    auction_results_per_day: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    auction_checks_per_day: Mapped[int] = mapped_column(Integer, default=2, nullable=False)

    # the A-List: artists whose records are told also when anybody can order one (services/scarcity.py, services/vinyl_drops.py)
    vinyl_artists: Mapped[str] = mapped_column(Text, default="", nullable=False)

    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    @property
    def ignored_channel_set(self) -> set[str]:
        return {
            ch.strip().lower().lstrip("#")
            for ch in (self.ignored_channels or "").split(",")
            if ch.strip()
        }

    @property
    def notify_category_set(self) -> set[str]:
        return {
            cat.strip().lower()
            for cat in (self.notify_categories or "").split(",")
            if cat.strip()
        }


class SeenLead(Base):
    """24-hour deduplication ledger for ingested Discord leads."""

    __tablename__ = "seen_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedup_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    item_fingerprint: Mapped[str] = mapped_column(String(255), nullable=False)
    channel_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Deal(Base):
    """Analyzed arbitrage deal and its full UK market research report."""

    __tablename__ = "deals"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=generate_report_id)

    # NULL = shared Discord feed; set = private deal (e.g. shelf scan) visible only to its owner
    owner_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=True
    )

    # Discord source metadata
    guild_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the original post

    # Flip categorization
    category: Mapped[str] = mapped_column(String(64), default="retail_tech", nullable=False, index=True)
    source_platform: Mapped[str] = mapped_column(String(32), default="retail", nullable=False, index=True)

    # Extracted product info
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    brand: Mapped[str] = mapped_column(String(120), default="Unknown", nullable=False)
    sku: Mapped[str] = mapped_column(String(120), default="N/A", nullable=False)
    retailer: Mapped[str] = mapped_column(String(160), default="Unknown Retailer", nullable=False)
    buy_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    buy_price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    stock_urgency: Mapped[str] = mapped_column(String(64), default="Check Stock", nullable=False)

    # Market research & deterministic ROI calculations
    avg_sold_price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    fee_pct_used: Mapped[float] = mapped_column(Float, default=13.0, nullable=False)
    fee_amount_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    shipping_gbp: Mapped[float] = mapped_column(Float, default=4.50, nullable=False)
    net_profit_gbp: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    net_roi_pct: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    qualified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    disqualification_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # Rich report narrative fields
    value_driver: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sell_through_velocity: Mapped[str] = mapped_column(Text, default="", nullable=False)
    risk_liquidity_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    retail_availability: Mapped[str] = mapped_column(Text, default="", nullable=False)
    model_used: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    sources_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    # selling-route UK Payout Matrix (computed with default fees at analysis time)
    payout_matrix_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    best_exit_platform: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    best_exit_net_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    best_exit_roi_pct: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Market saturation / Discord dump risk
    active_listings_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sold_90d_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    saturation_label: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    saturation_source: Mapped[str] = mapped_column(String(32), default="", nullable=False)

    # Listing photo + per-item breakdown when the photo shows a bundle
    image_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    identified_from_image: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bundle_items_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    # How the sold price was reached: verified | mixed | ai_estimate, plus a plain-English explanation
    price_basis: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    price_basis_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # The exact eBay sold search used (brand, type, colour, -excluded styles) so report links show the same results
    search_query: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    comps_rejected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Periodic buy-link check (sold / expired deals drop out of the feed)
    link_status: Mapped[str] = mapped_column(String(16), default="unchecked", nullable=False, index=True)
    link_status_detail: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    link_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    link_dead_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_gem: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)  # see services/gems.py
    link_dead_strikes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    link_unknown_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Legacy single-user workflow columns (kept for data preservation; per-user state lives in UserDealState) & manual profit tracking
    status: Mapped[str] = mapped_column(String(32), default="new", nullable=False, index=True)
    actual_buy_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    actual_sell_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    realized_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cashback_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # counted inside net profit
    # Other shops selling the same product for the same or more: [{"retailer", "url", "price_gbp"}]
    also_at_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    price_signal: Mapped[str] = mapped_column(String(160), default="", nullable=False)  # services/price_history.py
    seen_in: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # other sources that posted it too
    cart_url: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # learnt from the shop's page: services/checkout.py

    # services/market_check.py: usual new-condition price on Vinted UK, and what is for sale on eBay UK right now
    vinted_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    live_market_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    # its figures at the shop it was found at, kept when it moves to another shop: Analytics counts what was alerted (JSON)
    before_move_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    page_answer_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # services/page_answer.py: what its page said last (JSON)
    sold_30d_count: Mapped[int | None] = mapped_column(Integer, nullable=True)  # eBay UK sales in the last 30 days

    # services/valuation.py: the range one unit will sell for, and how sure we are. avg_sold_price_gbp stays the price the profit
    # is worked out at: the market price, or the conservative one when the sales disagree too much
    value_low_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # conservative, 25th percentile
    value_market_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # recency-weighted median
    value_high_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # optimistic, 75th percentile
    comps_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    price_confidence: Mapped[str] = mapped_column(String(8), default="", nullable=False, index=True)  # high | medium | low
    confidence_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    confidence_note: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # why it is not higher

    @validates("buy_url", "image_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)

    @property
    def live_market(self) -> dict:
        try:
            data = json.loads(self.live_market_json or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def last_sold_line(self) -> str:
        """"Last sold £113.75 on 19 Dec · 12 recent sales"."""
        dated = [c for c in self.comps if re.fullmatch(r"\d{4}-\d\d-\d\d", c.sold_date or "")]
        if not dated:
            return ""
        last = max(dated, key=lambda c: c.sold_date)
        day = datetime.fromisoformat(last.sold_date)
        return f"Last sold £{last.price_gbp:.2f} on {day.day} {day:%b} · {len(self.comps)} recent sale{'s' if len(self.comps) != 1 else ''}"

    @property
    def live_line(self) -> str:
        """"Live on eBay UK: 12 for sale, cheapest £113.00 (you'd make £41.00 matching it)"."""
        live = self.live_market
        if not live.get("ebay_live") or not live.get("ebay_lowest"):
            return ""
        profit = live.get("profit_at_lowest")
        n = live["ebay_live"]
        made = "" if profit is None else f" ({'you would make' if profit >= 0 else 'you would lose'} £{abs(profit):.2f} matching it)"
        return f"Live on eBay UK: {n} for sale, cheapest £{live['ebay_lowest']:.2f}{made}"

    @property
    def also_at(self) -> list[dict]:
        try:
            items = json.loads(self.also_at_json or "[]")
        except ValueError:
            return []
        return items if isinstance(items, list) else []

    @property
    def bundle_items(self) -> list[dict]:
        try:
            items = json.loads(self.bundle_items_json or "[]")
        except ValueError:
            return []
        return items if isinstance(items, list) else []

    comps: Mapped[list["SoldComp"]] = relationship(
        "SoldComp",
        back_populates="deal",
        cascade="all, delete-orphan",
        order_by="SoldComp.id.asc()",
    )


class SoldComp(Base):
    """Individual verified sold comparable listing attached to a Deal."""

    __tablename__ = "sold_comps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deal_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("deals.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    marketplace: Mapped[str] = mapped_column(String(64), default="eBay UK", nullable=False)
    sold_date: Mapped[str] = mapped_column(String(96), default="Recent", nullable=False)
    condition: Mapped[str] = mapped_column(String(64), default="New", nullable=False)
    price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_url: Mapped[str] = mapped_column(Text, default="", nullable=False)

    deal: Mapped["Deal"] = relationship("Deal", back_populates="comps")

    @validates("url", "image_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)


class DeviceToken(Base):
    """Registered FCM push notification tokens from the Capacitor Android app."""

    __tablename__ = "device_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(512), unique=True, index=True, nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=True
    )
    platform: Mapped[str] = mapped_column(String(32), default="android", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class UserDealState(Base):
    """Per-user workflow state for a shared deal (status + cashback booster)."""

    __tablename__ = "user_deal_states"
    __table_args__ = (UniqueConstraint("user_id", "deal_id", name="uq_user_deal_state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    deal_id: Mapped[str] = mapped_column(String(32), ForeignKey("deals.id", ondelete="CASCADE"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="new", nullable=False)
    cashback_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MutedProduct(Base):
    """A product this user wants no alerts and no cards for until a day (services/mutes.py)."""

    __tablename__ = "muted_products"
    __table_args__ = (UniqueConstraint("user_id", "product_key", name="uq_muted_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    product_key: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LedgerEntry(Base):
    """A purchase in a user's HMRC-aware ledger (manual Bought, email import, or scan)."""

    __tablename__ = "ledger_entries"
    __table_args__ = (UniqueConstraint("user_id", "internet_message_id", name="uq_ledger_user_message"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    deal_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("deals.id", ondelete="SET NULL"), index=True, nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    retailer: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    sku: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    quantity_bought: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    actual_buy_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # per unit
    printed_unit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # ... before the order's voucher and delivery (order e-mails)
    cashback_earned_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # total
    target_exit_platform: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    order_number: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    bought_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    actual_sell_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # per unit
    sold_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    realized_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    internet_message_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    # What the sale cost, for the whole line (services/stock.py). Empty on sales logged before these were kept
    sale_fees_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_postage_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_packaging_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_group: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # the lines one sale was taken from
    split_from_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the purchase this part was sold out of

    # While it is held (services/holdings.py): the price to sell at, and what one is worth on eBay UK today
    target_sell_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # per unit
    target_roi_pct: Mapped[float | None] = mapped_column(Float, nullable=True)  # after fees, postage and cashback
    target_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    target_told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    value_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # the price the profit is worked out at
    value_low_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_market_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_high_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_comps: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    value_sold_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value_confidence: Mapped[str] = mapped_column(String(8), default="", nullable=False)  # high | medium | low
    value_note: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # why it is not higher, or why there is no price
    valued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    value_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # last search, whatever came of it

    @property
    def unit_cost_gbp(self) -> float:
        """What one really cost, after cashback."""
        return round(self.actual_buy_gbp - (self.cashback_earned_gbp or 0.0) / max(1, self.quantity_bought or 1), 4)

    @property
    def is_sold(self) -> bool:
        return self.sold_at is not None and self.actual_sell_gbp is not None

    @property
    def capital_gbp(self) -> float:
        return round(self.actual_buy_gbp * self.quantity_bought - self.cashback_earned_gbp, 2)

    @property
    def gross_sales_gbp(self) -> float:
        return round((self.actual_sell_gbp or 0.0) * self.quantity_bought, 2) if self.is_sold else 0.0


class RetailerDiscount(Base):
    """What a shop's gift cards and cashback take off, for one user (services/stacking.py)."""

    __tablename__ = "retailer_discounts"
    __table_args__ = (UniqueConstraint("user_id", "shop_key", name="uq_discount_user_shop"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    shop: Mapped[str] = mapped_column(String(80), nullable=False)
    shop_key: Mapped[str] = mapped_column(String(60), nullable=False)
    gift_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    gift_via: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    cashback_pct: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cashback_via: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LedgerExpense(Base):
    """A cost of selling that belongs to no single sale: packaging, postage, miles driven, subscriptions (services/accounts.py)."""

    __tablename__ = "ledger_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    amount_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # of each payment; mileage is worked out from the miles
    miles: Mapped[float | None] = mapped_column(Float, nullable=True)
    spent_on: Mapped[date] = mapped_column(Date, nullable=False)  # the first payment, when it repeats
    repeats: Mapped[str] = mapped_column(String(8), default="", nullable=False)  # "", monthly, yearly
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)  # no payment after this day
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PortfolioPoint(Base):
    """What a user's unsold stock was worth on one day (services/holdings.py), for the chart on the Holdings page."""

    __tablename__ = "portfolio_points"
    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_portfolio_user_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    day: Mapped[str] = mapped_column(String(10), nullable=False)  # YYYY-MM-DD
    units: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unpriced_units: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # counted at what they cost
    cost_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    value_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # after fees and postage


class OAuthMailAccount(Base):
    """Encrypted OAuth2 tokens for a user's connected mailbox (Microsoft Graph)."""

    __tablename__ = "oauth_mail_accounts"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_mail_user_provider"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), default="microsoft", nullable=False)
    email: Mapped[str] = mapped_column(String(320), default="", nullable=False)
    encrypted_access_token: Mapped[str] = mapped_column(Text, default="", nullable=False)
    encrypted_refresh_token: Mapped[str] = mapped_column(Text, default="", nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ProcessedEmail(Base):
    """Per-user dedup ledger of order emails already examined (by internetMessageId)."""

    __tablename__ = "processed_emails"
    __table_args__ = (UniqueConstraint("user_id", "internet_message_id", name="uq_processed_email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    internet_message_id: Mapped[str] = mapped_column(String(512), nullable=False)
    is_purchase: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WaitingEmail(Base):
    """An order e-mail that could not be read yet (services/mail_queue.py). ``next_try_at`` empty: given up, kept for its subject."""

    __tablename__ = "waiting_emails"
    # No number is given out twice: "Done" on a page that was left open must never mean another order
    __table_args__ = (UniqueConstraint("user_id", "internet_message_id", name="uq_waiting_email"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    internet_message_id: Mapped[str] = mapped_column(String(512), nullable=False)
    sender: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    tries: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    given_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IntegrationSecret(Base):
    """Admin-set integration keys (Gemini, Microsoft OAuth, ...), Fernet-encrypted; override .env values."""

    __tablename__ = "integration_secrets"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_encrypted: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AIUsageDay(Base):
    """Estimated Gemini spend per UTC day, so the monthly AI budget survives restarts."""

    __tablename__ = "ai_usage_days"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD (UTC)
    calls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    searches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ChannelDay(Base):
    """Posts per channel per UTC day, so "is this channel quiet or are we filtering it?" survives restarts."""

    __tablename__ = "channel_days"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD (UTC)
    channel_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    counts_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # {"received": 3, "queued": 1, ...}


class BlockedPost(Base):
    """A post from a watched channel that never became a deal check, kept a fortnight for the next day's triage."""

    __tablename__ = "blocked_posts"
    __table_args__ = (UniqueConstraint("day", "fingerprint", name="uq_blocked_day_fingerprint"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)  # YYYY-MM-DD (UTC)
    fingerprint: Mapped[str] = mapped_column(String(40), nullable=False)  # channel + reason + title
    channel: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    reason: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    why: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    times: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ServerPost(Base):
    """An offer on the main or the second Discord server, or of the app's own sources (services/second_server.py). Counted only."""

    __tablename__ = "server_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server: Mapped[str] = mapped_column(String(10), nullable=False)
    channel: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # server_channels.id: where it was first. 0 = the app's own source
    key: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)  # the shop's page, else the product
    product: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    shop: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    news: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # not posted by this server in the three days before
    counts: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # posted after the first three days
    settles: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # its first hour is known, so it says who was first
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    main_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # when the main server first had this offer, within a day
    on_main: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # within three days: 1 = the product at another shop, 2 = this offer
    in_app: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # the app's own sources had the product
    category: Mapped[str] = mapped_column(String(32), default="", nullable=False)  # resell bucket (trading_cards, lego_toys, retail_tech, clothes, other)
    sampled_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # eBay UK net profit from capped on-demand sample check
    sampled_sold_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)  # eBay UK 30-day sales count from sample check
    sampled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ai_score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1-10 resell potential from Gemini pre-ranker (no web search)
    ai_note: Mapped[str] = mapped_column(String(160), default="", nullable=False)  # short reason from Gemini pre-ranker


class RestockPin(Base):
    """72-hour second-wave restock pin for a winning deal (auto-pinned on Sniper hits or 1-tap pinned by user).

    Triggers an immediate restock-wave alert using the stored eBay UK sold price with zero extra CompsAPI spend.
    """

    __tablename__ = "restock_pins"
    __table_args__ = (UniqueConstraint("user_id", "deal_id", name="uq_restock_pin_user_deal"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    deal_id: Mapped[str] = mapped_column(String(32), ForeignKey("deals.id", ondelete="CASCADE"), index=True, nullable=False)
    product_key: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)
    page_id: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    buy_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    retailer: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    avg_sold_price_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    sold_30d_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_buy_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    pinned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auto_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    waves_alerted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_wave_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ServerChannel(Base):
    __tablename__ = "server_channels"
    __table_args__ = (UniqueConstraint("server", "channel_id", name="uq_server_channel"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server: Mapped[str] = mapped_column(String(10), nullable=False)
    channel_id: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    posts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    products: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unclear: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # looks like an offer, without a price or a shop's page
    different: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # offers this server had not posted in the three days before


class ServerSpan(Base):
    """A stretch of time in which both servers were heard. After a day of silence of either, or two hours of the main one, the next one begins."""

    __tablename__ = "server_spans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    counts_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)  # three days after both were heard, or at once after a short break
    main_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the main server's last post in it
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FlipNote(Base):
    """What a member of a flips channel wrote about a product: what it resells for and why (services/flip_notes.py). The newest for each."""

    __tablename__ = "flip_notes"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)  # hash of the product's words, or of its page when it has no name
    channel: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    release: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # the heading of the write-up, which may be about several boxes; "" for a remark
    pages: Mapped[str] = mapped_column(Text, default="", nullable=False)  # where it is sold, with spaces between
    retail: Mapped[str] = mapped_column(String(100), default="", nullable=False)  # as written: "Around £630"
    resell: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    sales: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    risk: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    returns: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    why: Mapped[str] = mapped_column(Text, default="", nullable=False)
    said_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)


class SearchMiss(Base):
    """A product whose eBay sales could not be used: not searched again until this date (services/search_guard.py)."""

    __tablename__ = "search_misses"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    best_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # dearest sale, when even that made no profit; else the cheapest, when that made none
    best_is_dearest: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    few_json: Mapped[str | None] = mapped_column(Text, nullable=True)  # its clean sales, when they were only too few (JSON list)
    seen_json: Mapped[str | None] = mapped_column(Text, nullable=True)  # its clean sales whatever the reason, for services/price_cuts.py


class SearchEvent(Base):
    """One price check that used paid eBay searches, or was refused one (services/search_log.py)."""

    __tablename__ = "search_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    channel: Mapped[str] = mapped_column(String(120), default="", nullable=False)  # all of one shop's posts under one name
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    searches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # won | priced | no_price | refused | last_look | holding
    reason: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    deal_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    favoured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # a proven channel or a hyped product at the time


class SneakerMention(Base):
    """Look-only count of products mentioned in the sneaker channels (one-week study, to 28 Dec 2026; services/demand.py counts orders)."""

    __tablename__ = "sneaker_mentions"

    product_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    channel_name: Mapped[str] = mapped_column(String(80), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    shop_host: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WearOrder(Base):
    """Orders of one shoe or garment in the checkout logs on one day (services/demand.py). Names of goods only."""

    __tablename__ = "wear_orders"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    product_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class WearOrderPost(Base):
    """Which posts of the checkout logs were counted already: the forwarder sends one again when the answer was late."""

    __tablename__ = "wear_order_posts"

    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)


class WatchItem(Base):
    """One thing a user wants to be told about the moment it is posted: a keyword, a set/model number or a link."""

    __tablename__ = "watch_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), default="keyword", nullable=False)  # keyword / sku / url
    term: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    target_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # alert at or under this; None = any
    note: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_hit_title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    last_hit_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_hit_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_hit_shop: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    # filled in on entries the app added by itself (services/auto_watch.py)
    source: Mapped[str] = mapped_column(String(8), default="", nullable=False)  # "" by hand / auto / radar / release / retiring
    product_key: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    value_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # what it sells for on eBay UK
    payout_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # that, less fees, postage and packaging
    sold_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rrp_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # LEGO's own UK price, on a set that retires soon
    last_win_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # removed by the user until it expires
    auctions_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # services/apify_auctions.py
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    @validates("last_hit_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)


class SentAlert(Base):
    """An alert one user was sent, kept so that it can be found again in the app (services/sent_alerts.py)."""

    __tablename__ = "sent_alerts"
    __table_args__ = {"sqlite_autoincrement": True}  # a number stands in an alert on somebody's phone: it is never given to another one

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    shelf: Mapped[str] = mapped_column(String(12), default="watchlist", nullable=False)  # deal / watchlist / retiring / release / auction / holding
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # as it was on the phone
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    links_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # [[label, link], ...]: its buttons
    items_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # [[words, link], ...] when one message was about several products
    product_title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    product_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    deal_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)  # the deal with the app's own eBay check of it; "" = still to be looked for, "-" = there is none
    reached: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # False: nobody seems to have got it, so it is not listed
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)

    @validates("product_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)

    @staticmethod
    def _pairs(stored: str) -> list[tuple[str, str]]:
        try:
            return [(str(label), web_link(str(url or ""))) for label, url in json.loads(stored or "[]")]
        except (ValueError, TypeError):
            return []

    @property
    def links(self) -> list[tuple[str, str]]:
        return self._pairs(self.links_json)

    @property
    def items(self) -> list[tuple[str, str]]:
        return self._pairs(self.items_json)


class Auction(Base):
    """An eBay UK auction one user was told about, by a saved-search e-mail or by Apify, and what we know of it. The app never opens
    eBay itself, so the bid is as old as ``seen_at``. What may be bid is worked out when it is shown, from the prices kept here."""

    __tablename__ = "auctions"
    __table_args__ = (UniqueConstraint("user_id", "item_number", name="uq_auction_user_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    item_number: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(8), default="email", nullable=False)  # email / apify: who saw it last
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    title_cut: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # eBay's e-mails end long titles in "…"
    searched_for: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # the saved search that found it
    condition: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    kind: Mapped[str] = mapped_column(String(8), default="auction", nullable=False)  # auction / fixed (Buy It Now)
    # None: not said, which is never the same as nought
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    postage_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    bids: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    seller_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seller_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
    details_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # Apify was asked for what the e-mail left out

    # filled in by services/auctions.py: which product it is and what that sells for, or why it is left out
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)
    left_out: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    product: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    market_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # eBay UK sold median
    low_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # ... and 25th percentile
    sales: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # how many sold prices it rests on
    sold_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    priced_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    watch_item_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("watch_items.id", ondelete="SET NULL"), nullable=True)

    digested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    @property
    def url(self) -> str:
        return f"https://www.ebay.co.uk/itm/{self.item_number}"


class PricePoint(Base):
    """A price we saw for one product page, to spot a price well under its own recent average."""

    __tablename__ = "price_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(40), index=True, nullable=False)  # hash of the product page address
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    shop: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    was_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
    # the same product at any shop (services/product_key.py); "" = the title does not pin one down, None = not worked out yet
    product_key: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)


class PagePrice(Base):
    """The newest price read on a shop page that is on the feed (services/page_price.py)."""

    __tablename__ = "page_prices"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)  # hash of the page and the version of it
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)


class PriceDrop(Base):
    """A listing found well under what other shops charge, or under its RRP. One row per product page."""

    __tablename__ = "price_drops"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)  # hash of the product page address
    product_key: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    shop: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    usual_gbp: Mapped[float] = mapped_column(Float, nullable=False)
    why: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)


class SourceSwitch(Base):
    """An admin's on/off choice for one deal source or alert channel (services/sources.py)."""

    __tablename__ = "source_switches"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class DiscordChannel(Base):
    """Channel catalogue sent by the forwarder, with the admin's watch/skip override."""

    __tablename__ = "discord_channels"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    guild: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    override: Mapped[str] = mapped_column(String(8), default="", nullable=False)  # "", "watch" or "skip"
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Raffle(Base):
    """A UK raffle / ballot / draw for a new release, valued without sold prices (none exist yet)."""

    __tablename__ = "raffles"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=lambda: secrets.token_urlsafe(8)[:11])
    dedup_hash: Mapped[str] = mapped_column(String(64), index=True, default="", nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    retailer: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    entry_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    channel_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    release_date: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    retail_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_resale_low_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_resale_high_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # from the LOW end of the range
    est_profit_high_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # from the high end
    hype: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # high / medium / low
    verdict_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sources_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    ask_count: Mapped[int | None] = mapped_column(Integer, nullable=True)  # eBay active listings (asking, not sold)
    ask_median_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    valuation_state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)  # pending/valued/retry/retry2/failed/unpriced
    source: Mapped[str] = mapped_column(String(16), default="discord", nullable=False, index=True)  # discord / radar
    recommendation: Mapped[str] = mapped_column(String(8), default="", nullable=False)  # enter / maybe / skip / restock
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False, index=True)  # open / closed
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    preorder_state: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # "open" / YYYY-MM-DD / YYYY-MM-DDTHH:MM (UK) / ""
    preorder_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closing_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # "closes soon"
    told_to: Mapped[str] = mapped_column(Text, default="", nullable=False)  # ",1,4,": the users whose phones were told
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    @validates("entry_url", "image_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)

    @property
    def sources(self) -> list[dict]:
        try:
            data = json.loads(self.sources_json or "[]")
            return [{**d, "url": web_link(str(d.get("url") or ""))} for d in data if isinstance(d, dict)] if isinstance(data, list) else []
        except ValueError:
            return []


class Drop(Base):
    """Something that goes on sale at a set time: a numbered game, a members' car, a special-edition book (services/drop_calendar.py)."""

    __tablename__ = "drops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)  # what it is, never when: a date that moves is the same drop
    lane: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    edition: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    shop: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    opens_at_uk: Mapped[str] = mapped_column(String(16), index=True, nullable=False)  # the clock on a UK wall: "2026-12-30T15:00", or the day alone
    time_stated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # False: the hour is the usual one, or not known
    run_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    per_customer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    members_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    alerts: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # False: on the page, but no message about it
    source: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # superrare / mattel / research / topps
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    dated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)  # when this opening time was learned
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)  # when its page or the list last said so
    # Which opening time each of its two messages was about, so that a restart repeats nothing and a new date is told again
    told_for: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    soon_for: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    told_to: Mapped[str] = mapped_column(Text, default="", nullable=False)  # ",1,4,": the users whose phones were told
    numbered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    uncapped: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # made to order or sold for a set time, and no number stated
    taken_off: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # the shop took its page down after somebody was told: the alert still opens it

    @validates("url", "image")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)


class DropItem(Base):
    """A limited product a watcher found in a shop: a record, a collector's edition, a hobby box (services/drop_items.py). Every one is on
    /drops, whether or not anybody was told about it."""

    __tablename__ = "drop_items"
    __table_args__ = {"sqlite_autoincrement": True}  # a number stands in an alert on somebody's phone: it is never given to another one

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)  # its page, or the page and its name (services/drop_items.py)
    page: Mapped[str] = mapped_column(String(64), default="", index=True, nullable=False)  # its product page; "" for a shop's list, which is no one's own
    source: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # label / shop / limited / unsold
    lane: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    artist: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    about: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # how its description begins: some titles leave the artist out
    shop: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    cart_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    edition: Mapped[str] = mapped_column(String(12), default="unstated", nullable=False)  # capped / vault / unstated (services/scarcity.py)
    run_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    numbered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    said: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # the shop's own words, "numbered, limited to 500 copies"
    note: Mapped[str] = mapped_column(String(300), default="", nullable=False)  # what is known of its value
    pre_order: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    out_on: Mapped[str] = mapped_column(String(10), default="", nullable=False)  # released or sent out: "2027-03-12", "2027-03", or "" when not said
    out_at: Mapped[str] = mapped_column(String(5), default="", nullable=False)  # the hour of ``out_on`` for shoes and clothes: "11:00"
    hour_said: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)  # False: the post named only the day, and ``out_at`` is the usual hour
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # when its vault closes
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)  # listed, back in stock or sold out
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    told_to: Mapped[str] = mapped_column(Text, default="", nullable=False)  # ",1,4,": the users whose phones were told

    @validates("url", "cart_url", "image")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)


class RadarRun(Base):
    """One Release Radar sweep of the wider market (kept so restarts don't trigger extra paid runs)."""

    __tablename__ = "radar_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)  # ok / deferred / failed
    items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # measured from the AI budget
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)


class BacklogLead(Base):
    """A lead that looked profitable on free eBay prices while Gemini was paused, waiting for Claude's hourly catch-up."""

    __tablename__ = "backlog_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedup_hash: Mapped[str] = mapped_column(String(64), index=True, default="", nullable=False)
    guild_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    buy_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    search_query: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    buy_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    est_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)  # free eBay-median screen
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)  # pending/valued/skipped/expired
    deal_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the original post
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @validates("buy_url", "image_url")
    def _only_links(self, key: str, value: str | None) -> str:
        return web_link(value)


class TrainerValue(Base):
    """One stored UK eBay value per shoe (keyed by style code, else normalised name) with size bands and date."""

    __tablename__ = "trainer_values"

    shoe_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    style_code: Mapped[str] = mapped_column(String(40), default="", index=True, nullable=False)
    median_gbp: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    recent_14d_median_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_falling: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    falling_note: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    sold_30d: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_sales: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    size_bands_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="valued", nullable=False, index=True)  # valued / no_sales_yet
    release_date: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    rechecked_after_release: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    uk_shop_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    last_uk_price_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    valued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
