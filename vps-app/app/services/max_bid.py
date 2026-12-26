"""The most to bid on an eBay auction, from sold prices the app already has. It never asks for a new one.

    kept      = sold price - eBay's selling fee - postage and packaging to your buyer
    most      = the lower of  kept - your minimum profit  and  kept / (1 + your minimum ROI)
    max bid   = most - what the seller asks for postage to you

``market`` works from the sold median, ``safe`` from the 25th percentile (three sales in four brought more than that). The minimum
profit and ROI are the auction ones in Settings: £15 and 25% to begin with, and both must be met.

eBay's Buyer Protection fee on a private seller's auction needs no line of its own: it is inside the bid you type.

Where the sold prices come from (``PriceBook``): deals priced from real eBay UK sales in the last 60 days, and the user's own
holdings valued the same way. An AI estimate, an asking price or a shop's RRP is never one, so a product with none of these has no
max bid rather than a made-up one.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha1
from statistics import median
from threading import Lock
from typing import Callable, Iterable, NamedTuple

from sqlalchemy import String, cast, func, or_, select

from app.models import Deal, LedgerEntry, SoldComp
from app.schemas import SoldCompItem
from app.services import card_games, edition_guard
from app.services.lanes import JELLYCAT
from app.services.lego import _NOT_THE_SET_RE, is_accessory, is_lego_set, number_in, sale_is_of
from app.services.postage import with_postage
from app.services.price_basis import VERIFIED
from app.services.product_key import comparable, plain_title, product_key
from app.services.said_elsewhere import in_mm, other_height, told_height, told_mm, told_title
from app.services.same_item import _FUNKO_SPECIAL_RE, _PART_RE as _SPARE_PART_RE, _stem, _tokens, _unknown, _worn, is_card_product, is_multi, is_same_item, norm
from app.services.valuation import FEW, STALE_DAYS
from app.services.watchlist import term_matches

MOST_PRICES = 6000  # of the newest deals; a page must not wait for more
FRESH_FOR = timedelta(minutes=10)  # how long one reading of the database serves
MOST_TITLES = 40  # of one product: enough spellings, and an auction must not wait for hundreds of tests
A_LITTLE_OLDER = timedelta(days=21)  # a price from three sales or more, this much older, beats a newer one from one or two


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


# ---- the sums ----------------------------------------------------------------------------------------------------------
def pennies_down(value: float) -> float:
    """A bid a penny over the limit is over the limit."""
    return math.floor(round(value * 100, 4)) / 100


@dataclass(frozen=True)
class MaxBid:
    """What one sold price allows. ``most`` is the whole cost, postage to you included; 0 when no bid leaves enough."""

    sold: float
    fee: float
    postage_out: float  # to your buyer, with packaging
    kept: float
    most: float

    def bid(self, postage_in: float = 0.0) -> float:
        return max(0.0, pennies_down(self.most - postage_in))

    def profit(self, bid: float, postage_in: float = 0.0) -> float:
        return round(self.kept - bid - postage_in, 2)

    def roi_pct(self, bid: float, postage_in: float = 0.0) -> float:
        cost = bid + postage_in
        return round((self.kept - cost) / cost * 100, 1) if cost > 0 else 0.0


def max_bid(sold: float, runtime, title: str, category: str = "", parcel_at: float = 0.0) -> MaxBid:
    """``runtime``: the user's settings. The parcel is sized by what the item sells for (``parcel_at``), so a big LEGO set is not posted
    as a small one."""
    sized = with_postage(runtime, title, parcel_at or sold, category)
    fee = round(sold * sized.platform_fee_pct / 100, 2)
    kept = round(sold - fee - sized.default_shipping_gbp, 2)
    most = min(kept - runtime.auction_min_profit_gbp, kept / (1 + runtime.auction_min_roi_pct / 100))
    return MaxBid(sold=round(sold, 2), fee=fee, postage_out=sized.default_shipping_gbp, kept=kept, most=max(0.0, pennies_down(most)))


@dataclass(frozen=True)
class Bids:
    """Both answers for one product."""

    market: MaxBid
    safe: MaxBid


def bids_for(market: float, low: float, runtime, title: str, category: str = "") -> Bids:
    """It is one box: the safe bid has to pay for the same parcel as the market one."""
    return Bids(market=max_bid(market, runtime, title, category), safe=max_bid(min(low, market), runtime, title, category, parcel_at=market))


# ---- is it the same product? -------------------------------------------------------------------------------------------
_BLIND_BOX_RE = re.compile(r"\bpop\s?mart\b|\blabubus?\b|\bblind\s*box(?:es)?\b|\bsonny\s+angels?\b|\bskull\s?panda\b|\bsmiski\b|\bmystery\s+figures?\b", re.IGNORECASE)
_WHOLE_SET_RE = re.compile(
    r"\b(?:whole|full|complete|entire|sealed)\s+(?:set|case|box\s+set|series|display|tray)\b|\bset\s+of\s+\d+|\b(?:case|box|tray|display)\s+of\s+\d+"
    r"|\bwhole\s+(?:box|display)\b|\bdisplay\s+(?:box|case)\b", re.IGNORECASE)
_SOME_RE = re.compile(r"\b([2-9]|\d\d)\s*(?:x\s*)?(?:pcs?|pieces?|(?:blind\s*)?boxes|figures?|blind\s*box(?:es)?)\b", re.IGNORECASE)
_JUST_ONE_RE = re.compile(r"\bsingles?\b|\bblind\s*box\b|\b(?:1|one)\s*(?:x\s*)?(?:pc|piece|box|figure)\b|\b(?:x\s*1|1\s*x)\b|\bindividual\b|\brandom\b|\bconfirmed\b|\bsecret\b|\bchase\b", re.IGNORECASE)


_OUT_OF_A_SET_RE = re.compile(r"\b(?:from|out\s+of|of)\s+(?:(?:an?|the|my|new|sealed|full|whole|complete|entire)\s+){0,3}(?:set|case|box|display|tray)\b(?!\s+of\s+\d)"
                              r"|\b(?:from|out\s+of)\s+(?:(?:an?|the|my|new|sealed|full|whole|complete|entire)\s+){0,3}(?:set|case|box|display|tray)\b", re.IGNORECASE)


def blind_box_part(title: str) -> str:
    """"set" for a whole set of blind boxes, "one" for a single one, "?" when it does not say, "" for anything else. A set of twelve
    sells for ten times what one box does, under nearly the same title."""
    if not _BLIND_BOX_RE.search(title or ""):
        return ""
    if _OUT_OF_A_SET_RE.search(title):
        return "one"  # "1 box from whole set"
    return "set" if _WHOLE_SET_RE.search(title) else f"{some[1]} of them" if (some := _SOME_RE.search(title)) else "one" if _JUST_ONE_RE.search(title) else "?"


_LEGO_BOX_TALK_RE = re.compile(r"\b(?:new|sealed|brand\s+new|factory\s+sealed)(?:\s*(?:&|and|\+|,|-|/)?\s*(?:in|sealed|unopened|unused|boxed))*\s+(?:original\s+|sealed\s+)?box(?:ed)?\b", re.IGNORECASE)


# Parts of a set, sold under its number. "with 9 minifigures" is the whole set; "7541 pieces" is how big it is
_LEGO_PART_RE = re.compile(
    r"(?<!with )(?<!with \d )(?<!with \d\d )(?<!incl )(?<!includes )(?<!including )(?<!inc )\bminifig(?:ure)?s?\b(?!\s+(?:included|incl))|\bonly\b"
    r"|(?<!\d )(?<!\d\d )\b(?:pieces?|parts?|bricks?)\b(?!\s*count)|(?<!poly )(?<!gift )(?<!paper )\bbags?\b"
    r"|\b(?:canopy|cockpit|torsos?|helmets?|capes?|weapons?|tiles?|baseplates?|hull|wheels?|figures?|polybags?|magazine|flags?|dish|radar|turrets?|landing\s+gear|cards?|t-?\s?shirts?|key\s?(?:chains?|rings?)|plaque|mug|posters?|prints?)\b", re.IGNORECASE)
_WITH_FIGURES_RE = re.compile(r"(?:(?:\bwith|\bw/|\binc(?:l(?:udes?|uding)?)?\.?|\bplus)\s+(?:(?!only\b)(?:[\w'’-]+,?|&|\+)\s+){0,7}?|(?:&|\+|\band)\s+(?:all\s+)?(?:\d+\s+)?)(?:mini\s?)?fig(?:ure)?s?\b"
                              r"|\b\d+\s+(?:mini\s?)?fig(?:ure)?s?\s+included\b", re.IGNORECASE)
_COUNTED_FIGURES_RE = re.compile(r"(?<!all )(?<!only )(?<!just )\b\d{1,2}\s+mini\s?fig(?:ure)?s?\b(?!\s+(?:only|from|bundle|lot|set|new\s*$))", re.IGNORECASE)  # beside a piece count or "sealed": how big it is
_WHOLE_LEGO_RE = re.compile(r"\b\d[\d,]{2,5}\s*(?:pcs?|pieces?|parts|bricks)\b|\bsealed\b|\bbnisb\b|\bmisb\b", re.IGNORECASE)
_PIECE_COUNT_RE = re.compile(r"\b\d[\d,]{2,5}\s*(?:pcs?|pieces?|parts|bricks)\b", re.IGNORECASE)  # "10001 pieces" is no second set number
_FIGURE_NUMBER_RE = re.compile(r"\b(?:adp|bat|cas|col(?:hp|mar)?|cty|dp|frnd|hol|hp|iaj|idea|jw|loc|lor|mar|min|nex|njo|pi|poc|sc|sh|soc|spd|st|sw|tlm|toy|trn|twn|uni)\d{3,4}[a-z]?\b", re.IGNORECASE)  # BrickLink's
_PROMO_RE = re.compile(r"(?<!with )(?<!and )(?<!includes )(?<!& )(?<!\+ )\b(?:promo(?:tional)?|code|stamped|metal|energy)\s+cards?\b", re.IGNORECASE)

# "Han Solo from set 75192", "metal card out of the 151 UPC". Not "from a smoke free home" or "from Argos"
_FROM_RE = re.compile(r"\b(?:from|out\s+of|taken\s+(?:from|out)|removed\s+from)\s+(?!(?:an?\s+|the\s+|our\s+|my\s+)?(?:print\b|stock\b|production\b|box\b|smoke|pet|clean|uk\b|u\.k|england|london|shop|store|retailer|official|argos|smyths|amazon|ebay|"
                      r"john\s+lewis|currys|tesco|asda|entertainer|pok[eé]mon\s+cent|games\s+workshop|stock\b|new\b|£|lego(?!\s+(?:set\b|\d))))", re.IGNORECASE)
_WITH_THE_REST_RE = re.compile(r"(?:\bwith\b|\bw/|\bincl(?:udes?|uding)?\b\.?|\binc\b\.?|\bfeaturing|\bcontains|\bcomes\s+with|\bplus\s+(?=free\b)|\bfree\s+(?!p|d|uk|fast|ship|home))(?!.*\bonly\b).*$"
                               r"|\(\s*(?:with|incl?|includes|including|contains|[2-9]\s|\d\d\s)[^)]*\)", re.IGNORECASE)  # "with 16 packs, metal card and playmat"
# What comes out of a box or off a product and is sold new under the product's whole name
_LOOSE = (r"(?:ear\s*|replacement\s+)?cushions?|ear\s?(?:pads?|tips?|hooks?)|slider(?:\s+arm)?s?|yokes?|(?:speaker|audio)\s+drivers?|driver\s+units?|hinges?|head\s?band\s+(?:pad|cover|cushion)s?"
          r"|(?:usb(?:[\s-]?c)?|charg(?:er|ing)|power|mains|aux|audio|hdmi)\s+(?:lead|cable|adapt[eo]r|brick|plug|cord)s?|pcbs?|(?:logic|circuit|mother|main|microphone|mic|charging|power|usb|button)\s?boards?|(?:ear\s?)?bud|(?:storage|carry(?:ing)?|travel|outer|retail|shipping)\s+(?:box|case|bag|pouch|carton)|display\s+case|acrylic"
          r"|disc\s+drives?\b(?!.*\bconsole)|play\s?mats?|(?:box\s+)?toppers?|dice|dividers?|binders?|coins?|tokens?|metal\s+cards?|energy\s+cards?|energies|code\s+cards?|base\s+set|sleeves|wrappers?|inserts?|booklets?|manuals?|instructions?|posters?|slip\s?(?:case|cover)s?|dust\s?(?:jacket|cover)s?|obi(?:\s+strip)?|"
          r"skins?|faceplates?|side\s?plates?|cover\s?plates?|shells?|housings?|joy-?\s?cons?\b(?!.*\bconsole)|dock(?:ing\s+station)?s?|stands?|remotes?|straps?|bands?|filters?|blades?|nozzles?|(?<!\dh )(?<!hour )(?<!hr )(?<!long )(?<!no )batter(?:y|ies)\b(?!\s+(?:life|pack|powered|included|operated))|(?<!no )(?<!non )(?<!without )heatsinks?|brackets?|cadd(?:y|ies)|enclosures?|trays?")
_LOOSE_RE = re.compile(rf"\b(?:{_LOOSE})\b", re.IGNORECASE)
_IN_ITS_CASE = r"\bin\s+(?:(?:an?|its|the|original)\s+)?(?:(?:hard|soft|carry(?:ing)?|storage|travel)\s+)+(?:case|bag|pouch)\b"
_COMES_WITH_RE = re.compile(rf"{_IN_ITS_CASE}|{_WITH_THE_REST_RE.pattern}", re.IGNORECASE)
_CHARGING_CASE_RE = re.compile(r"(?<!with )(?<!and )(?<!& )(?<!\+ )(?<!incl )(?<!includes )(?<!including )(?<!inc )\b(?:(?:magsafe|wireless|lightning|usb[\s-]?c|replacement|genuine|original)\s+)*charging\s+case\b", re.IGNORECASE)
_WITH_CHARGING_CASE_RE = re.compile(r"(?:\bw/|\bwith|\band|&|\+|\binc(?:l(?:udes?|uding)?)?\.?)\s+(?:[\w-]+\s+){0,3}charging\s+case\b", re.IGNORECASE)
_JUST_THE_BOX_RE = re.compile(r"\b(?:\d+\s?[gt]b|\d+mm|\w+-?\d+xm\d|console|headphones|earbuds|handset|phone|watch|pro|max|plus|ultra|mini|oled|amoled|sapphire)\s+(?:(?!(?:new|sealed|in|with|and|original|unopened|unused|boxed|full|brand|factory|the|its|a)\b)[a-z]+\s+){0,3}box\b(?!\s+(?:sealed|unopened|unlocked|set))", re.IGNORECASE)
_ENDS_IN_BOX_RE = re.compile(r"(?<!sealed )(?<!unopened )(?<!new )(?<!original )(?<!blind )\bbox\b(?:\W+(?:(?:brand\s+)?new|genuine|official|(?:and|&)\s+(?:instructions?|manual)))*\W*$", re.IGNORECASE)  # "Dyson V15 Detect Box New"
_IN_THE_BOX_RE = re.compile(r"(?:\b(?:in|with|inc|incl)|\bw/|[&+])\s*(?:[\w-]+\s+){0,4}box\b", re.IGNORECASE)
_WITHOUT_RE = re.compile(r"\b(?:no|without|missing|minus|excluding|excludes)\s+(?:the\s+|any\s+)?(?:booster\s+)?(?:packs?|boosters?|cards?|codes?|contents?|inner|controllers?|remote|accessories|disc|discs|lid|slip\s?case|records?|vinyl|(?:mini\s?)?fig(?:ure)?s?|paddles?|bowls?|drawers?|jugs?)\b(?!\s+(?:needed|required))", re.IGNORECASE)
_NO_BATTERY_RE = re.compile(r"\b(?:no|without|missing|minus|excluding)\s+(?:the\s+|any\s+)?batter(?:y|ies)\b(?!\s+(?:needed|required))", re.IGNORECASE)
_LEGO_WITHOUT_RE = re.compile(r"\b(?:no|without|missing|minus)\s+(?!(?:longer|reserve|returns?|damage|dents?|offers?|time|box\s+damage|hassle|vat|import|marks?|tears?|rips?|more)\b)[a-z]", re.IGNORECASE)
_PACKS_OF_IT_RE = re.compile(r"\b(?:etb|trainer\s+box|upc|(?:ultra|super)?\s*premium\s+collection|trove)[^|(+]{0,30}\b(?:packs?|boosters|1\s+booster|deck\s+box)\b(?!\s+fresh)"
                             r"|\b(?:booster|hobby)\s+box\b(?:[^|(+]{0,30}?\s)?(?:1\s+(?:booster|pack)|(?<!\d )(?<!\dx )(?<!\d x )booster\s+packs?|(?<!\d )(?<!\dx )(?<!\d x )(?<!booster )packs?)\b(?!\s+(?:fresh|per))", re.IGNORECASE)
_ONE_CARD_RE = re.compile(r"\b(?!trading\b|game\b|playing\b|tcg\b|sports?\b|football\b|the\b|pok[eé]mon\b)[a-z]+\s+card\b(?!\s*(?:game|set|box|pack|collection|tcg|case|booster|tin|bundle|display|deck|\())", re.IGNORECASE)
_LANGUAGE_RE = re.compile(r"\b(italian|spanish|portuguese|dutch|polish|french|german|korean|chinese|thai|indonesian|japanese|russian|czech)\b", re.IGNORECASE)
_CONSOLE_RE = re.compile(r"\b(?:garmin|fenix|fitbit|xbox|play\s?station|ps\s?[345]|switch|steam\s+deck|rog\s+ally|legion\s+go|iphone|ipad|galaxy|pixel|watch|macbook)\b", re.IGNORECASE)
_PART_OF_A_CONSOLE_RE = re.compile(r"\bhard\s+drives?\b|(?<!inch )(?<!\" )(?<!hdr oled )(?<!touch )\bscreens?\b|\bdisplay\s+(?:assembly|panel)\b|\bback\s+(?:glass|cover)\b|\bfans?\b"
                                   r"|(?<!mp )(?<!action )(?<!security )(?<!with )\bcameras?\b(?!\s+(?:control|system|phone|smartphone))|\b(?:memory\s+cards?|lcds?|ssds?|buttons?|speakers?|microphones?|sensors?|crowns?)\b(?=\W*(?:(?:brand|new|sealed|genuine|official|oem|original|boxed|bnib|uk|black|white|replacement)\b\W*)*$)", re.IGNORECASE)
_KITCHEN_PART_RE = re.compile(r"(?<!\d )(?<!\d-)(?<!dual )(?<!double )(?<!twin )(?<!two )(?<!with )\b(?:drawers?|jugs?|lids?|paddles?|bowls?|crisper\s+plates?|baskets?|tanks?)\b(?=\W*(?:(?:brand|new|sealed|genuine|official|original|boxed|bnib|uk|black|white|grey|x?\d)\b\W*)*$)", re.IGNORECASE)
_BOX_SET_RE, _VINYL_RE = re.compile(r"\bbox\s?-?\s?set\b", re.IGNORECASE), re.compile(r"\bvinyl\b|\b\d?\s?x?\s?lps?\b", re.IGNORECASE)


def _found(pattern: re.Pattern, title: str) -> set[str]:
    return {_stem(re.sub(r"[\W\d_]+", "", m if isinstance(m, str) else m[0]).lower()) for m in pattern.findall(title)}


def part_of(ours: str, theirs: str) -> bool:
    """The listing is for something out of our product's box, or for the product with something missing: it has a word for that which our
    own title does not have. No such list is complete; ``extra_words`` is for the rest."""
    alone = _COMES_WITH_RE.sub(" ", theirs)  # without what it says comes with the product
    if _WITHOUT_RE.search(theirs) and not _WITHOUT_RE.search(ours) or _NO_BATTERY_RE.search(theirs) and not re.search(r"\bbody\b|\bbare\b|\bno\b|\bwithout\b", ours, re.IGNORECASE) \
            or _FROM_RE.search(theirs) and not re.search(r"\b(?:from|out\s+of)\b", ours, re.IGNORECASE) \
            or _PROMO_RE.search(alone) and not _PROMO_RE.search(ours):
        return True
    if is_lego_set(theirs):
        return bool(_LEGO_WITHOUT_RE.search(theirs)) or bool(_FIGURE_NUMBER_RE.search(theirs)) or bool(_found(_LEGO_PART_RE, _WITH_FIGURES_RE.sub(" ", _PIECE_COUNT_RE.sub(" ", _COUNTED_FIGURES_RE.sub(" ", theirs) if _WHOLE_LEGO_RE.search(theirs) else theirs))) - _found(_LEGO_PART_RE, ours))
    if blind_box_part(theirs) and re.search(r"\bcards?\b", theirs, re.IGNORECASE) and not re.search(r"\bcards?\b", ours, re.IGNORECASE):
        return True
    if card_games.is_card_game(theirs) and _ONE_CARD_RE.search(alone) and not re.search(r"\bcards?\b", ours, re.IGNORECASE):
        return True  # "151 UPC Mew card"
    if _found(_LOOSE_RE, alone) - _found(_LOOSE_RE, ours) or _PACKS_OF_IT_RE.search(alone) and not re.search(r"\bpacks?\b", ours, re.IGNORECASE):
        return True
    if _CHARGING_CASE_RE.search(_WITH_CHARGING_CASE_RE.sub(" ", theirs)) and not _CHARGING_CASE_RE.search(ours) or _only_the_box(ours, theirs):
        return True
    if _found(_KITCHEN_PART_RE, alone) - _found(_KITCHEN_PART_RE, ours):
        return True
    return bool(_CONSOLE_RE.search(ours) and _found(_PART_OF_A_CONSOLE_RE, theirs) - _found(_PART_OF_A_CONSOLE_RE, ours))


# Said of a thing made for the product. Some of it may stand in a genuine title too: that costs a chance, never money
_ADD_ON_RE = re.compile(r"\b(?:(?<!in )(?<!charging )cases?|covers?|chargers?|cables?|skins?|straps?|stands?|holders?|mounts?|docks?|stickers?|decals?|protectors?|sleeves?|shells?|adapt[eo]rs?|key\s?(?:chains?|rings?)|grips?|keyboards?|pouch(?:es)?|"
                        r"earbud|earpieces?|left|right|fits|compatible|replacement|spares?|bumpers?|lens(?:es)?|films?|tempered\s+glass)\b", re.IGNORECASE)
_DESCRIBED = {"screen", "head", "feet", "body", "motor"}  # "7.9 inch screen", "Motorhead": part_of has looked at the screens


def _only_the_box(ours: str, theirs: str) -> bool:
    if re.search(r"\bbox\b", ours, re.IGNORECASE) or card_games.is_card_game(norm(theirs)) or is_card_product(theirs):
        return False
    return bool(_JUST_THE_BOX_RE.search(theirs) or _ENDS_IN_BOX_RE.search(theirs) and not _IN_THE_BOX_RE.search(theirs))


def less_than_the_product(entry: str, title: str) -> bool:
    """For a watchlist entry matched by its words alone: the auction is for a part of it, one box of a set, or more than one."""
    if part_of(entry, title) or is_multi(title) != is_multi(entry) or blind_box_part(title) not in ("", "?", "set", blind_box_part(entry)) or _worn(norm(title)):
        return True
    alone = _COMES_WITH_RE.sub(" ", _WITH_CHARGING_CASE_RE.sub(" ", title))
    a, b = norm(entry), norm(alone)
    if _found(_ADD_ON_RE, b) - _found(_ADD_ON_RE, a) or not is_lego_set(title) and {_stem(w) for w in _SPARE_PART_RE.findall(b)} - {_stem(w) for w in _SPARE_PART_RE.findall(a)} - _DESCRIBED:
        return True
    if _only_the_box(entry, title):  # part_of leaves a LEGO set's box to same_product
        return True
    return bool(re.search(rf"\bfor\s+(?:the\s+|your\s+|use\s+with\s+)?(?:\w+\s+){{0,2}}?{re.escape(entry.split()[0])}\b", title, re.IGNORECASE)) if entry.split() else False


def _one_way(title: str) -> str:
    """What shops and sellers never write alike: "Warhammer 40,000" and "40k", "M.2" and "M2", "Western Digital" and "WD", and a shop's "1 x" in front."""
    title = re.sub(r"\bwestern\s+digital\b(?:\s+wd\b)?", "WD", re.sub(r"^\W*1\s*[x×]\s+", "", title or "", flags=re.IGNORECASE), flags=re.IGNORECASE)
    title = re.sub(r"\bhdd\b", "hard drive", title, flags=re.IGNORECASE)
    if re.search(r"\bhard\s+(?:drive|disk)\b", title, re.IGNORECASE):
        title = re.sub(r"\bsurveillance\b|\bsata(?:\s*(?:iii|3))?\b|\b[23]\.5\s*(?:\"|”|''|-?\s?inch\b)", " ", title, flags=re.IGNORECASE)
    return re.sub(r"\bm\.2\b", "M2", re.sub(r"\b40(?:,?\s?000|\s?k)\b", "40k", title, flags=re.IGNORECASE), flags=re.IGNORECASE)


def _funko_sort(title: str) -> set[str]:
    return {"glow" if w.startswith(("glow", "gitd")) else w for w in _FUNKO_SPECIAL_RE.findall(norm(title))} - {"exclusive", "limited", "convention", "sdcc", "nycc", "protector", "case"}


def same_product(ours: str, theirs: str, condition: str = "") -> bool:
    """An auction's title names exactly the product whose sold price we have. Strict: a wrong yes costs money, a wrong no a chance.

    LEGO goes by its set number alone, and only for the set itself. Anything else has to pass both of the app's own tests, the
    second one both ways round."""
    ours, theirs = _one_way(ours), _one_way(theirs)
    if blind_box_part(ours) != blind_box_part(theirs) or part_of(ours, theirs) or _worn(norm(theirs)):
        return False  # one box of twelve; the card out of the box; a dented or opened one, which the sold prices of new ones do not fit
    if is_lego_set(ours) or is_lego_set(theirs):
        theirs = _PIECE_COUNT_RE.sub(" ", theirs)
        number = number_in(ours) if is_lego_set(ours) else ""
        return bool(number and is_lego_set(theirs) and sale_is_of(number, theirs) and not _NOT_THE_SET_RE.search(ours)
                    and not is_accessory(theirs) and not is_accessory(ours) and is_multi(theirs) == is_multi(ours)
                    and comparable(ours, _LEGO_BOX_TALK_RE.sub(" ", theirs)) and not _names_something_else(ours, theirs) and not _one_of_several(ours, theirs))
    if _VINYL_RE.search(ours) and bool(_BOX_SET_RE.search(ours)) != bool(_BOX_SET_RE.search(theirs)):
        return False  # the box set costs four times what the album does
    if (card_games.is_card_game(norm(theirs)) or is_card_product(theirs)) and _found(_LANGUAGE_RE, norm(theirs)) != _found(_LANGUAGE_RE, norm(ours)):
        return False
    if "funko" in norm(ours) and _funko_sort(ours) != _funko_sort(theirs):
        return False  # the Chase has the number of the common one, and five times its price
    if _another_kind(ours, theirs) or edition_guard.out_of_the_box(ours, theirs):
        return False
    if edition_guard.undecided(theirs, (ours,)) or _no_size_given(ours, theirs) or edition_guard.binding_left_open(ours, theirs):
        return False  # the hardback has a price, and the auction does not say that it is one
    sale = SoldCompItem(title=theirs, price_gbp=1.0, condition=condition)
    return is_same_item(ours, sale) and comparable(ours, theirs) and comparable(theirs, ours)


_BUDS_RE = re.compile(r"\btrue?(?:ly)?\s+wireless\b|\btws\b|\bin[\s-]ear\b|\bear\s?(?:buds?|phones?)\b|\bbuds\b", re.IGNORECASE)
_ON_THE_HEAD_RE = re.compile(r"\bheadphones?\b|\b(?:over|on)[\s-](?:the[\s-])?ear\b", re.IGNORECASE)
_MODEL_CODE_RE = re.compile(r"\b[a-z]+\d{3,}\w*")
_SAME_NAME_RE = re.compile(r"\bmomentum\b|\bquiet\s?comfort\b|\bqc\b", re.IGNORECASE)
_MIC_IN_THE_BOX_RE = re.compile(r"\bcreator\s+combo\b(?!\s+(?:wireless\s+)?mic)|\bmic(?:rophone)?(?:\s+\d)?\s+included\b", re.IGNORECASE)
_HAS_A_MIC_RE = re.compile(r"\b(?:headsets?|headphones?|video\s?mic\w*|rode)\b", re.IGNORECASE)
_MIC_RE, _HAS_ITS_OWN_RE = re.compile(r"\bmic(?:s|rophones?)?\b", re.IGNORECASE), re.compile(r"\b(?:osmo|gopro|insta\s?360|dji|camera|camcorder|iphone|ipad|galaxy|pixel|playstation|ps5|xbox|switch)\b", re.IGNORECASE)


def _another_kind(ours: str, theirs: str) -> bool:
    """The "Momentum True Wireless 4", which are earbuds, for the "Momentum 4" headphones; the microphone for a camera."""
    if _MIC_RE.search(_COMES_WITH_RE.sub(" ", theirs)) and _HAS_ITS_OWN_RE.search(ours) and not _MIC_RE.search(ours) and not _MIC_IN_THE_BOX_RE.search(theirs) and not _HAS_A_MIC_RE.search(ours):
        return True
    a, b = ((bool(_BUDS_RE.search(t)), bool(_ON_THE_HEAD_RE.search(t))) for t in (ours, theirs))
    if _SAME_NAME_RE.search(ours) and _SAME_NAME_RE.search(theirs):  # the maker calls both of them that
        return b[0] and not a[0] or a[0] and b == (False, True)
    if not (a == (False, True) and b == (True, False) or b == (False, True) and a == (True, False)):
        return False
    return not set(_MODEL_CODE_RE.findall(ours.lower().replace("-", ""))) & set(_MODEL_CODE_RE.findall(theirs.lower().replace("-", "")))  # shops call the WF-1000XM5 headphones


_LIST_RE = re.compile(r",(?!\d{3}\b)|&|\band\b", re.IGNORECASE)


def _one_of_several(ours: str, theirs: str) -> bool:
    """"LEGO Pokémon 72153 Venusaur, Charizard and Blastoise" is three models, and "LEGO 72153 Charizard" may be one of them. So are the pairs of
    BrickHeadz. No other theme sells what its titles list: "Pirate Ship, Inn & Skull Island" is one 3in1 set, "AT-TE Walker, Commander Cody" one set."""
    headz = bool(re.search(r"\bbrick\s?headz\b", ours, re.IGNORECASE))
    if not headz and not re.search(r"\bpok[eé]mon\b", ours, re.IGNORECASE):
        return False
    parts = [{w for w in _tokens(norm(_A_THEME_RE.sub(" ", name))) if not w.isdigit()} for name in _LIST_RE.split(re.sub(r"\([^)]*\)", " ", ours))]
    if not headz:  # each of them one creature, not "Iconic Trainer Moments Poké Ball, Pikachu & Eevee Figures"
        parts = [left for part in parts if (left := part - _KIT_WORDS)]
    if len(parts) < (2 if headz else 3) or not all(parts) or not headz and any(len(part) > 1 for part in parts):
        return False
    said = _tokens(norm(_A_THEME_RE.sub(" ", theirs)))
    named = [bool(part & said) for part in parts]
    return any(named) and not all(named)


_KIT_WORDS = {_stem(w) for w in "building model kit set display figure figures toy toys adult adults for collectible piece pieces pcs new sealed the gift".split()}
_A_THEME_RE = re.compile(r"\b(?:lego|brick\s?headz|pok[eé]mon|harry\s+potter|star\s+wars|disney|marvel|minecraft|sonic|set)\b", re.IGNORECASE)


def _no_size_given(ours: str, theirs: str) -> bool:
    """"Jellycat Snow Dragon (66cm)", and an auction without a size: it is made in several, and the big one costs three times the small one."""
    return any(m.startswith("size:") for m in edition_guard.marks(ours)) and not edition_guard.marks(theirs)


_THEMES = {_stem(w) for w in """lego star wars technic icon creator expert idea harry potter wizarding marvel dc super hero heroe avenger ninjago city friend disney princess architecture botanical botanic speed champion minecraft jurassic
    world ucs ultimate collector modular exclusive retiring soon discontinued hard find bnisb building construction set brick nintendo sonic mario animal crossing art dreamzzz monkie kid lord ring winter village
    holiday seasonal edition limited certified store shop official number item code investment collection anniversary gwp msrp eng soccer football led series pcs piece adult age year gift""".split()}


@lru_cache(maxsize=4096)
def extra_words(known: str, title: str) -> tuple[str, ...]:
    """Words of a listing that neither the name we know the product by nor a seller's usual talk explains: "Han", "Solo" beside the number
    of the Millennium Falcon. It may be nothing (a nickname), or it may be only a part, so they are shown, and two of them stop an alert."""
    known, title = norm(_one_way(known)), norm(_COMES_WITH_RE.sub(" ", _PIECE_COUNT_RE.sub(" ", _one_way(title))))
    extra = _unknown(known, known, title) - _THEMES
    return tuple(w for w in dict.fromkeys(_stem(x) for x in re.findall(r"[a-z]+", title)) if w in extra)


def _name_words(title: str) -> set[str]:
    """What a set is called, without its number, its theme and shop talk."""
    return {w for w in _tokens(norm(title)) if not w.isdigit()} - _THEMES


def _names_something_else(ours: str, theirs: str) -> bool:
    """"LEGO Star Wars 75192 Han Solo Chewbacca Leia": it names something, and not one word of it is the set's."""
    mine = _name_words(ours)
    return bool(mine and extra_words(ours, theirs)) and not mine & _tokens(norm(theirs))


# ---- the prices we have ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class KnownPrice:
    title: str
    key: str
    market: float  # sold median
    low: float  # 25th percentile
    sales: int
    on: datetime
    sold_30d: int | None = None
    category: str = ""
    words: frozenset[str] = frozenset()
    marks: frozenset[str] = frozenset()  # what its title, its post and the sales behind it name: ``edition_guard.marks``
    cm: str = ""  # "24cm" from a field of the post. Most sellers leave it out, so it is no part of the name (it goes in front: a shop's name may be at the end)
    of_a_size: bool = False  # of one size of a Jellycat, and not a small one: an auction has to say its size, or it may be the small one
    mm: frozenset[str] = frozenset()  # "51": the size of a watch that its name leaves out, from a field of the post or from most of the sales

    @property
    def size(self) -> str:
        """"49cm" or "huge", where the title leaves out of which size the price is."""
        return "" if _sizes(edition_guard.marks(self.title)) else self.cm or ", ".join(sorted(m[5:] for m in _sizes(self.marks))) or ", ".join(f"{n}mm" for n in sorted(self.mm))

    def age_days(self, now: datetime) -> int:
        return max(0, (now - self.on).days)


_SMALL_SIZES = frozenset({"size:tiny", "size:small"})
_BIG_SIZES = frozenset({"size:large", "size:huge", "size:really big", "size:giant"})


def _sizes(marks: frozenset[str]) -> frozenset[str]:
    return frozenset(m for m in marks if m.startswith("size:"))


def _is_named_by(known: KnownPrice, title: str, marks: frozenset[str], condition: str = "") -> bool:
    """``same_product``, with what the post and the sales behind the price say beside its name: "Shark FlexStyle" from sales of the
    HD440UK is not the price of an HD430UK, and "Jellycat Snow Dragon" from sales of the 66cm one not that of a dragon of any size."""
    if known.marks and marks and not known.marks & marks or known.of_a_size and not _sizes(marks):
        return False
    if known.mm and (named := in_mm(title)) and not known.mm & named:
        return False
    return same_product(f"{known.cm} {known.title}" if known.cm and _sizes(marks) else known.title, title, condition)


class Behind(NamedTuple):
    """What a stored price is the price of. No name: of nothing we can name."""
    name: str = ""
    marks: frozenset[str] = frozenset()
    cm: str = ""
    of_a_size: bool = False
    mm: frozenset[str] = frozenset()


def _name_behind(title: str, text: str, market: float, sales: list) -> Behind:
    told = plain_title(told_title(text)) if text else ""
    name = told if told.lower().startswith(f"{title} ".lower()) else title  # "Google Pixel 10 Pro", and "Storage: 256GB" in a field
    height = told_height(title, text) if text and JELLYCAT in edition_guard.lanes_of(name) else 0.0
    cm, marks = f"{height:g}cm" if height else "", [edition_guard.marks(sale.title) for sale in sales]
    # a sale that names its size is held against the size in the field, and one that does not against the name alone
    groups = [(name, [s for s, m in zip(sales, marks) if not cm or not _sizes(m)]), (f"{cm} {name}", [s for s, m in zip(sales, marks) if cm and _sizes(m)])]
    if height and any(other_height(height, s.title) for s in sales) or any(edition_guard.priced_from_another(called, [s.title for s in some]) for called, some in groups):
        return Behind()
    if name != title and sales:
        paid = [s.price_gbp for called, some in groups for s in some
                if is_same_item(called, SoldCompItem(title=s.title, price_gbp=s.price_gbp, condition=s.condition or ""))]
        if not paid or median(paid) < 0.95 * market:
            return Behind()  # the dearer sizes made that price
    said = frozenset().union(*marks)
    # one seller of a pendant who counts "6 figures" tells nothing, and most of them do
    said -= {m for m in said if m.startswith("form:") and 2 * sum(m in one for one in marks) <= len(sales)}
    own = edition_guard.marks(f"{cm} {name}") if cm else frozenset()
    # by the post, by half of the sellers, or by one of them where it is a big one
    known = bool(cm or _sizes(said) & _BIG_SIZES) or 2 * sum(bool(_sizes(m)) for m in marks) >= max(1, len(sales))
    mm = [] if in_mm(name) else [named for sale in sales if (named := in_mm(sale.title))]
    post_mm = frozenset() if in_mm(name) else told_mm(title, text)
    if post_mm and 2 * sum(not named & post_mm for named in mm) > len(mm):
        return Behind()  # "Size: 43mm", and sold prices of the 51mm one
    each_mm = post_mm or (frozenset().union(*mm) if 2 * len(mm) >= max(1, len(sales)) else frozenset())
    return Behind(name, said | own, cm, known and not _sizes(said | own) <= _SMALL_SIZES, each_mm)


def _best(prices: list[KnownPrice]) -> KnownPrice:
    """The newest of these prices (they come newest first), unless it rests on one or two sales and a slightly older one does not."""
    best = prices[0]
    for p in prices[1:]:
        if best.sales < FEW <= p.sales and best.on - p.on <= A_LITTLE_OLDER:
            best = p
    return best


def _by_size(prices: list[KnownPrice]) -> list[KnownPrice]:
    """The best price of each size of a Jellycat or a watch among these (newest first), and of those that name none. One for anything else."""
    by_size: dict[frozenset[str], list[KnownPrice]] = {}
    for p in prices:
        by_size.setdefault(_sizes(p.marks) | p.mm, []).append(p)
    return [_best(same) for same in by_size.values()]


def _best_for(title: str, prices: list[KnownPrice]) -> KnownPrice:
    """Of the prices that fit (newest first): the one of the size an auction names, else the cheapest size, so that no bid is too high."""
    sizes, mm = _sizes(edition_guard.marks(title)), in_mm(title)
    same_size = [p for p in prices if p.marks & sizes or p.mm & mm]
    return _best(same_size) if same_size else min(_by_size(prices), key=lambda p: p.low)


_A_SIZE_RE = re.compile(r"\b(?:\d{1,3}(?:\.\d)?\s?cm|tiny|small|little|medium|large|huge)\b", re.IGNORECASE)


def _each_size(prices: list[KnownPrice]) -> list[KnownPrice]:
    """What an entry that names no size could be: the best price of each size, when these are of more than one."""
    sized = [p for p in _by_size(prices) if _sizes(p.marks) or p.mm]
    return sized if len(sized) > 1 else [_best(prices)]


class _Book(NamedTuple):
    read_at: datetime
    prices: list[KnownPrice]  # one for each product
    by_key: dict[str, list[KnownPrice]]  # every price of each product that has a key, the newest first


class PriceBook:
    """Every product with a real eBay UK sold price, as one user may see it. Reads the database at most every ten minutes."""

    def __init__(self, session_factory, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.session_factory, self._now = session_factory, now
        self._books: dict[int, _Book] = {}
        self._keys: dict[tuple[str, str], tuple[str, frozenset[str]]] = {}
        self._told: dict[tuple[str, str, float, str], Behind] = {}
        self._lock = Lock()

    def forget(self) -> None:
        with self._lock:  # a reading that is still under way would put back what was true before
            self._books.clear()

    def _key(self, title: str, url: str = "") -> tuple[str, frozenset[str]]:
        known = self._keys.get((title, url))
        if known is None:
            if len(self._keys) > 20_000:
                self._keys.clear()
            known = self._keys[(title, url)] = product_key(title, url), _tokens(norm(_one_way(title)))
        return known

    def _read(self, user_id: int) -> Iterable[KnownPrice]:
        since = self._now() - timedelta(days=STALE_DAYS)
        with self.session_factory() as db:
            deals = db.execute(
                select(Deal.id, Deal.title, Deal.buy_url, Deal.value_market_gbp, Deal.value_low_gbp, Deal.comps_used, Deal.ingested_at, Deal.sold_30d_count, Deal.category)
                .where(Deal.ingested_at >= since, Deal.price_basis == VERIFIED, Deal.value_market_gbp > 0, Deal.value_low_gbp > 0, Deal.status != "passed",
                       ~Deal.model_used.like("Saved price%"),  # that deal's price is another one's, and older than the deal
                       Deal.bundle_items_json == "[]", or_(Deal.owner_user_id.is_(None), Deal.owner_user_id == user_id))
                .order_by(Deal.ingested_at.desc()).limit(MOST_PRICES)).all()
            held = db.execute(
                select(LedgerEntry.title, LedgerEntry.value_market_gbp, LedgerEntry.value_low_gbp, LedgerEntry.value_comps, LedgerEntry.valued_at, LedgerEntry.value_sold_30d)
                .where(LedgerEntry.user_id == user_id, LedgerEntry.valued_at >= since, LedgerEntry.valued_at == LedgerEntry.value_checked_at,
                       LedgerEntry.value_market_gbp > 0, LedgerEntry.value_low_gbp > 0, LedgerEntry.value_comps > 0)).all()
            told = self._what_was_sold(db, deals, since)
        for deal_id, title, url, market, low, sales, on, sold_30d, category in deals:
            it = told[deal_id]
            if it.name:
                p = self._known(it.name, url or "", market, low, sales, on, sold_30d, category or "")
                yield replace(p, marks=p.marks | it.marks, cm=it.cm, of_a_size=it.of_a_size, mm=it.mm)
        for title, market, low, sales, on, sold_30d in held:
            yield self._known(title, "", market, low, sales, on, sold_30d, "")

    def _what_was_sold(self, db, found: list, since: datetime) -> dict[str, Behind]:
        """What each deal's price is the price of: the title with what the post said in a field, and what its sales name. No name when the
        sales were of another edition: a price from before a rule existed would set max bids for two months otherwise.

        Remembered for as long as the deal has the same sales: "Re-analyse" gives it new ones, often at the same price."""
        one_sale = SoldComp.title + "|" + func.coalesce(SoldComp.condition, "") + "|" + cast(SoldComp.price_gbp, String)
        now = {deal_id: sales for deal_id, sales in db.execute(select(SoldComp.deal_id, func.group_concat(one_sale, "\n")).join(Deal, Deal.id == SoldComp.deal_id)
                                                               .where(Deal.ingested_at >= since, Deal.price_basis == VERIFIED).group_by(SoldComp.deal_id))}
        deals = [(deal.id, deal.title, deal.value_market_gbp, sha1((now.get(deal.id) or "").encode()).hexdigest()) for deal in found]
        if len(self._told) > 4 * MOST_PRICES:
            self._told = {}
        new = [deal for deal in deals if deal not in self._told]
        for i in range(0, len(new), 400):
            ids = [deal[0] for deal in new[i:i + 400]]
            texts = {deal_id: text for deal_id, text in db.execute(select(Deal.id, Deal.raw_text).where(Deal.id.in_(ids)))}
            sales: dict[str, list[SoldComp]] = {}
            for sale in db.execute(select(SoldComp.deal_id, SoldComp.title, SoldComp.price_gbp, SoldComp.condition).where(SoldComp.deal_id.in_(ids))):
                sales.setdefault(sale.deal_id, []).append(sale)
            for deal in new[i:i + 400]:
                self._told[deal] = _name_behind(deal[1], texts.get(deal[0]) or "", deal[2], sales.get(deal[0], []))
        return {deal[0]: self._told[deal] for deal in deals}

    def _known(self, title, url, market, low, sales, on, sold_30d, category) -> KnownPrice:
        key, words = self._key(title, url)
        if key.startswith("lego:") and key[5:] not in title:
            title = f"{title} {key[5:]}"  # the shop gave the set's number in its link only
        return KnownPrice(title=title, key=key, market=market, low=min(low, market), sales=sales or 0, on=_aware(on), sold_30d=sold_30d, category=category, words=words,
                          marks=edition_guard.marks(title))

    def prices(self, user_id: int) -> list[KnownPrice]:
        """One price for each product, the best we have: the newest, unless that rests on one or two sales and a slightly older one does not."""
        return self._book(user_id).prices

    def _book(self, user_id: int) -> _Book:
        with self._lock:
            read = self._books.get(user_id)
            if read is None or self._now() - read.read_at > FRESH_FOR:
                named: dict[str, list[KnownPrice]] = {}
                for p in sorted(self._read(user_id), key=lambda p: p.on, reverse=True):
                    named.setdefault(p.key or " ".join(p.title.lower().split()), []).append(p)
                read = self._books[user_id] = _Book(self._now(), [_best(same) for same in named.values()], {name: same for name, same in named.items() if same[0].key})
            return read

    def price_of(self, user_id: int, title: str, condition: str = "") -> KnownPrice | None:
        """The sold price of the product this title names, or None when we have none or cannot be sure which one it is."""
        title = " ".join((title or "").split())
        if len(title) < 4:
            return None
        book = self._book(user_id)
        prices, by_key = book.prices, book.by_key
        key, words = self._key(title)
        # one key can stand for several spellings, and not each of them passes: every title we have for it gets its turn
        marks = edition_guard.marks(title)
        if ours := [p for p in by_key.get(key, ())[:MOST_TITLES] if _is_named_by(p, title, marks, condition)] if key else []:
            if key.startswith("lego:"):
                if _names_something_else(" ".join(dict.fromkeys(p.title for p in by_key[key][:MOST_TITLES])), title):
                    return None  # "LEGO 75192 Porg": one shop's title was no more than the number, another's says what the set is called
                if any(_one_of_several(p.title, title) for p in by_key[key][:MOST_TITLES]):
                    return None
                if not _name_words((best := _best(ours)).title):
                    return replace(best, title=max(ours, key=lambda p: len(_name_words(p.title))).title)
            return _best_for(title, ours)
        if key.startswith("lego:"):
            return None
        # another shop's words for it. Nearly all the words of the name we know must be there, or the full test below fails anyway.
        # Every title of a product gets its turn: the newest one may be its other colour
        near: dict[tuple[str, str], list[KnownPrice]] = {}
        for p in (*(p for name, same in by_key.items() if name != key for p in same), *(p for p in prices if not p.key)):
            if len(p.words & words) >= max(2, 0.6 * len(p.words)):
                near.setdefault((p.key, p.title.lower()), []).append(p)
        fits: dict[str, list[KnownPrice]] = {}
        for (name, spelling), same in sorted(near.items(), key=lambda x: -len(x[1][0].words & words))[:80]:
            fit = {p: _is_named_by(replace(same[0], marks=p[0], cm=p[1], of_a_size=p[2], mm=p[3]), title, marks, condition) for p in {(p.marks, p.cm, p.of_a_size, p.mm) for p in same}}
            if same := [p for p in same if fit[p.marks, p.cm, p.of_a_size, p.mm]]:
                fits.setdefault(name or spelling, []).extend(same)
        found = [_best_for(title, sorted(same, key=lambda p: p.on, reverse=True)) for same in fits.values()]
        if not found:
            return None
        cheapest = min(found, key=lambda p: p.low)
        return cheapest  # two names we took for different products both fit: the lower price can only make the bid too low

    def known_set(self, user_id: int, title: str) -> bool:
        """It has the number of a LEGO set we have a price for: when ``price_of`` still says no, it is not that set as a whole."""
        key = self._key(" ".join((title or "").split()))[0]
        return key.startswith("lego:") and key in self._book(user_id).by_key

    def price_of_entry(self, user_id: int, item) -> tuple[KnownPrice, int] | None:
        """The price behind a watchlist entry, and how many products it could be. An entry typed by hand ("labubu whole set") may fit
        several: the cheapest of them is given, so that its max bid is never too high for the others."""
        book = self._book(user_id)
        prices, by_key = book.prices, book.by_key
        named = item.note or (item.term if item.kind != "url" else "")
        same = [p for p in by_key.get(item.product_key, ()) if not named or comparable(p.title, named) and comparable(named, p.title)] if item.product_key else []
        if same:  # one key can stand for two products ("ROG Ally" and "ROG Ally X"): only what is comparable counts, as on the watchlist
            if _sizes(edition_guard.marks(named or same[0].title)) or in_mm(named):
                return _best_for(named or same[0].title, same), 1
            each = _each_size(same)
            if any(p.of_a_size for p in each):  # the small one has a key of its own: "Jellycat Snow Dragon (23cm)"
                name = named or same[0].title
                words = self._key(name)[1]
                sizes = dict.fromkeys(size.lower() for p in prices if words <= p.words for size in _A_SIZE_RE.findall(p.title))
                others = [p for size in sizes if (p := self.price_of(user_id, f"{name} {size}")) and not _sizes(p.marks) & frozenset().union(*(_sizes(q.marks) for q in each))]
                each += {_sizes(p.marks): p for p in reversed(others)}.values()
            return min(each, key=lambda p: p.low), len(each)
        for title in dict.fromkeys(t for t in (item.note, item.term if item.kind != "url" else "") if t):
            if p := self.price_of(user_id, title):
                return p, 1
        if item.kind not in ("keyword", "sku") or item.source or len(item.term.strip()) < 4:
            return None
        matching = [p for p in prices if term_matches(item.kind, item.term, p.title, "", [])]
        fits = [one for p in matching for one in _each_size(by_key.get(p.key) or [p])]
        return (min(fits, key=lambda p: p.low), len(fits)) if fits else None
