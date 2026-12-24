"""Posts of 23 Dec 2026, read on the 24th, that a wrong rule had blocked or priced wrongly, as they came in. The eBay titles and prices are made up."""

import asyncio

import pytest

from app.services import ebay_uk, fast_price
from app.services.holdings import query_for
from app.services.lego import names_two_sets
from app.services.normalizer import is_second_hand, is_single_card, is_unsealed_lego
from app.services.prefilter import is_bulky
from app.services.product_key import plain_title
from app.services.same_item import is_multi, is_same_item, search_words
from tests.test_ask_estimate import runtime
from tests.test_free_fixes_23_dec import _comp, lane, lead_of  # noqa: F401
from tests.test_triage_23_dec import sale

LEGO_PREORDER = """[Embed 1]
Title: LEGO Marvel What If…? Doctor Strange Supreme (67005) - Pre-order
URL: https://www.hotukdeals.com/deals/lego-marvel-what-if-doctor-strange-supreme-67005-pre-order-5072711
Description: £79.95 - Chaos Cards Expected 01/01/2027, Dispatched day before release, together with all other items in your order."""


def test_a_date_is_not_a_card_number():
    assert not is_single_card(LEGO_PREORDER) and not is_unsealed_lego(LEGO_PREORDER) and not is_second_hand(LEGO_PREORDER)
    for said in ("Release date: 30/01/2027", "Expected 06/03/27", "Out 6 / 3 / 2027"):
        assert not is_single_card(f"Title: Pokemon Delta Reign Elite Trainer Box\nDescription: {said}, Chaos Cards"), said
    for card in ("Pokemon Machamp 15/110 card", "Pokemon Charizard ex 30/197", "Pokemon Pikachu TG05/TG30", "Pokemon Gengar 094 / 091 holo card", "Pokemon Umbreon SWSH129 card"):
        assert is_single_card(f"Title: {card}"), card


def test_a_small_watch_is_not_a_big_television():
    watch = ('Smart Watch for Men Women Answer/Make Call, 1.85" Smartwatch, Fitness Watch with Heart Rate Blood Pressure Sleep Monitor, 140+Sports, '
             'IP68 Waterproof Step Counter Watch Compatible with Android IOS')
    assert not is_bulky(watch) and not is_bulky("Garmin Venu X1 1.45 inch OLED Watch")
    assert is_bulky('Samsung 43 inch Crystal UHD TV') and is_bulky('LG 42" OLED evo') and is_bulky("Dell 49-inch Monitor")


SETS = "LEGO Clearance: Venator Class Attack Cruiser 75441 £42, Pokemon Munchlax 72150 £36, Speed Champions Bugatti 77253 £13.80 instore - Plymouth"


def test_a_post_with_several_lego_sets_never_takes_one_ones_price_for_another(lane):  # noqa: F811
    lane.sales = [_comp(p, "LEGO Star Wars 75441 Venator Class Attack Cruiser New Sealed") for p in (58, 60, 62, 60)]
    lead = lead_of(SETS, price=36)
    assert asyncio.run(lane.pool.fast_price.price(lead, None)) is None and lead.not_priced == "not_priced_unclear_post" and lane.asked == []
    assert query_for(type("E", (), {"title": "LEGO Botanical Bundle 10313 Wildflower + 10342 Pretty Pink Bouquet", "sku": ""})())[0] == ""
    assert not any(map(names_two_sets, ("LEGO Titanic 10294, 9090 pieces", "LEGO World Map 31203 11695 pieces", "LEGO 75441 Venator (75441)", "Topps 12345 and 54321")))


def test_a_short_lego_name_is_enough_when_the_link_has_its_number(app, lane):  # noqa: F811
    lane.sales = [_comp(p, "LEGO Icons 10318 Concorde New Sealed") for p in (238, 240, 242, 240)]
    deal = asyncio.run(lane.pool.fast_price.price(lead_of("LEGO Concorde", "https://www.lego.com/en-gb/product/concorde-10318", price=150), runtime(app)))
    assert lane.asked == ["lego 10318"] and deal is not None and 230 < deal.research.avg_sold_price_gbp < 250


def test_a_number_that_is_part_of_a_name_makes_no_multipack():
    for one in ("It Takes Two (Nintendo Switch)", "Topps Chrome Fantastic Four Hobby Box", "LEGO 76316 Fantastic Four vs Galactus", "The Lord of the Rings: The Two Towers 4K Steelbook",
                "Two Point Museum PS5", "7 Wonders Duel Two-Player Board Game", "Fire Emblem Three Houses", "Dune: Part Two Steelbook"):
        assert not is_multi(one), one
    for many in ("Ring Indoor Cam Two Pack", "Set of two Le Creuset mugs", "Three Pokemon Booster Bundles", "Echo Dot twin pack", "Duracell AA 4 pack", "Pack of 6 glasses"):
        assert is_multi(many), many


@pytest.mark.parametrize("post,searched,found,not_it", [
    ("PlayStation DualSense Edge Wireless Controller - Midnight Black", "dualsense edge controller midnight",
     ("Sony PS5 DualSense Edge Wireless Controller Midnight Black New",), ("Sony PS5 DualSense Wireless Controller Midnight Black",)),
    ("Topps Chrome Fantastic Four Hobby Box 2025", "topps chrome fantastic four 2025 hobby box",
     ("2025 Topps Chrome Fantastic Four Hobby Box Sealed", "Topps Chrome Fantastic 4 2025 Hobby Box"), ("2025 Topps Chrome Fantastic Four Value Box",)),
    ("Riftbound: League of Legends TCG - Radiance Booster Box", "riftbound radiance booster box",
     ("Riftbound Radiance Booster Box Sealed", "Riftbound League of Legends TCG Radiance Booster Box"), ("Riftbound Origins Booster Box Sealed", "Riftbound Radiance Booster Pack")),
    ("Ring Battery Video Doorbell Plus (5)", "ring battery doorbell plus", ("Ring Battery Doorbell Plus", "Ring Battery Video Doorbell Plus New Sealed"),
     ("Ring Battery Doorbell", "Ring Battery Doorbell Pro")),
    ("Ring Outdoor Camera Plus Battery 2K Security Camera - Black", "ring outdoor plus battery", ("Ring Outdoor Cam Plus Battery 2K Security Camera Black",), ("Ring Indoor Camera 2K Black",)),
    ("Palm Angels Men's Hinkley Rectangle Sunglasses", "palm angels hinkley sunglasses", ("Palm Angels Hinkley Sunglasses New",), ("Palm Angels Laguna Sunglasses",)),
    ("Pokemon First Partner Illustration Collection - Series 1 (TRADE/IMPORT)", "first partner illustration collection 1",
     ("Pokemon First Partner Illustration Collection Series 1",), ("Pokemon First Partner Illustration Collection Series 2",)),
    ("Pokemon Trading Card Game 30th Celebration Battle Deck (Assorted Characters)", "30th celebration battle deck", ("Pokemon 30th Celebration Battle Deck New",),
     ("Pokemon 30th Celebration Elite Trainer Box",)),
    ("Nintendo Switch 2 - EE One Rewards", "nintendo switch 2 console", ("Nintendo Switch 2 Console New",), ("Mario Kart World Nintendo Switch 2",)),
])
def test_what_sellers_leave_out_is_neither_searched_nor_asked_for(post, searched, found, not_it):
    title = plain_title(post)
    assert search_words(title) == searched
    assert all(is_same_item(title, sale(t)) for t in found) and not any(is_same_item(title, sale(t)) for t in not_it)


def test_the_card_that_comes_with_a_game_is_no_other_product():
    game = plain_title("Final Fantasy VII Rebirth (+Magic: The Gathering FINAL FANTASY Promo Card) Nintendo Switch 2 instore C&C only Limited stock available")
    assert is_same_item(game, sale("Final Fantasy VII Rebirth Nintendo Switch 2 with Magic Promo Card")) and is_same_item(game, sale("Final Fantasy VII Rebirth Nintendo Switch 2 New"))
    assert not is_same_item(game, sale("Magic The Gathering Final Fantasy VII Rebirth Promo Card")) and not is_same_item(game, sale("Final Fantasy VII Rebirth PS5 New"))


def test_a_shavers_number_is_not_a_season():
    assert search_words("Philips Series 3000 Wet & Dry Shaver S3143/02") == "philips s3143"
    assert "s3143" in search_words("Philips Series 3000 Wet & Dry Shaver S3143/02", by_name=True)
    assert "2026 27" in search_words("Topps Chrome Premier League 2026/27 Hobby Box")


def test_the_same_words_and_more_are_not_paid_for_again(lane, monkeypatch):  # noqa: F811
    lane.sales = []
    monkeypatch.setattr(ebay_uk, "was_all", lambda query: True)  # the page was not full
    asyncio.run(lane.pool.fast_price.price(lead_of("BaByliss 2393U Smooth Pro Hair Straightener", price=60), None))
    assert lane.asked == ["babyliss 2393u"]  # what has all of "babyliss 2393u smooth pro" in its title was in that answer
    lane.asked.clear()
    asyncio.run(lane.pool.fast_price.price(lead_of("Loungefly Disney Stitch Luau Tropical Backpack Purse", price=60), None))
    assert len(lane.asked) == 2 and len(lane.asked[1].split()) < len(lane.asked[0].split())
    assert fast_price.MIN_MATCHES >= 2
