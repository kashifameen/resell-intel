"""Brand-new stock only: second-hand posts dropped, old second-hand deals moved to Passed."""

from __future__ import annotations

import pytest

from app.models import Deal
from app.schemas import BundleItem, ExtractedLead, IngestPayload
from app.services.normalizer import is_second_hand, normalize_ingest_payload
from app.services.reprice import hide_second_hand_once
from app.services.worker import is_second_hand_extract


@pytest.mark.parametrize("text,urls,expected", [
    ("Nike jacket £20", ["https://www.vinted.co.uk/items/1"], True),
    ("Stussy hoodie £15", ["https://www.depop.com/products/x"], True),
    ("Pre-owned iPhone 13 £250", [], True),
    ("Refurbished PS5 £300", [], True),
    ("LEGO 75367 £299.99 at Argos", ["https://www.argos.co.uk/p/1"], False),
    ("Switch OLED £249.99 used code SAVE10", ["https://www.currys.co.uk/p/1"], False),
    ("Dyson V15 brand new £399", [], False),
])
def test_is_second_hand(text, urls, expected):
    assert is_second_hand(text, urls) is expected


def test_ingest_drops_second_hand():
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="flips", content=(
        "Ralph Lauren fleece £18 https://www.vinted.co.uk/items/9")))
    assert lead is None and reason == "second_hand"


def test_ai_reading_of_second_hand_is_dropped():
    assert is_second_hand_extract(ExtractedLead(title="Barbour jacket", buy_url="https://www.vinted.co.uk/items/3"))
    assert is_second_hand_extract(ExtractedLead(title="Pokemon card", items=[BundleItem(name="Charizard", condition="Very good")]))
    assert not is_second_hand_extract(ExtractedLead(title="Pokemon ETB", buy_url="https://www.argos.co.uk/p/2",
                                                    items=[BundleItem(name="ETB", condition="New / Sealed")]))


def test_old_second_hand_deals_moved_to_passed(app, test_settings):
    def deal(i, url, platform="retail"):
        return Deal(id=i, title="item", retailer="r", buy_url=url, source_platform=platform, buy_price_gbp=10,
                    avg_sold_price_gbp=50, fee_amount_gbp=6, net_profit_gbp=30, net_roi_pct=300, qualified=True)

    with app.state.session_factory() as db:
        db.add_all([deal("v", "https://www.vinted.co.uk/items/1", "vinted"), deal("a", "https://www.argos.co.uk/p/1")])
        db.commit()
    assert hide_second_hand_once(app.state.session_factory, test_settings)["hidden"] == 1
    with app.state.session_factory() as db:
        assert db.get(Deal, "v").status == "passed" and db.get(Deal, "a").status == "new"
    assert hide_second_hand_once(app.state.session_factory, test_settings)["hidden"] == 1  # flag: once only
