"""Only flips/releases/deals channels are analysed (never shoes or chat), and repeats of the same item are skipped."""

from __future__ import annotations

import pytest

from app.models import Deal
from app.schemas import IngestPayload
from app.services.channel_picker import score_channel
from app.services.normalizer import content_fingerprint, normalize_ingest_payload

HEADERS = {"X-API-Key": "super-secret-ingest-key"}


@pytest.mark.parametrize("name,category,watch", [
    ("🃏┇tcg-singles", "", True),
    ("🐎┇ralph-lauren", "", True),
    ("💷┇50-percent-off-deals", "", True),
    ("price-errors", "", True),
    ("argos", "UK MONITORS", True),
    ("lego-releases", "RELEASES", True),
    ("nike-releases", "RELEASES", False),
    ("restocks", "👟 SNEAKERS", False),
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
    assert score_channel("shoe-corner", "", produced_deals=True)[0] is False  # shoes never


def test_catalogue_settings_and_overrides(client):
    body = {"guild": "UK Cooks", "channels": [
        {"id": "11", "name": "tcg-singles", "category": "💸 FLIPS", "position": 0},
        {"id": "12", "name": "jordan-restocks", "category": "RELEASES", "position": 1},
        {"id": "13", "name": "chill", "category": "COMMUNITY", "position": 2},
    ]}
    assert client.post("/api/forwarder/channels", json=body).status_code == 401
    r = client.post("/api/forwarder/channels", json=body, headers=HEADERS)
    assert r.status_code == 202 and r.json()["watching"] == 1 and r.json()["channels_known"] == 3

    page = client.get("/settings").text
    assert 'id="channel-picker"' in page and "#tcg-singles" in page and "skip: jordan" in page

    def ingest(cid, name, content="Pokemon 151 ETB £39.99 https://www.argos.co.uk/product/1"):
        return client.post("/api/ingest", headers=HEADERS, json={
            "channel_id": cid, "channel_name": name, "category_name": "", "content": content}).json()

    assert ingest("12", "jordan-restocks")["reason"] == "not_watched"
    assert ingest("13", "chill")["reason"] == "not_watched"
    assert client.post("/admin/channels/13", data={"mode": "watch"}).status_code == 200
    assert ingest("13", "chill", "LEGO 10311 Orchid £24.99 https://www.argos.co.uk/product/2")["status"] == "queued"
    client.post("/admin/channels/13", data={"mode": ""})
    assert ingest("13", "chill", "LEGO 10312 £24.99 https://www.argos.co.uk/product/3")["reason"] == "not_watched"
    assert client.get("/health").json()["channels"]["channels_known"] == 3


def test_repost_of_the_same_item_is_not_analysed_again(client):
    first = ("@everyone\n**Pokemon 151 Elite Trainer Box** now £39.99 at Argos\nStock: 12\n"
             "https://www.argos.co.uk/product/9186911?tag=abc\nPosted 12:01")
    reply = ("Pokemon 151 Elite Trainer Box now £39.99 at Argos\nStock: 3\n"
             "https://bit.ly/xyz123\nPosted 12:09")  # different link, stock and time: same deal
    other = "Pokemon 151 Elite Trainer Box now £34.99 at Argos https://bit.ly/abc999"  # new price = new deal

    def ingest(content, cid="21", name="tcg-sealed"):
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
        db.add_all([_deal(n, "outerwear", 2.0, False) for n in range(10)] + [_deal(99, "outerwear", 54.0, True)])
        db.commit()
    picker = ChannelPicker(app.state.session_factory, min_profit=lambda: 30.0)

    watch, reason = picker.decide("1", "lego-sealed")
    assert watch is False and reason == "no £30+ deal in its last 45 (14 days)"
    watch, reason = picker.decide("2", "outerwear")
    assert watch is True and reason == "1 deal £30+ in 14 days"
    assert picker.is_proven("outerwear") and not picker.is_proven("lego-sealed") and picker.any_proven
    assert picker.decide("3", "tcg-singles")[0] is True  # no history yet: the name decides


def test_budget_kept_for_proven_channels(client, app):
    with app.state.session_factory() as db:
        db.add(_deal(1, "outerwear", 54.0, True))
        db.commit()
    app.state.channel_picker.refresh()
    budget = app.state.ai_budget
    budget.used_share = lambda: 0.7  # 70% of this hour's released allowance already spent

    def ingest(name, content):
        return client.post("/api/ingest", headers=HEADERS, json={"channel_id": "5", "channel_name": name, "content": content}).json()

    assert ingest("tcg-singles", "Charizard PSA 9 £120 https://www.vinted.co.uk/items/77")["reason"] == "budget_kept_for_proven"
    assert ingest("outerwear", "Barbour Bedale £40 https://www.vinted.co.uk/items/78")["status"] == "queued"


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
