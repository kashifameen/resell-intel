"""Postage by parcel size, so profit on small items isn't understated by a flat parcel rate.

Four bands, guessed from the product title (and price, for LEGO, where the price tracks the box size):

  large letter  single booster packs, blind-bag minifigures, keyrings, pins, codes   ~ Royal Mail large letter
  small parcel  most flips: ETBs, booster boxes, small LEGO, Funko, headphones      = your own Settings postage
  medium parcel Ultra Premium Collections, consoles, LEGO from about £70,
                Warhammer battle boxes, box sets of hardbacks or 4+ records        ~ courier medium parcel
  large parcel  the biggest LEGO sets (about £180+ or UCS), vacuums, Ninja and
                coffee machines, fans, cast iron, a Really Big Jellycat            ~ courier large parcel

The small-parcel band is the postage you set in Settings, so your own figure still drives most deals; the other
bands only move away from it in the direction that is obviously right (a letter is never dearer than your parcel
rate, a big box never cheaper). These are estimates for a typical drop-off label, not quotes.
"""

from __future__ import annotations

import re

from app.services.card_box import box_min_roi, is_release_box
from app.services.lanes import BOOK, JELLYCAT, POPMART, VINYL, WARHAMMER, WORN, lanes

LARGE_LETTER_GBP = 1.85
MEDIUM_PARCEL_GBP = 6.50
LARGE_PARCEL_GBP = 9.99

LABELS = {"large_letter": "Large letter", "small": "Small parcel", "medium": "Medium parcel", "large": "Large parcel"}

_MULTI_RE = re.compile(r"\b(?:box|bundle|display|case|collection|set\s+of|multi-?pack|\d+\s*x|x\s*\d+|\d+\s*-?\s*packs?|"
                       r"tin|deck|triple|blister|binder|portfolio|figure|plush)\b", re.IGNORECASE)
# A physical video game: names a platform but isn't the console or kit. A game case fits a large letter.
_PLATFORM_RE = re.compile(r"\b(?:nintendo\s+switch(?:\s*2)?|switch\s*2|ps[45]|playstation\s*[45]|xbox\s+(?:series\s+[xs]|one))\b",
                          re.IGNORECASE)
_NOT_A_GAME_RE = re.compile(r"\b(?:console|bundle|controller|headset|charger|dock|collector'?s|limited\s+edition|"
                            r"amiibo|steelbook\s+edition|vr|camera|portal)\b", re.IGNORECASE)
_LETTER_RE = re.compile(
    r"\b(?:booster\s+pack|sleeved\s+booster|single\s+booster|minifigures?\s+(?:series|blind|bag)|blind\s+bag|"
    r"keyrings?|key\s*chains?|enamel\s+pins?|pin\s+badges?|stickers?|(?:digital|download|game)\s+code|"
    r"gift\s+card|e-?voucher|card\s+sleeves|deck\s+sleeves)\b",
    re.IGNORECASE,
)
_LARGE_RE = re.compile(r"\b(?:ultimate\s+collector|ucs|booster\s+box\s+case|(?:sealed|hobby|jumbo|hobby\s+box|delight)\s+case|vacuum|cordless\s+cleaner)\b",
                       re.IGNORECASE)
_MEDIUM_RE = re.compile(
    r"\b(?:ultra[\s-]+premium\s+collection|upc|super[\s-]+premium\s+collection|console|switch\s*2|ps5|"
    r"playstation\s*5|xbox\s+series|steam\s+deck|meta\s+quest|vr\s+headset|dyson|air\s+purifier|"
    r"collector'?s\s+edition|advent\s+calendar)\b",
    re.IGNORECASE,
)
# Heavy things that are not called what they are: a Ninja SLUSHi weighs 11kg, a 28cm casserole 6
_HEAVY_RE = re.compile(
    r"\bninja\b.*\b(?:slushi|creami|crispi|foodi|woodfire|luxe|speedi|double\s+stack|combi|blenders?|coffee|espresso|cookers?|fryers?|grills?|ovens?|processors?|ice\s+cream|soup|kitchen)\b"
    r"|\b(?:coffee|espresso|bean[\s-]+to[\s-]+cup)\s+(?:machines?|makers?)\b|\bsage\b.*\b(?:barista|oracle|bambino|duo[\s-]?temp)\b|\bde'?\s?longhi\b.*\b(?:magnifica|dedica|dinamica|eletta|specialista|rivelia)\b"
    r"|\bshark\b.*\b(?:stratos|power\s?detect|detect\s+pro|evo\s?power|hydro\s?vac|carpet\s?xpert|stain\s?striker|turbo\s?blade|flex\s?breeze|upright|lift-?away|stick|robot|mop|floor|carpet|tower|fan|(?:iz|nz|hz|nv|ip|cz|wd|ex|px|tf|fa)\d{3,4}\w*)\b"
    r"|\bdyson\b.*\b(?:v\d{1,2}|gen\s?5\w*|outsize|wash\s?g1|pencil\s?vac|submarine|ball|pure\s+(?:hot|cool)|hot\s?(?:\+|and|&)\s?cool|purifier|fans?|tp\d\d|am\d\d|big\+quiet)\b"
    r"|\bcast\s+iron\b|\bcasseroles?\b|\bdutch\s+oven\b", re.IGNORECASE)
_LIGHT_PART_RE = re.compile(  # and what is sold for them
    r"\b(?:blast|cups?|mugs?|lids?|pints?|tubs?|pods?|capsules?|descal\w+|cleaning\s+(?:tablets?|kit)|filters?(?!\s+coffee)|batter(?:y|ies)|attachments?|accessor\w+|replacement|spares?|brush(?:\s+head)?s?|"
    r"chargers?|carafes?|recipes?|cook\s?books?|mix|toys?|knobs?|liners?|sticker|tampers?|milk\s+frothers?|jugs?)\b", re.IGNORECASE)
_SMALL_THING_RE = re.compile(  # and what fits in one hand, whoever makes it
    r"\b(?:hand[\s-]+(?:blender|mixer|held\s+(?:blender|fan))s?|(?:handheld|personal|pocket|neck|mini)\s+fans?|chill\s?pill|(?:portable|mini|personal)\s+blenders?|kni(?:fe|ves)|scissors|"
    r"mini\s+(?:\w+\s+){0,2}(?:casseroles?|cocottes?|dutch\s+ovens?|pots?|skillets?)|stoneware|aeropress|v60|chemex|french\s+press|cafeti[eè]res?|moka|bialetti|bodum|hario|pour[\s-]?over|smart\s+scale|playmobil|playsets?)\b", re.IGNORECASE)
_COMES_WITH_RE = re.compile(r"\s(?:with|w/|incl?\.?|includ(?:es|ing)|plus|and|&|\+)\s|[,(|]", re.IGNORECASE)  # "Coffee Machine with Milk Frother" is a machine
_BATTLE_BOX_RE = re.compile(r"\b(?:leviathan|skaventide|indomitus|hivestorm|age\s+of\s+darkness|cursed\s+city|dominion|battle\s?force|army\s+(?:set|box)|launch\s+box|(?:ultimate|introductory|starter)\s+(?:starter\s+)?set)\b", re.IGNORECASE)
_BOX_SET_RE = re.compile(r"\b(?:box(?:ed)?\s?-?\s?sets?|(?:complete|full)\s+(?:set|series|collection)|(?:[4-9]|1\d)[\s-]+(?:books?|hardbacks?|volumes?))\b", re.IGNORECASE)
_MANY_RECORDS_RE = re.compile(r"\b(?:[4-9]|1\d|2\d)\s?x?\s?-?\s?(?:lps?|vinyls?|records?|discs?)\b|\b(?:[4-9]|1\d)\s?x\s?(?:vinyl|12)", re.IGNORECASE)
_LEGO_RE = re.compile(r"\blego\b", re.IGNORECASE)
_BULKY_WEAR_RE = re.compile(r"\b(?:(?<!sneaker )boots?|helmets?|(?:snow|skate|surf)\s?-?boards?|decks?|puff(?:er|a)s?|parkas?|(?:down|snow|ski|padded)\s+(?:jackets?|coats?)|nuptse|baltoro|over\s?coats?|trench|back\s?packs?|duff(?:el|le)s?|holdalls?|luggage)\b", re.IGNORECASE)
_NOT_THE_THING_RE = re.compile(r"\b(?:controller|charger|case\s+for|cover|stand|skin|screen\s+protector|game\s+for)\b",
                               re.IGNORECASE)


def _resell_size(title: str) -> str:
    """"large", "medium" or "" for the things of the resell lanes (services/lanes.py) that no small-parcel label carries."""
    if _HEAVY_RE.search(title) and not _SMALL_THING_RE.search(title) and not _LIGHT_PART_RE.search(_COMES_WITH_RE.split(title)[0]) and not re.search(r"\bblu-?ray\b|\bbook\b", title, re.IGNORECASE):
        return "large"
    which = lanes(title)
    if which & set(WORN) and _BULKY_WEAR_RE.search(title):
        return "medium"  # a shoe box and a folded hoodie go as a small parcel, these do not
    if JELLYCAT in which and re.search(r"\breally\s+(?:really\s+)?big\b", title, re.IGNORECASE):
        return "large"
    if WARHAMMER in which and _BATTLE_BOX_RE.search(title) and not re.search(r"\b(?:novel|book|codex|hardback|paperback|paints?)\b", title, re.IGNORECASE):
        return "medium"
    if BOOK in which and _BOX_SET_RE.search(title) and re.search(r"\bhard\s?-?(?:backs?|covers?)\b", title, re.IGNORECASE):
        return "medium"
    if VINYL in which and _MANY_RECORDS_RE.search(title):
        return "medium"
    return "medium" if POPMART in which and re.search(r"\b1000\s?%", title) else ""


def parcel_size(title: str, price_gbp: float | None = None, category: str = "") -> str:
    t = (title or "")[:300]
    price = float(price_gbp or 0)
    if (category or "").lower() == "trading_cards" and not _LEGO_RE.search(t) and _LETTER_RE.search(t) \
            and not _MULTI_RE.search(t):
        return "large_letter"
    if _LARGE_RE.search(t):
        return "large"
    if _LEGO_RE.search(t) and price:
        if price >= 180:
            return "large"
        if price >= 70:
            return "medium"
        if price < 8 and _LETTER_RE.search(t):
            return "large_letter"
        return "small"
    if resell := _resell_size(t):
        return resell
    if _PLATFORM_RE.search(t) and not _NOT_A_GAME_RE.search(t) and price and price < 90:
        return "large_letter"  # a physical game
    if _MEDIUM_RE.search(t) and not _NOT_THE_THING_RE.search(t):
        return "medium"
    if _LETTER_RE.search(t) and not _MULTI_RE.search(t):
        return "large_letter"
    return "small"


def postage_for(size: str, parcel_rate: float) -> float:
    parcel_rate = float(parcel_rate)
    if size == "large_letter":
        return round(min(LARGE_LETTER_GBP, parcel_rate), 2)
    if size == "medium":
        return round(max(MEDIUM_PARCEL_GBP, parcel_rate), 2)
    if size == "large":
        return round(max(LARGE_PARCEL_GBP, parcel_rate), 2)
    return round(parcel_rate, 2)


def packaging_cost(runtime) -> float:
    """The user's cost of a box, tape and label per sale (0 when not set). Counted with postage in every profit."""
    try:
        return max(float(getattr(runtime, "packaging_gbp", 0) or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


class _SizedRuntime:
    """The user's settings with default_shipping_gbp replaced by this item's postage, and for a new sealed card box their
    lower minimum ROI; everything else unchanged."""

    def __init__(self, base, postage: float, size: str, title: str) -> None:
        self._base = base
        self.default_shipping_gbp = round(postage + packaging_cost(base), 2)
        self.parcel_size = size
        if is_release_box(title):
            self.min_roi_pct = box_min_roi(base, title)

    def __getattr__(self, name):
        return getattr(self._base, name)


def with_postage(runtime, title: str, price_gbp: float | None = None, category: str = ""):
    """Settings to price this item with: the same object, but postage (and the minimum ROI of a card box) set for the item."""
    if runtime is None:
        return runtime
    base = runtime._base if isinstance(runtime, _SizedRuntime) else runtime
    if getattr(base, "size_based_postage", True) is False:
        return _SizedRuntime(base, base.default_shipping_gbp, "small", title) if packaging_cost(base) or is_release_box(title) else base
    size = parcel_size(title, price_gbp, category)
    return _SizedRuntime(base, postage_for(size, base.default_shipping_gbp), size, title)


def deal_parcel(deal) -> dict:
    """For a card or report: {'label', 'postage'} of the parcel this deal was priced with."""
    size = parcel_size(getattr(deal, "title", ""), getattr(deal, "buy_price_gbp", None), getattr(deal, "category", ""))
    return {"size": size, "label": LABELS[size], "postage": getattr(deal, "shipping_gbp", None)}
