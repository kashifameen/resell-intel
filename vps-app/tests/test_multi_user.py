"""V2 multi-user: legacy SQLite migration onto admin (idempotent), invite-only registration, data isolation."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import create_app
from app.models import AppSettings, Deal, DeviceToken, LedgerEntry, SoldComp, User, UserDealState
from tests.conftest import login, register_user

LEGACY_DDL = [
    """CREATE TABLE deals (id VARCHAR(32) PRIMARY KEY, guild_name VARCHAR(160) NOT NULL, channel_name VARCHAR(160) NOT NULL,
       channel_id VARCHAR(64) NOT NULL, raw_text TEXT NOT NULL, ingested_at DATETIME, title VARCHAR(300) NOT NULL,
       brand VARCHAR(120) NOT NULL, sku VARCHAR(120) NOT NULL, retailer VARCHAR(160) NOT NULL, buy_url TEXT NOT NULL,
       buy_price_gbp FLOAT NOT NULL, stock_urgency VARCHAR(64) NOT NULL, avg_sold_price_gbp FLOAT NOT NULL,
       fee_pct_used FLOAT NOT NULL, fee_amount_gbp FLOAT NOT NULL, shipping_gbp FLOAT NOT NULL, net_profit_gbp FLOAT NOT NULL,
       net_roi_pct FLOAT NOT NULL, qualified BOOLEAN NOT NULL, value_driver TEXT NOT NULL, sell_through_velocity TEXT NOT NULL,
       risk_liquidity_notes TEXT NOT NULL, retail_availability TEXT NOT NULL, model_used VARCHAR(120) NOT NULL,
       sources_json TEXT NOT NULL, status VARCHAR(32) NOT NULL, actual_buy_gbp FLOAT, actual_sell_gbp FLOAT,
       realized_profit_gbp FLOAT, notified_at DATETIME)""",
    """CREATE TABLE sold_comps (id INTEGER PRIMARY KEY AUTOINCREMENT, deal_id VARCHAR(32) NOT NULL REFERENCES deals(id) ON DELETE CASCADE,
       marketplace VARCHAR(64) NOT NULL, sold_date VARCHAR(96) NOT NULL, condition VARCHAR(64) NOT NULL, price_gbp FLOAT NOT NULL,
       title VARCHAR(300) NOT NULL, url TEXT NOT NULL)""",
    """CREATE TABLE app_settings (id INTEGER PRIMARY KEY, min_roi_pct FLOAT NOT NULL, min_net_profit_gbp FLOAT NOT NULL,
       platform_fee_pct FLOAT NOT NULL, default_shipping_gbp FLOAT NOT NULL, ignored_channels TEXT NOT NULL, updated_at DATETIME)""",
    """CREATE TABLE device_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token VARCHAR(512) NOT NULL UNIQUE,
       platform VARCHAR(32) NOT NULL, created_at DATETIME NOT NULL, last_seen_at DATETIME NOT NULL)""",
]


def _legacy_row(deal_id, status, buy=None, sell=None, realized=None):
    return (deal_id, "UK Cooks", "lego", "1", "raw", "2026-11-20 10:00:00", f"Legacy {deal_id}", "LEGO", "N/A", "Argos",
            "https://argos.co.uk/p/1", 40.0, "Check", 70.0, 13.0, 9.1, 4.5, 16.4, 41.0, 1, "v", "s", "r", "a", "m", "[]",
            status, buy, sell, realized, None)


@pytest.fixture()
def legacy_settings(test_settings, tmp_path):
    db_path = tmp_path / "legacy.db"
    con = sqlite3.connect(db_path)
    for ddl in LEGACY_DDL:
        con.execute(ddl)
    ph = ",".join("?" * 31)
    con.execute(f"INSERT INTO deals VALUES ({ph})", _legacy_row("old-new", "new"))
    con.execute(f"INSERT INTO deals VALUES ({ph})", _legacy_row("old-bought", "bought", buy=38.0, sell=72.0, realized=21.5))
    con.execute(f"INSERT INTO deals VALUES ({ph})", _legacy_row("old-watch", "watching"))
    con.execute("INSERT INTO sold_comps (deal_id, marketplace, sold_date, condition, price_gbp, title, url) VALUES ('old-bought','eBay UK','1 Dec','New',70,'t','')")
    con.execute("INSERT INTO app_settings VALUES (1, 33.0, 22.0, 13.0, 3.99, 'general, memes', NULL)")
    con.execute("INSERT INTO device_tokens (token, platform, created_at, last_seen_at) VALUES ('legacy-fcm-token-123456', 'android', '2026-11-01', '2026-11-01')")
    con.commit()
    con.close()
    return test_settings.model_copy(update={"database_url": f"sqlite:///{db_path}"})


def test_legacy_database_migrates_onto_admin_and_is_idempotent(legacy_settings):
    for _ in range(2):  # second boot must not duplicate anything
        app = create_app(custom_settings=legacy_settings)
        with app.state.session_factory() as db:
            admin = db.execute(select(User).where(User.is_admin.is_(True))).scalar_one()
            assert admin.email == "admin@kashjelly.vip"
            assert db.execute(select(func.count(Deal.id))).scalar_one() == 3
            assert db.execute(select(func.count(SoldComp.id))).scalar_one() == 1
            assert db.get(Deal, "old-new").owner_user_id is None  # shared feed
            settings_row = db.execute(select(AppSettings).where(AppSettings.user_id == admin.id)).scalar_one()
            assert (settings_row.min_roi_pct, settings_row.ignored_channels) == (33.0, "general, memes")
            assert db.execute(select(func.count(AppSettings.id))).scalar_one() == 1
            assert db.execute(select(DeviceToken.user_id)).scalar_one() == admin.id
            states = {s.deal_id: s.status for s in db.execute(select(UserDealState)).scalars()}
            assert states == {"old-bought": "bought", "old-watch": "watching"}
            entries = db.execute(select(LedgerEntry)).scalars().all()
            assert len(entries) == 1
            assert (entries[0].actual_buy_gbp, entries[0].actual_sell_gbp, entries[0].realized_profit_gbp) == (38.0, 72.0, 21.5)
            assert entries[0].user_id == admin.id

    web = login(TestClient(app))
    assert "Legacy old-bought" in web.get("/?filter=bought").text


def test_registration_requires_invite_code(anon_client, test_settings):
    bad = anon_client.post("/register", data={"email": "eve@example.com", "password": "garden-shed-42", "invite_code": "nope"})
    assert bad.status_code == 403
    short = anon_client.post("/register", data={"email": "eve@example.com", "password": "short", "invite_code": "INVITE-2026"})
    assert short.status_code == 400
    ok = anon_client.post("/register", data={"email": "Eve@Example.com", "password": "garden-shed-42", "invite_code": "INVITE-2026"},
                          follow_redirects=False)
    assert ok.status_code == 303
    dup = TestClient(anon_client.app).post("/register", data={"email": "eve@example.com", "password": "garden-shed-42", "invite_code": "INVITE-2026"})
    assert dup.status_code == 409

    closed = create_app(custom_settings=test_settings.model_copy(update={"registration_invite_code": ""}))
    r = TestClient(closed).post("/register", data={"email": "x@example.com", "password": "garden-shed-42", "invite_code": ""})
    assert r.status_code == 403


def test_per_user_isolation_of_state_ledger_scans_settings_and_devices(client, app):
    with app.state.session_factory() as db:
        admin_id = db.execute(select(User.id).where(User.is_admin.is_(True))).scalar_one()
        db.add(Deal(id="shared-1", title="Shared Switch OLED", retailer="Argos", buy_price_gbp=200, avg_sold_price_gbp=280,
                    fee_amount_gbp=36.4, net_profit_gbp=39.1, net_roi_pct=19.6, qualified=False))
        db.commit()

    bob = register_user(app, "bob@example.com")
    with app.state.session_factory() as db:
        bob_id = db.execute(select(User.id).where(User.email == "bob@example.com")).scalar_one()
        db.add(Deal(id="bob-scan", owner_user_id=bob_id, channel_name="scan", title="Bob Private Scan Ninja Air Fryer",
                    retailer="B&M", buy_price_gbp=30, avg_sold_price_gbp=70, fee_amount_gbp=9.1, net_profit_gbp=26.4,
                    net_roi_pct=88.0, qualified=True))
        db.commit()

    # Admin buys the shared deal; Bob still sees it as new with an empty ledger
    client.post("/deals/shared-1/bought", data={"quantity_bought": "1", "actual_buy_gbp": "200"})
    assert "Shared Switch OLED" in client.get("/?filter=bought").text
    assert "Shared Switch OLED" not in bob.get("/?filter=bought").text
    assert "Shared Switch OLED" in bob.get("/?hide_dq=0").text
    assert "No purchases logged yet" in bob.get("/ledger").text

    # Private scans are owner-only
    assert "Bob Private Scan" in bob.get("/?filter=scans").text
    assert "Bob Private Scan" not in client.get("/?hide_dq=0").text
    assert client.get("/reports/bob-scan").status_code == 404
    assert client.post("/deals/bob-scan/status", data={"status": "watching"}).status_code == 404
    assert bob.get("/reports/bob-scan").status_code == 200

    # Per-user settings: Bob can't change the shared ignored-channel list
    bob.post("/settings", data={"min_roi_pct": "50", "min_net_profit_gbp": "40", "platform_fee_pct": "13",
                                "default_shipping_gbp": "4", "ignored_channels": "lego", "ntfy_topic": "bob-topic"})
    with app.state.session_factory() as db:
        bob_s = db.execute(select(AppSettings).where(AppSettings.user_id == bob_id)).scalar_one()
        admin_s = db.execute(select(AppSettings).where(AppSettings.user_id == admin_id)).scalar_one()
        assert (bob_s.min_roi_pct, bob_s.ntfy_topic) == (50.0, "bob-topic")
        assert admin_s.min_roi_pct == 25.0 and "lego" not in admin_s.ignored_channel_set
    bob_settings_html = bob.get("/settings").text
    assert "managed by the admin" in bob_settings_html
    assert f"@orders.kashjelly.vip" in bob_settings_html

    # Device tokens are scoped to the registering user
    bob.post("/api/devices", json={"token": "bob-fcm-token-0000000001"})
    with app.state.session_factory() as db:
        assert db.execute(select(DeviceToken.user_id).where(DeviceToken.token == "bob-fcm-token-0000000001")).scalar_one() == bob_id


@pytest.mark.asyncio
async def test_notifications_dispatch_per_user_thresholds(app, monkeypatch):
    from app.services import worker

    with app.state.session_factory() as db:
        admin_id = db.execute(select(User.id).where(User.is_admin.is_(True))).scalar_one()
        picky = User(email="picky@example.com", password_hash="", display_name="p")
        db.add(picky)
        db.commit()
        picky_id = picky.id
        db.add(AppSettings(user_id=picky_id, min_roi_pct=80.0, min_net_profit_gbp=50.0, platform_fee_pct=13.0,
                           default_shipping_gbp=4.5, ignored_channels="", notify_high_roi=True, notify_categories=""))
        db.commit()

    sent = []

    async def _fake_send(deal, settings, **kw):
        sent.append(kw["user"].id)
        return {"ntfy": True}

    monkeypatch.setattr(worker, "send_deal_notifications", _fake_send)
    deal = Deal(id="n1", title="t", retailer="r", buy_price_gbp=50, avg_sold_price_gbp=100, net_profit_gbp=32.5,
                net_roi_pct=65.0, qualified=True, category="retail_tech", best_exit_net_gbp=40.0, best_exit_roi_pct=100.0)
    assert await worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory)
    assert sent == [admin_id]  # £40 best-exit net misses the picky user's £50 gate

    sent.clear()
    deal.best_exit_net_gbp = 60.0
    await worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory)
    assert sorted(sent) == sorted([admin_id, picky_id])
