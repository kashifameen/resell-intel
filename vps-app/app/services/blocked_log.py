"""Keeps the posts we blocked or could not price, so the filters can be checked the next day.

Only posts from watched channels: skipped channels, admin-ignored channels and repeats of a post already checked are
left out. Names, @mentions and email addresses are removed, and plain chat without a link is never kept.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select

from app.models import BlockedPost

logger = logging.getLogger(__name__)

NOT_KEPT = {"not_watched", "ignored_channel", "duplicate_24h", "raffle", "invitation_told"}
KEEP_DAYS = 14
PER_CHANNEL_REASON = 40  # different posts a day; the busiest scraper must not crowd out the rest
FEWER = {"ordinary_shoes": 15}  # thousands a day in fifty channels: a sample is enough to find what was left out by mistake
PER_DAY = 3000
_PEOPLE_RE = re.compile(r"<[@#][^>]*>|(?<![\w/.])@[\w.]{2,}|\b[\w.+-]{1,64}@[\w-]{1,63}\.[\w.-]{1,190}\b")


def tidy(text: str) -> str:
    return _PEOPLE_RE.sub("…", text or "").strip()


class BlockedLog:
    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory
        self.stats: Counter = Counter()
        self._cleaned = ""

    def add(self, channel: str, reason: str, title: str, text: str, why: str = "") -> None:
        """Remember one post. Never raises: a problem here must not stop a post being handled."""
        if reason in NOT_KEPT or (reason == "non_product_chatter" and "http" not in text):
            return
        now = datetime.now(timezone.utc)
        day, title = now.strftime("%Y-%m-%d"), " ".join(tidy(title).split())[:200]
        mark = hashlib.sha1(f"{channel}|{reason}|{(title or text[:200]).lower()}".encode()).hexdigest()
        try:
            with self.session_factory() as db:
                if self._cleaned != day:
                    db.execute(delete(BlockedPost).where(BlockedPost.day < (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")))
                    self._cleaned = day
                row = db.execute(select(BlockedPost).where(BlockedPost.day == day, BlockedPost.fingerprint == mark)).scalar_one_or_none()
                if row is not None:
                    row.times += 1
                    row.last_at = now
                else:
                    today = select(func.count(BlockedPost.id)).where(BlockedPost.day == day)
                    same = today.where(BlockedPost.channel == channel[:120], BlockedPost.reason == reason[:40])
                    if db.execute(same).scalar_one() >= FEWER.get(reason, PER_CHANNEL_REASON) or db.execute(today).scalar_one() >= PER_DAY:
                        self.stats["over_the_limit"] += 1
                    else:
                        db.add(BlockedPost(day=day, fingerprint=mark, channel=channel[:120], reason=reason[:40], why=why[:120],
                                           title=title, text=tidy(text)[:1500], last_at=now))
                        self.stats["kept"] += 1
                db.commit()
        except Exception as exc:
            self.stats["failed"] += 1
            logger.warning("Could not keep a blocked post: %s", exc)

    def report(self, day: str = "", reason: str = "", channel: str = "", limit: int = 100, offset: int = 0) -> dict:
        """One UTC day of blocked posts (yesterday unless told otherwise): totals first, then the posts."""
        day = day or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        query = select(BlockedPost).where(BlockedPost.day == day)
        if reason:
            query = query.where(BlockedPost.reason == reason)
        if channel:
            query = query.where(BlockedPost.channel.contains(channel, autoescape=True))
        with self.session_factory() as db:
            rows = db.execute(query.order_by(BlockedPost.reason, BlockedPost.channel, BlockedPost.id)).scalars().all()
        groups = Counter((r.reason, r.channel) for r in rows)
        limit, offset = min(max(limit, 1), 300), max(offset, 0)
        return {
            "day": day, "total": len(rows), "by_reason": dict(Counter(r.reason for r in rows).most_common()),
            "by_reason_and_channel": [{"reason": k[0], "channel": k[1], "posts": n} for k, n in groups.most_common()],
            "offset": offset, "since_restart": dict(self.stats),
            "posts": [{"reason": r.reason, "why": r.why, "channel": r.channel, "title": r.title, "times": r.times,
                       "at": r.last_at.isoformat(timespec="seconds"), "text": r.text} for r in rows[offset:offset + limit]],
        }
