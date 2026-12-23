"""eBay UK Simple Delivery: the parcel band an item falls in and what the buyer pays for it.

The buyer pays at the checkout and eBay gives the seller the label, so a private seller pays nothing. Prices depend on the
size, the weight and the item's price. These are the rates from 1 September 2026 (home delivery, all couriers switched on),
checked against four public rate lists in December 2026. They are an estimate: eBay shows the real price on the listing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.postage import parcel_size

RATES_FROM = "1 September 2026"
CHECKED = "December 2026"
PRICE_BANDS = (75, 100, 150, 375, 750)  # up to this item price; over £750 it is not offered
MAX_ITEM_GBP = 750
MAX_PHONE_GBP = 300


@dataclass(frozen=True)
class Band:
    key: str
    label: str
    weight: str
    size: str
    prices: tuple[float, ...]

    def price(self, item_gbp: float) -> float | None:
        return next((p for limit, p in zip(PRICE_BANDS, self.prices) if item_gbp <= limit), None)

    @property
    def name(self) -> str:
        return f"{self.label}, {self.weight}"


BANDS = (
    Band("large_letter", "Large letter", "up to 1 kg", "35.3 × 25 × 2.5 cm", (2.70, 3.11, 3.93, 5.81, 6.84)),
    Band("small_1", "Small parcel", "up to 1 kg", "45 × 35 × 16 cm", (2.94, 3.38, 3.93, 5.81, 6.84)),
    Band("small_2", "Small parcel", "1 to 2 kg", "45 × 35 × 16 cm", (3.38, 3.89, 4.90, 5.81, 8.52)),
    Band("medium_1", "Medium parcel", "up to 1 kg", "61 × 46 × 46 cm", (2.94, 3.38, 3.93, 5.81, 6.84)),
    Band("medium_2", "Medium parcel", "1 to 2 kg", "61 × 46 × 46 cm", (3.71, 4.27, 4.90, 7.00, 8.52)),
    Band("parcel_10", "Parcel", "2 to 10 kg", "61 × 46 × 46 cm", (5.21, 5.99, 6.76, 10.00, 11.76)),
    Band("parcel_20", "Parcel", "10 to 20 kg", "61 × 46 × 46 cm", (7.19, 8.27, 9.67, 14.30, 16.82)),
)
BY_KEY = {b.key: b for b in BANDS}

# Heavier than their size suggests. When in doubt the heavier band: a label bought too small costs the seller the difference
_HEAVY_SMALL_RE = re.compile(r"\b(?:booster\s+(?:box|display)|display\s+box|kettle|toaster|drill|driver|speaker|soundbar|hair\s*dryer|airwrap|"
                             r"flexstyle|straighteners?|blender|coffee|\d\s*lp|vinyl)\b", re.IGNORECASE)
_HEAVY_MEDIUM_RE = re.compile(r"\b(?:ps5|playstation\s*5|xbox\s+series|dyson|air\s+purifier|vacuum)\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"\b(?:iphone|galaxy\s+(?:s|z|a)\d|pixel\s*\d|smartphone|mobile\s+phone)", re.IGNORECASE)


def band_for(title: str, price_gbp: float | None = None, category: str = "") -> Band:
    """The band this item most likely needs, packed."""
    size, title, price = parcel_size(title, price_gbp, category), title or "", float(price_gbp or 0)
    if size == "large_letter":
        return BY_KEY["large_letter"]
    if size == "large":
        return BY_KEY["parcel_10"]
    lego = "lego" in title.lower()
    if size == "medium":
        return BY_KEY["parcel_10" if (lego and price >= 100) or _HEAVY_MEDIUM_RE.search(title) else "medium_2"]
    return BY_KEY["small_2" if (lego and price >= 35) or _HEAVY_SMALL_RE.search(title) else "small_1"]


def refused(title: str, item_gbp: float) -> str:
    """Why eBay would not offer Simple Delivery for this item, or ""."""
    if item_gbp > MAX_ITEM_GBP:
        return f"Simple Delivery stops at £{MAX_ITEM_GBP}. Send it tracked and insured yourself."
    if item_gbp > MAX_PHONE_GBP and _PHONE_RE.search(title or ""):
        return f"Simple Delivery takes phones up to £{MAX_PHONE_GBP} only. Send it tracked and insured yourself."
    return ""
