"""Fast lane: post price against eBay sold prices, no AI (user, 21 Dec: "check against eBay sold prices and that's it,
speed is the priority").

Monitor posts already carry the title, price and shop link. When at least three clean eBay sales match that title by
plain rules, the profit is worked out and alerted at once. Anything doubtful returns None and takes the AI route,
which then reuses the same eBay results instead of paying for a second lookup.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from statistics import quantiles

from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services.ebay_uk import fetch_ebay_uk_sold_comps_checked
from app.services.free_screen import search_phrase
from app.services.monitor_embed import first_shop_url, read_monitor_post, retailer_name
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.price_basis import VERIFIED, WIDE_SPREAD, classify_single, is_verified_url, realistic_price
from app.services.product_memory import title_tokens
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

logger = logging.getLogger("resell-intel.fast-price")

MIN_MATCHES = 3
MAX_MARKUP = 4.0  # selling for over 4x the buy price is more often a wrong match than a miracle: let the AI look
_MULTI_RE = re.compile(r"\b\d+\s*x\b|\bx\s*\d+\b|\bpack\s+of\s+\d+|\bset\s+of\s+\d+|\b\d+\s*(?:pack|pk)\b", re.IGNORECASE)
_USED_RE = re.compile(r"used|pre-?owned|opened|open\s+box|refurb|parts|not\s+working", re.IGNORECASE)
# Words that make an eBay sale a different thing to buy, unless the post says them too
_DIFFERENT = re.compile(
    r"\b(?:cases?|(?:job\s*)?lots?|bundle|joblot|empty|opened|damaged|dented|box\s+only|no\s+box|code|codes|psa|bgs|cgc|ace|"
    r"graded|japanese|korean|chinese|german|french|minifig\w*|instructions|incomplete|spares|replica|custom|used|"
    r"display|acrylic|protector|sleeves?|signed|refurb\w*|proxy|digital|only|left|right|earpiece|pok[eé]mon\s+cent(?:er|re)|edition|anniversary|moc|extension|compatible|mini|jumbo|half|pro|max|plus|ultra|lite)\b",
    re.IGNORECASE,
)


def _model_numbers(tokens: frozenset[str]) -> set[str]:
    """Set numbers and model codes: 75192, wh1000xm5. A year is not one."""
    return {t for t in tokens if any(c.isdigit() for c in t) and len(t) >= 4 and not re.fullmatch(r"20[12]\d", t)}


def is_same_item(title: str, comp: SoldCompItem) -> bool:
    """Strict text match of an eBay sale to the post's title. Unsure means no."""
    want, got = title_tokens(title), title_tokens(comp.title)
    first = re.escape(title.split()[0]) if title.split() else "$^"
    if re.search(rf"\bfor\s+(?:the\s+)?{first}\b", comp.title, re.IGNORECASE):
        return False  # an accessory or lookalike "for Nintendo Switch"
    if {t for t in got if re.fullmatch(r"\d{5}", t)} - want:
        return False  # another set or part number: "LEGO Candle Stick 37762 from set 10316"
    if len(want) < 3 or not got or _USED_RE.search(comp.condition or "") or "Best Offer" in (comp.condition or ""):
        return False
    extra = {w.lower() for w in _DIFFERENT.findall(comp.title)} - {w.lower() for w in _DIFFERENT.findall(title)}
    if extra or bool(_MULTI_RE.search(comp.title)) != bool(_MULTI_RE.search(title)):
        return False
    missing = {w.lower() for w in _DIFFERENT.findall(title)} - {w.lower() for w in _DIFFERENT.findall(comp.title)}
    if missing:
        return False
    models = _model_numbers(want)
    if models and not models <= got:
        return False
    if not {t for t in want if t.isdigit()} <= got:
        return False
    return len(want & got) / len(want) >= (0.4 if models else 0.8)


def _too_spread(prices: list[float]) -> bool:
    """Prices disagree too much to trust. With plenty of sales the middle half decides, so one odd sale can't veto."""
    if len(prices) >= 8:
        q1, _, q3 = quantiles(prices, n=4)
        return q3 > q1 * 1.6
    return max(prices) > min(prices) * WIDE_SPREAD


class FastPrice:
    def __init__(self, settings) -> None:
        self.settings = settings
        self.stats: Counter = Counter()

    async def price(self, lead: NormalizedLead, runtime, speed=None) -> LeadAnalysis | None:
        """A finished analysis from eBay sales alone, or None when it needs the AI."""
        if not getattr(self.settings, "fast_price_enabled", True):
            return None
        text, urls = lead.unified_text or "", list(lead.urls or [])
        post = read_monitor_post(text, urls)
        shop = (post.product_url if post else "") or first_shop_url(text, urls)
        if post is None or not (post.price and post.title and shop) or _MULTI_RE.search(post.title) \
                or len(title_tokens(post.title)) < 3:
            self.stats["needs_ai_unclear_post"] += 1
            return None
        query, started = search_phrase(text), time.monotonic()
        try:
            comps, ok = await fetch_ebay_uk_sold_comps_checked(
                query, max_items=60, paid_fallback=post.price >= self.settings.apify_min_buy_gbp)
        except Exception as exc:
            logger.info("Fast price lookup failed for %r: %s", query, exc)
            comps, ok = [], False
        if speed is not None:
            speed.record_stage("ebay_lookup" if ok else "ebay_lookup_failed", time.monotonic() - started)
        if not ok:
            self.stats["needs_ai_no_ebay"] += 1
            return None
        if comps:
            lead.sold_query = query  # the AI route reuses these results
        matches = [c for c in comps if c.price_gbp > 0 and is_verified_url(c.url) and is_same_item(post.title, c)][:30]  # newest first
        if len(matches) < MIN_MATCHES:
            self.stats["needs_ai_few_matches"] += 1
            return None
        prices = [c.price_gbp for c in matches]
        value, how = realistic_price(prices)
        if _too_spread(prices) or value > post.price * MAX_MARKUP:
            self.stats["needs_ai_odd_prices"] += 1
            return None
        runtime = with_postage(runtime, post.title, post.price)
        cashback = getattr(runtime, "default_cashback_pct", 0.0) or 0.0
        roi = calculate_uk_roi(
            buy_price_gbp=post.price, avg_sold_price_gbp=value, fee_pct=runtime.platform_fee_pct,
            shipping_gbp=runtime.default_shipping_gbp, min_roi_pct=runtime.min_roi_pct,
            min_net_profit_gbp=runtime.min_net_profit_gbp, cashback_pct=cashback)
        basis, note = classify_single(matches, query=query, model="eBay")
        research = MarketResearchResult(
            avg_sold_price_gbp=value, comps=matches[:12], price_basis=basis or VERIFIED, price_basis_note=note,
            value_driver=f"{len(matches)} recent eBay UK sales match this title (£{min(prices):.2f}–£{max(prices):.2f}).",
            sell_through_velocity=f"{len(matches)} matching sales in eBay UK's recent sold results.",
            risk_liquidity_notes="Quick check: matched on the title only. Compare the sold listings before buying.",
            retail_availability="", model_used="eBay UK sold listings (fast check, no AI)",
            comps_rejected=len(comps) - len(matches))
        extracted = ExtractedLead(
            is_product_lead=True, title=post.title[:300], sku=post.asin or "N/A", buy_price_gbp=post.price,
            retailer=post.retailer or retailer_name(shop), buy_url=shop, search_query=query,
            image_url=lead.image_urls[0] if lead.image_urls else "")
        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime),
                                       cashback_pct=cashback)
        self.stats["priced"] += 1
        self.stats["winners"] += int(roi.qualified)
        return LeadAnalysis(extracted, research, roi, payout, SaturationResult())
