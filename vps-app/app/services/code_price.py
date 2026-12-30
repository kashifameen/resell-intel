"""Discord monitors post Argos prices with the checkout code already taken off, without saying so.

The shop page then shows a higher price (seen 23 Dec 2026: posted at £63.70, on the page at £91.00, 30% code), so the
card, report and alert say a code is probably needed and, where the sums give it away, the price without it.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

CODE_PCTS = (10, 15, 20, 25, 30, 40, 50, 60)
_DISCOUNT_CHANNEL_RE = re.compile(r"discount|clearance|price[-_\s]?error|voucher|promo", re.IGNORECASE)


def price_without_code(price: float) -> tuple[float, int] | None:
    """(shelf price, code %) when an odd price such as £63.70 is exactly one usual code off a £x.00 or £x.99 price."""
    pence = round((price or 0) * 100)
    if pence < 500 or pence % 100 in (0, 49, 50, 95, 99):
        return None  # looks like an ordinary shelf price
    found = []
    for pct in CODE_PCTS:
        whole = round(pence / (100 - pct))
        for shelf in (whole * 100, whole * 100 - 1):
            if shelf > pence and abs(shelf * (100 - pct) / 100 - pence) <= 0.51:
                found.append((shelf / 100, pct))
    return found[0] if len(found) == 1 else None


def _is_argos(deal) -> bool:
    try:
        host = (urlparse(getattr(deal, "buy_url", "") or "").netloc or "").lower()
    except ValueError:
        return False
    return host in ("argos.co.uk", "www.argos.co.uk")


def needs_unposted_code(deal) -> bool:
    """True when an Argos discount-post price probably had a checkout code subtracted that the post did not name."""
    if not _is_argos(deal):
        return False
    from app.services.checkout import codes_of
    from app.services.monitor_embed import read_monitor_post

    if codes_of(deal):
        return False
    price = float(getattr(deal, "buy_price_gbp", 0) or 0)
    if price_without_code(price):
        return True
    if _DISCOUNT_CHANNEL_RE.search(getattr(deal, "channel_name", "") or ""):
        return True
    post = read_monitor_post(getattr(deal, "raw_text", "") or "")
    was = post.was_price if post is not None else None
    if was and price > 0 and (was - price) / was >= 0.25:
        return True
    return False


def code_note(deal) -> str:
    """A short warning for a deal whose price probably needs a code, or ""."""
    if not _is_argos(deal):
        return ""
    price = float(getattr(deal, "buy_price_gbp", 0) or 0)
    worked_out = price_without_code(price)
    if worked_out:
        shelf, pct = worked_out
        return f"🎟️ £{price:.2f} probably needs a {pct}% off code at checkout: the page may show £{shelf:.2f}"
    return "🎟️ This price may need a discount code: check your Argos basket before paying"
