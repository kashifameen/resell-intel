"""New limited records from UK shops: every one is listed on /drops, and the scarce ones are told the hour they turn up.

Bad World and Blood Records press their own editions of new albums (liquid-filled, zoetrope, hand-numbered); Assai, Crash Records and
Recordstore sell numbered ones made for them. The useful thing is to be told at once, not to be told a price: a record nobody has yet has no
eBay sales, and asking for them would only use up a search. The alert says exactly that and promises no profit. A record that comes back
after weeks does get its price looked up, in the ordinary queue and within the ordinary limits.

Who is told of what (the user, 26 Dec 2026, "so I don't get spammed with uncapped pre-orders that tie up cash for months"): a numbered or
capped run always, and a signed one whose number nobody gives, more quietly. A vault that makes as many as are ordered, or a pressing nobody gives a number for, only when the artist is on the user's
A-List (Settings), when their own watchlist names it, or when eBay prices the app already has clear their profit bar. See
services/scarcity.py for how the two are told apart.

What each shop allows (robots.txt, 24 Dec 2026):

* Bad World: everything we need. Its public product list is read once an hour like any other shop's. When the vault closes and when the
  record comes out is only on the record's own page, so that is read once, a handful an hour, after asking robots.txt.
* Blood Records: not its product lists, nor "/products/<name>.js", but its sitemap and its product pages. So the sitemap is read
  once an hour and then only the pages of records that are new on it, a handful at most.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import DropItem, User
from app.services import drop_items
from app.services.checkout import cart_url
from app.services.scarcity import (CAPPED, LONDON, SMALL_RUN, VAULT, artist_in, artist_list, edition_kind, is_long_wait, is_numbered, is_pre_order, is_timed, last_day, on_list,
                                   out_date, page_facts, plain, says, stated_copies, wait_days, whose, with_artist)
from app.services.watchlist import WatchHit

logger = logging.getLogger("resell-intel.vinyl-drops")

LEAST_SALES, KNOWN_DAYS = 2, 30  # what an eBay price of the app's own must rest on to be a reason
AT_ONCE = 3  # more records than this from one read: one message for all of them
_RECORD_RE = re.compile(r"\b(?:vinyl|\d?x?lps?|picture\s+disc|pressed|pressing|splatter|swirl|liquid|(?:7|10|12)\s?(?:\"|”|''|-?inch))", re.IGNORECASE)
# What it is, at the end of its name or its type: "Bicep Tour T-Shirt", "Slug (Cassette)". Not "Magical Mystery Tour" or "LP + Signed Poster"
_NOT_A_RECORD_RE = re.compile(r"\b(?:t-?shirt|tee|hoodie|tote(?:\s+bag)?|slipmat|cassette|cd|poster|gift\s*card|tickets?|beanie|socks|mug|sticker|pin\s+badge|key\s?ring|art\s+print|record\s+frame|jumper|sweatshirt|mystery\s+(?:box|record|bundle|vinyl|lp))s?\b", re.IGNORECASE)
_RECORD_FIRST_RE = re.compile(r"\b(?:(?P<record>vinyl|\d?x?lps?|picture\s+disc|splatter)|cds?|cassettes?|books?|hardback|paperback|t-?shirts?|hats?|cap|hoodies?|tickets?)\b", re.IGNORECASE)
_WITH_IT_RE = re.compile(r"(?:\+|&|\bwith\b|\bincl\w*|\bplus\b).*$", re.IGNORECASE)
# Second-hand or damaged. "The Used", "Used Songs" and "Used to This" are names, so "used" counts only where a seller puts the condition
_GRADE = r"(?:vg|nm|ex|m-|mint|very\s+good|good\s+(?:condition|copy))"
_WORN_RE = re.compile(
    r"\b(?:b[\s-]?grade|ex[\s-]?display|pre[\s-]?owned|second[\s-]?hand|(?<!the )used,?\s+(?:vinyl|\d?x?lps?|cop(?:y|ies)|records?|condition|(?:7|10|12)\s?(?:[\"”″]|''|-?inch)|" + _GRADE + r"(?!\w))"
    r"|(?:dented|bumped|creased|damaged)\s+(?:sleeve|corner|copy|copies|box|stock))\b|\bused,?\s+(?:vg|nm|ex)\+|\bused\s+(?:7|10|12)\s?[\"”″]|[(\[](?:damaged(?!\s+goods)|dented|bumped|creased)\b"
    r"|[(\[](?:[^)\]]*[,/]\s*)?used\s*[,/)\]]|(?<!the )\bused\s*$|[-–]\s*used\b\s*(?:$|[-–])|^\W*used\s*[:–-]|^\W*(?-i:USED)\b(?=.*(?-i:[a-z]))", re.IGNORECASE)
_SIGNED_RE = re.compile(r"(?<!un)(?<!not )\b(?:signed(?!,?\s+(?:&\s+)?sealed[\s,&]*(?:and\s+)?delivered)|autographed)\b", re.IGNORECASE)  # "Signed, Sealed & Delivered"
_LIMITED_RE = re.compile(r"\blimited[\s-]+(?:\w+[\s-]+){0,2}(?:edition|press(?:ing)?|run|vinyl|lp|copies|quantit)", re.IGNORECASE)
# "exclusive 'Atlantic Red' liquid-filled LP" and "pressed to flower filled LP with pull-out booklet via Bad World", but not "vinyl LP with an
# exclusive interview", "recorded exclusively at Abbey Road" or "black vinyl LP. Shipped by Bad World"
_EXTRAS = r"(?:interview|poster|postcard|show|access|content|print|photo|booklet|bonus|tracks?|demo|artwork|offer|pre\s?sale|merch|footage|live|video|recorded|at|available|shipp\w+|sold|order\w*|delivered|in\s+stock|standard)\b"
_FEW_WORDS = rf"(?:(?!{_EXTRAS})[^\s.;!?]+\s+){{0,7}}?"
_ON = r"(?:\s+(?!(?:available|shipp\w+|sold|order\w*|delivered|out\s+now)\b)[^\s.;!?]+){0,9}?,?\s+"
_PRESSED = r"(?:press(?:ing|ed)|reissued|edition|variant|vinyl|colou?r(?:way)?|splatter|zoetrope|liquid|lp2?|disc|sleeve)\b"
_JSON_LD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.IGNORECASE | re.DOTALL)


def is_new_record(title: str, kind: str = "") -> bool:
    """A new record by its name, whatever else its album is called ("Talking Book", "Damaged"). Its price does not matter: this is an
    announcement and uses no search."""
    name = _WITH_IT_RE.sub("", title)
    return not (_NOT_A_RECORD_RE.search(name) and not _RECORD_RE.search(name)) and not _WORN_RE.search(title) \
        and not re.search(r"\b(?:event|ticket|gift\s*card|digital|clothing|t-?shirt|hoodie|book|poster|cd|cassette)s?\b", re.sub(r"(?i)vinyl.*", "", kind), re.IGNORECASE)


def is_record(title: str, kind: str = "", about: str = "", *, label: bool = False) -> bool:
    """A new record, by its own name and sort, or else by what the shop says of it: titles are often only "Artist - Album". A ``label`` that
    sells nothing but its records need not say so. Where a record shop's description has a CD or a book in it as well, the first named counts."""
    if not is_new_record(title, kind):
        return False
    if label or _RECORD_RE.search(f"{title} {kind}"):
        return True
    text = _RECORD_FIRST_RE.search(plain(about))
    return text is not None and text["record"] is not None


def limited_pressing(title: str, about: str, label: str) -> str:
    """"numbered, limited to 500 copies" in the shop's own words, or "" for an open edition or something that is no record."""
    text = plain(about)
    if not is_new_record(title) or not _RECORD_RE.search(f"{title} {text}"):
        return ""
    both = f"{title}. {text}"
    copies = stated_copies(both)
    said = [w for w in ("numbered" if is_numbered(both) else "", f"limited to {copies} copies" if copies else "") if w]
    if said:
        return ", ".join(said)
    if says(_LIMITED_RE, both):
        return "limited edition"
    if not label:
        return ""
    bare = re.sub(r"[-\s]+", " ", re.sub(r"['‘’\"“”]", "", re.sub(r"\s[-–—]\s", ". ", text)))
    name = re.escape(label.replace("-", " "))
    alone = re.compile(rf"\bexclusiv(?:e|ely)\s+{_FEW_WORDS}{_PRESSED}|\b{_PRESSED}{_ON}(?:via|exclusive(?:ly)?\s+(?:to|for|at|from|via|on))\s+{name}\b"
                       rf"|(?:^|[.!;:•|]\s{{0,3}})exclusive(?:ly)?\s+(?:to|for|at|from|via|on)\s+{name}\b"
                       rf"|\b{_PRESSED}\s+(?:only\s+)?(?:for|from|by)\s+{name}\b|\b{name}(?:s)?\s+(?:exclusive|{_FEW_WORDS}{_PRESSED})", re.IGNORECASE)
    return f"pressed only for {label}" if says(alone, bare) else ""


def today_uk() -> date:
    return datetime.now(LONDON).date()


def _day_of(when: str) -> date | None:
    try:
        return datetime.fromisoformat(when.replace("Z", "+00:00")).date() if when else None
    except ValueError:
        return None


def facts_of(title: str, about: str, *, shop: str = "", vendor: str = "", sort: str = "", listed: str = "", today: date | None = None) -> dict[str, Any]:
    """What a record's description says of its run and its date. ``sort``: the shop's own type and tags ("Pre-Order"). ``listed``: when it went up,
    which is what "out 5th September" goes by."""
    text = plain(about)
    both = f"{title}. {text}"
    copies, out_on = stated_copies(both), out_date(text, today or today_uk(), _day_of(listed))
    maker = " ".join((vendor or "").split())
    if maker.lower() in {"", "various", "various artists", shop.lower()}:
        maker = artist_in(title) or whose(text)
    return {"copies": int(copies.replace(",", "")) if copies else None, "numbered": is_numbered(both), "signed": is_signed({"title": title}), "timed": is_timed(both), "out_on": out_on, "closes_at": "",
            "pre_order": bool(out_on) or is_pre_order(f"{sort} . {title}"), "artist": maker[:120], "about": text[:300].strip(" .")}


def add_page_facts(product: dict[str, Any], page: str, today: date | None = None) -> dict[str, Any]:
    """The same with what only its own page says: when the vault closes and when the record comes out."""
    facts = page_facts(page, today or today_uk())
    copies = product.get("copies") or (int(facts.copies.replace(",", "")) if facts.copies else None)
    out_on = facts.out_on or product.get("out_on", "")
    return {**product, "copies": copies, "numbered": product.get("numbered", False) or facts.numbered, "timed": product.get("timed", False) or facts.timed,
            "closes_at": facts.closes_at, "out_on": out_on, "pre_order": product.get("pre_order", False) or bool(out_on), "page_read": True}


def edition_of(product: dict[str, Any], today: date | None = None) -> str:
    """Of a signed one that names no date the pre-order is no sign of an open run: nobody signs as many as are ordered."""
    return edition_kind(copies=product.get("copies"), numbered=product.get("numbered", False), timed=product.get("timed", False) or bool(product.get("closes_at")),
                        pre_order=product.get("pre_order", False) and not (is_signed(product) and not product.get("out_on")), out_on=product.get("out_on", ""), today=today or today_uk())


def pressing_title(title: str, label: str) -> str:
    """The label's name belongs in the title: it is what eBay sellers write, and what keeps the ordinary edition's prices out."""
    return title if label.lower() in title.lower() else f"{title} - {label} Vinyl"


def record_page(url: str, page: str, label: str) -> dict[str, Any] | None:
    """One record from its own page (the schema.org data in it), as the shop watcher keeps products. None when it is no record."""
    for block in _JSON_LD_RE.findall(page or ""):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("@type") != "Product" or not data.get("name"):
            continue
        offers = data.get("offers")
        offers = [o for o in (offers if isinstance(offers, list) else [offers]) if isinstance(o, dict) and o.get("priceCurrency") == "GBP"]
        priced = []
        for offer in offers:
            try:
                price = float(offer.get("price"))
            except (TypeError, ValueError):
                continue
            if 0 < price < 10_000:
                priced.append((price, str(offer.get("availability") or "").rsplit("/", 1)[-1] in ("InStock", "PreOrder", "LimitedAvailability"),
                               str(offer.get("url") or "")))
        if not priced:
            return None
        price, available, offer_url = min([p for p in priced if p[1]] or priced)
        variant = re.search(r"[?&]variant=(\d+)", offer_url) if len(priced) == 1 else None
        image = data.get("image")
        title, about = " ".join(html.unescape(str(data["name"])).replace("’", "'").split()), str(data.get("description") or "")
        kind = str(data.get("category") or "")
        return add_page_facts({"id": url.rstrip("/").rsplit("/", 1)[-1], "title": pressing_title(title, label)[:250], "url": url, "price": price, "was": None,
                "available": available, "cart": cart_url(url, variant[1] if variant else ""), "mixed": len({p[0] for p in priced}) > 1,
                "image": str((image[0] if isinstance(image, list) and image else image) or ""), "type": kind, "published": "",
                "pressing": limited_pressing(title, about, label), "label": label, "record": is_record(title, kind, about, label=True), **facts_of(title, about, shop=label, sort=kind)}, page)
    return None


@dataclass(frozen=True)
class Reason:
    """Why a user is told about a record at once. Without one it is only listed."""

    code: str  # capped / a-list / watchlist / comps / signed
    words: str = ""  # a line for the alert
    value: str = ""  # what it sells for, when that is the reason


@dataclass
class Told:
    """What became of the records at one shop, by their pages."""

    told: dict[str, set[int]]  # the users whose phones have it, now or since another watcher found it
    missed: dict[str, set[int]]  # those it should have reached, and did not
    silent: set[str]  # nobody has a reason to be told


@dataclass(frozen=True)
class _User:
    id: int
    runtime: Any
    artists: list[str]


def item_of(shop: str, product: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """A shop's record as an entry of /drops (services/drop_items.py)."""
    closes = product.get("closes_at") or ""
    try:
        listed_at = datetime.fromisoformat(str(product.get("published") or "").replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        listed_at = None
    return {"source": drop_items.LABEL if product.get("label") else drop_items.SHOP, "lane": "vinyl", "title": with_artist(product["title"].removesuffix(f" - {shop} Vinyl"), product.get("artist", "")), "artist": product.get("artist", ""),
            "about": product.get("about", ""), "shop": shop, "url": product["url"], "cart_url": product.get("cart", ""), "image": product.get("image", ""),
            "price_gbp": product["price"], "edition": edition_of(product, today), "run_size": product.get("copies"), "numbered": product.get("numbered", False),
            "said": product.get("pressing", ""), "pre_order": product.get("pre_order", False), "out_on": product.get("out_on", ""),
            "closes_at": datetime.fromisoformat(closes) if closes else None, "in_stock": bool(product.get("available", True)), "sure": product.get("page_read", False), "listed_at": listed_at}


def when_out(out_on: str) -> str:
    """"12 Mar 2027", or "March 2027" when no day is given."""
    day = last_day(out_on)
    return "" if day is None else f"{day:%B %Y}" if len(out_on) == 7 else f"{day:%-d %b %Y}"


def wait_words(out_on: str, today: date) -> str:
    """"11 weeks", "9 days", or "" when it is out."""
    days = wait_days(out_on, today)
    return "" if not days else f"{days} day{'' if days == 1 else 's'}" if days < 21 else f"{round(days / 7)} weeks"


class VinylDrops:
    """Puts every new record on /drops and tells the users whose reasons it meets. No eBay search and no AI.

    A numbered or capped run is told at once. One that anybody can order ("Vault Closes In") is not, unless its artist is on the user's
    A-List, an entry of their own watchlist names it, or eBay prices the app already has clear their profit bar."""

    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], notify: Callable[[WatchHit], Awaitable[Any]]) -> None:
        self.settings, self.session_factory, self.notify = settings, session_factory, notify
        self.book: Any = None  # PriceBook: the sold prices the app has (set in main.py)
        self.watched: Callable[[int, str, str, float | None], str] = lambda user_id, title, url, price: ""  # the user's own watchlist entry it fits (set in main.py)
        self.told_now: set[tuple[int, str]] = set()  # (user, page) told at the last call: the watchlist need not say it again
        self.stats: Counter = Counter()

    # ---- the list --------------------------------------------------------------------------------------------
    async def keep(self, shop: str, products: list[dict[str, Any]], gone: Iterable[str] = (), *, shop_url: str = "", listed: Iterable[str] = (),
                   if_known: Iterable[dict[str, Any]] = ()) -> None:
        """Bring /drops up to date with what a shop has now. ``shop_url``: its whole list was read, so that whatever is not ``listed`` has
        gone. ``if_known``: these only when they are there already. Never raises."""
        try:
            if if_known := list(if_known):
                known = await asyncio.to_thread(drop_items.rows_of, self.session_factory, [p["url"] for p in if_known])
                products = [*products, *(p for p in if_known if p["url"] in known)]
            if products:
                await asyncio.to_thread(drop_items.put, self.session_factory, [item_of(shop, p) for p in products])
            await asyncio.to_thread(drop_items.gone, self.session_factory, gone, but=listed, at=shop_url)
            await asyncio.to_thread(drop_items.tidy, self.session_factory)
        except Exception as exc:
            logger.warning("Could not list the records at %s: %s", shop, exc)

    # ---- telling ---------------------------------------------------------------------------------------------
    async def __call__(self, shop: str, base_url: str, channel: str, products: list[dict[str, Any]], only: dict[str, set[int]] | None = None) -> Told:
        """Store these new records and tell whoever has a reason to hear of them. ``only``: of a page that some phones have already, the users
        still to be told. Never raises."""
        out, only = Told({}, {}, set()), only or {}
        try:
            found = [{**item_of(shop, p), "listed_at": None} for p in products]  # news from now on, though its page may have been up for months
            numbers = await asyncio.to_thread(drop_items.put, self.session_factory, found)
            users = await asyncio.to_thread(self._users)
            reasons = await asyncio.to_thread(self._reasons, users, products)
            out.silent = {p["url"] for p in products if not any(p["url"] in mine for mine in reasons.values())} if users else set()
            rows = await asyncio.to_thread(drop_items.rows_of, self.session_factory, [p["url"] for p in products])
            for user in users:
                mine = [p for p in products if p["url"] in reasons[user.id] and user.id in only.get(p["url"], {user.id})]
                heard = {p["url"] for p in mine if p["url"] in rows and self._heard(rows[p["url"]], user.id)}  # from a Discord channel (new_release.py)
                self.told_now |= {(user.id, url) for url in heard}
                told = heard | await self._tell(user, shop, base_url, channel, [p for p in mine if p["url"] not in heard], reasons[user.id], numbers)
                for p in mine:
                    (out.told if p["url"] in told else out.missed).setdefault(p["url"], set()).add(user.id)
            self.stats["told"] += len(out.told)
            self.stats["listed only"] += len(out.silent)
        except Exception as exc:
            logger.warning("Could not tell about new records at %s: %s", shop, exc)
        return out

    async def look_again(self, shop: str, base_url: str, channel: str, products: list[dict[str, Any]], *, hushed: Iterable[str] = (),
                         heard: Callable[[str, int], bool] = lambda url, user_id: False) -> dict[str, set[int]]:
        """What was only listed may have become worth a message: an artist put on the A-List since, an eBay price that came in, or a number of
        copies that the shop added. ``products``: what is in stock. Looked at are the open vaults, and whatever was new lately without a
        number (``hushed``). ``heard``: whether a user was told already. Returns page -> who was told now. Never raises."""
        out: dict[str, set[int]] = {}
        try:
            now, hushed = datetime.now(timezone.utc), set(hushed)
            open_ones = {p["url"]: p for p in products if p.get("available") and p.get("price") and (edition_of(p) == VAULT or p["url"] in hushed)
                         and not (p.get("closes_at") and datetime.fromisoformat(p["closes_at"]) <= now)}
            if not open_ones:
                return out
            rows = await asyncio.to_thread(drop_items.rows_of, self.session_factory, list(open_ones))
            numbers = {url: row.id for url, row in rows.items()}
            for user in await asyncio.to_thread(self._users):
                mine = [p for url, p in open_ones.items() if not (heard(url, user.id) or (user.id, url) in self.told_now or url in rows and drop_items.was_told(rows[url], user.id))]
                reasons = (await asyncio.to_thread(self._reasons, [user], mine))[user.id] if mine else {}
                reasons = {url: r for url, r in reasons.items() if url in hushed or r.code in ("a-list", "comps")}
                for url in await self._tell(user, shop, base_url, channel, mine, reasons, numbers):
                    out.setdefault(url, set()).add(user.id)
            self.stats["told later"] += len(out)
        except Exception as exc:
            logger.warning("Could not look at the records at %s again: %s", shop, exc)
        return out

    @staticmethod
    def _heard(row: DropItem, user_id: int) -> bool:
        """Told already, and not so long ago that its coming back is news."""
        return drop_items.was_told(row, user_id) and row.told_at is not None and drop_items.aware(row.told_at) > datetime.now(timezone.utc) - timedelta(days=drop_items.AGAIN_DAYS)

    async def _tell(self, user: _User, shop: str, base_url: str, channel: str, products: list[dict[str, Any]], reasons: dict[str, Reason], numbers: dict[str, int]) -> set[str]:
        """One message for each record this user has a reason to hear of, or one for all of them."""
        mine = [p for p in products if p["url"] in reasons]
        if not mine:
            return set()
        if len(mine) > AT_ONCE:
            mine.sort(key=lambda p: (edition_of(p) != CAPPED, p.get("copies") or 10**6))
            groups = [(mine, self._many(user, shop, base_url, channel, mine, reasons, numbers))]
        else:
            groups = [([p], self._one(user, shop, channel, p, reasons[p["url"]], numbers.get(p["url"], 0))) for p in mine]
        told: set[str] = set()
        for records, hit in groups:
            try:
                sent = await self.notify(hit) is not False
            except Exception as exc:  # one person's settings must not cost the others the message
                logger.warning("A message about new records failed for user %s: %s", user.id, exc)
                sent = False
            if sent:
                told |= {p["url"] for p in records}
                self.told_now |= {(user.id, p["url"]) for p in records}
                for p in records:
                    await asyncio.to_thread(drop_items.told, self.session_factory, [numbers.get(p["url"], 0)], user.id)
        return told

    def _one(self, user: _User, shop: str, channel: str, p: dict[str, Any], reason: Reason, number: int) -> WatchHit:
        kind, copies, today = edition_of(p), p.get("copies"), today_uk()
        tag = {"a-list": "A-LIST VINYL", "watchlist": "WATCHLIST VINYL", "comps": "VINYL OVER YOUR PROFIT BAR"}.get(reason.code) \
            or ("SIGNED VINYL" if reason.code == "signed" else f"LIMITED VINYL /{copies:,}" if copies else "NUMBERED VINYL")
        lines = [edition_line(p), wait_line(p.get("out_on", ""), today), reason.words,
                 "" if reason.value else "New, so there are no eBay sales to go by yet and no profit is promised"]
        return self._hit(user, shop, channel, term=with_artist(p["title"], p.get("artist", "")), title=p.get("pressing") or ("as many as are ordered" if kind == VAULT else ""), price_gbp=p["price"], url=p["url"],
                         cart_url=p.get("cart", ""), note="\n".join(line for line in lines if line), tag=tag, page=drop_items.page_of([number]),
                         quiet=reason.code == "signed" or reason.code == "capped" and not reason.words and (copies or 0) > SMALL_RUN)

    def _many(self, user: _User, shop: str, base_url: str, channel: str, mine: list[dict[str, Any]], reasons: dict[str, Reason], numbers: dict[str, int]) -> WatchHit:
        def line(p: dict[str, Any]) -> str:
            copies = f" /{p['copies']:,}" if p.get("copies") else " numbered" if p.get("numbered") else " open vault" if edition_of(p) == VAULT else ""
            return f"{with_artist(p['title'].removesuffix(' - ' + shop + ' Vinyl'), p.get('artist', ''))}: £{p['price']:.2f}{copies}"

        names = [line(p) for p in mine[:8]] + ([f"and {len(mine) - 8} more"] if len(mine) > 8 else [])
        return self._hit(user, shop, channel, term=f"{len(mine)} records at {shop}", title="\n".join(names), price_gbp=None, url=base_url, cart_url="",
                         note="New, so there are no eBay sales to go by yet and no profit is promised", tag="LIMITED VINYL" if any(reasons[p["url"]].code in ("capped", "signed") for p in mine) else "VINYL FOR YOU",
                         page=drop_items.page_of(numbers.get(p["url"], 0) for p in mine), quiet=all(r.code == "signed" for r in (reasons[p["url"]] for p in mine)), items=tuple((line(p), p["url"]) for p in mine))

    @staticmethod
    def _hit(user: _User, shop: str, channel: str, **kw) -> WatchHit:
        return WatchHit(item_id=0, user_id=user.id, target_price_gbp=None, was_price_gbp=None, shop=shop, channel_name=channel, source="drop", **kw)

    # ---- the reasons -----------------------------------------------------------------------------------------
    def _reasons(self, users: list[_User], products: list[dict[str, Any]]) -> dict[int, dict[str, Reason]]:
        """user -> page -> why. In a thread: a price of the app's own is a look into the database. One record that cannot be judged costs the
        others nothing."""
        out: dict[int, dict[str, Reason]] = {user.id: {} for user in users}
        for user in users:
            for p in products:
                try:
                    if (reason := self.reason(user, p)) is not None:
                        out[user.id][p["url"]] = reason
                except Exception as exc:
                    logger.warning("Could not tell whether %s matters to user %s: %s", p.get("url"), user.id, exc)
                    if edition_of(p) == CAPPED:
                        out[user.id][p["url"]] = Reason("capped")
        return out

    def reason(self, user: _User, p: dict[str, Any]) -> Reason | None:
        artist = on_list(user.artists, p.get("artist", ""), p["title"], p.get("about", ""))
        said = f"On your A-List: {artist}" if artist else ""
        if edition_of(p) == CAPPED:
            return Reason("capped", said)
        if artist:
            return Reason("a-list", said)
        if term := self.watched(user.id, f"{p['title']} {p.get('artist', '')}", p["url"], p["price"]):
            return Reason("watchlist", f"Fits your watchlist entry: {term}")
        if value := over_the_bar(self.book, user.runtime, user.id, p["title"], p["price"]):
            return Reason("comps", value, value)
        if is_signed(p) and edition_of(p) != VAULT:
            return Reason("signed")
        return None

    def _users(self) -> list[_User]:
        """Everybody who takes alerts."""
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        out = []
        with self.session_factory() as db:
            for user in db.execute(select(User).order_by(User.id.asc())).scalars().all():
                row = get_or_create_runtime_settings(db, self.settings, user.id)
                if row.notify_high_roi:
                    out.append(_User(user.id, snapshot_settings(row), artist_list(row.vinyl_artists)))
        return out


def is_signed(p: dict[str, Any]) -> bool:
    """By its name: a description may well say who "signed to Domino"."""
    return p.get("signed") or _SIGNED_RE.search(p.get("title") or "") is not None


def edition_line(p: dict[str, Any]) -> str:
    """What is known of the run, in one line."""
    kind = edition_of(p)
    if kind == CAPPED:
        return f"{'Numbered. ' if p.get('numbered') else ''}{p['copies']:,} copies, and no more" if p.get("copies") else "Numbered. How many there are is not said"
    if kind == VAULT:
        closes = datetime.fromisoformat(p["closes_at"]).astimezone(LONDON) if p.get("closes_at") else None
        numbered = "Each copy gets its number, but as" if p.get("numbered") else "Open vault: as"
        return f"{numbered} many are made as are ordered" + (f". Closes {closes:%a %-d %b %H:%M}" if closes else "")
    return "Signed. No number of copies is stated" if is_signed(p) else "No copy limit is stated"


def wait_line(out_on: str, today: date) -> str:
    """"Pre-order: sent out around 12 Mar 2027, in 11 weeks. Your money is tied up until then"."""
    if not (wait := wait_words(out_on, today)):
        return ""
    return f"Pre-order: sent out around {when_out(out_on)}, in {wait}" + (". Your money is tied up until then" if is_long_wait(out_on, today) else "")


def over_the_bar(book: Any, runtime: Any, user_id: int, title: str, price: float | None) -> str:
    """"Sells for about £96.00 on eBay (4 sales): £31.20 profit" when sold prices the app already has clear this user's bar, or "". No
    search is made. The price has to rest on two sales at least and be a month old at most."""
    if book is None or not price:
        return ""
    from app.services.postage import with_postage
    from app.services.research import calculate_uk_roi

    known = book.price_of(user_id, title)
    if known is None or known.sales < LEAST_SALES or known.on < datetime.now(timezone.utc) - timedelta(days=KNOWN_DAYS):
        return ""
    sized = with_postage(runtime, title, price)
    roi = calculate_uk_roi(buy_price_gbp=price, avg_sold_price_gbp=known.market, fee_pct=sized.platform_fee_pct, shipping_gbp=sized.default_shipping_gbp,
                           min_roi_pct=runtime.min_roi_pct, min_net_profit_gbp=runtime.min_net_profit_gbp, cashback_pct=runtime.default_cashback_pct or 0.0)
    return f"Sells for about £{known.market:.2f} on eBay ({known.sales} sales): £{roi.net_profit_gbp:.2f} profit" if roi.qualified else ""
