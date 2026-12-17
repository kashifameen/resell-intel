"""Sealed Pokémon/TCG is tracked; single and graded cards are not (one card number sells for £2 or £200)."""

from __future__ import annotations

import pytest

from app.schemas import BundleItem, ExtractedLead, IngestPayload
from app.services.channel_picker import score_channel
from app.services.normalizer import is_single_card, normalize_ingest_payload
from app.services.worker import is_single_card_extract


@pytest.mark.parametrize("text,expected", [
    ("Pokemon 151 ETB £39.99 at Argos", False),
    ("Pokémon Prismatic Evolutions booster bundle £25", False),
    ("Pokemon Charizard ex Ultra Premium Collection £119.99", False),
    ("One Piece OP-09 booster box £90", False),
    ("Pokemon Paldean Fates mini tin £7.99", False),
    ("Charizard ex 199/165 SIR £180", True),
    ("Pikachu PSA 10 £400", True),
    ("Pokemon singles from £2", True),
    ("Umbreon VMAX alt art card £350", True),
    ("Pokemon card lot 100 cards £15", True),
    ("LEGO 75367 Venator £299.99", False),
    ("PS5 Slim £349 at Currys", False),
])
def test_is_single_card(text, expected):
    assert is_single_card(text) is expected


def test_ingest_drops_singles_keeps_sealed():
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="online-flips", content=(
        "Charizard ex 125/197 now £39.99 https://www.argos.co.uk/product/1")))
    assert lead is None and reason == "single_card"
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="online-flips", content=(
        "Pokemon Surging Sparks ETB now £39.99 https://www.argos.co.uk/product/2")))
    assert lead is not None and reason is None


def test_ai_reading_of_singles_is_dropped():
    assert is_single_card_extract(ExtractedLead(title="Pokemon Charizard card",
                                                items=[BundleItem(name="Charizard ex 223/197", condition="Near mint")]))
    assert not is_single_card_extract(ExtractedLead(title="Pokemon 151 Elite Trainer Box",
                                                    buy_url="https://www.argos.co.uk/p/1"))


@pytest.mark.parametrize("name,watch", [
    ("pokemon-sealed", True),
    ("🃏┇tcg-restocks", True),
    ("tcg-singles", False),
    ("graded-cards", False),
    ("online-flips", True),
])
def test_card_channels(name, watch):
    assert score_channel(name)[0] is watch
