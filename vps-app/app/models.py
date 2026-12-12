"""SQLAlchemy ORM models for deals, sold comps, deduplication, devices, and runtime settings."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def generate_report_id() -> str:
    return secrets.token_urlsafe(8)


class AppSettings(Base):
    """Singleton runtime configuration editable from /settings & /alerts without restarts."""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    min_roi_pct: Mapped[float] = mapped_column(Float, default=25.0, nullable=False)
    min_net_profit_gbp: Mapped[float] = mapped_column(Float, default=15.0, nullable=False)
    platform_fee_pct: Mapped[float] = mapped_column(Float, default=13.0, nullable=False)
    default_shipping_gbp: Mapped[float] = mapped_column(Float, default=4.50, nullable=False)
    ignored_channels: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # Notification Preferences (mobile app /settings & /alerts)
    notify_high_roi: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notify_categories: Mapped[str] = mapped_column(Text, default="", nullable=False)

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

    # Discord source metadata
    guild_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_name: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    channel_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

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

    # User workflow & manual profit tracking
    status: Mapped[str] = mapped_column(String(32), default="new", nullable=False, index=True)
    actual_buy_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    actual_sell_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    realized_profit_gbp: Mapped[float | None] = mapped_column(Float, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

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

    deal: Mapped["Deal"] = relationship("Deal", back_populates="comps")


class DeviceToken(Base):
    """Registered FCM push notification tokens from the Capacitor Android app."""

    __tablename__ = "device_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(512), unique=True, index=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="android", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
