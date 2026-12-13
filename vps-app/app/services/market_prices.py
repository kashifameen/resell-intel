"""Free reference prices from specialist markets, for when eBay's sold results can't price a lead.

- LEGO sets: BrickLink price guide, real sales from the last 6 months (official API, free BrickLink account:
  BRICKLINK_CONSUMER_KEY / _CONSUMER_SECRET / _TOKEN / _TOKEN_SECRET in .env; off until all four are set).
- Pokémon singles: TCGdex (free, no key), Cardmarket's 30-day average (EUR, converted at EUR_TO_GBP).

Both are matched strictly (a LEGO set number; a card number with its set size, e.g. "125/197") so a wrong match is
unlikely; anything else returns None and the lead carries on as before.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from app.config import Settings

logger = logging.getLogger("resell-intel.market-prices")

TCGDEX_API = "https://api.tcgdex.net/v2/en"
BRICKLINK_API = "https://api.bricklink.com/api/store/v1"
CACHE_TTL = 12 * 3600
SETS_TTL = 24 * 3600

_CARD_NO_RE = re.compile(r"(?<![\d/])(\d{1,3})\s*/\s*(\d{2,3})(?![\d/])")
_GRADED_RE = re.compile(r"\b(?:psa|bgs|cgc|ace|sgc|beckett)\s*\d|\bgraded\b|\bslab(?:bed)?\b", re.IGNORECASE)
_LEGO_RE = re.compile(r"\blego\b", re.IGNORECASE)
_SET_NO_RE = re.compile(r"(?<![\d.,£$€/])(\d{4,6})(?:-(\d))?(?![\d.,%/])")
_USED_RE = re.compile(r"\b(?:used|unsealed|opened|built|pre-?owned|no box)\b", re.IGNORECASE)
_HOLO_RE = re.compile(r"\bholo\b", re.IGNORECASE)


@dataclass
class RefPrice:
    price_gbp: float
    source: str  # "bricklink" | "tcgdex"
    note: str
    url: str = ""


def _enc(value: str) -> str:
    return quote(str(value), safe="~-._")


def oauth1_header(method: str, url: str, params: dict[str, str], *, consumer_key: str, consumer_secret: str,
                  token: str, token_secret: str, nonce: str | None = None, timestamp: str | None = None) -> str:
    """OAuth 1.0a HMAC-SHA1 Authorization header (what BrickLink's API expects)."""
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or secrets.token_hex(8),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    pairs = sorted((_enc(k), _enc(v)) for k, v in {**params, **oauth}.items())
    base = "&".join([method.upper(), _enc(url), _enc("&".join(f"{k}={v}" for k, v in pairs))])
    key = f"{_enc(consumer_secret)}&{_enc(token_secret)}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))


def lego_set_number(text: str) -> str | None:
    """'75192' style set number from a LEGO post, or None (prices and years are skipped)."""
    if not _LEGO_RE.search(text or ""):
        return None
    for m in _SET_NO_RE.finditer(text):
        number = m.group(1)
        if len(number) == 4 and number.startswith(("19", "20")):
            continue  # a year, not a set
        return f"{number}-{m.group(2) or '1'}"
    return None


def card_number(text: str) -> tuple[str, int] | None:
    """('125', 197) from '125/197' on an ungraded card post, or None."""
    if _GRADED_RE.search(text or "") or _LEGO_RE.search(text or ""):
        return None  # graded cards sell at their own prices; LEGO posts aren't cards
    m = _CARD_NO_RE.search(text or "")
    if not m or int(m.group(1)) == 0:
        return None
    return m.group(1), int(m.group(2))


class MarketPrices:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = http_client
        self._cache: dict[str, tuple[float, RefPrice | None]] = {}
        self._sets: tuple[float, dict[int, list[str]]] | None = None
        self._cards: dict[str, tuple[float, dict | None]] = {}
        self._sem = asyncio.Semaphore(4)
        self.stats: dict[str, int] = {}

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    @property
    def bricklink_enabled(self) -> bool:
        s = self.settings
        return bool(s.bricklink_consumer_key and s.bricklink_consumer_secret and s.bricklink_token and s.bricklink_token_secret)

    @property
    def enabled(self) -> bool:
        return self.bricklink_enabled or self.settings.tcgdex_enabled

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)
        return self._client

    def _cached(self, key: str) -> tuple[bool, RefPrice | None]:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            self._count("cache_hit")
            return True, hit[1]
        return False, None

    async def reference(self, text: str) -> RefPrice | None:
        """A specialist-market price for this post, or None when it isn't a LEGO set / Pokémon card we can match."""
        try:
            set_no = lego_set_number(text)
            if set_no and self.bricklink_enabled:
                return await self.bricklink(set_no, used=bool(_USED_RE.search(text)))
            card = card_number(text)
            if card and self.settings.tcgdex_enabled:
                return await self.tcgdex(text, *card)
        except Exception as exc:  # a reference price is a bonus: never lose the lead over it
            self._count("failed")
            logger.info("Reference price lookup failed: %s", exc)
        return None

    # ---- BrickLink -----------------------------------------------------------------------------------------
    async def _bricklink_guide(self, set_no: str, used: bool, area: dict[str, str]) -> dict:
        url = f"{BRICKLINK_API}/items/SET/{set_no}/price"
        params = {"guide_type": "sold", "new_or_used": "U" if used else "N", "currency_code": "GBP", **area}
        s = self.settings
        header = oauth1_header("GET", url, params, consumer_key=s.bricklink_consumer_key,
                               consumer_secret=s.bricklink_consumer_secret, token=s.bricklink_token,
                               token_secret=s.bricklink_token_secret)
        client = await self._http()
        async with self._sem:
            resp = await client.get(url, params=params, headers={"Authorization": header})
        body = resp.json()
        meta = body.get("meta") or {}
        if resp.status_code != 200 or int(meta.get("code") or 200) != 200:
            raise RuntimeError(f"BrickLink {meta.get('code') or resp.status_code}: {meta.get('message', '')}")
        return body.get("data") or {}

    async def bricklink(self, set_no: str, *, used: bool = False) -> RefPrice | None:
        key = f"bl:{set_no}:{'U' if used else 'N'}"
        hit, value = self._cached(key)
        if hit:
            return value
        result = None
        for area in ({"country_code": "UK"}, {"region": "europe"}):
            data = await self._bricklink_guide(set_no, used, area)
            sold = int(data.get("unit_quantity") or 0)
            price = float(data.get("qty_avg_price") or data.get("avg_price") or 0)
            if sold >= 3 and price > 0:
                where = "UK" if "country_code" in area else "Europe"
                result = RefPrice(
                    price_gbp=round(price, 2), source="bricklink",
                    note=f"BrickLink: {sold} {'used' if used else 'new'} sales in {where}, last 6 months (avg, ex postage)",
                    url=f"https://www.bricklink.com/v2/catalog/catalogitem.page?S={set_no}#T=P",
                )
                break
        self._cache[key] = (time.time(), result)
        self._count("bricklink_ok" if result else "bricklink_no_sales")
        return result

    # ---- TCGdex --------------------------------------------------------------------------------------------
    async def _sets_by_size(self) -> dict[int, list[str]]:
        if self._sets and time.time() - self._sets[0] < SETS_TTL:
            return self._sets[1]
        client = await self._http()
        resp = await client.get(f"{TCGDEX_API}/sets")
        resp.raise_for_status()
        by_size: dict[int, list[str]] = {}
        for s in resp.json() or []:
            official = int((s.get("cardCount") or {}).get("official") or 0)
            if official and s.get("id"):
                by_size.setdefault(official, []).append(str(s["id"]))
        self._sets = (time.time(), by_size)
        return by_size

    async def _card(self, card_id: str) -> dict | None:
        hit = self._cards.get(card_id)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        client = await self._http()
        async with self._sem:
            resp = await client.get(f"{TCGDEX_API}/cards/{card_id}")
        card = resp.json() if resp.status_code == 200 else None
        if len(self._cards) > 20000:
            self._cards.clear()
        self._cards[card_id] = (time.time(), card)
        return card

    async def tcgdex(self, text: str, number: str, set_size: int) -> RefPrice | None:
        words = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ]{3,}", text or "")}
        key = f"tcg:{number}/{set_size}:{'holo' if _HOLO_RE.search(text) else ''}:{','.join(sorted(words))[:200]}"
        hit, value = self._cached(key)
        if hit:
            return value
        result = None
        for set_id in (await self._sets_by_size()).get(set_size, [])[:6]:
            for local_id in dict.fromkeys((str(int(number)), number.zfill(3))):
                card = await self._card(f"{set_id}-{local_id}")
                if card is None:
                    continue
                name_words = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ]{3,}", card.get("name") or "")} - {"the"}
                if not name_words or not (name_words & words):
                    break  # number matched but it's a different card: wrong set
                result = self._card_price(card, holo=bool(_HOLO_RE.search(text)))
                break
            if result:
                break
        if len(self._cache) > 20000:
            self._cache.clear()
        self._cache[key] = (time.time(), result)
        self._count("tcgdex_ok" if result else "tcgdex_no_match")
        return result

    def _card_price(self, card: dict, *, holo: bool) -> RefPrice | None:
        cm = ((card.get("pricing") or {}).get("cardmarket")) or {}
        fields = ("avg30-holo", "trend-holo", "avg-holo") if holo else ()
        fields += ("avg30", "trend", "avg")
        eur = next((float(cm[f]) for f in fields if isinstance(cm.get(f), (int, float)) and cm[f] > 0), None)
        if not eur:
            return None
        gbp = round(eur * self.settings.eur_to_gbp, 2)
        set_name = (card.get("set") or {}).get("name") or ""
        return RefPrice(
            price_gbp=gbp, source="tcgdex",
            note=f"Cardmarket 30-day average for {card.get('name')} {card.get('localId')} ({set_name}): "
                 f"€{eur:.2f} ≈ £{gbp:.2f}, raw/ungraded",
        )
