"""Free watch on channels that haven't earned AI time: price from the post + eBay sold results, no Gemini.

Channels whose recent deals never reached the profit bar (and posts held back while the hour's AI budget is
kept for proven channels) are not ignored. Each post is screened for free:
  1. the buy price and a search phrase are read from the post with plain text rules;
  2. eBay UK sold listings are fetched (free, via the home connection when the forwarder is polling);
  3. if selling at the median of those sales would clear the profit bar, the post goes to the full AI analysis.
A hit that the AI confirms makes the channel "proven" again, so it is watched normally from then on.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter, deque
from typing import TYPE_CHECKING

from app.config import Settings
from app.schemas import NormalizedLead
from app.services.ebay_browse import cautious_resale
from app.services.ebay_uk import fetch_ebay_uk_sold_comps_checked
from app.services.normalizer import PRICE_REGEX, URL_REGEX

if TYPE_CHECKING:  # pragma: no cover
    from app.services.worker import DealWorkerPool

logger = logging.getLogger("resell-intel.free_screen")

_TITLE_LINE_RE = re.compile(r"^[^\S\n]*title\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_NOISE_RE = re.compile(
    r"<(?:@[!&]?|#|a?:\w+:)\d+>|@everyone|@here|\[embed \d+\]|\b(?:restock(?:ed)?|live|now|in\s+stock|deal|price|only|"
    r"was|rrp|at|for|from|new|hot|cheap|bargain|sale|clearance|off|link|buy|grab|quick|alert|ping)\b",
    re.IGNORECASE,
)
_FIELD_PREFIX_RE = re.compile(r"^\s*(?:author|url|footer|description|stock|sizes?|retailer|store|site)\s*:.*$", re.IGNORECASE | re.MULTILINE)


_LABELLED_PRICE_RE = re.compile(
    r"\b(?:our\s+price|sale\s+price|price|now|sale|cost|only|reduced\s+to|deal)\b\s*[:=\-]?\s*(\d{1,5}(?:[.,]\d{1,2})?)\b",
    re.IGNORECASE,
)
_BARE_DECIMAL_RE = re.compile(r"(?<![\d.,])(\d{1,5}\.\d{2})(?![\d%])")
_NOT_BUY_PRICE_RE = re.compile(r"\b(?:was|rrp|retail|msrp|resell|resale|sold|ebay)\b\s*[:=\-]?\s*£?\s*$", re.IGNORECASE)


def _to_float(text: str) -> float | None:
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if value > 0 else None


def parse_price(text: str) -> float | None:
    """The buy price, read the same ways ingest accepts one: £45 / 45 GBP, "Price: 45.00", "now 499.99", "45.99"."""
    text = text or ""
    for m in PRICE_REGEX.finditer(text):
        if _NOT_BUY_PRICE_RE.search(text[max(0, m.start() - 16):m.start()]):
            continue  # "RRP £60" / "was £80" is not what you pay
        digits = re.search(r"\d+(?:[.,]\d{1,2})?", m.group(0))
        value = _to_float(digits.group(0)) if digits else None
        if value:
            return value
    m = _LABELLED_PRICE_RE.search(text)
    if m and not text[m.end():m.end() + 3].lstrip().startswith("%"):
        value = _to_float(m.group(1))
        if value:
            return value
    for m in _BARE_DECIMAL_RE.finditer(text):
        if _NOT_BUY_PRICE_RE.search(text[max(0, m.start() - 16):m.start()]):
            continue
        value = _to_float(m.group(1))
        if value:
            return value
    return None


def search_phrase(text: str, max_words: int = 9) -> str:
    """A short eBay search from the post's title (embed "Title:" line, else the first meaningful line)."""
    from app.services.monitor_embed import read_monitor_post

    post = read_monitor_post(text or "")
    if post and post.ebay_query:  # the monitor already built a good eBay search
        return " ".join(re.findall(r"[A-Za-z0-9][A-Za-z0-9'&+-]*", post.ebay_query)[:max_words])
    m = _TITLE_LINE_RE.search(text or "")
    if m:
        line = m.group(1)
    else:
        body = _FIELD_PREFIX_RE.sub(" ", URL_REGEX.sub(" ", text or ""))
        line = next((ln for ln in body.splitlines() if re.search(r"[a-zA-Z]{3,}", ln)), "")
    line = _BARE_DECIMAL_RE.sub(" ", PRICE_REGEX.sub(" ", URL_REGEX.sub(" ", line)))
    line = _NOISE_RE.sub(" ", line)
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'&+-]*", line)
    return " ".join(words[:max_words])


def potential_profit(buy: float, sold_prices: list[float], *, fee_pct: float, shipping: float) -> float:
    from app.services.price_basis import realistic_price

    value, _ = realistic_price(sold_prices)
    if value <= 0 or buy <= 0:
        return 0.0
    return value - value * fee_pct / 100 - shipping - buy


class FreeScreener:
    def __init__(self, settings: Settings, worker_pool: "DealWorkerPool", runtime_getter) -> None:
        self.settings = settings
        self.worker_pool = worker_pool
        self.runtime_getter = runtime_getter  # -> AppSettings snapshot (fees, profit bar)
        self.stats: Counter = Counter()
        self._times: deque[float] = deque()
        self._sem = asyncio.Semaphore(2)  # polite to eBay / the home connection
        self._tasks: set[asyncio.Task] = set()
        self.backlog = None  # ClaudeBacklog: while Gemini is paused, promising posts wait there for Claude
        self._ebay_recent: deque[bool] = deque(maxlen=5)  # did the last few eBay lookups get a real page?
        self._ebay_last_try = 0.0
        self.browse = None  # EbayBrowse: official API asking prices when sold results can't be read
        self.market = None  # MarketPrices: BrickLink (LEGO) / TCGdex (Pokémon singles) reference prices

    def ebay_down(self) -> bool:
        """The last 5 lookups all failed (blocked/error page): skip eBay, re-try it every 5 minutes."""
        down = len(self._ebay_recent) == self._ebay_recent.maxlen and not any(self._ebay_recent)
        return down and time.monotonic() - self._ebay_last_try < 300

    def _paused_backlog(self):
        backlog = self.backlog
        return backlog if backlog is not None and backlog.ai_paused() else None

    def _under_cap(self) -> bool:
        cutoff = time.monotonic() - 3600
        while self._times and self._times[0] < cutoff:
            self._times.popleft()
        return len(self._times) < max(self.settings.free_screen_per_hour, 0)

    def submit(self, lead: NormalizedLead) -> bool:
        """Screen in the background; False if this hour's free eBay lookups are used up."""
        buy, query = parse_price(lead.unified_text), search_phrase(lead.unified_text)
        if not buy or len(query) < 6:
            # no price/product to look up: don't spend an eBay lookup slot on it
            self.stats["unreadable_no_price" if not buy else "unreadable_no_title"] += 1
            return False
        if buy < self.settings.free_screen_min_buy_gbp:
            self.stats["too_cheap_to_check"] += 1
            return False
        backlog = self._paused_backlog()
        if backlog is not None and self.ebay_down():
            if not (self._browse_on() or self._market_on()):
                # eBay is blocking us: Claude does its own sold-price research, so keep the lead unscreened
                return self._keep_unscreened(backlog, lead, buy, query)
            self._spawn(self.screen(lead))  # no eBay lookup, so it doesn't use the hourly eBay allowance
            return True
        if not self._under_cap():
            self.stats["skipped_hourly_cap"] += 1
            return False
        self._times.append(time.monotonic())
        self._spawn(self.screen(lead))
        return True

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _market_on(self) -> bool:
        return self.market is not None and self.market.enabled

    def _browse_on(self) -> bool:
        return self.browse is not None and self.browse.enabled

    def _keep_unscreened(self, backlog, lead: NormalizedLead, buy: float, query: str) -> bool:
        if buy < self.settings.backlog_unscreened_min_buy_gbp:
            self.stats["unscreened_too_cheap"] += 1  # a £1 single won't make £30: don't spend Claude's time on it
            return False
        if backlog.offer(lead, buy_price=buy, query=query, est_profit=None):
            self.stats["kept_for_claude_unscreened"] += 1
            return True
        self.stats["backlog_full_or_duplicate"] += 1
        return False

    async def screen(self, lead: NormalizedLead) -> bool:
        """True (and queued for AI, or kept for Claude) when eBay sold prices suggest the post clears the profit bar."""
        buy = parse_price(lead.unified_text)
        query = search_phrase(lead.unified_text)
        if not buy or len(query) < 6:
            self.stats["unreadable_no_price" if not buy else "unreadable_no_title"] += 1
            return False
        prices: list[float] | None = None
        if not self.ebay_down():
            self._ebay_last_try = time.monotonic()
            try:
                async with self._sem:
                    comps, ok = await fetch_ebay_uk_sold_comps_checked(query, max_items=10)
            except Exception as exc:
                logger.debug("Free screen eBay lookup failed for %r: %s", query, exc)
                comps, ok = [], False
            self._ebay_recent.append(ok)
            if ok:
                prices = [c.price_gbp for c in comps if c.price_gbp > 0]
                if len(prices) < 2:
                    prices = None
                    self.stats["no_ebay_sales"] += 1
            else:
                self.stats["ebay_failed"] += 1
                ok = None
        else:
            ok = None
        backlog = self._paused_backlog()
        if prices is None and self._market_on():
            ref = await self.market.reference(lead.unified_text)  # LEGO sold prices / Cardmarket card averages
            if ref is not None:
                self.stats[f"priced_from_{ref.source}"] += 1
                prices = [ref.price_gbp]
        if prices is None and ok:
            return False  # eBay could be read and shows no market, and no specialist price either
        if prices is None:
            # sold results unreadable: fall back to the official API's current UK asking prices (cautious end)
            resale = cautious_resale(await self.browse.asking_prices(query)) if self._browse_on() else None
            if resale is None:
                if backlog is not None and backlog.taken(lead):
                    self.stats["priced_elsewhere"] += 1
                    return False
                return self._keep_unscreened(backlog, lead, buy, query) if backlog is not None else False
            self.stats["priced_from_asks"] += 1
            prices = [resale]
        from app.services.postage import with_postage

        if backlog is not None and backlog.taken(lead):
            self.stats["priced_elsewhere"] += 1  # a proven channel posted the same offer while this check ran
            return False
        runtime = with_postage(self.runtime_getter(), query, buy)
        profit = potential_profit(buy, prices, fee_pct=runtime.platform_fee_pct, shipping=runtime.default_shipping_gbp)
        if profit < runtime.min_net_profit_gbp:
            self.stats["below_bar"] += 1
            return False
        if backlog is not None:
            if backlog.offer(lead, buy_price=buy, query=query, est_profit=profit):
                self.stats["kept_for_claude"] += 1
                logger.info("Free screen: #%s %r looks like £%.0f profit, kept for Claude (AI paused)", lead.channel_name, query, profit)
                return True
            self.stats["backlog_full_or_duplicate"] += 1
            return False
        if self.worker_pool.enqueue_nowait(lead):
            self.stats["escalated_to_ai"] += 1
            self.worker_pool.channels.record(lead.channel_id, lead.channel_name, "queued")
            logger.info("Free screen: #%s %r looks like £%.0f profit, sending to AI", lead.channel_name, query, profit)
            return True
        return False

    def status(self) -> dict:
        self._under_cap()
        return {
            "last_hour": len(self._times), "per_hour_cap": self.settings.free_screen_per_hour,
            "ebay_down": self.ebay_down(), "browse_api": bool(self._browse_on()),
            "bricklink": bool(self.market is not None and self.market.bricklink_enabled),
            "tcgdex": bool(self.market is not None and self.settings.tcgdex_enabled),
            **({f"market_{k}": v for k, v in self.market.stats.items()} if self.market is not None else {}),
            **({f"browse_{k}": v for k, v in self.browse.stats.items()} if self.browse is not None else {}),
            **dict(self.stats),
        }
