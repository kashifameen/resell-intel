"""eBay's official Browse API: current Buy It Now asking prices in the UK (not sales).

Free with an eBay developer account (EBAY_CLIENT_ID / EBAY_CLIENT_SECRET in .env); off until both are set.
Used only as a fallback for the free screen when eBay's sold results can't be read: the lower end of what UK
sellers are asking right now is a cautious stand-in for what an item would sell for. Never shown as a sale.
"""

from __future__ import annotations

import base64
import logging
import time

import httpx

from app.config import Settings

logger = logging.getLogger("resell-intel.ebay-browse")

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
SCOPE = "https://api.ebay.com/oauth/api_scope"
ASK_CACHE_TTL = 12 * 3600


class EbayBrowse:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = http_client
        self._token = ""
        self._token_expires = 0.0
        self._cache: dict[str, tuple[float, list[float]]] = {}
        self.stats: dict[str, int] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.settings.ebay_client_id and self.settings.ebay_client_secret)

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)
        return self._client

    async def _get_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires - 60:
            return self._token
        basic = base64.b64encode(f"{self.settings.ebay_client_id}:{self.settings.ebay_client_secret}".encode()).decode()
        client = await self._http()
        resp = await client.post(
            TOKEN_URL,
            headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials", "scope": SCOPE},
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = str(data.get("access_token") or "")
        self._token_expires = time.monotonic() + float(data.get("expires_in") or 7200)
        return self._token

    async def asking_prices(self, query: str, *, limit: int = 20) -> list[float]:
        """Total prices (item + postage) of UK Buy It Now listings for query, cheapest first. [] if unavailable."""
        query = " ".join((query or "").split())
        if not self.enabled or not query:
            return []
        key = query.lower()
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ASK_CACHE_TTL:
            self._count("cache_hit")
            return list(hit[1])
        try:
            token = await self._get_token()
            client = await self._http()
            resp = await client.get(
                SEARCH_URL,
                params={
                    "q": query[:100],
                    "limit": str(max(1, min(limit, 50))),
                    "filter": "buyingOptions:{FIXED_PRICE},itemLocationCountry:GB,priceCurrency:GBP",
                },
                headers={"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_GB"},
            )
            if resp.status_code == 401:
                self._token = ""  # expired early: fetch a new one next time
            resp.raise_for_status()
            items = resp.json().get("itemSummaries") or []
        except Exception as exc:  # never lose a lead over the fallback
            self._count("failed")
            logger.info("eBay Browse API lookup failed for %r: %s", query, exc)
            return []
        prices: list[float] = []
        for item in items:
            try:
                price = float((item.get("price") or {}).get("value") or 0)
                ship = 0.0
                for opt in item.get("shippingOptions") or []:
                    ship = float((opt.get("shippingCost") or {}).get("value") or 0)
                    break
            except (TypeError, ValueError):
                continue
            if price > 0:
                prices.append(round(price + ship, 2))
        prices.sort()
        self._cache[key] = (time.time(), prices)
        self._count("ok")
        return prices


def cautious_resale(asks: list[float]) -> float | None:
    """Lower quartile of current asks: what a quick sale would likely fetch. None with fewer than 3 asks."""
    asks = sorted(p for p in asks if p > 0)
    if len(asks) < 3:
        return None
    return asks[max(0, (len(asks) - 1) // 4)]
