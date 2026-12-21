"""Web Dashboard (/), Flip Type Sections, per-user workflow, Deal Reports (/reports/{id}) and the HTMX Payout Matrix."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import selectinload

from app.auth import get_current_user, guest_user, login_redirect
from app.models import Deal, LedgerEntry, User, UserDealState
from app.services.links import uk_deep_links
from app.services.normalizer import CATEGORY_LABELS
from app.services.payouts import PLATFORMS, FeeConfig, compute_payout_matrix, net_profit_for_platform
from app.services.user_state import attach_user_state, get_state, get_visible_deal, utcnow, visible_to
from app.services.link_checker import DEAD_STATUSES
from app.services.worker import _new_settings_row, get_or_create_runtime_settings, reanalyze_deal

router = APIRouter(tags=["dashboard"])

VALID_FILTERS = {"all", "gems", "high_roi", "near_miss", "disqualified", "bought", "passed", "watching", "scans", "gone"}
# Your own lists keep deals even after their buy link sells out or ends; the shared feed drops them
PERSONAL_FILTERS = {"bought", "passed", "watching", "scans"}
ADMIN_FILTERS = {"gone"}
VALID_CATEGORIES = {"all", "trading_cards", "clothes", "lego_toys", "vinted", "retail_tech", "other"}
VALID_SORTS = {"newest", "profit", "roi"}
VALID_STATUSES = {"new", "watching", "bought", "passed"}

SECTION_ORDER = ["trading_cards", "clothes", "lego_toys", "retail_tech", "other"]


def _query_deals(
    db, user: User, *, active_filter: str, active_category: str, sort_by: str, search_q: str, hide_disqualified: bool = False,
    profit_bar: float = 0.0,
):
    query = select(Deal).options(selectinload(Deal.comps)).where(visible_to(user.id))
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

    if active_filter == "high_roi":
        query = query.where(Deal.qualified.is_(True))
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

    cleaned_q = (search_q or "").strip()
    if cleaned_q:
        like = f"%{cleaned_q}%"
        query = query.where(
            or_(
                Deal.title.ilike(like),
                Deal.brand.ilike(like),
                Deal.sku.ilike(like),
                Deal.retailer.ilike(like),
                Deal.channel_name.ilike(like),
            )
        )

    if sort_by == "profit":
        query = query.order_by(desc(Deal.net_profit_gbp), desc(Deal.ingested_at))
    elif sort_by == "roi":
        query = query.order_by(desc(Deal.net_roi_pct), desc(Deal.ingested_at))
    else:
        query = query.order_by(desc(Deal.ingested_at))

    return db.execute(query.limit(120)).scalars().all()


def _group_deals_into_sections(deals: list[Deal]) -> list[dict]:
    buckets: OrderedDict[str, list[Deal]] = OrderedDict((k, []) for k in SECTION_ORDER)
    for d in deals:
        key = d.category if d.category in buckets else "other"
        buckets[key].append(d)

    sections: list[dict] = []
    for key, items in buckets.items():
        if not items:
            continue
        icon, label = CATEGORY_LABELS.get(key, ("📦", "Other Flips"))
        sections.append({"key": key, "icon": icon, "label": label, "count": len(items), "deals": items})
    return sections


HIDE_DQ_COOKIE = "hide_dq"
GUEST_FILTERS = {"all", "high_roi", "gems", "near_miss", "disqualified"}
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
        deals = list(
            _query_deals(db, user, active_filter=active_filter, active_category=active_category, sort_by=active_sort, search_q=q,
                         hide_disqualified=hide_disqualified,
                         profit_bar=float(getattr(runtime_settings, "min_net_profit_gbp", 0) or 0))
        )
        attach_user_state(db, user, deals)

        vis = and_(visible_to(user.id), Deal.link_status.notin_(DEAD_STATUSES), Deal.status != "passed")
        gone_count = (
            db.execute(select(func.count(Deal.id)).where(Deal.link_status.in_(DEAD_STATUSES))).scalar_one()
            if (not is_guest and user.is_admin) else 0
        )
        total_count = db.execute(select(func.count(Deal.id)).where(vis)).scalar_one()
        qualified_count = db.execute(select(func.count(Deal.id)).where(vis, Deal.qualified.is_(True))).scalar_one()
        bought_count = db.execute(
            select(func.count(UserDealState.id)).where(UserDealState.user_id == user.id, UserDealState.status == "bought")
        ).scalar_one()
        realized_total = db.execute(
            select(func.coalesce(func.sum(LedgerEntry.realized_profit_gbp), 0.0)).where(LedgerEntry.user_id == user.id)
        ).scalar_one() or 0.0

        cat_rows = db.execute(select(Deal.category, func.count(Deal.id)).where(vis).group_by(Deal.category)).all()
        cat_counts = {row[0]: int(row[1]) for row in cat_rows}
        cat_counts["vinted"] = int(
            db.execute(select(func.count(Deal.id)).where(vis, Deal.source_platform == "vinted")).scalar_one()
        )
        cat_counts["all"] = int(total_count)

    sections = _group_deals_into_sections(deals) if active_category == "all" else []

    response = request.app.state.templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "deals": deals,
            "sections": sections,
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
            "active_nav": "feed",
        },
    )
    if hide_dq in ("0", "1"):
        response.set_cookie(HIDE_DQ_COOKIE, hide_dq, max_age=365 * 86400, samesite="lax", httponly=True)
    return response


def _render_card(request: Request, user: User, deal_id: str) -> HTMLResponse:
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        attach_user_state(db, user, [deal])
    return request.app.state.templates.TemplateResponse(
        request=request, name="partials/deal_card.html", context=_card_context(user, deal)
    )


def _opt_float(raw: str, *, field: str = "value") -> float | None:
    cleaned = (raw or "").strip().replace("£", "").replace(",", "")
    if not cleaned:
        return None
    try:
        return round(float(cleaned), 2)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid numeric {field}: {cleaned}")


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


@router.post("/deals/{deal_id}/dead", response_class=HTMLResponse)
async def report_dead_link(deal_id: str, request: Request):
    """The Buy link doesn't work: move the deal to another shop that had it, or take it off the feed for everyone."""
    return await _retire_deal(deal_id, request, "reported dead by hand", "expired")


@router.post("/deals/{deal_id}/out-of-stock", response_class=HTMLResponse)
async def report_out_of_stock(deal_id: str, request: Request):
    """The shop has sold out: move the deal to another shop that had it, or take it off the feed for everyone."""
    return await _retire_deal(deal_id, request, "reported out of stock by hand", "sold")


async def _retire_deal(deal_id: str, request: Request, detail: str, status: str):
    from app.services.dead_links import retire

    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)
    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        if not (user.is_admin or (deal.owner_user_id is not None and deal.owner_user_id == user.id)):
            raise HTTPException(status_code=403, detail="Only the admin can retire a shared deal.")
        runtime = get_or_create_runtime_settings(db, request.app.state.settings)
        retire(deal, detail, runtime, status=status)
        db.commit()
    return _render_card(request, user, deal_id)


@router.post("/deals/{deal_id}/bought", response_class=HTMLResponse)
async def log_deal_bought(
    deal_id: str,
    request: Request,
    quantity_bought: str = Form(default="1"),
    actual_buy_gbp: str = Form(default=""),
    cashback_earned_gbp: str = Form(default=""),
    target_exit_platform: str = Form(default=""),
    order_number: str = Form(default=""),
):
    """Bought workflow: log a purchase into the user's HMRC ledger and mark the deal bought."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)
    try:
        qty = max(int((quantity_bought or "1").strip() or 1), 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Quantity must be a whole number.")
    platform = target_exit_platform.strip()
    if platform and platform not in PLATFORMS:
        raise HTTPException(status_code=400, detail="Unknown exit platform.")

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        buy = _opt_float(actual_buy_gbp, field="buy price")
        db.add(
            LedgerEntry(
                user_id=user.id,
                deal_id=deal.id,
                title=deal.title,
                retailer=deal.retailer,
                sku=deal.sku if deal.sku != "N/A" else "",
                quantity_bought=qty,
                actual_buy_gbp=buy if buy is not None else deal.buy_price_gbp,
                cashback_earned_gbp=_opt_float(cashback_earned_gbp, field="cashback") or 0.0,
                target_exit_platform=platform or (deal.best_exit_platform or ""),
                order_number=order_number.strip()[:120],
                source="scan" if deal.owner_user_id == user.id else "manual",
            )
        )
        state = get_state(db, user.id, deal.id, create=True)
        state.status = "bought"
        db.commit()
    return _render_card(request, user, deal_id)


@router.post("/deals/{deal_id}/profit", response_class=HTMLResponse)
async def update_deal_profit(
    deal_id: str,
    request: Request,
    actual_buy_gbp: str = Form(default=""),
    actual_sell_gbp: str = Form(default=""),
    realized_profit_gbp: str = Form(default=""),
):
    """Quick-log realized profit (or buy/sell) onto the user's latest ledger entry for this deal."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request, signup=True)

    buy_val = _opt_float(actual_buy_gbp)
    sell_val = _opt_float(actual_sell_gbp)
    profit_val = _opt_float(realized_profit_gbp)

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, deal_id)
        entry = db.execute(
            select(LedgerEntry)
            .where(LedgerEntry.user_id == user.id, LedgerEntry.deal_id == deal.id)
            .order_by(LedgerEntry.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if entry is None:
            entry = LedgerEntry(
                user_id=user.id,
                deal_id=deal.id,
                title=deal.title,
                retailer=deal.retailer,
                sku=deal.sku if deal.sku != "N/A" else "",
                actual_buy_gbp=buy_val if buy_val is not None else deal.buy_price_gbp,
                target_exit_platform=deal.best_exit_platform or "",
            )
            db.add(entry)
        elif buy_val is not None:
            entry.actual_buy_gbp = buy_val

        if sell_val is not None:
            entry.actual_sell_gbp = sell_val
            entry.sold_at = entry.sold_at or utcnow()
        if profit_val is not None:
            entry.realized_profit_gbp = profit_val
        elif sell_val is not None:
            entry.realized_profit_gbp = _realized_for_entry(entry, get_or_create_runtime_settings(db, request.app.state.settings, user.id))

        state = get_state(db, user.id, deal.id, create=True)
        if state.status in ("new", "watching"):
            state.status = "bought"
        db.commit()
    return _render_card(request, user, deal_id)


def _realized_for_entry(entry: LedgerEntry, runtime_settings) -> float:
    platform = entry.target_exit_platform if entry.target_exit_platform in PLATFORMS else PLATFORMS[0]
    per_unit = net_profit_for_platform(
        platform,
        buy_gbp=entry.actual_buy_gbp,
        sell_gbp=entry.actual_sell_gbp or 0.0,
        cfg=FeeConfig.from_settings(runtime_settings),
    )
    return round(per_unit * entry.quantity_bought + entry.cashback_earned_gbp, 2)


def _payout_context(deal: Deal, runtime_settings, cashback_pct: float) -> dict:
    from app.services.postage import with_postage

    sized = with_postage(runtime_settings, deal.title, deal.buy_price_gbp, deal.category)
    matrix = compute_payout_matrix(deal.buy_price_gbp, deal.avg_sold_price_gbp, FeeConfig.from_settings(sized), cashback_pct,
                                   vinted_price_gbp=deal.vinted_price_gbp)
    return {"deal": deal, "matrix": matrix}


@router.get("/reports/{report_id}", response_class=HTMLResponse)
async def deal_report_page(report_id: str, request: Request):
    user, is_guest = _viewer(request)

    with request.app.state.session_factory() as db:
        deal = get_visible_deal(db, user, report_id)
        attach_user_state(db, user, [deal])
        runtime_settings = _runtime_settings_for(db, request, user, is_guest)

    try:
        sources = json.loads(deal.sources_json or "[]")
    except json.JSONDecodeError:
        sources = []

    total_rev = max(deal.avg_sold_price_gbp, 0.01)
    bar = {
        "buy_pct": min(100.0, round((deal.buy_price_gbp / total_rev) * 100.0, 1)),
        "fee_pct": min(100.0, round((deal.fee_amount_gbp / total_rev) * 100.0, 1)),
        "ship_pct": min(100.0, round((deal.shipping_gbp / total_rev) * 100.0, 1)),
        "profit_pct": max(0.0, min(100.0, round((max(deal.net_profit_gbp, 0.0) / total_rev) * 100.0, 1))),
    }
    cashback_pct = deal.user_cashback_pct if deal.user_cashback_pct is not None else runtime_settings.default_cashback_pct

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="report.html",
        context={
            "deal": deal,
            "sources": sources,
            "margin_bar": bar,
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
    """HTMX: recalculate the 4-platform matrix with a Cashback / Voucher % boost and remember it for this user."""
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
