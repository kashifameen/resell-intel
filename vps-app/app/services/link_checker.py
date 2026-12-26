"""Periodic buy-link checker: sold / expired deals drop out of the feed.

The rules are conservative. Anything that might be a bot wall, rate limit or network blip counts as "unknown"
and changes nothing. A deal is hidden after two dead results in a row (one is enough for a certain answer: a 404, or a
shop's own product data saying sold out or dearer), and a later "live" result (e.g. a restock) brings it back.
Deals nobody can confirm go stale: blocked checks hide a deal after 2 days, a merely reachable page after 5.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal
from app.services import page_answer
from app.services.checkout import its_version_is_gone, learnt_link
from app.services.ebay_uk import BOT_CHECK_MARKERS, DEAD_PAGE_MARKERS
from app.services.page_answer import NOT_CHECKED, NOT_CONFIRMED, NOW_ASKS
from app.services.safe_web import host_of as _host, public_name, read_page, safe_client, split_url
from app.services.shop_list import product_data_allowed

logger = logging.getLogger("resell-intel.link-checker")

DEAD_STATUSES = ("sold", "expired")
STRIKES_TO_HIDE = 2
RECHECK_LIVE = timedelta(hours=2)
RECHECK_STRUCK = timedelta(minutes=20)
RECHECK_DEAD = timedelta(hours=24)
UNVERIFIED_MAX_AGE = timedelta(hours=48)  # the shop blocks the check: after this the deal is assumed gone
WEAK_LIVE_MAX_AGE = timedelta(days=5)  # page loads but stock/price can't be confirmed
PRICE_RISE_TOLERANCE = 1.10
_SHOPIFY_PRODUCT_RE = re.compile(r"^(/[a-z]{2}(?:-[a-z]{2})?)?/(?:collections/[^/]+/)?products/[^/]+/?$", re.IGNORECASE)
RECHECK_WINNER = timedelta(minutes=30)  # deals that qualify are the ones people act on
PER_DOMAIN_GAP_SECONDS = 4.0
RESTING = "shop asked us to slow down"
MAX_PARALLEL_DOMAINS = 4

SKIP_HOSTS = ("discord.com", "discord.gg", "discordapp.com", "discordapp.net", "t.co")
REDIRECTOR_HOSTS = ("go.skimresources.com", "awin1.com", "rover.ebay.com", "click.linksynergy.com", "redirect.viglink.com", "prf.hn")
REDIRECTOR_PARAMS = ("url", "u", "murl", "ued", "mpre", "destination", "dl")

# It says what it is, like the shop reader. A shop that refuses it leaves the link unverified (hidden after two days, as before)
USER_AGENT = "link-checker/1.0 (personal deal tracker; checks now and then that a saved link still works)"

EBAY_ENDED = DEAD_PAGE_MARKERS + (
    "bidding has ended",
    "this listing has ended",
    "the item you selected is no longer available",
    "this item is no longer available",
)
EBAY_SOLD_OUT = ("this item is out of stock", "the seller has run out of stock")
VINTED_SOLD = ('"is_closed":true', '"item_closing_action":"sold"', "this item is sold", 'data-testid="item-status--sold"')
AMAZON_UNAVAILABLE = ("currently unavailable.", "we don't know when or if this item will be back in stock")
GENERIC_GONE = (
    "this item is no longer available",
    "this product is no longer available",
    "this product has been discontinued",
    "this item has been discontinued",
    "this item is sold out",
    "this product is sold out",
    "product is currently unavailable",
)
GENERIC_BUY_BUTTONS = ("add to basket", "add to cart", "add to bag", "add to trolley", "buy it now", "buy now")

AVAILABILITY_RE = re.compile(r'"availability"\s*:\s*"(?:https?://schema\.org/)?([A-Za-z]+)"')
# Never an open-ended "[^>]*" here: a page made of half tags then takes hours to read (the audit's page of 33 kB took 30 seconds)
ITEMPROP_AVAIL_RE = re.compile(
    r'itemprop=["\']availability["\'][^<>]{0,300}?(?:href|content)=["\'](?:https?://schema\.org/)?([A-Za-z]{1,40})', re.I)
META_AVAIL_RE = re.compile(
    r'<meta\s[^<>]{0,300}?(?:property|name)=["\'](?:og|product):availability["\'][^<>]{0,300}?content=["\']([^"\']{1,100})', re.I)
LIVE_AVAILABILITY = {"instock", "preorder", "presale", "limitedavailability", "onlineonly", "backorder"}
DEAD_AVAILABILITY = {"outofstock", "soldout", "discontinued"}


@dataclass(frozen=True)
class LinkCheck:
    status: str  # live | sold | expired | unknown | skip
    detail: str = ""
    certain: bool = False  # a definite answer: hide on the first result, no second strike needed
    versions: tuple | None = None  # the versions of the product in the shop's own data, None when that was not read


def _host_is(host: str, *domains: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def unwrap_affiliate(url: str) -> str:
    """Follow common affiliate redirectors to the real product URL (no request needed)."""
    parts = split_url(url)
    if _host_is((parts.hostname or "").lower(), *REDIRECTOR_HOSTS):
        query = parse_qs(parts.query)
        for key in REDIRECTOR_PARAMS:
            for value in query.get(key, []):
                if value.startswith("http") and public_name(_host(value)):
                    return value
    return url


def _availability_signals(body: str) -> set[str]:
    found = {m.lower() for m in AVAILABILITY_RE.findall(body)}
    found |= {m.lower() for m in ITEMPROP_AVAIL_RE.findall(body)}
    for value in META_AVAIL_RE.findall(body):
        v = value.lower().replace(" ", "").replace("_", "")
        found.add("outofstock" if v in {"oos", "outofstock", "soldout"} else v)
    return found


def classify_page(original_url: str, final_url: str, status_code: int, body: str) -> LinkCheck:
    """Pure classification of a fetched page (kept separate so it can be unit-tested without HTTP)."""
    if status_code in (404, 410):
        return LinkCheck("expired", f"HTTP {status_code}", certain=True)
    if status_code in (401, 403, 429) or status_code >= 500:
        return LinkCheck("unknown", f"HTTP {status_code}")
    if status_code != 200:
        return LinkCheck("unknown", f"HTTP {status_code}")

    lower = body.lower()
    if any(marker in lower for marker in BOT_CHECK_MARKERS):
        return LinkCheck("unknown", "bot check / captcha")

    orig, final = split_url(original_url), split_url(final_url)
    orig_path = orig.path.rstrip("/")
    final_path = final.path.rstrip("/")
    if orig_path and not final_path:
        return LinkCheck("expired", "redirected to homepage")
    fl = final_path.lower()
    if orig_path and fl != orig_path.lower() and (fl == "/s" or "/search" in fl or "/sch/" in fl):
        return LinkCheck("expired", "redirected to search results")

    host = (final.hostname or orig.hostname or "").lower()
    if _host_is(host, "ebay.co.uk", "ebay.com", "ebay.ie", "ebay.de", "ebay.fr"):
        if any(m in lower for m in EBAY_ENDED):
            return LinkCheck("expired", "eBay: listing ended")
        if any(m in lower for m in EBAY_SOLD_OUT):
            return LinkCheck("sold", "eBay: out of stock")
    if _host_is(host, "vinted.co.uk", "vinted.com", "vinted.fr", "vinted.de", "vinted.ie"):
        if any(m in lower for m in VINTED_SOLD):
            return LinkCheck("sold", "Vinted: item sold")
    if _host_is(host, "amazon.co.uk", "amazon.com", "amazon.de"):
        idx = lower.find('id="availability"')
        window = lower[idx: idx + 1500] if idx >= 0 else ""
        if any(m in window for m in AMAZON_UNAVAILABLE):
            return LinkCheck("sold", "Amazon: currently unavailable")

    signals = _availability_signals(body)
    if signals & LIVE_AVAILABILITY:
        return LinkCheck("live", "in stock")
    if signals & DEAD_AVAILABILITY:
        return LinkCheck("sold", "out of stock")

    if any(p in lower for p in GENERIC_GONE) and not any(b in lower for b in GENERIC_BUY_BUTTONS):
        return LinkCheck("sold", "no longer available")
    return LinkCheck("live", "page reachable")


def _amount(value) -> float | None:
    try:
        return float(value) if float(value) > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def classify_product_json(data, buy_price: float | None) -> LinkCheck | None:
    """A shop's own product data (the public /products/<name>.js that Shopify stores publish)."""
    if not isinstance(data, dict) or "available" not in data:
        return None
    if not data.get("available"):
        return LinkCheck("sold", "sold out", certain=True)
    variants = data.get("variants")
    versions = tuple(variants) if isinstance(variants, list) else None
    try:
        price = float(data.get("price")) / 100
    except (TypeError, ValueError, OverflowError):
        return LinkCheck("live", "in stock", versions=versions)
    if buy_price and price > buy_price * PRICE_RISE_TOLERANCE + 0.5:
        return LinkCheck("expired", f"{NOW_ASKS} £{price:.2f}", certain=True)
    return LinkCheck("live", f"in stock at £{price:.2f}", versions=versions)


def for_deal(deal: Deal, result: LinkCheck) -> LinkCheck:
    """The product may be in stock while the version this post is about is not: then the deal is gone."""
    if result.status == "live" and result.versions and its_version_is_gone(deal, unwrap_affiliate(deal.buy_url or ""), result.versions):
        return LinkCheck("sold", "this version is sold out", certain=True)
    return result


async def _shop_product_check(url: str, client: httpx.AsyncClient, buy_price: float | None,
                              user_agent: str = USER_AGENT) -> LinkCheck | None:
    parts = split_url(url)
    if not _SHOPIFY_PRODUCT_RE.match(parts.path or "") or not product_data_allowed(url):
        return None
    try:
        page = await read_page(client, f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}.js",
                               {"User-Agent": user_agent, "Accept": "application/json"})
        if page.status_code == 429:
            return LinkCheck("unknown", "HTTP 429")  # asked to slow down: do not follow up with the page itself
        if page.status_code != 200 or "json" not in page.content_type:
            return None
        return classify_product_json(page.json(), buy_price)
    except (httpx.HTTPError, ValueError):
        return None


async def classify_buy_link(url: str, client: httpx.AsyncClient, buy_price: float | None = None,
                            *, user_agent: str = USER_AGENT) -> LinkCheck:
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return LinkCheck("skip", "no buy link")
    url = unwrap_affiliate(url)
    if _host_is(_host(url), *SKIP_HOSTS):
        return LinkCheck("skip", "not a shop link")
    if not public_name(_host(url)):
        return LinkCheck("unknown", "not a public web address")
    product = await _shop_product_check(url, client, buy_price, user_agent)
    if product is not None:
        return product
    try:
        page = await read_page(client, url, {"User-Agent": user_agent, "Accept-Language": "en-GB,en;q=0.9", "Accept": "text/html,*/*"})
    except (httpx.HTTPError, ValueError) as exc:
        return LinkCheck("unknown", f"network: {type(exc).__name__}")
    return classify_page(url, page.url, page.status_code, page.text[:400_000])


def apply_check(deal: Deal, result: LinkCheck, now: datetime, fallback=None) -> None:
    """Update a deal's link state. Two dead results in a row hide it; a live result restores it.

    fallback(deal) -> bool is tried before a definite dead result hides a deal: it can move the deal to another shop
    that had the same product (see dead_links.switch_to_other_shop)."""
    page_answer.keep(deal)
    deal.link_checked_at = now
    if result.status == "skip":
        deal.link_status = "live" if deal.link_status == "unchecked" else deal.link_status
        deal.link_status_detail = result.detail
        return
    if result.status == "unknown":
        deal.link_unknown_streak = (deal.link_unknown_streak or 0) + 1
        if deal.link_status == "unchecked":
            deal.link_status = "unknown"
        if deal.link_status not in DEAD_STATUSES:
            deal.link_status_detail = result.detail
            if deal.link_unknown_streak >= 2 and _age(deal, now) > UNVERIFIED_MAX_AGE:
                deal.link_status = "expired"  # nobody can confirm it and monitor deals rarely last this long
                deal.link_status_detail = NOT_CHECKED
                deal.link_dead_since = now
        return
    deal.link_unknown_streak = 0
    if result.status == "live":
        page_answer.note(deal, result.detail, now)
    if result.status == "live" and result.detail == "page reachable" and _age(deal, now) > WEAK_LIVE_MAX_AGE:
        deal.link_status = "expired"  # the page loads but nothing confirms the stock or the price any more
        deal.link_status_detail = NOT_CONFIRMED
        deal.link_dead_since = deal.link_dead_since or now
        return
    if result.status == "live":
        if result.versions is not None:
            deal.cart_url = learnt_link(deal, unwrap_affiliate(deal.buy_url), result.versions, _amount)
        deal.link_status = "live"
        deal.link_status_detail = result.detail
        deal.link_dead_strikes = 0
        deal.link_dead_since = None
        return
    # sold / expired
    deal.link_dead_strikes = (deal.link_dead_strikes or 0) + 1
    deal.link_status_detail = result.detail
    if deal.link_status in DEAD_STATUSES or result.certain or deal.link_dead_strikes >= STRIKES_TO_HIDE:
        page_answer.note(deal, result.detail, now, gone=True)
    if deal.link_status in DEAD_STATUSES:
        deal.link_status = result.status
    elif result.certain or deal.link_dead_strikes >= STRIKES_TO_HIDE:
        if fallback is not None and fallback(deal):
            return  # another shop took over; its link is checked on the next run
        deal.link_status = result.status
        deal.link_dead_since = now


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _age(deal: Deal, now: datetime) -> timedelta:
    born = _as_utc(getattr(deal, "ingested_at", None))
    return (_as_utc(now) - born) if born else timedelta(0)


def is_due(deal: Deal, now: datetime) -> bool:
    checked = _as_utc(deal.link_checked_at)
    if checked is None:
        return True
    if deal.link_status in DEAD_STATUSES:
        return now - checked >= RECHECK_DEAD
    if (deal.link_dead_strikes or 0) > 0:
        return now - checked >= RECHECK_STRUCK
    return now - checked >= (RECHECK_WINNER if deal.qualified else RECHECK_LIVE)


def _shop_host(url: str) -> str:
    return _host(unwrap_affiliate(url)).removeprefix("www.")


def due_deal_ids(session_factory: sessionmaker[Session], settings: Settings, now: datetime,
                 resting: frozenset[str] = frozenset()) -> list[tuple[str, str, float | None]]:
    """Deals on show first: hidden (Passed) deals are never checked, and winners go before the rest. A deal at a shop in
    ``resting`` waits for its next turn, unless nobody has been able to ask about it for two days."""
    cutoff = now - timedelta(days=max(1, settings.link_check_max_age_days))
    batch = max(1, settings.link_check_batch)
    with session_factory() as db:
        waits = []
        if resting:
            unasked = now - UNVERIFIED_MAX_AGE
            waits = [or_(and_(*(Deal.buy_url.notlike(f"%{host}%") for host in sorted(resting))),
                         and_(Deal.ingested_at < unasked, or_(Deal.link_checked_at.is_(None), Deal.link_checked_at < unasked)))]
        rows = db.execute(
            select(Deal)
            .where(Deal.buy_url != "", Deal.ingested_at >= cutoff, Deal.status != "passed", *waits)
            .order_by(Deal.qualified.desc(), Deal.link_checked_at.is_(None).desc(), Deal.link_checked_at.asc())
            .limit(batch * 6)
        ).scalars().all()
        due = [(d.id, d.buy_url, d.buy_price_gbp) for d in rows if is_due(d, now)]
    return due[:batch]


async def run_link_check(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
    gap_seconds: float = PER_DOMAIN_GAP_SECONDS,
    by_host: dict | None = None,
    resting: frozenset[str] = frozenset(),
) -> Counter:
    """Check one batch of due deals. Same-domain requests run one at a time with a polite gap. Shops in ``resting`` told our
    shop reader to slow down: they are not asked. Their deals stay as they are, and go once two days pass without an answer."""
    started = now or datetime.now(timezone.utc)
    todo = due_deal_ids(session_factory, settings, started, resting)
    counts: Counter = Counter()
    if not todo:
        return counts

    by_domain: dict[str, list[tuple[str, str, float | None]]] = defaultdict(list)
    for deal_id, url, price in todo:
        by_domain[_host(unwrap_affiliate(url))].append((deal_id, url, price))

    from app.services.dead_links import switch_to_other_shop
    from app.services.worker import get_or_create_runtime_settings

    with session_factory() as db:
        runtime = get_or_create_runtime_settings(db, settings)
        db.expunge(runtime)

    def _fallback(deal: Deal) -> bool:
        moved = switch_to_other_shop(deal, runtime)
        if moved:
            counts["moved_to_other_shop"] += 1
        return moved

    owns_client = http_client is None
    client = http_client or safe_client(8.0)
    sem = asyncio.Semaphore(MAX_PARALLEL_DOMAINS)

    async def _domain_worker(items: list[tuple[str, str, float | None]]) -> None:
        async with sem:
            for i, (deal_id, url, price) in enumerate(items):
                if _shop_host(url) in resting:
                    result = LinkCheck("unknown", RESTING)
                else:
                    if i and gap_seconds:
                        await asyncio.sleep(gap_seconds)
                    result = await classify_buy_link(url, client, price)
                slow_down = result.detail == "HTTP 429"
                with session_factory() as db:
                    deal = db.get(Deal, deal_id)
                    if deal is None:
                        continue
                    before, result = deal.link_status, for_deal(deal, result)
                    if result.detail == RESTING:  # two days without an answer: as good as two failed checks
                        deal.link_unknown_streak = max(deal.link_unknown_streak or 0, 1)
                    apply_check(deal, result, now or datetime.now(timezone.utc), fallback=_fallback)
                    after = deal.link_status
                    db.commit()
                counts[result.status] += 1
                if by_host is not None:  # what each shop answered, for /health
                    by_host[_shop_host(url)][f"{result.status}: {result.detail}"[:60]] += 1
                if after in DEAD_STATUSES and before not in DEAD_STATUSES:
                    counts["hidden"] += 1
                    logger.info("Hid deal %s: %s (%s)", deal_id, after, result.detail)
                elif before in DEAD_STATUSES and after not in DEAD_STATUSES:
                    counts["restored"] += 1
                    logger.info("Restored deal %s: link live again", deal_id)
                if slow_down:  # the shop asked us to slow down: leave its other deals for the next run
                    counts["rate_limited_left"] += len(items) - i - 1
                    break

    try:
        done = await asyncio.gather(*(_domain_worker(items) for items in by_domain.values()), return_exceptions=True)
        for error in done:  # one shop's trouble must never stop the others' links being checked
            if isinstance(error, Exception):
                counts["failed"] += 1
                logger.warning("Link check failed for one shop: %s: %s", type(error).__name__, error)
    finally:
        if owns_client:
            await client.aclose()
    counts["checked"] = len(todo)
    return counts


class LinkCheckScheduler:
    """Background task: check a batch of buy links every LINK_CHECK_MINUTES."""

    def __init__(self, session_factory: sessionmaker[Session], settings: Settings) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.http_client: httpx.AsyncClient | None = None  # tests inject a MockTransport client
        self.resting: Callable[[], frozenset[str]] = frozenset  # hosts to leave alone just now (set in main.py)
        self.last_run_at: datetime | None = None
        self.last_counts: dict[str, int] = {}
        self.by_host: dict[str, dict[str, int]] = {}
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._task is None and self.settings.link_check_enabled and self.settings.link_check_minutes > 0:
            self._task = asyncio.create_task(self._loop(), name="link-check")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def run_once(self, **kwargs) -> dict[str, int]:
        async with self._lock:  # the admin button and the timer never overlap
            by_host: dict = defaultdict(Counter)
            counts = await run_link_check(self.session_factory, self.settings, http_client=self.http_client,
                                          by_host=by_host, resting=self.resting(), **kwargs)
            for host, seen in by_host.items():  # keep the latest answer per shop across runs
                self.by_host[host] = dict(seen)
            self.last_run_at = datetime.now(timezone.utc)
            self.last_counts = dict(counts)
            if counts:
                logger.info("Link check: %s", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
            return self.last_counts

    def status(self) -> dict:
        return {
            "enabled": bool(self.settings.link_check_enabled and self.settings.link_check_minutes > 0),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "last_counts": self.last_counts,
            "by_shop": dict(sorted(self.by_host.items())),
        }

    async def _loop(self) -> None:
        await asyncio.sleep(90)  # let the app settle after boot / deploy
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - defensive
                logger.exception("Link check loop error")
            await asyncio.sleep(self.settings.link_check_minutes * 60)


def link_badge(deal: Deal) -> dict | None:
    """Template helper: what (if anything) to show about a deal's buy link."""
    status = getattr(deal, "link_status", "") or ""
    checked = _as_utc(getattr(deal, "link_checked_at", None))
    when = checked.strftime("%d %b %H:%M") if checked else ""
    if status == "sold":
        return {"tone": "dead", "label": "Sold out", "detail": deal.link_status_detail, "when": when}
    if status == "expired":
        return {"tone": "dead", "label": "Listing ended", "detail": deal.link_status_detail, "when": when}
    if status in ("unknown", "live") and (getattr(deal, "link_unknown_streak", 0) or 0) >= 1:
        return {"tone": "warn", "label": "Unverified link", "when": when,
                "detail": f"The shop won't let us check this page ({deal.link_status_detail}). Treat it as unconfirmed."}
    detail = (deal.link_status_detail or "").lower()
    if status == "live" and checked and detail.startswith("in stock") \
            and datetime.now(timezone.utc) - checked < timedelta(hours=6):
        return {"tone": "ok", "label": "In stock", "detail": deal.link_status_detail, "when": when}
    return None


def time_ago(value: datetime | None, now: datetime | None = None) -> str:
    """'5m ago', '3h ago', '2d ago' for a card's post time ('' when unknown)."""
    when = _as_utc(value)
    if when is None:
        return ""
    seconds = max(0, int(((now or datetime.now(timezone.utc)) - when).total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"
