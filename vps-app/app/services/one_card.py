"""One card per product on the shared feed, with its newest price.

The same product is posted again and again: at a new price, by another shop, or simply the next day. Each post stays a deal of its
own (its price, its sales, what you did with it); only the feed shows them as one card:

- The newest post is the card. The others are listed on it, and a cheaper one at another shop is named.
- A later post from the same shop page replaces the earlier ones, even when it is no longer worth buying or has sold out: an old
  price that is over never stands on the feed.
- Dismissing the card covers the posts before it. A later post is news again.

Two posts are one product only when their titles say so (services/product_key.py) and neither names another colour, size or number.
Two pages of one shop are two products, however alike the titles. In doubt they stay two cards: one too many is seen, a missing one
is not. Your own scans are always cards of their own.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import parse_qsl

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deal, UserDealState
from app.services.link_checker import DEAD_STATUSES, unwrap_affiliate
from app.services.price_history import page_key, shop_id
from app.services.product_key import _PACKS_RE, comparable, plain_title, product_key
from app.services.safe_web import split_url
from app.services.same_item import _other_colour, kind_conflict
from app.services.user_state import not_dismissed, visible_to

_COLUMNS = (Deal.id, Deal.title, Deal.buy_url, Deal.retailer, Deal.channel_name, Deal.buy_price_gbp, Deal.posted_at, Deal.ingested_at,
            Deal.qualified, Deal.category, Deal.link_status, Deal.owner_user_id, Deal.bundle_items_json)
CHEAPER_FOR = timedelta(days=7)  # an older price at another shop has probably gone
_SIZES = {"extra small": "xs", "small": "s", "medium": "m", "large": "l", "extra large": "xl", "xx large": "xxl", "2xl": "xxl", "3xl": "xxxl"}
_SIZE_RE = re.compile(r"\b(?:extra\s+(?:small|large)|xx\s+large|small|medium|large|x{1,3}[sl]|[23]xl|(?:uk|eu|us|size|w|l|age)\s?\d{1,2}(?:\.5)?)\b"
                      r"|(?:size\s*:?\s*|[-–(,/]\s*)([sml])(?=\s*(?:$|[),/]))", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?<![\w.])\d{4,}(?![\w.])")  # an article number, a set number, a year
_TWIN_RE = re.compile(r"\b(?:scarlet|violet|sword|shield|brilliant\s+diamond|shining\s+pearl)\b", re.IGNORECASE)  # two games with one name
_PASS_ON = ("hotukdeals.com", "amzn.to", "amzn.eu", "bit.ly", "tinyurl.com")  # an address of its own for every post
_ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([a-z0-9]{10})(?:/|$)")
_CODE_RE = re.compile(r"(?:\b(?:with|using|use|via|after|apply)|\bw/)\s*(?:[\w£%.]+\s+){0,2}(?:vouchers?|coupons?|codes?)\b|\b(?:discount|off|price)\s+(?:applied\s+)?at\s+checkout\b"
                      r"|\b(?:vouchers?|coupons?)\s+(?:applied|price)\b", re.IGNORECASE)  # the page itself always asks more
_WHICH_ONE = {"variant", "colcode", "id", "pid", "sku", "productid"}  # behind the "?" or "#": the colour, or the product itself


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
    covered: datetime | None = None  # the user dismissed the product as it was then
    past: list[Post] = field(default_factory=list)  # posts whose link is dead, but the user did something with them

    def head(self, allowed: set[str] | None = None) -> Post | None:
        """The post that stands for the product: the newest one still worth buying, or else the newest."""
        open_posts = [p for p in self.posts if not p.dead and p.id not in self.over and (self.covered is None or p.when > self.covered)]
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
        newest: dict[str, Post] = {}
        for p in self.posts:
            newest.setdefault(shop_id(p.shop), p)
        others = [p for shop, p in newest.items() if shop != shop_id(head.shop) and not p.dead and p.id not in self.over and p.status != "passed"
                  and p.url and p.when >= head.when - CHEAPER_FOR and p.price < head.price - 0.01]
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


def _bare(title: str) -> str:
    """The title without "(£70.93 With Code)": how to get the price is no part of the product."""
    if not _CODE_RE.search(title):
        return title
    title = re.sub(r"\([^()]*\)", lambda m: "" if _CODE_RE.search(m[0]) else m[0], title)
    return re.sub(r"\s+", " ", _CODE_RE.sub("", title)).strip(" -–|,")


# Working a title out takes about a millisecond, and the feed asks again for the same ones each time it is drawn
@lru_cache(maxsize=8192)
def _key(title: str, url: str) -> str:
    return product_key(_bare(title), url)


@dataclass(frozen=True)
class Page:
    key: str
    host: str
    which: tuple[tuple[str, str], ...]  # the colour or the product, where the address says so behind the "?" or "#"

    @property
    def passes_on(self) -> bool:
        """The address of a post about it, not the shop's own page."""
        return any(self.host == h or self.host.endswith(f".{h}") for h in _PASS_ON)

    def is_same(self, other: "Page | None") -> bool:
        mine, theirs = dict(self.which), dict(other.which if other else ())
        return other is not None and self.key == other.key and all(theirs.get(k, v) == v for k, v in mine.items())


@lru_cache(maxsize=8192)
def _page(url: str) -> Page | None:
    url = unwrap_affiliate(url or "")
    parts, key = split_url(url), page_key(url)
    if not key:
        return None
    host = (parts.hostname or "").lower().removeprefix("www.")
    if "amazon." in host and (asin := _ASIN_RE.search(parts.path.lower())):
        key = f"{host}/{asin[1]}"  # its addresses carry the name, or where the visitor came from
    said = [*parse_qsl(parts.query), *parse_qsl(parts.fragment)]
    return Page(key, host, tuple(sorted((k.lower(), v.lower()) for k, v in said if k.lower() in _WHICH_ONE)))


@lru_cache(maxsize=8192)
def _plain(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9£.]+", plain_title(_bare(title)).lower()))


@lru_cache(maxsize=8192)
def _says(title: str) -> tuple[frozenset, ...]:
    """What tells two of a kind apart: the sizes, the long numbers, how many packs, and which of two games with one name."""
    sizes = {re.sub(r"\s+", " ", (m[1] or m[0]).lower()).strip() for m in _SIZE_RE.finditer(title)}
    return (frozenset(_SIZES.get(s, s.replace(" ", "")) for s in sizes), frozenset(_NUMBER_RE.findall(title)), frozenset(_PACKS_RE.findall(title)),
            frozenset(m.lower() for m in _TWIN_RE.findall(title)))


@lru_cache(maxsize=8192)
def _agree(title: str, other: str) -> bool:
    """Neither names another colour, size or number. One of them may leave it out."""
    return all(not a or not b or a <= b or b <= a for a, b in zip(_says(title), _says(other))) and not _other_colour(title.lower(), other.lower())


@lru_cache(maxsize=8192)
def _one_thing(title: str, other: str) -> bool:
    """Titles with the same key: do they agree on the version, whichever way round it is asked?"""
    title, other = _bare(title), _bare(other)
    return comparable(title, other) and comparable(other, title)


@lru_cache(maxsize=8192)
def _much_alike(title: str, other: str) -> bool:
    """Two wordings on one page. (A page may also list many products.)"""
    a, b = ({w for w in _plain(t).split() if len(w) > 1} for t in (title, other))
    return bool(a and b) and len(a & b) >= 0.7 * min(len(a), len(b)) and not kind_conflict(title, other) and not kind_conflict(other, title)


def same_product(a: Post, b: Post) -> bool:
    if a.mine or b.mine:
        return a.id == b.id
    if not _agree(a.title, b.title):
        return False
    page, other_page, alike = _page(a.url), _page(b.url), _plain(a.title) == _plain(b.title)
    if page and page.is_same(other_page):
        return alike or not a.bundle and not b.bundle and _much_alike(a.title, b.title)
    key = "" if a.bundle or b.bundle else _key(a.title, a.url)
    if page and other_page and page.host == other_page.host and not page.passes_on and not key.startswith("lego:"):
        return False  # two pages of one shop: two colours, or two makers' "Tank Vest"
    if key and key == _key(b.title, b.url):
        return alike or _one_thing(a.title, b.title)
    # a name that fits many things ("Nike T-Shirt") is one product only where nothing says otherwise
    return alike and shop_id(a.shop) == shop_id(b.shop) and not (page and other_page) and a.bundle == b.bundle


def _names(post: Post) -> set[str]:
    """What another post of the product is found by."""
    page = _page(post.url)
    return {n for n in (_key(post.title, post.url), f"title:{_plain(post.title)}", f"page:{page.key}" if page else "") if n}


def _ends(later: Post, post: Post) -> bool:
    """The price of ``post`` is over: the same page, or the same shop where one of the two only links to a post about it, now asks
    more, has sold out, or was worth buying again."""
    if later.mine or post.mine or later.when <= post.when or not (later.dead or later.qualified or later.price > post.price + 0.01):
        return False
    page, other_page = _page(later.url), _page(post.url)
    if not page or not other_page:
        return False
    if _CODE_RE.search(post.title) and not _CODE_RE.search(later.title) and not later.dead and later.price > post.price + 0.01:
        return False  # what the page asks without the voucher
    shop = shop_id(post.shop)
    here = page.is_same(other_page) or (page.passes_on or other_page.passes_on) and not later.dead and bool(shop) and shop == shop_id(later.shop)
    return here and same_product(later, post)


def group(posts: list[Post], gone: list[Post] = ()) -> list[Card]:
    """The posts as cards, the product with the newest post first. ``gone``: posts whose link is dead; they are on no card, but a
    sold-out page takes its earlier posts along."""
    cards: list[Card] = []
    known: dict[str, list[Card]] = defaultdict(list)
    for post in sorted(posts, key=lambda p: (p.when, p.id), reverse=True):
        names = _names(post)
        # with every post on the card: one that names no colour is like the black one and the white one, but those are two
        card = next((c for n in sorted(names) for c in known[n] if all(same_product(p, post) for p in c.posts)), None)
        if card is None:
            card = Card(posts=[])
            cards.append(card)
        card.posts.append(post)
        for name in names:
            if not any(c is card for c in known[name]):
                known[name].append(card)
    later: dict[str, list[Post]] = defaultdict(list)
    for post in [*posts, *gone]:
        for name in _names(post):
            later[name].append(post)
    for card in cards:
        card.over = {post.id for post in card.posts if any(_ends(p, post) for name in _names(post) for p in later[name])}
    for post in gone:
        if post.status != "new" and not post.mine:
            for card in {id(c): c for n in _names(post) for c in known[n]}.values():
                if all(same_product(p, post) for p in card.posts):
                    card.past.append(post)
    for card in cards:
        card.covered = max((p.when for p in [*card.posts, *card.past] if p.status == "passed"), default=None)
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
    """How many products have a winner on their card that came after this moment."""
    ids = set(db.execute(select(Deal.id).where(visible_to(user_id), Deal.ingested_at > after, Deal.qualified.is_(True), Deal.status != "passed",
                                               Deal.link_status.notin_(DEAD_STATUSES), not_dismissed(user_id))).scalars())
    # most of the times it is asked there is none. One valued late may stand behind a newer post, or behind what was dismissed
    return sum((head := card.head()) is not None and head.id in ids for card in feed_cards(db, user_id)) if ids else 0


def others_from_page(db: Session, deal: Deal) -> list[Deal]:
    """The other posts of this product from the same shop page: when that page is sold out, so are they."""
    page, this = _page(deal.buy_url or ""), _post(deal)
    if not page:
        return []
    scope = Deal.owner_user_id.is_(None) if deal.owner_user_id is None else Deal.owner_user_id == deal.owner_user_id
    rows = db.execute(select(*_COLUMNS).where(scope, Deal.id != deal.id, Deal.status != "passed", Deal.link_status.notin_(DEAD_STATUSES))).all()
    same = [p.id for p in map(_post, rows) if page.is_same(_page(p.url)) and same_product(this, p)]
    return list(db.execute(select(Deal).where(Deal.id.in_(same))).scalars()) if same else []


def price_went_up(db: Session, url: str, title: str, shop: str, price: float | None) -> bool:
    """A winner on the feed is from this very page, which asked less in its newest post: the new price must be stored as a post too,
    or the old one stays on the feed."""
    page = _page(url or "")
    if not page or not price:
        return False
    now = Post(id="", title=title, url=url, shop=shop, channel="", price=price, when=datetime.now(timezone.utc), qualified=False, category="", dead=False,
               mine=False, bundle=False)
    rows = db.execute(select(*_COLUMNS).where(Deal.owner_user_id.is_(None), Deal.status != "passed", Deal.link_status.notin_(DEAD_STATUSES),
                                              Deal.buy_url.contains(page.host, autoescape=True))).all()
    same = sorted((p for p in map(_post, rows) if page.is_same(_page(p.url)) and same_product(now, p)), key=lambda p: p.when, reverse=True)
    dearest = 0.0  # since the newest winner
    for post in same:
        if post.qualified:
            return not _CODE_RE.search(post.title) and post.price < price - 0.01 and dearest <= post.price + 0.01
        dearest = max(dearest, post.price)
    return False


def on_card(card: Card, head: Post) -> dict:
    """What the card says about the product's other posts."""
    others = [p for p in card.posts if p.id != head.id]
    return {"others": others, "over": card.over, "cheaper": card.cheaper_than(head), "before": card.price_before(head),
            "bought": any(p.status == "bought" for p in [*others, *card.past]), "watching": any(p.status == "watching" for p in [*others, *card.past]),
            "words": " ".join(sorted({w for p in others for w in f"{p.title} {p.shop} {p.channel}".lower().split()}))}
