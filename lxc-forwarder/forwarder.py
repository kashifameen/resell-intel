"""Strictly read-only Discord monitor forwarder for Proxmox LXC.

Connects to Discord using a secondary burner user token via discord.py-self,
listens to messages in a single target guild (and optional channel allowlist),
extracts plain text + full rich embeds, and POSTs JSON payloads to the VPS
deal-ingestion endpoint.

NEVER sends messages, adds reactions, or modifies presence.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import signal
import sys
from datetime import datetime, timezone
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
        "message_id": str(getattr(message, "id", "") or ""),
        "content": (getattr(message, "content", None) or "").strip(),
        "embeds": embeds,
        "attachments": attachments,
        "timestamp": timestamp,
    }


NON_RETRYABLE_STATUS = {400, 401, 403, 404, 413, 422}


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
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.target_guild_id = target_guild_id
        self.watch_channel_ids = watch_channel_ids
        self.vps_ingest_url = vps_ingest_url
        self.ingest_secret = ingest_secret
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._owns_http_client = http_client is None
        self._http: httpx.AsyncClient | None = http_client

    async def setup_hook(self) -> None:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=5.0),
                headers={
                    "X-API-Key": self.ingest_secret,
                    "Content-Type": "application/json",
                    "User-Agent": "resell-intel-forwarder/1.0",
                },
            )

    async def close(self) -> None:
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

    async def on_message(self, message: discord.Message) -> None:
        if not should_forward_message(message, self.target_guild_id, self.watch_channel_ids):
            return

        payload = build_payload(message)
        # Non-blocking concurrent dispatch so burst messages forward instantaneously
        asyncio.create_task(self.forward_payload(payload))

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


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        logger.critical("Missing required environment variable: %s", name)
        sys.exit(1)
    return value


def main() -> None:
    token = _require_env("DISCORD_USER_TOKEN")
    target_guild_id = int(_require_env("TARGET_GUILD_ID"))
    vps_ingest_url = _require_env("VPS_INGEST_URL")
    ingest_secret = _require_env("INGEST_SECRET")
    watch_channel_ids = parse_channel_allowlist(os.getenv("WATCH_CHANNEL_IDS", ""))

    client = ReadOnlyForwarderClient(
        target_guild_id=target_guild_id,
        watch_channel_ids=watch_channel_ids,
        vps_ingest_url=vps_ingest_url,
        ingest_secret=ingest_secret,
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _handle_shutdown() -> None:
        logger.info("Shutdown signal received, closing Discord client...")
        loop.create_task(client.close())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_shutdown)
        except NotImplementedError:
            pass

    try:
        # Strict read-only: never touch presence or status
        loop.run_until_complete(client.start(token))
    except KeyboardInterrupt:
        loop.run_until_complete(client.close())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
