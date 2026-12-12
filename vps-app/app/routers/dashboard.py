"""Web Dashboard (/), separated Flip Type Sections, Sold Comps modal data, and Deal Reports (/reports/{id})."""

from __future__ import annotations

import json
from collections import OrderedDict

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import selectinload

from app.auth import is_authenticated, login_redirect
from app.models import Deal
from app.services.normalizer import CATEGORY_LABELS
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["dashboard"])

VALID_FILTERS = {"all", "high_roi", "disqualified", "bought", "passed", "watching"}
VALID_CATEGORIES = {"all", "trading_cards", "clothes", "lego_toys", "vinted", "retail_tech", "other"}
VALID_SORTS = {"newest", "profit", "roi"}
VALID_STATUSES = {"new", "watching", "bought", "passed"}

SECTION_ORDER = ["trading_cards", "clothes", "lego_toys", "retail_tech", "other"]


def _query_deals(db, *, active_filter: str, active_category: str, sort_by: str, search_q: str):
    query = select(Deal).options(selectinload(Deal.comps))

    if active_filter == "high_roi":
        query = query.where(Deal.qualified.is_(True))
    elif active_filter == "disqualified":
        query = query.where(Deal.qualified.is_(False))
    elif active_filter in {"bought", "passed", "watching"}:
        query = query.where(Deal.status == active_filter)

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
        sections.append(
            {
                "key": key,
                "icon": icon,
                "label": label,
                "count": len(items),
                "deals": items,
            }
        )
    return sections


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
):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    active_filter = filter if filter in VALID_FILTERS else "all"
    active_category = category if category in VALID_CATEGORIES else "all"
    active_sort = sort if sort in VALID_SORTS else "newest"
    session_factory = request.app.state.session_factory

    with session_factory() as db:
        runtime_settings = get_or_create_runtime_settings(db, settings)
        deals = _query_deals(
            db,
            active_filter=active_filter,
            active_category=active_category,
            sort_by=active_sort,
            search_q=q,
        )

        total_count = db.execute(select(func.count(Deal.id))).scalar_one()
        qualified_count = db.execute(select(func.count(Deal.id)).where(Deal.qualified.is_(True))).scalar_one()
        bought_count = db.execute(select(func.count(Deal.id)).where(Deal.status == "bought")).scalar_one()
        realized_total = (
            db.execute(select(func.coalesce(func.sum(Deal.realized_profit_gbp), 0.0))).scalar_one() or 0.0
        )

        cat_rows = db.execute(select(Deal.category, func.count(Deal.id)).group_by(Deal.category)).all()
        cat_counts = {row[0]: int(row[1]) for row in cat_rows}
        vinted_count = db.execute(select(func.count(Deal.id)).where(Deal.source_platform == "vinted")).scalar_one()
        cat_counts["vinted"] = int(vinted_count)
        cat_counts["all"] = int(total_count)

    sections = _group_deals_into_sections(deals) if active_category == "all" else []

    templates = request.app.state.templates
    return templates.TemplateResponse(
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
            "stats": {
                "total": total_count,
                "qualified": qualified_count,
                "bought": bought_count,
                "realized_total": round(float(realized_total), 2),
            },
            "runtime_settings": runtime_settings,
            "active_nav": "feed",
        },
    )


@router.post("/deals/{deal_id}/status", response_class=HTMLResponse)
async def update_deal_status(
    deal_id: str,
    request: Request,
    status_value: str = Form(..., alias="status"),
):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    cleaned = status_value.strip().lower()
    if cleaned not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid deal status.")

    session_factory = request.app.state.session_factory
    with session_factory() as db:
        deal = db.execute(
            select(Deal).options(selectinload(Deal.comps)).where(Deal.id == deal_id)
        ).scalar_one_or_none()
        if deal is None:
            raise HTTPException(status_code=404, detail="Deal not found.")
        deal.status = cleaned
        db.commit()
        db.refresh(deal)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="partials/deal_card.html",
        context={"deal": deal, "category_labels": CATEGORY_LABELS},
    )


@router.post("/deals/{deal_id}/profit", response_class=HTMLResponse)
async def update_deal_profit(
    deal_id: str,
    request: Request,
    actual_buy_gbp: str = Form(default=""),
    actual_sell_gbp: str = Form(default=""),
    realized_profit_gbp: str = Form(default=""),
):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    def _opt_float(raw: str) -> float | None:
        cleaned = (raw or "").strip()
        if not cleaned:
            return None
        try:
            return round(float(cleaned), 2)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid numeric value: {cleaned}")

    buy_val = _opt_float(actual_buy_gbp)
    sell_val = _opt_float(actual_sell_gbp)
    profit_val = _opt_float(realized_profit_gbp)

    session_factory = request.app.state.session_factory
    with session_factory() as db:
        deal = db.execute(
            select(Deal).options(selectinload(Deal.comps)).where(Deal.id == deal_id)
        ).scalar_one_or_none()
        if deal is None:
            raise HTTPException(status_code=404, detail="Deal not found.")

        deal.actual_buy_gbp = buy_val
        deal.actual_sell_gbp = sell_val
        if profit_val is not None:
            deal.realized_profit_gbp = profit_val
        elif buy_val is not None and sell_val is not None:
            est_fee = round(sell_val * (deal.fee_pct_used / 100.0), 2)
            deal.realized_profit_gbp = round(sell_val - buy_val - est_fee - deal.shipping_gbp, 2)
        else:
            deal.realized_profit_gbp = None

        if deal.realized_profit_gbp is not None and deal.status == "new":
            deal.status = "bought"

        db.commit()
        db.refresh(deal)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="partials/deal_card.html",
        context={"deal": deal, "category_labels": CATEGORY_LABELS},
    )


@router.get("/reports/{report_id}", response_class=HTMLResponse)
async def deal_report_page(report_id: str, request: Request):
    settings = request.app.state.settings
    if not is_authenticated(request, settings.session_secret):
        return login_redirect(request)

    session_factory = request.app.state.session_factory
    with session_factory() as db:
        deal = db.execute(
            select(Deal).options(selectinload(Deal.comps)).where(Deal.id == report_id)
        ).scalar_one_or_none()

    if deal is None:
        raise HTTPException(status_code=404, detail="Deal report not found.")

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

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="report.html",
        context={
            "deal": deal,
            "sources": sources,
            "margin_bar": bar,
            "category_labels": CATEGORY_LABELS,
            "active_nav": "feed",
        },
    )
