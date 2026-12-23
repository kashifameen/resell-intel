"""Posts of 23 Dec 2026 that were blocked or never priced by mistake, as they came in. The eBay titles are typical, not real sales."""

import re

import pytest

from app.schemas import SoldCompItem
from app.services.fast_price import read_plain_post
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import is_second_hand, is_single_card, is_unsealed_lego
from app.services.product_key import plain_title, product_key
from app.services.same_item import is_multi, is_same_item, search_words


def sale(title: str) -> SoldCompItem:
    return SoldCompItem(title=title, price_gbp=50, url="https://www.ebay.co.uk/itm/123456789012")


SWITCH = """[Embed 1]
Title: Nintendo Switch 2 Console + The Legend of Zelda: Ocarina Of Time
Description: £424 - Very The next evolution of the Nintendo Switch console is here! Each controller can even be used as a mouse in compatible games.
Price: £424.00
Retailer: Very"""
CASE = """[Embed 1]
Title: JT Berlin Tegel Genuine Leather Book Case Compatible with Apple iPhone 17 (Stand Function, Can Be Used Without Restriction) - Black
Current Price: £35.19"""
BINDER = """[Embed 1]
Title: Pokemon TCG Binder 30th Celebration Cards
URL: https://www.waitrose.com/ecom/products/pokemon-tcg-binder-30th-celebration-cards/1
Price: £38.99
eBay Solds: https://www.ebay.co.uk/sch/i.html?_nkw=Pokemon+TCG+Binder+30th+Celebration+Cards"""


def test_a_new_product_that_can_be_used_as_something_is_not_second_hand():
    assert not is_second_hand(SWITCH) and not is_second_hand(CASE)
    assert not is_unsealed_lego("Title: LEGO Icons Lamp 10999\nDescription: it can be used as a night light")
    for used in ("Call of Duty Black Ops 6 (PS5) - Used - Free C&C", "Gears of War 4 - Xbox One - Used w/code Student & Graduate Beans",
                 "Sony WH-1000XM5, has been used twice", "Used LEGO 10316"):
        assert is_second_hand(used)


def test_the_binder_collection_is_not_a_single_card():
    assert not is_single_card(BINDER)
    assert is_single_card("Title: Pokemon cards binder, 200 holos") and is_single_card("Title: Pokemon TCG Binder card 125/197")


@pytest.mark.parametrize("title, still", [
    ("Pokemon TCG Scarlet & Violet 151 Booster Bundle", "Pokemon TCG Scarlet & Violet 151 Booster Bundle"),
    ("Dragon Ball Super Fusion World 14 Booster Box FB14", "Dragon Ball Super Fusion World 14 Booster Box FB14"),
    ("Pokemon Surging Sparks Booster Box (36x Packs)", "Pokemon Surging Sparks Booster Box"),
    ("Pokemon Rebel Clash Booster Box (36 Sealed Booster Packs)", "Pokemon Rebel Clash Booster Box"),
    ("Weiss Schwarz 16 Boosters Display", "Weiss Schwarz Display"),
])
def test_a_set_named_by_a_number_keeps_it(title, still):
    assert plain_title(title) == still


def test_the_151_bundle_is_searched_as_itself():
    assert search_words(plain_title("Pokemon TCG Scarlet & Violet 151 Booster Bundle")) == "151 booster bundle"
    assert product_key("Pokemon TCG Scarlet & Violet 151 Booster Bundle") == product_key("Pokemon 151 Booster Bundle") != ""
    assert search_words("Dragon Ball Super Fusion World 14 Booster Box FB14") == "dragon ball fusion world booster fb14"


@pytest.mark.parametrize("post, found, not_it", [
    ("LEGO Super Mario Game Boy 72046 Set for Adults, Nintendo Display Model Kit, 2 Cartridges & Lenticular Screens, Gaming Merch, 421 Pieces",
     "LEGO Super Mario 72046 Game Boy Brand New Sealed", "LEGO 72046 Game Boy Acrylic Display Case"),
    ("LEGO Marvel 76294 X-Men: The X-Mansion Set for Adults - 244502", "LEGO Marvel 76294 X-Men The X-Mansion New & Sealed",
     "LEGO Marvel 76281 X-Men X-Jet New Sealed"),
    ("LEGO Ninjago 71867 X-1 Ninja Charger Building Toy", "LEGO NINJAGO 71867 X-1 Ninja Charger New", "LEGO Ninjago 71737 X-1 Ninja Charger New"),
    ("Wolverine PS5 (EE One Members Only)", "Marvel's Wolverine PS5 Brand New Sealed", "Marvel's Wolverine PS5 Steelbook Only"),
    ("Kingdom Hearts Collection I-III Nintendo Switch 2 Now 34.99!", "Kingdom Hearts Collection I-III Nintendo Switch 2 New",
     "Kingdom Hearts III PS4 New"),
    ("Elden Ring Tarnished Edition Switch 2 instore C&C only Limited Stock available", "Elden Ring Tarnished Edition Nintendo Switch 2 New Sealed",
     "Elden Ring PS5 New Sealed"),
    ("Final Fantasy VII Rebirth (+Magic: The Gathering FINAL FANTASY Promo Card) Nintendo Switch 2 instore C&C only Limited stock available",
     "Final Fantasy VII Rebirth Nintendo Switch 2 New Sealed", "Final Fantasy VII Remake Nintendo Switch 2 New Sealed"),
    ("Clair Obscur: Expedition 33 PS5 instore C&C only Limited stock", "Clair Obscur Expedition 33 PS5 New Sealed", "Clair Obscur Expedition 33 Xbox New"),
    ("Pokémon Delta Reign Booster Box (36 packs) ONE PER PERSON", "Pokemon Delta Reign Booster Box Sealed", "Pokemon Delta Reign Booster Bundle Sealed"),
    ("Pokemon TCG: Scarlet & Violet 8.5: Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions Elite Trainer Box New Sealed",
     "Pokemon Prismatic Evolutions Booster Bundle New Sealed"),
    ("Pokemon TCG: Mega Evolution 2.5 Ascended Heroes - Elite Trainer Box", "Pokemon Mega Evolution Ascended Heroes Elite Trainer Box",
     "Pokemon Mega Evolution Phantasmal Flames Elite Trainer Box"),
    ("Pokemon TCG Binder 30th Celebration Cards", "Pokemon TCG 30th Celebration Binder Collection Sealed", "Pokemon 30th Celebration Elite Trainer Box"),
    ("Dragon Ball Super Fusion World 14 Booster Box FB14", "Dragon Ball Super Fusion World FB14 Booster Box New", "Dragon Ball Super Fusion World FB13 Booster Box New"),
])
def test_the_post_finds_its_own_product(post, found, not_it):
    title = plain_title(post)
    assert not is_multi(title)
    assert is_same_item(title, sale(found)) and not is_same_item(title, sale(not_it))


@pytest.mark.parametrize("post, words", [
    ("Elden Ring Tarnished Edition Switch 2 instore C&C only Limited Stock available", "elden ring tarnished switch 2"),
    ("Clair Obscur: Expedition 33 PS5 instore C&C only Limited stock", "clair obscur expedition 33 ps5"),
    ("LEGO Marvel 76294 X-Men: The X-Mansion Set for Adults - 244502", "lego 76294"),
    ("Pokemon TCG: Scarlet & Violet 8.5: Prismatic Evolutions Mini Tin", "prismatic evolutions mini tin"),
    ("One Piece Card Game: The Best Vol.2 (PRB-02) - Premium Booster Box", "one piece best vol 2 premium"),
    ("KitchenAid 1.9L Ice Cream Maker Attachment", "kitchenaid ice cream maker attachment"),
    ("Now 118 Vinyl Now That's What I Call Music", "now 118 vinyl that's what i"),  # an album, not a price
])
def test_shop_talk_is_not_searched_for(post, words):
    assert search_words(plain_title(post)) == words


def test_real_multipacks_are_still_told_apart():
    for title in ("2 x LEGO 10316", "LEGO 10316 x 2", "x3 Pokemon Tins", "10x Pokemon Booster Packs", "Ring Indoor Camera 2 Pack"):
        assert is_multi(title)


def test_an_about_price_and_an_author_line():
    post = """[Embed 1]
Author: Amazon Deals
Title: Glamgen battery Organizer Storage Case with Tester BT168 - Hard Case
URL: https://www.amazon.co.uk/dp/B08ZHZ468R?tag=x
Status: No Code Needed
Price: About £16.99"""
    read = read_monitor_post(post, re.findall(r"https?://\S+", post))
    assert read.price == 16.99 and read.title.startswith("Glamgen battery Organizer")
    typed = "Author: Amazon Deals\nSony WH-1000XM5 Headphones Black\nhttps://www.amazon.co.uk/dp/B09XS7JWHH £150"
    assert read_plain_post(typed, ["https://www.amazon.co.uk/dp/B09XS7JWHH"]).title == "Sony WH-1000XM5 Headphones Black"
