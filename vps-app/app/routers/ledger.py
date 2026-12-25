"""Tax-year-aware HMRC ledger (/ledger) with Capital Tied Up, Realized Net Profit, and user-scoped CSV export."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import Deal, LedgerEntry, LedgerExpense, User
from app.routers.holdings import number, once, units
from app.services import mail_queue, stock
from app.services.accounts import CATEGORIES, REPEATS, by_month, costs, csv_text, months_of, statement, tax_year_period
from app.services.payouts import PLATFORMS
from app.services.tax import (
    parse_tax_year_label,
    tax_year_bounds,
    tax_year_start_year,
    trading_allowance_gbp,
    uk_day,
    uk_tax_year_label,
    uk_today,
)
from app.services.worker import get_or_create_runtime_settings

router = APIRouter(tags=["ledger"])


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def compute_ledger_summary(entries: list[LedgerEntry], tax_year_start: int) -> dict:
    """Capital tied up (unsold), realized net profit (sold), and gross sales within the given UK tax year."""
    start, end = tax_year_bounds(tax_year_start)
    capital = 0.0
    realized_all = 0.0
    realized_ty = 0.0
    gross_ty = 0.0
    sold_count = 0
    open_count = 0
    for e in entries:
        if e.is_sold:
            sold_count += 1
            realized_all += e.realized_profit_gbp or 0.0
            sold_on = uk_day(e.sold_at)
            if start <= sold_on <= end:
                gross_ty += e.gross_sales_gbp
                realized_ty += e.realized_profit_gbp or 0.0
        else:
            open_count += 1
            capital += e.capital_gbp
    allowance = trading_allowance_gbp(tax_year_start)
    return {
        "tax_year": f"{tax_year_start}/{str(tax_year_start + 1)[-2:]}",
        "tax_year_start": start,
        "tax_year_end": end,
        "capital_tied_up_gbp": round(capital, 2),
        "realized_net_profit_gbp": round(realized_all, 2),
        "realized_tax_year_gbp": round(realized_ty, 2),
        "gross_sales_tax_year_gbp": round(gross_ty, 2),
        "trading_allowance_gbp": allowance,
        "allowance_used_pct": round(min(gross_ty / allowance * 100.0, 999.0), 1) if allowance else 0.0,
        "allowance_remaining_gbp": round(max(allowance - gross_ty, 0.0), 2),
        "over_allowance": gross_ty > allowance,
        "sold_count": sold_count,
        "open_count": open_count,
    }


def _history_links(request: Request, entries: list[LedgerEntry]) -> dict[int, str]:
    """{entry id: product page} for entries whose deal's page has at least two stored prices."""
    history = getattr(request.app.state, "price_history", None)
    deal_ids = [e.deal_id for e in entries if e.deal_id]
    if history is None or not deal_ids:
        return {}
    with request.app.state.session_factory() as db:
        urls = dict(db.execute(select(Deal.id, Deal.buy_url).where(Deal.id.in_(deal_ids[:300]))).all())
    return {e.id: urls[e.deal_id] for e in entries
            if e.deal_id in urls and urls[e.deal_id] and history.count(urls[e.deal_id]) >= 2}


def _user_entries(request: Request, user: User) -> list[LedgerEntry]:
    with request.app.state.session_factory() as db:
        return list(
            db.execute(
                select(LedgerEntry).where(LedgerEntry.user_id == user.id).order_by(LedgerEntry.bought_at.desc(), LedgerEntry.id.desc())
            ).scalars().all()
        )


def _selected_tax_year(raw: str) -> int:
    parsed = parse_tax_year_label(raw) if raw else None
    return parsed if parsed is not None and 2000 <= parsed <= 2100 else tax_year_start_year(uk_today())


def profit_by_channel(request: Request, entries: list[LedgerEntry]) -> list[dict]:
    """What the user actually made, by the Discord channel the deal came from (sold items only)."""
    from app.models import Deal

    sold = [e for e in entries if e.is_sold and e.realized_profit_gbp is not None]
    ids = {e.deal_id for e in sold if e.deal_id}
    channels: dict[str, str] = {}
    if ids:
        with request.app.state.session_factory() as db:
            channels = dict(db.execute(select(Deal.id, Deal.channel_name).where(Deal.id.in_(ids))).all())
    rows: dict[str, dict] = {}
    for e in sold:
        name = channels.get(e.deal_id or "", "") or "Other (scans, email imports)"
        row = rows.setdefault(name, {"channel": name, "items": 0, "profit": 0.0, "capital": 0.0})
        row["items"] += e.quantity_bought
        row["profit"] += float(e.realized_profit_gbp or 0)
        row["capital"] += e.capital_gbp
    out = sorted(rows.values(), key=lambda r: r["profit"], reverse=True)
    for r in out:
        r["roi_pct"] = round(r["profit"] / r["capital"] * 100, 1) if r["capital"] > 0 else None
        r["profit"], r["capital"] = round(r["profit"], 2), round(r["capital"], 2)
    return out


def _spent(paid: list) -> dict[int, float]:
    """{expense id: what it has come to so far}, over every payment of one that repeats."""
    out: dict[int, float] = {}
    for c in paid:
        out[c.expense_id] = round(out.get(c.expense_id, 0.0) + c.amount, 2)
    return out


@router.get("/ledger", response_class=HTMLResponse)
def ledger_page(request: Request, tax_year: str = ""):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    entries = _user_entries(request, user)
    with request.app.state.session_factory() as db:
        expenses = list(db.execute(select(LedgerExpense).where(LedgerExpense.user_id == user.id)
                                   .order_by(LedgerExpense.spent_on.desc(), LedgerExpense.id.desc())).scalars())
        price_check = mail_queue.to_check(db, user.id)
    paid = costs(expenses)
    ty_start = _selected_tax_year(tax_year)
    years = sorted(
        {tax_year_start_year(uk_today())} | {tax_year_start_year(c.day) for c in paid}
        | {tax_year_start_year(_aware(e.sold_at)) for e in entries if e.sold_at}
        | {tax_year_start_year(_aware(e.bought_at)) for e in entries if e.bought_at},
        reverse=True,
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="ledger.html",
        context={
            "entries": entries,
            "price_check": price_check,
            "summary": compute_ledger_summary(entries, ty_start),
            "by_channel": profit_by_channel(request, entries),
            "by_month": by_month(entries, paid),
            "accounts": statement(entries, paid, tax_year_period(ty_start)),
            "months": months_of(ty_start),
            "held": stock.held_together(entries),
            "expenses": expenses,
            "spent": _spent(paid),
            "cost_kinds": CATEGORIES,
            "repeats": REPEATS,
            "history_links": _history_links(request, entries),
            "tax_years": [f"{y}/{str(y + 1)[-2:]}" for y in years],
            "exit_platforms": PLATFORMS,
            "current_user": user,
            "active_nav": "ledger",
            "today": uk_today().isoformat(),
        },
    )


def _own(db, user, entry_id: int) -> LedgerEntry:
    entry = db.get(LedgerEntry, entry_id)
    if entry is None or entry.user_id != user.id:
        raise HTTPException(status_code=404, detail="Ledger entry not found.")
    return entry


@router.post("/ledger/{entry_id}/sold")
@once
async def ledger_mark_sold(
    entry_id: int,
    request: Request,
    actual_sell_gbp: str = Form(...),
    sold_at: str = Form(default=""),
    target_exit_platform: str = Form(default=""),
    quantity_sold: str = Form(default=""),
    sale_fees_gbp: str = Form(default=""),
    sale_postage_gbp: str = Form(default=""),
):
    """Sell some or all of a line. The units come out of the oldest purchase of that product first (services/stock.py)."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    try:
        sold_dt = datetime.fromisoformat(sold_at).replace(tzinfo=timezone.utc) if sold_at.strip() else datetime.now(timezone.utc)
        if not 2000 <= sold_dt.year <= 2100:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="Please check the date it was sold.")
    price = number(actual_sell_gbp, "price it sold for")
    if price is None:
        raise HTTPException(status_code=400, detail="Please give the price it sold for.")

    with request.app.state.session_factory() as db:
        entry = _own(db, user, entry_id)
        try:
            stock.sell(db, entry, get_or_create_runtime_settings(db, request.app.state.settings, user.id), price=price, when=sold_dt,
                       units=units(quantity_sold) if quantity_sold.strip() else None, platform=target_exit_platform,
                       fees=number(sale_fees_gbp, "fees"), postage=number(sale_postage_gbp, "postage"))
        except stock.NotEnoughStock as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        db.commit()
    return RedirectResponse(url="/ledger", status_code=303)


@router.post("/ledger/{entry_id}/unsold")
async def ledger_undo_sale(entry_id: int, request: Request):
    """A sale logged by mistake, or an item that came back: hold it again."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        entry = _own(db, user, entry_id)
        if entry.is_sold:
            stock.undo(db, entry)
            db.commit()
    return RedirectResponse(url="/ledger", status_code=303)


@router.post("/ledger/{entry_id}/delete")
async def ledger_delete(entry_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        db.delete(_own(db, user, entry_id))
        db.commit()
    return RedirectResponse(url="/ledger", status_code=303)


CSV_COLUMNS = [
    "entry_id", "uk_tax_year_sold", "trading_allowance_gbp", "bought_at", "sold_at", "title", "retailer", "sku",
    "order_number", "quantity_bought", "actual_buy_gbp_per_unit", "total_cost_gbp", "cashback_earned_gbp",
    "target_exit_platform", "actual_sell_gbp_per_unit", "gross_sales_gbp", "realized_net_profit_gbp", "source", "deal_id",
]


@router.get("/ledger/export.csv")
async def ledger_export_csv(request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    entries = _user_entries(request, user)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for e in sorted(entries, key=lambda x: (_aware(x.bought_at) or datetime.min.replace(tzinfo=timezone.utc), x.id)):
        sold = _aware(e.sold_at)
        ty_label = uk_tax_year_label(sold) if sold else ""
        writer.writerow([
            e.id,
            ty_label,
            f"{trading_allowance_gbp(tax_year_start_year(sold)):.2f}" if sold else "",
            uk_day(e.bought_at).isoformat() if e.bought_at else "",
            uk_day(sold).isoformat() if sold else "",
            csv_text(e.title),
            csv_text(e.retailer),
            csv_text(e.sku),
            csv_text(e.order_number),
            e.quantity_bought,
            f"{e.actual_buy_gbp:.2f}",
            f"{e.actual_buy_gbp * e.quantity_bought:.2f}",
            f"{e.cashback_earned_gbp:.2f}",
            e.target_exit_platform,
            f"{e.actual_sell_gbp:.2f}" if e.actual_sell_gbp is not None else "",
            f"{e.gross_sales_gbp:.2f}" if e.is_sold else "",
            f"{e.realized_profit_gbp:.2f}" if e.realized_profit_gbp is not None else "",
            e.source,
            e.deal_id or "",
        ])
    filename = f"resell-intel-ledger-{uk_today().isoformat()}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
