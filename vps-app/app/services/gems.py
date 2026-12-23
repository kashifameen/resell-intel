"""Gems: the shared-feed deals worth dropping everything for. No extra AI cost: decided from data we already have.

A gem is qualified (clears the feed's profit bar, £30 by default, and the ROI gate), is priced from eBay sales you
can open (price basis "verified", not an AI estimate), at more than low confidence, and isn't in a saturated market.
"""

from __future__ import annotations

from typing import Any

from app.services.research import SATURATION_HIGH


def is_gem(deal: Any) -> bool:
    return bool(
        getattr(deal, "owner_user_id", None) is None
        and getattr(deal, "qualified", False)
        and (getattr(deal, "price_basis", "") or "") == "verified"
        and (getattr(deal, "price_confidence", "") or "") != "low"
        and (getattr(deal, "saturation_label", "") or "") != SATURATION_HIGH
    )


GEM_BACKFILL_SQL = (
    "UPDATE deals SET is_gem = 1 WHERE owner_user_id IS NULL AND qualified = 1 AND price_basis = 'verified' "
    "AND saturation_label != :high"
)
