"""Pre-filled UK marketplace deep links for the Speed-to-Checkout bar."""

from __future__ import annotations

from urllib.parse import quote_plus, urlencode, urlsplit

# Where a sold comparable really sold, read from its link: the AI sometimes labels an eBay sale "Vinted UK".
_MARKETPLACE_HOSTS = (
    ("ebay.", "eBay UK"),
    ("vinted.", "Vinted UK"),
    ("cardmarket.", "Cardmarket"),
    ("bricklink.", "BrickLink"),
    ("stockx.", "StockX"),
    ("depop.", "Depop"),
    ("amazon.", "Amazon UK"),
)


def marketplace_from_url(url: str | None, label: str | None = "") -> str:
    """The marketplace a sale's link points to; the given label when there is no link or the host is unknown."""
    host = ""
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        host = ""
    if host:
        for needle, name in _MARKETPLACE_HOSTS:
            if needle in host:
                return name
    return (label or "").strip() or "eBay UK"


def _search_query(deal) -> str:
    sku = (getattr(deal, "sku", "") or "").strip()
    title = (getattr(deal, "title", "") or "").strip()
    if sku and sku.upper() != "N/A" and len(sku) >= 4:
        return f"{title[:60]} {sku}".strip()
    return title[:80]


def _sold_query(deal) -> str:
    """Tight eBay query: brand + model/SKU when known (e.g. "LEGO 75367"), else the first 8 title words."""
    stored = (getattr(deal, "search_query", "") or "").strip()
    if stored:
        return stored  # the exact search research used (brand, style, colour, -excluded styles)
    sku = (getattr(deal, "sku", "") or "").strip()
    brand = (getattr(deal, "brand", "") or "").strip()
    if sku and sku.upper() != "N/A" and len(sku) >= 4:
        prefix = brand if brand and brand.lower() != "unknown" and brand.lower() not in sku.lower() else ""
        return f"{prefix} {sku}".strip()
    words = (getattr(deal, "title", "") or "").split()
    return " ".join(words[:8])


def ebay_sold_url(deal, *, price_band: bool = True) -> str:
    """eBay UK sold listings, newest first, limited to roughly the price we quote so the results line up."""
    params = {"_nkw": _sold_query(deal), "LH_Sold": "1", "LH_Complete": "1", "LH_PrefLoc": "1", "_sop": "13"}
    if "lego" in params["_nkw"].lower():
        params["LH_ItemCondition"] = "1000"  # sealed LEGO is priced on New sales
    avg = float(getattr(deal, "avg_sold_price_gbp", 0) or 0)
    if price_band and avg > 0:
        params["_udlo"] = f"{avg * 0.6:.0f}"
        params["_udhi"] = f"{avg * 1.4:.0f}"
    return "https://www.ebay.co.uk/sch/i.html?" + urlencode(params)


def ebay_on_sale_url(query: str) -> str:
    """What sellers on eBay UK ask for a new one now, the cheapest with postage first: for something that has no sales yet."""
    return "https://www.ebay.co.uk/sch/i.html?" + urlencode({"_nkw": (query or "")[:100], "LH_ItemCondition": "1000", "LH_BIN": "1", "LH_PrefLoc": "1", "_sop": "15"})


def ebay_sold_query_url(query: str, unit_price: float = 0.0) -> str:
    """eBay UK sold search for one bundle item, banded around the price we quote for it."""
    params = {"_nkw": (query or "")[:100], "LH_Sold": "1", "LH_Complete": "1", "LH_PrefLoc": "1", "_sop": "13"}
    if "lego" in params["_nkw"].lower():
        params["LH_ItemCondition"] = "1000"
    if unit_price and unit_price > 0:
        params["_udlo"] = f"{unit_price * 0.6:.0f}"
        params["_udhi"] = f"{unit_price * 1.4:.0f}"
    return "https://www.ebay.co.uk/sch/i.html?" + urlencode(params)


def uk_deep_links(deal) -> dict[str, str]:
    q = _search_query(deal)
    retailer = (getattr(deal, "retailer", "") or "").strip()
    return {
        "ebay_sold": ebay_sold_url(deal),
        "ebay_sold_all": ebay_sold_url(deal, price_band=False),
        "ebay_active": "https://www.ebay.co.uk/sch/i.html?" + urlencode({"_nkw": q, "LH_PrefLoc": "1", "_sop": "15"}),
        "vinted": "https://www.vinted.co.uk/catalog?" + urlencode({"search_text": q, "order": "price_low_to_high"}),
        "topcashback": "https://www.topcashback.co.uk/search/merchants/?s=" + quote_plus(retailer or q),
    }


# ---- eBay auctions, for the user to open: the app itself never reads these pages ------------------------------------------
AUCTION_FILTERS = {"LH_Auction": "1", "LH_ItemCondition": "1000", "LH_PrefLoc": "1", "_sop": "1"}  # auctions, Brand New, UK only, ending soonest
MOST_WORDS = 100  # letters eBay takes in its search box


def ebay_auctions_url(query: str, most: float = 0.0) -> str:
    """Brand-new UK auctions ending soonest. ``most``: hide those already above this bid."""
    params = {"_nkw": (query or "")[:MOST_WORDS], **AUCTION_FILTERS}
    if most and most >= 1:
        params["_udhi"] = f"{most:.0f}"
    return "https://www.ebay.co.uk/sch/i.html?" + urlencode(params)
