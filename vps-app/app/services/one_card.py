"""One card per product on the shared feed, with its newest price.

The same product is posted again and again: at a new price, by another shop, or simply the next day. Each post stays a deal of its
own (its price, its sales, what you did with it); only the feed shows them as one card:

- The newest post is the card. The others are listed on it, and a cheaper one at another shop is named.
- A later post from the same shop page replaces the earlier ones, even when it is no longer worth buying or has sold out: an old
  price that is over never stands on the feed.
- Dismissing the card covers the posts before it. A later post is news again.

Two posts are one product only when their titles say so (services/product_key.py) and neither names another colour, size or number.
In doubt they stay two cards: one too many is seen, a missing one is not. Your own scans are always cards of their own.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deal, UserDealState
from app.services.link_checker import DEAD_STATUSES
from app.services.price_history import page_key, shop_id
from app.services.product_key import comparable, plain_title, product_key
from app.services.same_item import _other_colour
from app.services.user_state import not_dismissed, visible_to

_COLUMNS = (Deal.id, Deal.title, Deal.buy_url, Deal.retailer, Deal.channel_name, Deal.buy_price_gbp, Deal.posted_at, Deal.ingested_at,
            Deal.qualified, Deal.category, Deal.link_status, Deal.owner_user_id, Deal.bundle_items_json)
CHEAPER_FOR = timedelta(days=7)  # an older price at another shop has probably gone
_SIZES = {"extra small": "xs", "small": "s", "medium": "m", "large": "l", "extra large": "xl", "xx large": "xxl", "2xl": "xxl", "3xl": "xxxl"}
_SIZE_RE = re.compile(r"\b(?:extra\s+(?:small|large)|xx\s+large|small|medium|large|x{1,3}[sl]|[23]xl|(?:uk|eu|us|size|w|l|age)\s?\d{1,2}(?:\.5)?)\b"
                      r"|(?:size\s*:?\s*|[-–(,/]\s*)([sml])(?=\s*(?:$|[),/]))", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?<![\w.])\d{4,}(?![\w.])")  # an article number, a set number, a year


@dataclass(frozen=True)
class Post:
    id: str
    title: str
    url: str
    shop: str
    channel: str
    price: float
    when: datetime  # when it was posted, or found where that is not known
    qualified: bool
    category: str
    dead: bool
    mine: bool  # the user's own scan
    bundle: bool
    status: str = "new"  # what this user did with it


@dataclass
class Card:
    posts: list[Post]  # newest first
    over: set[str] = field(default_factory=set)  # posts whose price is over: a later post from the same page says otherwise

    def head(self, allowed: set[str] | None = None) -> Post | None:
        """The post that stands for the product: the newest one still worth buying, or else the newest."""
        covered = max((p.when for p in self.posts if p.status == "passed"), default=None)
        open_posts = [p for p in self.posts if not p.dead and p.id not in self.over and (covered is None or p.when > covered)]
        if allowed is not None:
            if not any(p.qualified and p.id in allowed for p in open_posts) and any(p.qualified for p in open_posts):
                return None  # the list of near misses leaves out what is a winner at another shop
            open_posts = [p for p in open_posts if p.id in allowed]
        return next((p for p in open_posts if p.qualified), None) or next(iter(open_posts), None)

    @property
    def wins(self) -> bool:
        """Worth buying, whatever this user did with it."""
        return any(p.qualified and not p.dead and p.id not in self.over for p in self.posts)

    def cheaper_than(self, head: Post) -> Post | None:
        """The cheapest other shop that asked less in the last days."""
        others = [p for p in self.posts if p.id != head.id and not p.dead and p.id not in self.over and p.status != "passed" and p.url
                  and p.when >= head.when - CHEAPER_FOR and p.price < head.price - 0.01 and shop_id(p.shop) != shop_id(head.shop)]
        return min(others, key=lambda p: p.price, default=None)

    def price_before(self, head: Post) -> float | None:
        """What the same shop asked in the last earlier post with another price."""
        return next((p.price for p in self.posts if p.when < head.when and shop_id(p.shop) == shop_id(head.shop)
                     and abs(p.price - head.price) > 0.01), None)


def _aware(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=timezone.utc) if when is not None and when.tzinfo is None else when


def _post(row, status: str = "new") -> Post:
    found = _aware(row.ingested_at) or datetime.now(timezone.utc)
    return Post(id=row.id, title=row.title or "", url=row.buy_url or "", shop=row.retailer or "", channel=row.channel_name or "",
                price=float(row.buy_price_gbp or 0), when=min(_aware(row.posted_at) or found, found), qualified=bool(row.qualified),
                category=row.category or "other", dead=(row.link_status or "") in DEAD_STATUSES, mine=row.owner_user_id is not None,
                bundle=(row.bundle_items_json or "[]") not in ("[]", ""), status=status)


# Working a title out takes about a millisecond, and the feed asks again for the same ones each time it is drawn
_key = lru_cache(maxsize=8192)(product_key)
_page = lru_cache(maxsize=8192)(page_key)


@lru_cache(maxsize=8192)
def _plain(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9£.]+", plain_title(title).lower()))


@lru_cache(maxsize=8192)
def _says(title: str) -> tuple[frozenset, frozenset]:
    """(the sizes, the long numbers) in a title."""
    sizes = {re.sub(r"\s+", " ", (m[1] or m[0]).lower()).strip() for m in _SIZE_RE.finditer(title)}
    return frozenset(_SIZES.get(s, s.replace(" ", "")) for s in sizes), frozenset(_NUMBER_RE.findall(title))


@lru_cache(maxsize=8192)
def _one_thing(title: str, other: str) -> bool:
    """Titles with the same key: do they agree on version, colour, size and number, whichever way round it is asked?"""
    if any(a and b and not a & b for a, b in zip(_says(title), _says(other))) or _other_colour(title.lower(), other.lower()):
        return False
    return comparable(title, other) and comparable(other, title)


def same_product(a: Post, b: Post) -> bool:
    if a.mine or b.mine:
        return a.id == b.id
    page, other_page = _page(a.url), _page(b.url)
    if _plain(a.title) == _plain(b.title):
        if page and page == other_page:
            return True
        if not a.bundle and not b.bundle and _key(a.title, a.url) and _key(a.title, a.url) == _key(b.title, b.url):
            return True
        # a name that fits many things ("Nike T-Shirt") is one product only where nothing says otherwise
        return shop_id(a.shop) == shop_id(b.shop) and not (page and other_page) and a.bundle == b.bundle
    if a.bundle or b.bundle:
        return False
    key = _key(a.title, a.url)
    return bool(key) and key == _key(b.title, b.url) and _one_thing(a.title, b.title)


def group(posts: list[Post], gone: list[Post] = ()) -> list[Card]:
    """The posts as cards, the product with the newest post first. ``gone``: posts whose link is dead; they are on no card, but a
    sold-out page takes its earlier posts along."""
    cards: list[Card] = []
    known: dict[str, list[Card]] = defaultdict(list)
    for post in sorted(posts, key=lambda p: (p.when, p.id), reverse=True):
        names = {n for n in (_key(post.title, post.url), f"title:{_plain(post.title)}") if n}
        card = next((c for n in names for c in known[n] if same_product(c.posts[0], post)), None)
        if card is None:
            card = Card(posts=[])
            cards.append(card)
        card.posts.append(post)
        for name in names:
            if not any(c is card for c in known[name]):
                known[name].append(card)
    by_page: dict[str, list[Post]] = defaultdict(list)
    for post in [*posts, *gone]:
        if not post.mine and (page := _page(post.url)):
            by_page[page].append(post)
    for card in cards:
        for post in card.posts:
            if not post.mine and any(later.when > post.when and (later.dead or later.qualified or later.price > post.price + 0.01)
                                     and same_product(later, post) for later in by_page.get(_page(post.url), ())):
                card.over.add(post.id)
    return cards


def feed_cards(db: Session, user_id: int | None) -> list[Card]:
    """Every product on the shared feed, with this user's own scans and what they did with each post."""
    rows = db.execute(select(*_COLUMNS).where(visible_to(user_id), Deal.status != "passed")).all()
    states = dict(db.execute(select(UserDealState.deal_id, UserDealState.status).where(UserDealState.user_id == user_id)).all()) if user_id else {}
    posts = [_post(row, states.get(row.id, "new")) for row in rows]
    return group([p for p in posts if not p.dead], [p for p in posts if p.dead])


def attach(db: Session, user_id: int | None, deal: Deal) -> None:
    """The same for one card that is drawn anew."""
    post = _post(deal)
    if post.mine or deal.status == "passed":
        return
    card = next((c for c in feed_cards(db, user_id) if any(p.id == deal.id for p in c.posts)), None)
    if card is not None and (card.head() or card.posts[0]).id == deal.id:
        deal.on_card = on_card(card, next(p for p in card.posts if p.id == deal.id))


def new_products(db: Session, user_id: int | None, after: datetime) -> int:
    """How many products got a winner after this moment, without what the user dismissed."""
    rows = db.execute(select(*_COLUMNS).where(visible_to(user_id), Deal.ingested_at > after, Deal.qualified.is_(True), Deal.status != "passed",
                                              Deal.link_status.notin_(DEAD_STATUSES), not_dismissed(user_id))).all()
    return len(group([_post(row) for row in rows]))


def others_from_page(db: Session, deal: Deal) -> list[Deal]:
    """The other posts of this product from the same shop page: when that page is sold out, so are they."""
    page = page_key(deal.buy_url)
    if not page:
        return []
    this = _post(deal)
    scope = Deal.owner_user_id.is_(None) if deal.owner_user_id is None else Deal.owner_user_id == deal.owner_user_id
    rows = db.execute(select(*_COLUMNS).where(scope, Deal.id != deal.id, Deal.status != "passed", Deal.link_status.notin_(DEAD_STATUSES))).all()
    same = [p.id for p in map(_post, rows) if _page(p.url) == page and same_product(this, p)]
    return list(db.execute(select(Deal).where(Deal.id.in_(same))).scalars()) if same else []


def on_card(card: Card, head: Post) -> dict:
    """What the card says about the product's other posts."""
    others = [p for p in card.posts if p.id != head.id]
    return {"others": others, "over": card.over, "cheaper": card.cheaper_than(head), "before": card.price_before(head),
            "bought": any(p.status == "bought" for p in others), "watching": any(p.status == "watching" for p in others),
            "words": " ".join(sorted({w for p in others for w in f"{p.title} {p.shop} {p.channel}".lower().split()}))}
