"""Extract an already-listed resale / CeX / market value from a Discord post (1 Jan 2027).

When a post already quotes a resale or trade-in value (for example "CeX Cash: £150",
"CeX Value: £180", "eBay Sold: £190", or "Resell: £180-£200"), FastPrice uses that
posted value directly and skips spending an eBay / CompsAPI search.

Shop RRP / Was / Old Price / Retail / Save / Profit lines are NEVER treated as resale values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_GBP = r"£\s*(\d[\d,]*(?:\.\d{1,2})?)"
_OPT_APPROX = r"(?:(?:approx\.?|about|around|est\.?|~|up\s+to)\s*)?"

# Ordered from most specific / conservative to general resale labels.
# 1. CeX Cash (preferred over CeX Voucher when both appear on the same post)
_CEX_CASH_RE = re.compile(
    rf"(?:^|[\n|•·,])\s*(?:\*+)?(?:cex\s+(?:cash|buy(?:\s+for)?\s+cash)|cash\s+(?:at\s+)?cex)(?:\*+)?\s*[:=\-]\s*{_OPT_APPROX}{_GBP}",
    re.IGNORECASE,
)
# 2. CeX Value / Voucher / Trade-in / Sell / generic "CeX: £180"
_CEX_VALUE_RE = re.compile(
    rf"(?:^|[\n|•·,])\s*(?:\*+)?cex(?:\s+(?:value|voucher|trade[\s-]?in|price|worth|sell(?:ing)?|buy(?:ing)?))?(?:\*+)?\s*[:=\-]\s*{_OPT_APPROX}{_GBP}",
    re.IGNORECASE,
)
# 3. Explicit eBay / market / resale value lines (never RRP / Was / Retail / Buy Price)
_RESALE_VALUE_RE = re.compile(
    rf"(?:^|[\n|•·,])\s*(?:\*+)?(?:"
    rf"ebay(?:\s+(?:uk\s+)?(?:value|sold|avg(?:\s+sold)?|average|price|market))?|"
    rf"avg\.?\s+sold(?:\s+price)?|average\s+sold(?:\s+price)?|sold\s+(?:price|value|for)|"
    rf"resell(?:\s+(?:value|price|est(?:imate)?))?|resale(?:\s+(?:value|price|est(?:imate)?))?|"
    rf"market\s+(?:value|price)|estimated\s+(?:resale|resell|market)\s+value|"
    rf"sells\s+for"
    rf")(?:\*+)?\s*[:=\-]\s*{_OPT_APPROX}{_GBP}",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PostedValue:
    value_gbp: float
    label: str
    is_cex: bool = False


def _parse_amount(raw: str) -> float | None:
    try:
        val = float((raw or "").replace(",", ""))
    except ValueError:
        return None
    if not (1.0 <= val <= 10_000.0):
        return None
    return round(val, 2)


def extract_posted_resale_value(text: str) -> PostedValue | None:
    """Return PostedValue(value_gbp, label, is_cex) when the post already states a CeX or resale value.

    If a range like "Resell: £180-£200" is posted, the regex captures the lower bound (£180)
    so profit estimates stay conservative. Returns None when only buy/RRP/was prices appear.
    """
    blob = text or ""
    if not blob.strip():
        return None

    if m := _CEX_CASH_RE.search(blob):
        if val := _parse_amount(m.group(1)):
            return PostedValue(value_gbp=val, label="CeX Cash", is_cex=True)

    if m := _CEX_VALUE_RE.search(blob):
        if val := _parse_amount(m.group(1)):
            low = m.group(0).lower()
            label = "CeX Voucher" if "voucher" in low else "CeX Value"
            return PostedValue(value_gbp=val, label=label, is_cex=True)

    if m := _RESALE_VALUE_RE.search(blob):
        if val := _parse_amount(m.group(1)):
            low = m.group(0).lower()
            label = "Posted eBay value" if "ebay" in low else "Posted resale value"
            return PostedValue(value_gbp=val, label=label, is_cex=False)

    return None
