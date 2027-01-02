"""Remember recent product titles/prices by product code (e.g. Amazon ASIN) for 48 hours.

When staff post a bare link in #flip-news-releases / #flip-updates / #online-flips
(e.g. "Request invite if you haven't already https://www.amazon.co.uk/dp/B0FH8BD6S6"),
this enriches the staff post with the title, price, and invite-only flag from the recent
monitor post carrying the same product number.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from app.schemas import IngestPayload
from app.services.channel_picker import plain_channel_name
from app.services.fast_price import read_plain_post
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import flatten_payload

TTL_SECONDS = 48 * 3600
MAX_ENTRIES = 2000

STAFF_CHANNELS = frozenset({
    "flip-news-releases",
    "flip-updates",
    "online-flips",
    "instore-flips",
    "active-flips",
})

_ASIN_URL_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/(B0[A-Z0-9]{8})(?:/|\?|$)", re.IGNORECASE)
_ASIN_TEXT_RE = re.compile(r"\bASIN[\s:*_-]*(B0[A-Z0-9]{8})\b", re.IGNORECASE)
_ARGOS_URL_RE = re.compile(r"argos\.co\.uk/product/(\d{6,8})(?:/|\?|$)", re.IGNORECASE)
_SMYTHS_URL_RE = re.compile(r"smythstoys\.com/.*/p/(\d{5,8})(?:/|\?|$)", re.IGNORECASE)
_INVITE_WORD_RE = re.compile(r"\b(?:invite[\s-]?only|by\s+invit(?:e|ation)|request\s+(?:an?\s+)?invite)\b", re.IGNORECASE)


def is_staff_channel(channel_name: str) -> bool:
    return plain_channel_name(channel_name or "") in STAFF_CHANNELS


def extract_product_codes(text: str, urls: list[str] | None = None) -> list[str]:
    """Return normalised product identifiers (e.g. 'asin:B0FH8BD6S6') from text and URLs."""
    codes: list[str] = []
    seen: set[str] = set()
    for u in urls or []:
        if m := _ASIN_URL_RE.search(u or ""):
            c = f"asin:{m.group(1).upper()}"
            if c not in seen:
                seen.add(c)
                codes.append(c)
        if m := _ARGOS_URL_RE.search(u or ""):
            c = f"argos:{m.group(1)}"
            if c not in seen:
                seen.add(c)
                codes.append(c)
        if m := _SMYTHS_URL_RE.search(u or ""):
            c = f"smyths:{m.group(1)}"
            if c not in seen:
                seen.add(c)
                codes.append(c)
    for rx, prefix in ((_ASIN_TEXT_RE, "asin:"), (_ASIN_URL_RE, "asin:")):
        for m in rx.finditer(text or ""):
            c = f"{prefix}{m.group(1).upper()}"
            if c not in seen:
                seen.add(c)
                codes.append(c)
    return codes


@dataclass
class RecentProduct:
    title: str
    price_gbp: float | None
    invite_only: bool
    url: str
    seen_at: float


class RecentProducts:
    """In-memory 48-hour cache mapping product numbers (ASIN/SKU) to recent post details."""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._items: dict[str, RecentProduct] = {}

    def _prune(self, now: float) -> None:
        if len(self._items) <= MAX_ENTRIES:
            return
        cutoff = now - TTL_SECONDS
        self._items = {k: v for k, v in self._items.items() if v.seen_at >= cutoff}
        if len(self._items) > MAX_ENTRIES:
            for k in sorted(self._items, key=lambda key: self._items[key].seen_at)[: len(self._items) - MAX_ENTRIES]:
                self._items.pop(k, None)

    def remember_payload(self, payload: IngestPayload) -> None:
        text, urls = flatten_payload(payload)
        codes = extract_product_codes(text, urls)
        if not codes:
            return
        post = read_monitor_post(text, urls)
        if post is None or not post.title:
            post = read_plain_post(text, urls)
        if post is None or not post.title or len(post.title.strip()) < 4:
            return
        now = self._clock()
        invite = bool(_INVITE_WORD_RE.search(text))
        entry = RecentProduct(
            title=post.title.strip()[:240],
            price_gbp=post.price if post.price and post.price > 0 else None,
            invite_only=invite,
            url=post.product_url or (urls[0] if urls else ""),
            seen_at=now,
        )
        for code in codes:
            prev = self._items.get(code)
            # Keep an existing price/invite flag if the newer post lacks it
            if prev is not None and now - prev.seen_at <= TTL_SECONDS:
                if entry.price_gbp is None and prev.price_gbp is not None:
                    entry.price_gbp = prev.price_gbp
                if not entry.invite_only and prev.invite_only:
                    entry.invite_only = True
            self._items[code] = entry
        self._prune(now)

    def lookup(self, codes: list[str]) -> RecentProduct | None:
        now = self._clock()
        for code in codes:
            entry = self._items.get(code)
            if entry is not None and now - entry.seen_at <= TTL_SECONDS:
                return entry
        return None

    def enrich_staff_payload(self, payload: IngestPayload) -> tuple[IngestPayload, bool]:
        """If a staff channel posts a bare link matching a recent product code, inject its title/price."""
        if not is_staff_channel(payload.channel_name):
            return payload, False
        text, urls = flatten_payload(payload)
        codes = extract_product_codes(text, urls)
        if not codes:
            return payload, False
        match = self.lookup(codes)
        if match is None:
            return payload, False
        post = read_monitor_post(text, urls) or read_plain_post(text, urls)
        has_price = bool(post and post.price and post.price > 0)
        has_title = bool(post and post.title and match.title.lower()[:12] in post.title.lower())
        if has_price and has_title:
            return payload, False
        invite = match.invite_only or bool(_INVITE_WORD_RE.search(text))
        parts = [f"Title: {match.title}"]
        if match.price_gbp is not None:
            parts.append(f"Price: £{match.price_gbp:.2f}")
        if invite:
            parts.append("Invite Only")
        header = "\n".join(parts)
        merged_content = f"{header}\n{payload.content or ''}".strip()
        return payload.model_copy(update={"content": merged_content}), True
