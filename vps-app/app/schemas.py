"""Pydantic schemas for ingestion payloads and structured research results."""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

# The forwarder contract is strict: an unknown key is a 422, never silently dropped (tests/test_contract.py)
_STRICT = ConfigDict(extra="forbid")




def _at_most(n: int) -> BeforeValidator:
    """Discord allows 10 embeds and 25 fields. More than that is left out, not refused: a post is never lost over it."""
    return BeforeValidator(lambda value: value[:n] if isinstance(value, list) else value)


MAX_TEXT = 8000  # Discord's longest text is 4,096 characters
_BLANKS_RE = re.compile(r"[^\S\n]{3,}")
_EMPTY_LINES_RE = re.compile(r"(?:[^\S\n]{0,2}\n){3,}")


def tidy_text(text: str) -> str:
    """No long runs of blanks or empty lines. Many of the readers look for "a line that starts with …", which on thousands of
    line breaks in a row takes seconds, and nobody gets a page or an alert meanwhile. One empty line at a time is kept."""
    return _EMPTY_LINES_RE.sub("\n\n", _BLANKS_RE.sub("  ", text[:MAX_TEXT]))


PostText = Annotated[str, AfterValidator(tidy_text)]


class EmbedFieldPayload(BaseModel):
    model_config = _STRICT
    name: PostText = ""
    value: PostText = ""
    inline: bool = False


class EmbedPayload(BaseModel):
    model_config = _STRICT
    title: PostText = ""
    description: PostText = ""
    url: str = ""
    author_name: PostText = ""
    author_url: str = ""
    footer_text: PostText = ""
    image_url: str = ""
    thumbnail_url: str = ""
    fields: Annotated[list[EmbedFieldPayload], _at_most(25)] = Field(default_factory=list)


class IngestPayload(BaseModel):
    model_config = _STRICT
    guild_name: str = "unknown"
    channel_name: str = "unknown"
    channel_id: str = ""
    category_name: str = ""
    message_id: str = ""
    content: PostText = ""
    embeds: Annotated[list[EmbedPayload], _at_most(20)] = Field(default_factory=list)
    attachments: Annotated[list[str], _at_most(50)] = Field(default_factory=list)
    timestamp: str = ""


class CatalogueChannel(BaseModel):
    id: str = Field(default="", max_length=32)
    name: str = Field(default="", max_length=200)
    category: str = Field(default="", max_length=200)
    position: int = 0


class ChannelCatalogue(BaseModel):
    guild: str = Field(default="", max_length=200)
    channels: list[CatalogueChannel] = Field(default_factory=list, max_length=3000)


class SecondCatalogue(BaseModel):
    guild: str = Field(default="", max_length=200)
    channels: list[CatalogueChannel] = Field(default_factory=list, max_length=3000)


class ForwarderHeartbeat(BaseModel):
    connected: bool = False
    guild: str = Field(default="", max_length=200)
    channels_watched: int = 0
    last_message_at: str | None = Field(default=None, max_length=64)
    forwarded_1h: int = 0
    last_catch_up: dict[str, Any] = Field(default_factory=dict)
    ebay_fetches_1h: int = 0
    ebay_paused_seconds: int = 0  # >0 while eBay served the home connection a captcha
    ebay_last_status: int | None = None  # HTTP status of the home connection's last eBay page (403 = blocked)
    second: dict[str, Any] = Field(default_factory=dict)  # the second server (services/second_server.py): found, channels, sent_1h
    reason: str = Field(default="", max_length=40)  # why it is not connected, when it knows: "login_refused"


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
    image_urls: list[str] = Field(default_factory=list)  # listing photos from embeds / attachments
    extra_hashes: list[str] = Field(default_factory=list)  # same-item keys: content fingerprint + other product URLs
    searches: int = 0  # paid eBay searches used for this post, less any that were given back (services/search_log.py)
    searched: str = ""  # the first eBay search the fast lane asked for, whatever it found (for the blocked-post log)
    sold_query: str = ""  # eBay search the fast lane already ran (cached): the AI route reuses it
    retried: bool = False  # the eBay lookup failed once and this is the second go
    too_few_sales: bool = False  # eBay was asked, now or lately, and has too few clean sales to price it: the other shops may (ask_estimate.py)
    few_sales: list["SoldCompItem"] = Field(default_factory=list)  # those one or two sales
    unsettled: list["SoldCompItem"] = Field(default_factory=list)  # sales enough, which do not say of which season or release they are (streetwear.py)
    seen_sales: list["SoldCompItem"] = Field(default_factory=list)  # every clean sale eBay showed, also when they settled no price or no profit (price_cuts.py)
    big_cut: bool = False  # a known make far under its old price, about to be told with a guess: eBay is asked first (price_cuts.py)
    cut_search: bool = False  # ... and got one of the few searches a day kept for those
    far_below: bool = False  # its few sales, or the other shops, are at over four times its price: a price error or another product
    lookup_failed: bool = False  # set by the fast lane: eBay could not be reached
    no_profit: bool = False  # set when it cannot make money even at the best matching sale: nothing left to check
    not_priced: str = ""  # why the quick eBay price gave no answer (for the next-day triage)
    saved_sales: Any = None  # a draw that is no purchase at this price by saved eBay sales: what they say of it, as a deal
    price_signal: str = ""  # "📉 35% under its usual £x" from services/price_history.py
    kind: str = "deal"  # "deal", "raffle" (raffle/ballot posts go to the raffle scanner) or "draw" (a raffle's twin)
    twin: NormalizedLead | None = None  # a raffle post that names its product and price: the same post as an ordinary lead
    by_invitation: bool = False  # sold by invitation (Amazon UK): free to ask, and only the chosen ones may buy
    shown_price: float = 0.0  # what the post of an invitation says it costs
    repeat_price: float = 0.0  # told already as "profit unknown": at this price only a known profit is news, so no estimate and no second card


class SoldCompItem(BaseModel):
    marketplace: str = "eBay UK"
    sold_date: str = "Recent"
    condition: str = "New"
    price_gbp: float
    title: str = ""
    url: str = ""
    image_url: str = ""  # sold listing's thumbnail (eBay), used to check it's the same item as the photo
    units: int = 1  # copies this listing sold in the search window


class BundleItem(BaseModel):
    """One item identified in a listing photo (a bundle lists several)."""

    name: str
    brand: str = ""
    identifier: str = ""  # set number, card number, model, EAN
    quantity: int = 1
    condition: str = ""
    search_query: str = ""
    est_price_gbp: float = 0.0  # per unit
    price_source: str = ""  # "ebay_sold" (median of scraped sales) | "ai_estimate" | ""
    comps: list[SoldCompItem] = Field(default_factory=list)

    @property
    def subtotal_gbp(self) -> float:
        return round(self.est_price_gbp * max(self.quantity, 1), 2)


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
    items: list[BundleItem] = Field(default_factory=list)
    image_url: str = ""  # first photo the model looked at
    used_image: bool = False

    @property
    def is_bundle(self) -> bool:
        return len(self.items) >= 2 or sum(max(i.quantity, 1) for i in self.items) >= 2


class MarketResearchResult(BaseModel):
    avg_sold_price_gbp: float
    comps: list[SoldCompItem] = Field(default_factory=list)
    value_driver: str = ""
    sell_through_velocity: str = ""
    risk_liquidity_notes: str = ""
    retail_availability: str = ""
    sources: list[dict[str, Any]] = Field(default_factory=list)
    model_used: str = ""
    bundle_items: list[BundleItem] = Field(default_factory=list)
    price_basis: str = ""  # verified | mixed | ai_estimate
    price_basis_note: str = ""  # plain-English: what the sold price rests on
    comps_rejected: int = 0  # eBay results dropped because they weren't the same item as the photo
    sold_30d_count: int | None = None  # eBay UK sales in the last 30 days, when the search could count them
    # services/valuation.py, when it was worked out from more sales than the ones kept above (else build_deal does it)
    value_low_gbp: float | None = None
    value_market_gbp: float | None = None
    value_high_gbp: float | None = None
    comps_used: int = 0
    price_confidence: str = ""  # high | medium | low
    confidence_score: int = 0
    confidence_note: str = ""


class DeviceRegisterRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=512)
    platform: str = Field(default="android", max_length=32)


NormalizedLead.model_rebuild()
