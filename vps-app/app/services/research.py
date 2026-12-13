"""Two-tier Gemini market research & deterministic UK ROI engine.

Tier 1 (GEMINI_MODEL, default gemini-3.5-flash-lite):
  - Extracts structured product metadata from the normalized Discord lead.
  - Performs grounded UK sold-price research using tools=[{"google_search": {}}]
    combined with live eBay UK Completed & Sold comps.

Deterministic Server-Side ROI Engine:
  - Computes platform fees, tracked postage, net profit (£), and net ROI (%).
  - Applies live runtime qualification gates (min_roi_pct & min_net_profit_gbp).

Tier 2 (GEMINI_REPORT_MODEL, default gemini-4-neon):
  - Triggered ONLY on qualifying flips to produce the deep high-conviction Deal Report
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
from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services.ebay_uk import fetch_ebay_uk_listing_counts, fetch_ebay_uk_sold_comps, verify_listing_url
from app.services.payouts import FeeConfig, PayoutMatrix, compute_payout_matrix

logger = logging.getLogger("resell-intel.research")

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


def calculate_uk_roi(
    *,
    buy_price_gbp: float,
    avg_sold_price_gbp: float,
    fee_pct: float,
    shipping_gbp: float,
    min_roi_pct: float,
    min_net_profit_gbp: float,
) -> ROIMetrics:
    """Deterministically calculate UK resale net profit (£), ROI (%), qualification, and reason."""
    buy = round(max(float(buy_price_gbp), 0.0), 2)
    avg_sold = round(max(float(avg_sold_price_gbp), 0.0), 2)
    fee_rate = max(float(fee_pct), 0.0)
    ship = round(max(float(shipping_gbp), 0.0), 2)

    fee_amount = round(avg_sold * (fee_rate / 100.0), 2)
    net_profit = round(avg_sold - buy - fee_amount - ship, 2)
    net_roi = round((net_profit / buy) * 100.0, 1) if buy > 0 else 0.0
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
        disqualification_reason=reason,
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

    def __init__(self, settings: Settings, genai_client: Any | None = None) -> None:
        self.settings = settings
        self._client = genai_client

    def _get_client(self) -> Any:
        if self._client is None:
            if not self.settings.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured")
            self._client = genai.Client(api_key=self.settings.gemini_api_key)
        return self._client

    async def _generate_grounded(self, *, model: str, prompt: str, use_search: bool) -> tuple[str, list[dict[str, str]]]:
        """Run a google-genai call without deprecated sampling params or JSON-mode/tool conflicts."""
        client = self._get_client()

        def _call() -> Any:
            config = (
                types.GenerateContentConfig(tools=[{"google_search": {}}])
                if use_search
                else types.GenerateContentConfig()
            )
            return client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )

        response = await asyncio.to_thread(_call)
        text = getattr(response, "text", None) or ""
        sources = _extract_grounding_sources(response) if use_search else []
        return text, sources

    async def extract_lead(self, lead: NormalizedLead) -> ExtractedLead:
        """Tier 1 (gemini-3.5-flash-lite): Extract structured product fields from a Discord lead."""
        prompt = f"""You are a UK physical retail arbitrage lead parser.
Analyze the following Discord monitor message from #{lead.channel_name} ({lead.guild_name}) and extract the product details.
STRICT EXCLUSIONS — set "is_product_lead": false if the message is:
- Non-product chatter, announcement, giveaway, or missing a concrete purchasable item
- Event, concert, festival, theatre, show, or sports TICKETS (e.g. Ticketmaster, AXS, SeeTickets, Live Nation, StubHub, Viagogo)
- Footwear of any kind (trainers, cleats, boots, running footwear)

Focus on physical arbitrage goods: trading cards (TCG), clothes & outerwear, LEGO & toys, collectibles, electronics, gaming hardware, home/kitchen, and clearance/price errors.

Return ONLY a single raw JSON object (no markdown commentary outside the JSON) matching this exact schema:
{{
  "is_product_lead": true,
  "category": "One of: trading_cards, clothes, lego_toys, retail_tech, other",
  "title": "Exact item title including edition/model if stated",
  "brand": "Brand name",
  "sku": "SKU, model number, EAN, or ASIN if present, else N/A",
  "buy_price_gbp": 79.99,
  "retailer": "UK retailer or platform name (e.g. Vinted UK, Argos, Currys, John Lewis, Amazon UK, Smyths)",
  "buy_url": "Direct product purchase URL from the message, or empty string",
  "stock_urgency": "Short urgency label e.g. 'Low Stock / Act Fast', 'Live Listing', 'Price Error', or 'Check Stock'",
  "search_query": "Best concise search query to find exact UK sold listings on eBay UK / Vinted UK"
}}

Discord Message:
{lead.unified_text}

Extracted URLs:
{json.dumps(lead.urls)}
"""
        text, _ = await self._generate_grounded(
            model=self.settings.gemini_model,
            prompt=prompt,
            use_search=False,
        )
        data = extract_json_object(text)
        return _extracted_from_dict(data, fallback_url=lead.urls[0] if lead.urls else "")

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
  "sku": "Model number, set number, EAN or barcode digits if visible, else N/A",
  "buy_price_gbp": 19.99,
  "retailer": "Store name if visible on the label (e.g. Tesco, Argos, B&M, TK Maxx), else In-Store",
  "buy_url": "",
  "stock_urgency": "In-Store Clearance",
  "search_query": "Best concise query to find UK sold listings on eBay UK / Vinted UK"
}"""
        client = self._get_client()

        def _call() -> Any:
            return client.models.generate_content(
                model=self.settings.gemini_model,
                contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt],
                config=types.GenerateContentConfig(),
            )

        response = await asyncio.to_thread(_call)
        data = extract_json_object(getattr(response, "text", None) or "")
        extracted = _extracted_from_dict(data, fallback_url="")
        if extracted.retailer == "Unknown Retailer":
            extracted.retailer = "In-Store"
        return extracted

    async def research_saturation(self, extracted: ExtractedLead, *, allow_ai_fallback: bool) -> SaturationResult:
        """eBay UK active vs 90-day sold counts, with gemini-4-neon Search Grounding fallback when eBay blocks."""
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
                model=self.settings.gemini_report_model or self.settings.gemini_model,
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
        """Tier 1 (gemini-3.5-flash-lite) with Google Search Grounding: UK sold-price check."""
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
            model=self.settings.gemini_model,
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
            model_used=self.settings.gemini_model,
        )

    async def enrich_qualifying_report(
        self,
        extracted: ExtractedLead,
        tier1: MarketResearchResult,
        roi: ROIMetrics,
    ) -> MarketResearchResult:
        """Tier 2 (gemini-4-neon) with Google Search Grounding: Deep report for qualifying flips."""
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
                model=self.settings.gemini_report_model,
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
                model_used=f"{self.settings.gemini_model} -> {self.settings.gemini_report_model}",
            )
        except Exception as exc:
            logger.warning(
                "Tier 2 report model (%s) failed, retaining Tier 1 report: %s",
                self.settings.gemini_report_model,
                exc,
            )
            return tier1

    async def analyze_lead(
        self,
        lead: NormalizedLead,
        runtime_settings: AppSettings,
    ) -> LeadAnalysis | None:
        """Execute the full two-tier analysis pipeline for a normalized Discord lead."""
        extracted = await self.extract_lead(lead)
        if not extracted.is_product_lead or not extracted.title or not extracted.buy_price_gbp or extracted.buy_price_gbp <= 0:
            logger.info("Lead from #%s skipped after Tier 1 extraction (not a valid priced product).", lead.channel_name)
            return None
        return await self.analyze_extracted(extracted, runtime_settings)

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
        return await self.analyze_extracted(extracted, runtime_settings, force_saturation_fallback=True)

    async def analyze_extracted(
        self,
        extracted: ExtractedLead,
        runtime_settings: AppSettings,
        *,
        force_saturation_fallback: bool = False,
    ) -> LeadAnalysis:
        ebay_query = extracted.search_query or f"{extracted.brand} {extracted.title} {extracted.sku}".strip()
        ebay_comps = await fetch_ebay_uk_sold_comps(ebay_query)

        tier1_result = await self.research_sold_prices(extracted, ebay_comps)
        roi = calculate_uk_roi(
            buy_price_gbp=extracted.buy_price_gbp,
            avg_sold_price_gbp=tier1_result.avg_sold_price_gbp,
            fee_pct=runtime_settings.platform_fee_pct,
            shipping_gbp=runtime_settings.default_shipping_gbp,
            min_roi_pct=runtime_settings.min_roi_pct,
            min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
        )

        final_result = tier1_result
        if roi.qualified and self.settings.gemini_report_model and self.settings.gemini_report_model != self.settings.gemini_model:
            final_result = await self.enrich_qualifying_report(extracted, tier1_result, roi)
            roi = calculate_uk_roi(
                buy_price_gbp=extracted.buy_price_gbp,
                avg_sold_price_gbp=final_result.avg_sold_price_gbp,
                fee_pct=runtime_settings.platform_fee_pct,
                shipping_gbp=runtime_settings.default_shipping_gbp,
                min_roi_pct=runtime_settings.min_roi_pct,
                min_net_profit_gbp=runtime_settings.min_net_profit_gbp,
            )

        # Live-verify comp URLs and fetch saturation counts concurrently
        # Comps scraped from eBay's own sold results already carry real /itm/ links; only check the AI-supplied ones
        scraped_urls = {c.url for c in ebay_comps if c.url}

        async def _checked(comp: SoldCompItem) -> str:
            if comp.url in scraped_urls:
                return comp.url
            return await verify_listing_url(comp.url, buy_url=extracted.buy_url)

        verify_task = asyncio.gather(*(_checked(c) for c in final_result.comps))
        saturation_task = self.research_saturation(
            extracted, allow_ai_fallback=roi.qualified or force_saturation_fallback
        )
        verified_urls, saturation = await asyncio.gather(verify_task, saturation_task)
        for comp, live_url in zip(final_result.comps, verified_urls):
            comp.url = live_url
        final_result.comps.sort(key=lambda c: 0 if c.url else 1)  # sales you can open first

        payout = compute_payout_matrix(
            roi.buy_price_gbp,
            roi.avg_sold_price_gbp,
            FeeConfig.from_settings(runtime_settings),
            cashback_pct=0.0,
        )
        return LeadAnalysis(extracted, final_result, roi, payout, saturation)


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
        buy_url=str(data.get("buy_url") or fallback_url).strip(),
        stock_urgency=str(data.get("stock_urgency") or "Check Stock").strip(),
        search_query=str(data.get("search_query") or data.get("title") or "").strip(),
        category=str(data.get("category") or "").strip().lower(),
    )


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
        mp = str(item.get("marketplace") or "eBay UK")[:64]
        # Keep only a URL the model gave for this exact sale. Search-grounding redirects are the same for every
        # row and don't open the sale, so they are dropped and the row is shown as an unverified estimate.
        raw_url = str(item.get("url") or "").strip()
        if not raw_url.startswith("http") or "vertexaisearch" in raw_url or "/sch/" in raw_url:
            raw_url = ""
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


def _resolve_avg_sold_price(reported_avg: Any, comps: list[SoldCompItem]) -> float:
    try:
        parsed = float(reported_avg)
        if parsed > 0:
            return round(parsed, 2)
    except (TypeError, ValueError):
        pass

    if comps:
        return round(sum(c.price_gbp for c in comps) / len(comps), 2)
    return 0.0


def _dedup_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for src in sources:
        url = str(src.get("url") or "")
        if url and url not in seen:
            seen.add(url)
            unique.append({"title": str(src.get("title") or url), "url": url})
    return unique
