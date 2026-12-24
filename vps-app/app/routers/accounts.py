"""Costs that belong to no single sale, and the accounts of a tax year or a month as a CSV and a PDF (services/accounts.py)."""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import date

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.auth import get_current_user, login_redirect
from app.models import LedgerEntry, LedgerExpense
from app.routers.holdings import day, number, once
from app.services.accounts import CATEGORIES, CSV_COLUMNS, MILEAGE, REPEATS, costs, csv_text, read_period, transactions
from app.services.accounts_pdf import accounts_pdf
from app.services.tax import uk_day, uk_today

router = APIRouter(tags=["ledger"])
MAX_EXPENSES = 5_000
MAX_REPEATING = 50  # each is counted out payment by payment on every page load
MAX_MILES = 2_000
BACK = "/ledger#costs"


def _own(db, user, expense_id: int) -> LedgerExpense:
    row = db.get(LedgerExpense, expense_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Cost not found.")
    return row


@router.post("/ledger/costs")
@once
async def add_cost(request: Request, category: str = Form(...), description: str = Form(default=""), amount_gbp: str = Form(default=""),
                   miles: str = Form(default=""), spent_on: str = Form(default=""), repeats: str = Form(default="")):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    if category not in CATEGORIES or repeats not in REPEATS:
        raise HTTPException(status_code=400, detail="Please pick what the cost was for.")
    driven = number(miles, "miles", top=MAX_MILES) if category == MILEAGE else None
    amount = number(amount_gbp, "amount") if category != MILEAGE else 0.0
    if category == MILEAGE and not driven:
        raise HTTPException(status_code=400, detail="Please give the miles you drove.")
    if category != MILEAGE and not amount:
        raise HTTPException(status_code=400, detail="Please give the amount.")
    when = uk_day(day(spent_on))
    with request.app.state.session_factory() as db:
        if db.query(LedgerExpense).filter_by(user_id=user.id).count() >= MAX_EXPENSES:
            raise HTTPException(status_code=400, detail="The cost log is full.")
        if repeats and db.query(LedgerExpense).filter(LedgerExpense.user_id == user.id, LedgerExpense.repeats != "").count() >= MAX_REPEATING:
            raise HTTPException(status_code=400, detail=f"At most {MAX_REPEATING} costs can repeat.")
        db.add(LedgerExpense(user_id=user.id, category=category, description=" ".join(description.split())[:200], amount_gbp=amount, miles=driven,
                             spent_on=when, repeats=repeats))
        db.commit()
    return RedirectResponse(url=BACK, status_code=303)


@router.post("/ledger/costs/{expense_id}/stop")
async def stop_cost(expense_id: int, request: Request):
    """No more payments from today. What was already paid stays in the accounts."""
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        row = _own(db, user, expense_id)
        if row.repeats and (row.ends_on is None or row.ends_on > uk_today()):
            row.ends_on = uk_today()
            db.commit()
    return RedirectResponse(url=BACK, status_code=303)


@router.post("/ledger/costs/{expense_id}/delete")
async def delete_cost(expense_id: int, request: Request):
    user = get_current_user(request)
    if user is None:
        return login_redirect(request)
    with request.app.state.session_factory() as db:
        db.delete(_own(db, user, expense_id))
        db.commit()
    return RedirectResponse(url=BACK, status_code=303)


async def _export(request: Request, user, tax_year: str, month: str, kind: str) -> Response:
    try:
        period = read_period(tax_year, month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def work() -> bytes:
        with request.app.state.session_factory() as db:
            entries = list(db.execute(select(LedgerEntry).where(LedgerEntry.user_id == user.id)).scalars())
            paid = costs(db.execute(select(LedgerExpense).where(LedgerExpense.user_id == user.id)).scalars())
        if kind == "pdf":
            return accounts_pdf(entries, paid, period)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(CSV_COLUMNS)
        writer.writerows([csv_text(row.get(name)) for name in CSV_COLUMNS] for row in transactions(entries, paid, period))
        return out.getvalue().encode("utf-8-sig")  # the mark tells Excel it is not old Windows text

    return Response(content=await asyncio.to_thread(work), media_type="application/pdf" if kind == "pdf" else "text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="resell-accounts-{period.slug}.{kind}"', "Cache-Control": "no-store"})


@router.get("/ledger/accounts.csv")
async def accounts_csv(request: Request, tax_year: str = "", month: str = ""):
    user = get_current_user(request)
    return login_redirect(request) if user is None else await _export(request, user, tax_year, month, "csv")


@router.get("/ledger/accounts.pdf")
async def accounts_as_pdf(request: Request, tax_year: str = "", month: str = ""):
    user = get_current_user(request)
    return login_redirect(request) if user is None else await _export(request, user, tax_year, month, "pdf")
