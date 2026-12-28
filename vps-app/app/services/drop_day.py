"""Whether a shoe or garment is still to come out, by the words of its post: "Dropping Friday 11am", "Release Date: 29 December 2026".

The answer decides three things that must never disagree: such a post gets no price check and no "buy" (nobody can), its notice says so, and
the post of the day itself is no repeat of it. So everything asks here. A post that says it is in stock is never one of a drop to come, and
what it says of its delivery, its sizes or the shop's other drops says nothing about this one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services.stock_words import _BY_NUMBER_RE, _MONTH, _MONTHS, announced, is_sold_out, says_on_sale

LONDON = ZoneInfo("Europe/London")
OPENS = time(11, 0)  # when nearly every British drop opens. "Dropping today" without an hour is still to come until then
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_STATEMENT_RE = re.compile(r"\n|(?<=[a-z\d)][.!?;])\s|\s[|•·]\s")
_LINK_RE = re.compile(r"https?://\S+|\]\([^)]*\)")
# What speaks of something else than the day it goes on sale
_ELSE_RE = re.compile(
    r"\b(?:deliver\w*|dispatch\w*|despatch\w*|shipp?\w*|post(?:age|ed)|arriv\w+|collect\w*|chat|support|returns?|refunds?|restock\w*|back\s+(?:in|on)|sizes?|(?:uk|eu|us)\s?\d{1,2}(?:\.5)?\s+(?:is\s+)?not|newsletter|"
    r"sign\s+up|calendar|view\s+(?:all|upcoming)|(?:new|next|more|weekly|other|upcoming)\s+(?:drops|releases|launches|drop)|every|price\s+drop|order\s+(?:by|now|before)|ends?|sale\s+(?:ends|starts)|open(?:ing)?\s+(?:hours|times)|store|"
    r"was|were|released|launched|dropped|went)\b", re.IGNORECASE)
_WILL_BE_RE = re.compile(r"\b(?:(?:to|will)\s+be|being|gets?)\s+(?:released|launched|dropped)\b", re.IGNORECASE)
_NOT_RELEASED_RE = re.compile(r"\bnot\s+(?:yet\s+)?(?:been\s+)?(?:released|launched)\b(?:\s+yet)?(?!\s+in\b)", re.IGNORECASE)
_NOT_YET_RE = re.compile(r"\bcoming\s+soon\b|\bupcoming\b|\bnot\s+(?:yet\s+)?(?:released|live|on\s+sale|out|available\s+(?:yet|until))\b(?:\s+yet)?|\bnot\s+yet\s+available\b", re.IGNORECASE)
_VERB = r"(?:drop(?:s|ping)?|releas(?:es|ing|e)|launch(?:es|ing)?|go(?:es|ing)?\s+live|live|available|out|on\s+sale|coming|lands?|landing|opens?|opening|released|launched|dropped)"
_SAYS_RE = re.compile(rf"(?<![\w-]){_VERB}(?![\w-])(?P<rest>.{{0,70}})", re.IGNORECASE)
_NOW_ONLY_RE = re.compile(r"^(?:live|available|out|on\s+sale)$", re.IGNORECASE)  # "Out today": it is there
_STAMP_RE = re.compile(r"<t:(\d{9,11})(?::[a-zA-Z])?>")
_CLOCK_RE = re.compile(r"(?<![\d./-])(\d{1,2})(?:[:.](\d\d))?\s?(am|pm)\b|(?<![\d./-])([01]?\d|2[0-3]):(\d\d)(?!\d)|\b(noon|midday)\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:s?day|sday|nesday|rsday|urday|s|rs|r)?\b(?!\s*[-–&]|\s+(?:to|and)\s+(?:mon|tue|wed|thu|fri|sat|sun))", re.IGNORECASE)
_TODAY_RE = re.compile(r"\b(today|tonight|this\s+(?:morning|afternoon|evening))\b", re.IGNORECASE)
_TOMORROW_RE = re.compile(r"\btomorrow\b", re.IGNORECASE)
_NAMED_DAY_RE = re.compile(rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+({_MONTH})|({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:]))(?:,?\s+(20\d\d))?\b", re.IGNORECASE)
_LEADS_RE = re.compile(r"^[\s:*_~\-–—,(]*(?:(?:date|day|time|on|from|at|this|next|the|in|be|online|in-?store|early|exclusively|uk|gb|gmt|is|are|due|set|for|to|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|@)\b[\s:*_~\-–—,(]*)*$", re.IGNORECASE)


@dataclass(frozen=True)
class Coming:
    words: str  # as the shop puts it
    day: str = ""  # "2026-12-29", when it says which


def _date_in(said: str, today: date) -> tuple[date, int] | None:
    """The day a statement names, and where. Without a year the nearest of that name: "26 December" on the 28th was two days ago."""
    if m := _BY_NUMBER_RE.search(said):
        year, month, day = m["y"] or m["y2"], int(m["m"] or m["m2"]), int(m["d"] or m["d2"])
    elif m := _NAMED_DAY_RE.search(said):
        year, month, day = m[5], _MONTHS.index((m[2] or m[3])[:3].lower()) + 1, int(m[1] or m[4])
    else:
        return None
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day), m.start()
        return min((date(today.year + n, month, day) for n in (-1, 0, 1)), key=lambda d: abs((d - today).days)), m.start()
    except ValueError:  # "11.30", 29 February
        return None


def _hour_in(said: str) -> time | None:
    if (m := _CLOCK_RE.search(said)) is None:
        return None
    if m[6]:
        return time(12, 0)
    hour, minute = int(m[1] or m[4]), int(m[2] or m[5] or 0)
    if m[3]:
        hour = hour % 12 + (12 if m[3].lower() == "pm" else 0)
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _when(rest: str, verb: str, now: datetime) -> tuple[bool, str] | None:
    """(whether that is still to come, the day) for what stands behind "dropping". None when it names no time."""
    today, hour = now.date(), _hour_in(rest)
    not_yet = lambda: now.time() < (hour or OPENS)  # noqa: E731
    if m := _STAMP_RE.search(rest):
        at = datetime.fromtimestamp(int(m[1]), LONDON)
        return at > now, at.date().isoformat()
    if (found := _date_in(rest, today)) is not None and _LEADS_RE.match(rest[:found[1]]):
        day = found[0]
        return day > today or day == today and not_yet(), day.isoformat()
    if (m := _TOMORROW_RE.search(rest)) and _LEADS_RE.match(rest[:m.start()]):
        return True, (today + timedelta(days=1)).isoformat()
    if (m := _TODAY_RE.search(rest)) and _LEADS_RE.match(_CLOCK_RE.sub("", rest[:m.start()])):
        return (hour is not None or _NOW_ONLY_RE.match(verb) is None) and not_yet(), today.isoformat()
    if (m := _WEEKDAY_RE.search(rest)) and _LEADS_RE.match(_CLOCK_RE.sub("", rest[:m.start()])):
        ahead = (_WEEKDAYS.index(m[1].lower()) - today.weekday()) % 7
        return ahead > 0 or not_yet(), (today + timedelta(days=ahead)).isoformat()
    if hour is not None and _LEADS_RE.match(rest[:_CLOCK_RE.search(rest).start()]):
        return not_yet(), today.isoformat()
    return None


def still_to_come(title: str, text: str, now: datetime | None = None) -> Coming | None:
    """The shop's own words for a day that is still ahead, or None when it is there, gone, or nothing is said."""
    if says_on_sale(text):
        return None
    now = (now or datetime.now(LONDON)).astimezone(LONDON)
    soon = None
    for said in _STATEMENT_RE.split(_LINK_RE.sub(" ", text or "")):
        said = _NOT_RELEASED_RE.sub("not live yet", " ".join((said or "").replace(title or "\0", " ").split())[:300])
        if not said or _ELSE_RE.search(_WILL_BE_RE.sub(" ", said)):
            continue
        for m in _SAYS_RE.finditer(_WILL_BE_RE.sub("releasing", said)):
            found = _when(m["rest"], m[0][:len(m[0]) - len(m["rest"])], now)
            if found is not None and found[0]:
                return None if is_sold_out(text) and not found[1] else Coming(_STAMP_RE.sub(lambda s: f"{datetime.fromtimestamp(int(s[1]), LONDON):%A %-d %B, %H:%M}", said)[:90], found[1])
            if found is not None:
                return None  # that day was yesterday
        if soon is None and _NOT_YET_RE.search(said):
            soon = Coming(said[:90])
    if soon is None and announced(text):
        soon = Coming("Coming soon")
    return None if is_sold_out(text) else soon
