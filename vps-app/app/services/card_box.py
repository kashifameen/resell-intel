"""Sealed boxes of sports and film cards: Topps, Topps Chrome, Panini, Upper Deck and the like.

One release is sold in several kinds of box at very different prices: the Hobby Box of 2026 Topps Chrome Marvel Studios is
£315, its Value Box £35. So the kind of box, the year and the subject must all agree before two titles count as the same
product. When a title leaves the kind out, it is not the same product.

Hobby boxes, Breaker's Delight, jumbo boxes and sealed cases of a new release ("release boxes") are treated like sealed
Pokémon and LEGO, with their own lower minimum ROI, because a dear box makes its money in pounds rather than per cent.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Iterable

from app.services.seller_words import one_spelling as seller_spelling

_BRAND_RE = re.compile(r"\b(?:topps|panini|upper\s+deck|bowman|prizm|donruss|o-pee-chee|fleer|match\s+attax|adrenalyn)\b", re.IGNORECASE)
# The first that fits names the kind of box: "Hobby Box Case" is a case, "Hobby Jumbo Box" a jumbo
_KINDS: tuple[tuple[str, re.Pattern], ...] = tuple((name, re.compile(rf"\b(?:{words})\b", re.IGNORECASE)) for name, words in (
    ("case", r"cases?"),
    ("delight", r"delight"),
    ("fotl", r"fotl|(?:first|1st)\s+off\s+the\s+line"),
    ("super jumbo", r"super\s+jumbo"),
    ("first day", r"(?:first|1st)\s+day(?:\s+issue)?|fdi"),
    ("jumbo", r"jumbo|hta"),
    ("value", r"value|blasters?"),  # Topps UK's Value Box is what sellers call the blaster
    ("mega", r"mega\s+(?:hobby\s+)?box(?:es)?"),
    ("hanger", r"hangers?"),
    ("retail", r"retail|cello|fat\s+packs?"),
    ("hobby", r"hobby"),
))
KIND_WORDS = frozenset({"box", "hobby", "value", "blaster", "breaker", "delight", "jumbo", "hta", "hanger", "mega"})
SEARCH_WORDS = {"case": "case", "delight": "delight", "jumbo": "jumbo", "value": "value box", "mega": "mega box",
                "hanger": "hanger", "hobby": "hobby box"}  # sellers write Breaker's, Breakers and Breaker: only "delight" is sure
_RELEASE_RE = re.compile(
    r"\bhobby\s+(?:[\w']+\s+)?box(?:es)?\b|\bbreaker'?s?\s+delight\b|\bjumbo\s+(?:hobby\s+)?box(?:es)?\b|\bhobby\s+jumbo\b"
    r"|\b(?:sealed|hobby|jumbo|delight|factory|box)\s+case\b|\bhobby\W*(?:pre-?\s?order\W*)?$", re.IGNORECASE)  # (some shops leave "Box" out: "... 2026 - Hobby")
# A share of a box, a card out of one, or what is left of it
_NOT_A_BOX_RE = re.compile(
    r"\bbreaks?\b|\bspots?\b|\bslots?\b|\brandom\b|\bpick\s+your\b|\bpyt\b|\bripped\b|\bempty\b|\bwrappers?\b|\brefractors?\b|\bcase\s+hits?\b"
    r"|#\s?[a-z]*-?\d|(?<![\d/])\d{1,3}\s?/\s?\d{2,4}(?![\d/])|(?<!\d )(?<!\d-)\bpack\b(?!\s+(?:of|per))", re.IGNORECASE)
# Different products under one name: said by one title only, it is another product
_LINES_RE = re.compile(
    r"\b(?:chrome|blackline|selectline|intl|finest|sterling|tribute|heritage|stadium\s+club|merlin|museum|dynasty|inception|optic|mosaic|prizm|archives|definitive|"
    r"pristine|cosmic|sapphire|logofractor|midnight|platinum|lite|high\s+numbers?|holiday|choice|asia|china|japan|update|now|deco|turbo\s+attax|match\s+attax|bowman|"
    r"donruss|obsidian|spectra|immaculate|flawless|national\s+treasures|contenders|black\s+diamond|allure|artifacts|ice|series\s+(?:1|2|one|two))\b",
    re.IGNORECASE)
_SUBJECTS_RE = re.compile(
    r"\b(?:ufc|wwe|nba|nfl|mlb|nhl|mls|ote|overtime|nbl|university|college|g\s+league|euroleague|f1|f2|marvel|studios?|star\s+wars|disney|pixar|baseball|basketball|hockey|football|soccer|tennis|cricket|"
    r"bundesliga|premier\s+league|la\s+liga|ucc|uefa|champions\s+league|world\s+cup|euro|women'?s|stranger\s+things|dc|x-?men|spider-?man|"
    r"deadpool|villains?|mandalorian|andor|galaxy)\b", re.IGNORECASE)
# Names of card lines that mean something else in other titles: Topps Chrome Black, Panini Select, SP Game Used...
_OUR_WORDS = tuple((re.compile(rf"\b{words}\b", re.IGNORECASE), ours) for words, ours in (
    (r"black(?!\s+(?:friday|diamond))", "blackline"), (r"select(?!\s+(?:your|one|a|from))", "selectline"), ("international", "intl"),
    (r"par\s+three", "parthree"), (r"game\s+used", "gameused")))
_SAME_SPORT = {"football", "soccer", "uefa"}  # said for good measure next to "Premier League" or "UCC"
_IMPLIED = tuple((subject, re.compile(rf"\b(?:{words})\b", re.IGNORECASE)) for subject, words in (  # said or not, it is the same box
    ("f1", r"mclaren|ferrari|red\s+bull|mercedes|aston\s+martin|williams|verstappen|hamilton"),
    ("marvel", r"avengers|x-?men|spider-?man|deadpool|wolverine|fantastic\s+four"), ("soccer", r"mls"), ("football", r"nfl")))
_SEASON_RE = re.compile(r"\b(?:20)?([1-4]\d)\s?[/-]\s?(?:20)?([1-4]\d)\b(?![\d/])")
_YEAR_RE = re.compile(r"\b(?:20[1-4]\d|s\d{4})\b")
_COUNT_RE = re.compile(r"[(\[]?\s*\b(\d{1,2})\s*x?\s*-?\s*(?:hobby\s+|jumbo\s+|sealed\s+|value\s+)?box(?:es)?\b\s*[)\]]?", re.IGNORECASE)
_RELEASE_KINDS = {"hobby", "delight", "jumbo", "super jumbo", "first day", "case", "fotl"}  # (a "Hobby Mega Box" is a mega box at a sixth of the price)
NEW_FOR_DAYS, KEPT_SALES = 21, 12  # a deal keeps its newest twelve sales


def is_card_product(title: str) -> bool:
    return bool(_BRAND_RE.search(title or ""))


def kind_of_box(title: str) -> str:
    """"hobby", "value", "delight", "jumbo", "case"... or "" when the title does not say."""
    return next((name for name, words in _KINDS if words.search(title or "")), "") if is_card_product(title) else ""


def is_release_box(title: str) -> bool:
    """A sealed hobby box, Breaker's Delight, jumbo box or case from one of the card makers."""
    title = (title or "").replace("’", "'")
    return bool(kind_of_box(title) in _RELEASE_KINDS and _RELEASE_RE.search(title) and not _not_a_box(title))


def _not_a_box(title: str) -> bool:
    return bool(_NOT_A_BOX_RE.search(one_spelling(title)))  # first the season: "25/26" is not a card numbered 25 of 26


_UD_RE = re.compile(r"\bud\b(?=.*\b(?:hockey|nhl|young\s+guns|series\s+[123]|spx?)\b)", re.IGNORECASE)


def one_spelling(text: str) -> str:
    """A season as one word ("s2526"), and the short names sellers use for Formula 1 and the UEFA competitions."""
    text = _UD_RE.sub("upper deck", text)
    if not is_card_product(text):
        return text
    text = _SEASON_RE.sub(lambda m: f"s{m[1]}{m[2]}" if int(m[2]) == int(m[1]) + 1 else m[0], text)
    for words, ours in _OUR_WORDS:
        text = words.sub(ours, text)
    text = re.sub(r"\bformula\s*(?:1|one)\b", "f1", text, flags=re.IGNORECASE)
    return re.sub(r"\buefa\s+club\s+competitions?\b", "ucc", text, flags=re.IGNORECASE)


def box_search(title: str, words: list[str], *, by_name: bool, limit: int) -> str:
    """The eBay search for a card box, or "" for anything else. Without "hobby box" it finds single cards and cheaper boxes."""
    kind = SEARCH_WORDS.get(kind_of_box(title), "")
    if not kind or _not_a_box(title):
        return ""
    named = [w for w in words if w.removesuffix("s") not in KIND_WORDS | {"case"} and w not in ("breaker's", "breakers'")]
    if by_name:
        named = [w for w in named if not _YEAR_RE.fullmatch(w)][:4]
    # sellers write a season as "2025-26" or "2025/26", which eBay reads as two words
    said = {"blackline": "black", "selectline": "select", "intl": "international", "parthree": "par three", "gameused": "game used"}
    return " ".join([*(said.get(w) or re.sub(r"^s(\d\d)(\d\d)$", r"20\1 \2", w) for w in named[:limit]), kind])


def box_words(title: str, words: set[str]) -> set[str]:
    """The words of a product key, the same however the shop names the kind of box ("Hobby", "Hobby Box", "Blaster")."""
    kind = kind_of_box(title)
    if kind and re.search(r"\bpacks?\b", title, re.IGNORECASE):
        return set()  # one pack or a box of them: shops write both the same way
    return (words - KIND_WORDS - {"card", "trading", "panini"}) | {kind} if kind else words


def without_box_count(title: str) -> str:
    """"Hobby Case (12 Boxes)" is one case, not twelve things."""
    return " ".join(_COUNT_RE.sub(" ", title).split()) if kind_of_box(title) == "case" else title


def years(title: str) -> set[str]:
    return set(_YEAR_RE.findall(one_spelling(title or "").lower()))


def _named(pattern: re.Pattern, text: str) -> set[str]:
    return {re.sub(r"\s+", " ", w.lower()).replace("-", "").replace("'", "").rstrip("s") for w in pattern.findall(text)}


def other_box(title: str, other: str) -> bool:
    """One of the two is a card box and they are not the same one: another kind of box, year, line or subject, or not a box."""
    if not (is_card_product(title) or is_card_product(other)):
        return False
    a, b = (seller_spelling(one_spelling((t or "").replace("’", "'")).lower()) for t in (title, other))
    if not (kind_of_box(a) or kind_of_box(b)):  # neither says which box: one may still be a card out of it
        return not re.search(r"\bpacks?\b", f"{a} {b}") and _not_a_box(a) != _not_a_box(b)
    if kind_of_box(a) != kind_of_box(b) or _not_a_box(a) != _not_a_box(b):
        return True
    if (years(a) and years(b) and years(a) != years(b)) or _named(_LINES_RE, a) != _named(_LINES_RE, b):
        return True
    if re.search(r"\bpacks?\b", a, re.IGNORECASE) and re.search(r"\bpacks?\b", b, re.IGNORECASE) \
            and ("box" in a.lower()) != ("box" in b.lower()):
        return True  # one pack, or a box of twelve of them
    counts, other_counts = _COUNT_RE.findall(a), _COUNT_RE.findall(b)
    if kind_of_box(a) == "case" and counts and other_counts and counts != other_counts:
        return True  # a case of six is not a case of twelve
    mine, theirs = _named(_SUBJECTS_RE, a), _named(_SUBJECTS_RE, b)
    for subject, words in _IMPLIED:
        if words.search(a) and words.search(b):
            mine, theirs = mine - {subject}, theirs - {subject}
    return bool((mine ^ theirs) - (_SAME_SPORT if mine - _SAME_SPORT and theirs - _SAME_SPORT else set()))


def newly_out(title: str, sold_days: Iterable[date | None], today: date) -> bool:
    """A release box whose every known sale is from the last three weeks: it is new, not slow."""
    days = list(sold_days) if is_release_box(title) else []
    since = 3 if len(days) >= KEPT_SALES else NEW_FOR_DAYS  # with a full list there may be older sales that were not kept
    return bool(days) and None not in days and min(days) >= today - timedelta(days=since)


def box_min_roi(runtime: Any, title: str) -> float:
    """The minimum ROI to hold this product to: the user's own, or their lower one for release boxes."""
    usual, for_boxes = runtime.min_roi_pct, getattr(runtime, "min_roi_box_pct", None)
    return min(usual, for_boxes) if for_boxes is not None and usual is not None and is_release_box(title) else usual
