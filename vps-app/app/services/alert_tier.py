"""Alert tiers: HIGH PRIORITY, WATCHLIST or IGNORE, from the margin and how sure we are of it.

A pure function of the stored deal, so the feed, the report and every alert agree and nothing goes stale.

* IGNORE: the deal does not clear the profit bar, or its buy link is dead.
* Never HIGH PRIORITY: a slow seller (under three sales in 30 days on eBay UK), however good the margin looks.
* Never HIGH PRIORITY: a price we are not sure of (services/valuation.py gives it a low confidence, with the reason), and a
  deal that only works if it fetches more than the conservative price. The margin must hold at the market price, half of it
  must be left at the conservative one, and the optimistic price never counts.
* A sealed Topps, Panini or Upper Deck hobby box, jumbo box or case that only just came out is not slow but new: HIGH
  PRIORITY as soon as it clears the bar, because the shops sell out the same day.
* HIGH PRIORITY: a winner that is back in stock, a product on the release radar, or a deal
  with a strong margin (``HIGH_MIN_PROFIT_GBP`` and ``HIGH_MIN_ROI_PCT``) plus at least one reason to trust it:
  three or more real sold prices, the same offer seen at a second shop or posted by a second source (Discord and
  HotUKDeals both carrying it), a proven or priority channel, a gem,
  or a price well under what the same shop charged before.
* Gift cards and cashback do not count towards it, unless that is switched on in Settings (services/stacking.py).
* WATCHLIST: everything else that qualifies: a moderate margin, or a strong one we can't yet back up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.services.monitor_embed import read_monitor_post
from app.services.sales_speed import FAST_FROM, is_new_release, speed_of
from app.services.valuation import HIGH as VAL_HIGH, LOW, confidence_of, floor_net

SNIPER, HIGH, WATCH, IGNORE = "sniper", "high", "watchlist", "ignore"
LABELS = {SNIPER: "SNIPER", HIGH: "HIGH PRIORITY", WATCH: "WATCHLIST", IGNORE: "IGNORE"}
HOT_URGENCY = {"Restock": "a winner back in stock", "Hot list": "on the release radar"}

HIGH_MIN_PROFIT_GBP = 30.0
HIGH_MIN_ROI_PCT = 40.0
SNIPER_MIN_PROFIT_GBP = 30.0
SNIPER_MIN_ROI_PCT = 35.0
SNIPER_MIN_SOLD_30D = FAST_FROM
FLOOR_SHARE = 0.5  # of both, still there when it only fetches the conservative price
_trusted_channel = lambda name: False  # noqa: E731  (set by configure)
_counted_discount = lambda deal: 0.0  # noqa: E731


def configure(settings: Any, trusted_channel=None, counted_discount=None) -> None:
    """Thresholds from the app settings; ``trusted_channel(name)`` says whether a channel is proven or priority, and
    ``counted_discount(deal)`` how many pounds of gift-card and cashback discount may count."""
    global HIGH_MIN_PROFIT_GBP, HIGH_MIN_ROI_PCT, _trusted_channel, _counted_discount
    HIGH_MIN_PROFIT_GBP = float(getattr(settings, "tier_high_min_profit_gbp", HIGH_MIN_PROFIT_GBP))
    HIGH_MIN_ROI_PCT = float(getattr(settings, "tier_high_min_roi_pct", HIGH_MIN_ROI_PCT))
    if trusted_channel is not None:
        _trusted_channel = trusted_channel
    if counted_discount is not None:
        _counted_discount = counted_discount


@dataclass
class Tier:
    name: str
    reasons: list[str] = field(default_factory=list)
    sniper: bool = False

    @property
    def label(self) -> str:
        return LABELS[SNIPER] if self.sniper else LABELS[self.name]

    @property
    def why(self) -> str:
        return " · ".join(self.reasons)


def is_sniper(deal: Any, runtime_settings: Any = None) -> bool:
    """Sniper / Instant-Buy tier: >=£30 net, >=35% ROI, Fast/Very Fast eBay sales (10+/30d), and High price confidence."""
    from app.services.code_price import needs_unposted_code

    if not getattr(deal, "qualified", False):
        return False
    if (getattr(deal, "link_status", "") or "") in ("sold", "expired"):
        return False
    if needs_unposted_code(deal):
        return False
    min_profit = float(getattr(runtime_settings, "sniper_min_profit_gbp", SNIPER_MIN_PROFIT_GBP) if runtime_settings is not None else SNIPER_MIN_PROFIT_GBP)
    min_roi = float(getattr(runtime_settings, "sniper_min_roi_pct", SNIPER_MIN_ROI_PCT) if runtime_settings is not None else SNIPER_MIN_ROI_PCT)
    min_sold = int(getattr(runtime_settings, "sniper_min_sold_30d", SNIPER_MIN_SOLD_30D) if runtime_settings is not None else SNIPER_MIN_SOLD_30D)
    req_high_conf = bool(getattr(runtime_settings, "sniper_require_high_confidence", True) if runtime_settings is not None else True)

    net = deal.best_exit_net_gbp if getattr(deal, "best_exit_net_gbp", None) is not None else deal.net_profit_gbp
    roi = deal.best_exit_roi_pct if getattr(deal, "best_exit_roi_pct", None) is not None else deal.net_roi_pct
    buy, inside, counted = float(getattr(deal, "buy_price_gbp", 0) or 0), float(getattr(deal, "cashback_gbp", 0) or 0), _discount(deal)
    if inside or counted:
        net = (net or 0.0) - inside + counted
        roi = net / max(buy - counted, 0.01) * 100.0
    if (net or 0.0) < min_profit or (roi or 0.0) < min_roi:
        return False
    sold_30d = getattr(deal, "sold_30d_count", None)
    if sold_30d is None or sold_30d < min_sold:
        return False
    sure = confidence_of(deal)
    if req_high_conf and sure.level != VAL_HIGH:
        return False
    if sure.level == LOW:
        return False
    if floor_net(deal) - inside + counted < min_profit * FLOOR_SHARE:
        return False
    return True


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
    also_in = [s for s in (getattr(deal, "seen_in", "") or "").split(", ") if s]
    if also_in:
        reasons.append(f"also posted on {also_in[0]}" + (f" +{len(also_in) - 1}" if len(also_in) > 1 else ""))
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


def _discount(deal: Any) -> float:
    try:
        return float(_counted_discount(deal) or 0)
    except Exception:  # a database hiccup must never stop an alert: rank it on its raw profit
        return 0.0


def alert_tier(deal: Any) -> Tier:
    if not getattr(deal, "qualified", False):
        return Tier(IGNORE, ["below your profit bar"])
    if (getattr(deal, "link_status", "") or "") in ("sold", "expired"):
        return Tier(IGNORE, ["no longer available"])
    net = deal.best_exit_net_gbp if getattr(deal, "best_exit_net_gbp", None) is not None else deal.net_profit_gbp
    roi = deal.best_exit_roi_pct if getattr(deal, "best_exit_roi_pct", None) is not None else deal.net_roi_pct
    buy, inside, counted = float(getattr(deal, "buy_price_gbp", 0) or 0), float(getattr(deal, "cashback_gbp", 0) or 0), _discount(deal)
    if inside or counted:  # the stored profit has the usual cashback in it: take that out, and put in what may count
        net = (net or 0) - inside + counted
        roi = net / max(buy - counted, 0.01) * 100
    reasons = confidence_reasons(deal)
    speed = speed_of(deal)
    if speed is not None and speed["rating"] == "slow":
        return Tier(WATCH, [f"slow seller: {speed['text']}", *reasons])
    hot = HOT_URGENCY.get(getattr(deal, "stock_urgency", "") or "")
    sure = confidence_of(deal)
    if sure.level == LOW:
        return Tier(WATCH, [f"low price confidence: {sure.why or 'no real sales behind it'}", *([hot] if hot else []), *reasons])
    floor = floor_net(deal) - inside + counted
    if floor <= 0:
        return Tier(WATCH, [f"no profit at the cautious price of £{deal.value_low_gbp:.2f}" if getattr(deal, "value_low_gbp", None)
                            else "no profit at a cautious price", *reasons])
    from app.services.code_price import needs_unposted_code

    if needs_unposted_code(deal):
        return Tier(WATCH, ["Argos price may need a checkout code not in the post", *reasons])
    sniper_hit = is_sniper(deal)
    if hot:
        return Tier(HIGH, [hot, *reasons], sniper=sniper_hit)
    if is_new_release(deal):
        return Tier(HIGH, ["just released", *reasons], sniper=sniper_hit)
    if (net or 0) >= HIGH_MIN_PROFIT_GBP and (roi or 0) >= HIGH_MIN_ROI_PCT:
        cost = max(buy - counted, 0.01)
        if floor < HIGH_MIN_PROFIT_GBP * FLOOR_SHARE or floor / cost * 100 < HIGH_MIN_ROI_PCT * FLOOR_SHARE:
            return Tier(WATCH, [f"only £{floor:.0f} profit at the cautious price", *reasons])
        if reasons:
            return Tier(HIGH, reasons, sniper=sniper_hit)
        return Tier(WATCH, ["strong margin, but only one source and under 3 sold prices"], sniper=sniper_hit)
    return Tier(WATCH, reasons or ["moderate margin"], sniper=sniper_hit)


def rrp_of(deal: Any) -> float | None:
    """The shop's own "was" price from the original post, when it had one above the buy price."""
    post = read_monitor_post(getattr(deal, "raw_text", "") or "")
    was = post.was_price if post is not None else None
    price = float(getattr(deal, "buy_price_gbp", 0) or 0)
    return was if was and was > price else None
