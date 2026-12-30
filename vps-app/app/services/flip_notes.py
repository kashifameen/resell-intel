"""What the members of the flips channels say a product is worth, and why, for its listing.

Someone writes up a release in #online-flips the day before: price, resell, sales volume, risk, returns and "My Thoughts". Such a post offers nothing
to buy yet, so it never becomes a deal, and the listing comes later from another channel with another link. So the write-up is kept when it arrives,
before any filter, and shown on every listing of the same product: the same page, or the same name by the strict test eBay sales have to pass.

It is a member's opinion with its day, and only shown: no price, verdict, alert or search follows from it.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import BlockedPost, FlipNote
from app.schemas import SoldCompItem
from app.services import topps_calendar
from app.services.blocked_log import tidy
from app.services.card_box import is_card_product, kind_of_box, one_spelling
from app.services.channel_picker import channel_tokens
from app.services.card_games import form as card_form, is_card_game
from app.services.one_card import _agree, page_of
from app.services.said_elsewhere import HOBBY_BOX
from app.services.same_item import is_same_item, kind_conflict, names_product, other_version, title_tokens, unexplained
from app.services.scarcity import LONDON
from app.services.shop_list import host_of, is_known_name

logger = logging.getLogger("resell-intel.flip-notes")

KEEP = timedelta(days=60)  # what something resells for two months ago says little about today
CUT_AT = 1500  # blocked_log keeps this much of a post
FOR_ALL = "Said below several products of one post:"
MOST_SHOWN, MOST_WHY, MOST_PAGES = 3, 1400, 8

_EMOJI_RE = re.compile(r"<a?:\w+:\d+>|~~[^~\n]*~~|ℹ\ufe0f?")  # a server's own emoji, what is crossed out, and the one sign that counts as a letter
_LINK_RE = re.compile(r"\[([^\]\n]{0,200})\]\((https?://[^)\s]{1,900})[^)\n]{0,200}\)|(https?://[^\s<>)\]]+)")
_MARKS_RE = re.compile(r"[*_`]+|^\s*(?:>\s*)+|^\s*#{1,3}\s", re.MULTILINE)
_EMBED_RE = re.compile(r"^\[Embed \d+\]$", re.MULTILINE)
_HEADING_RE = re.compile(r"^[^\w*_\[]*(?:\*\*|__).*(?:\*\*|__)[^\w*_\]]*$|^[^\w#]*#{1,3}\s+\S")
_LABELS = (  # what a line may start with. None: it tells nothing about what the product is worth
    ("retail", r"(?:retail|shop|current)?\s*price|retail|rrp|cost"),
    ("resell", r"(?:(?:est(?:imated|\.)?|current|expected|average|avg\.?|potential)\s*)?re-?(?:sell|sale)(?:\s+(?:price|value|range))?(?:\s*\([^)]{1,30}\))?|sells?\s+for|selling\s+for"),
    ("returns", r"refunds?(?:\s+policy)?|returns?(?:\s+policy)?"), ("sales", r"sales(?:\s+volume)?|volume|demand"), ("risk", r"risk(?:\s+(?:rating|level|factor))?"),
    (None, r"release(?:\s+(?:date|time))?|date|time|delivery|dispatch|information|info|links?|raffle|keywords?|purchase\s+limit|limit|recommended\s+[\w ]{3,20}|(?:full\s+)?drop\s?list|"
           r"sizes?|colou?rs?|location|where|sku|style\s+code"))
_REASON_FIELD_RE = re.compile(r"^\W*recommended\s+[\w ]{3,20}:(?:\W+\w+){4}", re.IGNORECASE)  # "Recommended Sizes: 6-9, bigger ones lose money"
_FIELD_RE = tuple((name, re.compile(rf"^\W*(?:{words})\s*(?::|[-–—]\s)[\s:–—-]*(?P<said>.*)$", re.IGNORECASE)) for name, words in _LABELS)
_BOLD_FIELD_RE = re.compile(r"^\W*(?:keywords?|purchase\s+limit)\b", re.IGNORECASE)  # "**Purchase Limit** Last year limit was 1": no colon
_THOUGHTS_RE = re.compile(r"^\W*(?:(?:my\s+|our\s+)?(?:thoughts?|opinions?|verdict)\W*$|(?:my|our)\s+(?:thoughts?|opinions?|verdict)\s*[:–-]\W*(?P<said>\w.*)$)", re.IGNORECASE)
_NEWS_RE = re.compile(r"^\W*(?:edit|update)(?:d|\s*\d+)?\b", re.IGNORECASE)
_HELLO_RE = re.compile(r"^\W*(?:(?:good\s+)?(?:morning|afternoon|evening)|hi|hey|hello)\b|:\s*$", re.IGNORECASE)
_FENCED_RE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_TWO_FIELDS_RE = re.compile(r"\s+[|•]\s+(?=\W*(?:re-?sell|re-?sale|retail|price|risk|sales|returns?)\b)", re.IGNORECASE)
_NOT_SAID_RE = re.compile(r"^\W*(?:(?:see|as|check)\s+(?:below|above)|n\s?/?\s?a\b|t\.?b\.?[acd]\b|unknown|unsure|not\s+(?:sure|known|released|yet|out))", re.IGNORECASE)
_HOLDS_RE = re.compile(r"\bre-?(?:sell|sale)\b.*£|£.*\bre-?(?:sell|sale)\b", re.IGNORECASE)
_BOTS_RE = re.compile(r"\bbots?\b|\bbotters?\b|\bbotting\b|\bkey\s?words?\b", re.IGNORECASE)  # how to buy with a robot is no reason why it is worth it
_BULLET_RE = re.compile(r"^\s*(?:>\s*)?[-•–*]\s")
_WORTH_RE = re.compile(r"\bre-?(?:sell|sale|sold)\w*|\bprofits?\b|\bsales\b|\bsells?\b|\bselling\b|\bsold\b(?!\s+out)|\bworth\b|\bdemand\b|\bflips?\b|\bmargins?\b", re.IGNORECASE)
_SUM = r"\d+(?:,\d{3})*(?:\.\d+)?(?:\s?k\b)?"
_MONEY = rf"between\s+£\s?{_SUM}\s+and\s+£?\s?{_SUM}|(?:around|approx\.?|about|up\s+to|~)?\s*£\s?{_SUM}\+?(?:\s*(?:-|–|to)\s*£?\s?{_SUM})?\+?"
_IN_LINE = {"retail": re.compile(rf"\bretail\w*\s+(?:(?:is|price|at|for|was|of)\s+)*({_MONEY})", re.IGNORECASE),
            "resell": re.compile(rf"\bre-?s(?:ell|ale)\w*\s+(?:(?:is|value|price|at|for)\s+)*({_MONEY})", re.IGNORECASE)}
_CHANGED_RE = re.compile(r"\b(?:was|were|been|used\s+to|now|dropp?(?:ed|ing)?|down|fell|fallen|went)\b", re.IGNORECASE)
_NO_SHOP = ("discord.com", "discord.gg", "discordapp.com", "x.com", "twitter.com", "instagram.com", "youtube.com", "youtu.be", "facebook.com", "tiktok.com", "reddit.com",
            "google.com", "google.co.uk", "goo.gl", "ebay.co.uk", "ebay.com", "stockx.com", "vinted.co.uk", "palacecmty.com")
_CARRIES_RE = re.compile(r"^https?://(?:www\.)?zephr\.app/[^?#]*\?(?:[^#]*&)?u=([^&#]{6,})", re.IGNORECASE)  # its address is the same for every product but for this
_PRODUCT_PAGE_RE = re.compile(r"/(?:p|dp|prod|products?|item|itm)/|\d{3}|[a-z\d]+(?:[-_+][a-z\d]+){2,}[^/]*/?$", re.IGNORECASE)
_NO_RELEASE = ("release-calendar", "calendar", "new-releases", "coming-soon", "pre-orders")
_LIST_PAGE_RE = re.compile(r"/(?:collections?|categor(?:y|ies)|search|browse|list|campaigns?|brands?|pages|blogs?|c|s|w|b)/(?!.*/products?/)|(?:new|releases?|pre-?orders?|sale|search|shop|drops?|all|home|new-and-\w+|[\w-]*calendar)/?$|/c:\d+", re.IGNORECASE)
_ENDING_RE = re.compile(r"\s+\|[^|]*\b(?:official|stores?|shop|\w+\.(?:com|co\.uk))\b[^|]*$|[\s(–-]+(?:pre[\s-]?orders?|restocks?|release|re-?release|second\s+release|(?:eql\s+)?raffles?|live(?:\s+now)?|£\s?\d[\d.,]*)\W*$|\s*[(–-]\s*(?:drops?|today|tonight|tomorrow|black\s+friday|\d{1,2}(?:[:.]\d\d)?\s?[ap]m)\W*$|(?:(?<=etb)|(?<=box)|(?<=tin)|(?<=bundle)|(?<=console))\s+drops?\W*$|\s+\w+\s*\([^()]{2,30}\)\s*(?:in-?store\s+)?pick[\s-]?up\W*$",
                        re.IGNORECASE)  # "… - PRE-ORDER", "… Fanatics (London) pick up"
_ENDS_RE = re.compile(r"^[^\w\"'(]+|[^\w)!?.'\"]+$")
_AT_SHOP_RE = re.compile(r"(?:\s+[-–—|@]\s*|\s+at\s+|\s*[(\[](?:@\s*|at\s+)?)([\w&'’. ]{2,30}?)\s*[)\]]?\s*$", re.IGNORECASE)  # "PS5 Pro Console @ Argos"
_SHOPS_SAID = {"snkrs", "smyths", "argos", "game", "selfridges", "offspring", "jd", "size?", "footlocker", "foot locker", "costco", "tesco", "asda", "sainsburys", "very", "amazon"}
_OTHER_BOX_RE = re.compile(r"\b(?:jumbo|value\s+box(?:es)?|blasters?|mega|delight|hangers?|first\s+day)\b", re.IGNORECASE)
_ICON_RE = re.compile(r"^\s*[^\w\s£$\"'“‘(\[*_`>~+•–-]")  # "📎 …", "📍 …": where and when, not why
_PERSON_RE = re.compile(r"\b\w{2,32}#\d{4}\b|(?<![\w£])(?:\+44\s?|0)7\d{3}\s?\d{3}\s?\d{3}\b")
_GARMENT_RE = re.compile(r"\b(?:hood|fleece|jacket|tee|t-shirt|shirt|jumper|sweat|knit|crew|pant|trouser|jogger|short|cap|beanie|bag|gilet|vest|coat|tracksuit|jersey|puffer)", re.IGNORECASE)
_YEAR_RE = re.compile(r"\bs\d{4}\b|\b20\d\d\b")
_SPARE_WORDS = {"2nd", "second", "release", "restock", "the", "and", "box", "with"}
_BEFORE_RE = re.compile(r"^(?:sales?\s+volume\s*(?:is|are|looks?|seems?)?|risk(?:\s+rating)?)\s*[:–-]*\s*", re.IGNORECASE)
_KIND_WORDS_RE = re.compile(r"box(?:es)?|cases?|packs?|tins?|bundles?|collections?|decks?|consoles?|controllers?|editions?|jumbo|hobby|value|mega|blasters?|boosters?|elite|trainer|premium|ultra|super|display"
                            r"|delight|breaker'?s?|starter|poster|binder|figures?|mini|first|day|hangers?|retail|standard|deluxe|special|limited|digital|dis[ck]|black|white|gold|the|and|of")
_KIND_ALONE_RE = re.compile(r"^(?:[a-z0-9'’]+\s+){0,3}(?:box|boxes|case|packs?|tins?|bundle|collection|deck|edition|console|controller)$", re.IGNORECASE)


@dataclass
class Note:
    """One product of a write-up."""
    title: str  # as the post calls it, with the kind of box; "" when only its page says what it is
    release: str = ""  # the heading of the post, which may be about several boxes of one release
    pages: list[str] = field(default_factory=list)  # where it is sold: a post may link to several shops
    said: dict[str, str] = field(default_factory=dict)  # retail, resell, sales, risk, returns
    why: str = ""


def is_flips_channel(name: str) -> bool:
    """#online-flips, and #instore-flips, which is written up the same way."""
    tokens = channel_tokens(name)
    return bool(tokens & {"flip", "flips"}) and bool(tokens & {"online", "instore"})


def _clean(text: str) -> str:
    """The words alone: no marks, links, emoji of the server or people."""
    text = _PERSON_RE.sub(" ", _LINK_RE.sub(lambda m: m[1] or " ", _EMOJI_RE.sub(" ", text)))
    return re.sub(r"(?<=\s)[-–]\s+(?=[-–]\s)", "", " ".join(tidy(_MARKS_RE.sub("", text)).split()))


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0].rstrip(" ,;:–-") + "…"


def _links(text: str) -> list[str]:
    urls = ((m[2] or m[3]).rstrip(".,;:!?*_") for m in _LINK_RE.finditer(text))
    return [u for u in dict.fromkeys(urls) if not any((h := host_of(u)) == no or h.endswith(f".{no}") for no in _NO_SHOP)]


@lru_cache(maxsize=4096)
def page_id(url: str) -> str:
    """The page of one product or one Topps release, or "" for the page of a whole shelf ("/collections/new")."""
    if host_of(url or "") == topps_calendar.HOST and (slug := topps_calendar._slug(url)):
        return "" if slug in _NO_RELEASE or slug.endswith("-calendar") else f"topps:{slug}"
    if m := _CARRIES_RE.match(url or ""):
        return hashlib.sha1(m[1].encode()).hexdigest()
    page = page_of(url or "")
    path = re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url or ""))
    if page is None or page.passes_on or len(path.strip("/")) < 4 or _LIST_PAGE_RE.search(path) or not _PRODUCT_PAGE_RE.search(path):
        return ""
    return page.id


def _pages(links: list[str]) -> list[str]:
    return list(dict.fromkeys(filter(None, map(page_id, links))))[:MOST_PAGES]


def _value(name: str, said: str) -> str:
    said = _BEFORE_RE.sub("", _clean(said).strip(" .,;–-"))
    return "" if not re.search(r"\w", said) or _NOT_SAID_RE.match(said) else _cut(said, 90)


def _is_shop(name: str) -> bool:
    names = [re.sub(r"['’]|\s+exclusive$", "", one.strip().lower()) for one in re.split(r"\s*(?:&|\band\b)\s*", name)]
    return is_known_name(name) and names != ["the game"] or all(one in _SHOPS_SAID or one and one != "the game" and is_known_name(one) for one in names)


def _heading(line: str) -> str:
    """The words of a heading: "Topps The Red Devils Manchester United 2026/27"."""
    words = _ENDS_RE.sub("", re.sub(r"[®™]", "", _clean(line[:600])))
    for _ in range(3):  # "PS5 Pro Console - £699 @ Argos"
        shorter = _ENDING_RE.sub("", words).rstrip()
        if (m := _AT_SHOP_RE.search(shorter)) and m.start() > 5 and _is_shop(m[1]):
            shorter = shorter[:m.start()]
        if shorter == words:
            break
        words = shorter
    return _cut(_ENDS_RE.sub("", words), 200)


def _field(line: str) -> tuple[str | None, str] | None:
    """(which one, what it says), or None for an ordinary line."""
    plain = _MARKS_RE.sub("", line)
    for name, pattern in _FIELD_RE:
        if m := pattern.match(plain):
            return name, m["said"]
    return (None, "") if _BOLD_FIELD_RE.match(plain) and _MARKS_RE.search(line) else None


def _thoughts(lines: list[str], cut: bool = False) -> str:
    """The reasons in their own words, a line for each paragraph, without what is only for people who buy with robots."""
    said, bots = [], False
    for line in lines:
        plain = _clean(line)
        if _BOTS_RE.search(plain) or line.strip().startswith("`"):
            sentences = re.split(r"(?<=[.!?])\s+", plain) if not line.strip().startswith("`") else []
            plain = " ".join(one for one in sentences if not _BOTS_RE.search(one) or _HOLDS_RE.search(one))
            if not plain:
                bots = True
                continue
        if not re.search(r"\w", plain):
            continue
        if bots and (line.lstrip().startswith(">") or _BULLET_RE.match(line)):
            continue
        bots = False
        said.append(re.sub(r"^[-•–]\s+", "", re.sub(r"\s+([.,!?])", r"\1", plain)))
    text = "\n".join(said)
    if cut and not re.search(r"[.!?…)]$", text):  # the end of it was not kept
        text = m[0] if (m := re.match(r"[\s\S]*[.!?](?=\s)", text)) else ""
    return _cut_lines(text)


def _cut_lines(text: str) -> str:
    return text if len(text) <= MOST_WHY else text[:MOST_WHY].rsplit(" ", 1)[0].rstrip() + "…"


def _named(title: str, typed: str, links: list[str]) -> str:
    """A Topps release at Topps UK with no kind of box is its hobby box, unless a heading, a field or a link names another kind."""
    if title and is_card_product(title) and not kind_of_box(title) and any(host_of(u) == topps_calendar.HOST for u in links) and not _OTHER_BOX_RE.search(typed):
        return title + HOBBY_BOX
    return title


def _full_name(section: str, release: str) -> str:
    """"Jumbo Box" under "2026-27 Topps Chrome Basketball" is that release's. "PALACE OAKLEY FLEECE BLACK CAMO" says it all itself."""
    first = next((w for w in re.findall(r"[a-z][a-z0-9]{2,}", release.lower())), "")
    if not release or first and first in section.lower().split() or not _KIND_ALONE_RE.match(section) and len(section.split()) >= 4:
        return section
    own = [w for w in re.findall(r"[a-z0-9'’]+", section.lower()) if not _KIND_WORDS_RE.fullmatch(w)]
    if not is_card_product(release) and len(own) >= 2 and not section.lower().endswith("edition") and names_product(section):
        return section  # "PS5 Pro Console" under "Argos Restock 7:30am"
    return f"{release} - {section}"


@dataclass
class _Part:
    """A heading and what stands under it."""
    name: str
    said: dict[str, str] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    thoughts: list[str] = field(default_factory=list)

    @property
    def priced(self) -> bool:
        return bool(self.said.keys() & {"retail", "resell"})


def _lines(typed: str) -> list[str]:
    """The lines that say something. Two fields on one line are two, and a value below its label joins it."""
    lines = [piece for line in _EMOJI_RE.sub(" ", _FENCED_RE.sub(" ", typed)).splitlines() for piece in _TWO_FIELDS_RE.split(line)
             if re.search(r"\w", _clean(piece)) or _LINK_RE.search(piece)]
    joined: list[str] = []
    for line in lines:
        before = _field(joined[-1]) if joined else None
        if before and before[0] in ("retail", "resell") and not re.search(r"\w", _clean(before[1])) and _field(line) is None and re.match(r"^\W*(?:(?:around|between|approx\w*|about|up\s+to|from)\W+)?£?\s?\d", _clean(line), re.IGNORECASE):
            joined[-1] = f"{joined[-1]} {_clean(line)}"
        else:
            joined.append(line)
    return joined


def _is_heading(line: str) -> bool:
    return bool(_HEADING_RE.match(line.strip())) and _field(line) is None and not _NEWS_RE.match(_clean(line)) and len(_heading(line).split()) <= 14


def _price_follows(lines: list[str]) -> bool:
    """Is the bold line before these the name of the next product? In somebody's reasons most bold lines are what matters most."""
    for line in lines[:6]:
        if (found := _field(line)) is not None and found[0] in ("retail", "resell"):
            return True
        if _is_heading(line) or _THOUGHTS_RE.match(_clean(line)):
            return False
    return False


def read_write_up(typed: str, cut: bool = False) -> list[Note]:
    """The products of a post in the channel's layout; [] for any other."""
    lines, parts, fields, thinking, named_in = _lines(typed), [], 0, False, []
    if len(lines) > 1 and not _is_heading(lines[0]) and _HELLO_RE.search(_clean(lines[0])) and _is_heading(lines[1]):
        lines = lines[1:]  # "Morning all, one for tomorrow:"
    for i, line in enumerate(lines):
        plain, found = _clean(line), _field(line)
        if m := _THOUGHTS_RE.match(plain):
            if not parts:
                return []
            fields, thinking = fields + 1, True
            parts[-1].thoughts += [m["said"]] if m["said"] else []
            continue
        if not parts:
            if found is not None:
                return []  # no name to tell what it is about
            parts.append(_Part(_heading(line)))
            continue
        part = parts[-1]
        if thinking and found is not None and found[0] in ("retail", "resell") and not part.priced and re.search(r"£\s?\d", found[1]):
            thinking = False  # the reasons stand above the figures
        if found is not None and not thinking:
            fields += 1
            if found[0] and (said := _value(*found)):
                part.said.setdefault(found[0], said)
            elif found[0] is None and _REASON_FIELD_RE.match(plain):
                part.lines.append(line)
            part.links += _links(line)
            named_in.append(plain)
        elif found is None and _is_heading(line) and (not thinking or _price_follows(lines[i + 1:])):
            parts.append(_Part(_heading(line)))
            thinking = False
        else:
            if links := _links(line):
                part.links += links
                named_in += [] if thinking else [plain]
            if thinking:
                part.thoughts.append(line)
            elif _NEWS_RE.match(plain) or len(plain.split()) >= 5 and (not _ICON_RE.match(plain) or _WORTH_RE.search(plain) and not links):
                part.lines.append(line)
    if not parts or fields < 2:
        return []
    main, items = parts[0], [p for p in parts if p.priced]
    pages = _pages([u for p in parts for u in p.links])
    named_in += [p.name for p in parts]
    if len(items) < 2 and (not items or items == [main]):
        said = {name: value for p in reversed(parts) for name, value in p.said.items()}
        why = _thoughts([line for p in parts for line in p.lines] + [line for p in parts for line in p.thoughts], cut)
        notes = [Note(_named(main.name, "\n".join(named_in), [u for p in parts for u in p.links]), main.name, pages, said, why)]
    else:
        # reasons under the last product are for all of them, unless another has its own
        for_all = parts[-1].thoughts if sum(bool(p.thoughts) for p in parts) == 1 else []
        shared = [line for p in parts if p not in items for line in p.lines + (p.thoughts if p.thoughts is not for_all else [])] + for_all
        if for_all and len(items) > 1 and any(_full_name(p.name, main.name) == p.name for p in items if p is not main):
            shared[-len(for_all):] = [FOR_ALL, *for_all]  # "Skip this one" is not about each of them
        same = {name: value for name, value in main.said.items() if name in ("returns", "sales", "risk")} if main not in items else {}
        notes = []
        for p in items:
            own = _pages(p.links) or [page for page in pages if page.startswith("topps:")]  # (a release's page holds all of them)
            title = _named(p.name, p.name, p.links) if p is main else _full_name(p.name, main.name)
            why = "\n".join(filter(None, (_thoughts(p.lines + (p.thoughts if p.thoughts is not for_all else [])), _thoughts(shared, cut))))
            # a first product with figures of its own is no name for the others
            notes.append(Note(title, main.name if main not in items or p is main else title, own, same | p.said, _cut_lines(why)))
    return [n for n in notes if names_product(n.title) and ("resell" in n.said or n.why)]


def read_remark(typed: str, text: str) -> list[Note]:
    """A few words with a link to one product: "Mini Tins - https://… Retail £38 and resell £90. Most likely 1 per person". In a list, each line."""
    lines = typed.splitlines()
    parts = [line for line in lines if _BULLET_RE.match(line)] if sum(bool(_BULLET_RE.match(line)) for line in lines) >= 2 else [typed]
    titles = dict((page_id(m[2]), (m[1], host_of(m[2]))) for m in re.finditer(r"^Title:[ \t]*(\S.*)\nURL:[ \t]*(\S+)", text, re.MULTILINE))
    notes = []
    for part in parts:
        pages = _pages(_links(part))
        said = "\n".join(filter(None, map(_clean, part.splitlines())))
        if len(pages) != 1 or not _WORTH_RE.search(said) or not re.search(r"[£\d]", said) or len(said.split()) < 4:
            continue
        why = re.sub(r"^[^\w£\"'(]+", "", said)
        notes.append(Note(_heading(_without_shop(*titles.get(pages[0], ("", "")))), "", pages, _figures(part), _cut_lines(why)))
    return notes


def _without_shop(title: str, host: str) -> str:
    """The title of a page without the shop's own name at its end: "Ultimate Guard Mini Tins | Costco UK"."""
    name, _, last = title.rpartition(" | ")
    words = re.findall(r"[a-z0-9]{3,}", last.lower())
    return name if name and (_is_shop(last) or any(word in host for word in words)) else title


def _figures(part: str) -> dict[str, str]:
    """The sums a few words name for the product they link to: those on the link's own line, or all when the link stands alone. None of a kind
    named twice, and none that is said to have changed: which of them holds is for the reader to see."""
    lines = [line for line in part.splitlines() if _LINK_RE.search(line)]
    if lines and not any(len(_clean(line).split()) >= 2 for line in lines):
        lines = part.splitlines()
        first = next((i for i, line in enumerate(lines) if "£" in _clean(line)), 0)  # the line with the first sum, and what goes on from it
        lines = [line for i, line in enumerate(lines) if i == first or i > first and re.match(r"^\W*re(?:tail|-?sell|-?sale)\b", _clean(line), re.IGNORECASE)]
    said, figures = " ".join(map(_clean, lines)), {}
    for name, pattern in _IN_LINE.items():
        sums = {" ".join(m.split()) for m in pattern.findall(said)}
        other = re.sub("|".join(p.pattern for p in _IN_LINE.values()), " ", said, flags=re.IGNORECASE)
        if len(sums) == 1 and not (name == "resell" and "£" in other and _CHANGED_RE.search(said)):
            figures[name] = sums.pop()
    return figures


def read(typed: str, text: str = "", cut: bool = False) -> list[Note]:
    """What a post says products are worth. ``typed``: the member's words. ``text``: with the previews of the links."""
    typed = (typed or "").strip()
    return (read_write_up(typed, cut) or read_remark(typed, text)) if typed else []


@lru_cache(maxsize=16384)
def _same_thing(said: str, title: str) -> bool:
    """Would a sale of ``title`` count for what the post is about? A kind of box said by one of the two only is a doubt, so no. Nor is one number
    the two share enough (a season is no model)."""
    if (is_card_product(said) or is_card_product(title)) and (kind_of_box(said) != kind_of_box(title) or not _one_year(said, title) or _other_names(said, title)):
        return False
    if _other_pokemon(said, title) or _other_garment(said, title):
        return False
    return _alike(said, title) and is_same_item(said, SoldCompItem(title=title, price_gbp=1))


@lru_cache(maxsize=16384)
def _words(title: str) -> frozenset[str]:
    return title_tokens(one_spelling(title)) - _SPARE_WORDS


def _other_names(said: str, title: str) -> bool:
    """One of the two has a word the other lacks: "Chrome" is not "Chrome Sapphire Edition", nor "Merlin" the "Master and Apprentice"."""
    return bool(unexplained(said, title) or unexplained(title, said))


def _other_pokemon(said: str, title: str) -> bool:
    """The strict test skips "Pokemon", which every card seller writes or leaves out. On anything else it tells which one it is."""
    has = [bool(re.search(r"pok[eé]mon", name, re.IGNORECASE)) for name in (said, title)]
    return has[0] != has[1] and not any(is_card_game(name) and card_form(name) for name in (said, title))


def _other_garment(said: str, title: str) -> bool:
    """The jacket of a collection is not its fleece; a "fleece jacket" may be either."""
    ours, theirs = ({w.lower()[:4] for w in _GARMENT_RE.findall(name)} for name in (said, title))
    return bool(ours - theirs and theirs - ours)


def _apart(said: str, title: str) -> int:
    """How many words only one of the names has: the nearest name is meant."""
    ours, theirs = ({w for w in re.findall(r"[a-z0-9]+", one_spelling(name).lower())} for name in (said, title))
    return len(ours ^ theirs)


def _alike(said: str, title: str) -> bool:
    """Most words of the shorter name are in the other, the season aside."""
    ours, theirs = ({w for w in _words(name) if not _YEAR_RE.fullmatch(w)} for name in (said, title))
    return len(ours & theirs) >= max(1, 0.6 * min(len(ours), len(theirs)))


def _one_year(said: str, title: str) -> bool:
    ours, theirs = (set(_YEAR_RE.findall(one_spelling(name))) for name in (said, title))
    return not ours or not theirs or bool(ours & theirs)


def _fits_page(said: str, title: str) -> bool:
    """On one page: nothing speaks against it. A page may have been another year's, or hold several kinds of box."""
    if not said or not title:
        return True
    return len({kind_of_box(said), kind_of_box(title)} - {""}) < 2 and _one_year(said, title) and _alike(said, title) \
        and not other_version(said, title) and not _other_garment(said, title) and not kind_conflict(said, title) and not kind_conflict(title, said) \
        and _agree(said.lower(), title.lower()) and not (unexplained(said, title) and unexplained(title, said))


def _as_said(row: FlipNote, title: str) -> str:
    """"Hobby Box" is our own word (_named). A listing that names no box either is compared without it. Not when the post linked to several pages."""
    return row.release if row.title == row.release + HOBBY_BOX and len(row.pages.split()) == 1 and not kind_of_box(title) else row.title


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


class FlipNotes:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.stats: Counter = Counter()
        self._changes = 0
        self._rows: list[FlipNote] | None = None  # all that are kept: a few dozen, asked for once for every card that is drawn

    def take(self, channel: str, typed: str, text: str, posted: datetime | None, *, cut: bool = False) -> int:
        """Keep what a post of a flips channel says. How many products that were."""
        now = datetime.now(timezone.utc)
        posted, found = min(posted or now, now), read(typed, text, cut)
        if not found:
            return 0
        with self.session_factory() as db:
            db.execute(delete(FlipNote).where(FlipNote.said_at < now - KEEP))
            for note in found:
                what = " ".join(sorted(set(re.findall(r"[a-z0-9]+", one_spelling(note.title).lower())) - _SPARE_WORDS)) or note.pages[0]
                key = hashlib.sha256(f"{what}|{kind_of_box(note.title)}|{'write-up' if note.release else 'remark'}".encode()).hexdigest()[:40]
                row = db.get(FlipNote, key)
                if row is not None and _aware(row.said_at) > posted:
                    continue  # after a lost connection the posts of the last hours come in late
                row = row or FlipNote(key=key)
                row.channel, row.title, row.release, row.pages, row.why, row.said_at = channel[:120], note.title[:200], note.release[:200], " ".join(note.pages), note.why, posted
                for name in ("retail", "resell", "sales", "risk", "returns"):
                    setattr(row, name, note.said.get(name, ""))
                db.add(row)
            db.commit()
        self._rows, self._changes = None, self._changes + 1
        self.stats["kept"] += len(found)
        return len(found)

    def first_fill(self) -> int:
        """The write-ups of the last fortnight that the daily check still has, from before the app kept them."""
        with self.session_factory() as db:
            if db.execute(select(FlipNote.key).limit(1)).first() is not None:
                return 0
            posts = db.execute(select(BlockedPost.channel, BlockedPost.text, BlockedPost.last_at).where(BlockedPost.channel.contains("flips")).order_by(BlockedPost.last_at)).all()
        return sum(self.take(channel, _EMBED_RE.split(text)[0], text, _aware(at), cut=len(text) >= CUT_AT and not _EMBED_RE.search(text))
                   for channel, text, at in posts if is_flips_channel(channel))

    def status(self) -> dict[str, int]:
        return {"products": len(self._kept()), "kept_since_start": self.stats["kept"]}

    def _kept(self) -> list[FlipNote]:
        rows, changes = self._rows, self._changes
        if rows is None:
            with self.session_factory() as db:
                rows = list(db.execute(select(FlipNote).order_by(FlipNote.said_at.desc(), FlipNote.title)).scalars())
                db.expunge_all()
            if changes == self._changes:  # (a post stored in this very moment is read the next time)
                self._rows = rows
        oldest = datetime.now(timezone.utc) - KEEP
        return [row for row in rows if _aware(row.said_at) >= oldest]

    def of(self, title: str, url: str = "") -> list[dict[str, Any]]:
        """What was said about the product of this listing, for its card: the write-up of just this one (of several the one that links to its page,
        then the nearest name; a newer one in the same words takes its place, one in other words stands beside it), or the products of the write-up about its page or its whole card release, and a remark made
        since. Never raises: a page is drawn without it."""
        try:
            return self._of(title or "", url or "")
        except Exception as exc:
            logger.warning("Could not look up what the flips channels say: %s", exc)
            return []

    def _of(self, title: str, url: str) -> list[dict[str, Any]]:
        rows, page, words = self._kept(), page_id(url), _words(title)
        near = [row for row in rows if row.title and len(words & _words(row.title)) >= 2]  # (the strict test takes a millisecond for each)
        named = [row for row in near if _same_thing(row.title, title)]
        about = [row for row in rows if page and page in row.pages.split() and _fits_page(_as_said(row, title), title)
                 or row in near and row.release and is_card_product(row.release) and names_product(row.release) and _same_thing(row.release, title)]
        write_ups = [row for row in named if row.release]  # the newest first
        shown = sorted(write_ups, key=lambda row: (page not in row.pages.split(), _apart(row.title, title)))[:1]
        if shown and (newest := write_ups[0]).said_at > shown[0].said_at:  # "ETB" of yesterday is news about "Elite Trainer Box" of last month
            nearest = shown[0]  # anything but the same words may be another product ("case", "set of 6"): both stand there, the listing's own first
            shown = [newest] if _words(newest.title) == _words(nearest.title) else [nearest, newest] if _words(nearest.title) == words else [newest, nearest]
        if not shown:
            write_ups = [row for row in about if row.release]
            shown = [row for row in write_ups if row.said_at == write_ups[0].said_at][:MOST_SHOWN]
        remark = next((row for row in rows if not row.release and (row in named or row in about)), None)
        if remark is not None and not (shown and shown[0].said_at >= remark.said_at):
            shown = [remark, *shown]
        told: set[str] = set()
        return [_shown(row, told, title) for row in shown]


def _shown(row: FlipNote, told: set[str], listing: str) -> dict[str, Any]:
    """``told``: the lines that stand under another product of the post already. The product's name stands there unless it is the listing's own."""
    facts = [("Resells for", row.resell), ("Retail", row.retail), ("Sales", row.sales), ("Risk", row.risk), ("Returns", row.returns)]
    lines = [line for line in row.why.split("\n") if line and line not in told]
    told |= set(lines)
    return {"channel": re.sub(r"^[^\w#]+", "", row.channel), "day": f"{_aware(row.said_at).astimezone(LONDON):%-d %b}", "facts": [(name, said) for name, said in facts if said],
            "why": "\n".join(lines), "name": row.title if _words(row.title) != _words(listing) else ""}
