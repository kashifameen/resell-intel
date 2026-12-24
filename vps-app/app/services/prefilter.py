"""Free checks that stop the AI budget going on posts that cannot make money.

A shop's old price is, for ordinary goods, the most they resell for. So the best case for a discount post is
selling at the old price: if that does not clear the profit bar, nothing will. Hyped products (sealed TCG, LEGO,
consoles, collectables) do sell above retail, so they are never filtered here.
"""

from __future__ import annotations

import re

from app.services.monitor_embed import read_monitor_post
from app.services.shop_list import known_shop

_HYPE_RE = re.compile(
    r"\b(?:lego|pok[eé]mon|tcg|etb|elite\s+trainer|booster|ultra\s+premium|one\s+piece|lorcana|riftbound|"
    r"magic\s*:?\s*the\s+gathering|mtg|yu-?gi-?oh|topps|panini|upper\s+deck|bowman|prizm|donruss|nintendo|switch\s*2?|playstation|ps5|xbox|"
    r"steam\s+deck|meta\s+quest|pop\s+mart|labubu|jellycat|funko|hot\s+wheels|squishmallows?|warhammer|"
    r"stanley|limited\s+edition|collector'?s|collector\s+(?:edition|booster|box|tin|chest)|steelbook|exclusive|pre[-\s]?orders?|numbered|sold\s+out|restock(?:ed)?\s+hype)\b",
    re.IGNORECASE,
)


def is_hype(text: str) -> bool:
    return bool(_HYPE_RE.search((text or "").replace("’", "'")))  # shops write "Collector’s Edition"


_WANTED_GPU_RE = re.compile(r"\brtx\s*-?50[789]0\b", re.IGNORECASE)  # sold by invitation at Amazon: not hyped otherwise
_SPECIAL_RE = re.compile(r"\b(?:pre-?\s?orders?|editions?|steelbook|amiibo|bundle|console)\b", re.IGNORECASE)


def is_hyped_offer(title: str, url: str, text: str = "") -> bool:
    """A hyped product by its name, or a pre-order or special edition at Nintendo's own UK shop, whose titles leave "Nintendo" out."""
    return is_hype(title) or bool(_WANTED_GPU_RE.search(title)) or (known_shop(url) == "Nintendo" and bool(_SPECIAL_RE.search(f"{title}\n{text}")))


def best_case_profit(price: float, was_price: float | None, *, fee_pct: float, shipping: float) -> float:
    """Profit if it sells at the shop's old price (or, with no old price, at today's price)."""
    top = was_price if was_price and was_price > price else price
    return top - top * fee_pct / 100 - shipping - price


# One monitor lists every option of a listing, each with its basket links or "OOS"
_OPTION_RE = re.compile(r'^"[^\n]*?" \[\d+\]: *(.*)$', re.MULTILINE)


def is_sold_out(text: str) -> bool:
    """The post itself says that every option is out of stock: a page just added, or a shop's old listing."""
    options = _OPTION_RE.findall(text or "")
    return bool(options) and all(o.strip().upper() == "OOS" for o in options)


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
    from app.services.postage import with_postage

    runtime = with_postage(runtime, post.title or "", post.price)
    best = best_case_profit(post.price, was, fee_pct=float(runtime.platform_fee_pct),
                            shipping=float(runtime.default_shipping_gbp))
    return best < float(runtime.min_net_profit_gbp)


# Big, heavy or awkward things: costly to post, slow to sell, easy to damage. The user wants small postable flips.
_BULKY_RE = re.compile(
    r"\b(?:desk\b(?!\s*(?:mat|lamp|fan|pad|light|organi[sz]er|tidy|calendar|toy|stand|mount))|"
    r"(?:office|gaming|dining|garden|desk|arm|rocking|accent|folding|camping|high)\s*chairs?|bar\s+stools?|"
    r"(?:dining|coffee|side|bedside|console|dressing|garden|picnic|pool|folding|kitchen)\s+tables?|table\s+and\s+chairs|"
    r"sofa|settee|couch|recliner|bean\s*bag|footstool|pouffe|wardrobe|bookcase|bookshelf|sideboard|dresser|"
    r"chest\s+of\s+drawers|drawers?\s+chest|shelving\s+unit|storage\s+unit|shoe\s+rack|tv\s+(?:stand|unit|bracket)|cabinet|"
    r"mattress|bed\s+frame|(?:single|double|king(?:\s*size)?|bunk|divan|sofa|ottoman|toddler|cabin)\s+bed|headboard|"
    r"rug|(?:full[- ]length|floor|wall|leaner)\s+mirror|"
    r"fridge|freezer|washing\s+machine|washer\s+dryer|tumble\s+dryer|dishwasher|cooker|(?:built-?in|double|single|range)\s+oven|"
    r"pizza\s+oven|hob|microwave|air\s*fryer|dehumidifier|radiator|"
    r"christmas\s+tree(?!\s*(?:decorations?|topper|skirt|lights|ornaments?|baubles?))|\d+(?:\.\d+)?\s*ft|"
    r"rattan|gazebo|parasol|trampoline|paddling\s+pool|swimming\s+pool|hot\s+tub|lay-?z-?spa|swing\s+set|climbing\s+frame|"
    r"playhouse|bbq|barbecue|fire\s*pit|patio\s+heater|lawn\s*mower|pressure\s+washer|wheelbarrow|ladder|"
    r"shed|greenhouse|summerhouse|fence\s+panels?|decking|workbench|tool\s+chest|generator|"
    r"treadmill|rowing\s+machine|cross\s+trainer|elliptical|weight\s+bench|dumbbells?|kettlebells?|barbell|weight\s+plates|"
    r"multi-?gym|punch\s*bag|(?:mountain|road|electric|exercise|kids'?|balance|hybrid|folding|bmx)\s+bike|e-?bike|"
    r"bicycle(?!\s*(?:helmet|lights?|lock|pump))|(?:electric|mobility|e-?)\s*scooter|kayak|paddle\s*board|roof\s+box|tyres?|"
    r"pram|pushchair|stroller|buggy|travel\s+system|car\s+seat|cot(?:\s*bed)?|playpen|stair\s+gate|"
    r"suitcases?|luggage\s+set)\b",
    re.IGNORECASE,
)
_BIG_SCREEN_RE = re.compile(r"(?<![\d.])\b(?:4\d|[5-9]\d|1\d\d)[\s-]*(?:\"|”|''|in(?:ch(?:es)?)?\b)", re.IGNORECASE)
_SCREEN_RE = re.compile(r"\b(?:tv|television|oled|qled|monitor|soundbar)\b", re.IGNORECASE)
# Toy and model versions of big things are small boxes.
_SMALL_VERSION_RE = re.compile(r"\b(?:lego|pok[eé]mon|funko|playmobil|sylvanian|hot\s+wheels|barbie|dolls?\s*house|miniature|"
                               r"model\s+kit|scalextric|die-?cast|trading\s+card|tcg|board\s+game|jigsaw|puzzle)\b", re.IGNORECASE)


def is_bulky(title: str) -> bool:
    """True for furniture, large appliances, big TVs, garden and gym kit: not a small, easily posted flip."""
    t = (title or "")[:300]
    if not t or _SMALL_VERSION_RE.search(t):
        return False
    return bool(_BULKY_RE.search(t)) or bool(_BIG_SCREEN_RE.search(t) and _SCREEN_RE.search(t))
