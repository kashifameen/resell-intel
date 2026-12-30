"""Deterministic 'Never-Drop' Fast-Pass safety net & Daily Near-Miss Log.

Ensures high-signal UK retail arbitrage posts (retiring/popular LEGO set numbers at >=30% off,
Black Library / Warhammer limited editions, capped/numbered vinyl, special-edition books,
Pop Mart cases, Jellycat exclusives, >45% branded clearance, or Watchlist matches) are NEVER
silently binned by an LLM pre-ranker misjudgement.

Strictly preserves all feed guardrails: brand-new/sealed UK retail only (never fast-passes
second-hand, Vinted, single trading cards, footwear, or event tickets).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.models import BlockedPost, ServerPost
from app.services.lego import number_in as lego_set_number
from app.services.makes import is_wanted as known_make
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import is_second_hand, is_single_card

BORDERLINE_REASONS = (
    "searches_kept_for_winners",
    "searches_kept_for_better_posts",
    "search_cap_reached",
    "below_bar_channel",
    "lane_no_edge",
    "no_margin_at_rrp",
)

_TICKET_RE = re.compile(r"\b(?:tickets?|concert|festival|gig|presale|arena\s+tour|vip\s+pass)\b", re.IGNORECASE)
_FOOTWEAR_RE = re.compile(
    r"\b(?:trainers?|sneakers?|footwear|shoes?|boots?|slides?|clogs?|sandals?|loafers?|air\s+jordan|dunk\s+low|dunk\s+high|yeezy|air\s+max|air\s+force\s+1|new\s+balance\s+\d{3,4})\b",
    re.IGNORECASE,
)
_BLACK_LIBRARY_RE = re.compile(
    r"\b(?:black\s+library|warhammer)\b.*\b(?:limited|special|collector'?s?|made\s+to\s+order|mega\s+edition|signed)\b|"
    r"\b(?:limited|special|collector'?s?)\s+edition\b.*\b(?:black\s+library|warhammer|horus\s+heresy)\b",
    re.IGNORECASE,
)
_VINYL_RE = re.compile(r"\b(?:vinyl|\d*lp|7\s*inch|12\s*inch|picture\s+disc|zoetrope)\b", re.IGNORECASE)
_VINYL_CAPPED_RE = re.compile(
    r"\b(?:numbered|limited\s+to\s+\d+|signed|blood\s+records|bad\s+world|rsd|record\s+store\s+day|exclusive\s+pressing)\b|/\s*\d{2,4}\b",
    re.IGNORECASE,
)
_BOOK_SHOP_RE = re.compile(
    r"\b(?:waterstones|goldsboro|folio\s+society|illumicrate|fairyloot|broken\s+binding|subterranean\s+press)\b",
    re.IGNORECASE,
)
_BOOK_SPEC_RE = re.compile(
    r"\b(?:signed|numbered|special\s+edition|collector'?s?\s+edition|sprayed\s+edges?|limited\s+edition|first\s+edition)\b",
    re.IGNORECASE,
)
_POPMART_CASE_RE = re.compile(
    r"\b(?:pop\s*mart|labubu|skullpanda)\b.*\b(?:whole\s+set|full\s+case|sealed\s+case|case\s+of|box\s+of\s+\d+|mega\s+\d+%|exclusive|limited)\b|"
    r"\b(?:whole\s+set|sealed\s+case)\b.*\b(?:pop\s*mart|labubu|skullpanda)\b",
    re.IGNORECASE,
)
_JELLYCAT_EXCL_RE = re.compile(
    r"\bjellycat\b.*\b(?:exclusive|retired|limited|selfridges|harrods|liberty|london\s+exclusive|fish\s*&\s*chips|diner)\b|"
    r"\b(?:exclusive|retired|limited)\b.*\bjellycat\b",
    re.IGNORECASE,
)
_WAS_NOW_RE = re.compile(
    r"(?:was|rrp|retail)\s*[:=\-]?\s*£\s*(\d+(?:\.\d{1,2})?).*?(?:now|price|deal|only)\s*[:=\-]?\s*£\s*(\d+(?:\.\d{1,2})?)",
    re.IGNORECASE | re.DOTALL,
)
_NOW_WAS_RE = re.compile(
    r"£\s*(\d+(?:\.\d{1,2})?)\s*(?:\(|\[|\b)?\s*(?:was|rrp)\s*[:=\-]?\s*£\s*(\d+(?:\.\d{1,2})?)",
    re.IGNORECASE,
)


def parse_discount_pct(text: str, buy_price: float | None = None, was_price: float | None = None) -> float:
    """Compute percentage discount off RRP/was price if both prices are known or parseable."""
    if buy_price and was_price and was_price > buy_price > 0:
        return round((1.0 - buy_price / was_price) * 100.0, 1)
    blob = text or ""
    for pat, swap in ((_WAS_NOW_RE, False), (_NOW_WAS_RE, True)):
        if m := pat.search(blob):
            a, b = float(m.group(1)), float(m.group(2))
            was_p, now_p = (b, a) if swap else (a, b)
            if was_p > now_p > 0:
                return round((1.0 - now_p / was_p) * 100.0, 1)
    return 0.0


def _violates_guardrails(title: str, text: str, url: str) -> bool:
    """Hard guardrail check: never fast-pass second-hand, Vinted, single cards, footwear, or tickets."""
    combined = f"{title} {text}".strip()
    if is_second_hand(combined, [url] if url else []):
        return True
    if is_single_card(combined):
        return True
    if _TICKET_RE.search(combined) or _FOOTWEAR_RE.search(combined):
        return True
    return False


def fast_pass_reason(
    title: str,
    *,
    text: str = "",
    url: str = "",
    buy_price: float | None = None,
    was_price: float | None = None,
    watchlist_match: bool = False,
    retiring_lego_sets: set[str] | None = None,
) -> str:
    """Return a non-empty reason if this post MUST bypass LLM pre-ranker rejection, else ''."""
    t = (title or "").strip()
    if not t or _violates_guardrails(t, text, url):
        return ""
    if watchlist_match:
        return "Watchlist match"

    combined = f"{t} {text}".strip()
    disc = parse_discount_pct(combined, buy_price=buy_price, was_price=was_price)

    # 1. LEGO set number at >=30% off RRP (or retiring LEGO set at >=30% off)
    if "lego" in t.lower():
        set_num = lego_set_number(t)
        if set_num and disc >= 30.0:
            if retiring_lego_sets and set_num in retiring_lego_sets:
                return f"Retiring LEGO {set_num} at {disc:.0f}% off"
            return f"LEGO {set_num} at {disc:.0f}% off"

    # 2. Black Library / Warhammer Limited / Special Edition
    if _BLACK_LIBRARY_RE.search(combined):
        return "Black Library / Warhammer limited edition"

    # 3. Capped / numbered / signed vinyl
    if _VINYL_RE.search(t) and _VINYL_CAPPED_RE.search(combined):
        return "Numbered / limited vinyl"

    # 4. Special-edition / signed / numbered books
    if _BOOK_SHOP_RE.search(combined) and _BOOK_SPEC_RE.search(combined):
        return "Special-edition book"

    # 5. Pop Mart sealed cases / Labubu / Jellycat exclusives
    if _POPMART_CASE_RE.search(combined):
        return "Pop Mart sealed case / exclusive"
    if _JELLYCAT_EXCL_RE.search(combined):
        return "Jellycat exclusive / retired"

    # 6. >45% branded clearance on known UK makes
    if disc >= 45.0 and known_make(t):
        return f"Branded clearance ({disc:.0f}% off)"

    return ""


def borderline_skipped(session_factory, *, day: str = "", limit: int = 15) -> list[dict[str, Any]]:
    """Top borderline held-back / pre-ranker-skipped posts for a UTC day (default today)."""
    target_day = (day or "").strip()[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    items: list[dict[str, Any]] = []
    with session_factory() as db:
        rows = db.execute(
            select(BlockedPost)
            .where(BlockedPost.day == target_day, BlockedPost.reason.in_(BORDERLINE_REASONS))
            .order_by(BlockedPost.last_at.desc())
            .limit(200)
        ).scalars().all()
        for r in rows:
            if _violates_guardrails(r.title or "", r.text or "", ""):
                continue
            post = read_monitor_post(r.text or "")
            buy_p = post.price if post else None
            was_p = post.was_price if post else None
            url = post.product_url if post else ""
            disc = parse_discount_pct(r.text or "", buy_price=buy_p, was_price=was_p)
            fp = fast_pass_reason(r.title or "", text=r.text or "", url=url, buy_price=buy_p, was_price=was_p)
            score = (100 if fp else 0) + int(disc) + (15 if r.reason in ("searches_kept_for_winners", "search_cap_reached") else 0)
            items.append({
                "source": "blocked",
                "id": r.id,
                "title": r.title or "(untitled)",
                "channel": r.channel,
                "reason": r.reason,
                "why": r.why,
                "buy_price_gbp": buy_p,
                "discount_pct": disc if disc > 0 else None,
                "fast_pass": fp,
                "url": url,
                "at": r.last_at.isoformat(timespec="minutes"),
                "rank_score": score,
            })

        # Also include low-scored second-server pre-ranker items from that UTC day only
        from datetime import timedelta

        try:
            day_start = datetime.strptime(target_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        sp_rows = db.execute(
            select(ServerPost)
            .where(
                ServerPost.ai_score.is_not(None),
                ServerPost.ai_score <= 5,
                ServerPost.sampled_at.is_(None),
                ServerPost.first_at >= day_start,
                ServerPost.first_at < day_end,
            )
            .order_by(ServerPost.ai_score.desc(), ServerPost.first_at.desc())
            .limit(30)
        ).scalars().all()
        for sp in sp_rows:
            if _violates_guardrails(sp.title or "", "", ""):
                continue
            fp = fast_pass_reason(sp.title or "", buy_price=sp.price_gbp)
            items.append({
                "source": "preranker",
                "id": sp.id,
                "title": sp.title or "(untitled)",
                "channel": sp.shop or "second-server",
                "reason": f"ai_score_{sp.ai_score}",
                "why": sp.ai_note or "",
                "buy_price_gbp": sp.price_gbp,
                "discount_pct": None,
                "fast_pass": fp,
                "url": "",
                "at": sp.first_at.isoformat(timespec="minutes"),
                "rank_score": (100 if fp else 0) + (sp.ai_score or 0) * 10,
            })

    items.sort(key=lambda x: (x["rank_score"], x["at"]), reverse=True)
    return items[:limit]
