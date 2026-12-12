"""Async eBay UK Completed & Sold listings lookup with graceful fallback."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

from app.schemas import SoldCompItem

logger = logging.getLogger("resell-intel.ebay-uk")

EBAY_UK_SEARCH_URL = "https://www.ebay.co.uk/sch/i.html"
PRICE_GBP_RE = re.compile(r"£\s*([\d,]+(?:\.\d{1,2})?)")
BOT_CHECK_MARKERS = (
    "pardon our interruption",
    "checking your browser",
    "verify you are a human",
    "captcha",
    "splashui/challenge",
)


def parse_ebay_uk_sold_html(html: str, max_items: int = 8) -> list[SoldCompItem]:
    """Parse completed & sold listing cards from an eBay UK search results HTML page."""
    lower_html = html.lower()
    if any(marker in lower_html for marker in BOT_CHECK_MARKERS):
        logger.info("eBay UK returned a bot/verification page; skipping direct HTML scrape.")
        return []

    soup = BeautifulSoup(html, "html.parser")
    results: list[SoldCompItem] = []

    for item in soup.select("li.s-item"):
        title_el = item.select_one(".s-item__title")
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        if not title or title.lower().startswith("shop on ebay"):
            continue

        price_el = item.select_one(".s-item__price")
        if not price_el:
            continue
        price_text = price_el.get_text(" ", strip=True)
        # Skip price ranges ("£20.00 to £45.00") because they aren't single sold comps
        if " to " in price_text.lower():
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

        sold_date = "Recent"
        caption_el = item.select_one(".s-item__caption--signal, .POSITIVE, .s-item__title--tagblock")
        if caption_el:
            sold_date = caption_el.get_text(" ", strip=True).replace("Sold", "").strip() or "Recent"

        cond_el = item.select_one(".SECONDARY_INFO")
        condition = cond_el.get_text(" ", strip=True) if cond_el else "Unknown"

        link_el = item.select_one("a.s-item__link")
        raw_url = str(link_el.get("href", "")) if link_el else ""
        url = raw_url.split("?")[0] if "/itm/" in raw_url else raw_url

        results.append(
            SoldCompItem(
                marketplace="eBay UK",
                sold_date=sold_date[:90],
                condition=condition[:60],
                price_gbp=round(price_gbp, 2),
                title=title[:280],
                url=url,
            )
        )
        if len(results) >= max_items:
            break

    return results


async def fetch_ebay_uk_sold_comps(
    query: str,
    *,
    max_items: int = 8,
    http_client: httpx.AsyncClient | None = None,
) -> list[SoldCompItem]:
    """Fetch recent eBay UK Completed & Sold listings. Returns [] fast on errors or bot checks."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return []

    params = {
        "_nkw": cleaned_query,
        "LH_Complete": "1",
        "LH_Sold": "1",
        "_sop": "13",  # End Date: recent first
        "LH_PrefLoc": "1",  # UK only
    }
    url = f"{EBAY_UK_SEARCH_URL}?{urlencode(params)}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-GB,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=4.0, follow_redirects=True)
    try:
        response = await client.get(url, headers=headers)
        if response.status_code != 200:
            logger.info("eBay UK returned HTTP %d for query %r", response.status_code, cleaned_query)
            return []
        return parse_ebay_uk_sold_html(response.text, max_items=max_items)
    except httpx.HTTPError as exc:
        logger.warning("eBay UK lookup failed for %r: %s", cleaned_query, exc)
        return []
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

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-GB,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=4.0, follow_redirects=True)
    try:
        resp = await client.get(cleaned, headers=headers)
        if resp.status_code != 200:
            logger.debug("Dropped dead listing URL (HTTP %d): %s", resp.status_code, cleaned)
            return ""
        body_lower = resp.text[:25000].lower()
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

