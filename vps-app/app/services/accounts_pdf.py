"""The accounts of a tax year or a month as a PDF an accountant can file (services/accounts.py works the figures out)."""

from __future__ import annotations

from datetime import date

from app.models import LedgerEntry
from app.services.accounts import CATEGORIES, Cost, Period, statement, transactions
from app.services.tax import uk_today
from app.services.pdf import HEIGHT, WIDTH, Pdf, fit, plain, wrap

LEFT, RIGHT, BOTTOM = 42.0, WIDTH - 42.0, HEIGHT - 52.0


def money(value: float) -> str:
    return f"{'-' if round(value, 2) < 0 else ''}£{abs(value):,.2f}"


class _Report:
    def __init__(self, title: str) -> None:
        self.pdf, self.y = Pdf(title), 54.0

    def room(self, height: float) -> bool:
        """Start a new page when that much no longer fits. True when it did."""
        if self.y + height <= BOTTOM:
            return False
        self.pdf.add_page()
        self.y = 54.0
        return True

    def heading(self, text: str) -> None:
        self.room(60)
        self.y += 14
        self.pdf.text(LEFT, self.y, text, 11, bold=True)
        self.y += 6
        self.pdf.line(LEFT, self.y, RIGHT, 0.55)
        self.y += 13

    def row(self, label: str, value: str, *, bold: bool = False, indent: float = 0) -> None:
        self.room(15)
        self.pdf.text(LEFT + indent, self.y, fit(plain(label), 9, 380 - indent, bold), 9, bold=bold)
        self.pdf.text(RIGHT, self.y, value, 9, bold=bold, right=True)
        self.y += 14

    def rule(self) -> None:
        self.pdf.line(LEFT, self.y - 9, RIGHT)
        self.y += 3

    def note(self, text: str) -> None:
        for line in wrap(plain(text), 8, RIGHT - LEFT):
            self.room(12)
            self.pdf.text(LEFT, self.y, line, 8, grey=0.35)
            self.y += 11
        self.y += 3

    def table(self, columns: list[tuple[str, float, bool]], rows: list[list[str]]) -> None:
        """``columns``: name, width, and whether it is a number (set to the right). The names come back on each page."""
        def names() -> None:
            self.pdf.box(LEFT, self.y - 10, RIGHT - LEFT, 14)
            self.cells(columns, [c[0] for c in columns], bold=True)

        self.room(40)
        names()
        for cells in rows:
            if self.room(12):
                names()
            self.cells(columns, cells)

    def cells(self, columns: list[tuple[str, float, bool]], cells: list[str], bold: bool = False) -> None:
        x = LEFT + 3
        for (_, width, number), cell in zip(columns, cells):
            shown = fit(plain(cell), 7.5, width - 5, bold)
            self.pdf.text(x + width - 6 if number else x, self.y, shown, 7.5, bold=bold, right=number)
            x += width
        self.y += 12


def accounts_pdf(entries: list[LedgerEntry], paid: list[Cost], period: Period, today: date | None = None) -> bytes:
    today = today or uk_today()
    s, rows = statement(entries, paid, period), transactions(entries, paid, period, today)
    r = _Report(f"Reselling accounts, {period.label}")
    r.pdf.text(LEFT, r.y, "Reselling accounts", 18, bold=True)
    r.y += 18
    dates = f"{period.start.strftime('%-d %B %Y')} to {period.end.strftime('%-d %B %Y')}"
    r.pdf.text(LEFT, r.y, f"{period.label} ({dates})" if period.tax_year is not None else dates, 10, grey=0.3)
    prepared = f"Prepared {today.strftime('%-d %B %Y')}"
    r.pdf.text(RIGHT, r.y, prepared + (", period not finished" if today < period.end else ""), 9, grey=0.3, right=True)
    r.y += 10

    r.heading("Profit")
    r.row(f"Sales ({s.units_sold} item{'' if s.units_sold == 1 else 's'})", money(s.sales))
    r.row("Cost of the items sold (first in, first out, after cashback)", money(-s.cost_of_goods))
    r.rule()
    r.row("Gross profit", money(s.gross_profit), bold=True)
    r.row("Selling fees", money(-s.selling_fees))
    r.row("Postage logged with the sales", money(-s.postage))
    if s.packaging:
        r.row("Packaging (estimated for each sale)", money(-s.packaging))
    for key, amount in s.overheads.items():
        extra = f" ({s.miles:,.0f} miles at HMRC's flat rate)" if key == "mileage" else ""
        r.row(f"{CATEGORIES[key]}{extra}", money(-amount))
    r.rule()
    r.row("Net profit", money(s.net_profit), bold=True)

    if s.allowance is not None:
        r.heading("Trading allowance")
        r.row("Sales before any costs", money(s.sales))
        r.row(f"Trading allowance for {period.label.split()[-1]}", money(s.allowance))
        if s.over_allowance:
            r.row("Taxable if the allowance is used instead of the costs", money(s.taxable_with_allowance), bold=not s.better_with_costs)
            r.row("Taxable if the real costs are used", money(s.taxable_with_costs), bold=s.better_with_costs)
        else:
            r.row("Taxable: nothing while the sales are within the allowance", money(0), bold=True)

    r.heading("Stock, at what it cost")
    r.row("Held at the start", money(s.opening_stock))
    r.row("Bought", money(s.purchases))
    r.row("Sold", money(-s.cost_of_goods))
    r.rule()
    held = min(period.end, today)
    r.row(f"Held on {held.strftime('%-d %B %Y')} ({s.closing_units} item{'' if s.closing_units == 1 else 's'})", money(s.closing_stock), bold=True)
    r.y += 4
    r.note("Unsold stock is not a cost of the period. On the cash basis, the usual way for a sole trader, stock counts when it is "
           f"paid for instead: the profit would be {money(s.cash_basis_profit)}. "
           + ("Packaging and postage may be estimates from the app's settings. " if s.packaging or s.postage else "")
           + "These are the user's own records, not tax advice.")

    sales = [x for x in rows if x["type"] == "Sale"]
    if sales:
        r.heading("Sales")
        r.table([("Date", 50, False), ("Item", 181, False), ("Bought", 50, False), ("Qty", 26, True), ("Sales", 54, True), ("Cost", 52, True),
                 ("Fees, post", 48, True), ("Profit", 50, True)],
                [[x["date"].strftime("%d %b %y"), x["description"], x["bought_on"].strftime("%d %b %y") if x["bought_on"] else "", str(x["quantity"]),
                  f"{x['income_gbp']:,.2f}", f"{x['cost_of_goods_gbp']:,.2f}", f"{x['selling_fees_gbp'] + x['postage_gbp'] + x['packaging_gbp']:,.2f}",
                  f"{x['profit_gbp']:,.2f}"] for x in sales])
    other = [x for x in rows if x.get("other_costs_gbp")]
    if other:
        r.heading("Other costs")
        r.table([("Date", 60, False), ("Kind", 90, False), ("What for", 260, False), ("Miles", 40, True), ("Cost", 61, True)],
                [[x["date"].strftime("%d %b %y"), x["type"], x["description"], f"{x['miles']:,.0f}" if x.get("miles") else "",
                  f"{x['other_costs_gbp']:,.2f}"] for x in other])
    stock = [x for x in rows if x["type"].startswith("Stock")]
    if stock:
        r.heading(f"Stock held on {held.strftime('%-d %B %Y')}")
        r.table([("Bought", 60, False), ("Item", 290, False), ("Shop", 80, False), ("Qty", 30, True), ("Cost", 51, True)],
                [[x["bought_on"].strftime("%d %b %y"), x["description"], x["shop_or_platform"], str(x["quantity"]),
                  f"{x['stock_at_cost_gbp']:,.2f}"] for x in stock])

    total = len(r.pdf.pages)
    for n in range(total):
        r.pdf.text(LEFT, HEIGHT - 30, f"Resell Intel, {period.label}", 7.5, grey=0.5, page=n)
        r.pdf.text(RIGHT, HEIGHT - 30, f"Page {n + 1} of {total}", 7.5, grey=0.5, right=True, page=n)
    return r.pdf.output()
