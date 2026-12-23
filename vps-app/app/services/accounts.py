"""The figures for a tax return, from the ledger: sales, what the sold units cost (first in, first out), other costs, and stock.

* Unsold stock is an asset at what it cost, never a cost of the month it was bought in.
* The trading allowance (£1,000 a tax year) OR the real costs come off the sales, never both; both are worked out.
* Miles are counted at HMRC's flat rate for a car or van: 45p, 55p from 6 April 2026, and 25p after 10,000 miles in a tax year.
* Sole traders are on the cash basis unless they choose otherwise, where stock counts when it is paid for. That figure is shown
  beside the main one, so an accountant can use either.

Estimates of a tax position, not tax advice.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Iterable

from app.models import LedgerEntry, LedgerExpense
from app.services.stock import sale_costs
from app.services.tax import parse_tax_year_label, tax_year_bounds, tax_year_start_year, trading_allowance_gbp

PACKAGING, POSTAGE, MILEAGE, SUBSCRIPTION, OTHER = "packaging", "postage", "mileage", "subscription", "other"
CATEGORIES = {PACKAGING: "Packaging", POSTAGE: "Postage", MILEAGE: "Mileage", SUBSCRIPTION: "Subscriptions", OTHER: "Other costs"}
REPEATS = {"": "Once", "monthly": "Every month", "yearly": "Every year"}

MILES_AT_FULL_RATE = 10_000
MILE_RATE_FROM = ((date(2026, 4, 6), 0.55), (date.min, 0.45))
MILE_RATE_AFTER = 0.25


def day_of(value: datetime | date | None) -> date | None:
    if isinstance(value, datetime):
        return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)).date()
    return value


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str
    slug: str  # for a file name
    tax_year: int | None = None  # set when it is a whole tax year

    def has(self, day: date | None) -> bool:
        return day is not None and self.start <= day <= self.end


def tax_year_period(start_year: int) -> Period:
    start, end = tax_year_bounds(start_year)
    label = f"{start_year}/{str(start_year + 1)[-2:]}"
    return Period(start, end, f"Tax year {label}", f"tax-year-{label.replace('/', '-')}", start_year)


def month_period(year: int, month: int) -> Period:
    start = date(year, month, 1)
    return Period(start, date(year, month, calendar.monthrange(year, month)[1]), start.strftime("%B %Y"), start.strftime("%Y-%m"))


def months_of(start_year: int, today: date | None = None) -> list[Period]:
    """The calendar months a tax year touches, newest first, up to this one."""
    today = today or date.today()
    months = [month_period(start_year + n // 12, n % 12 + 1) for n in range(3, 16)]  # April to the next April
    return [m for m in reversed(months) if m.start <= today] or months[:1]


def read_period(tax_year: str = "", month: str = "", today: date | None = None) -> Period:
    """The month when one is asked for ("2026-12"), otherwise the tax year ("2026/27"), otherwise this tax year."""
    if month:
        try:
            when = datetime.strptime(month[:7], "%Y-%m")
            if 2000 <= when.year <= 2100:
                return month_period(when.year, when.month)
        except ValueError:
            pass
        raise ValueError("Please pick a month.")
    year = parse_tax_year_label(tax_year) if tax_year else None
    return tax_year_period(year if year is not None and 2000 <= year <= 2100 else tax_year_start_year(today or date.today()))


# ---- costs that belong to no single sale -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Cost:
    """One payment, or one journey. A cost that repeats gives one of these for each time."""

    day: date
    category: str
    description: str
    amount: float
    miles: float | None = None
    expense_id: int | None = None


def _add_months(day: date, months: int) -> date:
    at = day.year * 12 + day.month - 1 + months
    year, month = at // 12, at % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def payments(expense: LedgerExpense, until: date) -> list[date]:
    """The days it was paid on up to ``until``: a monthly one on the same day of each month (the last one in a short month)."""
    step = {"monthly": 1, "yearly": 12}.get(expense.repeats or "", 0)
    until = min(until, expense.ends_on) if expense.ends_on else until
    if not step:
        return [expense.spent_on] if expense.spent_on <= until or not expense.ends_on else []
    out, n = [], 0
    while (day := _add_months(expense.spent_on, n * step)) <= until and n < 1200:
        out.append(day)
        n += 1
    return out


def mile_rate(day: date, before: float) -> float:
    return next(rate for since, rate in MILE_RATE_FROM if day >= since) if before < MILES_AT_FULL_RATE else MILE_RATE_AFTER


def costs(expenses: Iterable[LedgerExpense], today: date | None = None) -> list[Cost]:
    """Every payment and journey up to today, oldest first, with the miles turned into pounds."""
    today, out = today or date.today(), []
    for e in expenses:
        out += [Cost(day, e.category, e.description, e.amount_gbp, e.miles, e.id) for day in payments(e, today)]
    out.sort(key=lambda c: (c.day, c.expense_id or 0))
    driven: dict[int, float] = defaultdict(float)
    for i, c in enumerate(out):
        if c.category != MILEAGE:
            continue
        year, miles = tax_year_start_year(c.day), c.miles or 0.0
        full = max(0.0, min(miles, MILES_AT_FULL_RATE - driven[year]))  # one journey can cross the 10,000
        pounds = full * mile_rate(c.day, 0) + (miles - full) * MILE_RATE_AFTER
        driven[year] += miles
        out[i] = Cost(c.day, c.category, c.description, round(pounds, 2), miles, c.expense_id)
    return out


# ---- the figures -------------------------------------------------------------------------------------------------------------
@dataclass
class Statement:
    period: Period
    sales: float = 0.0  # gross receipts
    units_sold: int = 0
    cost_of_goods: float = 0.0
    selling_fees: float = 0.0
    postage: float = 0.0  # logged with the sales
    packaging: float = 0.0  # estimated for each sale
    overheads: dict[str, float] = field(default_factory=dict)  # by category
    miles: float = 0.0
    opening_stock: float = 0.0
    purchases: float = 0.0
    closing_stock: float = 0.0
    closing_units: int = 0

    @property
    def overheads_total(self) -> float:
        return round(sum(self.overheads.values()), 2)

    @property
    def gross_profit(self) -> float:
        return round(self.sales - self.cost_of_goods, 2)

    @property
    def costs_total(self) -> float:
        """Everything that may come off the sales."""
        return round(self.cost_of_goods + self.selling_fees + self.postage + self.packaging + self.overheads_total, 2)

    @property
    def net_profit(self) -> float:
        return round(self.sales - self.costs_total, 2)

    @property
    def cash_basis_profit(self) -> float:
        """Stock counted when it was paid for, not when it sold."""
        return round(self.net_profit + self.cost_of_goods - self.purchases, 2)

    # a whole tax year only
    @property
    def allowance(self) -> float | None:
        return trading_allowance_gbp(self.period.tax_year) if self.period.tax_year is not None else None

    @property
    def over_allowance(self) -> bool:
        return self.allowance is not None and self.sales > self.allowance

    @property
    def allowance_used_pct(self) -> float:
        return round(min(self.sales / self.allowance * 100, 999.0), 1) if self.allowance else 0.0

    @property
    def taxable_with_allowance(self) -> float:
        return round(max(0.0, self.sales - (self.allowance or 0.0)), 2)

    @property
    def taxable_with_costs(self) -> float:
        return max(0.0, self.net_profit)

    @property
    def taxable(self) -> float:
        """What is taxed the better way round: nothing while the sales are within the allowance."""
        return 0.0 if self.allowance is None or not self.over_allowance else min(self.taxable_with_allowance, self.taxable_with_costs)

    @property
    def better_with_costs(self) -> bool:
        return self.over_allowance and self.taxable_with_costs <= self.taxable_with_allowance


def _bought(e: LedgerEntry) -> date | None:
    """The day it was bought. Something sold "before" it was bought was entered late, so the sale's day is the latest it can be."""
    bought, sold = day_of(e.bought_at), day_of(e.sold_at) if e.is_sold else None
    return min(bought, sold) if bought and sold else bought or sold


def _packaging_logged(paid: list[Cost]) -> set[int]:
    """The tax years with packaging in the cost log. Boxes and tape are either logged when bought or estimated for each sale
    (Settings): never both, and the same way for the whole year, so that its months add up to it."""
    return {tax_year_start_year(c.day) for c in paid if c.category == PACKAGING and c.amount > 0}


def statement(entries: list[LedgerEntry], paid: list[Cost], period: Period) -> Statement:
    """``paid`` is ``costs(expenses)``."""
    s, logged = Statement(period), _packaging_logged(paid)
    for e in entries:
        bought, sold = _bought(e), day_of(e.sold_at) if e.is_sold else None
        if period.has(sold):
            fees, postage, packaging = sale_costs(e)
            s.sales += e.gross_sales_gbp
            s.units_sold += e.quantity_bought
            s.cost_of_goods += e.capital_gbp
            s.selling_fees += fees
            s.postage += postage
            s.packaging += 0.0 if tax_year_start_year(sold) in logged else packaging
        if period.has(bought):
            s.purchases += e.capital_gbp
        if bought and bought < period.start and (sold is None or sold >= period.start):
            s.opening_stock += e.capital_gbp
        if bought and bought <= period.end and (sold is None or sold > period.end):
            s.closing_stock += e.capital_gbp
            s.closing_units += e.quantity_bought
    by_category: dict[str, float] = defaultdict(float)
    for c in paid:
        if period.has(c.day):
            by_category[c.category] += c.amount
            s.miles += c.miles or 0.0
    s.overheads = {k: round(by_category[k], 2) for k in CATEGORIES if by_category.get(k)}
    for name in ("sales", "cost_of_goods", "selling_fees", "postage", "packaging", "miles", "opening_stock", "purchases", "closing_stock"):
        setattr(s, name, round(getattr(s, name), 2))
    return s


def by_month(entries: list[LedgerEntry], paid: list[Cost] | None = None, months: int = 12) -> list[dict]:
    """Each month with a sale or a cost in it, newest first: what the sold items cost, sold for and left, before and after overheads."""
    paid = paid or []
    keys = {(d.year, d.month) for d in [day_of(e.sold_at) for e in entries if e.is_sold] + [c.day for c in paid]}
    out = []
    for year, month in sorted(keys, reverse=True)[:months]:
        s = statement(entries, paid, month_period(year, month))
        profit = round(s.net_profit + s.overheads_total, 2)
        out.append({"month": s.period.slug, "label": s.period.start.strftime("%b %Y"), "items": s.units_sold, "spent": s.cost_of_goods,
                    "sales": s.sales, "profit": profit, "overheads": s.overheads_total, "net": s.net_profit,
                    "roi_pct": round(profit / s.cost_of_goods * 100, 1) if s.cost_of_goods > 0 else None})
    return out


# ---- the list behind the figures -----------------------------------------------------------------------------------------------
CSV_COLUMNS = ["date", "tax_year", "type", "description", "shop_or_platform", "reference", "quantity", "income_gbp", "cost_of_goods_gbp",
               "selling_fees_gbp", "postage_gbp", "packaging_gbp", "other_costs_gbp", "profit_gbp", "stock_at_cost_gbp", "bought_on", "miles", "note"]


def _label(day: date) -> str:
    start = tax_year_start_year(day)
    return f"{start}/{str(start + 1)[-2:]}"


def transactions(entries: list[LedgerEntry], paid: list[Cost], period: Period, today: date | None = None) -> list[dict]:
    """One row for each sale line and each cost in the period, then the stock held at its end. The columns add up to the statement."""
    logged, rows = _packaging_logged(paid), []
    for e in entries:
        sold = day_of(e.sold_at) if e.is_sold else None
        if not period.has(sold):
            continue
        fees, postage, packaging = sale_costs(e)
        packaging = 0.0 if tax_year_start_year(sold) in logged else packaging
        rows.append({"date": sold, "tax_year": _label(sold), "type": "Sale", "description": e.title, "shop_or_platform": e.target_exit_platform,
                     "reference": f"L{e.id}", "quantity": e.quantity_bought, "income_gbp": e.gross_sales_gbp, "cost_of_goods_gbp": e.capital_gbp,
                     "selling_fees_gbp": fees, "postage_gbp": postage, "packaging_gbp": packaging,
                     "profit_gbp": round(e.gross_sales_gbp - e.capital_gbp - fees - postage - packaging, 2), "bought_on": _bought(e),
                     "note": f"Bought from {e.retailer}" if e.retailer else ""})
    for c in paid:
        if period.has(c.day):
            rows.append({"date": c.day, "tax_year": _label(c.day), "type": CATEGORIES.get(c.category, "Other costs"), "description": c.description,
                         "reference": f"E{c.expense_id}", "other_costs_gbp": c.amount, "profit_gbp": -c.amount, "miles": c.miles})
    rows.sort(key=lambda r: (r["date"], r["reference"]))
    held, held_on = [], min(period.end, today or date.today())
    for e in entries:
        bought, sold = _bought(e), day_of(e.sold_at) if e.is_sold else None
        if bought and bought <= period.end and (sold is None or sold > period.end):
            held.append({"date": held_on, "tax_year": _label(held_on), "type": "Stock held (not a cost)", "description": e.title,
                         "shop_or_platform": e.retailer, "reference": f"L{e.id}", "quantity": e.quantity_bought, "stock_at_cost_gbp": e.capital_gbp,
                         "bought_on": bought, "note": ""})
    return rows + sorted(held, key=lambda r: (r["bought_on"], r["reference"]))


def csv_text(value) -> str:
    """A cell for a spreadsheet. Text that would run as a formula ("=...", "+...", "@...") is made plain text."""
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, (int, date)):
        return value.isoformat() if isinstance(value, date) else str(value)
    text = " ".join(str(value).replace("\x00", "").split())
    return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text
