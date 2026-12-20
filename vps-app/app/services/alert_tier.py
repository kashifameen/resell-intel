"""Alert tiers: HIGH PRIORITY, WATCHLIST or IGNORE, from the margin and how sure we are of it.

A pure function of the stored deal, so the feed, the report and every alert agree and nothing goes stale.

* IGNORE: the deal does not clear the profit bar, or its buy link is dead.
* HIGH PRIORITY: a winner that is back in stock, a product on the release radar, or a deal
  with a strong margin (``HIGH_MIN_PROFIT_GBP`` and ``HIGH_MIN_ROI_PCT``) plus at least one reason to trust it:
  three or more real sold prices, the same offer seen at a second shop, a proven or priority channel, a gem,
  or a price well under what the same shop charged before.
* WATCHLIST: everything else that qualifies: a moderate margin, or a strong one we can't yet back up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote_plus

from app.services.monitor_embed import read_monitor_post

HIGH, WATCH, IGNORE = "high", "watchlist", "ignore"
LABELS = {HIGH: "HIGH PRIORITY", WATCH: "WATCHLIST", IGNORE: "IGNORE"}
HOT_URGENCY = {"Restock": "a winner back in stock", "Hot list": "on the release radar"}

HIGH_MIN_PROFIT_GBP = 30.0
HIGH_MIN_ROI_PCT = 40.0
_trusted_channel = lambda name: False  # noqa: E731  (set by configure)


def configure(settings: Any, trusted_channel=None) -> None:
    """Thresholds from the app settings; ``trusted_channel(name)`` says whether a channel is proven or priority."""
    global HIGH_MIN_PROFIT_GBP, HIGH_MIN_ROI_PCT, _trusted_channel
    HIGH_MIN_PROFIT_GBP = float(getattr(settings, "tier_high_min_profit_gbp", HIGH_MIN_PROFIT_GBP))
    HIGH_MIN_ROI_PCT = float(getattr(settings, "tier_high_min_roi_pct", HIGH_MIN_ROI_PCT))
    if trusted_channel is not None:
        _trusted_channel = trusted_channel


@dataclass
class Tier:
    name: str
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LABELS[self.name]

    @property
    def why(self) -> str:
        return " · ".join(self.reasons)


def _shops(deal: Any) -> int:
    try:
        return 1 + len(json.loads(getattr(deal, "also_at_json", "") or "[]"))
    except (TypeError, ValueError):
        return 1


def _sold_prices(deal: Any) -> int:
    try:
        return len(deal.comps or [])
    except Exception:  # detached row whose sold prices were never loaded
        return 0


def confidence_reasons(deal: Any) -> list[str]:
    reasons = []
    sold = _sold_prices(deal)
    if sold >= 3:
        reasons.append(f"{sold} sold prices")
    shops = _shops(deal)
    if shops >= 2:
        reasons.append(f"seen at {shops} shops")
    try:
        if _trusted_channel(getattr(deal, "channel_name", "") or ""):
            reasons.append("proven channel")
    except Exception:
        pass
    if getattr(deal, "is_gem", False):
        reasons.append("gem")
    if (getattr(deal, "price_signal", "") or "").startswith("📉"):
        reasons.append("price well under its usual")
    return reasons


def alert_tier(deal: Any) -> Tier:
    if not getattr(deal, "qualified", False):
        return Tier(IGNORE, ["below your profit bar"])
    if (getattr(deal, "link_status", "") or "") in ("sold", "expired"):
        return Tier(IGNORE, ["no longer available"])
    net = deal.best_exit_net_gbp if getattr(deal, "best_exit_net_gbp", None) is not None else deal.net_profit_gbp
    roi = deal.best_exit_roi_pct if getattr(deal, "best_exit_roi_pct", None) is not None else deal.net_roi_pct
    reasons = confidence_reasons(deal)
    hot = HOT_URGENCY.get(getattr(deal, "stock_urgency", "") or "")
    if hot:
        return Tier(HIGH, [hot, *reasons])
    if (net or 0) >= HIGH_MIN_PROFIT_GBP and (roi or 0) >= HIGH_MIN_ROI_PCT:
        if reasons:
            return Tier(HIGH, reasons)
        return Tier(WATCH, ["strong margin, but only one source and under 3 sold prices"])
    return Tier(WATCH, reasons or ["moderate margin"])


def rrp_of(deal: Any) -> float | None:
    """The shop's own "was" price from the original post, when it had one above the buy price."""
    post = read_monitor_post(getattr(deal, "raw_text", "") or "")
    was = post.was_price if post is not None else None
    price = float(getattr(deal, "buy_price_gbp", 0) or 0)
    return was if was and was > price else None


def price_history_url(deal: Any) -> str:
    """A page where the user can check the price over time: Keepa for Amazon, a UK price-comparison search else."""
    post = read_monitor_post(getattr(deal, "raw_text", "") or "")
    url = getattr(deal, "buy_url", "") or ""
    if post is not None and post.asin and "amazon." in url.lower():
        return f"https://keepa.com/#!product/2-{post.asin}"
    sku = (getattr(deal, "sku", "") or "").strip()
    query = (getattr(deal, "search_query", "") or "").strip() or (
        f"{getattr(deal, 'brand', '')} {sku}".strip() if sku and sku.upper() != "N/A" else (getattr(deal, "title", "") or "")[:70])
    return "https://pricespy.co.uk/search?search=" + quote_plus(query)
