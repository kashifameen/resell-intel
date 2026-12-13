"""Pre-filled UK marketplace deep links for the Speed-to-Checkout bar."""

from __future__ import annotations

from urllib.parse import urlencode, quote_plus


def _search_query(deal) -> str:
    sku = (getattr(deal, "sku", "") or "").strip()
    title = (getattr(deal, "title", "") or "").strip()
    if sku and sku.upper() != "N/A" and len(sku) >= 4:
        return f"{title[:60]} {sku}".strip()
    return title[:80]


def uk_deep_links(deal) -> dict[str, str]:
    q = _search_query(deal)
    retailer = (getattr(deal, "retailer", "") or "").strip()
    return {
        "ebay_sold": "https://www.ebay.co.uk/sch/i.html?"
        + urlencode({"_nkw": q, "LH_Sold": "1", "LH_Complete": "1", "LH_PrefLoc": "1", "_sop": "13"}),
        "ebay_active": "https://www.ebay.co.uk/sch/i.html?" + urlencode({"_nkw": q, "LH_PrefLoc": "1", "_sop": "15"}),
        "vinted": "https://www.vinted.co.uk/catalog?" + urlencode({"search_text": q, "order": "price_low_to_high"}),
        "topcashback": "https://www.topcashback.co.uk/search/merchants/?s=" + quote_plus(retailer or q),
    }
