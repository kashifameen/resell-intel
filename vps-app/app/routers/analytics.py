"""Analytics and the what-if replay (services/analytics.py): the admin's page, all of it from the app's own records."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from app.auth import get_current_user, login_redirect
from app.services.analytics import DAY_NAMES, PERIODS, compare, heatmap
from app.services.channel_picker import plain_channel_name
from app.services.worker import get_admin_user_id, get_or_create_runtime_settings, snapshot_settings

router = APIRouter(tags=["analytics"])


def _period(days: int) -> int:
    return days if days in PERIODS else 30


def _allowed(request: Request):
    user = get_current_user(request)
    if user is not None and not user.is_admin:
        raise HTTPException(status_code=403, detail="Only the admin can see this page.")
    return user


def _today(request: Request):
    """The rules the shared feed is judged by at this moment."""
    with request.app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, request.app.state.settings, get_admin_user_id(db)))
    return request.app.state.analytics.todays_rules(runtime)


def _a_day(request: Request) -> int:
    comps = request.app.state.comps_api
    return comps.day_total() if comps.enabled and comps.paid_plan else 0


@router.get("/analytics", response_class=HTMLResponse)
async def analytics_page(request: Request, days: int = Query(default=30)):
    user = _allowed(request)
    if user is None:
        return login_redirect(request)
    days, analytics = _period(days), request.app.state.analytics

    def work() -> dict:
        history, rules = analytics.history(days), _today(request)
        total, rows = analytics.table(history)
        return {"history": history, "total": total, "rows": rows, "rules": rules, "heat": heatmap(history), "result": compare(history, rules, rules)}

    found = await asyncio.to_thread(work)
    return request.app.state.templates.TemplateResponse(
        request=request, name="analytics.html",
        context={**found, "days": days, "periods": PERIODS, "day_names": DAY_NAMES, "a_day": _a_day(request), "current_user": user, "active_nav": "analytics"})


@router.get("/analytics/what-if", response_class=HTMLResponse)
async def what_if(request: Request, days: int = Query(default=30), min_profit: float = Query(default=0, ge=0, le=100_000), min_roi: float = Query(default=0, ge=0, le=100_000),
                  min_speed: int = Query(default=0, ge=0, le=1000), min_confidence: int = Query(default=0, ge=0, le=100),
                  cap_proven: int = Query(default=40, ge=0, le=1000), cap_other: int = Query(default=10, ge=0, le=1000),
                  channel: str = Query(default="", max_length=120), channel_cap: int = Query(default=0, ge=0, le=1000)):
    if _allowed(request) is None:
        return login_redirect(request)
    analytics, days = request.app.state.analytics, _period(days)

    def work() -> dict:
        today = _today(request)
        fixed = dict(today.fixed)
        if name := plain_channel_name(channel):
            fixed[name] = channel_cap
        rules = replace(today, min_profit=min_profit, min_roi=min_roi, min_speed=min_speed, min_confidence=min_confidence, cap_proven=cap_proven,
                        cap_other=cap_other, fixed=tuple(sorted(fixed.items())))
        history = analytics.history(days)
        return {"history": history, "result": compare(history, rules, today), "rules": rules}

    found = await asyncio.to_thread(work)
    return request.app.state.templates.TemplateResponse(request=request, name="partials/what_if.html", context={**found, "days": days, "a_day": _a_day(request)})
