"""Official affiliate product feeds (Awin and the like): what big retailers sell and ask, given to us instead of scraped.

Currys, Argos, John Lewis, Very and Zavvi turn automated readers away, but they publish their whole range as a file for their
affiliates. Join the network, pick a retailer, choose "Create-a-Feed" and paste the address into Settings > Integrations. A
file is a gzipped CSV or JSON (one array, or one product on each line), read twice a day at most and never more often than it
changes. Nothing on the retailer's website is touched.

What happens to a product, all of it free:

1. Only new, in-stock products in pounds with the shop's own link count, and only those we could flip (services/shop_filter.py).
2. Of these we keep what can be compared or is wanted: products other shops have too, LEGO, hyped goods, big markdowns, and
   whatever is on a watchlist. The rest of a file of 50,000 kettles is dropped again.
3. Their prices go into the price history, which compares every shop's price for the same product. One that is 30% or more
   under the other shops, its RRP or its own usual price is a find, like at any shop we read ourselves.
4. A find waits here until the search guard has room for it. All the feeds together count as one more small shop: a few
   searches an hour, out of the same share of the day, never from the reserve (services/search_guard.py).

The address holds your affiliate key. It is stored encrypted, and never logged, shown again or written to the state file.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import hashlib
import html
import io
import json
import logging
import re
import tempfile
import time
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode

import httpx
from sqlalchemy import select

from app.models import PricePoint
from app.schemas import IngestPayload
from app.services.lego import names_lego_set
from app.services.link_checker import unwrap_affiliate
from app.services.normalizer import is_excluded_category, is_second_hand
from app.services.prefilter import is_hype
from app.services.price_history import page_key
from app.services.product_key import product_key
from app.services.safe_web import host_of, is_safe_public_url, public_name, safe_client, split_url
from app.services.shop_filter import MAX_PRICE_GBP, MIN_PRICE_GBP, score, why_skip
from app.services.shop_list import MERCHANT_FEEDS, TOYS, known_shop, shop_channel
from app.services.shop_watch import _NEVER, shop_payload

logger = logging.getLogger("resell-intel.merchant-feeds")

USER_AGENT = "affiliate-feed-reader/1.0 (reads the product files its owner is a member for)"
MAX_FEEDS = 12
MAX_ROWS = 400_000
MAX_LINE = 1_000_000
MAX_UNPACKED_BYTES = 1_500_000_000
MAX_JSON_BYTES = 60_000_000  # one big array has to be read whole
MAX_KEPT = 6_000  # products of one feed that go into the price history
MARKED_DOWN = 0.7  # at 70% of the full price the shop gives, or less: worth keeping an eye on
WAIT_SECONDS, MAX_WAITING, MAX_TRIES = 24 * 3600, 60, 3
IN_FLIGHT_SECONDS = 3600
REFUSED_SECONDS = 24 * 3600
AT_A_TIME = 500  # products written to the price history in one go
CHANGED = 0.98
SHRUNK, SHRUNK_READS = 0.5, 3  # a file with less than half of what it had is a bad file, unless it stays like that

_TITLE = ("product_name", "title", "name", "product_title")
_PRICE = ("search_price", "price", "store_price", "current_price", "product_price")
_SALE = ("sale_price", "special_price")
_WAS = ("rrp_price", "rrp", "product_price_old", "was_price", "old_price")  # not "base_price": the price of 100 ml
_LINK = ("merchant_deep_link", "merchant_product_url", "product_url", "link", "url", "aw_deep_link", "deep_link", "deeplink")
_IMAGE = ("merchant_image_url", "image_link", "aw_image_url", "large_image", "image_url", "image")
_STOCK = ("in_stock", "stock_status", "availability", "is_for_sale", "stock_quantity")
_TYPE = ("merchant_category", "category_name", "product_type", "merchant_product_category_path", "category")
_MONEY_RE = re.compile(r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d+)?)")
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d|[.,]\d))")
_POUNDS = {"GBP", "£", "POUND", "POUNDS", "STERLING", "GB POUNDS", "UK"}
_FOREIGN_RE = re.compile(r"[€$¥]|ZŁ|(?<![A-Z])(?:EUR(?:OS?)?|USD|AUD|CAD|NZD|CHF|SEK|NOK|DKK|KR|PLN|CZK|HUF|RON|JPY|CNY|HKD|SGD|AED|INR|ZAR|TRY)(?![A-Z])")
_NOT_IN_STOCK = {"no", "n", "false", "oos", "soldout", "discontinued", "unavailable", "notavailable", "notinstock", "nostock", "backorder"}
# Shops' clearance stock, which is not brand-new: "(Grade A)", "Like New", or a whole category of it
_USED_RE = re.compile(r"\blike[\s-]new\b|\bgrade\s+[a-d]\b|\b[a-d][\s-]grade\b|\b[ab][\s-]?stock\b|\bcustomer[\s-]returns?\b|[-–|(,]\s*(?:very\s+good|good|excellent|pristine|acceptable|fair)(?:\s+condition)?\s*\)?\s*$|\brefurb\w*|\brenewed\b|\brecondition\w*|\bpre[\s-]?(?:owned|loved)\b"
                      r"|\bex[\s-]?(?:display|demo)\b|\bopen[\s-]?box\b|\bused\b(?!\s+(?:with|for|by|in|as|to)\b)|\bsecond[\s-]?hand\b|\b(?:damaged|dented)\b", re.IGNORECASE)
_TRACKING_RE = re.compile(r"^(?:utm_\w+|awc|awaid|aw_\w+|gclid|gclsrc|gad\w*|fbclid|cjevent|irclickid|clickid|cmpid|affiliate\w*)$", re.IGNORECASE)


class FeedError(Exception):
    """Why a feed could not be read, in words that never contain its address."""


def feed_urls(text: str) -> list[str]:
    """The addresses in the setting, separated by spaces or new lines. (Not by commas: Awin's own addresses are full of them.)"""
    return list(dict.fromkeys(u for u in (text or "").split() if is_safe_public_url(u)))[:MAX_FEEDS]


def feed_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def _short(page: str) -> bytes:
    return hashlib.blake2b(page.encode(), digest_size=6).digest()


# ---- the file ------------------------------------------------------------------------------------------------------
class _Lines:
    """The lines of a file, unpacked bit by bit: neither one endless line nor a file that unpacks to a mountain gets through."""

    def __init__(self, stream) -> None:
        self.stream, self.size, self.longest = stream, 0, MAX_JSON_BYTES

    def __iter__(self) -> Iterator[str]:
        try:
            while line := self.stream.readline(self.longest + 1):
                self.size += len(line)
                if len(line) > self.longest or self.size > MAX_UNPACKED_BYTES:
                    raise FeedError("too big to read")
                yield line.decode("utf-8", errors="replace").replace("\0", "")
        except (OSError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
            raise FeedError("the file is damaged or was cut off") from exc


def _open(file):
    start = file.read(4)
    file.seek(0)
    if start[:2] == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=file)
    if start == b"PK\x03\x04":
        try:
            packed = zipfile.ZipFile(file)
            return packed.open(packed.namelist()[0])
        except (zipfile.BadZipFile, IndexError, RuntimeError, NotImplementedError) as exc:
            raise FeedError("the file is damaged") from exc
    return file


def read_rows(file) -> Iterator[dict[str, Any]]:
    """Each product in an opened feed file, as {column in small letters: value}. FeedError when it is not a product file."""
    source = _Lines(_open(file))
    lines = iter(source)
    first = next((line for line in lines if line.strip()), "").lstrip("\ufeff")
    if first.lstrip()[:1] in ("{", "["):  # an array may well be one line
        yield from _json_rows(first, lines)
        return
    if len(first) > MAX_LINE:
        raise FeedError("too big to read")
    source.longest = MAX_LINE
    if first.lstrip()[:1] == "<" or not first.strip():
        raise FeedError("not a product file (is it set to CSV or JSON?)")
    delimiter = max(",|;\t", key=first.count)
    try:
        columns = [c.strip().lower().replace(" ", "_") for c in next(csv.reader([first], delimiter=delimiter), [])]
    except csv.Error as exc:
        raise FeedError("its first line cannot be read") from exc
    if not set(columns) & set(_TITLE) or not set(columns) & set(_PRICE):
        raise FeedError("no product name or price column in it")
    rows = csv.reader(lines, delimiter=delimiter)
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except csv.Error:  # one broken line is not the end of the file
            continue
        if len(row) == len(columns):
            yield dict(zip(columns, row))


def _json_rows(first: str, lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    def small(row: Any) -> dict[str, Any] | None:
        return {str(k).lower(): v for k, v in row.items()} if isinstance(row, dict) else None

    def one(line: str) -> dict[str, Any] | None:
        try:
            return small(json.loads(line.strip().rstrip(",")))
        except (ValueError, RecursionError):
            return None

    row = one(first)
    if row is not None and _first(row, _TITLE) and _first(row, _PRICE):  # one product on each line
        yield row
        yield from (r for line in lines if (r := one(line)) is not None)
        return
    text = io.StringIO()
    size = text.write(first)
    for line in lines:
        size += text.write(line)
        if size > MAX_JSON_BYTES:
            raise FeedError("too big for one JSON array: ask for CSV")
    try:
        data = json.loads(text.getvalue())
    except (ValueError, RecursionError) as exc:
        raise FeedError("not valid JSON") from exc
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    yield from (r for item in data if (r := small(item)) is not None)


# ---- one product ---------------------------------------------------------------------------------------------------
def _first(row: dict[str, Any], names: tuple[str, ...]) -> str:
    for name in names:
        value = row.get(name)
        if value not in (None, "") and not isinstance(value, (dict, list)) and (text := str(value).strip()):
            return text
    return ""


def _price(row: dict[str, Any], names: tuple[str, ...]) -> tuple[float | None, str]:
    """The first of these columns with a price in it, and how it was written. "0.00" is no price."""
    for name in names:
        if (value := _money(text := _first(row, (name,)))) is not None:
            return value, text
    return None, ""


def _is_out(text: str) -> bool:
    """"0", "0.0", "no", "out-of-stock", "Temporarily out of stock", "https://schema.org/OutOfStock"."""
    said = re.sub(r"[^a-z0-9.]", "", text.lower().rsplit("/", 1)[-1])
    return said in _NOT_IN_STOCK or "outofstock" in said or bool(re.fullmatch(r"0+(?:\.0*)?", said))


def _money(text: str) -> float | None:
    m = _MONEY_RE.search(_DECIMAL_COMMA_RE.sub(".", text))
    value = float(m[1].replace(",", "")) if m else 0.0
    return round(value, 2) if 0 < value < 100_000 else None


def _own_page(link: str) -> str:
    """The product's page at the shop, without the network's tracking. "" when the link only leads through the network."""
    link = unwrap_affiliate(html.unescape(link))
    parts = split_url(link)
    host = host_of(link)
    if parts.scheme not in ("http", "https") or not public_name(host) or len(link) > 1500 or len(parts.path) < 2 \
            or re.search(r"(?:^|\.)(?:awin1|awin|zenaps|linksynergy|webgains|tradedoubler|dwin1|prf\.hn|anrdoezrs|jdoqocy|tkqlhce|dpbolvw|kqzyfj)\b", host):
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_RE.match(k)]
    return parts._replace(scheme="https", netloc=host, query=urlencode(query), fragment="").geturl()


def read_product(row: dict[str, Any]) -> dict[str, Any] | str:
    """A product as the shop watchers keep them, plus its shop; or in a few words why it does not count."""
    (price, price_text), (sale, _) = _price(row, _PRICE), _price(row, _SALE)
    was, _ = _price(row, _WAS)
    if sale and price and sale < price:
        price, was = sale, max(was or 0, price)
    if not price:
        return "no price"
    if not MIN_PRICE_GBP <= price <= MAX_PRICE_GBP:
        return "too cheap or too dear"
    currency = _first(row, ("currency", "currency_code")).upper()
    if (currency and currency not in _POUNDS) or _FOREIGN_RE.search(price_text.upper()):
        return "not in pounds"
    title, kind = " ".join(html.unescape(_first(row, _TITLE)).replace("’", "'").split())[:250], html.unescape(_first(row, _TYPE))
    condition = _first(row, ("condition", "product_condition")).lower()
    if (condition and condition not in ("new", "brand new")) or is_second_hand(title) or _USED_RE.search(title) or _USED_RE.search(kind):
        return "not new"
    url = _own_page(_first(row, _LINK))
    if not title or not url:
        return "no shop link (add the merchant_deep_link column)" if title else "no name"
    image = _first(row, _IMAGE)
    return {"id": page_key(url), "title": title, "url": url, "price": price, "was": was if was and price < was < price * 20 else None,
            "available": not _is_out(_first(row, _STOCK)),  # the first of them that is filled in: a "stock_quantity" of 0 may mean "not told"
            "cart": "", "mixed": False, "image": image if is_safe_public_url(image) else "", "type": kind, "published": "",
            "shop": known_shop(url) or host_of(url).removeprefix("www.")}


@dataclass
class Find:
    points: int
    payload: IngestPayload
    price: float
    since: float
    tries: int = 0
    claimed: bool = False  # it was handed on before without getting its search
    feed: str = ""  # which feed it came from: only that one can say that it is gone


@dataclass
class Reading:
    """What came of one feed."""

    products: list[dict[str, Any]] = field(default_factory=list)
    rows: int = 0
    left_out: Counter = field(default_factory=Counter)
    shops: Counter = field(default_factory=Counter)
    named: set[bytes] = field(default_factory=set)  # every product in stock, kept or not: what is not among them next time is new
    sold_out: set[bytes] = field(default_factory=set)


class MerchantFeeds:
    def __init__(self, settings, session_factory, handle, history, guard, watchlist=None, known_which=None, forget=lambda payload: None,
                 http_client: httpx.AsyncClient | None = None) -> None:
        self.settings, self.session_factory, self.handle, self.history = settings, session_factory, handle, history
        self.guard, self.watchlist, self.http_client, self.forget = guard, watchlist, http_client, forget
        self.known_which = known_which or (lambda texts: [False] * len(texts))
        self.stats: Counter = Counter()
        self.feeds: dict[str, dict[str, Any]] = {}  # feed id -> when it is due, its validators and what was in it
        self.prices: dict[str, dict[str, float]] = {}  # feed id -> product page -> the price last time
        self.aimed: dict[str, list[str]] = {}  # feed id -> the products that were at somebody's target price last time
        self.refused: dict[str, dict[str, dict[str, Any]]] = {}  # feed id -> product -> {"product", "users" for whom it was too dear to hold} (Watchlist.not_wanted)
        self.page_prices = None  # services/page_price.py: what a page on the feed or of an alert asks now (set in main.py)
        self.weekly_wants = lambda: 0  # searches an hour the weekly check still needs (set in main.py)
        self.waiting: dict[str, Find] = {}  # product page -> a find, until the search guard has room
        self.out: dict[str, tuple[str, Find, float]] = {}  # page key -> (product page, what was handed on, when)
        self._task: asyncio.Task | None = None
        self.path = Path(settings.version_file_path).with_name("merchant_feeds.json")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.feeds, self.prices, self.aimed = dict(data["feeds"]), dict(data["prices"]), dict(data["aimed"])
            self.refused = {feed: {k: each for k, each in kept.items() if isinstance(each, dict)} for feed, kept in (data.get("refused") or {}).items()}
            self.waiting = {u: Find(**{**w, "payload": IngestPayload.model_validate(w["payload"])}) for u, w in data["waiting"].items()}
        except FileNotFoundError:
            pass
        except Exception as exc:  # a damaged file only means starting afresh
            logger.warning("Could not read what the merchant feeds held: %s", exc.__class__.__name__)

    def _save(self) -> None:
        unfinished = {url: find for url, find, _ in self.out.values()}
        data = {"feeds": self.feeds, "prices": self.prices, "aimed": self.aimed, "refused": self.refused,
                "waiting": {u: {**vars(f), "claimed": f.claimed or u in unfinished, "payload": f.payload.model_dump(mode="json")}
                            for u, f in {**unfinished, **self.waiting}.items()}}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_suffix(".new")
            fresh.write_text(json.dumps(data), encoding="utf-8")
            fresh.replace(self.path)
        except OSError as exc:
            logger.warning("Could not save the merchant feeds' state: %s", exc)

    def _named_path(self, name: str) -> Path:
        return self.path.with_name(f"merchant_feed_{name}.seen")

    def _named_before(self, name: str) -> set[bytes]:
        """Every product the feed had in stock last time, as six letters each: a file may name 100,000."""
        try:
            data = self._named_path(name).read_bytes()
        except OSError:
            return set()
        return {data[i:i + 6] for i in range(0, len(data) - 5, 6)}

    def on(self) -> bool:
        return bool(self.settings.affiliate_feeds_enabled and self.settings.affiliate_feed_urls)

    # ---- reading ---------------------------------------------------------------------------------------------
    async def _download(self, url: str, file, state: dict[str, Any]) -> bool:
        """The feed into ``file``. False when it has not changed since the last time."""
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        elif state.get("modified"):
            headers["If-Modified-Since"] = state["modified"]
        limit, size = self.settings.affiliate_feed_max_mb * 1_000_000, 0
        client = self.http_client or safe_client(120.0)
        try:
            async with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code == 304:
                    return False
                if resp.status_code in (401, 403, 429):
                    state["due"] = time.time() + REFUSED_SECONDS
                if resp.status_code != 200:
                    raise FeedError(f"answered {resp.status_code}" + (": check the address and its key" if resp.status_code in (400, 401, 403, 404) else ""))
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise FeedError(f"bigger than {self.settings.affiliate_feed_max_mb} MB: choose fewer categories")
                    await asyncio.to_thread(file.write, chunk)
                state["new_etag"], state["new_modified"] = resp.headers.get("etag", "")[:200], resp.headers.get("last-modified", "")[:60]
        except httpx.HTTPError as exc:  # its own words may hold the address
            raise FeedError(f"could not be fetched ({exc.__class__.__name__})") from None
        finally:
            if self.http_client is None:
                await client.aclose()
        file.seek(0)
        return True

    def _known_products(self) -> set[str]:
        """The keys of everything other shops have been seen to sell in the last weeks."""
        with self.session_factory() as db:
            return {key for key in db.execute(select(PricePoint.product_key).where(PricePoint.product_key != "").distinct()).scalars()}

    def _sift(self, file) -> Reading:
        """The products of a feed worth keeping. Runs in a thread, with pauses so that the website stays quick."""
        out, known, done = Reading(), self._known_products(), time.monotonic()
        asked: dict[bytes, float] = {}  # page -> its price in the first row about it
        cheapest: dict[bytes, float] = {}  # page -> the lowest price in stock
        several: set[bytes] = set()  # pages with rows at different prices: 128 GB and 256 GB, one of them perhaps sold out
        pages: dict[bytes, dict[str, Any]] = {}
        for row in read_rows(file):
            out.rows += 1
            if out.rows > MAX_ROWS or len(out.products) >= MAX_KEPT:
                out.left_out["over the limit"] += 1
                break
            if time.monotonic() - done > 0.05:
                time.sleep(0.02)
                done = time.monotonic()
            product = read_product(row)
            if isinstance(product, str):
                out.left_out[product] += 1
                continue
            page = _short(product["id"])
            if asked.setdefault(page, product["price"]) != product["price"]:
                several.add(page)
            if not product["available"]:
                out.left_out["out of stock"] += 1
                out.sold_out.add(page)
                continue
            if product["price"] >= cheapest.get(page, 1e9):
                continue  # sizes and colours of one page: the cheapest one in stock counts
            cheapest[page] = product["price"]
            new = page not in out.named
            out.named.add(page)
            if why := self._left_out(product, known):
                out.left_out[why] += new
                continue
            if page in pages:
                pages[page].update(product)
                continue
            pages[page] = product
            out.products.append(product)
            out.shops[product["shop"]] += 1
        for page in several & pages.keys():
            pages[page]["mixed"] = True
        out.sold_out -= out.named  # another size is still there
        return out

    def _left_out(self, product: dict[str, Any], known: set[str]) -> str:
        """Why this product is of no use to us, or "". A watched one only has to be brand-new and no shoes or tickets."""
        title, url, price = product["title"], product["url"], product["price"]
        why = why_skip(product, TOYS)
        if why in _NEVER or is_excluded_category(f"Title: {title}\n{product['type']}", [url]):
            return why or "shoes or tickets"
        product["wanted"] = self.watchlist is not None and self.watchlist.could_want(title, url, price)
        product["aimed"] = product["wanted"] and self.watchlist.could_want(title, url, price, only_targets=True)
        if why or product["wanted"]:
            return "" if product["wanted"] else why
        marked_down = product["was"] and price <= product["was"] * MARKED_DOWN
        if marked_down or names_lego_set(title) or is_hype(title) or product_key(title, url) in known:
            return ""
        return "nothing to compare it with"

    async def poll(self, url: str) -> bool:
        """Read one feed. True when there was something new in it."""
        name = feed_id(url)
        state = self.feeds.setdefault(name, {})
        state.update(due=time.time() + max(self.settings.affiliate_feed_hours, 1) * 3600, at=time.time(), error="")
        try:
            with tempfile.TemporaryFile() as file:
                if not await self._download(url, file, state):
                    self.stats["unchanged"] += 1
                    if again := self.refused.get(name):  # the shop's list is the same, but eBay's price may not be
                        self.refused[name] = await self._watched(name, [each["product"] for each in again.values()], self.prices.get(name, {}), set())
                    return False
                reading = await asyncio.to_thread(self._sift, file)
        except FeedError as exc:
            state["error"] = str(exc)
            self.stats["failed"] += 1
            logger.warning("Merchant feed %s: %s", name, exc)
            return False
        finally:
            etag, modified = state.pop("new_etag", None), state.pop("new_modified", None)
        state.update(etag=etag or "", modified=modified or "", rows=reading.rows, kept=len(reading.products),
                     shops=dict(reading.shops.most_common(5)), left_out=dict(reading.left_out.most_common(5)))
        self.stats["read"] += 1
        await self._take_in(name, reading)
        return True

    async def _take_in(self, name: str, reading: Reading) -> None:
        products, before, state = reading.products, self.prices.get(name, {}), self.feeds[name]
        named_before = await asyncio.to_thread(self._named_before, name)
        # An empty or cut file says nothing about what is new next time, nor about what is gone now
        shrunk = len(reading.named) < len(named_before) * SHRUNK
        state["shrunk"] = state.get("shrunk", 0) + 1 if shrunk else 0
        partial = shrunk and state["shrunk"] < SHRUNK_READS
        by_shop: dict[str, list[dict[str, Any]]] = {}
        for p in products:
            by_shop.setdefault(p["shop"], []).append(p)
        now_at = {p["url"]: p["price"] for p in products}
        for url in [u for u, f in self.waiting.items() if f.feed == name and (u in now_at or not partial or _short(page_key(u)) in reading.sold_out)]:
            if url not in now_at or now_at[url] > self.waiting[url].price + 0.01:
                del self.waiting[url]  # sold out, gone or dearer since
        for shop, mine in by_shop.items():
            for i in range(0, len(mine), AT_A_TIME):
                part = mine[i:i + AT_A_TIME]
                signals, usual = await asyncio.to_thread(self.history.observe_shop, shop, part)
                await self._found(name, shop, [p for p in part if p["url"] in signals], signals, usual)
        if self.page_prices is not None:
            await asyncio.to_thread(lambda: [self.page_prices.note(p["url"], p["title"], p["price"]) for p in products if p["price"] != before.get(p["id"], p["price"])])
        self.refused[name] = await self._watched(name, products, before, named_before)
        self.prices[name] = {**(before if partial else {}), **{p["id"]: p["price"] for p in products}}
        self.aimed[name] = [p["id"] for p in products if p["aimed"]]
        named = reading.named | named_before if partial else reading.named
        try:
            await asyncio.to_thread(self._named_path(name).write_bytes, b"".join(sorted(named)))
        except OSError as exc:
            logger.warning("Could not save what merchant feed %s held: %s", name, exc.__class__.__name__)

    async def _found(self, name: str, shop: str, products: list[dict[str, Any]], signals: dict, usual: dict[str, float]) -> None:
        finds = []
        for p in products:
            signal = signals[p["url"]]
            points = 0 if why_skip(p, TOYS) else score(p, TOYS, "", usual=usual.get(p["url"]), off_pct=signal.pct)
            if points:
                payload = shop_payload(shop, "price-drop", title=p["title"], url=p["url"], price=p["price"], was=p["was"], image=p["image"],
                                       note=f"{signal.text} (from the shop's own product feed)", channel=shop_channel(MERCHANT_FEEDS, "price-drop"))
                finds.append((p, Find(points, payload, p["price"], time.time(), feed=name)))
        self.stats["finds"] += len(finds)
        known = await asyncio.to_thread(self.known_which, [f"[Embed 1]\nTitle: {p['title']}\nURL: {p['url']}\nPrice: £{p['price']:.2f}" for p, _ in finds])
        for (p, find), is_known in zip(finds, known):
            if is_known:
                await self._hand_on(find)  # priced already: it needs no search
            else:
                self.waiting[p["url"]] = find

    async def _watched(self, name: str, products: list[dict[str, Any]], before: dict[str, float], named_before: set[bytes]) -> dict[str, dict[str, Any]]:
        """New and cheaper products against the watchlists. In a feed read for the first time everything is new, so then only
        entries with a target price count, as for a product that was there all along when the entry was added: "tell me about
        anything LEGO" must not set off 300 alerts. Several from one shop are one message. What was too dear to hold is asked about
        again each time, for the user it was too dear for only: eBay may pay more by then. Returns those, for ``refused``."""
        refused, whose = {}, {}
        if self.watchlist is None or not getattr(self.settings, "watchlist_enabled", True):
            return refused
        aimed_before, by_shop, again = set(self.aimed.get(name, ())), {}, self.refused.get(name) or {}
        for p in products:
            if not p["wanted"]:
                continue
            news = bool(named_before) and _short(p["id"]) not in named_before or p["price"] < before.get(p["id"], 0) * CHANGED
            fresh, waiting = news or p["aimed"] and p["id"] not in aimed_before, set((again.get(p["id"]) or {}).get("users", ()))
            if not fresh and not (p["aimed"] and waiting):
                continue
            text = f"[Embed 1]\nTitle: {p['title']}\nURL: {p['url']}\nPrice: £{p['price']:.2f}\n" + (f"Was: £{p['was']:.2f}\n" if p["was"] else "") + f"Retailer: {p['shop']}"
            hits = self.watchlist.check(text, [p["url"]], shop_channel(MERCHANT_FEEDS, "price-drop"), only_targets=not news,
                                         not_for=() if fresh else self.watchlist.users() - waiting)
            by_shop.setdefault(p["shop"], []).extend(hits)
            whose.update((id(hit), p) for hit in hits)
            await asyncio.sleep(0)
        for shop, hits in by_shop.items():
            self.stats["watchlist_hit"] += len(hits)
            for hit in await self.watchlist.send_all(hits, shop):
                p = whose[id(hit)]
                refused.setdefault(p["id"], {"product": {k: p[k] for k in ("id", "title", "url", "price", "was", "shop", "wanted", "aimed")}, "users": []})["users"].append(hit.user_id)
        return refused

    # ---- finds, on to the paid check -------------------------------------------------------------------------
    async def _hand_on(self, find: Find) -> str:
        try:
            if find.claimed:
                self.forget(find.payload)
            result = await self.handle(find.payload)
        except Exception as exc:
            logger.debug("A merchant feed find failed: %s", exc)
            return "failed"
        self.stats[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
        return "queued" if result.get("status") == "queued" else "ignored"

    async def send_waiting(self) -> int:
        """Hand on the best finds, as many as the search guard has room for now. Returns how many."""
        now, channel, sent = time.time(), shop_channel(MERCHANT_FEEDS, "price-drop"), 0
        self.out = {k: v for k, v in self.out.items() if now - v[2] < IN_FLIGHT_SECONDS}
        best = sorted(((u, f) for u, f in self.waiting.items() if now - f.since < WAIT_SECONDS), key=lambda uf: -uf[1].points)[:MAX_WAITING]
        self.waiting = dict(best)
        room = self.guard.room_for_feeds(channel, self.weekly_wants()) - len(self.out) if best else 0
        lanes = self.guard.lanes_of(find.payload for _, find, _ in self.out.values()) if room > 0 else None
        for url, find in best:
            if room <= 0:
                break
            if self.guard.has_to_wait(channel, find.payload.embeds[0].title, find.payload.embeds[0].url, lanes):
                continue  # its lane has had its searches for now: sent on, it would be refused and lose one of its goes
            room -= 1
            lanes += self.guard.lanes_of([find.payload])
            del self.waiting[url]
            self.out[page_key(url)] = (url, find, now)  # first: it may be refused at once
            outcome = await self._hand_on(find)
            if outcome == "failed":
                self.put_back([url])
            elif outcome == "ignored":
                self.finished([url])
            else:
                sent += 1
        return sent

    def put_back(self, urls: list[str]) -> bool:
        """The search for this find was refused or failed: it waits for its turn again."""
        for link in urls:
            url, find, _ = self.out.pop(page_key(link), ("", None, 0.0))
            if find is not None and find.tries + 1 < MAX_TRIES:
                find.tries, find.claimed = find.tries + 1, True
                self.waiting.setdefault(url, find)
                return True
        return False

    def finished(self, urls: list[str]) -> None:
        for link in urls:
            self.out.pop(page_key(link), None)

    # ---- running ---------------------------------------------------------------------------------------------
    async def run_once(self) -> None:
        if not self.on():
            return
        urls = feed_urls(self.settings.affiliate_feed_urls)
        ids = {feed_id(u) for u in urls}
        self.feeds = {k: v for k, v in self.feeds.items() if k in ids}
        self.prices, self.aimed, self.refused = ({k: v for k, v in kept.items() if k in ids} for kept in (self.prices, self.aimed, self.refused))
        for old in self.path.parent.glob("merchant_feed_*.seen"):
            if old.stem.removeprefix("merchant_feed_") not in ids:
                old.unlink(missing_ok=True)
        for url in urls:
            if self.feeds.get(feed_id(url), {}).get("due", 0) <= time.time():
                try:
                    await self.poll(url)
                except Exception as exc:  # its words may hold the address. The other feeds still get their turn
                    self.feeds[feed_id(url)]["error"] = f"could not be read ({exc.__class__.__name__})"
                    self.stats["failed"] += 1
                    logger.warning("Merchant feed %s could not be read: %s", feed_id(url), exc.__class__.__name__)
        await self.send_waiting()
        await asyncio.to_thread(self._save)

    async def _loop(self) -> None:
        await asyncio.sleep(300)  # let the app settle after a restart
        while True:
            try:
                await self.run_once()
            except Exception as exc:
                logger.warning("Reading the merchant feeds failed: %s", exc.__class__.__name__)
            await asyncio.sleep(600)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="merchant-feeds")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def status(self) -> dict[str, Any]:
        """For /health: counts, shops and errors. Never an address."""
        def when(stamp) -> str:
            return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="minutes") if stamp else ""

        return {"enabled": self.on(), "addresses": len(feed_urls(self.settings.affiliate_feed_urls)), "waiting_for_a_search": len(self.waiting), **dict(self.stats),
                "feeds": [{"read_at": when(f.get("at")), "next": when(f.get("due")), **{k: f[k] for k in ("rows", "kept", "shops", "left_out", "error") if f.get(k)}}
                          for f in self.feeds.values()]}
