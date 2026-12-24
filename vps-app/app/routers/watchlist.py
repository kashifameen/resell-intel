"""Watchlist manager (/watchlist): add a keyword, a set/model number or a product link with a target price, see the
latest hit for each, and log a hit as bought so it lands in the ledger. Entries the app added itself (services/auto_watch.py)
are listed apart, with the target it worked out; "Keep" turns one into an entry of the user's own."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from app.auth import get_current_user, login_redirect
from app.models import LedgerEntry, WatchItem
from app.services.links import ebay_sold_query_url
from app.services.sales_speed import count_text
from app.services.watchlist import MAX_ITEMS_PER_USER, detect_kind

router = APIRouter(tags=["watchlist"])


def _page(request: Request, user, *, error: str = "", status_code: int = 200):
    with request.app.state.session_factory() as db:
        items = db.execute(
            select(WatchItem).where(WatchItem.user_id == user.id, WatchItem.dismissed.is_(False))
            .order_by(WatchItem.last_hit_at.desc().nullslast(), WatchItem.created_at.desc())
        ).scalars().all()
    now = datetime.now(timezone.utc)
    mine = [w for w in items if not w.source]
    auto = [w for w in items if w.source and (w.expires_at is None or w.expires_at.replace(tzinfo=timezone.utc) > now)]
    retiring = sorted((w for w in auto if w.source == "retiring"), key=lambda w: (w.last_hit_at is None, -(w.rrp_gbp or 0)))
    auto = [w for w in auto if w.source != "retiring"]
    return request.app.state.templates.TemplateResponse(
        request=request, name="watchlist.html", status_code=status_code,
        context={"items": mine, "auto_items": auto, "retiring_items": retiring, "drops": request.app.state.price_history.recent_drops(), "now": now,
                 "auto_on": request.app.state.settings.auto_watch_enabled, "sold_text": count_text, "current_user": user, "active_nav": "watchlist", "error": error,
                 "max_items": MAX_ITEMS_PER_USER, "sold_url": ebay_sold_query_url},
    )


@router.get("/watchlist", response_class=HTMLResponse)
async def watchlist_page(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    return _page(request, user)


@router.post("/watchlist", response_class=HTMLResponse)
async def watchlist_add(request: Request, term: str = Form(...), target_price_gbp: str = Form(default=""),
                        note: str = Form(default="")):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    term = " ".join(term.split())[:300]
    if len(term) < 3:
        return _page(request, user, error="Enter at least 3 characters: a keyword, a set or model number, or a link.",
                     status_code=400)
    target = None
    if target_price_gbp.strip():
        try:
            target = round(float(target_price_gbp.replace("£", "").replace(",", "")), 2)
        except ValueError:
            return _page(request, user, error="The target price must be a number.", status_code=400)
        if target <= 0:
            return _page(request, user, error="The target price must be above zero.", status_code=400)
    with request.app.state.session_factory() as db:
        count = db.execute(select(func.count(WatchItem.id)).where(WatchItem.user_id == user.id, WatchItem.source == "")).scalar_one()
        if count >= MAX_ITEMS_PER_USER:
            return _page(request, user, error=f"You can watch up to {MAX_ITEMS_PER_USER} things. Remove one first.",
                         status_code=400)
        db.add(WatchItem(user_id=user.id, kind=detect_kind(term), term=term, target_price_gbp=target,
                         note=note.strip()[:200]))
        db.commit()
    request.app.state.watchlist.invalidate()
    return RedirectResponse(url="/watchlist", status_code=303)


def _own_item(db, user, item_id: int) -> WatchItem:
    item = db.get(WatchItem, item_id)
    if item is None or item.user_id != user.id:
        raise HTTPException(status_code=404, detail="Watch not found.")
    return item


@router.post("/watchlist/{item_id}/delete")
async def watchlist_delete(item_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        item = _own_item(db, user, item_id)
        if item.source:
            item.dismissed = True  # remembered until it would have expired, so the next win does not bring it straight back
        elif item.product_key:  # the app added it and the user kept it: the app must not add it again by itself either
            out = item.last_win_at.replace(tzinfo=timezone.utc) if item.last_win_at else datetime.now(timezone.utc)
            item.source, item.dismissed = "auto", True
            item.expires_at = max(out, datetime.now(timezone.utc)) + timedelta(days=30)
        else:
            db.delete(item)
        db.commit()
    request.app.state.watchlist.invalidate()
    return RedirectResponse(url="/watchlist", status_code=303)


@router.post("/watchlist/{item_id}/keep")
async def watchlist_keep(item_id: int, request: Request):
    """Make an entry the app added the user's own: it no longer expires, and its target stays as it is now."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        item = _own_item(db, user, item_id)
        item.source, item.expires_at = "", None
        db.commit()
    request.app.state.watchlist.invalidate()
    return RedirectResponse(url="/watchlist", status_code=303)


@router.post("/watchlist/{item_id}/toggle")
async def watchlist_toggle(item_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        item = _own_item(db, user, item_id)
        item.active = not item.active
        db.commit()
    request.app.state.watchlist.invalidate()
    return RedirectResponse(url="/watchlist", status_code=303)


@router.post("/watchlist/{item_id}/bought")
async def watchlist_bought(item_id: int, request: Request, actual_buy_gbp: str = Form(default=""),
                           quantity: int = Form(default=1)):
    """Log the latest hit as bought: it goes into the ledger, where it is later marked sold for real profit."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        item = _own_item(db, user, item_id)
        try:
            paid = float(actual_buy_gbp.replace("£", "").replace(",", "")) if actual_buy_gbp.strip() else None
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid price.") from None
        paid = paid if paid is not None else (item.last_hit_price_gbp or item.target_price_gbp)
        if paid is None or paid <= 0:
            raise HTTPException(status_code=400, detail="Enter what you paid.")
        db.add(LedgerEntry(user_id=user.id, title=(item.last_hit_title or item.term)[:300],
                           retailer=(item.last_hit_shop or "")[:160], sku=item.term[:120] if item.kind == "sku" else "",
                           quantity_bought=max(1, min(int(quantity), 99)), actual_buy_gbp=round(paid, 2),
                           source="watchlist"))
        db.commit()
    return RedirectResponse(url="/ledger", status_code=303)


@router.get("/price-history", response_class=HTMLResponse)
async def price_history_page(request: Request, url: str = ""):
    """The prices the app has stored for one product page (linked only from cards whose page has history)."""
    url = url.strip()[:1000]
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="A product page address is needed.")
    points = request.app.state.price_history.recent(url, limit=60)
    prices = [p.price_gbp for p in points]
    return request.app.state.templates.TemplateResponse(
        request=request, name="price_history.html",
        context={"points": points, "url": url, "title": points[0].title if points else "",
                 "shop": points[0].shop if points else "", "low": min(prices) if prices else 0,
                 "high": max(prices) if prices else 0, "avg": sum(prices) / len(prices) if prices else 0,
                 "current_user": get_current_user(request), "active_nav": "watchlist"},
    )
