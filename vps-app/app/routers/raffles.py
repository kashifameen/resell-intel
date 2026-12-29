"""Raffles page: open UK raffles/ballots, valued from hype + asking prices (no sold prices exist yet)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select

from app.auth import get_current_user, login_redirect
from app.models import Raffle
from app.routers.ingest import _require_api_key
from app.services.drop_board import is_ordinary_draw
from app.services.raffles import is_invite_text, LONDON, preorder_label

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
async def raffles_page(request: Request, radar: str = "", show: str = ""):
    user = get_current_user(request)
    now = datetime.now(timezone.utc)
    with request.app.state.session_factory() as db:
        rows = db.execute(select(Raffle).where(or_(Raffle.status == "open", Raffle.id == show))).scalars().all()
        items, over = [], []  # over: the one in the alert, when it has closed since
        for raffle in rows:
            closes = _aware(raffle.closes_at)
            closed = raffle.status != "open" or closes is not None and closes <= now  # the scanner's close sweep will mark it closed
            if raffle.id != show and (closed or is_ordinary_draw(raffle)):
                continue
            (over if closed else items).append(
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
                    "invite": is_invite_text(raffle.raw_text),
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
    radar_engine = getattr(request.app.state, "release_radar", None)
    calendar = getattr(request.app.state, "drop_calendar", None)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="raffles.html",
        context={
            "show": show if any(i["r"].id == show for i in items + over) else "",
            "show_gone": bool(show) and not any(i["r"].id == show for i in items),
            "over": over,
            "items": [i for i in items if (i["r"].source or "discord") != "radar"],
            "upcoming": [i for i in items if i["r"].source == "radar"],
            "drops": calendar.coming() if calendar is not None else [],
            "preorders": [i for i in items if i["r"].source == "radar" and i["r"].preorder_state == "open"
                          and i["r"].recommendation not in ("skip", "restock") and (i["r"].est_profit_gbp or 0) > 0],
            "preorders_soon": sorted(
                [{**i, "opens": preorder_label(i["r"].preorder_state)} for i in items if i["r"].source == "radar"
                 and i["r"].preorder_state[:10] >= now.astimezone(LONDON).date().isoformat() and i["r"].preorder_state != "open"
                 and i["r"].recommendation != "skip"], key=lambda i: i["r"].preorder_state),
            "radar_status": radar_engine.status() if radar_engine is not None else None,
            "radar_message": RADAR_MESSAGES.get(radar, ""),
            "web_search": request.app.state.settings.ai_web_search_enabled,
            "is_admin": bool(user and user.is_admin),
            "current_user": user,
            "is_guest": user is None,
            "active_nav": "raffles",
        },
    )


RADAR_MESSAGES = {
    "ok": "Radar run finished.",
    "deferred": "Radar postponed: this hour's AI search allowance is used up. It retries automatically.",
    "failed": "Radar search failed (check the Gemini credit). It retries in 6 hours.",
    "busy": "A radar run is already in progress.",
    "off": "The built-in Gemini radar is off: a daily research run fills this list instead.",
}


@router.post("/api/radar/import", status_code=202)
async def import_radar(
    request: Request,
    payload: dict = Body(...),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict:
    """Releases and web raffles researched outside the app (the daily Claude run). Auth: X-API-Key = INGEST_SECRET."""
    _require_api_key(request, x_api_key)
    return await request.app.state.release_radar.import_items(payload)


@router.post("/raffles/radar/run")
async def run_radar(request: Request):
    """Admin only: run the Release Radar now (one budgeted grounded search)."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return RedirectResponse("/raffles", status_code=303)
    radar = request.app.state.release_radar
    if not radar.on:
        return RedirectResponse("/raffles?radar=off", status_code=303)
    if radar._lock.locked():
        return RedirectResponse("/raffles?radar=busy", status_code=303)
    run = await radar.run()
    return RedirectResponse(f"/raffles?radar={run.status}", status_code=303)
