"""A price for something eBay UK has fewer than three clean sales of: what other UK shops ask for it.

This happens on release days and for things that are rarely sold. The shops' prices are already stored (services/price_history.py),
so it is free. It is always labelled "Retail Ask Estimate (Low eBay Comps)" and always low confidence: nobody has paid it yet,
so it can never be HIGH PRIORITY.

* Two or more *other* shops must have asked for this very product in the last 30 days. The cheapest one counts: whoever wants it
  can buy it there.
* How hyped it is says how close to that a private seller gets: sealed card games and hobby boxes sell at the shops' price,
  other collectables (LEGO, consoles, records) for about 10% less, ordinary goods for about 20% less.
* Shops asking more than the RRP is a sign that it is wanted; all of them being well under it is a sign that it is not.
* Ordinary goods without a single eBay sale get no price: no sales is an answer too.
* It never says more than eBay sales could: no price over four times the post's (fast_price.py), none for a page that sells
  both one pack and the box, and none for what may be only an accessory of a LEGO set.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import Any

from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services import card_games
from app.services.card_box import is_release_box
from app.services.edition_guard import leaves_out
from app.services.fast_price import DOUBT_MARKUP, MAX_MARKUP
from app.services.lego import may_be_accessory, names_lego_set
from app.services.monitor_embed import read_monitor_post, retailer_name
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.prefilter import is_hype
from app.services.price_basis import ASK_ESTIMATE, ASK_LABEL
from app.services.price_history import page_key
from app.services.product_key import plain_title
from app.services.said_elsewhere import CONSOLES, full_title, split_told
from app.services.valuation import judge, money, put_on

logger = logging.getLogger("resell-intel.ask-estimate")

MIN_SHOPS = 2
MAX_AGE_DAYS = 30
RRP_AGREE = 0.05
HYPED, COLLECTABLE, ORDINARY = "hyped", "collectable", "ordinary"
SHARE = {HYPED: 1.0, COLLECTABLE: 0.9, ORDINARY: 0.8}  # of the cheapest shop's price
CAUTION = 0.1  # the conservative price is this much of the cheapest ask lower


def hype_tier(title: str) -> str:
    if is_release_box(title) or (card_games.is_card_game(title) and card_games.form(card_games.one_name(title.lower()))):
        return HYPED
    return COLLECTABLE if is_hype(title) else ORDINARY


@dataclass
class Ask:
    low: float
    market: float
    high: float
    cheapest: float
    shops: list[tuple[str, float]] = field(default_factory=list)
    rrp: float | None = None
    tier: str = ORDINARY
    note: str = ""


def agreed_rrp(prices: list[tuple[str, float]]) -> float | None:
    """The highest full price that two shops give."""
    return max((v for shop, v in prices if any(abs(v - w) <= v * RRP_AGREE for other, w in prices if other != shop)), default=None)


class AskEstimator:
    def __init__(self, settings: Any, history: Any) -> None:
        self.settings, self.history = settings, history
        self.stats: Counter = Counter()

    def _asks(self, title: str, shop: str, bare: str = "", now: datetime | None = None) -> list[dict]:
        """What the other shops ask, and where too few do, also those whose post did not say what a field of this one says ("24cm")."""
        when = {"now": now} if now else {}
        rows = self.history.asks(title, shop, days=MAX_AGE_DAYS, **when)
        if len(rows) < MIN_SHOPS and bare and bare != title:
            known = {r["shop"] for r in rows}
            rows += [r for r in self.history.asks(bare, shop, days=MAX_AGE_DAYS, **when) if r["shop"] not in known]
        return rows

    def estimate(self, title: str, shop: str, sales: list[SoldCompItem] | None = None, was_price: float | None = None,
                 now: datetime | None = None, bare: str = "") -> Ask | None:
        """What it is worth going by the other shops, or None when they don't say enough.

        ``bare``: the title without what a field says. Those shops may mean another size, so they only count beside a sale, which nothing
        here goes above, or where the field names the console: that is hardly the price."""
        sales = [s for s in (sales or []) if s.price_gbp > 0]
        rows = self._asks(title, shop, bare if sales or bare and split_told(title)[1] <= CONSOLES else "", now)
        if len(rows) < MIN_SHOPS:
            return None
        tier = hype_tier(title)
        if tier == ORDINARY and not sales:
            return None
        shops = sorted(((r["shop"], r["price"]) for r in rows), key=lambda r: r[1])
        prices = [p for _, p in shops]
        cheapest = prices[0]
        rrp = agreed_rrp([(r["shop"], max(r["price"], r["was"] or 0)) for r in rows] + ([("", was_price)] if was_price else []))
        share, demand = SHARE[tier], ""
        if rrp and cheapest >= rrp * 1.1:
            share, demand = min(1.0, share + 0.05), "every shop asks more than the RRP, so it is wanted"
        elif rrp and cheapest <= rrp * 0.8:
            share, demand = share - 0.05, "the shops all sell it well under the RRP"
        market, low = cheapest * share, cheapest * (share - CAUTION)
        high = max(market, median(prices) * share)
        if sales:
            paid = min(s.price_gbp for s in sales)
            market, low, high = min(market, paid), min(low, paid), max(min(market, paid), min(high, max(s.price_gbp for s in sales)))
        names = ", ".join(f"{name} {money(price)}" for name, price in shops[:4]) + (f" and {len(shops) - 4} more" if len(shops) > 4 else "")
        found = "no clean eBay UK sale was" if not sales else \
            f"only {len(sales)} clean eBay UK sale{'s were' if len(sales) != 1 else ' was'}"
        note = (f"{ASK_LABEL}: {found} found{' (' + money(min(s.price_gbp for s in sales)) + ')' if sales else ''}, so this is worked out from "
                f"what {len(shops)} other UK shops ask ({names})" + (f", RRP {money(rrp)}" if rrp else "")
                + f". Priced at {share * 100:.0f}% of the cheapest shop" + (f"; {demand}" if demand else "")
                + ". Nobody has paid this yet: check eBay before buying.")
        return Ask(*(round(x, 2) for x in (low, market, high, cheapest)), shops=shops, rrp=rrp, tier=tier, note=note)

    def second_opinion(self, title: str, shop: str, value: float, bare: str = "") -> tuple[float, str]:
        """For a price from only two sales: the same price, or a lower one when shops have it in stock for less.

        ``bare``: the title without what a field of the post says ("24cm"), which not every shop's post has."""
        rows = self._asks(title, shop, bare)
        if len(rows) < MIN_SHOPS:
            return value, ""
        asks = sorted(r["price"] for r in rows)
        said = f" {len(asks)} other UK shops ask {money(asks[0])} to {money(asks[-1])}."
        if hype_tier(title) != HYPED and asks[0] < value:
            return round(asks[0] * SHARE[hype_tier(title)], 2), said + " That is less than the two sales, so it is priced under the cheapest shop."
        return value, said

    def price(self, lead: NormalizedLead, runtime: Any):
        """A finished analysis of a post eBay could not price, when it would make the profit the user asks for; else None. Never raises."""
        try:
            return self._price(lead, runtime)
        except Exception as exc:
            logger.warning("Could not price a post from the other shops: %s", exc)
            self.stats["failed"] += 1
            return None

    def _price(self, lead: NormalizedLead, runtime: Any):
        from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

        post = read_monitor_post(lead.unified_text or "", list(lead.urls or []))
        if post is None or not (post.price and post.title and post.product_url):
            return None
        title = plain_title(full_title(post.title, lead.unified_text or "", post.product_url))
        if not title or leaves_out(title):  # "Format: CD" of a record, a "Series 90" figure: the other shops may sell another one
            self.stats["unclear_edition"] += 1
            return None
        shop = post.retailer or retailer_name(post.product_url)
        sales = list(lead.few_sales or [])
        ask = self.estimate(title, shop, sales, was_price=post.was_price, bare=plain_title(post.title))
        if ask is None:
            self.stats["not_enough_shops"] += 1
            return None
        if ask.market > post.price * MAX_MARKUP or page_key(post.product_url) in self.history.mixed \
                or names_lego_set(title) and ask.market > post.price * DOUBT_MARKUP and may_be_accessory(title, post.product_url):
            self.stats["too_good_to_be_true"] += 1
            lead.far_below = True
            return None
        runtime = with_postage(runtime, title, post.price)
        cashback = getattr(runtime, "default_cashback_pct", 0.0) or 0.0
        roi = calculate_uk_roi(
            buy_price_gbp=post.price, avg_sold_price_gbp=ask.market, fee_pct=runtime.platform_fee_pct, shipping_gbp=runtime.default_shipping_gbp,
            min_roi_pct=runtime.min_roi_pct, min_net_profit_gbp=runtime.min_net_profit_gbp, cashback_pct=cashback)
        if not roi.qualified:
            self.stats["no_profit"] += 1
            return None
        research = MarketResearchResult(
            avg_sold_price_gbp=ask.market, comps=sales, price_basis=ASK_ESTIMATE, price_basis_note=ask.note,
            value_driver=f"{len(ask.shops)} other UK shops ask {money(ask.shops[0][1])} to {money(ask.shops[-1][1])} for it.",
            sell_through_velocity="Not known: eBay UK has too few sales to count.",
            risk_liquidity_notes="An estimate from shop prices, not from sales. Look at eBay before buying, and buy one at first.",
            model_used="Other UK shops' prices (no AI, no search)")
        worth = judge(title, ask.market, ASK_ESTIMATE, sales)
        worth.low, worth.market, worth.high, worth.count = ask.low, ask.market, ask.high, len(sales)
        put_on(research, worth)
        extracted = ExtractedLead(
            is_product_lead=True, title=title[:300], sku=post.asin or "N/A", buy_price_gbp=post.price, retailer=shop,
            buy_url=post.product_url, search_query=lead.sold_query or lead.searched, image_url=lead.image_urls[0] if lead.image_urls else "")
        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime), cashback_pct=cashback)
        self.stats["priced"] += 1
        return LeadAnalysis(extracted, research, roi, payout, SaturationResult())
