"""Is this eBay sale the same product as the post? Plain rules, no AI; unsure always means no.

Tuned on 109 real eBay UK titles from the 21 Dec tool comparison (tests/test_same_item.py keeps them). A sale that is
wrongly left out only costs a data point; one wrongly kept sets a wrong price, so every rule leans towards leaving out.
"""

from __future__ import annotations

import re
from collections import Counter
from statistics import median
from typing import Sequence

from app.schemas import SoldCompItem
from app.services.card_box import KIND_WORDS, box_search, kind_of_box, one_spelling, other_box, without_box_count, years
from app.services import card_games
from app.services.model_check import mentions, model_numbers
from app.services.monitor_embed import fold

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
              "noise", "cancelling", "canceling", "cancellation", "rechargeable", "portable", "playset", "collectible", "home"}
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
    r"console|controller|dualsense|headset|steelbook|arabic|completed|1tb|"
    r"promos?|singles?|pick\s+from|choose|select|cleaning)\b")
_LETTER_RE = re.compile(r"\b((?:[a-z]+\d+|\d+[a-z]+))\s+([xsez])\b")
_STATE_RE = re.compile(r"\b(?:used|opened|open\s+box|damaged|dented|refurb\w*|not\s+working|faulty|built|displayed|ding|dinged)\b")
_USED_COND = re.compile(r"used|pre-?owned|opened|open\s+box|refurb|parts|not\s+working|\(other|best\s+offer", re.IGNORECASE)
# ("LEGO 76294 X-Men" and "Shaver X9001" are no multipacks)
_MULTI_RE = re.compile(r"\b\d{1,3}\s*x\b|\b\d{1,3}\s*×|×\s*\d{1,3}\b|\bx\s*\d{1,3}\b|\b(?:pack|set|box|bundle|lot|case)\s+of\s+\d+|\b\d+\s*-?\s*(?:pack|pk|boxes|bundles|sets|units)\b(?!s)"
                       r"|\b(?:[2-9]|\d\d)\s*-?\s*box\b|\b(?:two|three|four|twin\s+pack|double\s+pack|triple\s+pack|pair\s+of)\b", re.IGNORECASE)
# With the same model number these only describe it; without one they are different products
_TIERS = {"pro", "max", "plus", "ultra", "lite", "digital", "mini"}
# Sold for a product under its model number: a part, not the product
_PART_RE = re.compile(r"\b(?:hoses?|batter(?:y|ies)|filters?|brush(?:es)?|rollers?|(?:shaver|shaving|toothbrush|brush)?\s*heads?|blades?|foils?|"
                      r"cutters?|(?:ear\s*)?pads?|remotes?|lids?|jugs?|belts?|motors?|wands?|nozzles?|parts?|attachments?|tools?|bags?|hinges?|"
                      r"screens?|keycaps?|feet|receivers?|dongles?|bod(?:y|ies)|bare\s+unit)\b")
_JUST_ONE_RE = re.compile(r"^\W*1\s*[x×]\s+(?=\w)", re.IGNORECASE)  # "1 × 2026 Topps Chrome ...": one of it
_COUNTED = {"pack", "booster", "card", "pc", "pcs", "piece", "box", "x", "day", "year", "month", "hour"}


def just_one(title: str) -> str:
    """A title without the "1 ×" some shops and sellers start it with."""
    return _JUST_ONE_RE.sub("", title or "")


def _plain(text: str) -> str:
    """Lower case, no trade marks ("PlayStation®5"), and one spelling for sizes ("1 TB") and Grand Theft Auto."""
    t = without_box_count(just_one(re.sub(r"[®™©]", " ", fold(text).lower()))).replace("’", "'")
    t = one_spelling(t)
    t = re.sub(r"\b(\d+)\s+(tb|gb)\b", r"\1\2", t)
    return re.sub(r"\b(?:grand\s+theft\s+auto|gta)\s*(?:6|vi)\b", "gta vi", t)


def norm(text: str) -> str:
    t = _plain(text)
    t = re.sub(r"(?<!replacement )\b(?:magsafe |wireless |lightning |usb.?c )*charging case\b(?!\s+(?:only|cover|for))", " ", t)
    t = re.sub(r"\bplay\s?station\b", "ps", t)
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b(?=\s*gen)", r"\1", t)
    t = re.sub(r"\b(switch|airpods?|ps|iphone|ipad)(\d)\b", r"\1 \2", t)
    t = card_games.one_name(re.sub(r"\bpromo(?:tional)?\s+cards?\b", " ", t))
    return t.replace("limited edition", " ") if "lego" in t else t


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _tokens(text: str) -> frozenset[str]:
    return frozenset(_stem(w) for w in title_tokens(text))


_PLATFORM = r"(?:ps\s?[345]|ps|play\s?station(?:\s?[345])?|xbox(?:\s+(?:one|series\s+[xs]))?|(?:nintendo\s+)?switch(?:\s+2)?|pc|mac|mobile)"
_PLATFORMS_RE = re.compile(rf"\b{_PLATFORM}(?:\s*(?:,|&|/|and)\s*{_PLATFORM})+\b", re.IGNORECASE)


# How deal sites and shops end a title: where to collect it, who may buy it, how many are left, the price again
_SHOP_TALK_RE = re.compile(
    r"\(\s*\+[^()]*\)|\([^()]*\b(?:members?|rewards?|customers?|accounts?)\b[^()]*\)|\bee\s+one\s+(?:rewards?|members?|customers?|up)\b.*$"
    r"|\bsold\s+by\b.*$|(?:\bw/|\busing\s+|\buse\s+)code\b.*$|\+\s*£\s*\d[\d.]*\s+(?:voucher|gift\s*card|cashback|credit)\b.*$"
    r"|\b(?:in-?\s?store|(?:free\s+)?(?:c\s?&\s?c|click\s*(?:&|and|\+)\s*collect))\b(?:\s+only\b)?"
    r"|\b(?:very\s+)?limited\s+stock\b(?:\s+available\b)?|\bpegi\s+\d+\b"
    r"|\b(?:one|two|max(?:imum)?\s+\d|limit(?:ed\s+to)?\s+\d|\d)\s+per\s+(?:person|customer|household)\b"
    r"|\bnow\s+(?:£\s*\d[\d.,]*|\d+\.\d\d)!*|£\s*\d[\d.,]*", re.IGNORECASE)
_CODE = r"(?:fb|op|st|eb|prb|bt)"  # "FB14": a card set's code
_SET_NUMBER_RE = re.compile(r"\b\d{4,6}\b")
# In a LEGO title these describe the set ("Nintendo Display Model Kit"); its number says which one it is
_LEGO_DESCRIBES = {"display", "mini", "half", "jumbo", "pro", "max", "plus", "ultra", "lite", "digital"}


def _set_number(title: str) -> str:
    """The LEGO set's number: five digits, before a shop's own six-digit code ("LEGO Marvel 76294 X-Men - 244502")."""
    numbers = _SET_NUMBER_RE.findall(title)
    return next((n for n in numbers if len(n) == 5), max(numbers, key=len, default=""))


def core(title: str) -> str:
    """A shop's title without what sellers leave out: "with 2 cars & storage", lists of platforms, "2-in-1", part codes.

    Leaving out an extra that comes with it can only make our price lower, never higher."""
    title = title or ""
    clean = " ".join(_SHOP_TALK_RE.sub(" ", title).split()).strip(" -–|/!+")
    title = clean if name_length(clean) >= 3 else title
    t = re.sub(r"[®™©]", " ", title)
    t = re.sub(rf"\bfor\s+(?={_PLATFORM}\s*,)", " ", t, flags=re.IGNORECASE)
    t = _PLATFORMS_RE.sub(" ", t)
    t = re.sub(r"(?<=\w)\s+with\s+.*$", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b\d-in-\d\b", " ", t, flags=re.IGNORECASE)
    if "lego" not in t.lower():
        t = re.sub(r"\b(?=\w*\d{5})\w{6,}\b", " ", t)
    if re.search(r"\bpok[eé]mon\b", t, re.IGNORECASE):  # "Scarlet & Violet 8.5: Prismatic Evolutions": sellers leave the 8.5 out
        t = re.sub(r"\b\d{1,2}\.5\b(?!\s*-?\s*(?:inch|in|cm|mm|[\"”]))", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d{1,2})\b(?=.*\bfb-?0?\1\b)", " ", t, flags=re.IGNORECASE)  # "Fusion World 14 ... FB14" says it twice
    t = " ".join(t.split())
    return t if name_length(t) >= 3 else title


def _models(title: str) -> list[str]:
    return [] if "lego" in (title or "").lower() else model_numbers(title)


def _same_model(title: str, comp_title: str) -> bool:
    """Both give the same model number and the sale is the product itself, not a part for it or a bundle with it."""
    model, a, b = _models(title)[0], norm(title), norm(comp_title)
    if not mentions(model, comp_title) or len([m for m in model_numbers(comp_title) if m != model and m not in a]) >= 2:
        return False  # a list of models is what parts and accessories have
    if _kinds(b) - _kinds(a) - _TIERS or is_multi(a) != is_multi(b):
        return False
    for extra in (_EXTRA_KIND_RE, _PART_RE):
        if set(extra.findall(b)) - set(extra.findall(a)):
            return False
    if re.search(r"\b(?:for|fits?|suits?)\s+(?:the\s+|use\s+with\s+)?\w+", b) and not re.search(r"\bfor\b", a):
        return False
    size = re.compile(r"\b\d+(?:gb|tb)\b")
    if size.findall(a) and size.findall(b) and not set(size.findall(a)) & set(size.findall(b)):
        return False
    want = _tokens(a) - _FILLER - _DESCRIBES
    words = {w for w in want if w.isalpha()}
    return not words or len(words & _tokens(b)) >= max(1, len(words) / 3)


def search_words(title: str, limit: int = 6, by_name: bool = False) -> str:
    """The words that name the product, for a search where every word must be in the listing's title."""
    if not by_name and (models := _models(title)):  # "philips xp9407": the model number names it better than the shop's description
        before = _plain(title).split(models[0])[0]
        words = [w for w in re.findall(r"\b[a-z]{2,}\b", before) if w not in _STOP | _DESCRIBES | _FILLER | _TIERS]
        return " ".join([*words[:1], *models[0].split("-")])
    # "(ST-34)" is the only thing that tells one starter deck from the next
    text = re.sub(rf"\((?!\s*{card_games.IN_BRACKETS}\s*\))[^)]*\)", " ", _plain(core(title)))
    if card_games.is_card_game(text):  # (the code as the shop writes it: eBay reads "OP-18" as two words)
        text = card_games.one_name(re.sub(rf"\b({card_games.CODE})-(\d\d)\b", r"\1_\2", text)).replace("_", " ")
    text = re.sub(r"\bplay\s?station\s?(\d)\b", r"ps\1", text)
    text = re.sub(r"\b\d+\.\d+[a-z]*\b", " ", text)  # "1.9L": searched as "1 9l" it finds nothing
    drop = _STOP | _DESCRIBES | _FILLER | {"limited", "edition"}
    words = [w for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text) if w not in drop and _stem(w) not in drop]
    if "lego" in words:
        if number := _set_number(" ".join(words)):
            return f"lego {number}"
    words = card_games.for_search(list(dict.fromkeys(words)), limit)
    if box := box_search(title, words, by_name=by_name, limit=limit):
        return box
    if len(words) > limit and re.fullmatch(card_games.CODE, words[limit - 1]) and re.fullmatch(r"\d\d", words[limit]):
        words = [*words[:limit - 1], *words[limit + 1:]]  # "PRB-02" is two words here: both or neither
    code = [w for w in words[limit:] if re.fullmatch(rf"{_CODE}\d\d", w)][:1]  # names the set better than the sixth word does
    # a season is one word to us ("s2627"), but sellers write "2026-27" or "2026/27"
    return " ".join(re.sub(r"^s(\d\d)(\d\d)$", r"20\1 \2", w) for w in [*words[:limit - len(code)], *code])


def is_multi(title: str) -> bool:
    return bool(_MULTI_RE.search(title or ""))


def _kinds(text: str) -> set[str]:
    return {_stem(re.sub(r"\s+", " ", w).replace("centre", "center")) for w in _KIND_RE.findall(text)}


def kind_conflict(title: str, other: str) -> bool:
    """One of the two is a different kind of thing: a case of ten, an accessory, a special edition, another version."""
    return bool(_kinds(norm(title)) - _kinds(norm(other))) or adds_something(title, other)


def adds_something(title: str, other: str) -> bool:
    """``other`` says it is something the title does not: a multipack, accessory, variant or other model."""
    a, b = norm(title), norm(other)
    if other_box(title, other) or card_games.other_form(title, other) or _kinds(b) - _kinds(a) or is_multi(a) != is_multi(b):
        return True
    if set(_EXTRA_KIND_RE.findall(b)) - set(_EXTRA_KIND_RE.findall(a)):
        return True
    want, got = _tokens(a), _tokens(b)
    # "V2 X" is not "V2": a lone letter after a model number is part of the name
    if set(_LETTER_RE.findall(a)) ^ set(_LETTER_RE.findall(b)):
        return True
    if " for " not in a:
        for m in re.finditer(r"\bfor\s+(?:the\s+|use\s+with\s+)?([a-z0-9]+)", b):
            if _stem(m.group(1)) in want | {"apple", "nintendo", "lego", "sony", "samsung"}:
                return True  # "... for Nintendo Switch": an accessory or lookalike
    if {t for t in got if re.fullmatch(r"\d{5}", t)} - want and any(re.fullmatch(r"\d{4,5}", t) for t in want):
        return True  # another set or part number
    words = [_stem(w) for w in _TOKEN_RE.findall(b)]
    for i, w in enumerate(words):  # "Switch 2" is not "Switch"; "6 packs" and "unit 1" are fine
        if i and re.fullmatch(r"\d{1,2}", w) and w not in want and words[i - 1] in want - _BENIGN \
                and (i + 1 == len(words) or words[i + 1] not in _COUNTED):
            return True
    return False


def name_length(title: str) -> int:
    """How many words really name the product."""
    return len(_tokens(norm(title)))


def is_same_item(title: str, comp: SoldCompItem) -> bool:
    """A brand-new sale of exactly the post's product, judged on the titles."""
    full, title = title, core(title)
    a, b = norm(title), norm(comp.title)
    if _USED_COND.search(comp.condition or "") or (_STATE_RE.search(b) and not _STATE_RE.search(a)):
        return False
    got = _tokens(b)
    if {"black", "white"} & _tokens(a) and {"black", "white"} & got and not {"black", "white"} & _tokens(a) & got:
        return False  # the white one is not the black one
    if _models(full) and _same_model(full, comp.title):
        return True
    number = _set_number(a) if "lego" in _tokens(a) else ""
    if len(_tokens(a)) < 3 or adds_something(title, comp.title) or (_kinds(a) - (_LEGO_DESCRIBES if number else set())) - _kinds(b):
        return False
    want = _tokens(a) - _FILLER - _DESCRIBES - {"card"}
    if number:
        if number in want:  # the set number is the product; piece counts and ages in the title don't matter
            main = number
            rest = {t for t in want if t.isalpha() and t != "lego"}
            return main in got and (not rest or bool(rest & got))
    boxed = bool(kind_of_box(title))
    if boxed:
        want -= KIND_WORDS  # the kind of box has been compared already, whatever each seller calls it
    if len(want) < 2 or not {t for t in want if any(c.isdigit() for c in t)} <= got:
        return False
    if want <= got or boxed:
        return want <= got  # "Marvel" for "Marvel Studios" is another set: nothing may be missing from a card box's name
    # a long title may have a word that sellers leave out, but not one they swap for another ("Rebirth" for "Remake")
    swapped = {w for w in got - _tokens(a) - _BENIGN - _DESCRIBES if not w.isdigit()}
    return len(want) >= 7 and len(want & got) / len(want) >= 0.85 and not swapped


def agreeing(title: str, comps: Sequence[SoldCompItem]) -> list[SoldCompItem]:
    """The matches that also agree with each other: hidden variants, oddities and odd prices left out."""
    kept = [c for c in comps if is_same_item(title, c)]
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
    return [c for c in kept if middle * 0.6 <= c.price_gbp <= middle * 1.67]
