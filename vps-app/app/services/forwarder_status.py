"""Is the Discord forwarder alive? Heartbeats + ingest activity, and an admin alert when it goes quiet."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

logger = logging.getLogger("resell-intel.forwarder")

STALE_AFTER = timedelta(minutes=5)  # shown red in Settings
ALERT_AFTER = timedelta(minutes=15)  # push the admin
CHECK_EVERY_SECONDS = 60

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
    """In-memory: the forwarder beats every 60s, so a VPS restart only forgets for a minute."""

    def __init__(self, alert: AlertFn | None = None) -> None:
        self.alert = alert
        self.last_heartbeat_at: datetime | None = None
        self.heartbeat: dict[str, Any] = {}
        self.last_ingest_at: datetime | None = None
        self._ingests: deque[datetime] = deque()
        self.offline_alerted = False
        self._task: asyncio.Task | None = None

    # ---------------------------------------------------------------- inputs
    def record_heartbeat(self, payload: dict[str, Any], now: datetime | None = None) -> None:
        self.last_heartbeat_at = now or _utcnow()
        allowed = ("connected", "guild", "channels_watched", "last_message_at", "forwarded_1h", "last_catch_up",
                   "ebay_fetches_1h", "ebay_paused_seconds", "ebay_last_status", "second")
        self.heartbeat = {k: payload.get(k) for k in allowed}

    def record_ingest(self, now: datetime | None = None) -> None:
        now = now or _utcnow()
        self.last_ingest_at = now
        self._ingests.append(now)
        self._trim(now)

    def _trim(self, now: datetime) -> None:
        while self._ingests and now - self._ingests[0] > timedelta(hours=1):
            self._ingests.popleft()

    # ---------------------------------------------------------------- outputs
    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or _utcnow()
        self._trim(now)
        beat_age = now - self.last_heartbeat_at if self.last_heartbeat_at else None
        healthy = bool(beat_age is not None and beat_age <= STALE_AFTER and self.heartbeat.get("connected"))
        return {
            "connected": healthy,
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
        """Alert once when heartbeats stop for ALERT_AFTER, once more when they resume.

        Never alerts before the first heartbeat since boot, so a forwarder that predates heartbeats stays quiet.
        """
        now = now or _utcnow()
        if self.last_heartbeat_at is None:
            return None
        silent = now - self.last_heartbeat_at
        event: str | None = None
        if silent >= ALERT_AFTER and not self.offline_alerted:
            self.offline_alerted = True
            event = "offline"
            title, body = "Discord forwarder offline", (
                f"No heartbeat from the Discord forwarder for {int(silent.total_seconds() // 60)} min. "
                "New deals aren't coming in. Check the Proxmox LXC (systemctl status discord-forwarder)."
            )
        elif silent < STALE_AFTER and self.offline_alerted:
            self.offline_alerted = False
            event = "recovered"
            title, body = "Discord forwarder back online", "Heartbeats resumed; it catches up on missed messages automatically."
        if event:
            logger.warning("Forwarder %s", event)
            if self.alert is not None:
                try:
                    await self.alert(title, body)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("Forwarder alert failed: %s", exc)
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
