"""/holdings: unsold stock with what it is worth today, the price to sell it at, and the chart of what it all adds up to."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from functools import wraps

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from app.auth import get_current_user, login_redirect
from app.models import Deal, LedgerEntry
from app.services.holdings import points, portfolio
from app.services.tax import uk_day, uk_today
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["holdings"])
MAX_GBP, MAX_UNITS = 100_000, 10_000
SENT_SECONDS, SENT_FORMS = 3600, 50  # how long, and how many of one user's forms, are remembered


def number(raw: str, field: str, *, top: float = MAX_GBP, low: float = 0.0) -> float | None:
    """A number typed in a form ("£1,250.00", "35%"), None when left empty."""
    text = (raw or "").replace("£", "").replace(",", "").replace("%", "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        value = float("nan")
    if not low <= value <= top:  # also refuses "nan" and "inf"
        raise HTTPException(status_code=400, detail=f"Please check the {field}.")
    return round(value, 2)


def units(raw: str) -> int:
    try:
        count = int((raw or "1").strip() or 1)
    except ValueError:
        count = 0
    if not 1 <= count <= MAX_UNITS:
        raise HTTPException(status_code=400, detail="Quantity must be a whole number of at least 1.")
    return count


def day(raw: str, field: str = "date") -> datetime:
    """A date from a form (today when empty). Not in the future, or it would fall in a tax year that has not begun."""
    if not (raw or "").strip():
        return datetime.now(timezone.utc)
    try:
        when = datetime.fromisoformat(raw.strip()[:10]).replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Please check the {field}.")
    if not 2000 <= when.year or when > datetime.now(timezone.utc) + timedelta(days=1):
        raise HTTPException(status_code=400, detail=f"The {field} cannot be in the future.")
    return when


def once(handler):
    """For a form that adds something. The page puts a one-time token ("once") in it: sent again with the same one, by a double
    tap or after a lost connection, it gets the first answer again and adds nothing. Without a token it works as it always did."""

    @wraps(handler)
    async def carry_out(**given):
        request = given["request"]
        user, form = get_current_user(request), await request.form()
        token, state = form.get("once"), request.app.state
        if user is None or not isinstance(token, str) or not 0 < len(token) <= 64:
            return await handler(**given)
        if not hasattr(state, "sent_forms"):
            state.sent_forms = {}
        lock, sent = state.sent_forms.setdefault(user.id, (asyncio.Lock(), OrderedDict()))
        key, fields = (request.url.path, token), sorted((name, str(value)) for name, value in form.multi_items())
        async with lock:  # the second tap waits here until the first one is saved
            if key in sent and time.monotonic() - sent[key][0] < SENT_SECONDS:
                if sent[key][1] != fields:
                    raise HTTPException(status_code=409, detail="This was saved a moment ago. Reload the page to see it before you send it again.")
                return sent[key][2]
            answer = await handler(**given)  # one that is refused raises, and is not remembered
            sent[key] = (time.monotonic(), fields, answer)
            while len(sent) > SENT_FORMS:
                sent.popitem(last=False)
            return answer

    return carry_out


def _own(db, user, entry_id: int) -> LedgerEntry:
    entry = db.get(LedgerEntry, entry_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="Holding not found.")
    return entry


@router.get("/holdings", response_class=HTMLResponse)
async def holdings_page(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    settings, check = request.app.state.settings, request.app.state.holdings_check
    with request.app.state.session_factory() as db:
        stock = portfolio(db, user.id, get_or_create_runtime_settings(db, settings, user.id))
        chart = points(db, user.id)
        ids = [h.entry.deal_id for h in stock.rows if h.entry.deal_id][:400]
        images = {i: url for i, url in db.execute(select(Deal.id, Deal.image_url).where(Deal.id.in_(ids))) if url} if ids else {}
        today = {"day": uk_today().isoformat(), "cost": stock.cost, "value": stock.value, "profit": stock.profit, "units": stock.units,
                 "unpriced": stock.unpriced_units}  # always up to date, whatever the last stored point says
    chart = [p for p in chart if p["day"] != today["day"]] + ([today] if stock.rows or chart else [])
    stock.rows.sort(key=lambda h: (not h.at_target, -(h.profit if h.profit is not None else -1e9)))
    return request.app.state.templates.TemplateResponse(
        request=request, name="holdings.html",
        context={"stock": stock, "chart": chart, "images": images, "today": today["day"], "current_user": user, "active_nav": "holdings",
                 "paid_checks": settings.holdings_refresh_enabled and check.comps is not None and check.comps.enabled and check.comps.paid_plan
                 and (user.is_admin or not settings.holdings_admins_only), "refresh_days": settings.holdings_refresh_days})


@router.get("/holdings/latest")
async def latest_holding(request: Request):
    """To the line added last: where app.js goes when "Add something you already hold" is saved."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        newest = db.execute(select(func.max(LedgerEntry.id)).where(LedgerEntry.user_id == user.id)).scalar()
    return RedirectResponse(url=f"/holdings#holding-{newest}" if newest else "/holdings", status_code=303)


async def _after(request: Request, entry_id: int, *, target: bool = True) -> None:
    """Price the changed line from the app's own deals and see whether its target is met, off the event loop."""
    check = request.app.state.holdings_check

    def work() -> None:
        check.value_free(only=entry_id)
        if target:
            with request.app.state.session_factory() as db:
                if (entry := db.get(LedgerEntry, entry_id)) is not None:
                    check.target_changed(db, entry)
                    db.commit()

    await asyncio.to_thread(work)


@router.post("/holdings")
@once
async def add_holding(request: Request, title: str = Form(...), actual_buy_gbp: str = Form(...), quantity_bought: str = Form(default="1"),
                      bought_at: str = Form(default=""), retailer: str = Form(default=""), cashback_earned_gbp: str = Form(default=""),
                      target_sell_gbp: str = Form(default=""), target_roi_pct: str = Form(default="")):
    """Stock bought before the app knew about it. It goes into the ledger like any purchase."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    title, buy = " ".join(title.split())[:300], number(actual_buy_gbp, "price you paid")
    if len(title) < 3 or buy is None:
        raise HTTPException(status_code=400, detail="Please give the item's name and what you paid for one.")
    with request.app.state.session_factory() as db:
        entry = LedgerEntry(user_id=user.id, title=title, retailer=retailer.strip()[:160], quantity_bought=units(quantity_bought),
                            actual_buy_gbp=buy, cashback_earned_gbp=number(cashback_earned_gbp, "cashback") or 0.0,
                            bought_at=day(bought_at, "purchase date"), target_sell_gbp=number(target_sell_gbp, "target price") or None,
                            target_roi_pct=number(target_roi_pct, "target ROI", low=-100), source="manual")
        db.add(entry)
        db.commit()
        entry_id = entry.id
    await _after(request, entry_id)
    return RedirectResponse(url=f"/holdings#holding-{entry_id}", status_code=303)


@router.post("/holdings/{entry_id}")
async def edit_holding(entry_id: int, request: Request, title: str = Form(default=""), actual_buy_gbp: str = Form(default=""),
                       quantity_bought: str = Form(default=""), bought_at: str = Form(default=""), target_sell_gbp: str = Form(default=""),
                       target_roi_pct: str = Form(default="")):
    """Set the target, and correct the name, price, quantity or date. An empty target takes it off."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        entry = _own(db, user, entry_id)
        if entry.is_sold:
            raise HTTPException(status_code=400, detail="This is already sold.")
        name = " ".join(title.split())[:300]
        if len(name) >= 3 and name != entry.title:
            entry.title = name  # another product, perhaps: the old price says nothing about it
            entry.value_gbp = entry.value_low_gbp = entry.value_market_gbp = entry.value_high_gbp = None
            entry.valued_at = entry.value_checked_at = entry.value_sold_30d = None
            entry.value_comps, entry.value_confidence, entry.value_note = 0, "", ""
        if (buy := number(actual_buy_gbp, "price you paid")) is not None:
            entry.actual_buy_gbp = buy
        if quantity_bought.strip():
            entry.quantity_bought = units(quantity_bought)
        if bought_at.strip() and bought_at[:10] != uk_day(entry.bought_at).isoformat():
            entry.bought_at = day(bought_at, "purchase date")
        entry.target_sell_gbp = number(target_sell_gbp, "target price") or None
        entry.target_roi_pct = number(target_roi_pct, "target ROI", low=-100) if entry.target_sell_gbp is None else None
        db.commit()
    await _after(request, entry_id)
    return RedirectResponse(url=f"/holdings#holding-{entry_id}", status_code=303)
