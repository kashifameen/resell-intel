"""Shop watchers: new products and restocks straight from a shop's own public product list, with no AI.

Two adapters, each one polite request an hour with an honest User-Agent:

* ``ShopifyProducts`` reads a Shopify shop's public ``/products.json`` (newest first). A product we have not seen,
  one that comes back in stock, or one whose price drops is turned into the same shape as a Discord monitor post
  and goes through the normal pipeline, but only when it is a product already on the feed or the release radar
  (so it lands as a restock or an "Also at" shop). Anything else is checked against the watchlist and dropped:
  raw catalogue changes never reach the feed.
* ``SitemapTail`` reads the last page of a shop's product sitemap. A sitemap has no prices, so a new page there is
  only checked against the watchlist.

A shop that answers 401, 403 or 429 is refusing automated readers: the watcher stops asking it for a day and says
so on /health. Nothing here tries to get around a block.
"""

from __future__ import annotations

import asyncio
import logging
import re
import zlib
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from app.config import Settings
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload

logger = logging.getLogger("resell-intel.shop-watch")

USER_AGENT = "resell-intel-shop-watch/1.0 (+personal stock tracker; one request per shop per hour)"
MAX_BYTES = 3_000_000
REFUSED_STATUSES = (401, 403, 429)
REFUSED_PAUSE_SECONDS = 24 * 3600
PRICE_DROP_RATIO = 0.85  # a tracked product now at 85% of its last price or less is posted again
_SKIP_TYPES = re.compile(r"\b(?:event|ticket|single|singles|gift\s*card|digital)\b", re.IGNORECASE)


def shop_payload(shop: str, kind: str, *, title: str, url: str, price: float | None, was: float | None = None,
                 image: str = "", note: str = "") -> IngestPayload:
    fields = []
    if price:
        fields.append(EmbedFieldPayload(name="Price", value=f"£{price:.2f}"))
    if was and price and was > price:
        fields.append(EmbedFieldPayload(name="Old Price", value=f"£{was:.2f}"))
    fields.append(EmbedFieldPayload(name="Retailer", value=shop))
    slug = re.sub(r"[^a-z0-9]+", "-", shop.lower()).strip("-")
    return IngestPayload(
        guild_name="Shop watchers", channel_name=f"shop-{slug}-{kind}", category_name="SHOP WATCHERS",
        channel_id=str(zlib.crc32(f"shop:{slug}:{kind}".encode())),
        message_id=str(zlib.crc32(f"{url}:{kind}:{price}:{datetime.now(timezone.utc):%Y%m%d%H}".encode())),
        embeds=[EmbedPayload(title=title[:250], url=url, description=note[:300], image_url=image[:500], fields=fields)],
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


def parse_shopify_products(data: Any, base_url: str) -> list[dict[str, Any]]:
    """[{id, title, url, price, was, available, image, type}] from a Shopify /products.json body."""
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

        in_stock = [v for v in variants if v.get("available")]
        pick = min(in_stock or variants, key=lambda v: money(v.get("price")) or 1e9)
        images = p.get("images") or []
        out.append({
            "id": str(p.get("id") or p["handle"]), "title": str(p["title"])[:250],
            "url": f"{base_url.rstrip('/')}/products/{p['handle']}", "price": money(pick.get("price")),
            "was": money(pick.get("compare_at_price")), "available": bool(in_stock),
            "image": str((images[0] or {}).get("src") or "") if images else "",
            "type": f"{p.get('product_type') or ''} {' '.join(p.get('tags') or []) if isinstance(p.get('tags'), list) else ''}",
        })
    return out


class ShopifyProducts:
    def __init__(self, name: str, base_url: str, setting: str) -> None:
        self.name, self.base_url, self.setting = name, base_url, setting
        self.url = f"{base_url.rstrip('/')}/products.json?limit=250"
        self.state: OrderedDict[str, tuple[bool, float | None]] = OrderedDict()  # id -> (available, price)
        self.seeded = False

    def events(self, body: bytes | str) -> list[IngestPayload]:
        import json

        try:
            products = parse_shopify_products(json.loads(body), self.base_url)
        except ValueError:
            return []
        out: list[IngestPayload] = []
        for p in products:
            before = self.state.get(p["id"])
            self.state[p["id"]] = (p["available"], p["price"])
            self.state.move_to_end(p["id"])
            if not self.seeded or not p["available"] or not p["price"] or _SKIP_TYPES.search(p["type"]):
                continue  # the first read only learns what is there; sold out or unpriced has nothing to buy
            kind = ""
            if before is None:
                kind = "new"
            elif not before[0]:
                kind = "restock"
            elif before[1] and p["price"] <= before[1] * PRICE_DROP_RATIO:
                kind = "price-drop"
            if kind:
                note = {"new": "New on the shop", "restock": "Back in stock",
                        "price-drop": f"Price down from £{before[1]:.2f}" if before and before[1] else ""}[kind]
                was = p["was"] or (before[1] if kind == "price-drop" and before else None)
                out.append(shop_payload(self.name, kind, title=p["title"], url=p["url"], price=p["price"], was=was,
                                        image=p["image"], note=note))
        while len(self.state) > 5000:
            self.state.popitem(last=False)
        if products:
            self.seeded = True
        return out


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


class ShopWatch:
    def __init__(self, settings: Settings, handle, watchlist=None, http_client: httpx.AsyncClient | None = None,
                 known=None) -> None:
        self.settings = settings
        self.known = known  # (text) -> bool: already on the feed or the release radar
        self.handle = handle  # async (IngestPayload) -> dict
        self.watchlist = watchlist
        self.http_client = http_client
        self.shopify = [ShopifyProducts("Total Cards", "https://totalcards.net", "shop_watch_totalcards")]
        self.sitemaps = [SitemapTail("Magic Madhouse", "https://magicmadhouse.co.uk/xmlsitemap.php", "shop_watch_magicmadhouse")]
        self.stats: Counter = Counter()
        self.refused_until: dict[str, float] = {}
        self.last_run: str | None = None
        self._task: asyncio.Task | None = None

    def _on(self, adapter) -> bool:
        if not bool(getattr(self.settings, adapter.setting, False)):
            return False
        return asyncio.get_running_loop().time() >= self.refused_until.get(adapter.name, 0.0)

    async def _get(self, client: httpx.AsyncClient, adapter, url: str) -> str:
        resp = await client.get(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml, text/xml"},
                                follow_redirects=True)
        if resp.status_code in REFUSED_STATUSES:
            self.refused_until[adapter.name] = asyncio.get_running_loop().time() + REFUSED_PAUSE_SECONDS
            self.stats[f"{adapter.name}: refused (HTTP {resp.status_code}), left alone for a day"] += 1
            return ""
        if resp.status_code != 200:
            self.stats[f"{adapter.name}: http_{resp.status_code}"] += 1
            return ""
        return resp.text[:MAX_BYTES]

    async def poll(self) -> dict[str, int]:
        counts: Counter = Counter()
        client = self.http_client or httpx.AsyncClient(timeout=25.0)
        try:
            for shop in self.shopify:
                if not self._on(shop):
                    continue
                try:
                    body = await self._get(client, shop, shop.url)
                except httpx.HTTPError as exc:
                    counts[f"{shop.name}: {exc.__class__.__name__}"] += 1
                    continue
                if not body:
                    continue
                counts[f"{shop.name}: read"] += 1
                for payload in shop.events(body):
                    embed = payload.embeds[0]
                    kind = payload.channel_name.rsplit("-", 1)[-1]
                    text = f"[Embed 1]\nTitle: {embed.title}\nURL: {embed.url}\n" + "\n".join(f"{f.name}: {f.value}" for f in embed.fields)
                    if self.known is not None and not self.known(text):
                        # not something we already track: no raw catalogue changes on the feed, watchlist only
                        counts[f"{shop.name}: not tracked, watchlist only"] += 1
                        await self._watch_text(text, embed.url, payload.channel_name, counts)
                        continue
                    try:
                        result = await self.handle(payload)
                    except Exception as exc:
                        counts["handle_failed"] += 1
                        logger.debug("Shop watch item failed: %s", exc)
                        continue
                    counts[f"{shop.name}: {payload.channel_name.rsplit('-', 1)[-1]}"] += 1
                    counts[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
            for site in self.sitemaps:
                if not self._on(site):
                    continue
                try:
                    index = await self._get(client, site, site.url)
                    page_url = site.last_page(index) if index else ""
                    if not page_url:
                        continue
                    await asyncio.sleep(2.0 if self.http_client is None else 0)
                    page = await self._get(client, site, page_url)
                except httpx.HTTPError as exc:
                    counts[f"{site.name}: {exc.__class__.__name__}"] += 1
                    continue
                if not page:
                    continue
                counts[f"{site.name}: read"] += 1
                for url in site.new_pages(page):
                    counts[f"{site.name}: new page"] += 1
                    await self._watch_only(site.name, url, counts)
        finally:
            if self.http_client is None:
                await client.aclose()
        self.stats.update(counts)
        self.last_run = datetime.now(timezone.utc).isoformat()
        if counts:
            logger.info("Shop watch: %s", dict(counts))
        return dict(counts)

    async def _watch_only(self, shop: str, url: str, counts: Counter) -> None:
        text = f"[Embed 1]\nTitle: {slug_title(url)}\nURL: {url}\nRetailer: {shop}\nNew product page"
        await self._watch_text(text, url, f"shop-{shop.lower().replace(' ', '-')}-new-page", counts)

    async def _watch_text(self, text: str, url: str, channel: str, counts: Counter) -> None:
        if self.watchlist is None or not getattr(self.settings, "watchlist_enabled", True):
            return
        for hit in self.watchlist.check(text, [url], channel):
            counts["watchlist_hit"] += 1
            if self.watchlist.notify is not None:
                await self.watchlist.notify(hit)

    async def _loop(self) -> None:
        await asyncio.sleep(150)
        while True:
            try:
                await self.poll()
            except Exception as exc:
                logger.warning("Shop watch run failed: %s", exc)
            await asyncio.sleep(max(self.settings.shop_watch_interval_minutes, 30) * 60)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="shop-watch")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"last_run": self.last_run,
                "shops": {a.name: bool(getattr(self.settings, a.setting, False)) for a in [*self.shopify, *self.sitemaps]},
                **dict(self.stats)}
