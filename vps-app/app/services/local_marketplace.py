"""Local Facebook Marketplace filtering (Birmingham only, 1 Jan 2027).

The owner wants Facebook Marketplace listings from their Discord channels forwarded to the app
and checked against eBay UK sold prices ONLY when the listing is in Birmingham. All non-Birmingham
Facebook Marketplace posts are dropped immediately before any AI or CompsAPI search is spent.
Vinted, Depop, Gumtree, and other second-hand platforms remain strictly blocked everywhere.
"""

from __future__ import annotations

import re
from typing import Iterable

_FB_MARKETPLACE_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|mobile\.|web\.)?(?:facebook|fb)\.com/marketplace(?:/|\b)",
    re.IGNORECASE,
)
_FB_MARKETPLACE_TEXT_RE = re.compile(
    r"\b(?:facebook|fb)\s+marketplace\b",
    re.IGNORECASE,
)
_OTHER_SECONDHAND_CH_RE = re.compile(
    r"\b(?:vinted|depop|gumtree|shpock|preloved|ebay|mercari|cex)\b",
    re.IGNORECASE,
)
_FB_MARKETPLACE_CH_RE = re.compile(
    r"\b(?:fb[\s_-]*marketplace|facebook[\s_-]*marketplace|fbm(?:[\s_-]*(?:uk|alerts?|deals?|monitors?|flips?|local))?|marketplace)\b",
    re.IGNORECASE,
)

# Explicit location/area line in monitor embeds (e.g. "Location: Birmingham, UK" or "City: London")
_LOCATION_LINE_RE = re.compile(
    r"^\s*(?:Location|City|Town|Area|Pickup|Collection(?:\s+from)?|Where)\s*:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)

# US Birmingham guard ("Birmingham, AL" / "Alabama")
_US_BIRMINGHAM_RE = re.compile(
    r"\bbirmingham\s*,?\s*(?:al\b|alabama\b|usa\b|us\b|35\d{3}\b)",
    re.IGNORECASE,
)

# Birmingham & immediate Birmingham/Solihull areas (UK)
_BIRMINGHAM_PLACE_RE = re.compile(
    r"\b(?:"
    r"birmingham|bham|brum|solihull|sutton\s+coldfield|edgbaston|erdington|harborne|moseley|"
    r"selly\s+oak|kings?\s+heath|handsworth|perry\s+barr|yardley|acocks?\s+green|hall\s+green|"
    r"smethwick|west\s+bromwich|halesowen|oldbury|bournville|quinton|digbeth|jewellery\s+quarter|"
    r"stechford|sparkhill|sparkbrook|small\s+heath|alum\s+rock|ward\s+end|washwood\s+heath|"
    r"northfield|longbridge|rubery|bartley\s+green|weoley\s+castle|cotteridge|stirchley|kings?\s+norton|"
    r"great\s+barr|kingstanding|castle\s+vale|castle\s+bromwich|chelmsley\s+wood|marston\s+green|"
    r"bearwood|tipton|wednesbury"
    r")\b",
    re.IGNORECASE,
)

# Full UK Birmingham postcode only (outward + inward, e.g. "B1 1AA", "B15 2TT", "B90 4SS").
# Requires the inward code so product names like "Vitamin B12" or "Model B20" never match.
_BIRMINGHAM_POSTCODE_RE = re.compile(
    r"\bB(?:[1-9]|[1-4]\d|6[2-9]|7\d|9[0-4])\s*\d[A-Z]{2}\b",
    re.IGNORECASE,
)


def is_fb_marketplace_url(url: str) -> bool:
    return bool(_FB_MARKETPLACE_URL_RE.search(url or ""))


def is_fb_marketplace_channel(channel_name: str, category_name: str = "") -> bool:
    """True for Discord channels dedicated to Facebook Marketplace listings."""
    combined = f"{channel_name or ''} {category_name or ''}".strip()
    if not combined or _OTHER_SECONDHAND_CH_RE.search(combined):
        return False
    return bool(_FB_MARKETPLACE_CH_RE.search(combined))


def is_fb_marketplace_post(
    channel_name: str = "",
    text: str = "",
    urls: Iterable[str] | None = None,
) -> bool:
    """True if a post comes from a Facebook Marketplace channel or links to Facebook Marketplace."""
    if any(is_fb_marketplace_url(u) for u in (urls or ())):
        return True
    if _FB_MARKETPLACE_URL_RE.search(text or "") or _FB_MARKETPLACE_TEXT_RE.search(text or ""):
        return True
    return is_fb_marketplace_channel(channel_name)


def is_birmingham_location(text: str, channel_name: str = "") -> bool:
    """True if the listing's location is in Birmingham (UK).

    When an explicit Location:/City:/Area: field is present, judge that field first so a listing
    in London that mentions 'Birmingham' elsewhere in its description is not false-matched.
    """
    blob = text or ""
    if _US_BIRMINGHAM_RE.search(blob):
        return False

    loc_lines = [m.group(1).strip() for m in _LOCATION_LINE_RE.finditer(blob) if m.group(1).strip()]
    if loc_lines:
        loc_blob = " | ".join(loc_lines)
        if _US_BIRMINGHAM_RE.search(loc_blob):
            return False
        return bool(_BIRMINGHAM_PLACE_RE.search(loc_blob) or _BIRMINGHAM_POSTCODE_RE.search(loc_blob))

    target = f"{channel_name or ''}\n{blob}"
    return bool(_BIRMINGHAM_PLACE_RE.search(target) or _BIRMINGHAM_POSTCODE_RE.search(target))


def is_birmingham_fb_marketplace(
    channel_name: str = "",
    text: str = "",
    urls: Iterable[str] | None = None,
) -> bool:
    """True when a post is a Facebook Marketplace listing located in Birmingham (UK)."""
    return is_fb_marketplace_post(channel_name, text, urls) and is_birmingham_location(text, channel_name)
