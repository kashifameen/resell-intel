"""/listing: everything to paste into an eBay UK listing, for a deal or for something in the ledger. It only reads what is stored."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.auth import get_current_user, login_redirect
from app.models import Deal, LedgerEntry
from app.services import simple_delivery
from app.services.listing import TITLE_MAX, prepare
from app.services.user_state import get_visible_deal
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["listing"])
SELL_URL = "https://www.ebay.co.uk/sl/sell"


def _show(request: Request, user, listing, sold_query: str) -> HTMLResponse:
    in_window = bool(request.headers.get("hx-request"))
    return request.app.state.templates.TemplateResponse(
        request=request, name="partials/listing_kit.html" if in_window else "listing.html",
        context={"kit": listing, "title_max": TITLE_MAX, "bands": simple_delivery.BANDS, "rates_from": simple_delivery.RATES_FROM,
                 "rates_checked": simple_delivery.CHECKED, "sell_url": SELL_URL, "sold_query": sold_query, "current_user": user,
                 "active_nav": "holdings"},
        headers={"Cache-Control": "no-store"})


@router.get("/listing/deal/{deal_id}", response_class=HTMLResponse)
async def listing_for_deal(deal_id: str, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        kit = prepare(get_or_create_runtime_settings(db, request.app.state.settings, user.id), deal=deal)
        return _show(request, user, kit, deal.search_query or deal.title)


@router.get("/listing/ledger/{entry_id}", response_class=HTMLResponse)
async def listing_for_entry(entry_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        entry = db.get(LedgerEntry, entry_id)
        if entry is None or entry.user_id != user.id:
            raise HTTPException(status_code=404, detail="Ledger entry not found.")
        deal = db.get(Deal, entry.deal_id) if entry.deal_id else None
        if deal is not None and deal.owner_user_id not in (None, user.id):
            deal = None
        kit = prepare(get_or_create_runtime_settings(db, request.app.state.settings, user.id), deal=deal, entry=entry)
        return _show(request, user, kit, (deal.search_query if deal is not None else "") or entry.title)
