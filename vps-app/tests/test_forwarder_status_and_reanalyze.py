"""Forwarder heartbeat / offline alert, and re-running research on a stored deal."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.models import AppSettings, Deal, SoldComp, User, UserDealState
from app.schemas import BundleItem, ExtractedLead, MarketResearchResult, SoldCompItem
from app.services.forwarder_status import ForwarderMonitor
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

T0 = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def test_heartbeat_requires_key_and_shows_in_health(client: TestClient):
    beat = {"connected": True, "guild": "UK Cooks", "channels_watched": 12, "last_message_at": "2026-12-13T11:59:00+00:00",
            "forwarded_1h": 40, "last_catch_up": {"forwarded": 3}}
    assert client.post("/api/forwarder/heartbeat", json=beat).status_code == 401
    assert client.post("/api/forwarder/heartbeat", json=beat, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/api/forwarder/heartbeat", json=beat, headers={"X-API-Key": "super-secret-ingest-key"}).status_code == 202

    discord = client.get("/health").json()["discord"]
    assert discord["connected"] is True and discord["forwarded_1h"] == 40 and discord["heartbeat_seen"] is True
    assert "guild" not in discord  # server name stays off the public health endpoint

    page = client.get("/settings").text
    assert "Discord forwarder" in page and "Connected" in page and "Watching 12 channels in UK Cooks" in page
    assert "Caught up on 3 missed" in page


def test_ingest_counts_messages_received(client: TestClient, app):
    client.post("/api/ingest", json={"channel_name": "general", "content": "hi"}, headers={"X-API-Key": "super-secret-ingest-key"})
    assert app.state.forwarder_monitor.status()["ingested_1h"] == 1


def test_offline_alert_once_then_recovery():
    alerts: list[str] = []

    async def alert(title, body):
        alerts.append(title)

    mon = ForwarderMonitor(alert=alert)

    async def scenario():
        assert await mon.check(T0 + timedelta(hours=2)) is None  # no heartbeat ever: an old forwarder stays quiet
        mon.record_heartbeat({"connected": True}, now=T0)
        assert await mon.check(T0 + timedelta(minutes=10)) is None
        assert mon.status(T0 + timedelta(minutes=10))["connected"] is False  # stale after 5 min
        assert await mon.check(T0 + timedelta(minutes=16)) == "offline"
        assert await mon.check(T0 + timedelta(minutes=30)) is None  # only once
        mon.record_heartbeat({"connected": True}, now=T0 + timedelta(minutes=31))
        assert await mon.check(T0 + timedelta(minutes=31)) == "recovered"

    asyncio.run(scenario())
    assert alerts == ["Discord forwarder offline", "Discord forwarder back online"]


def _beats(mon, minutes, channels):
    """A heartbeat every five minutes up to ``minutes`` after T0, with a check after each: what was told, and when."""
    async def go():
        told = []
        for m in range(0, minutes + 1, 5):
            now = T0 + timedelta(minutes=m)
            mon.record_heartbeat({"connected": True, "channels_watched": channels(m)}, now=now)
            if event := await mon.check(now):
                told.append((m, event))
        return told

    return asyncio.run(go())


def test_a_reader_that_lost_its_server_is_told_although_it_is_online():
    """30 Dec 2026, 16:46 UTC: 0 channels, "connected", and two hours without a post or a word about it."""
    alerts = []

    async def alert(title, body):
        alerts.append((title, body))

    mon = ForwarderMonitor(alert=alert)
    mon.record_ingest(now=T0)
    assert _beats(mon, 300, lambda m: 484 if m < 20 or m >= 200 else 0) == [(30, "no_channels")]  # once, and not "back" before a post comes in
    assert "still in its list" in alerts[0][1]
    assert mon.status(T0 + timedelta(minutes=300))["connected"] is True and mon.status(T0 + timedelta(minutes=300))["sees_nothing"] == "no_posts"
    mon.record_ingest(now=T0 + timedelta(minutes=301))
    assert asyncio.run(mon.check(T0 + timedelta(minutes=302))) == "seeing"
    assert [title for title, _ in alerts] == ["Discord reader sees no channels", "Discord posts are coming in again"]


def test_no_post_for_two_hours_is_told_too():
    mon = ForwarderMonitor()
    mon.record_ingest(now=T0 - timedelta(minutes=30))
    assert _beats(mon, 240, lambda m: 484) == [(120, "no_posts")]  # two hours after the app first heard the reader, or after the last post


def test_a_reader_that_is_loading_or_posting_is_not_told():
    mon = ForwarderMonitor()
    assert _beats(mon, 110, lambda m: 0 if m < 10 else 484) == []  # just started: the server's channels come a moment later
    old = ForwarderMonitor()
    assert _beats(old, 60, lambda m: None) == []  # a reader that does not say how many
    mon.record_ingest(now=T0 + timedelta(minutes=115))
    assert mon.sees_nothing(T0 + timedelta(minutes=112)) == ""


def test_the_settings_page_says_that_the_reader_sees_nothing(client: TestClient, app):
    mon, now = app.state.forwarder_monitor, datetime.now(timezone.utc)
    for minutes in (12, 0):
        mon.record_heartbeat({"connected": True, "channels_watched": 0}, now=now - timedelta(minutes=minutes))
    page = client.get("/settings").text
    assert "Online, but it sees no channels" in page and "● Connected" not in page
    assert client.get("/health").json()["discord"]["sees_nothing"] == "no_channels"


# ---------------------------------------------------------------- re-run research

def _seed_deal(app) -> int:
    with app.state.session_factory() as db:
        admin = db.query(User).filter(User.is_admin.is_(True)).one()
        deal = Deal(
            id="old-1", guild_name="UK Cooks", channel_name="vinted-tcg", channel_id="7",
            raw_text="Pokemon job lot £60 https://www.vinted.co.uk/items/1", title="Pokemon job lot", retailer="Vinted UK",
            buy_url="https://www.vinted.co.uk/items/1", buy_price_gbp=60.0, avg_sold_price_gbp=50.0, fee_pct_used=13.0,
            fee_amount_gbp=6.5, shipping_gbp=4.5, net_profit_gbp=-21.0, net_roi_pct=-35.0, qualified=False,
            image_url="https://cdn.example.com/lot.jpg",
        )
        deal.comps.append(SoldComp(marketplace="eBay UK", sold_date="Recent", condition="Used", price_gbp=50.0, title="old comp", url=""))
        db.add(deal)
        db.add(UserDealState(user_id=admin.id, deal_id="old-1", status="watching"))
        db.commit()
        return admin.id


def _fake_analysis(runtime: AppSettings) -> LeadAnalysis:
    extracted = ExtractedLead(is_product_lead=True, title="Pokemon TCG bundle: 2 ETBs", brand="Pokemon", buy_price_gbp=60.0,
                              retailer="Vinted UK", buy_url="https://www.vinted.co.uk/items/1", category="trading_cards",
                              items=[BundleItem(name="151 ETB", quantity=2)], used_image=True, image_url="")
    research = MarketResearchResult(
        avg_sold_price_gbp=148.0, value_driver="Sealed ETBs", model_used="test",
        comps=[SoldCompItem(price_gbp=74.0, title="[151 ETB] sold", url="https://www.ebay.co.uk/itm/1")],
        bundle_items=[BundleItem(name="151 ETB", quantity=2, est_price_gbp=74.0, price_source="ebay_sold")],
    )
    roi = calculate_uk_roi(buy_price_gbp=60.0, avg_sold_price_gbp=148.0, fee_pct=13.0, shipping_gbp=1.2,
                           min_roi_pct=25.0, min_net_profit_gbp=15.0)
    payout = compute_payout_matrix(60.0, 148.0, FeeConfig.from_settings(runtime), cashback_pct=0.0)
    return LeadAnalysis(extracted, research, roi, payout, SaturationResult())


def test_reanalyze_updates_in_place_and_keeps_user_state(client: TestClient, app):
    admin_id = _seed_deal(app)
    seen = {}

    async def fake_analyze(lead, runtime):
        seen["lead"] = lead
        return _fake_analysis(runtime)

    app.state.research_engine.analyze_lead = fake_analyze
    page = client.get("/reports/old-1").text
    assert "Re-run research" in page

    resp = client.post("/reports/old-1/reanalyze", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/reports/old-1"

    deadline = time.time() + 5
    while time.time() < deadline and not app.state.reanalyzing.get("old-1", {}).get("done"):
        client.get("/health")  # lets the background task run on the app's loop
        time.sleep(0.05)
    result = client.get("/reports/old-1").text
    assert "Re-analysed: sold value £148.00" in result
    assert "Bundle breakdown" in result

    assert seen["lead"].image_urls == ["https://cdn.example.com/lot.jpg"]
    assert seen["lead"].urls == ["https://www.vinted.co.uk/items/1"]
    with app.state.session_factory() as db:
        deal = db.get(Deal, "old-1")
        assert deal.avg_sold_price_gbp == 148.0 and deal.qualified and deal.title == "Pokemon TCG bundle: 2 ETBs"
        assert [c.title for c in deal.comps] == ["[151 ETB] sold"]
        assert deal.image_url == "https://cdn.example.com/lot.jpg"  # kept although the re-run had none
        assert deal.raw_text.startswith("Pokemon job lot")
        state = db.query(UserDealState).filter_by(user_id=admin_id, deal_id="old-1").one()
        assert state.status == "watching"


def test_reanalyze_is_admin_or_owner_only(app):
    _seed_deal(app)
    from conftest import register_user

    other = register_user(app, "member@example.com")
    assert "Re-run research" not in other.get("/reports/old-1").text
    assert other.post("/reports/old-1/reanalyze", follow_redirects=False).status_code == 403
    guest = TestClient(app)
    assert guest.post("/reports/old-1/reanalyze", follow_redirects=False).status_code == 303  # to login


def test_bulk_rerun_of_ai_estimated_deals(client: TestClient, app):
    _seed_deal(app)  # an AI-estimate deal (comp without a link)

    async def fake_analyze(lead, runtime):
        analysis = _fake_analysis(runtime)
        analysis.research.price_basis = "verified"
        analysis.research.price_basis_note = "Median of 2 sold listings"
        return analysis

    app.state.research_engine.analyze_lead = fake_analyze
    page = client.post("/admin/reanalyze-ai").text
    assert "Re-run research on AI-estimated deals" in page
    deadline = time.time() + 5
    while time.time() < deadline and app.state.bulk_reanalyze.get("running"):
        client.get("/health")
        time.sleep(0.05)
    assert app.state.bulk_reanalyze["total"] == 1 and app.state.bulk_reanalyze["now_verified"] == 1
    assert "1 now priced from real sales" in client.get("/settings").text
    with app.state.session_factory() as db:
        assert db.get(Deal, "old-1").price_basis == "verified"
