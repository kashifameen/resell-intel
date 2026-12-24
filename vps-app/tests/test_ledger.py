"""Tax-year-aware HMRC ledger: £1,000 (2026/27) vs £3,000 (2027/28+) Trading Allowance, Bought workflow, CSV."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone

from app.models import Deal, LedgerEntry
from app.routers.ledger import compute_ledger_summary
from app.services.tax import tax_year_start_year, trading_allowance_gbp, uk_tax_year_label
from tests.conftest import register_user


def test_uk_tax_year_boundaries_and_allowance():
    assert uk_tax_year_label(date(2026, 4, 5)) == "2025/26"
    assert uk_tax_year_label(date(2026, 4, 6)) == "2026/27"
    assert uk_tax_year_label(date(2027, 4, 5)) == "2026/27"
    assert uk_tax_year_label(date(2027, 4, 6)) == "2027/28"
    assert uk_tax_year_label(datetime(2027, 4, 5, 22, 30, tzinfo=timezone.utc)) == "2026/27"  # 23:30 in the UK
    assert uk_tax_year_label(datetime(2027, 4, 5, 23, 30, tzinfo=timezone.utc)) == "2027/28"  # half past midnight on the 6th
    assert trading_allowance_gbp(tax_year_start_year(date(2027, 4, 5))) == 1000.0
    assert trading_allowance_gbp(tax_year_start_year(date(2027, 4, 6))) == 3000.0
    assert trading_allowance_gbp(2030) == 3000.0
    assert trading_allowance_gbp(2025) == 1000.0


def _entry(sell, sold_at, qty=1, buy=50.0, cashback=0.0, realized=None):
    return LedgerEntry(user_id=1, title="x", quantity_bought=qty, actual_buy_gbp=buy, cashback_earned_gbp=cashback,
                       actual_sell_gbp=sell, sold_at=sold_at, realized_profit_gbp=realized)


def test_summary_same_gross_breaches_1k_but_not_3k():
    gross_1200_2026 = [_entry(600.0, datetime(2027, 4, 5, tzinfo=timezone.utc), qty=2, realized=200.0)]
    s26 = compute_ledger_summary(gross_1200_2026, 2026)
    assert s26["gross_sales_tax_year_gbp"] == 1200.0 and s26["trading_allowance_gbp"] == 1000.0 and s26["over_allowance"]

    gross_1200_2027 = [_entry(600.0, datetime(2027, 4, 6, tzinfo=timezone.utc), qty=2, realized=200.0)]
    s27 = compute_ledger_summary(gross_1200_2027, 2027)
    assert s27["gross_sales_tax_year_gbp"] == 1200.0 and s27["trading_allowance_gbp"] == 3000.0
    assert not s27["over_allowance"] and s27["allowance_remaining_gbp"] == 1800.0
    # Sale on 5 April 2027 doesn't count toward 2027/28
    assert compute_ledger_summary(gross_1200_2026, 2027)["gross_sales_tax_year_gbp"] == 0.0

    unsold = [_entry(None, None, qty=3, buy=20.0, cashback=6.0)]
    s = compute_ledger_summary(unsold + gross_1200_2026, 2026)
    assert s["capital_tied_up_gbp"] == 54.0 and s["realized_net_profit_gbp"] == 200.0


def test_bought_workflow_mark_sold_ledger_page_and_csv(client, app):
    with client.app.state.session_factory() as db:
        db.add(Deal(id="led-01", title="LEGO Botanicals Orchid 10311", retailer="Argos", sku="10311", buy_price_gbp=27.99,
                    avg_sold_price_gbp=45.0, fee_amount_gbp=5.85, net_profit_gbp=6.66, net_roi_pct=23.8, qualified=False,
                    best_exit_platform="Vinted UK"))
        db.commit()

    r = client.post("/deals/led-01/bought", data={
        "quantity_bought": "2", "actual_buy_gbp": "50", "cashback_earned_gbp": "5",
        "target_exit_platform": "Vinted UK", "order_number": "ARG-778",
    })
    assert r.status_code == 200 and "bought" in r.text.lower()
    assert client.post("/deals/led-01/bought", data={"target_exit_platform": "Gumtree"}).status_code == 400

    page = client.get("/ledger").text
    assert "Capital Tied Up" in page and "£95.00" in page and "ARG-778" in page

    with client.app.state.session_factory() as db:
        entry_id = db.query(LedgerEntry).filter_by(deal_id="led-01").one().id
    sold = client.post(f"/ledger/{entry_id}/sold",
                       data={"actual_sell_gbp": "80", "sold_at": "2027-04-06", "target_exit_platform": "Vinted UK"},
                       follow_redirects=False)
    assert sold.status_code == 303
    with client.app.state.session_factory() as db:
        assert db.get(LedgerEntry, entry_id).realized_profit_gbp == 65.0  # (80-50)*2 + £5 cashback on Vinted (0% fee)

    p27 = client.get("/ledger?tax_year=2027/28").text
    assert "£160.00" in p27 and "£3,000" in p27
    p26 = client.get("/ledger?tax_year=2026/27").text
    assert "£1,000" in p26

    resp = client.get("/ledger/export.csv")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(rows) == 1
    row = rows[0]
    assert row["uk_tax_year_sold"] == "2027/28" and row["trading_allowance_gbp"] == "3000.00"
    assert row["gross_sales_gbp"] == "160.00" and row["realized_net_profit_gbp"] == "65.00"
    assert row["quantity_bought"] == "2" and row["order_number"] == "ARG-778"

    other = register_user(app, "bob@example.com")
    other_rows = list(csv.reader(io.StringIO(other.get("/ledger/export.csv").text)))
    assert len(other_rows) == 1  # header only: user-scoped
    assert other.post(f"/ledger/{entry_id}/sold", data={"actual_sell_gbp": "1"}).status_code == 404
    assert other.post(f"/ledger/{entry_id}/delete").status_code == 404
