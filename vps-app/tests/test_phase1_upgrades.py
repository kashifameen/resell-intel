"""Phase 1 upgrades: watchlist (instant, no AI), alert tiers, leaner alerts with check links, the faster trending
feed, and per-channel counts that survive restarts."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.models import Deal, LedgerEntry, SoldComp, WatchItem
from app.services import alert_tier as tiers
from app.services.alert_tier import HIGH, IGNORE, WATCH, alert_tier, price_history_url, rrp_of
from app.services.deal_feeds import TRENDING, DealFeeds
from app.services.notifier import build_deal_alert, discord_webhook_ok, send_discord_text
from app.services.watchlist import Watchlist, detect_kind, hit_alert, term_matches
from app.services.worker import ChannelActivity

from conftest import login, register_user

POST = ("[Embed 1]\nTitle: LEGO Marvel 76178 Daily Bugle\nURL: https://www.debenhams.com/product/lego-76178\n"
        "Price: £104.99\nOld Price: £299.99")


def _deal(**extra) -> Deal:
    fields = dict(
        id="t1", channel_name="restock-oos-monitor", raw_text=POST, title="LEGO Marvel 76178 Daily Bugle",
        brand="LEGO", sku="76178", retailer="Debenhams", buy_url="https://www.debenhams.com/product/lego-76178",
        buy_price_gbp=104.99, avg_sold_price_gbp=425.0, net_profit_gbp=258.26, net_roi_pct=246.0, qualified=True,
        also_at_json="[]", stock_urgency="Check Stock", link_status="unchecked",
    )
    fields.update(extra)
    return Deal(**fields)


# ------------------------------------------------------------------------------------------------ alert tiers
def test_tiers_follow_margin_and_confidence():
    tiers.configure(SimpleNamespace(tier_high_min_profit_gbp=30.0, tier_high_min_roi_pct=40.0), lambda name: False)
    assert alert_tier(_deal(qualified=False)).name == IGNORE
    assert alert_tier(_deal(link_status="sold")).name == IGNORE

    lone = alert_tier(_deal())  # big margin but one shop, no sold prices, unproven channel
    assert lone.name == WATCH and "only one source" in lone.why

    two_shops = alert_tier(_deal(also_at_json=json.dumps([{"retailer": "Argos", "url": "https://x", "price_gbp": 110}])))
    assert two_shops.name == HIGH and "seen at 2 shops" in two_shops.why and two_shops.label == "HIGH PRIORITY"

    sold = _deal()
    sold.comps = [SoldComp(price_gbp=420 + i, title="x") for i in range(3)]
    assert alert_tier(sold).name == HIGH and "3 sold prices" in alert_tier(sold).why

    modest = _deal(net_profit_gbp=18.0, net_roi_pct=30.0, also_at_json=json.dumps([{"retailer": "A", "url": "u", "price_gbp": 1}]))
    assert alert_tier(modest).name == WATCH  # trusted, but the margin is moderate

    assert alert_tier(_deal(net_profit_gbp=16.0, net_roi_pct=26.0, stock_urgency="Restock")).name == HIGH

    tiers.configure(SimpleNamespace(), lambda name: name == "restock-oos-monitor")
    assert alert_tier(_deal()).name == HIGH and "proven channel" in alert_tier(_deal()).why
    tiers.configure(SimpleNamespace(), lambda name: False)


def test_alert_is_four_short_lines_with_the_three_check_links():
    alert = build_deal_alert(_deal(stock_urgency="Restock"), "https://app/reports/t1")
    assert alert.tier == HIGH and alert.urgent
    assert alert.headline.startswith("HIGH PRIORITY: +£258 (246%) buy £104.99")
    assert alert.lines[1] == "Buy £104.99 at Debenhams · RRP £299.99 (65% off)"
    assert alert.lines[2].startswith("Est. profit £258.26 (246% ROI) · sells about £425.00")
    assert alert.lines[3].startswith("Stock: Back in stock")
    assert [label for label, _ in alert.links] == ["Buy", "eBay sold", "Price history"]
    assert "LH_Sold=1" in alert.sold_url and "pricespy.co.uk/search?search=LEGO+76178" in alert.history_url
    assert rrp_of(_deal()) == 299.99 and rrp_of(_deal(raw_text="Title: x\nPrice: £104.99")) is None

    amazon = _deal(buy_url="https://www.amazon.co.uk/dp/B0ABCDE123", raw_text="Title: x\nURL: https://www.amazon.co.uk/dp/B0ABCDE123\nPrice: £10\nASIN: B0ABCDE123")
    assert price_history_url(amazon) == "https://keepa.com/#!product/2-B0ABCDE123"


def test_feed_card_shows_the_tier(client, app):
    with app.state.session_factory() as db:
        db.add(_deal(fee_pct_used=13.0, fee_amount_gbp=55.0, shipping_gbp=6.5, guild_name="G", channel_id="1"))
        db.commit()
    html = client.get("/").text
    assert 'data-tier="watchlist"' in html or 'data-tier="high"' in html


def test_high_only_users_are_not_sent_watchlist_tier_deals(client, app, monkeypatch):
    from app.services import worker

    sent = []

    async def fake_send(deal, settings, **kwargs):
        sent.append(deal.id)
        return {"ntfy": True}

    monkeypatch.setattr(worker, "send_deal_notifications", fake_send)
    deal = _deal(channel_name="some-new-channel")
    assert asyncio.run(worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory))
    assert sent == ["t1"]

    assert client.post("/alerts", data={"notify_high_roi": "1", "notify_min_tier": "high"}).status_code == 200
    sent.clear()
    assert not asyncio.run(worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory))
    hot = _deal(stock_urgency="Restock")
    assert asyncio.run(worker.dispatch_user_notifications(hot, app.state.settings, app.state.session_factory))


def test_discord_alerts_only_go_to_real_webhook_addresses():
    assert discord_webhook_ok("https://discord.com/api/webhooks/123456/abc-DEF_123")
    assert not discord_webhook_ok("https://evil.example/api/webhooks/1/x")
    assert not discord_webhook_ok("http://discord.com/api/webhooks/1/x")

    calls = []

    class Client:
        async def post(self, url, json):
            calls.append((url, json))
            return SimpleNamespace(status_code=204, text="")

    ok = SimpleNamespace(discord_webhook_url="https://discord.com/api/webhooks/1/tok")
    assert asyncio.run(send_discord_text(Client(), ok, title="T", body="B", links=[("Buy", "https://shop/x")], high=True))
    embed = calls[0][1]["embeds"][0]
    assert embed["title"] == "T" and "[Buy](https://shop/x)" in embed["description"]
    assert calls[0][1]["allowed_mentions"] == {"parse": []}
    assert not asyncio.run(send_discord_text(Client(), SimpleNamespace(discord_webhook_url="https://x.example/h"), title="T", body="B"))


# -------------------------------------------------------------------------------------------------- watchlist
def test_watch_kinds_and_matching():
    assert detect_kind("76178") == "sku" and detect_kind("WH-1000XM5") == "sku"
    assert detect_kind("prismatic evolutions etb") == "keyword" and detect_kind("lego") == "keyword"
    assert detect_kind("https://www.argos.co.uk/product/1") == "url"

    title = "LEGO Marvel 76178 Daily Bugle"
    assert term_matches("sku", "76178", title, POST, [])
    assert not term_matches("sku", "7617", title, POST, [])  # part of a longer number is not a match
    assert term_matches("keyword", "daily bugle lego", title, POST, [])
    assert not term_matches("keyword", "daily planet", title, POST, [])
    urls = ["https://www.debenhams.com/product/lego-76178?utm=1"]
    assert term_matches("url", "https://debenhams.com/product/lego-76178/", title, POST, urls)
    assert not term_matches("url", "https://debenhams.com/product/other", title, POST, urls)


def test_watchlist_page_add_hit_alert_and_bought(client, app):
    assert client.post("/watchlist", data={"term": "x"}).status_code == 400
    assert client.post("/watchlist", data={"term": "76178", "target_price_gbp": "120"}, follow_redirects=False).status_code == 303
    assert client.post("/watchlist", data={"term": "76178", "target_price_gbp": "50"}, follow_redirects=False).status_code == 303
    page = client.get("/watchlist").text
    assert "Set / model number" in page and "at or under £120.00" in page

    watch: Watchlist = app.state.watchlist
    urls = ["https://www.debenhams.com/product/lego-76178"]
    hits = watch.check(POST, urls, "restock-oos-monitor")
    assert len(hits) == 1 and hits[0].price_gbp == 104.99 and hits[0].target_price_gbp == 120.0  # the £50 watch stays quiet
    assert watch.check(POST, urls, "restock-oos-monitor") == []  # the same page does not alert twice
    title, body = hit_alert(hits[0])
    assert title.startswith("WATCHLIST HIT: 76178 - £104.99") and "your target £120.00" in body and "65% off" in body

    with app.state.session_factory() as db:
        row = db.get(WatchItem, hits[0].item_id)
        assert row.hits == 1 and row.last_hit_price_gbp == 104.99 and row.last_hit_url == urls[0]
    assert "Latest hit" in client.get("/watchlist").text

    assert client.post(f"/watchlist/{hits[0].item_id}/bought", data={"actual_buy_gbp": "99.99"}, follow_redirects=False).status_code == 303
    with app.state.session_factory() as db:
        entry = db.query(LedgerEntry).one()
        assert entry.actual_buy_gbp == 99.99 and entry.source == "watchlist" and "76178" in entry.title

    other = register_user(app, "second@example.com")
    assert other.post(f"/watchlist/{hits[0].item_id}/delete", follow_redirects=False).status_code == 404  # not theirs
    assert client.post(f"/watchlist/{hits[0].item_id}/toggle", follow_redirects=False).status_code == 303
    assert watch.status()["active"] == 1  # one paused, one left


def test_watchlist_needs_a_login(anon_client):
    assert anon_client.get("/watchlist", follow_redirects=False).status_code == 303


def test_a_matching_post_alerts_even_from_a_channel_we_do_not_analyse(client, app):
    sent = []

    async def notify(hit):
        sent.append(hit)

    app.state.watchlist.notify = notify
    client.post("/watchlist", data={"term": "daily bugle"}, follow_redirects=False)
    payload = {
        "guild_name": "G", "channel_name": "asos", "channel_id": "99", "category_name": "SNEAKER MONITORS HUB", "message_id": "1",
        "content": "", "timestamp": "2026-12-20T10:00:00+00:00",
        "embeds": [{"title": "LEGO Marvel 76178 Daily Bugle", "url": "https://www.debenhams.com/product/lego-76178",
                    "fields": [{"name": "Price", "value": "£104.99"}]}],
    }
    resp = client.post("/api/ingest", json=payload, headers={"X-API-Key": app.state.settings.ingest_secret})
    assert resp.status_code == 202 and resp.json()["reason"] == "not_watched"  # no AI spent on this channel
    assert app.state.worker_pool.stats["watchlist_hit"] == 1
    assert len(sent) == 1 and sent[0].price_gbp == 104.99


# ------------------------------------------------------------------------------------------- feeds and channels
@pytest.mark.asyncio
async def test_trending_can_be_read_alone(test_settings):
    fetched = []

    class Feeds(DealFeeds):
        async def _fetch(self, client, tag):
            fetched.append(tag)
            return ""

    async def handle(payload):
        return {"status": "queued"}

    feeds = Feeds(test_settings.model_copy(update={"deal_feed_tags": "lego,pokemon", "deal_feed_trending": True}),
                  handle, http_client=object())
    await feeds.poll([TRENDING])
    assert fetched == [TRENDING] and feeds._first is True  # a trending-only run is not the first full run
    fetched.clear()
    await feeds.poll()
    assert fetched == [TRENDING, "lego", "pokemon"] and feeds._first is False


def test_channel_counts_survive_a_restart(app):
    first = ChannelActivity(app.state.session_factory)
    for what in ("received", "received", "queued", "skip:no_margin_at_rrp"):
        first.record("42", "smythstoys-online", what)
    first.flush()
    after_restart = ChannelActivity(app.state.session_factory)
    after_restart.record("42", "smythstoys-online", "received")
    week = after_restart.history(7)
    assert week["42"]["received"] == 3 and week["42"]["queued"] == 1 and week["42"]["skip:no_margin_at_rrp"] == 1
