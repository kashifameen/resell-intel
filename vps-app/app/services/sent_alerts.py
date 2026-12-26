"""Every alert a user was sent, kept so that it can be found again in the app (/alerts/sent, "Past alerts").

A phone's alert is gone once it is tapped or swiped away, and most of them were kept nowhere: a watchlist hit opened the shop, and the
deal itself was hidden on the feed when it made no profit. The user, 26 Dec: "I've got a notification for Aloy & Varl vs. Shell-Walker
& Sawtooth on the app but I can't access where those deals are stored".

``keep`` stores one before it goes out, so that a tap can open it; ``unsent`` takes it off the list again when nobody seems to have got it.
``checks`` finds what the app itself worked out for the same product at about the same time: the alert goes out first, the eBay price
follows. Which posts are one product is the feed's own question (services/one_card.py), and what a set is worth today the auction
hunter's (services/max_bid.py): neither is answered a second way here."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal, SentAlert, WatchItem, web_link
from app.services import one_card
from app.services.postage import with_postage
from app.services.user_state import visible_to
from app.services.watchlist import WatchHit, hit_alert

logger = logging.getLogger("resell-intel.sent-alerts")

KEEP_DAYS = 60
A_PAGE = 30
SHELVES = {"deal": "Deals", "watchlist": "Watchlist", "retiring": "Long-term holds", "release": "Raffles and releases", "auction": "Auctions", "holding": "Holdings"}
_SHELF_OF = {"raffle": "release", "limited": "release", "drop": "release", "auctions": "auction"}  # by the kind of alert (services/notifier.py)
CHECKED_BEFORE, CHECKED_AFTER = timedelta(hours=2), timedelta(hours=24)  # so far from the alert its own eBay check may lie
NO_CHECK = "-"  # on an alert that was never checked, once its time for that is over
KNOWN_FOR = timedelta(days=14)  # so old the last sold prices may be to be named in a new alert


@dataclass
class About:
    """What an alert is about, beyond its words."""
    title: str = ""
    url: str = ""
    price: float | None = None
    shelf: str = ""  # one of SHELVES; "" = by the kind of alert
    deal_id: str = ""
    items: list[tuple[str, str]] = field(default_factory=list)  # (words, link) of each product in one message about several
    open_here: bool = False  # a tap opens the kept alert, not the address it was sent with


def _utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _pairs(links: Iterable[tuple[str, str]]) -> str:
    return json.dumps([[str(label)[:200], web_link(url)] for label, url in links if label], ensure_ascii=False)  # searched as it stands


def keep(session_factory: sessionmaker[Session], user_id: int, kind: str, title: str, body: str, links: Iterable[tuple[str, str]] = (),
         about: About | None = None, now: datetime | None = None) -> int:
    """Store one alert and return its number; 0 when it could not be stored, which never stops the alert itself."""
    about, now = about or About(), now or datetime.now(timezone.utc)
    try:
        with session_factory() as db:
            db.execute(delete(SentAlert).where(SentAlert.sent_at < now - timedelta(days=KEEP_DAYS)))
            row = SentAlert(user_id=user_id, shelf=about.shelf or _SHELF_OF.get(kind, kind if kind in SHELVES else "watchlist"), title=title[:300], body=body[:4000],
                            links_json=_pairs((label, url) for label, url in links if web_link(url)), items_json=_pairs(about.items),
                            product_title=about.title[:300], product_url=about.url, price_gbp=about.price, deal_id=about.deal_id, sent_at=now)
            db.add(row)
            db.commit()
            return row.id
    except Exception as exc:
        logger.warning("Could not keep an alert: %s", exc.__class__.__name__)
        return 0


def unsent(session_factory: sessionmaker[Session], number: int) -> None:
    """Nobody seems to have got it: off the list, and whoever sent it may try again. It can still be opened, for a server that took the
    message and then did not answer in time has passed it on all the same."""
    try:
        with session_factory() as db:
            db.execute(update(SentAlert).where(SentAlert.id == number).values(reached=False))
            db.commit()
    except Exception as exc:
        logger.warning("Could not mark an alert as not sent: %s", exc.__class__.__name__)


def listed(db: Session, user_id: int, *, shelf: str = "", words: str = "", before: int = 0) -> tuple[list[SentAlert], bool]:
    """(the newest that fit, whether there are older ones). ``before``: only those older than this one."""
    query = select(SentAlert).where(SentAlert.user_id == user_id, SentAlert.reached.is_(True))
    if shelf in SHELVES:
        query = query.where(SentAlert.shelf == shelf)
    for word in words.split()[:12]:
        query = query.where(or_(*(column.icontains(word, autoescape=True) for column in (SentAlert.title, SentAlert.body, SentAlert.product_title, SentAlert.items_json))))
    if before:
        at = select(SentAlert.sent_at).where(SentAlert.id == before, SentAlert.user_id == user_id).scalar_subquery()
        query = query.where(or_(SentAlert.sent_at < at, and_(SentAlert.sent_at == at, SentAlert.id < before)))
    rows = db.execute(query.order_by(SentAlert.sent_at.desc(), SentAlert.id.desc()).limit(A_PAGE + 1)).scalars().all()
    return list(rows[:A_PAGE]), len(rows) > A_PAGE


def shelves(db: Session, user_id: int) -> dict[str, int]:
    """How many are kept on each shelf, for the shelves that hold any."""
    found = dict(db.execute(select(SentAlert.shelf, func.count(SentAlert.id)).where(SentAlert.user_id == user_id, SentAlert.reached.is_(True)).group_by(SentAlert.shelf)).all())
    return {shelf: found[shelf] for shelf in SHELVES if found.get(shelf)}


def _as_post(a: SentAlert) -> one_card.Post:
    return one_card.Post(id="", title=a.product_title, url=a.product_url, shop="", channel="", price=a.price_gbp or 0.0, when=_utc(a.sent_at), qualified=False, category="", dead=False,
                         mine=False, bundle=False)


def _same_name_or_page(a: one_card.Post, b: one_card.Post) -> bool:
    """Worth the full question: ``one_card.same_product`` would need two seconds for a page of alerts."""
    key, page = one_card._key(a.title, a.url), one_card.page_of(a.url)
    return bool(key) and key == one_card._key(b.title, b.url) or page is not None and page.is_same(one_card.page_of(b.url))


def checks(db: Session, user_id: int, alerts: list[SentAlert], now: datetime | None = None) -> dict[int, Deal]:
    """alert number -> the deal with the app's own eBay check of the same product: the one at the price nearest to the alert's, then the
    nearest in time. It is looked for anew until the day after the alert, for the alert's own check may still be to come, and then kept."""
    now = now or datetime.now(timezone.utc)
    found = {a.id: a.deal_id for a in alerts if a.deal_id}
    if open_ones := [a for a in alerts if not a.deal_id and a.product_title]:
        near = or_(*(Deal.ingested_at.between(a.sent_at - CHECKED_BEFORE, a.sent_at + CHECKED_AFTER) for a in open_ones))
        posts = [(_utc(row.ingested_at), one_card.as_post(row)) for row in db.execute(select(*one_card._COLUMNS).where(Deal.owner_user_id.is_(None), near))]
        for a in open_ones:
            mine, at = _as_post(a), _utc(a.sent_at)
            same = [(abs(p.price - mine.price) if a.price_gbp is not None else 0.0, abs(seen - at), p.id) for seen, p in posts
                    if at - CHECKED_BEFORE <= seen <= at + CHECKED_AFTER and _same_name_or_page(mine, p) and one_card.same_product(mine, p)]
            found[a.id] = min(same)[2] if same else NO_CHECK
        over = {a.id: found[a.id] for a in open_ones if _utc(a.sent_at) + CHECKED_AFTER < now}
        try:
            for number, deal_id in over.items():
                db.execute(update(SentAlert).where(SentAlert.id == number).values(deal_id=deal_id).execution_options(synchronize_session=False))
            db.commit()
        except OperationalError as exc:  # the database is busy: it is worked out again next time
            db.rollback()
            logger.info("Could not remember the checks of some alerts: %s", exc.__class__.__name__)
    deals = {d.id: d for d in db.execute(select(Deal).where(Deal.id.in_(set(found.values()) - {NO_CHECK}), visible_to(user_id))).scalars()} if found else {}
    return {number: deals[deal_id] for number, deal_id in found.items() if deal_id in deals}


def worth_today(book, runtime, user_id: int, title: str, price: float | None, now: datetime | None = None) -> str:
    """"Sells for about £25.77 on eBay now: a loss of £6.07 if you sold it today", from sold prices the app already has (``book``: the
    auction hunter's), or "". Without cashback, as in every other alert. No search is made."""
    from app.services.research import calculate_uk_roi

    known = book.price_of(user_id, title) if price else None
    if known is None or known.on < (now or datetime.now(timezone.utc)) - KNOWN_FOR:
        return ""
    sized = with_postage(runtime, title, price)
    today = round(calculate_uk_roi(buy_price_gbp=price, avg_sold_price_gbp=known.market, fee_pct=sized.platform_fee_pct, shipping_gbp=sized.default_shipping_gbp, min_roi_pct=0.0,
                             min_net_profit_gbp=0.0).net_profit_gbp, 2)
    return f"Sells for about £{known.market:.2f} on eBay now: " + (f"£{today:.2f} profit" if today > 0 else f"a loss of £{-today:.2f}" if today < 0 else "just your money back") + " if you sold it today"


def first_fill(session_factory: sessionmaker[Session], now: datetime | None = None) -> int:
    """The first start with this list: the last hit of every watchlist entry goes on it, so that alerts already on a phone are found too."""
    now = now or datetime.now(timezone.utc)
    try:
        with session_factory() as db:
            if db.execute(select(SentAlert.id).limit(1)).first() is not None:
                return 0
            items = db.execute(select(WatchItem).where(WatchItem.hits > 0, WatchItem.last_hit_title != "", WatchItem.last_hit_at >= now - timedelta(days=KEEP_DAYS))).scalars().all()
            for w in items:
                profit = round(w.payout_gbp - w.last_hit_price_gbp, 2) if w.source and w.payout_gbp is not None and w.last_hit_price_gbp else None
                title, body = hit_alert(WatchHit(w.id, w.user_id, w.term, w.target_price_gbp, w.last_hit_title, w.last_hit_price_gbp, None, w.last_hit_url, w.last_hit_shop, "",
                                                 w.source, profit, rrp_gbp=w.rrp_gbp))
                db.add(SentAlert(user_id=w.user_id, shelf="retiring" if w.source == "retiring" else "watchlist", title=title[:300], body=body, links_json=_pairs([("Buy", w.last_hit_url)] if w.last_hit_url else []),
                                 items_json="[]", product_title=w.last_hit_title, product_url=w.last_hit_url, price_gbp=w.last_hit_price_gbp, deal_id="", sent_at=w.last_hit_at))
            db.commit()
            return len(items)
    except Exception as exc:
        logger.warning("Could not put the last watchlist hits on the list of alerts: %s", exc.__class__.__name__)
        return 0
