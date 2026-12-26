"""Every limited product a watcher found, kept so that it can be looked at in the app (/drops, "Limited Drops").

The user, 26 Dec 2026: "I'm receiving push notifications for vinyl and other new-lane drops, but I can't actually see or browse them in the
web app." So whoever finds one stores it here first and only then tells anybody, and the alert opens it here. What is not told, because as
many are made as are ordered (services/scarcity.py), is here as well and says so.

A product is its page: the same record found by the shop watcher and posted in a Discord channel is one entry.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Drop, DropItem, Raffle
from app.services.lanes import VINYL
from app.services.one_card import page_of as shop_page
from app.services.scarcity import CAPPED, UNSTATED, VAULT

logger = logging.getLogger("resell-intel.drop-items")

KEEP_DAYS = 60  # after it sold out or was last seen, as long as an alert about it is kept (services/sent_alerts.py)
MOST_SHOWN = 40  # items one alert can name in its address
LABEL, SHOP, LIMITED, UNSOLD = "label", "shop", "limited", "unsold"  # who found it: a label's own shop, a record shop, services/new_release.py (two)
_TEXTS = {"title": 300, "artist": 120, "about": 300, "shop": 160, "said": 200, "note": 300, "out_on": 10, "lane": 16, "source": 16, "edition": 12}
_LEARNT = ("said", "note", "artist", "about", "image", "cart_url", "out_on", "run_size", "closes_at")  # nothing said this time does not undo what was


def aware(when: datetime | None) -> datetime | None:
    return when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)


def page_of(ids: Iterable[int]) -> str:
    """Where an alert about these opens: the one, or all of them at the top of the page. "" for none."""
    ids = [f"i{n}" for n in ids if n][:MOST_SHOWN]
    return f"/drops?show={','.join(ids)}#drop-{ids[0]}" if ids else ""


def key_of(url: str, lane: str = "") -> str:
    """The page, and the product or colour its address names behind the "?". A record's page is one record: the shop's own list leaves out
    the "?variant=" that a channel's post has."""
    if lane == VINYL and "/products/" in (url or ""):
        url = re.sub(r"[?#].*", "", url)
    page = shop_page(url or "")
    return page.id if page is not None else ""


# "warhammer.com/en-GB/pre-orders": a channel posts it for each of the books on it
_LIST_PAGE_RE = re.compile(r"^/?(?:[a-z]{2}(?:[-_][a-z]{2})?/?)?$|/(?:pre-?orders?|new|new-in|new-releases?|coming-soon|latest|exclusives?|limited-editions?|whats-new|sale|search|shop|store)/?$|/(?:collections?|categor(?:y|ies)|c|plp)/(?!.*/products?/)[^?#]*$", re.IGNORECASE)


def _key_for(f: dict[str, Any]) -> str:
    """Its page. Of a page that lists many products, the page and the name."""
    key = key_of(f.get("url") or "", f.get("lane") or "")
    if key and f.get("source") in (LIMITED, UNSOLD) and _LIST_PAGE_RE.search(urlsplit(f["url"]).path):
        return hashlib.sha256(f"{key}:{' '.join(re.findall(r'[^\W_]+', f['title'].lower()))}".encode()).hexdigest()
    return key


def put(session_factory: sessionmaker[Session], found: list[dict[str, Any]], now: datetime | None = None) -> dict[str, int]:
    """Store what was found, or bring what is known up to date. Returns page address -> its number; nothing for what could not be stored,
    which never stops an alert."""
    now = now or datetime.now(timezone.utc)
    try:
        try:
            return _put(session_factory, found, now)
        except IntegrityError:  # another watcher stored the same page at this very moment: now it is there
            return _put(session_factory, found, now)
    except Exception as exc:
        logger.warning("Could not store what was found: %s", exc.__class__.__name__)
        return {}


def _put(session_factory: sessionmaker[Session], found: list[dict[str, Any]], now: datetime) -> dict[str, int]:
    with session_factory() as db:
        keys = {key: f for f in found if f.get("title") and (key := _key_for(f))}
        rows = {r.key: r for r in db.execute(select(DropItem).where(DropItem.key.in_(keys))).scalars()} if keys else {}
        for key, f in keys.items():
            row = rows.get(key)
            if row is None:
                since = min(now, f.get("listed_at") or now)  # the first read finds what has been there for months: that is not new
                row = rows[key] = DropItem(key=key, first_seen=since, changed_at=since, in_stock=True)
                db.add(row)
            elif f.get("in_stock", True) and not row.in_stock:
                row.changed_at = now  # back
            _fill(row, f)
            row.in_stock, row.seen_at = f.get("in_stock", True), now
        db.commit()
        return {f["url"]: rows[key].id for key, f in keys.items()}


def _fill(row: DropItem, f: dict[str, Any]) -> None:
    """``sure``: its own page was read, so that no clock and no date there means that there is none."""
    sure, ours, theirs = f.get("sure", False), row.source in (LABEL, SHOP), f.get("source") in (LABEL, SHOP)
    for name, value in f.items():
        if name in ("in_stock", "sure", "listed_at") or name in _LEARNT and not value and not (sure and name in ("closes_at", "out_on")):
            continue
        if ours and not theirs and name in ("source", "title", "shop"):
            continue  # its own shop knows these best
        if name == "numbered" and not value or name == "edition" and value == UNSTATED and row.edition == VAULT and not sure:
            continue  # a post that leaves it out takes nothing back
        setattr(row, name, str(value)[:_TEXTS[name]] if name in _TEXTS else value)
    if row.run_size or row.numbered:
        row.edition = CAPPED


def gone(session_factory: sessionmaker[Session], urls: Iterable[str], now: datetime | None = None, *, but: Iterable[str] = (), at: str = "") -> int:
    """Sold out. With ``at``, a shop's address whose whole list was just read, also everything there that is not among ``but``."""
    now = now or datetime.now(timezone.utc)
    try:
        keys = {key_of(u) for u in urls} - {""}
        if not keys and not at:
            return 0
        with session_factory() as db:
            fits = DropItem.key.in_(keys)
            if at:
                still = {key_of(u) for u in but}
                missing = [key for key, url in db.execute(select(DropItem.key, DropItem.url).where(DropItem.in_stock.is_(True), DropItem.source.in_((LABEL, SHOP))))
                           if url.startswith(f"{at.rstrip('/')}/") and key not in still]
                fits = DropItem.key.in_({*keys, *missing})
            n = db.execute(update(DropItem).where(fits, DropItem.in_stock.is_(True)).values(in_stock=False, changed_at=now)).rowcount
            db.commit()
            return n
    except Exception as exc:
        logger.warning("Could not note what has sold out: %s", exc.__class__.__name__)
        return 0


def told(session_factory: sessionmaker[Session], ids: Iterable[int], user_id: int, now: datetime | None = None) -> None:
    """This user's phone was told about them. What the alert said of their profit is not kept here: the page is open to everybody."""
    try:
        with session_factory() as db:
            for row in db.execute(select(DropItem).where(DropItem.id.in_([n for n in ids if n]))).scalars():
                row.told_at = now or datetime.now(timezone.utc)
                note_told(row, user_id)
            db.commit()
    except Exception as exc:
        logger.warning("Could not note who was told: %s", exc.__class__.__name__)


def rows_of(session_factory: sessionmaker[Session], urls: Iterable[str]) -> dict[str, DropItem]:
    """Page address -> its entry, for those that have one."""
    try:
        keys = {key_of(url): url for url in urls}
        with session_factory() as db:
            return {keys[row.key]: row for row in db.execute(select(DropItem).where(DropItem.key.in_(keys))).scalars()} if keys else {}
    except Exception as exc:
        logger.warning("Could not look up what is listed: %s", exc.__class__.__name__)
        return {}


def told_users(session_factory: sessionmaker[Session], number: int) -> set[int]:
    """Whose phones were already told about this one, by whichever watcher found it first."""
    try:
        with session_factory() as db:
            row = db.get(DropItem, number) if number else None
            return {int(n) for n in (row.told_to or "").split(",") if n.isdigit()} if row is not None else set()
    except Exception as exc:
        logger.warning("Could not look up who was told: %s", exc.__class__.__name__)
        return set()


def was_told(row: DropItem | Drop | Raffle, user_id: int) -> bool:
    return f",{user_id}," in (row.told_to or "")


def note_told(row: DropItem | Drop | Raffle, user_id: int) -> None:
    if not was_told(row, user_id):
        row.told_to = f"{row.told_to or ','}{user_id},"


def told_draw(session_factory: sessionmaker[Session], number: str, user_id: int) -> None:
    """This user's phone was told about a draw or a release (Raffle)."""
    try:
        with session_factory() as db:
            if (row := db.get(Raffle, number)) is not None:
                note_told(row, user_id)
                db.commit()
    except Exception as exc:
        logger.warning("Could not note who was told: %s", exc.__class__.__name__)


def told_page(session_factory: sessionmaker[Session], urls: Iterable[str], user_id: int) -> None:
    """An alert about these shop pages reached the user, whoever sent it: a watchlist hit, say. Their entries here, if there are any, say so too."""
    try:
        with session_factory() as db:
            keys = {key for url in urls for key in (key_of(url), key_of(url, VINYL))} - {""}
            for row in db.execute(select(DropItem).where(DropItem.key.in_(keys))).scalars() if keys else ():
                note_told(row, user_id)
                row.told_at = datetime.now(timezone.utc)
            db.commit()
    except Exception as exc:
        logger.warning("Could not note who was told: %s", exc.__class__.__name__)


def tidy(session_factory: sessionmaker[Session], now: datetime | None = None) -> int:
    """What has been gone, or not been seen, for two months leaves the list."""
    old = (now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)
    try:
        with session_factory() as db:
            n = db.execute(delete(DropItem).where(DropItem.seen_at < old, DropItem.changed_at < old)).rowcount
            db.commit()
            return n
    except Exception as exc:
        logger.warning("Could not tidy the list of drops: %s", exc.__class__.__name__)
        return 0
