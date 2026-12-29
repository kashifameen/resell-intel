"""When a Topps release goes on sale at Topps UK, for the drop calendar (services/drop_calendar.py), which reminds of it.

uk.topps.com refuses automated readers and is not read. Two kinds of Discord post say it instead:
  the monitor's "Topps UK Release Calendar": the release's page and its day, seldom the hour ("Release Date: 2027-01-07", "<t:1791986400>");
  what members type the day before: "Release Date - Tomorrow, 2pm", with a link to that same page. This is where the hour comes from.
The page joins the two. Its pre-order and its release are two openings, each with a reminder. Members write "Release Date" of both, so theirs is
the one of that day. No search, no AI, and nothing is valued.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from sqlalchemy import select

from app.models import BlockedPost, Drop
from app.services.blocked_log import _PEOPLE_RE
from app.services.card_box import is_card_product
from app.services.drop_calendar import CARDS, EVENING, MAX_DAYS_AHEAD, TOO_LATE, TOPPS, DropCalendar, moment, when_label
from app.services.drop_day import still_to_come
from app.services.normalizer import is_second_hand, is_single_card
from app.services.scarcity import LONDON
from app.services.shop_list import host_of, known_shop
from app.services.stock_words import _MONTH

logger = logging.getLogger("resell-intel.topps-calendar")

SHOP, HOST, PRE_ORDER = "Topps UK", "uk.topps.com", "Pre-order"
_CALENDAR_RE = re.compile(r"^Author:.*\brelease\s+calendar\b", re.IGNORECASE | re.MULTILINE)
_TITLE_RE = re.compile(r"^Title:[ \t]*(\S.*)$", re.MULTILINE)
_URL_RE = re.compile(r"^URL:[ \t]*(\S+)", re.MULTILINE)
_PAGE_RE = re.compile(r"/(pages|products)/([\w%®™-]+)", re.IGNORECASE)
_DATE_RE = re.compile(r"^[^\w\n]*(?:(?P<pre>pre[ -]?order)|release)[ ]+date\b[ \t:–-]*(?P<said>\S.*)$", re.IGNORECASE | re.MULTILINE)
_MARKS_RE = re.compile(r"[*_`~]+")
_NOT_SAID_RE = re.compile(rf"<a?:\w+:\d+>|~~[^~\n]*~~|(?!@\d{{1,2}}(?:[ap]m)?\b)(?:{_PEOPLE_RE.pattern})", re.IGNORECASE)  # a server's own emoji,
# what is crossed out, and who is called ("@everyone"; "@2pm" is an hour)
_LINK_RE = re.compile(r"\[([^\]\n]{0,200})\]\([^)\n]{0,500}\)|https?://\S+")
_WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*"
_NUMBERED_RE = re.compile(rf"\b({_WEEKDAY})[\s,(–-]+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)\b(?!\s+(?:release|drop|wave|batch|restock|round|chance|attempt|allocation|come|"
                          rf"of\s+(?!{_MONTH}))|\s*(?:of\s+)?{_MONTH})", re.IGNORECASE)  # "Thursday 7th", and not "Friday, 2nd release"
_NEXT_RE = re.compile(rf"\bnext\s+(?:week\s+)?{_WEEKDAY}\b|\b{_WEEKDAY}[\s,(–-]+(?:next\s+)?week\b", re.IGNORECASE)  # this week's or the week after: people mean both
_SAID_TWICE_RE = re.compile(rf"^\W*(?:today|tomorrow)\b[\s,(–-]+(?=(?:{_WEEKDAY}\W+)?(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}|{_MONTH}\s+\d|"
                            r"\d{1,2}/\d{1,2}\b))", re.IGNORECASE)  # "Tomorrow (29th December), 2pm"
_PRE_ORDER_RE = re.compile(r"\bpre[\s-]?orders?\b", re.IGNORECASE)
_TITLE_END_RE = re.compile(r"\s+\|.*$|[\s(–-]+pre[\s-]?orders?\W*$", re.IGNORECASE)  # "... | Official Topps Store", "... - PRE-ORDER"
_STAMP_RE = re.compile(r"<t:(\d{9,11})(?::[a-zA-Z])?>")
_ISO_RE = re.compile(r"20\d\d-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")
_SINGLES_RE = re.compile(r"\btopps[\s®™]+now\b", re.IGNORECASE)  # one card each, printed to order
# Listed without a message: what holds cards, and children's packets that no shop runs out of
_NO_ALERT_RE = re.compile(r"\bcollector(?:s|['’]s|s['’])?\s+(?:kit|pack|tin)\b|\bbinders?\b|\balbums?\b|\bstickers?\b|\bsleeves?\b|\btop\s?loaders?\b|\bstorage\b|\bportfolios?\b|\battax\b|"
                          r"\bstarter\b", re.IGNORECASE)
PRE_ORDER_AHEAD = timedelta(days=10)  # a member's day this long before the known release is its pre-order
EARLIEST = 7  # an hour before this is a "3" without "pm"


def is_calendar_post(text: str) -> bool:
    """A post of the release calendar: a day, and nothing that can be bought."""
    return bool(_CALENDAR_RE.search(text)) and bool(url := _URL_RE.search(text)) and host_of(url[1]) == HOST


def _opens(said: str, posted: datetime, now: datetime) -> str:
    """The day, or the day and hour on a UK clock; "" when it names none, or one that is over or too far away. ``posted``: "tomorrow" is the
    day after that."""
    said = said.strip()
    try:
        if m := _STAMP_RE.search(said):
            when = datetime.fromtimestamp(int(m[1]), timezone.utc)
        elif m := _ISO_RE.match(said):
            when = datetime.fromisoformat(m[0])
        else:
            if _NEXT_RE.search(said):
                return ""
            said = _SAID_TWICE_RE.sub("", said)
            if (m := _NUMBERED_RE.search(said)) and not re.match(r"\W*(?:today|tomorrow)\b", said, re.IGNORECASE):
                days = (posted.astimezone(LONDON) + timedelta(days=n) for n in range(35))
                day = next(d for d in days if d.day == int(m[2]) and f"{d:%a}".lower() == m[1][:3].lower())
                said = f"{said[:m.start()]}{day:%-d %B %Y}{said[m.end():]}"
            coming = still_to_come("", f"Release Date: {said}", posted)
            if coming is None or not coming.at:
                return ""
            when = datetime.fromisoformat(coming.at if coming.hour_said else coming.day)
    except (ValueError, OverflowError, OSError, StopIteration):
        return ""
    midnight = (when.hour, when.minute) == (0, 0)  # what an unknown hour looks like, in London or in UTC
    when = when.astimezone(LONDON) if when.tzinfo else when.replace(tzinfo=LONDON)
    here = now.astimezone(LONDON)
    if not here.date() <= when.date() <= here.date() + timedelta(days=MAX_DAYS_AHEAD):
        return ""
    if midnight or when.hour < EARLIEST:
        return when.date().isoformat() if when.date() > here.date() or here.hour < EVENING else ""
    opens = f"{when:%Y-%m-%dT%H:%M}"
    return opens if now <= moment(opens) + TOO_LATE else ""


def _slug(url: str) -> str:
    """The name of a page, however it is written: with a "®" or with "%C2%AE" for it."""
    return unquote(page[2]).encode("ascii", "ignore").decode().strip("_").lower() if (page := _PAGE_RE.search(url)) else ""


def _key(slug: str, pre_order: bool) -> str:
    return hashlib.sha256(f"{TOPPS}:{'pre-order' if pre_order else 'release'}:{slug}".encode()).hexdigest()


def _entry(title: str, url: str, pre_order: bool, opens: str) -> dict[str, Any] | None:
    """A row of the calendar, or None for what is no sealed box or packet of a card maker."""
    title, slug = " ".join(_TITLE_END_RE.sub("", title[:300]).split())[:200], _slug(url)
    makers = f"{title} {slug.replace('-', ' ')}"  # "2026 Finest Football" at /pages/topps-finest-football
    if not (opens and slug and title and is_card_product(makers)) or _SINGLES_RE.search(title) or is_single_card(title, []) or is_second_hand(title, []):
        return None
    page = _PAGE_RE.search(url)
    return {"key": _key(slug, pre_order), "slug": slug, "lane": CARDS, "title": title, "edition": PRE_ORDER if pre_order else "",
            "url": f"https://{HOST}/{page[1].lower()}/{page[2].strip('_')}",  # never the address as posted: a browser may read another shop in it
            "shop": SHOP, "opens_at_uk": opens, "time_stated": "T" in opens,
            "members_only": False, "numbered": False, "source": TOPPS, "alerts": not _NO_ALERT_RE.search(title)}


def read_calendar(text: str, posted: datetime, now: datetime) -> list[dict[str, Any]]:
    """What a post of the release calendar says: the pre-order's day, the release's, or both."""
    if len(embeds := re.split(r"^\[Embed \d+\]$", text, flags=re.MULTILINE)) > 2:
        return [entry for embed in embeds for entry in read_calendar(embed, posted, now)]
    title, url = _TITLE_RE.search(text), _URL_RE.search(text)
    if not is_calendar_post(text) or title is None or url is None:
        return []
    found = (_entry(title[1], url[1], bool(m["pre"]), _opens(m["said"], posted, now)) for m in _DATE_RE.finditer(text))
    return [entry for entry in found if entry is not None]


def read_typed(typed: str, text: str, urls: list[str], posted: datetime, now: datetime) -> list[dict[str, Any]]:
    """What a member typed about one release: "⏰ Release Date - Tomorrow, 2pm" and a link to its page at Topps UK. ``typed``: their own words,
    without the preview of that page. Nothing when it names two releases, two times or another shop: nobody can say what the hour is for."""
    typed = _MARKS_RE.sub("", _NOT_SAID_RE.sub(" ", typed))
    said = [(opens, bool(m["pre"])) for m in _DATE_RE.finditer(typed) if (opens := _opens(m["said"], posted, now))]
    pages = {_slug(url): url for url in urls if host_of(url) == HOST and _slug(url)}
    if len({opens[:10] for opens, _ in said}) != 1 or len({opens for opens, _ in said if "T" in opens}) > 1 or len(pages) != 1 \
            or any(known_shop(url) not in ("", SHOP) and host_of(url) != HOST for url in urls):
        return []
    first = next((line.strip() for line in _LINK_RE.sub(r"\1", typed).splitlines() if re.search(r"\w", line)), "")
    first = re.sub(r"^[^\w\"'(]+|[^\w)®™!?.'\"]+$", "", first[:200])
    preview, link = _TITLE_RE.search(text), _URL_RE.search(text)
    title = first if is_card_product(first) and len(first) <= 120 else preview[1] if preview and link and host_of(link[1]) == HOST \
        else next(iter(pages)).replace("-", " ").title()
    opens, pre_order = max(said, key=lambda one: len(one[0]))  # the line with the hour
    entry = _entry(title, *pages.values(), pre_order or bool(_PRE_ORDER_RE.search(first)), opens)
    return [entry] if entry else []


def _keep(calendar: DropCalendar, entry: dict[str, Any], *, is_calendar: bool) -> dict[str, Any]:
    """Store it under the opening it is about. A member's "Release Date" on the day of the page's pre-order is that pre-order: only the calendar's
    word for it counts. So does its name for the release."""
    entry, today = dict(entry), calendar.now().astimezone(LONDON).date().isoformat()
    slug = entry.pop("slug")
    keys = [_key(slug, pre_order) for pre_order in (True, False)]
    with calendar.session_factory() as db:
        rows = {row.key: row for row in db.execute(select(Drop).where(Drop.key.in_(keys))).scalars()}
        own, other = rows.pop(entry["key"], None), next(iter(rows.values()), None)
        that_day = lambda row: row is not None and row.opens_at_uk[:10] == entry["opens_at_uk"][:10]  # noqa: E731
        if is_calendar and own is None and that_day(other):
            other.key = entry["key"]
            db.commit()
        elif not is_calendar:
            if own is not None and moment(own.opens_at_uk) - moment(entry["opens_at_uk"]) > PRE_ORDER_AHEAD:
                own, entry = None, entry | {"key": keys[0], "edition": PRE_ORDER, "title": own.title, "alerts": own.alerts}
            own = other if that_day(other) and not that_day(own) else own
            if own is not None:
                entry |= {"key": own.key, "edition": own.edition} | ({"title": own.title, "alerts": own.alerts} if own.opens_at_uk[:10] >= today else {})
    calendar.put(entry)
    return entry


def take(calendar: DropCalendar, typed: str, text: str, urls: list[str], posted: datetime | None) -> tuple[bool, str, bool]:
    """Keep what a post says. (whether it is one of the release calendar, for the daily check what was kept, whether a phone will be told)"""
    now = calendar.now()
    is_calendar, posted = is_calendar_post(text), min(posted or now, now)
    found = read_calendar(text, posted, now) if is_calendar else read_typed(typed, text, urls, posted, now)
    kept = [_keep(calendar, entry, is_calendar=is_calendar) for entry in found]
    said = ", ".join(f"{'reminder' if e['alerts'] else 'listed'}: {'pre-order ' if e['edition'] else ''}{when_label(e['opens_at_uk'])}" for e in kept)
    return is_calendar, said or "no card release with a day ahead", any(e["alerts"] for e in kept)


def first_fill(session_factory, calendar: DropCalendar) -> int:
    """The calendar's posts of the last fortnight, kept for the daily check from before the app read them: their releases are still to come.
    A page the calendar knows already stays as it is."""
    now, latest = calendar.now(), {}
    with session_factory() as db:
        posts = db.execute(select(BlockedPost.text, BlockedPost.last_at).where(BlockedPost.text.contains("Release Calendar")).order_by(BlockedPost.last_at)).all()
        known = set(db.execute(select(Drop.key).where(Drop.source == TOPPS)).scalars())
    for text, at in posts:
        for entry in read_calendar(text, at if at.tzinfo else at.replace(tzinfo=timezone.utc), now):
            latest[entry["key"]] = entry
    fresh = [entry for entry in latest.values() if not {_key(entry["slug"], True), _key(entry["slug"], False)} & known]
    for entry in fresh:
        _keep(calendar, entry, is_calendar=True)
    return len(fresh)
