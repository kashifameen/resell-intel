"""Postage by parcel size, so profit on small items isn't understated by a flat parcel rate.

Four bands, guessed from the product title (and price, for LEGO, where the price tracks the box size):

  large letter  single booster packs, blind-bag minifigures, keyrings, pins, codes   ~ Royal Mail large letter
  small parcel  most flips: ETBs, booster boxes, small LEGO, Funko, headphones      = your own Settings postage
  medium parcel Ultra Premium Collections, consoles, LEGO from about £70           ~ courier medium parcel
  large parcel  the biggest LEGO sets (about £180+ or UCS), vacuums                ~ courier large parcel

The small-parcel band is the postage you set in Settings, so your own figure still drives most deals; the other
bands only move away from it in the direction that is obviously right (a letter is never dearer than your parcel
rate, a big box never cheaper). These are estimates for a typical drop-off label, not quotes.
"""

from __future__ import annotations

import re

from app.services.card_box import box_min_roi, is_release_box

LARGE_LETTER_GBP = 1.85
MEDIUM_PARCEL_GBP = 6.50
LARGE_PARCEL_GBP = 9.99

LABELS = {"large_letter": "Large letter", "small": "Small parcel", "medium": "Medium parcel", "large": "Large parcel"}

_MULTI_RE = re.compile(r"\b(?:box|bundle|display|case|collection|set\s+of|multi-?pack|\d+\s*x|x\s*\d+|\d+\s*-?\s*packs?|"
                       r"tin|deck|triple|blister|binder|portfolio|figure|plush)\b", re.IGNORECASE)
# A physical video game: names a platform but isn't the console or kit. A game case fits a large letter.
_PLATFORM_RE = re.compile(r"\b(?:nintendo\s+switch(?:\s*2)?|switch\s*2|ps[45]|playstation\s*[45]|xbox\s+(?:series\s+[xs]|one))\b",
                          re.IGNORECASE)
_NOT_A_GAME_RE = re.compile(r"\b(?:console|bundle|controller|headset|charger|dock|collector'?s|limited\s+edition|"
                            r"amiibo|steelbook\s+edition|vr|camera|portal)\b", re.IGNORECASE)
_LETTER_RE = re.compile(
    r"\b(?:booster\s+pack|sleeved\s+booster|single\s+booster|minifigures?\s+(?:series|blind|bag)|blind\s+bag|"
    r"keyrings?|key\s*chains?|enamel\s+pins?|pin\s+badges?|stickers?|(?:digital|download|game)\s+code|"
    r"gift\s+card|e-?voucher|card\s+sleeves|deck\s+sleeves)\b",
    re.IGNORECASE,
)
_LARGE_RE = re.compile(r"\b(?:ultimate\s+collector|ucs|booster\s+box\s+case|(?:sealed|hobby|jumbo|hobby\s+box|delight)\s+case|vacuum|cordless\s+cleaner)\b",
                       re.IGNORECASE)
_MEDIUM_RE = re.compile(
    r"\b(?:ultra[\s-]+premium\s+collection|upc|super[\s-]+premium\s+collection|console|switch\s*2|ps5|"
    r"playstation\s*5|xbox\s+series|steam\s+deck|meta\s+quest|vr\s+headset|dyson|air\s+purifier|"
    r"collector'?s\s+edition|advent\s+calendar)\b",
    re.IGNORECASE,
)
_LEGO_RE = re.compile(r"\blego\b", re.IGNORECASE)
_NOT_THE_THING_RE = re.compile(r"\b(?:controller|charger|case\s+for|cover|stand|skin|screen\s+protector|game\s+for)\b",
                               re.IGNORECASE)


def parcel_size(title: str, price_gbp: float | None = None, category: str = "") -> str:
    t = (title or "")[:300]
    price = float(price_gbp or 0)
    if (category or "").lower() == "trading_cards" and not _LEGO_RE.search(t) and _LETTER_RE.search(t) \
            and not _MULTI_RE.search(t):
        return "large_letter"
    if _LARGE_RE.search(t):
        return "large"
    if _LEGO_RE.search(t) and price:
        if price >= 180:
            return "large"
        if price >= 70:
            return "medium"
        if price < 8 and _LETTER_RE.search(t):
            return "large_letter"
        return "small"
    if _PLATFORM_RE.search(t) and not _NOT_A_GAME_RE.search(t) and price and price < 90:
        return "large_letter"  # a physical game
    if _MEDIUM_RE.search(t) and not _NOT_THE_THING_RE.search(t):
        return "medium"
    if _LETTER_RE.search(t) and not _MULTI_RE.search(t):
        return "large_letter"
    return "small"


def postage_for(size: str, parcel_rate: float) -> float:
    parcel_rate = float(parcel_rate)
    if size == "large_letter":
        return round(min(LARGE_LETTER_GBP, parcel_rate), 2)
    if size == "medium":
        return round(max(MEDIUM_PARCEL_GBP, parcel_rate), 2)
    if size == "large":
        return round(max(LARGE_PARCEL_GBP, parcel_rate), 2)
    return round(parcel_rate, 2)


def packaging_cost(runtime) -> float:
    """The user's cost of a box, tape and label per sale (0 when not set). Counted with postage in every profit."""
    try:
        return max(float(getattr(runtime, "packaging_gbp", 0) or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


class _SizedRuntime:
    """The user's settings with default_shipping_gbp replaced by this item's postage, and for a new sealed card box their
    lower minimum ROI; everything else unchanged."""

    def __init__(self, base, postage: float, size: str, title: str) -> None:
        self._base = base
        self.default_shipping_gbp = round(postage + packaging_cost(base), 2)
        self.parcel_size = size
        if is_release_box(title):
            self.min_roi_pct = box_min_roi(base, title)

    def __getattr__(self, name):
        return getattr(self._base, name)


def with_postage(runtime, title: str, price_gbp: float | None = None, category: str = ""):
    """Settings to price this item with: the same object, but postage (and the minimum ROI of a card box) set for the item."""
    if runtime is None:
        return runtime
    base = runtime._base if isinstance(runtime, _SizedRuntime) else runtime
    if getattr(base, "size_based_postage", True) is False:
        return _SizedRuntime(base, base.default_shipping_gbp, "small", title) if packaging_cost(base) or is_release_box(title) else base
    size = parcel_size(title, price_gbp, category)
    return _SizedRuntime(base, postage_for(size, base.default_shipping_gbp), size, title)


def deal_parcel(deal) -> dict:
    """For a card or report: {'label', 'postage'} of the parcel this deal was priced with."""
    size = parcel_size(getattr(deal, "title", ""), getattr(deal, "buy_price_gbp", None), getattr(deal, "category", ""))
    return {"size": size, "label": LABELS[size], "postage": getattr(deal, "shipping_gbp", None)}
