"""Raffles page: open UK raffles/ballots, valued from hype + asking prices (no sold prices exist yet)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.auth import get_current_user
from app.models import Raffle
from app.services.raffles import LONDON

router = APIRouter(tags=["raffles"])


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _safe_url(url: str) -> str:
    """Only http(s) links reach the page (no javascript: or data: from scraped posts)."""
    url = (url or "").strip()
    return url if url.lower().startswith(("https://", "http://")) else ""


def _closes_label(closes_at: datetime | None, now: datetime) -> str:
    if closes_at is None:
        return "Close time unknown"
    seconds = int((closes_at - now).total_seconds())
    if seconds <= 0:
        return "Closed"
    hours, rem = divmod(seconds, 3600)
    local = closes_at.astimezone(LONDON).strftime("%a %-d %b %H:%M")
    if hours >= 48:
        return f"Closes {local} ({hours // 24}d left)"
    if hours >= 1:
        return f"Closes {local} ({hours}h {rem // 60}m left)"
    return f"Closes {local} ({max(1, rem // 60)}m left)"


@router.get("/raffles", response_class=HTMLResponse)
async def raffles_page(request: Request):
    user = get_current_user(request)
    now = datetime.now(timezone.utc)
    with request.app.state.session_factory() as db:
        rows = db.execute(select(Raffle).where(Raffle.status == "open")).scalars().all()
        items = []
        for raffle in rows:
            closes = _aware(raffle.closes_at)
            if closes is not None and closes <= now:
                continue  # the scanner's close sweep will mark it closed
            items.append(
                {
                    "r": raffle,
                    "sources": [
                        {"title": str(src.get("title") or ""), "url": _safe_url(str(src.get("url") or ""))}
                        for src in raffle.sources[:3]
                        if isinstance(src, dict)
                    ],
                    "entry_url": _safe_url(raffle.entry_url),
                    "image_url": _safe_url(raffle.image_url),
                    "closes_label": _closes_label(closes, now),
                    "closing_soon": closes is not None and (closes - now).total_seconds() < 6 * 3600,
                }
            )
    # Best estimated profit first; unvalued ones after, soonest-closing first.
    far = datetime.max.replace(tzinfo=timezone.utc)
    items.sort(
        key=lambda i: (
            i["r"].est_profit_gbp is None,
            -(i["r"].est_profit_gbp or 0.0),
            _aware(i["r"].closes_at) or far,
        )
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="raffles.html",
        context={
            "items": items,
            "current_user": user,
            "is_guest": user is None,
            "active_nav": "raffles",
        },
    )
