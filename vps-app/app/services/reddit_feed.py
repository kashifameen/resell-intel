"""Reddit deal posts through Reddit's official API only (never the public .json or RSS pages, which Reddit refuses
to automated readers).

It runs only once the admin has added their own free Reddit API keys (a "script" app from reddit.com/prefs/apps)
on the Integrations page or in the VPS .env. Read-only, app-only login, one request per subreddit every 30 minutes,
with the descriptive User-Agent Reddit asks for. New posts with a UK price become the same shape as a Discord
monitor post and go through the normal pipeline; no AI is called here.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import zlib
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import Settings
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload

logger = logging.getLogger("resell-intel.reddit")

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_URL = "https://oauth.reddit.com/r/{sub}/new?limit=50&raw_json=1"
USER_AGENT = "web:resell-intel-deal-reader:1.0 (personal UK deal tracker; read-only)"
_SUB_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_PRICE_RE = re.compile(r"£\s*(\d[\d,]*(?:\.\d{1,2})?)")
_WAS_RE = re.compile(r"(?:\bwas|\bRRP|reduced\s+from|down\s+from|normally|usually)\s*:?\s*£\s*(\d[\d,]*(?:\.\d{1,2})?)", re.IGNORECASE)
FIRST_RUN_HOURS = 6


def parse_listing(data: Any) -> list[dict[str, Any]]:
    """[{id, title, link, price, was_price, text, created}] from a Reddit listing; self posts with no link are skipped."""
    out = []
    children = ((data.get("data") or {}).get("children") if isinstance(data, dict) else None) or []
    for child in children:
        d = child.get("data") if isinstance(child, dict) else None
        if not isinstance(d, dict) or d.get("over_18") or d.get("stickied"):
            continue
        title = html.unescape(str(d.get("title") or ""))[:300]
        link = str(d.get("url_overridden_by_dest") or d.get("url") or "")
        if not title or not link.startswith("https://") or "reddit.com" in link or "redd.it" in link:
            continue
        text = " ".join(str(d.get("selftext") or "").split())[:600]
        m = _PRICE_RE.search(title) or _PRICE_RE.search(text)
        price = float(m.group(1).replace(",", "")) if m else None
        w = _WAS_RE.search(title) or _WAS_RE.search(text)
        was = float(w.group(1).replace(",", "")) if w else None
        out.append({"id": str(d.get("name") or d.get("id") or link), "title": title, "link": link.split("?")[0][:500],
                    "price": price, "was_price": was if was and price and was > price else None, "text": text,
                    "created": float(d.get("created_utc") or 0)})
    return out


def to_payload(row: dict[str, Any], sub: str) -> IngestPayload:
    fields = [EmbedFieldPayload(name="Price", value=f"£{row['price']:.2f}")]
    if row["was_price"]:
        fields.append(EmbedFieldPayload(name="Old Price", value=f"£{row['was_price']:.2f}"))
    return IngestPayload(
        guild_name="Reddit", channel_name=f"reddit-{sub.lower()}-deals", category_name="REDDIT DEALS",
        channel_id=str(zlib.crc32(f"reddit:{sub.lower()}".encode())), message_id=str(zlib.crc32(row["id"].encode())),
        embeds=[EmbedPayload(title=row["title"], url=row["link"], description=row["text"], fields=fields)],
        timestamp=datetime.fromtimestamp(row["created"] or datetime.now(timezone.utc).timestamp(), timezone.utc).isoformat(),
    )


class RedditFeed:
    def __init__(self, settings: Settings, handle, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.handle = handle
        self.http_client = http_client
        self.stats: Counter = Counter()
        self.last_run: str | None = None
        self.last_error = ""
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._first = True
        self._token = ""
        self._token_expires = 0.0
        self._task: asyncio.Task | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.reddit_client_id and self.settings.reddit_client_secret)

    @property
    def subreddits(self) -> list[str]:
        out = []
        for s in (x.strip().removeprefix("r/") for x in (self.settings.reddit_subreddits or "").split(",")):
            if _SUB_RE.match(s) and s.lower() not in [o.lower() for o in out]:
                out.append(s)
        return out[:12]

    async def _login(self, client: httpx.AsyncClient) -> str:
        loop = asyncio.get_running_loop()
        if self._token and loop.time() < self._token_expires:
            return self._token
        resp = await client.post(TOKEN_URL, data={"grant_type": "client_credentials"},
                                 auth=(self.settings.reddit_client_id, self.settings.reddit_client_secret),
                                 headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            self.last_error = f"login refused (HTTP {resp.status_code}): check the Reddit keys"
            self._token = ""
            return ""
        body = resp.json()
        self._token = str(body.get("access_token") or "")
        self._token_expires = loop.time() + max(int(body.get("expires_in") or 3600) - 120, 60)
        return self._token

    async def poll(self) -> dict[str, int]:
        counts: Counter = Counter()
        if not self.configured or not self.settings.reddit_enabled:
            return {}
        client = self.http_client or httpx.AsyncClient(timeout=20.0)
        cutoff = datetime.now(timezone.utc).timestamp() - FIRST_RUN_HOURS * 3600
        try:
            token = await self._login(client)
            if not token:
                counts["login_failed"] += 1
            for sub in self.subreddits if token else []:
                try:
                    resp = await client.get(API_URL.format(sub=sub),
                                            headers={"User-Agent": USER_AGENT, "Authorization": f"Bearer {token}"})
                except httpx.HTTPError as exc:
                    counts["fetch_failed"] += 1
                    self.last_error = f"r/{sub}: {exc.__class__.__name__}"
                    continue
                if resp.status_code == 429:
                    counts["rate_limited"] += 1
                    break  # asked to slow down: stop this run
                if resp.status_code != 200:
                    counts[f"r/{sub}: http_{resp.status_code}"] += 1
                    continue
                counts["subreddits_read"] += 1
                for row in parse_listing(resp.json()):
                    if row["id"] in self._seen:
                        continue
                    self._seen[row["id"]] = None
                    while len(self._seen) > 5000:
                        self._seen.popitem(last=False)
                    if self._first and row["created"] and row["created"] < cutoff:
                        counts["old_on_first_run"] += 1
                        continue
                    if not row["price"]:
                        counts["no_uk_price"] += 1
                        continue
                    try:
                        result = await self.handle(to_payload(row, sub))
                    except Exception as exc:
                        counts["handle_failed"] += 1
                        logger.debug("Reddit item failed: %s", exc)
                        continue
                    counts[f"{result.get('status', 'unknown')}:{result.get('reason', '') or 'ok'}"] += 1
                    counts["new_items"] += 1
                await asyncio.sleep(2.0 if self.http_client is None else 0)
        except httpx.HTTPError as exc:
            self.last_error = exc.__class__.__name__
        finally:
            if self.http_client is None:
                await client.aclose()
        self._first = False
        self.stats.update(counts)
        self.last_run = datetime.now(timezone.utc).isoformat()
        return dict(counts)

    async def _loop(self) -> None:
        await asyncio.sleep(210)
        while True:
            try:
                await self.poll()
            except Exception as exc:
                self.last_error = exc.__class__.__name__
                logger.warning("Reddit run failed: %s", exc)
            await asyncio.sleep(max(self.settings.reddit_interval_minutes, 15) * 60)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="reddit-feed")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"enabled": bool(self.settings.reddit_enabled), "keys_added": self.configured,
                "subreddits": len(self.subreddits), "last_run": self.last_run, "last_error": self.last_error or None,
                **dict(self.stats)}
