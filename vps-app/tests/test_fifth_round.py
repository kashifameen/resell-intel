"""What the fifth review found (25 Dec 2026): a game from a shop that sells only downloads, a size behind "with", what lies in a machine's box,
two silent sales that agree, "Airwrap dupe", and more ways to write an old price. The first two were in the live version as well.

Shops, posts and prices here are made up. Titles are the kind that shops and sellers really write."""

from __future__ import annotations

import pytest

from app.services.deal_feeds import parse_feed, to_payload
from app.services.lanes import COPY, DIGITAL, never_worth
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import NormalizedLead, flatten_payload
from app.services.prefilter import old_price, told_old_price
from app.services.product_key import plain_title
from app.services.said_elsewhere import full_title
from app.services.same_item import agreeing
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)
from test_matching_fixes import ARGOS, deals, post, sales, same

HOTUKDEALS = "https://www.hotukdeals.com/deals/x-4567001"
ZELDA, GOW = "The Legend of Zelda: Tears of the Kingdom (Nintendo Switch)", "God of War Ragnarok (PS5)"


def whole(title, url="", *lines):
    return full_title(title, "\n".join(["[Embed 1]", f"Title: {title}", f"URL: {url or HOTUKDEALS}", "Price: £20.00", *lines]), url)


# ---- 1. a shop that sells only downloads -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,url,line", [
    (GOW, "", "Retailer: PlayStation Store"), (GOW, "", "Retailer: PSN"), (GOW, "", "Retailer: CDKeys"), (GOW, "", "Retailer: Loaded"), (GOW, "", "Retailer: PlayStation Store (via HotUKDeals)"),
    *((GOW, "", f"Retailer: {shop}") for shop in ("PlayStation PSN", "PlayStation Network", "PlayStation Store (PSN)", "PS Store", "CDKeys.com", "Loaded (CDKeys)", "Loaded.com", "Eneba.com UK", "CDKeys \u2705", "`CDKeys`", "**PlayStation Store** \U0001f3ae",
                                                    "[CDKeys](https://www.awin1.com/x)", "PlayStation\u2122Store", "PlayStation Store - UK", "The PlayStation Store")),
    *((GOW, "", f"{label}: CDKeys") for label in ("Store", "**Shop**", "Site", "Website", "Sold by", "Seller", "Merchant")),
    # whatever edition it calls itself, and wherever the console stands in the title
    *((title, "", f"Retailer: {shop}") for shop in ("PlayStation Store", "CDKeys") for title in (
        "The Elder Scrolls Online: High Isle Collector's Edition (PS5)", "[PS5] Devil May Cry 5 Special Edition", "PS5 - Resident Evil Village & Resident Evil 7 Complete Bundle", "PS5 Hazelight Bundle")),
    ("Xbox Series X - Devil May Cry 5 Special Edition", "", "Retailer: Microsoft Store"), ("PS5 Devil May Cry 5 Special Edition", "https://store.playstation.com/en-gb/product/EP0102-1", ""),
    *((ZELDA, ARGOS, f"Description: {words}") for words in ("This is a Nintendo eShop download code.", "Nintendo Switch eShop download code, emailed instantly.", "It is an eShop download, not a cartridge", "\u00a320.00 Nintendo eShop download",
                                                            "Digital download, not physical", "Digital only - not a disc",
        "Lowest I have seen it. Please note this is a digital code, you will not receive a physical cartridge.", "This is a digital code rather than a physical copy.", "This is a digital code, nothing physical will be sent.",
        "Digital code only - you won't receive a physical disc", "This is a Nintendo eShop code, you won't get a physical game card.", "This is a digital code. You will not receive a physical game.",
        "Digital code emailed to you.", "Digital code only. Physical copies are sold out.", "This is a digital code. Works on disc and digital consoles.", "Digital only. Physical copy is \u00a340.",
        "Great price for this one. Digital code from ShopTo, so you won't get a physical copy. Code is emailed straight after payment.", "Digital code for \u00a320.00, the physical copy is \u00a335", "eShop download code, was \u00a359.99", "This is a digital code, usually \u00a359.99 on the eShop.")),
    *((GOW, "https://www.awin1.com/cread.php?p=1", f"Store: {shop}") for shop in ("Instant-Gaming", "InstantGaming", "Nintendo Switch eShop", "Official PlayStation Store", "Microsoft Xbox Store", "Driffle", "K4G")),
    ("Elden Ring (PC)", "", "Retailer: Steam"), ("Elden Ring PC", "", "Retailer: CDKeys"),
    *((f"Halo Infinite {of}", "", f"Retailer: {shop}") for of in ("(Xbox Series X)", "(Xbox)") for shop in ("Xbox", "Xbox.com", "Microsoft", "Microsoft Store UK")),
    (ZELDA, "", "Description: Nintendo eShop download"), (ZELDA, "", "Description: You get an eShop code by email."),
    (ZELDA, "", "Retailer: Nintendo eShop"), ("Pokemon Scarlet (Nintendo Switch)", "", "Retailer: Nintendo eShop"), ("Persona 3 Reload (Xbox Series X|S / Xbox One)", "", "Retailer: Microsoft Store"),
    (GOW, "https://store.playstation.com/en-gb/product/EP9000-PPSA08330_00", ""), (GOW, "https://www.cdkeys.com/playstation-network-psn/god-of-war", ""),
    (ZELDA, "https://www.nintendo.com/en-gb/Games/Nintendo-Switch-games/The-Legend-of-Zelda-1576884.html", ""), (f"{ZELDA} @ Nintendo eShop", "", ""),
    (GOW, "", "Description: Digital download from the PlayStation Store"), (GOW, "", "Description: Digital code only, no physical copy")])
def test_a_game_from_a_download_shop_is_a_download(title, url, line):
    assert never_worth(whole(title, url, line), 20.0, url) == DIGITAL


@pytest.mark.parametrize("title,url,line", [
    (GOW, "https://direct.playstation.com/en-gb/games/god-of-war", "Retailer: PlayStation Direct"), (ZELDA, "https://store.nintendo.co.uk/en/zelda-totk", "Retailer: My Nintendo Store"),
    (GOW, ARGOS, "Retailer: Argos"), (GOW, ARGOS, "Description: Also available as a digital download from the PlayStation Store"), (GOW, ARGOS, "Description: Cheaper than the PlayStation Store"),
    (GOW, ARGOS, "Description: Includes a digital download of the soundtrack"), ("PlayStation 5 Slim Console", "", "Retailer: PlayStation Store"),
    ("Xbox Wireless Controller Carbon Black", "https://www.microsoft.com/en-gb/store/x", "Retailer: Microsoft Store"), ("Pokemon 151 Elite Trainer Box", "", "Retailer: Loaded"),
    ("LEGO Star Wars Millennium Falcon 75192", "", "Retailer: Microsoft Store"),
    ("Marvel's Spider-Man 2 Collector's Edition (PS5)", ARGOS, "Description: Statue, SteelBook and more. Digital code"),
    ("Cyberpunk 2077 Ultimate Edition (Nintendo Switch 2)", ARGOS, "Description: Full game on the 64GB cartridge, no eShop download needed."),
    ("Metroid Prime 4 Beyond (Nintendo Switch 2)", ARGOS, "Description: Physical cartridge. Update requires an eShop download."), (GOW, ARGOS, "Description: This is not a digital copy."),
    (GOW, "", "Retailer: The Game Collection"), (GOW, "", "Retailer: ShopTo"), (GOW, "", "Retailer: PlayStation Direct (via HotUKDeals)"),
    ("Persona 3 Reload (Xbox Series X)", "https://www.game.co.uk/persona-3-reload", "Store: GAME (Xbox)"), ("Persona 3 Reload (Xbox Series X)", ARGOS, "Store: Amazon | Xbox"),
    ("Elden Ring (PC)", "", "Retailer: GAME"), ("Steam Deck Docking Station", "", "Retailer: Steam"),
    ("Xbox Elite Series 2 Core", "", "Retailer: Xbox"), (GOW, ARGOS, "Description: The eShop code is \u00a310 more"), (GOW, ARGOS, "Description: eShop download is \u00a349.99 so this physical copy is a steal"),
    # what a download costs elsewhere, and a code that lies in the box
    *((GOW, ARGOS, f"Description: {words}") for words in (
        "Disc version back down to its lowest. \u00a324.99 digital version on PSN.", "Physical copy, free delivery. An eShop download code is \u00a341.85 at ShopTo.", "Free delivery with Prime. An eShop code is \u00a341.85 at ShopTo.",
        "Contains the game card and a Nintendo eShop download code for the Booster Course Pass.", "Digital copy on PSN is still \u00a369.99.", "Physical disc at Argos. Digital version (PS Store) is \u00a369.99.",
        "Physical disc. If it's a digital copy you're after, PSN has it for \u00a334.99.", "**What's in the box**\n- Game disc\n- Art cards\n- Digital code", "Spend \u00a340 on Switch games and get a \u00a35 eShop code.")),
    (GOW, "https://direct.playstation.com/en-gb/buy-games/gow", "Store: PlayStation Store"), (ZELDA, "https://www.amazon.co.uk/dp/B0CB9JCC5N", "Seller: Loaded Games UK")])
def test_a_box_stays_a_box_whoever_sells_it(title, url, line):
    assert whole(title, url, line) == title and not never_worth(whole(title, url, line), 40.0, url)


@pytest.mark.parametrize("title,line", [
    *((title, "Retailer: Microsoft Store") for title in ("Xbox Series X Diablo IV Bundle", "Xbox Series S \u2013 Starter Bundle", "Xbox Series X Galaxy Black Special Edition", "ASUS ROG Xbox Ally X",
                                                         "Xbox Series X with Call of Duty: Black Ops 6")),
    ("Xbox Series X + EA FC 25", "Retailer: Xbox"), ("Nintendo Switch 2 Mario Kart World Bundle", "Retailer: Nintendo eShop"), ("PS5 Fortnite Flowering Chaos Bundle", "Description: This is the Digital Edition.")])
def test_no_download_costs_as_much_as_a_console(title, line):
    text = f"[Embed 1]\nTitle: {title}\nURL: {HOTUKDEALS}\nPrice: \u00a3{{}}\n{line}"
    assert full_title(title, text.format("189.00")) == title and full_title(title, text.format("17.99")) == f"{title} Digital Download" or "ROG" in title


def test_the_dearest_download_is_one_too():
    title = "Star Wars Outlaws Collector's Edition (PS5)"
    text = f"[Embed 1]\nTitle: {title}\nURL: https://store.playstation.com/en-gb/product/EP1\nPrice: \u00a3109.99\nRetailer: PlayStation Store"
    assert never_worth(full_title(title, text), 109.99, "") == DIGITAL
    assert not never_worth("PS5 Slim Console + Fortnite Digital Download", 389.0, "") and not never_worth("Xbox Series X + EA FC 26 Digital Download", 399.0, "")


@pytest.mark.parametrize("title,shop,tag", [("Shin Megami Tensei V Vengeance (Nintendo Switch)", "Nintendo eShop", "nintendo-switch"), ("Final Fantasy VII Rebirth (PS5)", "PlayStation Store", "ps5")])
def test_a_download_from_hotukdeals_costs_no_search_and_no_alert(app, launch, title, shop, tag):  # noqa: F811
    feed = """<rss xmlns:pepper="http://www.pepper.com/rss"><channel><item><title>{0}</title><link>https://www.hotukdeals.com/deals/a-1</link><guid>https://www.hotukdeals.com/deals/a-1</guid>
        <description>£17.49 - {1}. Lowest price so far. Was £69.99</description><pepper:merchant name="{1}" price="£17.49"/></item></channel></rss>"""
    sold = sales((62, 8, f"{title.split(' (')[0]} {'Nintendo Switch' if 'switch' in tag else 'PS5'} New Sealed"))
    (row,) = parse_feed(feed.format(title, "Argos"))
    launch(sold, to_payload(row, tag))
    assert len(deals(app)) == 1  # the boxed one is worth it
    (row,) = parse_feed(feed.format(title, shop).replace("a-1", "a-2"))
    launch(sold, to_payload(row, tag))
    assert len(deals(app)) == 1 and app.state.worker_pool.fast_price.stats[DIGITAL] == 1


def test_the_hourly_check_is_not_asked_about_a_download_either(app):
    offer = app.state.claude_backlog.offer
    for shop, wanted in (("Argos", True), ("Nintendo eShop", False)):
        text, urls = flatten_payload(post(ZELDA, 30, HOTUKDEALS, Retailer=shop))
        lead = NormalizedLead(guild_name="G", channel_name="online-flips", channel_id="c1", timestamp="2026-12-25T12:00:00+00:00", urls=urls, canonical_url=HOTUKDEALS, dedup_hash=shop,
                              item_fingerprint=shop, unified_text=text)
        assert bool(offer(lead, buy_price=30, query=ZELDA, est_profit=30)) is wanted


# ---- 2. a size behind "with" ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,size,other", [
    ("Apple iPad Air 11-inch with M3 chip {}", "128GB", "256GB"), ("Apple MacBook Air 13-inch with M4 chip, {} SSD", "256GB", "512GB"), ("Google Pixel 10 Pro with Gemini {}", "128GB", "256GB")])
def test_the_bigger_ones_sales_do_not_price_the_smaller(app, launch, title, size, other):  # noqa: F811
    name = title.replace(" chip", "").replace("with ", "").replace("Gemini ", "").replace(",", "")
    sold = sales((475, 4, f"{name.format(size)} New Sealed"), (590, 8, f"{name.format(other)} New Sealed"))
    assert {c.price_gbp for c in agreeing(title.format(size), sold)} <= {c.price_gbp for c in sold if size in c.title}
    launch(sold, post(title.format(size), 389))
    assert all(worth < 500 for _, _, worth in deals(app))


def test_a_sale_that_names_no_size_still_counts():
    sold = sales((475, 4, "Apple iPad Air 11 inch M3 128GB New Sealed"), (480, 3, "Apple iPad Air 11 inch M3 New Sealed"))
    assert len(agreeing("Apple iPad Air 11-inch with M3 chip 128GB", sold)) == 7


# ---- 3. what lies in the box ------------------------------------------------------------------------------------------------------------------------
SUPERSONIC, STRATOS = "Dyson Supersonic Hair Dryer Nickel/Copper", "Shark Stratos Cordless Vacuum IZ400UK"


@pytest.mark.parametrize("extra", ["Diffuser", "Styling Concentrator and Diffuser", "Wide-Tooth Comb", "Display Stand", "Detangling Comb and Paddle Brush", "Gentle Air Attachment"])
def test_a_part_that_comes_with_it_is_no_other_machine(extra):
    assert same(f"{SUPERSONIC} with {extra}", f"{SUPERSONIC} New Sealed")


@pytest.mark.parametrize("title,sale", [
    ("Oral-B iO6 Electric Toothbrush Black with Magnetic Charger", "Oral-B iO6 Electric Toothbrush Black New"), ("ghd Helios Professional Hair Dryer with Nozzle", "ghd Helios Professional Hair Dryer New"),
    ("Shark FlexStyle 5-in-1 Air Styler & Hair Dryer with Paddle Brush HD440UK", "Shark FlexStyle Air Styler HD440UK New Sealed"),
    ("Shark Stratos Cordless Stick Vacuum Cleaner with Anti Hair Wrap Plus & Clean Sense IQ, Anti-Odour Technology, LED Lights, HEPA Filter, Blue IZ400UK", f"{STRATOS} New")])
def test_a_shops_long_title_finds_its_sales(title, sale):
    assert same(title, sale)


@pytest.mark.parametrize("title,sale", [
    (SUPERSONIC, "Dyson Supersonic Nickel/Copper Diffuser New"), (f"{SUPERSONIC} with Diffuser", "Dyson Supersonic Diffuser New"), (STRATOS, "Shark Stratos IZ400UK HEPA Filter"),
    ("Dyson V15 Detect Absolute", "Dyson V15 Detect Absolute with extra battery and charger"), (f"{SUPERSONIC} with Diffuser", "Dyson Supersonic Nural Hair Dryer with Diffuser New"),
    ("Shark FlexStyle with Diffuser", "Dyson Airwrap with Diffuser"), ("Oral-B iO6 Electric Toothbrush Black", "Oral-B iO6 Black Toothbrush Heads x4")])
def test_the_part_the_second_battery_and_the_other_machine_stay_out(title, sale):
    assert not same(title, sale)


# ---- 4. two silent sales that agree -------------------------------------------------------------------------------------------------------------------
def test_two_that_agree_on_less_may_be_another_scent(app, launch):  # noqa: F811
    name = "Hypothetic Cedar Eau de Parfum 100ml"
    sold = sales((150, 6, f"{name} for Women New Sealed"), (95, 2, f"{name} New Sealed"))
    assert not any("Women" in c.title for c in agreeing(name, sold))
    launch(sold, post(name, 58, "https://www.notino.co.uk/x/p-1/"))
    assert all(tier != "high" for _, tier, _ in deals(app))


def test_two_cheap_ones_do_not_outweigh_nine_that_say_men(app, launch):  # noqa: F811
    name = "Paco Rabanne Invictus Eau de Toilette 100ml"
    sold = sales((58, 9, f"{name} for Men New Sealed"), (44, 1, f"{name} New Sealed"), (46, 1, f"{name} BNIB"))
    assert len([c for c in agreeing(name, sold) if "Men" in c.title]) == 9


def test_noir_extreme_is_a_mans_scent_and_noir_is_not():
    extreme, noir = "Tom Ford Noir Extreme Eau de Parfum 100ml", "Tom Ford Noir Eau de Parfum 100ml"
    assert same(extreme, f"{extreme} for Men New Sealed") and same(extreme, "Tom Ford Noir Extreme EDP 100ml Mens New")
    assert not same(noir, f"{noir} for Women New Sealed") and not same(noir, f"{extreme} New Sealed")


# ---- 5. "Airwrap dupe" -----------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title", ["Shark FlexStyle HD440UK - the Dyson Airwrap dupe", "Shark FlexStyle Air Styler HD440UK (Airwrap dupe)"])
def test_a_genuine_shark_is_no_copy(title):
    assert not never_worth(title, 149.0) and "dupe" not in plain_title(title) and same(plain_title(title), "Shark FlexStyle Air Styler HD440UK New Sealed")


@pytest.mark.parametrize("title", ["Dyson Airwrap dupe hair styler", "Shark FlexStyle dupe hair styler", "Dyson Airwrap Replica 5 in 1", "Air Styler (Dyson Airwrap dupe)"])
def test_a_copy_stays_one(title):
    assert never_worth(title, 149.0) == COPY


# ---- 6. an old price in words ----------------------------------------------------------------------------------------------------------------------------
TYRANIDS = "Warhammer 40k Combat Patrol: Tyranids"


@pytest.mark.parametrize("words", ["GW RRP £100, 35% off at Element Games", "£100 RRP", "RRP of £100", "RRP is £100", "List price £100", "Now £65 RRP £100", "£65 (£100 RRP)", "RRP £100"])
def test_the_usual_ways_to_write_it_are_read(words):
    text = f"[Embed 1]\nTitle: {TYRANIDS}\nURL: {ARGOS}\nDescription: {words}\nPrice: £65.00"
    assert old_price(read_monitor_post(text, [ARGOS]), text) == 100


@pytest.mark.parametrize("words", ["£65, Leagues of Votann RRP £140", "£65 RRP", "RRP £60", "£65 RRP £65"])
def test_another_boxs_price_or_no_higher_one_is_not(words):
    assert told_old_price(f"[Embed 1]\nTitle: {TYRANIDS}\nDescription: {words}", TYRANIDS, 65.0) is None
