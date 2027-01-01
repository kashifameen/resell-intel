"""Watchlist: tell a user the moment something they named is posted, with no AI call and no price lookup.

A watch is a keyword ("prismatic evolutions etb"), a set or model number ("76178") or a product link, with an
optional target price. Every post the forwarder or the deal feeds send in is checked against the active watches
before any channel filter, so a watch reaches all the channels, not just the ones the AI budget covers.
Second-hand and single-card posts are still left out. An ordinary shoe is told only to who named shoes or a maker of them (``shoes``).

Entries the app added itself (services/auto_watch.py) carry a product key and are matched on that, title against title, so
an accessory or another version never sets one off. They need a clear price and a shop link, because they say what profit to
expect. The usual deal alert for the same thing is then held back so nobody is told twice, and one of the user's own entries
for the same product always speaks first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Collection

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import WatchItem
from app.services.checkout import cart_link_in, codes_line, voucher_codes
from app.services.link_checker import unwrap_affiliate
from app.services.fast_price import read_plain_post
from app.services.lego import is_accessory
from app.services.monitor_embed import MonitorPost, is_shop_url, read_monitor_post, retailer_name
from app.services.product_key import comparable, product_key
from app.services.product_memory import post_title
from app.services.safe_web import split_url
from app.services.said_elsewhere import full_title
from app.services.stacking import hit_line
from app.services.streetwear import about_clothes

logger = logging.getLogger("resell-intel.watchlist")

MAX_ITEMS_PER_USER = 50
REPEAT_HOURS = 12  # the same watch + the same page alerts once in this long
AUTO_REPEAT_HOURS = 72  # an entry the app added stays quieter: the same page again only after this long, or cheaper
RETIRING_REPEAT_HOURS = 14 * 24  # a clearance price on a set to hold can stand for weeks
CHEAPER = 0.97  # by this much, or it is the same price
AT_ONCE = 3  # more hits than this from one list: one message for all of them
TOLD_MINUTES = 30  # a deal alert is held back this long after a watchlist alert that said the same
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_PRICE_RE = re.compile(r"£\s*(\d[\d,]*(?:\.\d{1,2})?)")
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_/]{2,29}$")


def detect_kind(term: str) -> str:
    """"url" for a link, "sku" for one code with a digit in it (76178, WH-1000XM5), else "keyword"."""
    term = (term or "").strip()
    if term.lower().startswith(("http://", "https://")):
        return "url"
    if _SKU_RE.match(term) and any(ch.isdigit() for ch in term):
        return "sku"
    return "keyword"


def _page(url: str) -> str:
    """host + path with no scheme, www, query or trailing slash: two addresses of the same page compare equal."""
    parts = split_url(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}".lower()


def term_matches(kind: str, term: str, title: str, text: str, urls: list[str]) -> bool:
    term = (term or "").strip()
    if not term:
        return False
    if kind == "url":
        want = _page(term)
        return bool(want) and any(_page(u) == want for u in urls)
    haystack = f"{title}\n{text[:600]}".lower()
    if kind == "sku":
        code = re.escape(term.lower())
        return re.search(rf"(?<![a-z0-9]){code}(?![a-z0-9])", haystack) is not None
    words = _TOKEN_RE.findall(term.lower())
    have = set(_TOKEN_RE.findall(haystack))
    return bool(words) and all(w in have for w in words)


@dataclass
class WatchHit:
    item_id: int
    user_id: int
    term: str
    target_price_gbp: float | None
    title: str
    price_gbp: float | None
    was_price_gbp: float | None
    url: str
    shop: str
    channel_name: str
    source: str = ""  # "" added by hand, else "auto" / "radar" / "release", "unsold" for a new release that is on nobody's list, "cut" for a big price cut
    profit_gbp: float | None = None  # expected at this price, on entries the app priced itself
    product_key: str = ""
    cart_url: str = ""  # services/checkout.py: straight to the shop's checkout
    codes: tuple[str, ...] = ()  # voucher codes the post names
    rrp_gbp: float | None = None  # LEGO's own UK price, on a set that retires soon
    note: str = ""  # what is known about its value, on a limited edition (services/new_release.py)
    tag: str = ""  # how its alert begins, "LIMITED VINYL /500" (services/vinyl_drops.py)
    page: str = ""  # our own page about it, "/drops?show=i12#drop-i12": where a tap on the alert goes
    quiet: bool = False  # not as loud as a hit
    items: tuple[tuple[str, str], ...] = ()  # (words, link) of each, when it is about several
    later: str = ""  # nobody can buy it yet: when it comes back, in the words of the post
    mark: tuple = field(default=(), compare=False, repr=False)  # how ``check`` noted that it alerts: (entry and page, the note, the note before it)


LATER_REPEAT_HOURS = 72  # "back in stock Friday", posted again and again until then


def _repeat_hours(source: str) -> int:
    return RETIRING_REPEAT_HOURS if source == "retiring" else AUTO_REPEAT_HOURS if source else REPEAT_HOURS


@dataclass
class _Item:
    id: int
    user_id: int
    kind: str
    term: str
    target: float | None
    source: str
    product_key: str
    title: str
    payout: float | None
    last_page: str
    last_price: float | None
    last_at: datetime | None
    expires_at: datetime | None
    rrp: float | None = None


def _utc(when: datetime | None) -> datetime | None:
    return when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)


class Watchlist:
    def __init__(self, session_factory: sessionmaker[Session],
                 notify: Callable[[WatchHit], Awaitable[Any]] | None = None, path: Path | None = None) -> None:
        self.session_factory = session_factory
        self.notify = notify
        self.tell: Callable[[int, str, str, list[WatchHit]], Awaitable[Any]] | None = None  # (user, title, body, hits): one message about several (set in main.py)
        self.muted: Callable[[WatchHit], bool] | None = None  # whether the user muted this product (set in main.py)
        self.not_wanted: Callable[[WatchHit], str] | None = None  # why a set to hold is not worth an alert: "dear", or "part" of a set (set in main.py)
        self._items: list[_Item] | None = None
        self._loaded_at = 0.0
        self.auto_on: Callable[[], bool] = lambda: True  # the auto-watchlist's switch (set in main.py)
        self.retiring_on: Callable[[], bool] = lambda: True  # the same for the LEGO sets that retire soon
        self.holds_on: Callable[[], bool] = lambda: True  # whether long-term hold alerts are enabled (set in main.py)
        self._by_key: dict[str, float] = {}  # product key -> the highest target of any entry the app priced or added by it
        self._targets: dict[str, float] = {}  # product key -> the highest target of the app's own LEGO entries
        self._recent: dict[tuple[int, str], tuple[float, float | None]] = {}  # (entry, page) -> when it alerted, at what price
        self._lock = threading.Lock()  # for those notes and their file: refusals come from other threads
        self.path = path  # where that is kept for the app's own entries, so an update does not send them all again
        try:
            self._recent = {(item, page): (when, price) for item, page, when, price in json.loads(path.read_text(encoding="utf-8"))} if path else {}
        except (OSError, ValueError, TypeError):
            pass
        self._told: dict[tuple[int, str, str], tuple[float, float]] = {}  # (user, page, product) -> when, price: profit included
        self.stats = {"checked": 0, "hits": 0, "over_target": 0}

    def invalidate(self) -> None:
        self._items = None

    async def send(self, hit: WatchHit) -> bool:
        """Send one hit's alert. If it did not arrive, the usual deal alert for the same thing is not held back."""
        if hit.source == "retiring" and not self.holds_on():
            return False
        if await self._kept_back(hit):
            return False
        return await self._send(hit)

    async def _kept_back(self, hit: WatchHit) -> bool:
        """A set to hold that is not worth it at this price rings no phone. Its entry is written here and not in ``check``, for only now is it
        known whether this offer is any better than the one on it."""
        if hit.source != "retiring":
            return False
        why = await self._asked(self.not_wanted, hit)
        if why:
            self._take_back(hit)
        await asyncio.to_thread(self._put_on_entry, hit, str(why or ""))
        return bool(why)

    async def _send(self, hit: WatchHit) -> bool:
        sent = False
        try:
            sent = self.notify is not None and await self.notify(hit) is not False
        except Exception as exc:
            logger.warning("A watchlist alert could not be sent: %s", exc)
        if not sent:
            self._told.pop((hit.user_id, _page(hit.url), hit.product_key), None)
        return sent

    @staticmethod
    async def _asked(question: Callable[[WatchHit], Any] | None, hit: WatchHit) -> Any:
        """Whether something keeps this one back. An answer that fails keeps back nothing, and never the others of the list."""
        try:
            return question is not None and await asyncio.to_thread(question, hit)
        except Exception as exc:
            logger.warning("Could not tell whether a watchlist alert is wanted: %s", exc)
            return False

    def _take_back(self, hit: WatchHit) -> None:
        """Not counted as sent, for it was not: the same offer is news on the day it has become a good one. An alert that did go out for the
        page, before or since, still counts."""
        if hit.mark:
            key, mine, before = hit.mark
            with self._lock:
                if self._recent.get(key) == mine:
                    if before is None:
                        del self._recent[key]
                    else:
                        self._recent[key] = before
            self._save_recent()

    def _put_on_entry(self, hit: WatchHit, why: str) -> None:
        """An offer that was kept back takes the place of a dearer or an old one, never of a better one. Asked about once more, with nothing
        changed, it is no newer than it was: or a set the user has dismissed would come back at each read of a shop's list. What its page asks
        later is noted elsewhere (services/page_price.py)."""
        if why == "part":
            return
        try:
            with self.session_factory() as db:
                if (row := db.get(WatchItem, hit.item_id)) is None:
                    return
                lately = row.last_hit_at is not None and datetime.now(timezone.utc) - _utc(row.last_hit_at) < timedelta(hours=RETIRING_REPEAT_HOURS)
                if why and lately and hit.price_gbp and (row.last_hit_price_gbp or hit.price_gbp + 1) <= hit.price_gbp:
                    return
                self._write(row, hit, 0 if why else 1)
                db.commit()
        except Exception as exc:
            logger.debug("Could not record a watchlist hit: %s", exc)

    async def send_all(self, hits: list[WatchHit], where: str) -> list[WatchHit]:
        """An alert for each, or one message for all of them when a whole list was read and more than a few of its products are
        wanted: 40 alerts at once tell less than one. Returns those that were kept back for being too dear."""
        by_user: dict[int, list[WatchHit]] = {}
        too_dear: list[WatchHit] = []
        for hit in hits:
            if hit.source == "retiring" and not self.holds_on():
                continue
            if hit.source and await self._asked(self.muted, hit):
                continue
            if await self._kept_back(hit):
                too_dear.append(hit)
                continue
            by_user.setdefault(hit.user_id, []).append(hit)
        for user_id, mine in by_user.items():
            if len(mine) <= AT_ONCE or self.tell is None:
                for hit in mine:
                    await self._send(hit)
                continue
            mine.sort(key=lambda h: (h.price_gbp or 0) - (h.rrp_gbp or h.was_price_gbp or h.price_gbp or 0))  # the most money off first
            retiring = all(h.source == "retiring" for h in mine)
            lines = [f"{h.title}: £{h.price_gbp or 0:.2f}" + (f" (RRP £{rrp:.2f})" if (rrp := h.rrp_gbp or h.was_price_gbp) else "") for h in mine[:5]]
            if len(mine) > 5:
                lines.append(f"and {len(mine) - 5} more on your watchlist")
            if retiring:
                lines.append("LEGO sets named as retiring: to hold until they have sold out, not quick flips.")
            title = f"{len(mine)} long-term holds at your price at {where}" if retiring else f"{len(mine)} products on your watchlist at {where}"
            try:
                sent = await self.tell(user_id, title, "\n".join(lines), mine) is not False
            except Exception as exc:
                logger.warning("A watchlist message could not be sent: %s", exc)
                sent = False
            if not sent:  # the usual deal alerts for the same things are not held back
                for hit in mine:
                    self._told.pop((hit.user_id, _page(hit.url), hit.product_key), None)
        return too_dear

    def _save_recent(self) -> None:
        if self.path is None:
            return
        ours = {i.id: i.source for i in self._items or ()}  # an entry that is not in it was paused, or the list is just being read again
        with self._lock:
            kept = [[item, page, when, price] for (item, page), (when, price) in self._recent.items()
                    if (source := ours.get(item, "retiring")) and time.time() - when < _repeat_hours(source) * 3600]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                part = self.path.with_suffix(".part")
                part.write_text(json.dumps(kept), encoding="utf-8")
                os.replace(part, self.path)
            except OSError as exc:
                logger.warning("Could not save which watchlist alerts went out: %s", exc)

    def already_told(self, user_id: int, title: str, url: str, price: float) -> bool:
        """An alert for this product on this page, at this price or less and profit included, went to this user moments ago."""
        when, told = self._told.get((user_id, _page(url), product_key(title, url)), (-1e9, 0.0))
        return time.monotonic() - when < TOLD_MINUTES * 60 and price > told * CHEAPER

    @staticmethod
    def _clear_post(text: str, urls: list[str]) -> MonitorPost | None:
        """The post's product, price and shop link when all three are beyond doubt: "save £80", postage or an eBay listing
        must never become a promised profit."""
        if len(re.findall(r"^Title:", text, re.MULTILINE)) > 1:
            return None  # two products in one post: whose price is it?
        post = read_monitor_post(text, urls)
        if post is None or not (post.price and post.title):
            post = read_plain_post(text, urls)
        return post if post is not None and post.price and post.title and is_shop_url(post.product_url or "") else None

    def _active(self) -> list[_Item]:
        if self._items is None or time.monotonic() - self._loaded_at > 300:
            try:
                with self.session_factory() as db:
                    rows = db.execute(select(WatchItem).where(WatchItem.active.is_(True))).scalars().all()
                    self._items = [_Item(r.id, r.user_id, r.kind, r.term, r.target_price_gbp, r.source, r.product_key, r.note,
                                         r.payout_gbp, _page(r.last_hit_url), r.last_hit_price_gbp, _utc(r.last_hit_at),
                                         _utc(r.expires_at), r.rrp_gbp) for r in rows if not r.dismissed]
                    self._targets, self._by_key = {}, {}
                    for i in self._items:
                        if i.product_key:
                            self._by_key[i.product_key] = max(i.target or 1e9, self._by_key.get(i.product_key, 0.0))
                        if i.source and i.target and i.product_key.startswith("lego:"):
                            self._targets[i.product_key] = max(i.target, self._targets.get(i.product_key, 0.0))
            except Exception as exc:
                logger.debug("Could not load the watchlist: %s", exc)
                self._items = self._items or []
            self._loaded_at = time.monotonic()
        return self._items

    def users(self) -> set[int]:
        """Everybody with something on the list."""
        return {i.user_id for i in self._active()}

    def waits_for(self, product: str, price: float) -> bool:
        """One of the app's own LEGO entries wants this set at this price. A cheap question, for a shop's whole list."""
        self._active()
        return price <= self._targets.get(product, 0.0) + 0.005

    def could_want(self, title: str, url: str, price: float, *, only_targets: bool = False) -> bool:
        """Whether ``check`` is worth asking about this product. For files of thousands: changes nothing and reads only the title."""
        for i in self._active():
            if not i.product_key and (i.target is not None or not only_targets) and price <= (i.target or 1e9) + 0.005 \
                    and term_matches(i.kind, i.term, title, title, [url]):
                return True
        return bool(self._by_key) and price <= self._by_key.get(product_key(full_title(title, "", url), url), 0.0) + 0.005

    def own_entry(self, user_id: int, title: str, url: str, price: float | None) -> str:
        """The entry this user typed in themselves that names this product at this price, or "". Changes nothing."""
        today = datetime.now(timezone.utc)
        return next((i.term for i in self._active() if i.user_id == user_id and not i.source and not i.product_key and term_matches(i.kind, i.term, title, title, [url])
                     and (i.target is None or price is not None and price <= i.target + 0.005) and (i.expires_at is None or i.expires_at > today)), "")

    def check(self, text: str, urls: list[str], channel_name: str = "", *, only_targets: bool = False, not_for: Collection[int] = (), later: str = "",
              shoes: bool = False) -> list[WatchHit]:
        """Hits for one post. Records each on its watch row (sets to hold: ``send`` does); the caller sends the alerts. ``only_targets``: "tell me about anything
        LEGO" says nothing about this one, and does not keep the app's own entry for it quiet either. ``not_for``: users who know already. ``later``: when it comes back, for a post that has nothing to
        sell yet. Only an entry the user typed in tells that, and it is noted apart: the post that says it is in stock is told all the same.
        ``shoes``: the post sells an ordinary pair, which "anything Pokémon" does not mean."""
        items = self._active()
        if not items:
            return []
        self.stats["checked"] += 1
        post = read_monitor_post(text, urls)
        title = (post.title if post is not None and post.title else "") or post_title(text) or text[:160]
        price = post.price if post is not None else None
        if price is None:
            m = _PRICE_RE.search(text)
            price = float(m.group(1).replace(",", "")) if m else None
        url = (post.product_url if post is not None else "") or (urls[0] if urls else "")
        shop = (post.retailer if post is not None else "") or (retailer_name(url) if url else "")
        was = post.was_price if post is not None else None
        hits: list[WatchHit] = []
        now = time.time()
        clear = self._clear_post(text, urls) if any(i.product_key for i in items) else None
        # with the size or console a field or the link names, as the deal the entry came from has it. "" when that contradicts the title
        name = full_title(clear.title, text, clear.product_url) if clear is not None else ""
        product = product_key(name, clear.product_url) if name else ""
        today = datetime.now(timezone.utc)
        own: set[int] = set()  # users whose own entry already covers this post
        accessory = is_accessory(title)
        seen = title, price, was, url, shop
        for item in sorted(items, key=lambda i: bool(i.source)):  # the user's own first
            title, price, was, url, shop = seen
            if only_targets and item.target is None or item.user_id in not_for or later and item.source:
                continue
            if shoes and item.kind == "keyword" and not item.product_key and not about_clothes(item.term):
                continue
            if item.product_key:
                if not product or item.product_key != product or not comparable(name, item.title):
                    continue
                title, price, was = name, clear.price, clear.was_price
                url, shop = clear.product_url, clear.retailer or retailer_name(clear.product_url)
            elif not term_matches(item.kind, item.term, title, text, urls) \
                    or (accessory and item.kind != "url" and not is_accessory(f"lego {item.term}")):
                continue  # a £20 light kit "for LEGO 10274" is no sighting of set 10274
            if item.source and (item.user_id in own or not self.auto_on() or (item.source == "retiring" and not self.retiring_on())):
                continue
            if item.expires_at is not None and item.expires_at <= today:
                continue
            over = item.target is not None and (price is None or price > item.target + 0.005)
            if not item.source and (item.kind != "keyword" or not over):
                own.add(item.user_id)
            if over:
                self.stats["over_target"] += 1
                continue
            page = _page(url)
            key = (item.id, (page or title.lower()[:80]) + ("|later" if later else ""))
            noted = self._recent.get(key)
            when, before = noted or (0.0, None)
            cheaper = bool(item.source and before and price and price <= before * CHEAPER)
            if now - when < (LATER_REPEAT_HOURS if later else _repeat_hours(item.source)) * 3600 and not cheaper:
                continue
            if item.source and item.source != "retiring" and page and page == item.last_page and item.last_at is not None \
                    and today - item.last_at < timedelta(hours=_repeat_hours(item.source)) \
                    and item.last_price is not None and price > item.last_price * CHEAPER:
                continue  # the deal it was added from, or one already alerted on, posted again at the same price
            with self._lock:
                self._recent[key] = (now, price)
                if len(self._recent) > 5000:
                    self._recent = {k: v for k, v in self._recent.items() if now - v[0] < RETIRING_REPEAT_HOURS * 3600}
            profit = round(item.payout - price, 2) if item.source and item.payout is not None and price else None
            item.last_page, item.last_price, item.last_at = page, price, today
            if profit is not None and page:
                self._told[(item.user_id, page, product)] = (time.monotonic(), price)
                self._told = {k: v for k, v in self._told.items() if time.monotonic() - v[0] < TOLD_MINUTES * 60}
            hits.append(WatchHit(item.id, item.user_id, item.term, item.target, title[:300], price, was, url, shop[:160], channel_name,
                                 item.source, profit, product if profit is not None else "", "" if later else cart_link_in(text, unwrap_affiliate(url)), tuple(voucher_codes(text)), item.rrp,
                                 quiet=bool(later), later=later, mark=(key, (now, price), noted)))
        if any(h.source for h in hits):
            self._save_recent()
        if hits:
            self.stats["hits"] += len(hits)
            self._record([h for h in hits if h.source != "retiring" and not h.later])  # (the page would offer it with a Buy button)
        return hits

    @staticmethod
    def _write(row: WatchItem, hit: WatchHit, told: int) -> None:
        row.hits = (row.hits or 0) + told
        row.last_hit_at = datetime.now(timezone.utc)
        row.last_hit_title, row.last_hit_price_gbp = hit.title, hit.price_gbp
        row.last_hit_url, row.last_hit_shop = hit.url, hit.shop

    def _record(self, hits: list[WatchHit]) -> None:
        try:
            with self.session_factory() as db:
                for hit in hits:
                    if (row := db.get(WatchItem, hit.item_id)) is not None:
                        self._write(row, hit, 1)
                db.commit()
        except Exception as exc:
            logger.debug("Could not record a watchlist hit: %s", exc)

    def status(self) -> dict[str, Any]:
        items = self._active()
        return {"active": len(items), "added_by_the_app": sum(1 for i in items if i.source), **self.stats}


# What a notice without a price check says of itself, by its heading (services/new_release.py)
_LIMITED_SAYS = {"LIMITED DROP": "It may sell out", "COMING DROP": "Nobody can buy it yet", "SELLING FAST": "Many bought it, which proves no profit", "COLLABORATION REDUCED": "Left over at a lower price"}


def hit_alert(hit: WatchHit) -> tuple[str, str]:
    """(title, body) of the push for one hit: what, how much, against the target, where."""
    price = f"£{hit.price_gbp:.2f}" if hit.price_gbp is not None else "price not shown"
    if hit.source == "unsold":  # services/new_release.py
        return (f"NEW RELEASE, NO EBAY SALES YET: {hit.term[:60]} - {price}" + (f" at {hit.shop}" if hit.shop else ""),
                "\n".join(line for line in (hit.term, f"{hit.title}. These are asking prices, not sales: check before you buy", price,
                                            codes_line(list(hit.codes)), f"Seen in #{hit.channel_name}") if line))
    if hit.source == "limited":  # services/new_release.py: no profit is named, because nobody knows it
        value, _, known = hit.note.partition("\n")  # then how many there are and when it is sent out, a line each
        return (f"{hit.tag or 'LIMITED EDITION'}: {hit.term[:70]} - {price}" + (f" at {hit.shop}" if hit.shop else ""),
                "\n".join(line for line in (hit.term, known, f"{value}. {_LIMITED_SAYS.get(hit.tag, 'A limited edition by its title')}: check what other sellers ask for it before you buy", price, hit_line(hit),
                                            codes_line(list(hit.codes)), f"Seen in #{hit.channel_name}") if line))
    if hit.source == "cut":  # services/price_cuts.py: it says what eBay's sales were, or that nobody could ask
        off = f"{(1 - hit.price_gbp / hit.was_price_gbp) * 100:.0f}% off" if hit.was_price_gbp and hit.was_price_gbp > hit.price_gbp else ""
        return (f"{hit.tag or 'BIG PRICE CUT'}: {hit.term[:60]} - {price}" + (f", {off}" if off else "") + (f" at {hit.shop}" if hit.shop else ""),
                "\n".join(line for line in (f"{price}, was £{hit.was_price_gbp:.2f} ({off})" if off else price, hit.note, hit.term if len(hit.term) > 60 else "",  # a phone shows 240 letters
                                            codes_line(list(hit.codes)), f"Seen in #{hit.channel_name}") if line))
    if hit.source == "drop":  # services/vinyl_drops.py
        lines = [hit.term, f"{hit.title[:1].upper()}{hit.title[1:]}", hit.note, price if hit.price_gbp is not None else "", f"Seen in #{hit.channel_name}"]
        return f"{hit.tag or 'LIMITED VINYL'}: {hit.term[:70]}" + (f" - {price}" if hit.price_gbp is not None else ""), "\n".join(line for line in lines if line)
    kind = {"": "WATCHLIST HIT", "release": "NEW RELEASE WATCHLIST HIT", "retiring": "LONG-TERM HOLD"}.get(hit.source, "AUTO WATCHLIST HIT")
    if hit.later:
        kind = "NOT IN STOCK YET"
    title = f"{kind}: {hit.term[:40]} - {price}" + (f" at {hit.shop}" if hit.shop else "")
    lines = [hit.title, *([f"Nobody can buy it yet. The post says: {hit.later}"] if hit.later else [])]
    if hit.profit_gbp is not None:
        lines.append(f"About £{hit.profit_gbp:.2f} profit at its last checked eBay price")
    if hit.channel_name == "topps-uk-launches":  # services/topps_launches.py
        lines.append("A launch draw at Topps UK, open for an hour at most: enter on its page")
    if hit.source == "release":
        lines.append("At about its UK retail price. A new release: check what it sells for before you buy a lot of them")
    if hit.source == "retiring" and hit.rrp_gbp and hit.price_gbp:
        lines.append(f"{(1 - hit.price_gbp / hit.rrp_gbp) * 100:.0f}% under its £{hit.rrp_gbp:.2f} UK retail price. A set named as retiring: "
                     "one to hold until it has sold out, not a quick flip")
    money = price
    if hit.target_price_gbp is not None:
        money += f" (your target £{hit.target_price_gbp:.2f})"
    if hit.was_price_gbp and hit.price_gbp and hit.was_price_gbp > hit.price_gbp:
        money += f" · RRP £{hit.was_price_gbp:.2f} ({(1 - hit.price_gbp / hit.was_price_gbp) * 100:.0f}% off)"
    lines.append(money)
    if stacked := hit_line(hit):
        lines.append(stacked)
    if hit.codes:
        lines.append(codes_line(list(hit.codes)))
    if hit.channel_name:
        lines.append(f"Seen in #{hit.channel_name}")
    return title, "\n".join(lines)
