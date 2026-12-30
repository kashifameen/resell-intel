"""Tests for the 5-second 'Buy or Pass' Quick Price Check (GET /check, GET /scan, POST /api/price-check)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Deal
from app.schemas import SoldCompItem
from app.services.price_check import counterfeit_warning, max_safe_buy_price, parse_quick_input
from app.services.research import MarketResearchEngine
from tests.conftest import login, register_user


def test_parse_quick_input_and_max_safe_buy_price():
    q, p = parse_quick_input("Milwaukee M18FPD3-0 £95", None)
    assert q == "Milwaukee M18FPD3-0" and p == 95.0

    q2, p2 = parse_quick_input("  LEGO   75389  ", 80.0)
    assert q2 == "LEGO 75389" and p2 == 80.0

    # Sold £160, target £30 net, £4.50 postage -> max buy £125.50
    assert max_safe_buy_price(160.0, target_profit_gbp=30.0, fee_pct=0.0, postage_gbp=4.50) == 125.5
    assert max_safe_buy_price(20.0, target_profit_gbp=30.0, fee_pct=0.0, postage_gbp=4.50) == 0.0


def test_counterfeit_warnings_for_milwaukee_and_marketplace():
    assert "counterfeit" in counterfeit_warning("Milwaukee M18B5 5.0Ah Battery", "marketplace").lower()
    assert "fake/condition" in counterfeit_warning("Milwaukee M18FPD3-0 Combi Drill", "marketplace").lower()
    assert "confirm item condition" in counterfeit_warning("Generic Kettle 2000W", "marketplace").lower()
    assert counterfeit_warning("Generic Kettle 2000W", "retail") == ""


def _fake_comps(price: float, count: int = 6) -> list[SoldCompItem]:
    today = datetime.now(timezone.utc).date()
    return [
        SoldCompItem(
            title=f"Milwaukee M18FPD3-0 Combi Drill Body Only #{i}",
            price_gbp=price + (i % 3) - 1,
            sold_date=(today - timedelta(days=i * 2 + 1)).isoformat(),
            url=f"https://www.ebay.co.uk/itm/10000000000{i}",
            source="eBay UK",
        )
        for i in range(count)
    ]


def test_price_check_buy_watch_pass_htmx_json_and_isolation(test_settings, monkeypatch):
    async def _comps(q, **kw):
        return _fake_comps(165.0, count=6)

    async def _keep_all(self, extracted, comps, images=None):
        return comps, 0

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _comps)
    monkeypatch.setattr(MarketResearchEngine, "filter_comps_to_listing", _keep_all)
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=SimpleNamespace()))
    app = create_app(custom_settings=test_settings, custom_research_engine=engine)
    web = login(TestClient(app))

    # /check redirects cleanly to /scan, which shows the Buy or Pass form
    assert web.get("/check", follow_redirects=False).status_code == 302
    scan_html = web.get("/scan").text
    assert "Buy or Pass" in scan_html and "/api/price-check" in scan_html

    # Unauthenticated JSON -> 401
    assert TestClient(app).post(
        "/api/price-check",
        data={"query": "Milwaukee M18FPD3-0", "buy_price_gbp": "90"},
        headers={"Accept": "application/json"},
    ).status_code == 401

    # Validation errors -> 400
    assert web.post("/api/price-check", data={"query": "a", "buy_price_gbp": "90"}, headers={"Accept": "application/json"}).status_code == 400
    assert web.post("/api/price-check", data={"query": "Milwaukee M18FPD3-0", "buy_price_gbp": "0"}, headers={"Accept": "application/json"}).status_code == 400

    # Strong BUY verdict via JSON
    buy_res = web.post(
        "/api/price-check",
        data={"query": "Milwaukee M18FPD3-0", "buy_price_gbp": "90", "source": "marketplace"},
        headers={"Accept": "application/json"},
    )
    assert buy_res.status_code == 200
    body = buy_res.json()
    assert body["verdict"] == "BUY"
    assert body["net_profit_gbp"] > 30.0
    assert body["max_buy_gbp"] > 100.0
    assert "fake/condition" in body["warning"].lower()
    assert body["report_url"].startswith("/reports/")

    # Private ownership isolation: another user cannot read the quick-check report
    other = register_user(app, "other@example.com")
    assert other.get(body["report_url"]).status_code == 404

    with app.state.session_factory() as db:
        deal = db.get(Deal, body["report_id"])
        assert deal is not None and deal.channel_name == "price_check"

    # PASS verdict via HTMX returns inline partial with Max Safe Buy offer
    pass_res = web.post(
        "/api/price-check",
        data={"query": "Milwaukee M18FPD3-0 £160", "buy_price_gbp": "", "source": "marketplace"},
        headers={"HX-Request": "true"},
    )
    assert pass_res.status_code == 200
    assert "PASS" in pass_res.text and "Max Safe Buy" in pass_res.text and "eBay UK Sold" in pass_res.text
