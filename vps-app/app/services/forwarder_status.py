"""Is the Discord forwarder alive, and does it still see anything? Heartbeats + ingest activity, and an admin alert when not.

On 30 Dec 2026 its Discord account lost the main server. It stayed online and connected, so for two hours nothing said that no post came in.
Two hours later Discord no longer took its login, and the app only knew that no heartbeat came."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger("resell-intel.forwarder")

STALE_AFTER = timedelta(minutes=5)  # shown red in Settings
ALERT_AFTER = timedelta(minutes=15)  # push the admin
NO_CHANNELS_AFTER = timedelta(minutes=10)  # online, but without a single channel: not a server that is just loading
CUT_OFF_AFTER = timedelta(minutes=10)  # it reports in, but has no connection to Discord
ONLINE_FOR = timedelta(minutes=10)  # so long without a break before "no posts" says anything: after hours off, the first post takes a moment
STANDS_IN_AFTER = timedelta(minutes=2)  # ... and long enough to read the second server for deals meanwhile
NO_POSTS_AFTER = timedelta(hours=2)  # the monitors post several times a minute, day and night
CHECK_EVERY_SECONDS = 60

REFUSED = "login_refused"  # what the reader says in its heartbeat when Discord does not take its login (lxc-forwarder/forwarder.py)

# A phone shows 240 characters
SEES_NOTHING = {
    "no_channels": ("Discord reader sees no channels", "It is online, but its Discord account no longer sees the server, so no posts come in. Open Discord with that account: "
                    "is the server still in its list? The membership may have ended, or the account was removed."),
    "not_connected": ("Discord reader has no connection to Discord", "It runs and reports in, but it has not been connected to Discord for ten minutes, so no posts come in. "
                      "Its log at home says why: journalctl -u discord-forwarder -n 30"),
    REFUSED: ("Discord refused the reader's login", "No posts come in. First log in to that Discord account yourself and see whether Discord asks for something or has locked it. "
              "Only then put a new token into the reader's .env at home and restart it."),
    "no_posts": ("No Discord posts for 2 hours", "The Discord reader is online, but no post has come in. Open Discord with its account and look whether the monitor channels still show new posts."),
}

AlertFn = Callable[[str, str], Awaitable[Any]]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ago(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds < 90:
        return "just now" if seconds < 45 else "1 min ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


class ForwarderMonitor:
    """In memory: the forwarder beats every 60s, so a VPS restart only forgets for a minute. The last post and what was told already are kept
    in a small file: a restart in the middle of an outage must neither tell it again nor start the two hours anew."""

    def __init__(self, alert: AlertFn | None = None, path: Path | None = None) -> None:
        self.alert = alert
        self.path = path
        self.last_heartbeat_at: datetime | None = None
        self.heartbeat: dict[str, Any] = {}
        self.last_ingest_at: datetime | None = None
        self._ingests: deque[datetime] = deque()
        self.offline_alerted = False
        self.blind_alerted = False
        self.refused_alerted = False
        self._first_heartbeat_at: datetime | None = None
        self._no_channels_since: datetime | None = None
        self._online_since: datetime | None = None
        self._cut_off_since: datetime | None = None
        self._task: asyncio.Task | None = None
        self._kept: dict[str, Any] = {}
        self._load()

    # ---------------------------------------------------------------- what a restart keeps
    def _load(self) -> None:
        if self.path is None:
            return
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8"))
            at = datetime.fromisoformat(kept["last_ingest_at"]) if kept.get("last_ingest_at") else None
            self.last_ingest_at = at if at is None or at.tzinfo else at.replace(tzinfo=timezone.utc)
            self.offline_alerted, self.blind_alerted, self.refused_alerted = (kept.get(k) is True for k in ("offline", "blind", "refused"))
            self._kept = kept
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Could not read what was told about the forwarder: %s", exc)

    def _save(self) -> None:
        now = {"last_ingest_at": self.last_ingest_at.isoformat() if self.last_ingest_at else None, "offline": self.offline_alerted, "blind": self.blind_alerted, "refused": self.refused_alerted}
        if self.path is None or now == self._kept:
            return
        self._kept = now  # (tried once for each change: a full disk would otherwise fill the log)
        try:
            scratch = self.path.with_suffix(".tmp")
            scratch.write_text(json.dumps(now), encoding="utf-8")
            scratch.replace(self.path)
        except OSError as exc:
            logger.warning("Could not keep what was told about the forwarder: %s", exc)

    # ---------------------------------------------------------------- inputs
    def record_heartbeat(self, payload: dict[str, Any], now: datetime | None = None) -> None:
        before, self.last_heartbeat_at = self.last_heartbeat_at, now or _utcnow()
        allowed = ("connected", "guild", "channels_watched", "last_message_at", "forwarded_1h", "last_catch_up",
                   "ebay_fetches_1h", "ebay_paused_seconds", "ebay_last_status", "second", "reason")
        self.heartbeat = {k: payload.get(k) for k in allowed}
        self._first_heartbeat_at = self._first_heartbeat_at or self.last_heartbeat_at
        if payload.get("connected") and payload.get("channels_watched") == 0:
            self._no_channels_since = self._no_channels_since or self.last_heartbeat_at
        else:
            self._no_channels_since = None
        unbroken = before is not None and self.last_heartbeat_at - before <= STALE_AFTER
        connected, refused = bool(payload.get("connected")), payload.get("reason") == REFUSED
        self._online_since = (unbroken and self._online_since or self.last_heartbeat_at) if connected else None
        self._cut_off_since = (unbroken and self._cut_off_since or self.last_heartbeat_at) if not connected and not refused else None

    def record_ingest(self, now: datetime | None = None) -> None:
        now = now or _utcnow()
        self.last_ingest_at = now
        self._ingests.append(now)
        self._trim(now)

    def _trim(self, now: datetime) -> None:
        while self._ingests and now - self._ingests[0] > timedelta(hours=1):
            self._ingests.popleft()

    # ---------------------------------------------------------------- outputs
    def _online(self, now: datetime) -> bool:
        return self.last_heartbeat_at is not None and now - self.last_heartbeat_at <= STALE_AFTER and bool(self.heartbeat.get("connected"))

    def main_is_gone(self, now: datetime | None = None) -> bool:
        """The forwarder is online, but nothing of the main server comes in: the second one stands in for it."""
        now = now or _utcnow()
        lost = self._online(now) and self._no_channels_since is not None and now - self._no_channels_since >= STANDS_IN_AFTER
        return lost or self.sees_nothing(now) in ("no_channels", "no_posts")

    def sees_nothing(self, now: datetime | None = None) -> str:
        """Why no post can come in although the forwarder reports in: a key of SEES_NOTHING, or "". """
        now = now or _utcnow()
        if self.heartbeat.get("reason") == REFUSED:
            return REFUSED  # it says so once and then waits: true until it says something else
        if self.last_heartbeat_at is not None and now - self.last_heartbeat_at <= STALE_AFTER and self._cut_off_since is not None and now - self._cut_off_since >= CUT_OFF_AFTER:
            return "not_connected"
        if not self._online(now):
            return ""
        if self._no_channels_since is not None and now - self._no_channels_since >= NO_CHANNELS_AFTER:
            return "no_channels"
        last = self.last_ingest_at or self._first_heartbeat_at or now
        return "no_posts" if now - last >= NO_POSTS_AFTER and self._online_since is not None and now - self._online_since >= ONLINE_FOR else ""

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or _utcnow()
        self._trim(now)
        beat_age = now - self.last_heartbeat_at if self.last_heartbeat_at else None
        healthy = bool(beat_age is not None and beat_age <= STALE_AFTER and self.heartbeat.get("connected"))
        return {
            "connected": healthy,
            "sees_nothing": self.sees_nothing(now),
            "last_heartbeat_at": self.last_heartbeat_at.isoformat() if self.last_heartbeat_at else None,
            "last_heartbeat_ago": _ago(beat_age) if beat_age is not None else None,
            "guild": self.heartbeat.get("guild") or "",
            "channels_watched": self.heartbeat.get("channels_watched"),
            "last_message_at": self.heartbeat.get("last_message_at"),
            "forwarded_1h": self.heartbeat.get("forwarded_1h"),
            "last_catch_up": self.heartbeat.get("last_catch_up") or {},
            "ebay_fetches_1h": self.heartbeat.get("ebay_fetches_1h") or 0,
            "ebay_paused_seconds": self.heartbeat.get("ebay_paused_seconds") or 0,
            "ebay_last_status": self.heartbeat.get("ebay_last_status"),
            "second": self.heartbeat.get("second") or {},
            "last_ingest_at": self.last_ingest_at.isoformat() if self.last_ingest_at else None,
            "last_ingest_ago": _ago(now - self.last_ingest_at) if self.last_ingest_at else None,
            "ingested_1h": len(self._ingests),
            "heartbeat_seen": self.last_heartbeat_at is not None,
        }

    async def check(self, now: datetime | None = None) -> str | None:
        """Alert once when heartbeats stop for ALERT_AFTER, once more when they resume. The same when it is online but sees nothing,
        and when Discord refuses its login (at once: that does not mend itself, and the silence after it is no news).

        Never alerts before the first heartbeat since boot, so a forwarder that predates heartbeats stays quiet.
        """
        now = now or _utcnow()
        if self.last_heartbeat_at is None:
            return None
        silent, why = now - self.last_heartbeat_at, self.sees_nothing(now)
        event: str | None = None
        if why == REFUSED:
            if not self.refused_alerted:
                self.refused_alerted = True
                event, (title, body) = why, SEES_NOTHING[why]
        elif silent >= ALERT_AFTER and not self.offline_alerted:
            self.offline_alerted = True
            event = "offline"
            title, body = "Discord forwarder offline", (
                f"No heartbeat from the Discord forwarder for {int(silent.total_seconds() // 60)} min. "
                "New deals aren't coming in. Check the Proxmox LXC (systemctl status discord-forwarder)."
            )
        elif silent < STALE_AFTER and self.heartbeat.get("connected") and (self.offline_alerted or self.refused_alerted):
            self.offline_alerted = self.refused_alerted = False
            event = "recovered"
            title, body = "Discord forwarder back online", (
                "Heartbeats resumed; it catches up on missed messages automatically." if self.heartbeat.get("channels_watched") != 0 else
                "It is connected to Discord again, but it sees no channels yet, so no posts come in."
            )
        elif why and not self.blind_alerted:
            self.blind_alerted = True
            event, (title, body) = why, SEES_NOTHING[why]
        elif self.blind_alerted and not why and silent < STALE_AFTER and self.last_ingest_at is not None and now - self.last_ingest_at < STALE_AFTER:
            self.blind_alerted = False
            event, title, body = "seeing", "Discord posts are coming in again", "The Discord reader sees the server's channels again."
        if event:
            logger.warning("Forwarder %s", event)
            if self.alert is not None:
                try:
                    await self.alert(title, body)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("Forwarder alert failed: %s", exc)
        self._save()
        return event

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="forwarder-watchdog")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY_SECONDS)
            await self.check()
