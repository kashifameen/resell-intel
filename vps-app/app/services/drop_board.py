"""What /drops ("Limited Drops") shows: everything limited that any part of the app found outside LEGO and card draws, in one list.

The user, 26 Dec 2026: "make it so it's not unique to vinyl but everything outside of the normal Lego cards etc is in a separate category, no
need to granularly separate it." So nothing here is sorted by what it is. LEGO and card releases stay on /raffles, where their alerts open. (A hobby
box nobody has sold yet, ``unsold``, has no other page and is here.)

Three tables hold them, each filled by those who find them:

* ``drop_items``: records at Blood Records, Bad World, Assai, Crash Records and Recordstore; collector's editions, Black Library books, whole
  Pop Mart sets and hobby boxes from the Discord channels (services/drop_items.py). Ids "i12".
* ``drops``: what goes on sale at a set time, at Super Rare Games, Mattel Creations or by the daily research (services/drop_calendar.py). "d5".
* ``raffles``: launch draws and the release radar (services/raffles.py, topps_launches.py, release_radar.py), those of other things than LEGO
  and cards. "r" and its id.

An alert about any of them opens it here, or on /raffles where its estimate is. Nothing on this page costs a search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models import Drop, DropItem, Raffle
from app.services import lanes, streetwear
from app.services.card_box import is_card_product
from app.services.drop_calendar import CARDS, LANE_NAMES as CALENDAR_NAMES, full_name, moment, terms, when_label
from app.services.drop_items import MOST_SHOWN, aware, is_ordinary_shoe, was_told
from app.services.normalizer import _CARDS_RE, _LEGO_WORD_RE
from app.services.raffles import is_invite_text, preorder_label
from app.services.scarcity import CAPPED, LONDON, UNSTATED, VAULT, artist_in, is_long_wait, is_numbered, last_day, on_list, wait_days
from app.services.vinyl_drops import is_signed, wait_words, when_out

GONE_DAYS = 14  # how long something sold out, closed or opened stays at the end of the page
OPENED_DAYS = 3  # and how long one that opened at a set time counts as something to be had
STALE_DAYS = 10  # a channel's post says once that a thing is there, never that it has gone: after so long nobody can say
AHEAD_DAYS = 90
A_PAGE = 60  # cards on one page
A_FEW = 12  # of what has gone, under the list; the rest are one tap away

CAPPED_ONLY, COMING, VAULTS, GONE = "capped", "coming", "vault", "gone"
KINDS = {CAPPED_ONLY: "Numbered / Capped", COMING: "Coming up", VAULTS: "Open vaults"}  # how scarce or how soon, never what it is
LANE_NAMES = {**CALENDAR_NAMES, "film": "Films"}
NO_ALERT, RELEASE = "Listed only, no alert", "Upcoming release"


_CARD_MAKER_RE = re.compile(r"\b(?:topps|panini|upper\s+deck)\b|\bpok[eé]mon\b(?=.*\b(?:binder|portfolio)\b)", re.IGNORECASE)
_ON_VINYL_RE = re.compile(r"\bvinyl\b", re.IGNORECASE)
_CARD_WORDS_RE = re.compile(r"\b(?:tcg|trading\s+cards?|secret\s+lair|fusion\s+world|union\s+arena|(?:op|eb|prb)-?\d\d|booster(?!\s+gold)|elite\s+trainer|hobby\s+box|blaster\s+box)\b", re.IGNORECASE)


@dataclass
class Card:
    id: str
    lane: str  # "Vinyl": a word on the card, nothing is sorted by it
    title: str
    shop: str
    price: float | None
    url: str
    image: str = ""
    cart_url: str = ""
    badge: str = ""  # Numbered / Capped, Open Timed Vault …
    tone: str = ""  # capped / vault / "": its colour
    run: str = ""  # "/500"
    facts: list[str] = field(default_factory=list)  # "4,000 copies", "members only"
    when: str = ""  # "Dispatch around 12 Mar 2027 (11 weeks)"
    long_wait: bool = False
    closes: str = ""  # "Vault closes Wed 30 Dec 18:00"
    note: str = ""
    artist: str = ""
    listed: bool = False  # the artist is on the A-List
    can_list: bool = False  # and could be put there with one tap
    silent: str = ""  # why no phone was told
    told: bool = False  # this user's was
    gone: str = ""  # Sold out, Closed …
    buy: str = "Buy"
    more_url: str = ""  # our own page with more about it
    more: str = ""
    added: datetime | None = None
    at: datetime | None = None  # when it opens or comes out, for what is coming
    also: list[str] = field(default_factory=list)  # the ids of other pages of the same shoe, shown as this one card


def page_of(ids: Iterable[str]) -> str:
    """The address an alert opens: these at the top of the page."""
    ids = list(ids)[:MOST_SHOWN]
    return f"/drops?show={','.join(ids)}#drop-{ids[0]}" if ids else "/drops"


def is_told(drop: Drop, artists: list[str]) -> bool:
    """Whether a coming drop is worth a message: a record only when its run is stated, it is signed (and not made to order) or its artist is on
    the user's A-List."""
    return drop.lane != lanes.VINYL or _is_capped(drop) or not drop.uncapped and is_signed({"title": full_name(drop)}) or bool(on_list(artists, artist_in(drop.title), drop.title))


def _is_capped(drop: Drop) -> bool:
    return bool(drop.run_size or drop.numbered or not drop.uncapped and is_numbered(full_name(drop)))  # (the name, for what the version before stored)


def is_ordinary_draw(row: Raffle) -> bool:
    """A draw for a shoe nobody queues for, that not many order and that is not known to pay. (One that a phone was told of stays)"""
    return (row.est_profit_gbp or 0) <= 0 and not (row.told_to or row.notified_at) and streetwear.is_ordinary_shoe(row.title) and streetwear.bought(row.title) < streetwear.MANY_BUY


def is_lego_or_cards(title: str, url: str = "") -> bool:
    """What the app has always followed: it has its own pages, and is not mixed into this one. A console, a video game, a book or a record
    that only has such a name ("LEGO Party! Nintendo Switch 2", "Brat, Holo Vinyl") is none of it."""
    title = title or ""
    if _CARD_WORDS_RE.search(title) or lanes._CARD_GAME_RE.search(title) and not lanes._NO_CARDS_RE.search(title):
        return True
    if _CARD_MAKER_RE.search(title):  # "Topps Chrome Switch Hitters", "Panini Sticker Album Hardcover"
        return True
    if lanes._PLAYED_ON_RE.search(title):
        return False
    if _LEGO_WORD_RE.search(title) or "lego.com" in (url or "").lower():
        return True
    if lanes._NO_CARDS_RE.search(title) or _ON_VINYL_RE.search(title) or lanes.lane_of(title, url) in (lanes.VINYL, lanes.BOOK, lanes.GAME):
        return False
    return bool(_CARDS_RE.search(title) or is_card_product(title))


def _why_silent(tone: str, vinyl: bool) -> str:
    return "Open Vault — Silent" if tone == VAULTS else "Silent: no copy limit stated" if vinyl else NO_ALERT


def _badge(edition: str, *, clock: bool) -> tuple[str, str]:
    if edition == CAPPED:
        return "Numbered / Capped", "capped"
    if edition == VAULT:
        return ("Open Timed Vault" if clock else "Open pre-order"), "vault"
    return "Run not stated", ""


def _clock(when: datetime) -> str:
    return f"{when.astimezone(LONDON):%a %-d %b %H:%M}"


def _out_line(out_on: str, today: date, pre_order: bool) -> str:
    if wait := wait_words(out_on, today):
        return f"Dispatch around {when_out(out_on)}, in {wait}"
    if out_on:
        return f"Out since {when_out(out_on)}"
    return "Pre-order, no date given" if pre_order else ""


def _drop_opens(row: DropItem) -> datetime | None:
    """When a shop lets people buy a shoe or garment it has announced (services/drop_day.py). It is no pre-order: before that nothing can be had."""
    return moment(f"{row.out_on}T{row.out_at}" if row.out_at else row.out_on) if row.lane in lanes.WORN and row.pre_order and len(row.out_on or "") == 10 else None


def _of_item(row: DropItem, user_id: int, artists: list[str], now: datetime) -> Card:
    today, closes = now.astimezone(LONDON).date(), aware(row.closes_at)
    closed, vinyl = closes is not None and closes <= now, row.lane == lanes.VINYL
    opens = _drop_opens(row)
    badge, tone = _badge(UNSTATED if row.lane in lanes.WORN and row.edition == VAULT else row.edition, clock=closes is not None)  # (a shoe with a far date is no pre-order)
    told, listed = was_told(row, user_id), bool(on_list(artists, row.artist, row.title, row.about))
    waiting = row.pre_order and (wait_days(row.out_on, today) or not row.out_on)
    quiet = vinyl and row.edition != CAPPED and not (told or listed) and (row.edition == VAULT or not is_signed({"title": row.title}))
    when = _out_line(row.out_on, today, row.pre_order)
    if opens is not None:
        waiting = opens > now if row.out_at else row.out_on >= today.isoformat()  # (without an hour it may be any of that day)
        when = f"{'On sale' if waiting else 'Opened'} {when_label(f'{row.out_on}T{row.out_at}' if row.out_at else row.out_on)}{', hour not known' if not row.out_at else '' if row.hour_said else ' (usual hour, not confirmed)'}"
    unseen = not wait_days(row.out_on, today) and not (closes and not closed) and max(aware(row.seen_at), opens or aware(row.seen_at)) < now - timedelta(days=STALE_DAYS)
    return Card(
        id=f"i{row.id}", lane=LANE_NAMES.get(row.lane, row.lane), title=row.title, shop=row.shop, price=row.price_gbp, url=row.url, image=row.image,
        cart_url=row.cart_url, badge=badge, tone=tone, run=f"/{row.run_size:,}" if row.run_size else "", facts=["Numbered"] if row.numbered else [],
        when=when, long_wait=opens is None and is_long_wait(row.out_on, today),
        closes=f"Vault {'closed' if closed else 'closes'} {_clock(closes)}" if closes else "", note=row.note, artist=row.artist,
        listed=listed, can_list=vinyl and bool(row.artist), told=told, silent=_why_silent(tone, vinyl) if quiet else "",
        gone="Sold out" if not row.in_stock else "Vault closed" if closed else "Not seen for a while, may have gone" if unseen else "",
        buy="Buy" if not waiting else "Open shop page" if opens is not None else "Pre-order", added=aware(row.changed_at), at=opens)


def _of_drop(row: Drop, user_id: int, artists: list[str], now: datetime) -> Card:
    opens, name, vinyl = moment(row.opens_at_uk), full_name(row), row.lane == lanes.VINYL
    capped, told = _is_capped(row), was_told(row, user_id)
    when = f"{'Opened' if opens <= now and 'T' in row.opens_at_uk else 'On sale'} {when_label(row.opens_at_uk)}"
    if "T" not in row.opens_at_uk:
        when += ", hour not known"
    elif not row.time_stated:
        when += " (usual hour, not confirmed)"
    artist = artist_in(row.title) if vinyl else ""
    return Card(
        id=f"d{row.id}", lane=LANE_NAMES.get(row.lane, row.lane), title=name, shop=row.shop, price=row.price_gbp, url=row.url, image=row.image,
        badge="Numbered / Capped" if capped else row.edition or "New release" if row.lane == CARDS else "Run not stated", tone="capped" if capped else "", run=f"/{row.run_size:,}" if row.run_size else "",
        facts=[*(["Numbered"] if row.numbered else []), *(t for t in terms(row) if not t.endswith(" copies"))], when=when, artist=artist,
        listed=vinyl and bool(on_list(artists, artist, row.title)), can_list=vinyl and bool(artist), told=told,
        silent="" if told or row.alerts and is_told(row, artists) else _why_silent("", vinyl and row.alerts), buy="Open shop page",
        gone="Taken off by the shop" if row.taken_off else "Opened a while ago, may have gone" if opens < now - timedelta(days=OPENED_DAYS) else "",
        added=aware(row.first_seen), at=opens)


def _release_day(row: Raffle) -> datetime | None:
    for said in (row.release_date or "", row.preorder_state or ""):
        if (day := last_day(said[:10])) is not None:
            return datetime(day.year, day.month, day.day, tzinfo=LONDON).astimezone(timezone.utc)
    return None


def _of_raffle(row: Raffle, user_id: int, now: datetime) -> Card:
    radar, closes, today = row.source == "radar", aware(row.closes_at), now.astimezone(LONDON).date()
    lane = lanes.lane_of(row.title, row.entry_url) or ("cards" if is_card_product(row.title) else "")
    out = row.release_date or ""
    day = last_day(out[:10])
    when = f"Out {f'{day:%-d %b %Y}' if day is not None and len(out) >= 10 else out}" if out else ""
    facts = [f"Pre-orders open {opens}" for opens in [preorder_label(row.preorder_state)] if opens] or (["Pre-orders open now"] if row.preorder_state == "open" else [])
    if row.est_profit_gbp is not None:
        facts.append(f"Est. profit £{row.est_profit_gbp:.0f}")
    closed = row.status != "open" or closes is not None and closes <= now
    return Card(
        id=f"r{row.id}", lane=LANE_NAMES.get(lane, "Release") if lane else "Release", title=row.title or "Untitled draw",
        shop=row.retailer or ("UK shops" if radar else "Shop not named"), price=row.retail_price_gbp, url=row.entry_url, image=row.image_url,
        badge=RELEASE if radar else "By invitation" if is_invite_text(row.raw_text) else "Launch draw", tone="radar", facts=facts, when=when,
        long_wait=row.preorder_state == "open" and day is not None and is_long_wait(day.isoformat(), today),
        closes=f"{'Closed' if closed else 'Closes'} {_clock(closes)}" if closes and not radar else "",  # (of a release it is the end of its day, for the radar's own use)
        told=was_told(row, user_id), gone=("Released" if radar else "Closed") if closed else "",
        buy="Where to buy" if radar else "Enter", more_url=f"/raffles?show={row.id}#raffle-{row.id}", more="The estimate" if row.est_profit_gbp is not None else "Details", added=aware(row.created_at), at=_release_day(row))


def _ids(show: str) -> list[str]:
    """The ids an alert's address names, each once."""
    return list(dict.fromkeys(part for part in (show or "").split(",") if len(part) > 1 and part[0] in "idr"))[:MOST_SHOWN]


def named(db: Session, show: str, user_id: int, artists: list[str], now: datetime | None = None) -> list[Card]:
    """The ones an alert is about, whatever has become of them since."""
    now, ids = now or datetime.now(timezone.utc), _ids(show)
    numbers = {kind: [int(i[1:]) for i in ids if i[0] == kind and i[1:].isascii() and i[1:].isdigit() and len(i) < 12] for kind in "id"}
    found: dict[str, Card] = {}
    if numbers["i"]:
        found |= {f"i{r.id}": _of_item(r, user_id, artists, now) for r in db.execute(select(DropItem).where(DropItem.id.in_(numbers["i"]))).scalars()}
    if numbers["d"]:
        found |= {f"d{r.id}": _of_drop(r, user_id, artists, now) for r in db.execute(select(Drop).where(Drop.id.in_(numbers["d"]))).scalars()}
    if raffles := [i[1:] for i in ids if i[0] == "r"]:
        found |= {f"r{r.id}": _of_raffle(r, user_id, now) for r in db.execute(select(Raffle).where(Raffle.id.in_(raffles))).scalars()}
    return [found[i] for i in ids if i in found]


def _each_once(cards: list[Card]) -> list[Card]:
    """One announced shoe or garment is one card, though a shop's app and its website each have a page for it. The one that names the style code
    stays, and takes in at most one page that names none; when in doubt whether it is another colour, both do."""
    kept: list[Card] = []
    coded = lambda card: bool(streetwear.read(card.title).codes)  # noqa: E731
    for card in sorted(cards, key=lambda c: (not coded(c), c.id) if c.at is not None and c.id[0] == "i" else (False, "")):
        twins = [k for k in kept if card.at is not None and card.id[0] == k.id[0] == "i" and (k.at, k.shop, k.price) == (card.at, card.shop, card.price)
                 and coded(k) and streetwear.same(streetwear.without_size(k.title), streetwear.without_size(card.title))]
        if len(twins) != 1 or twins[0].also and not coded(card):
            kept.append(card)
        else:
            twins[0].told = twins[0].told or card.told
            twins[0].when = min(twins[0].when, card.when, key=len)  # one of its pages names the hour
            twins[0].also.append(card.id)
    return kept


def everything(db: Session, user_id: int, artists: list[str], now: datetime | None = None, *, calendar_on: Any = None) -> tuple[list[Card], list[Card]]:
    """(what can be had or is coming, what has gone lately), each newest first."""
    now = now or datetime.now(timezone.utc)
    since, today = now - timedelta(days=GONE_DAYS), now.astimezone(LONDON).date()
    here: list[Card] = []
    past: list[Card] = []
    rows = db.execute(select(DropItem).where(or_(DropItem.in_stock.is_(True), DropItem.changed_at >= since))).scalars()
    for row in rows:
        if is_ordinary_shoe(row):
            continue
        card = _of_item(row, user_id, artists, now)
        if card.gone and ((aware(row.closes_at) or now) < since or row.in_stock and aware(row.seen_at) < since - timedelta(days=STALE_DAYS)):
            continue
        (past if card.gone else here).append(card)
    here = _each_once(here)
    upcoming = select(Drop).where(Drop.opens_at_uk >= (today - timedelta(days=GONE_DAYS)).isoformat(), Drop.opens_at_uk < (today + timedelta(days=AHEAD_DAYS)).isoformat())
    for row in db.execute(upcoming).scalars():
        if row.lane != CARDS and (calendar_on is None or calendar_on(row.source)):  # (cards stand on /raffles; an alert about one opens it here all the same)
            card = _of_drop(row, user_id, artists, now)
            (past if card.gone else here).append(card)
    ended = or_(Raffle.closes_at >= since, and_(Raffle.closes_at.is_(None), Raffle.created_at >= since - timedelta(days=7)))  # (without a time it is closed after a week)
    for row in db.execute(select(Raffle).where(or_(Raffle.status == "open", ended))).scalars():
        told = bool(row.told_to or row.notified_at or row.preorder_alert_at)
        if is_lego_or_cards(row.title, row.entry_url) or row.recommendation == "skip" and not told or is_ordinary_draw(row):
            continue
        card = _of_raffle(row, user_id, now)
        if card.gone and not told and (row.source == "radar" or row.closes_at is None):  # it is out, or another monitor's post of a draw that is listed
            continue
        (past if card.gone else here).append(card)
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    here.sort(key=lambda c: (c.added or oldest, c.id), reverse=True)
    past.sort(key=lambda c: (c.added or oldest, c.id), reverse=True)
    return here, past


def of_kind(cards: list[Card], kind: str, now: datetime | None = None) -> list[Card]:
    """The numbered and capped, the open vaults, or what is still to come by its date; all of them for anything else."""
    if kind == COMING:
        now = now or datetime.now(timezone.utc)
        far = datetime.max.replace(tzinfo=timezone.utc)
        coming = [c for c in cards if c.id[0] in "di" and c.at is not None and c.at > now - timedelta(hours=12) or c.badge == RELEASE]
        return sorted(coming, key=lambda c: (c.at or far, c.title))
    return [c for c in cards if c.tone == kind] if kind in KINDS else cards
