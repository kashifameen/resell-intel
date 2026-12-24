"""What the independent check of the live v2 (24 Dec) found that matters, each with the reviewers' own examples."""

from datetime import datetime, timedelta, timezone

import pytest

from app.schemas import SoldCompItem
from app.services.lego import names_two_sets
from app.services.product_key import plain_title
from app.services.same_item import is_same_item, names_product
from tests.test_fifth_review import _buy, title_for
from tests.test_review_fixes import _rows


@pytest.mark.parametrize("post", [
    "LEGO Clearance: Venator Class Attack Cruiser 75441 £42 free C&C, Pokemon Munchlax 72150 £36, Speed Champions Bugatti 77253 £13.80",
    "LEGO Star Wars Venator 75441 £42 (free delivery) / LEGO Pokemon Munchlax 72150 £28", "LEGO 75441 £42 + free GWP 40765, LEGO 72150 £36",
    "LEGO 75441 £42 with free gift | LEGO 72150 £36", "LEGO 75441 £42 free click & collect 72150 £36",
])
def test_free_delivery_does_not_hide_the_second_set(post):
    """The price of the last set was compared with what the first sells for: a £27 profit that was not there."""
    assert names_two_sets(post)


SAME = [
    ("Ring Battery Video Doorbell Plus (5)", "Ring Battery Doorbell Plus New Sealed"), ("Pokemon TCG Prismatic Evolutions Super Premium Collection (2)", "Pokemon Prismatic Evolutions Super Premium Collection New"),
    ("Pokemon TCG Mega Charizard X ex Ultra Premium Collection (1)", "Pokemon Mega Charizard X ex Ultra Premium Collection Sealed"), ("Pokemon Destined Rivals Booster Display (3)", "Pokemon Destined Rivals Booster Display"),
    ("Ray-Ban Men's Aviator Classic Sunglasses", "Ray-Ban Aviator Classic Sunglasses New"), ("Kurt Geiger Women's Shoreditch Square Sunglasses", "Kurt Geiger Shoreditch Square Sunglasses"),
    ("Gucci Women’s Cat Eye Sunglasses", "Gucci Cat Eye Sunglasses New"), ("Samsung Galaxy Watch Ultra 4G 47mm Titanium Silver", "Samsung Galaxy Watch Ultra 47mm LTE Titanium Silver New Sealed"),
    ("Samsung Galaxy Watch Ultra 47mm LTE Titanium Silver", "Samsung Galaxy Watch Ultra 47mm 4G LTE Titanium Silver New"), ("Apple Watch Ultra 3 49mm GPS + 5G", "Apple Watch Ultra 3 GPS + Cellular 49mm"),
]
OTHER = [
    ("Sonos Roam Portable Speaker (2)", "Sonos Roam Portable Speaker"), ("Tom Ford Men's Aviator Sunglasses", "Tom Ford Women's Aviator Sunglasses"), ("Tom Ford Mens Square Sunglasses", "Tom Ford Ladies Square Sunglasses"),
    ("Ring Video Doorbell", "Ring Video Doorbell Wired New"), ("Samsung Galaxy Watch 8 44mm LTE", "Samsung Galaxy Watch 8 44mm"),
]


@pytest.mark.parametrize("post,sale,same", [(a, b, True) for a, b in SAME] + [(a, b, False) for a, b in OTHER])
def test_the_same_product_is_found_and_no_other(post, sale, same):
    assert is_same_item(plain_title(post), SoldCompItem(title=sale, price_gbp=1)) is same


def test_a_maker_with_a_dozen_doorbells_needs_the_models_name():
    assert names_product("Ring Video Doorbell") and not any(map(names_product, ("Eufy Video Doorbell", "Tapo Video Doorbell", "WiFi Video Doorbell")))


@pytest.mark.parametrize("name,says", [
    ("Pokemon TCG: Mega Evolution Phantasmal Flames Elite Trainer Box 11 Booster Packs (Pokemon Center Exclusive)", "Phantasmal Flames"),
    ("Pokemon TCG: Scarlet & Violet Destined Rivals Booster Box Display 36 Booster Packs (Smyths Toys Exclusive)", "Destined Rivals"),
    ("Pokemon TCG Scarlet & Violet Prismatic Evolutions Booster Bundle Box of 6 Packs (Costco Exclusive)", "Prismatic Evolutions"),
    ("PS5 Slim Disc Console 1TB with Call of Duty Black Ops 7 & Additional DualSense Wireless Controller Midnight Black", "Call of Duty Black Ops 7"),
    ("Nintendo Switch 2: The Legend of Zelda Console with Ocarina of Time & 256GB Micro SD Express Card", "Ocarina of Time"),
])
def test_the_products_own_name_and_the_game_in_the_bundle_stay_in_the_title(name, says):
    assert says in title_for(name)[0]


@pytest.mark.parametrize("name", [
    "Oral-B iO9 Electric Toothbrush Special Edition Black Onyx Travel Case (Includes 4 Pack Replacement Heads)", "Philips Sonicare DiamondClean 9000 Electric Toothbrush HX9911/39 Black (Includes 2 Pack of Brush Heads)",
    "Ninja Foodi MAX Dual Zone Digital Air Fryer 9.5L AF400UK Copper Black (Includes Set of 4 Silicone Liners)", "Dyson V15 Detect Absolute Cordless Vacuum Cleaner Yellow Nickel with Attachments (Includes Pack of 2 Filters)",
])
def test_the_number_of_spare_parts_is_never_the_number_of_products(name):
    title = title_for(name)[0].lower()
    for count, part in (("4 pack", "heads"), ("2 pack", "heads"), ("set of 4", "liners"), ("pack of 2", "filters")):
        assert count not in title or part in title, title


@pytest.mark.parametrize("one,other", [
    ("Pokémon TCG: Prismatic Evolutions Elite Trainer Box", "Pokemon TCG: Prismatic Evolutions Elite Trainer Box"), ("Samsung 990 Pro 2TB NVMe SSD", "Samsung 990 Pro 2 TB NVMe SSD"), ("Levi's Men's 501 Jeans", "Levis Mens 501 Jeans"),
])
def test_one_order_spelled_two_ways_is_booked_once(app, one, other):
    _buy(app, 1, "SMY-4471902", (one, "", 49.99))
    assert _buy(app, 2, "SMY-4471902", (other, "", 49.99)).ledger_rows == 0 and len(_rows(app)) == 1


@pytest.mark.parametrize("one,other", [("Levi's 501 Jeans W32 L34", "Levi's 501 Jeans W34 L32"), ("Samsung 990 Pro 2 TB", "Samsung 990 Pro 4 TB")])
def test_two_sizes_on_one_order_stay_two(app, one, other):
    _buy(app, 1, "9", (one, "", 49.99))
    assert _buy(app, 2, "9", (other, "", 49.99)).ledger_rows == 1


def test_the_receipt_of_a_pre_order_weeks_later_is_not_a_second_purchase(app):
    now, box = datetime.now(timezone.utc), ("Pokemon TCG Mega Evolution Booster Box", "", 129.99)
    _buy(app, 1, "TC198273", box, at=now - timedelta(days=24))
    assert _buy(app, 2, "TC198273", box, at=now).ledger_rows == 0 and len(_rows(app)) == 1
