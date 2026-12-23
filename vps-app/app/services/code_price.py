"""Discord monitors post Argos prices with the checkout code already taken off, without saying so.

The shop page then shows a higher price (seen 23 Dec 2026: posted at £63.70, on the page at £91.00, 30% code), so the
card, report and alert say a code is probably needed and, where the sums give it away, the price without it.
"""

from __future__ import annotations

from urllib.parse import urlparse

CODE_PCTS = (10, 15, 20, 25, 30, 40, 50, 60)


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


def code_note(deal) -> str:
    """A short warning for a deal whose price probably needs a code, or ""."""
    try:
        host = (urlparse(getattr(deal, "buy_url", "") or "").netloc or "").lower()
    except ValueError:
        return ""
    if host not in ("argos.co.uk", "www.argos.co.uk"):
        return ""
    price = float(getattr(deal, "buy_price_gbp", 0) or 0)
    worked_out = price_without_code(price)
    if worked_out:
        shelf, pct = worked_out
        return f"🎟️ £{price:.2f} probably needs a {pct}% off code at checkout: the page may show £{shelf:.2f}"
    return "🎟️ This price may need a discount code: check your Argos basket before paying"
