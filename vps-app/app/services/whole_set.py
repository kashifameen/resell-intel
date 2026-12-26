"""Does a title with a LEGO set's number mean the whole set, or one of its figures, a bag, or what is left of it?

Sellers put the number of the set on its parts too: "LEGO 77037 Aloy minifigure" is one figure out of it, and "LEGO 75355 X-Wing with Luke
Skywalker Minifigure" the whole ship. What a title says for certain decides ("minifigures not included", "1,949 pieces"). Where it only names
a figure, the set's own name and the price do: one figure costs far less than the set it comes from.
"""

from __future__ import annotations

import re
from functools import lru_cache

_FIG = r"(?:mini[\s-]?)?fig(?:ure)?s?"
_PART_RE = re.compile("|".join((
    rf"\b(?:no|without|minus|missing|lacks?|lacking|exclud\w*|not\s+including|does(?:n[’']?t|\s+not)\s+(?:include|come\s+with))\s+(?:the\s+|any\s+|all\s+)?(?:{_FIG}|box|instructions|pieces|parts|bricks)\b",
    r"\bmissing\s+(?:a\s+few|some|\d+)\s+(?:pieces?|parts?|bricks?)\b",
    rf"\b{_FIG}\b[^,;|£\d]{{0,12}}\b(?:not\s+incl\w*|removed|excluded|missing|sold\s+separately)\b",
    rf"\b(?:{_FIG}|bags?|box|instructions|build|parts?|pieces)\s+only\b(?!\s*£?\d)",
    r"(?<!gift\s)\bbags?\s+(?:no\.?\s*|number\s*|#\s*)?\d{1,2}\b", r"\bincomplete\b",
    r"\b(?:split|taken|removed|out)\s+(?:from|of)\s+(?:the\s+|a\s+)?(?:lego\s+)?set\b", r"\bfrom\s+(?:the\s+)?(?:lego\s+)?set\b", rf"\b{_FIG}\s+from\b",
)), re.IGNORECASE)
# "Sawtooth only", "part 2", "minus Rex", but not "£20 Clubcard only", "(selected accounts only)", "online only" or "minus an extra 10% with code"
_ONLY_RE = re.compile(r"(?P<what>[\w'’&-]+)\s+only(?=\s*(?:$|[,;|()\[\].–—-]))", re.IGNORECASE)
_MONEY = r"(?:£?\d[\d.]*\s?%?|(?:discount|code|voucher|coupon|cash\s?back|points|delivery|postage|shipping|p&p|gift\s?card|quidco|top\s?cashback|blc|nectar|clubcard|vat|tax|prime|member(?:ship)?)s?\b)"
_PIECE_RE = re.compile(rf"\b(?:part|section)\s+\d{{1,2}}\b|\b(?:minus|without|missing)\b(?!\s*$|\s*(?:(?:an?|the|your|any|extra|further|additional|student|nhs|staff|blue|light|card|free)\s+){{0,4}}{_MONEY})", re.IGNORECASE)
_LESS_RE = re.compile(r"\b(?:without|no|missing|minus|exclud\w*|excl|lacks?|lacking|not\s+including|less(?!\s+than))\b[\s.:]*(?:(?:the|any|both|a|an)\s+)?(?P<what>[\w'’-]+)", re.IGNORECASE)
# Who may buy it, where and how long. Written without the apostrophe
_NO_PART = frozenset("""online store stores instore in-store member members insider insiders today collection collect app prime uk delivery weekend week day days hour hours month price now for set vip
student students staff nhs blc customer customers clubcard nectar card cardholders account accounts selected subscribers new sealed code codes voucher adults adult limited orders order pickup click c&c cc
branch branches friday monday tuesday wednesday thursday saturday sunday website web time stock left mainland gb england scotland wales ireland london pre-order preorder display household person shop
argos tesco smyths amazon asda sainsburys morrisons costco very zavvi lego lewis currys b&m bm entertainer hamleys bargains tiktok ebay john spencer m&s boots next wilko matalan game smiths whsmith
waterstones ikea lidl aldi coop co-op debenhams fenwick selfridges harrods hmv dunelm studio freemans littlewoods wickes range fraser bargainmax toytown jarrold hobbycraft halfords iceland poundland""".split())
_FIGURE_RE = re.compile(rf"\b{_FIG}\b", re.IGNORECASE)
_WHOLE_RE = re.compile(rf"\b\d[\d,]+\s*-?\s*(?:pcs|pieces?|pc|bricks)\b|\b(?:building|construction|play\s?set|buildable|kit)\b|(?:\b(?:with|incl\w*|inc|featur\w*|feat|ft)\b\.?|\bw/)\s*(?:[\w'’.&-]+\s+){{0,6}}?{_FIG}\b|\b{_FIG}\s+(?:is\s+|are\s+)?included\b", re.IGNORECASE)
_COUNTED_RE = re.compile(rf"\b(?:\d{{1,2}}|one|two|three|four|five|six|seven|eight|nine|ten)\s*x?\s*(?:lego\s+)?{_FIG}\b", re.IGNORECASE)
_SMALL_WORDS = frozenset("lego the and with from for set of in on at a an vs to".split())
FIGURE_SHARE, FIGURE_COSTS = 0.4, 60.0  # a figure asks for less than so much of its set's retail price, and less than so many pounds
# How it is sold or what lies beside it. "Box" and "stand" are also what somebody sells for the set, so nothing else of that kind goes
_BESIDE_RE = re.compile(r"\b(?:brand\s+)?new\s+(?:&\s+|and\s+)?(?:sealed\s+)?in\s+(?:its\s+|original\s+)*box\b|\b(?:factory\s+)?sealed\s+(?:in\s+)?(?:its\s+|original\s+)*box\b"
                        r"|(?:\b(?:with|incl\w*|inc|and|plus)\b\.?|\bw/|[&+])\s*(?:an?\s+|its\s+|the\s+)?(?:display\s+|information\s+|info\s+)?(?:stand|plaque|light\s?brick|name\s?plate|sticker\s+sheet)\b"
                        r"|[+|&,–-]?\s*\b(?:(?:with|and|plus)\s+)?(?:a\s+)?free\s+(?:lego\s+)?(?:gift|\d{5}|gwp)\b.*$", re.IGNORECASE)
_AGE_BOX_RE = re.compile(r"(\b\d{1,2}\+|\bpcs|\bpieces)\s*box\b", re.IGNORECASE)


@lru_cache(maxsize=8192)
def without_the_rest(title: str) -> str:
    """The title without "Brand New in Box", "with display stand" and "+ free gift": words that make it look like something for the set."""
    return re.sub(r"\s+", " ", _AGE_BOX_RE.sub(r"\1", _BESIDE_RE.sub(" ", title))).strip()


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _SMALL_WORDS}


def _besides_the_figure(title: str) -> str:
    """The title without the name of the figure: "Aloy & Varl minifigures" are two of the words of set 77037, and no set."""
    out, end = [], 0
    for m in _FIGURE_RE.finditer(title):
        before = re.split(r"[,;|()–—]", title[end:m.start()])
        words, left = before[-1].split(), 2
        while words and (left or m[0].lower().endswith("s") and words[-1] in ("&", "and", "+")):
            if words.pop() in ("&", "and", "+"):
                if not m[0].lower().endswith("s"):
                    break
                left = 2
            else:
                left -= 1
        out += [*before[:-1], " ".join(words)]
        end = m.end()
    return " ".join([*out, title[end:]])


def _names_a_piece(title: str, named: set[str], share: float) -> bool:
    """It says that only one thing of it is sold. ``named``: the words of the set's own name and of its figures. "Robot only" may be one of its
    things and "Leicester only" is a town, so for any other word the price decides, as for a figure. After a price or in brackets, "only" is about who
    gets it or where: "£20 instore - Leicester only"."""
    if _PIECE_RE.search(title):
        return True
    for m in _ONLY_RE.finditer(title):
        what, before = re.sub(r"['’]", "", m["what"].lower()), title[:m.start()]
        if what not in _NO_PART and (_words(what) & named or share < FIGURE_SHARE and not re.search(r"\d%|£\s?\d", before) and before.count("(") == before.count(")")
                                     and not re.search(r"\d", what)):
            return True
    return False


def _besides_its_name(title: str, name: str) -> str:
    """"Train with Crane & Truck - Train Crew Minifigure" is no train "with ... minifigure": the "with" stands in the set's name."""
    for word in re.findall(r"[\w'’-]+", name):
        title = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "|", title, count=1, flags=re.IGNORECASE)
    return title


@lru_cache(maxsize=8192)
def is_whole(title: str, name: str, number: str, price: float, rrp: float, figures: tuple[str, ...] = ()) -> bool:
    """``name``: the set's own title. ``price`` 0: not known. ``figures``: the words of its figures' names, where they are known."""
    if _PART_RE.search(title):
        return False
    share, own = price / rrp if price > 0 and rrp > 0 else 1.0, number and _words(name.split(number)[-1]) or _words(name)
    named = {w for w in own | set(figures) if len(w) > 2 and not w.isdigit()}
    if any(_words(m["what"]) & named for m in _LESS_RE.finditer(title)) or share < 0.6 and _names_a_piece(title, named, share):
        return False
    if not _FIGURE_RE.search(title) or _FIGURE_RE.search(name) or _WHOLE_RE.search(_besides_its_name(title, name)):
        return True
    if _COUNTED_RE.search(title) or own and 2 * len(own & _words(_besides_the_figure(title))) >= len(own):
        return share >= FIGURE_SHARE or price >= FIGURE_COSTS
    return price > 0 and share >= 0.5 and price >= 25
