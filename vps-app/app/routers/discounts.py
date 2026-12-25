"""Settings, "Gift cards and cashback": each user's own table of what a shop's gift cards and cashback take off."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import RetailerDiscount
from app.routers.holdings import number
from app.services.stacking import MAX_PCT, Rate, shop_key
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["settings"])
MAX_SHOPS = 200
BACK = "/settings#discounts"


def _done(request: Request) -> RedirectResponse:
    request.app.state.discounts.forget()
    return RedirectResponse(url=BACK, status_code=303)


@router.post("/settings/discounts")
async def save_discount(request: Request, shop: str = Form(...), gift_pct: str = Form(default=""), gift_via: str = Form(default=""),
                        cashback_pct: str = Form(default=""), cashback_via: str = Form(default="")):
    """Add a shop, or change the one that is there: a shop has one line. Saving also says the rates were checked today."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    shop, key = " ".join(shop.split())[:80], shop_key(shop)
    if not key:
        raise HTTPException(status_code=400, detail="Please give the shop's name.")
    gift, back = (number(raw, "discount", top=MAX_PCT) or 0.0 for raw in (gift_pct, cashback_pct))
    if gift + back <= 0:
        raise HTTPException(status_code=400, detail="Please give a gift-card or cashback percentage.")
    with request.app.state.session_factory() as db:
        rows = list(db.execute(select(RetailerDiscount).where(RetailerDiscount.user_id == user.id).order_by(RetailerDiscount.id)).scalars())
        same = [r for r in rows if (shop_key(r.shop) or r.shop_key) == key]
        row = next((r for r in same if r.shop.lower() == shop.lower()), None) or next((r for r in same if r.shop_key == key), None)
        twice = [r for r in same if r is not row]
        gift_via, cashback_via, notes = " ".join(gift_via.split())[:40], " ".join(cashback_via.split())[:40], []
        for other in twice:  # "The Perfume Shop" and "theperfumeshop.com" were two lines until 24 Dec: what only the other one says is kept
            if other.gift_pct and not gift:
                gift, gift_via, kept = other.gift_pct, other.gift_via, True
            elif other.cashback_pct and not back:
                back, cashback_via, kept = other.cashback_pct, other.cashback_via, True
            else:
                kept = False
            says = Rate(other.shop, other.gift_pct, other.gift_via, other.cashback_pct, other.cashback_via).label
            notes.append(f"{other.shop} ({says}) is the same shop as {shop}, so " + ("both are on one line now." if kept else "its line made way for this one."))
            db.delete(other)
        db.flush()
        if row is None:
            if len(rows) - len(twice) >= MAX_SHOPS:
                raise HTTPException(status_code=400, detail=f"That is the most shops the table can hold ({MAX_SHOPS}).")
            row = RetailerDiscount(user_id=user.id, shop_key=key)
            db.add(row)
        row.shop_key, row.shop, row.gift_pct, row.gift_via = key, shop, gift, gift_via if gift else ""
        row.cashback_pct, row.cashback_via, row.checked_at = back, cashback_via if back else "", datetime.now(timezone.utc)
        db.commit()
    if notes:
        request.app.state.discounts.say(user.id, " ".join(notes) + " Please check its rates.")
    return _done(request)


@router.post("/settings/discounts/{discount_id}/delete")
async def delete_discount(discount_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        row = db.get(RetailerDiscount, discount_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="Not found.")
        db.delete(row)
        db.commit()
    return _done(request)


@router.post("/settings/discounts/options")
async def discount_options(request: Request, other_pct: str = Form(default="0"), high_priority_on_stacked: str = Form(default="")):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    other = number(other_pct, "percentage", top=MAX_PCT) or 0.0
    with request.app.state.session_factory() as db:
        row = get_or_create_runtime_settings(db, request.app.state.settings, user.id)
        row.default_cashback_pct, row.high_priority_on_stacked = other, high_priority_on_stacked in ("1", "on", "true")
        db.commit()
    return _done(request)
