"""Post-to-alert timing and the stock check just before an alert (user, 21 Dec: alerts for things already sold)."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Deal
from app.services import alert_speed, worker
from app.services.link_checker import LinkCheck
from app.services.notifier import build_deal_alert

NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def _deal(**kw):
    base = dict(id="s1", title="Pokemon ETB", brand="Pokemon", retailer="Shop", buy_url="https://shop.example/products/etb",
                buy_price_gbp=50.0, avg_sold_price_gbp=120.0, fee_pct_used=13.0, fee_amount_gbp=15.6, shipping_gbp=4.5,
                net_profit_gbp=49.9, net_roi_pct=99.8, qualified=True, guild_name="G", channel_name="c", channel_id="1",
                raw_text="x", posted_at=NOW())
    return Deal(**{**base, **kw})


def test_posted_time_is_the_posts_own_and_never_in_the_future():
    assert alert_speed.parse_posted("2026-12-21T10:00:00+00:00") == datetime(2026, 12, 21, 10, tzinfo=timezone.utc)
    assert alert_speed.parse_posted("") is None and alert_speed.parse_posted("nonsense") is None
    assert alert_speed.parse_posted("2999-01-01T00:00:00Z") <= NOW()


@pytest.mark.parametrize("check,age_min,alerted", [
    (LinkCheck("sold", "sold out", certain=True), 0, False),   # the shop's own data says gone
    (LinkCheck("sold", "out of stock"), 0, True),              # just posted: the page may lag the restock
    (LinkCheck("sold", "out of stock"), 60, False),
    (LinkCheck("unknown", "HTTP 403"), 60, True),              # refused: never costs an alert
    (LinkCheck("live", "in stock"), 60, True),
])
def test_sold_out_items_are_not_alerted(app, monkeypatch, check, age_min, alerted):
    sent, agents = [], []

    async def fake_send(deal, settings, **kw):
        sent.append(deal.id)
        return {"ntfy": True}

    async def fake_check(url, client, price=None, *, user_agent=""):
        agents.append(user_agent)
        return check

    monkeypatch.setattr(worker, "send_deal_notifications", fake_send)
    monkeypatch.setattr(alert_speed, "classify_buy_link", fake_check)
    settings = app.state.settings.model_copy(update={"alert_stock_check_enabled": True})
    with app.state.session_factory() as db:
        db.add(_deal(posted_at=NOW() - timedelta(minutes=age_min)))
        db.commit()
        deal = db.get(Deal, "s1")
        _ = deal.comps
        db.expunge(deal)
    assert asyncio.run(worker.dispatch_user_notifications(deal, settings, app.state.session_factory)) is alerted
    assert bool(sent) is alerted and "Mozilla" not in agents[0]
    with app.state.session_factory() as db:
        assert (db.get(Deal, "s1").link_status == "sold") is (check.certain and not alerted)


def test_alert_shows_real_age_and_only_claims_stock_it_checked():
    old = build_deal_alert(_deal(stock_urgency="Hot list", posted_at=NOW() - timedelta(hours=3)), "r")
    assert old.stale and not old.urgent and "posted 3h ago" in old.lines[3] and "In stock (" not in old.lines[3]
    checked = build_deal_alert(_deal(stock_urgency="Hot list", posted_at=NOW() - timedelta(hours=3), link_status="live",
                                     link_status_detail="in stock at £50.00", link_checked_at=NOW()), "r")
    assert checked.urgent and not checked.stale and "In stock (just checked)" in checked.lines[3]


def test_health_reports_each_leg(client, app, test_settings):
    client.post("/api/ingest", headers={"X-API-Key": test_settings.ingest_secret}, json={
        "guild_name": "G", "channel_name": "general", "channel_id": "1", "content": "hi",
        "timestamp": (NOW() - timedelta(seconds=20)).isoformat()})
    with app.state.session_factory() as db:
        db.add(_deal(posted_at=NOW() - timedelta(seconds=90), notified_at=NOW()))
        db.commit()
    speed = client.get("/health").json()["alert_speed"]
    assert 19 <= speed["discord_to_app"]["median_s"] <= 25
    assert 85 <= speed["post_to_alert_7d"]["discord"]["median_s"] <= 95


def test_card_age_uses_the_original_post(client, app):
    with app.state.session_factory() as db:
        db.add(_deal(posted_at=NOW() - timedelta(hours=5)))
        db.commit()
    assert "5h ago" in client.get("/").text
