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
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.services.streetwear import read as read_worn
from app.services.stock_words import _MONTH, _MONTHS, is_sold_out, says_on_sale

LONDON = ZoneInfo("Europe/London")
OPENS = time(11, 0)  # when nearly every British drop opens. "Dropping today" without an hour is still to come until then
EVENING = time(18, 0)  # "tonight" without an hour
RELEASED = time(8, 0)  # what only has a release date of today: the launch pages open at 8
REMEMBERED = 21  # days ahead for which an earlier announcement counts: a date read wrongly must not keep a page quiet for months
EARLY = timedelta(minutes=10)  # a shop's page goes up some seconds or minutes before its hour, and the monitor posts it once
TITLE_READ = 400  # letters of a title that are looked at: a typed post without a line break is its own title
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_STATEMENT_RE = re.compile(r"(?<=[a-z\d)>][.!?;])\s|\s[|•·]\s", re.IGNORECASE)
_LINK_RE = re.compile(r"https?://\S+|\]\([^)]*\)")
_MARKS_RE = re.compile(r"[*_`~#]+(?!\d)|^[^\w<@&(+-]+")
_RUNS_RE = re.compile(r"([^\w\s]{1,3}?[ \t]?)\1{3,}")
_RUN_RE = re.compile(r"([^\w\s])\1{2,}")  # "LIVE!!!!!!!!!!" says no more than "LIVE!"
_NOT_ABOUT_RE = re.compile(r"^\W*(?:footer|detected|time|author|url|title|price|reviews?|season|sku|estimated)\b[^:\n]{0,20}:", re.IGNORECASE)
_A_SIZE = r"(?:(?:(?:uk|eu|us)\s?\d{1,2}|[2-9]|1[0-6]|3[5-9]|4\d)(?:\.5)?|x{0,3}s|m|x{0,4}l|[2-5]xl|small|medium|large|x-?(?:small|large)|one\s+size)"
_SIZE = rf"(?<![\w'’.£-]){_A_SIZE}"
# ---- it is there -------------------------------------------------------------------------------------------------
_THERE_RE = re.compile(
    r"^[^\w\n]*(?:status|type|availability|state|event|stock\s+status|release|launch|drop|info)\W*:\W*(?:(?:now\s+)?live(?:\s+now)?|available(?:\s+now)?|(?:back\s+)?in\s+stock|re-?stock(?:ed)?|on\s+sale|buyable|purchasable|pre[-\s]?orders?(?:\s+(?:now|open|live|available))*)\W*(?:$|[(<|]|until\b|since\b)|"
    r"\b(?:live|out|available|releasing|dropping|on\s+sale|online|in[\s-]?stores?(?:\s+and\s+online)?)\s+now\b|\bnow\s+(?:live|out|available|on\s+sale)\b|\b(?:is|are|went|gone|already|still)\s+(?:live|available|out\s+now)\b(?!\s+(?:on|at|from|this|next)\s+\w+day)|\blive\s+early\b|\batc\s+(?:is\s+)?(?:works?|working|live)\b|\bearly\s+(?:drop|access)\W+(?:is\s+)?live\b|\bpre[-\s]?order\s+now\b|\b(?:pre[-\s]?orders?\s+(?:is\s+|are\s+)?(?:now\s+)?(?:open|live|available)|(?:available|open|up)\s+(?:to|for)\s+pre[-\s]?orders?)\b(?!\s*:?\s+(?:soon\b|(?:(?:on|at|from|in|by|this|next|the)\s+)*(?:\d|<t:|tom|tmr|tmw|next|week|month|(?:mon|tue|wed|thu|fri|sat|sun)\w*day\b|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d|(?:today|tonight)\b.{0,16}\d)))|"
    r"^[^\w\n]*(?:(?:description|details|info|type|note)\s*:\W*)?pre[-\s]?orders?(?:\s+launch)?\W*$|"
    rf"{_SIZE}\s*(?:[(\[]\d+\+?[)\]])?\s*[-:|]?\s*\[[^\]\n]{{1,20}}\]\(http|\[{_SIZE}\]\(http", re.IGNORECASE | re.MULTILINE)  # "UK 8 [ATC](...)", "[M](...)"
# Sizes with what is left of each, or Nike's "ACTIVE": a page that is loaded beforehand has them too, so "drops 8am tomorrow" says more
_COUNTED_RE = re.compile(
    rf"^[^\w\n]*(?:status|state)\W*:\W*active\W*$|{_SIZE}\s*[(\[](?:[1-9]\d*)\+?[)\]](?!\()|{_SIZE}\s*[-:]\s*(?:high|medium|low|in\s+stock|available|\d+\s+left)\b|(?:{_SIZE}\s*[-:]\s*[1-9]\d{{0,3}}\s*(?:[/|,\n]\s*|$)){{2}}|"
    rf"(?:🟢|✅|🟩|:green_circle:|:white_check_mark:)[^\w\n🟢✅🟩:]{{0,6}}{_A_SIZE}(?!\w)", re.IGNORECASE | re.MULTILINE)
_NOT_NOW_RE = re.compile(r"\b(?:page|countdown|timer|links?|draws?|raffles?|sign-?ups?|registration|entries|queue|waiting\s+room)\s+$|\b(?:not|isn'?t|aren'?t|when|once|if|until|before|will\s+be|won'?t|be)\s+(?:\w+\s+)?$", re.IGNORECASE)
# ---- not yet -----------------------------------------------------------------------------------------------------
_LABEL = r"(?:status|state|availability|stock(?:\s+status)?|info|type|note|notes|description|details|update|event|sale|launch|release|drop)"
_SOON = r"(?:coming\s+(?:very\s+)?soon|dropping\s+soon|launching\s+soon|releasing\s+soon|upcoming(?:\s+(?:release|launch|drop))?|not\s+(?:yet\s+)?(?:been\s+)?(?:released|launched|live|on\s+sale|out)(?:\s+yet)?|not\s+(?:yet\s+available|available\s+yet))"
_NOT_YET_RE = re.compile(rf"^\W*(?:{_LABEL}(?:\s+(?:date|status))?\s*[:–-]\s*\W*)?(?:(?:this|these|it|they)(?:\s+(?:is|are)|'s|'re)?\s+)?(?:still\s+|currently\s+)?{_SOON}(?:\s*(?:to|on|at|in)\s+(?!(?:the\s+|our\s+)?(?:stores?|shops?|us|usa|eu|europe|app|website|site|front)\b)[\w!&'.]+(?:\s+[\w!&'.]+){{0,2}})?\W*$", re.IGNORECASE)
_SAID_SOON_RE = re.compile(rf"^[^\w\n]*(?:status|state|availability)\W*:\W*(?:{_SOON}|preview|hold|loaded)\W*(?:$|[|–-]\s)", re.IGNORECASE | re.MULTILINE)
_COUNT_RE = re.compile(r"^[^\w\n]*(?:total\s+)?stock(?:\s+level)?\W*:\W*\d[\d,]*\+?\s*(?:pairs?|units?|pcs|pieces|items)?\W*$", re.IGNORECASE | re.MULTILINE)
_CLOCKS = "⏰⏱⏲🕐🕑🕒🕓🕔🕕🕖🕗🕘🕙🕚🕛"
_DAY = r"(?:today|tonight|tomorrow|tmrw|(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
# ---- on that day -------------------------------------------------------------------------------------------------
_WILL_BE_RE = re.compile(r"\b(?:(?:to|will)\s+be|being|gets?)\s+(?:released|launched|dropped|available|on\s+sale|live)\b|\b(?:set|due|expected|scheduled)\s+to\s+(?:release|launch|drop|go\s+live)\b|\bwill\s+(?:release|launch|drop|go\s+live)\b|\bexpected\s+(?:release|launch|drop)\b", re.IGNORECASE)
_AHEAD = r"dropping|drops|releasing|releases|launching|launches|go(?:es|ing)\s+live|go(?:es|ing)\s+on\s+sale|landing|lands|arriving|coming|pre[-\s]?orders?\s+(?:opens?|starts?|begins?|launch(?:es)?|(?:go(?:es)?\s+)?live)|go\s+live|go\s+on\s+sale"
_LABELS = r"upcoming\s+(?:restock|release|drop|launch)|(?:release|launch|drop|on\s?-?sale|live|sell|start(?:\s+sell)?|street|opening|preview)\s*(?:date|day|time)(?:\s*(?:/|&|and)\s*time)?|release|launch|drop|starts?|when|opens?|start\s+time|preview\s+(?:to|until|ends?)"
_SAYS_RE = re.compile(rf"(?<![\w-])(?:(?P<label>{_LABELS})(?=\s*(?:\([^)]*\))?\s*:)|(?P<ahead>{_AHEAD})|(?P<now>live|available|out|on\s+sale|released?|launch(?:ed)?|dropped|drop))(?![\w-])(?=(?P<rest>.{{0,90}}))", re.IGNORECASE)
_A_DATE = rf"(?:(?:this|next|on|at)\s+)?(?:\d|<t:|tomorrow\b|tmrw?\b|tmw\b|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b|{_MONTH}\b)"
_CALENDAR_RE = re.compile(rf"^\W*(?:(?:description|info|details)\s*:\W*)?[📅📆🗓][^\w<]*(?={_A_DATE})", re.IGNORECASE)
_BARE_DATE_RE = re.compile(r"^\W*(?:date|date\s*(?:/|&|and)\s*time)\s*:(?P<rest>.*)$", re.IGNORECASE)  # it may be when the post was written, so only a day ahead counts
_DAY_FIRST_RE = re.compile(r"^[^\w<]*(?:(?:description|info|details|note|event|status|update)\s*:[^\w<]*)?(?:be\s+ready(?:\s+for)?|(?:set|mark)\s+(?:your\s+)?(?:alarms?|calendars?)(?:\s+for)?|when|online|uk)?[\s,:]*(?P<rest>.*)$", re.IGNORECASE)
_PLACE = r"(?:our\s+|the\s+)?(?:snkrs|nike(?:\s+snkrs)?|size|jd|end\.?|dsml?|footpatrol|offspring|palace|supreme|app|apps|website|web\s+site|site|launches|stores?|shops?|all|both|select(?:ed)?|via|worldwide|globally|exclusively|webstore)"
_LEAD = rf"(?:buy|purchase|(?:pre[-\s]?)?order|shop|date|day|time|on|from|at|in|this|next|the|be|online|in-?store|instore|and|early|uk|gb|gmt|bst|cet|cest|is|are|due|set|to|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|{_PLACE})"
_LEADS_RE = re.compile(rf"^(?:[^\w<£$€%+.'\"?]|\b{_LEAD}(?![\w]))*+$", re.IGNORECASE)  # (never two ways to read the same mark: that took minutes)
_AFTER_RE = re.compile(r"^\s*(?:(?:for|only)\s+)?(?:delivery|deliveries|dispatch\w*|collection|shipping|deals?|offers?|bargains?|steals?|best|sale\b|prices?|click|only|with|in\s+(?:asia|japan|china|korea|australia|europe|north\s+america|(?:the\s+)?(?:us|usa|states|eu)\b)|until|till|thr(?:ough|u)|to\b(?!\s+all)|[-–]\s*(?:mon|tue|wed|thu|fri|sat|sun|\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|\d{1,2}[/.]\d))|^['’]s\b", re.IGNORECASE)
# A calendar or a clock in such a post stands for the end of its offer ...
_OFFER_RE = re.compile(r"\b(?:today|one\s+day)\s+only\b|\d\s?%\s*off\b|[£$€]\s?\d+(?:\.\d\d)?\s*off\b|\bhalf\s+price\b|(?<!retail\s)\bwas\s+[£$€]\s?\d[\d.]*(?![\d.]|\s+(?:last|back|before)\b)|\bat\s+(?:the\s+)?checkout\b|\bnext[\s-]day\s+delivery\b|\bvouchers?\b|\blast\s+chance\b(?!\s+(?:to\s+)?(?:enter|sign|register|join))|\breduced\s+(?:from|to)\b|\bflash\s+(?:deal|sale)\b|\bprice\s+drop\b|\bcut[-\s]?off\b|\b(?:use|apply)\s+(?-i:[A-Z]{3,}\d{1,2})\b|\border\s+(?:by|before|within)\b|"
                       r"(?<!style\s)(?<!product\s)\bcode\b\W{0,3}(?-i:(?![A-Z]{1,2}\d{4})[A-Z]+\d+|[A-Z]{5,})\b(?!-\d)", re.IGNORECASE)
# ... or where the line above or the one below says so
_ENDS_RE = re.compile(r"\b(?:ends|ending|end\s+(?:of|on|at|date)|expir\w+|valid|until|till|promo\w*|discount|closes?|closing|sale(?<!on\ssale)|code)\b(?!\s+(?:sold\s+out|launch|release|then|spring|summer|autumn|winter|(?:is\s+)?(?:needed|required|necessary)|\W{0,3}[A-Z]{1,2}\d{4}|\W+tbc))(?<!style\scode)(?<!product\scode)", re.IGNORECASE)
_NONE_RE = re.compile(r"\b(?:no|not|won['’]?t|without|never)\b", re.IGNORECASE)
_NO_OFFER_RE = re.compile(r"\b(?:no|not|won['’]?t|without|never|don['’]?t|raffles?|draws?|ballot|entry|entries|password|instagram|insta|discord)\b", re.IGNORECASE)
# Whatever stands before the word: then it speaks of something else
_ELSE_RE = re.compile(
    r"\b(?:deliver\w*|dispatch\w*|despatch\w*|ships?|shipping|post(?:age|ed)|collect(?:ion)?\s+(?:from|in|available)|click|chat|support|service|returns?|refunds?|restock\w*|back|sizes?|newsletter|calendar|new|next|more|weekly|other|upcoming|matching|every|all|prices?|order|codes?|offers?|deals?|"
    r"discount|sale|ends?|hours|us|usa|eu|europe|was|were|last|previous(?:ly)?|first|originally|early\s+access|raffles?|draws?|entries|entry|clos(?:es?|ing)|check|find|get|not|never|if|when|than|\d+\s?%)\b|[£$€]", re.IGNORECASE)
_GOODS_RE = re.compile(r"^(?:\W|\b(?:status|info|type|note|notes|description|details|update|event|this|these|it|they|the|pair|pairs|shoe|shoes|sneaker|sneakers|collab\w*|collection|colou?rway|is|are|will|now|finally|officially|uk|gb|and|a|an|both|x|by|from|retro|og|week|\d{1,2})\b)*+$", re.IGNORECASE)
_STAMP_RE = re.compile(r"<t:(\d{9,11})(?::[a-zA-Z])?>")
_CLOCK_RE = re.compile(r"(?<![\d./-])(\d{1,2})(?:[:.](\d\d))?\s?(am|pm)\b|(?<![\d./-])(?<![\d./-]t)([01]?\d|2[0-3]):(\d\d)(?::\d\d)?(?!\d)|\b(noon|midday|midnight)\b|\bat\s+(\d{1,2})(?![\d:./]|\s?(?:am|pm|th|st|nd|rd|stores?|shops?)\b)", re.IGNORECASE)
_ZONE_RE = re.compile(r"^\s*\(?\s*(cet|cest|edt|est|et|pdt|pst|pt)\b", re.IGNORECASE)
_AHEAD_OF_US = {"cet": 1, "cest": 1, "est": -5, "edt": -5, "et": -5, "pst": -8, "pdt": -8, "pt": -8}
_WEEKDAY_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:s?day|sday|nesday|rsday|urday|s|rs|r)?\b(?!\s*[-–&]\s*(?:mon|tue|wed|thu|fri|sat|sun)|\s+(?:to|and)\s+(?:mon|tue|wed|thu|fri|sat|sun))", re.IGNORECASE)
_DAYS_TOGETHER_RE = re.compile(r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\s*(?:[-–&]|to|and|through|thru|until|till)\s*(?:mon|tue|wed|thu|fri|sat|sun)", re.IGNORECASE)
_VAGUE_RE = re.compile(rf"^\W*(?:(?:in|early|mid|late|this|later)\b\W*)*(?:(?P<open>tbc|tba|to\s+be\s+(?:confirmed|announced)|soon|next\s+(?:week|month))|(?P<month>{_MONTH})\s*(?P<y>20\d\d)?|(?P<season>spring|summer|autumn|fall|winter)\s+(?P<y2>20\d\d))\W*$", re.IGNORECASE)
_TODAY_RE = re.compile(r"\b((?:later\s+)?today|tonight|this\s+(?:morning|afternoon|evening))\b", re.IGNORECASE)
_NIGHT_RE = re.compile(r"\b(?:tonight|this\s+(?:evening|afternoon)|later\s+today|midnight)\b", re.IGNORECASE)
_LATER_RE = re.compile(r"\b(?:tonight|this\s+evening|later\s+today)\b", re.IGNORECASE)
_THIS_DAY_RE = re.compile(r"\b(?:today|this\s+(?:morning|afternoon))\b", re.IGNORECASE)
_TOMORROW_RE = re.compile(r"\b(?:tomorrow|tmrw|tmr|tmw)\b", re.IGNORECASE)
_WITHIN_RE = re.compile(r"\bin\s+(\d{1,3})\s*(m|h|d)(?:ins?|inutes?|rs?|ours?|ays?)?\b(?:[\s,]*(\d{1,2})\s*h(?:rs?|ours?)?\b)?(?:[\s,]*(\d{1,2})\s*m(?:ins?|inutes?)?\b)?", re.IGNORECASE)  # "in 2d 4h 12m"
_ISO_RE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::\d\d(?:\.\d+)?)?\s*(z)?)?", re.IGNORECASE)
_NUMBERS_RE = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2((?:20)?\d\d)(?![\d/])|(?<![\d./-])(\d{1,2})/(\d{1,2})(?![\d/.])")
_NAMED_DAY_RE = re.compile(rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+({_MONTH})|({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:]))(?:,?\s+(20\d\d))?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Coming:
    words: str  # as the shop puts it
    at: str = ""  # "2026-12-29T11:00", when it says which day. Without an hour the usual one
    hour_said: bool | None = None  # whether the hour is the shop's own. None: as this page said before

    @property
    def day(self) -> str:
        return self.at[:10]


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
            if month > 12 >= day or m[4] and re.match(r",?\s+\d{1,2}:\d\d:\d\d\s?[AP]M\b", said[m.end():]) and "0" not in (m[1][0], m[3][0]):
                day, month = month, day  # "12/31/2026", or "1/2/2027, 8:00:00 AM", as Americans write it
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
        return time(0 if m[6].lower() == "midnight" else 12, 0), 0
    hour, minute = int(m[1] or m[4] or m[7]), int(m[2] or m[5] or 0)
    if m[3]:
        hour = hour % 12 + (12 if m[3].lower() == "pm" else 0)
    zone = _ZONE_RE.match(said[m.end():])
    return (time(hour, minute), _AHEAD_OF_US[zone[1].lower()] if zone else 0) if hour < 24 and minute < 60 else None


def _names_hour(said: str) -> bool:
    """Whether a statement gives the hour, and not only the day ("Release Date: 31 December", "in 3 days")."""
    return bool(_hour_in(said) or _STAMP_RE.search(said) or (m := _WITHIN_RE.search(said)) and (m[2].lower() != "d" or m[3] or m[4]) or (m := _ISO_RE.search(said)) and m[4])


def _when(rest: str, kind: str, now: datetime, opens: time = OPENS, past: bool = False) -> tuple[bool, str] | None:
    """(whether that is still to come, the day and hour) for what stands behind "dropping". None when it names no time. ``kind``: the label it stands
    behind, "ahead" for "dropping", "now" for a word like "live", which without an hour or a day to come says that it is there. ``past``: "dropped"."""
    today, clock = now.date(), _hour_in(rest)
    if clock and clock[0] >= time(23, 45):
        return None  # "11:59pm" ends something. Nothing opens then

    def told(day: date, start: int, end: int, hour: time | None = None, default: time = opens) -> tuple[bool, str] | None:
        if not _LEADS_RE.match(_CLOCK_RE.sub(" ", rest[:start])) or _AFTER_RE.match(_CLOCK_RE.sub(" ", rest[end:]).lstrip(" ,") if clock else rest[end:]):
            return None
        at = datetime.combine(day, hour or (clock[0] if clock else default), LONDON) - timedelta(hours=0 if hour or not clock else clock[1])
        return at > now, f"{at:%Y-%m-%dT%H:%M}"

    def coming(at: tuple[bool, str] | None) -> tuple[bool, str] | None:
        """"Midnight" and "tonight 00:01" are the coming night's, "Dropping at 8am" in the evening is tomorrow's. "Dropped at 8am" was today, and so was
        "Release time: 08:00"."""
        if at is None or at[0] or clock is None or past:
            return at
        then = datetime.fromisoformat(at[1]).replace(tzinfo=LONDON)
        night = clock[0].hour == 0 and now - then >= timedelta(hours=1) and (kind == "ahead" or now.hour >= 12 or bool(_LATER_RE.search(rest)))
        if not night and (kind != "ahead" or _THIS_DAY_RE.search(rest) or now - then < timedelta(hours=8)):
            return at
        return True, f"{then + timedelta(days=1):%Y-%m-%dT%H:%M}"

    try:
        if m := _STAMP_RE.search(rest):
            at = datetime.fromtimestamp(int(m[1]), LONDON)
            return (at > now, f"{at:%Y-%m-%dT%H:%M}") if at.year < 2100 and _LEADS_RE.match(_CLOCK_RE.sub(" ", rest[:m.start()])) else None
        if m := _WITHIN_RE.search(rest):
            at = now + timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m[2].lower()]: int(m[1])}) + timedelta(hours=int(m[3] or 0), minutes=int(m[4] or 0))
            if m[2].lower() == "d" and not (m[3] or m[4]):  # only the day: at the hour it names, else the usual one, never at the minute of the post
                at = max(now, datetime.combine(at.date(), clock[0] if clock else opens, LONDON) - timedelta(hours=clock[1] if clock else 0))
            return (True, f"{at:%Y-%m-%dT%H:%M}") if _LEADS_RE.match(rest[:m.start()]) else None
        if found := _date_in(rest, now, kind):
            return told(found[0], found[2], found[3], found[1], RELEASED if kind not in ("ahead", "now") else opens)
        if m := _TOMORROW_RE.search(rest):
            return told(today + timedelta(days=1), m.start(), m.end())
        if m := _TODAY_RE.search(rest):
            night = bool(_NIGHT_RE.search(rest))
            return (False, f"{now:%Y-%m-%dT%H:%M}") if clock is None and (past or kind == "now" and not (_LATER_RE.search(rest) or night and now.hour < 12)) else coming(told(today, m.start(), m.end(), None, EVENING if night else OPENS))
        if _DAYS_TOGETHER_RE.search(rest):
            return None  # "Friday to Monday": a sale
        if m := _WEEKDAY_RE.search(rest):
            return told(today + timedelta(days=(_WEEKDAYS.index(m[1].lower()) - today.weekday()) % 7), m.start(), m.end())
        if clock is not None:
            m = _CLOCK_RE.search(rest)
            return coming(told(today, m.start(), m.end()))
        if kind != "now" and (m := _VAGUE_RE.match(rest)):
            if m["month"]:
                month = _MONTHS.index(m["month"][:3].lower()) + 1
                return ((int(m["y"]), month) > (today.year, today.month) if m["y"] else 0 < (month - today.month) % 12 < 7), ""
            return bool(m["open"]) or int(m["y2"]) > today.year, ""
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _is_there(text: str, rx: re.Pattern = _THERE_RE) -> bool:
    """The post says that it can be bought now, or gives its sizes with their links (``_COUNTED_RE``: with their numbers)."""
    return any(not _NOT_NOW_RE.search(text[max(0, m.start() - 24):m.start()].rsplit("\n", 1)[-1]) for m in rx.finditer(text))


_GOODS_THEN_DAY_RE = re.compile(r"^(?:[\w'’&./-]+\s+){1,6}?(?=(?:today|tonight|tomorrow|tmrw|tmr|this\s+\w+day|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH + r"\b)", re.IGNORECASE)
_GOODS_WORD_RE = re.compile(r"(?:drops?|collab\w*|collections?|colou?rways?|pairs?|shoes?|sneakers?|trainers?|the|and|x|by|og|retro|sb|pack|full|[a-z]{0,3}\d{1,4}(?:v\d)?s?|"  # "AM95s", "550s"
                            r"go(?:es|ing)?|live|launch(?:es|ing)?|releas(?:e|es|ing)|general|limited|new|online|from|in|in-?stores?|stores?|these|this|they|it|all|everything|week|on|at|our|uk|exclusive\w*|pre[-\s]?orders?|"
                            r"snkrs|size\??|jd|end\.?|dsml?|ds|dover|street|market|footpatrol|offspring|foot|locker|schuh|sns|courir|hip|hipstore|flannels|harrods|selfridges|goodhood|slam|jam|wellgosh|tessuti|zalando|adiclub|confirmed|app|website|site|webstore)", re.IGNORECASE)
# No part of a name, also where somebody typed name and offer in one line: "... Fleece pick up in store tomorrow 9am"
_NO_NAME_RE = re.compile(r"\b(?:until|till?|before|after|since|for|valid|expir\w+|end(?:s|ing)?|reserv\w+|held|hold|giveaway|pick(?:up)?|up|in|collect\w*|ready|open(?:s|ing)?|checked|members?|voucher|promo\w*|grab|must|flash|order\w*|buy|get|yours|missed|leftovers?|still|"
                         r"extra|basket|stores?|stock|code|off|only|online|free|offer|sale|deal|be|q|with|when|if|last|final|chance|day|days|hours?|clos(?:e|es|ing)|discount|prices?|student|deliver\w*|ships?|shipping|returns?|left|sold|gone|went|had|back|restock\w*|now|instantly|loaded)\b", re.IGNORECASE)
_PAST_RE = re.compile(rf"^(?:\W|\b(?:on|last|at|in|in-?store|online|and|\d{{1,2}}(?:[:.]\d\d)?\s?(?:am|pm)?|{_PLACE})(?!\w))*+(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.IGNORECASE)
_STILL_RE = re.compile(r"\b(?:still|left(?:overs?)?|had|has|have|sizes|sold|restock\w*|missed)\b", re.IGNORECASE)
_DELIVERY_RE = re.compile(r"\b(?:order(?:ed)?|buy|get|need|deliver\w*|dispatch\w*)\b", re.IGNORECASE)
_COMING_WORD_RE = re.compile(rf"\b(?:{_AHEAD}|coming|upcoming|soon|live|out|release|released|launch|drop|dropped|available|today|tonight|tomorrow|tmrw|tmr|at|on|this|next|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|{_MONTH}|\d{{1,2}}(?:st|nd|rd|th|am|pm)?|20\d\d|gmt|uk)\b", re.IGNORECASE)
_TITLE_ELSE_RE = re.compile(r"\b(?:deliver\w*|dispatch\w*|ships?|shipping|collect\w*|restock\w*|matching|prices?|codes?|offers?|deals?|discount|sale|ends?|not|never|was|were)\b", re.IGNORECASE)
_SOON_IN_TITLE_RE = re.compile(rf"^\W*(?:coming\s+soon|dropping\s+soon|upcoming)\b\W*(?=\w)|[\s\[(–|:-]+(?:coming\s+soon|dropping\s+soon|launching\s+soon|releasing\s+soon)\W*$", re.IGNORECASE)


@lru_cache(maxsize=256)
def _name_words(title: str) -> frozenset[str]:
    """Asked for every statement of a post: once is enough."""
    return frozenset(re.findall(r"[a-z0-9]+", _NO_NAME_RE.sub(" ", _COMING_WORD_RE.sub(" ", _named(title).lower()))))


def _named(title: str) -> str:
    """The goods' own name where somebody typed all in one line: "Palace x Oakley Fleece £198 last chance tonight"."""
    name = re.split(r"[£$€]\s?\d", title or "")[0]
    return name if len(name.split()) > 1 else title or ""


def _without(title: str, said: str) -> str:
    """The statement without the goods' own name in front: "Air Jordan 4 Bin 23 releases 30 December"."""
    words, parts = _name_words(title or ""), said.split()
    while parts and (re.match(r"\W*[£$€]\d", parts[0]) or re.sub(r"[^a-z0-9]", "", parts[0].lower()) in words | {"", "x", "retro", "og"}):
        parts.pop(0)
    return " ".join(parts)


# Whoever writes one of these can buy it, and then "SNKRS Friday 8am" is about somewhere else ...
_HERE_RE = re.compile(rf"^[^\w\n]*(?:{_LABEL}\s*:\W*)?(?:now\s+)?live\b(?!\s*:?\s+(?:on\s+|at\s+|from\s+|in\s+|this\s+|next\s+)*(?:\d|to(?:day|night|morrow)|tmr|soon|(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*day|<t:))|^[^\w\n]*[\w?]+\s+(?:is\s+)?live\W*$|"
                      r"\bloaded\s+and\s+live\b|\bjust\s+(?:dropped|landed|released|restocked|went)\b|\bdropped\s+early\b|\bcan\s+(?:buy|checkout)\s+now\b|\binstant\s+checkout\s+(?:at|on)\b|\balready\s+(?:up|live|available)\b|\bonly\s+\d+\s+left\b|\bin\s+stock\b|\brestocked\b|\bcheckouts?\s+(?:is\s+|are\s+)?going\b", re.IGNORECASE)
# ... and one of these says so only above the day: below it, sizes and shops belong to the announcement ("Thursday 8am / Sizes: UK 6 - 12 / Available at Size?")
# (one shop, not "Available at SNKRS, Size?, JD")
_HERE_ABOVE_RE = re.compile(r"\b(?:available|up|out|early)\s+(?:at|on|here)\b(?!\s+(?:the\s+)?(?:\d|(?:mon|tue|wed|thu|fri|sat|sun))|[^\n]*(?:[,&/]|\band\b)\s*(?!uk\b)[a-z])|\b(?:instant|can)\s+checkout\b|\b(?:low\s+stock|full\s+size\s+run|reduced|already|grab|cop\s+(?:now|here)|can\s+buy|back\s+(?:in|on|at)|only\b[^\n]{0,20}\bleft|still(?!\s+(?:to\s+come|tbc|waiting)))\b|"
                            r"\bsizes?\b[^\w\n]*(?:uk\W*)?\d(?!\d*(?:\.5)?\s*(?:[-–—]|to\b)\s*(?:uk\W*)?\d)", re.IGNORECASE)
# A page that was announced for a later day, and this post says that it is up
_UP_RE = re.compile(rf"^[^\w\n]*(?:(?:{_LABEL}|launch)\s*:\W*)?(?:(?:now\s+)?live(?:\s+on\s+(?:site|web(?:site)?|app))?|available|out|buy\s+now|(?:they['’]?re\s+|it['’]?s\s+)?up(?:\s+now)?|(?:just\s+)?dropped|re-?stock(?:ed)?)\W*$|\b(?:dropped|released|launched)\s+early\b|\bjust\s+dropped\b|\bcheckouts?\s+(?:is\s+|are\s+)?going\b", re.IGNORECASE | re.MULTILINE)
_THEN_WORD_RE = re.compile(r"be|ready|sharp|time|uk|gmt|bst|don['’]?t|miss|set|your|alarms?|alerts?|good|luck|get|for|to|will|is|are|links?|here|below|via|please|guys|everyone|out|available|dropping|drops?|with|more|draw|fcfs|queue|early|exact(?:ly)?|approx|around|expected", re.IGNORECASE)
_OVER_RE = re.compile(r"\b(?:sold(?:\s+out)?|had|went|gone|cooked|missed|plenty\s+left|leftovers?|(?<!be\s)back|still\s+(?:sizes|there|here|up|available|in|sat|has))\b", re.IGNORECASE)
_HOURS_RE = re.compile(r"\d\s?(?:am|pm)?\s*(?:[-–—]|to|until|till?)\s*\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm)\b|\d\d\s*[-–—]\s*\d{1,2}[:.]\d\d", re.IGNORECASE)  # "10am - 8pm": a shop's opening hours


def _only_an_hour(said: str) -> bool:
    """"Launch: 8am", "Live at 8am on SNKRS": of which day, nobody says. "Dropped at 8am" was today."""
    return bool(_hour_in(said)) and not any(rx.search(said) for rx in (_TODAY_RE, _NIGHT_RE, _WEEKDAY_RE, _NAMED_DAY_RE, _NUMBERS_RE, _STAMP_RE, _ISO_RE)) and not re.search(r"\b(?:released|launched|dropped)\b", said, re.IGNORECASE)


def _nothing_else(said: str, title: str) -> bool:
    """Only goods, shops, a day and an hour: "SNKRS Friday 8am", "Friday's drop: Palace x Oakley 11am". Not "SNKRS Saturday 8am sold out instantly"."""
    if _HOURS_RE.search(said):
        return False
    bare = re.sub(rf"\b{_DAY}\b(?:['’]?s\b)?|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b|\b20\d\d\b", " ", _CLOCK_RE.sub(" ", _STAMP_RE.sub(" ", said)), flags=re.IGNORECASE)
    return _only_goods(" ".join(w for w in re.findall(r"[£$€]?[\w'’.%]+", bare) if not _THEN_WORD_RE.fullmatch(w)), title)


def _only_goods(words: str, title: str) -> bool:
    """"Corteiz AM95s" in "Corteiz AM95s tonight 6pm": nothing but the goods. "Valid until Sunday 11:59pm", "Pick up in store tomorrow 9am" are not."""
    bare = lambda word: re.sub(r"['’]?s$", "", word.lower())  # noqa: E731
    if re.search(r"[£$€%]", words):
        return False
    named = {bare(w) for w in re.findall(r"[\w'’]+", _NO_NAME_RE.sub(" ", _named(title)))}
    known = lambda word: bool((said := read_worn(word)).makers or said.models or said.kind)  # noqa: E731
    return all(bare(w) in named or _GOODS_WORD_RE.fullmatch(w) or known(w) for w in re.findall(r"[\w'’]+", words))


def _of_title(title: str, now: datetime, opens: time) -> tuple[bool, str] | None:
    """What the title itself says: "Travis Scott x Air Jordan 1 Low - Launching 31 December", "COMING SOON: ...". In a name only "dropping" and
    its like count, with a day or an hour behind them."""
    for m in _SAYS_RE.finditer(_WILL_BE_RE.sub("releasing", title)):
        if m["ahead"] and m["ahead"].lower() != "arriving" and not _TITLE_ELSE_RE.search(title[:m.start()]) and (found := _when(m["rest"], "ahead", now, opens)) is not None and found[1]:
            return found
    return (True, "") if _SOON_IN_TITLE_RE.search(title) else None


def _read(said: str, now: datetime, opens: time = OPENS, title: str = "", ends: bool = False, here: bool = False) -> tuple[bool, str, bool] | None:
    """What one statement says of the day, or None. The third: whether it is somebody's announcement with an hour, no mere release date.
    ``here``: something else in the post says that it can be bought."""
    said = _WILL_BE_RE.sub("releasing", said)
    if m := _BARE_DATE_RE.match(said if ends else _CALENDAR_RE.sub("Date: ", said)):
        found = _when(m["rest"], "date", now, opens)
        return (*found, False) if found is not None and found[0] and found[1][:10] > now.date().isoformat() else None
    for m in _SAYS_RE.finditer(said):
        before = re.sub(r"(?<!from\s)(?<!under\s)(?<!to\s)£\s?\d+(?:[.,]\d+)*", " ", re.split(r"[,:;–—]|\s-\s", said[:m.start()])[-1])
        kind = "label " + m["label"].lower() if m["label"] else "ahead" if m["ahead"] else "now"
        if _ELSE_RE.search(before) or kind != "ahead" and not _GOODS_RE.match(before):
            continue
        rest = re.sub(r"^\s*\((?:uk|gb|gmt)[^)]*\)", " ", m["rest"], flags=re.IGNORECASE)
        if m[0].lower() in ("released", "launched", "dropped") and _PAST_RE.match(rest) and _NAMED_DAY_RE.search(rest) is None and (m[0].lower() == "dropped" or not _hour_in(rest) or _STILL_RE.search(rest)):
            return False, "", False  # "Dropped Saturday, still sizes": the last one
        if m[0].lower() in ("arriving", "landing", "lands", "coming") and (_DELIVERY_RE.search(said[:m.start()]) or m[0].lower() == "arriving" and not _hour_in(rest)):
            continue  # "Order now, arriving Wednesday 30 December"
        if (found := _when(rest, kind, now, opens, m[0].lower() in ("released", "launched", "dropped"))) is not None and (found[1] or found[0] and _GOODS_RE.match(before)):  # "UK link coming soon" is about a link
            return *found, kind != "now" and bool(_hour_in(rest) or _WITHIN_RE.search(rest) or _STAMP_RE.search(rest) or (iso := _ISO_RE.search(rest)) and iso[4])
    # the day first: "Tomorrow 11am - Palace x Oakley", "<t:...> on Size?", "Thursday 31 December, 8am"
    rest = _DAY_FIRST_RE.match(said)["rest"].strip()
    day_first = _TODAY_RE.match(rest) and _nothing_else(rest, title) or _TOMORROW_RE.match(rest) or _WEEKDAY_RE.match(rest) or _NAMED_DAY_RE.match(rest) or rest != said and _CLOCK_RE.match(rest)
    if not day_first and (m := _GOODS_THEN_DAY_RE.match(rest)) and _only_goods(m[0], title) and _nothing_else(rest, title):  # "Corteiz AM95s tonight 6pm"
        rest, day_first = rest[m.end():], True
    if (_STAMP_RE.match(rest) or _hour_in(_STAMP_RE.sub(" ", rest)) and day_first and not here and not ends and not _HOURS_RE.search(rest) and not _OVER_RE.search(rest)) and not _ELSE_RE.search(re.sub(r"\b(?:stores?|all|size|(?-i:END))\b(?!\s+(?:of|on|at)\b)", " ", rest, flags=re.IGNORECASE)):
        found = _when(rest, "ahead", now, opens)
        return (*found, True) if found is not None and found[0] else None
    return None


# (Behind the sign itself never more than a few marks: two open runs beside each other take seconds on a long row of emojis)
_ONE_LINE_RES = [
    (re.compile(r"(?im)^([^\w\n]*when)\?[^\w\n]*(?=\w)"), r"\1: "),
    (re.compile(rf"(?im)^([^\w\n]*)(?:restock(?:s|ing)?)\s+(?=(?:on\s+)?{_DAY}\s+(?:at\s+)?\d)"), r"\1dropping "),
    (re.compile(rf"(?i)\b({_AHEAD})\s+in\s+(?:(half\s+an)|an?)\s+hour\b"), lambda m: f"{m[1]} in {'30 minutes' if m[2] else '1 hour'}"),
    (re.compile(rf"(?im)^([^\w\n]*(?:snkrs\W+)?)(\d{{1,2}}(?:[:.]\d\d)?\s?[ap]m)\s+(?:sharp\s+|uk\s+|gmt\s+)?(?:on\s+)?(tomorrow|tmrw|this\s+\w+day|today|tonight)\b"), r"\1\3 \2"),  # "8am tomorrow on SNKRS"
    (re.compile(r"(?i)\bnew\s+year(?:['’]?s)?\s+day\b|\bnyd\b"), "1 January"),
    (re.compile(r"(?i)\bnew\s+year(?:['’]?s)?\s+eve\b|\bnye\b"), "31 December"),
    (re.compile(r"(?i)\bboxing\s+day\b"), "26 December"),
    (re.compile(rf"(?im)^([^\w\n]*[📅📆🗓]\ufe0f?[^\w\n]{{0,12}})(?:(?:(?:global|uk|eu|release|launch|drop|date|day|gb)\b[\s/&]*)+:\s*)"), r"\1"),  # "📅 EU/UK: 1 January", "📅 Date: ..."
    (re.compile(rf"(?im)^([^\w\n]*[📅📆🗓]\ufe0f?[^\w\n]{{0,12}})(?:tomorrow|tmrw)\b\s*[(,–-]\s*(?=[^\n]*{_MONTH})"), r"\1"),  # "📅 Tomorrow (29th December)"
    (re.compile(r"(?im)^[^\w\n]*(?:status|state|availability)\W*:\W*(?:coming\s+soon|upcoming|preview)\s*[|–-]\s*(?=\d|(?:" + _MONTH + r"|mon|tue|wed|thu|fri|sat|sun)[a-z]*\b)"), "Launch: "),
    (re.compile(r"(?im)^[^\w\n]*countdown\W*:\W*(?=\d+\s*(?:d|h|m))"), "Launch: in "),
    (re.compile(r"(?i)\bnot\s+(?:available|live|out|on\s+sale)\s+(?:to\s+buy\s+)?(?:until|before)\b"), "available from"),
    # "Tomorrow's drop: 11am online", "Friday's 11am drop - Palace x Oakley". Not "Missed Friday's drop?" or "Today's drop still has sizes"
    (re.compile(rf"(?im)^([^\w\n]*(?:{_LABEL}\s*:\W*)?)(tomorrow|tmrw)['’]?s\s+(?:drop|release|launch)\b\W*"), r"\1dropping \2 "),
    (re.compile(rf"(?im)^[^\n]{{0,40}}\b(?:links?|pages?|ready|loaded)\s+for\s+({_DAY})['’]?s\s+(\d{{1,2}}(?:[:.]\d\d)?\s?(?:am|pm)\s+)?(?:drop|release|launch)\b\W*$"), r"dropping \1 \2"),
]
_WHOSE_DROP_RE = re.compile(rf"(?im)^([^\w\n]*(?:{_LABEL}\s*:\W*)?)(?:this\s+)?({_DAY})['’]?s\s+(\d{{1,2}}(?:[:.]\d\d)?\s?(?:am|pm)\s+)?(?:drop|release|launch)\b[^\w\n£]*(?:(?:is|at)\s+)?([^\n]*)$")
# A calendar or a clock in front stands for the word: "📅 31 December 2026", "⏰ 8AM" on the next line, "⏰ 8AM GMT tomorrow"
_SIGN_RE = re.compile(rf"^[^\w\n]*(?:{_LABEL}\s*:[^\w\n]*)?[📅📆🗓{_CLOCKS}]")
_SIGNED_RES = [
    (re.compile(rf"(?im)^([^\w\n]*(?:{_LABEL}\s*:[^\w\n]*)?[📅📆🗓][^\n]{{2,60}})\n[^\w\n]*[{_CLOCKS}]\ufe0f?[^\w\n]{{0,12}}(?=\d)"), r"\1 "),
    (re.compile(r"(?im)^[^\w\n]*[📅📆🗓]\ufe0f?[^\w\n]{0,12}(?=to(?:day|night)\b)"), "Launch: "),
    (re.compile(r"(?im)^[^\w\n]*[📅📆🗓]\ufe0f?[^\w\n<]{0,12}(?=" + _A_DATE + ")"), "Date: "),
    (re.compile(rf"(?im)^[^\w\n]*[{_CLOCKS}]\ufe0f?[^\w\n]{{0,12}}(?=\d{{1,2}}(?:[:.]\d\d)?\s?(?:[ap]m)?\s+(?:(?:gmt|uk|bst|on|this)\s+)*{_DAY}\b(?![^\n]*\bdeliver))"), "Launch: "),
]
_JOINED_RES = [
    (re.compile(rf"(?im)^([^\w\n]*(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s+20\d\d)?)[^\w\n]*\n[^\w\n]*(?=\d{{1,2}}(?:[:.]\d\d)?\s?[ap]m\b)"), r"\1 "),
    (re.compile(r"(?im)\b(ends|ending|until|closes|expires)[^\w\n]*\n[^\w\n]{0,12}(?=(?:to(?:day|night|morrow)|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|\d)"), r"\1 "),  # "Sale ends / Tonight 11pm"
    (re.compile(r"(?im)^([^\w\n]*(?:click\b[^\w\n]{0,3}(?:and\s+)?)?collect(?:ion)?\b(?!\s*:)[^\n]{0,30})\n[^\w\n]{0,12}(?=to(?:day|night)\b)"), r"\1 "),  # when it can be fetched
    (re.compile(r"(?im)^([^\w\n]*(?:release|launch|drop|start)\s+date\b[^:\n]{0,12}:[^\n]*\d)[^\w\n]*\n[^\w\n]*(?:release|launch|drop|start)\s+time\b[^:\n]{0,12}:[^\w\n]*(?=\d)"), r"\1 "),  # "Launch Date: 31/12/2026", and its hour on the next line
    (re.compile(r"(?im)^([^\w\n]*(?:release|launch|drop)\s+date\W*)\n"), r"\1: "),
    (re.compile(r"(?im)^([^\w\n]*(?:release|launch|drop)(?:\s+date)?\s*:[^|\d\n]*)\|"), r"\1 "),  # "Launch: END. | 02 Jan 2027 | 00:01"
    (re.compile(r"(?i)(\b(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?[a-z]{3,9})\.\s+(?=\d{1,2}(?:[:.]\d\d)?\s?[ap]m)"), r"\1 "),
    (re.compile(r"(?i)(\b\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9}(?:\s+20\d\d)?|\d{1,2}/\d{1,2}/(?:20)?\d\d)\s*[|⏰🕗🕘🕙🕚]+\s*(?=\d{1,2}[:.]\d\d)"), r"\1 "),  # "Friday 1st January. 11am online"
    (re.compile(r"(?i)\b(size|end)[?.](?=\s)"), r"\1"),
]


_DESCRIBED_RE = re.compile(r"^Description:[ \t]*", re.MULTILINE)  # how a post's own text is handed on
_LOADED_RE = re.compile(r"^[^\w\n]*(?:sizes?|stock|variants?)\b[^:\n]{0,20}:\W*\w", re.IGNORECASE | re.MULTILINE)
_PRE_ORDERS_RE = re.compile(r"\W*(?:available\s+to\s+)?pre[-\s]?orders?\b(?!\s*[,|–-]\s*(?:releas|out\b|ships?\b|shipping|launch))", re.IGNORECASE)


# "Palace x Oakley Fleece [Pre-Order]", "Pre-order: Yes": it can be ordered, and its release date is the day it is sent out
_A_PRE_ORDER_RE = re.compile(rf"^\W*pre[-\s]?order\s+(?!opens?\b|starts?\b|begins?\b|goes\b|live\b|launch|date\b|day\b|from\b|{_DAY}\b|\d)|" r"\bpre[-\s]?orders?\W*$|[\[(]\s*pre[-\s]?orders?\b|^\W*pre[-\s]?orders?\s*[:|–-]", re.IGNORECASE)
_PRE_ORDER_YES_RE = re.compile(rf"^[^\w\n]*(?:{_LABEL}\s*:\W*)?(?:you\s+can\s+|now\s+taking\s+)?pre[-\s]?orders?\W*(?:$|today\b(?!\W*(?:at|from|@|\d))|here\b|links?\b|via\b|(?:these|them|this)\s+(?:at|on|here|now)\b(?!\s+\d)|(?:for\s+)?£|alert\b|(?:is|are)\s+up\b|(?:just\s+)?opened\b|:\W*(?:yes|true|open|live|available|now)\W*$|(?:are\s+)?(?:now\s+)?open\W*$|[,|–-]\s*(?:releas|out\b|ships?\b|shipping|launch)|at\s+(?!\d)|on\s+(?!{_DAY}|\d))", re.IGNORECASE | re.MULTILINE)


_ANY_STOCK_RE = re.compile(r"\b(?:sizes|size\s*:|(?:re)?stock(?:ed)?\b(?!x)|variants?|quantity|uk\s?\d+)(?![\w.]*\.(?:co|com)\b)", re.IGNORECASE)


def _signs_of_an_offer(text: str) -> bool:
    """Whether a calendar or a clock in this post stands for the end of an offer: "20% off with code XMAS20", "⏰ 9pm tonight"."""
    if any(not _NONE_RE.search(re.split(r"[\n,.;:]", text[:m.start()][-200:])[-1]) for m in _OFFER_RE.finditer(text)):
        return True
    lines = [line for line in text.split("\n") if line.strip()]
    for n, line in enumerate(lines):
        if _SIGN_RE.match(line) and any(_ENDS_RE.search(near) and not _NO_OFFER_RE.search(near) for near in (*lines[max(0, n - 1):n], line, *(l for l in lines[n + 1:n + 2] if re.match(r"\W*(?:ends|ending|expir|until|valid)", l, re.IGNORECASE)))):
            return True
    return False


def _line_by_line(title: str, text: str, ends: bool) -> str:
    """The post with every way of announcing something put in the words ``_read`` knows."""
    for rx, one in (*_ONE_LINE_RES, *(() if ends else _SIGNED_RES), *_JOINED_RES):
        text = rx.sub(one, text)
    # "Friday's drop: Palace x Oakley 11am". In "Friday's drop. Restocked 8:45am" it was the last one, and without an hour it may have been
    return _WHOSE_DROP_RE.sub(lambda m: f"{m[1]}dropping {m[2]} {m[3] or ''}{m[4]}" if (m[3] or _hour_in(m[4])) and _nothing_else(m[4], title) else m[0], text)


def still_to_come(title: str, text: str, now: datetime | None = None, known: str = "") -> Coming | None:
    """The shop's own words for a day that is still ahead, or None when it is there, gone, or nothing is said. ``known``: the day (and hour) this
    very page was announced for earlier; a post that says neither that it is there nor when it comes is still about that."""
    whole, text, now = " ".join((title or "").split()), text or "", (now or datetime.now(LONDON)).astimezone(LONDON)
    title, text = whole[:TITLE_READ], _DESCRIBED_RE.sub("", _RUNS_RE.sub(r"\1\1", text))
    said_soon = bool(_SAID_SOON_RE.search(text))  # "Status: Coming Soon", "Stock: 1240": loaded, and not on sale
    uncounted = _COUNT_RE.sub("", text)  # "Stock: 1240" stands beside a release date too, so only when nothing says otherwise
    if says_on_sale(uncounted) or (_is_there(text) or known and _UP_RE.search(text)) and not said_soon:
        return None
    counted = _is_there(text, _COUNTED_RE) and not said_soon
    beforehand = not said_soon and bool(_A_PRE_ORDER_RE.search(title) or _PRE_ORDER_YES_RE.search(text))
    opens = RELEASED if read_worn(title).shoes else OPENS
    soon = gone = None
    lines = _LINK_RE.sub(" ", text)
    ends = _signs_of_an_offer(lines)
    lines = [line for line in _line_by_line(title, lines, ends).split("\n") if not _NOT_ABOUT_RE.match(line)]
    here, above = any(_HERE_RE.search(line) for line in lines), next((n for n, line in enumerate(lines) if _HERE_ABOVE_RE.search(line)), len(lines))
    if (found := _of_title(title, now, opens)) is not None:
        if found[1] and not found[0]:
            return None
        if found[1]:
            return None if (counted or beforehand) and not _hour_in(title) else Coming(title[-90:].strip(), found[1], _names_hour(title))
        soon = Coming("Coming soon")
    for n, said in sorted(((n, part or "") for n, line in enumerate(lines) for part in _STATEMENT_RE.split(line)), key=lambda part: not _PRE_ORDERS_RE.match(part[1])):
        said = _RUN_RE.sub(r"\1\1", _MARKS_RE.sub(" ", " ".join((said or "").replace(whole or "\0", " ").split())[:300])).strip()
        if not said:
            continue
        bare = _without(title, said) or said
        if (found := _read(bare, now, opens, title, ends, here or above < n)) is not None:
            if not found[0]:
                if not found[1] or not _only_an_hour(said):
                    return None  # that day was yesterday
                gone = gone or Coming(said[:90], found[1])  # "Release time: 08:00", and another line may say of which day
                continue
            if found[1] and found[1] <= f"{now + EARLY:%Y-%m-%dT%H:%M}" and not said_soon and not _WITHIN_RE.search(said) and (known or _LOADED_RE.search(text)):
                return None  # the page is up, and a monitor posts it once
            if not found[1]:
                soon = soon or Coming(said[:90])  # "Coming soon", and the next line may say when
                continue
            if (counted or beforehand and not _PRE_ORDERS_RE.match(said)) and not found[2]:
                return None  # sizes with what is left of each: its release date is only late
            if gone and not found[2] and len(found[1]) > 10:
                found = found[0], found[1][:10] + gone.at[10:], True
                if found[1] <= f"{now:%Y-%m-%dT%H:%M}":
                    return None  # "Launch Time: 07:00 / Launch Date: 28/12/2026", read at one minute past seven
            words = _STAMP_RE.sub(lambda s: f"{datetime.fromtimestamp(int(s[1]), LONDON):%A %-d %B, %H:%M}" if int(s[1]) < 4_000_000_000 else "", said)
            return Coming(words[:90], found[1], gone is not None or _names_hour(said))
        if soon is None and _NOT_YET_RE.match(bare):
            soon = Coming(said[:90])
    if counted or soon is not None and not said_soon and says_on_sale(text):
        return None
    if gone:  # "Live at 8am on SNKRS", written at half past eight in the evening
        if now.hour < 17 or gone.at[11:] > "12:00" or _ANY_STOCK_RE.search(text) or _OVER_RE.search(text) or here:
            return None
        return Coming(gone.words, f"{date.fromisoformat(gone.at[:10]) + timedelta(days=1)}{gone.at[10:]}", True)
    if (soon is None or not soon.day and (soon.words == "Coming soon" or _NOT_YET_RE.match(soon.words))) and f"{now + EARLY:%Y-%m-%dT%H:%M}" < known <= f"{now + timedelta(days=REMEMBERED):%Y-%m-%dT%H:%M}":
        day = date.fromisoformat(known[:10])
        soon = Coming(soon.words if soon else f"It was announced for {day:%A %-d %B}" + (f", {known[11:]}" if known[11:] else ""), known)
    return None if is_sold_out(text) and not (soon and soon.day) else soon
