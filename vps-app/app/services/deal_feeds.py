"""Free deal source: HotUKDeals' public RSS feeds (trending plus product tags), read on the VPS with no AI.

Each new item is turned into the same shape as a Discord monitor post (Title / URL / Price / Old Price) and goes
through the normal pipeline: the no-margin filter, product memory (winners and radar products alert at once), then
the free eBay screen. Nothing here calls an AI model. The trending feed is read every 15 minutes (hot deals sell out fast); every
other feed once an hour, with an honest User-Agent, and only the public feeds the site publishes for feed readers. A tag the site
does not have (404) is left alone for a day.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import zlib
from collections import Counter, OrderedDict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from app.config import Settings
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.checkout import voucher_codes

logger = logging.getLogger("resell-intel.deal-feeds")

FEED_URL = "https://www.hotukdeals.com/rss/tag/{tag}"
TRENDING_URL = "https://www.hotukdeals.com/rss/trending"  # the deals the site's own users are voting up right now
TRENDING = "trending"
_HEAT_RE = re.compile(r"^\s*-?\d+°\s*-\s*")  # trending titles start with the vote score, e.g. "120° - "
USER_AGENT = "deal-feed-reader/1.0 (+personal deal tracker; trending every 15 min, other feeds hourly)"
MAX_FEED_BYTES = 2_000_000
NOT_FOUND_HOURS = 24  # a tag that answered 404 is not asked for again until then
FIRST_RUN_HOURS = 6  # on start, only posts from the last few hours (older ones are usually expired)
_TAG_RE = re.compile(r"^[a-z0-9-]{2,40}$")
_PRICE_RE = re.compile(r"£\s*(\d[\d,]*(?:\.\d{1,2})?)")
_THRESHOLD_RE = re.compile(r"(?<!pre-)(?<!pre )\b(?:spend|orders?|purchases?)\s+(?:over\s+|above\s+|of\s+)?£\s*\d[\d,]*(?:\.\d+)?\+?|£\s*\d[\d,]*(?:\.\d+)?\+?\s+(?:min(?:imum)?\s+)?spend\b(?!\s+(?:£|over\b|at\s+least\b|of\b))", re.IGNORECASE)  # "Free delivery with £15 spend"
_WAS_RE = re.compile(r"(?:\bwas|\bRRP|reduced\s+from|down\s+from|instead\s+of|normally|usually)\s*:?\s*£\s*(\d[\d,]*(?:\.\d{1,2})?)",
                     re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text: str) -> list[dict[str, Any]]:
    """[{guid, title, link, merchant, price, was_price, description, image, published}] from a HotUKDeals feed."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []
    out = []
    for item in root.iter("item"):
        row: dict[str, Any] = {"guid": "", "title": "", "link": "", "merchant": "", "price": None, "was_price": None,
                               "description": "", "image": "", "published": None}
        for child in item:
            name, text = _local(child.tag), (child.text or "").strip()
            if name == "title":
                row["title"] = _HEAT_RE.sub("", html.unescape(text))[:300]
            elif name == "link":
                row["link"] = text.split("?")[0][:500]
            elif name == "guid":
                row["guid"] = text[:300]
            elif name == "merchant":
                row["merchant"] = (child.get("name") or "")[:120]
                m = _PRICE_RE.search(child.get("price") or "")
                row["price"] = float(m.group(1).replace(",", "")) if m else None
            elif name == "description":
                words = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", text)).split())
                row["description"], row["codes"] = words[:600], voucher_codes(words)  # the code often stands further down
            elif name == "content" and not row["image"]:
                row["image"] = (child.get("url") or "")[:500]
            elif name == "pubDate":
                try:
                    row["published"] = parsedate_to_datetime(text)
                except (TypeError, ValueError):
                    pass
        if not row["price"]:
            m = next(filter(None, (_PRICE_RE.search(_THRESHOLD_RE.sub(" ", row[part])) for part in ("description", "title"))), None)
            row["price"] = float(m.group(1).replace(",", "")) if m else None
        was = _WAS_RE.search(row["description"]) or _WAS_RE.search(row["title"])
        if was and row["price"]:
            value = float(was.group(1).replace(",", ""))
            row["was_price"] = value if value > row["price"] else None
        row["guid"] = row["guid"] or row["link"]
        if row["guid"] and row["title"] and row["link"].startswith("https://"):
            out.append(row)
    return out


def to_payload(row: dict[str, Any], tag: str) -> IngestPayload:
    fields = []
    if row["price"]:
        fields.append(EmbedFieldPayload(name="Price", value=f"£{row['price']:.2f}"))
    if row["was_price"]:
        fields.append(EmbedFieldPayload(name="Old Price", value=f"£{row['was_price']:.2f}"))
    if row["merchant"]:
        fields.append(EmbedFieldPayload(name="Retailer", value=row["merchant"]))
    if codes := [c for c in row.get("codes") or [] if c not in f"{row['title']} {row['description']}"]:
        fields.append(EmbedFieldPayload(name="Voucher code", value=codes[0]))
    return IngestPayload(
        guild_name="HotUKDeals", channel_name=f"hotukdeals-{tag}-deals", category_name="HOTUKDEALS FEEDS",
        channel_id=str(zlib.crc32(f"hukd:{tag}".encode())), message_id=str(zlib.crc32(row["guid"].encode())),
        embeds=[EmbedPayload(title=row["title"], url=row["link"], description=row["description"],
                             image_url=row["image"], fields=fields)],
        timestamp=(row["published"] or datetime.now(timezone.utc)).isoformat(),
    )


class DealFeeds:
    def __init__(self, settings: Settings, handle, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.handle = handle  # async (IngestPayload) -> dict, the same entry point the Discord forwarder uses
        self.http_client = http_client
        self.stats: Counter = Counter()
        self.last_run: str | None = None
        self.last_error = ""
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._first = True
        self._not_found: dict[str, datetime] = {}  # tag -> when it may be asked for again
        self._task: asyncio.Task | None = None

    @property
    def tags(self) -> list[str]:
        """Feeds to read, most valuable first: trending, then each product tag (no duplicates)."""
        tags = [TRENDING] if getattr(self.settings, "deal_feed_trending", True) else []
        for t in (x.strip().lower() for x in (self.settings.deal_feed_tags or "").split(",")):
            if _TAG_RE.match(t) and t not in tags:
                tags.append(t)
        return tags

    async def _fetch(self, client: httpx.AsyncClient, tag: str) -> str:
        url = TRENDING_URL if tag == TRENDING else FEED_URL.format(tag=tag)
        resp = await client.get(url, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
        if resp.status_code != 200:
            self.stats[f"http_{resp.status_code}"] += 1
            if resp.status_code in (404, 410) and tag != TRENDING:
                self._not_found[tag] = datetime.now(timezone.utc) + timedelta(hours=NOT_FOUND_HOURS)
            return ""
        self._not_found.pop(tag, None)
        return resp.text[:MAX_FEED_BYTES]

    async def poll(self, only: list[str] | None = None) -> dict[str, int]:
        """Read every feed once (or just the ones in ``only``). Returns what happened to the new items."""
        counts: Counter = Counter()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=FIRST_RUN_HOURS)
        client = self.http_client or httpx.AsyncClient(timeout=20.0)
        try:
            for tag in (self.tags if only is None else [t for t in self.tags if t in only]):
                if self._resting(tag):
                    counts["not_found_left_alone"] += 1
                    continue
                try:
                    rows = parse_feed(await self._fetch(client, tag))
                except httpx.HTTPError as exc:
                    self.last_error = f"{tag}: {exc.__class__.__name__}"
                    counts["fetch_failed"] += 1
                    continue
                counts["feeds_read"] += 1
                for row in rows:
                    if row["guid"] in self._seen:
                        continue
                    self._seen[row["guid"]] = None
                    while len(self._seen) > 5000:
                        self._seen.popitem(last=False)
                    published = row["published"]
                    if self._first and published is not None and published < cutoff:
                        counts["old_on_first_run"] += 1
                        continue
                    if not row["price"]:
                        counts["no_price"] += 1
                        continue
                    try:
                        result = await self.handle(to_payload(row, tag))
                    except Exception as exc:  # a full queue or a bad item must not stop the rest
                        counts["handle_failed"] += 1
                        logger.debug("Deal feed item failed: %s", exc)
                        continue
                    counts[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
                    counts["new_items"] += 1
                await asyncio.sleep(1.0 if self.http_client is None else 0)  # spread the requests out
        finally:
            if self.http_client is None:
                await client.aclose()
        if only is None:
            self._first = False
        self.stats.update(counts)
        self.last_run = datetime.now(timezone.utc).isoformat()
        logger.info("Deal feeds: %s", dict(counts))
        return dict(counts)

    def _resting(self, tag: str) -> bool:
        return tag in self._not_found and datetime.now(timezone.utc) < self._not_found[tag]

    async def _loop(self) -> None:
        await asyncio.sleep(90)  # let the app settle after a restart
        full_every = max(self.settings.deal_feed_interval_minutes, 15) * 60
        fast_every = min(max(getattr(self.settings, "deal_feed_trending_minutes", 15), 10) * 60, full_every)
        next_full = 0.0
        loop = asyncio.get_running_loop()
        while True:
            full = loop.time() >= next_full
            if not self.settings.deal_feeds_enabled:  # switched off on the Integrations page
                await asyncio.sleep(fast_every)
                continue
            try:
                if full or TRENDING in self.tags:
                    await self.poll(None if full else [TRENDING])
                    if not full:
                        self.stats["trending_only_runs"] += 1
            except Exception as exc:
                self.last_error = exc.__class__.__name__
                logger.warning("Deal feed run failed: %s", exc)
            if full:
                next_full = loop.time() + full_every - 30
            await asyncio.sleep(fast_every)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="deal-feeds")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"enabled": bool(self.settings.deal_feeds_enabled), "feeds": len(self.tags), "last_run": self.last_run,
                "last_error": self.last_error or None,
                "tags_not_found": {t: self._not_found[t].isoformat(timespec="minutes") for t in self.tags if self._resting(t)}, **dict(self.stats)}
