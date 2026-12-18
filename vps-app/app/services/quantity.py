"""How many of a winner it is sensible to buy, from how fast it sells and how many are already listed."""

from __future__ import annotations

from typing import Any


def buy_quantity(deal: Any) -> dict | None:
    """{"qty", "weekly", "active", "note"} for a qualified deal with eBay counts, else None.

    Aim to hold no more than about a quarter of a week's sales, fewer when listings already outnumber 90 days of
    sales (a crowded market sells slowly and prices drop)."""
    sold, active = getattr(deal, "sold_90d_count", None), getattr(deal, "active_listings_count", None)
    if not getattr(deal, "qualified", False) or not sold or sold <= 0:
        return None
    weekly = sold / 13.0
    qty = max(1, min(10, int(weekly * 0.25)))
    note = ""
    if active is not None and active > sold:
        qty, note = 1, "crowded: more listed than sold in 90 days"
    elif (getattr(deal, "price_basis", "") or "") != "verified":
        qty, note = min(qty, 2), "sold price is an estimate"
    return {"qty": qty, "weekly": round(weekly, 1), "active": active, "note": note}
