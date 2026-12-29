"""Two-tier Gemini market research & deterministic UK ROI engine.

GEMINI_EXTRACTION_MODEL (default gemini-3.5-flash-lite) extracts; GEMINI_RESEARCH_MODEL (default gemini-3.8-flash)
does every Google Search grounded step. Every call goes through _call_model (AI budget):
  - Extracts structured product metadata from the normalized Discord lead.
  - Grounded UK sold-price research (tools=[{"google_search": {}}]) ONLY when eBay sold listings can't price it,
    combined with live eBay UK Completed & Sold comps.

Deterministic Server-Side ROI Engine:
  - Computes platform fees, tracked postage, net profit (£), and net ROI (%).
  - Applies live runtime qualification gates (min_roi_pct & min_net_profit_gbp).

Tier 2 (GEMINI_RESEARCH_MODEL, grounded):
  - Off by default (REPORT_TIER2_ENABLED). Triggered ONLY on qualifying flips to produce the deep high-conviction Deal Report
    (value driver, sell-through velocity, risk/liquidity check, and refined comps).

Note: No deprecated sampling parameters (temperature, top_p, top_k) are passed, and
response_mime_type="application/json" is NEVER combined with tools=[{"google_search": {}}].
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import types

from app.config import Settings
from app.models import AppSettings
from app.services.same_item import adds_something
from app.services.ai_budget import AIBudget, NoSalesFound, SearchesOff
from app.schemas import BundleItem, ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services import ebay_uk
from app.services import lego
from app.services.ebay_uk import fetch_ebay_uk_listing_counts, fetch_ebay_uk_sold_comps, verify_listing_url
from app.services.safe_web import host_of
from app.services.links import marketplace_from_url
from app.services.listing_images import ListingImage, fetch_listing_images
from app.services.payouts import FeeConfig, PayoutMatrix, compute_payout_matrix
from app.services.price_basis import classify_bundle, classify_single, realistic_of, verified_median

logger = logging.getLogger("resell-intel.research")
SCAN_SEARCHES = 5  # paid eBay searches for one photo of several things
ANSWER_WITHIN = 180  # seconds: a call whose connection has died would hold its worker for ever

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ROIMetrics:
    buy_price_gbp: float
    avg_sold_price_gbp: float
    fee_pct: float
    fee_amount_gbp: float
    shipping_gbp: float
    net_profit_gbp: float
    net_roi_pct: float
    qualified: bool
    disqualification_reason: str = ""
    cashback_gbp: float = 0.0  # already inside net_profit_gbp and net_roi_pct


SATURATION_LOW = "Low Competition"
SATURATION_MODERATE = "Moderate"
SATURATION_HIGH = "High Dump Risk — Fast Flip Only"


def score_saturation(active_count: int | None, sold_90d_count: int | None) -> str:
    """Badge market saturation from months-of-supply: active listings ÷ average monthly sold (90d/3)."""
    if active_count is None or sold_90d_count is None:
        return ""
    monthly_sold = max(sold_90d_count / 3.0, 1.0)
    months_of_supply = active_count / monthly_sold
    if months_of_supply < 1.0:
        return SATURATION_LOW
    if months_of_supply <= 2.5:
        return SATURATION_MODERATE
    return SATURATION_HIGH


@dataclass
class SaturationResult:
    active_count: int | None = None
    sold_90d_count: int | None = None
    label: str = ""
    source: str = ""


@dataclass
class LeadAnalysis:
    extracted: ExtractedLead
    research: MarketResearchResult
    roi: "ROIMetrics"
    payout: PayoutMatrix
    saturation: SaturationResult

    def __iter__(self):
        # Backwards compatible 3-tuple unpacking: extracted, research, roi = analysis
        return iter((self.extracted, self.research, self.roi))


def build_disqualification_reason(
    *,
    buy_price_gbp: float,
    avg_sold_price_gbp: float,
    fee_amount_gbp: float,
    shipping_gbp: float,
    net_profit_gbp: float,
    net_roi_pct: float,
    min_roi_pct: float,
    min_net_profit_gbp: float,
) -> str:
    """Return a clear, human-readable explanation of why a deal did not qualify."""
    if buy_price_gbp <= 0:
        return "Missing or invalid buy price in source listing."
    if avg_sold_price_gbp <= 0:
        return "No verified UK sold comps found to establish resale value."

    fails_profit = net_profit_gbp < min_net_profit_gbp
    fails_roi = net_roi_pct < min_roi_pct

    if not fails_profit and not fails_roi:
        return ""

    if net_profit_gbp <= 0:
        return (
            f"Net loss of £{net_profit_gbp:.2f} ({net_roi_pct:.1f}% ROI) after £{fee_amount_gbp:.2f} selling fees "
            f"& £{shipping_gbp:.2f} tracked postage (needs ≥£{min_net_profit_gbp:.2f} profit & ≥{min_roi_pct:.0f}% ROI)."
        )
    if fails_profit and fails_roi:
        return (
            f"Net profit £{net_profit_gbp:.2f} is below £{min_net_profit_gbp:.2f} minimum AND "
            f"net ROI {net_roi_pct:.1f}% is below {min_roi_pct:.0f}% minimum."
        )
    if fails_profit:
        return (
            f"Net profit £{net_profit_gbp:.2f} is below your £{min_net_profit_gbp:.2f} minimum gate "
            f"(ROI {net_roi_pct:.1f}% passed, but total £ margin is too small after fees & postage)."
        )
    return (
        f"Net ROI {net_roi_pct:.1f}% is below your {min_roi_pct:.0f}% minimum gate "
        f"(profit £{net_profit_gbp:.2f} passed, but capital return % is too low for buy price £{buy_price_gbp:.2f})."
    )


async def _no_saturation() -> "SaturationResult":
    return SaturationResult()


def calculate_uk_roi(
    *,
    buy_price_gbp: float,
    avg_sold_price_gbp: float,
    fee_pct: float,
    shipping_gbp: float,
    min_roi_pct: float,
    min_net_profit_gbp: float,
    cashback_pct: float = 0.0,
) -> ROIMetrics:
    """Deterministically calculate UK resale net profit (£), ROI (%), qualification, and reason.

    cashback_pct is the user's usual cashback/voucher rate: it comes off the cost, so it raises profit and ROI."""
    buy = round(max(float(buy_price_gbp), 0.0), 2)
    cashback = round(buy * min(max(float(cashback_pct or 0.0), 0.0), 50.0) / 100.0, 2)
    avg_sold = round(max(float(avg_sold_price_gbp), 0.0), 2)
    fee_rate = max(float(fee_pct), 0.0)
    ship = round(max(float(shipping_gbp), 0.0), 2)

    fee_amount = round(avg_sold * (fee_rate / 100.0), 2)
    net_profit = round(avg_sold - buy + cashback - fee_amount - ship, 2)
    cost = buy - cashback
    net_roi = round((net_profit / cost) * 100.0, 1) if cost > 0 else 0.0
    qualified = bool(buy > 0 and avg_sold > 0 and net_roi >= min_roi_pct and net_profit >= min_net_profit_gbp)
    reason = "" if qualified else build_disqualification_reason(
        buy_price_gbp=buy,
        avg_sold_price_gbp=avg_sold,
        fee_amount_gbp=fee_amount,
        shipping_gbp=ship,
        net_profit_gbp=net_profit,
        net_roi_pct=net_roi,
        min_roi_pct=min_roi_pct,
        min_net_profit_gbp=min_net_profit_gbp,
    )

    return ROIMetrics(
        buy_price_gbp=buy,
        avg_sold_price_gbp=avg_sold,
        fee_pct=fee_rate,
        fee_amount_gbp=fee_amount,
        shipping_gbp=ship,
        net_profit_gbp=net_profit,
        net_roi_pct=net_roi,
        qualified=qualified,
        disqualification_reason=(f"{reason} Includes £{cashback:.2f} cashback." if reason and cashback else reason),
        cashback_gbp=cashback,
    )


def extract_json_object(text: str) -> dict[str, Any]:
    """Cleanly extract a JSON object from grounded Gemini text output."""
    if not text:
        raise ValueError("Empty response text from Gemini")

    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass

    fence_match = JSON_FENCE_RE.search(stripped)
    if fence_match:
        try:
            return json.loads(fence_match.group(1))
        except json.JSONDecodeError:
            pass

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        candidate = stripped[start : end + 1]
        return json.loads(candidate)

    raise ValueError(f"No valid JSON object found in Gemini output: {stripped[:200]}")


def _extract_grounding_sources(response: Any) -> list[dict[str, str]]:
    """Extract grounding web URLs/titles from Gemini response metadata if present."""
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        gm = getattr(cand, "grounding_metadata", None)
        if not gm:
            continue
        chunks = getattr(gm, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if not web:
                continue
            uri = getattr(web, "uri", None) or ""
            title = getattr(web, "title", None) or uri
            if uri and uri not in seen:
                seen.add(uri)
                sources.append({"title": str(title), "url": str(uri)})
    return sources


class MarketResearchEngine:
    """Two-tier Gemini + eBay UK market research orchestrator."""

    def __init__(self, settings: Settings, genai_client: Any | None = None, budget: AIBudget | None = None) -> None:
        self.settings = settings
        self._client = genai_client
        self.budget = budget  # None = no spend tracking (tests); create_app attaches the real one

    def _get_client(self) -> Any:
        if self._client is None:
            if not self.settings.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            self._client = genai.Client(api_key=self.settings.gemini_api_key, http_options=types.HttpOptions(timeout=ANSWER_WITHIN * 1000))
        return self._client

    def can_search(self) -> bool:
        return self.settings.ai_web_search_enabled and (self.budget is None or self.budget.can_call(search=True))

    async def _call_model(self, *, model: str, contents: Any, use_search: bool = False) -> Any:
        """Every Gemini request goes through here: budget check first, estimated cost recorded after."""
        if use_search and not self.settings.ai_web_search_enabled:
            raise SearchesOff
        if self.budget is not None:
            self.budget.check(search=use_search)
        client = self._get_client()
        config = types.GenerateContentConfig(tools=[{"google_search": {}}]) if use_search else types.GenerateContentConfig()

        def _call() -> Any:
            return client.models.generate_content(model=model, contents=contents, config=config)

        response = await asyncio.to_thread(_call)
        if self.budget is not None:
            self.budget.record(response, searched=use_search, model=model)
        return response

    async def _generate_grounded(self, *, model: str, prompt: str, use_search: bool) -> tuple[str, list[dict[str, str]]]:
        """Run a google-genai call without deprecated sampling params or JSON-mode/tool conflicts."""
        response = await self._call_model(model=model, contents=prompt, use_search=use_search)
        text = getattr(response, "text", None) or ""
        sources = _extract_grounding_sources(response) if use_search else []
        return text, sources

    async def extract_lead(self, lead: NormalizedLead, images: list[ListingImage] | None = None) -> ExtractedLead:
        """Extraction model (vision when photos exist): structured product fields + every item pictured."""
        images = images or []
        image_rules = ""
        search_rules = ""
        if images:
            image_rules = f"""
LISTING PHOTOS ({len(images)} attached) — THE PHOTOS ARE THE SOURCE OF TRUTH:
- Identify each item from what is VISIBLE: box art and printed names, LEGO set numbers, card names + set symbols + collector numbers
  (e.g. "Charizard ex 199/165"), console/model numbers, clothing brand tags, edition/colour. Prefer this over a vague message title.
- If the photos show more than one distinct item (a bundle / job lot / "x3"), list EVERY item separately in "items" with its own
  precise "search_query" for eBay UK sold listings. Group identical items with "quantity". Ignore props, packaging filler and backgrounds.
- If you cannot make out an item, describe it as precisely as possible rather than guessing a specific edition.
- The main "title" should name the listing (e.g. "Pokemon TCG bundle: 3 ETBs + 2 booster bundles")."""

        search_rules = """
SEARCH QUERY RULES (eBay UK sold search — a vague query returns the wrong items):
- Clothing: brand (from the logo/tag) + exact garment type + colour + key material/feature, e.g.
  "Barbour Bedale waxed jacket olive", "The North Face Nuptse 1996 puffer black", "Ralph Lauren cable knit jumper navy".
  Never just "coat" or "jacket": name the style (puffer, parka, gilet, bomber, overcoat, trench, harrington, fleece, shacket...).
  Add up to 3 eBay exclusions with a leading minus for clearly different styles people confuse it with,
  e.g. a puffer: "-trench -overcoat -blazer"; a single-breasted wool coat: "-puffer -trench -double".
- Trading cards: card name + set + collector number (e.g. "Charizard ex 199/165"); sealed product: set + product type.
- LEGO: "LEGO" + set number (+ "sealed" if new). Electronics: brand + model number.
- Keep it under 10 words plus exclusions; no prices, sizes or seller words ("bundle", "job lot", "bargain")."""

        prompt = f"""You are a UK physical retail arbitrage lead parser.
Analyze the following Discord monitor message from #{lead.channel_name} ({lead.guild_name}) and extract the product details.
STRICT EXCLUSIONS — set "is_product_lead": false if the message is:
- Non-product chatter, announcement, giveaway, or missing a concrete purchasable item
- Event, concert, festival, theatre, show, or sports TICKETS (e.g. Ticketmaster, AXS, SeeTickets, Live Nation, StubHub, Viagogo)
- An ordinary shoe that any shop sells (running shoes, work boots, school shoes, football boots). Limited or sought-after sneakers are fine: a collaboration, a retro Jordan, a Kobe

Focus on physical arbitrage goods: trading cards (TCG), clothes & outerwear (category "clothes", limited sneakers too), LEGO & toys, collectibles, electronics, gaming hardware, home/kitchen, and clearance/price errors.
{image_rules}
{search_rules}
Return ONLY a single raw JSON object (no markdown commentary outside the JSON) matching this exact schema:
{{
  "is_product_lead": true,
  "category": "One of: trading_cards, clothes, lego_toys, retail_tech, other",
  "title": "Exact item title including edition/model if stated",
  "brand": "Brand name",
  "sku": "SKU, model number, EAN, or ASIN if present in the post or photo, else N/A. Never one from memory",
  "buy_price_gbp": 79.99,
  "retailer": "UK retailer or platform name (e.g. Vinted UK, Argos, Currys, John Lewis, Amazon UK, Smyths)",
  "buy_url": "Direct product purchase URL from the message, or empty string",
  "stock_urgency": "Short urgency label e.g. 'Low Stock / Act Fast', 'Live Listing', 'Price Error', or 'Check Stock'",
  "search_query": "Best concise search query to find exact UK sold listings on eBay UK / Vinted UK",
  "items": [
    {{"name": "Each distinct item for sale, precisely identified", "brand": "Brand", "identifier": "Set/card/model number or N/A",
      "quantity": 1, "condition": "New / Sealed, Used, etc.", "search_query": "eBay UK sold search for THIS item alone"}}
  ]
}}
"items" lists every distinct item being sold (one entry for a single product). buy_price_gbp is the price for the whole listing.

Discord Message:
{lead.unified_text}

Extracted URLs:
{json.dumps(lead.urls)}
"""
        if images:
            text = await self._generate_with_images(model=self.settings.gemini_extraction_model, prompt=prompt, images=images)
        else:
            text, _ = await self._generate_grounded(
                model=self.settings.gemini_extraction_model,
                prompt=prompt,
                use_search=False,
            )
        data = extract_json_object(text)
        extracted = _extracted_from_dict(data, fallback_url=lead.urls[0] if lead.urls else "")
        if images:
            extracted.used_image = True
            extracted.image_url = images[0].url
        elif lead.image_urls:
            extracted.image_url = lead.image_urls[0]
        return extracted

    async def _generate_with_images(self, *, model: str, prompt: str, images: list[ListingImage]) -> str:
        parts = [types.Part.from_bytes(data=img.data, mime_type=img.mime_type) for img in images]
        response = await self._call_model(model=model, contents=[*parts, prompt])
        return getattr(response, "text", None) or ""

    async def extract_from_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> ExtractedLead:
        """Shelf scanner (gemini-3.5-flash-lite vision): identify product + shelf/clearance price from a photo."""
        prompt = """You are a UK retail arbitrage shelf scanner. Identify the single main product in this photo
(shelf label, clearance sticker, or product box) and read its UK shelf/clearance price in GBP.
Set "is_product_lead": false if no purchasable product or no readable price is visible.
Return ONLY a single raw JSON object:
{
  "is_product_lead": true,
  "category": "One of: trading_cards, clothes, lego_toys, retail_tech, other",
  "title": "Exact product name including model/edition",
  "brand": "Brand",
  "sku": "Model number, set number, EAN or barcode digits if visible, else N/A. Only what you can read on the box or label, never one from memory",
  "buy_price_gbp": 19.99,
  "retailer": "Store name if visible on the label (e.g. Tesco, Argos, B&M, TK Maxx), else In-Store",
  "buy_url": "",
  "stock_urgency": "In-Store Clearance",
  "search_query": "Best concise query to find UK sold listings on eBay UK / Vinted UK"
}"""
        response = await self._call_model(
            model=self.settings.gemini_extraction_model,
            contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt],
        )
        data = extract_json_object(getattr(response, "text", None) or "")
        extracted = _extracted_from_dict(data, fallback_url="")
        if extracted.retailer == "Unknown Retailer":
            extracted.retailer = "In-Store"
        return extracted

    async def filter_comps_to_listing(
        self,
        extracted: ExtractedLead,
        comps: list[SoldCompItem],
        images: list[ListingImage] | None = None,
        *,
        item_name: str = "",
    ) -> tuple[list[SoldCompItem], int]:
        """Keep only eBay sold results that are the same item as the listing (photo vs thumbnails, else titles).

        A coat search that returns trench coats or double-breasted styles would otherwise set the price.
        Returns (kept, rejected_count). If the check itself fails, the comps are returned unchanged.
        """
        if not comps:
            return comps, 0
        images = (images or [])[:2]
        thumbs: list[ListingImage | None] = [None] * len(comps)
        if images:
            urls = [c.image_url for c in comps]
            fetched = await asyncio.gather(*(
                fetch_listing_images([u], max_images=1, max_mb=1.0) if u else _no_images() for u in urls
            ), return_exceptions=True)
            thumbs = [r[0] if isinstance(r, list) and r else None for r in fetched]

        target = item_name or extracted.title
        lines = []
        parts: list[Any] = []
        for img in images:
            parts.append(types.Part.from_bytes(data=img.data, mime_type=img.mime_type))
        for n, (comp, thumb) in enumerate(zip(comps, thumbs)):
            if thumb is not None:
                parts.append(types.Part.from_bytes(data=thumb.data, mime_type=thumb.mime_type))
            lines.append(f"[{n}] {'(photo attached)' if thumb is not None else '(no photo)'} £{comp.price_gbp:.2f} — {comp.title}")
        photo_note = (
            f"The first {len(images)} image(s) are the LISTING being priced. After them come the sold listings' photos, "
            "in the order of the candidates marked '(photo attached)'."
            if images else "No listing photo is available: judge from the item description and titles."
        )
        prompt = f"""You check eBay UK sold results for a reseller. Which candidates are the SAME product as the listing?
Listing: {target} | Brand: {extracted.brand} | Model/SKU: {extracted.sku}
{photo_note}
Rules: same brand when the brand is identifiable; same product type AND style (a puffer jacket is not a trench coat, parka,
double-breasted overcoat or blazer; a hoodie is not a jumper); similar colour and material; for trading cards the same card
and set number; for LEGO the same set number; for electronics the same model. Condition and size may differ.
Lots/bundles of several items never match a single item. When unsure, leave it out.

Candidates:
{chr(10).join(lines)}

Return ONLY a raw JSON object: {{"matches": [0, 2], "reason": "one short sentence"}}"""
        try:
            response = await self._call_model(model=self.settings.gemini_extraction_model, contents=[*parts, prompt])
            data = extract_json_object(getattr(response, "text", None) or "")
            if not isinstance(data.get("matches"), list):
                raise ValueError("no 'matches' list in reply")
            keep = {int(i) for i in data["matches"] if str(i).lstrip("-").isdigit()}
        except Exception as exc:
            logger.info("Comp relevance check failed, using the title rules on %d comps: %s", len(comps), exc)
            keep = set(range(len(comps)))
        # the title rules have the last word: no multipacks, accessories or special versions, whatever the AI said.
        # Not for clothes, where "shell", "half zip" or a size number is normal and the photo check knows better.
        clothes = (extracted.category or "").lower() in ("clothes", "clothing", "footwear", "shoes")
        kept = [c for n, c in enumerate(comps) if n in keep and (clothes or not adds_something(target, c.title))]
        return kept, len(comps) - len(kept)

    async def research_saturation(self, extracted: ExtractedLead, *, allow_ai_fallback: bool) -> SaturationResult:
        """eBay UK active vs 90-day sold counts, with research-model Search Grounding fallback when eBay blocks."""
        query = extracted.search_query or f"{extracted.brand} {extracted.title}".strip()
        active, sold = await fetch_ebay_uk_listing_counts(query)
        if active is not None and sold is not None:
            return SaturationResult(active, sold, score_saturation(active, sold), "ebay")
        if not allow_ai_fallback:
            return SaturationResult(active, sold, "", "")

        prompt = f"""Using Google Search, estimate current eBay UK market saturation for this exact item.
Item: {extracted.title} | Brand: {extracted.brand} | SKU: {extracted.sku}
Search query: {query}
Report (1) how many ACTIVE Buy-It-Now/auction listings exist right now on eBay UK (UK-located sellers), and
(2) how many units SOLD on eBay UK in the last 90 days. Be conservative; use integers.
Return ONLY a single raw JSON object: {{"active_count": 42, "sold_90d_count": 120}}"""
        try:
            text, _ = await self._generate_grounded(
                model=self.settings.gemini_research_model,
                prompt=prompt,
                use_search=True,
            )
            data = extract_json_object(text)
            ai_active = active if active is not None else int(float(data.get("active_count")))
            ai_sold = sold if sold is not None else int(float(data.get("sold_90d_count")))
            return SaturationResult(ai_active, ai_sold, score_saturation(ai_active, ai_sold), "ai_search")
        except Exception as exc:
            logger.info("Saturation AI fallback failed for %r: %s", query, exc)
            return SaturationResult(active, sold, "", "")

    async def research_sold_prices(
        self,
        extracted: ExtractedLead,
        ebay_comps: list[SoldCompItem],
    ) -> MarketResearchResult:
        """Research model with Google Search Grounding: UK sold-price check (only when eBay can't price it)."""
        ebay_context = (
            json.dumps([c.model_dump() for c in ebay_comps], indent=2)
            if ebay_comps
            else "No direct eBay HTML comps scraped — use Google Search to inspect eBay UK sold listings, Vinted UK, Cardmarket, BrickLink, and UK retail availability."
        )

        prompt = f"""You are a UK physical retail arbitrage market researcher (trading cards, clothes, LEGO, toys, electronics, home/kitchen, clearance/price errors).
Research ACTUAL RECENT SOLD PRICES in GBP (£) in the United Kingdom for this item.
CRITICAL RULES:
1. Ignore unsold asking/listing prices. Only use verified SOLD / completed transactions from eBay UK, Vinted UK, Cardmarket, BrickLink, or Depop UK.
2. For EVERY sold comp, include the exact marketplace where it sold, the exact date and time if available (e.g. "12 Dec 2026, 14:35 GMT" or "11 Dec 2026"), condition, and sold price in GBP.
3. URL RULE (CRITICAL): ONLY put a URL in "url" if that EXACT full URL appeared verbatim in the pre-fetched eBay listings or Google Search results. NEVER invent, guess, or fabricate eBay /itm/ IDs or example URLs — set "url": "" if you do not have an exact verified URL.
4. Check current UK retail stock availability (Argos, Currys, John Lewis, Amazon UK, Smyths, etc.) via Google Search.
5. Be conservative when estimating avg_sold_price_gbp.

Item Details:
- Title: {extracted.title}
- Brand: {extracted.brand}
- SKU/Model: {extracted.sku}
- Buy Price: £{extracted.buy_price_gbp}
- Retailer: {extracted.retailer}
- Buy URL: {extracted.buy_url}

Live eBay UK Sold Listings Pre-Fetched:
{ebay_context}

Return ONLY a single raw JSON object with this exact schema:
{{
  "avg_sold_price_gbp": 125.00,
  "comps": [
    {{
      "marketplace": "eBay UK",
      "sold_date": "12 Dec 2026, 14:35 GMT",
      "condition": "New / Sealed",
      "price_gbp": 128.00,
      "title": "Sold listing title",
      "url": ""
    }}
  ],
  "value_driver": "Concise explanation of why it sells above buy price (e.g. discontinued SKU, limited release, underpriced Vinted listing, retail pricing error).",
  "sell_through_velocity": "How fast units are selling (e.g. 'High — 15+ sold in past 7 days on eBay UK').",
  "risk_liquidity_notes": "Return window notes, condition/authenticity checks, or saturation risk.",
  "retail_availability": "Current UK retail stock status across major UK retailers."
}}
"""
        text, sources = await self._generate_grounded(
            model=self.settings.gemini_research_model,
            prompt=prompt,
            use_search=True,
        )
        data = extract_json_object(text)
        comps = _merge_comps(ebay_comps, data.get("comps") or [], grounding_sources=sources)
        avg_sold = _resolve_avg_sold_price(data.get("avg_sold_price_gbp"), comps)

        return MarketResearchResult(
            avg_sold_price_gbp=avg_sold,
            comps=comps,
            value_driver=str(data.get("value_driver") or "Market demand above current buy price.").strip(),
            sell_through_velocity=str(data.get("sell_through_velocity") or "Moderate").strip(),
            risk_liquidity_notes=str(data.get("risk_liquidity_notes") or "Verify condition and return policy before purchasing.").strip(),
            retail_availability=str(data.get("retail_availability") or "Check UK retailer stock.").strip(),
            sources=sources,
            model_used=f"{self.settings.gemini_extraction_model} -> {self.settings.gemini_research_model} (search)",
        )

    def _cannot_reach_bar(
        self, extracted: ExtractedLead, comps: list[SoldCompItem], runtime_settings: AppSettings
    ) -> bool:
        """True when 2+ eBay sales exist and selling at the highest of them still misses the profit bar."""
        prices = [c.price_gbp for c in comps if c.price_gbp > 0]
        if len(prices) < max(self.settings.skip_search_min_comps, 2) or not extracted.buy_price_gbp:
            return False
        best = calculate_uk_roi(
            buy_price_gbp=extracted.buy_price_gbp,
            avg_sold_price_gbp=max(prices),
            fee_pct=runtime_settings.platform_fee_pct,
            shipping_gbp=runtime_settings.default_shipping_gbp,
            min_roi_pct=runtime_settings.min_roi_pct,
            min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
        )
        return not best.qualified

    def result_from_ebay_comps(
        self, extracted: ExtractedLead, comps: list[SoldCompItem], *, from_photo: bool
    ) -> MarketResearchResult:
        """Price straight from matching eBay UK sold listings: no AI call, no search fee."""
        prices = [c.price_gbp for c in comps if c.price_gbp > 0]
        value, how = realistic_of(comps)
        n = len(prices)
        matched = "the listing photo" if from_photo else "the listing description"
        low, high = (min(prices), max(prices)) if prices else (0.0, 0.0)
        return MarketResearchResult(
            avg_sold_price_gbp=value,
            comps=list(comps),
            value_driver=(
                f"Priced from {n} recent eBay UK sold listing{'s' if n != 1 else ''} that match {matched} "
                f"(realistic £{value:.2f}, range £{low:.2f}–£{high:.2f})." + (f" {how}" if how else "")
            ),
            sell_through_velocity=f"{n} matching sale{'s' if n != 1 else ''} in eBay UK's recent sold results.",
            risk_liquidity_notes="Check condition, size and authenticity against the sold listings before buying.",
            retail_availability="Not checked (no AI search was needed for this price).",
            sources=[],
            model_used=f"eBay UK sold listings ({self.settings.gemini_extraction_model} for identification only)",
        )

    async def enrich_qualifying_report(
        self,
        extracted: ExtractedLead,
        tier1: MarketResearchResult,
        roi: ROIMetrics,
    ) -> MarketResearchResult:
        """Tier 2 (research model) with Google Search Grounding: deep report for qualifying flips (off by default)."""
        prompt = f"""You are a senior UK retail arbitrage analyst writing an actionable Deal Report for a QUALIFYING flip.
Use Google Search to double-check recent UK sold comps (eBay UK, Vinted UK, Cardmarket, BrickLink) with exact marketplace and sold date/time.
URL RULE (CRITICAL): ONLY include "url" if you observed that exact full URL verbatim in search results or Initial Comps. NEVER guess or fabricate eBay /itm/ IDs — leave "url": "" if unsure.

Item: {extracted.title} | Brand: {extracted.brand} | SKU: {extracted.sku}
Retailer: {extracted.retailer} | Buy Price: £{roi.buy_price_gbp:.2f}
Initial Avg Sold Price: £{roi.avg_sold_price_gbp:.2f} | Est. Net Profit: £{roi.net_profit_gbp:.2f} ({roi.net_roi_pct:.1f}% ROI)

Initial Comps:
{json.dumps([c.model_dump() for c in tier1.comps], indent=2)}

Return ONLY a single raw JSON object with this exact schema:
{{
  "avg_sold_price_gbp": {roi.avg_sold_price_gbp:.2f},
  "comps": [
    {{
      "marketplace": "eBay UK",
      "sold_date": "12 Dec 2026, 14:35 GMT",
      "condition": "New",
      "price_gbp": 128.00,
      "title": "Sold listing title",
      "url": ""
    }}
  ],
  "value_driver": "2-3 sentence sharp explanation of WHY this item is worth more (limited release, discontinued SKU, pricing error, seasonal demand, or underpriced listing).",
  "sell_through_velocity": "Specific sell-through velocity & demand cadence across UK marketplaces.",
  "risk_liquidity_notes": "Specific UK return policy notes, saturation/restock risk, authenticity checks, and exit strategy.",
  "retail_availability": "Current stock status across UK retailers."
}}
"""
        try:
            text, sources = await self._generate_grounded(
                model=self.settings.gemini_research_model,
                prompt=prompt,
                use_search=True,
            )
            data = extract_json_object(text)
            merged_comps = _merge_comps(tier1.comps, data.get("comps") or [], grounding_sources=sources)
            avg_sold = _resolve_avg_sold_price(data.get("avg_sold_price_gbp"), merged_comps)
            combined_sources = _dedup_sources(tier1.sources + sources)
            return MarketResearchResult(
                avg_sold_price_gbp=avg_sold,
                comps=merged_comps,
                value_driver=str(data.get("value_driver") or tier1.value_driver).strip(),
                sell_through_velocity=str(data.get("sell_through_velocity") or tier1.sell_through_velocity).strip(),
                risk_liquidity_notes=str(data.get("risk_liquidity_notes") or tier1.risk_liquidity_notes).strip(),
                retail_availability=str(data.get("retail_availability") or tier1.retail_availability).strip(),
                sources=combined_sources,
                model_used=f"{self.settings.gemini_extraction_model} -> {self.settings.gemini_research_model} (deep report)",
            )
        except Exception as exc:
            logger.warning(
                "Tier 2 report model (%s) failed, retaining Tier 1 report: %s",
                self.settings.gemini_research_model,
                exc,
            )
            return tier1

    async def analyze_lead(
        self,
        lead: NormalizedLead,
        runtime_settings: AppSettings,
    ) -> LeadAnalysis | None:
        """Execute the full two-tier analysis pipeline for a normalized Discord lead."""
        images: list[ListingImage] = []
        if self.settings.vision_enabled:
            try:
                images = await fetch_listing_images(
                    lead.image_urls,
                    buy_url=lead.urls[0] if lead.urls else "",
                    max_images=self.settings.vision_max_images,
                    max_mb=self.settings.vision_max_image_mb,
                )
            except Exception as exc:  # photos are a bonus; never lose the lead over them
                logger.info("Listing photos unavailable for #%s: %s", lead.channel_name, exc)
        extracted = await self.extract_lead(lead, images)
        if not extracted.is_product_lead or not extracted.title or not extracted.buy_price_gbp or extracted.buy_price_gbp <= 0:
            logger.info("Lead from #%s skipped after Tier 1 extraction (not a valid priced product).", lead.channel_name)
            return None
        if lead.sold_query and not extracted.is_bundle:
            extracted.search_query = lead.sold_query  # already looked up: no second eBay search
        number = lego.number_in_post(lead.unified_text, lead.urls)
        if number and not extracted.is_bundle and lego.is_lego_set(extracted.title, extracted.brand) \
                and not lego.is_accessory(extracted.title) and not lego.post_is_accessory(lead.unified_text):
            extracted.search_query = f"lego {number}"
        # a number the post doesn't give was guessed, unless it was read from the listing's photos (then the photo says what it is, and of the post only its title)
        said = None if extracted.used_image and not number else lead.unified_text
        about = said if said is not None else next((line for line in lead.unified_text.splitlines() if line.lstrip(" *").startswith("Title:")), lego._named_line(lead.unified_text).split("£")[0])
        self._no_lego_price(extracted, number or (lego.number_in(f"LEGO {extracted.sku}", extracted.title) if extracted.used_image else ""), about)
        analysis = await self.analyze_extracted(extracted, runtime_settings, images=images)
        return lego.enforce(analysis, runtime_settings, said, lead.urls)

    async def analyze_image(
        self,
        image_bytes: bytes,
        mime_type: str,
        runtime_settings: AppSettings,
    ) -> LeadAnalysis | None:
        """Shelf scanner pipeline: vision extraction -> UK comps -> payout matrix -> saturation."""
        extracted = await self.extract_from_image(image_bytes, mime_type)
        if not extracted.is_product_lead or not extracted.title or not extracted.buy_price_gbp or extracted.buy_price_gbp <= 0:
            return None
        photo = [ListingImage(url="", data=image_bytes, mime_type=mime_type)]
        number = lego.number_in(f"LEGO {extracted.sku}", extracted.title)
        if number and lego.is_lego_set(extracted.title, extracted.brand) and not lego.is_accessory(extracted.title):
            extracted.search_query = f"lego {number}"
        self._no_lego_price(extracted, number)
        analysis = await self.analyze_extracted(extracted, runtime_settings, force_saturation_fallback=True, images=photo)
        return lego.enforce(analysis, runtime_settings)

    def _no_lego_price(self, extracted: ExtractedLead, number: str, post: str = "") -> None:
        """Before any search: a LEGO set without its number has no price, and without a web search there is nothing else to say about it."""
        if not self.settings.ai_web_search_enabled and not extracted.is_bundle and (why := lego.not_priced_here(extracted.title, extracted.brand, number, post)):
            raise NoSalesFound(extracted.title, why)

    async def analyze_extracted(
        self,
        extracted: ExtractedLead,
        runtime_settings: AppSettings,
        *,
        force_saturation_fallback: bool = False,
        images: list[ListingImage] | None = None,
    ) -> LeadAnalysis:
        if extracted.is_bundle:
            return await self.analyze_bundle(extracted, runtime_settings, images=images, scan=force_saturation_fallback)
        from app.services.postage import with_postage

        # postage sized to the item: a booster pack goes as a large letter, an Ultra Premium Collection as a parcel
        runtime_settings = with_postage(runtime_settings, extracted.title, extracted.buy_price_gbp, extracted.category)
        ebay_query = extracted.search_query or f"{extracted.brand} {extracted.title} {extracted.sku}".strip()
        # The Apify allowance (real sold prices when home can't read eBay) goes on leads worth checking
        no_search_scan = force_saturation_fallback and not self.settings.ai_web_search_enabled  # a cheap thing in a photo: there is nobody else to ask
        paid = no_search_scan or (extracted.buy_price_gbp or 0) >= self.settings.apify_min_buy_gbp
        ebay_comps = await fetch_ebay_uk_sold_comps(ebay_query, paid_fallback=paid)
        if self._cannot_reach_bar(extracted, ebay_comps, runtime_settings):
            # Even the dearest eBay sale wouldn't clear the profit bar: price it from eBay and stop, no more AI calls
            ebay_comps, rejected = ebay_comps, 0
        else:
            ebay_comps, rejected = await self.filter_comps_to_listing(extracted, ebay_comps, images)

        # Google Search grounding is the expensive call: only pay for it when eBay's own sold results can't price this
        enough_ebay = bool(ebay_comps) and len(ebay_comps) >= max(self.settings.skip_search_min_comps, 1)
        if enough_ebay:
            tier1_result = self.result_from_ebay_comps(extracted, ebay_comps, from_photo=bool(images))
        elif self.can_search():
            tier1_result = await self.research_sold_prices(extracted, ebay_comps)
        elif ebay_comps:
            tier1_result = self.result_from_ebay_comps(extracted, ebay_comps, from_photo=bool(images))
        else:
            raise NoSalesFound(extracted.title, ebay_uk.no_sales_why(
                ebay_query, unasked="" if paid else f"what costs under £{self.settings.apify_min_buy_gbp:.0f} is not looked up on eBay here"))
        roi = calculate_uk_roi(
            buy_price_gbp=extracted.buy_price_gbp,
            avg_sold_price_gbp=tier1_result.avg_sold_price_gbp,
            fee_pct=runtime_settings.platform_fee_pct,
            shipping_gbp=runtime_settings.default_shipping_gbp,
            min_roi_pct=runtime_settings.min_roi_pct,
            min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
        )

        final_result = tier1_result
        if (
            roi.qualified
            and self.settings.report_tier2_enabled
            and self.can_search()
        ):
            final_result = await self.enrich_qualifying_report(extracted, tier1_result, roi)
            roi = calculate_uk_roi(
                buy_price_gbp=extracted.buy_price_gbp,
                avg_sold_price_gbp=final_result.avg_sold_price_gbp,
                fee_pct=runtime_settings.platform_fee_pct,
                shipping_gbp=runtime_settings.default_shipping_gbp,
                min_roi_pct=runtime_settings.min_roi_pct,
                min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
            )

        # Live-verify comp URLs and fetch saturation counts concurrently
        # Comps scraped from eBay's own sold results already carry real /itm/ links; only check the AI-supplied ones
        scraped_urls = {c.url for c in ebay_comps if c.url}

        async def _checked(comp: SoldCompItem) -> str:
            if comp.url in scraped_urls:
                return comp.url
            return await verify_listing_url(comp.url, buy_url=extracted.buy_url)

        verify_task = asyncio.gather(*(_checked(c) for c in final_result.comps))
        # On CompsAPI's paid plan the market check before the alert counts live listings, faster than this
        quick = not force_saturation_fallback and ebay_uk.COMPSAPI is not None and ebay_uk.COMPSAPI.paid_plan
        saturation_task = _no_saturation() if quick else self.research_saturation(
            extracted,
            allow_ai_fallback=(
                (self.settings.saturation_ai_fallback and roi.qualified) or force_saturation_fallback
            ) and self.can_search(),
        )
        verified_urls, saturation = await asyncio.gather(verify_task, saturation_task)
        for comp, live_url in zip(final_result.comps, verified_urls):
            comp.url = live_url
        final_result.comps.sort(key=lambda c: 0 if c.url else 1)  # sales you can open first

        # Price from sales the user can open when there are enough of them; otherwise it stays an AI estimate
        real_median, _ = verified_median(final_result.comps)
        if real_median is not None and real_median != roi.avg_sold_price_gbp:
            final_result.avg_sold_price_gbp = real_median
            roi = calculate_uk_roi(
                buy_price_gbp=extracted.buy_price_gbp,
                avg_sold_price_gbp=real_median,
                fee_pct=runtime_settings.platform_fee_pct,
                shipping_gbp=runtime_settings.default_shipping_gbp,
                min_roi_pct=runtime_settings.min_roi_pct,
                min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
            )
        final_result.price_basis, final_result.price_basis_note = classify_single(
            final_result.comps, query=ebay_query, model="Gemini" if self.settings.ai_web_search_enabled else ""
        )
        final_result.comps_rejected = rejected
        if rejected:
            final_result.price_basis_note += (
                f" {rejected} eBay result{'s' if rejected != 1 else ''} that didn't match the listing "
                f"{'photo' if images else 'description'} {'were' if rejected != 1 else 'was'} left out."
            )

        payout = compute_payout_matrix(
            roi.buy_price_gbp,
            roi.avg_sold_price_gbp,
            FeeConfig.from_settings(runtime_settings),
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
        )
        return LeadAnalysis(extracted, final_result, roi, payout, saturation)

    async def research_bundle(self, extracted: ExtractedLead, images: list[ListingImage] | None = None, *, scan: bool = False) -> MarketResearchResult:
        """Price every item in a bundle on its own: eBay UK sold scrape per item + one grounded Gemini pass.
        ``scan``: a photo somebody took, so its first few items get a paid eBay search each when there is no web search to ask."""
        items = [i.model_copy(deep=True) for i in extracted.items[: max(1, self.settings.bundle_max_items)]]
        for item in items:
            number = lego.number_in(f"LEGO {item.identifier}", item.name)
            if number and lego.is_lego_set(item.name, item.brand) and not lego.is_accessory(item.name):
                item.search_query = f"lego {number}"
            if scan and not self.settings.ai_web_search_enabled and (why := lego.not_priced_here(item.name, item.brand, number)):
                raise NoSalesFound(extracted.title, f"{why} ({item.name})")
        if scan and not self.settings.ai_web_search_enabled and len(items) > SCAN_SEARCHES:  # before the first search: without a price for each there is none
            raise NoSalesFound(extracted.title, f"there are more than {SCAN_SEARCHES} things in the photo: take them a few at a time")
        sem = asyncio.Semaphore(3)  # polite to eBay

        async def _scrape(item: BundleItem, paid: bool) -> list[SoldCompItem]:
            async with sem:
                try:
                    return await fetch_ebay_uk_sold_comps(item.search_query, max_items=6, paid_fallback=paid)
                except Exception:
                    return []

        scraped = await asyncio.gather(*(_scrape(i, scan and not self.settings.ai_web_search_enabled) for i in items))

        async def _relevant(item: BundleItem, comps: list[SoldCompItem]) -> tuple[list[SoldCompItem], int]:
            async with sem:
                return await self.filter_comps_to_listing(extracted, comps, images, item_name=item.name)

        checked = await asyncio.gather(*(_relevant(i, c) for i, c in zip(items, scraped)))
        scraped = [kept for kept, _ in checked]
        bundle_rejected = sum(r for _, r in checked)
        item_context = [
            {
                "index": n,
                "name": item.name,
                "identifier": item.identifier,
                "quantity": item.quantity,
                "condition": item.condition,
                "search_query": item.search_query,
                "scraped_ebay_uk_sold": [c.model_dump() for c in comps],
            }
            for n, (item, comps) in enumerate(zip(items, scraped))
        ]
        prompt = f"""You are a UK resale pricing analyst. A seller is offering this BUNDLE as one listing:
"{extracted.title}" for £{extracted.buy_price_gbp} on {extracted.retailer} ({extracted.buy_url}).
The items were identified from the listing photos. Price EACH ITEM ON ITS OWN using actual recent UK SOLD prices
(eBay UK sold/completed, Vinted UK, Cardmarket, BrickLink). Use Google Search plus the scraped eBay UK sold listings below.
RULES:
1. Ignore asking prices. Only sold/completed prices, per single unit, in matching condition.
2. If an item can't be identified precisely enough to price, give a conservative estimate and say so in "note".
3. URL RULE (CRITICAL): ONLY put a URL in "url" if that EXACT URL appeared in the scraped listings or your search results. Otherwise "url": "".

Items:
{json.dumps(item_context, indent=2)}

Return ONLY a single raw JSON object:
{{
  "items": [
    {{"index": 0, "unit_sold_price_gbp": 24.50, "note": "short pricing note",
      "comps": [{{"marketplace": "eBay UK", "sold_date": "11 Dec 2026", "condition": "New", "price_gbp": 25.0, "title": "Sold listing title", "url": ""}}]}}
  ],
  "value_driver": "Why the bundle is worth more split up (or not).",
  "sell_through_velocity": "How quickly these items sell individually in the UK.",
  "risk_liquidity_notes": "Splitting effort, condition/authenticity checks, items that are hard to move.",
  "retail_availability": "Whether any of these are still available at UK retail."
}}
"""
        model = self.settings.gemini_research_model
        data: dict[str, Any] = {}
        sources: list[dict[str, str]] = []
        need = max(self.settings.skip_search_min_comps, 1)
        if any(len([c for c in comps if c.price_gbp > 0]) < need for comps in scraped) and self.can_search():
            try:
                text, sources = await self._generate_grounded(model=model, prompt=prompt, use_search=True)
                data = extract_json_object(text)
            except Exception as exc:
                logger.warning("Bundle pricing model failed, using scraped eBay comps only: %s", exc)
        else:
            model = "eBay UK sold listings"

        by_index: dict[int, dict[str, Any]] = {}
        for entry in data.get("items") or []:
            if isinstance(entry, dict):
                try:
                    by_index[int(entry.get("index"))] = entry
                except (TypeError, ValueError):
                    continue

        all_comps: list[SoldCompItem] = []
        for n, (item, comps) in enumerate(zip(items, scraped)):
            ai = by_index.get(n, {})
            item.comps = _merge_comps(comps, ai.get("comps") or [])[:5]
            scraped_prices = [c.price_gbp for c in comps if c.price_gbp > 0]
            if len(scraped_prices) >= 2:
                item.est_price_gbp = realistic_of(comps)[0]
                item.price_source = "ebay_sold"
            else:
                try:
                    item.est_price_gbp = round(max(float(ai.get("unit_sold_price_gbp") or 0), 0.0), 2)
                except (TypeError, ValueError):
                    item.est_price_gbp = 0.0
                if item.est_price_gbp <= 0 and scraped_prices:
                    item.est_price_gbp = round(scraped_prices[0], 2)
                item.price_source = "ai_estimate" if item.est_price_gbp > 0 else ""
            lego.check_bundle_item(item)
            for comp in item.comps:
                tagged = comp.model_copy()
                tagged.title = f"[{item.name[:50]}] {comp.title}".strip()[:280]
                all_comps.append(tagged)

        total = round(sum(i.subtotal_gbp for i in items), 2)
        return MarketResearchResult(
            avg_sold_price_gbp=total,
            comps=all_comps,
            value_driver=str(data.get("value_driver") or f"Bundle of {len(items)} items priced individually.").strip(),
            sell_through_velocity=str(data.get("sell_through_velocity") or "Varies by item.").strip(),
            risk_liquidity_notes=str(data.get("risk_liquidity_notes") or "Selling items separately takes more listings and postage.").strip(),
            retail_availability=str(data.get("retail_availability") or "Check UK retailer stock.").strip(),
            sources=_dedup_sources(sources),
            model_used=f"{self.settings.gemini_extraction_model} (vision) -> {model} (bundle)" if extracted.used_image else f"{self.settings.gemini_extraction_model} -> {model} (bundle)",
            bundle_items=items,
            comps_rejected=bundle_rejected,
        )

    async def analyze_bundle(
        self, extracted: ExtractedLead, runtime_settings: AppSettings, images: list[ListingImage] | None = None, *, scan: bool = False
    ) -> LeadAnalysis:
        """Bundle: resale value = sum of each item's own UK sold price; ROI against the single bundle price."""
        result = await self.research_bundle(extracted, images=images, scan=scan)
        if not self.settings.ai_web_search_enabled and not all(i.est_price_gbp > 0 for i in result.bundle_items):
            unpriced = [i.search_query for i in result.bundle_items if i.est_price_gbp <= 0]
            raise NoSalesFound(extracted.title, ebay_uk.no_sales_why(  # counted as £0 they would make a loss of it
                *unpriced, unasked="" if scan else "several things sold together are not looked up on eBay here"))
        roi = calculate_uk_roi(
            buy_price_gbp=extracted.buy_price_gbp,
            avg_sold_price_gbp=result.avg_sold_price_gbp,
            fee_pct=runtime_settings.platform_fee_pct,
            # split up, each distinct item goes out as its own parcel (identical units can share one)
            shipping_gbp=bundle_parcel_rate(extracted, runtime_settings, self.settings) * max(1, len(result.bundle_items)),
            min_roi_pct=runtime_settings.min_roi_pct,
            min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0,
        )

        scraped_urls = {c.url for i in result.bundle_items for c in i.comps if c.url and "/itm/" in c.url}

        async def _checked(comp: SoldCompItem) -> str:
            if not comp.url or comp.url in scraped_urls:
                return comp.url
            return await verify_listing_url(comp.url, buy_url=extracted.buy_url)

        flat = [c for i in result.bundle_items for c in i.comps]
        verified = await asyncio.gather(*(_checked(c) for c in flat + result.comps))
        for comp, url in zip(flat + result.comps, verified):
            comp.url = url
        result.comps.sort(key=lambda c: 0 if c.url else 1)
        result.price_basis, result.price_basis_note = classify_bundle(result.bundle_items, web=self.settings.ai_web_search_enabled)
        if result.comps_rejected:
            result.price_basis_note += (
                f" {result.comps_rejected} eBay result{'s' if result.comps_rejected != 1 else ''} that didn't match "
                f"the items in the {'photo' if images else 'listing'} {'were' if result.comps_rejected != 1 else 'was'} left out."
            )

        payout = compute_payout_matrix(
            roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime_settings), cashback_pct=getattr(runtime_settings, "default_cashback_pct", 0.0) or 0.0
        )
        return LeadAnalysis(extracted, result, roi, payout, SaturationResult())


def _extracted_from_dict(data: dict[str, Any], *, fallback_url: str) -> ExtractedLead:
    raw_price = data.get("buy_price_gbp")
    try:
        price = float(str(raw_price).replace("£", "").replace(",", "")) if raw_price not in (None, "") else None
    except (TypeError, ValueError):
        price = None
    return ExtractedLead(
        is_product_lead=bool(data.get("is_product_lead", False)),
        title=str(data.get("title") or "").strip(),
        brand=str(data.get("brand") or "Unknown").strip(),
        sku=str(data.get("sku") or "N/A").strip(),
        buy_price_gbp=price,
        retailer=str(data.get("retailer") or "Unknown Retailer").strip(),
        buy_url=_web_address(data.get("buy_url")) or fallback_url.strip(),
        stock_urgency=str(data.get("stock_urgency") or "Check Stock").strip(),
        search_query=str(data.get("search_query") or data.get("title") or "").strip(),
        category=str(data.get("category") or "").strip().lower(),
        items=_items_from_list(data.get("items")),
    )


def _web_address(value: Any) -> str:
    """The AI's link if it is one. It becomes a button on the page, so "javascript:…" or a bare name is left out."""
    url = str(value or "").strip()
    return url[:2000] if url.lower().startswith(("https://", "http://")) and host_of(url) else ""


def _items_from_list(raw: Any, limit: int = 20) -> list[BundleItem]:
    items: list[BundleItem] = []
    if not isinstance(raw, list):
        return items
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        try:
            qty = max(1, min(int(float(entry.get("quantity") or 1)), 99))
        except (TypeError, ValueError):
            qty = 1
        identifier = str(entry.get("identifier") or "").strip()
        if identifier.upper() in ("N/A", "NA", "NONE", "UNKNOWN"):
            identifier = ""
        brand = str(entry.get("brand") or "").strip()
        query = str(entry.get("search_query") or "").strip() or " ".join(x for x in (brand, name, identifier) if x)
        items.append(BundleItem(
            name=name[:160], brand=brand[:80], identifier=identifier[:80], quantity=qty,
            condition=str(entry.get("condition") or "").strip()[:64], search_query=query[:120],
        ))
    return items[:limit]


def _merge_comps(
    existing: list[SoldCompItem],
    raw_items: list[dict[str, Any]],
    *,
    grounding_sources: list[dict[str, Any]] | None = None,
) -> list[SoldCompItem]:
    merged: list[SoldCompItem] = []
    seen: set[tuple[str, float, str]] = set()
    for comp in existing:
        key = (comp.marketplace.lower(), round(comp.price_gbp, 2), comp.title.lower()[:60])
        if key not in seen:
            seen.add(key)
            merged.append(comp)

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        try:
            price = round(float(item.get("price_gbp", 0)), 2)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        # Keep only a URL the model gave for this exact sale. Search-grounding redirects are the same for every
        # row and don't open the sale, so they are dropped and the row is shown as an unverified estimate.
        raw_url = str(item.get("url") or "").strip()
        if not raw_url.startswith("http") or "vertexaisearch" in raw_url or "/sch/" in raw_url:
            raw_url = ""
        mp = marketplace_from_url(raw_url, str(item.get("marketplace") or "eBay UK"))[:64]  # label follows the link
        comp = SoldCompItem(
            marketplace=mp,
            sold_date=str(item.get("sold_date") or "Recent")[:96],
            condition=str(item.get("condition") or "New")[:64],
            price_gbp=price,
            title=str(item.get("title") or "")[:280],
            url=raw_url,
        )
        key = (comp.marketplace.lower(), comp.price_gbp, comp.title.lower()[:60])
        if key not in seen:
            seen.add(key)
            merged.append(comp)

    return merged[:12]


async def _no_images() -> list:
    return []


def bundle_parcel_rate(extracted: ExtractedLead, runtime_settings: AppSettings, settings: Settings) -> float:
    """Cards go as a large letter; everything else at the user's tracked-postage default."""
    if (extracted.category or "").lower() == "trading_cards":
        return round(settings.card_postage_gbp, 2)
    return round(runtime_settings.default_shipping_gbp, 2)


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _resolve_avg_sold_price(reported_avg: Any, comps: list[SoldCompItem]) -> float:
    """Realistic sold price: the comps (outliers left out, never a plain mean), and never above the AI's own figure."""
    try:
        parsed = float(reported_avg)
    except (TypeError, ValueError):
        parsed = 0.0
    prices = [c.price_gbp for c in comps if c.price_gbp > 0]
    from_comps = realistic_of(comps)[0] if prices else 0.0
    if parsed > 0 and prices:
        return round(min(parsed, from_comps), 2)  # one real sale still caps the AI's figure
    if parsed > 0:
        return round(parsed, 2)
    return from_comps


def _dedup_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for src in sources:
        url = _web_address(src.get("url"))
        if url and url not in seen:
            seen.add(url)
            unique.append({"title": str(src.get("title") or url), "url": url})
    return unique
