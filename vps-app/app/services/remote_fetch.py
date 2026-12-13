"""Fetch eBay pages through the Proxmox LXC (home connection): the LXC long-polls for jobs, posts the HTML back.

The VPS never connects to the LXC. Only www.ebay.co.uk URLs are ever handed out, so the home connection can't be
used to fetch anything else (the forwarder enforces the same allowlist).
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections import Counter, deque
from dataclasses import dataclass
from urllib.parse import urlparse

logger = logging.getLogger("resell-intel.remote-fetch")

ALLOWED_HOSTS = ("www.ebay.co.uk",)
ONLINE_WINDOW_SECONDS = 60  # the forwarder re-polls at least every ~25s
JOB_TTL_SECONDS = 60


def is_allowed_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_HOSTS


@dataclass
class RemoteResult:
    status: int
    final_url: str
    html: str


class RemoteFetchBroker:
    def __init__(self, *, online_window: float = ONLINE_WINDOW_SECONDS) -> None:
        self.online_window = online_window
        self._queue: asyncio.Queue[tuple[str, str, float]] | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self.last_poll_at: float | None = None
        self.paused_until: float = 0.0  # set from the forwarder's heartbeat after an eBay captcha
        self._events: deque[tuple[float, str]] = deque()

    # The queue binds to the running loop, so create it lazily (tests and the app use different loops)
    def _q(self) -> asyncio.Queue:
        if self._queue is None:
            self._queue = asyncio.Queue()
        return self._queue

    @property
    def online(self) -> bool:
        now = time.monotonic()
        return (
            self.last_poll_at is not None
            and now - self.last_poll_at <= self.online_window
            and now >= self.paused_until
        )

    def record(self, event: str) -> None:
        now = time.monotonic()
        self._events.append((now, event))
        while self._events and now - self._events[0][0] > 3600:
            self._events.popleft()

    def stats(self) -> dict[str, int]:
        now = time.monotonic()
        counts = Counter(e for t, e in self._events if now - t <= 3600)
        # status-coded failures (home_failed_403, direct_http_403...) plus the totals the settings page shows
        for prefix, total in (("home_failed_", "home_failed"), ("direct_http_", "direct_http_error")):
            n = sum(v for k, v in counts.items() if k.startswith(prefix))
            if n:
                counts[total] = n
        return dict(counts)

    async def fetch(self, url: str, *, timeout: float = 15.0) -> RemoteResult | None:
        """HTML for url fetched from home, or None (offline, paused, not allowed, timed out)."""
        if not is_allowed_url(url) or not self.online:
            return None
        job_id = f"j{next(self._ids)}"
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[job_id] = future
        await self._q().put((job_id, url, time.monotonic()))
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self.record("home_timeout")
            return None
        finally:
            self._pending.pop(job_id, None)

    async def next_jobs(self, *, max_jobs: int = 3, wait: float = 25.0) -> list[dict[str, str]]:
        """Long-poll for the forwarder. Jobs whose caller has already given up are dropped."""
        self.last_poll_at = time.monotonic()
        jobs: list[dict[str, str]] = []
        deadline = time.monotonic() + max(0.0, wait)
        queue = self._q()
        while len(jobs) < max_jobs:
            remaining = deadline - time.monotonic()
            try:
                if jobs or remaining <= 0:
                    job_id, url, queued_at = queue.get_nowait()
                else:
                    job_id, url, queued_at = await asyncio.wait_for(queue.get(), remaining)
            except (asyncio.QueueEmpty, asyncio.TimeoutError):
                break
            if job_id in self._pending and time.monotonic() - queued_at <= JOB_TTL_SECONDS:
                jobs.append({"id": job_id, "url": url})
        self.last_poll_at = time.monotonic()
        return jobs

    def complete(self, job_id: str, *, status: int, final_url: str, html: str) -> bool:
        future = self._pending.get(job_id)
        if future is None or future.done():
            return False
        future.set_result(RemoteResult(status=int(status), final_url=final_url, html=html))
        return True


# Module-level hook so eBay lookups find the broker without threading it through every call
_broker: RemoteFetchBroker | None = None


def set_remote_fetcher(broker: RemoteFetchBroker | None) -> None:
    global _broker
    _broker = broker


def get_remote_fetcher() -> RemoteFetchBroker | None:
    return _broker
