"""Part 1 (1 Jan 2027): Trainers the app failed to recognise in services/streetwear.py."""

from __future__ import annotations

import pytest

from app.services import streetwear


def test_satoshi_nakamoto_vans_lucky_charm_is_hyped_and_not_an_accessory():
    title = "Vans OTW x Satoshi Nakamoto Era 95 Lucky Charm Black"
    assert streetwear.not_the_thing(title) == ""
    assert streetwear.kind_of(title) == streetwear.SNEAKERS
    assert streetwear.edge(title, buyers=0) != ""
    assert streetwear.is_hyped(title) is True
    assert streetwear.is_ordinary_shoe(title) is False


@pytest.mark.parametrize(
    "title",
    [
        "Crocs Jibbitz Shoe Charm Pack",
        "Jibbitz Charms for Crocs Clogs",
        "Nike Shoe Charms Lace Locks",
    ],
)
def test_jibbitz_and_shoe_charms_stay_refused(title):
    assert streetwear.not_the_thing(title) == "part"
    assert streetwear.kind_of(title) == ""
    assert streetwear.edge(title, buyers=0) == ""


@pytest.mark.parametrize(
    "title,expected_partner",
    [
        ("Yu-Gi-Oh! x Nike Air Max 95 QS Joey", "Yu-Gi-Oh!"),
        ("Tom Sachs x NikeCraft Mars Yard 3.0", "Tom Sachs"),
        ("Undefeated x Air Max 95 Cobalt Blue", "Undefeated"),
        ("Nike Dunk Low x Stranger Things Phantom", "Stranger Things"),
        ("Vans Authentic 44 LX x Lil Uzi Vert", "Lil Uzi Vert"),
    ],
)
def test_named_partner_trainers_are_recognised_and_open_a_price_check(title, expected_partner):
    assert streetwear.kind_of(title) == streetwear.SNEAKERS
    reason = streetwear.edge(title, buyers=0)
    assert reason, f"Expected edge() to open a price check for {title!r}"
    assert expected_partner.lower() in reason.lower()
    # Reading fixed, NOT the hype list: these unproven partners stay off is_hyped until eBay decides
    assert streetwear.is_hyped(title) is False
    assert streetwear.is_ordinary_shoe(title) is True


@pytest.mark.parametrize(
    "title",
    [
        "Nike Dunk Low Retro Panda",
        "Nike Air Max 95 Triple Black",
        "Nike Air Force 1 '07 White",
        "Vans Authentic Black White",
        "Vans Old Skool Black",
        "adidas Samba OG Cloud White",
        "New Balance 550 White Grey",
        "adidas X Crazyfast.1 FG Football Boots",
    ],
)
def test_ordinary_shoes_stay_refused_without_hype_or_partner(title):
    assert streetwear.kind_of(title) == streetwear.SNEAKERS
    assert streetwear.edge(title, buyers=0) == ""
    assert streetwear.is_hyped(title) is False
    assert streetwear.is_ordinary_shoe(title) is True


@pytest.mark.parametrize(
    "title",
    [
        "Yu-Gi-Oh! Quarter Century Bonanza Booster Box",
        "Yu-Gi-Oh! 25th Anniversary Tin Dueling Mirrors",
    ],
)
def test_yugioh_cards_are_still_not_trainers(title):
    assert streetwear.kind_of(title) == ""
    assert streetwear.edge(title, buyers=0) == ""
