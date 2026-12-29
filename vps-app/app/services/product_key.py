"""One key per product, whichever shop sells it, so its price can be compared across shops.

* LEGO: the set number the shop gives ("lego:76178"). No number, no key.
* Anything with a model number: that number, and the storage size where there is one ("model:wh1000xm5", "model:sn850x 4tb").
* Everything else: the words that really name it, in any order ("name:elite prismatic evolution trainer box").

A key that could cover two products is worse than none: a wrong pairing would report a false price drop. So lots, cases,
accessories, single cards and names with nothing specific in them ("Pokémon Elite Trainer Box") get no key, and
``comparable`` still checks each pair of titles before their prices are compared.
"""

from __future__ import annotations

import re

from app.services import card_games, edition_guard, streetwear
from app.services.card_box import box_words, one_spelling, without_box_count
from app.services.lanes import is_worn
from app.services.lego import _NOT_THE_SET_RE, is_accessory, is_lego_set, number_in_post
from app.services.model_check import _GAME_RE, model_numbers
from app.services.normalizer import _CARD_PRODUCT_RE, is_second_hand, is_single_card, season_as_word
from app.services.same_item import _DESCRIBES, _FILLER, _PART_RE, PLAIN_DOORBELL_RE, _tokens, adds_something, core, is_multi, just_one, kind_conflict, norm, other_version, without_pack_count

# Words that say what sort of thing it is, not which one: a name made only of these is not a product
_GENERIC = {"elite", "trainer", "box", "booster", "bundle", "display", "collection", "premium", "tin", "pack", "blister",
            "deck", "starter", "special", "edition", "ultra", "ultimate", "super", "case", "mini", "sealed", "vinyl", "lp",
            "record", "album", "cd", "limited", "exclusive", "ex", "mega", "evolution", "sword", "shield", "scarlet",
            "violet", "sun", "moon", "one", "piece", "op", "disney", "japanese", "english", "hobby", "blaster", "value",
            "figure", "plush", "expansion", "core", "random", "assorted", "bag", "single", "pokemon", "2", "1"}
# "sv08.5", "OP-09", "EB02", "ME01", "SV8a": some shops give the set's code, others only its name
_SET_CODE_RE = re.compile(r"\b(?:sv|swsh|sm|xy|me|op|eb|prb|st|fb|bt|ex)[\s-]?\d{1,2}(?:\.\d|pt\d)?[a-z]?\b", re.IGNORECASE)
# These can be the whole difference between two versions, so they stay part of the name
_VERSION_WORDS = {"wireless", "wired", "noise", "cancelling", "canceling", "cancellation"}
_NOISE = _FILLER | (_DESCRIBES - _VERSION_WORDS) | {
    "ccg", "preorder", "release", "date", "released", "due", "in", "stock", "now", "available", "authentic", "factory", "contain",
    "includes", "including", "per", "customer", "max", "exp", "uk", "eng", "en", "version", "brand", "company", "international"}
_NOT_COMPARABLE_RE = re.compile(
    r"\b(?:case(?!\s+(?:for|cover))|carton|deposit|b[\s-]?grade|damaged?|dented|ex[\s-]?display|mystery|repack(?:ed|aged)?|lucky|"
    r"empty|random|assorted|choose|select|gift\s*card|voucher|sleeves?|playmat|play\s+mat|toploaders?|portfolio|magnetic|"
    r"bundle\s+deal|job\s*lot|set\s+of|sampling)\b", re.IGNORECASE)
# Words in the names of real sets ("The Mystery Machine 75904", "Lucky Bamboo 10344"), unless they say what is in the box
_SET_NAME_RE = re.compile(r"\b(?:mystery|lucky|magnetic)\b(?!\s+(?:box|bag|bundle|dip|pack|parcel|lot|minifig|set))", re.IGNORECASE)
_FAMILY_RE = re.compile(r"\b(?:scarlet\s*(?:&|and)\s*violet|sword\s*(?:&|and)\s*shield|sun\s*(?:&|and)\s*moon|mega\s+evolutions?)\b"
                        r"(?:\s*[-–:]?\s*\d{1,2}(?:\.\d)?(?![\d/]))?", re.IGNORECASE)
_FAMILY_NAME_RE = re.compile(r"\b(scarlet|sword|sun|mega)\s*(?:&|and|evolutions?)(?!\w)", re.IGNORECASE)
# Shared by many products: a graphics chip is on every maker's card, a season on everything sold for it
_SHARED_RE = re.compile(r"(?:rtx|gtx|rx)\d{3,4}\w*|s\d{4}", re.IGNORECASE)
_GPU_RE = re.compile(r"\b(rtx|gtx|rx)[\s-]?(\d{3,4})(?:[\s-]?(ti\s+super|ti|super|xtx|xt|gre))?\b", re.IGNORECASE)
_STORAGE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(tb|gb)\b", re.IGNORECASE)
_PACKS_RE = re.compile(r"\b(\d+)\s*x?\s*(?:booster\s+|sealed\s+)?(?:packs|boosters)\b", re.IGNORECASE)
_LONE_LETTER_RE = re.compile(r"(?<![\w'’])([b-hj-mp-z])(?![\w'’])", re.IGNORECASE)  # "Series X", "Model S"; not "a", "n" or "Illumineer's"
# Said by only one of the two, it is a part or an extra for the product, or another version of it
_ADDON_RE = re.compile(r"\b(?:tubs?|containers?|liners?|racks?|hoods?|grips?|headbands?|diffusers?|brackets?|plaques?|(?:wrist)?bands?|trays?|"
                       r"baskets?|frames?|docks?|refills?|cartridges?|sleeves?|pouch|combo|upgrade|add[\s-]?on|gift\s+(?:bundle|box|set)|expansion|slim|oled)\b", re.IGNORECASE)
_LEGO_EXTRA_RE = re.compile(r"\b(?:stands?|covers?|mounts?|lights?|lighting|led|posters?|plaques?|frames?|cases?|stickers?|manual|box(?:es)?|"
                            r"keyrings?|keychains?|magnets?|book)\b", re.IGNORECASE)


# "Shark FlexStyle HD440UK - the Dyson Airwrap dupe": what people call a genuine Shark
_THE_DUPE_RE = re.compile(r"(?<=\w)[\s,|(–-]+(?:(?:the|a)\s+)?(?:dyson\s+)?(?:airwrap|supersonic|airstrait|corrale)\s+(?:dupe|look-?\s?alike|alternative)\b\)?", re.IGNORECASE)


def _one_spelling(title: str) -> str:
    """The same words however the shop writes them: "RTX 5070 Ti", "Series X", "Booster Display", "24/25"."""
    t = _GPU_RE.sub(lambda m: re.sub(r"\s", "", f"{m[1]}{m[2]}{m[3] or ''}"), one_spelling(season_as_word(title or "")))
    t = re.sub(r"\bseries\s+([xs])\b", r"series\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\bbooster\s+(?:display(?:\s+box)?|box\s+display)\b", "Booster Box", t, flags=re.IGNORECASE)
    t = re.sub(r"\bdisney(?:'s)?\s+(?=lorcana\b)|\bmicrosoft\s+(?=xbox\b)", "", t, flags=re.IGNORECASE)
    return re.sub(r"\bwestern\s+digital\b", "WD", t, flags=re.IGNORECASE)


def _storage(title: str) -> set[str]:
    return {f"{float(n):g}{unit.lower()}" for n, unit in _STORAGE_RE.findall(title or "")}


# "Elite Trainer Box - INVITE ONLY": how it is sold, not what it is. No sale on eBay has those words, so none was ever found
_BY_INVITE_RE = re.compile(r"[\s\-–—|:,(\[]{1,6}(?:by\s{1,3})?invit(?:e|ation)s?[\s-]{1,3}only[\s)\]!.]{0,6}$", re.IGNORECASE)


def plain_title(title: str) -> str:
    """The title without trade marks, a leading "1 ×" and, for a boxed product, its pack count: "Booster Box (36x Packs)" is one
    box, not 36 things."""
    if re.match(r"\W*shark\b", title or "", re.IGNORECASE):
        title = _THE_DUPE_RE.sub("", title)
    title = _BY_INVITE_RE.sub("", title or "")
    return without_pack_count(card_games.plain(without_box_count(just_one(re.sub(r"[®™©]", " ", title)))))


def set_code(title: str) -> str:
    """"op09" from "OP-09": when both shops give one, they must agree."""
    m = _SET_CODE_RE.search(title or "")
    return re.sub(r"[^a-z0-9]", "", m.group(0).lower()) if m else ""


def not_comparable(title: str) -> bool:
    """A case, a mystery lot, damaged stock and the like: never the same thing as the product it names."""
    return bool(_NOT_COMPARABLE_RE.search(_SET_NAME_RE.sub(" ", title) if is_lego_set(title) else title))


def _with_edition(key: str, edition: str) -> str:
    """120 letters at most, and what is cut off is never the edition."""
    return f"{key[:119 - len(edition)]} {edition}" if edition else key[:120]


def product_key(title: str, url: str = "") -> str:
    """The product's key, or "" when the title does not pin down one product."""
    if is_worn(title):
        return "" if streetwear.not_the_thing(title) or is_second_hand(title) else streetwear.key(title)[:120]
    edition = edition_guard.key_words(title)  # "signed:hand", "ml:100": two editions never share a key
    title = _one_spelling(plain_title(title)[:300])
    if len(title) < 6 or not_comparable(edition_guard.one_thing(title)) or is_multi(title) or is_second_hand(title) or is_single_card(title):
        return ""
    if is_lego_set(title):
        number = "" if _NOT_THE_SET_RE.search(title) or is_accessory(title) else number_in_post(f"Title: {title}", [url] if url else [])
        return f"lego:{number}" if number else ""
    models = [m for m in model_numbers(title) if not _SHARED_RE.fullmatch(m)]
    if models and not _CARD_PRODUCT_RE.search(title) and not _GAME_RE.search(title):
        if _PART_RE.search(norm(title)) or re.search(r"\b(?:for|fits|compatible)\b", title, re.IGNORECASE):
            return ""
        # "Dual Zone" says no more than AF300 does, and not every shop writes it. A gift set, a part or a refurbished one has the same number
        edition = " ".join(word for word in edition.split() if not word.startswith("machine:"))
        return _with_edition(" ".join([f"model:{re.sub(r'uk$', '', models[0].replace('-', ''))}", *sorted(_storage(title))]), edition)
    # "with ..." can be what sets a version apart ("with Active Noise Cancellation"), so core() must not cut it here
    title = re.sub(r"\bwith\b", "&", _SET_CODE_RE.sub(" ", title), flags=re.IGNORECASE)
    words = _tokens(norm(core(title))) - _NOISE
    short = _tokens(norm(core(_FAMILY_RE.sub(" ", title)))) - _NOISE  # "Mega Evolution Phantasmal Flames" is Phantasmal Flames
    if short - _GENERIC - {"base", "set"}:  # each family has a "Base Set" of its own
        words = short
    words = box_words(title, words)
    if len(words) < 3 and not (len(words) == 2 and (_CARD_PRODUCT_RE.search(title) or PLAIN_DOORBELL_RE.search(title))):
        return ""
    if not {w for w in words if w not in _GENERIC and len(w) > 1} or len(words) > 14:
        return ""
    return _with_edition(f"name:{' '.join(sorted(words))}", edition)


def _says_the_same(pattern: re.Pattern, title: str, other: str) -> bool:
    a, b = ({w.lower().rstrip("s") for w in pattern.findall(t)} for t in (title, other))
    return a == b


def comparable(title: str, other: str) -> bool:
    """Same key, but is it really the same thing? A different version, language, size or accessory is not.

    It is asked both ways round: either title may be the accessory. When in doubt, no."""
    if is_worn(title) or is_worn(other):
        return streetwear.same(title, other) and streetwear.same(other, title)
    packs, other_packs = set(_PACKS_RE.findall(title or "")), set(_PACKS_RE.findall(other or ""))
    if packs and other_packs and packs != other_packs or other_version(title or "", other or ""):
        return False  # an 18-pack box is not a 36-pack box
    title, other = _one_spelling(plain_title(title)), _one_spelling(plain_title(other))
    if is_lego_set(title) and is_lego_set(other):  # one set number: only something made for the set, or several, can differ
        numbers, other_numbers = set(re.findall(r"\b\d{5}\b", title)), set(re.findall(r"\b\d{5}\b", other))
        return not (_NOT_THE_SET_RE.search(title) or _NOT_THE_SET_RE.search(other) or is_multi(title) != is_multi(other)
                    or (numbers and other_numbers and numbers != other_numbers)) and _says_the_same(_LEGO_EXTRA_RE, title, other)
    family, other_family = ({m.lower() for m in _FAMILY_NAME_RE.findall(t)} for t in (title, other))
    if family and other_family and not family & other_family:
        return False
    title, other = _FAMILY_RE.sub(" ", title), _FAMILY_RE.sub(" ", other)  # only some shops write "Scarlet & Violet 8 -"
    a, b = set_code(title), set_code(other)
    if (a and b and a != b) or _storage(title) != _storage(other):
        return False
    if not _says_the_same(_ADDON_RE, title, other) or not _says_the_same(_LONE_LETTER_RE, title, other):
        return False
    return not kind_conflict(title, other) and not adds_something(other, title)
