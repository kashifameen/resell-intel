"""Every limited product a watcher found, kept so that it can be looked at in the app (/drops, "Limited Drops").

The user, 26 Dec 2026: "I'm receiving push notifications for vinyl and other new-lane drops, but I can't actually see or browse them in the
web app." So whoever finds one stores it here first and only then tells anybody, and the alert opens it here. What is not told, because as
many are made as are ordered (services/scarcity.py), is here as well and says so.

A product is its page: the same record found by the shop watcher and posted in a Discord channel is one entry. Two pressings that a channel
posts from one page ("Red, /500" and "Signed, /100") are two, and so are two books posted with the shop's list of pre-orders.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Drop, DropItem, Raffle, SentAlert, web_link
from app.services import streetwear
from app.services.lanes import VINYL
from app.services.one_card import page_of as shop_page
from app.services.scarcity import CAPPED, UNSTATED, VAULT

logger = logging.getLogger("resell-intel.drop-items")

AGAIN_DAYS = 14  # what is back after so long is news again
KEEP_DAYS = 60  # after it sold out or was last seen, as long as an alert about it is kept (services/sent_alerts.py)
MOST_SHOWN = 40  # items one alert can name in its address
AFTER_FEES, POSTAGE, WORTH_SHOWING = 0.87, 5, 14  # about what new_release.py asks for (MAYBE_WORTH), whose sum has the user's own fees
LABEL, SHOP, LIMITED, UNSOLD = "label", "shop", "limited", "unsold"  # who found it: a label's own shop, a record shop, services/new_release.py (two)
_TEXTS = {"title": 300, "artist": 120, "about": 300, "shop": 160, "said": 200, "note": 300, "out_on": 10, "out_at": 5, "lane": 16, "source": 16, "edition": 12}
_LEARNT = ("said", "note", "artist", "about", "image", "cart_url", "out_on", "out_at", "run_size", "closes_at")  # nothing said this time does not undo what was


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
_LIST_PAGE_RE = re.compile(
    r"^/?(?:[a-z]{2}(?:[-_][a-z]{2})?/?)?$|/(?:new|new-in|new-and-exclusive|new-arrivals|new-releases?|coming-soon|latest|exclusives?|limited-editions?|whats-new|sale|search|shop|store|plp)/?$"
    r"|/pre-?orders?(?:\.\w{2,5})?/?$|/(?:pre-?orders?|campaigns?)/[\w-]+/?$|/(?:collections?|categor(?:y|ies)|c|plp)/(?!.*/products?/)[^?#]*$", re.IGNORECASE)
_PRODUCT_PAGE_RE = re.compile(r"/(?:products?|book|p|dp|pd|prod|item|itm)/|\d{5,}", re.IGNORECASE)
_ANY_NAME = frozenset(  # words that say nothing of which product it is
    "a an the and of with for on in by new limited edition editions exclusive exclusively vinyl lp 2lp 3lp lps record records album pre order preorder hardback hardcover book collector collectors s "
    "version pressing variant release special deluxe uk official".split())
_ANY_SHELF = frozenset(  # words of an address that name a shelf of the shop, and no product
    "ps4 ps5 playstation 4 5 xbox series one x switch 2 nintendo games game gaming books signed numbered warhammer 40k 000 black library en gb shop store film music toys collectibles figures html".split())


def _words(title: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", (title or "").lower())) - _ANY_NAME


def _which(url: str) -> str:
    """The colour or pressing a Shopify address names."""
    return next((value for name, value in parse_qsl(urlsplit(url or "").query) if name.lower() == "variant"), "")


def _is_its_own(url: str, *titles: str) -> bool:
    """Whether the address is one product's page: it says so, or it has a word in it that only one of the titles has. "/en/ps5/collectors-editions"
    and "/a-page-nobody-thought-of" may hold several."""
    path = urlsplit(url or "").path
    named = [_words(t) for t in titles]
    return _PRODUCT_PAGE_RE.search(path) is not None or bool((_words(path) - _ANY_SHELF) & (set.union(*named) - set.intersection(*named)))


def _another(row: DropItem, title: str, url: str, copies: int | None = None) -> bool:
    """Whether a post from the page of ``row`` is about something else there: another number of copies, or another pressing in the address.
    Not for its words alone, where the page is one product's own: "KCD2" and "Kingdom Come: Deliverance II" share none."""
    mine, theirs, ours, named = _which(url), _which(row.url), _words(title), _words(row.title)
    if mine and mine == theirs:
        return False
    if copies and row.run_size and copies != row.run_size and (row.source not in (LABEL, SHOP) or ours != named):
        return True  # (the shop's own number is right when only that differs)
    if mine and theirs:
        return ours != named
    return bool(ours and named) and 2 * len(ours & named) <= min(len(ours), len(named)) and not _is_its_own(url, title, row.title)


def _the_one(rows: Iterable[DropItem], title: str, url: str, copies: int | None = None) -> DropItem | None:
    """Of the entries of one product page the one a post is about, or None: the same pressing in the address, else the same words, else the
    shop's own entry, else the most alike."""
    ours = _words(title)

    def alike(row: DropItem) -> tuple:
        named = _words(row.title)
        return bool(_which(url)) and _which(url) == _which(row.url), ours == named, row.source in (LABEL, SHOP), len(ours & named) / (len(ours | named) or 1), -row.id

    return max((r for r in rows if r.page and not _another(r, title, url, copies)), key=alike, default=None)


def _same_name(row: DropItem, title: str, copies: int | None = None) -> bool:
    """For what stands on a list page, where nothing but the name tells one from the other: the same words, or all of the shorter name in the
    longer ("Fourth Wing", "Rebecca Yarros - Fourth Wing") when what is added is no number, no signature and not most of it."""
    ours, named = _words(title), _words(row.title)
    if row.page or not ours or copies and row.run_size and copies != row.run_size:
        return False
    few, many = sorted((ours, named), key=len)
    more = many - few
    return ours == named or len(few) >= 2 and few < many and len(more) <= len(few) and not any(_APART_RE.fullmatch(w) for w in more)


def _by_name(rows: Iterable[DropItem], title: str, copies: int | None = None) -> DropItem | None:
    """Of the entries of one list page the one a post is about, or None."""
    return min((r for r in rows if _same_name(r, title, copies)), key=lambda r: (_words(r.title) != _words(title), r.id), default=None)


_APART_RE = re.compile(r"\d+|[ivx]+|signed|autographed|numbered|(?:book|vol(?:ume)?|part)\d*", re.IGNORECASE)  # the second volume, the signed one


def _named_key(page: str, title: str) -> str:
    return hashlib.sha256(f"{page}:{' '.join(re.findall(r'[^\W_]+', title.lower()))}".encode()).hexdigest()


def _keys_for(db: Session, f: dict[str, Any]) -> tuple[str, str]:
    """(what it is kept under, its product page): the page; of a page with several products the page and the name, and no page of its own."""
    page = key_of(f.get("url") or "", f.get("lane") or "")
    if not page or f.get("source") not in (LIMITED, UNSOLD):
        return page, page
    if _LIST_PAGE_RE.search(urlsplit(f["url"]).path):
        there = db.execute(select(DropItem).where(DropItem.page == "", DropItem.url == f["url"]).order_by(DropItem.id)).scalars().all()
        same = _by_name(there, f["title"], f.get("run_size"))
        return same.key if same is not None else _named_key(page, f"{f['title']} {f.get('run_size') or ''}"), ""
    there = db.execute(select(DropItem).where(DropItem.page == page).order_by(DropItem.id)).scalars().all()
    own = _the_one(there, f["title"], f["url"], f.get("run_size"))
    return own.key if own is not None else page if not there else _named_key(page, f"{f['title']} {f.get('run_size') or ''} {_which(f['url'])}"), page


def is_new(session_factory: sessionmaker[Session], number: int, hours: int = 24) -> bool:
    """Was it first seen just now, and not days ago?"""
    with session_factory() as db:
        row = db.get(DropItem, number) if number else None
        return row is not None and aware(row.first_seen) > datetime.now(timezone.utc) - timedelta(hours=hours)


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
        placed = [(*_keys_for(db, f), f) for f in found if f.get("title")]
        keys, pages = {key: f for key, _, f in placed if key}, {key: page for key, page, _ in placed}
        rows = {r.key: r for r in db.execute(select(DropItem).where(DropItem.key.in_(keys))).scalars()} if keys else {}
        for key, f in keys.items():  # a channel had one pressing of this page first, and what the shop itself lists there is another
            row = rows.get(key)
            if row is not None and f.get("source") in (LABEL, SHOP) and row.source not in (LABEL, SHOP) and f.get("run_size") and row.run_size \
                    and f["run_size"] != row.run_size and _words(f["title"]) != _words(row.title):
                row.key = _named_key(pages[key], f"{row.title} {row.run_size or ''} {_which(row.url)}")
                del rows[key]
                db.flush()
                rest = db.execute(select(DropItem).where(DropItem.page == pages[key], DropItem.id != row.id, DropItem.run_size == f["run_size"])).scalars().all()
                if (its := _the_one(rest, f["title"], f["url"], f["run_size"])) is not None:  # which the channel had posted as well
                    its.key, rows[key] = key, its
        db.flush()
        for key, f in keys.items():
            row = rows.get(key)
            if row is None:
                since = min(now, f.get("listed_at") or now)  # the first read finds what has been there for months: that is not new
                row = rows[key] = DropItem(key=key, first_seen=since, changed_at=since, in_stock=True)
                db.add(row)
            elif f.get("in_stock", True) and not row.in_stock:
                row.changed_at = now  # back
            row.page = pages[key]
            _fill(row, f)
            row.in_stock, row.seen_at = f.get("in_stock", True), now
        db.commit()
        return {f["url"]: rows[key].id for key, f in keys.items()}


def _fill(row: DropItem, f: dict[str, Any]) -> None:
    """``sure``: its own page was read, so that no clock and no date there means that there is none."""
    sure, ours, theirs = f.get("sure", False), row.source in (LABEL, SHOP), f.get("source") in (LABEL, SHOP)
    hour_known = f.get("hour_said") is False and row.hour_said and bool(row.out_at) and row.out_on == f.get("out_on")  # this post names only the day, and an earlier one its hour
    for name, value in f.items():
        if hour_known and name in ("out_at", "hour_said"):
            continue
        if name in ("in_stock", "sure", "listed_at") or name in _LEARNT and not value and not (sure and name in ("closes_at", "out_on")):
            continue
        if ours and not theirs and name in ("source", "title", "shop"):
            continue  # its own shop knows these best
        if name == "numbered" and not value or name == "edition" and value == UNSTATED and row.edition == VAULT and not sure:
            continue  # a post that leaves it out takes nothing back
        if name == "edition" and value == VAULT and row.edition == CAPPED and row.numbered and not sure and not f.get("numbered"):
            continue  # nor does one that only gives a late date make a vault of a numbered record
        setattr(row, name, str(value)[:_TEXTS[name]] if name in _TEXTS else value)
    if row.run_size or row.numbered and row.edition != VAULT:  # numbered, and as many as are ordered: still a vault
        row.edition = CAPPED


def gone(session_factory: sessionmaker[Session], urls: Iterable[str], now: datetime | None = None, *, but: Iterable[str] = (), at: str = "") -> int:
    """Sold out. With ``at``, a shop's address whose whole list was just read, also everything there that is not among ``but``."""
    now = now or datetime.now(timezone.utc)
    try:
        keys = {key_of(u) for u in urls} - {""}
        if not keys and not at:
            return 0
        with session_factory() as db:
            fits = DropItem.page.in_(keys)
            if at:
                still = {key_of(u) for u in but}
                missing = [key for key, url in db.execute(select(DropItem.key, DropItem.url).where(DropItem.in_stock.is_(True), DropItem.source.in_((LABEL, SHOP))))
                           if url.startswith(f"{at.rstrip('/')}/") and key not in still]
                fits = or_(fits, DropItem.key.in_(missing))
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
            now = now or datetime.now(timezone.utc)
            for row in db.execute(select(DropItem).where(DropItem.id.in_([n for n in ids if n]))).scalars():
                _news_again(row)
                row.told_at = now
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


def opens_at(session_factory: sessionmaker[Session], url: str) -> str:
    """The day and hour this page was announced for: "2027-01-01T11:00", or ""."""
    row = rows_of(session_factory, [url]).get(url) if url else None
    return f"{row.out_on}T{row.out_at or '11:00'}" if row is not None and len(row.out_on or "") == 10 else ""


def told_users(session_factory: sessionmaker[Session], number: int) -> set[int]:
    """Whose phones were already told about this one, by whichever watcher found it first."""
    try:
        with session_factory() as db:
            row = db.get(DropItem, number) if number else None
            return {int(n) for n in (row.told_to or "").split(",") if n.isdigit()} if row is not None else set()
    except Exception as exc:
        logger.warning("Could not look up who was told: %s", exc.__class__.__name__)
        return set()


def alerted_since(session_factory: sessionmaker[Session], url: str, since: float) -> set[int]:
    """Whose phones had an alert about this page after ``since`` (a time in seconds), the time when it was announced: not that announcement
    itself, which is sent within minutes."""
    try:
        with session_factory() as db:
            return set(db.execute(select(SentAlert.user_id).where(SentAlert.product_url == web_link(url), SentAlert.reached.is_(True),
                                                                  or_(SentAlert.shelf != "release", SentAlert.sent_at > datetime.fromtimestamp(since + 900, timezone.utc)),
                                                                  SentAlert.sent_at > datetime.fromtimestamp(since, timezone.utc))).scalars()) if web_link(url) else set()
    except Exception as exc:
        logger.warning("Could not look up who was alerted: %s", exc.__class__.__name__)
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


def _news_again(row: DropItem) -> None:
    """A record of a shop's that came back weeks after it was told is told anew: who heard of it then has not heard of it now, and is tried
    again if their phone does not answer. Not one that was there all the time, when a second user is told of it later."""
    if row.source in (LABEL, SHOP) and row.told_at is not None and aware(row.changed_at) >= aware(row.told_at) + timedelta(days=AGAIN_DAYS):
        row.told_to = ""


def told_page(session_factory: sessionmaker[Session], about: Iterable[tuple[str, str]], user_id: int) -> None:
    """An alert about these (shop page, title) reached the user, whoever sent it: a watchlist hit, say. Their entries here, if there are any,
    say so too."""
    try:
        now = datetime.now(timezone.utc)
        with session_factory() as db:
            for url, title in about:
                keys = {key_of(url), key_of(url, VINYL)} - {""}
                there = db.execute(select(DropItem).where(or_(DropItem.page.in_(keys), DropItem.url == web_link(url)))).scalars().all() if keys else []
                for row in {_the_one(there, title, url), _by_name(there, title)} - {None}:
                    _news_again(row)
                    note_told(row, user_id)
                    row.told_at = now
            db.commit()
    except Exception as exc:
        logger.warning("Could not note who was told: %s", exc.__class__.__name__)


def note_alerted(session_factory: sessionmaker[Session], number: int, url: str, title: str) -> None:
    """Whoever had an alert about this very product within the last day, before it was listed here, was told of it. Not those about what is
    listed here (shelf "release"): they are noted as they go out, on their own entry."""
    try:
        now = datetime.now(timezone.utc)
        with session_factory() as db:
            if (row := db.get(DropItem, number) if number else None) is None or not web_link(url):
                return
            sent = db.execute(select(SentAlert.user_id, SentAlert.product_title).where(SentAlert.product_url == web_link(url), SentAlert.reached.is_(True),
                                                                                       SentAlert.shelf != "release", SentAlert.sent_at >= now - timedelta(days=1))).all()
            there = db.execute(select(DropItem).where(DropItem.page == row.page, *([] if row.page else [DropItem.url == row.url]))).scalars().all() if sent else []
            for user_id, about in sent:
                if not was_told(row, user_id) and (_the_one(there, about, url) if row.page else _by_name(there, about)) is row:
                    note_told(row, user_id)
                    row.told_at = now
            db.commit()
    except Exception as exc:
        logger.warning("Could not note who was told: %s", exc.__class__.__name__)


def is_ordinary_shoe(row: DropItem) -> bool:
    """Not for the page: a shoe nobody queues for, that not many order and whose sales do not pay. The user, 29 Dec 2026: "only be showing hyped sneaker
    drops not every drop". It is kept, because its day has to be known, an alert about it still opens it, and the orders may come later."""
    if row.source != LIMITED or not streetwear.is_ordinary_shoe(row.title) or streetwear.bought(row.title) >= streetwear.MANY_BUY:
        return False
    sold = re.search(r"\bSold for (?:about )?£(\d+)", row.note or "")
    return sold is None or int(sold[1]) * AFTER_FEES - POSTAGE - (row.price_gbp or 0) < WORTH_SHOWING


_ONCE_CLAIMED = "A model that sells above the shop's price"


def _take_back(db: Session) -> None:
    """Until 28 Dec 2026 a card said of a shoe that its model sells above the shop's price. Nobody knows that of the Jordan Hydro 11, and it leaves next to
    nothing after fees on the Nike Mind 001. Those leave the list unless a phone was told of them; the others say what is known."""
    for row in db.execute(select(DropItem).where(DropItem.note.contains(_ONCE_CLAIMED))).scalars().all():
        why = streetwear.edge(row.title, buyers=0)
        if why or row.told_to:
            row.note = row.note.replace(_ONCE_CLAIMED, f"{why[:1].upper()}{why[1:]}" if why else "Little or nothing is left after fees")
        else:
            db.delete(row)


def tidy(session_factory: sessionmaker[Session], now: datetime | None = None) -> int:
    """What has been gone, or not been seen, for two months leaves the list."""
    old = (now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)
    try:
        with session_factory() as db:
            n = db.execute(delete(DropItem).where(DropItem.seen_at < old, DropItem.changed_at < old)).rowcount
            _take_back(db)  # (after the line above: it compares times, and those of rows already read carry no zone)
            db.commit()
            return n
    except Exception as exc:
        logger.warning("Could not tidy the list of drops: %s", exc.__class__.__name__)
        return 0
