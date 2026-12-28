"""Posts of 25 and 26 Dec 2026, read on the 26th, that got no price or a wasted search because of a wrong rule, as they came in."""

from datetime import datetime, timezone

import pytest

from app.models import SearchMiss
from app.schemas import SoldCompItem
from app.services.lanes import DIGITAL, never_worth
from app.services.model_check import model_numbers
from app.services.normalizer import is_second_hand
from app.services.prefilter import is_bulky
from app.services.same_item import core, is_same_item, search_words
from app.services.search_guard import SearchGuard


def same(ours, theirs):
    return is_same_item(ours, SoldCompItem(title=theirs, price_gbp=100, sold_date="", url="https://www.ebay.co.uk/itm/1"))


CHAOS = "Pokemon TCG: Chaos Rising ME04 - Booster Box"  # £159.99 at Double Sleeved: not one sale was taken for it


@pytest.mark.parametrize("ours, theirs", [
    (CHAOS, "Pokemon Chaos Rising Booster Box Sealed"), (CHAOS, "Pokemon TCG Mega Evolution Chaos Rising Booster Box 36 Packs New"),
    ("Pokemon TCG: Chaos Rising ME04 - Booster Box (36 Packs)", "Pokemon Chaos Rising Booster Box Sealed"),
    ("Pokemon Prismatic Evolutions SV8.5 Elite Trainer Box", "Pokemon Prismatic Evolutions Elite Trainer Box New Sealed"),
    ("Pokemon Destined Rivals SV10 Booster Box", "Pokemon TCG Destined Rivals Booster Box Sealed"),
    ("Pokémon TCG: Mega Evolution (ME01) Booster Box - 36 Packs", "Pokemon Mega Evolution Booster Box Sealed"),
    ("Pokémon TCG: Mega Evolution Booster Box - 36 Packs", "Pokemon Mega Evolution Booster Box Sealed"),
    ("Pokémon Card Game Terastal Festival ex SV8a Booster Box (JP)", "Pokemon SV8a Terastal Fest ex Japanese Booster Box New Sealed 10 Packs"),
])
def test_a_sets_code_need_not_be_in_the_sales_title(ours, theirs):
    assert same(ours, theirs)


@pytest.mark.parametrize("ours, theirs", [
    (CHAOS, "Pokemon Perfect Order Booster Box Sealed"), (CHAOS, "Pokemon Chaos Rising Half Booster Box Sealed"), (CHAOS, "Pokemon Chaos Rising Booster Pack"),
    (CHAOS, "Pokemon Chaos Rising Elite Trainer Box"), (CHAOS, "Pokemon Chaos Rising Booster Box Japanese"),
    ("Pokémon TCG: Mega Evolution (ME01) Booster Box - 36 Packs", "Pokemon Mega Evolution Phantasmal Flames Booster Box 36 Packs New Sealed"),
    ("Pokémon TCG: Mega Evolution Booster Box - 36 Packs", "Pokemon Mega Evolution Phantasmal Flames Booster Box 36 Packs New Sealed"),
    ("Pokemon Mega Evolution ME04 Booster Box", "Pokemon Mega Evolution Booster Box Sealed"),  # the code is all that says which set
    ("One Piece Card Game OP-09 Booster Box", "One Piece Card Game OP-10 Booster Box"),
    ("Pokemon Scarlet & Violet SV1V Booster Box", "Pokemon Scarlet & Violet Booster Box English"),  # the letter says that it is Japanese
    ("Pokemon 151 SV2a Booster Box", "Pokemon 151 Booster Box English"), ("Pokemon Card Game Black Bolt SV11B Booster Box", "Pokemon Black Bolt Booster Box English"),
    ("Pokemon Chaos Rising ME04 Booster Box - 36 Packs", "Pokemon Chaos Rising Booster Box 18 Packs"), (CHAOS, "Pokemon Chaos Rising Booster Box 18 Packs"),
    (CHAOS, "Pokemon Chaos Rising Booster Display 18 Packs"), (CHAOS, "Pokemon Chaos Rising 18 Booster Packs Box"), (CHAOS, "Pokemon Chaos Rising Booster Box China Exclusive"),
    (CHAOS, "Pokemon Chaos Rising 36 x Booster Packs Loose from Booster Box"), (CHAOS, "Pokemon Chaos Rising 36 Packs (Booster Box Equivalent)"),
    ("Pokemon SV10.5 Black Bolt Elite Trainer Box", "Pokemon Black Bolt White Flare ETB"), ("Pokemon White Flare SV10.5 Booster Bundle", "Pokemon Black Bolt & White Flare Booster Bundle"),
    ("Pokemon Charizard ex Premium Collection @ Smyths Toys", "Pokemon Charizard ex Super Premium Collection"), (CHAOS, "Pokemon Chaos Rising Booster Box 3 Pack"),
    (CHAOS, "Pokemon Chaos Rising Booster Box Italian"), ("Pokemon Chaos Rising ME04 Elite Trainer Box", "Pokemon Chaos Rising ETB Pair Sealed"),
    ("Pokemon Chaos Rising ME04 Elite Trainer Box", "Pokemon Chaos Rising ETB No Packs"), ("Pokemon Chaos Rising ME04 Build & Battle Box", "Pokemon Chaos Rising Build & Battle Stadium"),
    ("Pokemon Chaos Rising Booster Box 18 Packs", "Pokemon Chaos Rising Booster Box Sealed"),  # half a box was priced as a whole one
    ("Pokemon TCG SV06 Build & Battle Box Pre-Order", "Pokemon Evolving Skies Build & Battle Box Sealed"),  # "Order" is no set's name here
    ("Pokemon TCG ME02 Elite Trainer Box Charizard Pre-Order", "Pokemon Champions Path Elite Trainer Box Charizard Sealed"),
    ("Pokemon SV08 Booster Box Release November 2026", "Pokemon Booster Box Release November 2026 Sealed"),
    ("Pokemon SV10.5 Black & White Elite Trainer Box", "Pokemon Prismatic Evolutions Elite Trainer Box Sealed"),
    ("Pokemon Sword & Shield (SWSH01) Booster Box", "Pokemon Sword & Shield SWSH07 Booster Box Sealed"), ("Pokemon Sword & Shield SWSH01 Build & Battle Box", "Pokemon Pitch Black Build & Battle Box New Sealed"),
    ("Pokemon Sun & Moon Build & Battle Box", "Pokemon Evolving Skies Build & Battle Box New Sealed"), ("Pokemon Scarlet & Violet SV01 Booster Box", "Pokemon Booster Box Sealed"),
    ("Pokemon Scarlet & Violet Booster Box", "Pokemon Scarlet & Violet SV04 Booster Box Sealed"), ("Pokemon Sword/Shield SWSH05 Booster Box", "Pokemon Sword & Shield Booster Box Sealed"),
    ("Pokemon 151 SV3.5 Booster Pack", "Pokemon 151 SV2a Booster Pack Sealed"),
    ("Pokemon Prismatic Evolutions SV8.5 Elite Trainer Box", "Pokemon Prismatic Evolutions PC ETB"), ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions ETB PC Exclusive"),
    ("Pokemon Chaos Rising 3 Booster Packs from Booster Box", "Pokemon Chaos Rising Booster Box Sealed"),
])
def test_without_its_code_it_is_still_no_other_set_or_box(ours, theirs):
    assert not same(ours, theirs)


@pytest.mark.parametrize("title, searched", [
    ("Pokemon Violet (Nintendo Switch)", "pokemon violet"),  # was searched with no word at all
    ("One Piece Card Game: Extra Booster Box (EB-06)", "one piece booster box eb 06"),  # was searched without its number
    ("Call of Duty: Black Ops 6 (PS5) @ Argos", "call duty black ops 6"),
    ("WD 18TB Elements Desktop Hard Drive, USB 3.0 external hard drive for plug-and-play storage", "wd elements 18tb"),
    ("Pokemon Scarlet/Violet Prismatic Evolutions Booster Box", "prismatic evolutions booster box"),
    ("Samsung Galaxy Tab A11+ 11in 128GB Wi-Fi Tablet - Grey", "samsung galaxy tab a11 128gb tablet"),
    ("Apple iPad Air 13in M3 128GB Wi-Fi Tablet - Blue", "apple ipad air 13 m3 128gb"),
    ("Nintendo Switch 2 Carrying Case The Legend of Zelda 40th Anniversary Edition", "switch 2 carrying case legend zelda"),
    ("Off White Men's Body Scan Denim Pant Skeleton Graphic Straight Jeans", "off white body scan skeleton jeans"),
    ("Citizen Eco-Drive 43mm Mens Watch Blue MPN: AT2610-53L", "citizen at2610 53l"),
])
def test_what_is_searched_names_the_product(title, searched):
    assert search_words(title) == searched


def test_scarlet_and_violet_is_the_name_of_the_first_set():
    assert {"scarlet", "violet"} <= set(search_words("Pokemon TCG Scarlet & Violet Booster Box").split())


# ------------------------------------------------------------------------------------------------ a hard drive with its description behind it
DISK = ("Seagate 16TB Expansion Desktop Hard Drive | USB 3.0 (STKP16000400) | Desktop HDD for easy backup, plug-and-play, drag-and-drop, "
        "auto detects Windows & Mac. 2-Year Warranty + 2-Year Rescue")  # £169.99 at Amazon


def test_a_description_behind_the_name_is_not_searched():
    assert core(DISK) == "Seagate Expansion 16TB" and search_words(DISK) == "seagate expansion 16tb"
    for kept in ("LEGO Technic Ferrari Supercar | Model Car for Adults, Advanced Building Kit 42143", "Samsung Galaxy Watch8 Bluetooth Smartwatch | 40mm Health Fitness Tracker Black"):
        assert kept.split()[-1] in core(kept)  # there it says which one


@pytest.mark.parametrize("theirs, is_it", [
    ("Seagate Expansion 16TB External Hard Drive STKP16000400", True), ("Seagate 16TB Expansion External HDD", True), ("Seagate Expansion Desktop 16TB USB 3.0", True),
    ("Seagate Expansion 14TB External Hard Drive", False), ("Seagate Exos 16TB Hard Drive", False), ("Seagate One Touch 16TB External Hard Drive", False),
    ("WD Elements 16TB External Hard Drive", False), ("Seagate Expansion 16TB Enclosure Only", False), ("Seagate Expansion 16TB External Hard Drive Used", False),
    ("2 x Seagate Expansion 16TB", False), ("Seagate Expansion 16TB Internal Hard Drive", False), ("Seagate Expansion 16TB Hard Drive - bare drive", False), ("Seagate Expansion 16TB Hard Drive 200 PS4 Games", False), ("Seagate Expansion 16TB and 12TB External Hard Drives", False),
])
def test_the_disk_is_found_whatever_sellers_call_a_disk(theirs, is_it):
    assert same(DISK, theirs) is is_it


def test_a_small_desktop_disk_is_not_the_portable_one():
    assert not same("Seagate Expansion Portable 2TB External Hard Drive HDD", "Seagate Expansion Desktop 2TB External Hard Drive")
    assert not same("Seagate Expansion 2TB External Hard Drive", "Seagate 2TB Storage Expansion Card for Xbox Series X/S")
    assert not same("WD My Passport 2TB Portable Hard Drive", "WD My Passport SSD 2TB Portable")
    assert not same("WD Elements Desktop 12TB External Hard Drive", "WD Purple 12TB Hard Drive")


# ------------------------------------------------------------------------------------------------ plugs and tablets
def test_a_two_pin_plug_is_british_only_in_the_bathroom():
    assert same("Philips Series 5000 Wet & Dry Electric Shaver S5887/50", "Philips Electric Shaver S5887/50 2 pin plug New")
    assert not same("Philips Series 5000 Wet & Dry Electric Shaver S5887/50", "Philips Electric Shaver S5887/50 Euro plug New")
    assert not same("Dyson Supersonic Hair Dryer Nickel Copper", "Dyson Supersonic Hair Dryer Nickel Copper 2 Pin Plug")


def test_a_galaxy_tab_is_found_by_sellers_who_leave_the_size_out():
    ours = "Samsung Galaxy Tab A11+ 11in 128GB Wi-Fi Tablet - Grey"
    assert same(ours, "Samsung Galaxy Tab A11+ 128GB WiFi Grey New Sealed") and same(ours, "Samsung Galaxy Tab A11 Plus 128GB Grey")
    assert not same(ours, "Samsung Galaxy Tab A11 128GB Grey") and not same(ours, "Samsung Galaxy Tab A11+ 5G 128GB")
    assert same("Apple iPad Air 13in M3 128GB Wi-Fi Tablet - Blue", 'Apple iPad Air 13" M3 128GB WiFi Blue New Sealed')
    for small, large in (("Tab A9 8.7in 64GB", 'Tab A9 11" 64GB'), ("Tab S10 FE 10.9in 128GB", 'Tab S10 FE 13.1" 128GB'), ("Tab S9 128GB", 'Tab S9 14.6" 128GB'),
                         ("Tab A10.1 inch 32GB", "Tab A10.5 inch 32GB")):  # the seller left out "+" or "Ultra"
        assert not same(f"Samsung Galaxy {small} WiFi Grey", f"Samsung Galaxy {large} WiFi Grey New Sealed")
    assert not same("Samsung Galaxy Tab A 10.1 inch 32GB Black", "Samsung Galaxy Tab A 8.0 inch 32GB Black")  # that name had two sizes
    assert not same("Apple iPad Air 13in M3 128GB Wi-Fi Tablet - Blue", 'Apple iPad Air 11" M3 128GB WiFi Blue New Sealed')


# ------------------------------------------------------------------------------------------------ the free checks
def test_the_price_a_shop_compares_with_was_not_used_by_anybody():
    text = "[Embed 1]\nTitle: Call of Duty: Black Ops 6 (PS5)\nCurrent Price: £24.99\n{}"
    assert not is_second_hand(text.format("The comparison price used here is £56.99"))
    for used in ("Condition: used", "Price: used £30", "Old price, used £80", "Original price used £30", "Original Price\nUsed - Very Good"):
        assert is_second_hand(text.format(used)), used


@pytest.mark.parametrize("title, price, code", [
    ("Xbox Game Pass Essentials - 3 Months", 15.85, True), ("Nintendo Switch Online Membership 12 months", 14.99, True), ("PlayStation Plus Essential 12 Month Membership", 40, True),
    ("Nintendo Switch Online + Expansion Pack 12 Months", 35, True), ("Xbox Game Pass Ultimate 3 Months + Backbone One", 79, False), ("Xbox Game Pass Ultimate 3 Months + Xbox Elite Series 2", 99, False),
    ("Xbox Series S 512GB Console with 3 Months Game Pass Ultimate", 199, False), ("Nintendo Switch Sports Bundle with 3 Months Nintendo Switch Online Membership", 220, False),
    ("Xbox Wireless Controller + 14 Day Game Pass Trial", 40, False), ("PlayStation Portal - 3 Months PlayStation Plus", 199, False),
    ("12 Months PS Plus - PlayStation Portal Remote Player", 139, False), ("PlayStation Plus 12 Month + PlayStation 5 console", 399, False),
    ("WD_BLACK P10 5TB Game Drive for Xbox, 3-Month Xbox Game Pass Ultimate", 110, False), ("Lenovo Legion 5 Gaming Laptop - 3 Months Xbox Game Pass Ultimate", 999, False), ("Nintendo Switch OLED Mario Kart 8 + 3 Months Switch Online Membership", 299, False),
])
def test_a_membership_is_a_code_but_a_console_with_one_is_a_console(title, price, code):
    assert (never_worth(title, price) == DIGITAL) is code


def test_battery_hours_are_no_model_number():
    assert not model_numbers("Wireless Headphones with120H Playtime") and not model_numbers("Wireless Headphones 100H Playtime")
    assert model_numbers("Canon 054H Black High Yield Toner Cartridge") == ["054h"]
    assert model_numbers("Citizen Eco-Drive CA4500-32A") == ["ca4500-32a"] and not model_numbers("Drill Kit DW1234-18V")
    assert not same("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Watch Strap New") and not same("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Bezel Insert")


@pytest.mark.parametrize("ours, theirs, is_it", [
    ("Citizen Promaster BN0151-09L Mens Watch", "Citizen Promaster Diver BN0151-09L Watch New", True), ("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Blue Dial Mens Watch", True),
    ("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Watch Clasp", False), ("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Mens Watch 22mm Steel Bracelet", False),
    ("Citizen BN0151-09L Rubber Strap", "Citizen Promaster BN0151-09L Mens Watch", False), ("Citizen BN0151-09L Rubber Strap", "Citizen Promaster BN0151-09L Watch Blue Dial", False),
    ("Rubber Strap for Citizen Watch BN0151-09L", "Citizen BN0151-09L Blue Dial Mens Watch", False), ("Sapphire Crystal for Citizen Watch BN0151-09L", "Citizen Promaster BN0151-09L Mens Watch", False),
    ("Citizen Promaster BN0151-09L Mens Watch", "Citizen BN0151-09L Ladies Watch and Mens Pair", False),
    ("Citizen Watch Strap BN0151-09L", "Citizen Promaster Blue Dial Rubber Strap Men's Watch BN0151-09L", False),
    ("Citizen Men's Eco-Drive Blue Dial Steel Bracelet Watch BM7100-59E", "Citizen BM7100-59E Mens Watch New", True), ("Citizen Promaster BN0151-09L Bezel Insert Blue", "Citizen Promaster BN0151-09L Mens Watch", False),
])
def test_a_watch_is_not_its_strap(ours, theirs, is_it):
    assert same(ours, theirs) is is_it


def test_only_talk_behind_the_shops_name_is_cut_off():
    assert "40mm" in core("Apple Watch SE GPS @ Amazon 40mm") and "2 Pack" in core("Hot Wheels RC Mario Kart @ Asda 2 Pack")
    assert search_words("Beast of Reincarnation PS5 (free c&c) limited locations") == "beast reincarnation ps5"
    assert core("Pokemon Charizard Super Premium Collection Only") == "Pokemon Charizard Super Premium Collection Only"
    assert not same("WD Elements 8TB Desktop External Hard Drive", "WD80EMAZ 8TB Hard Drive from WD Elements")
    assert "Digital Edition" in core("PlayStation 5 Slim Console @ Argos (Digital Edition)") and "body only" in core("Sony Alpha A7 IV Camera - clearance body only £999")
    assert not same("PlayStation 5 Slim Console @ Argos (Digital Edition)", "PlayStation 5 Slim Console Disc Edition New")
    assert search_words("Smyths Toys Superstores - Clearance: Pokemon Prismatic Evolutions Elite Trainer Box") != "smyths superstores"
    assert core("Call of Duty: Black Ops 6 (PS5) - £24.99 clearance, collection only @ Smyths Toys") == "Call of Duty: Black Ops 6 (PS5)"


def test_a_brand_called_bicycle_is_no_bicycle():
    assert not is_bulky("Bicycle Line Women's IMOLA S2 Baggy Knee Length Zip Pockets MTB Shorts") and not is_bulky("Bicycle Standard Playing Cards")
    assert is_bulky("Raleigh Folding Bicycle 20 inch") and is_bulky("Kids Bicycle with Stabilisers") and is_bulky("Cargo Bicycle Wood Deck Longtail")


# ------------------------------------------------------------------------------------------------ the same search every day
def test_a_proven_channel_does_not_search_the_same_dead_end_every_day(app, test_settings):
    guard = SearchGuard(test_settings, app.state.session_factory)
    guard._proven = lambda channel: True

    def days(title):
        guard.remember_dead_end(title, "frasers-discount", title)
        with app.state.session_factory() as db:
            until = db.get(SearchMiss, guard._key(title)).until.replace(tzinfo=timezone.utc)
        return round((until - datetime.now(timezone.utc)).total_seconds() / 86400)

    assert days("Off White Men's Diag Skate Long Sleeve T-Shirt") == 3
    assert days("Pokemon Chaos Rising Elite Trainer Box") == 1 and days("2026 Topps Chrome Football Hobby Box") == 1
    guard._proven = lambda channel: False
    assert days("Off White Men's Diag Skate Long Sleeve T-Shirt") == 7
