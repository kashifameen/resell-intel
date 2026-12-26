"""Shop watchers: new products, restocks and price drops straight from a shop's own public product list, with no AI.

* ``ShopifyProducts`` reads the public product lists of the shops in services/shop_list.py once an hour, with an honest
  User-Agent, spread evenly over the hour (about one read a minute). A shop that says "too many requests" is left alone for
  as long as it asks, and longer each time it says so again; one that refuses is left alone for a day. Every price goes into
  the price history (services/price_history.py).
* ``SitemapTail`` reads the last page of a shop's product sitemap. A sitemap has no prices, so a new page there is only
  checked against the watchlist.

What happens to a change:

1. Everything new, restocked or cheaper is checked against the watchlist.
2. A product the app already knows goes straight through as a restock or an "Also at" shop: no search needed.
3. The rest must pass the free checks in services/shop_filter.py. The best of those wait here, and each hour only as many
   are sent on as services/search_guard.py allows that shop, so a big shop cannot use up the day's eBay searches.

A listing whose search was refused or failed goes back in the queue. What was read, what waits and what was sent are kept on
disk, so an update loses nothing.

A shop that answers 401, 403, 429 or 430 (Shopify's own "no robots") is refusing automated readers: the watcher stops asking
it for a day and says so on /health. Nothing here tries to get around a block.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import zlib
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from app.config import Settings
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.card_box import is_card_product
from app.services.checkout import SAME_PRICE, cart_url, clear_variant
from app.services.lego import names_lego_set
from app.services.price_history import page_key
from app.services.product_key import product_key
from app.services.scarcity import CAPPED
from app.services.shop_filter import score, weekly_target, why_skip
from app.services.shop_list import SHOP_GUILD, SHOPS, TCG, VINYL, shop_channel
from app.services.vinyl_drops import add_page_facts, edition_of, facts_of, is_record, limited_pressing, pressing_title, record_page
from app.services.watchlist import WatchHit

logger = logging.getLogger("resell-intel.shop-watch")

USER_AGENT = "shop-stock-reader/1.0 (personal stock tracker; a few small reads per shop per hour)"
MAX_BYTES = 3_000_000
REFUSED_STATUSES = (401, 403, 430, 451)
REFUSED_PAUSE_SECONDS = 24 * 3600
SLOW_DOWN_SECONDS = 55 * 60  # "too many requests" (429): sit out the next hour, then two, four... up to a day
PRICE_DROP_RATIO = 0.85  # a tracked product now at 85% of its last price or less is posted again
READ_PAUSE_SECONDS = (5.0, 90.0)  # between two reads, whichever the shop: as evenly over the hour as this allows
IN_FLIGHT_SECONDS = 3600  # a listing sent on this long ago without an answer is not coming back
WAIT_HOURS, MAX_WAITING = 24, 200
SENT_DAYS = 3  # a listing that had its search is not sent again this soon, unless it gets cheaper
TARGET_HOURS = 3  # a weekly target must have been in stock this recently
JUST_LISTED_DAYS = 45  # a listing older than this that turns up again came back; it is not a new product
PAGE_SIZE = 250
MAX_TRIES = 3  # searches that failed or were refused for one listing before it is given up
DROP_AGAIN_DAYS = 14  # a limited record is announced once: not again when it comes and goes
UNTOLD_DAYS, MAX_UNTOLD = 2, 40  # how long, and for how many records, an announcement that reached no phone is tried again
MAX_RECORD_PAGES = 5  # product pages read a round at a label's shop
FIRST_PAGES = 20  # of a sitemap that is new to us: the newest pages, read a handful a round, so that /drops shows what is on sale there
AGAIN_HOURS = 6  # a record on sale has its page read again after so long at the earliest: that it has sold out is said nowhere else
ROBOTS_HOURS = 24  # how long a shop's robots.txt is gone by, where pages are read beside its list
FACTS_DAYS = 45  # how long what a record's page said is kept after it was last on the list
COMING_DAYS, COMING_TRIES = 30, 5  # a record's page is up before its sale: how long it is looked at again, and how many errors it may give
PAGES = ": record pages"  # behind a shop's name: the pause of its product pages, not of its list
KEEP_STATE_HOURS = 48  # what was read longer ago than this is not compared with any more
# Never bought, whatever the app knows about the product, and nothing to tell a watchlist about
_NEVER = {"not a product we flip", "single or graded card", "used or damaged"}
# Named after a product, but not that product
_NOT_IT = {"case, bundle or mystery lot", "accessory", "bulky"}


def shop_payload(shop: str, kind: str, *, title: str, url: str, price: float | None, was: float | None = None,
                 image: str = "", note: str = "", cart: str = "", channel: str = "") -> IngestPayload:
    fields = []
    if price:
        fields.append(EmbedFieldPayload(name="Price", value=f"£{price:.2f}"))
    if was and price and was > price:
        fields.append(EmbedFieldPayload(name="Old Price", value=f"£{was:.2f}"))
    fields.append(EmbedFieldPayload(name="Retailer", value=shop))
    if cart:
        fields.append(EmbedFieldPayload(name="Cart", value=cart))  # where services/checkout.py finds it
    channel = channel or shop_channel(shop, kind)
    return IngestPayload(
        guild_name=SHOP_GUILD, channel_name=channel, category_name="SHOP WATCHERS",
        channel_id=str(zlib.crc32(channel.encode())),
        message_id=str(zlib.crc32(f"{url}:{kind}:{price}:{datetime.now(timezone.utc):%Y%m%d%H}".encode())),
        embeds=[EmbedPayload(title=title[:250], url=url, description=note[:300], image_url=image[:500], fields=fields)],
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


def shop_of(payload: IngestPayload) -> str:
    """The shop a post of ``shop_payload`` is about. Its field may be followed by the basket link."""
    return next((f.value for f in payload.embeds[0].fields if f.name == "Retailer"), "")


def parse_shopify_products(data: Any, base_url: str, label: str = "", records: str = "") -> list[dict[str, Any]]:
    """[{id, title, url, price, was, available, cart, image, type, published}] from a Shopify product list. For a record shop
    (``records``: its name) also how many copies there are and when they come out, and for a label's own what makes the pressing a limited one."""
    out = []
    for p in (data.get("products") if isinstance(data, dict) else None) or []:
        variants = [v for v in (p.get("variants") or []) if isinstance(v, dict)]
        if not variants or not p.get("handle") or not p.get("title"):
            continue

        def money(value) -> float | None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number > 0 else None

        if is_card_product(str(p["title"])) and not re.search(r"\bcase\b", str(p["title"]), re.IGNORECASE):
            # one page sells the box and the case of eight: the title means the box, also while only the case is in stock
            variants = [v for v in variants if not re.search(r"\bcase\b", str(v.get("title") or ""), re.IGNORECASE)] or variants
        in_stock = [v for v in variants if v.get("available")]
        pick = min(in_stock or variants, key=lambda v: money(v.get("price")) or 1e9)
        prices = [m for v in variants if (m := money(v.get("price")))]
        images = p.get("images") or []
        out.append({
            "id": str(p.get("id") or p["handle"]), "title": " ".join(str(p["title"]).replace("\u2019", "'").split())[:250],
            "url": f"{base_url.rstrip('/')}/products/{p['handle']}", "price": money(pick.get("price")),
            "was": money(pick.get("compare_at_price")), "available": bool(in_stock), "cart": cart_url(base_url, clear_variant(variants, money, str(p["title"]))),
            "mixed": len(prices) > 1 and max(prices) > min(prices) * SAME_PRICE,  # a bundle and a case of ten on one page
            "image": str((images[0] or {}).get("src") or "") if images else "",
            "type": f"{p.get('product_type') or ''} {' '.join(p.get('tags') or []) if isinstance(p.get('tags'), list) else ''}",
            "published": str(p.get("published_at") or p.get("created_at") or ""),
        })
        if label or records:
            title, about = out[-1]["title"], str(p.get("body_html") or "")
            out[-1] |= {"pressing": limited_pressing(title, about, label), "label": label, "record": is_record(title, out[-1]["type"], about, label=bool(label)),
                        **facts_of(title, about, shop=records or label, vendor=str(p.get("vendor") or ""), sort=out[-1]["type"], listed=out[-1]["published"])}
            if label:
                out[-1]["title"] = pressing_title(title, label)[:250]
    return out


def _came_back(published: str) -> bool:
    """Listed long enough ago that turning up now means it is back, not new."""
    try:
        when = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return False
    return (datetime.now(timezone.utc) - (when if when.tzinfo else when.replace(tzinfo=timezone.utc))).days > JUST_LISTED_DAYS


@dataclass
class Change:
    kind: str  # new / restock / price-drop
    product: dict[str, Any]
    note: str
    was: float | None


def _plain(page: str) -> str:
    """The first words of an error page, without tags or addresses."""
    text = re.sub(r"<(script|style)\b.*?</\1>|<[^>]+>", " ", page[:20000], flags=re.IGNORECASE | re.DOTALL)
    return re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]*:[0-9a-f:]{6,}\b", "(address)", " ".join(text.split()))[:200]


class ShopifyProducts:
    def __init__(self, name: str, base_url: str, setting: str, lists: tuple[tuple[str, int], ...] = (("", 1),),
                 kind: str = TCG, label: str = "") -> None:
        self.label = label
        self.name, self.base_url, self.setting, self.lists, self.kind = name, base_url.rstrip("/"), setting, lists, kind
        self.state: OrderedDict[str, tuple[bool, float | None]] = OrderedDict()  # id -> (available, price)
        self.read_before: set[str] = set()  # which lists have been read: the first read only learns what is there
        self.members: dict[str, list[str]] = {}  # list -> the ids on it, for lists that are read to their end
        self.cut: set[str] = set()  # lists longer than what was read of them last time
        self.missing: set[str] = set()  # not on a list of several pages at the last read: gone if the next read agrees
        self.read_at = 0.0

    def forget_if_old(self) -> None:
        """Switched off or unreachable for days: start by learning what is there again, or everything would look new."""
        if time.time() - self.read_at > KEEP_STATE_HOURS * 3600:
            self.state.clear()
            self.read_before.clear()
            self.members.clear()
            self.missing.clear()
            self.cut.clear()

    def page_url(self, collection: str, page: int = 1) -> str:
        path = f"collections/{collection}/products.json" if collection else "products.json"
        return f"{self.base_url}/{path}?limit={PAGE_SIZE}" + (f"&page={page}" if page > 1 else "")

    def read_page(self, body: bytes | str) -> tuple[list[dict[str, Any]], int] | None:
        """(products, how many the page listed), or None when it is not a product list at all. An empty list is a valid one."""
        try:
            data = json.loads(body)
            return parse_shopify_products(data, self.base_url, self.label, self.name if self.kind == VINYL else ""), len(data["products"])
        except (ValueError, AttributeError, TypeError, KeyError):
            return None

    def changes(self, products: list[dict[str, Any]], listed: str = "", *, whole: bool = True, complete: bool = True) -> list[Change]:
        """What is new, back in stock or cheaper since the last read. ``listed`` names the list they came from.

        ``whole``: the list was read to its end. On a longer one, an old product that turns up has only moved up the list.
        ``complete``: nothing failed, so what turns up from now on is a change."""
        out: list[Change] = []
        for p in products:
            before = self.state.get(p["id"])
            if before is None and not complete and listed in self.read_before and _came_back(p["published"]):
                continue  # back, or only moved up? The next read that works decides
            self.state[p["id"]] = (p["available"], p["price"])
            self.state.move_to_end(p["id"])
            if not p["available"] or not p["price"]:
                continue  # sold out or unpriced: nothing to buy
            if before is None:
                back = _came_back(p["published"])
                if listed in self.read_before and (whole and listed not in self.cut or not back):  # an old one below last time's end is no news
                    out.append(Change("restock" if back else "new", p, "Back in stock" if back else "New on the shop", p["was"]))
            elif not before[0]:
                out.append(Change("restock", p, "Back in stock", p["was"]))
            elif before[1] and p["price"] <= before[1] * PRICE_DROP_RATIO:
                if p.get("mixed"):  # a price cut, or only the smaller version back in stock
                    out.append(Change("restock", p, "Cheaper than before: a price cut, or a smaller version is back", p["was"]))
                else:
                    out.append(Change("price-drop", p, f"Price down from £{before[1]:.2f}", max(p["was"] or 0, before[1])))
        while len(self.state) > 5000:
            self.state.popitem(last=False)
        if complete:
            self.read_before.add(listed)
            (self.cut.discard if whole else self.cut.add)(listed)
        return out

    def note_missing(self, lists: dict[str, list[str]], present: set[str], paged: set[str] = frozenset()) -> None:
        """Some shops take a sold-out product off the list. Remember it as sold out, so that its return is a restock.
        ``lists``: the lists just read to their end, with the ids on them. ``present``: every id read this time.
        ``paged``: the lists of several pages, where a product can slip from one page to the other between two reads. There
        it takes two reads without it."""
        present = present.union(*(ids for listed, ids in self.members.items() if listed not in lists))  # not read this time
        missing: set[str] = set()
        for listed, ids in lists.items():
            gone = set(self.members.get(listed, ())) - present
            once = {pid for pid in gone if listed in paged and pid not in self.missing}
            for pid in gone - once:
                if pid in self.state:
                    self.state[pid] = (False, self.state[pid][1])
            missing |= once
            self.members[listed] = [*ids, *sorted(once)]
        self.missing = missing

    def payload(self, kind: str, product: dict[str, Any], note: str = "", was: float | None = None) -> IngestPayload:
        return shop_payload(self.name, kind, title=product["title"], url=product["url"], price=product["price"], was=was,
                            image=product["image"], note=note, cart=product.get("cart", ""))

    def events(self, body: bytes | str) -> list[IngestPayload]:
        """One page's changes as posts, leaving out events, singles and gift cards."""
        products, _ = self.read_page(body) or ([], 0)
        return [self.payload(c.kind, c.product, c.note, c.was) for c in self.changes(products, complete=bool(products))
                if why_skip(c.product, self.kind) not in _NEVER]

    def dump(self) -> dict[str, Any]:
        return {"state": [[k, *v] for k, v in self.state.items()], "read": sorted(self.read_before), "members": dict(self.members),
                "missing": sorted(self.missing), "cut": sorted(self.cut), "at": self.read_at}

    def load(self, data: dict[str, Any]) -> None:
        self.state = OrderedDict((k, (bool(available), price)) for k, available, price in data["state"])
        self.read_before, self.missing, self.read_at = set(data["read"]), set(data["missing"]), data["at"]
        self.members = {listed: ids for listed, ids in data["members"].items() if listed in dict(self.lists)}
        self.cut = set(data.get("cut", self.read_before & dict(self.lists).keys() - self.members.keys()))


class LabelPages(ShopifyProducts):
    """A label whose robots.txt rules out its product lists: new records are found on its sitemap, and only their pages are read."""

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.seen: set[str] = set()  # every page the sitemap has named
        # page -> [first seen, errors, last read, was there at the first look, can wait its turn]: to be read until its record is on sale
        self.coming: dict[str, list] = {}
        self.on_sale: dict[str, float] = {}  # page -> last read: records in stock
        self.unlisted = False  # known from before /drops was there: what is on sale has still to be looked at once
        self.left: set[str] = set()  # were on sale, and their pages are gone

    def forget_if_old(self) -> None:
        if time.time() - self.read_at > KEEP_STATE_HOURS * 3600:
            self.seen.clear()
            self.coming.clear()
            self.on_sale.clear()
        super().forget_if_old()

    def to_read(self, sitemap: str) -> list[str]:
        """The pages to read this round, a handful: new records first, then those that wait for their sale, in turn. One at least is for the
        others: records on sale, which may have sold out, and old pages without a sale. The first time, only the last ones on the sitemap."""
        pages = [u for u in sitemap_locs(sitemap) if u.startswith(f"{self.base_url}/products/")]
        if not pages:
            return []
        now, known = time.time(), bool(self.seen)
        for url in [u for u in pages if u not in self.seen] if known else []:
            self.coming[url] = [now, 0, 0.0, False, False]
        for url in reversed(pages[-FIRST_PAGES:]) if not known or self.unlisted else []:
            if url not in self.coming:
                self.coming[url] = [now, 0, 0.0, True, True]
        self.unlisted = False
        self.seen.update(pages)
        self.left = self.on_sale.keys() - set(pages)
        self.on_sale = {u: at for u, at in self.on_sale.items() if u not in self.left}
        self.coming = {u: v for u, v in self.coming.items() if now - v[0] < COMING_DAYS * 86400 and v[1] < COMING_TRIES and u in pages}
        first = sorted((u for u, v in self.coming.items() if not v[4]), key=lambda u: (self.coming[u][2], -self.coming[u][0]))
        others = {u: v[2] for u, v in self.coming.items() if v[4]} | {u: at for u, at in self.on_sale.items() if now - at > AGAIN_HOURS * 3600}
        first = first[:MAX_RECORD_PAGES - bool(others)]
        return first + sorted(others, key=others.get)[:MAX_RECORD_PAGES - len(first)]

    def read_record(self, url: str, page: str) -> dict[str, Any] | None:
        product = record_page(url, page, self.label) if page else None
        mine = self.coming.get(url)
        if mine is None:
            self.on_sale[url] = time.time()
            if product is not None and not product["available"]:
                del self.on_sale[url]
            return product
        mine[2] = time.time()
        if product is None:
            mine[1] += bool(page)  # an error of the shop's says nothing about this page
            return None
        if mine[3]:
            self.state.setdefault(product["id"], (product["available"], product["price"]))  # it was there before we were: no news
            mine[3] = False
        else:
            mine[4] = not product["pressing"] or mine[4]  # an open edition, sold out: the limited ones first
        if product["available"] or not product["record"]:
            del self.coming[url]  # on sale now, or no record: seen to
        if product["available"] and product["record"]:
            self.on_sale[url] = mine[2]
        return product

    def dump(self) -> dict[str, Any]:
        return {**super().dump(), "seen": sorted(self.seen), "coming": {u: list(v) for u, v in self.coming.items()}, "on_sale": dict(self.on_sale), "unlisted": self.unlisted}

    def load(self, data: dict[str, Any]) -> None:
        super().load(data)
        self.seen, self.coming = set(data["seen"]), {u: [*v, *[0.0, False, False][len(v) - 2:]] for u, v in data["coming"].items()}
        self.on_sale, self.unlisted = dict(data.get("on_sale", {})), data.get("unlisted", "on_sale" not in data)


@dataclass
class ListRead:
    """What came of reading one of a shop's lists."""

    products: list[dict[str, Any]]
    complete: bool = True  # nothing failed
    whole: bool = False  # and it was read to its end
    pages: int = 0
    unreachable: bool = False


def sitemap_locs(xml_text: str) -> list[str]:
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []
    return [(el.text or "").strip() for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "loc" and (el.text or "").strip()]


def slug_title(url: str) -> str:
    """"https://shop/pokemon-tcg-prismatic-evolutions-etb/" -> "pokemon tcg prismatic evolutions etb"."""
    path = urlsplit(url).path.strip("/")
    return re.sub(r"[-_]+", " ", path.rsplit("/", 1)[-1]).strip()


class SitemapTail:
    """New product pages from the last page of a sitemap index (watchlist only: a sitemap has no prices)."""

    def __init__(self, name: str, index_url: str, setting: str, page_filter: str = "type=products") -> None:
        self.name, self.url, self.setting, self.page_filter = name, index_url, setting, page_filter
        self.seen: OrderedDict[str, None] = OrderedDict()
        self.seeded = False

    def last_page(self, index_xml: str) -> str:
        pages = [u for u in sitemap_locs(index_xml) if self.page_filter in u and u.startswith("https://")]
        same_host = [u for u in pages if urlsplit(u).hostname == urlsplit(self.url).hostname]
        return same_host[-1] if same_host else ""

    def new_pages(self, page_xml: str) -> list[str]:
        fresh = []
        for url in sitemap_locs(page_xml):
            if url in self.seen:
                continue
            self.seen[url] = None
            if self.seeded:
                fresh.append(url)
        while len(self.seen) > 20000:
            self.seen.popitem(last=False)
        if self.seen:
            self.seeded = True
        return fresh[:200]


@dataclass
class Waiting:
    points: int
    payload: IngestPayload
    price: float
    since: float
    tries: int = 0
    claimed: bool = False  # it was handed on before without getting its search: the app must not take it for a repeat

    def cheaper(self, price: float) -> "Waiting":
        """The same listing now that the shop has lowered its price."""
        embed = self.payload.embeds[0]
        fields = [f.model_copy(update={"value": f"£{price:.2f}"}) if f.name == "Price" else f for f in embed.fields]
        payload = self.payload.model_copy(update={"embeds": [embed.model_copy(update={"fields": fields})]})
        return replace(self, payload=payload, price=price)


@dataclass
class Listing:
    """An in-stock product worth a closer look this round."""

    product: dict[str, Any]
    why: str  # the reason it may not have a search, if any
    change: Change | None
    signal: Any  # PriceSignal: newly found far under the other shops, the RRP or its own usual price
    points: int
    payload: IngestPayload
    text: str
    wanted: bool = False  # a LEGO set the app's own watchlist entries wait for, at or under their price
    drop: bool = False  # a limited record at its label's own shop


def _post_text(payload: IngestPayload) -> str:
    embed = payload.embeds[0]
    return f"[Embed 1]\nTitle: {embed.title}\nURL: {embed.url}\n" + "\n".join(f"{f.name}: {f.value}" for f in embed.fields)


class ShopWatch:
    def __init__(self, settings: Settings, handle, watchlist=None, http_client: httpx.AsyncClient | None = None,
                 known=None, guard=None, history=None, known_which=None, forget=lambda payload: None) -> None:
        self.settings = settings
        self.forget = forget  # (IngestPayload): let a post through that would count as a repeat of itself
        # (texts) -> [bool]: which products are already on the feed or the release radar. Run in a thread.
        self.known_which = known_which or ((lambda texts: [known(t) for t in texts]) if known is not None else lambda texts: [False] * len(texts))
        self.tracks_all = known is None and known_which is None  # nobody to ask: every change goes through
        self.handle = handle  # async (IngestPayload) -> dict
        self.watchlist = watchlist
        self.guard = guard  # SearchGuard: how many searches a shop may use now
        self.history = history  # PriceHistory: cross-shop prices
        self.http_client = http_client
        self.shopify = [(LabelPages if s.pages_only else ShopifyProducts)(s.name, s.base_url, s.setting, s.lists, s.kind, s.label) for s in SHOPS]
        self.drops = None  # VinylDrops: tells the users about a label's new records (set in main.py)
        self.told_drops: dict[str, list] = {}  # record's page -> [when it was announced, the users who were told, or None for all of them]
        self.untold: dict[str, dict[str, Any]] = {}  # record's page -> {shop, since, record, users}: its announcement did not reach these users' phones
        self.hushed: dict[str, float] = {}  # record's page -> when it was new, of those that not everybody was told about: looked at again when more is known
        self.facts: dict[str, dict[str, Any]] = {}  # record's page -> what only that page says (vinyl_drops.add_page_facts), and "seen": when it was last listed
        self._tried: set[str] = set()  # records whose message failed at this read: not again before the next
        self._robots: dict[str, tuple[str, float]] = {}  # shop -> its robots.txt and when it was read. Not kept: a restart reads it again
        self.sitemaps = [SitemapTail("Magic Madhouse", "https://magicmadhouse.co.uk/xmlsitemap.php", "shop_watch_magicmadhouse")]
        self.stats: Counter = Counter()
        self.waiting: dict[str, Waiting] = {}  # product page -> a listing worth a search, for when one is free
        self.sent: OrderedDict[str, tuple[float, float]] = OrderedDict()  # product page -> (price, when) it was sent on
        self.out: dict[str, tuple[str, Waiting]] = {}  # page key -> (product page, what was sent on for a search)
        self.targets: dict[str, dict[str, Any]] = {}  # product key -> in-stock listing for the weekly check
        self.shop_reads: dict[str, dict[str, Any]] = {}  # shop -> what the last round found
        self.refused_until: dict[str, float] = {}
        self.last_429: dict[str, str] = {}  # which kind of list was refused last, and in what words
        self.slow_downs: dict[str, int] = {}  # shop -> how many times in a row it said "too many requests"
        self.weekly_wants = lambda: 0  # searches an hour the weekly check still needs (set in main.py)
        self._gap, self._round = READ_PAUSE_SECONDS[0], Counter()
        self.last_run: str | None = None
        self.weekly_check = None  # async: takes its few searches before the shops take theirs (set in main.py)
        self._task: asyncio.Task | None = None
        self.path = Path(settings.version_file_path).with_name("shop_watch.json")
        self._load()

    # ---- kept across updates ---------------------------------------------------------------------------------
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for shop in self.shopify:
                if shop.name in data["shops"]:
                    shop.load(data["shops"][shop.name])
            self.waiting = {u: Waiting(**{**w, "payload": IngestPayload.model_validate(w["payload"])}) for u, w in data["waiting"].items()}
            self.sent = OrderedDict((u, (price, when)) for u, (price, when) in data["sent"].items())
            self.refused_until, self.slow_downs = data["refused_until"], data.get("slow_downs", {})
            self.told_drops = {u: v if isinstance(v, list) else [v, None] for u, v in data.get("told_drops", {}).items()}
            self.untold, self.facts, self.hushed = data.get("untold", {}), data.get("facts", {}), data.get("hushed", {})
            if "slow_downs" not in data:  # from before 23 Dec 2026, when 429 also meant a day
                self.refused_until = {n: until - REFUSED_PAUSE_SECONDS + SLOW_DOWN_SECONDS for n, until in self.refused_until.items()}
        except FileNotFoundError:
            pass
        except Exception as exc:  # a damaged file only means starting afresh
            logger.warning("Could not read what the shop watchers knew: %s", exc)

    def _snapshot(self) -> dict[str, Any]:
        unfinished = {url: replace(item, claimed=True) for url, item in self.out.values()}  # still in the queue or being searched
        return {"shops": {s.name: s.dump() for s in self.shopify if s.read_before},
                "waiting": {u: {**vars(w), "payload": w.payload.model_dump(mode="json")} for u, w in {**unfinished, **self.waiting}.items()},
                "sent": {u: v for u, v in self.sent.items() if u not in unfinished}, "refused_until": dict(self.refused_until),
                "slow_downs": dict(self.slow_downs), "told_drops": dict(self.told_drops), "untold": dict(self.untold), "facts": dict(self.facts), "hushed": dict(self.hushed)}

    def _save(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_suffix(".new")
            fresh.write_text(json.dumps(data), encoding="utf-8")
            fresh.replace(self.path)
        except OSError as exc:
            logger.warning("Could not save what the shop watchers know: %s", exc)

    def _on(self, adapter) -> bool:
        return bool(getattr(self.settings, adapter.setting, False)) and time.time() >= self.refused_until.get(adapter.name, 0.0)

    async def _get(self, client: httpx.AsyncClient, adapter, url: str, accept: str = "application/json, application/xml, text/xml", *, beside_list: bool = False) -> str:
        """``beside_list``: a product's page, at a shop whose list is read as well. Refused, its pages are left alone for longer and longer; the
        list, which it still answers, is not given up for them."""
        resp = await client.get(url, headers={"User-Agent": USER_AGENT, "Accept": accept},
                                follow_redirects=True)
        name = f"{adapter.name}{PAGES}" if beside_list else adapter.name
        if resp.status_code == 429:
            times = self.slow_downs[name] = self.slow_downs.get(name, 0) + 1
            asked = resp.headers.get("retry-after", "")
            wait, least = min(SLOW_DOWN_SECONDS * 2 ** min(times - 1, 5), REFUSED_PAUSE_SECONDS), int(asked) if asked.isdigit() else 0
            self.refused_until[name] = time.time() + max(wait, least)
            self.refused_until[adapter.name] = time.time() + max(SLOW_DOWN_SECONDS if beside_list else wait, least)
            self.stats[f"{adapter.name}: asked us to slow down" + (f" (for {asked[:20]} s)" if asked else "")] += 1
            self.last_429 = {"shop": adapter.name, "list": "one category" if "/collections/" in url else "whole shop", "said": _plain(resp.text)}
            return ""
        if resp.status_code in REFUSED_STATUSES:
            self.refused_until[name] = time.time() + REFUSED_PAUSE_SECONDS
            self.stats[f"{name}: refused (HTTP {resp.status_code}), left alone for a day"] += 1
            return ""
        if resp.status_code != 200:
            self.stats[f"{adapter.name}: http_{resp.status_code}"] += 1
            return ""
        if len(resp.content) > MAX_BYTES:
            self.stats[f"{adapter.name}: list too big to read"] += 1
            return ""
        return resp.text

    async def _pause(self) -> None:
        await asyncio.sleep(self._gap if self.http_client is None else 0)

    def _spread(self) -> float:
        """Seconds between two reads, so that a round takes most of the hour instead of asking everybody at once."""
        reads = sum(sum(pages for _, pages in shop.lists) + (4 if shop.label else 0) for shop in self.shopify if self._on(shop)) + 2 * len(self.sitemaps)
        low, high = READ_PAUSE_SECONDS
        return min(high, max(low, self._interval() * 0.85 / max(reads, 1)))

    def _interval(self) -> float:
        return max(self.settings.shop_watch_interval_minutes, 30) * 60

    # ---- one round -------------------------------------------------------------------------------------------
    async def poll(self) -> dict[str, int]:
        counts: Counter = Counter()
        client = self.http_client or httpx.AsyncClient(timeout=25.0)
        self._gap, self._round = self._spread(), Counter()
        try:
            for shop in sorted(self.shopify, key=lambda s: s.read_at):  # the one not read for longest first: updates cut rounds short
                if self._on(shop):
                    try:
                        await self._read_shop(client, shop, counts)
                    except Exception:
                        counts[f"{shop.name}: failed"] += 1
                        logger.exception("Reading %s failed", shop.name)  # the other shops still get their turn
                    await self._send_waiting(counts)  # now, not when the round is over: that takes most of an hour
                    self._count(counts)
                    await asyncio.to_thread(self._save, self._snapshot())
            if self.weekly_check is not None:
                try:
                    await self.weekly_check()
                except Exception as exc:
                    logger.warning("Weekly check failed: %s", exc)
            await self._send_waiting(counts)
            for site in self.sitemaps:
                if self._on(site):
                    try:
                        await self._read_sitemap(client, site, counts)
                    except httpx.HTTPError as exc:
                        counts[f"{site.name}: {exc.__class__.__name__}"] += 1
        finally:
            if self.http_client is None:
                await client.aclose()
        self._count(counts)
        self.last_run = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(self._save, self._snapshot())
        return dict(self._round)

    def _count(self, counts: Counter) -> None:
        """Add to the totals what has happened since the last call."""
        self.stats.update(counts)
        self._round.update(counts)
        counts.clear()

    async def _read_list(self, client: httpx.AsyncClient, shop: ShopifyProducts, collection: str, pages: int, counts: Counter
                         ) -> ListRead:
        out = ListRead([])
        for page in range(1, pages + 1):
            await self._pause()
            try:
                body = await self._get(client, shop, shop.page_url(collection, page))
            except httpx.HTTPError as exc:
                counts[f"{shop.name}: {exc.__class__.__name__}"] += 1
                out.complete, out.unreachable = False, True
                return out
            read = await asyncio.to_thread(shop.read_page, body) if body else None
            if read is None:
                counts[f"{shop.name}: not a product list"] += bool(body)
                out.complete = False
                return out
            out.products += read[0]
            out.pages = page
            if read[1] < PAGE_SIZE:
                out.whole = True
                break
        return out

    async def _read_shop(self, client: httpx.AsyncClient, shop: ShopifyProducts, counts: Counter) -> None:
        shop.forget_if_old()
        before = shop.dump()
        if self.drops is not None:
            self.drops.told_now = set()
        self._tried.clear()
        try:
            await (self._read_label if isinstance(shop, LabelPages) else self._read_lists)(client, shop, counts)
        except BaseException:  # an update or a fault in the middle: what was noticed so far must be noticed again
            shop.load(before)
            raise

    async def _read_lists(self, client: httpx.AsyncClient, shop: ShopifyProducts, counts: Counter) -> None:
        changes: dict[str, Change] = {}
        products: dict[str, dict[str, Any]] = {}
        first, reads = not shop.read_before, {}
        for collection, pages in shop.lists:
            read = reads[collection] = await self._read_list(client, shop, collection, pages, counts)
            for change in shop.changes(read.products, collection, whole=read.whole, complete=read.complete):
                changes[change.product["id"]] = change
            products.update((p["id"], p) for p in read.products)
            if read.complete and not read.whole:
                shop.members.pop(collection, None)  # longer than what is read: nothing can be said about what is not on it
            if read.unreachable or not self._on(shop):
                break  # refused or not answering: leave it alone. One list that is gone does not stop the others
        shop.note_missing({c: [p["id"] for p in r.products] for c, r in reads.items() if r.whole}, set(products),
                          {c for c, r in reads.items() if r.pages > 1})
        everything = len(reads) == len(shop.lists) and all(r.whole for r in reads.values())
        if self._on(shop) and any(r.complete for r in reads.values()):
            self.slow_downs.pop(shop.name, None)  # only a real answer ends the growing pause, not a timeout or a server error
        if any(r.complete for r in reads.values()):
            shop.read_at = time.time()
            counts[f"{shop.name}: read"] += 1
        if products or everything:
            if shop.kind == VINYL:
                known = [self._with_facts(p) for p in products.values()]
                await self._announce(shop, [p for p in known if p["id"] in changes and changes[p["id"]].kind != "price-drop" and p["record"] and edition_of(p) == CAPPED
                                            and (p["copies"] or not shop.label)], known, counts, early=True)  # (only numbered: its page may say that it is a vault)
                shown = await self._read_records(client, shop, list(products.values()), changes, counts)
                products = {p["id"]: p for p in shown}
                changes = {i: replace(c, product=products[i]) for i, c in changes.items()}
            await self._take_in(shop, list(products.values()), changes, first, everything, counts)
            if shop.kind == VINYL:
                await self._list_records(shop, list(products.values()), first, everything)

    async def _read_records(self, client: httpx.AsyncClient, shop: ShopifyProducts, products: list[dict[str, Any]], changes: dict[str, Change],
                            counts: Counter) -> list[dict[str, Any]]:
        """At a label's own shop the pages of a few records in stock are read, once each: when its vault closes and when it comes out are
        said nowhere else. What is new or back comes first, and its page again, for a record can be back without a vault; so can one whose vault
        should have closed. One whose number of copies is known is left for last: that its description says, and everybody has been told."""
        now = time.time()
        self.facts = {u: f for u, f in self.facts.items() if now - f["seen"] < FACTS_DAYS * 86400}
        here = {p["url"] for p in products}
        for url in here & self.facts.keys():
            self.facts[url]["seen"] = now
        if shop.label:
            fresh = {c.product["url"] for c in changes.values() if c.kind != "price-drop"}
            to_read = [p for p in products if p["available"] and p["price"] and p["record"]
                       and (p["url"] in fresh and not p["copies"] or p["url"] not in self.facts or self._vault_should_be_closed(self.facts[p["url"]], now))]
            to_read.sort(key=lambda p: (p["url"] not in fresh, bool(p["copies"]), not p["pre_order"]))
            for p in to_read[:MAX_RECORD_PAGES] if time.time() >= self.refused_until.get(f"{shop.name}{PAGES}", 0.0) else []:
                if not await self._may_read(client, shop, p["url"], counts):
                    break
                await self._pause()
                try:
                    page = await self._get(client, shop, p["url"], accept="text/html", beside_list=True)
                except httpx.HTTPError as exc:
                    counts[f"{shop.name}: {exc.__class__.__name__}"] += 1
                    break
                if not self._on(shop) or time.time() < self.refused_until.get(f"{shop.name}{PAGES}", 0.0):
                    break  # refused: they are left alone, and the rest are read when it answers again
                self.slow_downs.pop(f"{shop.name}{PAGES}", None)
                if page:
                    read = await asyncio.to_thread(add_page_facts, {}, page)
                    self.facts[p["url"]] = {**{k: read[k] for k in ("copies", "numbered", "timed", "closes_at", "out_on", "pre_order")}, "seen": now, "read": now}
                    counts[f"{shop.name}: record page read"] += 1
        return [self._with_facts(p) for p in products]

    @staticmethod
    def _vault_should_be_closed(facts: dict[str, Any], now: float) -> bool:
        """Its clock has run out and it is still for sale: it was made longer, or is no vault any more. Its page is read once a day then."""
        closes = datetime.fromisoformat(facts["closes_at"]).timestamp() if facts.get("closes_at") else now + 1
        return closes <= now and (facts.get("read", 0.0) < closes or now - facts["read"] > 86400)

    def _with_facts(self, product: dict[str, Any]) -> dict[str, Any]:
        facts = self.facts.get(product["url"])
        if facts is None:
            return product
        return {**product, "copies": product["copies"] or facts["copies"], "numbered": product["numbered"] or facts["numbered"], "timed": product["timed"] or facts["timed"],
                "closes_at": facts["closes_at"], "out_on": facts["out_on"] or product["out_on"], "pre_order": product["pre_order"] or facts["pre_order"], "page_read": True}

    async def _may_read(self, client: httpx.AsyncClient, shop: ShopifyProducts, url: str, counts: Counter) -> bool:
        """Whether the shop's robots.txt, read once a day, lets us open this page. A shop that has none (404) closes nothing; one whose
        file cannot be read just now is not asked for pages this round."""
        from app.services.drop_calendar import is_robots_file, robots_allow

        text, read_at = self._robots.get(shop.name, ("", 0.0))
        if time.time() - read_at > ROBOTS_HOURS * 3600:
            await self._pause()
            try:
                resp = await client.get(f"{shop.base_url}/robots.txt", headers={"User-Agent": USER_AGENT, "Accept": "text/plain"}, follow_redirects=True)
            except httpx.HTTPError as exc:
                counts[f"{shop.name}: {exc.__class__.__name__}"] += 1
                return False
            if resp.status_code not in (200, 404, 410) or resp.status_code == 200 and not is_robots_file(resp.text):
                counts[f"{shop.name}: no robots.txt to go by"] += 1
                return False
            text = resp.text if resp.status_code == 200 else ""
            self._robots[shop.name] = (text, time.time())
        return not text or robots_allow(text, url)

    async def _list_records(self, shop: ShopifyProducts, products: list[dict[str, Any]], first: bool, everything: bool) -> None:
        """What is in stock goes on /drops, and what no longer is says so there. Of a record shop with hundreds of exclusives only what turns
        up from now on, and what is numbered or capped."""
        if self.drops is None:
            return
        in_stock = [p for p in products if p["record"] and p["available"] and p["price"]]
        listed = {p["url"] for p in products if p["available"]}
        gone = {p["url"] for p in products if not p["available"]} | (shop.left if isinstance(shop, LabelPages) else set())
        shown = [p for p in in_stock if shop.label or edition_of(p) == CAPPED]
        await self.drops.keep(shop.name, shown, gone, shop_url=shop.base_url if everything and products else "", listed=listed, if_known=[p for p in in_stock if p not in shown])
        now = time.time()
        self.hushed = {u: at for u, at in self.hushed.items() if now - at < DROP_AGAIN_DAYS * 86400}
        if not first:
            for url, users in (await self.drops.look_again(shop.name, shop.base_url, shop_channel(shop.name, "new"), in_stock, hushed=self.hushed,
                                                                heard=lambda url, user_id: self._heard(url, user_id) or self._waits(url, user_id))).items():
                self._note_told(url, users)

    def _heard(self, url: str, user_id: int) -> bool:
        when, users = self.told_drops.get(url, (0.0, []))
        return bool(when) and (users is None or user_id in users)

    def _waits(self, url: str, user_id: int) -> bool:
        """This user's message about it failed: _announce sends it again at the next read. (Without names: everybody's did.)"""
        late = self.untold.get(url)
        return late is not None and (not late["users"] or user_id in late["users"])

    def _note_told(self, url: str, users: set[int]) -> None:
        _, before = self.told_drops.get(url, (0.0, []))
        self.told_drops[url] = [time.time(), None if before is None else sorted({*before, *users})]

    async def _read_label(self, client: httpx.AsyncClient, shop: LabelPages, counts: Counter) -> None:
        """The sitemap, then the pages of the few records that are new on it or not on sale yet."""
        async def get(url: str, **kw) -> str:
            await self._pause()
            try:
                return await self._get(client, shop, url, **kw)
            except httpx.HTTPError as exc:
                counts[f"{shop.name}: {exc.__class__.__name__}"] += 1
                return ""

        index = await get(f"{shop.base_url}/sitemap.xml")
        page_url = SitemapTail(shop.name, shop.base_url, shop.setting, "/sitemap_products_").last_page(index)
        sitemap = await get(page_url) if page_url else ""
        first = not shop.seen
        pages = await asyncio.to_thread(shop.to_read, sitemap)
        if not shop.seen:
            return
        products = []
        for url in pages:
            body = await get(url, accept="text/html")
            if not self._on(shop):
                break  # refused: the rest are still to be read when it answers again
            if (product := await asyncio.to_thread(shop.read_record, url, body)) is not None:
                products.append(product)
        changes = {c.product["id"]: c for c in shop.changes(products)}
        if not sitemap:
            return
        shop.read_at = time.time()
        if self._on(shop):  # not when it refused one of the pages
            self.slow_downs.pop(shop.name, None)
        counts[f"{shop.name}: read"] += 1
        await self._take_in(shop, products, changes, first, False, counts)
        await self._list_records(shop, products, first, False)

    def _tidy_waiting(self, shop: ShopifyProducts, products: list[dict[str, Any]], everything: bool) -> None:
        """No search for what has sold out, gone or got dearer since; today's price for what got cheaper."""
        by_url = {p["url"]: p for p in products}
        for url, item in list(self.waiting.items()):
            if not url.startswith(f"{shop.base_url}/"):
                continue
            now = by_url.get(url)
            if now is None:
                if everything:  # else it may be further down a list than what is read
                    del self.waiting[url]
            elif not now["available"] or not now["price"] or now["price"] > item.price + 0.01:
                del self.waiting[url]
            elif now["price"] < item.price - 0.005:
                self.waiting[url] = item.cheaper(now["price"])

    def _look_through(self, shop: ShopifyProducts, in_stock: list[dict[str, Any]], changes: dict[str, Change], signals: dict,
                      usual: dict[str, float]) -> tuple[list[Listing], Counter]:
        """The listings something happened to, or that are at a real discount, and why the others are left out. In a thread."""
        out, reasons = [], Counter()
        for product in in_stock:
            why = why_skip(product, shop.kind)
            drop = bool(shop.label and product["pressing"] and product["record"])
            reasons[why] += bool(why)
            if why in _NEVER and not drop:  # a record may well be called "Damaged" or "Talking Book"
                continue
            if shop.label and not drop:
                reasons["open edition"] += 1
                continue
            if not why:
                self._note_target(shop, product)
            change, signal = changes.get(product["id"]), signals.get(product["url"])
            was = change.was if change else product["was"]
            points = 0 if why else score({**product, "was": was}, shop.kind, change.kind if change else "",
                                         usual=usual.get(product["url"]), off_pct=signal.pct if signal else 0.0)
            if shop.label and not _came_back(product["published"]):
                points = 0  # a record this new has no eBay sales to find: it is announced instead
            if points and self._sent_lately(product):
                points = 0  # it has just had its search
            old = self.waiting.get(product["url"])
            wanted = why not in _NOT_IT and self._waited_for(product)
            if change is None and signal is None and not wanted and (not points or (old is not None and points <= old.points)):
                continue  # nothing happened, and no real discount or already in the queue
            note = signal.text if signal else change.note if change else "On the shop's list at this price"
            payload = shop.payload(change.kind if change else "clearance", product, note, was)
            out.append(Listing(product, why, change, signal, points, payload, _post_text(payload), wanted, drop))
        return out, reasons

    def _waited_for(self, product: dict[str, Any]) -> bool:
        """A set the watchlist waits for may have stood at that price since before it was watched."""
        return self.watchlist is not None and names_lego_set(product["title"]) and self.watchlist.waits_for(
            product_key(product["title"], product["url"]), product["price"])

    async def _take_in(self, shop: ShopifyProducts, products: list[dict[str, Any]], changes: dict[str, Change], first: bool,
                       everything: bool, counts: Counter) -> None:
        in_stock = [p for p in products if p["available"] and p["price"]]
        signals, usual = {}, {}
        if self.history is not None:
            signals, usual = await asyncio.to_thread(self.history.observe_shop, shop.name, in_stock)
        self._tidy_waiting(shop, products, everything)
        listings, reasons = await asyncio.to_thread(self._look_through, shop, in_stock, changes, signals, usual)
        known = await asyncio.to_thread(self.known_which, [x.text for x in listings])
        if shop.kind == VINYL:
            await self._announce(shop, [c.product for c in changes.values() if c.kind != "price-drop" and c.product["record"]], products, counts)
        hits = []
        for x, is_known in zip(listings, known):
            if x.change is not None or x.signal is not None or x.wanted or (x.product["url"] not in self.waiting and not is_known):
                hits += self._watch_text(x.text, x.product["url"], x.payload.channel_name)
        if shop.kind == VINYL and self.drops is not None:  # that message was about the same record
            hits = [h for h in hits if (h.user_id, h.url) not in self.drops.told_now]
        await self._tell_hits(hits, shop.name, counts)
        looked_at = 0
        for x, is_known in zip(listings, known):
            url, price = x.product["url"], x.product["price"]
            old = self.waiting.get(url)
            if x.change is not None or x.signal is not None:
                if (is_known or self.tracks_all) and x.why not in _NOT_IT:
                    await self._handle(shop, x.payload, counts)  # priced already: a restock, a lower price or an "Also at"
                    continue
                counts[f"{shop.name}: not tracked, watchlist only"] += x.change is not None
            if not x.points or is_known:
                continue
            looked_at += 1
            if old is None or x.points > old.points or price < old.price:
                self.waiting[url] = Waiting(x.points, x.payload, price, old.since if old else time.time(), old.tries if old else 0)
        self.shop_reads[shop.name] = {"products": len(products), "in_stock": len(in_stock), "changes": len(changes),
                                      "worth_a_search": looked_at, "left_out": dict(reasons.most_common(4)),
                                      **({"first_read": True} if first else {})}

    async def _announce(self, shop: ShopifyProducts, records: list[dict[str, Any]], products: list[dict[str, Any]], counts: Counter, *, early: bool = False) -> None:
        """New records, and those of the last two days that a phone could not be told about. ``products``: what the shop has at this read.
        ``early``: those whose number of copies is known already, before the pages of others are read."""
        now, today = time.time(), {p["url"]: p for p in products}
        self.untold = {u: late for u, late in self.untold.items() if now - late["since"] < UNTOLD_DAYS * 86400}
        self.told_drops = {u: v for u, v in self.told_drops.items() if now - v[0] < DROP_AGAIN_DAYS * 86400}
        waiting = {} if early else {u: late for u, late in self.untold.items() if late["shop"] == shop.name and u not in self._tried and today.get(u, late["record"]).get("available", True)}
        to_tell = {u: today.get(u) or {**facts_of(late["record"]["title"], late["record"].get("pressing") or ""), **late["record"]} for u, late in waiting.items()}
        to_tell |= {p["url"]: p for p in records if p["url"] not in self.told_drops and p["url"] not in self._tried}
        left: dict[str, list[int]] = {u: [] for u in to_tell}
        if self.drops is not None and to_tell:
            only = {u: set(late["users"]) for u, late in waiting.items() if late.get("users")}
            done = await self.drops(shop.name, shop.base_url, shop_channel(shop.name, "new"), list(to_tell.values()), only)
            for url, users in done.told.items():
                self._note_told(url, users)
            self.hushed |= {u: now for u, p in to_tell.items() if edition_of(p) != CAPPED}
            counts[f"{shop.name}: announced"] += len(done.told)
            counts[f"{shop.name}: listed without an alert"] += len(done.silent)
            left = {u: sorted(done.missed.get(u, ())) for u in to_tell if u in done.missed or u not in done.told and u not in done.silent}
        since = {u: late["since"] for u, late in self.untold.items()}
        if not early:
            self.untold = {u: late for u, late in self.untold.items() if late["shop"] != shop.name or u in self._tried}
        self._tried |= left.keys()
        self.untold |= {u: {"shop": shop.name, "since": since.get(u, now), "record": to_tell[u], "users": users} for u, users in list(left.items())[:MAX_UNTOLD]}

    def _sent_lately(self, product: dict[str, Any]) -> bool:
        price, when = self.sent.get(product["url"], (0.0, 0.0))
        return time.time() - when < SENT_DAYS * 86400 and product["price"] > price * 0.95

    def weekly_targets(self) -> dict[str, dict[str, Any]]:
        """What the weekly check may look at: in stock at the last read or two, at a shop that is switched on."""
        on = {s.name for s in self.shopify if getattr(self.settings, s.setting, False)}
        return {k: t for k, t in self.targets.items() if time.time() - t["seen"] < TARGET_HOURS * 3600 and t["shop"] in on}

    def _note_target(self, shop: ShopifyProducts, product: dict[str, Any]) -> None:
        group = weekly_target(product, shop.kind)
        key = product_key(product["title"], product["url"]) if group else ""
        if not key:
            return
        best = self.targets.get(key)
        if best is None or product["price"] < best["price"] or best["url"] == product["url"] or time.time() - best["seen"] > 86400:
            self.targets[key] = {"group": group, "title": product["title"], "url": product["url"], "price": product["price"],
                                 "was": product["was"], "image": product["image"], "shop": shop.name, "seen": time.time()}
        if len(self.targets) > 600:
            for old in sorted(self.targets, key=lambda k: self.targets[k]["seen"])[:100]:
                del self.targets[old]

    async def _handle(self, shop: ShopifyProducts, payload: IngestPayload, counts: Counter) -> str:
        """Hand one post on. Returns what became of it: "queued", "ignored" or "failed"."""
        try:
            result = await self.handle(payload)
        except Exception as exc:
            counts["handle_failed"] += 1
            logger.debug("Shop watch item failed: %s", exc)
            return "failed"
        counts[f"{shop.name}: {payload.channel_name.rsplit('-', 1)[-1]}"] += 1
        counts[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
        return "queued" if result.get("status") == "queued" else "ignored"

    async def _send_waiting(self, counts: Counter) -> None:
        """Send on the best listings, as many as the shops may search for now. The rest wait for the next round."""
        cutoff = time.time() - WAIT_HOURS * 3600
        best = sorted(((u, w) for u, w in self.waiting.items() if w.since > cutoff), key=lambda uw: -uw[1].points)[:MAX_WAITING]
        self.waiting = dict(best)
        self.out = {k: (url, item) for k, (url, item) in self.out.items() if time.time() - self.sent.get(url, (0, 0.0))[1] < IN_FLIGHT_SECONDS}
        if self.guard is None or not best:
            return
        room: dict[str, int] = {}
        together, shops = self.guard.room_together(), {s.name: s for s in self.shopify}
        together -= self.guard.shops_first(self.weekly_wants())
        under_way = Counter(shop_of(item.payload) for _, item in self.out.values())  # no answer yet: may still search
        together -= sum(n for shop, n in under_way.items() if self.guard.is_held(shop_channel(shop, "new")))
        lanes = self.guard.lanes_of(item.payload for _, item in self.out.values())
        for url, item in best:
            channel, shop = item.payload.channel_name, shop_of(item.payload)
            if shop not in shops or not getattr(self.settings, shops[shop].setting, False):
                del self.waiting[url]
                continue
            if shop not in room:
                room[shop] = self.guard.room(channel) - under_way[shop]
            held = self.guard.is_held(channel)
            if room[shop] <= 0 or (held and together <= 0):
                continue
            if self.guard.has_to_wait(channel, item.payload.embeds[0].title, item.payload.embeds[0].url, lanes):
                continue  # sent on now, it would be refused and lose one of its goes
            del self.waiting[url]
            self.out[page_key(url)], self.sent[url] = (url, item), (item.price, time.time())  # first: it may be refused at once
            while len(self.sent) > 3000:
                self.sent.popitem(last=False)
            if item.claimed:
                self.forget(item.payload)
            outcome = await self._handle(shops[shop], item.payload, counts)
            if outcome == "failed":
                self.put_back([url])
            elif outcome == "ignored":
                self.finished([url])
            else:
                room[shop] -= 1
                together -= held
                lanes += self.guard.lanes_of([item.payload])
                counts["sent_for_a_search"] += 1

    def put_back(self, urls: list[str]) -> bool:
        """The search for this listing was refused or failed. It takes its place in the queue again instead of being lost."""
        for link in urls:  # as the rest of the app writes them, which is without the "www."
            url, item = self.out.pop(page_key(link), ("", None))
            if item is not None and item.tries + 1 < MAX_TRIES:
                item.tries, item.claimed = item.tries + 1, True
                self.sent.pop(url, None)
                self.waiting.setdefault(url, item)
                self.stats["put_back_in_the_queue"] += 1
                return True
        return False

    def finished(self, urls: list[str]) -> None:
        """These listings had their check, whatever came of it."""
        for link in urls:
            self.out.pop(page_key(link), None)

    async def _read_sitemap(self, client: httpx.AsyncClient, site: SitemapTail, counts: Counter) -> None:
        await self._pause()
        index = await self._get(client, site, site.url)
        page_url = site.last_page(index) if index else ""
        if not page_url:
            return
        await self._pause()
        page = await self._get(client, site, page_url)
        if not page:
            return
        counts[f"{site.name}: read"] += 1
        hits = []
        for url in site.new_pages(page):
            counts[f"{site.name}: new page"] += 1
            hits += self._watch_only(site.name, url)
        await self._tell_hits(hits, site.name, counts)

    def _watch_only(self, shop: str, url: str) -> list[WatchHit]:
        text = f"[Embed 1]\nTitle: {slug_title(url)}\nURL: {url}\nRetailer: {shop}\nNew product page"
        return self._watch_text(text, url, shop_channel(shop, "new-page"))

    def _watch_text(self, text: str, url: str, channel: str) -> list[WatchHit]:
        on = self.watchlist is not None and getattr(self.settings, "watchlist_enabled", True)
        return self.watchlist.check(text, [url], channel) if on else []

    async def _tell_hits(self, hits: list[WatchHit], shop: str, counts: Counter) -> None:
        """An alert each, or one message when one read has many of them."""
        if hits:
            counts["watchlist_hit"] += len(hits)
            await self.watchlist.send_all(hits, shop)

    async def _loop(self) -> None:
        await asyncio.sleep(150)
        while True:
            started = time.monotonic()
            try:
                await self.poll()
            except Exception as exc:
                logger.warning("Shop watch run failed: %s", exc)
            await asyncio.sleep(max(60.0, self._interval() - (time.monotonic() - started)))

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="shop-watch")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)  # a shop half read is put back as it was
            self._task = None
            self._save(self._snapshot())

    def resting_hosts(self) -> frozenset[str]:
        """The shops being left alone just now, by host name, so that the link checker does not ask them either."""
        shops = [(s.name, s.base_url) for s in self.shopify] + [(s.name, s.url) for s in self.sitemaps]
        return frozenset((urlsplit(url).hostname or "").removeprefix("www.") for name, url in shops
                         if self.refused_until.get(name, 0.0) > time.time())

    def paused(self) -> dict[str, float]:
        """switch -> until when that shop is left alone, because it asked for it or refused."""
        return {a.setting: self.refused_until[a.name] for a in [*self.shopify, *self.sitemaps]
                if self.refused_until.get(a.name, 0.0) > time.time()}

    def status(self) -> dict[str, Any]:
        return {"last_run": self.last_run, "seconds_between_reads": round(self._gap),
                "left_alone_until": {n: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="minutes")
                                     for n, t in self.refused_until.items() if t > time.time()},
                "shops": {a.name: bool(getattr(self.settings, a.setting, False)) for a in [*self.shopify, *self.sitemaps]},
                "last_429": self.last_429, "last_read": self.shop_reads, "waiting_for_a_search": len(self.waiting), "weekly_targets": len(self.targets),
                **dict(self.stats)}
