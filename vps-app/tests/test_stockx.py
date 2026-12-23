"""StockX: the one-off UK price test (five searches, never repeated), and no StockX route without a real UK price."""

import asyncio
import json

import httpx

from app.models import Deal, LedgerEntry, User
from app.services.compsapi import CompsApi
from app.services.payouts import EBAY_PRIVATE, PLATFORMS, STOCKX, compute_payout_matrix
from app.services.reprice import drop_stockx_exit
from app.services.stockx_check import PROBES, StockxCheck, summarise


def _api(test_settings, tmp_path, calls, quota=5000):
    def handler(request):
        if request.url.path == "/v1/usage":
            return httpx.Response(200, json={"monthly_quota": quota, "monthly_used": 9})
        calls.append(request.url.params)
        return httpx.Response(200, json={"items": [{"title": "Pokémon ETB", "price": 90, "native_price": 90, "native_currency": "USD"}]})

    settings = test_settings.model_copy(update={"compsapi_key": "key-123", "version_file_path": str(tmp_path / "v.txt")})
    return CompsApi(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _run(check):
    async def go():
        check.start()
        if check._task:
            await check._task
    asyncio.run(go())


def test_the_uk_test_spends_five_searches_once(test_settings, tmp_path):
    calls = []
    for _ in range(2):  # the second start finds the saved report
        _run(StockxCheck(_api(test_settings, tmp_path, calls)))
    assert len(calls) == len(PROBES) == 5 and all(c["source"] == "stockx" for c in calls)
    assert [c.get("market") for c in calls] == ["uk", "uk", "uk", None, "uk"]
    report = StockxCheck(_api(test_settings, tmp_path, calls)).report()
    assert report["state"] == "done" and report["probes"][0]["currencies"] == {"USD": 1} and "key-123" not in str(report)


def test_the_uk_test_is_not_repeated_after_a_restart_half_way(test_settings, tmp_path):
    calls = []
    check = StockxCheck(_api(test_settings, tmp_path, calls))
    check._write({"state": "started"})
    _run(check)
    assert calls == []


def test_no_answer_is_told_apart_from_no_sales():
    assert summarise(None) == {"answered": False} and summarise({"items": []})["rows"] == 0


# ---- hidden without a real UK price --------------------------------------------------------------------------------
def test_stockx_is_not_a_route_unless_a_real_uk_price_is_given():
    assert [r.platform for r in compute_payout_matrix(50, 100).rows] == list(PLATFORMS) and STOCKX not in PLATFORMS
    rows = {r.platform: r for r in compute_payout_matrix(50, 100, stockx_price_gbp=140).rows}
    assert rows[STOCKX].sale_price_gbp == 140 and "about £140.00 on StockX" in rows[STOCKX].fee_breakdown
    assert rows[EBAY_PRIVATE].sale_price_gbp == 100  # its price never leaks into the other routes, or theirs into it


def test_a_priced_deal_and_its_alert_never_mention_stockx(app, client):
    from app.services.notifier import build_deal_alert

    with app.state.session_factory() as db:
        db.add(Deal(id="sx1", title="Pokemon 151 Booster Bundle", retailer="Smyths", buy_url="https://www.smythstoys.com/p",
                    buy_price_gbp=25, avg_sold_price_gbp=60, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4.5, net_profit_gbp=30.5,
                    net_roi_pct=122, qualified=True, category="trading_cards", best_exit_platform=STOCKX, best_exit_net_gbp=44.0,
                    best_exit_roi_pct=176.0, payout_matrix_json=json.dumps([
                        {"platform": EBAY_PRIVATE, "net_profit_gbp": 30.5, "roi_pct": 122.0, "is_best": False},
                        {"platform": STOCKX, "net_profit_gbp": 44.0, "roi_pct": 176.0, "is_best": True}])))
        db.commit()
    assert drop_stockx_exit(app.state.session_factory) == 1 and drop_stockx_exit(app.state.session_factory) == 0
    with app.state.session_factory() as db:
        deal = db.get(Deal, "sx1")
        assert (deal.best_exit_platform, deal.best_exit_net_gbp) == (EBAY_PRIVATE, 30.5) and "StockX" not in deal.payout_matrix_json
        assert "StockX" not in "\n".join(build_deal_alert(deal, "https://x/reports/sx1").lines)
    for page in ("/?view=all", "/reports/sx1", "/settings", "/ledger"):
        assert "stockx" not in client.get(page).text.lower(), page


def test_saving_settings_without_the_stockx_fields_works(client):
    resp = client.post("/settings", data={"min_roi_pct": "25", "min_net_profit_gbp": "8", "platform_fee_pct": "0", "default_shipping_gbp": "4.5"})
    assert resp.status_code == 200 and "Settings saved" in resp.text


def test_a_sale_already_logged_on_stockx_keeps_its_fees(app, client):
    with app.state.session_factory() as db:
        user = db.query(User).first()
        db.add(LedgerEntry(user_id=user.id, title="Old StockX sale", actual_buy_gbp=50, target_exit_platform=STOCKX))
        db.commit()
        entry_id = db.query(LedgerEntry).one().id
    assert STOCKX in client.get("/ledger").text  # still selectable for this one entry
    client.post(f"/ledger/{entry_id}/sold", data={"actual_sell_gbp": "100", "target_exit_platform": STOCKX})
    with app.state.session_factory() as db:
        assert db.get(LedgerEntry, entry_id).realized_profit_gbp == 33.5
