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
from app.services import ebay_uk
from app.services.ebay_uk import fetch_ebay_uk_sold_comps_checked
from app.services.monitor_embed import MonitorPost, first_shop_url, read_monitor_post, retailer_name
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.price_basis import VERIFIED, WIDE_SPREAD, classify_single, is_verified_url, realistic_price
from app.services.same_item import agreeing, is_multi, is_same_item, name_length, search_words, title_tokens  # noqa: F401
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

logger = logging.getLogger("resell-intel.fast-price")

MIN_MATCHES = 3
AGREE_SHARE = 0.7
_EXTRAS_RE = re.compile(r"https?://\S+|<[^>]*>|£\s*\d[\d,.]*|^\s*(?:title|product|item|name)\s*:", re.IGNORECASE)
# Any price in pounds, but not "save £50", "£3.99 delivery" or "£10 off"
_POUNDS_RE = re.compile(r"(?<!save )(?<!saving )(?<!delivery )(?<!postage )(?:£\s*(\d[\d,]*(?:\.\d{1,2})?)|\b(\d[\d,]*(?:\.\d{1,2})?)\s*GBP\b)"
                        r"(?![\d.,]*\d)(?!\s*(?:off|delivery|postage|shipping|cashback|p&p)\b)", re.IGNORECASE)
MAX_MARKUP = 4.0  # selling for over 4x the buy price is more often a wrong match than a miracle: let the AI look


def _too_spread(prices: list[float]) -> bool:
    """Prices disagree too much to trust. With plenty of sales the middle half decides, so one odd sale can't veto."""
    if len(prices) >= 8:
        q1, _, q3 = quantiles(prices, n=4)
        return q3 > q1 * 1.6
    return max(prices) > min(prices) * WIDE_SPREAD


def read_plain_post(text: str, urls: list[str]) -> MonitorPost | None:
    """A post typed by a person: its title line, its shop link and its price, but only when it names a single price."""
    found = {float((a or b).replace(",", "")) for a, b in _POUNDS_RE.findall(text or "")}
    shop = first_shop_url(text, urls)
    lines = (_EXTRAS_RE.sub(" ", line).strip(" -:|*#>") for line in (text or "").splitlines() if not line.lstrip().startswith("["))
    title = next((" ".join(line.split()) for line in lines if len(re.findall(r"[a-zA-Z]{3,}", line)) >= 2), "")
    if len(found) != 1 or not shop or not 3 <= len(title_tokens(title)) <= 16:
        return None
    return MonitorPost(title=title[:300], product_url=shop, retailer=retailer_name(shop), price=found.pop())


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
        if post is None or not (post.price and post.title):
            post = read_plain_post(text, urls)
        shop = (post.product_url if post else "") or first_shop_url(text, urls)
        if post is None or not (post.price and post.title and shop) or is_multi(post.title) \
                or name_length(post.title) < 3:
            self.stats["not_priced_unclear_post"] += 1
            return None
        paid = ebay_uk.COMPSAPI is not None and ebay_uk.COMPSAPI.paid_plan
        if paid and post.price < self.settings.apify_min_buy_gbp:
            self.stats["not_priced_too_cheap"] += 1  # not worth a search, and the home route can take 15 s
            return None
        query, started = search_words(post.title), time.monotonic()
        try:
            comps, ok = await fetch_ebay_uk_sold_comps_checked(
                query, max_items=60, paid_fallback=post.price >= self.settings.apify_min_buy_gbp)
        except Exception as exc:
            logger.info("Fast price lookup failed for %r: %s", query, exc)
            comps, ok = [], False
        if speed is not None:
            speed.record_stage("ebay_lookup" if ok else "ebay_lookup_failed", time.monotonic() - started)
        if not ok:
            self.stats["not_priced_no_ebay"] += 1
            return None
        if comps:
            lead.sold_query = query  # the AI route reuses these results
        usable = [c for c in comps if c.price_gbp > 0 and is_verified_url(c.url)]
        matches = agreeing(post.title, usable)[:30]  # newest first
        two_agree = len(matches) == 2 and max(c.price_gbp for c in matches) <= min(c.price_gbp for c in matches) * 1.25
        if len(matches) < MIN_MATCHES and not two_agree:
            self.stats["not_priced_few_matches"] += 1
            return None
        if len(matches) < AGREE_SHARE * min(sum(is_same_item(post.title, c) for c in usable), 30):
            self.stats["not_priced_odd_prices"] += 1  # too many had to be left out for the rest to be trusted
            return None
        prices = [c.price_gbp for c in matches]
        value, how = realistic_price(prices)
        if _too_spread(prices) or value > post.price * MAX_MARKUP:
            self.stats["not_priced_odd_prices"] += 1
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
