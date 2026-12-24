"""Which of the resell lanes a product belongs to: Jellycat, Pop Mart, Warhammer, books, vinyl, games, fragrance, beauty tech.

Asked in two places. ``edition_guard`` compares what sets two editions of one lane apart, and ``search_guard`` holds each lane to a few
paid searches. A title says it best. The shop and the channel only help where the title does not (a book is seldom called a book).
"""

from __future__ import annotations

import re
from functools import lru_cache

from app.services.shop_list import host_of

JELLYCAT, POPMART, WARHAMMER, BOOK, VINYL, GAME, FRAGRANCE, BEAUTY_TECH = ALL = (
    "jellycat", "popmart", "warhammer", "book", "vinyl", "game", "fragrance", "beauty_tech")
NAMES = {JELLYCAT: "Jellycat", POPMART: "Pop Mart", WARHAMMER: "Warhammer", BOOK: "Books", VINYL: "Vinyl", GAME: "Games",
         FRAGRANCE: "Fragrance", BEAUTY_TECH: "Shark, Ninja, Dyson, Oral-B"}


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.IGNORECASE)


_TITLE = {
    JELLYCAT: _rx(r"jelly\s?cat"),
    POPMART: _rx(r"pop\s?mart|labubu|zimomo|skull\s?panda|hirono|cry\s?baby|dimoo|(?:mega\s+)?(?:space\s+)?molly|hacipupu|pucky|"
                 r"twinkle\s+twinkle|peach\s+riot|the\s+monsters"),
    WARHAMMER: _rx(r"war\s?hammer|games\s+workshop|black\s+library|horus\s+heresy|age\s+of\s+sigmar|kill\s?team|combat\s+patrol|adeptus|"
                   r"astartes|battle\s?force|necromunda|blood\s+bowl|imperial\s+knights?|40k|40,000"),
    BOOK: _rx(r"hard\s?(?:back|cover)|paper\s?back|(?:sprayed|sten?cil+ed|painted|gilt)\s+edges?|folio\s+society|fairy\s?loot|illumicrate|"
              r"owl\s?crate|goldsboro|broken\s+binding|slip\s?cased?|1st/1st|book\s?plate|leather\s?bound|minalima|novel|"
              r"first\s+(?:edition|printing)"),
    VINYL: _rx(r"vinyl|\d?\s?x?\s?lps?|picture\s+disc|zoetrope"),
    GAME: _rx(r"ps\s?[1-5]|play\s?station(?:\s?\d)?|xbox|(?:nintendo\s+)?switch(?:\s?2)?|3ds|wii(?:\s?u)?"),
    FRAGRANCE: _rx(r"eau\s+de\s+(?:parfum|toilette|cologne)|ed[tpc]|parfum|perfume|cologne|after\s?shave|fragrance"),
    BEAUTY_TECH: _rx(r"dyson|shark|ninja|oral[\s-]?b|ghd"),
}
_TOY_VINYL_RE = _rx(r"vinyl\s+(?:plush|face|figures?|dolls?|toys?|pendants?)|funko|flooring|wallpaper|sticker")
# Things of another kind that carry a lane's word
_NOT_A_LANE_RE = _rx(r"lego|ninjago|pok[eé]mon|tcg|funko|topps|panini|playmobil|monopoly|jigsaw|puzzle")
_GAME_TOO_RE = _rx(r"ps\s?[45]|play\s?station|xbox|nintendo|switch(?:\s?2)?|pc")
_APPLIANCE_RE = _rx(r"dyson|oral[\s-]?b|ghd|(?:shark|ninja)\b(?=.*\b(?:vacuum|hoover|hair|dryer|styler|flexstyle|speedstyle|cryoglow|mask|fan|"
                    r"mop|cordless|blender|creami|slushi|swirl|fryer|grill|coffee|luxe|pan|pot|cooker|processor|bbq|oven|chillpill|"
                    r"[a-z]{2}\d{3}\w*))")

_SHOPS = {"jellycat.com": JELLYCAT, "popmart.com": POPMART, "warhammer.com": WARHAMMER, "blacklibrary.com": WARHAMMER,
          "elementgames.co.uk": WARHAMMER, "waylandgames.co.uk": WARHAMMER, "waterstones.com": BOOK, "goldsborobooks.com": BOOK,
          "thebrokenbinding.co.uk": BOOK, "illumicrate.com": BOOK, "fairyloot.com": BOOK, "foliosociety.com": BOOK,
          "bloodrecords.co.uk": VINYL, "theperfumeshop.com": FRAGRANCE, "thefragranceshop.co.uk": FRAGRANCE}


@lru_cache(8192)
def lanes(title: str) -> frozenset[str]:
    """The lanes a title names by itself. Usually none or one."""
    text = (title or "").replace("’", "'")
    if _NOT_A_LANE_RE.search(text):
        return frozenset()
    found = {lane for lane, words in _TITLE.items() if words.search(text)}
    if VINYL in found and (POPMART in found or _TOY_VINYL_RE.search(text)):
        found.discard(VINYL)
    if WARHAMMER in found and _GAME_TOO_RE.search(text):
        found.discard(WARHAMMER)  # a video game of it
    if GAME in found:
        found.discard(BOOK)
    if BEAUTY_TECH in found and not _APPLIANCE_RE.search(text):
        found.discard(BEAUTY_TECH)
    if JELLYCAT in found or POPMART in found:
        found &= {JELLYCAT, POPMART}
    return frozenset(found)


def lane_of(title: str, url: str = "") -> str:
    """The one lane a post belongs to, or "". The shop decides where the title names none."""
    named = lanes(title)
    for lane in ALL:
        if lane in named:
            return lane
    if _NOT_A_LANE_RE.search(title or ""):
        return ""
    host = host_of(url)
    return next((lane for shop, lane in _SHOPS.items() if host == shop or host.endswith("." + shop)), "")
