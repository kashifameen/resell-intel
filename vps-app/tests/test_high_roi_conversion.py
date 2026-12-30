"""Tests for High-ROI Flip Capture features on feat/high-roi-conversion:
1. Pre-Ranker Fast-Pass safety net & Daily Near-Miss Log (/near-miss-log + Force Price Now)
2. Zero-Waste Late-Day CompsAPI Sweep (21:00–23:30 UTC, strict 5-search emergency buffer)
3. Sniper Tier urgent alerts (editable settings, Priority 5 ntfy, quieter routine deals)
4. Second-Wave Restock Pinning (72h pin, 1-tap button, Sniper auto-pin, zero extra CompsAPI spend)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import AppSettings, BlockedPost, Deal, RestockPin, SoldComp
from app.services.alert_tier import HIGH, SNIPER, alert_tier, is_sniper
from app.services.fast_pass import borderline_skipped, fast_pass_reason
from app.services.gemini_triage import rank_second_server_offers
from app.services.late_sweep import EMERGENCY_BUFFER, LateDaySweep, in_sweep_window
from app.services.notifier import _send_ntfy, build_deal_alert
from app.services.restock_pins import active_pin_deal_ids, match_restock_wave, pin_deal, unpin_deal


def _sniper_deal(
    *,
    title: str = "Pokemon Prismatic Evolutions Elite Trainer Box",
    buy: float = 49.99,
    sold: float = 115.0,
    net: float = 45.0,
    roi: float = 90.0,
    sold_30d: int = 18,
    confidence: str = "high",
    qualified: bool = True,
    url: str = "https://www.smythstoys.com/uk/en-gb/p/245678",
) -> Deal:
    d = Deal(
        title=title,
        buy_price_gbp=buy,
        avg_sold_price_gbp=sold,
        fee_amount_gbp=round(sold * 0.13, 2),
        net_profit_gbp=net,
        net_roi_pct=roi,
        best_exit_net_gbp=net,
        best_exit_roi_pct=roi,
        value_low_gbp=sold - 10.0,
        value_market_gbp=sold,
        value_high_gbp=sold + 10.0,
        sold_30d_count=sold_30d,
        price_confidence=confidence,
        price_basis="verified",
        category="trading_cards",
        channel_name="pokemon-aio-scraper",
        retailer="Smyths",
        buy_url=url,
        qualified=qualified,
        ingested_at=datetime.now(timezone.utc),
    )
    d.comps = [
        SoldComp(title=title, price_gbp=sold, sold_date=datetime.now(timezone.utc).date().isoformat(), url=f"https://www.ebay.co.uk/itm/{i}")
        for i in range(1, 5)
    ]
    return d


# ---- 1. Pre-Ranker Fast-Pass Safety Net & Daily Near-Miss Log ---------------------------------------------

def test_fast_pass_rules_catch_high_signal_and_respect_guardrails():
    # High-signal fast passes
    assert "LEGO 75389" in fast_pass_reason("LEGO Star Wars 75389 Dark Falcon", buy_price=100.0, was_price=160.0)
    assert "Retiring LEGO 75389" in fast_pass_reason(
        "LEGO Star Wars 75389 Dark Falcon", buy_price=100.0, was_price=160.0, retiring_lego_sets={"75389"}
    )
    assert fast_pass_reason("Black Library Horus Heresy Limited Edition Hardback")
    assert fast_pass_reason("Taylor Swift Limited Vinyl /500 Numbered Blood Records")
    assert fast_pass_reason("Waterstones Signed Special Edition Sprayed Edges Hardback")
    assert fast_pass_reason("Pop Mart Labubu Whole Set Sealed Case")
    assert fast_pass_reason("Jellycat London Exclusive Fish & Chips")
    assert fast_pass_reason("Dyson Airwrap Multi-Styler", buy_price=240.0, was_price=480.0)
    assert fast_pass_reason("Any Watchlist Product", watchlist_match=True) == "Watchlist match"

    # Guardrails MUST block second-hand, single cards, footwear, and tickets
    assert fast_pass_reason("LEGO 75389 Dark Falcon Used Pre-owned", buy_price=50.0, was_price=160.0) == ""
    assert fast_pass_reason("Pokemon Charizard PSA 10 Single Card", buy_price=50.0, was_price=200.0) == ""
    assert fast_pass_reason("Nike Dunk Low Trainers Limited Edition", buy_price=40.0, was_price=120.0) == ""
    assert fast_pass_reason("Oasis Concert Tickets VIP Pass", buy_price=80.0, was_price=200.0) == ""


@pytest.mark.asyncio
async def test_gemini_triage_fast_pass_bypasses_llm_completely():
    items = [
        {"id": 101, "title": "Black Library Siege of Terra Limited Edition", "price_gbp": 65.0, "shop": "GW", "category": "other"},
    ]
    # Even with no Gemini API key, fast-pass guarantees score 10 without calling LLM
    scores, err = await rank_second_server_offers(items, SimpleNamespace(gemini_api_key=""))
    assert err == ""
    assert scores[101][0] == 10
    assert "Fast-pass" in scores[101][1]


def test_near_miss_log_login_gated_and_force_price(app, client, anon_client):
    sf = app.state.session_factory
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with sf() as db:
        row = BlockedPost(
            day=today, fingerprint="fp-lego-1", channel="lego-deals", reason="searches_kept_for_winners",
            why="reserve", title="LEGO Star Wars 75389 Dark Falcon",
            text="Title: LEGO Star Wars 75389 Dark Falcon\nPrice: £105.00\nWas: £159.99\nhttps://www.argos.co.uk/product/1234567",
            last_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        row_id = row.id

    # Behind login: anonymous user is redirected to login
    r_anon = anon_client.get("/near-miss-log", follow_redirects=False)
    assert r_anon.status_code in (302, 303)

    # Signed-in user sees the borderline post with FAST-PASS badge and Force Price Now button
    r_ok = client.get(f"/near-miss-log?day={today}")
    assert r_ok.status_code == 200
    assert "LEGO Star Wars 75389 Dark Falcon" in r_ok.text
    assert "FAST-PASS" in r_ok.text
    assert "Force Price Now" in r_ok.text

    # Force Price Now respects emergency CompsAPI buffer when left_today <= EMERGENCY_BUFFER
    app.state.comps_api = SimpleNamespace(paid_plan=True, left_today=lambda: EMERGENCY_BUFFER)
    r_cap = client.post("/near-miss-log/force-price", data={"blocked_id": str(row_id), "day": today}, follow_redirects=True)
    assert r_cap.status_code == 200
    assert "Daily CompsAPI search buffer reached" in r_cap.text

    # Malformed ?day= does not 500
    r_bad = client.get("/near-miss-log?day=not-a-date")
    assert r_bad.status_code == 200

    # Guardrail: second-hand BlockedPost cannot be force-priced
    with sf() as db:
        bad_row = BlockedPost(
            day=today, fingerprint="fp-used-1", channel="deals", reason="second_hand",
            title="Used LEGO 75389", text="Pre-owned used item £20", last_at=datetime.now(timezone.utc),
        )
        db.add(bad_row)
        db.commit()
        bad_id = bad_row.id
    app.state.comps_api = SimpleNamespace(paid_plan=True, left_today=lambda: 50)
    r_guard = client.post("/near-miss-log/force-price", data={"blocked_id": str(bad_id), "day": today}, follow_redirects=True)
    assert r_guard.status_code == 200
    assert "Blocked by feed guardrails" in r_guard.text


# ---- 2. Zero-Waste Late-Day CompsAPI Sweep (21:00–23:30 UTC) ---------------------------------------------

@pytest.mark.asyncio
async def test_late_day_sweep_window_buffer_and_stock_check(app):
    sf = app.state.session_factory
    now_in = datetime(2026, 12, 30, 22, 15, tzinfo=timezone.utc)
    now_out = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)
    assert in_sweep_window(now_in) is True
    assert in_sweep_window(now_out) is False

    with sf() as db:
        db.add(BlockedPost(
            day="2026-12-30", fingerprint="sw-1", channel="deals", reason="searches_kept_for_winners",
            title="Dyson Airwrap Complete",
            text="Title: Dyson Airwrap Complete\nPrice: £220.00\nWas: £480.00\nhttps://www.currys.co.uk/p/1",
            last_at=now_in - timedelta(hours=2),
        ))
        db.add(BlockedPost(
            day="2026-12-30", fingerprint="sw-dead", channel="deals", reason="search_cap_reached",
            title="Black Library Limited Edition Book",
            text="Title: Black Library Limited Edition Book\nPrice: £50.00\nhttps://www.warhammer.com/p/dead",
            last_at=now_in - timedelta(hours=1),
        ))
        db.commit()

    enqueued = []

    class FakePool:
        def enqueue_nowait(self, lead):
            enqueued.append(lead)
            return True

    async def fake_check(url):
        return ("sold", "OOS") if "dead" in url else ("live", "In stock")

    # Outside window -> does nothing
    sweep_out = LateDaySweep(sf, app.state.settings, FakePool(), SimpleNamespace(paid_plan=True, left_today=lambda: 20), link_checker=fake_check, clock=lambda: now_out)
    assert (await sweep_out.run_once())["reason"] == "outside_window"

    # At emergency buffer (5 left) or 6 left (only 1 above buffer, <2 worst-case) -> strictly refuses
    sweep_buf = LateDaySweep(sf, app.state.settings, FakePool(), SimpleNamespace(paid_plan=True, left_today=lambda: EMERGENCY_BUFFER + 1), link_checker=fake_check, clock=lambda: now_in)
    assert (await sweep_buf.run_once())["reason"] == "buffer_protected"
    assert not enqueued

    # With 10 left -> skips dead link and queues live link via enqueue_nowait, never breaching buffer
    sweep_ok = LateDaySweep(sf, app.state.settings, FakePool(), SimpleNamespace(paid_plan=True, left_today=lambda: 10), link_checker=fake_check, clock=lambda: now_in)
    res = await sweep_ok.run_once()
    assert res["skipped_dead"] == 1
    assert res["queued"] == 1
    assert len(enqueued) == 1
    assert "Dyson Airwrap" in enqueued[0].unified_text


# ---- 3. Sniper Tier Urgent Alerts ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sniper_tier_detection_settings_and_ntfy_priority(app, client):
    sniper = _sniper_deal(buy=49.99, sold=115.0, net=45.0, roi=90.0, sold_30d=18, confidence="high")
    routine = _sniper_deal(buy=40.0, sold=75.0, net=20.0, roi=50.0, sold_30d=5, confidence="medium")

    assert is_sniper(sniper) is True
    assert alert_tier(sniper).sniper is True
    assert is_sniper(routine) is False
    assert alert_tier(routine).sniper is False

    # One-screen Buy -> eBay Median -> Net Profit layout
    alert = build_deal_alert(sniper, "https://deals.kashjelly.vip/reports/abc")
    assert alert.sniper is True
    assert alert.headline.startswith("SNIPER:")
    assert any("Buy £49.99 -> eBay Median £115.00 -> Net +£45.00" in line for line in alert.lines)

    # ntfy Priority 5 for Sniper vs quieter Priority 3 for Watchlist
    sent_headers = []

    class FakeHttp:
        async def post(self, url, content, headers):
            sent_headers.append(headers)
            return SimpleNamespace(status_code=200, text="ok")

    app.state.settings.ntfy_base_url = "http://ntfy"
    app.state.settings.ntfy_topic = "test-topic"
    await _send_ntfy(FakeHttp(), sniper, "https://deals.kashjelly.vip/reports/1", app.state.settings)
    await _send_ntfy(FakeHttp(), routine, "https://deals.kashjelly.vip/reports/2", app.state.settings)
    assert sent_headers[0]["Priority"] == "5"
    assert "dart" in sent_headers[0]["Tags"]
    assert sent_headers[1]["Priority"] == "3"

    # Editable Sniper settings persisted via POST /alerts
    resp = client.post("/alerts", data={
        "notify_high_roi": "1",
        "notify_min_tier": "sniper",
        "sniper_min_profit_gbp": "40",
        "sniper_min_roi_pct": "50",
        "sniper_min_sold_30d": "15",
        "sniper_require_high_confidence": "1",
    })
    assert resp.status_code == 200
    assert "SNIPER Instant-Buy only" in resp.text


# ---- 4. Second-Wave Restock Pinning (Zero Extra CompsAPI Spend) ------------------------------------------

def test_second_wave_restock_pinning_matches_and_toggles(app, client):
    sf = app.state.session_factory
    now = datetime.now(timezone.utc)
    deal = _sniper_deal(title="Pokemon Prismatic Evolutions ETB", buy=49.99, sold=115.0, net=45.0, roi=90.0, sold_30d=18,
                        url="https://www.smythstoys.com/uk/en-gb/p/999111")
    with sf() as db:
        db.add(deal)
        db.commit()
        deal_id = deal.id

    # 1-tap toggle pin via POST /deals/{id}/pin-restock + open-redirect protection
    r_pin = client.post(f"/deals/{deal_id}/pin-restock", headers={"referer": "//evil.com/phish"}, follow_redirects=False)
    assert r_pin.status_code == 303
    assert r_pin.headers["location"] == "/"
    assert deal_id in active_pin_deal_ids(sf, 1)

    # Second-wave restock match reuses stored eBay sold price (zero CompsAPI calls)
    hits = match_restock_wave(sf, title="Pokemon Prismatic Evolutions ETB", url="https://www.smythstoys.com/uk/en-gb/p/999111", price_gbp=49.99, now=now + timedelta(minutes=20))
    assert len(hits) == 1
    assert hits[0]["wave_number"] == 1
    assert hits[0]["net_profit_gbp"] > 30.0

    # Cooldown prevents duplicate ping 2 minutes later
    hits_dup = match_restock_wave(sf, title="Pokemon Prismatic Evolutions ETB", url="https://www.smythstoys.com/uk/en-gb/p/999111", price_gbp=49.99, now=now + timedelta(minutes=22))
    assert hits_dup == []

    # 1-tap toggle unpin
    r_unpin = client.post(f"/deals/{deal_id}/pin-restock", follow_redirects=False)
    assert r_unpin.status_code == 303
    assert deal_id not in active_pin_deal_ids(sf, 1)
