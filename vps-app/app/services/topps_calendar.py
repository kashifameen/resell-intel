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


# ---- Part 3 (1 Jan 2027): Staff-written release sheets & draws across UK shops ---------------------------------
STAFF_DROP_SOURCE = "staff_drop"
_STAFF_CHANNEL_RE = re.compile(
    r"(?:online|instore|in[\s_-]?store)[\s_-]*flips?|flip[\s_-]*(?:news[\s_-]*releases?|updates?)",
    re.IGNORECASE,
)
_STAFF_DATE_RE = re.compile(
    r"(?:^|\n|\s/\s)[^\w\n]*(?:(?P<pre>pre[ -]?order)|release|drop|launch)[ ]*(?:date|time)?\b[ \t:–-]*(?P<said>[^\n/]+)",
    re.IGNORECASE,
)
_DRAW_WINDOW_RE = re.compile(
    r"(?:^|\n|\s/\s)[^\w\n]*(?P<kind>eql|raffle|draw|ballot)\s+(?:opens?|starts?|live|runs?)\s+(?P<when>[^\n/]+?)\s*"
    r"(?:at\s+)?(?P<h1>\d{1,2})(?::(?P<m1>\d\d))?\s*(?P<ap1>am|pm)?\s*[-–to]+\s*"
    r"(?P<h2>\d{1,2})(?::(?P<m2>\d\d))?\s*(?P<ap2>am|pm)\b",
    re.IGNORECASE,
)
_RETAIL_RE = re.compile(
    r"\b(?:retail|rrp|price|cost)\b[^£\n/]{0,20}£\s*(\d[\d,]*(?:\.\d{1,2})?)",
    re.IGNORECASE,
)
_RESELL_RE = re.compile(
    r"\b(?:resell|resale|est\.?\s*resell|selling\s+for)\b[^£\n/]{0,20}£\s*(\d[\d,]*(?:\.\d{1,2})?)(?:\s*[-–to]+\s*£?\s*(\d[\d,]*(?:\.\d{1,2})?))?",
    re.IGNORECASE,
)
_TICKET_DROP_RE = re.compile(r"\b(?:tickets?|concert|festival|gig|arena\s+tour|vip\s+pass|hospitality)\b", re.IGNORECASE)


def is_staff_drop_channel(channel_name: str) -> bool:
    """True for #online-flips, #instore-flips, #flip-news-releases, and #flip-updates."""
    return bool(_STAFF_CHANNEL_RE.search(channel_name or ""))


def _to_24h(h: int, m: int, ap: str) -> tuple[int, int] | None:
    ap_l = (ap or "").lower()
    if ap_l == "pm" and 1 <= h <= 12:
        h = 12 if h == 12 else h + 12
    elif ap_l == "am" and 1 <= h <= 12:
        h = 0 if h == 12 else h
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def _norm_release_title(title: str) -> str:
    """Stable deduplication slug for a release across channels."""
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    t = re.sub(r"\b(?:the|a|an|uk|edition|special|limited|drop|release|eql|raffle|draw)\b", " ", t)
    return " ".join(t.split())[:120]


def _extract_staff_title(typed: str, text: str) -> str:
    """First clean heading/title line before any field labels or '/' separators."""
    cleaned = _LINK_RE.sub(r"\1", _MARKS_RE.sub("", _NOT_SAID_RE.sub(" ", typed or text or "")))
    for raw_line in cleaned.splitlines():
        part = raw_line.split(" / ")[0].strip()
        part = re.sub(r"^(?:title|product|item|release)\s*[:–-]\s*", "", part, flags=re.IGNORECASE)
        part = re.sub(r"^[^\w\"'(]+|[^\w)®™!?.'\"]+$", "", part[:200]).strip()
        if not part or re.match(r"^(?:release|pre[\s-]?order|retail|price|resell|resale|eql|raffle|draw)\b", part, re.IGNORECASE):
            continue
        if len(re.findall(r"[A-Za-z]{2,}", part)) >= 2:
            return part[:180]
    m = _TITLE_RE.search(text or "")
    return m[1].strip()[:180] if m else ""


def _parse_money(text: str, rx: re.Pattern) -> list[tuple[float, float | None]]:
    out: list[tuple[float, float | None]] = []
    for m in rx.finditer(text or ""):
        lo = float(m.group(1).replace(",", ""))
        hi = float(m.group(2).replace(",", "")) if m.lastindex and m.lastindex >= 2 and m.group(2) else None
        out.append((lo, hi))
    return out


def _staff_profit_passes(title: str, retail: float | None, low_resell: float | None, runtime_settings: Any) -> bool:
    """Ring only if the staff's lowest resale figure passes the owner's profit bar after costs."""
    if not retail or retail <= 0 or not low_resell or low_resell <= 0:
        return False
    from app.services.postage import with_postage
    from app.services.research import calculate_uk_roi

    if runtime_settings is not None:
        sized = with_postage(runtime_settings, title, retail)
        raw_fee = getattr(sized, "platform_fee_pct", None)
        fee_pct = float(raw_fee) if raw_fee is not None else 0.0
        raw_ship = getattr(sized, "default_shipping_gbp", None)
        ship_gbp = float(raw_ship) if raw_ship is not None else 4.50
        min_roi = float(getattr(sized, "min_roi_pct", 25.0) or 25.0)
        min_net = float(getattr(sized, "min_net_profit_gbp", 15.0) or 15.0)
    else:
        fee_pct, ship_gbp, min_roi, min_net = 0.0, 4.50, 25.0, 15.0
    roi = calculate_uk_roi(
        buy_price_gbp=retail,
        avg_sold_price_gbp=low_resell,
        fee_pct=fee_pct,
        shipping_gbp=ship_gbp,
        min_roi_pct=min_roi,
        min_net_profit_gbp=min_net,
    )
    return bool(roi.qualified)


def read_staff_drop(
    typed: str,
    text: str,
    urls: list[str],
    posted: datetime,
    now: datetime,
    *,
    runtime_settings: Any = None,
) -> list[dict[str, Any]]:
    """Parse a staff-written release sheet or draw (e.g. Warhammer SE or EQL draw) into DropCalendar entries.

    Rules:
    - No tickets, single cards, second-hand, or Vinted.
    - If a post names two releases or two unclear times, returns [] (sets no reminder).
    - Labels resale figures strictly as 'staff estimate', never as sold prices.
    - Rings only when lowest staff estimate passes the owner's profit bar after costs; without figures, lists quietly.
    - Draws with an opening-closing window create both an opening reminder and a 1-hour-before-close reminder.
    """
    body = _MARKS_RE.sub("", _NOT_SAID_RE.sub(" ", typed or text or ""))
    combined = f"{body}\n{text or ''}"
    if (
        _TICKET_DROP_RE.search(combined)
        or _SINGLES_RE.search(combined)
        or is_single_card(combined, urls)
        or is_second_hand(combined, urls)
        or "vinted" in combined.lower()
    ):
        return []

    # Ambiguity check: two distinct retail prices or two distinct shop URLs -> unclear which belongs to which
    retails = _parse_money(body, _RETAIL_RE)
    resells = _parse_money(body, _RESELL_RE)
    distinct_retail = {r[0] for r in retails}
    shop_urls = [u for u in (urls or []) if known_shop(u) or host_of(u)]
    distinct_pages = {u.split("?")[0].rstrip("/").lower() for u in shop_urls}
    if len(distinct_retail) > 1 or len(distinct_pages) > 1:
        return []

    title = _extract_staff_title(typed, text)
    if not title:
        return []

    retail = retails[0][0] if retails else None
    low_resell = resells[0][0] if resells else None
    high_resell = resells[0][1] if resells else None
    url = shop_urls[0] if shop_urls else ""
    shop = known_shop(url) if url else ("EQL" if re.search(r"\beql\b", body, re.IGNORECASE) else "UK Retail")

    est_label = ""
    if low_resell:
        est_label = f"Staff estimate: £{low_resell:g}" + (f"–£{high_resell:g}" if high_resell else "")
        if retail:
            est_label += f" (retail £{retail:g})"
    elif retail:
        est_label = f"Retail £{retail:g}"

    should_ring = _staff_profit_passes(title, retail, low_resell, runtime_settings)
    norm = _norm_release_title(title) or hashlib.sha256(title.lower().encode()).hexdigest()[:16]

    # 1) Check for a draw opening-closing window ("EQL opens tomorrow at 12pm - 5pm")
    draw_matches = list(_DRAW_WINDOW_RE.finditer(body))
    if len(draw_matches) > 1:
        return []
    if len(draw_matches) == 1:
        m = draw_matches[0]
        day_str = _opens(m.group("when").strip(), posted, now)
        if not day_str:
            return []
        day_only = day_str[:10]
        t1 = _to_24h(int(m.group("h1")), int(m.group("m1") or 0), m.group("ap1") or m.group("ap2"))
        t2 = _to_24h(int(m.group("h2")), int(m.group("m2") or 0), m.group("ap2"))
        if t1 is None or t2 is None:
            return []
        opens_uk = f"{day_only}T{t1[0]:02d}:{t1[1]:02d}"
        closes_dt = datetime.fromisoformat(f"{day_only}T{t2[0]:02d}:{t2[1]:02d}").replace(tzinfo=LONDON)
        if closes_dt <= datetime.fromisoformat(opens_uk).replace(tzinfo=LONDON):
            return []
        remind_close = closes_dt - timedelta(hours=1)
        close_uk = f"{remind_close:%Y-%m-%dT%H:%M}"
        kind_lbl = m.group("kind").upper()
        base_edition = f"{kind_lbl} draw" + (f" · {est_label}" if est_label else "")
        open_key = hashlib.sha256(f"{STAFF_DROP_SOURCE}:open:{norm}:{day_only}".encode()).hexdigest()
        close_key = hashlib.sha256(f"{STAFF_DROP_SOURCE}:close:{norm}:{day_only}".encode()).hexdigest()
        return [
            {
                "key": open_key,
                "lane": CARDS if is_card_product(title) else "collectible",
                "title": title,
                "edition": base_edition[:120],
                "url": url,
                "shop": shop or kind_lbl,
                "opens_at_uk": opens_uk,
                "time_stated": True,
                "price_gbp": retail,
                "members_only": False,
                "numbered": False,
                "source": STAFF_DROP_SOURCE,
                "alerts": should_ring,
            },
            {
                "key": close_key,
                "lane": CARDS if is_card_product(title) else "collectible",
                "title": f"{title} ({kind_lbl} closes at {t2[0]:02d}:{t2[1]:02d})",
                "edition": f"Closes in 1h ({t2[0]:02d}:{t2[1]:02d})" + (f" · {est_label}" if est_label else ""),
                "url": url,
                "shop": shop or kind_lbl,
                "opens_at_uk": close_uk,
                "time_stated": True,
                "price_gbp": retail,
                "members_only": False,
                "numbered": False,
                "source": STAFF_DROP_SOURCE,
                "alerts": should_ring,
            },
        ]

    # 2) Standard typed release date ("Release Date: Tomorrow", "Release Date: 5 Jan 10am")
    if not url and not retail and not low_resell:
        return []
    said = [(opens, bool(m.group("pre"))) for m in _STAFF_DATE_RE.finditer(body) if (opens := _opens(m.group("said"), posted, now))]
    if not said:
        return []
    # Ambiguity check: two different days or two different hours -> set no reminder
    if len({o[:10] for o, _ in said}) != 1 or len({o for o, _ in said if "T" in o}) > 1:
        return []
    opens_uk, is_pre = max(said, key=lambda one: len(one[0]))
    day_only = opens_uk[:10]
    key = hashlib.sha256(f"{STAFF_DROP_SOURCE}:{'pre' if is_pre else 'rel'}:{norm}:{day_only}".encode()).hexdigest()
    edition = (PRE_ORDER if is_pre else "")
    if est_label:
        edition = f"{edition} · {est_label}".strip(" ·")
    return [
        {
            "key": key,
            "lane": CARDS if is_card_product(title) else "warhammer" if "warhammer" in title.lower() else "collectible",
            "title": title,
            "edition": edition[:120],
            "url": url,
            "shop": shop,
            "opens_at_uk": opens_uk,
            "time_stated": "T" in opens_uk,
            "price_gbp": retail,
            "members_only": False,
            "numbered": False,
            "source": STAFF_DROP_SOURCE,
            "alerts": should_ring,
        }
    ]


_TOMORROW_HEADING_RE = re.compile(
    r"^\s*(?:__|\*\*|#+\s*)?(?:tomorrow(?:'s)?(?:\s+(?:drops?|releases?|flips?))?|releasing\s+tomorrow)(?:__|\*\*)?\s*:?\s*$",
    re.IGNORECASE,
)
_INLINE_RETAIL_RE = re.compile(r"\b(?:retail|rrp|price)\s*[:=\-]?\s*(?:approx\.?\s*)?£\s*(\d[\d,]*(?:\.\d{1,2})?)", re.IGNORECASE)
_INLINE_RESELL_RE = re.compile(
    r"\b(?:resell|resale|sells?\s+for)\s*[:=\-]?\s*(?:approx\.?\s*)?£\s*(\d[\d,]*(?:\.\d{1,2})?)(?:\s*[-–to]+\s*£?\s*(\d[\d,]*(?:\.\d{1,2})?))?",
    re.IGNORECASE,
)


def _read_staff_drop_list(
    body: str,
    urls: list[str],
    posted: datetime,
    now: datetime,
    *,
    runtime_settings: Any = None,
) -> list[dict[str, Any]]:
    """Split a staff '__Tomorrow__' multi-product list into one reminder per product.

    Each bullet/line must clearly carry its own product name and retail/resell figures so there is no
    ambiguity about which price belongs to which product.
    """
    lines = [ln.strip() for ln in (body or "").splitlines()]
    heading_idx = next((i for i, ln in enumerate(lines) if _TOMORROW_HEADING_RE.match(ln)), None)
    if heading_idx is None:
        return []
    day_only = (posted.astimezone(LONDON).date() + timedelta(days=1)).isoformat()
    if day_only < now.astimezone(LONDON).date().isoformat():
        return []

    entries: list[dict[str, Any]] = []
    seen_norms: set[str] = set()
    for raw in lines[heading_idx + 1 :]:
        if not raw:
            continue
        # Stop if a different section heading appears (e.g. "__Later this week__")
        if re.match(r"^(?:__|##)\s*[A-Za-z]", raw) and not _TOMORROW_HEADING_RE.match(raw):
            break
        ret_m = _INLINE_RETAIL_RE.search(raw)
        res_m = _INLINE_RESELL_RE.search(raw)
        if not (ret_m or res_m):
            continue
        # Clean the product title before the retail/resell clauses
        cut_at = min(m.start() for m in (ret_m, res_m) if m is not None)
        title = re.sub(r"^[\s\-•*▸►\d.)]+", "", raw[:cut_at]).strip(" ,.-–:|*_")
        title = re.sub(r"https?://\S+", "", title).strip(" ,.-–:|*_")
        if len(title) < 4:
            continue
        if is_second_hand(raw, urls) or is_single_card(title, urls) or _TICKET_DROP_RE.search(raw):
            continue
        retail = float(ret_m.group(1).replace(",", "")) if ret_m else None
        low_resell = float(res_m.group(1).replace(",", "")) if res_m else None
        high_resell = float(res_m.group(2).replace(",", "")) if (res_m and res_m.group(2)) else low_resell
        est_label = (
            f"£{low_resell:.0f}–£{high_resell:.0f} staff estimate"
            if (low_resell and high_resell and high_resell > low_resell)
            else f"£{low_resell:.0f} staff estimate"
            if low_resell
            else ""
        )
        should_ring = _staff_profit_passes(title, retail, low_resell, runtime_settings)
        norm = _norm_release_title(title)
        if not norm or norm in seen_norms:
            continue
        seen_norms.add(norm)
        key = hashlib.sha256(f"{STAFF_DROP_SOURCE}:rel:{norm}:{day_only}".encode()).hexdigest()
        line_urls = re.findall(r"https?://\S+", raw)
        url = line_urls[0].rstrip(".,)>]") if line_urls else ""
        entries.append(
            {
                "key": key,
                "lane": CARDS if is_card_product(title) else "warhammer" if "warhammer" in title.lower() else "collectible",
                "title": title[:160],
                "edition": est_label[:120],
                "url": url,
                "shop": retailer_name(url) if url else "",
                "opens_at_uk": day_only,
                "time_stated": False,
                "price_gbp": retail,
                "members_only": False,
                "numbered": False,
                "source": STAFF_DROP_SOURCE,
                "alerts": should_ring,
            }
        )
    return entries


def take_staff(
    calendar: DropCalendar,
    typed: str,
    text: str,
    urls: list[str],
    posted: datetime | None,
    *,
    runtime_settings: Any = None,
) -> tuple[int, bool]:
    """Read and store staff-written drops/draws into DropCalendar (deduped across channels by key)."""
    now = calendar.now()
    when = min(posted or now, now)
    entries = _read_staff_drop_list(typed or text, urls, when, now, runtime_settings=runtime_settings)
    if not entries:
        entries = read_staff_drop(typed, text, urls, when, now, runtime_settings=runtime_settings)
    for entry in entries:
        calendar.put(entry)
    return len(entries), any(e.get("alerts") for e in entries)
