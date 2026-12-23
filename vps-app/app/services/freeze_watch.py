"""Notices when the app stops responding, and which of its own code it was stuck in (shown on /health).

Everything runs on one event loop, so one slow piece of code holds up every page and every alert. A small thread checks
that the loop still ticks; when it has not for a while it notes the function being run. Names of functions only.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections import Counter

STUCK_SECONDS = 1.0
CHECK_SECONDS = 0.25


class FreezeWatch:
    def __init__(self) -> None:
        self.freezes = 0
        self.longest = 0.0
        self.frozen_total = 0.0
        self.where: Counter = Counter()
        self._started = self._tick = time.monotonic()
        self._thread_id = 0
        self._task: asyncio.Task | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._thread_id, self._started = threading.get_ident(), time.monotonic()
        self._tick = self._started
        self._stop.clear()
        self._task = asyncio.create_task(self._beat(), name="freeze-watch")
        threading.Thread(target=self._watch, name="freeze-watch", daemon=True).start()

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _beat(self) -> None:
        while True:
            now = time.monotonic()
            late = now - self._tick - CHECK_SECONDS
            if late >= STUCK_SECONDS:
                self.freezes += 1
                self.frozen_total += late
                self.longest = max(self.longest, late)
            self._tick = now
            await asyncio.sleep(CHECK_SECONDS)

    def _watch(self) -> None:
        while not self._stop.wait(CHECK_SECONDS):
            if time.monotonic() - self._tick >= STUCK_SECONDS + CHECK_SECONDS:
                self.where[self._running()] += 1
                if len(self.where) > 200:
                    self.where = Counter(dict(self.where.most_common(50)))

    def _running(self) -> str:
        """The app's own innermost functions on the loop's thread right now, e.g. "ingest._handle > product_memory._match"."""
        frame, found = sys._current_frames().get(self._thread_id), []
        while frame is not None and len(found) < 3:
            name = frame.f_globals.get("__name__", "")
            if name.startswith("app.") and name != __name__:
                found.append(f"{name.rsplit('.', 1)[-1]}.{frame.f_code.co_name}")
            frame = frame.f_back
        return " > ".join(reversed(found)) or "outside the app's code"

    def status(self) -> dict:
        up = max(time.monotonic() - self._started, 1.0)
        return {"freezes": self.freezes, "longest_s": round(self.longest, 1), "frozen_pct": round(100 * self.frozen_total / up, 1),
                "up_minutes": round(up / 60), "stuck_in": dict(self.where.most_common(8))}
