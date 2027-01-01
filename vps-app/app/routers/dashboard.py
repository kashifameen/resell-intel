"""Web Dashboard (/), Flip Type Sections, per-user workflow, Deal Reports (/reports/{id}) and the HTMX Payout Matrix."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import datetime

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import selectinload

from app.auth import get_current_user, guest_user, login_redirect
from app.models import Deal, LedgerEntry, User, UserDealState, web_link
from app.routers.holdings import once
from app.services.links import uk_deep_links
from app.services.order_importer import emailed_before
from app.services.normalizer import CATEGORY_LABELS
from app.services import mutes, one_card, page_price, stock
from app.services.payouts import KNOWN_PLATFORMS, PLATFORMS, FeeConfig, compute_payout_matrix
from app.services.price_basis import price_basis
from app.services.raffles import LONDON
from app.services.tax import uk_day
from app.services.user_state import attach_user_state, get_state, get_visible_deal, not_dismissed, utcnow, visible_to
from app.services.link_checker import DEAD_STATUSES, _as_utc
from app.services.stacking import stack_of
from app.services.worker import _new_settings_row, get_or_create_runtime_settings, reanalyze_deal

router = APIRouter(tags=["dashboard"])

VALID_FILTERS = {"all", "high_value", "gems", "high_roi", "near_miss", "disqualified", "bought", "passed", "watching", "scans", "gone"}
# Your own lists keep deals even after their buy link sells out or ends; the shared feed drops them
PERSONAL_FILTERS = {"bought", "passed", "watching", "scans"}
ADMIN_FILTERS = {"gone"}
VALID_CATEGORIES = {"all", "trading_cards", "clothes", "lego_toys", "vinted", "retail_tech", "other"}
VALID_SORTS = {"newest", "value", "profit", "roi", "speed", "confidence"}
VALID_STATUSES = {"new", "watching", "bought", "passed"}
FEED_SIZE = 120  # cards on one page; feed.js orders and narrows them without asking again

def _narrowed(query, user: User, *, active_filter: str, active_category: str, sort_by: str, search_q: str = "",
              hide_disqualified: bool = False, profit_bar: float = 0.0):
    """The deals of one list, in the order asked for."""
    query = query.where(visible_to(user.id))
    if active_filter not in PERSONAL_FILTERS:
        # deals taken off the shared feed (second-hand, single cards, tracker posts, no real buy link) stay off it;
        # the user's own bought/watching/passed tabs still show them
        query = query.where(Deal.status != "passed")
    if active_filter == "gone":
        query = query.where(Deal.link_status.in_(DEAD_STATUSES))
    elif active_filter not in PERSONAL_FILTERS:
        query = query.where(Deal.link_status.notin_(DEAD_STATUSES))
    if hide_disqualified and active_filter not in ("disqualified", "gone", "near_miss") \
            and active_filter not in PERSONAL_FILTERS:  # your own lists always show everything in them
        query = query.where(Deal.qualified.is_(True))
    if active_filter not in PERSONAL_FILTERS:
        query = query.where(not_dismissed(user.id))

    if active_filter == "high_roi":
        query = query.where(Deal.qualified.is_(True))
    elif active_filter == "high_value":
        from app.services.alert_tier import HIGH_MIN_PROFIT_GBP
        from app.services.sales_speed import STEADY_FROM

        eff_net = func.coalesce(Deal.best_exit_net_gbp, Deal.net_profit_gbp, 0.0)
        query = query.where(
            Deal.qualified.is_(True),
            eff_net >= HIGH_MIN_PROFIT_GBP,
            func.coalesce(Deal.sold_30d_count, 0) >= STEADY_FROM,
        )
    elif active_filter == "gems":
        query = query.where(Deal.is_gem.is_(True))
    elif active_filter == "near_miss":
        query = query.where(Deal.qualified.is_(False), Deal.net_profit_gbp > 0,
                            or_(Deal.net_profit_gbp >= profit_bar - NEAR_MISS_GBP,
                                Deal.best_exit_net_gbp >= profit_bar))  # e.g. clears it on Vinted (no seller fee)
    elif active_filter == "disqualified":
        query = query.where(Deal.qualified.is_(False))
    elif active_filter == "scans":
        query = query.where(Deal.owner_user_id == user.id)
    elif active_filter in {"bought", "passed", "watching"}:
        query = query.join(
            UserDealState,
            and_(UserDealState.deal_id == Deal.id, UserDealState.user_id == user.id),
        ).where(UserDealState.status == active_filter)

    if active_category == "vinted":
        query = query.where(Deal.source_platform == "vinted")
    elif active_category != "all":
        query = query.where(Deal.category == active_category)
    if (search_q or "").strip():
        query = query.where(_mentions(search_q))

    if sort_by == "value":
        from sqlalchemy import case
        from app.services.sales_speed import FAST_FROM, STEADY_FROM

        eff_net = func.coalesce(Deal.best_exit_net_gbp, Deal.net_profit_gbp, 0.0)
        pace_mult = case(
            (Deal.sold_30d_count >= FAST_FROM, 1.5),
            (Deal.sold_30d_count >= STEADY_FROM, 1.15),
            (Deal.sold_30d_count.is_(None), 0.75),
            else_=0.4,
        )
        return query.order_by(desc(eff_net * pace_mult), desc(func.coalesce(Deal.sold_30d_count, -1)), desc(Deal.ingested_at))
    if sort_by == "profit":
        return query.order_by(desc(Deal.net_profit_gbp), desc(Deal.ingested_at))
    if sort_by == "roi":
        return query.order_by(desc(Deal.net_roi_pct), desc(Deal.ingested_at))
    if sort_by == "speed":
        return query.order_by(desc(func.coalesce(Deal.sold_30d_count, -1)), desc(Deal.ingested_at))
    if sort_by == "confidence":
        return query.order_by(desc(Deal.confidence_score), desc(Deal.ingested_at))
    return query.order_by(desc(Deal.ingested_at))


def _mentions(search_q: str):
    """Every word somewhere in the deal, in any order, as the box on the page itself looks for them (static/feed.js)."""
    return and_(*(or_(*(column.icontains(word, autoescape=True) for column in (Deal.title, Deal.brand, Deal.sku, Deal.retailer, Deal.channel_name)))
                  for word in search_q.split()[:12]))


def _heads(db, user: User, cards: list[one_card.Card], *, active_category: str = "all", search_q: str = "", **asked) -> list[tuple]:
    """(card, the post that stands for it) for every product of one list of the shared feed, in the order asked for."""
    ids = db.execute(_narrowed(select(Deal.id), user, active_category="vinted" if active_category == "vinted" else "all", **asked)).scalars().all()
    allowed = set(ids)
    heads = {head.id: (card, head) for card in cards if (head := card.head(allowed))}
    if active_category not in ("all", "vinted"):
        heads = {i: pair for i, pair in heads.items() if pair[1].category == active_category}
    if search_q.strip():  # found by any of its posts: the shop of an earlier one counts too
        found = set(db.execute(select(Deal.id).where(visible_to(user.id), _mentions(search_q))).scalars())
        heads = {i: pair for i, pair in heads.items() if any(p.id in found for p in pair[0].posts)}
    return [heads[i] for i in ids if i in heads]


def _with_sales(db, ids: list[str]) -> list[Deal]:
    found = {d.id: d for d in db.execute(select(Deal).options(selectinload(Deal.comps)).where(Deal.id.in_(ids))).scalars()} if ids else {}
    return [found[i] for i in ids if i in found]


HIDE_DQ_COOKIE = "hide_dq"
GUEST_FILTERS = {"all", "high_roi", "high_value", "gems", "near_miss", "disqualified"}
NEAR_MISS_GBP = 5.0  # within this of the profit bar: cashback or a no-fee Vinted sale can tip it over


def _viewer(request: Request) -> tuple[User, bool]:
    """(user, is_guest): anonymous visitors browse the shared feed read-only as a transient guest."""
    user = get_current_user(request)
    return (guest_user(), True) if user is None else (user, False)


def _runtime_settings_for(db, request: Request, user: User, is_guest: bool):
    if is_guest:
        return _new_settings_row(request.app.state.settings, None)  # defaults only; nothing persisted
    return get_or_create_runtime_settings(db, request.app.state.settings, user.id)


def _card_context(user: User, deal: Deal) -> dict:
    return {"deal": deal, "category_labels": CATEGORY_LABELS, "exit_platforms": PLATFORMS, "current_user": user}


@router.head("/")
async def dashboard_head():
    return Response(status_code=200)


@router.get("/", response_class=HTMLResponse)
async def dashboard_feed(
    request: Request,
    filter: str = "all",
    category: str = "all",
    sort: str = "newest",
    q: str = "",
    hide_dq: str | None = None,
):
    user, is_guest = _viewer(request)
    # "Hide disqualified" sticks between visits (cookie) until toggled back
    # Winners first: disqualified deals are hidden unless the visitor switched that off
    hide_disqualified = (hide_dq == "1") if hide_dq in ("0", "1") else request.cookies.get(HIDE_DQ_COOKIE) != "0"
    active_filter = filter if filter in VALID_FILTERS else "all"
    if active_filter in ADMIN_FILTERS and (is_guest or not user.is_admin):
        active_filter = "all"
    if is_guest and active_filter not in GUEST_FILTERS:
        return login_redirect(request, signup=True)
    active_category = category if category in VALID_CATEGORIES else "all"
    active_sort = sort if sort in VALID_SORTS else "newest"

    with request.app.state.session_factory() as db:
        runtime_settings = _runtime_settings_for(db, request, user, is_guest)
        asked = {"active_filter": active_filter, "sort_by": active_sort, "hide_disqualified": hide_disqualified,
                 "profit_bar": float(getattr(runtime_settings, "min_net_profit_gbp", 0) or 0)}
        cards = one_card.feed_cards(db, user.id)
        if active_filter in PERSONAL_FILTERS | ADMIN_FILTERS:  # your own lists show each post you did something with
            deals = db.execute(_narrowed(select(Deal).options(selectinload(Deal.comps)), user, active_category=active_category,
                                         search_q=q, **asked).limit(FEED_SIZE + 1)).scalars().all()  # one more, to know whether there are more
            more, deals = len(deals) > FEED_SIZE, deals[:FEED_SIZE]
        else:
            heads = _heads(db, user, cards, active_category=active_category, search_q=q, **asked)
            more, deals = len(heads) > FEED_SIZE, _with_sales(db, [head.id for _, head in heads[:FEED_SIZE]])
            on = {head.id: one_card.on_card(card, head) for card, head in heads[:FEED_SIZE]}
            for deal in deals:
                deal.on_card = on[deal.id]
            page_price.attach(db, deals)
        attach_user_state(db, user, deals)

        vis = and_(visible_to(user.id), Deal.link_status.notin_(DEAD_STATUSES), Deal.status != "passed")
        gone_count = (
            db.execute(select(func.count(Deal.id)).where(Deal.link_status.in_(DEAD_STATUSES))).scalar_one()
            if (not is_guest and user.is_admin) else 0
        )
        total_count = db.execute(select(func.count(Deal.id)).where(vis)).scalar_one()
        qualified_count = sum(card.wins for card in cards)
        bought_count = db.execute(
            select(func.count(UserDealState.id)).where(UserDealState.user_id == user.id, UserDealState.status == "bought")
        ).scalar_one()
        realized_total = db.execute(
            select(func.coalesce(func.sum(LedgerEntry.realized_profit_gbp), 0.0)).where(LedgerEntry.user_id == user.id)
        ).scalar_one() or 0.0

        # what each category holds of the products this page can show
        cat_counts = Counter(head.category for _, head in _heads(db, user, cards, active_filter="all", sort_by="newest", hide_disqualified=hide_disqualified))
        cat_counts["all"] = sum(cat_counts.values())
        newest = db.execute(select(func.max(Deal.ingested_at)).where(vis)).scalar_one()

    from app.services.restock_pins import active_pin_deal_ids

    pinned_deal_ids = active_pin_deal_ids(request.app.state.session_factory, None if is_guest else user.id)
    response = request.app.state.templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "deals": deals,
            "more": more,
            "newest": _as_utc(newest).isoformat() if newest else "",
            "shops": sorted(Counter(d.retailer for d in deals if d.retailer).items(), key=lambda s: s[0].lower()),
            "active_filter": active_filter,
            "active_category": active_category,
            "active_sort": active_sort,
            "search_q": q.strip(),
            "cat_counts": cat_counts,
            "category_labels": CATEGORY_LABELS,
            "exit_platforms": PLATFORMS,
            "stats": {
                "total": total_count,
                "qualified": qualified_count,
                "bought": bought_count,
                "realized_total": round(float(realized_total), 2),
            },
            "runtime_settings": runtime_settings,
            "current_user": None if is_guest else user,
            "is_guest": is_guest,
            "hide_disqualified": hide_disqualified,
            "gone_count": gone_count,
            "pinned_deal_ids": pinned_deal_ids,
            "active_nav": "feed",
        },
    )
    if hide_dq in ("0", "1"):
        response.set_cookie(HIDE_DQ_COOKIE, hide_dq, max_age=365 * 86400, samesite="lax", httponly=True)
    return response


@router.post("/deals/{deal_id}/pin-restock")
async def toggle_restock_pin(deal_id: str, request: Request):
    """1-tap Pin/Unpin for 72h second-wave restock alerts (zero extra CompsAPI spend)."""
    from app.services.restock_pins import active_pin_deal_ids, pin_deal, unpin_deal

    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    sf = request.app.state.session_factory
    if deal_id in active_pin_deal_ids(sf, user.id):
        unpin_deal(sf, deal_id, user.id)
    else:
        pin_deal(sf, deal_id, user.id, auto=False)
    from urllib.parse import urlparse

    ref = request.headers.get("referer") or "/"
    parsed = urlparse(ref)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    same_origin = not parsed.netloc or parsed.netloc == (request.url.netloc or "")
    dest = path if (same_origin and path.startswith("/") and not path.startswith("//")) else "/"
    return RedirectResponse(url=dest, status_code=303)


@router.get("/feed/new")
async def new_deals(request: Request, since: str = "") -> JSONResponse:
    """How many products got a new winner after the page was drawn (asked by the open page every half a minute)."""
    user, _ = _viewer(request)
    try:
        after = _as_utc(datetime.fromisoformat(since))
    except ValueError:
        raise HTTPException(status_code=400, detail="since must be a time.")
    with request.app.state.session_factory() as db:
        count = one_card.new_products(db, user.id, after)
    return JSONResponse({"count": int(count)}, headers={"Cache-Control": "no-store"})


def _render_card(request: Request, user: User, deal_id: str, said: str = "") -> HTMLResponse:
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        attach_user_state(db, user, [deal])
        one_card.attach(db, user.id, deal)
        page_price.attach(db, [deal])
    return request.app.state.templates.TemplateResponse(
        request=request, name="partials/deal_card.html", context={**_card_context(user, deal), "card_said": said}
    )


def _opt_float(raw: str, *, field: str = "value") -> float | None:
    cleaned = (raw or "").strip().replace("£", "").replace(",", "")
    if not cleaned:
        return None
    try:
        return round(float(cleaned), 2)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid numeric {field}: {cleaned}")


def _money(raw: str, field: str) -> float | None:
    value = _opt_float(raw, field=field)
    if value is not None and not 0 <= value <= 1_000_000:  # "nan" and "inf" read as numbers too
        raise HTTPException(status_code=400, detail=f"The {field} must be an amount in pounds.")
    return value


@router.post("/deals/{deal_id}/status", response_class=HTMLResponse)
async def update_deal_status(deal_id: str, request: Request, status_value: str = Form(..., alias="status")):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)

    cleaned = status_value.strip().lower()
    if cleaned not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid deal status.")

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        state = get_state(db, user.id, deal.id, create=True)
        state.status = cleaned
        db.commit()
    return _render_card(request, user, deal_id)


@router.post("/deals/{deal_id}/mute")
async def mute_product(deal_id: str, request: Request):
    """No alerts and no cards for this product, for this user only, for 30 days."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)
    with request.app.state.session_factory() as db:
        row, dismissed = mutes.mute(db, user.id, get_visible_deal(db, user, deal_id))
        db.commit()
        return JSONResponse({"id": row.id, "until": f"{_as_utc(row.until).astimezone(LONDON):%-d %B}", "dismissed": dismissed})


@router.post("/mutes/{mute_id}/delete")
async def unmute_product(mute_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        if not mutes.unmute(db, user.id, mute_id):
            raise HTTPException(status_code=404, detail="That product is not muted.")
        db.commit()
    return Response(status_code=204) if request.headers.get("hx-request") else RedirectResponse("/alerts#muted", status_code=303)


@router.get("/log/{deal_id}", response_class=HTMLResponse)
def log_purchase(deal_id: str, request: Request):
    """The purchase form, filled in from the deal: in a window over the page, or on its own from an alert's link. Not "async": it asks
    the sold prices, and nothing else may wait for that."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    in_window, state = bool(request.headers.get("hx-request")), request.app.state
    with state.session_factory() as db:
        deal, runtime = get_visible_deal(db, user, deal_id), get_or_create_runtime_settings(db, state.settings, user.id)
    # at the deal's own price, for that is what they have paid. Asked between two sessions: it can wait for the sold prices to be read
    hold = None if (deal.qualified or not getattr(state.settings, "long_term_holds_enabled", False)) else state.long_holds.at_price(user.id, runtime, deal.title or "", deal.buy_url or "", deal.buy_price_gbp)
    if hold is not None and (hold.enough_today or hold.looks_wrong):
        hold = None  # today's price is target enough
    with state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        target = hold.target if hold is not None else deal.value_market_gbp or deal.avg_sold_price_gbp or None
        return state.templates.TemplateResponse(
            request=request, name="partials/log_purchase.html" if in_window else "log.html",
            context={"deal": deal, "target": target, "hold": hold, "verified": price_basis(deal)["tone"] == "verified", "stack": stack_of(deal, user.id),
                     "exit_platforms": PLATFORMS, "current_user": user, "active_nav": "holdings"},
            headers={"Cache-Control": "no-store"})


@router.post("/deals/{deal_id}/dead", response_class=HTMLResponse)
async def report_dead_link(deal_id: str, request: Request):
    """The Buy link doesn't work: move the deal to another shop that had it, or take it off the feed for everyone."""
    return await _retire_deal(deal_id, request, "reported dead by hand", "expired")


@router.post("/deals/{deal_id}/out-of-stock", response_class=HTMLResponse)
async def report_out_of_stock(deal_id: str, request: Request):
    """The shop has sold out: move the deal to another shop that had it, or take it off the feed for everyone."""
    return await _retire_deal(deal_id, request, "reported out of stock by hand", "sold")


async def _retire_deal(deal_id: str, request: Request, detail: str, status: str):
    from app.services.dead_links import mark_gone, retire

    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        if not (user.is_admin or (deal.owner_user_id is not None and deal.owner_user_id == user.id)):
            raise HTTPException(status_code=403, detail="Only the admin can retire a shared deal.")
        runtime = get_or_create_runtime_settings(db, request.app.state.settings)
        for other in one_card.others_from_page(db, deal):  # the same page: an old post must not take its place on the feed
            mark_gone(other, detail, status=status)
        retire(deal, detail, runtime, status=status)
        db.commit()
    return _render_card(request, user, deal_id)


@router.post("/deals/{deal_id}/bought", response_class=HTMLResponse)
@once
async def log_deal_bought(
    deal_id: str,
    request: Request,
    quantity_bought: str = Form(default="1"),
    actual_buy_gbp: str = Form(default=""),
    cashback_earned_gbp: str = Form(default=""),
    target_exit_platform: str = Form(default=""),
    order_number: str = Form(default=""),
    title: str = Form(default=""),
    retailer: str = Form(default=""),
    target_sell_gbp: str = Form(default=""),
    next_url: str = Form(default="", alias="next"),
):
    """Bought workflow: log a purchase into the user's HMRC ledger and mark the deal bought."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)
    try:
        qty = max(int((quantity_bought or "1").strip() or 1), 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Quantity must be a whole number.")
    if qty > 9_999:
        raise HTTPException(status_code=400, detail="That is more units than one purchase can hold.")
    platform = target_exit_platform.strip()
    if platform and platform not in KNOWN_PLATFORMS:
        raise HTTPException(status_code=400, detail="Unknown exit platform.")

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        buy = _money(actual_buy_gbp, "buy price")
        name = " ".join(title.split())[:300] or deal.title
        paid = buy if buy is not None else deal.buy_price_gbp
        mailed = emailed_before(db, user.id, deal, qty, paid) if name == deal.title and not order_number.strip() else None
        if mailed is not None:  # the shop's e-mail was quicker than the button: only what the user adds to it is new
            mailed.target_exit_platform = platform or deal.best_exit_platform or PLATFORMS[0]
            mailed.target_sell_gbp = _money(target_sell_gbp, "target price") or mailed.target_sell_gbp
            mailed.cashback_earned_gbp = _money(cashback_earned_gbp, "cashback") or mailed.cashback_earned_gbp
            mailed.deal_id = mailed.deal_id or deal.id
            if buy is not None and abs(buy - deal.buy_price_gbp) > 0.005 and buy != mailed.actual_buy_gbp:  # the form starts with the deal's price: this one was typed
                mailed.printed_unit_gbp = mailed.printed_unit_gbp or mailed.actual_buy_gbp  # another e-mail about this order is known by the shop's price
                mailed.actual_buy_gbp = buy
            booked = mailed.actual_buy_gbp
            get_state(db, user.id, deal.id, create=True).status = "bought"
            shop, entry_id = mailed.retailer or "the shop", mailed.id
            db.commit()
        else:
            entry_id = None
    if entry_id is not None:
        await request.app.state.holdings_check.first_look(entry_id)
        if next_url == "/holdings" and not request.headers.get("hx-request"):
            return RedirectResponse("/holdings", status_code=303)
        return _render_card(request, user, deal_id, said=f"This was in your ledger already, from the e-mail of {shop}, at £{booked:.2f} each. Did you buy another one? Then press Bought again.")

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        entry = LedgerEntry(
            user_id=user.id,
            deal_id=deal.id,
            title=name,
            retailer=" ".join(retailer.split())[:160] or deal.retailer,
            sku=deal.sku if deal.sku != "N/A" and name == deal.title else "",
            quantity_bought=qty,
            target_sell_gbp=_money(target_sell_gbp, "target price") or None,
            actual_buy_gbp=paid,
            cashback_earned_gbp=_money(cashback_earned_gbp, "cashback") or 0.0,
            target_exit_platform=platform or (deal.best_exit_platform or ""),
            order_number=order_number.strip()[:120],
            source="scan" if deal.owner_user_id == user.id else "manual",
        )
        db.add(entry)
        state = get_state(db, user.id, deal.id, create=True)
        state.status = "bought"
        db.commit()
        entry_id = entry.id
    await request.app.state.holdings_check.first_look(entry_id)  # the filled-in target is today's price: no alert about that
    if next_url == "/holdings" and not request.headers.get("hx-request"):  # the form sent without scripts
        return RedirectResponse("/holdings", status_code=303)
    return _render_card(request, user, deal_id)


def _what_was_sold(rows: list[LedgerEntry], price: float, left: int) -> str:
    """The oldest one you hold is sold first, and it may have come from another deal, so the card says which one it was."""
    count, first = sum(e.quantity_bought for e in rows), rows[0]
    where = f" from {first.retailer}" if first.retailer else ""
    made = sum(e.realized_profit_gbp or 0.0 for e in rows)
    return (f"Sold {count} for £{price:.2f}{' each' if count > 1 else ''}: the {'ones' if count > 1 else 'one'} you bought first, on "
            f"{uk_day(first.bought_at):%-d %b %Y}{where} for £{first.actual_buy_gbp:.2f}. "
            + (f"Profit £{made:.2f}." if made >= 0 else f"Loss £{-made:.2f}.")
            + (f" You still hold {left}." if left else ""))


@router.post("/deals/{deal_id}/profit", response_class=HTMLResponse)
@once
async def update_deal_profit(
    deal_id: str,
    request: Request,
    actual_buy_gbp: str = Form(default=""),
    actual_sell_gbp: str = Form(default=""),
    realized_profit_gbp: str = Form(default=""),
):
    """Log what the deal sold for, or put right what its sales made in all. A profit without a sale would leave the item in
    stock and the sale out of the tax figures, so that is not taken."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)

    buy_val = _money(actual_buy_gbp, "price you paid")
    sell_val = _money(actual_sell_gbp, "price it sold for")
    profit_val = _opt_float(realized_profit_gbp)
    if profit_val is not None and not abs(profit_val) <= 1_000_000:
        raise HTTPException(status_code=400, detail="The profit must be an amount in pounds.")

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        entries = list(db.execute(select(LedgerEntry).where(LedgerEntry.user_id == user.id, LedgerEntry.deal_id == deal.id)
                                  .order_by(LedgerEntry.id.desc())).scalars())
        entry, rows = entries[0] if entries else None, [e for e in entries if e.is_sold]
        said, from_this_deal = "", True
        if profit_val is not None and sell_val is None and not rows:
            raise HTTPException(status_code=400, detail="Please give the price it sold for. The profit, your stock and the tax figures follow from it.")
        if entry is None:
            bought = LedgerEntry(
                user_id=user.id,
                deal_id=deal.id,
                title=deal.title,
                retailer=deal.retailer,
                sku=deal.sku if deal.sku != "N/A" else "",
                actual_buy_gbp=buy_val if buy_val is not None else deal.buy_price_gbp,
                target_exit_platform=deal.best_exit_platform or "",
            )
            held = stock.lots(db, bought) if sell_val is not None and buy_val is None else []
            if held:  # the product is in stock already, bought elsewhere: no second purchase of it
                entry, from_this_deal = held[0], False
            else:
                entry = bought
                db.add(entry)
                db.flush()
        elif buy_val is not None:
            entry.actual_buy_gbp = buy_val

        if sell_val is not None:
            runtime = get_or_create_runtime_settings(db, request.app.state.settings, user.id)
            if entry.is_sold:  # the same sale, with its price put right
                platform = entry.target_exit_platform if entry.target_exit_platform in KNOWN_PLATFORMS else PLATFORMS[0]
                rows = stock.record(db, stock.sale_rows(db, entry), runtime, price=sell_val, when=entry.sold_at, platform=platform).rows
            else:
                rows = stock.sell(db, entry, runtime, price=sell_val, when=utcnow(), units=None if from_this_deal else 1).rows
                said = _what_was_sold(rows, sell_val, sum(e.quantity_bought for e in stock.lots(db, rows[0])))
        if profit_val is not None:
            stock.correct_profit(rows, profit_val)

        if from_this_deal:
            state = get_state(db, user.id, deal.id, create=True)
            if state.status in ("new", "watching"):
                state.status = "bought"
        db.commit()
    return _render_card(request, user, deal_id, said)


def _payout_context(deal: Deal, runtime_settings, cashback_pct: float) -> dict:
    from app.services.postage import with_postage

    sized = with_postage(runtime_settings, deal.title, deal.buy_price_gbp, deal.category)
    matrix = compute_payout_matrix(deal.buy_price_gbp, deal.avg_sold_price_gbp, FeeConfig.from_settings(sized), cashback_pct,
                                   vinted_price_gbp=deal.vinted_price_gbp)
    return {"deal": deal, "matrix": matrix}


@router.get("/reports/{report_id}", response_class=HTMLResponse)
def deal_report_page(report_id: str, request: Request):
    user, is_guest = _viewer(request)

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, report_id)
        attach_user_state(db, user, [deal])
        runtime_settings = _runtime_settings_for(db, request, user, is_guest)
    hold = None if (is_guest or not getattr(request.app.state.settings, "long_term_holds_enabled", False)) else request.app.state.long_holds.for_deal(request.app.state.session_factory, user.id, runtime_settings, deal)

    try:
        sources = [s for s in json.loads(deal.sources_json or "[]") if isinstance(s, dict) and web_link(str(s.get("url") or ""))]
    except json.JSONDecodeError:
        sources = []

    total_rev = max(deal.avg_sold_price_gbp, 0.01)
    bar = {
        "buy_pct": min(100.0, round((deal.buy_price_gbp / total_rev) * 100.0, 1)),
        "fee_pct": min(100.0, round((deal.fee_amount_gbp / total_rev) * 100.0, 1)),
        "ship_pct": min(100.0, round((deal.shipping_gbp / total_rev) * 100.0, 1)),
        "profit_pct": max(0.0, min(100.0, round((max(deal.net_profit_gbp, 0.0) / total_rev) * 100.0, 1))),
    }
    stack = None if is_guest else stack_of(deal, user.id)
    cashback_pct = deal.user_cashback_pct if deal.user_cashback_pct is not None else stack.pct if stack else runtime_settings.default_cashback_pct

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="report.html",
        context={
            "deal": deal,
            "sources": sources,
            "margin_bar": bar,
            "hold": hold,
            "category_labels": CATEGORY_LABELS,
            "exit_platforms": PLATFORMS,
            "deep_links": uk_deep_links(deal),
            "cashback_pct": cashback_pct or 0.0,
            "current_user": None if is_guest else user,
            "is_guest": is_guest,
            "active_nav": "feed",
            "can_reanalyze": (not is_guest) and _can_reanalyze(user, deal),
            "reanalysis": _reanalysis_state(request, report_id),
            **_payout_context(deal, runtime_settings, cashback_pct or 0.0),
        },
    )


def _reanalysis_state(request: Request, report_id: str) -> dict | None:
    state = getattr(request.app.state, "reanalyzing", {}).get(report_id)
    if not state:
        return None
    if state.get("done"):
        request.app.state.reanalyzing.pop(report_id, None)  # show the result once
    return {k: v for k, v in state.items() if k != "task"}


def _can_reanalyze(user: User, deal: Deal) -> bool:
    return bool(deal.raw_text or deal.buy_url) and (user.is_admin or (deal.owner_user_id is not None and deal.owner_user_id == user.id))


@router.post("/reports/{report_id}/reanalyze")
async def reanalyze_report(report_id: str, request: Request):
    """Re-run research (photo identification, bundle split, comps) for one deal, in the background."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, report_id)
        allowed = _can_reanalyze(user, deal)
    if not allowed:
        raise HTTPException(status_code=403, detail="Only the admin (or the scan's owner) can re-run research.")

    running: dict = request.app.state.reanalyzing
    if report_id not in running or running[report_id].get("done"):
        running[report_id] = {"done": False, "message": ""}

        async def _run() -> None:
            try:
                ok, message = await reanalyze_deal(
                    request.app.state.research_engine, request.app.state.session_factory, request.app.state.settings, report_id
                )
            except Exception as exc:  # surfaced on the report page
                ok, message = False, f"Re-analysis failed: {exc.__class__.__name__}"
            running[report_id] = {"done": True, "ok": ok, "message": message}

        running[report_id]["task"] = asyncio.create_task(_run())
    return RedirectResponse(f"/reports/{report_id}", status_code=303)


@router.post("/reports/{report_id}/payout", response_class=HTMLResponse)
async def recalc_payout_matrix(report_id: str, request: Request, cashback_pct: str = Form(default="0")):
    """HTMX: recalculate the selling-route matrix with a Cashback / Voucher % boost and remember it for this user."""
    user, is_guest = _viewer(request)
    try:
        pct = float((cashback_pct or "0").strip().rstrip("%") or 0)
    except ValueError:
        raise HTTPException(status_code=400, detail="Cashback % must be a number.")
    pct = min(max(pct, 0.0), 100.0)

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, report_id)
        runtime_settings = _runtime_settings_for(db, request, user, is_guest)
        if not is_guest:
            state = get_state(db, user.id, deal.id, create=True)
            state.cashback_pct = pct
            db.commit()

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="partials/payout_matrix.html",
        context=_payout_context(deal, runtime_settings, pct),
    )
