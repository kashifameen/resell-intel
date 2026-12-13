"""Pydantic schemas for ingestion payloads and structured research results."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EmbedFieldPayload(BaseModel):
    name: str = ""
    value: str = ""
    inline: bool = False


class EmbedPayload(BaseModel):
    title: str = ""
    description: str = ""
    url: str = ""
    author_name: str = ""
    author_url: str = ""
    footer_text: str = ""
    image_url: str = ""
    thumbnail_url: str = ""
    fields: list[EmbedFieldPayload] = Field(default_factory=list)


class IngestPayload(BaseModel):
    guild_name: str = "unknown"
    channel_name: str = "unknown"
    channel_id: str = ""
    message_id: str = ""
    content: str = ""
    embeds: list[EmbedPayload] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    timestamp: str = ""


class NormalizedLead(BaseModel):
    guild_name: str
    channel_name: str
    channel_id: str
    timestamp: str
    unified_text: str
    urls: list[str] = Field(default_factory=list)
    canonical_url: str | None = None
    dedup_hash: str
    item_fingerprint: str


class SoldCompItem(BaseModel):
    marketplace: str = "eBay UK"
    sold_date: str = "Recent"
    condition: str = "New"
    price_gbp: float
    title: str = ""
    url: str = ""


class ExtractedLead(BaseModel):
    is_product_lead: bool = False
    title: str = ""
    brand: str = "Unknown"
    sku: str = "N/A"
    buy_price_gbp: float | None = None
    retailer: str = "Unknown Retailer"
    buy_url: str = ""
    stock_urgency: str = "Check Stock"
    search_query: str = ""
    category: str = ""


class MarketResearchResult(BaseModel):
    avg_sold_price_gbp: float
    comps: list[SoldCompItem] = Field(default_factory=list)
    value_driver: str = ""
    sell_through_velocity: str = ""
    risk_liquidity_notes: str = ""
    retail_availability: str = ""
    sources: list[dict[str, Any]] = Field(default_factory=list)
    model_used: str = ""


class DeviceRegisterRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=512)
    platform: str = Field(default="android", max_length=32)

