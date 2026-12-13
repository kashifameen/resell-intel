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
