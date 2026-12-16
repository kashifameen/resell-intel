"""No Pokémon/TCG deals (singles or sealed): their sold prices mislead. Flips first; card raffles still count."""

from __future__ import annotations

import pytest

from app.models import Deal
from app.schemas import ExtractedLead, IngestPayload
from app.services.channel_picker import score_channel
from app.services.normalizer import is_trading_card, normalize_ingest_payload
from app.services.reprice import hide_trading_cards_once
from app.services.worker import is_trading_card_extract


@pytest.mark.parametrize("text,expected", [
    ("Pokemon 151 ETB £39.99 at Argos", True),
    ("Pokémon Prismatic Evolutions booster bundle £25", True),
    ("One Piece booster box £90", True),
    ("Topps Chrome hobby box £120", True),
    ("Charizard PSA 10 £400", True),
    ("LEGO 75367 Venator £299.99 at Argos", False),
    ("PS5 Slim £349 at Currys", False),
    ("Ralph Lauren jacket £60 at John Lewis", False),
])
def test_is_trading_card(text, expected):
    assert is_trading_card(text) is expected


def test_ingest_drops_trading_cards():
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="online-flips", content=(
        "Pokemon Surging Sparks ETB now £39.99 https://www.argos.co.uk/product/1")))
    assert lead is None and reason == "trading_cards"
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="online-flips", content=(
        "PS5 Slim now £349.99 https://www.currys.co.uk/product/2")))
    assert lead is not None and reason is None


def test_ai_reading_of_cards_is_dropped():
    assert is_trading_card_extract(ExtractedLead(title="Pokemon 151 Elite Trainer Box", buy_url="https://www.argos.co.uk/p/1"))
    assert is_trading_card_extract(ExtractedLead(title="Sealed box", buy_url="https://www.pokemoncenter.com/en-gb/p/1"))
    assert not is_trading_card_extract(ExtractedLead(title="LEGO 10497 Galaxy Explorer", buy_url="https://www.argos.co.uk/p/2"),
                                       "online-flips")


@pytest.mark.parametrize("name,watch", [
    ("pokemon-deals", False),
    ("🃏┇tcg-restocks", False),
    ("pokemon-raffles", True),   # raffles still feed the raffle board
    ("tcg-releases", True),
    ("online-flips", True),
    ("uk-flips", True),
    ("argos-deals", True),
])
def test_card_channels_skipped_unless_raffles(name, watch):
    assert score_channel(name)[0] is watch


def test_old_card_deals_moved_to_passed(app, test_settings):
    def deal(i, title, category):
        return Deal(id=i, title=title, retailer="r", buy_url="https://www.argos.co.uk/p/1", category=category,
                    buy_price_gbp=10, avg_sold_price_gbp=50, fee_amount_gbp=6, net_profit_gbp=30, net_roi_pct=300,
                    qualified=True)

    with app.state.session_factory() as db:
        db.add_all([deal("c", "Charizard ex", "trading_cards"), deal("p", "Pokemon 151 ETB", "retail_tech"),
                    deal("l", "LEGO 75367", "lego_toys")])
        db.commit()
    assert hide_trading_cards_once(app.state.session_factory, test_settings)["hidden"] == 2
    with app.state.session_factory() as db:
        assert db.get(Deal, "c").status == "passed" and db.get(Deal, "p").status == "passed"
        assert db.get(Deal, "l").status == "new"
    assert hide_trading_cards_once(app.state.session_factory, test_settings)["hidden"] == 2  # flag: once only
