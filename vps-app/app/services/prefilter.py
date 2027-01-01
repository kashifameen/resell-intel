"""Free checks that stop the AI budget going on posts that cannot make money.

A shop's old price is, for ordinary goods, the most they resell for. So the best case for a discount post is
selling at the old price: if that does not clear the profit bar, nothing will. Hyped products (sealed TCG, LEGO,
consoles, collectables) do sell above retail, so they are never filtered here.
"""

from __future__ import annotations

import re

from app.services.lanes import BEAUTY_TECH, BOOK, FRAGRANCE, JELLYCAT, POPMART, VINYL, WARHAMMER, WORN, has_edge, held_lane
from app.services.monitor_embed import read_monitor_post
from app.services.shop_list import known_shop

_HYPE_RE = re.compile(
    r"\b(?:lego|pok[eé]mon|tcg|etb|elite\s+trainer|booster|ultra\s+premium|one\s+piece|lorcana|riftbound|"
    r"magic\s*:?\s*the\s+gathering|mtg|yu-?gi-?oh|topps|panini|upper\s+deck|bowman|prizm|donruss|nintendo|switch\s*2?|playstation\s?\d?|ps5|xbox|"
    r"steam\s+deck|meta\s+quest|pop\s?mart|labubu|skull\s?panda|jellycat|funko|hot\s+wheels|squishmallows?|warhammer|"
    r"games\s+workshop|black\s+library|horus\s+heresy|age\s+of\s+sigmar|fairy\s?loot|illumicrate|broken\s+binding|goldsboro|folio\s+society|"
    r"(?:sprayed|sten?cil+ed)\s+edges?|(?:hand[\s-]?)?signed|zoetrope|"
    r"stanley|limited[\s-]+edition|collector'?s|collector\s+(?:edition|booster|box|tin|chest)|steelbook|exclusive|pre[-\s]?orders?|numbered|sold\s+out|restock(?:ed)?\s+hype)\b",
    re.IGNORECASE,
)


def is_hype(text: str) -> bool:
    return bool(_HYPE_RE.search((text or "").replace("’", "'")))  # shops write "Collector’s Edition"


# Anyone may call anything an exclusive: these words alone do not open the part of the day's searches kept for winners
_BARE_EDITION_RE = re.compile(r"\b(?:limited[\s-]+edition|collector'?s?(?:[\s-]+(?:edition|box|tin|chest))?|exclusive|numbered|(?:hand[\s-]?)?signed)\b", re.IGNORECASE)


def opens_reserve(title: str, url: str = "") -> bool:
    """A hyped product that may use the searches kept for winners whoever posts it. Never one of the resell lanes: until 24 Dec any
    Jellycat, Labubu or "exclusive" in a channel that had never won could take 40 searches an hour out of them."""
    return not held_lane(title, url) and is_hype(_BARE_EDITION_RE.sub(" ", (title or "").replace("’", "'")))


_WANTED_GPU_RE = re.compile(r"\brtx\s*-?50[789]0\b", re.IGNORECASE)  # sold by invitation at Amazon: not hyped otherwise
_SPECIAL_RE = re.compile(r"\b(?:pre-?\s?orders?|editions?|steelbook|amiibo|bundle|console)\b", re.IGNORECASE)


def is_hyped_offer(title: str, url: str, text: str = "") -> bool:
    """A hyped product by its name, a shoe or garment that may sell for more than the shop asks, or a pre-order or special edition at
    Nintendo's own UK shop, whose titles leave "Nintendo" out."""
    if held_lane(title, url) in WORN:
        return has_edge(title, url)
    return is_hype(title) or bool(_WANTED_GPU_RE.search(title)) or (known_shop(url) == "Nintendo" and bool(_SPECIAL_RE.search(f"{title}\n{text}")))


def best_case_profit(price: float, was_price: float | None, *, fee_pct: float, shipping: float) -> float:
    """Profit if it sells at the shop's old price (or, with no old price, at today's price)."""
    top = was_price if was_price and was_price > price else price
    return top - top * fee_pct / 100 - shipping - price


def old_price(post, text: str = "") -> float | None:
    """What the shop asked before, given as such or worked out from the discount in the post, else what its words say (``text``)."""
    if post.was_price or not post.price:
        return post.was_price
    if post.discount_pct and 0 < post.discount_pct < 100:
        return post.price / (1 - post.discount_pct / 100)
    return told_old_price(text, post.title, post.price)


# "usually £599", "RRP £599.99", "RRP of £599", "£599 RRP", "(was £599)", "down from £599"
_TOLD_WAS_RE = re.compile(r"(?<!\w)(?:was|(?:rrp|list\s+price)(?:\s+(?:of|is|was))?|usually|normally|(?:down|reduced)\s+from|instead\s+of)[\s:*_~]*£\s*(\d[\d,]*(?:\.\d{1,2})?)|"
                          r"£\s*(\d[\d,]*(?:\.\d{1,2})?)\s*rrp\b(?!\W*(?:(?:of|is|was)\s*)?£)", re.IGNORECASE)
_DOWN_TO_RE = re.compile(r"\b(?:down|reduced|dropped)\s+to\s+£\s*(\d[\d,]*(?:\.\d{1,2})?)\s+from\s+£\s*(\d[\d,]*(?:\.\d{1,2})?)", re.IGNORECASE)
# Any other price, but not "save £270", "£20 off" or "£4.99 delivery"
_ASKED_RE = re.compile(r"(?<!save )(?<!saving )(?<!delivery )£\s*(\d[\d,]*(?:\.\d{1,2})?)(?![\d.,]*\d)(?!\s*(?:off|saving|delivery|postage|cashback|voucher))", re.IGNORECASE)
_NAME_RE = re.compile(r"(?<!at )(?<!from )(?<!via )\b(?:[A-Z][\w+'-]*|[\w+-]*\d[\w+-]*)")  # a word written like a name or a model number
_NO_NAME = set("was rrp usually normally free great good best hot huge big massive lowest cheapest price prices deal deals sale drop dropped now only just new "
               "today back in stock black friday boxing day january clearance reduced offer gw games workshop list this these the it its is and for with code currently".split())


def told_was(text: str) -> tuple[float, str]:
    """(the old price a line gives, the line without it): "New Balance 650R £16 was £155"."""
    m = _TOLD_WAS_RE.search(text or "")
    return (float((m[1] or m[2]).replace(",", "")), f"{text[:m.start()]} {text[m.end():]}") if m else (0.0, text or "")


def told_old_price(text: str, title: str, price: float) -> float | None:
    """The first price the title, the description or the message above calls the old one, when it is this product's: nothing between it and
    this post's own price (or the start of its sentence) names something else, and the price it goes with is this post's."""
    ours = {word.lower() for word in re.findall(r"[\w+'-]+", title or "")} | _NO_NAME
    for m in _DOWN_TO_RE.finditer((text or "")[:4000]):  # "down to £47 from £170", when £47 is what this post asks
        now, before = (float(n.replace(",", "")) for n in m.groups())
        named = {w.lower() for w in _NAME_RE.findall(re.sub(r"£\s?[\d.,]+|\d+\s?%", " ", re.split(r"[.!?|]\s|\n|(?:Title|Description):", (text or "")[:m.start()])[-1]))} - _NO_NAME
        other = any(re.search(r"\d", word) for word in named - ours)  # "The GEL-Kayano 14 is also down to £47 from £170", under a GEL-1130
        if now == price < before and (len(named & ours) > 1 and not other or not named - ours):  # (and its sentence is about this product)
            return before
    message, _, first = (text or "")[:4000].partition("[Embed 1]")
    for in_post, part in ((False, message if first else ""), (True, (first or message).partition("[Embed 2]")[0])):
        for line in part.splitlines():
            told = list(_TOLD_WAS_RE.finditer(line))
            asked = [m for m in _ASKED_RE.finditer(line) if not any(was.start() < m.start() < was.end() for was in told)]
            for was in told:
                before = [m for m in asked if m.end() <= was.start()]
                goes_with = before[-1] if before else next((m for m in asked if m.start() >= was.end()), None)
                if goes_with is None and not in_post or goes_with is not None and float(goes_with[1].replace(",", "")) != price:
                    continue  # another product's, or a message that does not say whose it is
                between = re.split(r"[.!?|]\s|^(?:Title|Description):", line[before[-1].end() if before else 0:was.start()])[-1]
                value = float((was[1] or was[2]).replace(",", ""))
                if value > price and all(word.lower() in ours for word in _NAME_RE.findall(re.sub(r"£\s?[\d.,]+|\d+\s?%", " ", between))):
                    return value
    return None


_RESTOCK_CHANNEL_RE = re.compile(r"restock|in-?stock|monitor|oos", re.IGNORECASE)


def no_margin_at_rrp(text: str, urls: list[str] | None, runtime, channel_name: str = "") -> bool:
    """True when a monitor post of an ordinary product cannot clear the profit bar even at its old price.

    With no old price or discount in the post we only judge restock feeds (full price by nature); anywhere else the
    price may be a glitch or clearance, so it is left for the usual checks."""
    post = read_monitor_post(text or "", urls)
    if post is None or not post.price:
        return False
    was = old_price(post)
    if lane := held_lane(post.title, post.product_url):  # a £25 Jellycat sells for £25, a signed or retired one for what somebody pays
        if has_edge(post.title, post.product_url) and (not was or lane not in (FRAGRANCE, BEAUTY_TECH)):
            return False
    elif is_hype(text):
        return False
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
    r"bicycle(?!\s*(?:helmet|lights?|lock|pump|line\s+(?:wo)?men|(?:\w+\s+){0,4}playing\s+cards?))|(?:electric|mobility|e-?)\s*scooter|kayak|paddle\s*board|roof\s+box|tyres?|"
    r"pram|pushchair|stroller|buggy|travel\s+system|car\s+seat|cot(?:\s*bed)?|playpen|stair\s+gate|"
    r"suitcases?|luggage\s+set)\b",
    re.IGNORECASE,
)
_BIG_SCREEN_RE = re.compile(r"(?<![\d.])\b(?:4\d|[5-9]\d|1\d\d)[\s-]*(?:\"|”|''|in(?:ch(?:es)?)?\b)", re.IGNORECASE)
_BIG_MONITOR_RE = re.compile(r"(?<![\d.])\b(?:2[7-9]|3\d)[\s-]*(?:\"|”|''|in(?:ch(?:es)?)?\b)", re.IGNORECASE)
_SMART_TV_RE = re.compile(r"\b(?:smart|4k|uhd|oled|qled|mini[\s-]?led)\s+tv\b", re.IGNORECASE)
_SCREEN_RE = re.compile(r"\b(?:tv|television|oled|qled|monitor|soundbar)\b", re.IGNORECASE)
# Toy and model versions of big things are small boxes.
_SMALL_VERSION_RE = re.compile(r"\b(?:lego|pok[eé]mon|funko|playmobil|sylvanian|hot\s+wheels|barbie|monster\s+high|dolls?\s*house|miniature|"
                               r"model\s+kit|scalextric|die-?cast|trading\s+card|tcg|board\s+game|jigsaw|puzzle)\b", re.IGNORECASE)


# "The Lion, the Witch and the Wardrobe", "Jacob's Ladder", "Jellycat Amuseable Christmas Tree". A Ninja air fryer or BBQ stays bulky (user)
_IN_A_NAME_RE = re.compile(r"\b(?:wardrobe|cabinet|ladder|christmas\s+tree|shed|cot|couch|sofa|greenhouse|summerhouse|playhouse|generator|radiator|freezer|"
                           r"fridge|rug|bicycle|buggy|dresser|mattress|\d+(?:\.\d+)?\s*ft)\b", re.IGNORECASE)
_HOLDS_THEM_RE = re.compile(r"\b(?:storage|holds?|holder|display|furniture|floor\w*|record\s+cabinet|vinyl\s+(?:cabinet|shed|rug|sofa))\b", re.IGNORECASE)

# Free-with-spend GWP promos and live rip/break streams: not standalone sealed products worth a CompsAPI search
_GWP_PROMO_RE = re.compile(
    r"\bfree\s+(?:gift\s+)?with\s+(?:any\s+)?(?:orders?|spend|purchases?)\s+(?:over|of)\s+£?\s*\d",
    re.IGNORECASE,
)
_LIVE_RIP_RE = re.compile(
    r"\b(?:opened\s+live\s+on\s+(?:twitch|tiktok|youtube|whatnot|instagram)|rip\s*(?:&|and|n)\s*ship|"
    r"(?:personal|live)\s+(?:box\s+)?break)\b",
    re.IGNORECASE,
)


def is_gwp_or_live_rip(title: str) -> str:
    """Return 'gwp_promo' or 'live_rip' when the post is a free-with-spend promo or rip-and-ship stream, else ''."""
    t = (title or "")[:300]
    if not t:
        return ""
    if _GWP_PROMO_RE.search(t):
        return "gwp_promo"
    if _LIVE_RIP_RE.search(t):
        return "live_rip"
    return ""


def is_bulky(title: str) -> bool:
    """True for furniture, large appliances, big TVs, 27\"+ desktop monitors, garden and gym kit: not a small, easily posted flip."""
    t = (title or "")[:300]
    if not t or _SMALL_VERSION_RE.search(t):
        return False
    lane = held_lane(t)
    if lane in (JELLYCAT, POPMART, WARHAMMER, BOOK, VINYL) and not _HOLDS_THEM_RE.search(t):
        t = _IN_A_NAME_RE.sub(" ", t)
    return (
        bool(_BULKY_RE.search(t))
        or bool(_BIG_SCREEN_RE.search(t) and _SCREEN_RE.search(t))
        or bool(_SMART_TV_RE.search(t))
        or bool(_BIG_MONITOR_RE.search(t) and re.search(r"\bmonitor\b", t, re.IGNORECASE) and not re.search(r"\bportable\b", t, re.IGNORECASE))
    )
