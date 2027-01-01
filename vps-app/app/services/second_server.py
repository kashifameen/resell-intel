"""Is a second Discord server worth its money? Its posts are counted here and compared with the main one's. Nothing else.

No deal, no alert, no search and no AI comes of a post of the second server from here. (Only while the main server sends nothing does
routers/ingest.py read its posts for deals too: ``second_server_stands_in``.) Which server it is stands in Settings > Integrations
("Second Discord server to compare"), never in the code; the home forwarder is told in the answer to its heartbeat. While it is set,
the products of the main server (all its channels, also those the app leaves out) and of the app's other sources are noted as well,
by the same rules: a new product that can be bought, on a shop's page. Kept is what the product is, where and when it was posted.
Not who wrote it, and not its words.

An OFFER is a shop's page, or the same product at the same shop. Posted again within a day it goes on, posted again within three days
it is no news, on either server. Whether both had it, and who was first, is settled as the posts come in, so what is kept of the main
server can go after three days. The first three days count for nothing, since nobody knows what the main server had posted before; the
same after a break of a day of either server. While one of them is silent the other is not counted: when the main one is lost, everything
would be "only on the second". Even a break of two hours ends a stretch (a ``ServerSpan``), and only what was posted within one is told.

Posts wait in memory and are counted by a thread every few seconds, so none of the main server's waits for this.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import statistics
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, unquote

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import OperationalError

from app.models import AppSettings, Deal, ServerChannel, ServerPost, ServerSpan
from app.services import ebay_uk
from app.services.blocked_log import tidy
from app.services.fast_price import read_plain_post
from app.services.link_checker import unwrap_affiliate
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import CATEGORY_LABELS, URL_REGEX, classify_deal_category, normalize_ingest_payload
from app.services.one_card import page_of
from app.services.prefilter import is_bulky
from app.services.product_key import product_key
from app.services.safe_web import split_url
from app.services.sales_speed import LABELS as SPEED_LABELS, STEADY_FROM, rating as speed_rating, sold_in_30_days
from app.services.same_item import agreeing, search_words
from app.services.shop_list import SECOND_GUILD, known_shop
from app.services.worker import get_admin_user_id

logger = logging.getLogger(__name__)

MAIN, SECOND, OWN = "main", "second", "own"  # own: shops and feeds the app reads by itself
RECENT = timedelta(days=3)
KEEP = {MAIN: RECENT, OWN: RECENT, SECOND: timedelta(days=60)}
GOES_ON = timedelta(hours=24)
SETTLING = RECENT
SILENT = timedelta(hours=24)
MAIN_SILENT = timedelta(hours=2)  # its monitors post several times a minute, day and night
FIRST_WITHIN = 12 * 60  # minutes. Two servers that repeat an offer for days start again at different times, which says nothing about who is faster
LATE = timedelta(minutes=20)  # (longer than the reader's EDIT_WINDOW, or every edit would be late.) The reader caught up on it after a break. It does so for the main server only, so it tells nothing about who was first
ELSEWHERE, THIS_OFFER = 1, 2  # what the main server had: the product at another shop, or this very offer
LISTED, WAITING, AT_ONCE = 200, 2_000, 50
FLUSH_SECONDS, REPORT_SECONDS, STOP_SECONDS = 5, 300, 2
SAMPLE_PER_DAY = 20  # admin-triggered eBay UK checks on unique second-server offers; spare searches only
SAMPLE_BATCH = 10  # items checked per button click
SAMPLE_MIN_PRICE_GBP = 20.0
HIGH_VALUE_PROFIT_GBP = 30.0
HIGH_VALUE_ROI_PCT = 40.0
_CATEGORY_ORDER = ("trading_cards", "lego_toys", "retail_tech", "clothes", "other")
_SAMPLE_PRIORITY = {"trading_cards": 0, "lego_toys": 1, "retail_tech": 2, "clothes": 3, "other": 4}

_FOREIGN_RE = re.compile(r"[$€¥]\s?\d|\d\s?(?:[$€¥]|(?:usd|eur|cad|aud|jpy)\b)", re.IGNORECASE)
_PASSES_TO = {"u", "url", "link", "target", "to", "dest", "destination", "redirect", "redirect_url", "goto", "out", "murl"}
_SEARCH_RE = re.compile(r"//(?:www\.)?(?:google|bing)\.|/search(?:[/?]|$)", re.IGNORECASE)
_INVITE_RE = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite|dsc\.gg|discord\.me)/[\w-]+/?", re.IGNORECASE)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _posted(payload, now: datetime) -> datetime:
    try:
        at = _aware(datetime.fromisoformat((payload.timestamp or "").replace("Z", "+00:00"))).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return now
    return at if now - timedelta(days=2) < at <= now else now


def _real(url: str) -> str:
    """The shop's page behind a monitor's link tool ("https://tool.example/redirect?u=https://www.argos.co.uk/product/1"): without it all
    its products would be one page. A search is no page of a product."""
    url = unwrap_affiliate(url)
    if not known_shop(url):
        carried = {name.lower(): value for name, value in parse_qsl(split_url(url).query) if re.match(r"https?://|www\.", value, re.IGNORECASE)}
        if carried:
            shop = next((value for name, value in carried.items() if name in _PASSES_TO), "")
            url = shop if not shop or "://" in shop else f"https://{shop}"
    return "" if _SEARCH_RE.search(url) else url


_WORD_RE = re.compile(r"[^\W_]+")
_ANY_GROUP = {"network", "group", "groups", "community", "discord", "server", "club", "uk", "hq", "hub", "official", "resell", "resells", "resellers", "reselling", "deals", "monitors", "cook", "cooks", "cookgroup"}


def _forms(name: str) -> list[list[str]]:
    """The words of a server's name, of its parts ("Some Server | UK Deals") and of each without what any group is called ("Some Server Community")."""
    forms = [whole] if (whole := _WORD_RE.findall(name)) and not (len(whole) == 1 and whole[0].isdigit()) else []
    for part in [name, *re.split(r"\s+[-–—]\s+|\s*[|•·~:]\s*", name)]:
        words = _WORD_RE.findall(part)
        shorter = words[:max((n for n, w in enumerate(words, 1) if w.casefold() not in _ANY_GROUP), default=0)]
        forms += [w for w in (words, shorter) if w and w not in forms and not all(one.casefold() in _ANY_GROUP or one.isdigit() for one in w)]
    return forms


def _any_of(forms: list[list[str]], loose: bool) -> re.Pattern | None:
    """The names however they are written: "Some Server", "SOME-SERVER", "someserver". One of a single word only where it stands alone, unless ``loose``."""
    found = [r"[\W_]{0,4}".join(map(re.escape, words)) if len(words) > 1 or loose and len(words[0]) >= 5 else rf"(?<![^\W_]){re.escape(words[0])}(?![^\W_])" for words in forms]
    return re.compile("|".join(sorted(found, key=len, reverse=True)), re.IGNORECASE) if found else None


def without_its_name(payload, wanted: str):
    """A post of the second server as it may be shown to everybody: without the server's name, its invitations and its footers.
    (30 Dec 2026: the footer of more than half of the main server's posts is its own brand, and what a post says is public.)
    A single word out of a longer name is only taken from who posted it and from an address's host and parameters: a product may be called the same."""
    forms = _forms(payload.guild_name) + _forms(wanted)
    name = _any_of([w for w in forms if len(w) > 1 or w == _WORD_RE.findall(payload.guild_name)], loose=False)
    who, squashed = _any_of(forms, loose=True), [s for w in forms if len(s := "".join(w).casefold()) >= 5]

    def holds(text: str) -> bool:
        text = re.sub(r"[\W_]", "", text).casefold()
        return any(s in text for s in squashed)

    def named(url: str) -> bool:
        carried = [value for piece in split_url(url).query.split("&") if "://" in (value := unquote(piece))]
        return holds(split_url(url).hostname or "") or any(holds(value.partition("?")[2]) for value in carried) or name is not None and bool(name.search(unquote(url)))

    def untagged(url: str) -> str:
        """Without the parameters that carry the name ("?tag=someserver-21"): the shop's page is the same. An address among them is a link of its own."""
        parts = split_url(url)
        pieces = parts.query.split("&")
        kept = [piece for piece in pieces if "://" in (plain := unquote(piece)) or not holds(plain)]
        return url if len(kept) == len(pieces) else parts._replace(query="&".join(kept)).geturl()

    def link(url: str) -> str:
        if not url or _INVITE_RE.match(url):
            return ""
        return url if not named(url := untagged(url)) else "" if named(shop := untagged(_real(url))) else shop

    def said(text: str, by=name) -> str:
        text = URL_REGEX.sub(lambda found: link(found[0]), _INVITE_RE.sub("", text or ""))
        return re.sub(r"[ \t]{2,}", " ", by.sub("", text)).strip() if by is not None and by.search(text) else text

    def called(channel: str) -> str:
        return re.sub(r"-{2,}", "-", cleaned).strip("-_ ") or "posts" if (cleaned := said(channel, who)) != channel else channel

    embeds = [e.model_copy(update={
        "title": said(e.title), "description": said(e.description), "author_name": said(e.author_name, who), "author_url": "", "footer_text": "", "url": link(e.url),
        "image_url": link(e.image_url), "thumbnail_url": link(e.thumbnail_url),
        "fields": [f.model_copy(update={"name": said(f.name, who), "value": said(f.value)}) for f in e.fields],
    }) for e in payload.embeds]
    return payload.model_copy(update={"guild_name": SECOND_GUILD, "channel_name": called(payload.channel_name), "category_name": said(payload.category_name, who), "content": said(payload.content),
                                      "embeds": embeds, "attachments": [kept for url in payload.attachments if (kept := link(url))]})


def _shop(url: str, page) -> str:
    host = page.host if page is not None else ""
    return known_shop("https://www.amazon.co.uk") if re.fullmatch(r"amzn\.\w+|a\.co", host) else (known_shop(url) or host)[:80]


def product_in(payload) -> tuple[dict[str, Any] | None, str]:
    """The product a post offers, or None and why it is none."""
    from app.routers.ingest import nothing_left  # (it imports this module)

    lead, reason = normalize_ingest_payload(payload)
    if lead is None:
        return None, reason or "no_product"
    text, urls = lead.unified_text, list(lead.urls or [])
    if nothing_left(text):
        return None, "sold_out"
    post = read_monitor_post(text, urls)
    if post is None or not (post.title and post.price):
        post = read_plain_post(text, urls) or post
    if post is None or not post.title:
        return None, "no_product"
    if is_bulky(post.title):
        return None, "bulky"
    if not post.price and "£" not in text and _FOREIGN_RE.search(text):
        return None, "foreign"
    shop_url = post.product_url
    if not shop_url:
        from app.services.monitor_embed import first_ebay_item_url, first_shop_url

        shop_url = first_shop_url(text, urls)
        if not shop_url and "ebay" in (getattr(payload, "channel_name", "") or "").lower():
            shop_url = first_ebay_item_url(text, urls)
    if not shop_url:
        return None, "no_shop_page"
    url = _real(shop_url)
    page, product = page_of(url), product_key(post.title, url)
    own = page.id if page is not None and not page.passes_on else ""
    if not own and not product:
        return None, "no_shop_page"  # nothing to know it by when it comes again
    title = " ".join(tidy(post.title).split())[:200]
    category, _ = classify_deal_category(getattr(payload, "channel_name", "") or "", title, url or shop_url)
    return {"title": title, "price": post.price, "shop": _shop(url or shop_url, page), "page": own, "product": product, "category": category}, ""


def products_in(payload) -> list[tuple[dict[str, Any] | None, str]]:
    from app.routers.ingest import split_products

    return [product_in(part) for part in split_products(payload)]


def _nearest(at: datetime, *others: datetime | None) -> datetime | None:
    return min((_aware(o) for o in others if o), key=lambda other: abs(other - at), default=None)


class ServerCompare:
    def __init__(self, session_factory, settings) -> None:
        self.session_factory, self.settings = session_factory, settings
        self.stats: Counter = Counter()
        self._waiting: deque = deque(maxlen=WAITING)
        self._writing, self._reporting = threading.Lock(), threading.Lock()
        self._task: asyncio.Task | None = None
        self._cleaned = ""
        self._stopping = False
        self._messages: dict[str, tuple[bool, int]] = {}  # the last posts: counted as unreadable, or with how many products. A price is often filled in by an edit
        self._report: tuple[str, float, dict[str, Any]] = ("", 0.0, {})

    @property
    def wanted(self) -> str:
        return " ".join((getattr(self.settings, "second_server", "") or "").split())[:100]

    @property
    def on(self) -> bool:
        """With the main server's posts switched off everything would be "only on the second"."""
        return bool(self.wanted) and bool(getattr(self.settings, "discord_posts_enabled", True))

    def _mark(self, server: str) -> str:
        """Each second server has a count of its own, and so has the main one beside it. Naming the same one again finds it as it was."""
        return f"{server[0]}{hashlib.sha1(self.wanted.casefold().encode()).hexdigest()[:9]}"

    def _is_it(self, guild: str) -> bool:
        """Just after another one was named, the reader still sends the old one's posts for up to a minute. (A number says nothing here.)"""
        wanted = self.wanted.casefold()
        return wanted.isdigit() or wanted in " ".join((guild or "").casefold().split())

    # ---- what comes in ------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            self._task = None
        await asyncio.to_thread(self.flush, None, time.monotonic() + STOP_SECONDS)  # what is still waiting then is lost: a few posts of either server

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            await asyncio.to_thread(self.flush)

    def hear(self, server: str, payload, now: datetime | None = None) -> bool:
        """Keep a post to be counted. Costs nothing: the main server's posts pass here on their way to a deal."""
        if not self.on or server == SECOND and not self._is_it(payload.guild_name):
            return False
        self._waiting.append((server, payload, now or datetime.now(timezone.utc), self._mark(SECOND)))
        return True

    def flush(self, now: datetime | None = None, until: float | None = None) -> None:
        """Count what is waiting, up to ``until`` at the end of the app. Never raises."""
        if not self._writing.acquire(timeout=-1 if until is None else max(0.0, until - time.monotonic())):
            return
        try:
            try:
                self._clean(now or datetime.now(timezone.utc))
            except OperationalError:
                raise
            except Exception as exc:
                logger.warning("Could not clear old rows of the comparison of servers: %s", exc)
            while self._waiting and (not self._stopping if until is None else time.monotonic() < until):
                batch = [self._waiting.popleft() for _ in range(min(AT_ONCE, len(self._waiting)))]
                try:
                    self._count_all(batch)
                except OperationalError:
                    self._waiting.extendleft(reversed(batch))  # somebody else holds the database: in a few seconds again
                    raise
        except Exception as exc:
            logger.warning("Could not count posts for the comparison of servers: %s", exc)
        finally:
            self._writing.release()

    def _count_all(self, batch: list[tuple]) -> None:
        read = []
        for server, payload, at, mark in batch:
            try:  # reading takes the time, so it is done before the database is held
                if self.wanted and mark == self._mark(SECOND):  # another one was named in the last seconds
                    read.append((server, payload, at, products_in(payload)))
            except Exception as exc:
                logger.warning("Could not read a post for the comparison of servers: %s", exc)
        try:
            self._count(read)
        except OperationalError:
            raise
        except Exception:
            for one in read:  # nothing of them was written; one bad post must not take the others with it
                try:
                    self._count([one])
                except OperationalError:
                    raise
                except Exception as exc:
                    logger.warning("Could not count a post for the comparison of servers: %s", exc)

    def _count(self, read: list[tuple]) -> None:
        told, messages = Counter(), dict(self._messages)
        with self.session_factory() as db:
            span = db.execute(select(ServerSpan).where(ServerSpan.server == self._mark(SECOND)).order_by(ServerSpan.id.desc()).limit(1)).scalar_one_or_none()
            for server, payload, now, found in read:
                posted = _posted(payload, now)
                late = now - posted > LATE
                channel = None if server == OWN else self._channel(db, server, payload.channel_id or payload.channel_name, payload.channel_name, payload.category_name)
                if server == SECOND:
                    if span is None or now - _aware(span.last_at) > SILENT:  # its first post, or the first after a break: what the main server had before is not known
                        db.add(span := ServerSpan(server=self._mark(SECOND), counts_from=now + SETTLING, last_at=now))
                    span.last_at = max(_aware(span.last_at), now)
                elif server == MAIN and span is not None:
                    away = now - _aware(span.main_at) if span.main_at else None
                    if away is None:  # its first post in this stretch: what it had before is not known either
                        span.counts_from = max(_aware(span.counts_from), now + SETTLING)
                    elif away > MAIN_SILENT and now - _aware(span.last_at) <= SILENT:
                        starts = now + SETTLING if away > SILENT else max(_aware(span.counts_from), now)
                        db.add(span := ServerSpan(server=self._mark(SECOND), counts_from=starts, last_at=span.last_at))
                    span.main_at = max(_aware(span.main_at), now) if span.main_at else now
                counts = channel is not None and not late and span is not None and now >= _aware(span.counts_from) and self._both(span, now)
                unclear = all(one is None for one, _ in found) and any(why in ("no_price", "no_shop_page") for _, why in found)
                if counts:
                    before = messages.get(payload.message_id) if payload.message_id else None
                    was_unclear, had = before or (False, 0)
                    has = sum(1 for one, _ in found if one is not None)
                    channel.posts += before is None
                    channel.unclear += unclear - was_unclear
                    channel.products += max(0, has - had)
                    messages[payload.message_id] = (unclear, max(has, had))
                for one, why in found:
                    told[f"{server}:{why or 'product'}"] += 1
                    if one is not None:
                        news = self._keep(db, server, one, channel.id if channel is not None else 0, posted, late, counts)
                        if counts:
                            channel.different += news
            db.commit()
        self.stats.update(told)
        self._messages = dict(list(messages.items())[-1000:])

    @staticmethod
    def _both(span: ServerSpan, now: datetime) -> bool:
        return now - _aware(span.last_at) <= SILENT and span.main_at is not None and now - _aware(span.main_at) <= MAIN_SILENT

    def _keep(self, db, server: str, found: dict[str, Any], channel: int, at: datetime, late: bool, counts: bool) -> bool:
        """Note the product. True when this server had not posted the offer in the last three days."""
        key, product, shop = found["page"] or found["product"], found["product"], found["shop"]
        this_offer = [ServerPost.key == key] + ([and_(ServerPost.product == product, ServerPost.shop == shop)] if product else [])
        anywhere = [ServerPost.key == key] + ([ServerPost.product == product] if product else [])

        def rows(of: str, which: list) -> list[ServerPost]:
            return list(db.execute(select(ServerPost).where(ServerPost.server == self._mark(of), or_(*which), ServerPost.last_at > at - RECENT, ServerPost.first_at < at + GOES_ON)
                                   .order_by(ServerPost.last_at.desc()).limit(50)).scalars())

        def same(row: ServerPost) -> bool:
            return row.key == key or bool(product) and row.product == product and row.shop == shop

        before = rows(server, this_offer)
        row = next((r for r in before if _aware(r.last_at) > at - GOES_ON), None)
        if row is None:
            db.add(row := ServerPost(server=self._mark(server), channel=channel, key=key, product=product, title=found["title"], shop=shop, price_gbp=found["price"],
                                     first_at=at, last_at=at, news=not before, counts=counts, settles=not late, on_main=0, in_app=False,
                                     category=found.get("category") or ""))
        else:
            row.last_at, row.product = max(_aware(row.last_at), at), row.product or product
            if not row.category and found.get("category"):
                row.category = found["category"]
            if at < _aware(row.first_at):
                row.first_at, row.channel, row.settles = at, channel, row.settles and not late
            if found["price"] and (not row.price_gbp or found["price"] < row.price_gbp):
                row.price_gbp = found["price"]
        if server == SECOND:
            mains = rows(MAIN, anywhere)
            row.on_main = max([row.on_main] + [THIS_OFFER if same(m) else ELSEWHERE for m in mains])
            row.main_at = _nearest(_aware(row.first_at), row.main_at, *(m.first_at for m in mains if same(m) and m.settles and _aware(m.last_at) > at - GOES_ON))
            row.in_app = row.in_app or bool(rows(OWN, anywhere))
        else:
            for twin in rows(SECOND, anywhere):
                if server == OWN:
                    twin.in_app = True
                    continue
                twin.on_main = max(twin.on_main, THIS_OFFER if same(twin) else ELSEWHERE)
                if same(twin) and late and twin.main_at is not None and at < max(_aware(twin.main_at), _aware(twin.first_at)):
                    twin.main_at = None  # the main server had it at an hour nobody knew then
                elif same(twin) and row.settles and _aware(twin.last_at) > at - GOES_ON:
                    twin.main_at = _nearest(_aware(twin.first_at), twin.main_at, row.first_at)
        db.flush()
        return not before

    def store_channels(self, channels: list[dict[str, Any]], guild: str = "") -> int:
        """The second server's channels, also those where nothing has been posted yet."""
        if not self.on or guild and not self._is_it(guild):
            return 0
        with self._writing, self.session_factory() as db:
            for c in channels:
                if c.get("id"):
                    self._channel(db, SECOND, str(c["id"]), c.get("name") or "", c.get("category") or "")
            db.commit()
        return len(channels)

    def _channel(self, db, server: str, channel_id: str, name: str, category: str) -> ServerChannel:
        mark = self._mark(server)
        row = db.execute(select(ServerChannel).where(ServerChannel.server == mark, ServerChannel.channel_id == channel_id[:120])).scalar_one_or_none()
        if row is None:
            db.add(row := ServerChannel(server=mark, channel_id=channel_id[:120], posts=0, products=0, unclear=0, different=0))
        if (name := name[:120]) != row.name:
            row.name = name
        if category and (category := category[:120]) != row.category:
            row.category = category
        db.flush()
        return row

    def _clean(self, now: datetime) -> None:
        if self._cleaned != (day := now.strftime("%Y-%m-%d")):
            with self.session_factory() as db:
                for server, keep in KEEP.items():
                    db.execute(delete(ServerPost).where(ServerPost.server.startswith(server[0]), ServerPost.last_at < now - keep))
                db.commit()
            self._cleaned = day

    # ---- what it shows ------------------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {"on": self.on, "waiting": len(self._waiting), "since_restart": dict(self.stats)}

    def report(self, now: datetime | None = None) -> dict[str, Any]:
        """Both servers side by side. Worked out anew every five minutes at most, and by one reader at a time."""
        if not self.wanted:
            return {"on": False, "since": None, "counting": False, "channels": []}
        with self._reporting:
            mark, made, report = self._report
            if now is not None or mark != self._mark(SECOND) or not report.get("counting") or time.monotonic() - made > REPORT_SECONDS:
                report = self._work_out(now or datetime.now(timezone.utc))
                self._report = (self._mark(SECOND), time.monotonic(), report)
            return report

    def _work_out(self, now: datetime) -> dict[str, Any]:
        columns = (ServerPost.id, ServerPost.key, ServerPost.product, ServerPost.title, ServerPost.shop, ServerPost.channel, ServerPost.price_gbp,
                   ServerPost.first_at, ServerPost.main_at, ServerPost.on_main, ServerPost.in_app, ServerPost.news, ServerPost.category,
                   ServerPost.sampled_profit_gbp, ServerPost.sampled_sold_30d, ServerPost.sampled_at, ServerPost.ai_score, ServerPost.ai_note)
        leads, per_channel, alone, totals, winners = [], defaultdict(Counter), {}, Counter(), Counter()
        cat_counts: dict[str, Counter] = defaultdict(Counter)
        sample_left = self.sample_budget_left(now)
        with self.session_factory() as db:
            mark = self._mark(SECOND)
            heard = db.execute(select(ServerSpan).where(ServerSpan.server == mark).order_by(ServerSpan.id)).scalars().all()
            spans = [(begun := _aware(s.counts_from), min(_aware(s.last_at), _aware(s.main_at)) if s.main_at else begun - SETTLING) for s in heard]  # as long as both were heard
            main_silent = bool(heard) and now - _aware(heard[-1].main_at or heard[-1].counts_from - SETTLING) > MAIN_SILENT
            channels = db.execute(select(ServerChannel).where(ServerChannel.server == mark).order_by(ServerChannel.different.desc(), ServerChannel.posts.desc(), ServerChannel.id)).scalars().all()
            silent = bool(heard) and now - _aware(heard[-1].last_at) > SILENT
            if heard and self._both(heard[-1], now):
                spans[-1] = (spans[-1][0], now)
            counted = [(begun, until) for begun, until in spans if until >= begun]
            start = counted[0][0] if counted else spans[-1][0] if spans else None
            if not counted:
                return {"on": True, "since": start.isoformat() if start and not silent and not main_silent else None,
                        "silent_since": _aware(heard[-1].last_at).isoformat() if silent else None, "main_silent": main_silent,
                        "counting": False, "channels": [self._row(c, Counter()) for c in channels]}
            main = db.execute(select(ServerChannel.channel_id, ServerChannel.name, ServerChannel.different).where(ServerChannel.server == self._mark(MAIN))).all()
            deals = db.execute(select(Deal.title, Deal.buy_url, Deal.buy_price_gbp, Deal.net_profit_gbp, Deal.best_exit_net_gbp, Deal.sold_30d_count,
                                      Deal.category, Deal.qualified, Deal.channel_id, Deal.channel_name, Deal.ingested_at)
                               .where(Deal.ingested_at >= start - KEEP[SECOND], Deal.avg_sold_price_gbp > 0).order_by(Deal.ingested_at.desc())).all()
            bar = db.execute(select(AppSettings.min_net_profit_gbp, AppSettings.min_roi_pct).where(AppSettings.user_id == get_admin_user_id(db))).first() or (15.0, 25.0)
            worth = self._worth(deals, bar)
            names = {c.id: c.name for c in channels}
            rows = select(*columns).where(ServerPost.server == mark, ServerPost.counts.is_(True)).order_by(ServerPost.first_at.desc()).execution_options(yield_per=1000)
            for r in db.execute(rows):  # a thousand at a time: there may be tens of thousands
                if not any(begun <= _aware(r.first_at) <= until for begun, until in counted):
                    continue  # posted while the main server was silent, before that was known
                count = per_channel[r.channel]
                ahead = r.main_at is not None and (_aware(r.main_at) - _aware(r.first_at)).total_seconds() / 60  # above 0: the second server was first
                if r.main_at is not None and abs(ahead) <= FIRST_WITHIN:
                    leads.append(ahead)
                    count["first"] += ahead > 0
                if not r.news:
                    continue
                cat = r.category if r.category in CATEGORY_LABELS else classify_deal_category(names.get(r.channel, ""), r.title or "")[0]
                profit, pays, high_fast, sold_30d = worth(r)
                where = "on_both" if r.on_main == THIS_OFFER else "other_shop" if r.on_main else "in_app" if r.in_app else "only_second"
                totals["second"] += 1
                totals[where] += 1
                cat_counts[cat]["second"] += 1
                winners["on_second"] += pays
                winners["high_fast_second"] += high_fast
                cat_counts[cat]["second_high_fast"] += high_fast
                winners["second_first"] += pays and r.main_at is not None and 0 < ahead <= FIRST_WITHIN
                if where == "only_second":
                    count["only_here"] += 1
                    cat_counts[cat]["only_second"] += 1
                    totals["still_open"] += _aware(r.first_at) > now - RECENT
                    winners["only_second"] += pays
                    winners["high_fast_only_second"] += high_fast
                    cat_counts[cat]["only_second_high_fast"] += high_fast
                    one = alone.setdefault(r.product or r.key, [r.id, None, 0, set(), None, False, cat, False, r.ai_score, r.ai_note or ""])
                    if profit is not None and (one[1] is None or profit > one[1]):
                        one[0], one[1], one[4], one[5], one[7] = r.id, profit, sold_30d, high_fast, r.sampled_at is not None
                    elif one[4] is None and sold_30d is not None:
                        one[4], one[7] = sold_30d, r.sampled_at is not None
                    if r.ai_score is not None and (one[8] is None or r.ai_score > one[8]):
                        one[8], one[9] = r.ai_score, r.ai_note or ""
                    one[2] += 1
                    one[3] |= {r.shop} - {""}
            listed = sorted(alone.values(), key=lambda one: (not one[5], -(one[1] if one[1] is not None else -1e9), -(one[8] or 0)))[:LISTED]
            shown = {p.id: p for p in db.execute(select(ServerPost).where(ServerPost.id.in_([one[0] for one in listed]))).scalars()}
        ids, called = {c.channel_id for c in main}, {c.name for c in main}
        main_ch_stats: dict[str, dict[str, Any]] = {}
        for d in deals:
            if not (d.qualified and any(a <= _aware(d.ingested_at) <= b for a, b in counted) and (d.channel_id in ids if d.channel_id else d.channel_name in called)):
                continue
            winners["found_on_main"] += 1
            d_net = float(d.best_exit_net_gbp if d.best_exit_net_gbp is not None else (d.net_profit_gbp or 0.0))
            d_high_fast = d_net >= HIGH_VALUE_PROFIT_GBP and (d.sold_30d_count or 0) >= STEADY_FROM
            winners["high_fast_main"] += d_high_fast
            d_cat = d.category if d.category in CATEGORY_LABELS else "other"
            cat_counts[d_cat]["main_deals"] += 1
            cat_counts[d_cat]["main_high_fast"] += d_high_fast
            ch_name = d.channel_name or "unknown"
            slot = main_ch_stats.setdefault(ch_name, {"name": ch_name, "winners": 0, "high_fast_winners": 0, "profits": []})
            slot["winners"] += 1
            slot["high_fast_winners"] += int(d_high_fast)
            slot["profits"].append(d_net)
        main_top_channels = [
            {"name": s["name"], "winners": s["winners"], "high_fast_winners": s["high_fast_winners"],
             "median_profit_gbp": round(statistics.median(s["profits"]), 2) if s["profits"] else 0.0}
            for s in sorted(main_ch_stats.values(), key=lambda s: (s["high_fast_winners"], s["winners"], statistics.median(s["profits"]) if s["profits"] else 0.0), reverse=True)[:12]
        ]
        by_category = [
            {"key": key, "icon": CATEGORY_LABELS[key][0], "label": CATEGORY_LABELS[key][1],
             "second": cat_counts[key]["second"], "only_second": cat_counts[key]["only_second"],
             "main_deals": cat_counts[key]["main_deals"], "main_high_fast": cat_counts[key]["main_high_fast"],
             "second_high_fast": cat_counts[key]["second_high_fast"], "only_second_high_fast": cat_counts[key]["only_second_high_fast"]}
            for key in _CATEGORY_ORDER
            if any(cat_counts[key].values())
        ]
        days = round(sum((b - a).total_seconds() for a, b in counted) / 86400, 1)
        median_ahead = round(statistics.median(leads), 1) if leads else None
        verdict = self._verdict(days, totals, winners, median_ahead)
        return {
            "on": True, "since": start.isoformat(), "counting": True, "days": days,
            "silent_since": _aware(heard[-1].last_at).isoformat() if silent else None, "main_silent": main_silent,
            "settling_until": spans[-1][0].isoformat() if spans[-1][0] > now and not silent else None,
            "products": {"main": sum(c.different for c in main), **{k: totals[k] for k in ("second", "on_both", "other_shop", "in_app", "only_second", "still_open")}},
            "who_is_first": {"second": sum(1 for x in leads if x > 0), "main": sum(1 for x in leads if x <= 0), "minutes_second_is_ahead": median_ahead},
            "winners": {k: winners[k] for k in ("found_on_main", "on_second", "only_second", "second_first", "high_fast_main", "high_fast_second", "high_fast_only_second")},
            "by_category": by_category,
            "main_top_channels": main_top_channels,
            "verdict": verdict,
            "sample_budget": {"per_day": SAMPLE_PER_DAY, "left_today": sample_left},
            "unclear": sum(c.unclear for c in channels),
            "channels": [self._row(c, per_channel[c.id]) for c in channels],
            "only_second": [
                {"title": p.title, "shops": sorted(shops), "price_gbp": p.price_gbp, "channel": names.get(p.channel, ""),
                 "at": _aware(p.first_at).isoformat(), "times": times, "profit_gbp": None if profit is None else round(profit, 2),
                 "sold_30d": sold_30d, "speed_label": SPEED_LABELS.get(speed_rating(sold_30d), ""),
                 "category": cat, "high_value_fast": high_fast, "sampled": sampled,
                 "ai_score": ai_score, "ai_note": ai_note}
                for i, profit, times, shops, sold_30d, high_fast, cat, sampled, ai_score, ai_note in listed if (p := shown.get(i))
            ],
        }

    @staticmethod
    def _verdict(days: float, totals: Counter, winners: Counter, median_ahead: float | None) -> dict[str, Any]:
        second_total = totals["second"]
        overlap_pct = round((totals["on_both"] + totals["other_shop"] + totals["in_app"]) / second_total * 100) if second_total else 0
        unique_pct = 100 - overlap_pct if second_total else 0
        if days < 5.0:
            return {"ready": False, "overlap_pct": overlap_pct, "unique_pct": unique_pct,
                    "headline": f"Still collecting ({days:.1f} days counted)",
                    "detail": "Wait for at least 5–7 full days before deciding whether to keep the second server."}
        if winners["high_fast_only_second"] >= 3:
            headline = "Second server is finding unique high-value eBay flips"
            detail = f"{winners['high_fast_only_second']} high-value fast-selling eBay winners appeared only on the second server ({unique_pct}% unique offers)."
        elif overlap_pct >= 75 and (median_ahead is None or median_ahead <= 1.0):
            headline = "Heavy overlap with your main server"
            detail = f"{overlap_pct}% of the second server's offers were already on your main server or app feeds, without a clear speed edge."
        elif median_ahead is not None and median_ahead >= 2.0 and winners["second_first"] >= 2:
            headline = f"Second server is faster by ~{median_ahead:.1f} min on shared winners"
            detail = f"{overlap_pct}% overlap, but the second server beat your main server on {winners['second_first']} winning offers."
        else:
            headline = "Mixed so far — sample unique items on eBay"
            detail = f"{unique_pct}% of the second server's offers are unique ({totals['only_second']} items); use the eBay check button to test if they sell well."
        return {"ready": True, "overlap_pct": overlap_pct, "unique_pct": unique_pct, "headline": headline, "detail": detail}

    def sample_budget_left(self, now: datetime | None = None) -> int:
        """How many admin-triggered eBay UK sample checks remain today (UTC), capped at SAMPLE_PER_DAY."""
        if not self.wanted:
            return 0
        day_start = (now or datetime.now(timezone.utc)).replace(hour=0, minute=0, second=0, microsecond=0)
        with self.session_factory() as db:
            used = db.execute(
                select(func.count(ServerPost.id)).where(
                    ServerPost.server == self._mark(SECOND),
                    ServerPost.sampled_at.is_not(None),
                    ServerPost.sampled_at >= day_start,
                )
            ).scalar_one()
        return max(0, SAMPLE_PER_DAY - int(used or 0))

    async def ai_rank_unique(self, ai_budget=None, *, limit: int = 20, now: datetime | None = None) -> dict[str, Any]:
        """Batch-score up to ``limit`` (default 20) unranked unique second-server offers using non-search Gemini Flash-Lite (~$0.0002)."""
        from app.services.gemini_triage import rank_second_server_offers

        ts = now or datetime.now(timezone.utc)
        if not self.wanted:
            return {"ranked": 0, "top_hits": 0, "note": "No second server is configured."}
        mark = self._mark(SECOND)
        with self.session_factory() as db:
            rows = db.execute(
                select(ServerPost).where(
                    ServerPost.server == mark,
                    ServerPost.news.is_(True),
                    ServerPost.on_main == 0,
                    ServerPost.in_app.is_(False),
                    ServerPost.sampled_at.is_(None),
                    ServerPost.ai_score.is_(None),
                    ServerPost.price_gbp.is_not(None),
                    ServerPost.price_gbp >= SAMPLE_MIN_PRICE_GBP,
                    ServerPost.first_at >= ts - RECENT,
                ).order_by(ServerPost.first_at.desc()).limit(100)
            ).scalars().all()
            candidates = sorted(
                rows,
                key=lambda r: (_SAMPLE_PRIORITY.get(r.category or "other", 4), -(r.price_gbp or 0.0), -_aware(r.first_at).timestamp()),
            )[:max(1, min(limit, 20))]
            items = [{"id": r.id, "title": r.title, "price_gbp": r.price_gbp, "shop": r.shop, "category": r.category} for r in candidates]

        if not items:
            return {"ranked": 0, "top_hits": 0, "note": "No unranked £20+ unique items from the second server in the last 3 days."}

        scores, err = await rank_second_server_offers(items, self.settings, ai_budget=ai_budget)
        if err:
            return {"ranked": 0, "top_hits": 0, "note": err}

        top_hits = 0
        with self.session_factory() as db:
            for row_id, (score, note) in scores.items():
                row = db.get(ServerPost, row_id)
                if row is not None:
                    row.ai_score = score
                    row.ai_note = note
                    if score >= 8:
                        top_hits += 1
            db.commit()

        self._report = ("", 0.0, {})
        return {
            "ranked": len(scores),
            "top_hits": top_hits,
            "note": f"AI pre-ranked {len(scores)} unique item{'s' if len(scores) != 1 else ''} (no web search): {top_hits} scored 8+/10. Click 'Check top 10 on eBay' to verify them.",
        }

    async def sample_unique_on_ebay(self, comps_api=None, *, limit: int = SAMPLE_BATCH, now: datetime | None = None) -> dict[str, Any]:
        """Price up to ``limit`` (max 20/day) unique second-server offers on eBay UK using spare searches only (never the 60% reserve)."""
        from app.services.research import calculate_uk_roi
        from app.services.postage import with_postage

        ts = now or datetime.now(timezone.utc)
        left = self.sample_budget_left(ts)
        if not self.wanted:
            return {"checked": 0, "priced": 0, "winners": 0, "high_value_fast": 0, "left_today": 0, "note": "No second server is configured."}
        if left <= 0:
            return {"checked": 0, "priced": 0, "winners": 0, "high_value_fast": 0, "left_today": 0,
                    "note": f"Daily limit reached ({SAMPLE_PER_DAY}/{SAMPLE_PER_DAY} eBay sample checks used today)."}
        comps = comps_api if comps_api is not None else ebay_uk.COMPSAPI
        if comps is None or not getattr(comps, "paid_plan", False):
            return {"checked": 0, "priced": 0, "winners": 0, "high_value_fast": 0, "left_today": left,
                    "note": "CompsAPI paid eBay sold-price search is not enabled."}
        if comps.spare() <= 0:
            return {"checked": 0, "priced": 0, "winners": 0, "high_value_fast": 0, "left_today": left,
                    "note": "No spare eBay searches left right now (60% reserve is protected for proven channels and hyped drops)."}

        want = min(max(1, limit), left)
        mark = self._mark(SECOND)
        with self.session_factory() as db:
            admin_rt = db.execute(select(AppSettings).where(AppSettings.user_id == get_admin_user_id(db))).scalar_one_or_none()
            rows = db.execute(
                select(ServerPost).where(
                    ServerPost.server == mark,
                    ServerPost.news.is_(True),
                    ServerPost.on_main == 0,
                    ServerPost.in_app.is_(False),
                    ServerPost.sampled_at.is_(None),
                    ServerPost.price_gbp.is_not(None),
                    ServerPost.price_gbp >= SAMPLE_MIN_PRICE_GBP,
                    ServerPost.first_at >= ts - RECENT,
                ).order_by(ServerPost.first_at.desc()).limit(100)
            ).scalars().all()
            candidates = sorted(
                rows,
                key=lambda r: (-(r.ai_score or 0), _SAMPLE_PRIORITY.get(r.category or "other", 4), -(r.price_gbp or 0.0), -_aware(r.first_at).timestamp()),
            )[:want]
            cand_data = [(r.id, r.title, float(r.price_gbp or 0.0)) for r in candidates]

        if not cand_data:
            return {"checked": 0, "priced": 0, "winners": 0, "high_value_fast": 0, "left_today": left,
                    "note": "No unpriced £20+ unique items from the second server in the last 3 days."}

        checked = priced = wins = hv_fast = 0
        stopped = ""
        for row_id, title, buy_price in cand_data:
            query = search_words(title)
            if not query:
                continue
            cached = ebay_uk.is_cached(query)
            if not cached and comps.spare() <= 0:
                stopped = "Stopped early to protect your 60% daily eBay search reserve."
                break
            try:
                found_comps, ok = await ebay_uk.fetch_ebay_uk_sold_comps_checked(query, max_items=60, paid_fallback=True)
            except Exception as exc:
                logger.info("Second-server sample lookup failed for %r: %s", query, exc)
                continue
            if not ok:
                continue
            checked += 1
            usable = [c for c in found_comps if c.price_gbp > 0]
            matches = agreeing(title, usable)[:30]
            sold_30d = sold_in_30_days(matches, ts.date()) if matches else 0
            profit_gbp: float | None = None
            if len(matches) >= 2:
                median_sold = statistics.median(c.price_gbp for c in matches)
                rt_for_item = with_postage(admin_rt, title, buy_price) if admin_rt is not None else None
                raw_fee = getattr(rt_for_item, "platform_fee_pct", None)
                fee_pct = float(raw_fee) if raw_fee is not None else 0.0
                ship_gbp = float(getattr(rt_for_item, "default_shipping_gbp", 4.50) or 4.50)
                min_roi = float(getattr(rt_for_item, "min_roi_pct", 25.0) or 25.0)
                min_net = float(getattr(rt_for_item, "min_net_profit_gbp", 15.0) or 15.0)
                roi = calculate_uk_roi(buy_price_gbp=buy_price, avg_sold_price_gbp=median_sold, fee_pct=fee_pct,
                                       shipping_gbp=ship_gbp, min_roi_pct=min_roi, min_net_profit_gbp=min_net)
                profit_gbp = round(roi.net_profit_gbp, 2)
                priced += 1
                if roi.qualified:
                    wins += 1
                    if profit_gbp >= HIGH_VALUE_PROFIT_GBP and (sold_30d or 0) >= STEADY_FROM:
                        hv_fast += 1
            with self.session_factory() as db:
                row = db.get(ServerPost, row_id)
                if row is not None:
                    row.sampled_profit_gbp = profit_gbp
                    row.sampled_sold_30d = sold_30d if sold_30d is not None else 0
                    row.sampled_at = ts
                    db.commit()

        self._report = ("", 0.0, {})  # refresh cached report immediately
        left_after = self.sample_budget_left(ts)
        note = f"Checked {checked} unique item{'s' if checked != 1 else ''} on eBay UK: {priced} priced, {wins} profitable ({hv_fast} high-value fast sellers)."
        if stopped:
            note = f"{note} {stopped}"
        return {"checked": checked, "priced": priced, "winners": wins, "high_value_fast": hv_fast, "left_today": left_after, "note": note}

    def public(self) -> dict[str, Any]:
        """The numbers alone, for the reader without an account: no product, no price and no name. A channel has the number it has on the page."""
        report = self.report()
        return {**{k: v for k, v in report.items() if k not in ("only_second", "main_top_channels")},
                "channels": [{k: v for k, v in c.items() if k not in ("name", "category")} for c in report["channels"]]}

    @staticmethod
    def _row(c: ServerChannel, count: Counter) -> dict[str, Any]:
        return {"number": c.id, "name": c.name, "category": c.category, "posts": c.posts, "products": c.products, "unclear": c.unclear, "different": c.different,
                "only_here": count["only_here"], "first": count["first"]}

    @staticmethod
    def _worth(deals, bar: tuple[float, float], high_profit: float = HIGH_VALUE_PROFIT_GBP):
        """What an offer would earn at ITS price, from the newest sales the app had looked up already (or a capped sample):
        (profit, passes_bar, high_value_fast, sold_30d)."""
        known: dict[str, tuple[float, float, int | None]] = {}
        for d in deals:  # the newest first
            page = page_of(url := _real(d.buy_url or ""))
            net = float(d.best_exit_net_gbp if getattr(d, "best_exit_net_gbp", None) is not None else (d.net_profit_gbp or 0.0))
            sold_30d = getattr(d, "sold_30d_count", None)
            for key in filter(None, (page.id if page is not None and not page.passes_on else "", product_key(d.title or "", url))):
                known.setdefault(key, (d.buy_price_gbp or 0.0, net, sold_30d))

        def worth(row) -> tuple[float | None, bool, bool, int | None]:
            if not row.price_gbp:
                return None, False, False, None
            if (deal := known.get(row.key) or known.get(row.product)) is not None:
                profit = deal[1] + deal[0] - row.price_gbp
                sold_30d = deal[2]
            elif getattr(row, "sampled_profit_gbp", None) is not None:
                profit = float(row.sampled_profit_gbp)
                sold_30d = getattr(row, "sampled_sold_30d", None)
            else:
                return None, False, False, getattr(row, "sampled_sold_30d", None)
            roi = profit / row.price_gbp * 100.0
            pays = profit >= bar[0] and roi >= bar[1]
            high_fast = pays and profit >= high_profit and (sold_30d is not None and sold_30d >= STEADY_FROM)
            return profit, pays, high_fast, sold_30d

        return worth
