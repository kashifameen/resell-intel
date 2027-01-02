"""Is this eBay sale the same product as the post? Plain rules, no AI; unsure always means no.

Tuned on 109 real eBay UK titles from the 21 Dec tool comparison (tests/test_same_item.py keeps them). A sale that is
wrongly left out only costs a data point; one wrongly kept sets a wrong price, so every rule leans towards leaving out.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from statistics import median
from typing import Sequence

from app.schemas import SoldCompItem
from app.services.card_box import KIND_WORDS, box_search, is_card_product, kind_of_box, one_spelling, other_box, without_box_count, years
from app.services import card_games, edition_guard, streetwear
from app.services.lego import is_accessory, number_in
from app.services.model_check import is_watch, mentions, model_numbers
from app.services.monitor_embed import fold
from app.services.lanes import BEAUTY_TECH, is_worn
from app.services.seller_words import NOISE, SUFFIXES, deck_by_name, misspelt, one_spelling as seller_spelling, without_chatter
from app.services.valuation import FULL_WEIGHT_DAYS, HARD_LOW, age_in_days

_STOP = {"the", "a", "an", "and", "of", "for", "with", "in", "new", "sealed", "uk", "english", "pokemon", "pokémon",
         "tcg", "trading", "card", "game", "standard", "official", "brand", "pre", "order", "preorder", "restock"}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def title_tokens(title: str) -> frozenset[str]:
    t = fold(title).lower()
    t = re.sub(r"\betb\b", "elite trainer box", t)
    t = re.sub(r"\bupc\b", "ultra premium collection", t)
    return frozenset(w for w in _TOKEN_RE.findall(t) if w not in _STOP and (len(w) > 1 or w.isdigit()))


# Shop padding that eBay sellers leave out
_FILLER = {"scarlet", "violet", "sv", "series", "building", "set", "toy", "kit", "age", "year", "adult", "kid", "gift",
           "model", "white", "black", "genuine", "original", "to", "by", "from", "or", "on", "your"}
# Shop descriptions that name no product: sellers leave them out, so they are neither searched for nor required
_DESCRIBES = {"wireless", "bluetooth", "wired", "gaming", "cordless", "electric", "festive", "decor", "decoration",
              "noise", "cancelling", "canceling", "cancellation", "rechargeable", "portable", "playset", "collectible", "home",
              "sim", "unlocked", "videogame", "smart", "memory", "ram", "gram", "180g", "gatefold", "unplayed"}
# Words an eBay title may add without it being another product
_BENIGN = _FILLER | {"bnib", "bnisb", "bnsisb", "bnwt", "boxed", "factory", "free", "fast", "postage", "delivery", "shipping",
                     "post", "p", "stock", "seller", "genuinely", "unopened", "never", "retired", "rare", "complete", "gen",
                     "box", "piece", "pc", "pcs", "pack", "booster", "same", "day", "dispatch", "quick", "royal", "mail",
                     "tracked", "authentic", "condition", "mint", "elite", "trainer", "etb", "s", "bn", "nib", "misb", "unit",
                     "2023", "2024", "2025", "2026", "generation", "icon", "idea", "case", "charging", "magsafe", "wireless"}
# A different kind of thing to buy, unless both titles say it
_KIND_RE = re.compile(
    r"\b(?:cases?|(?:job\s*)?lots?|bundles?|joblot|empty|psa|bgs|cgc|ace|graded|japan(?:ese)?|jpn?|jdm|korean?|chinese|"
    r"german|french|minifig\w*|replica|proxy|digital|mini|jumbo|half|pro|max|plus|ultra|lite|pokemon\s+cent(?:er|re)|"
    r"tins?|blisters?|display|signed)\b")
# Only wrong when the eBay sale says it and the post does not: accessories, parts, special versions
_EXTRA_KIND_RE = re.compile(
    r"\b(?:edition|anniversary|box\s+only|no\s+box|without\s+box|codes?|instructions?|manuals?|incomplete|spares?|custom|"
    r"personalised|acrylic|protectors?|sleeves?|only|left|right|earpieces?|earbud|moc|extension|compatible|replacement|"
    r"fits|covers?|shell|skins?|straps?|cables?|chargers?|adapt[eo]rs?|stands?|holder|mount|stickers?|sheet|posters?|"
    r"keychains?|keyrings?|light\s*(?:ing)?\s*kit|led|gift\s+with\s+purchase|gwp|weapons?|figures?|statues?|sampling|"
    r"console|controller|airmodel|dualsense|headset|steelbook|arabic|completed|1tb|oled|combo|cellular|lte|bareunit|instrument|hori|powera|pdp|8bitdo|nacon|numskull|stuck|filled|complete\s+all|full\s+set|all\s+designs|set\s+of\s+all|"
    r"promos?|singles?|pick\s+from|choose|select|cleaning)\b")
_LETTER_RE = re.compile(r"\b((?:[a-z]+\d+|\d+[a-z]+))\s+([xsez])\b")
_STATE_RE = re.compile(
    r"\b(?:used|opened|open\s+box|damaged?|dented|dents?|refurb\w*|renewed|not\s+working|faulty|built|displayed|ding|dinged|crushed|torn|ripped|creased|tatty|"
    r"badly|hardly|barely|(?:good|great|excellent|very\s+good|fair|used)\s+condition|like\s+new|pre-?owned|second\s+hand|ex-?\s?display)\b")
_NOT_USED_RE = re.compile(r"\b(?:never|not|un)\s*-?(?:been\s+)?(?:used|opened|built|displayed)\b")
_COLOURS_RE = re.compile(r"\b(?:black|white|cream|blue|red|green|pink|purple|grey|silver|gold|orange|yellow|beige|navy|brown|graphite|teal|coral)\b")
_SHADES_RE = re.compile(r"\b(?:charcoal|violet|lilac|lavender|indigo|burgundy|maroon|turquoise|rosegold|orchid|plum|khaki|bronze|copper|champagne|peach|midnight|starlight|crimson|emerald)\b")
_ANC_RE = re.compile(r"\b(no|non|without)[\s-]+(?:anc|active\s+noise)\b|\b(?:anc|active\s+noise\s+cancell?(?:ing|ation))\b")
_USED_COND = re.compile(r"used|pre-?owned|opened|open\s+box|refurb|parts|not\s+working|\(other|best\s+offer", re.IGNORECASE)
# ("LEGO 76294 X-Men" and "Shaver X9001" are no multipacks)
# (nor are Citizen's "BJ6569-59X", an "Insta360 X4 Air", a "Snapdragon X2", an "Oppo Find X9" and the "Xbox X25 Console")
_MULTI_RE = re.compile(r"(?<![a-z]{2}\d{4}-)\b\d{1,3}\s*x\b|\b\d{1,3}\s*×|×\s*\d{1,3}\b|(?<!insta360 )(?<!insta 360 )(?<!360 one )(?<!snapdragon )(?<!find )\bx(?!(?<=xbox x)25\b)\s*\d{1,3}\b|\b(?:pack|set|box|bundle|lot|case)\s+of\s+\d+|\b\d+\s*-?\s*(?:pack|pk|boxes|bundles|sets|units)\b(?!s)"
                       r"|\b(?:[2-9]|\d\d)\s*-?\s*box\b|\b(?:twin\s+pack|double\s+pack|triple\s+pack|pair\s+of)\b"
                       # (not "It Takes Two", "Fantastic Four", "The Two Towers", One Piece's "Two Legends", "Two Point Museum", "Part Two", Batman's Two-Face)
                       r"|(?<!takes )(?<!fantastic )(?<!part )(?<!season )(?<!series )(?<!volume )(?<!episode )(?<!act )(?<!army of )"
                       r"\b(?:two|three|four)\b(?!-face\b)(?![\s-]+(?:towers?|point|houses|kingdoms|swords|seasons|musketeers|tone|legends|players?)\b)", re.IGNORECASE)
# With the same model number these only describe it; without one they are different products
_TIERS = {"pro", "max", "plus", "ultra", "lite", "digital", "mini"}
# Sold for a product under its model number: a part, not the product
_PART_RE = re.compile(r"\b(?:hoses?|batter(?:y|ies)|filters?|brush(?:es)?|rollers?|(?:shaver|shaving|toothbrush|brush)?\s*heads?|blades?|foils?|"
                      r"cutters?|(?:ear\s*)?pads?|remotes?|lids?|jugs?|belts?|motors?|wands?|nozzles?|parts?|attachments?|tools?|bags?|hinges?|"
                      r"screens?|keycaps?|feet|receivers?|dongles?|bod(?:y|ies)|bare\s+unit)\b")
_SPARE_RE = re.compile(r"\b(?:replacement|spares?|refills?)\b")
_JUST_ONE_RE = re.compile(r"^\W*1\s*[x×]\s+(?=\w)", re.IGNORECASE)  # "1 × 2026 Topps Chrome ...": one of it
_COUNTED = {"pack", "booster", "card", "pc", "pcs", "piece", "box", "x", "day", "year", "month", "hour", "quart", "litre", "figure", "drawer", "player", "mode"}


_DOTTED_RE = re.compile(r"\b[a-z]{2,5}\d{2,4}(?:\.\d{2,3})?\.[a-z]{1,3}\b", re.IGNORECASE)  # one code: "EC685.M", "ECAM22.110.B"


def just_one(title: str) -> str:
    """A title without the "1 ×" some shops and sellers start it with."""
    return _JUST_ONE_RE.sub("", title or "")


_LEADING_DISCOUNT_RE = re.compile(r"^\s*(?:save\s+|up\s+to\s+)?\d{1,2}(?:\.\d+)?\s*%(?:\s+off)?\s*[|:\-–/]*\s*", re.IGNORECASE)


def _plain(text: str) -> str:
    """Lower case, no trade marks ("PlayStation®5"), no leading discount %, and one spelling for sizes ("1 TB") and Grand Theft Auto."""
    t = _LEADING_DISCOUNT_RE.sub("", text or "")
    t = without_box_count(just_one(re.sub(r"[®™©]", " ", fold(t).lower()))).replace("’", "'")
    t = re.sub(r"\binsta 360\b", "insta360", one_spelling(t))
    t = re.sub(r"\b(\d+)\s+(tb|gb)\b", r"\1\2", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*0z\b", r"\1oz", t)  # "25 0z" (zero typed for O) -> "25oz"
    t = _DOTTED_RE.sub(lambda m: m[0].replace(".", ""), t)
    return re.sub(r"\b(?:grand\s+theft\s+auto|gta)\s*(?:6|vi)\b", "gta vi", t)


def _insta360(text: str) -> str:
    """"X4 Air 8K 360 Degree Action Camera": the model is the name, and each seller adds other words to it."""
    return re.sub(r"\b(?:action|cam(?:era|corder)?s?|video|waterproof|panoramic|(?:4k\s+)?ultra\s+hd|\d(?:\.\d)?k|360|degrees?|(?:smart)?phone|gimbal|stabili[sz]er|webcam)\b(?!\s+(?:edition|lens)\b)", " ", text) if re.search(r"\binsta360\b", text) else text


def norm(text: str) -> str:
    t = _insta360(seller_spelling(_plain(text)))
    t = re.sub(r"\b(x\d)\s+air\b", r"\1air", t) if "insta360" in t else t
    if "insta360" not in t:
        t = re.sub(r"(?<!replacement )\b(?:magsafe |wireless |lightning |usb.?c )*charging case\b(?!\s+(?:only|cover|for))", " ", t)
    t = re.sub(r"\bplay\s?station\b", "ps", t)
    if re.search(r"\bdualsense\b|\bps\s+(?:portal|vr\s?2)\b", t):  # there is only the PS5's, whether the title says so or not
        t = re.sub(r"\bps\b(?!\s?\d)", "ps 5", t)
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b(?=\s*gen)", r"\1", t)
    t = re.sub(r"\b(switch|airpods?|ps|iphone|ipad)(\d)\b", r"\1 \2", t)
    t = re.sub(r"\b(?:with|incl?|including)\s+(?:exclusive\s+)?(?:magic|mtg)\b[^|()]{0,40}?\bpromo(?:tional)?\s+cards?\b", " ", t)  # it comes with the game
    t = card_games.one_name(re.sub(r"\bpromo(?:tional)?\s+cards?\b", " ", t))
    return t.replace("limited edition", " ") if "lego" in t else t


def _stem(word: str) -> str:
    if word.endswith("oes") and len(word) > 5:
        return word[:-2]
    if word[-1:] == "s" and word[-2:-1].isdigit() and not re.fullmatch(r"(?:1[89]|20)?\d0s", word):
        return word  # a "V15s" is not a V15, but "80s" are the eighties
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _tokens(text: str) -> frozenset[str]:
    return frozenset(_stem(w) for w in title_tokens(text)) - {"game"}


_PLATFORM = r"(?:ps\s?[345]|ps|play\s?station(?:\s?[345])?|xbox(?:\s+(?:one|series\s+[xs]))?|(?:nintendo\s+)?switch(?:\s+2)?|pc|mac|mobile)"
_PLATFORMS_RE = re.compile(rf"\b{_PLATFORM}(?:\s*(?:,|&|/|and)\s*{_PLATFORM})+\b", re.IGNORECASE)


# How deal sites and shops end a title: where to collect it, who may buy it, how many are left, the price again
_TALK = r"(?:[\s,–|()/+-]{1,3}(?:toys|(?:in\s?-?)?stores?|instore|online|only|c&c|click\s*(?:&|and)\s*collect|(?:free\s+)?deliver(?:y|ed)|prime|clearance|collection|limited\s+locations|nationwide|possible|at\s+checkout|with\s+code|£\d+(?:\.\d\d)?)(?!\w))*\)?"  # what may follow a shop's name; "(Digital Edition)" is no talk
_SHOP_TALK_RE = re.compile(
    r"\(\s*\+[^()]*\)|\([^()]*\b(?:members?|rewards?|customers?|accounts?)\b[^()]*\)|\bee\s+one\s+(?:rewards?|members?|customers?|up)\b.*$"
    r"|[-–|(]?\s*\bstock\s+(?:near|at|in)\b.*$|[-–|+(]\s*(?:with|includes?)\s+(?:a\s+)?(?:£\d+\s+)?(?:vouchers?|codes?|coupons?|free\b).*$|\bdiscount\s+at\s+checkout\b.*$"
    r"|\(\s*(?:(?:single|sealed|new|english|standard|uk|factory|brand)\b[\s,&]*)+\)|\([^()]*\w\s+or\s+\w[^()]*\)"
    r"|\|\s*video\s?game\b.*$|\b\d+\s*[-–]\s*\d+\s+players?\b|\bsold\s+by\b.*$|(?:\bw/|\busing\s+|\buse\s+)code\b.*$|\+\s*£\s*\d[\d.]*\s+(?:voucher|gift\s*card|cashback|credit)\b.*$"
    r"|\b(?:in-?\s?store|(?:free\s+)?(?:c\s?&\s?c|click\s*(?:&|and|\+)\s*collect))\b(?:\s+only\b)?"
    r"|[(\[]\s*(?:discount|voucher|promo)\s+code\b[^()\[\],|]*[)\]]|[-–|,]\s*(?:discount|voucher|promo)\s+code\b(?:\s*:)?(?:\s*(?-i:[A-Z][A-Z0-9-]{2,}\b))?(?:\s+(?:applied\s+)?at\s+checkout\b)?(?:\s*[-–|,]\s*with\b.*$)?|\(\s*online\s+only\s*\)"
    r"|(?:\b(?:full|game)[\s-]+|(?<=switch 2 )|(?<=switch 2\) )|(?<=switch 2 - ))key[\s-]*card\b(?:\s+game\b)?"
    r"|\(\s*(?:assorted\b[^()]{0,30}|trade\s*/\s*import)\)|(?:(?<=\bbox )|(?<=\bpack )|(?<=\bbundle )|(?<=\btin )|(?<=\bblister )|(?<=\betb )|(?<=\bcollection )|(?<=\bdeck )|(?<=\bpacks )|(?<=\bboxes )|(?<=\btins )|(?<=\bbundles )|(?<=\btrove )|(?<=\bdisplay )|(?<=\bdoorbell plus ))\(\s*\d{1,2}\s*\)\s*$|\bno\s+subscription(?:\s+fees?)?\b"
    r"|\b(?:very\s+)?limited\s+stock\b(?:\s+available\b)?|\bpegi\s+\d+\b"
    r"|\b(?:one|two|max(?:imum)?\.?\s+\d|limit(?:ed\s+to)?\s+\d|\d)\s+per\s+(?:person|customer|household)\b"
    r"|\bnow\s+(?:£\s*\d[\d.,]*|\d+\.\d\d)!*|£\s*\d[\d.,]*"
    r"|\bfactory\s+sealed\b|\bpre-?\s?sale\b|\b(?:(?:now|back|uk)\s+)?in[\s-](?:hand|stock)\b|\buk\s+stock\b|\bpre-?\s?orders?\s+confirmed\b"
    r"|[-–|,(]\s*(?:£\s*\d[\d.,]*\s+)?(?:at\s+checkout|(?:in\s+)?clearance|collection\s+only|limited\s+locations)\b" + _TALK
    + r"|(?<=\w|\))(?<!premium)(?<!special)(?<!binder)\s+(?:collection\s+only|limited\s+locations)\s*$|[-–|]\s*get\s+up\s+to\s+\d+\s+(?:months?|days?)\b.*$"
    r"|\s@\s*(?:argos|currys|amazon|smyths(?:\s+toys)?|very|tesco|asda|sainsbury'?s|john\s+lewis|game|shopto|the\s+game\s+collection|costco|boots|ao|b&m|aldi|lidl)\b" + _TALK +
    r"|\(\s*(?:pre-?\s?order\s*[-–,:]?\s*)?(?:releas(?:e|es|ed|ing)|ships?|shipping|due|out)\b[^()]{0,30}\)", re.IGNORECASE)
_GRAPHICS_RE = re.compile(r"\br(?:t)?x\d{4}")  # as norm() writes it
# A whole computer with that graphics card in it. Card listings say "PC", "PCIe" and "GDDR7" too, so those prove nothing
_COMPUTER_RE = re.compile(r"\b(?:laptops?|notebooks?|desktops?|tower|prebuilt|pre-?built|workstation|gaming\s+(?:pc|computer|rig|system)|all-?in-?one|ryzen|"
                          r"(?:intel\s+|core\s+)+(?:ultra\s+)?i?\d|i[3579]-?\d{4,5}\w*|ultra\s+[579]\s+\d{3}\w*|ddr[345]|ssd|nvme|hdd|windows\s*1[01]|win\s?1[01]|\d\s?tb)\b", re.IGNORECASE)
_FIGURE_RE = re.compile(r"\b(?:amiibo|funko|pop!)", re.IGNORECASE)  # always a figure, whether the title says so or not
_MAKER_OF = {"ps": "sony", "xbox": "microsoft", "switch": "nintendo"}  # who makes the console a game is for: sellers leave it out
_PUBLISHERS = {"sega", "capcom", "atlus", "ubisoft", "hasbro", "mattel", "activision", "warner", "microsoft", "sony"}
_CATEGORIES = {"earbud", "headphone", "earphone", "speaker", "tablet", "smartwatch"}
_FAMILY = {"mega", "evolution", "me", "scarlet", "violet", "sv", "sword", "shield", "sun", "moon"}  # Pokémon's eras: the set's own name says more
_FORM_WORDS = {"booster", "bundle", "box", "elite", "trainer", "collection", "premium", "ultra", "tin", "pack", "blister", "deck", "case", "set", "japanese", "gift",
               "display", "starter", "special", "tcg", "base"}
_ON_THE_BOX = {"ex", "english", "art", "cover"}
_ON_THE_FIRST_BOXES = {"lucario", "gardevoir", "koraidon", "miraidon", "zacian", "zamazenta", "solgaleo", "lunala"} | _ON_THE_BOX
_FIRST_SETS = ({"scarlet", "violet"}, {"sword", "shield"}, {"sun", "moon"}, {"black", "white"})  # an era's first set has its name
_CODE = r"(?:fb|op|st|eb|prb|bt)"  # "FB14": a card set's code
_SET_NUMBER_RE = re.compile(r"\b\d{4,6}\b")
# In a LEGO title these describe the set ("Nintendo Display Model Kit"); its number says which one it is
_LEGO_DESCRIBES = {"display", "mini", "half", "jumbo", "pro", "max", "plus", "ultra", "lite", "digital"}


_NOT_ITS_NUMBER_RE = re.compile(r"[(\[][^)\]]*\b(?:free|gwp|gift|item|sku|code)\b[^)\]]*[)\]]", re.IGNORECASE)  # "(Free 40755 GWP)", "(Item 244502)"


def _set_number(title: str) -> str:
    """The LEGO set's number: five digits, before a shop's own six-digit code ("LEGO Marvel 76294 X-Men - 244502").

    Never a year: "Star Wars Advent Calendar 2026" and "City Advent Calendar 2026" were one set to us."""
    numbers = [n for n in _SET_NUMBER_RE.findall(title) if not re.fullmatch(r"(?:19|20)\d\d", n)]
    return next((n for n in numbers if len(n) == 5), max(numbers, key=len, default=""))


def tidy_ends(title: str) -> str:
    """Without the joining signs that are left where something was cut off. The plus of "Buds+" and "Stream Deck +" is the product's own."""
    title = " ".join(title.split()).strip(" -–|/!").lstrip("+ ")
    return title if title.lower().endswith("deck +") else re.sub(r"\s\+$", "", title).rstrip(" -–|/!")


_SUNGLASSES_RE = re.compile(r"\bsunglasses\b", re.IGNORECASE)
_SHAPE_RE = re.compile(r"\b(?:rect(?=ang)|squa(?=re)|roun(?=d))", re.IGNORECASE)
_FOR_WHOM_RE = re.compile(r"\b(?:((?:wo)?men)'?s|(ladies)|unisex)\b", re.IGNORECASE)
_SUNGLASSES_SAY_RE = re.compile(rf"{_FOR_WHOM_RE.pattern}|\b(?:rectang(?:le|ular)|square|round|oversized)\b", re.IGNORECASE)
# Makers, frames, colours: what is left of the name after these is the model. A maker missing here only costs a match
_SUNGLASSES_MAKER_RE = re.compile(
    r"\b(?:ray[\s-]?bans?|oakley|tom\s+ford|michael\s+kors|kate\s+spade(?:\s+new\s+york)?|palm\s+angels|jimmy\s+choo|(?:yves\s+)?saint\s+laurent|ysl|prada(?:\s+linea\s+rossa)?|celine|"
    r"gucci|versace|burberry|(?:christian\s+)?dior|fendi|off[\s-]?white|persol|maui\s+jim|carrera|(?:hugo\s+)?boss|hugo|(?:polo\s+)?ralph\s+lauren|(?:emporio|giorgio)\s+armani|armani(?:\s+exchange)?|"
    r"dolce\s*(?:&|and)\s*gabbana|chlo[eé]|balenciaga|bottega\s+veneta|loewe|miu\s+miu|valentino|givenchy|moncler|coach|tory\s+burch|marc\s+jacobs|victoria\s+beckham|le\s+specs|quay|"
    r"swarovski|dsquared2?|police|guess|ted\s+baker|vogue|polaroid|lacoste|calvin\s+klein|tommy\s+hilfiger|longchamp|max\s+mara|isabel\s+marant|alexander\s+mcqueen|stella\s+mccartney)\b", re.IGNORECASE)
_ANY_SUNGLASSES = set("""sunglasse sunglass metal acetate titanium plastic gold silver black white brown grey gray havana tortoise tortoiseshell blue green pink red gradient polarised polarized
    mirrored frame lens len logo classic designer luxury aviator pilot cat eye oval hexagonal geometric butterfly shield wrap browline large small medium new with and in the for""".split())


def _names_the_sunglasses(title: str) -> bool:
    """"Palm Angels Hinkley Rectangle Sunglasses" names a model, "Ray-Ban Round Metal Sunglasses" is told by its shape alone."""
    rest, known = _SUNGLASSES_MAKER_RE.subn(" ", _SUNGLASSES_SAY_RE.sub(" ", title.replace("’", "'")))
    return bool(_SUNGLASSES_RE.search(title) and known and [w for w in re.findall(r"[a-zé]{3,}|\w*\d\w*", rest.lower()) if _stem(w) not in _ANY_SUNGLASSES])


def _other_shape(title: str, other: str) -> bool:
    """Square sunglasses are not the round ones of that maker, nor the men's the women's. One may leave the shape out where the model is named."""
    if not _SUNGLASSES_RE.search(title) or not _SUNGLASSES_RE.search(other):
        return False
    mine, theirs = ({s.lower() for s in _SHAPE_RE.findall(t)} for t in (title, other))
    named = _names_the_sunglasses(title)
    for_us, for_them = ({(man or "women").lower() for man, lady in _FOR_WHOM_RE.findall(t.replace("’", "'")) if man or lady} for t in (title, other))
    return mine != theirs and (bool(mine and theirs) or not named) or not named and bool(for_us and for_them) and not for_us & for_them


# A disk of 8TB or more in its own case. That big, one name has no portable, SSD or console-card version
_BIG_DISK_RE = re.compile(r"\b(?:seagate\b.*\b(?:expansion|one\s+touch|backup\s+plus)|(?:wd|western\s+digital)\b.*\b(?:elements|my\s+book))\b", re.IGNORECASE)
_NO_DISK_RE = re.compile(r"\b(?:ssd|cards?|enclosures?|cases?|caddy|adapters?|cables?|power\s+supply|internal|shucked|bare|games|wd\d{2,3}[a-z]{4})\b", re.IGNORECASE)  # "WD80EMAZ": the drive alone, taken out of its box
_DISK_LINE_RE = re.compile(r"\b(?:expansion|one\s+touch(?:\s+hub)?|backup\s+plus(?:\s+hub)?|elements|my\s+book(?:\s+duo)?)\b", re.IGNORECASE)


def _terabytes(text: str) -> set[int]:
    return {int(tb) for tb in re.findall(r"\b(\d{1,2})\s?tb\b", text, re.IGNORECASE)}


def _big_disk(text: str) -> str:
    """"Seagate Expansion 16TB", or "" for anything else: all the rest of such a title describes it, and each seller does so in other words."""
    size, m = _terabytes(text), _BIG_DISK_RE.search(text)
    if len(size) != 1 or min(size) < 8 or not m or _NO_DISK_RE.search(text) or is_multi(text):
        return ""
    return f"{'Seagate' if 'seagate' in m[0].lower() else 'WD'} {' '.join(_DISK_LINE_RE.search(text)[0].split())} {min(size)}TB"


# "PlayStation 5 Digital Edition Console 825 GB - ... Bundle - PSD001-PSDE01916_79-PS5DIGITAL2TALIE-E000UWCNA": the shop's own, never a model number
_SHOP_CODE_RE = re.compile(r"(?<=\w)\s+[-–|]\s+(?=[A-Z0-9_-]{20,}\s*$)(?=\S*_)(?=\S*\d)[A-Z0-9]+(?:[-_][A-Z0-9]+){2,}\s*$")


def core(title: str) -> str:
    """A shop's title without what sellers leave out: "with 2 cars & storage", lists of platforms, "2-in-1", part codes.

    Leaving out an extra that comes with it can only make our price lower, never higher."""
    if disk := _big_disk(title or ""):
        return disk
    title = deck_by_name(_SHOP_CODE_RE.sub("", title or ""))
    clean = tidy_ends(_SHOP_TALK_RE.sub(" ", title))
    title = clean if name_length(clean) >= 3 else title
    t = re.sub(r"[®™©]", " ", title)
    t = re.sub(rf"\bfor\s+(?={_PLATFORM}\s*,)", " ", t, flags=re.IGNORECASE)
    t = _PLATFORMS_RE.sub(" ", t)
    t = re.sub(r"(?<=\w)\s+with\s+.*$", " ", t, flags=re.IGNORECASE)
    if _SUNGLASSES_RE.search(t):  # one size: sellers seldom say whom they are for, nor their shape where the model has a name
        t = (_SUNGLASSES_SAY_RE if _names_the_sunglasses(t) else _FOR_WHOM_RE).sub(" ", t.replace("’", "'"))
    t = re.sub(r"\b\d\s*-?in-?\s*\d\b", " ", t, flags=re.IGNORECASE)
    if not re.search(r"\bconsole\b", t, re.IGNORECASE) and re.search(rf"\b{_PLATFORM}\b", t, re.IGNORECASE):
        t = re.sub(r"[-–,|]?\s*\b(?:(?:standard|disc|physical)\s+(?:edition|version|copy)|physical)\b", " ", t, flags=re.IGNORECASE)  # a game's plain version
    if "lego" not in t.lower():
        t = re.sub(r"\(\s*\)", " ", re.sub(r"\b(?=\w*\d{5})\w{6,}\b", " ", t))
    elif (number := _set_number(title) or next(iter(re.findall(r"(?<![\w.,£$€/])20[12]\d(?![\w/])", title)), "")) and number not in t:
        t = f"{t} {number}"  # "Orchid Plant Building Set with Flowers 10311": the number stood in the part left out. So did "2026" in "Calendar with 24 Gifts 2026"
    if card_games.is_card_game(t):  # "Booster Box - 36 Packs": as every one has (not "3 Packs from a Booster Box")
        t = re.sub(r"(?<=\bbooster box)\W+(?:of\s+|contains\s+)?[23]\d\s*x?\s*(?:booster\s+)?packs?\b\)?", " ", t, flags=re.IGNORECASE)
    t = card_games.without_set_code(t, _needed_in_a_sale)
    if re.search(r"\bpok[eé]mon\b", t, re.IGNORECASE):  # "Scarlet & Violet 8.5: Prismatic Evolutions": sellers leave the 8.5 out
        t = re.sub(r"\b\d{1,2}\.5\b(?!\s*-?\s*(?:inch|in|cm|mm|[\"”]))", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d{1,2})\b(?=.*\bfb-?0?\1\b)", " ", t, flags=re.IGNORECASE)  # "Fusion World 14 ... FB14" says it twice
    t = " ".join(t.split())
    return t if name_length(t) >= 3 else title


def _models(title: str) -> list[str]:
    return [] if "lego" in (title or "").lower() else model_numbers(_DOTTED_RE.sub(lambda m: m[0].replace(".", ""), title or ""))


# "Watch Strap", "Strap for Citizen Watch", "22mm Steel Bracelet"; not "Leather Strap Watch" or "Blue Dial Mens Watch"
_PART_OF_A_WATCH_RE = re.compile(r"\b(?:straps?|bands?|bracelets?|links?|clasps?|buckles?|crowns?|bezels?|inserts?|glass|crystal|dials?|hands|movement|winder|stem|capacitor|gaskets?|pair|watch\s+(?:box|case))\b"
                                 r"(?!\s+(?:(?!for\b|\w*\d)\w+\s+){0,3}watch(?:es)?\b(?!\s+(?:straps?|bands?|bracelets?)))")


def _same_model(title: str, comp_title: str) -> bool:
    """Both give the same model number and the sale is the product itself, not a part for it or a bundle with it."""
    model, a, b = _models(title)[0], norm(title), norm(comp_title)
    if not mentions(model, comp_title) or len([m for m in model_numbers(comp_title) if m != model and m not in a]) >= 2:
        return False  # a list of models is what parts and accessories have
    if _kinds(b) - _kinds(a) - _TIERS or is_multi(a) != is_multi(b) or not same_count(title, comp_title):
        return False
    if is_watch(model) and (_PART_OF_A_WATCH_RE.search(a) or _PART_OF_A_WATCH_RE.search(b)):
        return False  # a part has the watch's number, so the number settles nothing
    if _extras(b) - _extras(a) or {_stem(w) for w in _PART_RE.findall(b)} - {_stem(w) for w in _PART_RE.findall(a)}:
        return False
    if re.search(r"\b(?:for|fits?|suits?)\s+(?:the\s+|use\s+with\s+)?\w+", b) and not re.search(r"\bfor\b", a):
        return False
    size = re.compile(r"\b\d+(?:gb|tb)\b")
    if size.findall(a) and size.findall(b) and not set(size.findall(a)) & set(size.findall(b)):
        return False
    want = _tokens(a) - _FILLER - _DESCRIBES
    words = {w for w in want if w.isalpha()}
    return not words or len(words & _tokens(b)) >= max(1, len(words) / 3)


_ONLY_A_CONSOLE_RE = re.compile(r"(?:(?:nintendo\s+)?switch(?:\s+2|\s+oled|\s+lite)?|(?:sony\s+)?ps[45](?:\s+(?:pro|slim|digital|disc))*|(?:microsoft\s+)?xbox\s+series\s+[xs])(?:\s+edition)?")


_SORTS_OF_BOX = {"half", "battle", "build", "center", "centre", "poster", "stadium", "checklane", "sleeved", "enhanced", "pokemon", "game", "advent", "calendar", "holiday", "binder", "promo", "mini",
                 "jumbo", "assorted", "random", "single", "accessory", "portfolio", "stacking", "album", "surprise", "character", "contain", "per", "card", "deck", "lucario", "gardevoir"}


def _needed_in_a_sale(word: str) -> bool:
    """A sale's title has to have this word, so it can stand for the set's code."""
    return not _names_no_set(word) and _stem(word) not in _FILLER | _DESCRIBES | _BENIGN | _FORM_WORDS | _FAMILY | _ABOUT_THE_SALE


_ABOUT_THE_SALE = set("""order preorder release released november december january february march april june july august september october monday tuesday wednesday
    thursday friday saturday sunday instock language expansion latest sale deal offer limited customer household edition artwork design company international nintendo
    christmas available now live back dispatched dispatch allocation confirmed deposit max one two include argo smyth amazon""".split())


def _names_no_set(word: str) -> bool:
    """The word only says what sort of box it is, or how it is sold: without the era's name nothing would be left to search for."""
    return bool(re.fullmatch(r"\d{1,2}|(?:19|20)\d\d", word)) or bool({word, _stem(word)} & (_FORM_WORDS | _SORTS_OF_BOX | _BENIGN | _STOP | _DESCRIBES | _ON_THE_BOX))


def search_words(title: str, limit: int = 6, by_name: bool = False) -> str:
    """The words that name the product, for a search where every word must be in the listing's title.

    In the resell lanes with what tells its edition apart ("100ml", "signed", "fairyloot"), even out of a bracket: the first 60 sales
    of "Fourth Wing" are all of the ordinary one. ``by_name``: a wider net for the second search."""
    if is_worn(title):
        return streetwear.search_words(title, by_name=by_name)
    title = edition_guard.without_asides(title)
    facts = " ".join(edition_guard.search_facts(title, most=1 if by_name else 2)).split()
    name = edition_guard.search_name(title) or _name_words(title, limit, by_name).split()
    return " ".join([*name, *(w for w in facts if w not in name)])


def _name_words(title: str, limit: int, by_name: bool) -> str:
    if not by_name and (models := _models(title)):  # "philips xp9407": the model number names it better than the shop's description
        before = re.sub(r"\bde['`´\s-]{1,2}longhi\b", "delonghi", _plain(title)).split(models[0])[0]  # most sellers write it so, and "de ec260" finds none of them
        words = [w for w in re.findall(r"\b[a-z]{2,}\b", before) if w not in _STOP | _DESCRIBES | _FILLER | _TIERS]
        return " ".join([*words[:1], *models[0].split("-")])
    # "(ST-34)" is the only thing that tells one starter deck from the next
    text = re.sub(rf"\((?!\s*{card_games.IN_BRACKETS}\s*\))[^)]*\)", " ", _plain(core(title)))
    if card_games.is_card_game(text):  # (the code as the shop writes it: eBay reads "OP-18" as two words)
        text = card_games.one_name(re.sub(rf"\b({card_games.CODE})-(\d\d)\b", r"\1_\2", text)).replace("_", " ")
        text = card_games.without_era(text, _names_no_set)
    text = re.sub(r"\bplay\s?station\s?(\d)\b", r"ps\1", text)
    text = re.sub(r"^\W*100\s?percent\b", "100", text)  # the cycling brand: sellers write "100%"
    if _ONLY_A_CONSOLE_RE.fullmatch(text.strip()):  # its name alone finds every game for it
        text += " console"
    elif re.search(r"\bdualsense\b", text) and not re.search(r"^(?!.*\bfor\b.*\bconsole).*\bconsole\b", text):  # (a console with two of them stays a PS5)
        text = re.sub(r"\b(?:ps5|play\s?station)\b", " ", text)
    elif re.search(r"^\W*ring\b.*\b(?:doorbell|camera)\b", text):  # "Ring Outdoor Cam Plus": what else it is, each seller says in other words
        text = re.sub(r"\b(?:camera|security|video|2k|4k)\b", " ", text)
    text = _insta360(text)
    text = re.sub(r"\b\d+\.\d+[a-z]*\b", " ", text)  # "1.9L": searched as "1 9l" it finds nothing
    drop = _STOP | _DESCRIBES | _FILLER | {"limited", "edition"}
    if card_games.is_card_game(text):  # without_era() has left it in, so nothing else says which one: "Scarlet & Violet Booster Box", "Pitch Black ETB", "Perfect Order", "Black Bolt", "White Flare"
        drop -= {"scarlet", "violet", "black", "white"}
        for m_set in card_games._SETS_OF_PLAIN_WORDS_RE.finditer(text):
            drop -= set(re.findall(r"[a-z0-9]+", m_set.group(0)))
    words = [w for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text) if w not in drop and _stem(w) not in drop]
    if "lego" in words:
        told = number_in(_NOT_ITS_NUMBER_RE.sub(" ", title))  # "F1 Race Week Calendar 2027 (43057)"
        if number := _set_number(" ".join(words)) or (told if len(told) == 5 else ""):
            return f"lego {number}"
    if words[:1] == ["dyson"] and _without_dyson_colour(title) != title:
        gold = re.search(r"(?<!rose )\bgold\b", text)  # a version of its own to edition_guard.py: every sale has to say it
        words = [w for w in words if not _DYSON_COLOURS_RE.fullmatch(w) or gold and w == "gold"]
    if "airwrap" in words and {"straight", "curly", "wavy", "coily"} & set(words):  # half the sellers write "i.d.", and only that one comes as "Straight+Wavy"
        words = [w for w in words if w not in ("id", "multi", "styler", "dryer")]
    if m := re.search(r"\bblack\s+(ops|myth|flag)\b", text):  # a game's name, no colour
        words = [part for w in words for part in (("black", w) if w == m[1] else (w,))]
    if re.search(r"\b(?:galaxy\s+tab|ipad)\b", text):  # "11in" is written in five ways, and most leave "Wi-Fi" out. An iPad Air comes in two sizes
        size = r"\1" if "ipad" in words else ""
        words = [w for w in (re.sub(r"^(\d\d)in$", size, w) for w in words) if w and w not in ("wi", "fi", "wifi")]
    if re.match(r"\W*off[\s-]white\b", text):  # the maker, no colour
        words = ["off", "white", *(w for w in words if w != "off")]
    if len(words) > limit and streetwear.read(title).kind:  # "Ted Baker Women's Closed Hem Fleece Joggers" was cut off before "joggers"
        words = [w for w in words if not re.fullmatch(r"(?:wo)?men'?s|ladies", w)]
    if len(words) > limit and "ps5" in words and {"825gb", "1tb"} & {*words} and not {"ssd", "nvme", "drive", "hdd", "heatsink"} & {*words}:
        words = [w for w in [*dict.fromkeys(words)][:limit] if w not in ("825gb", "1tb")]  # of the console with a game's name on it, sellers do not say how much it stores
    if len(words) > limit and "switch" in words:  # "Nintendo Switch 2 Carrying Case The Legend of Zelda ..." was cut off at "legend"
        words = [w for w in words if w != "nintendo"]
    words = card_games.for_search(list(dict.fromkeys(words)), limit)
    if "pokemon" in text and (len(words) < 3 or re.search(r"\bpokemon\s+day\b", text)):  # "Pokemon Violet (Nintendo Switch)" was searched as "violet", "Pokemon Day 2026 Collection" as "day 2026 collection"
        words = ["pokemon", *words]
    if box := box_search(title, words, by_name=by_name, limit=limit):
        return box
    if words[limit - 1:limit] in (["eb"], ["prb"]) and len(words) > limit:  # "One Piece Extra Booster Box (EB-06)": its number says that it is an extra one
        words = [w for i, w in enumerate(words) if i >= limit or w not in ("extra", "premium")]
    if len(words) > limit and re.fullmatch(card_games.CODE, words[limit - 1]) and re.fullmatch(r"\d\d", words[limit]):
        words = [*words[:limit - 1], *words[limit + 1:]]  # "PRB-02" is two words here: both or neither
    code = [w for w in words[limit:] if re.fullmatch(rf"{_CODE}\d\d", w)][:1]  # names the set better than the sixth word does
    # a season is one word to us ("s2627"), but sellers write "2026-27" or "2026/27" (Philips' S3143 is a shaver)
    return " ".join(re.sub(r"^s(\d\d)(\d\d)$", lambda m: f"20{m[1]} {m[2]}" if int(m[2]) == int(m[1]) + 1 else m[0], w) for w in [*words[:limit - len(code)], *code])


_PACK_COUNT_RE = re.compile(r"\b(?:contains\s+)?\d+\s*(?:x\s*)?(?:(?:booster|sealed)\s+){0,2}(?:packs?|boosters|booster(?!\s+(?:box|bundle|display|case|pack))|cards?)\b(?:\s+per\s+(?:pack|box))?"
                            r"|\b(?:contains\s+)?\d+\s*x\s+(?:[\w&'’-]+\s+){1,5}booster\s+packs?\b", re.IGNORECASE)
# (not "Pokemon 151 Booster Bundle" or "Fusion World 14 Booster Box": there the number is the name of the set)
_BOXED_RE = re.compile(r"\b(?:box|bundle|display)\b", re.IGNORECASE)
_BOX_OF_PACKS_RE = re.compile(r"\b(?:of\s+|x\s?)?\d{2,3}\s*x?\s*(?:sticker\s+|booster\s+|sealed\s+)?(?:packs|packets)\b", re.IGNORECASE)


def without_pack_count(title: str) -> str:
    """"Booster Box (36x Packs)" is one box, not 36 things."""
    title = title or ""
    if _BOXED_RE.search(title) and not re.search(r"\bblister\b", title, re.IGNORECASE):
        title = _BOX_OF_PACKS_RE.sub(" ", title) if re.search(r"\bbox\b", title, re.IGNORECASE) else title
        # (but "1x Pack From Value Box" is a pack, and a Pokémon booster box of 18 packs is half a one)
        half = re.search(r"\bpok[eé]mon\b", title, re.IGNORECASE) and re.search(r"\bbooster\s+box\b", title, re.IGNORECASE)
        title = re.sub(r"[(\[]\s*[)\]]", " ", _PACK_COUNT_RE.sub(lambda m: m[0] if re.match(r"1\D", m[0]) or half and re.match(r"18\D", m[0]) else " ", title))
    return " ".join(title.split())


def _wired(text: str) -> bool | None:
    """True with a cable, False without, None when the title does not say (or says both)."""
    cable, none = bool(re.search(r"\b(?:wired|corded)\b", text)), bool(re.search(r"\b(?:wireless|cordless|lightspeed)\b", text))
    return cable if cable != none else None


_PARTNER_AFTER_RE = re.compile(r"(?<=\w)[\s-]+(\d{1,3})(?:\s+['’]07)?\s+[x×]\s+(?=[A-Za-z])", re.IGNORECASE)


def _one_collaboration(title: str) -> str:
    """"Air Force 1 x Stussy" without the "x": the number is the shoe's, not a count. "Bundle 2 x Nike Dunk" stays two."""
    m = _PARTNER_AFTER_RE.search(title)
    if m and (is_worn(title) or "lego" in title.lower()) and any(model.rstrip("v").endswith(m[1]) for model in streetwear.read(title[:m.end(1)]).models):
        return f"{title[:m.end()].rstrip(' xX×')} and {title[m.end():]}"
    return title


def is_multi(title: str) -> bool:
    title = _one_collaboration(title or "")
    return bool(_MULTI_RE.search(title or "")) and bool(_MULTI_RE.search(edition_guard.one_thing(title)))


_COUNTS_RE = re.compile(r"\b(\d{1,3})\s*x?\s*-?\s*(?:(?:booster|sealed|sticker|card)\s+)*(?:packs?|packets?|pks?|boosters)\b|\b(?:packs?|set|box|bundle|lot|case)\s+of\s+(\d{1,3})\b"
                        r"|(?<![\w.])([2-9]|\d\d)\s*x\b(?!\s*\d)|(?<!\w)x\s*([2-9]|\d\d)\b", re.IGNORECASE)


_PACKS_RE = re.compile(r"\b(\d{1,3})\s*-?\s*(?:packs?|pks?)\b", re.IGNORECASE)


def same_count(title: str, other: str) -> bool:
    """False when both say how many and the numbers differ: a box of 100 packs is not a box of 50, a pair is not three."""
    if is_worn(title):
        return True  # "Jordan 4 x Nike SB": streetwear.sold_as_new() leaves the lots out
    for counts in (_PACKS_RE, _COUNTS_RE):  # "3-Pack" says it best: "Deco X50 (3-Pack)" is not fifty of them
        mine, theirs = ({int(next(filter(None, m if isinstance(m, tuple) else (m,)))) for m in counts.findall(t or "")} for t in (title, other))
        if mine and theirs:
            return bool(mine & theirs)
    return True


_WITH_FIGURES_RE = re.compile(r"(?<!box )(?<!only )\bwith\s+(?:\w+\s+){0,4}?(?:mini\s?)?fig(?:ure)?s?\b(?!\s+only)")
_FUNKO_NUMBER_RE = re.compile(r"(?:#|\b)(\d{2,4})\b(?!\s*(?:cm|mm|inch|\"))")
# A Funko's number says which one it is, unless it is one of these
_FUNKO_SPECIAL_RE = re.compile(r"\b(?:chase|glow\w*|gitd|exclusive|flocked|metallic|diamond|chrome|gold|jumbo|super|convention|sdcc|nycc|signed|limited|black\s*light|art\s+series|deluxe|keychain|protector|case)\b")
_FUNKO_LINES = {"marvel", "animation", "movie", "television", "tv", "rock", "disney", "heroe", "hero", "star", "war", "icon", "ad", "book", "football", "basketball", "vinyl", "figure", "pop"}


def _same_funko(a: str, b: str) -> bool:
    if "funko" not in a or "funko" not in b:
        return False
    mine, theirs = set(_FUNKO_NUMBER_RE.findall(a)), set(_FUNKO_NUMBER_RE.findall(b))
    if len(mine) != 1 or mine != theirs or set(_FUNKO_SPECIAL_RE.findall(a)) != set(_FUNKO_SPECIAL_RE.findall(b)) or is_multi(a) != is_multi(b) \
            or _extras(b) - _extras(a) - {"figure"} or re.search(r"\bloose\b|\bout\s+of\s+box\b", b):
        return False
    names = {w for w in _tokens(a) - _FUNKO_LINES - _BENIGN - {"funko"} if w.isalpha()}
    return len(names & _tokens(b)) >= max(1, len(names) * 0.6)


def _extras(text: str) -> set[str]:
    return {_stem(re.sub(r"\s+", " ", w)) for w in _EXTRA_KIND_RE.findall(text)}


def _kinds(text: str) -> set[str]:
    return {_stem(re.sub(r"\s+", " ", w).replace("centre", "center")) for w in _KIND_RE.findall(text)}


_MONEY_CARD_RE = re.compile(r"\bgift\s*(?:cards?|vouchers?)|\be-?gift\b|\bwallet\b.{0,20}\b(?:code|card|top)|\btop[\s-]?up\b|\bstore\s+credit\b", re.IGNORECASE)
_MONEY_RE = re.compile(r"£\s?(\d+)|\b(\d+)\s?(?:gbp|pounds?)\b", re.IGNORECASE)
# Said in one title only, it is the other version of these: (which products, what it says)
_VERSION_OF = tuple((re.compile(which, re.IGNORECASE), re.compile(says, re.IGNORECASE)) for which, says in (
    (r"\bring\b.*\bdoorbell\b", r"\bwired\b"), (r"\bfire\s+(?:hd|max|7)\b|\btablet\b|\bkindle\b", r"\bkid'?s\b"), (r"\bkeyboard\b", r"\btouch\s?id\b"), (r"\bssd\b|\bnvme\b|\b\d\s?tb\b", r"\bheat\s?sink\b")))


_WITHOUT_RE = re.compile(r"\b(?:no|non|without|w/o|not|excluding|excl\.?)[\s-]+(?:(?:with|incl(?:uding|uded)?|an?|the|any|integrated|built-in)\s+){0,2}(?:heat\s?sink|touch\s?id|kid'?s)\b"
                         r"|\bheat\s?sink\s+(?:is\s+)?not\s+included\b", re.IGNORECASE)  # the same as not saying it


def other_version(title: str, other: str) -> bool:
    """A £50 gift card and a £100 one, a tablet and its Kids edition: the one word or sum that sets them apart is easily overlooked."""
    if _MONEY_CARD_RE.search(title) and _MONEY_CARD_RE.search(other):
        sums, others = ({a or b for a, b in _MONEY_RE.findall(t)} for t in (title, other))
        if (sums or others) and not sums & others:
            return True
    if _other_shape(title, other) or edition_guard.other_edition(title, other):
        return True  # (signed, 50ml, the whole set: whichever of the two says it)
    title, other = _WITHOUT_RE.sub(" ", title), _WITHOUT_RE.sub(" ", other)
    return any(which.search(title) and which.search(other) and bool(says.search(title)) != bool(says.search(other)) for which, says in _VERSION_OF)


def kind_conflict(title: str, other: str) -> bool:
    """One of the two is a different kind of thing: a case of ten, an accessory, a special edition, another version."""
    return other_version(title, other) or bool(_kinds(norm(title)) - _kinds(norm(other))) or adds_something(title, other)


def _not_extra(a: str, b: str) -> set[str]:
    """Words of _EXTRA_KIND_RE that say nothing new here: every amiibo is a figure, every Switch Lite a console."""
    fine = {"hard", "drive", "disk", "hdd", "external", "storage", "usb", "desktop"} if _big_disk(a) else set()
    if _FIGURE_RE.search(a) and _FIGURE_RE.search(b):
        fine.add("figure")
    if re.search(r"\bswitch\b", a) and re.search(r"\b(?:oled|lite)\b", a):
        fine.add("console")
    if re.search(r"\bquest\b|\bvr\s?2?\b", a):
        fine.add("headset")
    if re.search(r"\bsteam\s+deck\b|\brog\s+ally\b|\blegion\s+go\b", a):
        fine.add("console")
    if "bulb" in a:
        fine.add("led")
    if re.fullmatch(r"\W*(?:nintendo\s+)?switch(?:\s+2)?(?:\s+(?:oled|lite))?\W*", a):  # that is the console's whole name
        fine.add("console")
    said = _tokens(a) | {"standard", "disc", "disk", "physical", "uk", "english"}
    if (editions := re.findall(r"(\w+)\s+edition\b", b)) and all(_stem(w) in said for w in editions):  # "Ticket to Ride Europe Edition"
        fine.add("edition")
    if "sylvanian" in a and re.search(r"\bfamily\b", a):
        fine.add("figure")
    if card_games.form(a) == card_games.form(b) == "pack":
        fine.add("single")
    if "lego" in a and (number := _set_number(a)) and number in b:  # the set number says which one it is
        fine |= {"anniversary", "edition", "console"} | ({"gwp"} if not re.search(r"(?:[+&]|\b(?:and|with|plus|free))\s+(?:\w+\s+){0,2}gwp\b", b) else set())
    return fine


def adds_something(title: str, other: str, said: str = "") -> bool:
    """``other`` says it is something the title does not: a multipack, accessory, variant or other model.

    ``said``: the shop's whole title, when ``title`` is only the part of it that names the product."""
    a, b = norm(title), norm(other)
    whole = norm(said) if said else a
    if other_box(title, other) or card_games.other_form(title, other) or edition_guard.other_edition(said or title, other) or _kinds(b) - _kinds(a) - _kinds(whole) or is_multi(a) != is_multi(b):
        return True
    if _extras(b) - _extras(a) - _extras(whole) - _not_extra(a, b) or not same_count(title, other):
        return True
    want, got = _tokens(a), _tokens(b)
    # "V2 X" is not "V2": a lone letter after a model number is part of the name
    lego = "lego" in want and _set_number(a) in got  # its number says which one it is: "Mercedes-AMG F1 W14 E Performance"
    if not lego and set(_LETTER_RE.findall(a)) ^ set(_LETTER_RE.findall(b)):
        return True
    if " for " not in a:
        for m in re.finditer(r"\bfor\s+(?:the\s+|use\s+with\s+)?([a-z0-9]+)", b):
            if _stem(m.group(1)) in want | {"apple", "nintendo", "lego", "sony", "samsung"}:
                return True  # "... for Nintendo Switch": an accessory or lookalike
    if {t for t in _tokens(re.sub(r"\b\d+\s*(?:pcs?|pieces?)\b", " ", b)) if re.fullmatch(r"\d{5}", t)} - want and any(re.fullmatch(r"\d{4,5}", t) for t in want):
        return True  # another set or part number
    words = [_stem(w) for w in _TOKEN_RE.findall(b)]
    for i, w in enumerate([] if lego else words):  # "Switch 2" is not "Switch"; "6 packs" and "unit 1" are fine
        if i and re.fullmatch(r"\d{1,2}", w) and w not in want and words[i - 1] in want - _BENIGN \
                and (i + 1 == len(words) or words[i + 1] not in _COUNTED):
            return True
    return False


PLAIN_DOORBELL_RE = re.compile(r"\b(?:ring|blink)\s+video\s+doorbells?\b", re.IGNORECASE)  # really called that; a "Eufy Video Doorbell" may be any of a dozen


def name_length(title: str) -> int:
    """How many words really name the product. ("Ring Video Doorbell": norm() leaves the "video" out, as many sellers do.)"""
    said = norm(title)
    return len(_tokens(said)) + bool(PLAIN_DOORBELL_RE.search(title or "") or re.search(r"\binsta360\s+x\d", said))  # "Insta360 X5"


def names_product(title: str) -> bool:
    """Enough of a name to look it up: three words, or two when one is a model number ("Sony WH-1000XM5", "RTX 5080 16GB")."""
    if is_worn(title):
        return streetwear.names_one(title) or streetwear.loosely(title)
    text, words = norm(title), name_length(title)
    said = _tokens(text)
    if card_games.is_card_game(text) and card_games.form(text) and not any(both <= said for both in _FIRST_SETS) and not {
            w for w in said - _FORM_WORDS - (_BENIGN - {"day"}) - _DESCRIBES - _ON_THE_BOX if len(w) > 1}:
        return False  # "Pokemon Elite Trainer Box": every set has one
    return words >= 3 or words == 2 and bool(_models(title) or _GRAPHICS_RE.search(text))


_PLUS_RE = re.compile(r"\w\W*\s\+\s*(?!free|fast|tracked|p\s?&\s?p|delivery|postage|next|gift\s+receipt)[a-z0-9]")
_SERIES_RE = re.compile(r"\bseries\s+([xs])(?:\s*[/|&,]?\s*([xs]))?\b")


def _xbox(text: str) -> set[str]:
    """Which Xbox: a game may say "Series X/S", a console is one of the two."""
    return {w for m in _SERIES_RE.findall(text) for w in m if w}


def _platforms(text: str) -> set[str]:
    return set(re.findall(r"\b(ps|xbox|switch)\b", text))


def _other_platform(whole: str, b: str) -> bool:
    """Both say what it is for, and nothing of it agrees: the headset for PlayStation is not the one for Xbox."""
    mine, theirs = _platforms(whole), _platforms(b)
    return bool(mine and theirs and not mine & theirs)


def _worn(text: str) -> bool:
    return bool(_STATE_RE.search(_NOT_USED_RE.sub(" ", text)))


def _anc(text: str) -> str:
    """"yes" with active noise cancelling, "no" when it says it has none; AirPods that don't say so have none."""
    m = _ANC_RE.search(text)
    return ("no" if m.group(1) else "yes") if m else "no" if re.search(r"\bairpods?\s*4\b", text) else ""


def _first_set(text: str) -> bool:
    """A Pokémon title that names only its era: "Scarlet & Violet Booster Box"."""
    words = _tokens(text)
    return bool(card_games.is_card_game(text) and words & _FAMILY and card_games.form(text)
                and not words - _FAMILY - _FORM_WORDS - {"build", "battle"} - _BENIGN - _DESCRIBES - _ON_THE_FIRST_BOXES)


def _colours(text: str) -> tuple[set[str], set[str]]:
    """(the plain colours, the makers' own names for them)"""
    text = text.replace("rose gold", "rosegold")
    more = set() if card_games.is_card_game(text) or "lego" in text else set(_SHADES_RE.findall(text))
    return set(_COLOURS_RE.findall(text)), more


def _other_colour(a: str, b: str) -> bool:
    """Both titles say which colour, and not the same one. "Midnight Black" is not "Midnight Blue"; "Lilac Purple" is "Lilac"."""
    (plain, shades), (plain2, shades2) = _colours(a), _colours(b)
    mine, theirs = plain | shades, plain2 | shades2
    return bool(mine and theirs and (not mine & theirs or plain and plain2 and not plain & plain2))


def _volts(text: str) -> set[int]:
    return {240 if 220 <= int(v) <= 240 else int(v) for v in re.findall(r"\b(\d{2,3})\s?v(?:olts?)?\b", text)}


def _other_disc_count(a: str, b: str) -> bool:
    """A double LP is not a single one, when both say so (``a`` and ``b`` in lower case, as written)."""
    def lps(text: str) -> set[int]:
        text = re.sub(r"\bdouble\s+(?:vinyl\s+)?lps?\b|\bdouble\s+vinyl\b(?:\s+lps?\b)?", "2lp", text)
        return {int(n or 1) for n in re.findall(r"\b(?:(\d)\s?x?\s?)?lps?\b", text)}
    mine, theirs = lps(a), lps(b)
    return bool(mine and theirs and not mine & theirs)


def _run_together(words: list[str]) -> set[str]:
    """"kitchen aid" is "kitchenaid", "gen 5 detect" is "gen5detect"."""
    return {"".join(words[i:i + n]) for n in (2, 3) for i in range(len(words) - n + 1)}


# Record labels: sellers add them to the name of an album
_LABELS = {"domino", "parlophone", "columbia", "rca", "capitol", "interscope", "polydor", "virgin", "island", "atlantic", "epic", "geffen", "universal",
           "warp", "4ad", "motown", "elektra", "reprise", "mercury", "decca", "fiction", "creation"}
_SELLER_TALK = _BENIGN | _DESCRIBES | _STOP | NOISE | {_stem(w) for w in NOISE}


def _unknown(a: str, whole: str, b: str) -> set[str]:
    """Words in the sale's title that neither the shop's title nor a seller's usual talk explains: another version of it."""
    said = [_stem(w) for w in _TOKEN_RE.findall(f"{a} {whole}")]
    known, joined = set(said), _run_together(said)
    words = [_stem(w) for w in _TOKEN_RE.findall(b)]
    together = {w for n in (2, 3) for i in range(len(words) - n + 1) if "".join(words[i:i + n]) in known for w in words[i:i + n]}
    vinyl = " vinyl" in f" {a}" and not _FIGURE_RE.search(a)
    out = set()
    for i, w in enumerate(words):
        if w in known or w in joined or w in together or not w.isalpha() or (len(w) < 3 and w not in SUFFIXES):
            continue
        colour = _COLOURS_RE.fullmatch(w) or _SHADES_RE.fullmatch(w)
        if w in _SELLER_TALK and not (vinyl and colour and w != "black") or colour and not vinyl or misspelt(w, known):
            continue
        if vinyl and (w in _LABELS or i + 1 < len(words) and words[i + 1] == "record"):  # "Domino Records": the label
            continue
        out.add(w)
    return out


def unexplained(title: str, sale: str) -> set[str]:
    """The words of a sale's title that the shop's does not say and that are no seller's usual talk."""
    return _unknown(norm(title), norm(title), norm(sale))


def first_word(text: str) -> str:
    return next((_stem(w) for w in _TOKEN_RE.findall(text) if w not in _STOP), "")


def _needed(want: frozenset[str] | set[str], got: frozenset[str], a: str, b: str) -> set[str]:
    """What a sale must name, without the words that both kinds of title may leave out."""
    want = set(want)
    for platform, maker in _MAKER_OF.items():
        if platform in got and platform in want:
            want -= {maker} | _PUBLISHERS
    rest = want - _CATEGORIES
    if len(rest) >= 3 and not (got & _CATEGORIES) - want:
        want = rest  # "AirPods Pro 3 Wireless Earbuds"
    if "quest" in want & got:
        want -= {"vr", "headset", "virtual", "reality"}
    if "world cup" in a and "world cup" in b:
        want.discard("fifa")
    if is_card_product(a) and re.search(r"premier league|champions league|bundesliga|la liga|\bucc\b|\bmls\b|world cup|\beuro\b", a):
        want -= {"football", "soccer", "uefa"}  # which competition has been compared already
    if card_games.is_card_game(a) and card_games.form(a):
        rest = want - _FAMILY
        if {w for w in rest if w.isalpha()} - _FORM_WORDS or "151" in rest:  # "Mega Evolution Perfect Order": the era says nothing more
            want = rest
            if card_games.form(a) == card_games.form(b):
                want.discard("box")  # "Ultra Premium Collection Box"
    return want


# Dyson gives its colours names of their own. Hardly a seller writes "Plum & Copper", and to us every sale without the two words was another product
_DYSON_COLOURS = frozenset("plum copper jasper patina topaz vinca prussian nickel fuchsia strawberry bronze blush amber apricot onyx rose champagne".split())
_WITH_THE_COLOUR = frozenset("ceramic bright rich silk velvet".split())  # "Ceramic Pink", "Red Velvet": alone they name none
_DYSON_COLOURS_RE = re.compile(rf"(?<![\w-])(?:{'|'.join(sorted(_DYSON_COLOURS | _WITH_THE_COLOUR))})(?![\w-])|{_COLOURS_RE.pattern}", re.IGNORECASE)


_DYSON_HAIR_RE = re.compile(r"\b(?:airwrap|supersonic|airstrait|corrale)\b", re.IGNORECASE)


def _without_dyson_colour(title: str) -> str:
    """A hair tool's title without its colour, where enough of a name is left: in "Dyson Airwrap - Nickel/Copper" the colour is all that tells which one it is.

    Not a purifier, a vacuum or a light: there the colour is what tells the TP07 in White/Silver from the dearer TP09."""
    bare = _DYSON_COLOURS_RE.sub(" ", title) if _DYSON_HAIR_RE.search(title) else title
    return bare if names_product(bare) else title


# The dearer machines under an old name. A sale of one was only refused because it did not name our colour
_COANDA_RE = re.compile(r"\bco\W?\s?anda", re.IGNORECASE)
_SUPERSONIC_R_RE = re.compile(r"\bsupersonic\W{0,3}(?:(?:professional|hair\s?dryer)\W{1,3})?r\b|\bhair\s?dryer\W{1,3}r\b|\br\W{1,3}supersonic\b", re.IGNORECASE)
_TRADE_MARK_RE = re.compile(r"(?<=\w)\(r\)|(?<=dyson )\(r\)", re.IGNORECASE)  # "Dyson Supersonic(R)"
_BOX_ALONE_RE = re.compile(  # "Dyson Airwrap Storage Box New", not "... with Presentation Case"
    r"^(?!.*(?:\b(?:with|and|plus|incl?\w*|comes|in|w)\b|[&+]).*\b(?:box|case|bag|pouch)\b).*\b(?:storage|presentation|travel|carry(?:ing)?)\s+(?:box|case|bag|pouch)\b", re.IGNORECASE)
_NEW_DYSON_CODE_RE = re.compile(r"\b(?:hd(?:1[6-9]|[2-9]\d)|hs(?:0[89]|[1-9]\d))\b", re.IGNORECASE)
_SAYS_WHICH_DYSON_RE = re.compile(r"\b(?:nural|i\.?\s?d\b|h[ds]\d\d)|\bco\W?\s?anda", re.IGNORECASE)
_WITHOUT_ITS_PARTS_RE = re.compile(r"\b(?:main|hand-?held)\s+(?:unit|body)\b|\b(?:unit|body|machine|handle|dryer)\s+only\b|\bno\s+(?:attachments?|accessories)\b", re.IGNORECASE)


def _another_dyson(ours: str, theirs: str) -> bool:
    """The Airwrap Co-anda 2x, the Supersonic r and the Nural by its number (HD16) are not the plain one, nor is a machine without its attachments, nor its empty box."""
    ours, theirs = _TRADE_MARK_RE.sub(" ", ours), _TRADE_MARK_RE.sub(" ", theirs)
    if any(bool(rx.search(ours)) != bool(rx.search(theirs)) for rx in (_COANDA_RE, _SUPERSONIC_R_RE, _WITHOUT_ITS_PARTS_RE, _BOX_ALONE_RE)):
        return True
    return bool(_NEW_DYSON_CODE_RE.search(theirs)) and not _SAYS_WHICH_DYSON_RE.search(ours) and not _SUPERSONIC_R_RE.search(ours)


def _another_dyson_colour(a: str, b: str) -> bool:
    """Each names a colour that the other does not have: "Nickel/Copper" and "Prussian Blue/Copper". One that names none may be any."""
    mine, theirs = ({w for w in re.findall(r"[a-z]+", text) if w in _DYSON_COLOURS or _COLOURS_RE.fullmatch(w)} for text in (a, b))
    return bool(mine - theirs and theirs - mine)


# In a long title one word may be missing from the sale, but none of these: they are what makes it dearer
_TELLS_EDITIONS = frozenset("""signed autographed numbered limited special exclusive deluxe collector collectors anniversary ultimate premium complete definitive gold steelbook
    refurbished refurb pro max plus ultra mini xl se edge elite lite slim bundle set gift kit duo twin case refill tester zoetrope hardback hardcover paperback""".split())

# ... but not in a toy's long official name, of which there is no plain version
_IN_A_TOYS_NAME_RE = re.compile(r"\bpremium(?=\s+(?:electronic|role\s?play|collectible)\b)|\bcollector'?s?(?=\s+(?:doll|figure)s?\b)")


# What kind of machine it is, which each seller calls something else: "ghd Chronos Styler" is the "Chronos Hair Straightener". (Not "fryer" or "blender":
# Ninja's have no other name)
_KIND_OF_MACHINE = frozenset("""hair dryer hairdryer styler straightener multi air vacuum cleaner hoover vac electric toothbrush grill smoker bbq fan heater face skin clearance braun led therapy
    airstyler multistyler stick cordless""".split())
# ... but these are two machines under one name, and two prices: "Shark Stratos Upright" and "Shark Stratos Cordless Stick", "Ninja Woodfire Grill" and "... Oven"
_TWO_MACHINES = ((re.compile(r"\bupright\b"), re.compile(r"\b(?:stick|cordless|hand\s?held)\b")), (re.compile(r"\boven\b"), re.compile(r"\b(?:grill|smoker|bbq|barbecue)\b")))


_ALSO_UPRIGHT_RE = re.compile(r"\bshark\b(?=.*\b(?:stratos|power\s?detect|hair\s+wrap)\b)")  # sold as both: a title that does not say which leaves it open


def _another_machine(a: str, b: str) -> bool:
    if _ALSO_UPRIGHT_RE.search(a) and _ALSO_UPRIGHT_RE.search(b) and any(bool(rx.search(a)) != bool(rx.search(b)) for rx in _TWO_MACHINES[0]):
        return True
    return any(bool(one.search(x)) and not other.search(x) and bool(other.search(y)) and not one.search(y) for one, other in _TWO_MACHINES for x, y in ((a, b), (b, a)))


_WITH_ITS_CASE_RE = re.compile(r"(?:\b(?:with|inc(?:l(?:udes|uding)?)?)\b|\bw/|[+&])\s*(?:(?:storage|travel|presentation|carry)\s+)?case\b", re.IGNORECASE)


# What a machine is for, which its maker leaves out and a seller adds: (what the shop's title says, what the sale has to say too, the seller's words)
_WHAT_IT_DOES = tuple(tuple(re.compile(rx) for rx in row) for row in (
    (r"\bipl\b", r"\bipl\b", r"\b(?:permanent\s+)?hair\s+remov(?:al|er)\b"),
    (r"\bled\b(?=.*\bmask\b)|\bmask\b(?=.*\bled\b)", r"\bled\b", r"\b(?:red\s+)?light\s+therapy\b"),
    (r"\bstraightener", r"\bstrai?g?h?t\w*ners?\b", r"\bhair\b"), (r"\bcurl(?:er|ing)", r"\bcurl(?:er|ing)", r"\bhair\b")))
_WITH_PLUS_RE = re.compile(r"(?<![\w.])([a-z][a-z0-9]{2,})(?:\s?\+(?!\s*\w)|\+(?!\w)|\s+plus\b)")


# As norm() writes them ("USB 3.2 Gen 2" is gone there). A shop that does not say which one means the first, or nobody knows
_LATER_ONE_RE = re.compile(r"\b(?:gen|series|mk|mark)\s?([2-9])\b(?!\s*(?:x\b|pack))|\b([2-9])\s+(?=gen\b)")
# Two machines sold together: "hair straightener and hair dryer". (An Airwrap, an Airstrait or a FlexStyle is both by itself)
_HAIR_MACHINE = r"(dryer|straightener|curler|trimmer|shaver|epilator|clipper)s?\b"
_HAIR_MACHINE_RE = re.compile(r"\b(?:ipl|styler|(?:hair)?dryer|straightener|curler)s?\b")
_BOTH_BY_ITSELF_RE = re.compile(r"\b(?:air\s?strait|air\s?wrap|flex\s?style|(?:multi|air)\s?-?\s?styler)\b")
_AND_A_MACHINE_RE = re.compile(rf"(?:\b(?:and|with)\b|&|(?<=\s)\+)\s*(?:[\w.-]+\s+){{0,3}}?(?:hair)?{_HAIR_MACHINE}|\b(trimmer|shaver|epilator|clipper)s?\b")
_EU_PLUG_RE = re.compile(r"\beu(?:ro(?:pean)?)?\s+plug\b|\b2\s?-?\s?pin\s+plug\b")


# In a British bathroom these have two pins as well
_TWO_PINS_HERE_RE = re.compile(r"\b(?:tooth\s?brush(?:es)?|oral[\s-]?b|sonicare|shavers?|trimmers?|epilators?)\b")


def _eu_plug(text: str) -> bool:
    m = _EU_PLUG_RE.search(text)
    return bool(m) and bool(re.search(r"\beu(?:ro(?:pean)?)?\b", text) or not _TWO_PINS_HERE_RE.search(text))


def _what_it_does(post: str, sale: str) -> set[str]:
    return {_stem(w) for says, too, adds in _WHAT_IT_DOES if says.search(post[:400]) and too.search(sale) for m in adds.finditer(sale) for w in m[0].split()}


_AND_A_MAKER_RE = re.compile(r"(?:\b(?:and|plus)\b|[&+])\s*(?:the\s+|a\s+)?(dyson|ghd|ninja|shark|oral\W?b|philips|foreo|babyliss|nuface|therabody|medicube|omnilux|currentbody|braun)\b")
_MACHINE_CODE_RE = re.compile(r"\b([a-z]{2}\d{3})[a-z]{0,3}uk[a-z]?\b")


def _second_machine(post: str, sale: str) -> bool:
    post, sale = post.lower()[:400], sale.lower()[:400]
    if any(maker not in post and (maker, "oral" in post) != ("braun", True) for maker in _AND_A_MAKER_RE.findall(sale)) or len(codes := set(_MACHINE_CODE_RE.findall(sale))) > 1 and any(c not in post for c in codes):
        return True  # "Ninja Creami NC300UK and Ninja Creami Deluxe NC501UK"
    if not _HAIR_MACHINE_RE.search(post) or _BOTH_BY_ITSELF_RE.search(post):
        return False
    return any((one or other) not in post for one, other in _AND_A_MACHINE_RE.findall(sale))


def _with_plus(title: str) -> set[str]:
    """The names a title writes with a plus of their own: "Trinity+", "Trinity Plus"."""
    return set(_WITH_PLUS_RE.findall(title.lower()[:400]))


def _new_code(post: str, sale: str) -> bool:
    """Does the sale name a model number that the post leaves out? Then nothing says which machine of the family it is."""
    return bool({w for w in _TOKEN_RE.findall(sale) if len(w) > 4 and re.search(r"[a-z]", w) and re.search(r"\d{2}", w)} - set(_TOKEN_RE.findall(post)))


# Of a card game's sale: 36 packs without their box, a box without its packs, two or three boxes, a bigger one, one of the Pokémon Center's, one in another language
_ANOTHER_BOX_RE = re.compile(r"\bloose\s+(?:booster\s+)?packs?\b|\bpacks?\s+\(?loose\b|\bbox\s+equivalent\b|\bno\s+(?:booster\s+)?packs?\b|\bpacks?\s+from\s+(?:an?\s+)?(?:etb|elite\s+trainer)\b"
                             r"|\b(?:etb|box|bundle)\s+pair\b|\bpair\s+of\b|\bset\s+of\s+both\b|\bbattle\s+stadium\b|\bsuper[\s-]premium\b|\bbooster\s+box\s+[2-6]\s?-?\s?packs?\b|\bblack\s+bolt\b.*\bwhite\s+flare\b|\bwhite\s+flare\b.*\bblack\s+bolt\b|\bpok[eé]mon\s+ctr\b|\bstamped\b"
                             r"|\b(?:italian[oa]?|ita|deutsch|spanish|portuguese|thai|indonesian)\b", re.IGNORECASE)


def _another_box(title: str, other: str) -> bool:
    return card_games.is_card_game(other) and bool(_ANOTHER_BOX_RE.search(other)) and not _ANOTHER_BOX_RE.search(title)


def _packs_in_the_box(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"\b(\d\d)\s?x?\s?-?(?:booster\s|sealed\s)?packs?\b", text)} if re.search(r"\bbooster\s+(?:box|display)\b|\bpacks?\s+box\b", text) else set()


def _other_pack_count(title: str, other: str) -> bool:
    """A box of 18 packs is half a Pokémon booster box, one of 30 or 20 is Japanese or Korean."""
    ours, theirs = _packs_in_the_box(title.lower()), _packs_in_the_box(other.lower())
    if ours and theirs:
        return not ours & theirs
    if not theirs or max(theirs) > 20 or not re.search(r"\bpok[eé]mon\b", other, re.IGNORECASE):
        return False
    return not re.search(r"\b(?:japan(?:ese)?|jpn?|korean?|chinese)\b", title, re.IGNORECASE) and not any(letter for *_, letter in card_games.set_codes(title))


# A tablet's screen. Sellers leave the "+" of a "Tab A9+" out but write 11 inches, and then nothing else tells it from the 8.7 inch Tab A9
_INCHES_RE = re.compile(r"(?<![\w.])(\d{1,2}(?:\.\d{1,2})?)[\s-]?(?:in(?:ch(?:es)?)?\b|[\"”″]|'')", re.IGNORECASE)
_TABLET_RE = re.compile(r"\b(?:galaxy\s+tab|ipad)\b", re.IGNORECASE)


def _other_screen(title: str, other: str) -> bool:
    ours, theirs = ({float(n) for n in _INCHES_RE.findall(t)} for t in (title, other))
    return bool(ours and theirs) and min(abs(x - y) for x in ours for y in theirs) > 0.3


def _screens_alike(title: str, other: str) -> tuple[str, str]:
    """The two titles with the screen's size written alike ("13in", "13-inch"), or left out where a Galaxy Tab's sale does not say it."""
    if "ipad" in title.lower():
        return _INCHES_RE.sub(r" \1 ", title), _INCHES_RE.sub(r" \1 ", other)
    return (_INCHES_RE.sub(" ", title), _INCHES_RE.sub(" ", other)) if _INCHES_RE.search(title) else (title, other)


def is_same_item(title: str, comp: SoldCompItem, doubts: set[str] | None = None) -> bool:
    """A brand-new sale of exactly the post's product, judged on the titles.

    A word that only the sale has and nothing explains rules it out, unless ``doubts`` is given: then it is put in there."""
    if is_worn(title):
        return streetwear.same(title, comp.title, comp.condition or "")  # there the colour is the product
    title_given = title
    if _TABLET_RE.search(title) and _TABLET_RE.search(comp.title):
        if _other_screen(title, comp.title):
            return False
        title, theirs = _screens_alike(title, comp.title)
        comp = comp.model_copy(update={"title": theirs})
    full = edition_guard.without_asides(title)
    title = core(full)
    sold = without_pack_count(comp.title) if is_multi(comp.title) else comp.title  # "Sticker Box x100 Packs" is one box
    a, b, whole = norm(title), norm(sold), norm(full)
    if _USED_COND.search(comp.condition or "") or _worn(b) != _worn(whole) or other_version(full, comp.title):
        return False
    if (disk := _big_disk(full)) and _big_disk(comp.title) != disk:
        return False
    if card_games.another_set(full, comp.title) or _other_pack_count(title_given, comp.title) or _another_box(title_given, comp.title):
        return False
    if _with_a_card(full, sold):
        return False  # its price is of two things
    if "lego" in b and is_accessory(full) != is_accessory(sold):
        return False  # a light kit for a set and the set
    if "lego" in b and (number := _set_number(a)) and number in b and not re.search(r"\b(?:no|without|missing)\b", b):
        sold = _WITH_FIGURES_RE.sub(" ", sold.lower())  # "with 9 minifigures": they are in the box
        b = norm(sold)
    got = _tokens(b)
    if _other_colour(whole, b) or _other_platform(whole, b):
        return False  # the white one is not the black one
    if edition_guard.by_name(full, comp.title):
        return edition_guard.same_name(tidy_ends(_SHOP_TALK_RE.sub(" ", full)), comp.title)  # there every word is a product of its own
    machine = BEAUTY_TECH in edition_guard.lanes_of(full)
    if machine and _another_machine(whole, b) and not (_models(full) and _same_model(full, sold)):
        return False
    sold = without_chatter(sold[:400])  # "collect only", "never used"
    if machine and first_word(whole) == "dyson":
        if _another_dyson_colour(whole, b) or _another_dyson(full, comp.title):
            return False
        if (bare := _without_dyson_colour(title)) != title:
            title, full, sold = bare, _DYSON_COLOURS_RE.sub(" ", full), _DYSON_COLOURS_RE.sub(" ", sold)
            a, whole = norm(title), norm(full)
    if machine and re.search(r"\bcase\b", full, re.IGNORECASE):
        title, sold = _WITH_ITS_CASE_RE.sub(" ", title), _WITH_ITS_CASE_RE.sub(" ", sold)
        a = norm(title)
    b = norm(sold)
    got = _tokens(b)
    volts, theirs = _volts(whole), _volts(b)
    if volts and theirs and not volts & theirs or _other_disc_count(full.lower(), sold.lower()):
        return False  # a 110V site tool, a double LP
    if {_wired(whole), _wired(b)} == {True, False}:
        return False  # the "G502 X Wired" is not the "G502 X Lightspeed Wireless"
    if _eu_plug(whole) != _eu_plug(b) or _second_machine(full, sold) or _second_machine(sold, full):
        return False
    if "lego" not in b and not is_card_product(sold) and {x or y for x, y in _LATER_ONE_RE.findall(b)} - set(re.findall(r"\d+", whole)):
        return False  # "Theragun Mini" is not the "Theragun Mini Gen 2"
    if _SPARE_RE.search(a) and not _SPARE_RE.search(b):
        return False  # "Replacement Heads QP220": the shaver has that number too
    plus, other_plus = _with_plus(full), _with_plus(sold)
    if bool(plus) != bool(other_plus) and any(re.search(rf"(?<!\w){word}(?!\w)", (sold if plus else full).lower()) for word in plus | other_plus):
        return False  # "NuFACE Trinity" is not the "Trinity+"
    if "+" in full + sold and (both := plus & other_plus):  # "Trinity Plus" is
        full, title, sold = (re.sub(rf"(?<!\w)({'|'.join(both)})\+(?!\w)", r"\1 plus", text, flags=re.IGNORECASE) for text in (full, title, sold))
        a, b, whole = norm(title), norm(sold), norm(full)
        got = _tokens(b)
    if _PLUS_RE.search(b) and "+" not in whole:
        return False  # "Zelda + Pro Controller + ..."
    if _SERIES_RE.search(a) and _SERIES_RE.search(b) and not _xbox(a) & _xbox(b):
        return False
    if _GRAPHICS_RE.search(b) and bool(_COMPUTER_RE.search(full)) != bool(_COMPUTER_RE.search(sold)):
        return False  # a gaming PC with that card in it is not the card
    if "airpod" in b and _anc(whole) != _anc(b) or {_anc(whole), _anc(b)} == {"yes", "no"}:
        return False  # AirPods 4 come with and without it
    if _models(full) and _same_model(full, sold) or _same_funko(whole, b):
        return True
    number = _set_number(a) if "lego" in _tokens(a) else ""
    if not names_product(title) or adds_something(title, sold, said=full) or (_kinds(a) - (_LEGO_DESCRIBES if number else set())) - _kinds(b):
        return False
    want = _tokens(a) - _FILLER - _DESCRIBES - {"card"}
    if number:
        if number in want:  # the set number is the product; piece counts and ages in the title don't matter
            main = number
            rest = {t for t in want if t.isalpha() and t != "lego"}
            return main in got and (not rest or bool(rest & got))
    boxed, cards = bool(kind_of_box(title)), is_card_product(title) or is_card_product(sold)
    if boxed:
        want -= KIND_WORDS | {"edition"}  # the kind of box has been compared already, whatever each seller calls it
    want = _needed(want, got, a, b)
    if _first_set(a) and not card_games.names_era(a, comp.title.lower()):
        return False  # its era is all the name it has
    if _first_set(a) and {w for w in got if w.isalpha()} - want - _FAMILY - _FORM_WORDS - _BENIGN - _DESCRIBES - _ON_THE_FIRST_BOXES | {"151"} & got:
        return False  # "Mega Evolution Elite Trainer Box" is that era's first set; "Mega Evolution Phantasmal Flames ..." is another
    if machine and (got & _KIND_OF_MACHINE - {"electric", "cordless", "multi", "air"} or not _new_code(whole, b)) and len(want - _KIND_OF_MACHINE - {first_word(a)}) >= 1:
        want -= _KIND_OF_MACHINE
    seq, theirs = [_stem(w) for w in _TOKEN_RE.findall(a)], [_stem(w) for w in _TOKEN_RE.findall(b)]
    want -= _run_together(theirs)
    want -= {w for n in (2, 3) for i in range(len(seq) - n + 1) if "".join(seq[i:i + n]) in got for w in seq[i:i + n]}
    if "5g" in want and not re.search(r"\b4g\b|\blte\b", b) and re.search(r"\b(?:ultra|pro|plus|fold|flip|iphone|pixel|s2\d)\b", b):
        want.discard("5g")  # every one of these has it
    if len(want - got) == 1 and re.fullmatch(r"\dlp", next(iter(want - got))) and not re.search(r"\blps?\b|\dlp\b", sold.lower()):
        want &= got  # the sale does not say how many records
    if not {t for t in want if any(c.isdigit() for c in t)} <= got or (want - got) & SUFFIXES:
        return False
    if not boxed and not cards and (not card_games.is_card_game(a) or "structure deck" in a):
        unknown = _unknown(a, whole, b) - _not_extra(a, b) - (_KIND_OF_MACHINE if machine else set()) - _what_it_does(whole, b)
        if unknown and (doubts is None or unknown & SUFFIXES):
            return False
        if doubts is not None:
            doubts |= unknown
    want -= {w for w in want - got if misspelt(w, got - want)}
    if want <= got or boxed or cards:
        return want <= got  # "Marvel" for "Marvel Studios" is another set: nothing may be missing from a card box's name
    if first_word(a) in want - got:
        return False  # the maker: "HORI ... Ocarina of Time" is a toy, not the game
    if "cellular" in want - got:
        return False  # the one without a SIM is cheaper
    # a long title may have a word that sellers leave out, but not one they swap for another ("Rebirth" for "Remake")
    if left_out := (want - got) & _TELLS_EDITIONS - {_stem(w) for w in _IN_A_TOYS_NAME_RE.findall(a)}:
        if left_out != {"exclusive"} or not any(shop in got and word == "exclusive" for shop, word in zip(seq, seq[1:])):
            return False  # ("Costco" says as much as "Costco Exclusive")
    swapped = {w for w in got - _tokens(a) - _BENIGN - _DESCRIBES if not w.isdigit()}
    return len(want) >= 7 and len(want & got) / len(want) >= 0.85 and not swapped


MEMORY_GB = 24
_STORAGE_RE = re.compile(r"(?<![\w.])(\d{1,4})\s?(gb|tb)\b", re.IGNORECASE)
# Sold with one storage, and hardly a seller names it. (An Xbox Series X nearly always has 1TB, and half the sellers leave it out)
_ONE_STORAGE = r"\b(?:(?:ps|play\s?station)\s?[1-5]|switch|xbox\s+series\s+x)\b"
_ONE_STORAGE_RE = re.compile(_ONE_STORAGE, re.IGNORECASE)
# But not what is made for it: an SSD "for PS5" comes with 1TB, 2TB or 4TB
_FOR_THAT_CONSOLE_RE = re.compile(r"\b(?:ssd|nvme|m\.2|hdd|(?<!disc )(?<!disk )drives?|heat\s?sink|memory|storage|expansion|(?:micro\s?)?sd(?:hc|xc)?|compatible|"
                                  rf"wd(?:_black)?|western\s+digital|seagate|sandisk|samsung|crucial|lexar|corsair|kingston)\b|\b(?:for|fits)\b.*{_ONE_STORAGE}", re.IGNORECASE)


def storages(text: str) -> set[int]:
    """The gigabytes a text names, without a phone's or a laptop's memory beside them: "12GB 256GB" is 256."""
    named = {int(n) * 1000 if unit.lower() == "tb" else 1000 if n == "1024" else int(n) for n, unit in _STORAGE_RE.findall(text or "")}
    return {n for n in named if n > MEMORY_GB} or named


# "Nextbase 522GW Dash Cam 32GB SD Card": what one seller adds to a camera, a console or a drone. It is no size of the camera
_CARD = r"(?:(?:micro\s?-?\s?)?sd(?:hc|xc)?|(?:memory|tf)\s+cards?)\b"
_CARD_RE = re.compile(rf"\b{_CARD}", re.IGNORECASE)
_WITH_A_CARD_RE = re.compile(rf"(?<![\w.])\d{{1,4}}\s?[gt]b\s+(?:(?:sandisk|samsung|kingston|lexar|integral|extreme|ultra|evo|plus|class\s?10|u3)\s+)*(?:{_CARD}|cards?\b)|"
                             rf"\b{_CARD}(?:\s+card)?\W{{0,3}}\d{{1,4}}\s?[gt]b\b", re.IGNORECASE)


def _with_a_card(post: str, sale: str) -> bool:
    """Is there a memory card in the sale that the post does not name? Not the size the post is sold in: "SanDisk Extreme 128GB"."""
    return any(not storages(m[0]) <= storages(post) for m in _WITH_A_CARD_RE.finditer(sale)) and not _CARD_RE.search(post)


def has_one_storage(title: str) -> bool:
    """Is this a console that is sold with one storage size, so that its size tells nothing?"""
    return bool(_ONE_STORAGE_RE.search(title)) and not _FOR_THAT_CONSOLE_RE.search(title)


def of_one_storage(title: str, comps: list[SoldCompItem]) -> list[SoldCompItem]:
    """"Google Pixel 10 Pro" may be the one with 128GB, and most sales are of the 256GB one: the smallest that its own sales name has to
    pay for it, with those that name none at its price. A post that says which one it is gets the sales of that one, and those that name none.

    The size itself stays out of the comparison: "1TB" beside a title without it is refused (that is a console sold with the game), so an SSD of
    1TB, 2TB or 4TB was the 2TB one. Where the smallest has 1TB, only the sales that name no size are left to price it."""
    named = {id(c): 0 if _with_a_card(title, c.title) else max(storages(c.title), default=0) for c in comps}
    if own := storages(title):  # said behind a "with" it is not compared with the sales': "Apple iPad Air with M3 chip 128GB"
        return [c for c in comps if not named[id(c)] or named[id(c)] in own]
    if has_one_storage(title) or len({*named.values()} - {0}) < 2:
        return comps
    fit = [c for c in comps if named[id(c)] and is_same_item(title, c.model_copy(update={"title": _STORAGE_RE.sub(" ", c.title)}))]
    sizes = {named[id(c)] for c in fit}
    if len(sizes) < 2:
        return comps
    middle = median(c.price_gbp for c in fit if named[id(c)] == min(sizes))
    return [c for c in comps if named[id(c)] == min(sizes) or not named[id(c)] and middle * 0.8 <= c.price_gbp <= middle * 1.25]


ENOUGH = 3


def same_items(title: str, comps: Sequence[SoldCompItem]) -> list[SoldCompItem]:
    """The sales of this product. With only two certain ones that agree, those with a word nobody can explain ("Nickel", "for
    Gamers") count too when they went for the same price. On their own they prove nothing: three dearer editions do look alike."""
    sure, unsure = [], []
    for c in comps:
        doubts: set[str] = set()
        if is_same_item(title, c, doubts):
            (unsure if doubts else sure).append((c, doubts))
    certain = [c.price_gbp for c, _ in sure]
    if len(sure) != 2 or max(certain) > min(certain) * 1.25:
        unsure = []
    middle = median(certain) if certain else 0.0
    unsure = [(c, d) for c, d in unsure if middle * 0.85 <= c.price_gbp <= middle * 1.18]
    ours = {id(c) for c, _ in [*sure, *unsure]}
    return [c for c in comps if id(c) in ours]


def of_several_kinds(title: str, comps: Sequence[SoldCompItem]) -> bool:
    """There are sales of the name, but of two bindings, sizes or numbers of boxes, and the title does not say which one it sells."""
    if is_worn(title):
        return False
    title = edition_guard.without_asides(title)
    kept = same_items(title, of_one_storage(title, list(comps)))
    return bool(kept) and (not edition_guard.one_kind(title, kept, comps) or bool(edition_guard.undecided(title, [c.title for c in comps])))


def agreeing(title: str, comps: Sequence[SoldCompItem], today: date | None = None) -> list[SoldCompItem]:
    """The matches that also agree with each other: hidden variants, oddities and odd prices left out."""
    if is_worn(title):  # their sizes cost what they cost: only an odd price says that something is wrong
        kept = streetwear.considered(title, same_items(title, comps), today)
        middle = median(c.price_gbp for c in kept) if len(kept) >= 3 else 0.0
        return [c for c in kept if not middle or middle * 0.6 <= c.price_gbp <= middle * 1.67]
    title = edition_guard.without_asides(title)
    kept = same_items(title, of_one_storage(title, list(comps)))
    kept = edition_guard.one_kind(title, kept, comps)
    if kept and edition_guard.undecided(title, [c.title for c in comps]):
        return []  # "Creed Aventus Eau de Parfum": 50ml or 100ml? The post does not say, and that is the price
    if kind_of_box(title) and not years(title) and len({frozenset(years(c.title)) for c in kept if years(c.title)}) > 1:
        return []  # sales of several years' boxes, and the post does not say which one it is
    if len(kept) < 3:
        return kept
    want = _tokens(norm(core(title)))
    extras = {id(c): {w for w in _tokens(norm(c.title)) - want - _BENIGN - _DESCRIBES if not w.isdigit()} for c in kept}
    counts = Counter(w for words in extras.values() for w in words)
    for word, n in counts.items():  # a word that goes with a different price marks a variant ("Zelda")
        having = [c.price_gbp for c in kept if word in extras[id(c)]]
        without = [c.price_gbp for c in kept if word not in extras[id(c)]]
        if len(having) >= 2 and len(without) >= 2 and not 0.77 <= median(having) / median(without) <= 1.3:
            for c in kept:
                if word in extras[id(c)]:
                    extras[id(c)].add("\0variant")
    kept = [c for c in kept if "\0variant" not in extras[id(c)]
            and sum(1 for w in extras[id(c)] if counts[w] == 1) < 3]  # three words no other sale uses: something else
    if len(kept) < 3:
        return kept
    middle = median(c.price_gbp for c in kept)
    cut = [c for c in kept if middle * HARD_LOW <= c.price_gbp < middle * 0.6 and (age := age_in_days(c.sold_date, today)) is not None and age <= FULL_WEIGHT_DAYS]
    if len(cut) < 2 or max(c.price_gbp for c in cut) > min(c.price_gbp for c in cut) * 1.25:
        cut = []  # (two or more that agree are this week's price, not an oddity: valuation.py decides what they mean)
    return [c for c in kept if middle * 0.6 <= c.price_gbp <= middle * 1.67 or any(c is x for x in cut)]
