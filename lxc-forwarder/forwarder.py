"""Strictly read-only Discord monitor forwarder for Proxmox LXC.

Connects to Discord using a secondary burner user token via discord.py-self,
listens to messages in a single target guild (and optional channel allowlist),
extracts plain text + full rich embeds, and POSTs JSON payloads to the VPS
deal-ingestion endpoint. A second guild can be named in the app's settings: its
posts go to another address, where they are only counted and compared.

NEVER sends messages, adds reactions, or modifies presence.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import random
import re
import signal
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import discord
import httpx
from dotenv import load_dotenv

load_dotenv()

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logging.getLogger("httpx").setLevel(logging.WARNING)  # it writes every address it calls into the log
logger = logging.getLogger("discord-forwarder")


def parse_channel_allowlist(raw: str) -> set[int]:
    """Parse optional comma-separated channel IDs into a set of ints."""
    result: set[int] = set()
    for part in (raw or "").split(","):
        cleaned = part.strip()
        if cleaned:
            result.add(int(cleaned))
    return result


def serialize_embed(embed: Any) -> dict[str, Any]:
    """Convert a discord.Embed (or duck-typed object) into a clean JSON dict."""
    fields: list[dict[str, Any]] = []
    for field in getattr(embed, "fields", None) or []:
        fields.append(
            {
                "name": str(getattr(field, "name", "") or ""),
                "value": str(getattr(field, "value", "") or ""),
                "inline": bool(getattr(field, "inline", False)),
            }
        )

    author = getattr(embed, "author", None)
    footer = getattr(embed, "footer", None)
    image = getattr(embed, "image", None)
    thumbnail = getattr(embed, "thumbnail", None)

    return {
        "title": getattr(embed, "title", None) or "",
        "description": getattr(embed, "description", None) or "",
        "url": getattr(embed, "url", None) or "",
        "author_name": getattr(author, "name", None) or "" if author else "",
        "author_url": getattr(author, "url", None) or "" if author else "",
        "footer_text": getattr(footer, "text", None) or "" if footer else "",
        "image_url": getattr(image, "url", None) or "" if image else "",
        "thumbnail_url": getattr(thumbnail, "url", None) or "" if thumbnail else "",
        "fields": fields,
    }


def should_forward_message(
    message: Any,
    target_guild_id: int,
    watch_channel_ids: set[int],
) -> bool:
    """Return True if the message belongs to the target guild/channels and has content."""
    guild = getattr(message, "guild", None)
    if guild is None or int(getattr(guild, "id", 0)) != target_guild_id:
        return False

    channel = getattr(message, "channel", None)
    channel_id = int(getattr(channel, "id", 0)) if channel is not None else 0
    if watch_channel_ids and channel_id not in watch_channel_ids:
        return False

    content = (getattr(message, "content", None) or "").strip()
    embeds = getattr(message, "embeds", None) or []
    if not content and not embeds:
        return False

    return True


def build_payload(message: Any) -> dict[str, Any]:
    """Build the standardized JSON payload expected by POST /api/ingest."""
    created_at = getattr(message, "created_at", None)
    if isinstance(created_at, datetime):
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        timestamp = created_at.astimezone(timezone.utc).isoformat()
    else:
        timestamp = datetime.now(timezone.utc).isoformat()

    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    embeds = [serialize_embed(e) for e in (getattr(message, "embeds", None) or [])]
    attachments = [
        str(getattr(a, "url", "") or "")
        for a in (getattr(message, "attachments", None) or [])
        if getattr(a, "url", None)
    ]

    return {
        "guild_name": str(getattr(guild, "name", "unknown") or "unknown"),
        "channel_name": str(getattr(channel, "name", "unknown") or "unknown"),
        "channel_id": str(getattr(channel, "id", "") or ""),
        "category_name": str(getattr(getattr(channel, "category", None), "name", "") or ""),
        "message_id": str(getattr(message, "id", "") or ""),
        "content": (getattr(message, "content", None) or "").strip(),
        "embeds": embeds,
        "attachments": attachments,
        "timestamp": timestamp,
    }


NON_RETRYABLE_STATUS = {400, 401, 403, 404, 413, 422}

CATCH_UP_LIMIT = 50  # messages per channel fetched after a reconnect
CATCH_UP_MAX_AGE = timedelta(hours=6)  # older than this is stale for a deal feed
CATCH_UP_PACE_SECONDS = 1.0
SENT_REMEMBERED = 5000  # posts sent live lately, so that a catch-up does not send them again
LOGIN_REFUSED, REFUSED_WAIT_SECONDS = "login_refused", 15 * 60  # Discord does not take the token: asking again every ten seconds helps nobody
EDIT_WINDOW = timedelta(minutes=15)  # monitors fill in price / photo shortly after posting
HEARTBEAT_SECONDS = 60
CATALOGUE_SECONDS = 6 * 3600  # re-send the channel list so new/renamed channels are picked up
SECOND_RETRY_SECONDS = 5.0  # a post of the second server is tried twice: a missing one only makes the count one short

# eBay sold searches done from this (home) connection for the VPS, which eBay blocks as a datacenter
EBAY_ALLOWED_HOSTS = ("www.ebay.co.uk",)
EBAY_MIN_GAP_SECONDS = 60.0  # one search a minute at most: a person browsing, not a bot hammering
EBAY_CAPTCHA_PAUSE_SECONDS = 15 * 60
EBAY_BOT_MARKERS = ("pardon our interruption", "checking your browser", "verify you are a human", "captcha", "splashui/challenge")
EBAY_BLOCK_STATUSES = (403, 429)  # eBay's edge refusing this IP ("Error Page | eBay"): back off like a captcha
# Slow probe while eBay refuses: wait 1 h, then 6 h, then 24 h between single tries; a good page resets it
EBAY_BACKOFF_SECONDS = (3600, 6 * 3600, 24 * 3600)
USER_AGENT = "resell-intel-forwarder/1.0"  # this program's own name, for eBay as for the app: never a browser's
EBAY_HEADERS = {
    "User-Agent": f"{USER_AGENT} (personal price tracker; one eBay page a minute at most)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def is_allowed_ebay_url(url: str) -> bool:
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    return parsed.scheme == "https" and port in (None, 443) and (parsed.hostname or "").lower() in EBAY_ALLOWED_HOSTS
PRICE_RE = re.compile(r"£\s?\d")
URL_RE = re.compile(r"https?://\S+")


class ForwarderState:
    """Last forwarded message id per channel, persisted so a restart can catch up on what it missed."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.last_ids: dict[str, int] = {}
        self._dirty = False
        if path and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.last_ids = {str(k): int(v) for k, v in (raw.get("last_ids") or {}).items()}
            except (ValueError, OSError, AttributeError) as exc:
                logger.warning("Ignoring unreadable state file %s: %s", path, exc)

    def mark(self, channel_id: str, message_id: int) -> None:
        if channel_id and message_id and message_id > self.last_ids.get(channel_id, 0):
            self.last_ids[channel_id] = message_id
            self._dirty = True

    def save(self, *, force: bool = False) -> None:
        if not self.path or not (self._dirty or force):
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"last_ids": self.last_ids}), encoding="utf-8")
            tmp.replace(self.path)
            self._dirty = False
        except OSError as exc:
            logger.warning("Could not save state to %s: %s", self.path, exc)


def _message_signals(message: Any) -> tuple[set[str], set[str], bool]:
    """(image urls, link urls, has a £ price) across a message's content and embeds."""
    images: set[str] = set()
    urls: set[str] = set(URL_RE.findall(getattr(message, "content", None) or ""))
    texts = [getattr(message, "content", None) or ""]
    for embed in getattr(message, "embeds", None) or []:
        data = serialize_embed(embed)
        images.update(u for u in (data["image_url"], data["thumbnail_url"]) if u)
        if data["url"]:
            urls.add(data["url"])
        texts.extend([data["title"], data["description"]] + [f["value"] for f in data["fields"]])
    for text in texts:
        urls.update(URL_RE.findall(text))
    for att in getattr(message, "attachments", None) or []:
        if getattr(att, "url", None):
            images.add(str(att.url))
    return images, urls, bool(PRICE_RE.search("\n".join(texts)))


def edit_adds_deal_info(before: Any, after: Any) -> bool:
    """True when an edit adds a photo, a link or a price that the original message lacked."""
    b_img, b_urls, b_price = _message_signals(before)
    a_img, a_urls, a_price = _message_signals(after)
    return bool(a_img - b_img) or bool(a_urls - b_urls) or (a_price and not b_price)


def first_id_at(moment: datetime) -> int:
    """The lowest ID a Discord message of that moment can have: the time stands in it, in milliseconds since 2015."""
    return max(0, int(moment.timestamp() * 1000) - 1_420_070_400_000) << 22


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def backoff_delay(attempt: int, *, base: float = 1.0, cap: float = 30.0, retry_after: str | None = None) -> float:
    """Exponential backoff (1s, 2s, 4s, ... capped) with +/-20% jitter, honouring a Retry-After header."""
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), cap)
        except ValueError:
            pass
    delay = min(base * (2 ** (attempt - 1)), cap)
    return delay * random.uniform(0.8, 1.2)


class ReadOnlyForwarderClient(discord.Client):
    """Strictly read-only Discord client that forwards matching messages to the VPS."""

    def __init__(
        self,
        *,
        target_guild_id: int,
        watch_channel_ids: set[int],
        vps_ingest_url: str,
        ingest_secret: str,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 5,
        backoff_base: float = 1.0,
        state_path: Path | None = None,
        heartbeat_url: str = "",
        catch_up_pace: float = CATCH_UP_PACE_SECONDS,
        jobs_url: str = "",
        channels_url: str = "",
        second_url: str = "",
        ebay_per_hour: int = 20,
        ebay_http_client: httpx.AsyncClient | None = None,
        ebay_min_gap: float = EBAY_MIN_GAP_SECONDS,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.jobs_url = jobs_url
        self.channels_url = channels_url
        self._catalogue_sent_at: float = 0.0
        self.second_url = second_url
        self.second_name = ""  # the second server, by name or ID: the app says so in its answer to the heartbeat, "" = none
        self._second_times: deque[float] = deque()
        self._second_catalogue_at: float = 0.0
        self.ebay_per_hour = max(0, ebay_per_hour)
        self.ebay_min_gap = ebay_min_gap
        self._ebay: httpx.AsyncClient | None = ebay_http_client
        self._owns_ebay_client = ebay_http_client is None
        self._ebay_times: deque[float] = deque()
        self._ebay_last: float = 0.0
        self.ebay_paused_until: float = 0.0
        self.ebay_last_status: int | None = None
        self.ebay_refusals = 0  # consecutive captcha/403/429 pages; sets how long to back off
        self._jobs_task: asyncio.Task | None = None
        self.state = ForwarderState(state_path)
        self.heartbeat_url = heartbeat_url
        self.catch_up_pace = catch_up_pace
        self.last_message_at: datetime | None = None
        self.last_catch_up: dict[str, Any] = {}
        self._forward_times: deque[float] = deque()
        self._sent: dict[int, None] = {}
        self.refused = ""  # why Discord did not let us in, told once with the heartbeat
        self._heartbeat_task: asyncio.Task | None = None
        self._catch_up_lock = asyncio.Lock()
        self.target_guild_id = target_guild_id
        self.watch_channel_ids = watch_channel_ids
        self.vps_ingest_url = vps_ingest_url
        self.ingest_secret = ingest_secret
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._owns_http_client = http_client is None
        self._http: httpx.AsyncClient | None = http_client

    def _open_http(self) -> None:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=5.0),
                headers={
                    "X-API-Key": self.ingest_secret,
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )

    async def setup_hook(self) -> None:
        self._open_http()
        if self.heartbeat_url and self._heartbeat_task is None:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="vps-heartbeat")
        if self.jobs_url and self.ebay_per_hour and self._jobs_task is None:
            self._jobs_task = asyncio.create_task(self._jobs_loop(), name="ebay-jobs")

    async def close(self) -> None:
        for attr in ("_heartbeat_task", "_jobs_task"):
            task = getattr(self, attr)
            if task is not None:
                task.cancel()
                setattr(self, attr, None)
        if self._owns_ebay_client and self._ebay is not None:
            await self._ebay.aclose()
            self._ebay = None
        self.state.save()
        if self._owns_http_client and self._http is not None:
            await self._http.aclose()
            self._http = None
        await super().close()

    async def on_ready(self) -> None:
        user_label = getattr(self.user, "name", "unknown")
        guild = self.get_guild(self.target_guild_id) if self.target_guild_id else None
        if guild is None:
            visible = ", ".join(f"{g.name} ({g.id})" for g in getattr(self, "guilds", []))
            logger.warning(
                "Connected read-only as %s | TARGET_GUILD_ID=%s not matched. Visible guilds: [%s]",
                user_label,
                self.target_guild_id,
                visible or "none",
            )
            return
        scope = (
            f"{len(self.watch_channel_ids)} allowlisted channels"
            if self.watch_channel_ids
            else "all readable channels"
        )
        logger.info(
            "Connected read-only as %s | Target guild: %s (%d) | Scope: %s | Endpoint: %s",
            user_label,
            guild.name,
            guild.id,
            scope,
            self.vps_ingest_url,
        )
        # on_ready fires on every (re)connect: pick up anything posted while we were away
        asyncio.create_task(self.catch_up(guild))

    def _watched_channels(self, guild: Any) -> list[Any]:
        if self.watch_channel_ids:
            channels = [guild.get_channel(cid) for cid in self.watch_channel_ids]
        else:
            channels = list(getattr(guild, "text_channels", []) or [])
        return [c for c in channels if c is not None and hasattr(c, "history")]

    async def catch_up(self, guild: Any, *, now: datetime | None = None) -> int:
        """Forward messages posted since the last one we forwarded (per channel), read-only history fetch."""
        if self._catch_up_lock.locked():
            return 0
        async with self._catch_up_lock:
            cutoff = (now or datetime.now(timezone.utc)) - CATCH_UP_MAX_AGE
            # As it is now: a post that comes in live while we are at another channel would move that channel's mark past all it missed.
            # And from the cutoff on: after a day away the first posts since the last one are all too old.
            last_ids, oldest = dict(self.state.last_ids), first_id_at(cutoff)
            forwarded = 0
            for channel in self._watched_channels(guild):
                last_id = last_ids.get(str(channel.id))
                if not last_id:
                    continue  # never forwarded from here yet: nothing to catch up on (avoids a first-run flood)
                try:
                    history = channel.history(limit=CATCH_UP_LIMIT, after=discord.Object(id=max(last_id, oldest)), oldest_first=True)
                    async for message in history:
                        if int(message.id) in self._sent:
                            continue  # it came in live meanwhile
                        created = _as_utc(getattr(message, "created_at", None))
                        if created and created < cutoff:
                            self.state.mark(str(channel.id), int(message.id))
                            continue
                        if not should_forward_message(message, self.target_guild_id, self.watch_channel_ids):
                            continue
                        if await self.forward_payload(build_payload(message)):
                            forwarded += 1
                        if self.catch_up_pace:
                            await asyncio.sleep(self.catch_up_pace)
                except Exception as exc:  # missing permission, deleted channel, rate limit
                    logger.warning("Catch-up skipped #%s: %s", getattr(channel, "name", channel.id), exc)
            self.state.save()
            self.last_catch_up = {"at": datetime.now(timezone.utc).isoformat(), "forwarded": forwarded}
            if forwarded:
                logger.info("Caught up on %d message(s) missed while disconnected", forwarded)
            return forwarded

    # ---------------------------------------------------------------- a second server, only counted and compared
    def _fits_second(self) -> list[Any]:
        """The servers of this account that the wanted name fits: by ID, by the whole name, else by a part of it. Never the main one."""
        wanted = self.second_name
        if not wanted or not self.second_url:
            return []
        others = [g for g in getattr(self, "guilds", None) or [] if int(getattr(g, "id", 0)) != self.target_guild_id]
        names = [(g, " ".join(str(getattr(g, "name", "") or "").casefold().split())) for g in others]
        return [g for g in others if str(getattr(g, "id", "")) == wanted] or [g for g, name in names if name == wanted] or [g for g, name in names if wanted in name]

    def second_guild(self) -> Any | None:
        """The server the app wants compared, when this account is in it and the name fits no other."""
        fits = self._fits_second()
        return fits[0] if len(fits) == 1 else None

    def _of_second(self, message: Any) -> bool:
        guild = self.second_guild()
        return guild is not None and should_forward_message(message, int(guild.id), set())

    async def send_second(self, body: dict[str, Any], what: str = "") -> bool:
        if self._http is None or not self.second_url:
            return False
        for attempt in (1, 2):
            try:
                resp = await self._http.post(self.second_url + what, json=body, headers={"X-API-Key": self.ingest_secret, "Content-Type": "application/json"})
                if 200 <= resp.status_code < 300:
                    if not what:
                        self._second_times.append(time.monotonic())
                    return True
                if resp.status_code in NON_RETRYABLE_STATUS:
                    return False
            except httpx.HTTPError as exc:
                logger.debug("Second server: %s", exc)
            if attempt == 1:
                await asyncio.sleep(SECOND_RETRY_SECONDS)
        return False

    def listen_also(self, name: Any) -> None:
        name = " ".join(str(name or "").casefold().split())
        name = name if len(name) >= 3 else ""
        if name != self.second_name:
            logger.info("Second server to compare: %s", "changed" if name else "none")
            self.second_name, self._second_catalogue_at = name, 0.0
            self._second_times.clear()

    def second_status(self) -> dict[str, Any]:
        """Sent with the heartbeat. {} when no second server is wanted."""
        if not self.second_name:
            return {}
        guild, cutoff = self.second_guild(), time.monotonic() - 3600
        while self._second_times and self._second_times[0] < cutoff:
            self._second_times.popleft()
        return {"found": guild is not None, "several": len(self._fits_second()) > 1, "channels": len(getattr(guild, "text_channels", []) or []) if guild is not None else 0, "sent_1h": len(self._second_times)}

    async def on_guild_join(self, guild: Any) -> None:
        """The account is back in the main server: fetch what was posted in the last hours, as after a reconnect."""
        if self.target_guild_id and int(getattr(guild, "id", 0)) == self.target_guild_id:
            logger.info("Back in the target guild: catching up")
            asyncio.create_task(self.catch_up(guild))

    async def on_message(self, message: discord.Message) -> None:
        if self._of_second(message):
            asyncio.create_task(self.send_second(build_payload(message)))
            return
        if not should_forward_message(message, self.target_guild_id, self.watch_channel_ids):
            return

        payload = build_payload(message)
        # Non-blocking concurrent dispatch so burst messages forward instantaneously
        asyncio.create_task(self.forward_payload(payload))

    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        """Monitors often post first and edit in the price / photo / link: forward those edits (VPS dedups)."""
        second = self._of_second(after)
        if not second and not should_forward_message(after, self.target_guild_id, self.watch_channel_ids):
            return
        created = _as_utc(getattr(after, "created_at", None))
        if created and datetime.now(timezone.utc) - created > EDIT_WINDOW:
            return
        if not edit_adds_deal_info(before, after):
            return
        logger.debug("Forwarding edited message %s in #%s", getattr(after, "id", "?"), getattr(after.channel, "name", "?"))
        asyncio.create_task((self.send_second if second else self.forward_payload)(build_payload(after)))

    def heartbeat_payload(self) -> dict[str, Any]:
        cutoff = time.monotonic() - 3600
        while self._forward_times and self._forward_times[0] < cutoff:
            self._forward_times.popleft()
        guild = self.get_guild(self.target_guild_id) if self.target_guild_id else None
        is_ready = getattr(self, "is_ready", None)
        return {
            "connected": bool(is_ready() if callable(is_ready) else guild is not None),
            "guild": getattr(guild, "name", "") or "",
            "channels_watched": len(self._watched_channels(guild)) if guild is not None else 0,
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "forwarded_1h": len(self._forward_times),
            "last_catch_up": self.last_catch_up,
            "ebay_fetches_1h": self._ebay_count_1h(),
            "ebay_paused_seconds": max(0, int(self.ebay_paused_until - time.monotonic())),
            "ebay_last_status": self.ebay_last_status,
            "second": self.second_status(),
            "reason": self.refused,
        }

    # ---------------------------------------------------------------- eBay jobs for the VPS
    def _ebay_count_1h(self) -> int:
        cutoff = time.monotonic() - 3600
        while self._ebay_times and self._ebay_times[0] < cutoff:
            self._ebay_times.popleft()
        return len(self._ebay_times)

    async def run_ebay_job(self, job: dict[str, Any]) -> dict[str, Any]:
        """Fetch one allowlisted eBay page politely. Returns the result body to post back."""
        url = str(job.get("url") or "")
        if not is_allowed_ebay_url(url):
            logger.warning("Refused non-eBay fetch job: %s", url[:80])
            return {"status": 403, "final_url": "", "html": ""}
        if time.monotonic() < self.ebay_paused_until or self._ebay_count_1h() >= self.ebay_per_hour:
            return {"status": 429, "final_url": "", "html": ""}  # the VPS falls back to fetching directly
        if self._ebay_last and self._ebay_last + self.ebay_min_gap > time.monotonic():
            return {"status": 429, "final_url": "", "html": ""}  # too soon: don't queue up, the VPS copes without it
        if self._ebay is None:
            # Own client so eBay's session cookies persist between searches, like a normal browser
            self._ebay = httpx.AsyncClient(timeout=12.0, headers=EBAY_HEADERS)
        self._ebay_last = time.monotonic()
        self._ebay_times.append(self._ebay_last)
        try:
            resp = await self._ebay.get(url, follow_redirects=False)
            for _ in range(3):  # a redirect is followed only to eBay: never to something on the home network
                if resp.next_request is None:
                    break
                url = str(resp.next_request.url)
                if not is_allowed_ebay_url(url):
                    logger.warning("eBay sent the reader on to another site; not followed: %s", url[:80])
                    return {"status": 403, "final_url": "", "html": ""}
                resp = await self._ebay.get(url, follow_redirects=False)
        except httpx.HTTPError as exc:
            logger.info("eBay fetch failed: %s", exc)
            return {"status": 0, "final_url": "", "html": ""}
        html = resp.text
        self.ebay_last_status = resp.status_code
        captcha = any(marker in html[:200_000].lower() for marker in EBAY_BOT_MARKERS)
        if captcha or resp.status_code in EBAY_BLOCK_STATUSES:
            pause = EBAY_BACKOFF_SECONDS[min(self.ebay_refusals, len(EBAY_BACKOFF_SECONDS) - 1)]
            self.ebay_refusals += 1
            self.ebay_paused_until = time.monotonic() + pause
            logger.warning(
                "eBay %s the home connection; pausing eBay lookups for %d h",
                "showed a captcha to" if captcha else f"refused (HTTP {resp.status_code})", pause // 3600,
            )
        elif resp.status_code == 200:
            self.ebay_refusals = 0
        return {"status": resp.status_code, "final_url": str(resp.url), "html": html}

    async def post_job_result(self, job_id: str, result: dict[str, Any]) -> bool:
        assert self._http is not None
        body = gzip.compress(json.dumps(result).encode("utf-8"))
        try:
            resp = await self._http.post(
                f"{self.jobs_url}/{job_id}/result", content=body,
                headers={"X-API-Key": self.ingest_secret, "Content-Type": "application/json", "Content-Encoding": "gzip"},
            )
            return 200 <= resp.status_code < 300
        except httpx.HTTPError as exc:
            logger.debug("Posting eBay job result failed: %s", exc)
            return False

    async def poll_jobs_once(self, wait: float = 25.0) -> int:
        """One long-poll round: fetch the VPS's queued eBay pages and post them back. Returns jobs handled."""
        if self._http is None:
            await self.setup_hook()
        assert self._http is not None
        resp = await self._http.get(
            self.jobs_url, params={"wait": wait}, headers={"X-API-Key": self.ingest_secret},
            timeout=httpx.Timeout(wait + 10, connect=5.0),
        )
        if resp.status_code != 200:
            raise httpx.HTTPStatusError(f"jobs HTTP {resp.status_code}", request=resp.request, response=resp)
        jobs = (resp.json() or {}).get("jobs") or []
        for job in jobs:
            result = await self.run_ebay_job(job)
            await self.post_job_result(str(job.get("id") or ""), result)
        return len(jobs)

    async def _jobs_loop(self) -> None:
        failures = 0
        while True:
            paused = self.ebay_paused_until - time.monotonic()
            if paused > 0:
                await asyncio.sleep(min(paused, 60))  # not polling = the VPS fetches directly meanwhile
                continue
            try:
                await self.poll_jobs_once()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                delay = min(5 * failures, 30)
                logger.debug("eBay job poll failed (%s); retrying in %ds", exc, delay)
                await asyncio.sleep(delay)

    async def send_heartbeat(self) -> bool:
        if self._http is None or not self.heartbeat_url:
            return False
        try:
            resp = await self._http.post(
                self.heartbeat_url, json=self.heartbeat_payload(),
                headers={"X-API-Key": self.ingest_secret, "Content-Type": "application/json"},
            )
            if not 200 <= resp.status_code < 300:
                return False
        except httpx.HTTPError as exc:
            logger.debug("Heartbeat failed: %s", exc)
            return False
        try:
            answer = resp.json()
        except ValueError:
            return True
        if isinstance(answer, dict) and "second_server" in answer:
            self.listen_also(answer["second_server"])
        return True

    async def tell_refused(self) -> bool:
        """Discord did not take the login: say so once. (Logging in comes before everything else, so nothing is running yet.)"""
        self.refused = LOGIN_REFUSED
        self._open_http()
        return await self.send_heartbeat()

    async def send_channel_catalogue(self) -> bool:
        """POST the channel list to the VPS (on start-up, then every 6 h; cheap, one request)."""
        guild = self.get_guild(self.target_guild_id) if self.target_guild_id else None
        if self._http is None or not self.channels_url or guild is None:
            return False
        try:
            resp = await self._http.post(
                self.channels_url,
                json={"guild": getattr(guild, "name", "") or "", "channels": channel_catalogue(guild)},
                headers={"X-API-Key": self.ingest_secret, "Content-Type": "application/json"},
            )
            ok = 200 <= resp.status_code < 300
        except httpx.HTTPError as exc:
            logger.debug("Channel list upload failed: %s", exc)
            ok = False
        if ok:
            self._catalogue_sent_at = time.monotonic()
        return ok

    async def _heartbeat_loop(self) -> None:
        while True:
            if not self._catalogue_sent_at or time.monotonic() - self._catalogue_sent_at > CATALOGUE_SECONDS:
                await self.send_channel_catalogue()
            await self.send_heartbeat()
            if (second := self.second_guild()) is not None and (not self._second_catalogue_at or time.monotonic() - self._second_catalogue_at > CATALOGUE_SECONDS):
                if await self.send_second({"guild": str(getattr(second, "name", "") or "")[:200], "channels": channel_catalogue(second)}, "/channels"):
                    self._second_catalogue_at = time.monotonic()
            self.state.save()  # debounced persistence of last forwarded ids
            await asyncio.sleep(HEARTBEAT_SECONDS)

    def _record_forward(self, payload: dict[str, Any]) -> None:
        self.last_message_at = datetime.now(timezone.utc)
        self._forward_times.append(time.monotonic())
        try:
            message_id = int(payload.get("message_id") or 0)
        except ValueError:
            return
        self.state.mark(str(payload.get("channel_id") or ""), message_id)
        self._sent[message_id] = None
        while len(self._sent) > SENT_REMEMBERED:
            del self._sent[next(iter(self._sent))]

    async def forward_payload(self, payload: dict[str, Any]) -> bool:
        """POST payload to the VPS ingest API with exponential backoff on transient failures."""
        if self._http is None:
            await self.setup_hook()
        assert self._http is not None

        # Headers are set per-request too, so an injected http_client still authenticates
        headers = {"X-API-Key": self.ingest_secret, "Content-Type": "application/json"}
        for attempt in range(1, self.max_retries + 1):
            retry_after: str | None = None
            try:
                resp = await self._http.post(self.vps_ingest_url, json=payload, headers=headers)
                if 200 <= resp.status_code < 300:
                    self._record_forward(payload)
                    logger.debug(
                        "Forwarded #%s (%d embeds) -> HTTP %d",
                        payload["channel_name"],
                        len(payload["embeds"]),
                        resp.status_code,
                    )
                    return True

                if resp.status_code in NON_RETRYABLE_STATUS:
                    logger.error(
                        "Non-retryable HTTP %d from %s: %s",
                        resp.status_code,
                        self.vps_ingest_url,
                        resp.text[:250],
                    )
                    return False

                retry_after = resp.headers.get("Retry-After") if resp.status_code in (429, 503) else None
                logger.warning(
                    "Transient HTTP %d from %s (attempt %d/%d)",
                    resp.status_code,
                    self.vps_ingest_url,
                    attempt,
                    self.max_retries,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "HTTP error forwarding #%s (attempt %d/%d): %s",
                    payload["channel_name"],
                    attempt,
                    self.max_retries,
                    exc,
                )

            if attempt < self.max_retries:
                await asyncio.sleep(backoff_delay(attempt, base=self.backoff_base, retry_after=retry_after))

        logger.error("Dropped message from #%s after %d attempts", payload["channel_name"], self.max_retries)
        return False


def default_heartbeat_url(ingest_url: str) -> str:
    """https://deals.example/api/ingest -> https://deals.example/api/forwarder/heartbeat"""
    base = ingest_url.rstrip("/")
    return base[: -len("/ingest")] + "/forwarder/heartbeat" if base.endswith("/ingest") else ""


def channel_catalogue(guild: Any) -> list[dict[str, Any]]:
    """Every readable text channel (id, name, category) so the VPS can pick which ones are worth analysing."""
    out = []
    for ch in list(getattr(guild, "text_channels", []) or [])[:3000]:
        out.append({
            "id": str(getattr(ch, "id", "") or ""),
            "name": str(getattr(ch, "name", "") or "")[:200],
            "category": str(getattr(getattr(ch, "category", None), "name", "") or "")[:200],
            "position": int(getattr(ch, "position", 0) or 0),
        })
    return out


def default_channels_url(ingest_url: str) -> str:
    """https://deals.example/api/ingest -> https://deals.example/api/forwarder/channels"""
    base = ingest_url.rstrip("/")
    return base[: -len("/ingest")] + "/forwarder/channels" if base.endswith("/ingest") else ""


def default_second_url(ingest_url: str) -> str:
    """https://deals.example/api/ingest -> https://deals.example/api/forwarder/second"""
    base = ingest_url.rstrip("/")
    return base[: -len("/ingest")] + "/forwarder/second" if base.endswith("/ingest") else ""


def default_jobs_url(ingest_url: str) -> str:
    """https://deals.example/api/ingest -> https://deals.example/api/forwarder/jobs"""
    base = ingest_url.rstrip("/")
    return base[: -len("/ingest")] + "/forwarder/jobs" if base.endswith("/ingest") else ""


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        logger.critical("Missing required environment variable: %s", name)
        sys.exit(1)
    return value


async def run(client: ReadOnlyForwarderClient, token: str, stop: asyncio.Event) -> None:
    """Listen until we are stopped. When Discord refuses the login, say so and wait: systemd starts us again as soon as we end, and a login
    that is refused every ten seconds looks like an attack. A restart by hand ends the waiting, so a new token works at once."""
    try:
        await client.start(token)  # strictly read-only: never touch presence or status
    except discord.LoginFailure:
        logger.critical("Discord does not accept this login any more. Log in to the account yourself first, then put a new DISCORD_USER_TOKEN "
                        "into .env and restart. Next try in %d minutes.", REFUSED_WAIT_SECONDS // 60)
        await client.tell_refused()
        try:
            await asyncio.wait_for(stop.wait(), REFUSED_WAIT_SECONDS)
        except asyncio.TimeoutError:
            pass
        await client.close()


def main() -> None:
    token = _require_env("DISCORD_USER_TOKEN")
    target_guild_id = int(_require_env("TARGET_GUILD_ID"))
    vps_ingest_url = _require_env("VPS_INGEST_URL")
    ingest_secret = _require_env("INGEST_SECRET")
    watch_channel_ids = parse_channel_allowlist(os.getenv("WATCH_CHANNEL_IDS", ""))
    state_path = Path(os.getenv("STATE_PATH", "").strip() or Path(__file__).resolve().parent / "state.json")

    client = ReadOnlyForwarderClient(
        target_guild_id=target_guild_id,
        watch_channel_ids=watch_channel_ids,
        vps_ingest_url=vps_ingest_url,
        ingest_secret=ingest_secret,
        state_path=state_path,
        heartbeat_url=os.getenv("VPS_HEARTBEAT_URL", "").strip() or default_heartbeat_url(vps_ingest_url),
        channels_url=default_channels_url(vps_ingest_url),
        second_url=default_second_url(vps_ingest_url),
        jobs_url=default_jobs_url(vps_ingest_url) if os.getenv("EBAY_VIA_HOME", "true").strip().lower() not in ("0", "false", "no") else "",
        ebay_per_hour=int(os.getenv("EBAY_FETCH_PER_HOUR", "20") or 20),
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    stop = asyncio.Event()

    def _handle_shutdown() -> None:
        logger.info("Shutdown signal received, closing Discord client...")
        stop.set()
        loop.create_task(client.close())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_shutdown)
        except NotImplementedError:
            pass

    try:
        loop.run_until_complete(run(client, token, stop))
    except KeyboardInterrupt:
        loop.run_until_complete(client.close())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
