"""Mobile Shelf Scanner: GET /scan and POST /api/scan (vision -> UK comps -> Payout Matrix -> /reports/<id>)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import Deal, User
from app.services.research import MarketResearchEngine
from tests.conftest import login, register_user


def _engine(settings, found=True):
    calls = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "contents": contents})
            n = len(calls)
            if n == 1:
                return SimpleNamespace(text=json.dumps({
                    "is_product_lead": found, "category": "retail_tech", "title": "Ninja Foodi Dual Zone AF300UK",
                    "brand": "Ninja", "sku": "AF300UK", "buy_price_gbp": "£89.00" if found else None,
                    "retailer": "", "search_query": "Ninja AF300UK"}))
            if n == 2:
                return SimpleNamespace(text=json.dumps({"avg_sold_price_gbp": 150.0, "comps": [], "value_driver": "Clearance",
                                                        "sell_through_velocity": "High", "risk_liquidity_notes": "Box", "retail_availability": "OOS"}))
            return SimpleNamespace(text=json.dumps({"active_count": 20, "sold_90d_count": 150}))

    return MarketResearchEngine(settings, genai_client=SimpleNamespace(models=FakeModels())), calls


def test_scan_page_and_upload_redirects_to_owned_report(test_settings, monkeypatch):
    async def _no_comps(q, **kw):
        return []

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _no_comps)
    engine, calls = _engine(test_settings)
    app = create_app(custom_settings=test_settings, custom_research_engine=engine)
    web = login(TestClient(app))

    page = web.get("/scan")
    assert page.status_code == 200
    assert 'capture="environment"' in page.text and 'accept="image/*"' in page.text and "/static/scan.js" in page.text
    assert "Capacitor" in web.get("/static/scan.js").text

    r = web.post("/api/scan", files={"image": ("shelf.jpg", b"\xff\xd8\xff fakejpeg", "image/jpeg")}, follow_redirects=False)
    assert r.status_code == 303
    report_path = r.headers["location"]
    assert report_path.startswith("/reports/")
    deal_id = report_path.rsplit("/", 1)[1]

    # Vision call got the image bytes as a Part with the flash-lite model, then one grounded saturation check
    # (the tier-2 deep report is off by default to save search fees)
    assert calls[0]["model"] == "gemini-3.5-flash-lite"
    assert getattr(calls[0]["contents"][0], "inline_data", None) is not None
    assert [c["model"] for c in calls[2:]] == ["gemini-3.8-flash"]

    with app.state.session_factory() as db:
        deal = db.get(Deal, deal_id)
        admin_id = db.execute(select(User.id).where(User.is_admin.is_(True))).scalar_one()
        assert deal.owner_user_id == admin_id and deal.channel_name == "scan"
        assert deal.buy_price_gbp == 89.0 and deal.retailer == "In-Store"
        assert deal.best_exit_platform == "Vinted UK" and deal.saturation_label == "Low Competition"

    report = web.get(report_path).text
    assert "Ninja Foodi Dual Zone AF300UK" in report and "UK Net Payout Matrix" in report
    assert register_user(app, "bob@example.com").get(report_path).status_code == 404


def test_scan_validation_json_mode_and_not_found(test_settings, monkeypatch):
    async def _no_comps(q, **kw):
        return []

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _no_comps)
    engine, _ = _engine(test_settings)
    app = create_app(custom_settings=test_settings, custom_research_engine=engine)
    web = login(TestClient(app))

    assert web.post("/api/scan", files={"image": ("a.txt", b"hello", "text/plain")}).status_code == 415
    big = b"0" * (test_settings.scan_max_upload_mb * 1024 * 1024 + 1)
    assert web.post("/api/scan", files={"image": ("a.jpg", big, "image/jpeg")}).status_code == 413
    assert TestClient(app).post("/api/scan", files={"image": ("a.jpg", b"x", "image/jpeg")},
                                headers={"Accept": "application/json"}).status_code == 401

    ok = web.post("/api/scan", files={"image": ("a.jpg", b"jpeg", "image/jpeg")}, headers={"Accept": "application/json"})
    assert ok.status_code == 200 and ok.json()["report_url"].startswith("/reports/")

    engine2, _ = _engine(test_settings, found=False)
    app2 = create_app(custom_settings=test_settings, custom_research_engine=engine2)
    web2 = login(TestClient(app2))
    miss = web2.post("/api/scan", files={"image": ("a.jpg", b"jpeg", "image/jpeg")}, follow_redirects=False)
    assert miss.status_code == 303 and miss.headers["location"].startswith("/scan?error=")
