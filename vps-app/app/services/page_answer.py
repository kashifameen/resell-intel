"""The last real answer of the page behind a deal's Buy link: the price read there, and whether it had the thing.

Many shops leave a check without an answer (HTTP 429, a time-out), and the link checker then writes that over what it knew. What the page
said last is kept here (``Deal.page_answer_json``), for a check without an answer says nothing: {"url", "price", "price_at", "gone", "seen_at"}.
``gone`` is what was wrong with it, "" when it was there; without ``seen_at`` nobody knows.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from app.models import Deal

NOW_ASKS = "price is now"  # the page has it, at another price than the deal's
NOT_CHECKED = "could not be checked for 2 days"
NOT_CONFIRMED = "older than 5 days, price not confirmed"
_PRICE_RE = re.compile(rf"^(?:{NOW_ASKS}|in stock at) £([\d,]+(?:\.\d+)?)")


def _with(kept: dict[str, Any], detail: str, when: datetime | None, gone: bool) -> dict[str, Any]:
    at = (when or datetime.now(timezone.utc)).isoformat()
    if m := _PRICE_RE.search(detail):
        return {**kept, "price": float(m[1].replace(",", "")), "price_at": at, "gone": "", "seen_at": at}
    if gone or detail == "in stock":
        return {**kept, "gone": (detail or "sold out") if gone else "", "seen_at": at}
    if kept.get("gone"):  # the page is there again, and says nothing about the stock
        return {k: v for k, v in kept.items() if k not in ("gone", "seen_at")}
    return kept


def read(deal: Deal) -> dict[str, Any]:
    """What the page said last; {} when it never answered."""
    try:
        kept = json.loads(deal.page_answer_json or "{}")
    except ValueError:
        kept = {}
    if kept and kept.get("url") == deal.buy_url:
        return kept
    # Checked before the app kept this: what the last check wrote down, if that was an answer
    empty, detail, dead = {"url": deal.buy_url}, deal.link_status_detail or "", (deal.link_status or "") in ("sold", "expired")
    if dead and detail not in (NOT_CHECKED, NOT_CONFIRMED):
        return _with(empty, detail, deal.link_dead_since if deal.link_unknown_streak else deal.link_checked_at or deal.link_dead_since or deal.ingested_at, True)
    if not dead and deal.link_checked_at and (detail == "in stock" or _PRICE_RE.search(detail)):
        return _with(empty, detail, deal.link_checked_at, False)
    return {}


def keep(deal: Deal) -> None:
    """Before anything is written over what the last check found."""
    deal.page_answer_json = json.dumps(read(deal))


def note(deal: Deal, detail: str, when: datetime, *, gone: bool = False) -> None:
    """The page has answered. ``gone``: it has none, or is no page any more, and that is believed."""
    deal.page_answer_json = json.dumps(_with({**read(deal), "url": deal.buy_url}, detail, when, gone))
