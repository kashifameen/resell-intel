"""What a post says about its product outside the title: "Size: 50ml", "Format: Paperback", "Tester, plain white box", "/paperback/" in the link.

In the resell lanes that one word is the price, and the sold prices are looked for with the title alone (services/edition_guard.py). So it is
put behind the title. Where it contradicts the title ("100ml", and "Size: 50ml") nobody knows what is sold, and no price is right.
"""

from __future__ import annotations

import re
from typing import Iterable

from app.services import card_games
from app.services.card_box import is_card_product
from app.services.edition_guard import _PLATFORMS, _plain, _size, _sizes_ml, lanes_of, read
from app.services.lanes import BOOK, FRAGRANCE, GAME, JELLYCAT, POPMART, VINYL, other_goods
from app.services.monitor_embed import _TITLE_RE, first_shop_url


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{words})(?!\w)")


# "**Size**: 50ml", and what stands on the lines below it when a monitor lists several
_FIELD_RE = re.compile(r"^[^\w\n]*(?:product\s+)?(sizes?|variants?|variations?|options?|types?|format|binding|styles?|editions?|version|platform|console)\b[*_ ]*:[*_ ]*"
                       r"(.+(?:\n(?![^\n:]{1,40}:|\[embed).+)*)", re.IGNORECASE | re.MULTILINE)
_EMBED_RE = re.compile(r"^\[Embed \d+\]$", re.MULTILINE)
_ABOUT_RE = re.compile(r"^\s*Description:\s*(.+(?:\n(?![^\n:]{1,40}:|\[Embed).+)*)", re.IGNORECASE | re.MULTILINE)
_BINDINGS = (("Hardback", _rx(r"hard\s?-?\s?(?:back|cover)")), ("Paperback", _rx(r"paper\s?-?\s?back|mass\s+market")))
_FORMATS = (("CD", _rx(r"cds?|compact\s+discs?")), ("Vinyl LP", _rx(r"vinyl|(?:\d\s?x?\s?)?lps?")), ("Cassette", _rx(r"cassettes?")), ("Blu-ray", _rx(r"dvds?|blu\s?-?\s?ray|4k")))
_FORMS = (("Figure", _rx(r"figures?|figurines?")), ("Plush", _rx(r"plush|vinyl\s+face|pendants?|key\s?chains?")))
_HOW_MANY = (("Single Box", _rx(r"single(?:\s+(?:blind\s+)?box)?|(?:1|one)\s+(?:blind\s+)?box|random")), ("Whole Set", _rx(
    r"(?:whole|full|complete)\s+set|set\s+of\s+\d+|(?:whole|full|sealed)\s+(?:case|box|display)")))
_JELLY_SIZES = tuple((name.title(), _rx(words)) for name, words in (("really big", r"really\s+big"), ("huge", "huge"), ("large", "large"), ("medium", "medium"), ("small", "small"), ("tiny", "tiny")))
_TESTER_RE = _rx(r"(?<!free )(?<!with )(?<!with a )(?<!plus )(?<!and )testers?(?!\s+included)|unboxed|(?:no|without(?:\s+an?|\s+the)?)\s+(?:cap|lid|box)|plain\s+(?:white\s+)?box|white\s+box")
_REFILL_RE, _GIFT_SET_RE = _rx(r"refills?"), _rx(r"gift\s?-?\s?sets?|coffret")
_NO_DISC_RE = _rx(r"code\s+in\s+(?:an?\s+|the\s+)?box|no\s+(?:physical\s+)?(?:game\s+)?(?:disc|cartridge)|download\s+code\s+only")
_CODE_RE, _KEY_CARD_RE = _rx(r"(?:download|digital)(?:\s+(?:code|download|edition|copy))?"), _rx(r"game\s?-?\s?key\s?-?\s?cards?")
_PACK_RE, _BOX_RE = re.compile(r"^\W*(?:single\s+|1\s?x?\s+)?(?:[a-z]+\s+){0,2}packs?\W*$"), _rx(r"box(?:es)?|cases?|display")
_CM_RE = re.compile(r"^\W*(\d{1,3}(?:\.\d)?)\s?cm\W*$")
_ANOTHER_ONE_RE = re.compile(r"\b(?:also|other|available\s+(?:in|as)|both|or)\b")  # "Also available in paperback" is not this one


def _in_link(title: str, url: str) -> str:
    """The part of the link that names the product, as words; not a section of the shop ("/jellycat-small-gifts/p12345")."""
    path = re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url or "")).lower()
    words = set(re.findall(r"[a-z]{4,}", _plain(title))) - {"jellycat", "mart", "warhammer", "parfum"}
    parts = (re.sub(r"[-_+.]|%20", " ", part) for part in reversed(path.split("/")) if part)
    return next((part for part in parts if len(words & set(part.split())) >= min(2, len(words)) > 0), "")


def _told(facts: Iterable[tuple[str, re.Pattern]], *sources: str) -> set[str]:
    """What the first of these places that says anything says."""
    facts = tuple(facts)
    return next((found for text in sources if (found := {name for name, rx in facts if rx.search(text)})), set())


def full_title(title: str, text: str, url: str = "") -> str:
    """The title with what the post says elsewhere behind it, or "" when the post contradicts itself."""
    title = title or ""
    if not title:
        return ""
    url = url or first_shop_url(text)
    text = next((part for part in _EMBED_RE.split(text or "") if _TITLE_RE.search(part)), text or "")[:4000]  # not what a second product's embed says
    fields = [(label.lower(), _plain(value)) for label, value in _FIELD_RE.findall(text)]
    said = " | ".join(value for label, value in fields if label not in ("platform", "console"))
    about = " ".join(_plain(part) for part in _ABOUT_RE.findall(text))
    link, which, own = _in_link(title, url), lanes_of(title), _plain(title)
    more: list[str] = []

    def agrees(told: set[str], mine: set[str]) -> bool:
        """False when the two differ. One value that the title leaves out is added to it; several are the shop's whole choice."""
        if len(told) == 1 and not mine:
            more.extend(told)
        return not (len(told) == 1 and mine and not told & mine)

    if (is_card_product(title) or card_games.is_card_game(title)) and _BOX_RE.search(own) and "pack" not in own and any(_PACK_RE.search(value) for _, value in fields):
        return ""  # "Hobby Box", and "Variant: Hobby Pack"
    if other_goods(title):
        return title
    if not agrees(_told(_BINDINGS, said, "paperback" if "/paperback/" in url.lower() else "hardback" if "/hardback/" in url.lower() else link,
                        about if BOOK in which and not _ANOTHER_ONE_RE.search(about) else ""), _told(_BINDINGS, own)):
        return ""
    if BOOK in which and re.search(r"\bsigned\b", own) and "bookplate" not in own and re.search(r"\bbook\s?plate", f"{said} {about}"):
        more.append("Bookplate")
    if FRAGRANCE in which:
        sizes = {f[3:] for f in read(title, which).said if f.startswith("ml:")}
        told = next((found for place in (said, link) if (found := {str(n) for n in _sizes_ml(place)})), set())
        if len(told) == 1 and sizes and not told & sizes:
            return ""
        if len(told) == 1 and not sizes:
            more.append(f"{told.pop()}ml")
        for name, rx, places in (("Tester", _TESTER_RE, f"{said} | {about} | {link}"), ("Refill", _REFILL_RE, f"{said} | {link}"), ("Gift Set", _GIFT_SET_RE, f"{said} | {link}")):
            if rx.search(places) and not rx.search(own):
                more.append(name)
    if not which & {GAME, BOOK, POPMART, FRAGRANCE, JELLYCAT} and not agrees(_told(_FORMATS, " | ".join(
            value for label, value in fields if label == "format" or VINYL in which), link if VINYL in which else ""), _told(_FORMATS, own)):
        return ""
    if platforms := {name for label, value in fields if label in ("platform", "console") for name in _platforms(value)}:
        if not agrees(platforms, _platforms(own)):
            return ""
    if GAME in which:
        if _KEY_CARD_RE.search(f"{said} | {about} | {link}") and not _KEY_CARD_RE.search(own):
            more.append("Game-Key Card")
        elif (_NO_DISC_RE.search(f"{said} | {about} | {link}") or _CODE_RE.search(said)) and not re.search(r"\b(?:code|download|digital)\b", own):
            more.append("Code in Box")
    if POPMART in which:
        e = read(title, which)
        if not agrees(_told(_HOW_MANY, said), {"Whole Set"} & {f.title() for f in e.said} | ({"Single Box"} if "one box" in e.said else set())):
            return ""
        if not e.said & {"one box", "whole set"} and not {"Single Box", "Whole Set"} & set(more) and re.search(r"\bblind\s+box\b", said):
            more.append("Blind Box")
        if not agrees(_told(_FORMS, said, link), {f.title() for f in e.of("form")}):
            return ""
    if JELLYCAT in which and not agrees(_told(_JELLY_SIZES, said, link), {_size(read(title, which)).title()} - {""}):
        return ""
    if not which and not re.search(r"\d\s?cm\b", own) and (cm := {m[1] for label, value in fields if label == "size" and (m := _CM_RE.search(value))}) and len(cm) == 1:
        more.append(f"{cm.pop()}cm")  # a casserole of 18cm or 28cm
    return " ".join([title, *dict.fromkeys(more)])


def told_title(text: str) -> str:
    """``full_title`` of a whole post. "" when it has no title, or contradicts it."""
    found = _TITLE_RE.search(text or "")
    return full_title(found.group(1).strip(), text) if found else ""


def _platforms(text: str) -> set[str]:
    """The consoles a text names, as a title writes them."""
    found = set()
    for name, rx in _PLATFORMS:
        if name in ("ps5", "ps4", "switch 2", "switch", "xbox") and rx.search(text):
            text = rx.sub(" ", text)
            found.add({"ps5": "PS5", "ps4": "PS4", "switch 2": "Switch 2", "switch": "Nintendo Switch", "xbox": "Xbox"}[name])
    return found
