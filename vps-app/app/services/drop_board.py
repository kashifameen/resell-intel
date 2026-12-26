"""What /drops ("Vinyl & Drops") shows: everything limited that any part of the app found, on one page.

Three tables hold them, each filled by those who find them:

* ``drop_items``: records at Blood Records, Bad World, Assai, Crash Records and Recordstore; collector's editions, Black Library books, whole
  Pop Mart sets and hobby boxes from the Discord channels (services/drop_items.py). Ids "i12".
* ``drops``: what goes on sale at a set time, at Super Rare Games, Mattel Creations or by the daily research (services/drop_calendar.py). "d5".
* ``raffles``: launch draws, Topps launches and the release radar (services/raffles.py, topps_launches.py, release_radar.py). "r" and its id.

An alert about any of them opens it here, or on /raffles where its estimate is. Nothing on this page costs a search.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Drop, DropItem, Raffle
from app.services import lanes
from app.services.card_box import is_release_box
from app.services.drop_calendar import LANE_NAMES as CALENDAR_NAMES, full_name, moment, terms, when_label
from app.services.drop_items import MOST_SHOWN, aware, was_told
from app.services.raffles import is_invite_text, preorder_label
from app.services.scarcity import CAPPED, LONDON, UNSTATED, VAULT, artist_in, is_long_wait, is_numbered, last_day, on_list, wait_days
from app.services.vinyl_drops import wait_words, when_out

GONE_DAYS = 14  # how long something sold out, closed or opened stays at the end of the page
OPENED_DAYS = 3  # and how long one that opened at a set time counts as something to be had
STALE_DAYS = 10  # a channel's post says once that a thing is there, never that it has gone: after so long nobody can say
AHEAD_DAYS = 90
A_PAGE = 60  # cards on one page

VINYL, BOOKS, GAMES, RADAR = "vinyl", "books", "games", "radar"
PILLS = {VINYL: "Vinyl", BOOKS: "Warhammer & Books", GAMES: "Games & Collectibles", RADAR: "Upcoming Radar"}
KINDS = {"capped": "Numbered / Capped", "vault": "Open vaults"}
LANE_NAMES = {**CALENDAR_NAMES, "cards": "Trading cards", "film": "Films"}
_PILL_OF = {lanes.VINYL: VINYL, lanes.WARHAMMER: BOOKS, lanes.BOOK: BOOKS}


@dataclass
class Card:
    id: str
    pill: str
    lane: str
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
    silent: bool = False
    told: bool = False
    gone: str = ""  # Sold out, Closed …
    buy: str = "Buy"
    more_url: str = ""  # our own page with more about it
    more: str = ""
    added: datetime | None = None
    at: datetime | None = None  # when it opens or comes out, for the radar

    @property
    def vinyl(self) -> bool:
        return self.pill == VINYL


def page_of(ids: Iterable[str]) -> str:
    """The address an alert opens: these at the top of the page."""
    ids = list(ids)[:MOST_SHOWN]
    return f"/drops?show={','.join(ids)}#drop-{ids[0]}" if ids else "/drops"


def is_told(drop: Drop, artists: list[str]) -> bool:
    """Whether a coming drop is worth a message: a record only when its run is stated or its artist is on the user's A-List."""
    return drop.lane != lanes.VINYL or bool(drop.run_size) or is_numbered(full_name(drop)) or bool(on_list(artists, artist_in(drop.title), drop.title))


def _badge(edition: str, *, clock: bool, lane: str) -> tuple[str, str]:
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


def _of_item(row: DropItem, user_id: int, artists: list[str], now: datetime) -> Card:
    today, closes = now.astimezone(LONDON).date(), aware(row.closes_at)
    closed = closes is not None and closes <= now
    badge, tone = _badge(row.edition, clock=closes is not None, lane=row.lane)
    artist = row.artist
    told = was_told(row, user_id)
    waiting = row.pre_order and (wait_days(row.out_on, today) or not row.out_on)
    return Card(
        id=f"i{row.id}", pill=_PILL_OF.get(row.lane, GAMES), lane=LANE_NAMES.get(row.lane, row.lane), title=row.title, shop=row.shop, price=row.price_gbp, url=row.url, image=row.image,
        cart_url=row.cart_url, badge=badge, tone=tone, run=f"/{row.run_size:,}" if row.run_size else "", facts=["Numbered"] if row.numbered else [],
        when=_out_line(row.out_on, today, row.pre_order), long_wait=is_long_wait(row.out_on, today),
        closes=f"Vault {'closed' if closed else 'closes'} {_clock(closes)}" if closes else "", note=row.note, artist=artist,
        listed=bool(on_list(artists, artist, row.title, row.about)), can_list=row.lane == lanes.VINYL and bool(artist), told=told,
        silent=not told and row.lane == lanes.VINYL and row.edition != CAPPED and not on_list(artists, artist, row.title, row.about),
        gone="Sold out" if not row.in_stock else "Vault closed" if closed else "",
        buy="Pre-order" if waiting else "Buy", added=aware(row.changed_at))


def _of_drop(row: Drop, artists: list[str], now: datetime) -> Card:
    opens, name = moment(row.opens_at_uk), full_name(row)
    capped = bool(row.run_size) or is_numbered(name)
    is_open = opens <= now
    when = f"{'Opened' if is_open and 'T' in row.opens_at_uk else 'On sale'} {when_label(row.opens_at_uk)}"
    if "T" not in row.opens_at_uk:
        when += ", hour not known"
    elif not row.time_stated:
        when += " (usual hour, not confirmed)"
    vinyl, artist = row.lane == lanes.VINYL, artist_in(row.title) if row.lane == lanes.VINYL else ""
    return Card(
        id=f"d{row.id}", pill=_PILL_OF.get(row.lane, GAMES), lane=LANE_NAMES.get(row.lane, row.lane), title=name, shop=row.shop, price=row.price_gbp, url=row.url, image=row.image,
        badge="Numbered / Capped" if capped else "Run not stated", tone="capped" if capped else "", run=f"/{row.run_size:,}" if row.run_size else "",
        facts=[t for t in terms(row) if not t.endswith(" copies")], when=when, artist=artist, listed=bool(on_list(artists, artist, row.title)), can_list=vinyl and bool(artist),
        silent=not row.alerts or not is_told(row, artists), told=bool(row.told_at) and row.alerts and is_told(row, artists), buy="Open shop page",
        gone="Opened a while ago, may have gone" if opens < now - timedelta(days=OPENED_DAYS) else "", added=aware(row.first_seen), at=opens)


def _release_day(row: Raffle) -> datetime | None:
    for said in (row.release_date or "", row.preorder_state or ""):
        if (day := last_day(said[:10])) is not None:
            return datetime(day.year, day.month, day.day, tzinfo=LONDON).astimezone(timezone.utc)
    return None


def _of_raffle(row: Raffle, now: datetime) -> Card:
    radar, closes = row.source == "radar", aware(row.closes_at)
    lane = lanes.lane_of(row.title, row.entry_url) or ("cards" if is_release_box(row.title) else "")
    out = row.release_date or ""
    day = last_day(out[:10])
    when = f"Out {f'{day:%-d %b %Y}' if day is not None and len(out) >= 10 else out}" if out else ""
    facts = [f"Pre-orders open {opens}" for opens in [preorder_label(row.preorder_state)] if opens] or (["Pre-orders open now"] if row.preorder_state == "open" else [])
    if row.est_profit_gbp is not None:
        facts.append(f"Est. profit £{row.est_profit_gbp:.0f}")
    closed = row.status != "open" or closes is not None and closes <= now
    return Card(
        id=f"r{row.id}", pill=RADAR if radar else _PILL_OF.get(lane, GAMES), lane=LANE_NAMES.get(lane, "Release") if lane else "Release", title=row.title or "Untitled draw",
        shop=row.retailer or ("UK shops" if radar else "Shop not named"), price=row.retail_price_gbp, url=row.entry_url, image=row.image_url,
        badge="Upcoming release" if radar else "By invitation" if is_invite_text(row.raw_text) else "Launch draw", tone="radar", facts=facts, when=when,
        closes=f"{'Closed' if closed else 'Closes'} {_clock(closes)}" if closes else "", told=bool(row.notified_at or row.preorder_alert_at), gone="Closed" if closed else "",
        buy="Where to buy" if radar else "Enter", more_url=f"/raffles?show={row.id}#raffle-{row.id}", more="The estimate", added=aware(row.created_at), at=_release_day(row))


def _ids(show: str) -> list[str]:
    """The ids an alert's address names, each once."""
    return list(dict.fromkeys(part for part in (show or "").split(",") if len(part) > 1 and part[0] in "idr"))[:MOST_SHOWN]


def named(db: Session, show: str, user_id: int, artists: list[str], now: datetime | None = None) -> list[Card]:
    """The ones an alert is about, whatever has become of them since."""
    now, ids = now or datetime.now(timezone.utc), _ids(show)
    numbers = {kind: [int(i[1:]) for i in ids if i[0] == kind and i[1:].isdigit() and len(i) < 12] for kind in "id"}
    found: dict[str, Card] = {}
    if numbers["i"]:
        found |= {f"i{r.id}": _of_item(r, user_id, artists, now) for r in db.execute(select(DropItem).where(DropItem.id.in_(numbers["i"]))).scalars()}
    if numbers["d"]:
        found |= {f"d{r.id}": _of_drop(r, artists, now) for r in db.execute(select(Drop).where(Drop.id.in_(numbers["d"]))).scalars()}
    if raffles := [i[1:] for i in ids if i[0] == "r"]:
        found |= {f"r{r.id}": _of_raffle(r, now) for r in db.execute(select(Raffle).where(Raffle.id.in_(raffles))).scalars()}
    return [found[i] for i in ids if i in found]


def everything(db: Session, user_id: int, artists: list[str], now: datetime | None = None, *, calendar_on: Any = None) -> tuple[list[Card], list[Card]]:
    """(what can be had or is coming, what has gone lately), each newest first."""
    now = now or datetime.now(timezone.utc)
    since, today = now - timedelta(days=GONE_DAYS), now.astimezone(LONDON).date()
    here: list[Card] = []
    past: list[Card] = []
    rows = db.execute(select(DropItem).where(or_(DropItem.in_stock.is_(True), DropItem.changed_at >= since))).scalars()
    for row in rows:
        card = _of_item(row, user_id, artists, now)
        if not card.gone and row.source not in ("label", "shop") and aware(row.seen_at) < now - timedelta(days=STALE_DAYS) and not wait_days(row.out_on, today):
            card.gone = "Posted a while ago, may have gone"
        if card.gone and (aware(row.closes_at) or now) < since:
            continue
        (past if card.gone else here).append(card)
    upcoming = select(Drop).where(Drop.opens_at_uk >= (today - timedelta(days=GONE_DAYS)).isoformat(), Drop.opens_at_uk < (today + timedelta(days=AHEAD_DAYS)).isoformat())
    for row in db.execute(upcoming).scalars():
        if calendar_on is None or calendar_on(row.source):
            card = _of_drop(row, artists, now)
            (past if card.gone else here).append(card)
    for row in db.execute(select(Raffle).where(or_(Raffle.status == "open", Raffle.closes_at >= since))).scalars():
        card = _of_raffle(row, now)
        if card.gone and row.source == "radar" or row.recommendation == "skip":
            continue
        (past if card.gone else here).append(card)
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    here.sort(key=lambda c: (c.added or oldest, c.id), reverse=True)
    past.sort(key=lambda c: (c.added or oldest, c.id), reverse=True)
    return here, past


def of_pill(cards: list[Card], pill: str, now: datetime | None = None) -> list[Card]:
    """The radar is everything still to come, whatever it is, by its date; the other pills hold their own kinds."""
    if pill == RADAR:
        now = now or datetime.now(timezone.utc)
        far = datetime.max.replace(tzinfo=timezone.utc)
        coming = [c for c in cards if c.pill == RADAR or c.id[0] == "d" and c.at is not None and c.at > now - timedelta(hours=12)]
        return sorted(coming, key=lambda c: (c.at or far, c.title))
    return [c for c in cards if c.pill == pill] if pill in PILLS else cards


def of_kind(cards: list[Card], kind: str) -> list[Card]:
    """On the Vinyl pill: only the numbered and capped, or only the open vaults."""
    return [c for c in cards if c.tone == kind] if kind in KINDS else cards
