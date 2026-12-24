"""Tests for passwordless default mode, optional auth, dashboard HTMX actions, report page, and live settings."""

from __future__ import annotations

from app.models import Deal, SoldComp


def _seed_deal(client) -> str:
    session_factory = client.app.state.session_factory
    with session_factory() as db:
        deal = Deal(
            id="rep-test-01",
            guild_name="UK Cooks",
            channel_name="lego-alerts",
            channel_id="555",
            raw_text="LEGO Star Wars Venator £399",
            title="LEGO Star Wars Venator-Class Republic Attack Cruiser 75367",
            brand="LEGO",
            sku="75367",
            retailer="John Lewis",
            buy_url="https://www.johnlewis.com/lego-75367",
            buy_price_gbp=399.0,
            stock_urgency="Low Stock / Act Fast",
            avg_sold_price_gbp=560.0,
            fee_pct_used=13.0,
            fee_amount_gbp=72.80,
            shipping_gbp=4.50,
            net_profit_gbp=83.70,
            net_roi_pct=21.0,
            qualified=True,
            value_driver="Retired UCS collector set with strong UK eBay demand.",
            sell_through_velocity="High — 8+ sealed sets sold weekly on eBay UK",
            risk_liquidity_notes="35-day John Lewis return window; inspect outer box corners.",
            retail_availability="Sold out at LEGO UK and Argos.",
            model_used="gemini-3.5-flash-lite -> gemini-3.8-flash",
            status="new",
        )
        deal.comps.append(
            SoldComp(
                marketplace="eBay UK",
                sold_date="2026-12-10",
                condition="New / Sealed",
                price_gbp=565.0,
                title="LEGO 75367 Venator Sealed BNIB",
                url="https://www.ebay.co.uk/itm/555111",
            )
        )
        db.add(deal)
        db.commit()
        return deal.id


def test_signed_in_report_opens_and_guests_can_browse(client, anon_client):
    report_id = _seed_deal(client)

    r_anon = anon_client.get(f"/reports/{report_id}", follow_redirects=False)
    assert r_anon.status_code == 200
    assert "Sign up free" in r_anon.text
    assert anon_client.get("/", follow_redirects=False).status_code == 200

    r_report = client.get(f"/reports/{report_id}", follow_redirects=False)
    assert r_report.status_code == 200
    html = r_report.text
    assert "LEGO Star Wars Venator-Class Republic Attack Cruiser 75367" in html
    assert "ROI Breakdown" in html
    assert "Why It's Worth More" in html
    assert "Sales &amp; Price History" in html
    assert "Risk &amp; Liquidity Check" in html
    assert "75367" in html


def test_email_password_login_and_logout(anon_client):
    r_bad = anon_client.post(
        "/login", data={"email": "admin@kashjelly.vip", "password": "wrong", "next_url": "/ledger"}, follow_redirects=False
    )
    assert r_bad.status_code == 401
    assert "Incorrect email or password." in r_bad.text

    r_ok = anon_client.post(
        "/login", data={"email": "ADMIN@kashjelly.vip", "password": "admin-pass-123", "next_url": "/ledger"}, follow_redirects=False
    )
    assert r_ok.status_code == 303
    assert r_ok.headers["location"] == "/ledger"
    assert anon_client.get("/ledger").status_code == 200

    # Open-redirect protection on next_url
    r_evil = anon_client.post(
        "/login", data={"email": "admin@kashjelly.vip", "password": "admin-pass-123", "next_url": "//evil.example"}, follow_redirects=False
    )
    assert r_evil.headers["location"] == "/"

    anon_client.post("/logout", follow_redirects=False)
    assert anon_client.get("/ledger", follow_redirects=False).status_code == 303


def test_dashboard_htmx_status_profit_and_live_settings(client, test_settings):
    report_id = _seed_deal(client)

    r_feed = client.get("/?filter=high_roi")
    assert r_feed.status_code == 200
    assert "LEGO Star Wars Venator" in r_feed.text

    r_status = client.post(f"/deals/{report_id}/status", data={"status": "bought"})
    assert r_status.status_code == 200
    assert "bought" in r_status.text.lower()

    assert client.post(f"/deals/{report_id}/profit", data={"realized_profit_gbp": "91.50"}).status_code == 400  # not sold yet
    assert client.post(f"/deals/{report_id}/profit", data={"actual_sell_gbp": "250"}).status_code == 200
    r_profit = client.post(f"/deals/{report_id}/profit", data={"realized_profit_gbp": "91.50"})
    assert r_profit.status_code == 200
    assert "£91.50" in r_profit.text

    r_settings = client.post(
        "/settings",
        data={
            "min_roi_pct": "30",
            "min_net_profit_gbp": "20",
            "platform_fee_pct": "12.5",
            "default_shipping_gbp": "3.99",
            "ignored_channels": "general, lounge, #memes",
        },
    )
    assert r_settings.status_code == 200
    assert "Settings saved and active immediately." in r_settings.text
    assert "https://notify.kashjelly.vip/resell-deals-test123" in r_settings.text

    r_ingest = client.post(
        "/api/ingest",
        json={
            "guild_name": "UK Cooks",
            "channel_name": "memes",
            "channel_id": "99",
            "content": "Item £100 https://argos.co.uk/product/123",
            "embeds": [],
        },
        headers={"X-API-Key": test_settings.ingest_secret},
    )
    assert r_ingest.status_code == 202
    assert r_ingest.json()["reason"] == "ignored_channel"


def test_devices_registration_head_routes_search_and_update_trigger(client, test_settings):
    from pathlib import Path

    _seed_deal(client)

    assert client.head("/").status_code == 200
    assert client.head("/health").status_code == 200
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert "git_sha" in health

    # Search & sort on dashboard
    r_search = client.get("/?q=Venator&sort=profit")
    assert r_search.status_code == 200
    assert "LEGO Star Wars Venator" in r_search.text

    # Register & update Android FCM device token
    r_dev1 = client.post("/api/devices", json={"token": "fcm-token-android-1234567890", "platform": "android"})
    assert r_dev1.status_code == 200
    assert r_dev1.json()["status"] == "registered"

    r_dev2 = client.post("/api/devices", json={"token": "fcm-token-android-1234567890", "platform": "android"})
    assert r_dev2.status_code == 200
    assert r_dev2.json()["status"] == "updated"

    # Trigger 1-click auto-update check from /settings
    r_upd = client.post("/settings/check-update")
    assert r_upd.status_code == 200
    assert "Update check triggered" in r_upd.text
    assert Path(test_settings.update_trigger_path).is_file()


def test_flip_sections_sold_comps_modal_and_alerts_page(client):
    _seed_deal(client)

    # Dashboard renders Flip Type Sections and Recently Sold modal JSON with marketplace, date, and listing URL
    r_dash = client.get("/")
    assert r_dash.status_code == 200
    for kind in ("Sealed TCG", "LEGO &amp; toys", "Retail &amp; tech", "Clothes"):
        assert kind in r_dash.text
    assert "Recently Sold (1)" in r_dash.text
    assert "https://www.ebay.co.uk/itm/555111" in r_dash.text
    assert "used-shoes" not in r_dash.text.lower()
    assert "Welcome to Resell Intel UK" in r_dash.text
    assert "welcomeGuideModal" in r_dash.text

    # /alerts page saves High ROI + Trading Cards & Vinted preferences
    r_alerts_get = client.get("/alerts")
    assert r_alerts_get.status_code == 200
    assert "Push Alert Preferences" in r_alerts_get.text

    r_alerts_post = client.post(
        "/alerts",
        data={
            "notify_high_roi": "1",
            "notify_categories": ["trading_cards", "vinted"],
        },
    )
    assert r_alerts_post.status_code == 200
    assert "Notification preferences saved" in r_alerts_post.text


def test_disqualified_deal_badge_reason_and_filter(client):
    session_factory = client.app.state.session_factory
    with session_factory() as db:
        bad_deal = Deal(
            id="disq-01",
            guild_name="UK Cooks",
            channel_name="tcg-singles",
            channel_id="556",
            category="trading_cards",
            source_platform="vinted",
            title="Common Pokemon Card",
            brand="Pokemon",
            sku="N/A",
            retailer="Vinted UK",
            buy_url="https://www.vinted.co.uk/items/999",
            buy_price_gbp=3.0,
            avg_sold_price_gbp=4.0,
            fee_pct_used=13.0,
            fee_amount_gbp=0.52,
            shipping_gbp=4.50,
            net_profit_gbp=-4.02,
            net_roi_pct=-134.0,
            qualified=False,
            disqualification_reason="Net loss of £-4.02 (-134.0% ROI) after £0.52 selling fees & £4.50 tracked postage.",
            value_driver="Low demand card.",
            sell_through_velocity="Low",
            risk_liquidity_notes="Not profitable.",
            status="new",
        )
        db.add(bad_deal)
        db.commit()

    r_disq = client.get("/?filter=disqualified")
    assert r_disq.status_code == 200
    assert "DISQUALIFIED" in r_disq.text
    assert "Why Disqualified:" in r_disq.text
    assert "Net loss of £-4.02" in r_disq.text

    r_rep = client.get("/reports/disq-01")
    assert r_rep.status_code == 200
    assert "DISQUALIFIED" in r_rep.text
    assert "Why Disqualified:" in r_rep.text





def test_deploy_check_writes_trigger_and_throttles(app, test_settings, tmp_path, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from app.routers import settings as settings_router

    trigger = tmp_path / "data" / ".update-requested"
    monkeypatch.setattr(app.state.settings, "update_trigger_path", str(trigger), raising=False)
    monkeypatch.setitem(settings_router._last_deploy_ping, "at", 0.0)
    c = TestClient(app)
    first = c.post("/api/deploy/check")
    assert first.status_code == 202 and first.json() == {"status": "triggered"}
    assert Path(trigger).exists()
    assert c.post("/api/deploy/check").json() == {"status": "throttled"}
