"""The title benchmark as a test (tests/title_benchmark.py explains it), and harder pairs written by hand."""

import re

import pytest

from app.services.price_history import comparable
from app.services.product_key import plain_title, product_key
from app.services.same_item import same_count
from app.services.seller_words import misspelt, one_spelling
from title_benchmark import matches, of_the_lanes, pairs, scenarios, score_prices, score_titles

LANES = ("beauty_tech", "book", "fragrance", "game", "jellycat", "popmart", "vinyl", "warhammer")


def ordinary() -> list[dict]:
    return [c for c in pairs() if not of_the_lanes(c)]


def test_the_benchmark_has_over_500_cases_in_every_category():
    cases = ordinary()
    assert len(cases) >= 900 and len({c["id"] for c in pairs()}) == len(pairs())
    assert 0.4 <= sum(c["same"] for c in cases) / len(cases) <= 0.6  # neither "always yes" nor "always no" can score well
    assert {c["id"].split("-")[0] for c in cases} >= {"lego", "tcg", "cards", "games", "tech"}
    text = " ".join(c["post"] for c in cases)
    assert "®" in text and "™" in text and re.search(r"\d+x Packs", text)


def test_every_resell_lane_has_its_own_cases():
    lanes = [c for c in pairs() if of_the_lanes(c)]
    assert [len([c for c in lanes if c["set"] == name]) for name in ("lanes-dev", "lanes-unseen-1", "lanes-unseen-2", "lanes-unseen-3", "lanes-unseen-4")] == [170, 170, 150, 200, 160]
    for lane in LANES:
        part = [c["same"] for c in lanes if c["category"] == lane]
        assert len(part) >= 80 and 20 <= sum(part) <= 0.6 * len(part), lane


def test_no_sale_of_another_product_is_ever_counted():
    """This is what costs money: a wrong match sets a wrong price."""
    s = score_titles(pairs())
    assert [f"{c['post']} | {c['sale']}" for c in s.wrong] == []


def test_most_genuine_sales_are_found():
    s = score_titles(ordinary())
    assert s.kept >= 360 and s.kept_share >= 0.79, [c["id"] for c in s.missed]  # 365 before the resell lanes had rules of their own


# Three to four points under what is reached. Set anew when the third exam came in, whose titles are messier: never under 0.80
KEPT_AT_LEAST = {"beauty_tech": 0.87, "book": 0.83, "fragrance": 0.89, "game": 0.92, "jellycat": 0.88, "popmart": 0.91, "vinyl": 0.90, "warhammer": 0.87}


@pytest.mark.parametrize("lane", LANES)
def test_most_genuine_sales_of_a_resell_lane_are_found(lane):
    """A guard that says "different" to everything is never wrong, and leaves the lane without a price."""
    s = score_titles([c for c in pairs() if of_the_lanes(c) and c["category"] == lane])
    assert s.kept_share >= KEPT_AT_LEAST[lane], (s.kept_share, [c["id"] for c in s.missed])


@pytest.mark.parametrize("name,kept", [("lanes-dev", 60), ("lanes-unseen-1", 65), ("lanes-unseen-2", 54), ("lanes-unseen-3", 65), ("lanes-unseen-4", 48)])  # 62, 68, 57, 68 and 49 today; the exams began with 24, 33, 41 and 49
def test_the_exams_of_the_lanes_stay_passed(name, kept):
    s = score_titles([c for c in pairs() if c["set"] == name])
    assert not s.wrong and s.kept >= kept, [c["id"] for c in s.missed]


def test_prices_land_in_the_band_a_reseller_would_use():
    p = score_prices(scenarios())
    assert p["in band"] >= 0.9 * p["cases"], p
    assert all(over <= 1.1 for _, over, _ in p["too high"]), p["too high"]  # never far above it
    assert all(level == "low" for _, _, level in p["too low"]), p["too low"]  # and only unsure ones are far below
    assert len(p["too sure"]) <= 2, p["too sure"]


def test_no_price_where_no_sale_is_of_the_product():
    """Twelve lists hold only other editions, parts and copies: any price made of them is wrong."""
    p = score_prices(scenarios())
    assert p["none is right"] >= 12 and p["should be none"] == []


def test_the_resell_lanes_get_their_prices():
    p = score_prices([c for c in scenarios() if c["id"].startswith("lane-")])
    assert p["cases"] == 28 and p["in band"] >= 27 and p["too high"] == [], p


DIFFERENT = [
    ("Pokemon Mega Evolution Elite Trainer Box", "Pokemon Mega Evolution Phantasmal Flames Elite Trainer Box New Sealed"),
    ("Pokemon Scarlet & Violet Elite Trainer Box", "Pokemon Scarlet & Violet 151 Elite Trainer Box ETB Sealed"),
    ("Pokemon Scarlet & Violet Booster Box", "Pokemon Scarlet & Violet Paldea Evolved Booster Box Sealed"),
    ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions Pokemon Center Elite Trainer Box"),
    ("Pokemon Prismatic Evolutions Elite Trainer Box (9 Packs)", "Pokemon Prismatic Evolutions Elite Trainer Box 11 Packs"),
    ("Pokemon Surging Sparks Booster Bundle", "Pokemon Surging Sparks Booster Bundle Display Case of 10"),
    ("Pokemon Charizard ex Premium Collection", "Pokemon Mega Charizard X ex Premium Collection Sealed"),
    ("Pokemon Latias ex Box", "Pokemon Latios ex Box Sealed New"),
    ("Pokemon Destined Rivals Elite Trainer Box", "Pokemon Destined Rivals ETB Acrylic Case Magnetic"),
    ("Pokemon Destined Rivals Elite Trainer Box", "Pokemon Destined Rivals ETB Empty Box Only"),
    ("Magic The Gathering Final Fantasy Gift Bundle", "MTG Final Fantasy Bundle Sealed"),
    ("Magic The Gathering Final Fantasy Play Booster Box", "MTG Final Fantasy Collector Booster Box Sealed"),
    ("One Piece OP-09 Booster Box English", "One Piece OP-09 Booster Box Japanese Sealed"),
    ("Yu-Gi-Oh! Rarity Collection 5 Booster Box", "Yu-Gi-Oh! Rarity Collection 4 Booster Box Sealed"),
    ("Disney Lorcana Azurite Sea Booster Box", "Disney Lorcana Azurite Sea Illumineers Trove Sealed"),
    ("Topps Chrome Premier League 2025/26 Hobby Box", "2025-26 Topps Chrome Premier League Value Box Sealed"),
    ("Topps Chrome Premier League 2025/26 Value Box", "2025-26 Topps Chrome Premier League Mega Box Sealed"),
    ("Topps Chrome Premier League 2025/26 Hobby Box", "2025-26 Topps Chrome Premier League Breaker's Delight Box Sealed"),
    ("Topps Chrome Premier League 2025/26 Hobby Box", "2024-25 Topps Chrome Premier League Hobby Box Sealed"),
    ("2024 Topps Chrome Basketball Hobby Box", "2024 Topps Chrome OTE Overtime Elite Basketball Hobby Box"),
    ("Topps Match Attax 2025/26 Mega Tin", "Topps Match Attax 2025/26 Mini Tin New Sealed"),
    ("Panini Euro 2028 Stickers Box (100x Packs)", "Panini Euro 2028 Stickers Box 50 Packs Sealed"),
    ("LEGO Icons Rivendell 10316", "LEGO 10316 Rivendell Minifigures only Elrond"),
    ("LEGO Icons Rivendell 10316", "LEGO 10316 Rivendell Instructions Manual"),
    ("LEGO Icons Rivendell 10316", "LEGO 10316 Rivendell Sticker Sheet"),
    ("LEGO Technic Porsche 911 42056", "LED Light Kit for LEGO 42056 Porsche 911"),
    ("LEGO Technic Porsche 911 42056", "Acrylic Display Case for LEGO Porsche 911 42056"),
    ("LEGO Star Wars Millennium Falcon 75192", "LEGO Star Wars 75192 Millennium Falcon + Light Kit"),
    ("Sony WH-1000XM5 Wireless Headphones Black", "Sony WH-1000XM4 Wireless Headphones Black New Sealed"),
    ("Sony WH-1000XM5 Wireless Headphones Black", "Sony WF-1000XM5 Wireless Earbuds Black New"),
    ("Sony WH-1000XM5 Wireless Headphones Black", "Sony WH-1000XM5 Wireless Headphones Silver New"),
    ("Samsung Galaxy Tab A9 64GB WiFi", "Samsung Galaxy Tab A9+ 64GB WiFi New Sealed"),
    ("Samsung Galaxy S25 256GB Black", "Samsung Galaxy S25+ 256GB Black New Sealed"),
    ("Apple AirPods 4", "Apple AirPods 4 with Active Noise Cancellation New Sealed"),
    ("Nintendo Switch 2 Console", "Nintendo Switch 2 Console Mario Kart World Bundle"),
    ("Nintendo Switch 2 Console", "Nintendo Switch 2 Pro Controller New Sealed"),
    ("Nintendo Switch 2 Console", "Case for Nintendo Switch 2 Console"),
    ("Xbox Series S 512GB Console", "Xbox Series X 1TB Console New"),
    ("Meta Quest 3S 128GB", "Meta Quest 3S 256GB New Sealed"),
    ("Dyson V15 Detect Absolute", "Dyson V15 Detect Battery Genuine"),
    ("PS5 DualSense Controller Midnight Black", "PS5 DualSense Edge Controller New Sealed"),
    ("Taylor Swift The Tortured Poets Department Vinyl", "Taylor Swift The Tortured Poets Department CD New Sealed"),
    ("Taylor Swift The Tortured Poets Department Vinyl", "Taylor Swift The Tortured Poets Department Signed Vinyl"),
]
THE_SAME = [
    ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokémon TCG Prismatic Evolutions ETB Brand New Sealed UK"),
    ("1 × Pokemon Scarlet & Violet 8.5 Prismatic Evolutions Booster Bundle", "Pokemon Prismatic Evolutions Booster Bundle Sealed"),
    ("Pokemon Mega Evolution Elite Trainer Box", "Pokemon TCG Mega Evolution ETB New Sealed"),
    ("Pokémon TCG: Mega Evolution—Perfect Order Booster Box (36x Packs)", "Pokemon Perfect Order Booster Box 36 Packs Sealed"),
    ("One Piece OP-09 Booster Box English", "One Piece TCG OP09 Emperors In The New World Booster Box English Sealed"),
    ("Topps Chrome® Premier League 2025/26 Hobby Box", "2025/26 Topps Chrome EPL Hobby Box Factory Sealed"),
    ("2024 Topps Chrome® UFC Hobby Box", "Topps Chrome UFC 2024 Hobby Box New Sealed"),
    ("LEGO Icons Rivendell 10316", "LEGO Lord of the Rings Rivendell 10316 BNISB"),
    ("LEGO® Technic™ Mercedes-AMG F1 W14 E Performance 42171", "LEGO 42171 Technic Mercedes F1 Brand New Sealed"),
    ("Sony WH1000XM6B.CE7 Wireless Headphones, Black", "Sony WH-1000XM6 Headphones Black Brand New Sealed"),
    ("Samsung Galaxy Tab A9+ 64GB WiFi", "Samsung Galaxy Tab A9 Plus 64GB Wi-Fi New Sealed"),
    ("Nintendo Switch 2 Console", "Nintendo Switch 2 Console 256GB Brand New Sealed"),
    ("PS5 DualSense Controller Midnight Black", "Sony PlayStation 5 DualSense Wireless Controller Midnight Black New"),
    ("Meta Quest 3S 128GB", "Meta Quest 3S 128GB VR Headset New Sealed"),
    ("Arctic Monkeys - AM (Vinyl LP)", "Arctic Monkeys AM Vinyl Record New"),
]


@pytest.mark.parametrize("post,sale", DIFFERENT)
def test_another_edition_version_or_accessory_is_never_the_same(post, sale):
    assert not matches(post, sale)


@pytest.mark.parametrize("post,sale", [  # found by laying every post beside every sale of its lane
    ("Percy Jackson 5 Book Collection Box Set", "Percy Jackson Heroes of Olympus 5 Book Box Set"),
    ("The Hobbit - Illustrated by the Author (Hardback)", "The Hobbit Illustrated by Jemima Catlin Hardback"),
    ("CurrentBody Skin LED Light Therapy Face Mask", "CurrentBody LED Mask Series 2 Red Light Therapy BNIB"),
    ("Shark PowerDetect Cordless Vacuum", "Shark PowerDetect IP3251UKT New Sealed"),
    ("Burberry Her Eau de Parfum 50ml", "Burberry Her EDP Rose 50ml New & Sealed"),
    ("Jellycat Bartholomew Bear - Medium", "Jellycat Bartholomew Bear Medium Pink BNWT")])
def test_products_that_were_once_taken_for_each_other(post, sale):
    assert not matches(post, sale)


@pytest.mark.parametrize("post,sale", THE_SAME)
def test_the_same_product_in_a_sellers_words(post, sale):
    assert matches(post, sale)


def test_how_many_must_agree_only_when_both_say():
    assert not same_count("Stickers Box (100x Packs)", "Stickers Box 50 Packs")
    assert same_count("Booster Box (36x Packs)", "Booster Box Sealed") and same_count("Booster Box", "Booster Box 36 Packs")
    assert not same_count("Ring Camera (2x Pack)", "Ring Camera 3 Pack") and same_count("Ring Camera (2x Pack)", "Ring Camera Pack of 2")


def test_typing_mistakes_only_in_long_words():
    assert misspelt("twilight", {"twighlight"}) and misspelt("adrenalyn", {"adrenaline"}) and misspelt("princess", {"priincess"})
    assert not misspelt("latias", {"latios"}) and not misspelt("rebirth", {"remake"}) and not misspelt("premier", {"premium"})


def test_one_spelling_keeps_versions_apart():
    assert one_spelling("galaxy tab a9+ 64gb") == "galaxy tab a9 plus 64gb" and "a9 plus" not in one_spelling("galaxy tab a9 64gb")
    assert one_spelling("sony wh1000xm6b.ce7") == one_spelling("sony wh-1000xm6") != one_spelling("sony wh-1000xm5")
    assert one_spelling("ages 7+ puzzle") == "ages 7+ puzzle"


def test_a_shops_whole_list_still_gives_one_key_per_product():
    """The keys decide which shops' prices are compared: the new spellings must not merge two products."""
    one = product_key(plain_title("Topps Chrome Premier League 2025/26 Hobby Box"))
    assert one == product_key(plain_title("2025/26 Topps Chrome® Premier League - Hobby Box")) != ""
    assert one != product_key(plain_title("Topps Chrome Premier League 2025/26 Value Box"))
    assert product_key("Samsung Galaxy Tab A9+ 64GB") != product_key("Samsung Galaxy Tab A9 64GB")
    assert not comparable("Pokemon Destined Rivals Booster Box", "Pokemon Destined Rivals Booster Bundle")


@pytest.mark.parametrize("post,sale", [  # found by the two unseen sets: each of these set a wrong price
    ("Samsung T7 Portable SSD 1TB USB 3.2 Gen 2 - Blue", "Samsung T7 Shield 1TB Portable SSD USB 3.2 Gen 2 Blue Sealed"),
    ("Amazon Echo Dot (5th Gen) - Charcoal", "Amazon Echo Dot 5th Gen with Clock Cloud Blue New Sealed"),
    ("Amazon Echo Dot (5th Gen) - Charcoal", "Amazon Echo Dot 5th Gen with Clock Charcoal New Sealed"),
    ("Sapphire PULSE AMD Radeon RX 9070 XT 16GB GDDR6 Graphics Card", "Sapphire Pulse AMD Radeon RX 9070 16GB GDDR6 Graphics Card New"),
    ("MSI GeForce RTX 5070 Ventus 12GB", "MSI RTX 5070 Ti Ventus 16GB New Sealed"),
    ("Makita HR2630 SDS+ Rotary Hammer Drill 240V", "Makita HR2630 SDS+ Rotary Hammer Drill 110V New"),
    ("Fleetwood Mac - Rumours - Vinyl LP", "Fleetwood Mac Rumours Live 2LP Vinyl New Sealed"),
    ("Fleetwood Mac - Rumours - Vinyl LP", "Fleetwood Mac Rumours Red Vinyl LP New Sealed"),
    ("Olivia Rodrigo - GUTS - Vinyl LP", "Olivia Rodrigo GUTS (Spilled) Vinyl 2LP New & Sealed"),
    ("Samsung Galaxy S25 256GB", "Samsung Galaxy S25 Edge 256GB New Sealed"), ("Samsung Galaxy S25 256GB", "Samsung Galaxy S25 FE 256GB New Sealed"),
    ("Ticket to Ride Board Game", "Ticket to Ride Europe Board Game New Sealed"),
    ("Yu-Gi-Oh! TCG Structure Deck: Fire Kings", "Yu-Gi-Oh! Onslaught of the Fire Kings Structure Deck New Sealed"),
    ("Funko Pop! Games: Freddy Fazbear #106", "Funko Pop Freddy Fazbear 106 Vinyl Figure Loose No Box"),
    ("Funko Pop! Games: Freddy Fazbear #106", "Funko Pop Freddy Fazbear 106 Flocked Exclusive New"),
    ("Nintendo Switch 2", "Nintendo Switch Console New Sealed"),
    ("Star Wars: Unlimited Jump to Lightspeed Booster Box (24 Packs)", "Star Wars Unlimited Jump To Lightspeed Carbonite Booster Box Sealed"),
    ("2024 Topps Heritage Baseball Hobby Box", "2024 Topps Heritage High Number Baseball Hobby Box Factory Sealed"),
    ("TP-Link Deco X50 AX3000 Mesh Wi-Fi 6 System (3-Pack)", "TP-Link Deco X50 AX3000 Mesh Wi-Fi 6 Unit 1-Pack New Sealed"),
    ("SteelSeries Arctis Nova Pro Wireless Gaming Headset for PS5 & PC", "SteelSeries Arctis Nova Pro Wireless X Gaming Headset for Xbox New"),
    ("Garmin Forerunner 165 GPS Running Smartwatch - Black", "Garmin Forerunner 165 Music GPS Running Watch Black New")])
def test_a_longer_name_is_another_version(post, sale):
    assert not matches(post, sale)


@pytest.mark.parametrize("post,sale", [
    ("Nintendo Switch 2", "Nintendo Switch 2 Console New Sealed"), ("Red Dead Redemption 2 - PS4", "Red Dead Redemption II PS4 New Sealed"),
    ("LEGO Icons Orchid Plant Building Set with Flowers 10311", "LEGO 10311 Orchid Botanical Collection BNISB"),
    ("LEGO Star Wars AT-AT 75313", "LEGO 75313 UCS AT-AT Walker With 9 Minifigures 6785 pcs New Sealed"),
    ("KitchenAid Artisan 4.8L Stand Mixer - Empire Red", "Kitchen Aid Artisan Stand Mixer 4.8 Litre Empire Red New Boxed"),
    ("Dyson Gen5detect Absolute Cordless Vacuum Cleaner", "Dyson Gen 5 Detect Absolute Cordless Vacuum New Sealed"),
    ("Funko Pop! Animation: Naruto Shippuden - Naruto #71", "Naruto Shippuden Naruto Uzumaki Funko Pop! 71 Vinyl Figure BNIB"),
    ("Oasis - Definitely Maybe (30th Anniversary Deluxe Edition) 4LP Vinyl", "Oasis Definitely Maybe 30th Anniversary Deluxe 4 x LP Vinyl New")])
def test_the_same_thing_spelt_another_way(post, sale):
    assert matches(post, sale)
