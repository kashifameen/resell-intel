"""What the shop pages on the feed ask now.

A deal keeps the price it was posted at. The same page is often posted again at another price, and most of those posts never
become a deal: they repeat one of the last 24 hours, or no longer pay. This notes the newest price of each page that is on the
feed, so its card can say "Now £64.99 here (seen 2h ago)", and of each page an alert for a set to hold was about (services/long_holds.py).

It only says so. A price may be read wrongly (another seller's, a "retail price", the price before a voucher), so nothing is hidden,
no alert is sent and nothing is searched for because of it, and it is no part of the price history that finds bargains. The next post
puts a wrong one right.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Deal, PagePrice, WatchItem
from app.services import one_card
from app.services.code_price import price_without_code
from app.services.link_checker import DEAD_STATUSES

logger = logging.getLogger("resell-intel.page-price")

LOOK_AGAIN_SECONDS = 60.0  # which pages are on the feed
KEEP = timedelta(days=30)
SAME_GBP, SAME_SHARE = 0.50, 0.01  # less than this apart is the same price
MISREAD = 4.0  # this many times dearer or cheaper is a deposit, a case of them or another thing


class PagePrices:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self.stats = {"noted": 0}
        self._pages: set[str] = set()
        self._looked = float("-inf")

    def note(self, url: str, title: str, price: float | None, when: datetime | None = None) -> bool:
        """A post of that time, or a shop's own list, says what this page asks. Kept only for the pages above. Never raises."""
        page = one_card.page_of(url)
        if page is None or not price or price <= 0:
            return False
        try:
            if (look := time.monotonic() - self._looked >= LOOK_AGAIN_SECONDS) is False and page.id not in self._pages:
                return False  # asked for thousands of products of a shop's list
            with self.session_factory() as db:
                if look:
                    self._look(db)
                if page.id not in self._pages:
                    return False
                row, when = db.get(PagePrice, page.id), when or datetime.now(timezone.utc)
                if row is not None and one_card.aware(row.seen_at) > when:
                    return False  # after a lost connection the posts of the last hours come in late
                row = row or PagePrice(key=page.id)
                row.title, row.price_gbp, row.seen_at = (title or "")[:300], float(price), when
                db.add(row)
                db.commit()
        except Exception as exc:
            logger.debug("Page price not kept: %s", exc)
            return False
        self.stats["noted"] += 1
        return True

    def _look(self, db: Session) -> None:
        urls = db.execute(select(Deal.buy_url).where(Deal.owner_user_id.is_(None), Deal.status != "passed", Deal.link_status.notin_(DEAD_STATUSES),
                                                     Deal.buy_url != "")).scalars()
        told = db.execute(select(WatchItem.last_hit_url).where(WatchItem.source == "retiring", WatchItem.last_hit_url != "")).scalars()
        self._pages = {page.id for url in (*urls, *told) if (page := one_card.page_of(url))}
        self._looked = time.monotonic()
        db.execute(delete(PagePrice).where(PagePrice.seen_at < datetime.now(timezone.utc) - KEEP))
        db.commit()


def rows_of(db: Session, urls: set[str]) -> dict[str, PagePrice]:
    """What was noted of these pages: address -> row."""
    pages = {url: page.id for url in urls if (page := one_card.page_of(url))}
    rows = {row.key: row for row in db.execute(select(PagePrice).where(PagePrice.key.in_(set(pages.values())))).scalars()} if pages else {}
    return {url: rows[key] for url, key in pages.items() if key in rows}


def since(row: PagePrice | None, title: str, asked: float, when: datetime) -> tuple[float, datetime, str] | None:
    """(price, when it was read, the title it was read under), if it was read after that and is of the same thing."""
    if row is None or asked <= 0:
        return None
    price, seen = row.price_gbp, one_card.aware(row.seen_at)
    return (price, seen, row.title or "") if seen > when and asked / MISREAD <= price <= asked * MISREAD and one_card.same_page_product(title, row.title) else None


def attach(db: Session, deals: list[Deal]) -> None:
    """``deal.page_now`` = {"price", "when", "net", "code"} where its page has asked another price since the deal was posted, for its card.
    ``deal.page_read`` = (price, when, title) says it to the penny, whatever it was, and for the user's own deals too."""
    rows = rows_of(db, {deal.buy_url or "" for deal in deals})
    for deal in deals:
        asked, post = float(deal.buy_price_gbp or 0), one_card.as_post(deal)
        if (read := since(rows.get(deal.buy_url or ""), post.title, asked, post.when)) is None:
            continue
        price, when, title = deal.page_read = read
        if deal.owner_user_id is not None or abs(price - asked) < max(SAME_GBP, asked * SAME_SHARE):
            continue
        if price > asked and (deal.before_move_json or "{}") == "{}" and one_card.before_the_code(post, price):  # after a move a code is the first shop's
            continue
        shelf = price_without_code(price)
        code = one_card.needs_code(title) or bool(shelf) and abs(shelf[0] - asked) < 0.02
        deal.page_now = {"price": price, "when": when, "net": float(deal.net_profit_gbp or 0) - (price - asked), "code": code}
