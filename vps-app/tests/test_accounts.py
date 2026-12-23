"""Stock sold first in, first out, the figures for a tax return, other costs, and the accountant's CSV and PDF."""

from __future__ import annotations

import csv
import io
import re
import zlib
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import AppSettings, Deal, LedgerEntry, LedgerExpense
from app.services import stock
from app.services.accounts import (by_month, costs, csv_text, month_period, months_of, payments, read_period, statement, tax_year_period,
                                   transactions)
from app.services.accounts_pdf import accounts_pdf
from app.services.payouts import EBAY_BUSINESS, EBAY_PRIVATE, VINTED
from app.services.pdf import Pdf, fit, plain, text_width, wrap
from tests.conftest import register_user

ETB = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
TODAY = date(2026, 12, 23)


def at(y, m, d) -> datetime:
    return datetime(y, m, d, 12, tzinfo=timezone.utc)


def lot(qty=1, buy=50.0, bought=at(2026, 11, 1), title=ETB, **kw) -> LedgerEntry:
    base = dict(user_id=1, title=title, retailer="", sku="", quantity_bought=qty, actual_buy_gbp=buy, bought_at=bought, cashback_earned_gbp=0.0,
                target_exit_platform=VINTED, order_number="", source="manual", sale_group="")
    return LedgerEntry(**{**base, **kw})


def sold(qty=1, buy=50.0, sell=80.0, when=at(2026, 12, 5), **kw) -> LedgerEntry:
    e = lot(qty, buy, actual_sell_gbp=sell, sold_at=when, sale_fees_gbp=0.0, sale_postage_gbp=0.0, sale_packaging_gbp=0.0, **kw)
    e.realized_profit_gbp = round(e.gross_sales_gbp - e.capital_gbp - sum(stock.sale_costs(e)), 2)
    return e


def cost(category="packaging", amount=10.0, on=date(2026, 12, 1), **kw) -> LedgerExpense:
    return LedgerExpense(id=kw.pop("id", 1), user_id=1, category=category, description=kw.pop("description", ""), amount_gbp=amount, spent_on=on,
                         repeats=kw.pop("repeats", ""), **kw)


@pytest.fixture
def db(app):
    with app.state.session_factory() as session:
        yield session


def runtime(**kw):
    return SimpleNamespace(**{"default_shipping_gbp": 4.5, "packaging_gbp": 0.0, "size_based_postage": True, **kw})


def add(db, *rows):
    db.add_all(rows)
    db.commit()
    return rows


# ---- first in, first out ---------------------------------------------------------------------------------------------------------
def test_the_oldest_purchase_is_sold_first(db):
    new, old = add(db, lot(2, 60.0, at(2026, 12, 1)), lot(3, 40.0, at(2026, 9, 1), cashback_earned_gbp=6.0))
    sale = stock.sell(db, new, runtime(), price=100.0, when=at(2026, 12, 10), units=4)
    db.commit()
    assert sale.units == 4 and [(e.quantity_bought, e.actual_buy_gbp) for e in sale.rows] == [(3, 40.0), (1, 60.0)]
    assert sale.profit == 4 * 100 - (120 - 6) - 60
    assert not new.is_sold and new.quantity_bought == 1 and old.is_sold and old.quantity_bought == 3
    assert len({e.sale_group for e in sale.rows}) == 1 and sale.rows[0].sale_group


def test_selling_part_of_a_line_splits_it_to_the_penny(db):
    (e,) = add(db, lot(3, 33.33, cashback_earned_gbp=1.0, target_sell_gbp=90.0, order_number="A1", internet_message_id="<m1>"))
    sale = stock.sell(db, e, runtime(), price=80.0, when=at(2026, 12, 1), units=1)
    db.commit()
    part = sale.rows[0]
    assert part.id != e.id and part.split_from_id == e.id and part.order_number == "A1" and part.internet_message_id is None
    assert (e.quantity_bought, part.quantity_bought) == (2, 1) and round(e.cashback_earned_gbp + part.cashback_earned_gbp, 2) == 1.0
    assert not e.is_sold and e.target_sell_gbp == 90.0 and part.is_sold and part.sale_group == ""
    assert round(e.capital_gbp + part.capital_gbp, 2) == round(3 * 33.33 - 1.0, 2)


def test_more_than_is_held_cannot_be_sold(db):
    a, b = add(db, lot(1), lot(2, bought=at(2026, 10, 1)))
    for units in (4, 0, -1):
        with pytest.raises(stock.NotEnoughStock):
            stock.sell(db, a, runtime(), price=80.0, when=at(2026, 12, 1), units=units)
    stock.sell(db, a, runtime(), price=80.0, when=at(2026, 12, 1), units=3)
    with pytest.raises(stock.NotEnoughStock):
        stock.sell(db, a, runtime(), price=80.0, when=at(2026, 12, 1))


def test_other_products_and_other_people_are_left_alone(db, app):
    register_user(app, "bob@example.com")
    mine, bobs, other, set_a, set_b = add(db, lot(1), lot(1, 10.0, at(2026, 1, 1), user_id=2),
                                          lot(1, 10.0, at(2026, 1, 1), title="Pokemon TCG Surging Sparks Elite Trainer Box"),
                                          lot(1, 10.0, title="LEGO Marvel Daily Bugle 76178"), lot(1, 10.0, title="LEGO Icons Optimus Prime 10302"))
    assert [e.id for e in stock.lots(db, mine)] == [mine.id] and [e.id for e in stock.lots(db, set_a)] == [set_a.id]
    sale = stock.sell(db, mine, runtime(), price=80.0, when=at(2026, 12, 1))
    assert sale.rows == [mine] and not any(e.is_sold for e in (bobs, other, set_b))


def test_the_same_set_under_another_name_is_the_same_product(db):
    a, b = add(db, lot(1, title="LEGO Marvel Daily Bugle 76178"), lot(1, bought=at(2026, 6, 1), title="LEGO 76178 Daily Bugle Building Set"))
    assert [e.id for e in stock.lots(db, a)] == [b.id, a.id]
    assert stock.held_together([a, b]) == {a.id: 2, b.id: 2}


def test_stock_bought_after_the_sale_is_the_last_to_be_used(db):
    old, late = add(db, lot(1, 40.0, at(2026, 12, 9)), lot(1, 60.0, at(2026, 12, 1)))
    sale = stock.sell(db, old, runtime(), price=80.0, when=at(2026, 12, 5))
    assert sale.rows == [late]
    assert stock.sell(db, old, runtime(), price=80.0, when=at(2026, 12, 5)).rows == [old]  # nothing else left: logged late


def test_a_sale_can_be_taken_back(db):
    a, b = add(db, lot(5, 50.0, at(2026, 9, 1), cashback_earned_gbp=2.0), lot(2, 60.0, at(2026, 12, 1)))
    before = [(e.quantity_bought, e.cashback_earned_gbp) for e in (a, b)]
    sale = stock.sell(db, b, runtime(), price=80.0, when=at(2026, 12, 10), units=6)
    db.commit()
    assert db.query(LedgerEntry).count() == 3
    assert stock.undo(db, sale.rows[0]) == 2
    db.commit()
    assert db.query(LedgerEntry).count() == 2 and [(e.quantity_bought, e.cashback_earned_gbp) for e in (a, b)] == before
    assert not a.is_sold and not b.is_sold and a.realized_profit_gbp is None and stock.sale_costs(a) == (0.0, 0.0, 0.0)


def test_a_part_whose_purchase_is_sold_too_stays_a_line_of_its_own_when_undone(db):
    (e,) = add(db, lot(3, 50.0))
    first = stock.sell(db, e, runtime(), price=80.0, when=at(2026, 12, 1), units=1).rows[0]
    db.commit()
    stock.sell(db, e, runtime(), price=80.0, when=at(2026, 12, 2))
    db.commit()
    stock.undo(db, first)
    db.commit()
    assert not first.is_sold and first.quantity_bought == 1 and e.is_sold and e.quantity_bought == 2


def test_real_postage_and_fees_replace_the_estimates(db):
    a, b, c = add(db, lot(2, 50.0, title="Item one"), lot(2, 50.0, title="Item two", target_exit_platform=EBAY_BUSINESS), lot(1, 50.0, title="Item three"))
    usual = stock.sell(db, a, runtime(packaging_gbp=0.5), price=80.0, when=at(2026, 12, 1), platform=EBAY_PRIVATE).rows[0]
    assert usual.sale_fees_gbp == 0 and usual.sale_postage_gbp > 0 and usual.sale_packaging_gbp == 1.0
    business = stock.sell(db, b, runtime(), price=80.0, when=at(2026, 12, 1)).rows[0]
    assert business.sale_fees_gbp > 0 and business.target_exit_platform == EBAY_BUSINESS
    real = stock.sell(db, c, runtime(), price=80.0, when=at(2026, 12, 1), fees=3.21, postage=0.0).rows[0]
    assert (real.sale_fees_gbp, real.sale_postage_gbp, real.realized_profit_gbp) == (3.21, 0.0, 26.79)


def test_what_an_old_sale_cost_is_worked_back_from_its_profit():
    old = lot(2, 50.0, target_exit_platform=EBAY_PRIVATE, actual_sell_gbp=80.0, sold_at=at(2026, 12, 1), realized_profit_gbp=51.0)
    assert stock.sale_costs(old) == (0.0, 9.0, 0.0)
    old.target_exit_platform = EBAY_BUSINESS
    assert stock.sale_costs(old) == (9.0, 0.0, 0.0)
    old.realized_profit_gbp = 75.0  # more than the sale brought in: never a negative cost
    assert stock.sale_costs(old) == (0.0, 0.0, 0.0)


# ---- the figures ------------------------------------------------------------------------------------------------------------------
def test_unsold_stock_is_never_a_cost_of_the_month():
    rows = [sold(1, 50.0, 80.0), lot(10, 100.0, at(2026, 12, 2))]
    s = statement(rows, [], month_period(2026, 12))
    assert (s.sales, s.cost_of_goods, s.net_profit, s.purchases, s.closing_stock, s.closing_units) == (80.0, 50.0, 30.0, 1000.0, 1000.0, 10)
    assert s.opening_stock == 50.0 and round(s.opening_stock + s.purchases - s.cost_of_goods, 2) == s.closing_stock
    assert s.cash_basis_profit == 80.0 - 1000.0


def test_stock_adds_up_over_any_period():
    rows = [sold(1, 10.0, 20.0, when=at(2026, m, 20), bought=at(2026, m - 2, 3)) for m in range(5, 13)] + [lot(2, 7.0, at(2026, 8, 8))]
    for period in [tax_year_period(2026), tax_year_period(2025), *(month_period(2026, m) for m in range(1, 13))]:
        s = statement(rows, [], period)
        assert round(s.opening_stock + s.purchases - s.cost_of_goods - s.closing_stock, 2) == 0, period.label


def test_the_tax_year_runs_from_6_april_to_5_april():
    rows = [sold(when=at(2026, 4, 5), bought=at(2026, 3, 1)), sold(sell=90.0, when=at(2026, 4, 6), bought=at(2026, 3, 1)),
            sold(sell=70.0, when=at(2027, 4, 5)), sold(sell=60.0, when=at(2027, 4, 6))]
    assert [statement(rows, [], tax_year_period(y)).sales for y in (2025, 2026, 2027)] == [80.0, 160.0, 60.0]


def test_the_allowance_or_the_costs_whichever_leaves_less():
    under = statement([sold(10, 50.0, 100.0)], [], tax_year_period(2026))
    assert under.sales == 1000.0 and not under.over_allowance and under.taxable == 0 and under.allowance_used_pct == 100.0
    costly = statement([sold(20, 60.0, 100.0)], [], tax_year_period(2026))
    assert costly.over_allowance and costly.taxable == costly.taxable_with_costs == 800.0 and costly.better_with_costs
    cheap = statement([sold(20, 10.0, 100.0)], [], tax_year_period(2026))
    assert cheap.taxable == cheap.taxable_with_allowance == 1000.0 and not cheap.better_with_costs
    loss = statement([sold(20, 110.0, 100.0)], [], tax_year_period(2026))
    assert loss.net_profit == -200.0 and loss.taxable == 0
    month = statement([sold(20, 60.0, 100.0)], [], month_period(2026, 12))
    assert month.allowance is None and month.taxable == 0  # there is no allowance for a month


def test_packaging_is_logged_or_estimated_never_both():
    e = sold()
    e.sale_packaging_gbp = 0.75
    estimated = statement([e], [], tax_year_period(2026))
    assert estimated.packaging == 0.75 and estimated.net_profit == 29.25
    paid = costs([cost(amount=12.0, on=date(2026, 5, 1))], TODAY)
    logged = statement([e], paid, tax_year_period(2026))
    assert logged.packaging == 0 and logged.overheads == {"packaging": 12.0} and logged.net_profit == 18.0
    # the whole year goes one way, so its months add up to it
    months = [statement([e], paid, m).net_profit for m in months_of(2026, date(2027, 4, 5))]
    assert round(sum(months), 2) == logged.net_profit


def test_months_before_and_after_other_costs():
    rows = by_month([sold(2, 50.0, 80.0)], costs([cost("subscription", 40.0, date(2026, 11, 15), repeats="monthly")], TODAY))
    assert [(r["label"], r["items"], r["profit"], r["overheads"], r["net"], r["roi_pct"]) for r in rows] == [
        ("Dec 2026", 2, 60.0, 40.0, 20.0, 60.0), ("Nov 2026", 0, 0.0, 40.0, -40.0, None)]


# ---- other costs ------------------------------------------------------------------------------------------------------------------
def test_a_repeating_cost_is_paid_on_the_same_day_each_month():
    monthly = cost(on=date(2026, 1, 31), repeats="monthly")
    assert payments(monthly, date(2026, 5, 1)) == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)]
    monthly.ends_on = date(2026, 3, 1)
    assert payments(monthly, TODAY) == [date(2026, 1, 31), date(2026, 2, 28)]
    assert payments(cost(on=date(2024, 2, 29), repeats="yearly"), TODAY) == [date(2024, 2, 29), date(2025, 2, 28), date(2026, 2, 28)]
    assert payments(cost(on=date(2026, 12, 1)), TODAY) == [date(2026, 12, 1)]


def test_miles_at_hmrcs_flat_rate():
    drive = lambda miles, on, n: cost("mileage", 0.0, on, miles=miles, id=n)  # noqa: E731
    before, after = costs([drive(100, date(2026, 4, 5), 1), drive(100, date(2026, 4, 6), 2)], TODAY)
    assert (before.amount, after.amount) == (45.0, 55.0)
    first, crossing, rest = costs([drive(9_990, date(2026, 5, 1), 1), drive(20, date(2026, 6, 1), 2), drive(10, date(2026, 7, 1), 3)], TODAY)
    assert (first.amount, crossing.amount, rest.amount) == (5494.5, 10 * .55 + 10 * .25, 2.5)
    assert costs([drive(9_990, date(2025, 5, 1), 1), drive(20, date(2026, 6, 1), 2)], TODAY)[1].amount == 11.0  # a new year starts again


def test_periods():
    assert read_period("2025/26").start == date(2025, 4, 6) and read_period("", "2026-02").end == date(2026, 2, 28)
    assert read_period("", "", TODAY).label == "Tax year 2026/27" and read_period("rubbish", "", TODAY).tax_year == 2026
    assert [m.label for m in months_of(2026, date(2026, 6, 2))] == ["June 2026", "May 2026", "April 2026"] and len(months_of(2025, TODAY)) == 13
    for bad in ("2026-13", "x", "1800-01"):
        with pytest.raises(ValueError):
            read_period("", bad)


# ---- the files ------------------------------------------------------------------------------------------------------------------------
def test_the_list_adds_up_to_the_figures():
    rows = [sold(2, 50.0, 80.0), sold(1, 20.0, 35.5, at(2026, 6, 1), bought=at(2026, 5, 1)), lot(3, 9.99)]
    rows[0].sale_postage_gbp, rows[0].sale_packaging_gbp, rows[1].sale_fees_gbp = 9.0, 1.0, 4.44
    for n, e in enumerate(rows, 1):
        e.id = n
    for paid in ([], costs([cost(amount=7.7), cost("mileage", 0, miles=12.0, id=2), cost("subscription", 5, date(2026, 4, 20), id=3, repeats="monthly")], TODAY)):
        for period in (tax_year_period(2026), month_period(2026, 12), month_period(2026, 6)):
            s, out = statement(rows, paid, period), transactions(rows, paid, period, TODAY)
            total = lambda k: round(sum(r.get(k) or 0 for r in out), 2)  # noqa: E731
            assert total("income_gbp") == s.sales and total("cost_of_goods_gbp") == s.cost_of_goods and total("profit_gbp") == s.net_profit
            assert total("other_costs_gbp") == s.overheads_total and total("stock_at_cost_gbp") == s.closing_stock


@pytest.mark.parametrize("text,out", [("=HYPERLINK(\"http://x\")", "'=HYPERLINK(\"http://x\")"), ("+1", "'+1"), ("-1", "'-1"), ("@x", "'@x"), ("\t=1", "'=1"),
                                      ("LEGO 76178", "LEGO 76178"), (None, ""), (-3.0, "-3.00"), (4, "4"), (date(2026, 1, 2), "2026-01-02")])
def test_a_title_cannot_become_a_formula(text, out):
    assert csv_text(text) == out


def pdf_text(raw: bytes) -> list[str]:
    pages = [zlib.decompress(m) for m in re.findall(rb"/FlateDecode >>\nstream\n(.*?)\nendstream", raw, re.S)]
    return [" ".join(t.decode("cp1252") for t in re.findall(rb"\((.*?)(?<!\\)\) Tj", p)) for p in pages]


def check_pdf(raw: bytes) -> None:
    """Every object is where the index says it is."""
    assert raw.startswith(b"%PDF-1.4") and raw.endswith(b"%%EOF\n")
    start = int(re.search(rb"startxref\n(\d+)", raw)[1])
    assert raw[start:start + 4] == b"xref"
    places = [int(x) for x in re.findall(rb"^(\d{10}) 00000 n", raw[start:], re.M)]
    assert all(raw[p:].startswith(b"%d 0 obj" % n) for n, p in enumerate(places, 1)) and f"/Size {len(places) + 1} ".encode() in raw


def test_the_pdf_has_the_figures_and_runs_over_pages():
    rows = [sold(1, 50.0, 80.0, title=f"Item {n} (new) \\ é 🎉") for n in range(150)] + [lot(1, 5.0, title="Kept back")]
    raw = accounts_pdf(rows, costs([cost("subscription", 40.0, description="Discord group")], TODAY), tax_year_period(2026), TODAY)
    check_pdf(raw)
    pages = pdf_text(raw)
    text = " ".join(pages)
    assert len(pages) >= 3 and f"Page 1 of {len(pages)}" in pages[0] and f"Page {len(pages)} of {len(pages)}" in pages[-1]
    for wanted in ("£12,000.00", "-£7,500.00", "£4,460.00", "Trading allowance", "£1,000.00", "Discord group", "Kept back", r"Item 149 \(new\) \\ é", "period not finished"):
        assert wanted in text, wanted
    assert "🎉" not in text and "?" not in text


def test_an_empty_period_still_makes_a_pdf():
    raw = accounts_pdf([], [], month_period(2026, 2), TODAY)
    check_pdf(raw)
    text = " ".join(pdf_text(raw))
    assert "£0.00" in text and "Trading allowance" not in text and "1 February 2026 to 28 February 2026" in text


def test_text_is_cut_and_wrapped_to_its_space():
    assert text_width("iiii", 10) < text_width("MMMM", 10) and text_width("a", 10, True) >= text_width("a", 10)
    cut = fit("A very long title that cannot fit in here", 8, 60)
    assert cut.endswith("…") and text_width(cut, 8) <= 60 and fit("Short", 8, 60) == "Short"
    assert all(text_width(line, 8) <= 100 for line in wrap("one two three four five six seven eight nine ten", 8, 100))
    assert plain("Pokémon ポケモン “ETB” 🎉 £5") == "Pokémon “ETB” £5"
    check_pdf(Pdf("Empty").output())


# ---- the pages ------------------------------------------------------------------------------------------------------------------------------
def held(app, *rows) -> list[int]:
    with app.state.session_factory() as db:
        db.add_all(rows)
        db.commit()
        return [r.id for r in rows]


def test_selling_some_from_the_ledger_page_and_taking_it_back(app, client):
    old, new = held(app, lot(2, 40.0, at(2026, 9, 1)), lot(3, 60.0, at(2026, 12, 1)))
    page = client.get("/ledger").text
    assert "How many, of 5" in page and "the oldest ones are counted as sold first" in page
    post = lambda path, **data: client.post(path, data=data, follow_redirects=False)  # noqa: E731
    assert post(f"/ledger/{new}/sold", actual_sell_gbp="£1,00.00", quantity_sold="3", sold_at="2026-12-10", target_exit_platform=VINTED).status_code == 303
    with app.state.session_factory() as db:
        rows = db.query(LedgerEntry).filter(LedgerEntry.sold_at.isnot(None)).order_by(LedgerEntry.bought_at).all()
        assert [(r.quantity_bought, r.actual_buy_gbp, r.realized_profit_gbp) for r in rows] == [(2, 40.0, 120.0), (1, 60.0, 40.0)]
        one = rows[0].id
    page = client.get("/ledger").text
    assert "One sale, taken from more than one purchase" in page and "£160.00" in page
    for bad in ({"quantity_sold": "3"}, {"quantity_sold": "x"}, {"actual_sell_gbp": ""}, {"actual_sell_gbp": "nan"}, {"sold_at": "2026-99-01"}, {"sale_fees_gbp": "-1"}):
        assert post(f"/ledger/{new}/sold", **{"actual_sell_gbp": "10", **bad}).status_code in (400, 422), bad
    assert post(f"/ledger/{one}/sold", actual_sell_gbp="10").status_code == 400  # already sold
    other = register_user(app, "bob@example.com")
    assert other.post(f"/ledger/{one}/unsold").status_code == 404
    assert post(f"/ledger/{one}/unsold").status_code == 303
    with app.state.session_factory() as db:
        assert [(r.id, r.quantity_bought, r.is_sold) for r in db.query(LedgerEntry).order_by(LedgerEntry.id)] == [(old, 2, False), (new, 3, False)]
    assert post(f"/ledger/{old}/unsold").status_code == 303  # nothing to take back


def test_the_quick_profit_form_on_a_deal(app, client):
    with app.state.session_factory() as db:
        db.add(Deal(id="q-1", title=ETB, category="trading_cards", source_platform="retail", retailer="Argos", brand="Pokemon", buy_url="https://x.example/1", buy_price_gbp=50.0,
                    avg_sold_price_gbp=90.0, fee_amount_gbp=0.0, shipping_gbp=4.5, net_profit_gbp=35.5, net_roi_pct=71.0, qualified=True, best_exit_platform=VINTED))
        db.commit()
    assert client.post("/deals/q-1/profit", data={"actual_sell_gbp": "90"}).status_code == 200
    one = lambda: (lambda db: db.query(LedgerEntry).filter_by(deal_id="q-1").one())(app.state.session_factory())  # noqa: E731
    assert (one().realized_profit_gbp, one().is_sold) == (40.0, True)
    assert client.post("/deals/q-1/profit", data={"actual_sell_gbp": "100"}).status_code == 200  # the same sale, put right
    assert one().realized_profit_gbp == 50.0
    assert client.post("/deals/q-1/profit", data={"realized_profit_gbp": "44"}).status_code == 200
    assert one().realized_profit_gbp == 44.0 and sum(stock.sale_costs(one())) == 6.0


def test_logging_other_costs(app, client):
    add_cost = lambda **data: client.post("/ledger/costs", data=data, follow_redirects=False).status_code  # noqa: E731
    today = date.today()
    assert add_cost(category="subscription", amount_gbp="£14.50", description="CompsAPI", spent_on=(today - timedelta(days=65)).isoformat(), repeats="monthly") == 303
    assert add_cost(category="mileage", miles="20", amount_gbp="999", description="Argos run") == 303
    for bad in (dict(category="wine", amount_gbp="5"), dict(category="postage"), dict(category="mileage"), dict(category="postage", amount_gbp="-5"),
                dict(category="postage", amount_gbp="5", repeats="hourly"), dict(category="postage", amount_gbp="5", spent_on="2999-01-01"),
                dict(category="mileage", miles="99999")):
        assert add_cost(**bad) == 400, bad
    page = client.get("/ledger").text
    assert "CompsAPI" in page and "£43.50" in page and "£11.00" in page and "Argos run" in page
    with app.state.session_factory() as db:
        sub, drive = db.query(LedgerExpense).order_by(LedgerExpense.id)
        assert drive.amount_gbp == 0 and drive.miles == 20
        ids = sub.id, drive.id
    other = register_user(app, "bob@example.com")
    assert "CompsAPI" not in other.get("/ledger").text.replace("Discord groups and CompsAPI", "")
    for verb in ("stop", "delete"):
        assert other.post(f"/ledger/costs/{ids[0]}/{verb}").status_code == 404
    assert client.post(f"/ledger/costs/{ids[0]}/stop", follow_redirects=False).status_code == 303
    with app.state.session_factory() as db:
        assert db.get(LedgerExpense, ids[0]).ends_on == today
    assert client.post(f"/ledger/costs/{ids[1]}/delete", follow_redirects=False).status_code == 303
    assert "Argos run" not in client.get("/ledger").text


def test_the_downloads(app, client, anon_client):
    held(app, sold(2, 50.0, 80.0, title="=cmd|' /C calc'!A0"), lot(1, 20.0, title="Kept"), sold(1, 10.0, 15.0, at(2025, 12, 1), bought=at(2025, 11, 1)))
    reply = client.get("/ledger/accounts.csv?tax_year=2026/27")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/csv")
    assert 'filename="resell-accounts-tax-year-2026-27.csv"' in reply.headers["content-disposition"] and reply.headers["cache-control"] == "no-store"
    rows = list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
    assert [(r["type"], r["description"]) for r in rows] == [("Sale", "'=cmd|' /C calc'!A0"), ("Stock held (not a cost)", "Kept")]
    assert (rows[0]["income_gbp"], rows[0]["cost_of_goods_gbp"], rows[0]["profit_gbp"], rows[0]["tax_year"]) == ("160.00", "100.00", "60.00", "2026/27")
    assert rows[1]["profit_gbp"] == "" and rows[1]["stock_at_cost_gbp"] == "20.00"
    assert len(client.get("/ledger/accounts.csv?month=2025-12").content.decode("utf-8-sig").splitlines()) == 2
    paper = client.get("/ledger/accounts.pdf?tax_year=2026/27&month=")
    assert paper.headers["content-type"] == "application/pdf" and "£160.00" in " ".join(pdf_text(paper.content))
    check_pdf(paper.content)
    assert client.get("/ledger/accounts.pdf?month=2026-99").status_code == 400
    assert "'=cmd" in client.get("/ledger/export.csv").text
    other = register_user(app, "bob@example.com")
    assert len(other.get("/ledger/accounts.csv?tax_year=2026/27").content.decode("utf-8-sig").splitlines()) == 1
    for kind in ("csv", "pdf"):
        assert anon_client.get(f"/ledger/accounts.{kind}", follow_redirects=False).status_code == 303


def test_the_page_shows_the_allowance_and_the_better_way(app, client):
    page = client.get("/ledger?tax_year=2026/27").text
    assert "Within it" in page and "nothing to report" in page
    held(app, sold(20, 60.0, 100.0))
    page = client.get("/ledger?tax_year=2026/27").text
    assert "Over it" in page and "5 October 2027" in page and "£2,000.00" in page and "With your real costs ✓ better" in page and "£800.00" in page
    assert "Unsold stock at cost" in page


def test_items_sold_by_channel_is_a_number(app, client):
    with app.state.session_factory() as db:
        db.add(Deal(id="c-1", title=ETB, category="trading_cards", source_platform="retail", retailer="Argos", brand="Pokemon", buy_url="https://x.example/2", buy_price_gbp=50.0,
                    avg_sold_price_gbp=90.0, fee_amount_gbp=0.0, shipping_gbp=4.5, net_profit_gbp=35.5, net_roi_pct=71.0, qualified=True, channel_name="online-flips"))
        db.commit()
    held(app, sold(7, 50.0, 80.0, deal_id="c-1"))
    page = client.get("/ledger").text
    section = page[page.index('id="profit-by-channel"'):]
    assert "built-in method" not in page and ">7<" in section[:section.index("</section>")]


def test_the_packaging_setting_reaches_a_sale(app, client):
    with app.state.session_factory() as db:
        db.query(AppSettings).filter_by(user_id=1).one().packaging_gbp = 0.6
        db.commit()
    (one,) = held(app, lot(2, 50.0))
    client.post(f"/ledger/{one}/sold", data={"actual_sell_gbp": "80", "target_exit_platform": EBAY_PRIVATE, "sale_postage_gbp": "7"})
    with app.state.session_factory() as db:
        e = db.get(LedgerEntry, one)
        assert (e.sale_postage_gbp, e.sale_packaging_gbp, e.realized_profit_gbp) == (7.0, 1.2, 51.8)
