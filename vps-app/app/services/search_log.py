"""A record of what every paid eBay search bought: which channel's post it was for, and what came of it.

services/search_guard.py only counts today's searches, so "which channels are worth their searches" could not be answered
afterwards. This only writes down what happened. It never decides anything, and it never holds up a post or an alert: rows
are written in the background, and a problem here is ignored.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, insert

from app.models import SearchEvent
from app.services.product_memory import post_title
from app.services.search_guard import OVER_CAP, RESERVED, bucket, is_strict

logger = logging.getLogger("resell-intel.search-log")

WON, PRICED, NO_PRICE, REFUSED, LAST_LOOK, HOLDING = "won", "priced", "no_price", "refused", "last_look", "holding"
KEEP_DAYS = 400
KEEP_REFUSED_DAYS = 30  # posts that were not searched for: only there to replay looser limits
REFUSED_A_DAY = 1_000
MAX_WAITING = 2_000


class SearchLog:
    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory
        self.stats: Counter = Counter()
        self._waiting: list[dict] = []
        self._lock, self._writing = threading.Lock(), threading.Lock()
        self._cleaned = ""
        self._refused = ("", 0)

    def add(self, channel: str, title: str, searches: int, outcome: str, *, reason: str = "", deal_id: str = "",
            favoured: bool = False, now: datetime | None = None) -> None:
        """Remember one check. Never raises and never waits for the database."""
        try:
            now = now or datetime.now(timezone.utc)
            if outcome == REFUSED:
                day, count = self._refused
                count = count + 1 if day == now.strftime("%Y-%m-%d") else 1
                self._refused = (now.strftime("%Y-%m-%d"), count)
                if count > REFUSED_A_DAY:
                    return
            with self._lock:
                if len(self._waiting) >= MAX_WAITING:
                    return
                self._waiting.append({"at": now, "channel": bucket(channel or "")[:120], "title": " ".join((title or "").split())[:200],
                                      "searches": max(0, int(searches)), "outcome": outcome, "reason": (reason or "")[:40],
                                      "deal_id": (deal_id or "")[:32], "favoured": bool(favoured)})
            try:
                asyncio.get_running_loop().run_in_executor(None, self.flush)
            except RuntimeError:  # called outside the event loop
                self.flush()
        except Exception as exc:
            self.stats["failed"] += 1
            logger.debug("Could not note a search: %s", exc)

    def add_lead(self, lead, deal, is_favoured=None) -> None:
        """What a post's price check came to, once everything about it is done."""
        searches, why = getattr(lead, "searches", 0), getattr(lead, "not_priced", "") or ""
        if searches > 0:
            outcome = (WON if deal.qualified else PRICED) if deal is not None else NO_PRICE if why and not lead.no_profit else PRICED
        elif why in (OVER_CAP, RESERVED) and deal is None and not is_strict(lead.channel_name):  # a shop's listing is tried again by itself
            outcome = REFUSED
        else:
            return
        title = deal.title if deal is not None else post_title(lead.unified_text)
        self.add(lead.channel_name, title, searches, outcome, reason=why, deal_id=deal.id if deal is not None else "",
                 favoured=is_favoured is not None and is_favoured(lead.channel_name, title))

    def flush(self) -> None:
        with self._writing:
            with self._lock:
                rows, self._waiting = self._waiting, []
            if not rows:
                return
            try:
                with self.session_factory() as db:
                    db.execute(insert(SearchEvent), rows)
                    now = datetime.now(timezone.utc)
                    if self._cleaned != now.strftime("%Y-%m-%d"):
                        self._cleaned = now.strftime("%Y-%m-%d")
                        db.execute(delete(SearchEvent).where(SearchEvent.at < now - timedelta(days=KEEP_DAYS)))
                        db.execute(delete(SearchEvent).where(SearchEvent.outcome == REFUSED, SearchEvent.at < now - timedelta(days=KEEP_REFUSED_DAYS)))
                    db.commit()
                self.stats["kept"] += len(rows)
            except Exception as exc:
                self.stats["failed"] += 1
                logger.warning("Could not save the search log: %s", exc)

    def status(self) -> dict:
        return dict(self.stats)
