"""A new hobby box posted before eBay UK has enough sales to price it.

The usual check needs two or three sales, and on the morning of a release there may be none. By then other UK card shops have
had the box on their lists for weeks, so their prices say whether this one is cheap. When it would still make the profit the
user asks for at the *cheapest* of at least two other shops' prices, they are told at once, and told that it is a guess. Free:
no eBay search and no AI.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import User
from app.schemas import NormalizedLead
from app.services.card_box import is_release_box
from app.services.monitor_embed import read_monitor_post
from app.services.postage import with_postage
from app.services.product_key import plain_title, product_key
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED
from app.services.watchlist import WatchHit

logger = logging.getLogger("resell-intel.new-release")

MIN_SHOPS = 2
REPEAT_HOURS = 24
# Why a post got no price, when that says nothing against the product
NO_ANSWER = {"not_priced_few_matches", "not_priced_no_ebay", DEAD_END, OVER_CAP, RESERVED}


class NewReleaseAlert:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], history: Any,
                 notify: Callable[[WatchHit], Awaitable[Any]]) -> None:
        self.settings, self.session_factory, self.history, self.notify = settings, session_factory, history, notify
        self._told: dict[str, tuple[float, float]] = {}  # product -> when, at what price

    async def consider(self, lead: NormalizedLead) -> str:
        """What the other shops ask, when somebody was told; "" otherwise. Never raises."""
        try:
            return await self._consider(lead)
        except Exception as exc:
            logger.warning("Could not compare a new release with the other shops: %s", exc)
            return ""

    async def _consider(self, lead: NormalizedLead) -> str:
        post = read_monitor_post(lead.unified_text, list(lead.urls or []))
        if post is None or not (post.price and post.title and post.product_url) or not is_release_box(post.title):
            return ""
        title = plain_title(post.title)
        product = product_key(title)
        when, told = self._told.get(product, (0.0, 0.0))
        if not product or (time.time() - when < REPEAT_HOURS * 3600 and post.price >= told * 0.98):
            return ""
        asks = sorted(self.history.elsewhere(title, post.retailer or "").values())
        if len(asks) < MIN_SHOPS:
            return ""
        found = f"{len(asks)} other UK shops ask £{asks[0]:.0f} to £{asks[-1]:.0f}"
        sent = False
        for user_id, profit in self._who(title, post.price, asks[0]):
            sent = await self.notify(WatchHit(
                item_id=0, user_id=user_id, term=title, target_price_gbp=None, title=f"{found}. At £{asks[0]:.0f} it makes about £{profit:.0f}",
                price_gbp=post.price, was_price_gbp=None, url=post.product_url, shop=post.retailer or "", channel_name=lead.channel_name,
                source="unsold")) is not False or sent
        if sent:
            self._told[product] = (time.time(), post.price)
        return found if sent else ""

    def _who(self, title: str, price: float, value: float) -> list[tuple[int, float]]:
        from app.services.research import calculate_uk_roi
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        out = []
        with self.session_factory() as db:
            for user in db.execute(select(User).order_by(User.id.asc())).scalars().all():
                rt = with_postage(snapshot_settings(get_or_create_runtime_settings(db, self.settings, user.id)), title, price)
                roi = calculate_uk_roi(
                    buy_price_gbp=price, avg_sold_price_gbp=value, fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp,
                    min_roi_pct=rt.min_roi_pct, min_net_profit_gbp=rt.min_net_profit_gbp, cashback_pct=rt.default_cashback_pct or 0.0)
                if roi.qualified and rt.notify_high_roi:
                    out.append((user.id, roi.net_profit_gbp))
        return out
