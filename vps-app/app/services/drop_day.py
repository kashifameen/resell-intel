"""Whether a shoe or garment is still to come out, by the words of its post: "Dropping Friday 11am", "Release Date: 29 December 2026".

The answer decides three things that must never disagree: such a post gets no price check and no "buy" (nobody can), its notice says so, and
the post of the day itself is no repeat of it. So everything asks here.

Read narrowly, because a wrong yes loses the deal: a word for coming out has to stand at the head of its statement (or behind the goods' own
name), with nothing but "on", "at", "online" and a shop between it and the day. "Available: UK 8.5", "code valid until Friday", "more colours
coming soon" and "check out Friday's deals" say nothing of that. And a post that says it is there, or that gives sizes with a link to the
basket, is never one of a drop to come.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services.stock_words import _MONTH, _MONTHS, is_sold_out, says_on_sale

LONDON = ZoneInfo("Europe/London")
OPENS = time(11, 0)  # when nearly every British drop opens. "Dropping today" without an hour is still to come until then
RELEASED = time(8, 0)  # what only has a release date of today: the launch pages open at 8
REMEMBERED = 21  # days ahead for which an earlier announcement counts: a date read wrongly must not keep a page quiet for months
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_STATEMENT_RE = re.compile(r"(?<=[a-z\d)>][.!?;])\s|\s[|•·]\s", re.IGNORECASE)
_LINK_RE = re.compile(r"https?://\S+|\]\([^)]*\)")
_MARKS_RE = re.compile(r"[*_`~#]+(?!\d)|^[^\w<@&(+-]+")
_NOT_ABOUT_RE = re.compile(r"^\W*(?:footer|detected|time|author|url|title|price|reviews?|season|sku|estimated)\b[^:\n]{0,20}:", re.IGNORECASE)
# ---- it is there -------------------------------------------------------------------------------------------------
_THERE_RE = re.compile(
    r"^\W*(?:status|type|availability|state|event|stock\s+status)\W*:\W*(?:(?:now\s+)?live(?:\s+now)?|available(?:\s+now)?|active|(?:back\s+)?in\s+stock|re-?stock(?:ed)?|on\s+sale|buyable|purchasable|pre-?order(?:\s+now|\s+open)?)\W*(?:$|[(<|]|until\b|since\b)|"
    r"\b(?:live|out|available|releasing|dropping|on\s+sale)\s+now\b|\bnow\s+(?:live|out|available|on\s+sale)\b|\b(?:is|are|went|gone|already|still)\s+(?:live|available|out\s+now)\b(?!\s+(?:on|at|from|this|next)\s+\w+day)|\blive\s+early\b|\batc\s+(?:is\s+)?(?:works?|working|live)\b|\bearly\s+(?:drop|access)\W+(?:is\s+)?live\b|\bpre-?order\s+now\b|"
    r"(?:\b(?:uk|eu|us)\s?)?\b\d{1,2}(?:\.5)?\s*(?:[(\[]\d+\+?[)\]])?\s*[-:|]?\s*\[[^\]\n]{1,20}\]\(http|\[(?:uk|eu|us)?\s?\d{1,2}(?:\.5)?\]\(http|"  # "UK 8 [ATC](...)", "[UK 8](...)"
    r"\b(?:uk|eu|us)?\s?\d{1,2}(?:\.5)?\s*[(\[](?:[1-9]\d*)\+?[)\]](?!\()", re.IGNORECASE | re.MULTILINE)  # "UK 8 (12)"
_NOT_NOW_RE = re.compile(r"\b(?:not|isn'?t|aren'?t|when|once|if|until|before|will\s+be|won'?t|be)\s+(?:\w+\s+)?$", re.IGNORECASE)
# ---- not yet -----------------------------------------------------------------------------------------------------
_LABEL = r"(?:status|state|availability|stock(?:\s+status)?|info|type|note|notes|description|details|update|event|sale|launch|release|drop)"
_SOON = r"(?:coming\s+(?:very\s+)?soon|dropping\s+soon|launching\s+soon|releasing\s+soon|upcoming(?:\s+(?:release|launch|drop))?|not\s+(?:yet\s+)?(?:been\s+)?(?:released|launched|live|on\s+sale|out)(?:\s+yet)?|not\s+(?:yet\s+available|available\s+yet))"
_NOT_YET_RE = re.compile(rf"^\W*(?:{_LABEL}(?:\s+(?:date|status))?\s*[:–-]\s*\W*)?(?:(?:this|these|it|they)(?:\s+(?:is|are)|'s|'re)?\s+)?(?:still\s+|currently\s+)?{_SOON}(?:\s*(?:to|on|at|in)\s+(?!(?:the\s+|our\s+)?(?:stores?|shops?|us|usa|eu|europe|app|website|site|front)\b)[\w!&'.]+(?:\s+[\w!&'.]+){{0,2}})?\W*$", re.IGNORECASE)
_SAID_SOON_RE = re.compile(rf"^\W*(?:status|state|availability)\W*:\W*{_SOON}\W*$", re.IGNORECASE | re.MULTILINE)
_COUNT_RE = re.compile(r"^\W*(?:total\s+)?stock(?:\s+level)?\W*:\W*\d+\+?\W*$", re.IGNORECASE | re.MULTILINE)
# ---- on that day -------------------------------------------------------------------------------------------------
_WILL_BE_RE = re.compile(r"\b(?:(?:to|will)\s+be|being|gets?)\s+(?:released|launched|dropped|available|on\s+sale|live)\b|\b(?:set|due|expected|scheduled)\s+to\s+(?:release|launch|drop|go\s+live)\b|\bwill\s+(?:release|launch|drop|go\s+live)\b|\bexpected\s+(?:release|launch|drop)\b", re.IGNORECASE)
_AHEAD = r"dropping|drops|releasing|releases|launching|launches|go(?:es|ing)\s+live|go(?:es|ing)\s+on\s+sale|landing|lands|arriving|coming"
_LABELS = r"(?:release|launch|drop|on\s?-?sale|live|sell|start(?:\s+sell)?|street|opening)\s*(?:date|day|time)(?:\s*(?:/|&|and)\s*time)?|release|launch|drop|starts?|when|opens?|start\s+time"
_SAYS_RE = re.compile(rf"(?<![\w-])(?:(?P<label>{_LABELS})(?=\s*(?:\([^)]*\))?\s*:)|(?P<ahead>{_AHEAD})|(?P<now>live|available|out|on\s+sale|released?|launch(?:ed)?|dropped|drop))(?![\w-])(?P<rest>.{{0,90}})", re.IGNORECASE)
_BARE_DATE_RE = re.compile(r"^\W*(?:date|date\s*(?:/|&|and)\s*time)\s*:(?P<rest>.*)$", re.IGNORECASE)  # it may be when the post was written, so only a day ahead counts
_DAY_FIRST_RE = re.compile(r"^[^\w<]*(?:be\s+ready(?:\s+for)?|set\s+(?:your\s+)?alarms?(?:\s+for)?)?[\s,:]*(?P<rest>.*)$", re.IGNORECASE)
_PLACE = r"(?:our\s+|the\s+)?(?:snkrs|nike(?:\s+snkrs)?|size|jd|end\.?|dsml?|footpatrol|offspring|palace|supreme|app|apps|website|web\s?site|site|launches|stores?|shops?|all|both|select(?:ed)?|via|worldwide|globally|exclusively|webstore)"
_LEAD = rf"(?:date|day|time|on|from|at|in|this|next|the|be|online|in-?store|instore|and|early|uk|gb|gmt|bst|cet|cest|is|are|due|set|to|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|{_PLACE})"
_LEADS_RE = re.compile(rf"^(?:[\s:@~\-–—,()&/!]|\b{_LEAD}(?![\w])|[^\w\s<£$€%+.'\"?])*$", re.IGNORECASE)
_AFTER_RE = re.compile(r"^\s*(?:(?:for|only)\s+)?(?:delivery|deliveries|dispatch\w*|collection|shipping|deals?|offers?|bargains?|steals?|best|sale\b|prices?|click|only|with|until|till|thr(?:ough|u)|to\b(?!\s+all)|[-–]\s*(?:mon|tue|wed|thu|fri|sat|sun))|^['’]s\b", re.IGNORECASE)
# Whatever stands before the word: then it speaks of something else
_ELSE_RE = re.compile(
    r"\b(?:deliver\w*|dispatch\w*|despatch\w*|ships?|shipping|post(?:age|ed)|collect(?:ion)?\s+(?:from|in|available)|click|chat|support|service|returns?|refunds?|restock\w*|back|sizes?|newsletter|calendar|new|next|more|weekly|other|upcoming|matching|every|all|prices?|order|codes?|offers?|deals?|"
    r"discount|sale|ends?|hours|us|usa|eu|europe|was|were|last|previous(?:ly)?|first|originally|early\s+access|check|find|get|not|never|if|when|than|\d+\s?%)\b|[£$€]", re.IGNORECASE)
_GOODS_RE = re.compile(r"^(?:\W|\b(?:status|info|type|note|notes|description|details|update|event|this|these|it|they|the|pair|pairs|shoe|shoes|sneaker|sneakers|collab\w*|collection|colou?rway|is|are|will|now|finally|officially|uk|gb|and|a|an|both|x|by|from|retro|og|week|\d{1,2})\b)*$", re.IGNORECASE)
_STAMP_RE = re.compile(r"<t:(\d{9,11})(?::[a-zA-Z])?>")
_CLOCK_RE = re.compile(r"(?<![\d./-])(\d{1,2})(?:[:.](\d\d))?\s?(am|pm)\b|(?<![\d./-])(?<![\d./-]t)([01]?\d|2[0-3]):(\d\d)(?::\d\d)?(?!\d)|\b(noon|midday)\b|\bat\s+(\d{1,2})(?![\d:./]|\s?(?:am|pm|th|st|nd|rd|stores?|shops?)\b)", re.IGNORECASE)
_ZONE_RE = re.compile(r"^\s*\(?\s*(cet|cest|edt|est|et|pdt|pst|pt)\b", re.IGNORECASE)
_AHEAD_OF_US = {"cet": 1, "cest": 1, "est": -5, "edt": -5, "et": -5, "pst": -8, "pdt": -8, "pt": -8}
_WEEKDAY_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:s?day|sday|nesday|rsday|urday|s|rs|r)?\b(?!\s*[-–&]\s*(?:mon|tue|wed|thu|fri|sat|sun)|\s+(?:to|and)\s+(?:mon|tue|wed|thu|fri|sat|sun))", re.IGNORECASE)
_DAYS_TOGETHER_RE = re.compile(r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\s*(?:[-–&]|to|and|through|thru|until|till)\s*(?:mon|tue|wed|thu|fri|sat|sun)", re.IGNORECASE)
_VAGUE_RE = re.compile(rf"^\W*(?:(?:in|early|mid|late|this|later)\b\W*)*(?:(?P<open>tbc|tba|to\s+be\s+(?:confirmed|announced)|soon|next\s+(?:week|month))|(?P<month>{_MONTH})\s*(?P<y>20\d\d)?|(?P<season>spring|summer|autumn|fall|winter)\s+(?P<y2>20\d\d))\W*$", re.IGNORECASE)
_TODAY_RE = re.compile(r"\b(today|tonight|this\s+(?:morning|afternoon|evening))\b", re.IGNORECASE)
_TOMORROW_RE = re.compile(r"\b(?:tomorrow|tmrw|tmr|tmw)\b", re.IGNORECASE)
_WITHIN_RE = re.compile(r"\bin\s+(\d{1,3})\s*(m|h|d)(?:ins?|inutes?|rs?|ours?|ays?)?\b", re.IGNORECASE)
_ISO_RE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::\d\d(?:\.\d+)?)?\s*(z)?)?", re.IGNORECASE)
_NUMBERS_RE = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2((?:20)?\d\d)(?![\d/])|(?<![\d./-])(\d{1,2})/(\d{1,2})(?![\d/.])")
_NAMED_DAY_RE = re.compile(rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+({_MONTH})|({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:]))(?:,?\s+(20\d\d))?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Coming:
    words: str  # as the shop puts it
    day: str = ""  # "2026-12-29", when it says which


def _date_in(said: str, now: datetime, labelled: bool) -> tuple[date, time | None, int, int] | None:
    """(the day a statement names, its hour if the two are written as one, where it starts and ends). Without a year the nearest of that name:
    "26 December" on the 28th was two days ago."""
    today = now.date()
    nearest = lambda month, day: min((date(today.year + n, month, day) for n in (-1, 0, 1)), key=lambda d: abs((d - today).days))  # noqa: E731
    try:
        if m := _ISO_RE.search(said):
            if m[4] is None:
                return date(int(m[1]), int(m[2]), int(m[3])), None, m.start(), m.end()
            at = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), tzinfo=ZoneInfo("UTC") if m[6] else LONDON).astimezone(LONDON)
            return at.date(), at.time(), m.start(), m.end()
        if m := _NAMED_DAY_RE.search(said):
            month, day = _MONTHS.index((m[2] or m[3])[:3].lower()) + 1, int(m[1] or m[4])
            return date(int(m[5]), month, day) if m[5] else nearest(month, day), None, m.start(), m.end()
        if m := _NUMBERS_RE.search(said):
            day, month = int(m[1] or m[5]), int(m[3] or m[6])
            if month > 12 >= day:
                day, month = month, day  # "12/31/2026", as Americans write it
            if m[4]:
                return date(int(m[4]) + (2000 if len(m[4]) == 2 else 0), month, day), None, m.start(), m.end()
            if labelled and "date" in labelled or day > 12 and month <= 12 and (day, month) != (24, 7):  # "Drop: 2/4" is the second of four
                return nearest(month, day), None, m.start(), m.end()
    except (ValueError, OverflowError):  # 31 February
        pass
    return None


def _hour_in(said: str) -> tuple[time, int] | None:
    """(the hour, how many hours that clock is ahead of ours)."""
    if (m := _CLOCK_RE.search(said)) is None:
        return None
    if m[6]:
        return time(12, 0), 0
    hour, minute = int(m[1] or m[4] or m[7]), int(m[2] or m[5] or 0)
    if m[3]:
        hour = hour % 12 + (12 if m[3].lower() == "pm" else 0)
    zone = _ZONE_RE.match(said[m.end():])
    return (time(hour, minute), _AHEAD_OF_US[zone[1].lower()] if zone else 0) if hour < 24 and minute < 60 else None


def _when(rest: str, kind: str, now: datetime) -> tuple[bool, str] | None:
    """(whether that is still to come, the day) for what stands behind "dropping". None when it names no time. ``kind``: the label it stands
    behind, "ahead" for "dropping", "now" for a word like "live", which without an hour or a day to come says that it is there."""
    today, clock = now.date(), _hour_in(rest)

    def told(day: date, start: int, end: int, hour: time | None = None, default: time = OPENS) -> tuple[bool, str] | None:
        if not _LEADS_RE.match(_CLOCK_RE.sub(" ", rest[:start])) or _AFTER_RE.match(_CLOCK_RE.sub(" ", rest[end:]).lstrip(" ,") if clock else rest[end:]):
            return None
        at = datetime.combine(day, hour or (clock[0] if clock else default), LONDON) - timedelta(hours=0 if hour or not clock else clock[1])
        return at > now, at.date().isoformat()

    try:
        if m := _STAMP_RE.search(rest):
            at = datetime.fromtimestamp(int(m[1]), LONDON)
            return (at > now, at.date().isoformat()) if at.year < 2100 and _LEADS_RE.match(_CLOCK_RE.sub(" ", rest[:m.start()])) else None
        if m := _WITHIN_RE.search(rest):
            at = now + timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m[2].lower()]: int(m[1])})
            return (True, at.date().isoformat()) if _LEADS_RE.match(rest[:m.start()]) else None
        if found := _date_in(rest, now, kind):
            return told(found[0], found[2], found[3], found[1], RELEASED if kind not in ("ahead", "now") else OPENS)
        if m := _TOMORROW_RE.search(rest):
            return told(today + timedelta(days=1), m.start(), m.end())
        if m := _TODAY_RE.search(rest):
            return (False, today.isoformat()) if kind == "now" and clock is None else told(today, m.start(), m.end())
        if _DAYS_TOGETHER_RE.search(rest):
            return None  # "Friday to Monday": a sale
        if m := _WEEKDAY_RE.search(rest):
            return told(today + timedelta(days=(_WEEKDAYS.index(m[1].lower()) - today.weekday()) % 7), m.start(), m.end())
        if clock is not None:
            m = _CLOCK_RE.search(rest)
            return told(today, m.start(), m.end())
        if kind != "now" and (m := _VAGUE_RE.match(rest)):
            if m["month"]:
                month = _MONTHS.index(m["month"][:3].lower()) + 1
                return ((int(m["y"]), month) > (today.year, today.month) if m["y"] else 0 < (month - today.month) % 12 < 7), ""
            return bool(m["open"]) or int(m["y2"]) > today.year, ""
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _is_there(text: str) -> bool:
    """The post says that it can be bought now, or gives its sizes with their links or numbers."""
    return any(not _NOT_NOW_RE.search(text[max(0, m.start() - 24):m.start()].rsplit("\n", 1)[-1]) for m in _THERE_RE.finditer(text))


def _without(title: str, said: str) -> str:
    """The statement without the goods' own name in front: "Air Jordan 4 Bin 23 releases 30 December"."""
    words = {w for w in re.findall(r"[a-z0-9]+", (title or "").lower())} - {"drop", "live", "out", "release", "launch"}
    parts = said.split()
    while parts and re.sub(r"[^a-z0-9]", "", parts[0].lower()) in words | {"", "x", "retro", "og"}:
        parts.pop(0)
    return " ".join(parts)


def _read(said: str, now: datetime) -> tuple[bool, str] | None:
    """What one statement says of the day, or None."""
    said = _WILL_BE_RE.sub("releasing", said)
    if m := _BARE_DATE_RE.match(said):
        found = _when(m["rest"], "date", now)
        return found if found is not None and found[0] and found[1] > now.date().isoformat() else None
    for m in _SAYS_RE.finditer(said):
        before = re.split(r"[,:;–—]|\s-\s", said[:m.start()])[-1]
        kind = "label " + m["label"].lower() if m["label"] else "ahead" if m["ahead"] else "now"
        if _ELSE_RE.search(before) or kind != "ahead" and not _GOODS_RE.match(before):
            continue
        rest = re.sub(r"^\s*\((?:uk|gb|gmt)[^)]*\)", " ", m["rest"], flags=re.IGNORECASE)
        if (found := _when(rest, kind, now)) is not None and (found[1] or found[0] and _GOODS_RE.match(before)):  # "UK link coming soon" is about a link
            return found
    # the day first: "Tomorrow 11am - Palace x Oakley", "<t:...> on Size?"
    rest = _DAY_FIRST_RE.match(said)["rest"]
    if (_STAMP_RE.match(rest) or _hour_in(rest) and (_TOMORROW_RE.match(rest) or _WEEKDAY_RE.match(rest) or rest != said and _CLOCK_RE.match(rest))) and not _ELSE_RE.search(re.sub(r"\b(?:stores?|all|size)\b", " ", rest)):
        found = _when(rest, "ahead", now)
        return found if found is not None and found[0] else None
    return None


def still_to_come(title: str, text: str, now: datetime | None = None, known_day: str = "") -> Coming | None:
    """The shop's own words for a day that is still ahead, or None when it is there, gone, or nothing is said. ``known_day``: the day this very
    page was announced for earlier; a post that says neither that it is there nor when it comes is still about that."""
    text, now = text or "", (now or datetime.now(LONDON)).astimezone(LONDON)
    said_soon = bool(_SAID_SOON_RE.search(text))  # "Status: Coming Soon", "Stock: 1240": loaded, and not on sale
    if says_on_sale(_COUNT_RE.sub("", text) if said_soon else text) or _is_there(text) and not said_soon:
        return None
    soon = None
    lines = re.sub(r"(?im)^(\W*(?:release|launch|drop)\s+date\W*)\n", r"\1: ", re.sub(r"(?i)\bsize\?", "size", _LINK_RE.sub(" ", text)))
    for said in (part for line in lines.split("\n") if not _NOT_ABOUT_RE.match(line) for part in _STATEMENT_RE.split(line)):
        said = _MARKS_RE.sub(" ", " ".join((said or "").replace(title or "\0", " ").split())[:300]).strip()
        if not said:
            continue
        bare = _without(title, said) or said
        if (found := _read(bare, now)) is not None:
            if not found[0]:
                return None  # that day was yesterday
            if not found[1]:
                soon = soon or Coming(said[:90])  # "Coming soon", and the next line may say when
                continue
            words = _STAMP_RE.sub(lambda s: f"{datetime.fromtimestamp(int(s[1]), LONDON):%A %-d %B, %H:%M}" if int(s[1]) < 4_000_000_000 else "", said)
            return Coming(words[:90], found[1])
        if soon is None and _NOT_YET_RE.match(bare):
            soon = Coming(said[:90])
    if soon is None and now.date().isoformat() < known_day <= (now.date() + timedelta(days=REMEMBERED)).isoformat():
        soon = Coming(f"It was announced for {date.fromisoformat(known_day):%A %-d %B}", known_day)
    return None if is_sold_out(text) and not (soon and soon.day) else soon
