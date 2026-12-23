"""Topps UK's own list of launch draws (launchesuk.topps.com), so a hobby box reaches the app without anyone posting it.

New Topps boxes are sold in the UK through a one-hour draw, listed only a short while before it opens (the 2026 Topps Chrome
Marvel Studios hobby box: on the list by 09:42, open 10:00 to 11:00 on 23 Dec 2026, £315). The site publishes the whole list
as one plain file and its robots.txt allows everything. We ask every five minutes whether that file has changed, with an
honest User-Agent, and read nothing else: never the entry form, which is guarded against bots. A refusal is left alone for
hours. uk.topps.com, the ordinary shop, refuses automated readers and is not read.

Each new box goes in as a post of the channel #topps-uk-launches and is handled like any other launch draw.

Many boxes are drawn twice: a pre-order three to five weeks ahead, then again on release day for a little more (Topps Chrome
Formula 1: £415 on 15 Sep 2026, £435 on 15 Oct). Since October 2026 every pre-order's page has named the release date, so the
box goes on the watchlist until it is out, whether or not the pre-order was caught.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import Settings
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.card_box import is_release_box, kind_of_box
from app.services.raffles import LONDON

logger = logging.getLogger("resell-intel.topps-launches")

LIST_URL = "https://launchesuk.topps.com/page-data/launch/page-data.json"
PAGE_URL = "https://launchesuk.topps.com/en-GB/launch/{slug}"
CHANNEL = "topps-uk-launches"
USER_AGENT = "shop-stock-reader/1.0 (personal stock tracker; one small file every 5 minutes)"
EVERY_SECONDS = 300
REFUSED_HOURS = 6
MAX_BYTES = 5_000_000
_TEST_RE = re.compile(r"\btest\b", re.IGNORECASE)
_PREORDER_RE = re.compile(r"pre-?\s?order\s+(?:details|window|period).{0,250}?release\s+date\W{0,3}"
                          r"(?:(?P<d>\d{1,2})\s+(?P<mon>[a-z]{3,9})|(?P<mon2>[a-z]{3,9})\s+(?P<d2>\d{1,2})),?\s+(?P<y>20\d\d)", re.IGNORECASE)
_SAYS_PREORDER_RE = re.compile(r"[\s-]*\(?\bpre-?\s?order\b\)?\W*$", re.IGNORECASE)


def _when(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _release_day(row: dict[str, Any]) -> date | None:
    """The release date a pre-order's page gives ("... will begin shipping ahead of release date, 30 December 2026")."""
    text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", str(row.get(part) or ""))) for part in ("description", "extraDescription"))
    found = _PREORDER_RE.search(" ".join(text.split()))
    if not found:
        return None
    try:
        return datetime.strptime(f"{found['d'] or found['d2']} {(found['mon'] or found['mon2'])[:3]} {found['y']}", "%d %b %Y").date()
    except ValueError:
        return None


def open_launches(data: Any, now: datetime, *, closed_too: bool = False) -> list[dict[str, Any]]:
    """The boxes in the list whose draw has not closed: [{slug, title, price, start, end, out, limit, image}]. ``out`` is the
    release date when the draw is a pre-order."""
    try:
        rows = data["result"]["pageContext"]["draws"]
    except (KeyError, TypeError):
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("isPublished") is False or row.get("country") != "GB" or row.get("currency") != "GBP":
            continue
        title, slug = " ".join(str(row.get("product") or "").split())[:300], str(row.get("slug") or "")
        start, end, price = _when(row.get("start")), _when(row.get("end")), row.get("price")
        if not kind_of_box(title) or _TEST_RE.search(title) or not re.fullmatch(r"[a-z0-9-]{3,200}", slug):
            continue
        if start is None or end is None or (end <= now and not closed_too) or isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            continue
        stock = row.get("inventory") if isinstance(row.get("inventory"), list) else []
        limit = next((i.get("maxProductQuantityPerEntry") for i in stock if isinstance(i, dict)), None)
        image = str((row.get("listing") or {}).get("url") or "") if isinstance(row.get("listing"), dict) else ""
        out.append({"slug": slug, "title": title, "price": float(price), "start": start, "end": end, "out": _release_day(row),
                    "preorder": bool(_SAYS_PREORDER_RE.search(title) or slug.endswith("-pre-order")), "limit": limit if isinstance(limit, int) else None, "image": image if image.startswith("https://") else ""})
    return out


def coming_boxes(data: Any, now: datetime) -> list[dict[str, Any]]:
    """The boxes already offered as a pre-order, open or closed, that are not out yet."""
    return [{**box, "title": _SAYS_PREORDER_RE.sub("", box["title"])} for box in open_launches(data, now, closed_too=True)
            if box["out"] and box["out"] > now.astimezone(LONDON).date() and is_release_box(box["title"])]


def to_payload(launch: dict[str, Any]) -> IngestPayload:
    start, end = (launch[k].astimezone(LONDON) for k in ("start", "end"))
    fields = [EmbedFieldPayload(name="Price", value=f"£{launch['price']:.2f}"),
              EmbedFieldPayload(name="Launch draw", value=f"opens {start:%-d %b %H:%M}, closes {end:%-d %b %H:%M}")]
    if launch.get("out"):
        fields.append(EmbedFieldPayload(name="Pre-order", value=f"sent out for its release on {launch['out']:%-d %b %Y}"))
    elif launch.get("preorder"):
        fields.append(EmbedFieldPayload(name="Pre-order", value="its release date is not given"))
    if launch["limit"]:
        fields.append(EmbedFieldPayload(name="Limit", value=f"{launch['limit']} per entry"))
    return IngestPayload(
        guild_name="Topps UK", channel_name=CHANNEL, category_name="TOPPS", channel_id=str(zlib.crc32(CHANNEL.encode())),
        message_id=str(zlib.crc32(launch["slug"].encode())), timestamp=datetime.now(timezone.utc).isoformat(),
        embeds=[EmbedPayload(title=launch["title"], url=PAGE_URL.format(slug=launch["slug"]), image_url=launch["image"], fields=fields)])


class ToppsLaunches:
    def __init__(self, settings: Settings, handle, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings, self.handle, self.http_client = settings, handle, http_client  # handle: the Discord posts' entry point
        self.stats: Counter = Counter()
        self.auto_watch = None  # AutoWatch: watches a pre-ordered box until it is out (set in main.py)
        self.last_read, self.last_error, self.open_now = "", "", 0
        self.paused_until: datetime | None = None
        self._etag = ""
        self._coming: list[dict[str, Any]] = []
        self._seen: dict[str, datetime] = {}  # slug -> when its draw closes
        self._task: asyncio.Task | None = None

    async def poll(self) -> int:
        """Read the list if it has changed. Returns how many new boxes were passed on."""
        now = datetime.now(timezone.utc)
        if self.paused_until is not None and now < self.paused_until:
            return 0
        client = self.http_client or httpx.AsyncClient(timeout=20.0)
        try:
            resp = await client.get(LIST_URL, headers={"User-Agent": USER_AGENT, **({"If-None-Match": self._etag} if self._etag else {})})
        except httpx.HTTPError as exc:
            self.last_error = exc.__class__.__name__
            self.stats["failed"] += 1
            return 0
        finally:
            if self.http_client is None:
                await client.aclose()
        self.stats["asked"] += 1
        if resp.status_code == 304:
            self.last_read = now.isoformat(timespec="seconds")
            self._watch_coming()
            return 0
        if resp.status_code != 200 or len(resp.content) > MAX_BYTES:
            self.last_error = f"answered {resp.status_code}"
            self.stats["refused"] += 1
            self.paused_until = now + timedelta(hours=REFUSED_HOURS if resp.status_code in (401, 403, 429) else 1)
            return 0
        try:
            data = await asyncio.to_thread(json.loads, resp.content)
            launches, self._coming = open_launches(data, now), coming_boxes(data, now)
        except ValueError:
            self.last_error = "the list could not be read"
            self.stats["failed"] += 1
            return 0
        self.last_read, self.last_error, self.open_now, passed = now.isoformat(timespec="seconds"), "", len(launches), 0
        self._seen = {slug: end for slug, end in self._seen.items() if end > now}
        for launch in launches:
            if launch["slug"] in self._seen:
                continue
            try:
                result = await self.handle(to_payload(launch))
            except Exception as exc:  # the queue is full: it is tried again next time
                self.stats["handle_failed"] += 1
                logger.warning("A Topps launch could not be passed on: %s", exc.__class__.__name__)
                self._etag = ""
                return passed
            self._seen[launch["slug"]] = launch["end"]
            self.stats[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
            passed += 1
        self._etag = resp.headers.get("etag", "")
        self._watch_coming()  # after the draws: a pre-order must not set off the entry it is about to make
        return passed

    def _watch_coming(self) -> None:
        """On every read, also when the list has not changed: the last try may have failed, or the switch been off."""
        today = datetime.now(LONDON).date()
        if self.auto_watch is not None and (coming := [box for box in self._coming if box["out"] > today]):
            self.stats["put_on_the_watchlist"] += self.auto_watch.add_preordered(coming)

    async def _loop(self) -> None:
        await asyncio.sleep(45)  # let the app settle after a restart
        while True:
            if self.settings.topps_launches_enabled:
                try:
                    await self.poll()
                except Exception as exc:
                    self.last_error = exc.__class__.__name__
                    logger.warning("Reading the Topps launches failed: %s", exc)
            await asyncio.sleep(EVERY_SECONDS)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="topps-launches")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"enabled": bool(self.settings.topps_launches_enabled), "last_read": self.last_read or None, "open_now": self.open_now,
                "last_error": self.last_error or None,
                "paused_until": self.paused_until.isoformat(timespec="seconds") if self.paused_until else None, **dict(self.stats)}
