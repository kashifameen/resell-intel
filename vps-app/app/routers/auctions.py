"""The Auctions tab (/auctions): eBay UK auctions still under what may be bid, and Quick Hunt, a ready-made eBay search with its max bid
for every watchlist entry. The app never opens those searches: they are links for the user. The auction settings are saved here too."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import Auction, WatchItem
from app.services.apify_auctions import CHECK_HOURS, MOST_CHECKS, MOST_PER_DAY
from app.services.auctions import Hunt, hunt_words, priority, saved_searches
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["auctions"])

FIRST_HUNTS = 20  # shown at once; the rest are one tap away


@router.get("/auctions", response_class=HTMLResponse)
async def auctions_page(request: Request, show: str = ""):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    app = request.app
    hunter = app.state.auction_hunter

    def read() -> dict:
        with app.state.session_factory() as db:
            runtime = get_or_create_runtime_settings(db, app.state.settings, user.id)
            return {"looks": hunter.looks(db, user.id, runtime), "hunts": hunter.hunts(db, user.id, runtime), "left_out": hunter.left_out(db, user.id), "runtime_settings": runtime}

    page = await asyncio.to_thread(read)  # the price book is read from every deal of two months: other pages must not wait for it
    return app.state.templates.TemplateResponse(
        request=request, name="auctions.html",
        context={**page, "show": show, "show_gone": bool(show) and not any(str(x.row.id) == show for x in page["looks"]), "first_hunts": FIRST_HUNTS, "apify": hunter.poll.status() if user.is_admin else None, "now": datetime.now(timezone.utc),
                 "by_email": app.state.settings.auctions_enabled, "by_apify": hunter.poll.enabled, "current_user": user, "active_nav": "auctions"})


@router.post("/auctions/{auction_id}/hide")
async def auction_hide(auction_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        row = db.get(Auction, auction_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="Auction not found.")
        row.dismissed = True
        db.commit()
    return RedirectResponse(url="/auctions", status_code=303)


def settings_panel(request: Request, db, user) -> dict:
    """What the Auctions part of the Settings page shows. No prices are looked up, so it costs the page nothing."""
    items = db.scalars(select(WatchItem).where(WatchItem.user_id == user.id, WatchItem.active.is_(True), WatchItem.dismissed.is_(False))).all()
    hunts = [Hunt(item=i, title=i.note or i.term, words=words, url="") for i in items if (words := hunt_words(i))]
    hunts.sort(key=lambda h: (-priority(h.item, h), h.title.lower()))
    hunter = request.app.state.auction_hunter
    return {"searches": saved_searches(hunts), "apify": hunter.poll.status() if user.is_admin else None, "most_per_day": MOST_PER_DAY, "most_checks": MOST_CHECKS,
            "check_hours": {n: " and ".join([", ".join(f"{h:02d}:00" for h in hours[:-1]), f"{hours[-1]:02d}:00"] if len(hours) > 1 else [f"{hours[0]:02d}:00"]) for n, hours in CHECK_HOURS.items()}}


def _between(text: str, least: float, most: float) -> float | None:
    try:
        value = float((text or "").replace("£", "").replace("%", "").replace(",", "").strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and least <= value <= most else None


@router.post("/settings/auctions")
async def auction_settings(request: Request, auction_min_profit_gbp: str = Form(...), auction_min_roi_pct: str = Form(...), auction_digest: str = Form(default=""),
                           auction_alerts: str = Form(default=""), auction_results_per_day: str = Form(default=""), auction_checks_per_day: str = Form(default="")):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    profit, roi = _between(auction_min_profit_gbp, 0, 10_000), _between(auction_min_roi_pct, 0, 1000)
    results = _between(auction_results_per_day, 0, MOST_PER_DAY) if user.is_admin and auction_results_per_day.strip() else -1
    checks = _between(auction_checks_per_day, 1, MOST_CHECKS) if user.is_admin and auction_checks_per_day.strip() else -1
    if None in (profit, roi, results, checks):
        return RedirectResponse(url="/settings?auctions=error#auctions", status_code=303)
    with request.app.state.session_factory() as db:
        runtime = get_or_create_runtime_settings(db, request.app.state.settings, user.id)
        runtime.auction_min_profit_gbp, runtime.auction_min_roi_pct = round(profit, 2), round(roi, 1)
        runtime.auction_digest, runtime.auction_alerts = bool(auction_digest), bool(auction_alerts)
        if results >= 0 or checks >= 1:  # one allowance for the whole app: it is kept with the main admin's settings, whichever admin changes it
            main = get_or_create_runtime_settings(db, request.app.state.settings)
            if results >= 0:
                main.auction_results_per_day = int(results)
            if checks >= 1:
                main.auction_checks_per_day = int(checks)
        db.commit()
    return RedirectResponse(url="/settings?auctions=saved#auctions", status_code=303)
