"""Free checks that stop the AI budget going on posts that cannot make money.

A shop's old price is, for ordinary goods, the most they resell for. So the best case for a discount post is
selling at the old price: if that does not clear the profit bar, nothing will. Hyped products (sealed TCG, LEGO,
consoles, collectables) do sell above retail, so they are never filtered here.
"""

from __future__ import annotations

import re

from app.services.monitor_embed import read_monitor_post

_HYPE_RE = re.compile(
    r"\b(?:lego|pok[eé]mon|tcg|etb|elite\s+trainer|booster|ultra\s+premium|one\s+piece|lorcana|riftbound|"
    r"magic\s*:?\s*the\s+gathering|mtg|yu-?gi-?oh|topps|panini|nintendo|switch\s*2?|playstation|ps5|xbox|"
    r"steam\s+deck|meta\s+quest|pop\s+mart|labubu|jellycat|funko|hot\s+wheels|squishmallows?|warhammer|"
    r"stanley|limited\s+edition|collector'?s|exclusive|pre-?order|numbered|sold\s+out|restock(?:ed)?\s+hype)\b",
    re.IGNORECASE,
)


def is_hype(text: str) -> bool:
    return bool(_HYPE_RE.search(text or ""))


def best_case_profit(price: float, was_price: float | None, *, fee_pct: float, shipping: float) -> float:
    """Profit if it sells at the shop's old price (or, with no old price, at today's price)."""
    top = was_price if was_price and was_price > price else price
    return top - top * fee_pct / 100 - shipping - price


_RESTOCK_CHANNEL_RE = re.compile(r"restock|in-?stock|monitor|oos", re.IGNORECASE)


def no_margin_at_rrp(text: str, urls: list[str] | None, runtime, channel_name: str = "") -> bool:
    """True when a monitor post of an ordinary product cannot clear the profit bar even at its old price.

    With no old price or discount in the post we only judge restock feeds (full price by nature); anywhere else the
    price may be a glitch or clearance, so it is left for the usual checks."""
    post = read_monitor_post(text or "", urls)
    if post is None or not post.price or is_hype(text):
        return False
    was = post.was_price
    if not was and post.discount_pct and 0 < post.discount_pct < 100:
        was = post.price / (1 - post.discount_pct / 100)
    if not was and not _RESTOCK_CHANNEL_RE.search(channel_name or ""):
        return False
    best = best_case_profit(post.price, was, fee_pct=float(runtime.platform_fee_pct),
                            shipping=float(runtime.default_shipping_gbp))
    return best < float(runtime.min_net_profit_gbp)
