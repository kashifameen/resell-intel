"""Posts blocked on 26 Dec 2026, read on the 27th, that a wrong rule stopped or searched badly, as they came in."""

import pytest

from app.schemas import SoldCompItem
from app.services.lanes import NEVER, never_worth
from app.services.normalizer import is_second_hand, is_single_card, why_excluded
from app.services.product_key import plain_title
from app.services.same_item import core, is_same_item, search_words


def same(ours, theirs):
    return is_same_item(ours, SoldCompItem(title=theirs, price_gbp=100, sold_date="", url="https://www.ebay.co.uk/itm/1"))


# ---- new things taken for used ones, and a family game for a single card --------------------------------------------

@pytest.mark.parametrize("text", [
    "Title: Splatoon Raiders Nintendo Switch 2\nPrice: £36.99\nThe game can also be played with up to three other players online",
    "Title: Victoria's Secret 4 Piece Best of Mist Gift Set\nPrice: £12.00\nWhich one gets used first is up to you",
])
def test_what_a_blurb_says_can_be_done_with_it_is_not_its_state(text):
    assert not is_second_hand(text)


@pytest.mark.parametrize("text", [
    "Title: LEGO 75192 Millennium Falcon\nplayed with twice, all there", "Title: Barbie Dreamhouse\nhas been used twice",
    "Title: Nintendo Switch 2\nused console, boxed", "Title: Hot Wheels set\nonly played with once", "Title: Dyson V8\nlightly used",
    "Title: Air fryer\nIt gets used a lot, now selling",
])
def test_a_used_one_is_still_used(text):
    assert is_second_hand(text)


def test_a_family_card_game_about_a_single_tree_is_no_single_card():
    assert not is_single_card("Title: Forest Shuffle | Family Card Game Ages 10+ | 2-5 Players\nPrice: £16.59\nSTRATEGY CARD GAME: It all starts with a single tree")


@pytest.mark.parametrize("text", [
    "Title: Pokemon Charizard ex 199/165 Special Illustration Rare", "Title: Pokemon single card Pikachu full art", "Title: Magic The Gathering singles, near mint",
    "Title: Pokemon TCG Umbreon VMAX alt art\nThis is a single Pokemon card", "Title: Yu-Gi-Oh Dark Magician\nA single card from the first set",
])
def test_a_single_card_is_still_one(text):
    assert is_single_card(text)


# ---- a year is not a LEGO set's number --------------------------------------------------------------------------------

F1 = "LEGO - Editions Formula 1 - F1 Race Week Calendar 2027 (43057)"


@pytest.mark.parametrize("title, words", [
    (F1, "lego 43057"), ("LEGO Titanic 1912 10294", "lego 10294"), ("LEGO Marvel 76294 X-Men - 244502", "lego 76294"),
])
def test_the_set_number_is_searched_not_the_year(title, words):
    assert search_words(title) == words


def test_two_advent_calendars_of_one_year_are_two_sets():
    assert not same("LEGO Star Wars Advent Calendar 2026", "LEGO City Advent Calendar 2026 New")
    assert same("LEGO City Advent Calendar 2026", "LEGO City Advent Calendar 2026 New Sealed")
    assert same(F1, "LEGO 43057 F1 Race Week Calendar New Sealed")
    assert not same(F1, "LEGO 77256 F1 Race Car New Sealed")


# ---- a PlayStation 5 with two controllers, and the shop's own code behind it ------------------------------------------

PS5 = ("PlayStation®5 Digital Edition Console 825 GB - Two DualSense® Wireless Controllers Bundle"
       " - PSD001-PSDE01916_79-PS5DIGITAL2TALIE-E000UWCNA")


def test_a_console_with_two_controllers_stays_a_ps5():
    assert search_words(plain_title(PS5)).split()[0] == "ps5"
    assert "PSD001" not in core(PS5) and "TALIE" not in core(PS5)
    assert same(PS5, "Sony PlayStation 5 Digital Edition 825GB Console Two DualSense Controllers Bundle New")


@pytest.mark.parametrize("theirs", ["PS5 Digital Edition Slim 825GB New", "PS5 Slim Disc 1TB Two Controllers Bundle New", "Two DualSense controllers PS5 New"])
def test_what_is_not_that_bundle_is_refused(theirs):
    assert not same(PS5, theirs)


def test_a_controller_is_still_searched_without_the_console():
    assert "ps5" not in search_words("PlayStation 5 DualSense Wireless Controller - Midnight Black").split()


@pytest.mark.parametrize("title", ["Citizen Eco-Drive CA4500-32A", "Samsung 990 PRO 2TB - MZ-V9P2T0BW", "Sony WH-1000XM6 - WH1000XM6B.CE7"])
def test_a_makers_model_number_stays_in_the_name(title):
    assert title.split()[-1].split("-")[0][:4].lower() in core(title).lower()


# ---- Dyson's names for its colours --------------------------------------------------------------------------------------

AIRWRAP = "DYSON Airwrap I.D. Straight+Wavy Multi-Styler and Dryer - Plum & Copper with code"  # £299 at Currys: not one sale was taken for it


@pytest.mark.parametrize("ours, theirs", [
    (AIRWRAP, "Dyson Airwrap i.d. Straight+Wavy Multi-Styler New"), (AIRWRAP, "Dyson Airwrap i.d. Straight+Wavy Plum Copper"),
    ("Dyson Supersonic Nural Hair Dryer - Ceramic Patina & Topaz", "Dyson Supersonic Nural Hair Dryer New Sealed"),
    ("Dyson Airstrait Straightener - Prussian Blue & Copper", "Dyson Airstrait Straightener New"),
    ("Dyson Supersonic Hair Dryer - Jasper Plum", "Dyson Supersonic Hair Dryer New"),
])
def test_a_sale_need_not_name_dysons_colour(ours, theirs):
    assert same(ours, theirs)


@pytest.mark.parametrize("ours, theirs", [
    (AIRWRAP, "Dyson Airwrap i.d. Curly+Coily Multi-Styler New"), (AIRWRAP, "Dyson Airwrap i.d. Straight+Wavy Ceramic Pink New"),
    (AIRWRAP, "Dyson Airwrap i.d. Straight+Wavy Jasper Plum New"), (AIRWRAP, "Dyson Airwrap Multi-Styler Complete Long HS05 New"),
    (AIRWRAP, "Dyson Airwrap Origin New"), (AIRWRAP, "Dyson Airwrap i.d. barrel attachment Plum Copper"),
    ("Dyson Supersonic Nural Hair Dryer - Ceramic Patina & Topaz", "Dyson Supersonic Hair Dryer New Sealed"),
    ("Dyson Supersonic Nural Hair Dryer - Ceramic Patina & Topaz", "Dyson Supersonic Nural Hair Dryer Vinca Blue & Topaz New"),
    ("Dyson Airstrait Straightener - Prussian Blue & Copper", "Dyson Airstrait Straightener Nickel Copper"),
    ("ghd Chronos Hair Straightener in Black", "ghd Chronos Straightener White"),
])
def test_another_machine_or_another_named_colour_is_refused(ours, theirs):
    assert not same(ours, theirs)


def test_the_colour_and_the_long_name_are_left_out_of_the_search():
    assert search_words(plain_title(AIRWRAP)) == "dyson airwrap straight wavy"
    assert search_words("Dyson Supersonic Nural Hair Dryer - Ceramic Patina & Topaz") == "dyson supersonic nural hair dryer"


# ---- nothing to post: a seat at an event, a subscription, a holiday ---------------------------------------------------

def excluded(title):
    return bool(why_excluded(f"Title: {title}\nPrice: £30.00", []))


def test_a_seat_at_a_shops_event_is_a_ticket():
    assert excluded("Lorcana- Into the Ink Dark Prerelease Monday 8th February 2027 6pm")


@pytest.mark.parametrize("title", [
    "Magic The Gathering Prerelease Pack Friday 6th 6pm", "Pokemon Mega Evolution Pre-release Build & Battle Box 6pm Friday", "LEGO Champions League Trophy Friday 10th 9am",
    "Pokemon World Championship Deck 2026", "Panini Premier League Sticker Tin", "Lorcana Into the Inkdark Booster Box released Friday 8th 10am", "Pokemon League Battle Deck",
])
def test_a_sealed_product_with_a_date_is_none(title):
    assert not excluded(title)


@pytest.mark.parametrize("title", [
    "Proton VPN Plus (24-Month Plan) - 100% Cashback Excl. VAT (£2.39/Month)", "2 Years NordVPN Basic",
    "4 Night Rockley Park Stay | Poole | Dorset | Inc Pool Access",
])
def test_nothing_that_can_be_posted_costs_no_search(title):
    assert never_worth(title, 57.36) == NEVER


@pytest.mark.parametrize("title", [
    "Five Nights at Freddy's: Security Breach PS5", "LEGO Harry Potter Hogwarts Castle Nights 76419", "GL.iNet NordVPN Router Beryl AX 1 Year", "12 Nights of Christmas Advent Calendar",
    "Haven Nintendo Switch", "Playmobil Hotel 5265", "Cluedo Grand Hotel Edition", "Sylvanian Families Lakeside Lodge", "Express Yourself 3 Month Planner",
])
def test_a_thing_with_such_a_word_in_its_name_is_kept(title):
    assert never_worth(title, 57.36) != NEVER


# ---- two words run together ---------------------------------------------------------------------------------------------

def test_a_tin_run_into_its_card_is_searched_as_a_tin():
    assert search_words(plain_title("Pokémon TCG Mega Moonlit TinMega Clefable ex")) == "mega moonlit tin clefable ex"
    assert same(plain_title("Pokémon TCG Mega Moonlit TinMega Clefable ex"), "Pokemon Mega Moonlit Tin Mega Clefable ex New Sealed")


# ---- what the first version of these rules got wrong (found by independent reviewers before it was published) -----------

@pytest.mark.parametrize("ours, theirs", [
    ("Dyson Airwrap Multi-Styler and Dryer - Ceramic Pink", "Dyson Airwrap Co-anda2x Multi-Styler and Dryer New Sealed"),
    ("Dyson Airwrap Multi-Styler and Dryer - Ceramic Pink", "Dyson Airwrap Coanda 2x Multi Styler New"),
    ("Dyson Airwrap Multi-Styler and Dryer", "Dyson Airwrap Co-anda 2x Multi-Styler Jasper Plum New"),
    ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic R New Sealed"), ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer R New"),
    ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer HD16 New"), ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer HD18 New"),
    ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer Main Unit New"),
    ("Dyson Airwrap - Nickel/Copper", "Dyson Airwrap Complete Long New"), ("Dyson Airwrap - Nickel/Copper", "Dyson Airwrap New Sealed"),
])
def test_the_dearer_new_dysons_are_not_the_plain_one(ours, theirs):
    assert not same(ours, theirs)


@pytest.mark.parametrize("title", [
    "Dyson Airwrap - Nickel/Copper", "Dyson Supersonic - Ceramic Pink", "Dyson V8 - Silver/Nickel", "Dyson V11 Nickel/Blue", "Dyson Gen5detect Prussian Blue/Copper",
    "Dyson WashG1 Black/Blue", "Dyson Airstrait - Ceramic Pink", "Dyson Corrale - Black/Nickel", "Dyson Supersonic r Hair Dryer - Ceramic Pink", "Dyson Supersonic Nural Hair Dryer HD16 - Vinca Blue",
])
def test_a_short_name_with_its_colour_still_fits_itself(title):
    assert same(title, f"{title} New Sealed")


@pytest.mark.parametrize("title, words", [
    ("Dyson Airwrap - Nickel/Copper", "dyson airwrap nickel copper"), ("Dyson Airwrap i.d. Multi-Styler and Dryer - Ceramic Pink", "dyson airwrap id multi styler dryer"),
    ("Dyson V15 Detect Absolute Gold", "dyson v15 detect absolute gold"),
])
def test_the_search_keeps_what_a_sale_has_to_say(title, words):
    assert search_words(title) == words


@pytest.mark.parametrize("ours, theirs", [
    ("LEGO Harry Potter Advent Calendar with Minifigures 2026", "LEGO Harry Potter Advent Calendar 2023 New Sealed"),
    ("LEGO City Advent Calendar with 24 Mini Builds 2026", "LEGO City Advent Calendar 2024 New Sealed"),
    ("LEGO Star Wars Advent Calendar with 18 Mini Builds - 2025", "LEGO Star Wars Advent Calendar 2023 New"),
])
def test_last_years_calendar_is_another_set(ours, theirs):
    assert not same(ours, theirs)


@pytest.mark.parametrize("title", [
    "LEGO Disney Castle (4837 pieces)", "LEGO Technic Bugatti Bolide (905 Pieces) (Was £1299)", "LEGO Technic Bugatti Bolide Was £1299", "LEGO Speed Champions Ferrari F40 (Argos 912/3456)",
])
def test_a_piece_count_or_a_price_is_no_set_number(title):
    assert not any(w.isdigit() for w in search_words(title).split())


def test_a_makers_own_long_number_and_a_controller_for_a_console_are_searched_as_before():
    assert "pg27aqdp" in search_words("ASUS Gaming Monitor - ROG-SWIFT-OLED-PG27AQDP")
    assert search_words("PlayStation 5 DualSense Wireless Controller for PS5 Console - White") == "dualsense controller console"


@pytest.mark.parametrize("title, blurb", [
    ("Digimon Card Game - Omnimon (Alternate) BT17", "You are buying a single near mint card"), ("One Piece Monkey.D.Luffy OP05-119 Manga Rare", "A single near mint card"),
    ("Riftbound - Ahri, Alluring (Overnumbered) card", "One single foil card"), ("Gundam Card Game - Aile Strike Gundam LR++", "You are buying a single near mint card"),
    ("Match Attax 26 Lamine Yamal card", "a single limited edition card"), ("Bowman Chrome Lamine Yamal rookie card", "one single refractor card"),
    ("Digimon Card Game, 2-2 players - Omnimon", "You are buying a single near mint card"),
])
def test_a_single_card_of_any_game_is_one(title, blurb):
    assert is_single_card(f"Title: {title}\nPrice: £45.00\n{blurb}")


@pytest.mark.parametrize("title", [
    "Topps UEFA Champions League Chrome 2025/26 Hobby - Friday 14th 10am", "Bowman Draft 2026 Hobby Jumbo - Wednesday 5pm", "Panini Premier League 2027 Mega Blaster - Friday 11am",
    "Riftbound League of Legends Unleashed - pre-order Friday 10am", "Jellycat Event Exclusive Fish & Chips - Thursday 9am", "Zack Snyder's Justice League 4K Steelbook - pre-order Friday 9am",
    "WWE Undisputed Championship Belt - Friday 13th 9am", "Black Friday Event: PS5 Slim Digital £339 from 8am", "Topps Premier League Chrome Hobby live Friday 10am",
])
def test_a_release_time_is_no_seat(title):
    assert not excluded(title)


@pytest.mark.parametrize("text", [
    "Topps Premier League Chrome hobby live at 10am, £89.99 at Smyths https://www.smythstoys.com/x", "Pokemon Center event live 5pm - Mega Charizard plush £24.99 https://www.pokemoncenter.com/en-gb/x",
    "Raffle: Topps Champions League Chrome Hobby, entries close Friday 14th 6pm. Enter: https://www.magicmadhouse.co.uk/raffle",
    "Pokemon prerelease raffle, entries close Sunday 8pm £110 https://www.zatu.co.uk/raffle",
])
def test_a_typed_alert_or_a_raffle_is_no_seat(text):
    assert not why_excluded(text, [])


def test_a_box_set_is_no_booster_box():
    assert not same(plain_title("Pokemon TCG Paldean Fates BoxSet"), "Pokemon Paldean Fates Booster Box New")


@pytest.mark.parametrize("title", [
    "12 Nights of Christmas Holiday Beauty Advent Calendar", "Hotel Chocolat 12 Nights of Christmas Advent Calendar", "Silentnight Hotel Collection Mattress Topper Double - 60 Night Trial",
    "Sylvanian Families Cottage with 2 Night Lights", "Eagles Hotel California Live - 3 Nights at the Forum Vinyl 3LP", "5 Nights at Freddy's Holiday Edition PS5",
    "99 Nights in The Forest Holiday Plush", "ExpressVPN Aircove Go Portable Wi-Fi 6 - 30 Days Free",
])
def test_nights_in_a_name_are_no_holiday(title):
    assert never_worth(title, 40) != NEVER


@pytest.mark.parametrize("blurb", [
    "Son has outgrown it and it deserves to be played with again. A few scratches", "Toy appears to be played with, no box", "Good condition, needs to be played with", "Only played with two times",
])
def test_a_toy_to_be_played_with_again_is_used(blurb):
    assert is_second_hand(f"Title: Hot Wheels Ultimate Garage\n{blurb}")


# ---- the second review of these rules ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ours, theirs", [
    ("Dyson Purifier Cool - White/Silver", "Dyson Purifier Cool TP09 New Sealed"), ("DYSON Purifier Hot+Cool Fan Heater - White & Silver", "Dyson Purifier Hot+Cool HP09 New Sealed"),
    ("Dyson Solarcycle Morph Light - White/Silver", "Dyson Solarcycle Morph CF06 Light New"), ("Dyson Ball Animal Upright Vacuum - Nickel/Purple", "Dyson Light Ball Animal Upright Vacuum New"),
    ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer - R New Sealed"), ("Dyson Supersonic Hair Dryer - Nickel/Copper", 'Dyson Supersonic Hair Dryer "r" New Sealed'),
    ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson R Supersonic Hair Dryer New"), ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson SupersonicR Hair Dryer New"),
    ("Dyson Airwrap Multi-Styler and Dryer - Ceramic Pink", "Dyson Airwrap Storage Box Brand New"), ("Dyson Airwrap Multi-Styler Complete Long - Nickel/Copper", "Dyson Airwrap Complete Long Storage Box New"),
    ("Dyson Supersonic Hair Dryer in Prussian Blue/Rich Copper with Presentation Case", "Dyson Supersonic Presentation Case New"),
    ("Dyson Airstrait Straightener - Prussian Blue/Rich Copper with Presentation Case", "Dyson Airstrait Presentation Case New"),
    ("Dyson V15 Detect Absolute Cordless Vacuum - Yellow/Nickel", "Genuine Dyson V15 Detect Absolute Handheld Unit New"), ("Dyson V8 Absolute Cordless Vacuum", "Dyson V8 Absolute Vacuum Cleaner Handheld Unit New"),
])
def test_a_sale_without_the_colour_is_not_another_machine_or_a_part_of_it(ours, theirs):
    assert not is_same_item(ours, SoldCompItem(title=theirs, price_gbp=300.0))


@pytest.mark.parametrize("ours, theirs", [
    ("Dyson Supersonic(R) Hair Dryer - Nickel/Copper", "Dyson Supersonic Hair Dryer New Sealed"), ("Dyson Supersonic Hair Dryer - Nickel/Copper", "Dyson (R) Supersonic Hair Dryer Brand New"),
    ("Dyson Airwrap Multi-Styler and Dryer - Ceramic Pink", "Dyson Airwrap Multi Styler and Dryer New Sealed"),
    ("Dyson Airwrap i.d. Multi-Styler and Dryer Straight+Wavy - Plum & Copper", "Dyson Airwrap i.d. Multi Styler Dryer Straight Wavy New Sealed"),
])
def test_the_hair_tools_still_match_without_their_colour(ours, theirs):
    assert is_same_item(ours, SoldCompItem(title=theirs, price_gbp=300.0))


@pytest.mark.parametrize("title, words", [
    ("LEGO Star Wars Millennium Falcon (Free 40755 GWP)", "lego star wars millennium falcon"), ("LEGO Harry Potter Hogwarts Castle (Item 244502)", "lego harry potter hogwarts castle"),
    ("LEGO City F1 Race Week Calendar 2027 (43057)", "lego 43057"),
])
def test_a_present_or_the_shops_own_number_is_not_searched_for(title, words):
    assert search_words(plain_title(title)) == words


@pytest.mark.parametrize("text", [
    "Title: Digimon Card Game - Beelzemon (Alternate) EX10-074\nPrice: £64.99\nThis listing is for a single Beelzemon (Alternate) card, near mint. Digimon is a strategy card game for 2 players",
    "Title: Flesh and Blood - Command and Conquer Cold Foil\nPrice: £120\nYou are buying a single Command and Conquer card. Flesh and Blood is a strategy card game for 2-4 players",
    "Title: Riftbound - Ahri Overnumbered card\nPrice: £180\nA single NM/M card. 2-4 players", "Title: Riftbound - Ahri Overnumbered card\nPrice: £180\nA single ungraded, near mint card. 2-4 players",
    "Title: Dragon Ball Super Card Game Fusion World Son Goku FB01-139 SCR\nYou will receive a single Son Goku FB01-139 SCR, near mint. Strategy card game for ages 6+",
])
def test_a_single_card_stays_one_beside_the_words_of_a_family_game(text):
    assert is_single_card(text)


@pytest.mark.parametrize("title", [
    "Pokemon Perfect Order Prerelease Build & Battle - Saturday 10am", "Pokemon TCG Mega Evolution Pre-Release Build and Battle, Friday 10am £24.99", "Funko Pop! Harry Potter Triwizard Tournament Harry - Friday 9am",
    "Warhammer 40,000 Tournament Companion - Saturday 10am", "Dragon Ball Super TB02 World Martial Arts Tournament - Friday 10am", "Topps UEFA Euro 2028 Tournament Edition Sticker Album & Multipack - Thursday 9am",
])
def test_goods_with_their_hour_in_the_title_are_no_seat(title):
    assert why_excluded(f"Title: {title}\nPrice: £24.99", ["https://shop.example/x"]) == ""


@pytest.mark.parametrize("text", [
    "In good condition, a few marks. Can be played with other Sylvanian Families houses", "Kids have outgrown it. Can be played with other Hot Wheels track", "A few scratches, no box. Can be played with two children at once",
])
def test_a_toy_that_goes_with_others_is_still_a_played_with_one(text):
    assert is_second_hand(f"Title: Toy garage\nPrice: £15.00\n{text}")
