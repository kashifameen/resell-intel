"""Only flips/releases/deals channels are analysed (never shoes or chat), and repeats of the same item are skipped."""

from __future__ import annotations

import pytest

from app.models import Deal
from app.schemas import IngestPayload
from app.services.channel_picker import score_channel
from app.services.normalizer import content_fingerprint, normalize_ingest_payload

HEADERS = {"X-API-Key": "super-secret-ingest-key"}


@pytest.mark.parametrize("name,category,watch", [
    ("🃏┇tcg-singles", "", False),  # singles are mostly second-hand
    ("🃏┇tcg-sealed", "", True),
        ("pokemon-raffles", "", True),
    ("vinted-finds", "", False),
    ("depop", "FLIPS", False),
    ("online-flips", "", True),
    ("🐎┇ralph-lauren", "", True),
    ("💷┇50-percent-off-deals", "", True),
    ("price-errors", "", True),
    ("argos", "UK MONITORS", True),
    ("lego-releases", "RELEASES", True),
    ("nike-releases", "RELEASES", True),
    ("restocks", "👟 SNEAKERS", True),
    ("general", "💸 FLIPS", False),
    ("off-topic", "", False),
    ("announcements", "", False),
    ("us-deals", "", False),
    ("ticket-drops", "", False),
    ("random", "COMMUNITY", False),
])
def test_channel_scoring(name, category, watch):
    assert score_channel(name, category)[0] is watch


def test_history_keeps_a_channel_that_made_money():
    assert score_channel("bobs-corner", "", produced_deals=True) == (True, "has produced qualifying deals")
    assert score_channel("ticket-corner", "", produced_deals=True)[0] is False  # tickets never


def test_catalogue_settings_and_overrides(client):
    body = {"guild": "UK Cooks", "channels": [
        {"id": "11", "name": "argos-deals", "category": "💸 FLIPS", "position": 0},
        {"id": "12", "name": "ticket-restocks", "category": "RELEASES", "position": 1},
        {"id": "13", "name": "chill", "category": "COMMUNITY", "position": 2},
    ]}
    assert client.post("/api/forwarder/channels", json=body).status_code == 401
    r = client.post("/api/forwarder/channels", json=body, headers=HEADERS)
    assert r.status_code == 202 and r.json()["watching"] == 1 and r.json()["channels_known"] == 3

    page = client.get("/settings").text
    assert 'id="channel-picker"' in page and "#argos-deals" in page and "skip: ticket" in page

    def ingest(cid, name, content="LEGO 75375 Millennium Falcon £39.99 https://www.argos.co.uk/product/1"):
        return client.post("/api/ingest", headers=HEADERS, json={
            "channel_id": cid, "channel_name": name, "category_name": "", "content": content}).json()

    assert ingest("12", "ticket-restocks")["reason"] == "not_watched"
    assert ingest("13", "chill")["reason"] == "not_watched"
    page = client.get("/settings").text
    assert 'id="busy-skipped"' in page and "#chill" in page.split('id="busy-skipped"')[1].split("</ul>")[0]
    assert client.post("/admin/channels/13", data={"mode": "watch"}).status_code == 200
    assert ingest("13", "chill", "LEGO 10311 Orchid £24.99 https://www.argos.co.uk/product/2")["status"] == "queued"
    client.post("/admin/channels/13", data={"mode": ""})
    assert ingest("13", "chill", "LEGO 10312 £24.99 https://www.argos.co.uk/product/3")["reason"] == "not_watched"
    assert client.get("/health").json()["channels"]["channels_known"] == 3


def test_repost_of_the_same_item_is_not_analysed_again(client):
    first = ("@everyone\n**LEGO 75375 Millennium Falcon** now £39.99 at Argos\nStock: 12\n"
             "https://www.argos.co.uk/product/9186911?tag=abc\nPosted 12:01")
    reply = ("LEGO 75375 Millennium Falcon now £39.99 at Argos\nStock: 3\n"
             "https://bit.ly/xyz123\nPosted 12:09")  # different link, stock and time: same deal
    other = "LEGO 75375 Millennium Falcon now £34.99 at Argos https://bit.ly/abc999"  # new price = new deal

    def ingest(content, cid="21", name="argos-deals"):
        return client.post("/api/ingest", headers=HEADERS, json={
            "channel_id": cid, "channel_name": name, "content": content}).json()

    assert ingest(first)["status"] == "queued"
    assert ingest(reply, cid="22", name="uk-deals")["reason"] == "duplicate_24h"  # cross-channel too
    assert ingest(other)["status"] == "queued"


def test_content_fingerprint_ignores_noise_but_keeps_details():
    a = content_fingerprint("[Embed 1]\nTitle: LEGO 10311 Orchid\nPrice: £24.99\nStock: 9\nFooter: Bot • 10:01")
    b = content_fingerprint("<@&123> LEGO 10311 Orchid\nPrice: £24.99\nStock: 1 posted 4 mins ago")
    assert a == b == "lego 10311 orchid price £24.99"
    assert content_fingerprint("LEGO 10312 £24.99") != content_fingerprint("LEGO 10311 £24.99")
    lead, _ = normalize_ingest_payload(IngestPayload(channel_name="x", content="LEGO 10311 Orchid now only £24.99 at Argos"))
    assert lead.extra_hashes  # content key recorded alongside the primary one


def _deal(n, channel, profit, qualified):
    return Deal(channel_name=channel, title=f"Item {n}", buy_price_gbp=10.0,
                avg_sold_price_gbp=10.0 + profit, fee_amount_gbp=1.0, net_profit_gbp=profit,
                net_roi_pct=profit * 10, qualified=qualified)


def test_channels_earn_their_place_with_30_pound_deals(app):
    from app.services.channel_picker import ChannelPicker

    with app.state.session_factory() as db:
        db.add_all([_deal(n, "lego-sealed", 8.0, n < 5) for n in range(45)])  # busy, only small wins
        db.add_all([_deal(n, "outerwear", 2.0, False) for n in range(10)]
                   + [_deal(98, "outerwear", 54.0, True), _deal(99, "outerwear", 40.0, True)])
        db.add_all([_deal(n, "uk-raffles", 0.0, False) for n in range(30)])  # raffles never become deals
        db.add_all([_deal(n, "vinted-steals", 60.0, True) for n in range(5)])
        db.commit()
    picker = ChannelPicker(app.state.session_factory, min_profit=lambda: 30.0)

    watch, reason = picker.decide("1", "lego-sealed")
    assert watch is False and reason == "no £30+ win rate (0/45): free eBay check only"
    assert picker.free_watch_only("1", "lego-sealed") and not picker.free_watch_only("9", "ticket-restocks")
    watch, reason = picker.decide("2", "outerwear")
    assert watch is True and reason == "proven: 2/12 new-item deals £30+ (17%) in 30 days"
    assert picker.is_proven("outerwear") and not picker.is_proven("lego-sealed") and picker.any_proven
    assert picker.decide("3", "argos-deals")[0] is True  # no history yet: the name decides
    assert picker.decide("4", "uk-raffles")[0] is True  # raffle channels are never pruned
    assert picker.decide("5", "online-flips") == (True, "focus channel (online flips): always watched, AI first")
    assert picker.is_proven("online-flips")
    assert picker.decide("6", "vinted-steals")[0] is False and picker.stats("vinted-steals") == (5, 5)
    assert picker._winner_profit["outerwear"] in (40.0, 54.0)


def test_the_second_servers_deals_do_not_touch_the_record_of_a_channel_of_the_same_name(app):
    from app.services.channel_picker import ChannelPicker
    from app.services.shop_list import SECOND_GUILD

    def second(*deals):
        for deal in deals:
            deal.guild_name = SECOND_GUILD
        return deals

    with app.state.session_factory() as db:
        db.add_all([_deal(n, "restocks", 40.0 if n < 2 else 1.0, n < 2) for n in range(30)])  # proven: 2 of 30
        db.add_all(second(*[_deal(n, "restocks", 1.0, False) for n in range(15)]))  # 2 of 45 would not be
        db.add_all([_deal(n, "lego-drops-uk", 1.0, False) for n in range(3)])
        db.add_all(second(*[_deal(n, "lego-drops-uk", 90.0, True) for n in range(3)]))  # nor is a main channel proven by it
        db.add_all(second(*[_deal(n, "argos-deals", 1.0, False) for n in range(25)]))  # one that only the second server has is judged by its own
        db.add_all(second(*[_deal(n, "gem-finds", 60.0, True) for n in range(3)]))
        db.commit()
    picker = ChannelPicker(app.state.session_factory, min_profit=lambda: 30.0)
    assert picker.stats("restocks") == (30, 2) and picker.is_proven("restocks") and picker._winner_profit["restocks"] == 40.0
    assert picker.stats("lego-drops-uk") == (3, 0) and not picker.is_proven("lego-drops-uk") and "lego-drops-uk" not in picker._winner_profit
    assert picker.decide("1", "argos-deals") == (False, "no £30+ win rate (0/25): free eBay check only")
    assert picker.is_proven("gem-finds")


def test_budget_kept_for_proven_channels(client, app):
    with app.state.session_factory() as db:
        db.add_all([_deal(1, "outerwear", 54.0, True), _deal(2, "outerwear", 44.0, True)])
        db.commit()
    app.state.channel_picker.refresh()
    budget = app.state.ai_budget
    budget.used_share = lambda: 0.7  # 70% of this hour's released allowance already spent

    def ingest(name, content):
        return client.post("/api/ingest", headers=HEADERS, json={"channel_id": "5", "channel_name": name, "content": content}).json()

    held = ingest("argos-deals", "LEGO 10497 Galaxy Explorer £120 https://www.argos.co.uk/product/77")
    assert held == {"status": "screening", "reason": "budget_kept_for_proven"}  # free eBay check, not ignored
    assert ingest("outerwear", "Barbour Bedale jacket £40 https://www.johnlewis.com/p/78")["status"] == "queued"


def test_old_15_pound_bar_is_raised_once(test_settings, tmp_path):
    from app.main import create_app
    from app.services.worker import get_or_create_runtime_settings

    settings = test_settings.model_copy(update={"default_min_net_profit_gbp": 30.0})
    first = create_app(custom_settings=test_settings)  # creates the feed settings at the old £15
    with first.state.session_factory() as db:
        assert get_or_create_runtime_settings(db, test_settings).min_net_profit_gbp == 15.0
    second = create_app(custom_settings=settings)
    with second.state.session_factory() as db:
        row = get_or_create_runtime_settings(db, settings)
        assert row.min_net_profit_gbp == 30.0
        row.min_net_profit_gbp = 15.0  # admin chooses £15 again later: never overridden
        db.commit()
    third = create_app(custom_settings=settings)
    with third.state.session_factory() as db:
        assert get_or_create_runtime_settings(db, settings).min_net_profit_gbp == 15.0


def test_below_bar_channel_is_screened_for_free_and_escalated(client, app, monkeypatch):
    from app.services import free_screen

    with app.state.session_factory() as db:
        db.add_all([_deal(n, "lego-sealed", 5.0, False) for n in range(41)])
        db.commit()
    app.state.channel_picker.refresh()
    screened = []
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: screened.append(lead) or True)
    r = client.post("/api/ingest", headers=HEADERS, json={"channel_id": "7", "channel_name": "lego-sealed",
                                                         "content": "LEGO 75192 Millennium Falcon £420 https://www.argos.co.uk/p/9"}).json()
    assert r == {"status": "screening", "reason": "below_bar_channel"} and len(screened) == 1
    assert client.get("/health").json()["pipeline"]["ingest_free_screen_below_bar_channel"] == 1


def test_free_screen_reads_post_and_uses_ebay_only(app, monkeypatch):
    import asyncio
    from app.schemas import SoldCompItem
    from app.services.free_screen import parse_price, potential_profit, search_phrase

    text = "@here\n[Embed 1]\nTitle: LEGO Star Wars 75192 Millennium Falcon - RESTOCK\nPrice: £420.00\nURL: https://www.argos.co.uk/p/9"
    assert parse_price(text) == 420.0
    assert search_phrase(text) == "LEGO Star Wars 75192 Millennium Falcon"
    assert search_phrase("Barbour Bedale wax jacket now only £40 https://vinted.co.uk/items/1") == "Barbour Bedale wax jacket"
    assert round(potential_profit(40.0, [100.0, 110.0, 400.0], fee_pct=13.0, shipping=4.5), 2) == 42.50  # £400 outlier left out

    sold = {"price": 560.0}

    async def _sold(query, **kw):
        assert query == "LEGO Star Wars 75192 Millennium Falcon"
        return [SoldCompItem(price_gbp=sold["price"], title="t"), SoldCompItem(price_gbp=sold["price"], title="t")], True

    monkeypatch.setattr("app.services.free_screen.fetch_ebay_uk_sold_comps_checked", _sold)
    lead, _ = normalize_ingest_payload(IngestPayload(channel_name="lego-sealed", content=text))
    screener = app.state.free_screener
    queued = []
    monkeypatch.setattr(screener.worker_pool, "enqueue_nowait", lambda l: queued.append(l) or True)

    assert asyncio.run(screener.screen(lead)) is True and queued  # £560 sold vs £420: ~£63 profit -> AI
    sold["price"] = 470.0
    assert asyncio.run(screener.screen(lead)) is False  # ~£4 profit: stays free, no AI call
    assert screener.stats["escalated_to_ai"] == 1 and screener.stats["below_bar"] == 1


def test_priority_channel_is_watched_and_first_for_the_ai_budget(app):
    from app.services.channel_picker import ChannelPicker, is_priority_channel, set_priority_channels

    set_priority_channels("restock-oos-monitor")
    picker = ChannelPicker(app.state.session_factory, min_profit=lambda: 30.0)
    assert is_priority_channel("⚡┇restock-oos-monitor") and not is_priority_channel("⚡┇restock-monitor")
    assert picker.is_proven("⚡┇restock-oos-monitor") and not picker.is_proven("⚡┇restock-monitor")
    watch, reason = picker.decide("99", "⚡┇restock-oos-monitor", "🧩LEGO INVESTING HUB 🧩")
    assert watch and reason.startswith("priority channel")
