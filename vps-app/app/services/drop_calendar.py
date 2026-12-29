"""The drop calendar: things that go on sale at a set time, so that somebody is on the page when they do.

A numbered game, a Red Line Club car or a special-edition book is worth having in its first minutes and is announced days before.
An hourly shop read is no use for that: it says "on sale" when it is too late, and it has no idea of an opening time. So this keeps
what is coming, with the time, and says so twice: when it is first known (or the evening before) and a quarter of an hour before it
opens. No eBay search and no AI anywhere, and no profit is promised, because nobody has looked up what these resell for.

Where the dates come from:

* Super Rare Games (superraregames.com). A game's page is up about a week before its sale: "RELEASING 12TH NOVEMBER 2026, 6PM GMT",
  "4,000 copies", "Maximum order: 2". The list of products gives none of that, and its published_at is NOT the opening time.
  The page's own schema.org price has VAT added twice (£44.64 for a £37.20 game): the price is taken from the list.
* Mattel Creations UK (uk.creations.mattel.com). Some launches are on the page a week ahead, as US Pacific time.
* The "drops" list in the daily research JSON (services/release_radar.py), for what we may not read ourselves. Games Workshop is one:
  www.warhammer-community.com shuts out AI readers in its robots.txt and www.warhammer.com answers with a captcha. We ask neither.

  {"drops": [{"lane": "warhammer", "kind": "book", "title": "Fire Caste", "edition": "Special Edition", "opens": "2026-12-30",
              "price_gbp": null, "url": "", "limited_words": "while stocks last"}]}

  ``opens`` is UK time: "2026-12-30T15:00", or the day alone. ``url`` is the shop's own page or "". Optional: ``time_stated`` (false
  for a guessed hour), ``run_size``, ``per_customer``, ``members_only``, ``shop``. Whatever does not fit is left out. A drop should have the
  same title every day; where only an author or a series is added to it, it is still known, as long as it opens at the same time
  (``_same_drop``).

A shop is asked at most once in eight minutes: its robots.txt first and then daily, one short list an hour, and at most five product
pages an hour, each only for a new product we want and once more on the day before it opens. A shop that refuses is left alone.

Times are kept as the clock on a UK wall shows them ("2026-12-30T15:00") and turned into a moment only to compare: an hour kept as
UTC, or a week added to one, is wrong after the clocks change.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Drop, User
from app.services import lanes, streetwear
from app.services.normalizer import is_excluded_category, is_second_hand, is_single_card, is_unsealed_lego
from app.services.price_history import page_key
from app.services.raffles import LONDON
from app.services.drop_items import note_told
from app.services.safe_web import Page, host_of, is_safe_public_url, read_page, refuse_unsafe_request
from app.services.scarcity import is_numbered, is_timed, stated_copies
from app.services.shop_list import known_shop
from app.services.shop_watch import REFUSED_PAUSE_SECONDS, REFUSED_STATUSES, SLOW_DOWN_SECONDS, parse_shopify_products
from app.services.stacking import shop_key

logger = logging.getLogger("resell-intel.drop-calendar")

USER_AGENT = "shop-stock-reader/1.0 (personal stock tracker; one small list per shop per hour)"
PACIFIC = ZoneInfo("America/Los_Angeles")
RESEARCH = "research"
TOPPS = "topps"  # what Discord posts say of Topps UK's releases (services/topps_calendar.py)
CARDS = "cards"
GAP_SECONDS = 8 * 60  # between two requests to one shop: robots.txt, the list and five pages fit in the hour
LIST_SECONDS, ROBOTS_SECONDS = 3600, 24 * 3600
PAGES_A_ROUND = 5
MAX_TRIES = 3  # errors one page may give
COMING_LOOKS = 5  # a page that says "coming soon" without a date is looked at again on so many days
NEW_DAYS = 10  # a product that has been up longer is not coming, it is there: its page is not read
KEEP_SEEN = 2000

SHOWN_DAYS = 21  # what the page shows, and how far ahead a first message is worth sending
SOON, TOO_LATE = timedelta(minutes=15), timedelta(minutes=30)
TOO_CLOSE = timedelta(hours=2)  # nearer than this, the message just before it opens is enough
FRESH = timedelta(hours=24)  # so long "when it is first known" lasts, when no phone could be reached
RETELL = timedelta(hours=12)  # a research list that says one day in the morning and another in the evening is no two messages a day
TRY_AGAIN = timedelta(minutes=5)  # after a message that reached no phone
MOST_TRIES = 6  # for one user whose phone did not answer while another's did
LEAST_RUN, MOST_RUN = 50, 10_000  # copies the words of a research entry must name for a message, where nothing else says that it is limited ("only 10 copies per store")
EVENING, MORNING, NOON = 18, 8, 12  # the evening before; a day without an hour is told at 08:00, and no more from 12:00
LISTED = 8  # drops named in one message

LANE_NAMES = {**lanes.NAMES, "diecast": "Hot Wheels", "doll": "Collector dolls", "collectible": "Collectibles", CARDS: "Trading cards"}


# ---- the shops ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Opening:
    at: str  # the clock on a UK wall, "2026-11-12T18:00", or the day alone
    stated: bool  # False: the hour is the usual one, or not known
    run_size: int | None = None
    per_customer: int | None = None


_SRG_RE = re.compile(r"^(?:\[[^\]]*(?:Edition|Steelbook)\]\s*)?(?:SRG|SW2|PS5|SE|DE|CE)\s?#\s?\d|^\[[^\]]*Steelbook\]", re.IGNORECASE)
# "TC#164: ... Trading Card Booster Pack" (£3.30), "[Special Edition] SW2 PB#02: A & B", "[Steelbook Case] SRG#100: ..." (an empty case),
# "PS5#23: Tiny Terry's Turbo Trip (PS5) [REPRINT]", "UNSEALED [Deluxe Edition] DE#4"
_SRG_NOT_RE = re.compile(r"\b(?:M?TC|PB)\s?#|\bbundle\b|\breprint|\bsteelbook\s+case\b|\btrading\s+card|\bmystery\b|\bmembership\b|\bunsealed\b", re.IGNORECASE)
_SRG_SAID_RE = re.compile(
    r"RELEAS(?:ING|E\s+DATE)\W{0,6}(?P<d>\d{1,2})(?:ST|ND|RD|TH)?\s+(?P<mon>[A-Z]{3,9}),?\s+(?P<y>20\d\d)"
    r"(?:\W{1,4}(?:AT\s+)?(?P<h>\d{1,2})(?:[:.](?P<m>\d\d))?\s*(?P<ap>AM|PM)\b(?:\s*(?P<zone>GMT|BST|UK|E[SD]?T|P[SD]?T|CES?T)\b)?)?", re.IGNORECASE)
_SRG_USUAL = "18:00"
_BUTTON_RE = re.compile(r'data-release-date="([^"]*)"')
_COPIES_RE = re.compile(r"<li>\s*(\d{1,2},\d{3}|\d{3,5})\s+copies\s*</li>", re.IGNORECASE)
_MAX_ORDER_RE = re.compile(r"Maximum order:\s{0,40}(?:<strong>\s{0,40})?(\d{1,2})\b", re.IGNORECASE)

_MATTEL_RE = re.compile(r"(?<![A-Za-z])RLC(?![a-z])|\bred\s+line\s+club\b|\bskullector\b|\belite\s+64\b", re.IGNORECASE)
# "Similar limited lines": what the shop rations to one or two per customer (tag "limit_2"). On 24 Dec 2026, 30 of the 33 such products
# were gone; of the others 84 of 144
_RATIONED_RE = re.compile(r"\blimit_[12]\b")
_LIMIT_TAG_RE = re.compile(r"\b(?:limit|max_per_order)_(\d{1,2})\b")
_MEMBERS_TAG_RE = re.compile(r"\bbrand_(?:RLC|BSM|MH|MOTU)\b")  # the shop's own page puts "Members Only" on these four
_COMING_DATE_RE = re.compile(r'data-coming-soon-date="([^"]{5,60})"')
_COMING_RE = re.compile(r'data-coming-soon="true"')
_HANDLE_RE = re.compile(r'data-handle="([^"]+)"')
_US_DATE_RE = re.compile(r"([A-Z][a-z]+)\.? (\d{1,2}),? (20\d\d),? (\d{1,2}):(\d\d)(?::\d\d)? ([AP]M)(?: ([A-Z]{2,4}))?")
_LAUNCHES_RE = re.compile(r"\bLaunches ([A-Z][a-z]+) (\d{1,2}),? (20\d\d)")
_PAGE_RE = re.compile(r"/products/[^/?#\s\\.][^/?#\s\\]*")  # a product's page and nothing else of the shop, as robots.txt is asked about this address
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?(?:</\1>|\Z)", re.IGNORECASE | re.DOTALL)  # one that never ends takes the rest, or a bad page takes minutes
_TAG_RE = re.compile(r"<[^<>]*>")


def _plain(page: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", page))).split())


def _day(d: str, month: str, y: str) -> date | None:
    try:
        return datetime.strptime(f"{int(d)} {month[:3].title()} {y}", "%d %b %Y").date()
    except ValueError:
        return None


def _hour(h: str, m: str | None, half: str) -> str | None:
    hour, minute = int(h), int(m or 0)
    return f"{hour % 12 + (12 if half.upper() == 'PM' else 0):02d}:{minute:02d}" if 1 <= hour <= 12 and minute < 60 else None


def wants_superrare(product: dict[str, Any]) -> bool:
    return bool(_SRG_RE.search(product["title"])) and not _SRG_NOT_RE.search(product["title"])


def read_superrare(page: str, product: dict[str, Any]) -> Opening | None:
    """The day is on the product's own button, always as midnight, and the hour only in the text ("6PM GMT"). None without a date."""
    button = _BUTTON_RE.search(page)  # its own comes first: the buttons after it belong to the products it recommends
    said = [(day, m) for m in _SRG_SAID_RE.finditer(_plain(page)) if (day := _day(m["d"], m["mon"], m["y"]))]
    try:
        day = date.fromisoformat(button[1][:10]) if button else None
    except ValueError:
        day = None
    day = day or (said[0][0] if said else None)
    if day is None:
        return None
    # "6PM GMT" in July would be 19:00 on a UK clock, but a UK shop that writes it means 6PM: an hour early is better than an hour late.
    # A text that names another day than the button is out of date, and so is its hour
    hour = next((at for on, m in said if on == day and m["h"] and (m["zone"] or "UK").upper() in ("GMT", "BST", "UK")
                 and (at := _hour(m["h"], m["m"], m["ap"]))), None)
    copies, most = _COPIES_RE.search(page), _MAX_ORDER_RE.search(page)
    return Opening(f"{day}T{hour or _SRG_USUAL}", hour is not None, int(copies[1].replace(",", "")) if copies else None, int(most[1]) if most else None)


def wants_mattel(product: dict[str, Any]) -> bool:
    if re.search(r"\bmembership\b", product["title"], re.IGNORECASE):
        return False
    return bool(_MATTEL_RE.search(f"{product['title']} {product['type']}") or _RATIONED_RE.search(product["type"]))


def read_mattel(page: str, product: dict[str, Any]) -> Opening | None:
    """data-coming-soon-date="December 8 2026, 01:00:30 AM PDT" is 09:00 in the UK: Pacific time by the clock there, whatever the letters
    say ("PDT" in December). It has been 09:00 and 17:00 so far, so a page without an hour gets none."""
    most = _LIMIT_TAG_RE.search(product["type"])
    per_customer = int(most[1]) if most and int(most[1]) else None
    dates = list(_COMING_DATE_RE.finditer(page))
    handle = product["url"].rsplit("/", 1)[-1]
    if len({m[1] for m in dates}) > 1:  # other products on the page are coming too: only the one that belongs to this
        dates = [m for m in dates if (before := _HANDLE_RE.findall(page[max(0, m.start() - 3000):m.start()])) and before[-1] == handle]
    if dates and (m := _US_DATE_RE.search(dates[0][1])) and (day := _day(m[2], m[1], m[3])):
        zone = PACIFIC if (m[7] or "") in ("PT", "PST", "PDT") else LONDON if (m[7] or "") in ("GMT", "BST") else None
        if zone is None or (at := _hour(m[4], m[5], m[6])) is None:
            return Opening(day.isoformat(), False, None, per_customer)
        opens = datetime.fromisoformat(f"{day}T{at}").replace(tzinfo=zone).astimezone(LONDON)
        return Opening(f"{opens:%Y-%m-%dT%H:%M}", at != "00:00", None, per_customer)  # midnight is what an hour nobody filled in looks like
    if (m := _LAUNCHES_RE.search(_plain(page))) and (day := _day(m[2], m[1], m[3])):
        return Opening(day.isoformat(), False, None, per_customer)
    return None


def _mattel_lane(title: str) -> str:
    if re.search(r"\bmonster\s+high\b|\bbarbie\b|\bken\b|\bdolls?\b|\bskullector\b", title, re.IGNORECASE):
        return "doll"
    return "diecast" if re.search(r"\bhot\s+wheels\b|\bmatchbox\b|\bRLC\b|\belite\s+64\b", title, re.IGNORECASE) else "collectible"


@dataclass(frozen=True)
class DropShop:
    key: str  # the source of its rows
    name: str
    base_url: str
    setting: str
    wants: Callable[[dict[str, Any]], bool]
    read: Callable[[str, dict[str, Any]], Opening | None]
    lane: Callable[[str], str]


DROP_SHOPS = (
    DropShop("superrare", "Super Rare Games", "https://superraregames.com", "drop_superrare_enabled", wants_superrare, read_superrare, lambda title: lanes.GAME),
    DropShop("mattel", "Mattel Creations", "https://uk.creations.mattel.com", "drop_mattel_enabled", wants_mattel, read_mattel, _mattel_lane),
)
SETTINGS = {**{shop.key: shop.setting for shop in DROP_SHOPS}, RESEARCH: "drop_research_enabled", TOPPS: "drop_topps_enabled"}


# ---- robots.txt -----------------------------------------------------------------------------------------------
def _fits(rule: str, path: str) -> bool:
    """RFC 9309: "*" stands for anything, "$" at the end for the end. Without a regular expression, as the file is somebody else's."""
    path, parts, to_the_end = unquote(path), [unquote(part) for part in rule.removesuffix("$").split("*")], rule.endswith("$")
    if not path.startswith(parts[0]):
        return False
    at = len(parts[0])
    for part in parts[1:]:
        found = path.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return not to_the_end or at == len(path) or (len(parts) > 1 and path.endswith(parts[-1]))


def _without_mark(text: str) -> str:
    """Windows editors put a byte-order mark before the first line, which would then be no "User-agent" line and its rules be lost."""
    return text.removeprefix("\u00ef\u00bb\u00bf").lstrip("\ufeff")


def is_robots_file(text: str) -> bool:
    return bool(re.search(r"^[ \t]*user-agent[ \t]*:", _without_mark(text), re.IGNORECASE | re.MULTILINE))


def robots_allow(robots: str, url: str) -> bool:
    """Whether robots.txt lets this reader open a page. Its own group counts if there is one, else the one for "*", and of the rules that
    fit the longest. (Python's own robotparser takes the first that fits: these shops' files begin with "Allow: /", so it finds nothing
    closed.) A text that is no robots.txt, such as a captcha page, allows nothing."""
    ours, parts = USER_AGENT.split("/", 1)[0].lower(), urlsplit(url)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    groups: dict[str, list[tuple[bool, str]]] = {}
    names: set[str] = set()
    open_group = False  # several User-agent lines in a row share the rules that follow
    for line in _without_mark(robots).splitlines():
        word, _, value = line.split("#", 1)[0].partition(":")
        word, value = word.strip().lower(), value.strip()
        if word == "user-agent":
            names = names if open_group else set()
            open_group = True
            if (name := re.split(r"[/\s]", value.lower(), maxsplit=1)[0]) in (ours, "*"):  # "shop-stock-reader/1.0" is us as well
                names.add(name)
                groups.setdefault(name, [])
        elif word in ("allow", "disallow"):
            open_group = False
            for name in names:
                if value:
                    groups[name].append((word == "allow", value))
    fitting = [(len(unquote(rule)), allow) for allow, rule in groups.get(ours, groups.get("*", [])) if _fits(rule, path)]
    return is_robots_file(robots) and (not fitting or max(fitting)[1])


# ---- the research list ----------------------------------------------------------------------------------------
MAX_IMPORTED, MAX_DAYS_AHEAD = 60, 120
ALERT, SHOW = "alert", "show"
# Not worth a place on the calendar in any edition: rules, what is made for whoever orders it, and what never sells out
_GW_NEVER_RE = re.compile(r"\b(?:codex(?:es)?|battletomes?|army\s+books?|arcane\s+journals?|rule\s?books?|core\s+(?:rules|book)|liber|white\s+dwarf|combat\s+patrol|"
                          r"made[\s-]to[\s-]order|print[\s-]on[\s-]demand|audio\s?(?:books?|dramas?)|e-?books?|mp3)\b", re.IGNORECASE)
_GW_GOODS_RE = re.compile(r"\b(?:paints?|contrast|spray|dice|brush(?:es)?|tools?|bases|(?:data)?cards?|spearhead|start\s+collecting|starter\s+set)\b", re.IGNORECASE)
_GW_FIGURE_RE = re.compile(r"\b(?:miniatures?|figures?)\b", re.IGNORECASE)
_EDITION = r"(?:special|limited|premium|collector'?s|legacy)"
_GW_EDITION_RE = re.compile(rf"\b{_EDITION}\s+(?:\w+\s+){{0,2}}edition\b|\({_EDITION}\)", re.IGNORECASE)  # "Bjorn: The Fell-Handed (Limited)"
_GW_BOOKS_RE = re.compile(r"\bblack\s+library\b|\bhorus\s+heresy\b|\bsiege\s+of\s+terra\b|\bnovels?\b|\bhard\s?(?:back|cover)\b|\bomnibus\b|"
                          r"\banthology\b", re.IGNORECASE)
_GW_SET_RE = re.compile(r"\barmy\s+sets?\b|\bbattle\s?force\b", re.IGNORECASE)
_GW_BOX_RE = re.compile(r"\bbattle\s?(?:group|march)\b|\bbox(?:ed|es)?\b|\bset\b", re.IGNORECASE)
_SCARCE_RE = re.compile(r"\blimited\b|\bnumbered\b|\bwhile\s+(?:stocks?|supplies)\s+lasts?\b|\bone[\s-]off\b|"
                        r"\buntil\s+(?:it\W?s\s+|they\W?re\s+)?(?:sold\s+out|gone)\b", re.IGNORECASE)
_LIMITED_RE = re.compile(rf"{_SCARCE_RE.pattern}|\b(?:special|collector'?s|deluxe|signed|anniversary)\s+(?:\w+\s+){{0,2}}edition\b|\bexclusive\b|\bsteelbook\b|"
                         r"\bballot\b|\bskullector\b|\bRLC\b", re.IGNORECASE)
_NOT_PLAIN_RE = re.compile(r"[<>]|://|\bwww\.", re.IGNORECASE)  # a name with a link or a tag in it is no name
_OPENS_RE = re.compile(r"20\d\d-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?")
_NOT_A_SHOP_RE = re.compile(r"(?:^|\.)(?:ebay|vinted|depop|gumtree|facebook|instagram|discord|reddit|hotukdeals|stockx|t|x|twitter|bit|tinyurl)\.[a-z.]+$")
_FILLER = {"warhammer", "40", "000", "40k", "age", "of", "sigmar", "black", "library", "horus", "heresy", "special", "limited", "premium", "collectors", "collector",
           "legacy", "hardback", "hardcover", "novel", "book"}
GAMES_WORKSHOP = "https://www.warhammer.com/en-GB/home"  # where a tap leads when the list gives no page. Never opened by the app


def wanted_warhammer(title: str, kind: str = "") -> str:
    """"alert", "show" or "" for something Games Workshop puts on sale, by what it says of itself (the edition belongs to the title).

    Only the special-edition books pay, and even those little: five of the six since September 2026 made £6 to £20, one over £100. Of the 15
    Christmas battleforces only two sold out; six were at 15% off on 24 December. So those are shown and nobody is woken for them."""
    title, kind = title.replace("’", "'"), kind.lower()
    if _GW_NEVER_RE.search(f"{title} {kind}"):
        return ""
    is_box = bool(re.search(r"box|set|force|miniature|army|group", kind) or _GW_SET_RE.search(title) or re.search(r"\bbox(?:ed)?\b", title, re.IGNORECASE))
    is_book = bool(re.search(r"\b(?:book|novel)\b", kind) or (not is_box and _GW_BOOKS_RE.search(title)))
    if is_book:
        return ALERT if _GW_EDITION_RE.search(title) else ""
    text = f"{title} {kind}"
    if _GW_GOODS_RE.search(text):
        return ""
    if _GW_SET_RE.search(text) or (_GW_BOX_RE.search(text) and (_SCARCE_RE.search(text) or "christmas" in text.lower())):
        return SHOW
    return SHOW if _GW_EDITION_RE.search(title) and not _GW_FIGURE_RE.search(text) else ""  # "Fire Caste Special Edition", and nobody said it is a book


def usual_hour(lane: str, is_book: bool, day: date) -> str:
    """Games Workshop gives the day and not the hour. Since late August 2026 the special-edition books open on a Wednesday at 15:00 UK, and
    everything else on a Saturday at 10:00. On any other day nobody knows."""
    if lane != lanes.WARHAMMER:
        return ""
    return "15:00" if is_book and day.weekday() == 2 else "10:00" if day.weekday() == 5 else ""


def drop_key(lane: str, title: str, edition: str = "") -> str:
    """The same drop under the names two days' lists give it: "Fire Caste" + "Special Edition" and "Warhammer 40,000: Fire Caste Special Edition"."""
    return hashlib.sha256(f"{lane}:{' '.join(sorted(_name_words(lane, title, edition)))}".encode()).hexdigest()


def _name_words(lane: str, title: str, edition: str = "") -> set[str]:
    plain = unicodedata.normalize("NFKD", f"{title} {edition}".lower()).encode("ascii", "ignore").decode().replace("'", "")
    words = set(re.findall(r"[a-z0-9]+", plain)) - {"the", "a", "an", "and", "edition"} or {plain}
    if lane == lanes.WARHAMMER:
        words = words - _FILLER or words
    return words


# One word more that makes it another thing: "Hades II", "Hades Collector's Edition", "Fire Caste signed"
_ANOTHER_RE = re.compile(r".*\d.*|i{1,3}|i?v|vi{1,3}|i?x|signed|numbered|deluxe|collectors?|ultimate|premium|limited|special|exclusive|steelbook|bundle|box|set|slipcased?|leather|"
                         r"standard|gold|silver|black|white|red|blue|green|pink|purple|chrome|soundtrack|vinyl|zoetrope|picture|splatter|marbled?|anniversary|omnibus|plush|pendants?|magnets?|artbook|audiobook|expansion|remastered|remake|amiibo|figure|statue|controller|case|pin|print")
_BY_RE = re.compile(r"(?<=\w)\s+by\s+.*", re.IGNORECASE)
SAME_WITHIN = timedelta(days=7)  # two entries that far apart are two drops, unless their names are the same
_PRODUCT_PAGE_RE = re.compile(r"/(?:products?|book)/[^/?#]", re.IGNORECASE)


def _same_drop(row: Drop, found: dict[str, Any]) -> bool:
    """An AI writes the research list anew each day: "Fire Caste", "Fire Caste by Peter Fehervari" and "Fire Caste (Peter Fehervari)" are one book.

    A name that is only alike never moves a drop to another time: "Hollow Knight" on Tuesday and "Hollow Knight Silksong" next Monday are two.
    Nor is the members' opening the general one, on whatever page. A second row costs a message, but one row for two drops costs an opening."""
    if row.source != RESEARCH or row.lane != found["lane"] or shop_key(row.shop) != shop_key(found["shop"]) \
            or abs(moment(row.opens_at_uk) - moment(found["opens_at_uk"])) > SAME_WITHIN:
        return False
    times = row.opens_at_uk, found["opens_at_uk"]
    one_time = times[0] == times[1] or times[0][:10] == times[1][:10] and not (row.time_stated and found["time_stated"])
    if row.members_only != found["members_only"] and not one_time:
        return False
    if row.lane != lanes.WARHAMMER and row.url and found["url"]:  # Games Workshop's news is another page every day
        if page_key(row.url) != page_key(found["url"]):
            return False  # a page each
        if _PRODUCT_PAGE_RE.search(found["url"]):  # whatever the hour: a drop that was put off is told as a new time, not as a second drop
            return True  # "Quicksilver (Special Edition)", and the next day "(Signed Special Edition)" on the same product's page
    names = [(row.title, row.edition), (found["title"], found["edition"])]
    if sum(bool(_BY_RE.search(title)) for title, _ in names) == 1:  # only one of the two names the author: "Stand by Me" is not "Stand by You"
        names = [(_BY_RE.sub("", title), edition) for title, edition in names]
    one, other = (_name_words(found["lane"], *name) for name in names)
    shared = 1 if row.lane in (lanes.WARHAMMER, lanes.BOOK) else 2  # "Longshot" and "Longshot (Rob Young)": many books have one word for a name
    return one == other or one_time and len(one & other) >= shared and (one <= other or other <= one) and not any(_ANOTHER_RE.fullmatch(word) for word in one ^ other)


class _Unfit(ValueError):
    """Why an entry of the list is left out, in a word or two for /health."""


def _words(item: dict[str, Any], name: str, most: int) -> str:
    value = item.get(name)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > most:
        raise _Unfit(name)
    value = " ".join("".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in value).split())  # no control or right-to-left marks
    if _NOT_PLAIN_RE.search(value):
        raise _Unfit(name)
    return value


def _number(item: dict[str, Any], name: str, most: float, *, whole: bool = False) -> float | int | None:
    value = item.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)) or not 0 < value <= most:
        raise _Unfit(name)
    return value


def _yes(item: dict[str, Any], name: str, default: bool) -> bool:
    value = item.get(name)
    if not isinstance(value, bool | None):
        raise _Unfit(name)
    return default if value is None else value


def _opens(item: dict[str, Any], now: datetime) -> str:
    """The day, or the day and hour on a UK clock. "2026-12-30T15:00:00Z" is turned into it."""
    value = item.get("opens")
    if not isinstance(value, str) or not _OPENS_RE.fullmatch(value):
        raise _Unfit("opens")
    try:
        when = datetime.fromisoformat(value)
        if when.tzinfo is not None:
            when = when.astimezone(LONDON)
    except (ValueError, OverflowError) as exc:
        raise _Unfit("opens") from exc
    today = now.astimezone(LONDON).date()
    if not today <= when.date() <= today + timedelta(days=MAX_DAYS_AHEAD):
        raise _Unfit("date out of range")
    if "T" not in value or (when.hour, when.minute) == (0, 0):  # midnight is what an unknown hour looks like
        return when.date().isoformat()
    return f"{when:%Y-%m-%dT%H:%M}"


def read_entry(item: Any, now: datetime) -> dict[str, Any]:
    """One entry of the research list as a row's fields. It is outside text: _Unfit for anything that is not exactly what it should be."""
    if not isinstance(item, dict):
        raise _Unfit("no entry")
    title, edition, kind = _words(item, "title", 200), _words(item, "edition", 80), _words(item, "kind", 40)
    named, scarce, lane, url = _words(item, "shop", 80), _words(item, "limited_words", 200), item.get("lane"), item.get("url")
    if len(title) < 3:
        raise _Unfit("title")
    if not isinstance(lane, str) or lane not in LANE_NAMES or lane == CARDS:  # (the research list has a part of its own for card boxes)
        raise _Unfit("lane")
    if url in (None, ""):
        url = ""
    elif not isinstance(url, str) or len(url) > 500 or not url.isascii() or re.search(r"[\s\"'<>\\]", url) or not is_safe_public_url(url) \
            or _NOT_A_SHOP_RE.search(host_of(url)):
        raise _Unfit("url")
    whole = title if not edition or edition.lower() in title.lower() else f"{title} ({edition})"
    if is_second_hand(whole, [url]) or is_single_card(whole, [url]) or is_excluded_category(whole, [url]) or is_unsealed_lego(whole) \
            or (host_of(url).endswith("superraregames.com") and _SRG_NOT_RE.search(whole)) or re.search(r"\bmembership\b|\btickets\b", whole, re.IGNORECASE):
        raise _Unfit("not what we buy")
    opens, stated = _opens(item, now), _yes(item, "time_stated", True)
    shop, is_known = known_shop(url) or host_of(url).removeprefix("www."), not url or bool(known_shop(url))
    members, said = _yes(item, "members_only", False), f"{whole}. {scarce}"  # "limited to 750 copies" may stand in the words alone
    given = _number(item, "run_size", 1_000_000, whole=True)
    copies = given or int(stated_copies(said).replace(",", "") or 0) or None
    uncapped = not copies and is_timed(said)  # "hand-numbered, made to order": as many as are ordered
    if lane == lanes.WARHAMMER or (lane != lanes.GAME and lanes.lane_of(whole, url) == lanes.WARHAMMER):
        lane = lanes.WARHAMMER
        wanted = wanted_warhammer(f"{whole} {scarce}", kind)
        if not wanted:
            raise _Unfit("warhammer we do not follow")
        if "T" not in opens and (hour := usual_hour(lane, wanted == ALERT, date.fromisoformat(opens))):
            opens, stated = f"{opens}T{hour}", False
        if not url or host_of(url).endswith("warhammer-community.com"):  # their news page: no shop, but theirs
            url, shop, is_known = url or GAMES_WORKSHOP, "Warhammer", True
    elif lane in lanes.WORN:  # two names of which people queue for one: "Palace x Oakley". A label's own weekly drop is only listed
        wanted = ALERT if streetwear.is_collaboration(whole) and len(streetwear.read(whole).makers) > 1 else SHOW
    else:
        # A number in the title alone is often a series ("Porsche 911 #123/250"), and 30,000 copies of a hardback are no limit
        few = given <= MOST_RUN if given else LEAST_RUN <= int(stated_copies(f"{edition}. {scarce}").replace(",", "") or 0) <= MOST_RUN
        wanted = ALERT if few or lane == lanes.VINYL or _LIMITED_RE.search(f"{whole} {scarce}") else SHOW  # (who hears of a record: drop_board.is_told)
    return {"key": drop_key(lane, title, f"{edition} members only" if members else edition), "lane": lane, "title": title,
            "edition": edition if edition.lower() not in title.lower() else "", "url": url,
            "shop": shop or named or "UK shops", "opens_at_uk": opens, "time_stated": stated and "T" in opens, "price_gbp": _number(item, "price_gbp", 5000),
            "run_size": copies, "numbered": is_numbered(said) and not uncapped, "uncapped": uncapped, "per_customer": _number(item, "per_customer", 100, whole=True),
            "members_only": members, "source": RESEARCH,
            # a message that says "be quick" must not lead to a shop the app has never heard of: that one is only shown, by its address
            "alerts": wanted == ALERT and is_known}


# ---- times ----------------------------------------------------------------------------------------------------
def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def moment(opens: str) -> datetime:
    """The moment a UK wall time stands for; for a day without an hour, 08:00."""
    return datetime.fromisoformat(opens if "T" in opens else f"{opens}T{MORNING:02d}:00").replace(tzinfo=LONDON).astimezone(timezone.utc)


def _evening_before(opens: str) -> datetime:
    return datetime.combine(date.fromisoformat(opens[:10]) - timedelta(days=1), datetime.min.time().replace(hour=EVENING), LONDON).astimezone(timezone.utc)


def first_due(drop: Drop, now: datetime) -> bool:
    """Time for the first message: it was only just learned, or it is the evening before. Never when it opens within two hours.

    Topps names several releases a day, a week or two ahead: those wait for the evening before, all in one message, also one that was put off
    and told so earlier. The hour is often known only after that, and is news at once. None of it is worth a ring in the night."""
    opens, evening = moment(drop.opens_at_uk), _evening_before(drop.opens_at_uk)
    hour_learned = drop.source == TOPPS and drop.told_for == drop.opens_at_uk[:10]
    if drop.source == TOPPS and opens - now > TOO_CLOSE:
        if now.astimezone(LONDON).hour < MORNING and ("T" not in drop.opens_at_uk or opens - now > 2 * TOO_CLOSE):
            return False
        if drop.told_at and _aware(drop.told_at) + RETELL <= evening <= now:
            return True
    if drop.told_for == drop.opens_at_uk or opens - now <= TOO_CLOSE or (drop.told_at and now - _aware(drop.told_at) < RETELL and not hour_learned):
        return False
    just_known = now - _aware(drop.dated_at) < FRESH and (drop.source != TOPPS and opens - now <= timedelta(days=SHOWN_DAYS) or bool(drop.told_for))
    return just_known or now >= evening


def soon_due(drop: Drop, now: datetime) -> bool:
    """Time for the second: from a quarter of an hour before it opens to half an hour after. Without an hour, in the morning of that day."""
    opens = moment(drop.opens_at_uk)
    if drop.soon_for == drop.opens_at_uk:
        return False
    if "T" not in drop.opens_at_uk:
        return opens <= now < _last_call(drop)
    return opens - SOON <= now <= _last_call(drop)


def _last_call(drop: Drop) -> datetime:
    """How late the second message still helps. Topps opens in the afternoon, so there a day without an hour is told until the evening."""
    opens = moment(drop.opens_at_uk)
    return opens + (TOO_LATE if "T" in drop.opens_at_uk else timedelta(hours=(EVENING if drop.source == TOPPS else NOON) - MORNING))


def when_label(opens: str) -> str:
    """"Thu 12 Nov 18:00", or "Thu 12 Nov"."""
    at = datetime.fromisoformat(opens)
    return f"{at:%a %-d %b %H:%M}" if "T" in opens else f"{at:%a %-d %b}"


# ---- the messages ---------------------------------------------------------------------------------------------
def full_name(drop: Drop) -> str:
    return f"{drop.title} ({drop.edition})" if drop.edition else drop.title


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else f"{text[:most].rsplit(' ', 1)[0].rstrip(' ,.:;-–(')}…"


def short_name(drop: Drop, most: int) -> str:
    """The name for a line with room for about this many letters. The edition says what is sold, so it is the title that is cut."""
    name = full_name(drop)
    if len(name) <= most:
        return name
    title, edition = m.groups() if (m := re.fullmatch(r"(.*\S)\s*\(([^()]+)\)", name)) else (name, "")
    edition = _cut(edition, most * 2 // 3)
    return f"{_cut(title, most - len(edition) - 3)} ({edition})" if edition else _cut(title, most)


def _price(drop: Drop) -> str:
    return f"£{drop.price_gbp:.2f}" if drop.price_gbp else ""


def terms(drop: Drop) -> list[str]:
    """"4,000 copies", "2 per customer", "members only"."""
    said = [f"{drop.run_size:,} copies" if drop.run_size else "", f"{drop.per_customer} per customer" if drop.per_customer else "",
            "" if not drop.members_only else "members only, needs the RLC membership" if drop.lane == "diecast" else "members only"]
    return [s for s in said if s]


def _hour_note(drop: Drop) -> str:
    if "T" not in drop.opens_at_uk:
        return "The hour is not known" + (" yet. You are told when one of your groups posts it" if drop.source == TOPPS else "")
    return "" if drop.time_stated else "That is the usual hour, not a stated one: look a little earlier"


def _moved_from(drop: Drop, before: dict[int, str] | None) -> str:
    """The time a user was told earlier, when this is another one. The hour of a day they know of is no new time."""
    was = (before or {}).get(drop.id, "")
    return "" if drop.opens_at_uk.startswith(was) else was


NO_PROMISE = "Resale value not checked. New, so there may be no eBay sales yet"


def message(drops: list[Drop], now: datetime, *, soon: bool, before: dict[int, str] | None = None) -> tuple[str, str]:
    """(title, body) for one drop, or for all that are due at once. ``before``: the time a user was told earlier, by drop."""
    first = drops[0]
    if len(drops) == 1:
        opens, name, was = first.opens_at_uk, full_name(first), _moved_from(first, before)
        if not soon:
            head = f"{'NEW TIME' if was else 'OPENS'} {when_label(opens).upper()}"
        elif "T" not in opens:
            head = "OPENS TODAY"
        else:
            head = f"{'OPEN SINCE' if now >= moment(opens) else 'OPENS AT'} {opens[11:]}"
        lines = [name, f"{'On sale' if soon and now >= moment(opens) and 'T' in opens else 'Goes on sale'} {when_label(opens)} UK time at {first.shop}"
                 + (f" (it was {when_label(was)})" if was and not soon else ""),
                 _hour_note(first), " · ".join([_price(first) or "Price not given", *terms(first)]), NO_PROMISE]
        return f"{head}: {short_name(first, 70)}" + (f" - {_price(first)}" if first.price_gbp else ""), "\n".join(line for line in lines if line)
    times = {d.opens_at_uk for d in drops}
    if soon:
        title = f"{len(drops)} DROPS OPEN " + ("NOW OR SOON" if len(times) > 1 else f"AT {first.opens_at_uk[11:]}" if "T" in first.opens_at_uk else "TODAY")
    else:
        title = f"{len(drops)} DROPS COMING, THE FIRST {when_label(first.opens_at_uk).upper()}"
    lines = [("New time, " if not soon and _moved_from(d, before) else "") + when_label(d.opens_at_uk)
             + (" (hour not known)" if "T" not in d.opens_at_uk else "" if d.time_stated else " (usual hour)") + ": "
             + ", ".join([short_name(d, 110), *([_price(d)] if d.price_gbp else []), *terms(d)]) for d in drops[:LISTED]]
    more = [f"and {len(drops) - LISTED} more"] if len(drops) > LISTED else []
    return title, "\n".join([*lines, *more, NO_PROMISE])


# ---- the calendar ---------------------------------------------------------------------------------------------
@dataclass
class _Late:
    user_id: int
    opens: dict[int, str]  # drop -> when it was to open as the message was written
    soon: bool
    after: datetime  # not before this
    was: dict[int, str]  # drop -> the time its last message had named, before the one that failed
    tries: int = 1


class DropCalendar:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], notify: Callable[[int, str, str, list[int]], Awaitable[Any]],
                 http_client: httpx.AsyncClient | None = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.session_factory, self.http_client, self._now = settings, session_factory, http_client, now
        self.notify = notify  # (user, title, body, the drops it is about) -> False when it reached no phone
        self.wants: Callable[[int, Drop], bool] = lambda user_id, drop: True  # a record without a stated run is only listed (set in main.py)
        self.muted: Callable[[int, str, str], bool] = lambda user_id, title, url: False
        self.stats: Counter = Counter()
        self.research: dict[str, Any] = {"read_at": "", "listed": 0, "left_out": {}}
        self._robots: dict[str, tuple[str, float]] = {}  # shop -> its robots.txt and when it was read. Not kept: a restart reads it again
        self._next: dict[str, float] = {}  # shop -> not before this, as its robots.txt could not be read
        self._quiet_until: datetime | None = None  # a message reached no phone: wait a little
        self._late: list[_Late] = []  # messages that reached others and not this user: theirs is tried again. A restart forgets them
        self._taking_in = False  # half a research list is stored: its drops are told in one message, not in two
        self._tasks: list[asyncio.Task] = []
        self.path = Path(settings.version_file_path).with_name("drop_calendar.json")
        self.state = {shop.key: self._fresh_state() for shop in DROP_SHOPS}
        self._load()

    @staticmethod
    def _fresh_state() -> dict[str, Any]:
        """``waiting``: page -> the product whose page is still to be read. ``pages``: how many were read since the last list."""
        return {"asked_at": 0.0, "list_at": 0.0, "read_at": "", "paused_until": 0.0, "slow_downs": 0, "pages": 0, "error": "", "seen": [], "waiting": {}}

    def _load(self) -> None:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for key, state in self.state.items():
                mine = saved.get(key) or {}
                state.update({k: mine[k] for k, v in state.items() if isinstance(mine.get(k), (int, float) if isinstance(v, (int, float)) else type(v))})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:  # a damaged file only means starting afresh
            logger.warning("Could not read what the drop calendar knew: %s", exc)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_suffix(".new")
            fresh.write_text(json.dumps(self.state), encoding="utf-8")
            fresh.replace(self.path)
        except OSError as exc:
            logger.warning("Could not save what the drop calendar knows: %s", exc)

    def now(self) -> datetime:
        return self._now()

    def is_on(self, source: str) -> bool:
        return bool(getattr(self.settings, SETTINGS.get(source, ""), False))

    # ---- reading the shops ------------------------------------------------------------------------------------
    async def step(self) -> str:
        """At most one request, to the first shop whose turn it is. Returns what was read, "superrare list", or ""."""
        now = self._now()
        for shop in DROP_SHOPS:
            state = self.state[shop.key]
            if not self.is_on(shop.key) or now.timestamp() < max(state["paused_until"], state["asked_at"] + GAP_SECONDS, self._next.get(shop.key, 0.0)):
                continue
            if (turn := self._turn(shop, now)) is None:
                continue
            what, url = turn
            state["asked_at"] = now.timestamp()  # kept on disk: ten restarts in an hour are not ten reads
            try:
                await {"robots": self._read_robots, "list": self._read_list, "page": self._read_page}[what](shop, url, now)
            finally:
                self._save()
            return f"{shop.key} {what}"
        return ""

    def _turn(self, shop: DropShop, now: datetime) -> tuple[str, str] | None:
        state, robots = self.state[shop.key], self._robots.get(shop.key)
        if robots is None or now.timestamp() - robots[1] >= ROBOTS_SECONDS:
            return "robots", f"{shop.base_url}/robots.txt"
        if now.timestamp() - state["list_at"] >= LIST_SECONDS:
            url = f"{shop.base_url}/products.json?limit=50"
            if robots_allow(robots[0], url):
                return "list", url
            state["error"] = "its robots.txt closes the product list"
            return None
        if state["pages"] >= PAGES_A_ROUND:
            return None
        waiting = sorted((w for w in state["waiting"].items() if w[1]["after"] <= now.timestamp()), key=lambda w: w[1]["published"], reverse=True)
        for url in [*self._to_check_again(shop, now), *(url for url, _ in waiting)]:
            if robots_allow(robots[0], url):
                return "page", url
            state["waiting"].pop(url, None)
            state["error"] = "its robots.txt closes a product page"
        return None

    def _to_check_again(self, shop: DropShop, now: datetime) -> list[str]:
        """The pages of what opens tomorrow or later today and has not been looked at since the day before began: dates move."""
        today = now.astimezone(LONDON).date()
        with self.session_factory() as db:
            rows = db.execute(select(Drop).where(Drop.source == shop.key, Drop.taken_off.is_(False), Drop.opens_at_uk >= today.isoformat(),
                                                 Drop.opens_at_uk < (today + timedelta(days=2)).isoformat())).scalars().all()
        waiting = self.state[shop.key]["waiting"]
        return [r.url for r in rows if moment(r.opens_at_uk) > now and waiting.get(r.url, {}).get("after", 0.0) <= now.timestamp()
                and _aware(r.checked_at).astimezone(LONDON).date() < date.fromisoformat(r.opens_at_uk[:10]) - timedelta(days=1)]

    async def _get(self, shop: DropShop, url: str, accept: str, now: datetime) -> Page | None:
        """The page, or None. A shop that says "too many requests" or refuses is left alone, by the shop watchers' rules (shop_watch._get)."""
        state = self.state[shop.key]
        # No redirects are followed: robots.txt was asked about this page and no other
        client = self.http_client or httpx.AsyncClient(timeout=15.0, event_hooks={"request": [refuse_unsafe_request]})
        try:
            page = await read_page(client, url, {"User-Agent": USER_AGENT, "Accept": accept})
        except httpx.HTTPError as exc:
            state["error"] = exc.__class__.__name__
            self.stats[f"{shop.key}: failed"] += 1
            return None
        finally:
            if self.http_client is None:
                await client.aclose()
        if page.status_code == 429:
            state["slow_downs"] += 1
            asked = page.headers.get("retry-after", "")
            wait = min(SLOW_DOWN_SECONDS * 2 ** min(state["slow_downs"] - 1, 5), REFUSED_PAUSE_SECONDS)
            state["paused_until"] = now.timestamp() + max(wait, min(int(asked), 30 * 86400) if re.fullmatch(r"\d{1,9}", asked) else 0)
            state["error"] = "asked us to slow down"
        elif page.status_code in REFUSED_STATUSES:
            state["paused_until"] = now.timestamp() + REFUSED_PAUSE_SECONDS
            state["error"] = f"refused ({page.status_code}), left alone for a day"
        elif page.status_code != 200 or page.cut:
            state["error"] = "too big to read" if page.cut else f"answered {page.status_code}"
        else:
            return page
        self.stats[f"{shop.key}: {state['error']}"] += 1
        return page if page.status_code in (404, 410) else None

    async def _read_robots(self, shop: DropShop, url: str, now: datetime) -> None:
        self._robots.pop(shop.key, None)
        page = await self._get(shop, url, "text/plain", now)
        if page is None or page.status_code != 200 or not is_robots_file(page.text):
            if page is not None:
                self.state[shop.key]["error"] = "no robots.txt to go by"
            self._next[shop.key] = now.timestamp() + LIST_SECONDS  # without it nothing is read
            return
        self._robots[shop.key] = (page.text, now.timestamp())

    async def _read_list(self, shop: DropShop, url: str, now: datetime) -> None:
        state = self.state[shop.key]
        state.update(list_at=now.timestamp(), pages=0)
        page = await self._get(shop, url, "application/json", now)
        if page is None or page.status_code != 200:
            return

        def products() -> list[dict[str, Any]] | None:
            data = page.json()
            return parse_shopify_products(data, shop.base_url) if isinstance(data, dict) and isinstance(data.get("products"), list) else None

        try:
            listed = await asyncio.to_thread(products)
        except (ValueError, AttributeError, TypeError):
            listed = None
        if listed is None:
            state["error"] = "not a product list"
            self.stats[f"{shop.key}: not a product list"] += 1
            return
        state.update(read_at=now.isoformat(timespec="minutes"), slow_downs=0, error="")
        self.stats[f"{shop.key}: read"] += 1
        seen = set(state["seen"])
        for product in listed:
            entry = {k: product[k] for k in ("title", "url", "price", "image", "type", "published")}
            if product["id"] in seen:
                if product["url"] in state["waiting"]:
                    state["waiting"][product["url"]].update(entry)
                continue
            state["seen"].append(product["id"])
            if shop.wants(product) and _PAGE_RE.fullmatch(product["url"][len(shop.base_url):]) and self._just_listed(product["published"], now):
                state["waiting"][product["url"]] = {**entry, "tries": 0, "looks": 0, "after": 0.0}
        state["seen"] = state["seen"][-KEEP_SEEN:]
        back = self._listed_again(shop, now)
        for product in listed:  # its page could not be found, and here it is again
            if product["url"] in back and product["url"] not in state["waiting"]:
                state["waiting"][product["url"]] = {**{k: product[k] for k in ("title", "url", "price", "image", "type", "published")}, "tries": 0, "looks": 0, "after": 0.0}
        self._update_prices(shop, {p["url"]: p for p in listed}, now)

    def _listed_again(self, shop: DropShop, now: datetime) -> set[str]:
        """The pages of drops marked as taken off that have still to open, each to be asked for once a day at most."""
        with self.session_factory() as db:
            rows = db.execute(select(Drop).where(Drop.source == shop.key, Drop.taken_off.is_(True), Drop.opens_at_uk >= now.astimezone(LONDON).date().isoformat())).scalars().all()
        return {r.url for r in rows if moment(r.opens_at_uk) > now and now - _aware(r.checked_at) >= timedelta(hours=20)}

    @staticmethod
    def _just_listed(published: str, now: datetime) -> bool:
        """published_at says when the page went up, and nothing about when the sale opens."""
        try:
            return now - _aware(datetime.fromisoformat(published.replace("Z", "+00:00"))) <= timedelta(days=NEW_DAYS)
        except ValueError:
            return True

    def _update_prices(self, shop: DropShop, listed: dict[str, dict[str, Any]], now: datetime) -> None:
        with self.session_factory() as db:
            for row in db.execute(select(Drop).where(Drop.source == shop.key, Drop.opens_at_uk >= now.astimezone(LONDON).date().isoformat())).scalars():
                if (product := listed.get(row.url)) is not None:
                    row.price_gbp, row.title, row.image = product["price"] or row.price_gbp, product["title"][:200], product["image"] or row.image
            db.commit()

    async def _read_page(self, shop: DropShop, url: str, now: datetime) -> None:
        state = self.state[shop.key]
        state["pages"] += 1
        page = await self._get(shop, url, "text/html", now)
        if now.timestamp() < state["paused_until"]:
            return  # refused: it is still to be read when the shop answers again
        waiting = state["waiting"].get(url)
        with self.session_factory() as db:
            row = db.execute(select(Drop).where(Drop.source == shop.key, Drop.url == url).order_by(Drop.opens_at_uk.desc())).scalars().first()
        if page is not None and page.status_code != 200:  # taken off the shop
            state["waiting"].pop(url, None)
            if row is not None:
                self._forget(row.id)
            return
        product = waiting or {"title": row.title, "url": url, "price": row.price_gbp, "image": row.image, "type": "brand_RLC" if row.members_only else ""}
        if page is None:
            entry = state["waiting"].setdefault(url, {**product, "published": "", "tries": 0, "looks": 0, "after": 0.0})
            entry.update(tries=entry["tries"] + 1, after=now.timestamp() + LIST_SECONDS)
            if entry["tries"] >= MAX_TRIES:
                del state["waiting"][url]
                self._checked(row, now)
            return
        opening = await asyncio.to_thread(shop.read, page.text, product)
        if opening is None and waiting is not None and row is None and _COMING_RE.search(page.text) and waiting["looks"] < COMING_LOOKS:
            waiting.update(looks=waiting["looks"] + 1, after=now.timestamp() + 86400)  # coming, and nobody has said when
            return
        state["waiting"].pop(url, None)
        if opening is None or (row is None and moment(opening.at) + (TOO_LATE if "T" in opening.at else timedelta(days=1)) < now):
            self.stats[f"{shop.key}: on sale already" if opening else f"{shop.key}: no date on the page"] += 1
            self._checked(row, now)
            return
        members = bool(_MEMBERS_TAG_RE.search(product["type"])) or bool(row and row.members_only)
        lane = shop.lane(product["title"])
        self.put({"key": drop_key(lane, product["title"]), "lane": lane, "title": product["title"][:200], "edition": "", "url": url, "shop": shop.name,
                  "image": product["image"], "price_gbp": product["price"], "opens_at_uk": opening.at, "time_stated": opening.stated,
                  "run_size": opening.run_size, "per_customer": opening.per_customer, "members_only": members, "alerts": True, "source": shop.key})

    def _checked(self, row: Drop | None, now: datetime) -> None:
        if row is not None:
            with self.session_factory() as db:
                db.get(Drop, row.id).checked_at = now
                db.commit()

    def _forget(self, drop_id: int) -> None:
        """One somebody was told about stays, marked: a tap on that message must not find nothing, nor the next drop under the same number."""
        with self.session_factory() as db:
            if (row := db.get(Drop, drop_id)) is not None:
                if row.told_to or row.told_at or row.told_for:
                    row.taken_off, row.checked_at = True, self._now()
                else:
                    db.delete(row)
                db.commit()
        self.stats["taken off by the shop"] += 1

    # ---- what is known ----------------------------------------------------------------------------------------
    def put(self, found: dict[str, Any], listed: Iterable[dict[str, Any]] = ()) -> str:
        """Store a drop, or bring the one there is up to date: "new", "moved" or "same". ``listed``: the entries of the research list it stands in."""
        now, outcome = self._now(), "same"
        with self.session_factory() as db:
            row = self._known(db, found, now, listed)
            if row is None:
                row, outcome = Drop(key=found["key"], first_seen=now, dated_at=now), "new"
                db.add(row)
            elif found["source"] == RESEARCH and row.source != RESEARCH and (not row.taken_off or self.is_on(row.source) and page_key(found["url"]) in ("", page_key(row.url))):
                return "same"  # the shop's own page knows better. One it took down is asked for again every day (_listed_again): another shop's may take its place
            if row.key != found["key"] and row.source == found["source"] == RESEARCH:  # under another name: the shorter one stays
                if len(found["title"]) < len(row.title):
                    row.key = found["key"]
                else:
                    found = {**found, "title": row.title, "edition": row.edition}
            opens, stated = found["opens_at_uk"], found["time_stated"]
            if outcome != "new":
                if row.time_stated and not stated and opens[:10] == row.opens_at_uk[:10]:
                    opens, stated = row.opens_at_uk, True  # a list that does not name the hour does not undo one that did
                if opens != row.opens_at_uk:
                    outcome, row.dated_at = "moved", now
                    over = moment(row.opens_at_uk) < now if "T" in row.opens_at_uk else row.opens_at_uk < now.astimezone(LONDON).date().isoformat()
                    if over:  # this is another sale, not a new time for that one
                        row.told_for = row.soon_for = ""
                        row.told_at = None if row.source == TOPPS else row.told_at
            row.opens_at_uk, row.time_stated, row.checked_at = opens, stated, now
            if row.alerts and (row.run_size or row.numbered) and found["source"] == row.source == RESEARCH and (not found["url"] or known_shop(found["url"])):
                found = {**found, "alerts": True}  # today's list leaves out the words that said so yesterday
            for name in ("lane", "title", "edition", "shop", "members_only", "alerts", "source"):
                setattr(row, name, found[name])
            for name in ("url", "image", "price_gbp", "run_size", "per_customer"):
                if found.get(name):
                    setattr(row, name, found[name])
            numbered = found["numbered"] if "numbered" in found else is_numbered(full_name(row))
            row.numbered, row.taken_off = bool(numbered or row.numbered and not found.get("uncapped")), False
            row.uncapped = bool(found.get("uncapped") or row.uncapped and not (row.run_size or row.numbered))
            db.commit()
        self.stats[outcome] += 1
        return outcome

    @staticmethod
    def _known(db: Session, found: dict[str, Any], now: datetime, listed: Iterable[dict[str, Any]] = ()) -> Drop | None:
        """By its page when a shop's own reader is on one side, else by its name. Two entries of the research list may share one page:
        Games Workshop's list of pre-orders. A row that this very list names as well is another drop, however alike the names. So is one
        whose time is nearer to that of another entry for the same product's page: the early opening and the general one."""
        if found["source"] == TOPPS:  # one page has two openings, the pre-order and the release
            return db.execute(select(Drop).where(Drop.key == found["key"])).scalar_one_or_none()
        today = now.astimezone(LONDON).date().isoformat()
        rows = db.execute(select(Drop).where(or_(Drop.key == found["key"], Drop.opens_at_uk >= today))).scalars().all()
        page = page_key(found["url"])
        same_page = (r for r in rows if page and page_key(r.url) == page and not (r.source == found["source"] == RESEARCH))
        if row := next(same_page, None) or next((r for r in rows if r.key == found["key"]), None):
            return row

        def apart(row: Drop, entry: dict[str, Any]) -> timedelta:
            return abs(moment(row.opens_at_uk) - moment(entry["opens_at_uk"]))

        keys, beside = {entry["key"] for entry in listed}, []
        if found["lane"] != lanes.WARHAMMER and _PRODUCT_PAGE_RE.search(found["url"]):
            beside = [entry for entry in listed if entry is not found and page_key(entry["url"]) == page]
        alike = [r for r in rows if found["source"] == RESEARCH and r.key not in keys and _same_drop(r, found)
                 and not any(apart(r, entry) < apart(r, found) for entry in beside)]
        return min(alike, key=lambda r: (apart(r, found), abs(len(r.title) - len(found["title"])), r.id), default=None)

    async def take_in_research(self, items: Any) -> int:
        """The "drops" of a research list. Returns how many were stored or were known already. Never raises: the list has other parts."""
        if not self.settings.drop_research_enabled:
            return 0
        now, stored, left_out, entries = self._now(), 0, Counter(), []
        for item in items[:MAX_IMPORTED] if isinstance(items, list) else [None]:
            await asyncio.sleep(0)  # posts and alerts go on in between
            try:
                entries.append(read_entry(item, now))
            except _Unfit as exc:
                left_out[str(exc)] += 1
            except Exception as exc:
                left_out["error"] += 1
                logger.warning("A drop of the research list could not be read: %s", exc)
        self._taking_in = True
        try:
            for found in entries:
                await asyncio.sleep(0)  # here too: each is looked for among all that are coming
                try:
                    self.put(found, entries)
                    stored += 1
                except Exception as exc:
                    left_out["error"] += 1
                    logger.warning("A drop of the research list could not be stored: %s", exc)
        finally:
            self._taking_in = False
        self.research = {"read_at": now.isoformat(timespec="minutes"), "listed": stored, "left_out": dict(left_out)}
        return stored

    # ---- telling ----------------------------------------------------------------------------------------------
    def _due(self, now: datetime) -> tuple[list[Drop], list[Drop]]:
        """(first messages, "it opens soon" messages) that are due."""
        since = (now.astimezone(LONDON).date() - timedelta(days=1)).isoformat()
        with self.session_factory() as db:
            rows = [r for r in db.execute(select(Drop).where(Drop.alerts.is_(True), Drop.taken_off.is_(False), Drop.opens_at_uk >= since,
                                                             or_(Drop.told_for != Drop.opens_at_uk, Drop.soon_for != Drop.opens_at_uk))
                                          .order_by(Drop.opens_at_uk, Drop.title)).scalars() if self.is_on(r.source)]
        return [r for r in rows if first_due(r, now) and not self._more_to_come(r, now)], [r for r in rows if soon_due(r, now)]

    def _more_to_come(self, drop: Drop, now: datetime) -> bool:
        """A game comes out on three consoles at once and their pages are read one by one: wait for all, an hour at most, for one message."""
        waiting = self.state.get(drop.source, {}).get("waiting", {})
        return any(w["after"] <= now.timestamp() for w in waiting.values()) and now - _aware(drop.dated_at) < timedelta(hours=1) \
            and moment(drop.opens_at_uk) - now > timedelta(hours=3)

    async def tell(self) -> int:
        """Send what is due. Returns how many drops somebody was told about."""
        now = self._now()
        if self._taking_in or (self._quiet_until is not None and now < self._quiet_until):
            return 0
        self._quiet_until = None
        first, soon = self._due(now)
        again, self._late = [late for late in self._late if late.after <= now], [late for late in self._late if late.after > now]
        if not (first or soon or again) or not (who := self._who()):
            return 0
        told = await self._send(soon, who, now, soon=True) + await self._send(first, who, now, soon=False)
        for late in again:
            if late.user_id in who and (drops := self._still_due(late, now)):
                await self._send(drops, [late.user_id], now, soon=late.soon, again=late)
        return told

    def _still_due(self, late: _Late, now: datetime) -> list[Drop]:
        """What a late message is still about: on the same day and hour, and with time left."""
        with self.session_factory() as db:
            rows = db.execute(select(Drop).where(Drop.id.in_(late.opens), Drop.taken_off.is_(False)).order_by(Drop.opens_at_uk, Drop.title)).scalars().all()
        rows = [r for r in rows if r.opens_at_uk == late.opens[r.id]]
        if not late.soon:
            return [r for r in rows if moment(r.opens_at_uk) - now > TOO_CLOSE]
        return [r for r in rows if now <= _last_call(r)]

    async def _send(self, drops: list[Drop], who: list[int], now: datetime, *, soon: bool, again: _Late | None = None) -> int:
        """Written down before it is sent, and taken back when it reached nobody: a restart in between must not send it twice.
        What nobody wants is not written down: whoever puts the artist on their A-List tomorrow is still told in time. Where it reached some
        and not others, theirs alone is sent ``again`` a few minutes later, a few times: a phone that is not set up never answers."""
        lists: dict[int, list[Drop]] = {}
        for user_id in who:
            try:
                lists[user_id] = [d for d in drops if not self.muted(user_id, full_name(d), d.url) and self.wants(user_id, d)]
            except Exception as exc:  # one person's settings must not cost the others the message
                logger.warning("What user %s wants to hear of is not known: %s", user_id, exc)
        wanted = {d.id for mine in lists.values() for d in mine}
        if not wanted:
            return 0
        before = {d.id: (d.told_for, d.told_at, d.soon_for) for d in drops}
        was = again.was if again else {d.id: d.told_for for d in drops}
        if not again:  # else it is written down already, and another "told now" would hold up the news of a new time for everybody
            self._note(sorted(wanted), lambda row: (row.told_for, row.told_at, row.opens_at_uk) if soon else (row.opens_at_uk, now, row.soon_for))
        told: set[int] = set()
        failed: dict[int, list[Drop]] = {}
        for user_id, mine in lists.items():
            if not mine:
                continue
            sent = False
            try:
                sent = await self.notify(user_id, *message(mine, now, soon=soon, before=was), [d.id for d in mine]) is not False
            except Exception as exc:
                logger.warning("A drop message failed for user %s: %s", user_id, exc)
            if sent:
                told |= {d.id for d in mine}
                self._note_told([d.id for d in mine], user_id)
            else:
                failed[user_id] = mine
        for user_id, mine in failed.items():
            tries = again.tries + 1 if again else 1
            if tries <= MOST_TRIES and (theirs := {d.id: d.opens_at_uk for d in mine if again or d.id in told}):
                self._late.append(_Late(user_id, theirs, soon, now + TRY_AGAIN, was, tries))
        if not again and (missed := sorted(wanted - told)):
            self._note(missed, lambda row: before[row.id])
            self._quiet_until = now + TRY_AGAIN
            self.stats["reached no phone"] += len(missed)
        self.stats["told just before" if soon else "told ahead"] += len(told)
        return len(told)

    def _note(self, ids: list[int], values: Callable[[Drop], tuple[str, datetime | None, str]]) -> None:
        with self.session_factory() as db:
            for row in db.execute(select(Drop).where(Drop.id.in_(ids))).scalars():
                row.told_for, row.told_at, row.soon_for = values(row)
            db.commit()

    def _note_told(self, ids: list[int], user_id: int) -> None:
        """For the page, which says to each what their own phone was told."""
        with self.session_factory() as db:
            for row in db.execute(select(Drop).where(Drop.id.in_(ids))).scalars():
                note_told(row, user_id)
            db.commit()

    def _who(self) -> list[int]:
        from app.services.worker import get_or_create_runtime_settings

        with self.session_factory() as db:
            return [user.id for user in db.execute(select(User).order_by(User.id.asc())).scalars().all()
                    if get_or_create_runtime_settings(db, self.settings, user.id).notify_high_roi]

    # ---- showing ----------------------------------------------------------------------------------------------
    def coming(self, days: int = SHOWN_DAYS) -> list[dict[str, Any]]:
        """What opens from today on, soonest first, for the page."""
        now = self._now()
        today = now.astimezone(LONDON).date()
        with self.session_factory() as db:
            rows = [r for r in db.execute(select(Drop).where(Drop.taken_off.is_(False), Drop.opens_at_uk >= today.isoformat(),
                                                             Drop.opens_at_uk < (today + timedelta(days=days + 1)).isoformat())
                                          .order_by(Drop.opens_at_uk, Drop.title)).scalars() if self.is_on(r.source)]
        return [{"d": r, "name": full_name(r), "lane": LANE_NAMES.get(r.lane, r.lane), "when": when_label(r.opens_at_uk), "terms": terms(r),
                 "usual": "T" in r.opens_at_uk and not r.time_stated, "no_hour": "T" not in r.opens_at_uk,
                 "open": "T" in r.opens_at_uk and moment(r.opens_at_uk) <= now} for r in rows]

    # ---- running ----------------------------------------------------------------------------------------------
    async def _loop(self, step: Callable[[], Awaitable[Any]], wait: int) -> None:
        await asyncio.sleep(wait)  # let the app settle after a restart
        while True:
            try:
                await step()
            except Exception as exc:
                self.stats["errors"] += 1
                logger.warning("The drop calendar failed: %s", exc)
            await asyncio.sleep(60)

    async def start(self) -> None:
        if not self._tasks:  # two, so that a slow shop never holds up a message
            self._tasks = [asyncio.create_task(self._loop(self.tell, 20), name="drop-messages"), asyncio.create_task(self._loop(self.step, 90), name="drop-shops")]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._tasks = []

    def resting_hosts(self) -> frozenset[str]:
        """The shops being left alone just now, so that the link checker does not ask them either."""
        return frozenset(host_of(s.base_url).removeprefix("www.") for s in DROP_SHOPS if self.state[s.key]["paused_until"] > self._now().timestamp())

    def paused(self) -> dict[str, float]:
        """Switch -> until when that shop is left alone."""
        return {s.setting: self.state[s.key]["paused_until"] for s in DROP_SHOPS if self.state[s.key]["paused_until"] > self._now().timestamp()}

    def status(self) -> dict[str, Any]:
        now = self._now()

        def at(stamp: float) -> str | None:
            return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="minutes") if stamp else None

        with self.session_factory() as db:
            times = [t for t, source in db.execute(select(Drop.opens_at_uk, Drop.source).where(Drop.opens_at_uk >= now.astimezone(LONDON).date().isoformat())
                                                   .order_by(Drop.opens_at_uk)) if self.is_on(source) and ("T" not in t or moment(t) > now)]
        shops = {}
        for shop in DROP_SHOPS:
            state = self.state[shop.key]
            shops[shop.name] = {"enabled": self.is_on(shop.key), "last_read": state["read_at"] or None,
                                "next": at(max(state["list_at"] + LIST_SECONDS if state["list_at"] else 0.0, state["paused_until"], self._next.get(shop.key, 0.0))),
                                "last_error": state["error"] or None, "pages_waiting": len(state["waiting"])}
        return {"upcoming": len(times), "next_opening": times[0] if times else None, "shops": shops,
                "research": {"enabled": self.is_on(RESEARCH), **self.research}, **dict(self.stats)}
