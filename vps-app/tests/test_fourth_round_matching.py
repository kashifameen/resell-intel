"""What the fourth review found in the matching of titles and prices (25 Dec 2026): drives for a console, a seller's memory card, a downloaded
Pokemon game, one odd sale among many, mutes, one page under two names, and words of a long title that sellers leave out.

Shops, posts and prices here are made up. Titles are the kind that shops and sellers really write."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models import Deal, MutedProduct
from app.services import mutes
from app.services.edition_guard import two_in_one
from app.services.normalizer import flatten_payload
from app.services.one_card import same_page_product
from app.services.page_price import PagePrices
from app.services.said_elsewhere import full_title
from app.services.same_item import agreeing, of_several_kinds
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)
from test_matching_fixes import ARGOS, deals, post, sales, same
from test_one_card import _add, _deal

CURRYS, NOTINO = "https://www.currys.co.uk/products/x-10290001.html", "https://www.notino.co.uk/creed/aventus/p-123/"


def told(title, name, value):
    return full_title(title, f"[Embed 1]\nTitle: {title}\nURL: {ARGOS}\nPrice: £20.00\n{name}: {value}")


def priced(app, launch, sold, payload):  # noqa: F811
    launch(sold, payload)
    return deals(app)


# ---- 1. a drive "for PS5" is no console ---------------------------------------------------------------------------------------------------
DRIVE = "WD_BLACK SN850P NVMe SSD for PS5 Consoles"


def test_a_drive_for_a_console_is_not_priced_from_the_bigger_one(app, launch):  # noqa: F811
    sold = sales((110, 6, "WD_BLACK SN850P 1TB NVMe SSD for PS5 Consoles New Sealed"), (180, 7, "WD_BLACK SN850P 2TB NVMe SSD for PS5 Consoles New Sealed"))
    assert agreeing(DRIVE, sold) == []  # 1TB or 2TB? The post does not say
    assert all(worth < 130 for _, _, worth in priced(app, launch, sold, post(DRIVE, 85, Capacity="1TB")))


@pytest.mark.parametrize("title", [DRIVE, "Samsung 990 PRO with Heatsink PS5 Compatible", "Lexar NM790 PS5 Heatsink", "Seagate Storage Expansion Card for Xbox Series X|S", "WD_BLACK P10 Game Drive Xbox Series X",
                                   "SanDisk microSD Express Card for Nintendo Switch 2"])
def test_a_drives_size_in_a_field_belongs_to_its_name(title):
    assert told(title, "Capacity", "1TB") == f"{title} 1TB"


@pytest.mark.parametrize("title", ["PlayStation 5 Slim Console", "PS5 Slim Console with Disc Drive", "Xbox Series X Console", "Nintendo Switch 2 Console"])
def test_a_consoles_own_size_still_says_nothing(title):
    assert told(title, "Storage", "1TB") == title
    assert len(agreeing("Xbox Series X Console", sales((400, 4, "Xbox Series X Console New Sealed"), (400, 4, "Microsoft Xbox Series X Console 1TB New")))) >= 4


# ---- 2. a seller's memory card --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,worth,dearer", [("Nextbase 522GW Dash Cam", 75, 105, 140), ("DJI Mini 4K Drone", 170, 230, 305)])
@pytest.mark.parametrize("beside", ["{} SD Card New", "with {} SD Card New", "{} SanDisk microSD New Sealed", "+ SD Card {} New"])
def test_a_sellers_memory_card_is_no_size_of_the_camera(app, launch, title, price, worth, dearer, beside):  # noqa: F811
    sold = sales((worth, 9, f"{title} New Sealed"), (dearer, 2, f"{title} {beside.format('32GB')}"), (dearer, 2, f"{title} {beside.format('64GB')}"))
    assert {c.title for c in agreeing(title, sold)} == {f"{title} New Sealed"}
    assert all(found < worth * 1.12 for _, _, found in priced(app, launch, sold, post(title, price)))


def test_a_size_that_is_the_products_own_stays_one():
    assert same("Gigabyte RTX 5060 Ti Windforce 8GB", "Gigabyte RTX 5060 Ti Windforce 8GB Graphics Card New")
    assert same("GoPro HERO13 Black + 64GB SD Card", "GoPro HERO13 Black + 64GB SD Card New") and not same("GoPro HERO13 Black", "GoPro HERO13 Black 64GB SD Card New")


# ---- 3. a Pokemon game to download ---------------------------------------------------------------------------------------------------------
EEVEE = "Pokemon Let's Go Eevee"


@pytest.mark.parametrize("title,beside", [(f"{EEVEE} (Nintendo Switch)", {"Edition": "Digital"}), (f"{EEVEE} (Nintendo Switch)", {"Format": "Digital Download"}),
                                          (EEVEE, {"Platform": "Nintendo Switch", "Edition": "Digital"})])
def test_a_downloaded_pokemon_game_is_not_the_boxed_one(app, launch, title, beside):  # noqa: F811
    assert priced(app, launch, sales((70, 8, f"{EEVEE} Nintendo Switch New Sealed")), post(title, 25, **beside)) == []


def test_a_boxed_pokemon_game_and_its_cards_stay_as_they_were(app, launch):  # noqa: F811
    assert len(priced(app, launch, sales((70, 8, f"{EEVEE} Nintendo Switch New Sealed")), post(f"{EEVEE} (Nintendo Switch)", 25, Edition="Standard"))) == 1
    for title, value in (("Pokemon Violet (Nintendo Switch)", "Physical / Digital"), ("Nintendo Switch OLED Pokemon Scarlet & Violet Edition Console", "Digital"), ("Pokemon 151 Elite Trainer Box", "Digital")):
        assert told(title, "Edition", value) == title


# ---- 4. one odd sale among those for men -----------------------------------------------------------------------------------------------------
SCENT = "Creed Aventus Eau de Parfum 100ml"
HIS = f"{SCENT} for Men New Sealed"


@pytest.mark.parametrize("odd", [((185, 1),), ((310, 1),), ((150, 1), (315, 1)), ((180, 1), (238, 1), (320, 1))])
def test_an_odd_sale_does_not_take_the_price_away(app, launch, odd):  # noqa: F811
    sold = sales((235, 5, HIS), *((price, n, f"{SCENT} New") for price, n in odd))
    assert {c.price_gbp for c in agreeing(SCENT, sold) if c.title != HIS} <= {238.0}
    (_, _, worth), = priced(app, launch, sold, post(SCENT, 140, NOTINO))
    assert 225 < worth < 265


def test_three_that_ask_less_are_another_scent():
    name = "Hypothetic Cedar EDP 100ml"
    assert {c.title for c in agreeing(name, sales((120, 5, f"{name} Mens New"), (60, 3, f"{name} New")))} == {f"{name} New"}
    assert agreeing(name, sales((120, 5, f"{name} Mens New"), (50, 1, f"{name} New"), (70, 1, f"{name} New"), (85, 1, f"{name} New"))) == []


def test_a_name_two_scents_share_is_still_not_his():
    name = "Carolina Herrera CH EDT 100ml"
    assert not any("Men" in c.title for c in agreeing(name, sales((85, 6, "Carolina Herrera CH Men EDT 100ml New"), (55, 1, f"{name} New"))))


# ---- 5. a Labubu is plush whether its seller says so or not -----------------------------------------------------------------------------------
LABUBU = "Pop Mart Labubu Big Into Energy Whole Set"
PLUSH, SILENT, FIGURE = (f"Pop Mart Labubu Big Into Energy {kind}Whole Set of 6 New Sealed" for kind in ("Plush ", "", "Figure "))


@pytest.mark.parametrize("plush,silent", [(5, 5), (7, 3), (4, 3), (3, 7)])
def test_plush_said_by_half_of_the_sellers_settles_nothing(app, launch, plush, silent):  # noqa: F811
    sold = sales((180, plush, PLUSH), (180, silent, SILENT))
    assert len(agreeing(LABUBU, sold)) == plush + silent and not of_several_kinds(LABUBU, sold)
    assert [tier for _, tier, _ in priced(app, launch, sold, post(LABUBU, 95))] == ["high"]


def test_plush_and_figure_on_sale_leave_it_open(app, launch):  # noqa: F811
    sold = sales((180, 5, PLUSH), (120, 2, FIGURE), (180, 3, SILENT))
    assert agreeing(LABUBU, sold) == [] and priced(app, launch, sold, post(LABUBU, 95)) == []
    assert {c.title for c in agreeing(LABUBU, sales((180, 5, PLUSH), (90, 4, SILENT)))} == {SILENT}  # they agree on a price of their own


def test_a_book_set_stays_strict():
    name = "The Empyrean Series Box Set Rebecca Yarros"
    assert agreeing(name, sales((95, 5, "The Empyrean Series Hardback Box Set Rebecca Yarros New"), (95, 4, f"{name} New"))) == []


# ---- 6. muting one leaves its variant alone ------------------------------------------------------------------------------------------------
def _muted(app, title, then, **beside):
    """Is a post of ``then`` silent for the one who muted ``title``?"""
    text, _ = flatten_payload(post(then, 200, CURRYS, **beside))
    deal = _deal("new", title=full_title(then, text, CURRYS), url=CURRYS, shop="Currys", price=200.0, hours=1)
    deal.raw_text = text
    _add(app, deal)
    with app.state.session_factory() as db:
        db.add(MutedProduct(user_id=1, product_key=mutes.key_of(title), title=title, until=datetime.now(timezone.utc) + timedelta(days=12)))
        db.commit()
        return mutes.users_who_muted(db, db.get(Deal, "new")) == {1}


@pytest.mark.parametrize("title,then", [("PlayStation 5 Slim Disc Edition", "PlayStation 5 Slim Digital Edition"), ("Taylor Swift The Life of a Showgirl", "Taylor Swift The Life of a Showgirl Vinyl LP"),
                                        ("Dyson Airwrap i.d. HS08", "Dyson Airwrap i.d. HS08 Gift Set"), ("Google Pixel 10 Pro", "Google Pixel 10 Pro 512GB")])
def test_a_mute_leaves_what_the_title_itself_calls_another_alone(app, title, then):
    assert not _muted(app, title, then)


def test_a_mute_from_before_the_update_still_covers_the_size_in_a_field(app):
    assert _muted(app, "Google Pixel 10 Pro", "Google Pixel 10 Pro", Storage="256GB")


def test_muting_and_lifting_it_reach_the_same_cards(app):
    text, _ = flatten_payload(post("Google Pixel 10 Pro", 500, CURRYS, Storage="256GB"))
    cards = [_deal("bare", title="Google Pixel 10 Pro", url=ARGOS, shop="Argos", hours=3), _deal("field", title="Google Pixel 10 Pro 256GB", url=CURRYS, shop="Currys", hours=2),
             _deal("title", title="Google Pixel 10 Pro 512GB", url="https://www.very.co.uk/pixel/1.prd", shop="Very", hours=1)]
    cards[1].raw_text = text
    _add(app, *cards)
    with app.state.session_factory() as db:
        row, gone = mutes.mute(db, 1, db.get(Deal, "bare"))
        db.commit()
        assert sorted(gone) == ["bare", "field"]
        assert mutes.unmute(db, 1, row.id)
        db.commit()
        assert all(mutes.get_state(db, 1, deal_id).status == "new" for deal_id in gone)


# ---- 7. one page, whose name grew ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,other", [("Samsung T7 Shield 2TB", "Samsung T7 Shield 2TB Portable SSD"), ("Apple iPhone 16e 128GB", "Apple iPhone 16e 128GB Black"), ("Steam Deck OLED 1TB", "Steam Deck 1TB OLED"),
                                         ("Dior Sauvage Eau de Parfum 100ml", "Dior Sauvage Eau de Parfum 100ml Spray")])
def test_the_page_keeps_its_product_when_more_stands_behind_the_size(title, other):
    assert same_page_product(title, other) and same_page_product(other, title)


@pytest.mark.parametrize("title,other", [("Samsung T7 Shield 1TB", "Samsung T7 Shield 2TB Portable SSD"), ("Le Creuset Signature Casserole 24cm", "Le Creuset Signature Cast Iron Casserole 28cm Volcanic"),
                                         ("Hypothetic Songs CD", "Hypothetic Songs Cassette Tape"), ("PlayStation 5 Slim Digital Edition", "PlayStation 5 Slim Disc Edition")])
def test_another_size_or_format_on_the_page_is_another_product(title, other):
    assert not same_page_product(title, other) and not same_page_product(other, title)


def test_the_card_shows_what_the_page_asks_now(app):
    _add(app, _deal("a", title="Samsung T7 Shield 2TB", url=CURRYS, shop="Currys", category="retail_tech", net=58.0, sold=190.0, price=105.0, hours=5))
    pages = PagePrices(app.state.session_factory)
    assert pages.note(CURRYS, "Samsung T7 Shield 2TB Portable SSD", 169.0)
    from app.services import page_price

    with app.state.session_factory() as db:
        deal = db.get(Deal, "a")
        page_price.attach(db, [deal])
        assert deal.page_now["price"] == 169.0


# ---- 8. and 11. what a machine is sold with -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,sale", [
    ("Oral-B iO7 Electric Toothbrush White Alabaster with Smart Pressure Sensor", "Oral-B iO7 Electric Toothbrush White Alabaster New"),
    ("Oral-B iO10 Electric Toothbrush Stardust White with Smart Charger iO Sense", "Oral-B iO10 Electric Toothbrush Stardust White New"),
    ("Dyson V8 Absolute Cordless Vacuum Cleaner with Fluffy Head", "Dyson V8 Absolute Cordless Vacuum New Sealed"),
    ("Dyson V15 Detect Absolute Cordless Vacuum with Laser Slim Fluffy", "Dyson V15 Detect Absolute Cordless Vacuum New"),
    ("Dyson Supersonic Hair Dryer with Flyaway Attachment - Nickel/Copper", "Dyson Supersonic Hair Dryer Nickel/Copper New"),
    ("Dyson Supersonic Nural Hair Dryer with Smart Scalp Protect Ceramic Patina", "Dyson Supersonic Nural Hair Dryer Ceramic Patina New"),
    ("Shark Stratos Cordless Vacuum Cleaner with Anti Hair Wrap Plus", "Shark Stratos Cordless Vacuum Cleaner New Sealed"),
    ("Shark Stratos Cordless Vacuum Cleaner with Anti Hair Wrap Plus", "Shark Stratos Cordless Vacuum Cleaner Anti Hair Wrap Plus New"),
    ("Dyson Supersonic Hair Dryer (Nickel/Copper) with Presentation Case", "Dyson Supersonic Hair Dryer (Nickel/Copper) with Presentation Case"),
    ("Dyson Supersonic Hair Dryer (Nickel/Copper) with Presentation Case", "Dyson Supersonic Hair Dryer Nickel/Copper New Sealed")])
def test_a_feature_behind_with_is_no_other_machine(title, sale):
    assert same(title, sale)


@pytest.mark.parametrize("title,sale", [
    ("Dyson V8 Absolute Cordless Vacuum Cleaner with Fluffy Head", "Dyson V8 Absolute Fluffy Head New"), ("Dyson V8 Absolute Cordless Vacuum Cleaner with Fluffy Head", "Dyson V8 Animal Cordless Vacuum New"),
    ("Dyson V12 Detect Slim Absolute Cordless Vacuum", "Dyson V12 Detect Slim Fluffy Cordless Vacuum New"), ("Oral-B Pro 3 Electric Toothbrush Black", "Oral-B Smart 3 Electric Toothbrush Black New"),
    ("Dyson Supersonic Hair Dryer with Flyaway Attachment - Nickel/Copper", "Dyson Supersonic Flyaway Attachment Nickel/Copper New"),
    ("Oral-B iO10 Electric Toothbrush Stardust White with Smart Charger iO Sense", "Oral-B iO10 Smart Charger iO Sense New")])
def test_the_part_alone_and_the_other_machine_stay_out(title, sale):
    assert not same(title, sale)


def test_a_toothbrush_with_a_feature_in_its_name_is_priced(app, launch):  # noqa: F811
    sold = sales((162, 8, "Oral-B iO7 Electric Toothbrush White Alabaster New Sealed"))
    assert len(priced(app, launch, sold, post("Oral-B iO7 Electric Toothbrush White Alabaster with Smart Pressure Sensor", 90))) == 1


# ---- 9. "Premium" in a toy's own name -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,sale", [
    ("Star Wars The Black Series Boba Fett Premium Electronic Helmet", "Star Wars Black Series Boba Fett Electronic Helmet New"),
    ("Marvel Legends Series Captain America Premium Role Play Shield", "Marvel Legends Series Captain America Shield Role Play New"),
    ("Barbie Signature 2025 Holiday Collector Doll Blonde Hair Red Gown", "Barbie Signature 2025 Holiday Doll Blonde Hair Red Gown New")])
def test_premium_and_collector_in_a_toys_own_name_are_no_edition(title, sale):
    assert same(title, sale)


@pytest.mark.parametrize("edition", ["Premium Edition", "Special Edition", "Collector's Edition", "Ultimate Edition"])
def test_a_real_edition_stays_one(edition):
    assert not same(f"Star Wars The Black Series Boba Fett Electronic Helmet Replica {edition}", "Star Wars The Black Series Boba Fett Electronic Helmet Replica New")
    assert not same(f"Barbie Signature 2025 Holiday Doll Blonde Hair Red Gown {edition}", "Barbie Signature 2025 Holiday Doll Blonde Hair Red Gown New")


# ---- 10. "Light Purple/Light Green" ----------------------------------------------------------------------------------------------------------------
def test_two_light_colours_are_one_pair():
    pair = "Nintendo Switch 2 Joy-Con 2 Pair Light Purple/Light Green"
    assert not two_in_one(pair) and same(pair, "Nintendo Switch 2 Joy-Con 2 Pair Light Purple Light Green New")
    assert not same(pair, "Nintendo Switch 2 Joy-Con 2 Pair Light Blue Light Red New")
    for two in ("Dark Souls Remastered & Dark Souls 2 PS4", "Pokemon Red + Pokemon Blue", "Bright Memory & Bright Memory Infinite PS5"):
        assert two_in_one(two)
