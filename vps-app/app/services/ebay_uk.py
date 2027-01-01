"""Async eBay UK Completed & Sold listings lookup with graceful fallback."""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlencode

import time

import httpx
from bs4 import BeautifulSoup

from app.schemas import SoldCompItem
from app.services.remote_fetch import get_remote_fetcher
from app.services.safe_web import read_page, safe_client
from app.services.user_agent import PAGE_READER

logger = logging.getLogger("resell-intel.ebay-uk")

EBAY_UK_SEARCH_URL = "https://www.ebay.co.uk/sch/i.html"
PAGE_HEADERS = {"User-Agent": PAGE_READER, "Accept-Language": "en-GB,en;q=0.9", "Accept": "text/html,application/xhtml+xml"}
PRICE_GBP_RE = re.compile(r"£\s*([\d,]+(?:\.\d{1,2})?)")
BOT_CHECK_MARKERS = (
    "pardon our interruption",
    "checking your browser",
    "verify you are a human",
    "captcha",
    "splashui/challenge",
)


ITEM_ID_RE = re.compile(r"/itm/(?:[^/?#]+/)?(\d{6,14})")
SOLD_DATE_RE = re.compile(r"sold\s+(\d{1,2}\s+[a-z]{3,9}\.?\s+\d{4})", re.I)
CARD_SELECTOR = "li.s-item, li.s-card, li[data-listingid]"


def canonical_item_url(raw_url: str, listing_id: str = "") -> str:
    """https://www.ebay.co.uk/itm/<id>, or '' when no real item id is present (search/redirect links)."""
    match = ITEM_ID_RE.search(raw_url or "")
    item_id = match.group(1) if match else (listing_id if listing_id.isdigit() and 6 <= len(listing_id) <= 14 else "")
    return f"https://www.ebay.co.uk/itm/{item_id}" if item_id else ""


def _first_text(node, selectors: str) -> str:
    el = node.select_one(selectors)
    return el.get_text(" ", strip=True) if el else ""


def parse_ebay_uk_sold_html(html: str, max_items: int = 8) -> list[SoldCompItem]:
    """Parse sold listing cards from eBay UK search HTML (classic `s-item` and 2025+ `s-card` markup).

    Every comp returned links to its own /itm/<id> page, so each price on the report opens the exact sale.
    """
    lower_html = html.lower()
    if any(marker in lower_html for marker in BOT_CHECK_MARKERS):
        logger.info("eBay UK returned a bot/verification page; skipping direct HTML scrape.")
        return []

    soup = BeautifulSoup(html, "html.parser")
    results: list[SoldCompItem] = []
    seen_ids: set[str] = set()

    for item in soup.select(CARD_SELECTOR):
        title = _first_text(item, ".s-card__title, .s-item__title")
        title = re.sub(r"^(new listing|sponsored)\s*", "", title, flags=re.I).replace("Opens in a new window or tab", "").strip()
        if not title or title.lower().startswith("shop on ebay"):
            continue

        price_text = _first_text(item, ".s-card__price, .s-item__price")
        # Skip price ranges ("£20.00 to £45.00") because they aren't single sold comps
        if not price_text or " to " in price_text.lower():
            continue
        match = PRICE_GBP_RE.search(price_text)
        if not match:
            continue
        try:
            price_gbp = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        if price_gbp <= 0:
            continue

        link_el = item.select_one('a[href*="/itm/"]')
        url = canonical_item_url(str(link_el.get("href", "")) if link_el else "", str(item.get("data-listingid", "") or ""))
        if not url or url in seen_ids:
            continue  # no real listing to open: a comp nobody can check isn't shown as verified
        seen_ids.add(url)

        sold_date = "Recent"
        date_match = SOLD_DATE_RE.search(item.get_text(" ", strip=True))
        if date_match:
            sold_date = date_match.group(1)
        else:
            caption = _first_text(item, ".s-card__caption, .s-item__caption--signal, .POSITIVE, .s-item__title--tagblock")
            sold_date = caption.replace("Sold", "").strip() or "Recent"

        condition = _first_text(item, ".s-card__subtitle, .SECONDARY_INFO") or "Unknown"
        image_url = ""
        img = item.select_one(".s-card__image img, .s-item__image img, img")
        if img is not None:
            for attr in ("src", "data-src", "data-defer-load"):
                candidate = str(img.get(attr) or "")
                if candidate.startswith("https://") and "ebayimg.com" in candidate:
                    image_url = candidate
                    break

        results.append(
            SoldCompItem(
                marketplace="eBay UK",
                sold_date=sold_date[:90],
                condition=condition[:60],
                price_gbp=round(price_gbp, 2),
                title=title[:280],
                url=url,
                image_url=image_url[:500],
            )
        )
        if len(results) >= max_items:
            break

    return results


def _looks_blocked(html: str) -> bool:
    lower = (html or "")[:200_000].lower()
    return any(marker in lower for marker in BOT_CHECK_MARKERS)


def _record(event: str) -> None:
    broker = get_remote_fetcher()
    if broker is not None:
        broker.record(event)


# eBay's robots.txt closes its search pages (/sch/) to every robot, and an app that gives its own name is one. So it does not ask
# for them: sold prices come from the paid services. create_app sets this from EBAY_PAGE_READS.
PAGE_READS = True
# eBay refuses the VPS (a datacenter IP) every time, so trying it directly only adds refusals. Off by default;
# create_app sets this from EBAY_DIRECT_FALLBACK.
DIRECT_FALLBACK = False
QUICK_SECONDS = 6.0  # an alert should be out within 10 s of the post (user, 21 Dec)
COMPSAPI = None  # CompsApi: asked first on a paid plan, after Apify on the free one
APIFY = None  # ApifySold: paid-but-free-tier sold prices, only for callers that ask (paid_fallback=True)


async def _get_ebay_html(url: str, client: httpx.AsyncClient) -> tuple[int, str, str]:
    """(status, html, via). Tries the Proxmox LXC's home connection first, then (if enabled) the VPS directly."""
    if not PAGE_READS:
        _record("page_reads_off")
        return 503, "", "off"
    broker = get_remote_fetcher()
    if broker is not None and broker.online:
        result = await broker.fetch(url)
        if result is not None and result.status == 200 and result.html and not _looks_blocked(result.html):
            _record("home_ok")
            return 200, result.html, "home"
        if result is not None:
            _record("home_bot_check" if _looks_blocked(result.html) else f"home_failed_{result.status}")
    if not DIRECT_FALLBACK:
        _record("skipped_no_home")
        return 503, "", "home"
    try:
        resp = await client.get(url, headers=PAGE_HEADERS)
    except httpx.HTTPError:
        _record("direct_error")
        raise
    if resp.status_code != 200:
        _record(f"direct_http_{resp.status_code}")
    elif _looks_blocked(resp.text):
        _record("direct_bot_check")
    else:
        _record("direct_ok")
    return resp.status_code, resp.text, "direct"


async def fetch_ebay_uk_sold_comps(
    query: str,
    *,
    max_items: int = 8,
    http_client: httpx.AsyncClient | None = None,
    paid_fallback: bool = False,
) -> list[SoldCompItem]:
    """Fetch recent eBay UK Completed & Sold listings. Returns [] fast on errors or bot checks."""
    comps, _ = await fetch_ebay_uk_sold_comps_checked(
        query, max_items=max_items, http_client=http_client, paid_fallback=paid_fallback,
    )
    return comps


_LEGO_Q = re.compile(r"\blego\b", re.IGNORECASE)
_USED_COND = re.compile(r"used|pre-?owned|opened|refurb|parts", re.IGNORECASE)


def is_lego_query(query: str) -> bool:
    """LEGO is priced on sealed (New) sales only."""
    return bool(_LEGO_Q.search(query or ""))


# Sold prices barely move within a day and the same item is posted in many channels: one lookup serves them all
_SOLD_CACHE: dict[str, tuple[float, list[SoldCompItem]]] = {}
_WHOLE_ANSWERS: set[str] = set()  # the searches in it that found less than a full page
SOLD_CACHE_TTL = 24 * 3600
SOLD_CACHE_EMPTY_TTL = 6 * 3600
SOLD_CACHE_MAX = 5000


def _cache_key(query: str) -> str:
    return " ".join(query.lower().split())


def _cache_get(query: str, max_items: int) -> list[SoldCompItem] | None:
    hit = _SOLD_CACHE.get(_cache_key(query))
    if hit is None:
        return None
    stored_at, comps = hit
    ttl = SOLD_CACHE_TTL if comps else SOLD_CACHE_EMPTY_TTL
    if time.time() - stored_at > ttl:
        _SOLD_CACHE.pop(_cache_key(query), None)
        return None
    _record("cache_hit")
    return [c.model_copy() for c in comps[:max_items]]


def is_cached(query: str) -> bool:
    """These sold prices are already in memory, so asking for them costs no search."""
    hit = _SOLD_CACHE.get(_cache_key(query))
    return hit is not None and time.time() - hit[0] <= (SOLD_CACHE_TTL if hit[1] else SOLD_CACHE_EMPTY_TTL)


def no_sales_why(*queries: str, unasked: str = "") -> str:
    """Why these have no price: eBay has no sales of them, or it could not be asked (no searches left today, no answer). An empty answer is remembered too.
    ``unasked``: why no search was tried for them at all."""
    from app.services.lego import set_query

    return "no recent eBay UK sales were found to price it from" if all(is_cached(set_query(q.strip())[0]) for q in queries) else \
        unasked or "its eBay UK sales could not be looked up this time (no answer, or today's searches are used up)"


def was_all(query: str) -> bool:
    """The answer to this search, still in memory, is known to hold every sale there was: the page was not full."""
    return is_cached(query) and _cache_key(query) in _WHOLE_ANSWERS


def _cache_put(query: str, comps: list[SoldCompItem], whole: bool = False) -> None:
    (_WHOLE_ANSWERS.add if whole else _WHOLE_ANSWERS.discard)(_cache_key(query))
    if len(_SOLD_CACHE) >= SOLD_CACHE_MAX:
        oldest = min(_SOLD_CACHE, key=lambda k: _SOLD_CACHE[k][0])
        _SOLD_CACHE.pop(oldest, None)
        _WHOLE_ANSWERS.discard(oldest)
    _SOLD_CACHE[_cache_key(query)] = (time.time(), [c.model_copy() for c in comps])


async def fetch_ebay_uk_sold_comps_checked(
    query: str,
    *,
    max_items: int = 8,
    http_client: httpx.AsyncClient | None = None,
    paid_fallback: bool = False,
) -> tuple[list[SoldCompItem], bool]:
    """(comps, ok): ok is False when eBay couldn't be read (blocked, error page, timeout), not just "no sales".

    paid_fallback: if eBay can't be read from home, use the Apify monthly allowance (best leads only).
    """
    from app.services.lego import sale_is_of, set_query

    query, number = set_query((query or "").strip())  # LEGO is searched by its set number, never by name
    if number:
        comps, ok = await _fetch_checked(query, max_items=max(max_items, 60), http_client=http_client, paid_fallback=paid_fallback)
        return [c for c in comps if sale_is_of(number, c.title)][:max_items], ok
    return await _fetch_checked(query, max_items=max_items, http_client=http_client, paid_fallback=paid_fallback)


async def _fetch_checked(
    query: str, *, max_items: int, http_client: httpx.AsyncClient | None, paid_fallback: bool,
) -> tuple[list[SoldCompItem], bool]:
    quick = paid_fallback and COMPSAPI is not None and COMPSAPI.paid_plan and COMPSAPI.left_today() > 0
    if quick:  # speed first: the paid service answers in about 2 s, the home route can hang for 15
        cached = _cache_get((query or "").strip(), max_items)
        if cached is not None:
            return cached, True
        comps, ok = [], False
    else:
        comps, ok = await _fetch_sold_direct(query, max_items=max_items, http_client=http_client)
    if ok or not paid_fallback:
        return comps, ok
    sources = [("apify", APIFY), ("compsapi", COMPSAPI)]
    if COMPSAPI is not None and COMPSAPI.paid_plan:
        sources.reverse()
    paid, name = None, ""
    for name, source in sources:
        if source is not None and source.enabled:
            try:  # on the paid plan the backup gets a few seconds, not Apify's usual 45
                paid = await asyncio.wait_for(source.sold_comps(query), QUICK_SECONDS if quick else None)
            except asyncio.TimeoutError:
                _record(f"{name}_too_slow")
                paid = None
            if paid is not None:
                break
    if paid is None:
        return comps, ok
    return _keep_paid(query, paid, name)[:max_items], True


def _keep_paid(query: str, paid: list[SoldCompItem], name: str) -> list[SoldCompItem]:
    """Sales from a paid service, tidied and remembered."""
    whole = getattr(paid, "all_of_them", False)
    plain = [c for c in paid if "Best Offer" not in c.condition]
    paid = plain if len(plain) >= 2 else paid  # Best Offer prices are asking prices: drop them when we can
    if is_lego_query(query):
        sealed = [c for c in paid if not _USED_COND.search(c.condition or "")]
        paid = sealed if len(sealed) >= 2 else paid  # sealed LEGO only, when there are enough sales
    _record(f"{name}_ok" if paid else f"{name}_no_results")
    _cache_put(query.strip(), paid, whole)
    return paid


async def sold_from_compsapi(query: str, *, max_items: int = 60) -> list[SoldCompItem] | None:
    """One CompsAPI search and nothing else (no Apify, no reading of eBay), or what is remembered. None when it got no answer."""
    cached = _cache_get(query.strip(), max_items)
    if cached is not None:
        return cached
    if COMPSAPI is None or not COMPSAPI.enabled:
        return None
    try:
        paid = await asyncio.wait_for(COMPSAPI.sold_comps(query), QUICK_SECONDS)
    except asyncio.TimeoutError:
        _record("compsapi_too_slow")
        return None
    return None if paid is None else _keep_paid(query, paid, "compsapi")[:max_items]


APIFY_OVERFLOW_SECONDS = 55.0


async def sold_from_apify(query: str, *, max_items: int = 60) -> list[SoldCompItem] | None:
    """One Apify eBay UK sold check (zero CompsAPI spend), with full timeout for Apify actors."""
    cached = _cache_get(query.strip(), max_items)
    if cached is not None:
        return cached
    if APIFY is None or not APIFY.can_spend_sold():
        return None
    try:
        paid = await asyncio.wait_for(APIFY.sold_comps(query), APIFY_OVERFLOW_SECONDS)
    except asyncio.TimeoutError:
        _record("apify_too_slow")
        return None
    return None if paid is None else _keep_paid(query, paid, "apify")[:max_items]


async def _fetch_sold_direct(
    query: str,
    *,
    max_items: int = 8,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[list[SoldCompItem], bool]:
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return [], True
    cached = _cache_get(cleaned_query, max_items)
    if cached is not None:
        return cached, True

    params = {
        "_nkw": cleaned_query,
        "LH_Complete": "1",
        "LH_Sold": "1",
        "_sop": "13",  # End Date: recent first
        "LH_PrefLoc": "1",  # UK only
    }
    if is_lego_query(cleaned_query):
        params["LH_ItemCondition"] = "1000"  # New: sealed LEGO sales only
    url = f"{EBAY_UK_SEARCH_URL}?{urlencode(params)}"

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=4.0, follow_redirects=True)
    try:
        status, html, via = await _get_ebay_html(url, client)
        if status != 200:
            logger.info("eBay UK returned HTTP %d for query %r (%s)", status, cleaned_query, via)
            return [], False
        if _looks_blocked(html):
            return [], False
        comps = parse_ebay_uk_sold_html(html, max_items=max(max_items, 10))
        if not comps:
            _record(f"{via}_no_results")
        _cache_put(cleaned_query, comps)
        return comps[:max_items], True
    except httpx.HTTPError as exc:
        logger.warning("eBay UK lookup failed for %r: %s", cleaned_query, exc)
        return [], False
    finally:
        if owns_client:
            await client.aclose()


FAKE_URL_PATTERNS = (
    re.compile(r"/itm/(\d)\1{5,}"),             # 000000, 111111, etc.
    re.compile(r"/itm/\d*000000\d*"),           # 316000000000, 125000000000
    re.compile(r"/itm/123456"),                 # 1234567890...
    re.compile(r"/itm/[a-zA-Z_-]+"),            # example-pokemon-card-sold
    re.compile(r"/itm/?$"),                     # bare /itm/
)

DEAD_PAGE_MARKERS = (
    "we looked everywhere",
    "looks like this page is missing",
    "this listing was ended",
    "the listing you're looking for is no longer available",
    "page not found",
    "404 not found",
    "error page",
    "item does not exist",
)


def is_suspicious_listing_url(url: str, *, buy_url: str = "") -> bool:
    """Quick deterministic check rejecting obviously hallucinated/incomplete listing URLs."""
    cleaned = (url or "").strip()
    if not cleaned.startswith(("http://", "https://")):
        return True
    if cleaned.rstrip("/") in (
        "https://www.ebay.co.uk",
        "https://ebay.co.uk",
        "https://www.ebay.co.uk/itm",
        "https://www.cardmarket.com",
        "https://www.vinted.co.uk",
        "https://www.vinted.com",
    ):
        return True
    for pat in FAKE_URL_PATTERNS:
        if pat.search(cleaned):
            return True

    # Reject eBay /itm/<id> if <id> is not a valid 9-14 digit numeric eBay item ID
    itm_match = re.search(r"ebay\.[^/]+/itm/([^/?#]+)", cleaned, re.IGNORECASE)
    if itm_match:
        item_seg = itm_match.group(1)
        if not re.fullmatch(r"\d{9,14}", item_seg):
            return True
        # Guard against LLM copying a Vinted item ID into an eBay URL
        if buy_url and item_seg in buy_url and "ebay." not in buy_url.lower():
            return True

    return False


async def verify_listing_url(
    url: str,
    *,
    buy_url: str = "",
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Return url if it passes syntax + live HTTP 200 verification (not 404/removed), else ''."""
    cleaned = (url or "").strip()
    if is_suspicious_listing_url(cleaned, buy_url=buy_url):
        return ""

    # Clean tracking params on eBay /itm/ URLs
    if "ebay." in cleaned.lower() and "/itm/" in cleaned.lower():
        cleaned = cleaned.split("?")[0]

    owns_client = http_client is None
    client = http_client or safe_client(4.0)
    try:
        page = await read_page(client, cleaned, PAGE_HEADERS, seconds=8.0)
        if page.status_code != 200:
            logger.debug("Dropped dead listing URL (HTTP %d): %s", page.status_code, cleaned)
            return ""
        body_lower = page.text[:25000].lower()
        if any(marker in body_lower for marker in DEAD_PAGE_MARKERS):
            logger.debug("Dropped dead/missing listing page: %s", cleaned)
            return ""
        if any(marker in body_lower for marker in BOT_CHECK_MARKERS):
            # Cannot verify listing when blocked by bot wall — prefer safe live search link over unverified URL
            return ""
        return cleaned
    except httpx.HTTPError:
        return ""
    finally:
        if owns_client:
            await client.aclose()



RESULT_COUNT_RE = re.compile(r"([\d,]+)\+?\s+results?", re.IGNORECASE)


def parse_ebay_result_count(html: str) -> int | None:
    """Parse the total results count from an eBay UK search page heading. None on bot walls/unknown."""
    lower_html = (html or "").lower()
    if not html or any(marker in lower_html for marker in BOT_CHECK_MARKERS):
        return None
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one(".srp-controls__count-heading, h1.srp-controls__count-heading")
    if heading is not None:
        bold = heading.select_one(".BOLD")
        raw = (bold.get_text(" ", strip=True) if bold else heading.get_text(" ", strip=True))
        digits = re.search(r"[\d,]+", raw)
        if digits:
            try:
                return int(digits.group(0).replace(",", ""))
            except ValueError:
                return None
    if "no exact matches found" in lower_html or "0 results" in lower_html:
        return 0
    match = RESULT_COUNT_RE.search(soup.get_text(" ", strip=True)[:5000])
    if match:
        return int(match.group(1).replace(",", ""))
    return None


async def fetch_ebay_uk_active_asks(
    query: str,
    *,
    max_items: int = 10,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[int | None, list[float]]:
    """(active listing count, asking prices) for UK Buy-It-Now listings. Asking prices, NOT sales: used as a
    pre-release demand signal (raffles), where no sales exist yet."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return None, []
    url = f"{EBAY_UK_SEARCH_URL}?{urlencode({'_nkw': cleaned_query, 'LH_PrefLoc': '1', 'LH_BIN': '1', '_sop': '15'})}"
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=4.0, follow_redirects=True)
    try:
        status, html, _via = await _get_ebay_html(url, client)
        if status != 200:
            return None, []
        cards = parse_ebay_uk_sold_html(html, max_items=max_items)  # same card markup on active searches
        return parse_ebay_result_count(html), [c.price_gbp for c in cards if c.price_gbp > 0]
    except httpx.HTTPError as exc:
        logger.info("eBay UK active lookup failed for %r: %s", cleaned_query, exc)
        return None, []
    finally:
        if owns_client:
            await client.aclose()


async def fetch_ebay_uk_listing_counts(
    query: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[int | None, int | None]:
    """Return (active_listings_count, sold_90d_count) for a UK-located eBay search; None where blocked."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return None, None

    active_url = f"{EBAY_UK_SEARCH_URL}?{urlencode({'_nkw': cleaned_query, 'LH_PrefLoc': '1', 'LH_BIN': '1'})}"
    # eBay only exposes ~90 days of completed listings, so the sold search count approximates 90-day sales
    sold_params = {'_nkw': cleaned_query, 'LH_PrefLoc': '1', 'LH_Sold': '1', 'LH_Complete': '1'}
    if is_lego_query(cleaned_query):
        sold_params['LH_ItemCondition'] = '1000'
    sold_url = f"{EBAY_UK_SEARCH_URL}?{urlencode(sold_params)}"

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=4.0, follow_redirects=True)

    async def _count(url: str) -> int | None:
        try:
            status, html, via = await _get_ebay_html(url, client)
        except httpx.HTTPError as exc:
            logger.info("eBay UK count lookup failed for %r: %s", cleaned_query, exc)
            return None
        if status != 200:
            logger.info("eBay UK count lookup HTTP %d (%s) for %r", status, via, cleaned_query)
            return None
        return parse_ebay_result_count(html)

    try:
        active = await _count(active_url)
        sold = await _count(sold_url)
        return active, sold
    finally:
        if owns_client:
            await client.aclose()
