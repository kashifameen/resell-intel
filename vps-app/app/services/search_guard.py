"""Decides whether a Discord post may use a paid eBay search, so they go where the wins are (user, 23 Dec).

One burst of designer clothes used 200 searches in minutes, and #70-90-discount had none of its 230 checks win.

* Dead ends: a product whose sales could not be used is not searched again for a week. Proven channels and hyped
  products (new releases gain sales quickly) are tried again after a day.
* Hourly caps per channel, over the last 60 minutes. A channel named in ``channel_search_caps`` is held strictly to its
  number, whatever it posts, and never gets a second search for one post.
* Reserve: most of each day's searches are kept for proven channels and hyped products.

Counts are kept on disk, so an update does not hand a capped channel a fresh hour.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete

from app.models import SearchMiss
from app.services import ebay_uk
from app.services.channel_picker import plain_channel_name
from app.services.prefilter import is_hype

logger = logging.getLogger("resell-intel.search-guard")

RULES = 1  # raise this when title matching improves: every remembered dead end is then tried again
OVER_CAP, RESERVED, DEAD_END = "search_cap_reached", "searches_kept_for_winners", "no_usable_sales_before"


def read_caps(text: str) -> dict[str, int]:
    caps = {}
    for part in (text or "").split(","):
        name, _, number = part.rpartition(":")
        if plain_channel_name(name) and number.strip().isdigit():
            caps[plain_channel_name(name)] = int(number)
    return caps


class SearchGuard:
    def __init__(self, settings, session_factory, is_proven=lambda name: False, clock=time.time) -> None:
        self.settings, self.session_factory = settings, session_factory
        self.is_proven, self._clock = is_proven, clock
        self.caps = read_caps(settings.channel_search_caps)
        self.path = Path(settings.version_file_path).with_name("search_guard.json")
        self.stats: Counter = Counter()
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
            self._data["recent"], self._data["today"], self._data["day"]
        except (OSError, ValueError, KeyError, TypeError):
            self._data = {"day": "", "today": {}, "recent": []}

    # ---- caps and reserve ------------------------------------------------------------------------------------
    def _favoured(self, channel: str, title: str) -> bool:
        return self.is_proven(channel) or is_hype(title)

    def cap(self, channel: str, title: str = "") -> int:
        fixed = self.caps.get(plain_channel_name(channel))
        if fixed is not None:
            return fixed
        return self.settings.search_cap_favoured if self._favoured(channel, title) else self.settings.search_cap_other

    def _roll(self) -> None:
        now = self._clock()
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if self._data["day"] != day:
            self._data.update(day=day, today={})
        self._data["recent"] = [r for r in self._data["recent"] if now - r[0] < 3600]

    def last_hour(self, channel: str) -> int:
        self._roll()
        name = plain_channel_name(channel)
        return sum(1 for r in self._data["recent"] if r[1] == name)

    def spend(self, channel: str, title: str, *, second: bool = False) -> str:
        """"" and the search is counted, or why this post may not have one."""
        name, why = plain_channel_name(channel), ""
        if self.last_hour(channel) >= self.cap(channel, title) or (second and name in self.caps):
            why = OVER_CAP
        elif not self._favoured(channel, title) and not ebay_uk.COMPSAPI.has_spare():
            why = RESERVED
        if why:
            self.stats[why if not second else "second_search_refused"] += 1
            return why
        self._data["recent"].append([round(self._clock()), name])
        self._data["today"][name] = self._data["today"].get(name, 0) + 1
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not record search counts: %s", exc)
        return ""

    # ---- dead ends -------------------------------------------------------------------------------------------
    @staticmethod
    def _key(product: str) -> str:
        return hashlib.sha1(f"{RULES}|{product}".encode()).hexdigest()

    def is_dead_end(self, product: str, could_profit=lambda best: False) -> bool:
        """False again once the price has dropped so far that the best sale seen last time would now make a profit."""
        with self.session_factory() as db:
            row = db.get(SearchMiss, self._key(product))
            if row is None or row.until.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc) \
                    or (row.best_gbp is not None and could_profit(row.best_gbp)):
                return False
        self.stats[DEAD_END] += 1
        return True

    def remember_dead_end(self, product: str, channel: str, title: str, *, thorough: bool = True,
                          best: float | None = None) -> None:
        """``thorough``: every search was tried. If one was held back, the product gets another go tomorrow."""
        days = 7 if thorough and not self._favoured(channel, title) else 1
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            db.execute(delete(SearchMiss).where(SearchMiss.until < now))
            db.merge(SearchMiss(key=self._key(product), title=title[:200], until=now + timedelta(days=days),
                                best_gbp=best))
            db.commit()
        self.stats["dead_ends_noted"] += 1

    def status(self) -> dict:
        self._roll()
        top = sorted(self._data["today"].items(), key=lambda kv: -kv[1])
        return {"today_by_channel": dict(top[:8]), "last_hour": dict(Counter(r[1] for r in self._data["recent"]).most_common(8)),
                "fixed_caps": self.caps, "since_start": dict(self.stats)}
