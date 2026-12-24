"""Everything needed to list an item on eBay UK, ready to copy: a title of at most 80 characters, a plain description, three
prices with the profit at each, and the parcel band.

It only says what is known. The title is the product's own name with the shop's words taken out, its maker and its model or
set number; no keywords are made up. Only kinds of goods that leave the factory sealed are called sealed, and nothing is called
new when the shop's own words say otherwise. A name that is too long loses "Brand" and other words that say little first; when
words that count have to go, the kit says which.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

from app.models import Deal, LedgerEntry
from app.services import simple_delivery
from app.services.card_box import is_card_product
from app.services.lego import is_accessory, names_lego_set, number_in, number_in_post
from app.services.model_check import mentions, model_numbers
from app.services.monitor_embed import brand_words, names_brand, post_brand
from app.services.normalizer import _SIZED_CLOTHES_RE
from app.services.payouts import EBAY_BUSINESS, EBAY_PRIVATE, FeeConfig, net_profit_for_platform
from app.services.postage import LABELS, parcel_size, with_postage
from app.services.price_basis import ASK_ESTIMATE, ASK_LABEL, VERIFIED
from app.services.product_memory import post_title
from app.services.same_item import _COLOURS_RE, _PLATFORM, _SHADES_RE
from app.services.worker import is_second_hand
from app.services.valuation import CONFIDENCE_LABELS, LOW, confidence_of, judge

TITLE_MAX = 80
SEALED, NEW, WITH_TAGS = "Brand New Sealed", "Brand New", "Brand New With Tags"
SHORTER = {SEALED: ("New Sealed", "Sealed", "New"), NEW: ("New",), WITH_TAGS: ("New With Tags", "BNWT", "New")}  # when the name needs the room

_EMOJI_RE = re.compile(r"[^\w\s!-~£€×·–—’‘“”&]", re.UNICODE)
_COLLECT = r"(?:in-?\s?store|c\s*[&+]\s*c|click\s*(?:&|and)\s*collect)"
_CHILD = r"(?:kids?|child(?:ren)?|boys?|girls?|toddlers?|adults?|teens?)"
_CHILDREN = rf"{_CHILD}(?:\s*(?:,|&|and|or|\s)\s*{_CHILD}){{0,4}}"
_SOME = r"\d+(?:\.\d+)?\s*(?:\+|plus|(?:-|–|to)\s*\d+\s*\+?)"  # "3+", "4 to 8"
_OLD = r"[\s-]*years?[\s-]olds?(?:\s*(?:&|and)\s*(?:up|older|over|above))?"
_FOR_WHOM = rf"(?:(?:(?:{_CHILD}\s+)?(?:toys?|gifts?)\s+)(?:for\s+)?(?:{_CHILDREN}\s+)?|for\s+(?:{_CHILDREN}\s+)?|{_CHILDREN}\s+)(?:aged?\s+)?|aged\s+"
_PROMO = (
    rf"(?:free\s+)?{_COLLECT}(?:[\s,/&-]+(?:{_COLLECT}|only|limited|(?:selected\s+)?stores?))+", r"in-?store", r"fba|fbm",
    r"(?:only\s+|now\s+|was\s+|rrp\s*:?\s*)?£\s*\d[\d,.]*(?:\s+(?:with|w/)\s*(?:the\s+)?code\b(?:\s+[A-Z0-9]{4,})?)?",
    r"(?:with|w/|using)\s*(?:the\s+)?(?:discount\s+|voucher\s+|promo\s+)?code\b(?:\s+[A-Z0-9]{4,})?",
    r"\d+%\s+off", r"(?:save|up\s+to)\s+(?:over\s+)?\d+\s*%", r"\d+%\s+vat(?:\s+gvms)?", r"free\s+(?:uk\s+)?(?:delivery|postage|shipping|c\s*[&+]\s*c|click\s*(?:&|and)\s*collect|returns)",
    r"(?:(?:with|incl\w*|plus|\+)\s+(?:an?\s+)?)?\d+[\s-]+years?(?:\s+\w+){0,3}\s+(?:warranty|guarantee)", r"ee\s+one\s+(?:up|rewards?|members?)(?:\s+customers?)?",
    r"(?:one|\d+)\s+per\s+(?:person|customer|household|order)", r"max(?:imum)?\s+\d+\s+per\s+\w+",
    r"(?:back\s+)?in\s+stock(?:\s+now)?", r"out\s+of\s+stock", r"re-?stock(?:ed)?", r"pre-?\s?orders?(?:\s+now)?", r"online\s+only",
    r"(?:sold|dispatched|fulfilled)\s+by\s+[^-|()]+", r"stock\s+near\s+[^-|()]+", r"clearance", r"sale\s+price",
    # who it is for, never how old it is: a "12 Year Old" whisky keeps its age
    rf"(?:{_FOR_WHOM})(?:{_SOME}|\d+(?:\.\d+)?){_OLD}(?:\s+{_CHILDREN})?", rf"{_SOME}{_OLD}(?:\s+{_CHILDREN})?", rf"\d+{_OLD}\s+{_CHILDREN}", r"\d+[\s-]*years?[\s-]olds?\s*(?:&|and)\s*(?:up|older|over|above)",
    rf"(?:(?:toys?|gifts?)\s+)?(?:for\s+)?\d+\s*(?:\+|plus)\s*years?\s+{_CHILDREN}",
    r"(?:suitable\s+)?(?:for\s+)?ages?\s*\d+\s*(?:\+|plus|years?(?:\s+plus)?|yrs?|(?:-|to)\s*\d+)?\s*\+?(?:\s*(?:&|and)\s*(?:up|older|over|above))?", r"(?:(?:for\s+)?(?:kids|children|boys|girls)\s+)?\d+\s*(?:\+|plus)\s*years?(?:\s+old)?", r"rrp",
    r"(?:with|w/)\s*voucher", r"voucher\s+off\s+[^-|()]+", r"discount\s+(?:applied\s+)?at\s+checkout\w*",
    r"pegi\s*\d+", r"price\s+(?:drop|error|glitch)", r"limited\s+stock(?:\s+available)?", r"new\s+release", r"with\s+prime|prime\s+(?:only|exclusive)",
)
_PROMO_RE = re.compile(r"(?<!\w)(?:" + "|".join(_PROMO) + r")(?!\w)", re.IGNORECASE)
_CONDITION_RE = re.compile(r"(?<!\bnot )\b(?:brand[\s-]+new(?:\s+(?:and|&|in|with)?\s*(?:sealed|boxed|box|tags?))?|new\s*(?:&|and|\+)?\s*(?:factory\s+)?sealed|"
                           r"factory\s+sealed|unopened|bnib|bnwt|bnip|nib|sealed(?:\s+new)?)\b|(?<!\blike)(?<!\bas)(?<!\bnearly)[\s-]+new\s*$", re.IGNORECASE)
_BOX = r"(?:box|packaging|carton)"
# The shop's own words for goods that are not plain new stock. is_second_hand() knows the rest of them
_NOT_NEW_RE = re.compile(rf"\b(?:renewed|re-?conditioned|refurb\w*|re-?certified|remanufactured|(?:like|as|nearly)[\s-]+new|grade\s+[a-d]b?[+-]?(?!\w)|"
                         rf"[a-d][\s-]grade|b-?stock|un-?boxed|(?:no|without(?:\s+the)?|missing)\s+(?:original\s+|outer\s+|retail\s+)?{_BOX}|"
                         rf"{_BOX}\s+(?:is\s+)?(?:slightly\s+)?(?:damaged?|dented|crushed|torn|opened|missing)|"
                         rf"(?:damaged|dented|crushed|torn|open(?:ed)?|tatty)\s+(?:outer\s+)?{_BOX}|ex[\s-]?(?:display|demo|rental)|customer\s+returns?|"
                         r"amazon\s+(?:resale|warehouse)|not\s+sealed|unsealed)\b", re.IGNORECASE)
_SHOPS_RE = re.compile(r"(?:\s+[-–—|@]\s*|\s+at\s+|\s+from\s+)(?:amazon(?:\.co\.uk|\s+uk)?|argos|smyths(?:\s+toys)?|john\s+lewis|currys|very|game|zavvi|"
                       r"tesco|asda|sainsbury'?s|hmv|entertainer|the\s+entertainer|selfridges|harrods|costco|ebay|boots|b&m|aldi|lidl|"
                       r"magic\s+madhouse|total\s+cards|chaos\s+cards|pok[eé]mon\s+cent(?:er|re)(?:\s+uk)?|hotukdeals)\s*$", re.IGNORECASE)
_KEEP_CAPS = {"LEGO", "OLED", "QLED", "HDMI", "UEFA", "FIFA", "NBA", "NFL", "WWE", "UFC", "TCG", "CCG", "ETB", "UPC", "UCS", "DVD", "USB", "SSD",
              "RAM", "GPU", "CPU", "LED", "LCD", "ANC", "DAB", "GPS", "NFC", "SIM", "PSVR", "NVME", "SDXC", "SDHC", "UHS", "HEPA", "RGB",
              "ASUS", "DJI", "JBL", "AKG", "LG", "MSI", "SEGA", "BTS", "EVA", "GTX", "RTX", "AMD", "XL", "XXL", "EX", "VMAX",
              "VSTAR", "GX", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "XV", "ABBA", "AC/DC", "INXS", "ELO"}
_NAMES = {"PLAYSTATION": "PlayStation", "DUALSENSE": "DualSense", "MACBOOK": "MacBook", "IPHONE": "iPhone", "IPAD": "iPad", "AIRPODS": "AirPods"}
# Words that help nobody find it, dropped first when the title is too long
_FILLER_RE = re.compile(r"\b(?:up\s+to\s+[\d,]+\s*sq\.?\s*(?:ft|feet|m|metres)(?:\s+coverage)?|(?:with\s+|incl\w*\s+)?(?<!\bof\s)\d+\s+mini-?figures?(?:\s+(?:and|&)\s+(?:\w+\s+){1,2}toys?)?|building\s+(?:set|kit|toy|blocks|bricks)(?:\s+for\s+(?:adults|kids|boys|girls))?|for\s+(?:adults|kids|boys|girls|him|her)|"
                        r"(?:perfect|great|ideal)\s+gift(?:\s+\w+)?|gifts?(?!\s+(?:set|box|card))(?:\s+for\s+\w+)?|toy(?!\s+story)|playset|collectible|official|genuine|"
                        r"display\s+model(?:\s+kit)?|model\s+kit)\b", re.IGNORECASE)
_SMALL_RE = re.compile(r"\b(?:the|with|and|a|an|by|your)\b", re.IGNORECASE)
_LINK_RE = re.compile(r"the|with|and|an?|by|your|&|of|for|on|in|to", re.IGNORECASE)  # says nothing without the word after it
_IN_THE_BOX_RE = re.compile(r"\b(?:includ\w+|contains?|\d+\s*x?\s+(?:[\w'-]+\s+){0,3}(?:packs?|packets|boosters|cards?|boxes|sleeves|dice|figures?|stickers))\b", re.IGNORECASE)
# "(Japanese Version)", "(Batteries Not Included)": a buyer who is not told sends it back
_NOT_WITH_IT_RE = re.compile(r"\bnot\s+included\b|\bwithout\b|\b(?:body|bare|tool)\s+only\b|\b(?:english|japan(?:ese)?|korean?|chinese|german|french|italian|spanish|import)\b", re.IGNORECASE)
_NO_BATTERY_RE = re.compile(r"\(?\s*\b(?:batter(?:y|ies)|chargers?)(?:\s*(?:and|&|or|/|\s)\s*(?:batter(?:y|ies)|chargers?))?\s+(?:are\s+)?not\s+included\b\s*\)?", re.IGNORECASE)
_HOW_MANY_RE = re.compile(r"\b\d+\s*-?\s*pack\b|\b(?:box|set|case|pack)\s+of\s+\d+\b", re.IGNORECASE)  # of the thing itself, not of what is in it
_PIECES_RE = re.compile(r"\b[\d,]+\s*(?:pieces|pcs)\b", re.IGNORECASE)
_OBVIOUS = {"wireless", "bluetooth", "cordless", "rechargeable", "portable"}
# The kind of thing it is, which often stands at the end: "... Destined Rivals Elite Trainer Box"
_KIND_WORD_RE = re.compile(r"elite|trainer|booster|hobby|blaster|jumbo|value|box|bundle|collection|tin|deck|blister|pack|chest|starter|console|"
                           r"controllers?|(?:super|ultra)-premium|premium|hanger|headphones|earbuds|vinyl|\d*lp|cd|steelbook|\d+[gt]b", re.IGNORECASE)
_SET_CODE_RE = re.compile(r"(?:[A-Z]{2,3}|[a-z]{2,3})-?\d{2}")  # OP-13, EB-05
# What decides which one it is: the platform, generation, edition, language, size, how many, and what is not with it
_DETAIL_RE = re.compile(rf"\b(?:{_PLATFORM}(?:\s+(?:lite|oled))?|nintendo|ps\s?vr2?|steam\s+deck|wii(?:\s+u)?|3ds|ios|android|windows|"
                        r"\w+\s+gen(?:eration)?|gen(?:eration)?\s+\w+|mk\s?\w+|(?:[\w']+\s+){0,3}(?:edition|version)|"
                        r"english|japan(?:ese)?|korean?|chinese|german|french|italian|spanish|import|uk|us|eu|qwerty|"
                        r"size\s+\w+|x*[sml]/x*[sml]|[\d.,]+\s*x?\s+(?:\w+\s+)?(?:litres?|inch(?:es)?|pieces|cards|figures|games|box(?:es)?|packs?|packets|boosters)|"
                        r"(?:twin|double|triple)\s+pack|(?:box|set|case|pack)\s+of\s+\d+|no\s+batteries|\w+\s+only|(?:set\s+)?not\s+included)\b", re.IGNORECASE)
# Cards come sealed in all of these, and only sealed cards are bought
_CARD_GAME_RE = re.compile(r"\b(?:tcg|ccg|trading\s+cards?|card\s+game|mtg|magic:?\s+the\s+gathering|yu-?gi-?oh|riftbound)\b", re.IGNORECASE)
_PACKED_RE = re.compile(r"\b(?:box(?:es)?|packs?|packets|decks?|bundles?|tins?|collection|case|boosters?|etb|trove|starter\s+kit|calendar)\b", re.IGNORECASE)
_FOR_CARDS_RE = re.compile(r"\b(?:binders?|albums?(?!.*\bpack)|sleeves|play\s?mats?|deck\s+box(?:es)?|(?:storage|card)\s+(?:box|case)|display\s+case(?!.*\bbooster)|toploaders?|plush|app)\b", re.IGNORECASE)
_GAME_RE = re.compile(r"\b(?:ps\s?[1-5]|playstation(?:\s?[1-5])?|xbox(?:\s+(?:one|360|series\s+[xs]))?|nintendo\s+switch(?:\s?2)?|switch\s?2|3ds|wii(?:\s+u)?)\b|\(switch\)",
                      re.IGNORECASE)
_NOT_A_GAME_RE = re.compile(r"\b(?:consoles?|controllers?|joy-?cons?|dualsense|dualshock|headsets?|headphones|earbuds|speakers?|portal|vr2?|slim|switch\s+lite|oled|5\s+pro|"
                            r"digital\s+edition|\d+\s?[gt]b|docks?|charg\w+|cases?|covers?|stands?|grips?|pads?|horipad|sticks?|joysticks?|wheels?|keyboards?|mouse|cameras?|cables?|"
                            r"adapters?|skins?|bags?|lights?|rgb|compatible|membership|gift\s*cards?|points|figures?|plush|lamp|mug|bundle|ssd|remote|stylus|amiibo|"
                            r"hori|powera|8bitdo|nacon|for\s+(?:the\s+)?(?:sony|microsoft|nintendo|ps\s?\d|playstation|xbox|switch))\b", re.IGNORECASE)
_DISC_RE = re.compile(r"\b(?:\d*\s?lps?|vinyl|cds?|dvds?|blu-?rays?|steelbook|cassette)\b", re.IGNORECASE)
_NOT_A_DISC_RE = re.compile(r"\b(?:hi-?fis?|(?:micro|mini|audio|music|stereo)\s+system|boombox|radio|dab\+?|stereo|receiver|amplifier|record\s+deck|players?|turntables?|plush|figures?|dolls?|funko|pop|cleaner|cleaning|storage|stickers?|floor\w*|gloves|cases?|speakers?|keyring|pendant)\b", re.IGNORECASE)
_TOY_RE = re.compile(r"\b(?:barbie|dolls?|lego|funko|figures?|plush|pokemon|game|vinyl|playset)\b", re.IGNORECASE)
_CARDS_RE = re.compile(r"\b(?:pokemon|lorcana|one\s+piece|yu-?gi-?oh|digimon|magic:?\s+the\s+gathering)\b", re.IGNORECASE)
_SEALED_CARDS_RE = re.compile(r"\b(?:booster|elite\s+trainer|etb|starter\s+deck|(?:theme|structure|commander|battle)\s+deck|premium\s+collection|blister|tin|illumineer'?s\s+trove)\b",
                              re.IGNORECASE)
_NO_BRAND = {"", "unknown", "n/a", "none", "unbranded", "generic", "various", "no brand"}
_ASIN_RE = re.compile(r"B0[A-Z0-9]{8}|\d{8,14}")


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*[,;/&+\s-]*\)|\[\s*\]", " ", text)
    text = re.sub(r"\s+[-–—|:;,/·+!£]+(?=\s|$)|^[\s\-–—|:;,/·+!£]+", " ", text)
    text = re.sub(r"\(\s*[,;-]\s*", "(", re.sub(r"[\s,;-]+\)", ")", text))
    return " ".join(re.sub(r"([,;:!.])(?=\s|$)", " ", text).split())


def _calm(word: str) -> str:
    """"VENGEANCE" is Vengeance; LEGO, OLED and model numbers stay as they are."""
    bare = word.strip("()'\"")
    if (len(bare) >= 4 and bare.isalpha() and bare.isupper() and bare not in _KEEP_CAPS) or bare in ("THE", "AND", "FOR", "WITH", "OF"):
        word = word.replace(bare, _NAMES.get(bare, bare.capitalize()))
    return word


def _parts(title: str) -> list[str]:
    """The product's name in the pieces the shop wrote it in, without what the shop added: prices, promotions, stock notes, shop
    names, condition and trade marks."""
    text = html.unescape(title or "")
    text = re.sub(r"[®™©]", "", text).replace("é", "e").replace("’", "'").replace("‘", "'").replace('""', '"')
    text = re.sub(r"\[([^\[\]]*)\]", r" \1 ", _EMOJI_RE.sub(" ", text))
    text = re.sub(r"\([^()]*\)", lambda m: re.sub(r",(?!\d{3}\b)", " ", m.group(0)), text)
    text = re.sub(r"^\s*1\s*[x×]\s+", "", text, flags=re.IGNORECASE)
    for _ in range(3):
        before = text
        text = _SHOPS_RE.sub(" ", _CONDITION_RE.sub(" ", _PROMO_RE.sub(" ", text))).rstrip(" -–—|,+")
        if text == before:
            break
    parts, last = [], ""
    for piece in re.split(r"\s+[-–—|+]+\s+|,\s+|(?<=\))\s+[-–—]", text):
        words = []
        for word in _tidy(piece).split():
            word = _calm(word)
            if word.lower() != last:
                words.append(word)
            last = word.lower()
        if words:
            parts.append(" ".join(words))
    return parts


def product_name(title: str) -> str:
    """The product's own name, whole."""
    return " ".join(_parts(title))


def maker_of(brand: str, raw_text: str, name: str) -> str:
    """The maker's name when the title leaves it out."""
    for found in (brand, post_brand(raw_text or "")):
        found = " ".join((found or "").split())
        if found.lower() not in _NO_BRAND and len(found) <= 30 and not names_brand(name, found) and brand_words(found):
            return product_name(found)
    return ""


def number_of(title: str, sku: str, url: str) -> str:
    """The set number of a LEGO set, or the model number the shop gave, when there is one."""
    if names_lego_set(title):
        return number_in(title, f"lego {sku}") or number_in_post(f"Title: {title}", [url] if url else [])
    return next(iter(model_numbers(title) or ([] if _ASIN_RE.fullmatch(sku or "") else model_numbers(sku or ""))), "").upper()


def not_new(title: str) -> str:
    """The shop's own words for goods that are not plain new stock ("box damaged"), or "" when it says nothing like that."""
    found = _NOT_NEW_RE.search(title or "")
    return " ".join(found.group(0).split()).lower() if found else "second-hand" if is_second_hand(title) else ""


def sold_sealed(title: str) -> bool:
    """The shop says it is sealed, or its kind always is: LEGO sets, boxes and packs of cards, games, records and discs."""
    if re.search(r"\bsealed\b", title, re.IGNORECASE):
        return True
    if re.search(r"\blego\b", title, re.IGNORECASE):
        return names_lego_set(title) and not is_accessory(title)
    if _CARD_GAME_RE.search(title) or is_card_product(title) or _SEALED_CARDS_RE.search(title):
        return bool(_PACKED_RE.search(title)) and not _FOR_CARDS_RE.search(title)
    if _GAME_RE.search(title):  # more than the console's own name, and nothing that is plugged into one
        named = re.sub(r"\b(?:sony|microsoft|nintendo|new)\b", "", _GAME_RE.sub("", product_name(title)), flags=re.IGNORECASE)
        return len(named.strip(" ()-")) > 3 and not _NOT_A_GAME_RE.search(title)
    return bool(_DISC_RE.search(title)) and not _NOT_A_DISC_RE.search(title)


def ending(title: str) -> str:
    """What to say about its condition. Nothing at all when the post itself said it is not new."""
    if not_new(title):
        return ""
    if _SIZED_CLOTHES_RE.search(title) and not _TOY_RE.search(product_name(title)):
        return WITH_TAGS
    return SEALED if sold_sealed(title) else NEW


def _room(end: str) -> int:
    return TITLE_MAX - (len(end) + 1 if end else 0)


def _shorten(parts: list[str], endings: list[str], keep: set[str]) -> tuple[str, list[str]]:
    """(the name, the words left out of it). What says least goes first: brackets, a long ending, filler and small words.
    Only then words of the name itself, from the end, and what tells two versions apart last of all."""
    room, short, least = _room(endings[0]), _room(endings[min(1, len(endings) - 1)]), _room(endings[-1])

    def name() -> str:
        return " ".join(p for p in parts if p)

    def cut(pattern: re.Pattern, enough: int) -> None:
        for at in reversed(range(len(parts))):
            for m in reversed(list(pattern.finditer(parts[at]))):
                if len(name()) <= enough:
                    return
                parts[at] = _tidy(parts[at][:m.start()] + " " + parts[at][m.end():])

    if len(name()) <= room:
        return name(), []
    noted: list[str] = []  # "(9 Booster Packs, 1 Foil Promo Card & Premium Accessories)": what is in it, not which one it is

    def note(m: re.Match) -> str:
        inside = m[1]
        if _NOT_NEW_RE.search(inside) or _NOT_WITH_IT_RE.search(inside) or _HOW_MANY_RE.search(inside):
            return m[0]
        contents = re.match(r"\s*(?:includ\w+|contains?|with)\b", inside, re.IGNORECASE) or len(re.findall(r"(?<![\w.])\d+\s*x?\s+[a-z]", inside, re.IGNORECASE)) > 1 \
            or _IN_THE_BOX_RE.search(inside) and re.search(r"[&+]|\band\b", inside, re.IGNORECASE)
        if not contents and not (last and _IN_THE_BOX_RE.search(inside)) and (len(inside.split()) <= 3 or _IN_THE_BOX_RE.search(inside) or _DETAIL_RE.search(inside) or _COLOURS_RE.search(inside.lower())):
            return m[0]
        noted.append(inside.strip())
        return " "

    def fits_opened() -> bool:
        """Without its brackets and words like "official" there is room for what the brackets say."""
        nonlocal parts
        if "(" not in name():
            return False
        whole, parts = parts, [_tidy(re.sub(r"[()]", " ", p)) for p in parts]
        cut(_FILLER_RE, short)
        if len(name()) <= least:
            return True
        parts = whole
        return False

    if fits_opened():
        return name(), []
    last = False
    parts = [_tidy(re.sub(r"\(([^()]*)\)", note, _NO_BATTERY_RE.sub("No Batteries", p))) for p in parts]
    if len(name()) <= room:
        return name(), noted
    if fits_opened():
        return name(), noted
    last = True
    parts = [_tidy(re.sub(r"\(([^()]*)\)", note, p)) for p in parts]
    if len(name()) <= room:
        return name(), noted
    parts = [re.sub(r"[()]", "", p) for p in parts]
    if len(name()) <= short:
        return name(), noted
    parts = [re.sub(r"\btrading\s+card\s+game\b", "TCG", p, flags=re.IGNORECASE) for p in parts]
    cut(_FILLER_RE, short)
    if re.search(r"\blego\b", name(), re.IGNORECASE):  # the set number says it
        cut(_PIECES_RE, short)
    cut(_SMALL_RE, least)
    words, said, start = name().split(), set(), 0
    flaws, details = ([m.span() for m in found.finditer(name())] for found in (_NOT_NEW_RE, _DETAIL_RE))
    worth = []  # 4: never cut, 3: last, 2: colours and numbers, 1: other words, 0: first (said before, or little use)
    for w, after in zip(words, [*words[1:], ""]):
        bare, end = w.lower(), start + len(w)
        again = bare in said and not after[:1].isdigit() and not _KIND_WORD_RE.fullmatch(w)  # not the second "Switch" of "Switch 2"
        if any(a < end and start < b for a, b in flaws):
            worth.append(4)
        elif again or bare in _OBVIOUS:
            worth.append(0)
        elif _KIND_WORD_RE.fullmatch(w) or _SET_CODE_RE.fullmatch(w) or any(a < end and start < b for a, b in details):
            worth.append(3)
        else:
            worth.append(4 if bare in keep else 2 if re.search(r"\d", w) or _COLOURS_RE.search(bare) or _SHADES_RE.search(bare) else 1)
        said.add(bare)
        start = end + 1
    kept = list(range(len(words)))
    for enough in range(4):
        for at in range(len(words) - 1, 0, -1):
            if len(" ".join(words[n] for n in kept)) <= least:
                break
            if worth[at] == enough:
                kept.remove(at)
    for at in reversed(kept[1:]):
        if _LINK_RE.fullmatch(words[at]) and at + 1 not in kept:
            kept.remove(at)
    title = " ".join(words[n] for n in kept)[:least].strip(" -,&(")
    there, left_out = set(title.lower().split()), []
    for n, w in enumerate(words):
        if n in kept or w.lower() in there or _LINK_RE.fullmatch(w) or not re.search(r"\w", w):
            continue
        if left_out and not any(k in kept for k in range(left_out[-1][0], n)):
            left_out[-1] = (n, f"{left_out[-1][1]} {w}")
        else:
            left_out.append((n, w))
    return title, [*(text for _, text in left_out), *noted]


def fit_title(title: str, end: str, brand: str = "", number: str = "") -> tuple[str, list[str]]:
    """(at most 80 characters: maker, product, model or set number, condition; the words of the name that did not fit)."""
    parts = _parts(title)
    keep = {*brand_words(brand).split(), number.lower(), "lego"} - {""}
    if brand:
        parts.insert(0, brand)
    whole = " ".join(parts)
    if number and not (number in re.findall(r"\d+", whole) if number.isdigit() else mentions(number.lower(), whole)):
        parts.append(number)
    endings = [end, *SHORTER.get(end, ())]
    name, left_out = _shorten(parts, endings, keep)
    if _CARDS_RE.search(name) and _SEALED_CARDS_RE.search(name) and not re.search(r"\b(?:tcg|card\s+game|trading\s+card)\b", name, re.IGNORECASE):
        longer = _CARDS_RE.sub(lambda m: f"{m.group(0)} TCG", name, count=1)  # what buyers type, and true of every sealed box
        name = longer if len(longer) <= _room(endings[min(1, len(endings) - 1)]) else name
    return f"{name} {next(e for e in endings if len(name) <= _room(e))}".strip(), left_out


def ebay_title(title: str, brand: str = "", number: str = "") -> str:
    return fit_title(title, ending(title), brand, number)[0]


def describe(name: str, brand: str, number: str, condition: str, lego: bool, flaw: str = "") -> str:
    """Plain text with a line for each thing a buyer looks for, and nothing that is not known."""
    state = {SEALED: "Brand new and factory sealed. Never opened or used.", NEW: "Brand new. Never used.",
             WITH_TAGS: "Brand new with tags. Never worn."}.get(condition, f"{flaw[:1].upper()}{flaw[1:]}. Please see the photos and ask before you buy.")
    details = [f"Brand: {brand}"] if brand else []
    if number:
        details.append(f"{'LEGO set number' if lego else 'Model number'}: {number}")
    details.append(f"Condition: {'New' if condition else 'See above'}")
    parts = [name, "CONDITION\n" + state, f"WHAT YOU GET\n1 x {name}", "DETAILS\n" + "\n".join(details),
             "DELIVERY\nPacked well and sent with a tracked UK service.", "Any questions, please send me a message before you buy."]
    return "\n\n".join(parts)


@dataclass
class Tier:
    name: str
    hint: str
    price: float
    private_net: float
    private_roi: float | None
    business_net: float
    business_roi: float | None


@dataclass
class Listing:
    title: str
    description: str
    tiers: list[Tier]
    specifics: list[tuple[str, str]]
    cost: float
    postage: float  # what the profit counts for postage and packaging
    parcel: str
    band: simple_delivery.Band
    no_simple_delivery: str
    confidence: str = ""
    confidence_level: str = ""
    why: str = ""
    condition: str = ""  # SEALED, NEW, WITH_TAGS, or "" when the shop did not sell it as plain new stock
    warnings: list[str] = field(default_factory=list)
    back: str = "/"

    @property
    def title_length(self) -> int:
        return len(self.title)


def tiers_for(low: float, market: float, high: float, cost: float, cfg: FeeConfig, only: str = "the one price we have") -> list[Tier]:
    def one(name: str, hint: str, price: float) -> Tier:
        nets = [net_profit_for_platform(p, buy_gbp=cost, sell_gbp=price, cfg=cfg) for p in (EBAY_PRIVATE, EBAY_BUSINESS)]
        rois = [round(n / cost * 100, 1) if cost > 0 else None for n in nets]
        return Tier(name, hint, round(price, 2), nets[0], rois[0], nets[1], rois[1])

    if round(low, 2) == round(high, 2):
        return [one("Market", only, market)]
    return [one("Fast Flip", "25th percentile, sells first", low), one("Market", "median of recent sales", market),
            one("Max Margin", "75th percentile, may take longer", high)]


def _prices(source: Any) -> tuple[float, float, float] | None:
    low, market, high = (getattr(source, f"value_{n}_gbp", None) for n in ("low", "market", "high"))
    return (low, market, high) if low and market and high else None


def prepare(runtime, deal: Deal | None = None, entry: LedgerEntry | None = None) -> Listing:
    """The listing for a deal, or for something in the ledger (with its deal, when that is still known)."""
    title = entry.title if entry is not None and entry.title else deal.title
    sku = (entry.sku if entry is not None else "") or (deal.sku if deal is not None else "")
    sku = "" if sku.upper() == "N/A" else sku
    url, raw = (deal.buy_url, deal.raw_text) if deal is not None else ("", "")
    category = deal.category if deal is not None else ""
    name = product_name(title)
    brand, number = maker_of(deal.brand if deal is not None else "", raw, name), number_of(title, sku, url)
    full, lego = f"{brand} {name}".strip(), names_lego_set(title)
    # a tidied title may have lost what the post said about its condition
    flaw = next(filter(None, map(not_new, (title, deal.title if deal is not None else "", post_title(raw)))), "")
    condition = "" if flaw else ending(title)
    buy = entry.actual_buy_gbp if entry is not None else deal.buy_price_gbp
    cost = entry.unit_cost_gbp if entry is not None else round(deal.buy_price_gbp - (deal.cashback_gbp or 0.0), 2)

    warnings: list[str] = []
    level, why, prices, only = "", "", None, "the one price we have"
    if entry is not None and entry.value_gbp and _prices(entry):
        prices, level, why = _prices(entry), entry.value_confidence, entry.value_note
    elif deal is not None:
        sure = confidence_of(deal)
        prices, level, why = _prices(deal), sure.level, sure.why
        # An AI's "sales", and the sales of each item in a bundle, are not sales of this: only the deal's own price stands for those
        if prices is None and deal.price_basis == VERIFIED and not deal.bundle_items:
            v = judge(deal.title, deal.avg_sold_price_gbp, VERIFIED, deal.comps)
            if v.price:
                prices, level, why = (v.low, v.market, v.high), v.confidence, v.why
        if prices is None and deal.avg_sold_price_gbp:
            prices, level = (deal.avg_sold_price_gbp,) * 3, level or LOW
        if deal.bundle_items:
            only = "its items sold one by one"
            warnings.append("This price is the total of the items sold one by one. A bundle sold in one go often fetches less.")
        if deal.price_basis == ASK_ESTIMATE:
            warnings.append(f"{ASK_LABEL}: look at the live eBay listings before you set a price.")
    sized = with_postage(runtime, title, buy, category)
    cfg = FeeConfig.from_settings(sized)
    tiers = tiers_for(*prices, cost, cfg, only) if prices else []
    if not tiers:
        warnings.append("No sold prices are stored for this yet, so check eBay's sold listings before you set a price.")
    elif level == LOW:
        warnings.append(f"Low confidence in these prices{': ' + why if why else ''}. Check the sold listings first.")
    if not condition:
        warnings.append(f"The shop did not sell this as plain new stock ({flaw}), so nothing here says new or sealed. Choose the condition on eBay "
                        f"yourself, and say what is wrong with it.{' The price is from sales of new ones, so expect less.' if tiers else ''}")
    if lego and not number:
        warnings.append("The LEGO set number is missing. Add it to the title: buyers search by it.")
    listed, left_out = fit_title(title, condition, brand, number)
    if left_out:
        warnings.append(f"The whole name does not fit in {TITLE_MAX} characters. Left out of the title: {', '.join(left_out)}. "
                        "Check that it still says exactly which one it is.")
    price = tiers[len(tiers) // 2].price if tiers else buy
    known = brand or next(iter(brand_from_name(name)), "")
    specifics = [(k, v) for k, v in (("Brand", known), ("LEGO Set Number" if lego else "Model / MPN", number),
                                     ("Condition", "New" if condition else "")) if v]
    return Listing(
        title=listed, description=describe(full, known, number, condition, lego, flaw), condition=condition, tiers=tiers,
        specifics=specifics, cost=round(cost, 2), postage=round(cfg.postage_gbp + cfg.packaging_gbp, 2),
        parcel=LABELS[parcel_size(title, buy, category)], band=simple_delivery.band_for(title, buy, category),
        no_simple_delivery=simple_delivery.refused(title, price), confidence=CONFIDENCE_LABELS.get(level, ""), confidence_level=level,
        why=why, warnings=warnings, back=f"/reports/{deal.id}" if deal is not None else "/holdings")


_KNOWN_MAKERS = ("LEGO", "Pokemon", "Topps", "Panini", "Sony", "Nintendo", "Microsoft", "Apple", "Samsung", "Dyson", "Bose", "JBL", "Funko", "Ravensburger",
                 "Bandai", "Hasbro", "Mattel", "Philips", "Shark", "Ninja", "Garmin", "Fitbit", "Casio", "Seiko", "Citizen", "Sennheiser", "Logitech", "Razer",
                 "Corsair", "SanDisk", "Google", "Ring", "Tefal", "Bosch", "Makita", "DeWalt", "Oral-B", "Braun", "Remington", "GHD", "Canon", "Fujifilm",
                 "GoPro", "DJI", "Meta", "Kobo", "Kindle", "Playmobil", "Hot Wheels", "Barbie", "Nerf", "Jellycat", "Upper Deck")


# What it is made for is not who made it: "Trivet Compatible for Ninja Crispi" sold as Ninja's own gets a listing taken down
_MADE_FOR_RE = re.compile(r"\b(?:for|fits?|fitting|compatible|suitable|works\s+with|designed)\b.*$", re.IGNORECASE)


def brand_from_name(name: str) -> list[str]:
    """The maker written in the product's own name."""
    name = re.sub(r"\belden\s+ring\b", " ", _MADE_FOR_RE.sub("", name), flags=re.IGNORECASE)
    return [m for m in _KNOWN_MAKERS if re.search(rf"\b{re.escape(m)}\b", name, re.IGNORECASE)][:1]
