"""How scarce a drop is: a numbered or capped run, or a window in which as many are made as are ordered.

The user, 26 Dec 2026, after 19 messages about Bad World's records in one evening: "Not all limited vinyl is worth buying." What tells
the two apart is on the shops' own pages:

* Blood Records writes "hand-numbered and limited to 500 copies"; Dinked and Assai "Limited pressing of 1000", "Limited to 300 copies".
  Nobody can make more of those, so they are told at once.
* Bad World states a number on 3 of its 112 records (read 26 Dec). The others are sold from a "vault": a clock on the page ("Vault Closes
  In") and as many copies as are ordered before it stops, sent out ten to twelve weeks later. The money is tied up until then and supply meets demand,
  so those are only listed (/drops) unless the artist is on the user's A-List or stored eBay prices already clear their bar.

Everything here reads text it is given: no network, no database.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
CAPPED, VAULT, UNSTATED = "capped", "vault", "unstated"  # a number is stated; made to order in a window; "limited" at most, and no number
LONG_WAIT_DAYS = 60  # from here on a pre-order is flagged: the money is gone for two months or more
SMALL_RUN = 2000  # copies; up to here a run is small enough for the louder alert

_YEAR = r"(?:19[5-9]\d|20(?:0[1-9]|[1-3]\d))\b(?!\s+(?:numbered\s+|hand-?numbered\s+)?(?:copies|units))"  # "one of 2024's best", "a pressing of 1994's classic"
_EACH = r"(?:per|each|an?)\s+(?:person|customer|buyer|fan|household|order|account|address|transaction|user)"
_COPIES = r"(?:copies|units|pieces|records|lps)"
_DIGITS = r"\d{1,3},\d{3}|\d{2,5}"
_NUMBER = rf"({_DIGITS})\b(?!,\d)(?!\s*(?:%|min|hour|day|week|track|song|year|gram|g\b|rpm|{_EACH}|{_COPIES}\s+{_EACH}|each\b(?!\s+colou?r)))"
_NOT_ALL = r"(?<!\bfirst )(?<!\blast )(?<!\bfinal )(?<!\bremaining )"  # "the final 20 copies" says what is left, not how many there were
_COPIES_RE = re.compile(
    rf"\b(?:limited\s+to|limited:|(?:edition|press(?:ing)?|run|one)\s+of(?!\s+(?:just\s+|only\s+)?{_YEAR}))\s+(?:just\s+|only\s+)?{_NUMBER}"
    rf"|\blimited\s+(?:\w+\s+)?(?:edition|press(?:ing)?|run)\s*(?:of\s+|[:(-]\s*|\s)(?!{_YEAR}){_NUMBER}"
    rf"|\b(?:just|only)\s+({_DIGITS})\s+(?:{_COPIES}|made|pressed|worldwide|available)\b(?!\s+{_EACH})(?!\s+(?:left|remain))"
    rf"|\blimited\s+({_DIGITS})\s+(?:{_COPIES}|press(?:ing)?|run|edition)\b"
    rf"|(?:^|[.,;:(•|*–-])\s*(?!{_YEAR})({_DIGITS})\s+(?:{_COPIES}\s+)?available\b(?!\s+(?:in|now|at|on|for|to)\b)"
    rf"|{_NOT_ALL}\b({_DIGITS})\s+(?:numbered\s+|hand-?\s?numbered\s+|individually\s+numbered\s+)?{_COPIES}\s+(?:only|worldwide|made|pressed)\b"
    rf"|{_NOT_ALL}\b({_DIGITS})\s+(?:hand-?\s?|individually\s+)?numbered\s+{_COPIES}\b", re.IGNORECASE)
# "/500", "No. 12/500", "numbered 001/1,000", but not "24/192", "12/2026" or "9/11"
_OF_THAT_MANY_RE = re.compile(rf"(?:(?<![\w/.,])|\b(?:numbered|no\.?|#)\s?#?\d{{1,5}}\s?)/\s?(\d{{1,3}},\d{{3}}|\d{{2,5}})\b(?![/.]\d)(?!\s*(?:k?hz|bit|kbps|%|rpm|g\b|mm|cm|day|month|week|hour|year|min))", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"\b(?:hand[\s-]?|individually\s+|foil[\s-]?)?numbered\b|\bstamped\s+with\s+its\s+(?:own\s+)?number\b", re.IGNORECASE)
_NOT_SO_RE = re.compile(r"\b(?:not|no|non|isn'?t|aren'?t|without|un|after|since|once|previous(?:ly)?|sold[\s-]out)\b(?:[\s-]+\w+){0,3}[\s-]*$", re.IGNORECASE)
MOST_COPIES = 50_000  # above it the number is something else

_TIMED_RE = re.compile(
    r"\bvault\s+(?:closes|closing|is\s+open|ends)\b|\b(?:made|pressed)[\s-]+to[\s-]+order\b|\btimed\s+(?:edition|release|pressing|drop|window|vault)\b"
    r"|\b(?:pre-?\s?)?order(?:ing)?\s+window\b|\bavailable\s+to\s+(?:pre-?\s?)?order\s+(?:until|for)\b|\bopen\s+(?:edition|pre-?\s?orders?)\b"
    r"|\bonly\s+(?:be\s+)?available\s+for\s+(?:\d+|one|two|three|a\s+(?:few|limited))\s+(?:hours?|days?|weeks?|time)\b", re.IGNORECASE)
_PRE_ORDER_RE = re.compile(r"\bpre-?\s?orders?\b", re.IGNORECASE)

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DAY_FIRST = rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\.?,?\s+(20\d\d)"
_MONTH_FIRST = rf"{_MONTH}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)"
_MONTH_ONLY = rf"{_MONTH}\.?,?\s+(20\d\d)"
_OUT_RE = re.compile(
    rf"\b(?:release(?:d|s)?(?:\s+date)?|out|due|ship(?:s|ped|ping)?|dispatch(?:ed|es|ing)?|deliver(?:y|ed)|expected|arriv(?:es|ing|al)|available)\b"
    rf"(?:\s+date)?[\s:*(-]*(?:(?!\d|\b(?:19|20)\d\d\b)[^\s.;!?]+\s+){{0,6}}?(?:{_DAY_FIRST}|{_MONTH_FIRST}|{_MONTH_ONLY}|(20\d\d)-(\d\d)-(\d\d))", re.IGNORECASE)

_COUNTDOWN_RE = re.compile(r"<[\w-]*countdown\b[^>]*?\bdata-end(?:-timestamp|-time|-date)?=[\"']([^\"']{0,40})[\"']", re.IGNORECASE)
_VAULT_WORDS_RE = re.compile(r"\bvault\s+closes\s+in\b", re.IGNORECASE)
_PAGE_DATE_RE = re.compile(r"release\s+date:?(?:\s|&nbsp;|\*|<[^>]*>){0,12}?<time\b[^>]*\bdatetime=[\"'](\d{4}-\d\d-\d\d)", re.IGNORECASE)
_NOT_TEXT_RE = re.compile(r"<(script|style|svg|template|noscript)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ROW_RE = re.compile(r"</?(?:p|li|ul|ol|div|h\d|tr|td|table|br)\b[^>]*>", re.IGNORECASE)  # each ends what was said before it


def plain(about: str, most: int = 20_000) -> str:
    """A shop's description as text, each line of it a sentence of its own. "3</span><span>50 copies" is 350."""
    text = re.sub(r"(?<=\d)(?:</?(?:span|strong|b|em|i|u|font)\b[^>]*>)+(?=\d)", "", (about or "")[:3 * most], flags=re.IGNORECASE)
    return " ".join(html.unescape(_TAG_RE.sub(" ", _ROW_RE.sub(" . ", text))).split())[:most]


def says(pattern: re.Pattern, text: str) -> re.Match | None:
    """The first match that the words before it do not deny: "this edition is not numbered", "after the limited edition sold out"."""
    m = pattern.search(text)
    for _ in range(20):
        if m is None or not _NOT_SO_RE.search(re.split(r"[.!?;:•|]|\s[-–—]\s", text[max(0, m.start() - 60):m.start()])[-1]):
            return m
        m = pattern.search(text, m.start() + 1)
    return None


def stated_copies(text: str) -> str:
    """The number of copies, as it is written ("1,000"), or ""."""
    for pattern in (_COPIES_RE, _OF_THAT_MANY_RE):
        m = says(pattern, text)
        for _ in range(5):
            if m is None:
                break
            found = next(g for g in m.groups() if g)
            if 10 <= int(found.replace(",", "")) <= MOST_COPIES:
                return found
            m = pattern.search(text, m.end())
    return ""


def is_numbered(text: str) -> bool:
    return says(_NUMBERED_RE, text) is not None


def is_timed(text: str) -> bool:
    """Made to order, or on sale for a set time: as many as are ordered."""
    return says(_TIMED_RE, text) is not None


def is_pre_order(text: str) -> bool:
    return _PRE_ORDER_RE.search(text) is not None


def _day(year: str, month: int, day: int) -> str:
    try:
        return date(int(year), month, day).isoformat()
    except ValueError:
        return ""


def out_date(text: str, today: date) -> str:
    """When it is released or sent out, "2027-03-12", or "2027-03" when only the month is given. "" when no date to come is named: an
    album's own "released on 12 March 1996" is not this one's."""
    for m in _OUT_RE.finditer(text):
        g = m.groups()
        if g[0]:
            found = _day(g[2], _MONTHS[g[1].lower()], int(g[0]))
        elif g[3]:
            found = _day(g[5], _MONTHS[g[3].lower()], int(g[4]))
        elif g[6]:
            found = _day(g[7], _MONTHS[g[6].lower()], 1)[:7]
        else:
            found = _day(g[8], int(g[9]), int(g[10])) if 1 <= int(g[9]) <= 12 else ""
        if found and found >= today.isoformat()[:len(found)] and found[:4] <= str(today.year + 3):
            return found
    return ""


def _moment(value: str) -> datetime | None:
    """The end of a shop's clock: seconds or milliseconds since 1970, or an ISO date and time."""
    value = value.strip()
    try:
        if re.fullmatch(r"\d{9,13}", value):
            seconds = int(value)
            when = datetime.fromtimestamp(seconds / 1000 if len(value) > 11 else seconds, timezone.utc)
        else:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
            when = when if when.tzinfo else when.replace(tzinfo=LONDON)
        return when.astimezone(timezone.utc) if 2020 <= when.year <= 2100 else None
    except (ValueError, OverflowError, OSError):
        return None


@dataclass(frozen=True)
class PageFacts:
    """What only the record's own page says."""

    closes_at: str = ""  # when its vault closes, UTC, "2026-12-30T18:00:00+00:00"
    timed: bool = False  # it has such a clock, whether or not its end could be read
    out_on: str = ""
    copies: str = ""
    numbered: bool = False


def page_facts(page: str, today: date) -> PageFacts:
    """From a product page: the vault's clock, the release date and a number of copies stated beside the product.

    Of the text only the page's own part counts: not the menus, and nothing from the shop's other products on."""
    page = page or ""
    if clock := _COUNTDOWN_RE.search(page):
        end = _moment(clock[1])
    else:
        end = None
    body = _NOT_TEXT_RE.sub(" ", page)
    start = re.search(r"<main\b|\bid=[\"']MainContent", body, re.IGNORECASE)
    body = body[start.start():] if start else ""
    stop = re.search(r"product-recommendations|you\s+may\s+also\s+like|related\s+products|recently\s+viewed|</main", body, re.IGNORECASE)
    text = plain(body[:stop.start()] if stop else body, 40_000)
    dated = _PAGE_DATE_RE.search(page)
    out = dated[1] if dated and dated[1] >= today.isoformat() else "" if dated else out_date(text, today)
    return PageFacts(closes_at=end.isoformat() if end else "", timed=bool(clock) or _VAULT_WORDS_RE.search(text) is not None, out_on=out,
                     copies=stated_copies(text), numbered=is_numbered(text))


def last_day(out_on: str) -> date | None:
    """The day it is out by: for "2027-03" the end of that month."""
    if not out_on:
        return None
    try:
        if len(out_on) == 7:
            return (date.fromisoformat(f"{out_on}-01") + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return date.fromisoformat(out_on[:10])
    except ValueError:
        return None


def wait_days(out_on: str, today: date) -> int:
    """Days until it is sent out; 0 when it is out or no date is known."""
    day = last_day(out_on)
    return max(0, (day - today).days) if day else 0


def is_long_wait(out_on: str, today: date) -> bool:
    return wait_days(out_on, today) >= LONG_WAIT_DAYS


def edition_kind(*, copies: int | None = None, numbered: bool = False, timed: bool = False, pre_order: bool = False, out_on: str = "", today: date) -> str:
    """CAPPED when a number is stated, whatever else is said. VAULT for a timed window, and for an open pre-order that is sent out in two
    months or more or names no day at all. UNSTATED for the rest: nobody says how many there are."""
    if copies or numbered:
        return CAPPED
    if timed or pre_order and (not out_on or is_long_wait(out_on, today)):
        return VAULT
    return UNSTATED


# ---- the A-List ------------------------------------------------------------------------------------------------
_JOINED_RE = re.compile(r"\s*(?:[,;/]|\s[&+]\s|\band\b|\bx\b|\bvs\.?(?=\s)|\bfeat(?:uring\b|\.|\b)|\bft\b\.?|\bwith\b)\s*", re.IGNORECASE)
_WHOSE_RE = re.compile(r"((?:[A-Z\u00c0-\u00dd0-9][^\s,.;:!?'\u2019]*\s+){0,4}[A-Z\u00c0-\u00dd0-9][^\s,.;:!?'\u2019]*)['\u2019]s\s")  # "Ariana Grande's 2026 studio album"
MOST_ARTISTS = 200


def _name(text: str) -> str:
    """"The Beatles" and "beatles", "Florence + The Machine" and "Florence and the Machine", "ADÉLA" and "Adela" are one name."""
    text = (text or "").replace("’", "'").lower()
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode() if text.isascii() or re.search(r"[a-z]", text) else text
    text = re.sub(r"\s*(?:&|\+)\s*", " and ", re.sub(r"'s\b", "", text))
    text = " ".join(re.findall(r"[^\W_]+", text.replace("'", "")))
    return re.sub(r"^the\s+|\s+the$", "", text)  # "Slow Country (The)" is how one shop writes it


def artist_list(text: str) -> list[str]:
    """The names a user typed, each once: one a line, for "Tyler, The Creator" has a comma of its own, or all on one line with commas between."""
    out: dict[str, str] = {}
    text = (text or "").strip()
    for part in re.split(r"[\n\r]+" if re.search(r"[\n\r]", text) else r"[;,]+", text):
        part = " ".join(part.split())[:80]
        if (key := _name(part)) and key not in out:
            out[key] = part
    return list(out.values())[:MOST_ARTISTS]


def artist_in(title: str) -> str:
    """"FLO" for "FLO - Therapy At The Club", "" when the title does not say who it is by."""
    head, dash, rest = re.sub(r"\s[–—]\s", " - ", title or "").partition(" - ")
    return head.strip()[:120] if dash and rest.strip() else ""


def with_artist(title: str, artist: str) -> str:
    """"Ariana Grande - petal": some shops put the artist beside the title and not in it."""
    return title if not artist or _name(artist) in _name(title) else f"{artist} - {title}"


def whose(about: str) -> str:
    """The artist a description opens with, "Ariana Grande" for "Ariana Grande's 2026 studio album petal", or ""."""
    m = _WHOSE_RE.match((about or "").lstrip(" ."))
    return m[1][:120] if m else ""


def on_list(artists: list[str], artist: str, title: str = "", about: str = "") -> str:
    """The name on the list this record is by, or "". ``artist`` decides, whole or split at "&" and "feat.": "Flo Rida" is not FLO.
    Where the shop names none, the title's first words or the start of the description must."""
    if artists and artist:
        names = {_name(artist), *(_name(part) for part in _JOINED_RE.split(artist))} - {""}
        return next((a for a in artists if _name(a) in names), "")
    title, start = f"{_name(title)} ", f" {_name(about[:160])} "
    for a in artists:
        key = _name(a)
        if key and (title.startswith(f"{key} ") or f" {key} " in start and (len(key) > 3 or re.search(rf"(?<!\w){re.escape(a)}(?!\w)", about[:160]))):
            return a  # a name of three letters has to be written as the user wrote it: "FLO", not "flo"
    return ""
