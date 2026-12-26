"""The auction hunter: max bids from stored sold prices only, eBay's saved-search e-mails, the hard cap on Apify, and what is told when."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from app.models import AppSettings, Auction, Deal, LedgerEntry, ProcessedEmail, SoldComp, User, WaitingEmail, WatchItem
from app.services import auction_mail
from app.services.apify_auctions import ApifyAuctions, Target
from app.services.apify_sold import ApifySold
from app.services.auctions import AuctionHunter, hunt_words, look_at, off_peak, saved_searches, why_left_out
from app.services.links import ebay_auctions_url
from app.services.max_bid import PriceBook, bids_for, extra_words, less_than_the_product, max_bid, same_product
from app.services.product_key import product_key
from app.services.typo_hunt import typo_query
from app.services.worker import get_or_create_runtime_settings
from tests.conftest import login, register_user

NOW = datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc)  # a Tuesday
FALCON = "LEGO Star Wars 75192 Millennium Falcon"
ETB = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
LABUBU = "Pop Mart Labubu The Monsters Big Into Energy Series Whole Set of 6"


# ---- the max bid -------------------------------------------------------------------------------------------------------
@pytest.fixture()
def rt(app, client):
    with app.state.session_factory() as db:
        row = get_or_create_runtime_settings(db, app.state.settings, 1)
        row.platform_fee_pct, row.default_shipping_gbp, row.packaging_gbp = 10.0, 4.5, 0.0
        db.commit()
        return SimpleNamespace(**{c.name: getattr(row, c.name) for c in AppSettings.__table__.columns})


def test_the_floor_is_fifteen_pounds_and_a_quarter_to_begin_with(app, client):
    with app.state.session_factory() as db:
        row = get_or_create_runtime_settings(db, app.state.settings, 1)
        assert (row.auction_min_profit_gbp, row.auction_min_roi_pct, row.auction_results_per_day, row.auction_checks_per_day) == (15.0, 25.0, 20, 2)
        assert row.auction_digest and row.auction_alerts and app.state.settings.apify_auctions_enabled is False


@pytest.mark.parametrize("sold, postage_in, kept, bid", [
    (50.0, 0.0, 40.5, 25.5),    # £15 profit is the tighter one: 40.50 - 15
    (50.0, 3.5, 40.5, 22.0),
    (100.0, 0.0, 85.5, 68.4),   # 25% ROI is: 85.50 / 1.25
    (100.0, 4.99, 85.5, 63.41),
    (20.0, 0.0, 13.5, 0.0),     # nothing leaves £15
    (30.0, 7.51, 22.5, 0.0),    # ... nor once the postage is paid
])
def test_the_max_bid_leaves_the_profit_and_the_roi(rt, sold, postage_in, kept, bid):
    top = max_bid(sold, rt, "Small sealed thing")
    assert top.kept == kept and top.bid(postage_in) == bid
    if bid:
        assert top.profit(bid, postage_in) >= 15 and top.roi_pct(bid, postage_in) >= 25
        more = bid + postage_in + 0.01  # a penny more would not
        assert kept - more < 15 or (kept - more) / more < 0.25


def test_both_bids_and_the_users_own_floor(rt):
    both = bids_for(100.0, 80.0, rt, "Small sealed thing")
    assert both.market.bid(4) == 64.4 and both.safe.bid(4) == 48.5  # 67.50 kept, less £15, less the postage
    assert bids_for(80.0, 100.0, rt, "x").safe.sold == 80.0  # a lower band above the median is no lower band
    rt.auction_min_profit_gbp, rt.auction_min_roi_pct = 40.0, 0.0
    assert max_bid(100.0, rt, "Small sealed thing").bid() == 45.5


@pytest.mark.parametrize("market, low", [(75, 66), (190, 170), (600, 560)])
def test_the_safe_bid_pays_for_the_same_parcel(rt, market, low):
    safe, market_bid = (lambda b: (b.safe, b.market))(bids_for(market, low, rt, "LEGO 21348 Dungeons & Dragons"))
    assert safe.postage_out == market_bid.postage_out and safe.profit(safe.bid(4), 4) >= 15 and safe.roi_pct(safe.bid(4), 4) >= 25


def test_a_big_set_is_not_posted_as_a_small_one(rt):
    assert max_bid(500.0, rt, FALCON).postage_out > max_bid(50.0, rt, "LEGO 30000 small").postage_out == 4.5


# ---- which product it is ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ours, theirs", [
    (FALCON, "LEGO 75192 Brand New Sealed"),
    (FALCON, "BRAND NEW LEGO Star Wars Millennium Falcon 75192 Ultimate Collector Series 7541 pieces"),
    (FALCON, "Lego Star Wars 75192 Falcon New in Sealed Box with 8 minifigures"),
    ("LEGO Icons 10307 Eiffel Tower", "LEGO 10307 Eiffel Tower New Sealed 10001 Pieces"),
    (ETB, "Pokemon Prismatic Evolutions ETB Brand New Sealed"),
    (LABUBU, "Pop Mart Labubu The Monsters Big Into Energy Series Whole Set of 6 New Sealed"),
    ("WD Purple 12TB Surveillance Hard Drive WD121PURP", "WD Purple WD121PURP 12TB Hard Drive Brand New Sealed"),
])
def test_the_same_product_in_the_sellers_words(ours, theirs):
    assert same_product(ours, theirs) and not why_left_out(theirs, "Brand New", "auction")


@pytest.mark.parametrize("ours, theirs", [
    (FALCON, "LED Light Kit for LEGO 75192 Millennium Falcon"),
    (FALCON, "LEGO 75192 Millennium Falcon with LED light kit"),
    (FALCON, "LEGO 75192 instructions only"),
    (FALCON, "LEGO 75192 empty box only"),
    (FALCON, "LEGO 75192 Millennium Falcon minifigures Han Solo Chewbacca only"),
    (FALCON, "LEGO 75192 Porg minifigure new"),
    (FALCON, "LEGO 75192 Millennium Falcon Bag 12 sealed"),
    (FALCON, "Lego 75192 cockpit canopy piece new"),
    (FALCON, "Display stand for Lego 75192"),
    (FALCON, "2 x LEGO 75192 Millennium Falcon New"),
    (FALCON, "LEGO 75192 & 75257 Millennium Falcon New"),
    (FALCON, "LEGO 75105 Millennium Falcon New Sealed"),
    (FALCON, "LEGO Millennium Falcon New Sealed"),
    (FALCON, "LEGO 75192 Millennium Falcon Dented Box New"),
    (LABUBU, "Pop Mart Labubu The Monsters Big Into Energy Series Blind Box"),
    (LABUBU, "POP MART Labubu Big Into Energy Luck confirmed"),
    (LABUBU, "Labubu The Monsters Big Into Energy Series"),
    ("Pop Mart Labubu The Monsters Big Into Energy Series Blind Box", LABUBU),
    (ETB, "Pokemon Prismatic Evolutions Booster Bundle Sealed"),
    (ETB, "Pokemon Prismatic Evolutions ETB Empty Box"),
    (ETB, "Prismatic Evolutions ETB Promo Card Eevee"),
    (ETB, "Pokemon Prismatic Evolutions Elite Trainer Box x2"),
    ("WD Purple 12TB Surveillance Hard Drive WD121PURP", "WD Purple Pro 12TB WD121PURP"),
])
def test_an_accessory_a_part_or_another_version_is_never_the_product(ours, theirs):
    assert not same_product(ours, theirs)


UPC, XM5, PS5, AIRPODS = "Pokemon Scarlet & Violet 151 Ultra Premium Collection", "Sony WH-1000XM5 Wireless Headphones Black", "Sony PlayStation 5 Pro Console 2TB", "Apple AirPods Pro 3"
SET_OF_BOXES = "Pop Mart Labubu The Monsters Big Into Energy Series Whole Set"
PARTS = {  # every one of these was matched to the whole product until the review of 25 Dec 2026, or is of the same kind
    FALCON: ["LEGO Star Wars Han Solo from set 75192 New", "LEGO sw0921 Han Solo from 75192 New", "LEGO Star Wars C-3PO sw0700 75192 New", "LEGO Star Wars 75192 Sensor Dish New", "LEGO Star Wars 75192 Landing Gear New",
             "LEGO Star Wars 75192 Bag One New Sealed", "LEGO Star Wars 75192 Sealed Bag New", "LEGO Star Wars 75192 T-Shirt New", "LEGO Star Wars 75192 Black VIP Card New", "LEGO Star Wars Rey, Finn, BB-8 and Porg from 75192 New",
             "LEGO Star Wars 75192 Han Solo Chewbacca Princess Leia C-3PO New", "LEGO 75192 Porg New", "LEGO 75192 Falcon Radar Dish New"],
    "LEGO 10307 Eiffel Tower": ["LEGO 10307 Eiffel Tower Flag New"],
    UPC: ["Pokemon 151 UPC Playmat New Sealed", "Pokemon 151 UPC Mew Metal Card New Sealed", "Pokemon 151 UPC 16 Booster Packs Sealed", "Pokemon 151 UPC No Packs", "Pokemon 151 Ultra Premium Collection Outer Box",
          "Pokemon 151 UPC Dice and Coin set", "Pokemon 151 Ultra Premium Collection Italian Sealed", "Pokemon 151 Ultra Premium Collection Mew Card"],
    ETB: [f"Pokemon Prismatic Evolutions Elite Trainer Box {x}" for x in ("No Packs New", "Without Packs", "Playmat", "Dividers", "Booster Pack x1", "9 Booster Packs", "Italian Sealed", "Spanish", "Portuguese", "Energy Cards Dice Dividers New")],
    "Topps Chrome Premier League 2025/26 Hobby Box": ["Topps Chrome Premier League 2025/26 Hobby Box Topper", "Topps Chrome Premier League 2025/26 Hobby Box Base Set"],
    "Disney Lorcana Ursula's Return Illumineer's Trove": ["Disney Lorcana Ursula's Return Illumineer's Trove No Boosters"],
    XM5: [f"Sony WH-1000XM5 {x}" for x in ("Ear Cushions Black New", "Slider Arm Black New", "Yoke Black New", "Speaker Driver Black", "USB Lead Black New", "Headphones Storage Box Black New", "Ear Pads Black", "Carrying Case Black")],
    PS5: ["Sony PlayStation 5 Pro Console Disc Drive New", "PS5 Pro Console Cover Plates", "PS5 Pro Console 2TB Vertical Stand New"],
    "Steam Deck OLED 1TB": ["Steam Deck OLED 1TB Screen New", "Steam Deck OLED 1TB Battery"],
    "Xbox Series X 1TB Console": ["Xbox Series X 1TB Console Hard Drive Internal New"],
    "Seagate IronWolf 8TB ST8000VN004": ["Seagate IronWolf 8TB ST8000VN004 PCB"],
    AIRPODS: ["Genuine Apple AirPods Pro 3 Charging Case Brand New", "Apple AirPods Pro 3 MagSafe Charging Case New", "Apple AirPods Pro 3 Ear Tips"],
    "Bose QuietComfort Ultra Earbuds": ["Bose QuietComfort Ultra Earbuds Charging Case New"],
    "Apple iPhone 17 Pro 256GB": ["Apple iPhone 17 Pro 256GB Box New", "Apple iPhone 17 Pro 256GB Screen New"],
    "The Rolling Stones Goats Head Soup Vinyl Box Set": ["The Rolling Stones Goats Head Soup Vinyl LP New Sealed"],
    SET_OF_BOXES: [f"Pop Mart Labubu The Monsters Big Into Energy Series {x}" for x in ("1 Box from Whole Set New", "One Box from Whole Set New", "1 Box out of Whole Set", "1 Box from Whole Set of 6", "one box from sealed set", "Whole Set cards")],
    "Pop Mart Labubu Big Into Energy Sealed Case": ["Pop Mart Labubu Big Into Energy 1 piece from sealed case", "Pop Mart Labubu Big Into Energy confirmed from sealed case"],
    # found by the second review
    "LEGO Marvel 76269 Avengers Tower": ["LEGO Marvel 76269 Avengers Tower All 31 Minifigures New", "LEGO 76269 Avengers Tower all figures New", "LEGO 76269 Avengers Tower Thor & Loki Minifigures New", "LEGO 76269 Avengers Tower Thor + Loki Minifigs New",
                                         "LEGO 76269 Avengers Tower 31 Minifigures New", "LEGO 76269 Avengers Tower without Hulk New", "LEGO 76269 Avengers Tower no minifigures new sealed bags", "LEGO 76269 Avengers Tower Box New"],
    "Nintendo Switch 2": ["Nintendo Switch 2 Camera Brand New Sealed", "Nintendo Switch 2 Memory Card New"],
    "Samsung Galaxy S25 Ultra 256GB": ["Samsung Galaxy S25 Ultra 256GB Titanium Black Box New"],
    "Garmin Fenix 8 47mm AMOLED Sapphire": ["Garmin Fenix 8 47mm AMOLED Sapphire Screen New", "Garmin Fenix 8 47mm AMOLED Sapphire Box New"],
    "Steam Deck OLED 512GB": ["Steam Deck OLED 512GB SSD New"],
    "Ninja Foodi MAX Dual Zone Air Fryer AF400UK": ["Ninja Foodi MAX Dual Zone Air Fryer AF400UK Drawer New"],
    "Dyson V15 Detect Absolute": ["Dyson V15 Detect Absolute Box New", "Dyson V15 Detect Absolute no battery New"],
    "Pop Mart Labubu The Monsters Have a Seat Vinyl Plush Whole Set": [f"Pop Mart Labubu The Monsters Have a Seat Vinyl Plush {x} New Sealed" for x in ("2 pcs", "3 pieces", "2 figures")],
    "Pokemon Destined Rivals Elite Trainer Box": ["Pokemon Destined Rivals ETB 9 Packs New Sealed", "Pokemon Destined Rivals ETB Deck Box New", "Pokemon Destined Rivals ETB 9 Boosters New"],
    "Pokemon Surging Sparks Booster Box": ["Pokemon Surging Sparks Booster Box 1 Booster New", "Pokemon Surging Sparks Booster Box Booster Pack New"],
    "Pokemon 151 Ultra Premium Collection": ["Pokemon 151 UPC Packs New Sealed"],
    "Funko Pop! Marvel Spider-Man 1435 Chase": ["Funko Pop! Marvel Spider-Man 1435 New"],
    "Funko Pop! Animation Dragon Ball Z Vegeta 1888 Glow in the Dark Chase": ["Funko Pop! Animation Dragon Ball Z Vegeta 1888 New"],
    "WD Purple 12TB Hard Drive": ["WD Purple 12TB Hard Drive PCB", "WD Purple 12TB Hard Drive Caddy", "WD Purple Pro 12TB HDD"],
}


@pytest.mark.parametrize("ours, theirs", [(ours, t) for ours, titles in PARTS.items() for t in titles])
def test_a_part_under_the_products_whole_name_is_not_the_product(ours, theirs):
    assert not same_product(ours, theirs)


@pytest.mark.parametrize("ours, theirs", [
    (FALCON, "LEGO 75192 Millennium Falcon with 7 minifigures BNISB"), (FALCON, "LEGO 75192 Millennium Falcon From Smoke Free Home New Sealed"), (FALCON, "LEGO Star Wars Millennium Falcon 75192 (7541 Pieces) incl Han Solo Chewbacca Minifigures"),
    ("One Piece Card Game OP-09 Booster Box", "One Piece Card Game OP-09 Booster Box New Sealed"), ("Smiski Bed Series Full Box of 12", "Smiski Bed Series Full Box of 12 New"), ("TP-Link Deco X50 3-Pack", "TP-Link Deco X50 3-Pack New"),
    ("Samsung 990 Pro 4TB NVMe SSD", "Samsung 990 PRO 4TB NVMe M.2 SSD New Sealed"), ("WD Black SN850X 2TB NVMe SSD", "WD BLACK SN850X 2TB M.2 NVMe SSD New Sealed"),
    ("Warhammer 40,000: Combat Patrol: Necrons", "Warhammer 40k Combat Patrol Necrons New Sealed"), ("Warhammer 40k Leviathan", "Warhammer 40000 Leviathan New"),
    (PS5, "PS5 Pro 2TB Console Brand New Sealed"), (AIRPODS, "Apple AirPods Pro 3 with MagSafe Charging Case New"), (AIRPODS, "Apple AirPods Pro 3 Brand New Sealed in Box"),
    (UPC, "Pokemon 151 Ultra Premium Collection with 16 Booster Packs, Metal Card, Playmat New Sealed"), (ETB, "Pokemon Prismatic Evolutions Elite Trainer Box (9 booster packs) sealed"),
    ("LEGO Marvel 76269 Avengers Tower", "LEGO Marvel 76269 Avengers Tower 31 Minifigures 5201 Pieces New Sealed"), ("LEGO Marvel 76269 Avengers Tower", "LEGO 76269 Avengers Tower inc 31 Minifigures New Sealed"),
    ("LEGO Marvel 76269 Avengers Tower", "LEGO 76269 Avengers Tower with Thor & Loki Minifigures New Sealed No Reserve"), ("Pokemon Surging Sparks Booster Box", "Pokemon Surging Sparks Booster Box 36 Booster Packs New Sealed"),
    ("WD Black SN850X 4TB NVMe SSD", "WD Black SN850X 4TB NVMe SSD No Heatsink New"), ("Steam Deck OLED 512GB", "Steam Deck OLED 512GB HDR OLED Screen New Sealed"), ("Dyson V15 Detect Absolute", "Dyson V15 Detect Absolute New in Box"),
    ("Funko Pop! Marvel Spider-Man 1435 Chase", "Funko Pop Marvel Spider-Man 1435 Chase New"), ("Pop Mart Labubu The Monsters Have a Seat Vinyl Plush Whole Set", "Pop Mart Labubu The Monsters Have a Seat Vinyl Plush Whole Set 6 pcs New Sealed"),
    ("WD Purple 12TB Surveillance Hard Drive", "Western Digital Purple 12TB HDD Brand New Sealed"), ("WD Purple 12TB Hard Drive", 'WD Purple 12TB 3.5" SATA HDD brand new sealed'),
])
def test_sellers_ways_of_writing_it_still_find_their_price(hunt, ours, theirs):
    _deal(hunt, title=ours)
    assert same_product(ours, theirs) and not why_left_out(theirs, "Brand New", "auction") and hunt.it.book.price_of(1, theirs)


def test_the_part_words_lose_no_genuine_match_of_the_benchmark():
    from tests.title_benchmark import pairs

    genuine = [(c["post"], c["sale"]) for c in pairs() if c["same"]]
    assert sum(same_product(a, b) for a, b in genuine) >= 930 and not [c["id"] for c in pairs() if not c["same"] and same_product(c["post"], c["sale"])]


def test_words_nobody_can_explain_are_shown_and_two_of_them_stop_an_alert(rt):
    assert extra_words(FALCON, "LEGO 75192 Millennium Falcon Han Solo New Sealed Christmas Gift") == ("han", "solo") and extra_words(FALCON, "LEGO 75192 UCS Falcon BNISB") == ()
    look = look_at(_auction(product=FALCON, title="LEGO 75192 Millennium Falcon Han Solo New"), rt, NOW)
    assert look.doubtful and "The title also says: han, solo" in look.flags[0]
    assert not look_at(_auction(product=FALCON, title="LEGO 75192 Millennium Falcon Bargain Porg New"), rt, NOW).doubtful


@pytest.mark.parametrize("entry, title, less", [
    ("75192", "LEGO 75192 Millennium Falcon Bag 12 New Sealed", True), ("75192", "LEGO Star Wars 75192 Porg minifigure New", True), ("75192", "2 x LEGO 75192 New", True), ("75192", "LEGO 75192 New Sealed", False),
    ("labubu big into energy", "Pop Mart Labubu Big Into Energy Blind Box New Sealed", True), ("labubu blind box", "Pop Mart Labubu Big Into Energy Blind Box New Sealed", False), ("wh-1000xm5", "Sony WH-1000XM5 Ear Cushions New", True),
    ("airpods pro 3", "Apple AirPods Pro 3 Silicone Case New", True), ("airpods pro 3", "Case for AirPods Pro 3 New", True), ("airpods pro 3", "Apple AirPods Pro 3 Left Earbud New", True), ("quest 3s", "Meta Quest 3S Charger New", True),
    ("dyson v15", "Dyson V15 Detect Crevice Tool New", True), ("10316", "LEGO 10316 Rivendell Box New", True), ("iphone 17 pro", "iPhone 17 Pro Case Clear New", True),
    ("airpods pro 3", "Apple AirPods Pro 3 with MagSafe Charging Case New Sealed", False), ("quest 3s", "Meta Quest 3S 128GB VR Headset New Sealed", False), ("dyson v15", "Dyson V15 Detect Absolute New in Box", False),
    ("10316", "LEGO 10316 Rivendell New Sealed", False), ("iphone 17 pro", "Apple iPhone 17 Pro 256GB Silver Sealed Box New", False)])
def test_a_target_typed_by_hand_is_for_the_whole_thing(entry, title, less):
    assert less_than_the_product(entry, title) is less


@pytest.mark.parametrize("title, condition, kind, why", [
    ("LEGO 75192 used complete", "", "auction", "used or opened"),
    ("LEGO 75192 Millennium Falcon", "Used", "auction", "not brand new (used)"),
    ("LEGO 75192 Millennium Falcon", "New (other)", "auction", "not brand new (new (other))"),
    ("Sony WH-1000XM5", "Opened – never used", "auction", "not brand new (opened – never used)"),
    ("LEGO 75192 New Sealed", "Brand New", "fixed", "Buy It Now, not an auction"),
    ("Pokemon Charizard ex 199/165 151 Single Card", "Brand New", "auction", "a single card"),
    ("Nike Air Max 90 Trainers UK 9 BNIB", "Brand New", "auction", "footwear"),
    ("Oasis Wembley concert tickets x2", "Brand New", "auction", "footwear or tickets"),
    ("LED Light Kit for LEGO 75192", "Brand New", "auction", "an accessory or a part, not the item"),
])
def test_what_the_app_does_not_deal_in_is_left_out(title, condition, kind, why):
    said = why_left_out(title, condition, kind)
    assert said.startswith(why.split(" or tickets")[0]), said


@pytest.mark.parametrize("title", ["Sony WH-1000XM5 Headphones Black Brand New Never Used", "LEGO Star Wars 75192 Millennium Falcon New Never Built Sealed", "Sony WH-1000XM5 Brand New Not Used"])
def test_never_used_is_not_used(title):
    assert why_left_out(title, "Brand New", "auction") == ""


@pytest.mark.parametrize("title", ["Pokemon 151 ETB New with shrink wrap", "Pokemon 151 ETB sealed in shrink wrap", "Pokemon 151 ETB New not resealed", "LEGO 75192 New Sealed No Reserve"])
def test_a_wrapped_box_is_not_an_opened_one(title):
    assert why_left_out(title, "Brand New", "auction") == ""


@pytest.mark.parametrize("title", ["LEGO 75192 Millennium Falcon as new", "LEGO 75192 like new", "Sony WH-1000XM5 nearly new", "LEGO 75192 new seals broken", "Pokemon 151 ETB new, seal is split", "LEGO 75192 broken seal new",
                                   "Pokemon Destined Rivals ETB no shrink wrap New", "Pokemon 151 ETB without cellophane New", "Topps Chrome Hobby Box New not sealed", "Pokemon 151 ETB shrink wrap removed", "Pokemon 151 ETB New No Seal"])
def test_as_new_and_a_broken_seal_are_not_new(title):
    assert why_left_out(title, "Brand New", "auction") == "used or opened"


# ---- eBay's e-mails ----------------------------------------------------------------------------------------------------------
def _item(number, title, price="£41.00", more="", host="www.ebay.co.uk"):
    url = f"https://{host}/itm/{number}?recoId={number}&amp;recoPos=1"
    return f"""<table><tr><td><a href="{url}"><img alt="Image of {title}" src="x"></a></td></tr>
      <tr><td><a href="{url}" class="titleBlue"><span><h3> {title} </h3></span></a><div><p class="price"> {price} </p></div>{more}</td></tr>
      <tr><td><a href="{url}">View item</a></td></tr></table>"""


def _mail(*items, search="lego+75192", filters="&amp;LH_Auction=1&amp;LH_ItemCondition=1000", also=""):
    """Built like the real alert of October 2026: a heading with the search, the matches, then eBay's own suggestions."""
    return f"""<html><head><style>p {{color:red}}</style></head><body><div style="display:none">Item listed at £41.00&nbsp;&zwnj;&#847;</div>
      <h1>{len(items)} new: <a href="https://www.ebay.co.uk/sch/i.html?_nkw={search}{filters}&amp;_svsrch=1"><span>{search.replace('+', ' ')}</span></a></h1>
      <h2>New day, new search matches</h2>{''.join(items)}<h2>You might also like</h2>{also}
      <a href="https://www.ebay.co.uk/mye/myebay/savedsearches">Go to My eBay</a><p>Turn off alerts for {search}</p></body></html>"""


EBAY = "eBay <ebay@ebay.com>"


def test_a_saved_search_email_as_ebay_sends_it_now():
    page = _mail(_item("407286422177", "LEGO Star Wars Millennium Falcon 75192…"), also=_item("298660170872", "LEGO 75192 light set"))
    assert auction_mail.is_alert(EBAY, "lego 75192: Only 1 match", page)
    alert = auction_mail.read_alert("lego 75192: Only 1 match", page, NOW)
    assert (alert.search, alert.said, len(alert.listings)) == ("lego 75192", 1, 1)  # and not the suggestion
    one = alert.listings[0]
    assert (one.number, one.title, one.title_cut, one.price_gbp) == ("407286422177", "LEGO Star Wars Millennium Falcon 75192", True, 41.0)
    assert one.bids is None and one.postage_gbp is None and one.ends_at is None  # not said is not nought
    assert one.kind == "auction" and one.condition == "Brand New"  # the search it came from asks for nothing else


def test_an_email_that_says_more_is_read_in_full():
    more = "<p>3 bids · Ends 23 Dec 14:05</p><p>+ £4.50 postage</p><p>Brand New</p><p>Seller: toys_uk (1,234) 99.8% positive</p>"
    page = _mail(_item("123456789012", FALCON, "£310.00", more), _item("223456789012", "LEGO 10294 Titanic", "£200.00 to £300.00", "<p>Free postage</p>"), search="lego", filters="")
    first, second = auction_mail.read_alert("lego: 2 new matches", page, NOW).listings
    assert (first.price_gbp, first.postage_gbp, first.bids, first.kind, first.seller, first.seller_score, first.seller_pct) == (310, 4.5, 3, "auction", "toys_uk", 1234, 99.8)
    assert first.ends_at == datetime(2026, 12, 23, 14, 5, tzinfo=timezone.utc) and not first.title_cut
    assert (second.kind, second.postage_gbp, second.price_gbp) == ("fixed", 0.0, 200.0)  # a price range is a choice of versions, not an auction


@pytest.mark.parametrize("text, ends", [
    ("Ends 28 Dec 19:32", (12, 28, 19, 32)), ("Ends: Mon, 28-Dec 2026 at 7:32 pm", (12, 28, 19, 32)), ("2h 14m left", (12, 22, 15, 14)), ("Time left: 1d 4h", (12, 23, 17, 0)),
    ("Ending today 19:05", (12, 22, 19, 5)), ("(Sun, 19:32)", (12, 27, 19, 32)), ("Ends Dec 28, 2026 19:32:10", (12, 28, 19, 32)), ("5 left", None), ("Ends soon", None), ("Ends 31 Feb 10:00", None)])
def test_when_it_ends(text, ends):
    assert auction_mail.end_time(text, NOW) == (datetime(2026, *ends, tzinfo=timezone.utc) if ends else None)


def test_summer_time_and_the_turn_of_the_year():
    july = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    assert auction_mail.end_time("Ends 3 Jul 19:00", july) == datetime(2026, 7, 3, 18, 0, tzinfo=timezone.utc)
    assert auction_mail.end_time("Ends 2 Jan 08:00", NOW) == datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)
    assert auction_mail.end_time("2h left", NOW, by_hand=True) is None  # said when eBay sent it, not when it was forwarded


def test_forwarded_by_hand_as_text_with_a_mail_programs_own_links():
    text = ("From: eBay <ebay@ebay.co.uk>\nSubject: lego 75192: 2 new matches\n\n"
            "1 new: lego 75192<https://www.ebay.co.uk/sch/i.html?_nkw=lego+75192&LH_Auction=1&_svsrch=1>\n"
            f"{FALCON} New<https://eur03.safelinks.protection.outlook.com/?url=https%3A%2F%2Fwww.ebay.co.uk%2Fitm%2F123456789012%3Fa%3D1&data=05>\n£310.00\n2 bids\nFree postage\n"
            "You might also like\nLego light<https://www.ebay.co.uk/itm/333456789012>\n")
    assert auction_mail.is_alert("Me <me@example.com>", "Fwd: lego 75192: 2 new matches", text)
    (one,) = auction_mail.read_alert("Fwd: lego 75192: 2 new matches", text, NOW, by_hand=True).listings
    assert (one.number, one.title, one.price_gbp, one.bids, one.postage_gbp) == ("123456789012", f"{FALCON} New", 310, 2, 0)


@pytest.mark.parametrize("sender, subject, body", [
    (EBAY, "ORDER CONFIRMED: LEGO 75192", "Your order. See your saved searches https://www.ebay.co.uk/mye/myebay/savedsearches https://www.ebay.co.uk/itm/123456789012"),
    (EBAY, "You've been outbid on LEGO 75192", "saved searches https://www.ebay.co.uk/itm/123456789012"),
    (EBAY, "Your item has been dispatched", "https://www.ebay.co.uk/itm/123456789012"),
    ("Shop <orders@argos.co.uk>", "LEGO: 2 new items", "https://www.ebay.co.uk/itm/123456789012 _svsrch=1"),
    ("eBay <ebay@ebay.com.evil.example>", "lego: 2 new matches", "https://www.ebay.co.uk/itm/123456789012 &_svsrch=1"),
    ("eBay <ebay@ebay.com-mail.example>", "lego: 2 new matches", "https://www.ebay.co.uk/itm/123456789012 &_svsrch=1"),
    ("x <a@notebay.com>", "lego: 2 new matches", "&_svsrch=1"),
    (EBAY, "Order confirmed: 2 New Pokemon Elite Trainer Boxes", "Your saved searches &_svsrch=1 https://www.ebay.co.uk/itm/123456789012"),  # it must not lose a purchase
    *((EBAY, subject, "Total £820.00 paid https://www.ebay.co.uk/mye/myebay/savedsearches https://www.ebay.co.uk/itm/123456789012") for subject in (
        "Thanks for your order: 2 New LEGO sets", "Order placed: 2 items", "You\u2019ve won: 2 New LEGO sets", "You've paid for: 2 New LEGO sets", "Your order from The LEGO Store Leeds is confirmed: 2 items", "Order placed: 2 New Match Attax tins",
        "Payment sent: 2 items", "Out for delivery: 3 items", "Weekend deals: 50 items under £300")),
    ("Me <me@example.com>", "Fwd: Order confirmed: 3 items", "From: eBay <ebay@ebay.co.uk>\nhttps://www.ebay.co.uk/mye/myebay/savedsearches https://www.ebay.co.uk/itm/123456789012"),
])
def test_orders_and_strangers_are_not_taken_for_alerts(sender, subject, body):
    assert not auction_mail.is_alert(sender, subject, body)


def test_only_the_number_is_taken_from_a_link():
    assert auction_mail.item_number("https://www.ebay.co.uk/itm/Lego-Falcon/123456789012?hash=1") == "123456789012"
    assert auction_mail.item_number("https://click.example/?u=https%253A%252F%252Fwww.ebay.co.uk%252Fitm%252F123456789012") == "123456789012"
    for bad in ("https://www.ebay.co.uk/itm/12345", "javascript:alert(1)", "https://example.com/itm/123456789012", "", None):
        assert auction_mail.item_number(bad) == ""
    assert Auction(item_number="123456789012").url == "https://www.ebay.co.uk/itm/123456789012"


def _post_mail(client, page, subject="lego 75192: 1 new match", message_id="<a1@ebay>", sender=EBAY):
    return client.post(f"/api/inbound-email/{client.token}", json={"from": sender, "subject": subject, "html": page, "text": "", "message_id": message_id}, headers={"X-Webhook-Secret": "inbound-webhook-secret"})


@pytest.fixture()
def inbox(app, client):
    with app.state.session_factory() as db:
        client.token = db.get(User, 1).forwarding_token
    return client


def test_a_forwarded_alert_is_kept_without_any_ai_and_only_once(app, inbox, monkeypatch):
    async def no_ai(*a, **k):
        raise AssertionError("an alert must not reach the order reader")

    monkeypatch.setattr("app.services.order_importer.import_email", no_ai)
    page = _mail(_item("407286422177", FALCON), _item("507286422177", "LEGO 10294 Titanic"))
    assert _post_mail(inbox, page, "lego: 2 new matches").json() == {"status": "auctions", "new": 2}
    assert _post_mail(inbox, page, "lego: 2 new matches").json() == {"status": "duplicate"}
    with app.state.session_factory() as db:
        assert [a.item_number for a in db.scalars(select(Auction))] == ["407286422177", "507286422177"]
        assert db.scalar(select(ProcessedEmail.is_purchase)) is False and not db.scalars(select(WaitingEmail)).all() and not db.scalars(select(LedgerEntry)).all()


def test_an_unreadable_alert_is_not_sent_back_for_ever(inbox, monkeypatch):
    monkeypatch.setattr(auction_mail, "read_alert", lambda *a, **k: 1 / 0)
    assert _post_mail(inbox, _mail(_item("407286422177", FALCON))).json() == {"status": "auctions", "new": 0}


def test_an_order_from_ebay_still_goes_to_the_order_reader(inbox, monkeypatch):
    seen = []

    async def read(self, kept, first=False):
        seen.append(kept)

    monkeypatch.setattr("app.services.mail_queue.MailQueue.read", read)
    assert _post_mail(inbox, "<p>Thanks for your order. Total £41.00</p>", "ORDER CONFIRMED: LEGO 75192").json() == {"status": "waiting"} and len(seen) == 1


def test_the_smtp_door_reads_the_html_part(app, inbox):
    from email.message import EmailMessage

    from app.services.inbound_mail import ForwardedReceiptHandler

    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"], msg["Date"] = EBAY, "lego 75192: Only 1 match", "<smtp1@ebay>", "Tue, 22 Dec 2026 12:00:00 +0000"
    msg.set_content("Your e-mail program cannot show this message")
    msg.add_alternative(_mail(_item("407286422177", FALCON)), subtype="html")
    settings = app.state.settings
    handler = ForwardedReceiptHandler(app.state.session_factory, settings, app.state.mail_queue)
    envelope = SimpleNamespace(original_content=msg.as_bytes(), content=None, mail_from="x@y.z", rcpt_tos=[f"{inbox.token}@{settings.forwarding_email_domain}"])
    assert asyncio.run(handler.handle_DATA(None, None, envelope)).startswith("250")
    with app.state.session_factory() as db:
        assert db.scalar(select(Auction.item_number)) == "407286422177"


def test_a_linked_mailbox_keeps_the_links_of_an_alert(test_settings):
    from app.services.order_importer import fetch_graph_messages

    mail = {"internetMessageId": "<g1>", "subject": "lego 75192: Only 1 match", "from": {"emailAddress": {"name": "eBay", "address": "ebay@ebay.com"}},
            "receivedDateTime": "2026-12-22T12:00:00Z", "body": {"contentType": "text", "content": f"1 new: lego<https://www.ebay.co.uk/sch/i.html?_nkw=lego&_svsrch=1>\n{FALCON}<https://www.ebay.co.uk/itm/407286422177>\n£41.00"}}
    order = {**mail, "internetMessageId": "<g2>", "subject": "Your order", "from": {"emailAddress": {"name": "Argos", "address": "orders@argos.co.uk"}}}
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"value": [mail, order]})))
    messages, _, _ = asyncio.run(fetch_graph_messages(test_settings, "t", since=NOW, http_client=client))
    assert "itm/407286422177" in messages[0].with_links and messages[1].with_links == ""


def test_one_email_and_one_user_can_only_bring_so_many(app, client, monkeypatch):
    page = _mail(*(_item(str(400000000000 + i), f"{FALCON} number {i}") for i in range(90)))
    assert len(auction_mail.read_alert("lego: 90 new matches", page, NOW).listings) == auction_mail.MOST
    monkeypatch.setattr(auction_mail, "MOST_KEPT", 5)
    assert auction_mail.take(app.state.session_factory, 1, sender=EBAY, subject="lego: 90 new matches", body=page, message_id="<m>", received=None) == 5


@pytest.mark.parametrize("head", [
    # Gmail, Apple Mail and Outlook as they put it above what is forwarded
    '<div dir="ltr">---------- Forwarded message ---------<br>From: <b class="gmail_sendername" dir="auto">eBay</b> <span dir="auto">&lt;<a href="mailto:ebay@ebay.co.uk">ebay@ebay.co.uk</a>&gt;</span><br>Date: Mon, 21 Dec 2026 at 10:16<br>Subject: lego 75192: Only 1 match<br>To: &lt;<a href="mailto:me@example.com">me@example.com</a>&gt;<br></div>',
    '<div>Begin forwarded message:</div><div><span><b>From: </b></span><span>eBay\n &lt;<a href="mailto:ebay@ebay.co.uk">ebay@ebay.co.uk</a>&gt;<br></span></div><div><span><b>Subject: </b></span><span><b>lego 75192: Only 1 match</b><br></span></div><div><span><b>Date: </b></span><span>21 December 2026 at 10:16:12 GMT<br></span></div>',
    '<div><b>From:</b> eBay &lt;ebay@ebay.co.uk&gt;<br><b>Sent:</b> 21 December 2026 10:16<br><b>To:</b> me@example.com<br><b>Subject:</b> lego 75192: Only 1 match</div>',
])
def test_an_alert_forwarded_by_hand_is_as_old_as_the_original(app, client, monkeypatch, head):
    monkeypatch.setattr(auction_mail, "datetime", type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: NOW)}))
    page = _mail(_item("407286422177", FALCON, more="<p>1d 4h left</p>")).replace("<body>", "<body>" + head)
    body = ("Fwd: lego 75192: Only 1 match", page)
    assert auction_mail.is_alert("Me <me@example.com>", *body) and auction_mail.sent_time(page) == datetime(2026, 12, 21, 10, 16, 12 * 0, tzinfo=timezone.utc)
    assert auction_mail.take(app.state.session_factory, 1, sender="Me <me@example.com>", subject=body[0], body=page, message_id="<h1>", received=NOW) == 1
    with app.state.session_factory() as db:
        row = db.scalar(select(Auction))
        assert (row.seen_at.day, row.seen_at.hour, row.ends_at.day, row.ends_at.hour) == (21, 10, 22, 14)


@pytest.mark.parametrize("line, at", [
    ("Date: 21/12/2026  10:16  (GMT+00:00)", (12, 21, 10, 16)), ("Date: 21/12/2026 10:16", (12, 21, 10, 16)), ("Date: 01/07/2026 10:16 (GMT+01:00)", (7, 1, 9, 16)), ("Date: 1.7.2026 10:16", (7, 1, 9, 16)), ("Date: 2026-12-21 10:16", (12, 21, 10, 16)),
    ("Date: Mon, 21 Dec 2026 04:16:12 -0700", (12, 21, 11, 16)), ("Sent: 21 December 2026 10:16 PM", (12, 21, 22, 16)), ("Date: 12/21/26 10:16", None), ("Date: 00.00.2026 10:16", None), ("Date: 31/02/2026 10:16", None), ("Date: 21/12/2026 10:16 -9999", None)])
def test_the_date_above_a_forwarded_email(line, at):
    assert auction_mail.sent_time(f"From: eBay <ebay@ebay.co.uk>\n{line}\nSubject: x") == (datetime(2026, *at, tzinfo=timezone.utc) if at else None)


def test_thunderbirds_header_is_a_table():
    page = _mail(_item("407286422177", FALCON)).replace("<body>", "<body><table><tr><th>Date: </th><td>Mon, 21 Dec 2026 10:16:12 +0000</td></tr><tr><th>From: </th><td>eBay <a href='mailto:ebay@ebay.co.uk'>&lt;ebay@ebay.co.uk&gt;</a></td></tr></table>")
    assert auction_mail.is_alert("Me <me@example.com>", "Fwd: lego 75192: Only 1 match", page) and auction_mail.sent_time(page) == datetime(2026, 12, 21, 10, 16, tzinfo=timezone.utc)


@pytest.mark.parametrize("title, price", [("LEGO 75192 Millennium Falcon New Sealed £1 start", 455), ("LEGO 75192 Falcon RRP £734.99 New", 120), ("Sony WH-1000XM5 Headphones Never Used Sealed", 60), ("LEGO 75192 Falcon Free P&P no bids", 80)])
def test_what_a_title_says_is_not_taken_for_the_price_or_the_condition(title, price):
    """A linked mailbox gives text, where a picture is "[Image of ...]"."""
    link = "<https://www.ebay.co.uk/itm/407286422177>"
    text = f"1 new: lego<https://www.ebay.co.uk/sch/i.html?_nkw=lego&LH_Auction=1&LH_ItemCondition=1000&_svsrch=1>\n[Image of {title}]{link}\n{title}{link}\n£{price}.00\n"
    for body in (text, text.replace("[Image of", "[ Image of").replace("]<", "] <"), _mail(_item("407286422177", title, f"£{price}.00"))):
        (one,) = auction_mail.read_alert("lego: Only 1 match", body, NOW).listings
        assert (one.title, one.price_gbp, one.condition, one.postage_gbp, one.bids) == (title, price, "Brand New", None, None)


@pytest.mark.parametrize("days", [12, 29, 31, 45])
def test_an_old_alert_read_late_is_as_old_as_it_is(hunt, days):
    """A mailbox linked again after five weeks brought "1h 30m left" of an auction long over, as an urgent alert."""
    _deal(hunt)
    now = hunt.clock.now = datetime.now(timezone.utc)
    page = _mail(_item("407286422177", f"{FALCON} New Sealed", more="<p>0 bids</p><p>1h 30m left</p><p>Free postage</p>"))
    assert auction_mail.take(hunt.factory, 1, sender=EBAY, subject="lego 75192: Only 1 match", body=page, message_id="<o>", received=now - timedelta(days=days)) == 1
    asyncio.run(hunt.it.tick())
    assert hunt.told == [] and _all(hunt, "id") == []


@pytest.mark.parametrize("zone", ["+0000", "GMT", "-0700", "GMT-07:00", "+0100"])
def test_the_senders_time_zone_is_taken_into_account(app, inbox, zone):
    from email.message import EmailMessage

    from app.services.inbound_mail import ForwardedReceiptHandler

    sent = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0)
    hours = {"-0700": -7, "GMT-07:00": -7, "+0100": 1}.get(zone, 0)
    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"] = EBAY, "lego 75192: Only 1 match", "<z@ebay>"
    msg.set_content("x")
    msg.add_alternative(_mail(_item("407286422177", FALCON)), subtype="html")
    raw = f"Date: {(sent + timedelta(hours=hours)):%a, %d %b %Y %H:%M:%S} {zone}\r\n".encode() + msg.as_bytes()
    settings = app.state.settings
    envelope = SimpleNamespace(original_content=raw, content=None, mail_from="x@y.z", rcpt_tos=[f"{inbox.token}@{settings.forwarding_email_domain}"])
    assert asyncio.run(ForwardedReceiptHandler(app.state.session_factory, settings, app.state.mail_queue).handle_DATA(None, None, envelope)).startswith("250")
    with app.state.session_factory() as db:
        assert db.scalar(select(Auction.seen_at)).replace(tzinfo=timezone.utc) == sent


@pytest.mark.parametrize("date", ["Fri, 31 Dec 9999 23:59:59 -0700", "rubbish", "Mon, 21 Dec 2026 10:16:12 GMT-99:99", "Mon, 01 Jan 0001 00:00:00 +0100", ""])
def test_an_odd_date_is_no_reason_to_refuse_an_email(date):
    from email import message_from_bytes, policy

    from app.services.inbound_mail import message_date

    at = message_date(message_from_bytes(f"Date: {date}\r\n\r\nx".encode(), policy=policy.default))
    assert at is None or at.tzinfo is timezone.utc


def test_an_alert_of_unknown_age_never_replaces_a_newer_bid(app, client):
    now, factory = datetime.now(timezone.utc), app.state.session_factory
    with factory() as db:
        db.add(Auction(user_id=1, item_number="407286422177", title=FALCON, price_gbp=455.0, bids=14, kind="auction", first_seen_at=now, seen_at=now))
        db.commit()
    text = f"From: eBay <ebay@ebay.co.uk>\n1 new: lego<https://www.ebay.co.uk/sch/i.html?_nkw=lego&_svsrch=1>\n{FALCON}<https://www.ebay.co.uk/itm/407286422177>\n£41.00\n+ £4.50 postage\nLEGO 10294 Titanic<https://www.ebay.co.uk/itm/507286422177>\n£60.00"
    assert auction_mail.take(factory, 1, sender="Me <me@example.com>", subject="Fwd: lego: 2 new matches", body=text, message_id="<h2>", received=now) == 1
    with factory() as db:
        old, new = db.scalars(select(Auction).order_by(Auction.id)).all()
        assert (old.price_gbp, old.bids, old.postage_gbp) == (455, 14, 4.5) and new.price_gbp == 60
        assert now - new.seen_at.replace(tzinfo=timezone.utc) >= timedelta(minutes=59)  # not as fresh as the forwarding


def test_a_new_price_without_a_count_forgets_the_old_count(hunt):
    _seen(hunt)
    with hunt.factory() as db:
        auction_mail.store(db, 1, [auction_mail.Listing("123456789012", title=FALCON)], source="email", search="", seen_at=NOW + timedelta(hours=2))
        db.commit()
    assert _all(hunt, "price_gbp", "bids", "seen_at")[0][:2] == (250, 1) and _all(hunt, "seen_at")[0][0].hour == NOW.hour  # the bid is no fresher for it


@pytest.mark.parametrize("text, price, postage", [
    ("£310.00 Postage: £4.50", 310, 4.5), ("£310.00 | + £4.50 postage", 310, 4.5), ("£310.00 | £4.50 postage", 310, 4.5), ("£310.00 Postage £4.50", 310, 4.5), ("£310.00 | Free postage", 310, 0),
    ("£310.00 | Free delivery | Free returns", 310, 0), ("£310.00 | Postage not specified", 310, None), ("£310.00 Postage not specified", None, None), ("£310.00 | Delivery free returns", 310, None)])
def test_the_price_and_the_postage_are_not_mixed_up(text, price, postage):
    one = auction_mail._facts(text, NOW, False)
    assert (one.price_gbp, one.postage_gbp) == (price, postage)


@pytest.mark.parametrize("heading", ["Explore similar items", "Similar sponsored items", "More from this seller", "More to consider", "Related items", "Other items you may like", "Just for you", "Picked for you", "Items for you", "Sponsored"])
def test_ebays_own_suggestions_are_not_matches(heading):
    page = _mail(_item("407286422177", FALCON), also=_item("298660170872", "LEGO 10294 Titanic")).replace("You might also like", heading)
    assert [x.number for x in auction_mail.read_alert("lego", page, NOW).listings] == ["407286422177"]


def test_the_search_is_read_from_a_wrapped_link_too():
    wrapped = "https://eur03.safelinks.protection.outlook.com/?url=https%3A%2F%2Fwww.ebay.co.uk%2Fsch%2Fi.html%3F_nkw%3Dlego%2B75192%26LH_Auction%3D1%26LH_ItemCondition%3D1000%26_svsrch%3D1&data=05"
    assert auction_mail.search_filters(wrapped)["_nkw"] == ["lego 75192"] and auction_mail.search_filters("https://evil.example/sch/?_nkw=x") == {} == auction_mail.search_filters("")
    text = f"From: eBay <ebay@ebay.co.uk>\n1 new<{wrapped}>\n{FALCON}<https://eur03.safelinks.protection.outlook.com/?url=https%3A%2F%2Fwww.ebay.co.uk%2Fitm%2F407286422177&data=05>\n£41.00"
    assert auction_mail.is_alert("Me <me@example.com>", "Fwd: my lego", text)
    (one,) = auction_mail.read_alert("Fwd: my lego", text, NOW).listings
    assert (one.kind, one.condition) == ("auction", "Brand New")


def test_an_address_in_a_text_email_is_not_html():
    text = f"From: eBay <p.smith@ebay.co.uk>\n{FALCON}<https://www.ebay.co.uk/itm/407286422177>\n£41.00"
    assert [x.price_gbp for x in auction_mail.read_alert("lego: 1 new match", text, NOW).listings] == [41]


@pytest.mark.parametrize("body", [
    "\n" * 60_000, "From:" * 60_000, "From: " + "a" * 200_000, "https://ebay.uk/sch/" * 25_000, "https://www.ebay.co.uk/sch/" + "a" * 400_000, "!" * 40_000 + "a", " " * 200_000 + "x", "<a href='" + "https://ebay.uk/sch/" * 20_000 + "'>x</a>",
    "<" * 200_000, "<a " * 100_000, "<p>" + "!" * 300_000 + "</p>", "[" * 100_000, "£1 " * 100_000, "&lt;" * 100_000, "%25" * 150_000, "- " * 200_000, "@a.a.a.a." * 60_000, "end 1 jan " * 50_000, "Date: " + "1 " * 100_000, "".join(f"<p>a{i}" for i in range(60_000)), "<th>" * 100_000, "</td> <td" * 60_000, "[Image of " * 50_000])
def test_a_hostile_email_is_read_at_once(body):
    import time

    item = "\nhttps://www.ebay.co.uk/itm/407286422177 _svsrch=1\n"
    started = time.process_time()
    for page in (body, f"From: eBay <ebay@ebay.com>{item}{body}", f"<html><body><p>From: eBay &lt;ebay@ebay.com&gt;</p><a href='https://www.ebay.co.uk/itm/407286422177'>{body}</a></body></html>"):
        auction_mail.is_alert("x@example.com", "lego: 2 new matches", page)
        auction_mail.is_alert(EBAY, "lego: 2 new matches", page)
        auction_mail.sent_time(page)
        auction_mail.read_alert("lego: 2 new matches", page, NOW)
    assert time.process_time() - started < 4


def test_a_full_list_takes_no_more_but_is_not_filled_by_what_is_of_no_use(app, client, monkeypatch):
    monkeypatch.setattr(auction_mail, "MOST_KEPT", 3)
    monkeypatch.setattr(auction_mail, "MOST_ROWS", 7)
    now, factory = datetime.now(timezone.utc), app.state.session_factory
    with factory() as db:
        for i, kw in enumerate((dict(left_out="x"), dict(dismissed=True), dict(left_out="x"), {}, {})):
            db.add(Auction(user_id=1, item_number=str(400000000000 + i), title="LEGO", price_gbp=1.0, first_seen_at=now, seen_at=now - timedelta(hours=1), **kw))
        db.commit()
        rows = [auction_mail.Listing(str(n), title="LEGO", price_gbp=9.0) for n in (900000000001, 900000000002, 400000000004)]
        assert auction_mail.store(db, 1, rows, source="email", search="", seen_at=now) == 1
        db.commit()
        assert db.scalar(select(Auction.price_gbp).where(Auction.item_number == "400000000004")) == 9  # one we have is still brought up to date


# ---- the Apify cap ---------------------------------------------------------------------------------------------------------------
class Tool:
    """Stands in for the Apify tool: answers each run with ``rows`` and remembers what was asked."""

    def __init__(self, rows=(), status=201):
        self.rows, self.status, self.asked = list(rows), status, []

    def __call__(self, request):
        self.asked.append((request, json.loads(request.content)))
        if isinstance(self.rows, Exception):
            raise self.rows
        body = self.asked[-1][1]
        rows = self.rows(body) if callable(self.rows) else self.rows
        return httpx.Response(self.status, json=rows)


def _row(number="123456789012", **kw):
    return {"itemId": number, "title": f"{FALCON} New Sealed", "price": 300.0, "currentBid": 300.0, "currency": "GBP", "conditionId": "1000", "condition": "Brand New", "listingType": "auction", "bidCount": 1,
            "shippingCost": 0, "itemLocation": "Leeds, United Kingdom", "sellerUsername": "toys_uk", "sellerFeedbackScore": 1234, "sellerFeedbackPercentage": 99.8, "listingEndsAt": "2026-12-22T17:00:00.000Z", **kw}


@pytest.fixture()
def poll(test_settings):
    settings = test_settings.model_copy(update={"apify_token": "tok-123", "apify_auctions_enabled": True})
    tool, clock, limits = Tool(), SimpleNamespace(now=NOW), [20, 2]
    client = httpx.AsyncClient(transport=httpx.MockTransport(tool))
    sold = ApifySold(settings, client, now=lambda: clock.now)
    return SimpleNamespace(it=ApifyAuctions(settings, sold, lambda: tuple(limits), client, now=lambda: clock.now), sold=sold, tool=tool, clock=clock, limits=limits, settings=settings)


def _targets(n):
    return [Target(query=f"lego {75000 + i}", most=300.4, title=f"LEGO {75000 + i}", items=(i,)) for i in range(1, n + 1)]


def test_it_is_off_until_switched_on_and_without_a_token(poll):
    poll.settings.apify_auctions_enabled = False
    assert poll.it.room() == 0 and not poll.it.due() and asyncio.run(poll.it.check(_targets(2), [])) == ([], [], [])
    poll.settings.apify_auctions_enabled, poll.settings.apify_token = True, ""
    assert not poll.it.enabled and asyncio.run(poll.it.look_at(["123456789012"])) is None and poll.tool.asked == []


def test_what_is_asked_and_that_the_token_is_not_in_the_address(poll):
    poll.tool.rows = [_row()]
    found, looked, _ = asyncio.run(poll.it.check(_targets(1), []))
    request, body = poll.tool.asked[0]
    assert "tok-123" not in str(request.url) and request.headers["authorization"] == "Bearer tok-123" and request.url.params["maxTotalChargeUsd"] == "0.05"
    assert body["ebaySite"] == "ebay.co.uk" and body["buyingFormat"] == "auction" and body["itemCondition"] == "new" and body["locatedIn"] == "GB" and body["endingWithinHours"] == 24
    assert body["keywords"] == ["lego 75001"] and body["maxPrice"] == 300 and body["maxItems"] == 5 and body["proxyConfiguration"] == {"useApifyProxy": False}
    one, target = found[0]
    assert (one.number, one.price_gbp, one.bids, one.postage_gbp, one.kind, one.condition, one.seller_score) == ("123456789012", 300, 1, 0, "auction", "Brand New", 1234)
    assert one.ends_at == datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc) and target.items == (1,) and looked == [1]


def test_twenty_a_day_is_never_passed_however_often_it_is_asked(poll):
    poll.tool.rows = lambda body: [_row(str(100000000000 + i)) for i in range(body["maxItems"])]
    for hour in range(24):
        poll.clock.now = NOW.replace(hour=hour)
        for _ in range(3):
            asyncio.run(poll.it.check(_targets(14), [str(500000000000 + i) for i in range(20)]))
            asyncio.run(poll.it.look_at(["123456789012"]))
    assert sum(b["maxItems"] for _, b in poll.tool.asked) == 20
    use = poll.sold.auction_use()
    assert (use["today"], use["month"]) == (20, 20) and poll.sold.allowance()["month_used"] == 20 and poll.it.room(last_look=True) == 0
    poll.clock.now = NOW + timedelta(days=1)
    assert poll.sold.auction_use()["today"] == 0 and poll.sold.auction_use()["month"] == 20 and poll.it.room() == 16


def test_a_fifth_is_kept_for_the_last_look_before_an_alert(poll):
    poll.sold.take_for_auctions(16)
    assert poll.it.room() == 0 and poll.it.room(last_look=True) == 4
    poll.tool.rows = [_row()]
    assert len(asyncio.run(poll.it.look_at(["123456789012"]))) == 1 and poll.tool.asked[0][1]["itemUrls"] == ["123456789012"]
    assert poll.it.room(last_look=True) == 3


def test_the_months_allowance_is_shared_and_hard(poll):
    poll.sold.path.write_text(json.dumps({"month": "2026-12", "results": 1198, "day": "2026-12-22", "today": 0, "before_today": 1170}))
    assert poll.it.room() == 2  # of 1,200, whoever used the rest
    poll.sold.path.write_text(json.dumps({"month": "2026-12", "results": 1200, "day": "2026-12-22", "today": 3, "before_today": 1197}))
    assert poll.it.room(last_look=True) == 0 and asyncio.run(poll.it.check(_targets(3), ["123456789012"]))[0] == [] and poll.tool.asked == []
    # and what auctions take is gone for the sold-price checks
    poll.sold.path.write_text(json.dumps({"month": "2026-12", "results": 1190, "day": "2026-12-22", "today": 0, "before_today": 1190}))
    assert poll.sold.take_for_auctions(10) and not poll.sold.allowance()["can_spend"]


def test_the_count_stays_when_nobody_answers_and_goes_back_when_refused(poll):
    poll.tool.rows = httpx.ReadTimeout("slow")
    assert asyncio.run(poll.it.check(_targets(3), []))[1] == [1] and poll.sold.auction_use()["today"] == 5  # it may have run; the others come first next time
    poll.tool.rows, poll.tool.status = {"error": "no"}, 402
    asyncio.run(poll.it.check(_targets(3), []))
    assert poll.sold.auction_use()["today"] == 5 and "402" in poll.it.last_problem
    poll.tool.status = 500
    asyncio.run(poll.it.check(_targets(3), []))
    assert poll.sold.auction_use()["today"] == 10


@pytest.mark.parametrize("status, stays", [(400, True), (408, True), (401, False), (402, False), (404, False), (429, False)])
def test_only_what_never_ran_is_given_back(poll, status, stays):
    poll.tool.rows, poll.tool.status = {"error": {"type": "run-failed"}}, status  # a run that ran and failed answers 400, and may have been charged
    asyncio.run(poll.it.check(_targets(3), []))
    assert poll.sold.auction_use()["today"] == (5 if stays else 0) and len(poll.tool.asked) == 1


def test_a_count_that_could_not_be_written_once_does_not_stop_it_for_good(poll, monkeypatch):
    save = ApifySold._save
    monkeypatch.setattr(ApifySold, "_save", lambda self, data: None)
    asyncio.run(poll.it.check(_targets(3), []))
    monkeypatch.setattr(ApifySold, "_save", save)
    asyncio.run(poll.it.check(_targets(3), []))
    assert len(poll.tool.asked) == 3 and poll.it.last_problem == ""


def test_runs_that_find_nothing_cost_nothing_but_are_not_endless(poll):
    """Two checks of fourteen empty searches used up all thirty runs of the day, and the evening's alerts went out on the morning's bids."""
    runs = []
    for hour in (7, 17, 19):
        poll.clock.now = NOW.replace(hour=hour)
        asyncio.run(poll.it.check(_targets(14), []))
        runs.append(len(poll.tool.asked))
    assert runs == [11, 22, 22] and poll.sold.auction_use()["today"] == 0 and poll.it.room() == 0 and poll.it.room(last_look=True) == 20
    for _ in range(12):
        asyncio.run(poll.it.look_at(["123456789012"]))
    assert len(poll.tool.asked) == 30


@pytest.mark.parametrize("status", [400, 408, "timeout"])
def test_a_product_that_always_fails_does_not_keep_the_others_waiting(hunt, status):
    hunt.settings.apify_auctions_enabled = True
    for i in range(6):
        _deal(hunt, f"d{i}", f"LEGO Icons 1030{i} Set number {i}", 400, 380)
        _watch(hunt, f"1030{i}", kind="sku", note=f"LEGO Icons 1030{i} Set number {i}", product_key=f"lego:1030{i}")

    def answer(request):
        body = json.loads(request.content)
        asked.append(body["keywords"][0])
        if body["keywords"] == ["lego 10300"]:
            if status == "timeout":
                raise httpx.ReadTimeout("slow")
            return httpx.Response(status, json={"error": "failed"})
        return httpx.Response(201, json=[])

    asked = []
    hunt.it.poll._client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    for day in range(4):
        for hour in (7, 17):
            hunt.clock.now = (NOW + timedelta(days=day)).replace(hour=hour)
            asyncio.run(hunt.it.tick())
    assert all(asked.count(f"lego 1030{i}") >= 4 for i in range(6)), asked


def test_an_emailed_auction_is_asked_about_once_more_after_a_failure_and_then_given_up(poll):
    poll.tool.rows = httpx.ReadTimeout("slow")
    numbers = ["223456789012", "323456789012"]
    assert asyncio.run(poll.it.check([], numbers))[2] == [] and asyncio.run(poll.it.check([], numbers))[2] == numbers
    poll.tool.rows, poll.tool.status = {"error": "no"}, 402  # it never ran
    assert asyncio.run(poll.it.check([], ["423456789012"]))[2] == asyncio.run(poll.it.check([], ["423456789012"]))[2] == []


def test_a_count_that_cannot_be_kept_stops_everything(poll, monkeypatch):
    monkeypatch.setattr(ApifySold, "_save", lambda self, data: None)  # a full disk
    asyncio.run(poll.it.check(_targets(3), []))
    assert poll.tool.asked == [] and "written down" in poll.it.last_problem


def test_a_tool_that_sends_more_than_asked_uses_up_the_day(poll):
    poll.tool.rows = [_row(str(100000000000 + i)) for i in range(50)]
    asyncio.run(poll.it.check(_targets(14), []))
    assert len(poll.tool.asked) == 1 and poll.sold.auction_use()["today"] == 50


def test_each_check_of_the_day_runs_once_also_after_a_restart(poll):
    london = [(5, False), (7, True), (12, False), (17, True), (22, False)]
    for hour, due in london:
        poll.clock.now = NOW.replace(hour=hour)
        assert poll.it.due() is due, hour
        if due:
            asyncio.run(poll.it.check([], []))
            again = ApifyAuctions(poll.settings, ApifySold(poll.settings, now=lambda: poll.clock.now), lambda: (20, 2), now=lambda: poll.clock.now)
            assert not again.due()
    poll.limits[:] = [999, 99]
    assert (poll.it.per_day, poll.it.checks) == (40, 4)  # what Settings lets through is not trusted either


@pytest.mark.parametrize("row", [_row(currency="USD"), _row(itemLocation="Shenzhen, China"), _row("abc"), {}])
def test_rows_from_elsewhere_are_dropped(poll, row):
    assert poll.it.listing(row) is None


def test_its_answer_without_details_still_gives_an_end(poll):
    one = poll.it.listing(_row(listingEndsAt=None, currentBid=None, timeLeftSeconds=3600, shippingCost=None, conditionId="1500", condition="New (other)", listingType="auctionWithBIN"))
    assert one.ends_at == NOW + timedelta(hours=1) and one.postage_gbp is None and one.price_gbp == 300 and one.condition == "New (other)" and one.kind == "auction"


# ---- how good it is ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("when, says", [
    ((12, 22, 0, 0), "Ends overnight"), ((12, 26, 6, 59), "Ends overnight"), ((12, 22, 7, 0), ""), ((12, 22, 8, 59), ""), ((12, 22, 9, 0), "Ends in working hours"), ((12, 22, 15, 59), "Ends in working hours"),
    ((12, 22, 16, 0), ""), ((12, 26, 12, 0), ""), ((12, 27, 12, 0), ""), ((12, 22, 20, 0), ""),
    ((7, 1, 23, 30), "Ends overnight"), ((7, 1, 8, 30), "Ends in working hours"), ((7, 1, 15, 30), "")])  # UTC: British Summer Time is an hour ahead
def test_off_peak(when, says):
    assert off_peak(datetime(2026, *when, tzinfo=timezone.utc)) == says and off_peak(None) == ""


def _auction(**kw):
    return Auction(**{**dict(user_id=1, item_number="123456789012", title="LEGO 75192 New Sealed", title_cut=False, condition="Brand New", kind="auction", price_gbp=40.0, postage_gbp=0.0, bids=1, seller_score=500,
                             seller_pct=99.5, ends_at=NOW + timedelta(hours=3), seen_at=NOW, first_seen_at=NOW, product="Small sealed thing", category="", market_gbp=110.0, low_gbp=100.0, sales=8, priced_on=NOW), **kw})


def test_a_sleeper_ends_soon_with_few_bids_well_under_the_safe_bid(rt):
    look = look_at(_auction(), rt, NOW)
    assert look.sleeper and look.safe_bid == 68.4 and look.signals == ["Ends soon, few bids"] and look.flags == [] and look.under_pct == 42
    assert (look.total, look.profit, look.profit_safe) == (40.0, 54.5, 45.5)
    for kw in (dict(bids=4), dict(bids=None), dict(price_gbp=60.0), dict(ends_at=NOW + timedelta(hours=7)), dict(seller_score=3), dict(seller_pct=91.0), dict(condition="", title="LEGO 75192"), dict(kind="")):
        other = look_at(_auction(**kw), rt, NOW)
        assert not other.sleeper and other.score < look.score or kw == dict(bids=None) and not other.sleeper, kw
    assert look_at(_auction(ends_at=NOW + timedelta(hours=2)), rt, NOW).score > look.score  # 15:00 on a working day


def test_a_price_far_too_low_near_the_end_is_said_whatever_the_title(rt):
    """No list of words for parts is complete. £9 for a £100 thing with an hour to go is a part, an empty box or a rare chance."""
    look = look_at(_auction(price_gbp=9.0, ends_at=NOW + timedelta(hours=1)), rt, NOW)
    assert look.very_cheap and "look at the photos" in look.flags[-1] and look.sleeper and not look.doubtful
    assert look_at(_auction(price_gbp=9.0, ends_at=NOW + timedelta(hours=1), product=FALCON, title="LEGO 75192 Falcon Porg New"), rt, NOW).doubtful  # with a word nobody can explain: no alert
    for kw in (dict(ends_at=NOW + timedelta(hours=20)), dict(ends_at=None), dict(price_gbp=25.0)):  # every auction is cheap when it starts
        assert not look_at(_auction(**{"price_gbp": 9.0, "ends_at": NOW + timedelta(hours=1), **kw}), rt, NOW).very_cheap
    assert look_at(_auction(price_gbp=3.0, market_gbp=None, low_gbp=None), rt, NOW, own_target=150.0).very_cheap


def test_postage_not_said_is_guessed_and_marked(rt):
    look = look_at(_auction(postage_gbp=None), rt, NOW)
    assert look.postage_guessed and look.postage == 4.5 and look.safe_bid == 63.9 and look.total == 44.5


# ---- the whole thing -----------------------------------------------------------------------------------------------------------------
@pytest.fixture()
def hunt(app, client, poll, rt):
    told, sends = [], SimpleNamespace(ok=True)

    async def alert(user_id, title, body, urgent, number=0):
        told.append(SimpleNamespace(user=user_id, title=title, body=body, urgent=urgent, number=number))
        return sends.ok

    factory = app.state.session_factory
    clock = poll.clock
    hunter = AuctionHunter(poll.settings, factory, PriceBook(factory, now=lambda: clock.now), poll.it, runtime_for=lambda db, uid: get_or_create_runtime_settings(db, poll.settings, uid),
                           admins=lambda db: list(db.scalars(select(User.id).where(User.is_admin.is_(True)).order_by(User.id))), alert=alert, now=lambda: clock.now)
    poll.settings.apify_auctions_enabled = False
    return SimpleNamespace(it=hunter, told=told, sends=sends, clock=clock, factory=factory, poll=poll, tool=poll.tool, settings=poll.settings)


def _deal(hunt, deal_id="d1", title=FALCON, market=600.0, low=560.0, when=NOW - timedelta(days=2), **kw):
    with hunt.factory() as db:
        db.add(Deal(id=deal_id, title=title, buy_price_gbp=300, avg_sold_price_gbp=low, fee_amount_gbp=0, shipping_gbp=4.5, net_profit_gbp=20, net_roi_pct=30, qualified=True,
                    value_low_gbp=low, value_market_gbp=market, value_high_gbp=market + 40, price_confidence="high", **{"price_basis": "verified", "comps_used": 8, "ingested_at": when, "sold_30d_count": 12, **kw}))
        db.commit()


def _seen(hunt, number="123456789012", title=f"{FALCON} New Sealed", **kw):
    with hunt.factory() as db:
        db.add(Auction(**{**dict(user_id=1, item_number=number, title=title, condition="Brand New", kind="auction", price_gbp=250.0, postage_gbp=5.0, bids=1, seller_score=900, seller_pct=99.9,
                                 ends_at=hunt.clock.now + timedelta(hours=10), first_seen_at=hunt.clock.now, seen_at=hunt.clock.now), **kw}))
        db.commit()


def _all(hunt, *what):
    with hunt.factory() as db:
        return [tuple(getattr(a, w) for w in what) for a in db.scalars(select(Auction).order_by(Auction.id))]


def test_an_auction_gets_the_stored_price_and_makes_no_search(hunt, app, monkeypatch):
    async def no_search(*a, **k):
        raise AssertionError("auctions must never spend a CompsAPI search")

    for name in ("fetch", "sold_comps"):
        monkeypatch.setattr(f"app.services.compsapi.CompsApi.{name}", no_search)
    monkeypatch.setattr("app.services.ebay_uk.fetch_ebay_uk_sold_comps_checked", no_search)
    _deal(hunt)
    _seen(hunt)
    _seen(hunt, "223456789012", "LED Light Kit for LEGO 75192")
    _seen(hunt, "323456789012", "LEGO 10294 Titanic New Sealed")
    asyncio.run(hunt.it.tick())
    assert _all(hunt, "market_gbp", "low_gbp", "left_out") == [(600, 560, ""), (None, None, "an accessory or a part, not the item"), (None, None, "no eBay sold price on file yet")]
    _deal(hunt, "d2", "LEGO Icons 10294 Titanic", 640, 610)
    hunt.clock.now += timedelta(hours=7)  # its first price: looked at again by itself
    asyncio.run(hunt.it.tick())
    assert _all(hunt, "market_gbp")[2] == (640,)


@pytest.mark.parametrize("kw", [dict(price_basis="ai_estimate"), dict(price_basis="ask_estimate"), dict(status="passed"), dict(when=NOW - timedelta(days=90)), dict(bundle_items_json='[{"a": 1}]')])
def test_only_a_real_recent_sold_price_counts(hunt, kw):
    _deal(hunt, **kw)
    assert hunt.it.book.price_of(1, f"{FALCON} New") is None


def test_another_users_private_deal_is_not_used_and_the_newest_good_price_is(hunt, app):
    register_user(app, "two@example.com")
    _deal(hunt, "mine", market=500, low=450, owner_user_id=2)
    assert hunt.it.book.price_of(1, f"{FALCON} New") is None and hunt.it.book.price_of(2, f"{FALCON} New").market == 500
    _deal(hunt, "old", market=610, low=590, when=NOW - timedelta(days=9))
    _deal(hunt, "thin", market=900, low=900, when=NOW - timedelta(days=1), comps_used=1)
    hunt.it.book.forget()
    assert hunt.it.book.price_of(1, f"{FALCON} New").market == 610  # eight sales nine days ago tell more than one yesterday


def test_a_copied_price_is_no_new_price(hunt):
    _deal(hunt, "real", market=410, low=390, when=NOW - timedelta(days=12))
    _deal(hunt, "copy", market=600, low=560, when=NOW, model_used="Saved price from 1 Nov (no new lookup)")
    assert hunt.it.book.price_of(1, f"{FALCON} New").market == 410


def test_every_title_of_a_product_is_tried_and_not_only_the_newest(hunt):
    _deal(hunt, "silver", "Sony WH-1000XM5 Wireless Headphones Silver", 215, 210, when=NOW - timedelta(days=3))
    _deal(hunt, "black", XM5, 235, 225, when=NOW - timedelta(days=1))
    _deal(hunt, "plain", "LEGO 10318 Set", 150, 140, when=NOW - timedelta(days=3))
    _deal(hunt, "stand", "LEGO Icons 10318 Concorde with Stand", 160, 150, when=NOW - timedelta(days=1))
    price = lambda title: getattr(hunt.it.book.price_of(1, title), "market", None)  # noqa: E731
    assert price("Sony WH-1000XM5 Wireless Headphones Silver New Sealed") == 215 and price("Sony WH-1000XM5 Wireless Headphones Black New") == 235 and price("LEGO 10318 New Sealed")
    # the title that is no more than a number lets nothing in that the one with the name keeps out, and the name is what is shown
    _deal(hunt, "number", "LEGO 75192", 600, 560, when=NOW)
    _deal(hunt, "name", FALCON, 610, 570, when=NOW - timedelta(days=2))
    hunt.it.book.forget()
    assert price("LEGO 75192 Porg New") is None and hunt.it.book.price_of(1, "LEGO 75192 Millennium Falcon New").title == FALCON


def test_two_versions_under_one_key_are_two_prices(hunt):
    """"ROG Ally" and "ROG Ally X" have one key: Quick Hunt gave the first the max bid of the second, £200 too much."""
    for i, (title, market) in enumerate((("ASUS ROG Xbox Ally", 430), ("ASUS ROG Xbox Ally X", 740))):
        _deal(hunt, f"d{i}", title, market, market - 20, when=NOW - timedelta(days=5 - i))
        _watch(hunt, title, kind="product", note=title, product_key="name:ally asu rog xbox")
    with hunt.factory() as db:
        both = db.scalars(select(WatchItem).order_by(WatchItem.id)).all()
        assert [hunt.it.book.price_of_entry(1, w)[0].market for w in both] == [430, 740]
    assert hunt.it.book.price_of(1, "ASUS ROG Xbox Ally Handheld New Sealed").market == 430 and hunt.it.book.price_of(1, "ASUS ROG Xbox Ally X Handheld New Sealed").market == 740


@pytest.mark.parametrize("ours, theirs", [
    ("Creed Aventus Eau de Parfum 100ml", "Creed Aventus Eau de Parfum New Sealed"), ("Creed Aventus Eau de Parfum 100ml", "Creed Aventus EDP 50ml New Sealed"), ("Creed Aventus Eau de Parfum 100ml", "Creed Aventus EDP 100ml Tester New"),
    ("Dior Sauvage Eau de Parfum 100ml", "Dior Sauvage EDT 100ml New Sealed"), ("Apple iPad Air with M3 chip 128GB", "Apple iPad Air with M3 chip 256GB New Sealed"), ("Apple iPad Air with M3 chip 128GB", "Apple iPad Air with M3 chip New Sealed"),
    ("Fourth Wing by Rebecca Yarros Signed Special Edition", "Fourth Wing Rebecca Yarros Hardback New"), ("Elden Ring Nightreign PS5", "Elden Ring Nightreign PS5 Digital Code New"), ("Dyson Supersonic Nural Hair Dryer", "Dyson Supersonic Hair Dryer New Sealed"),
    ("Taylor Swift The Life of a Showgirl Signed Vinyl", "Taylor Swift The Life of a Showgirl Vinyl New Sealed"), ("Jellycat Bashful Bunny Beige Really Big", "Jellycat Bashful Beige Bunny Medium New"),
    ("Pop Mart Labubu The Monsters Big Into Energy Series Whole Set", "Pop Mart Labubu The Monsters Big Into Energy Series Whole Set 2 pcs New")])
def test_an_auction_of_another_edition_or_size_has_no_max_bid(ours, theirs):
    """The rules of the resell lanes (services/edition_guard.py) hold for auctions too, also when the auction leaves the size out."""
    assert not same_product(ours, theirs, "Brand New")


def _comps(*sales):
    return [SoldComp(title=title, price_gbp=price, url=f"https://www.ebay.co.uk/itm/12345678{i:04d}", condition="Brand New") for i, (title, price) in enumerate(sales)]


@pytest.mark.parametrize("ours, theirs, says_it", [
    ("Harry Potter Complete Collection Box Set (Hardback)", "Harry Potter Complete Collection Box Set Brand New Sealed", "Harry Potter Complete Collection Hardback Box Set New"),
    ("Throne of Glass Box Set Sarah J Maas (Hardback)", "Throne of Glass Box Set Sarah J Maas Brand New Sealed", "Throne of Glass Hardback Box Set Sarah J Maas New"),
    ("Pop Mart Labubu Pin for Love Whole Set 28 pcs", "Pop Mart Labubu Pin for Love Whole Set New Sealed", "Pop Mart Labubu Pin for Love Whole Set 28 pcs New Sealed"),
    ("Pop Mart Skullpanda Winter Symphony Plush Whole Set", "Pop Mart Skullpanda Winter Symphony Whole Set New", "Pop Mart Skullpanda Winter Symphony Plush Whole Set New"),
    ("Jellycat Snow Dragon (66cm)", "Jellycat Snow Dragon Soft Toy BNWT", "Jellycat Snow Dragon Soft Toy 66cm BNWT"),
    ("Jellycat Storm Octopus (49cm)", "Jellycat Storm Octopus BNWT", "Jellycat Storm Octopus 49cm BNWT"),
    ("ASUS ROG Ally X", "ASUS ROG Ally X-Box Brand New Sealed", "ASUS ROG Ally X Brand New Sealed"), ("ASUS ROG Ally X", "ASUS ROG Ally x Xbox New Sealed", "ASUS ROG Ally-X New Sealed"),
    ("ASUS ROG Ally X", "ASUS ROG Ally Boxed New", "ASUS ROG Ally X Boxed New Sealed"), ("ASUS ROG Ally X", "ASUS ROG Ally X Box Sealed", "ASUS ROG Ally X - Boxed & Sealed New"),
    ("ASUS ROG Ally", "ASUS ROG Ally X Box Sealed", "ASUS ROG Ally Boxed New"),
    ("Black Library Eisenhorn The Omnibus Hardback", "Black Library Eisenhorn The Omnibus New", "Black Library Eisenhorn The Omnibus Hardback New"),
    ("Black Library Siege of Terra Saturnine Hardback", "Black Library Siege of Terra Saturnine New", "Black Library Siege of Terra Saturnine Hardback New"),
    ("Shark Stratos Cordless Stick Vacuum Cleaner", "Shark Stratos Vacuum Cleaner New", "Shark Stratos Cordless Stick Vacuum Cleaner New"),
    ("Shark Stratos Cordless Stick Vacuum Cleaner", "Shark Stratos Upright Vacuum Cleaner Brand New", "Shark Stratos Cordless Stick Vacuum Cleaner Brand New")])
def test_what_an_auction_leaves_open_is_not_taken_for_the_dearer_one(hunt, ours, theirs, says_it):
    """Only the hardback, the double set or the big one has a stored price, and the auction does not say that it is one."""
    _deal(hunt, title=ours)
    assert hunt.it.book.price_of(1, theirs) is None and hunt.it.book.price_of(1, says_it).title == ours


def test_an_entry_that_fits_two_bindings_gets_the_cheaper_price(hunt):
    _deal(hunt, "hard", "Harry Potter Complete Collection Box Set (Hardback)", 130, 117)
    _deal(hunt, "soft", "Harry Potter Complete Collection Box Set (Paperback)", 50, 45)
    _watch(hunt, "Harry Potter Complete Collection Box Set")
    with hunt.factory() as db:
        price, could_be = hunt.it.book.price_of_entry(1, db.scalars(select(WatchItem)).one())
    assert (price.market, could_be) == (50, 2)


def test_a_console_by_its_bare_name_has_a_price(hunt):
    _deal(hunt, title="Nintendo Switch 2", market=380, low=360)
    assert hunt.it.book.price_of(1, "Nintendo Switch 2 Brand New Sealed").market == 380
    assert not any(hunt.it.book.price_of(1, f"Nintendo Switch {words} New Sealed") for words in ("2 Game", "2 Mario Kart World", "2 Mario Kart World Bundle", "Console", "2 Pro Controller"))


def test_a_stored_price_from_sales_of_another_product_sets_no_bid(hunt):
    """The version before the edition guard priced the ROG Ally (£435) from sales of the Ally X (£745). That deal is still on file: "bid up to £506"."""
    title = "ASUS ROG Xbox Ally Handheld Console"
    _deal(hunt, "wrong", title, 745, 741, comps=_comps(("ASUS ROG Xbox Ally X Handheld Console New", 745), ("ASUS ROG Xbox Ally X New Sealed", 750), ("ASUS ROG Xbox Ally X Console New", 740)))
    _seen(hunt, title=f"{title} New Sealed", price_gbp=350.0, ends_at=hunt.clock.now + timedelta(hours=1))
    asyncio.run(hunt.it.tick())
    assert hunt.told == [] and hunt.it.book.price_of(1, f"{title} New Sealed") is None
    _deal(hunt, "right", title, 435, 430, when=NOW - timedelta(days=9), comps=_comps(("ASUS ROG Xbox Ally Handheld Console New", 435), ("ASUS ROG Xbox Ally New Sealed", 430)))
    hunt.it.book.forget()
    assert hunt.it.book.price_of(1, f"{title} New Sealed").market == 435, "an older price of the right one is used"


def test_what_a_post_said_in_a_field_belongs_to_the_name_of_its_price(hunt):
    """"Google Pixel 10 Pro", "Storage: 256GB": its price is no price of the 128GB one, and the watch entry the app has renamed finds it."""
    name, text = "Google Pixel 10 Pro Smartphone", "[Embed 1]\nTitle: Google Pixel 10 Pro Smartphone\nStorage: 256GB\nCurrent Price: £600"
    _deal(hunt, "d1", name, 705, 690, raw_text=text, comps=_comps(("Google Pixel 10 Pro 256GB Smartphone New", 700), ("Google Pixel 10 Pro Smartphone 256GB Sealed", 710)))
    price = hunt.it.book.price_of(1, "Google Pixel 10 Pro 256GB Smartphone New Sealed")
    assert price.market == 705 and "256GB" in price.title
    assert not hunt.it.book.price_of(1, "Google Pixel 10 Pro 128GB Smartphone New Sealed") and not hunt.it.book.price_of(1, "Google Pixel 10 Pro Smartphone New Sealed")
    _watch(hunt, f"{name} 256GB", kind="product", note=f"{name} 256GB", source="auto")
    with hunt.factory() as db:
        assert hunt.it.book.price_of_entry(1, db.scalars(select(WatchItem)).one())[0].market == 705
    # the 512GB ones made this price
    _deal(hunt, "d2", "Google Pixel 11 Pro Smartphone", 905, 890, raw_text=text.replace("10", "11"), comps=_comps(("Google Pixel 11 Pro 512GB Smartphone New", 900), ("Google Pixel 11 Pro 512GB Sealed", 910), ("Google Pixel 11 Pro 256GB New", 700)))
    hunt.it.book.forget()
    assert not any(hunt.it.book.price_of(1, f"Google Pixel 11 Pro {size}Smartphone New Sealed") for size in ("", "256GB ", "512GB "))


@pytest.mark.parametrize("ours, sold, right, wrong", [
    ("Shark FlexStyle Air Styler", "Shark FlexStyle HD440UK Air Styler New", "Shark FlexStyle Air Styler HD440UK New Sealed", "Shark FlexStyle Air Styler HD430UK New Sealed"),
    ("Jellycat Snow Dragon", "Jellycat Snow Dragon 66cm BNWT", "Jellycat Snow Dragon 66cm New with Tags", "Jellycat Snow Dragon 23cm New with Tags")])
def test_the_sales_behind_a_price_say_which_one_it_is_of(hunt, ours, sold, right, wrong):
    _deal(hunt, title=ours, comps=_comps((sold, 600), (f"{sold} Sealed", 590)))
    assert hunt.it.book.price_of(1, right) and hunt.it.book.price_of(1, wrong) is None


def _toy(hunt, deal_id="d1", name="Jellycat Amuseable Birthday Cake", field="", market=60, **over):
    """A Jellycat whose sellers leave the size out, as most do."""
    text = f"[Embed 1]\nTitle: {name}\nSize: {field}\nCurrent Price: £30" if field else ""
    _deal(hunt, deal_id, name, market, market - 5, raw_text=text, comps=over.pop("comps", _comps((f"{name} BNWT", market), (f"{name} New with Tags", market - 2), (f"{name} Soft Toy New", market + 2))), **over)
    hunt.it.book.forget()
    return lambda title: getattr(hunt.it.book.price_of(1, title), "market", None)


def test_a_dragon_that_does_not_say_how_big_it_is_does_not_get_the_big_ones_price(hunt):
    name = "Jellycat Snow Dragon"
    price = _toy(hunt, name=name, market=600, comps=_comps((f"{name} 66cm BNWT", 600), (f"{name} 66cm BNWT Sealed", 590), (f"{name} BNWT", 610)))
    assert price(f"{name} Soft Toy BNWT") is None and price(f"{name} 66cm Soft Toy BNWT") == 600 and price(f"{name} 23cm BNWT") is None
    # the small one's price is never too high for one that names no size
    price = _toy(hunt, name="Jellycat Sun Dragon", market=25, deal_id="d2", comps=_comps(("Jellycat Sun Dragon 18cm BNWT", 25), ("Jellycat Sun Dragon 18cm New", 26)))
    assert price("Jellycat Sun Dragon BNWT") == 25


def test_a_size_in_a_field_that_no_seller_repeats_keeps_the_price(hunt):
    """It is a price of that size: for an auction that says it, and for the entry of the post. One that says nothing may be a smaller one."""
    name = "Jellycat Amuseable Birthday Cake"
    price = _toy(hunt, field="24cm")
    assert price(f"{name} 24cm BNWT New") == 60 and price(f"{name} 40cm BNWT New") is None and price(f"{name} BNWT New") is None
    _watch(hunt, name, kind="product", note=name, product_key=product_key(name))
    entry = lambda: hunt.factory().scalars(select(WatchItem)).one()  # noqa: E731
    found = hunt.it.book.price_of_entry(1, entry())
    assert (found[0].market, found[0].cm, found[1]) == (60, "24cm", 1)
    # one seller who does name it agrees, and one who names another does not
    price = _toy(hunt, field="24cm", deal_id="d2", market=61, when=NOW, comps=_comps((f"{name} BNWT", 61), (f"{name} 24cm New", 62), (f"{name} New with Tags", 60)))
    assert price(f"{name} 24cm BNWT New") == 61
    price = _toy(hunt, field="24cm", deal_id="d3", market=120, when=NOW + timedelta(minutes=1), comps=_comps((f"{name} BNWT", 61), (f"{name} 40cm New", 120), (f"{name} 40cm BNWT", 121)))
    assert price(f"{name} 24cm BNWT New") == 61, "the 40cm ones made that price"
    # two sizes on file: each auction gets its own, and the entry the cheaper one
    price = _toy(hunt, field="40cm", deal_id="d4", market=121, when=NOW + timedelta(minutes=2))
    assert price(f"{name} BNWT New") is None and price(f"{name} 40cm BNWT New") == 121 and price(f"{name} 24cm BNWT New") == 61
    found = hunt.it.book.price_of_entry(1, entry())
    assert (found[0].market, found[1]) == (61, 2), "the cheaper size, as for any entry that could be several"


def test_a_small_ones_price_is_never_too_high(hunt):
    name = "Jellycat Amuseable Birthday Cake"
    price = _toy(hunt, field="18cm", market=25, when=NOW - timedelta(days=1))
    assert price(f"{name} BNWT New") == price(f"{name} 18cm New") == 25
    price = _toy(hunt, "d2", market=60, when=NOW)  # and one of which nobody says a size
    assert price(f"{name} BNWT New") == price(f"{name} 18cm New") == 25


@pytest.mark.parametrize("name, words", [(name, words) for name in ("Jellycat Amuseable Birthday Cake", "Jellycat Snow Dragon", "Jellycat Storm Octopus", "Jellycat Bashful Beige Bunny", "Jellycat Fuddlewuddle Lion")
                                         for words in ("", " Soft Toy", " Plush", " - Selfridges")])
@pytest.mark.parametrize("small", [" (18cm)", " 18cm", ", Small", " Soft Toy, Small", "field", "sales"])
def test_a_big_ones_price_goes_to_no_auction_that_names_no_size(hunt, name, words, small):
    """Whatever the shops write behind the name, and whether or not we know that there is a small one."""
    _toy(hunt, "small", f"{name}{'' if small in ('field', 'sales') else small}", field="18cm" if small == "field" else "", market=25, when=NOW - timedelta(days=1),
         comps=_comps((f"{name} 18cm BNWT", 25), (f"{name} 18cm New with Tags", 24), (f"{name} 18cm Soft Toy New", 26)) if small == "sales" else [])
    price = _toy(hunt, "big", f"{name}{words}", field="40cm", market=121, when=NOW,
                 comps=_comps((f"{name} BNWT", 121), (f"{name} New with Tags", 119), (f"{name} Soft Toy New", 123)))
    for said in ("BNWT", "Soft Toy New", "New with Tags", "Plush BNWT", ""):
        assert price(f"{name} {said}") in (None, 25), said
    assert price(f"{name} 40cm BNWT") == 121


def test_a_soother_or_a_bathrobe_bear_is_no_size_of_the_toy(hunt):
    for i, (title, market) in enumerate((("Jellycat Bashful Beige Bunny Soother", 22), ("Jellycat Bashful Beige Bunny Medium", 28), ("Jellycat Bashful Beige Bunny Small", 18), ("Jellycat Bartholomew Bear Bathrobe", 35),
                                         ("Jellycat Bartholomew Bear Large", 60), ("Jellycat Bartholomew Bear Huge", 110))):
        price = _toy(hunt, f"d{i}", title, market=market, comps=[])
    assert price("Jellycat Bashful Beige Bunny Soother BNWT") == 22 and price("Jellycat Bartholomew Bear Bathrobe New with Tags") == 35
    entry = WatchItem(user_id=1, kind="product", term="Jellycat Bartholomew Bear Bathrobe", note="Jellycat Bartholomew Bear Bathrobe", product_key=product_key("Jellycat Bartholomew Bear Bathrobe"))
    found = hunt.it.book.price_of_entry(1, entry)
    assert (found[0].market, found[1]) == (35, 1)


def test_an_entry_typed_by_hand_gets_the_cheaper_size_or_is_told_which_one_it_is(hunt):
    name = "Jellycat Amuseable Birthday Cake"
    typed = lambda term: hunt.it.book.price_of_entry(1, WatchItem(user_id=1, kind="keyword", term=term, note="", product_key=""))  # noqa: E731
    _toy(hunt, "big", name, field="40cm", market=121, when=NOW)
    assert all((found[0].market, found[0].cm, found[1]) == (121, "40cm", 1) for found in map(typed, (name, "birthday cake", "jellycat cake")))
    _toy(hunt, "small", f"{name} (18cm)", market=25, when=NOW - timedelta(days=1), comps=[])
    assert all((found[0].market, found[1]) == (25, 2) for found in map(typed, (name, "birthday cake", "jellycat cake")))


def test_a_set_priced_from_figures_is_no_price_of_a_plush_set(hunt):
    name = "Pop Mart Skullpanda Winter Symphony"
    _deal(hunt, title=f"{name} Whole Set", market=110, low=105, comps=_comps((f"{name} Whole Set 6 Figures New", 110), (f"{name} Whole Set of 6 Figures New Sealed", 111), (f"{name} 6 Figures Whole Set New", 109)))
    price = lambda title: getattr(hunt.it.book.price_of(1, title), "market", None)  # noqa: E731
    assert price(f"{name} Plush Whole Set New") is None and price(f"{name} Whole Set New") == 110


def test_one_seller_of_pendants_who_counts_figures_changes_nothing(hunt):
    name = "Pop Mart Labubu Big Into Energy Plush Whole Set"
    _deal(hunt, title=name, market=150, low=149, comps=_comps((f"{name} New Sealed", 150), (f"{name} of 6 New", 149), (f"{name} New", 151), (f"{name} 6 Figures New", 150)))
    assert hunt.it.book.price_of(1, f"{name} New Sealed").market == 150


@pytest.mark.parametrize("army", ["Space Marines", "Orks", "Necrons"])
def test_a_codex_is_a_hardback_whether_it_says_so_or_not(hunt, army):
    _deal(hunt, title=f"Warhammer 40,000 Codex {army} (HB)", market=45, low=44)
    assert hunt.it.book.price_of(1, f"Games Workshop Warhammer 40k Codex {army} New Sealed").market == 45


def test_new_sales_of_a_deal_count_although_the_price_is_the_same(hunt):
    """"Re-analyse" keeps the deal and often finds the same median. What was remembered of the old sales stayed until the app started again."""
    title, clean = "ASUS ROG Xbox Ally Handheld Console", _comps(("ASUS ROG Xbox Ally Console New", 435), ("ASUS ROG Xbox Ally New Sealed", 435))
    _deal(hunt, "d1", title, 435, 430, comps=[*_comps(("ASUS ROG Xbox Ally Console New", 435), ("ASUS ROG Xbox Ally X New", 745))])
    assert hunt.it.book.price_of(1, f"{title} New Sealed") is None
    with hunt.factory() as db:
        deal = db.get(Deal, "d1")
        deal.comps.clear()
        deal.comps.extend(clean)
        db.commit()
    hunt.clock.now += timedelta(minutes=11)
    assert hunt.it.book.price_of(1, f"{title} New Sealed").market == 435


def test_the_users_own_target_does_not_let_a_part_back_in(hunt):
    _deal(hunt)
    _watch(hunt, "75192", target_price_gbp=450.0)
    _watch(hunt, "labubu big into energy", target_price_gbp=120.0)
    for i, title in enumerate(("LEGO Star Wars 75192 Porg minifigure New", "LEGO 75192 Han Solo New", "2 x LEGO 75192 New", "Pop Mart Labubu Big Into Energy Blind Box New Sealed", "Pop Mart Labubu Big Into Energy Whole Set New Sealed")):
        _seen(hunt, str(100000000000 + i), title, price_gbp=2.0)
    asyncio.run(hunt.it.tick())
    assert [bool(x) for x, in _all(hunt, "left_out")] == [True, True, True, True, False]
    assert len(hunt.told) == 1 and "Whole Set" in hunt.told[0].body and "75192" not in hunt.told[0].body


def test_the_entry_with_the_users_own_target_is_the_one_that_counts(hunt):
    _watch(hunt, "titanic", source="auto", kind="keyword", target_price_gbp=99.0)
    _watch(hunt, "10294", target_price_gbp=450.0)
    _watch(hunt, "lego titanic")
    _seen(hunt, title="LEGO 10294 Titanic New Sealed")
    asyncio.run(hunt.it._match())
    assert _all(hunt, "watch_item_id", "left_out") == [(2, "")]


def test_a_title_cut_short_is_helped_by_the_search_that_found_it(hunt):
    _deal(hunt)
    _seen(hunt, title="LEGO Star Wars Millennium Falcon Ultimate", title_cut=True, searched_for="lego 75192")
    _seen(hunt, "223456789012", title="LEGO Star Wars Millennium Falcon Ultimate", title_cut=True, searched_for="lego (75192,10294)")
    asyncio.run(hunt.it.tick())
    assert [m for m, in _all(hunt, "market_gbp")] == [600, None]  # two numbers in one search: it could be either


def test_one_list_a_day_with_the_best_first(hunt):
    _deal(hunt)
    _seen(hunt, ends_at=NOW + timedelta(hours=5))
    _seen(hunt, "223456789012", price_gbp=380.0, ends_at=NOW + timedelta(hours=9))
    _seen(hunt, "323456789012", price_gbp=410.0)  # under the market bid only: on the page, not in the list
    _seen(hunt, "423456789012", seller_score=2)
    hunt.clock.now = NOW.replace(hour=6)
    asyncio.run(hunt.it.tick())
    assert hunt.told == []
    hunt.clock.now = NOW
    for _ in range(3):
        asyncio.run(hunt.it.tick())
    (one,) = hunt.told
    assert one.title == "2 eBay auctions under your max bid" and not one.urgent and one.body.index("£250.00") < one.body.index("£380.00") and "£410" not in one.body
    _seen(hunt, "523456789012")
    asyncio.run(hunt.it.tick())
    assert len(hunt.told) == 1  # tomorrow
    hunt.clock.now = NOW + timedelta(days=1)
    _seen(hunt, "623456789012", ends_at=hunt.clock.now + timedelta(days=3))
    asyncio.run(hunt.it.tick())
    assert len(hunt.told) == 2 and hunt.told[1].title.startswith("1 eBay auction ")


def test_the_two_hour_alert_comes_once_and_only_well_under(hunt):
    _deal(hunt)
    _seen(hunt)
    _seen(hunt, "223456789012", price_gbp=330.0)  # not 30% under the safe bid
    _seen(hunt, "323456789012", title_cut=True, searched_for="lego 75192")
    _seen(hunt, "423456789012", bids=0, seller_pct=80.0)
    asyncio.run(hunt.it.tick())
    hunt.told.clear()
    hunt.clock.now = NOW + timedelta(hours=8, minutes=5)
    for _ in range(3):
        asyncio.run(hunt.it.tick())
    (one,) = hunt.told
    assert one.urgent and "Millennium Falcon" in one.title and "£250.00 + £5.00 postage, 1 bid" in one.body and "1 h 55 min" in one.body and "Bid up to £" in one.body
    hunt.told.clear()
    with hunt.factory() as db:
        get_or_create_runtime_settings(db, hunt.settings, 1).auction_alerts = False
        db.scalars(select(Auction)).first().alerted_at = None
        db.commit()
    asyncio.run(hunt.it.tick())
    assert hunt.told == []


def test_what_is_told_has_the_sellers_own_title(hunt):
    _deal(hunt)
    _seen(hunt, title="LEGO 75192 Falcon Porg New Sealed", ends_at=NOW + timedelta(minutes=100))
    _seen(hunt, "223456789012", "LEGO Star Wars 75192 Millennium", title_cut=True, kind="", seen_at=NOW - timedelta(hours=3))
    asyncio.run(hunt.it.tick())
    alert, digest = hunt.told
    assert "“LEGO 75192 Falcon Porg New Sealed”" in alert.body and "Its title also says: porg." in alert.body
    assert "LEGO 75192 Falcon Porg New Sealed: £250.00 now" in digest.body
    assert "LEGO Star Wars 75192 Millennium…: £250.00 3 h ago" in digest.body and "(title cut short, read it on eBay; may not be an auction)" in digest.body


def test_a_message_that_reached_nobody_is_sent_again(hunt):
    hunt.settings.apify_auctions_enabled = True
    hunt.poll.sold.note_auction_check("2026-12-29 17")
    _deal(hunt)
    _seen(hunt, seen_at=NOW - timedelta(hours=5), ends_at=NOW + timedelta(minutes=100))
    hunt.tool.rows, hunt.sends.ok = [_row(currentBid=250.0, bidCount=2, listingEndsAt="2026-12-22T14:40:00Z")], False
    asyncio.run(hunt.it.tick())
    asyncio.run(hunt.it.tick())
    assert len(hunt.told) == 2 and hunt.it.stats["alerts_not_sent"] == hunt.it.stats["digests_not_sent"] == 1 and _all(hunt, "alerted_at", "digested_at") == [(None, None)]
    hunt.clock.now += timedelta(minutes=50)
    hunt.sends.ok = True
    for _ in range(3):
        asyncio.run(hunt.it.tick())
    assert [t.urgent for t in hunt.told[2:]] == [True, False] and None not in _all(hunt, "alerted_at", "digested_at")[0]
    assert len(hunt.tool.asked) == 1  # the second try did not cost another result


def _two_admins(app, hunt):
    register_user(app, "owner@example.com")
    with hunt.factory() as db:
        db.get(User, 2).is_admin = True
        db.commit()


def test_a_last_look_serves_both_admins_and_is_paid_for_once(app, hunt):
    _two_admins(app, hunt)
    hunt.settings.apify_auctions_enabled = True
    hunt.poll.sold.note_auction_check("2026-12-29 17")
    _deal(hunt)
    for user in (1, 2):
        _seen(hunt, user_id=user, seen_at=NOW - timedelta(hours=5), ends_at=NOW + timedelta(minutes=100))
    hunt.tool.rows = [_row(currentBid=260.0, bidCount=2, listingEndsAt="2026-12-22T14:40:00Z")]
    asyncio.run(hunt.it.tick())
    alerts = [t for t in hunt.told if t.urgent]
    assert len(hunt.tool.asked) == 1 and sorted(t.user for t in alerts) == [1, 2] and all("£260.00" in t.body and "seen 0 min ago" in t.body for t in alerts)


@pytest.mark.parametrize("rows, status, said", [([], 201, True), ([_row(itemLocation="Shenzhen, China")], 201, True), ({"error": "x"}, 500, False), ([_row(currentBid=250.0, listingEndsAt="2026-12-22T14:40:00Z")], 201, False)])
def test_an_auction_the_last_look_does_not_find_may_be_over(hunt, rows, status, said):
    hunt.settings.apify_auctions_enabled = True
    hunt.poll.sold.note_auction_check("2026-12-29 17")
    _deal(hunt)
    _seen(hunt, seen_at=NOW - timedelta(hours=5), ends_at=NOW + timedelta(minutes=100))
    hunt.tool.rows, hunt.tool.status = rows, status
    asyncio.run(hunt.it.tick())
    (alert,) = [t for t in hunt.told if t.urgent]
    assert ("It was not found just now" in alert.body) is said


def test_what_to_look_out_for_is_in_the_part_of_an_alert_a_phone_shows(hunt):
    _deal(hunt)
    _seen(hunt, title="LEGO Star Wars 75192 Millennium Falcon Ultimate Collector Series Porg New Sealed", ends_at=NOW + timedelta(minutes=100), bids=3)
    asyncio.run(hunt.it.tick())
    first = hunt.told[0].body[:240]  # what a push to the app shows
    assert "Its title also says: porg." in first and "Bid up to £" in first and "at most" in first


def test_each_switch_is_for_its_own_auctions(app, client, hunt):
    hunt.settings.apify_auctions_enabled, hunt.settings.auctions_enabled = True, False
    hunt.poll.sold.note_auction_check("2026-12-29 17")
    _deal(hunt)
    _seen(hunt, ends_at=NOW + timedelta(minutes=100), source="email")
    _seen(hunt, "223456789012", price_gbp=240.0, ends_at=NOW + timedelta(minutes=100), source="apify")
    asyncio.run(hunt.it.tick())
    assert len(hunt.told) == 2 and all("£240.00" in t.body and "£250.00" not in t.body for t in hunt.told)


def test_both_admins_are_served_from_one_allowance(app, client, hunt):
    register_user(app, "owner@example.com")
    register_user(app, "guest@example.com")
    with hunt.factory() as db:
        db.get(User, 2).is_admin = True
        db.commit()
    hunt.settings.apify_auctions_enabled = True
    _deal(hunt)
    _deal(hunt, "d2", ETB, 90, 80)
    for user, term in ((1, "75192"), (2, "75192"), (3, "75192")):
        with hunt.factory() as db:
            db.add(WatchItem(user_id=user, kind="sku", term=term, note=FALCON, product_key="lego:75192"))
            db.commit()
    _watch(hunt, ETB, user_id=2, kind="product", note=ETB)
    _seen(hunt, "223456789012", user_id=2, bids=None, ends_at=None)
    _seen(hunt, "323456789012", user_id=3, bids=None, ends_at=None)
    asyncio.run(hunt.it._match())
    hunt.tool.rows = lambda body: [_row("223456789012", bidCount=2)] if "itemUrls" in body else [_row()] if "lego" in body["keywords"][0] else []
    asyncio.run(hunt.it.tick())
    assert [b.get("itemUrls") or b["keywords"] for _, b in hunt.tool.asked] == [["223456789012"], ["lego 75192"], ["prismatic evolutions elite trainer box"]]  # one search for both
    assert sorted(_all(hunt, "user_id", "item_number", "source")) == [(1, "123456789012", "apify"), (2, "123456789012", "apify"), (2, "223456789012", "apify"), (3, "323456789012", "email")]
    with hunt.factory() as db:
        assert [w.auctions_checked_at is not None for w in db.scalars(select(WatchItem).order_by(WatchItem.id))] == [True, True, False, True]


def test_a_last_look_stops_an_alert_about_a_price_that_is_gone(hunt):
    hunt.settings.apify_auctions_enabled = True
    hunt.poll.sold.note_auction_check("2026-12-22 17")
    _deal(hunt)
    _seen(hunt)
    asyncio.run(hunt.it.tick())
    hunt.told.clear()
    hunt.clock.now = NOW + timedelta(hours=8, minutes=5)
    hunt.poll.sold.note_auction_check("2026-12-23 17")
    hunt.tool.rows = [_row(currentBid=455.0, bidCount=14, listingEndsAt="2026-12-22T23:00:00Z")]
    asyncio.run(hunt.it.tick())
    asyncio.run(hunt.it.tick())
    assert hunt.told == [] and len(hunt.tool.asked) == 1 and _all(hunt, "price_gbp", "bids") == [(455, 14)] and hunt.poll.sold.auction_use()["today"] == 1


def _watch(hunt, term, **kw):
    with hunt.factory() as db:
        db.add(WatchItem(**{"user_id": 1, "kind": "keyword", "term": term, **kw}))
        db.commit()


def test_a_check_asks_for_the_best_products_and_for_what_an_email_left_out(hunt):
    hunt.settings.apify_auctions_enabled = True
    _deal(hunt)
    _deal(hunt, "d2", ETB, 90, 80)
    _watch(hunt, "75192", kind="sku", note=FALCON, source="retiring", product_key="lego:75192")
    _watch(hunt, ETB, kind="product", note=ETB, source="auto")
    _watch(hunt, "something we have no price for")
    _seen(hunt, "223456789012", price_gbp=250.0, bids=None, ends_at=None)
    asyncio.run(hunt.it._match())
    hunt.tool.rows = lambda body: [_row("223456789012", bidCount=2)] if "itemUrls" in body else [_row()] if "lego" in body["keywords"][0] else []
    asyncio.run(hunt.it.tick())
    asyncio.run(hunt.it.tick())
    asked = [b.get("itemUrls") or b["keywords"] for _, b in hunt.tool.asked]
    assert asked == [["223456789012"], ["lego 75192"], ["prismatic evolutions elite trainer box"]]
    assert _all(hunt, "item_number", "bids", "source", "market_gbp") == [("223456789012", 2, "apify", 600), ("123456789012", 1, "apify", 600)]
    with hunt.factory() as db:
        assert [w.auctions_checked_at is not None for w in db.scalars(select(WatchItem).order_by(WatchItem.id))] == [True, True, False]
    # the ones not looked at for longest come first next time
    with hunt.factory() as db:
        db.scalars(select(WatchItem).order_by(WatchItem.id)).all()[1].auctions_checked_at = NOW - timedelta(days=9)
        db.commit()
    assert hunt.it.wanted()[1][0].query.startswith("prismatic")


def test_old_ones_are_cleared_away_and_a_hidden_one_stays_hidden(hunt):
    _seen(hunt, ends_at=NOW - timedelta(days=3))
    _seen(hunt, "223456789012", ends_at=None, seen_at=NOW - timedelta(days=13))
    _seen(hunt, "323456789012", left_out="x", ends_at=None, seen_at=NOW - timedelta(days=4))
    _seen(hunt, "423456789012", dismissed=True, ends_at=None, seen_at=NOW - timedelta(days=13))
    _seen(hunt, "523456789012")
    assert hunt.it.clean() == 3 and [n for n, in _all(hunt, "item_number")] == ["423456789012", "523456789012"]
    with hunt.factory() as db:
        auction_mail.store(db, 1, [auction_mail.Listing("423456789012", title="LEGO", price_gbp=1.0)], source="email", search="", seen_at=NOW)
        db.commit()
    assert _all(hunt, "dismissed")[0] == (True,)


def test_what_a_later_email_leaves_out_is_not_forgotten(hunt):
    _seen(hunt)
    with hunt.factory() as db:
        auction_mail.store(db, 1, [auction_mail.Listing("123456789012", title="LEGO Star Wars 751", title_cut=True, price_gbp=270.0)], source="email", search="lego", seen_at=NOW + timedelta(hours=1))
        auction_mail.store(db, 1, [auction_mail.Listing("123456789012", title="Older", price_gbp=1.0)], source="email", search="", seen_at=NOW - timedelta(days=1))
        db.commit()
    assert _all(hunt, "title", "title_cut", "price_gbp", "bids", "postage_gbp") == [(f"{FALCON} New Sealed", False, 270, None, 5)]  # one bid was the count at the old price


# ---- searches for the user to open --------------------------------------------------------------------------------------------------
def test_a_quick_hunt_link_has_all_four_filters():
    url = ebay_auctions_url("lego 75192", 448.2)
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert url.startswith("https://www.ebay.co.uk/sch/i.html?") and q == {"_nkw": "lego 75192", "LH_Auction": "1", "LH_ItemCondition": "1000", "LH_PrefLoc": "1", "_sop": "1", "_udhi": "448"}
    assert "_udhi" not in ebay_auctions_url("lego 75192")


def test_typos_of_the_name_and_never_of_the_number():
    assert typo_query("lego 75192") == "(leggo,lgeo,lgo,legos,leog) 75192"
    assert "jelycat" in typo_query("jellycat bartholomew bear huge") and "bartholomew bear huge" in typo_query("jellycat bartholomew bear huge")
    assert typo_query("horus heresy dawn war").startswith("(") and "heresy" not in typo_query("horus heresy dawn war")
    assert typo_query("wd wd121purp") == typo_query("library") == typo_query("") == ""
    assert all(len(typo_query(q)) <= 100 for q in ("pokemon " + "x1 " * 60, "lego " + "9" * 90))


def test_what_is_typed_into_ebay_for_an_entry():
    assert hunt_words(WatchItem(kind="sku", term="75192", note=FALCON, source="retiring")) == "lego 75192"
    assert hunt_words(WatchItem(kind="keyword", term="Black Library limited edition", note="", source="")) == "Black Library limited edition"
    assert hunt_words(WatchItem(kind="url", term="https://shop.example/x", note="", source="")) == ""


def test_lego_numbers_share_a_saved_search():
    hunts = [SimpleNamespace(words=f"lego {10000 + i}") for i in range(20)] + [SimpleNamespace(words="prismatic evolutions etb"), SimpleNamespace(words="lego 10001")]
    found = saved_searches(hunts)
    words = [parse_qs(urlsplit(u).query)["_nkw"][0] for _, u in found]
    assert len(found) == 3 and words[0].startswith("lego (10000,10001,") and words[-1] == "prismatic evolutions etb" and all(len(w) <= 100 for w in words)
    assert sum(w.count("10001") for w in words) == 1 and all("LH_Auction=1" in u and "LH_ItemCondition=1000" in u and "LH_PrefLoc=1" in u for _, u in found)


# ---- the pages ----------------------------------------------------------------------------------------------------------------------
def _real_now(hunt):
    hunt.clock.now = datetime.now(timezone.utc)


def test_the_auctions_tab(app, client, hunt):
    _real_now(hunt)
    _deal(hunt, when=hunt.clock.now - timedelta(days=1))
    _deal(hunt, "d2", ETB, 90, 80, when=hunt.clock.now - timedelta(days=1))
    _watch(hunt, "75192", kind="sku", note=FALCON, source="retiring", product_key="lego:75192")
    _watch(hunt, "labubu")
    _seen(hunt, "223456789012", ends_at=hunt.clock.now + timedelta(hours=9))
    _seen(hunt, title="<b>LEGO</b> 75192 New Sealed", ends_at=hunt.clock.now + timedelta(hours=3))
    _seen(hunt, "323456789012", price_gbp=590.0)
    asyncio.run(hunt.it._match())
    page = client.get("/auctions").text
    assert page.count("data-auction ") == 2 and page.index("itm/123456789012") < page.index("itm/223456789012")  # the one that ends first
    assert "<b>LEGO</b>" not in page and "data-sleeper" in page and "Safe Max Bid" in page and 'href="/auctions" class=' in page
    assert "_nkw=lego+75192" in page and "leggo" in page and "No eBay sold price on file yet" in page
    first = page[page.index('id="auction-2"'):page.index('id="auction-1"')]
    assert "£250.00 + £5.00" in first and "900" in first and "99.9%" in first
    assert client.post("/auctions/2/hide", follow_redirects=False).status_code == 303 and "itm/123456789012" not in client.get("/auctions").text


def test_the_tab_is_behind_the_login_and_shows_only_ones_own(app, client, hunt):
    from fastapi.testclient import TestClient

    _seen(hunt)
    stranger = TestClient(app)
    for reply in (stranger.get("/auctions", follow_redirects=False), stranger.post("/auctions/1/hide", follow_redirects=False), stranger.post("/settings/auctions", data={"auction_min_profit_gbp": 1, "auction_min_roi_pct": 1}, follow_redirects=False)):
        assert reply.status_code == 303 and "/login" in reply.headers["location"]
    other = register_user(app, "two@example.com")
    assert "itm/123456789012" not in other.get("/auctions").text and other.post("/auctions/1/hide").status_code == 404


def test_the_settings_are_saved_and_only_the_admin_sets_the_apify_share(app, client):
    page = client.get("/settings").text
    assert "Copy setup guide" in page and 'name="auction_results_per_day"' in page and "{{" not in page
    form = {"auction_min_profit_gbp": "20", "auction_min_roi_pct": "30", "auction_alerts": "1", "auction_results_per_day": "10", "auction_checks_per_day": "1"}
    assert client.post("/settings/auctions", data=form, follow_redirects=False).headers["location"].startswith("/settings?auctions=saved")
    other = register_user(app, "two@example.com")
    assert 'name="auction_results_per_day"' not in other.get("/settings").text
    other.post("/settings/auctions", data={**form, "auction_results_per_day": "40"})
    with app.state.session_factory() as db:
        mine, theirs = (get_or_create_runtime_settings(db, app.state.settings, i) for i in (1, 2))
        assert (mine.auction_min_profit_gbp, mine.auction_min_roi_pct, mine.auction_digest, mine.auction_alerts, mine.auction_results_per_day, mine.auction_checks_per_day) == (20, 30, False, True, 10, 1)
        assert theirs.auction_min_profit_gbp == 20 and theirs.auction_results_per_day == 20
    for bad in ({"auction_results_per_day": "41"}, {"auction_min_profit_gbp": "nan"}, {"auction_min_roi_pct": ""}, {"auction_checks_per_day": "0"}):
        reply = client.post("/settings/auctions", data={**form, **bad}, follow_redirects=False)
        assert reply.status_code == 422 or "auctions=error" in reply.headers["location"], bad


def test_the_apify_share_is_one_whichever_admin_sets_it(app, client):
    other = register_user(app, "owner@example.com")
    with app.state.session_factory() as db:
        db.get(User, 2).is_admin = True
        db.commit()
    form = {"auction_min_profit_gbp": "20", "auction_min_roi_pct": "30", "auction_results_per_day": "7", "auction_checks_per_day": "3"}
    assert "saved" in other.post("/settings/auctions", data=form, follow_redirects=False).headers["location"]
    said = client.get("/health").json()["auctions"]["apify"]
    assert (said["today_cap"], said["checks_a_day"]) == (7, 3)
    for page in (client.get("/settings").text, other.get("/settings").text):
        box = page[page.index('name="auction_results_per_day"'):]
        assert 'value="7"' in box[:200] and '<option value="3" selected' in box


def test_the_setup_guide_has_the_address_and_the_searches(app, client, hunt):
    _watch(hunt, "75192", kind="sku", note=FALCON, source="retiring", product_key="lego:75192")
    page = client.get("/settings").text
    guide = page[page.index('id="auction-guide"'):page.index("</textarea>", page.index('id="auction-guide"'))]
    with app.state.session_factory() as db:
        assert db.get(User, 1).forwarding_token in guide
    assert "_nkw=lego+75192" in guide and "LH_Auction=1" in guide


def test_health_has_counts_and_the_apify_share_but_no_products(app, client, hunt):
    _real_now(hunt)
    _deal(hunt)
    _seen(hunt)
    asyncio.run(hunt.it._match())
    said = client.get("/health").json()["auctions"]
    assert said["tracked"] == 1 and said["apify"]["today_cap"] == 20 and said["apify"]["enabled"] is False and {"today_used", "month_used"} <= set(said["apify"])
    assert "Falcon" not in json.dumps(said) and "75192" not in json.dumps(said)


# ---- found by a comparison of about 2,000 made-up auctions with 300 made-up deals -----------------------------------------
@pytest.mark.parametrize("ours, theirs, genuine", [
    ("Warhammer 40,000 Leviathan Box Set", "Warhammer 40k Leviathan Book New", "Warhammer 40k Leviathan Box Set New Sealed"),
    ("Warhammer 40,000 Leviathan Box Set", "Warhammer 40k Leviathan Miniatures New", "Games Workshop Warhammer 40k Leviathan Miniatures Box Set New"),
    ("Warhammer Age of Sigmar Skaventide", "Warhammer Age of Sigmar Skaventide Book New", "Warhammer Age of Sigmar Skaventide Box Set New"),
    ("Broken Realms: Morathi (Hardback)", "Warhammer Age of Sigmar Broken Realms Morathi Paperback Book New", "Warhammer Age of Sigmar Broken Realms Morathi Hardback Book New"),
    ("Warhammer 40,000 Space Marines Combat Patrol", "Warhammer 40k Combat Patrol Space Marines Book New", "Warhammer 40k Combat Patrol Space Marines Miniatures New"),
    ("DJI Osmo Pocket 3", "DJI Osmo Pocket 3 Wireless Microphone New", "DJI Osmo Pocket 3 with Mic New"),
    ("DJI Osmo Pocket 3", "DJI Mic 2 Osmo Pocket 3 New", "DJI Osmo Pocket 3 New Sealed"),
    ("Sennheiser Momentum 4 Wireless Headphones", "Sennheiser Momentum True Wireless 4 New Sealed", "Sennheiser Momentum 4 Wireless Over-Ear Headphones Black New"),
    ("Sennheiser Momentum True Wireless 4 Earbuds", "Sennheiser Momentum 4 Wireless Over-Ear Headphones New", "Sennheiser Momentum True Wireless 4 New Sealed"),
    ("Sony WF-1000XM5 Wireless Headphones", "Sony WH-1000XM5 Wireless Headphones New", "Sony WF-1000XM5 True Wireless Earbuds New"),
    ("LEGO Pokemon 72153 Venusaur, Charizard and Blastoise", "LEGO Pokemon 72153 Charizard New", "LEGO 72153 Pokemon Venusaur Charizard Blastoise New"),
    ("LEGO Pokemon 72153 Venusaur, Charizard and Blastoise", "LEGO Pokemon 72153 Venusaur New", "LEGO Pokemon 72153 New Sealed"),
    ("LEGO BrickHeadz 40547 Obi-Wan Kenobi & Darth Vader", "LEGO BrickHeadz 40547 Darth Vader New", "LEGO BrickHeadz 40547 Obi Wan Kenobi and Darth Vader New"),
])
def test_what_shares_the_name_and_costs_a_part_of_it(ours, theirs, genuine):
    assert not same_product(ours, theirs) and same_product(ours, genuine)


@pytest.mark.parametrize("ours, genuine", [
    ("LEGO Technic 42151 Bugatti Bolide, Car Model Kit, Gift for Boys and Girls", "LEGO Technic 42151 Bugatti Bolide New"),
    ("LEGO Harry Potter 76419 Hogwarts Castle and Grounds", "LEGO 76419 Hogwarts Castle New Sealed"),
    ("LEGO Dungeons & Dragons 21348 Red Dragon's Tale", "LEGO Ideas 21348 Red Dragons Tale New"),
    ("LEGO Pokémon 40911 Mini Pokémon Center (2,500 LEGO Insiders Points + Any Purchase)", "LEGO Pokemon 40911 Mini Pokemon Center Insiders GWP New Sealed"),
])
def test_a_set_with_a_long_name_is_no_set_of_several(ours, genuine):
    assert same_product(ours, genuine)


def test_one_shop_that_names_all_three_models_is_enough(hunt):
    _deal(hunt, "d1", "LEGO Pokemon 72153", 600, 560)
    _deal(hunt, "d2", "LEGO Pokemon 72153 Venusaur, Charizard and Blastoise", 600, 560)
    hunt.it.book.forget()
    assert hunt.it.book.price_of(1, "LEGO Pokemon 72153 Charizard New") is None and hunt.it.book.price_of(1, "LEGO Pokemon 72153 New Sealed").market == 600


@pytest.mark.parametrize("name, field, said, other", [("Garmin Fenix 8", "51mm", "51mm AMOLED", "43mm AMOLED"), ("Apple Watch Series 11", "46mm", "46mm GPS", "42mm GPS"),
                                                      ("Garmin Fenix 8", "", "51mm AMOLED", "47mm")])
def test_a_watch_whose_size_stands_in_a_field_is_not_the_price_of_every_size(hunt, name, field, said, other):
    price = _toy(hunt, name=name, field=field, market=780, comps=_comps((f"{name} {said} New", 780), (f"{name} {said} New Sealed", 770), (f"{name} New", 790)))
    assert price(f"{name} {said} New") == 780 and price(f"{name} {other} New") is None
    price = _toy(hunt, "d2", name, field=other[:4], market=600, when=NOW, comps=_comps((f"{name} {other} New", 600), (f"{name} {other} New Sealed", 610)))
    assert price(f"{name} {said} New") == 780 and price(f"{name} {other} New") == 600


# ---- found by the last comparison with the live version ---------------------------------------------------------------------
@pytest.mark.parametrize("ours, genuine", [
    ("LEGO Creator 3in1 31109 Pirate Ship, Inn & Skull Island", "LEGO Creator 31109 Pirate Ship Brand New Sealed"),
    ("LEGO Creator 3in1 31129 Majestic Tiger, Panda & Koi Fish", "LEGO 31129 Majestic Tiger BNIB"),
    ("LEGO City 60337 Express Passenger Train, Remote Control, Bluetooth", "LEGO City 60337 Express Passenger Train New Sealed"),
    ("LEGO Friends 42639 Andrea's Modern Mansion, Doll House, Mini-Dolls", "LEGO Friends 42639 Andrea's Modern Mansion Brand New Sealed"),
    ("LEGO Star Wars 75337 AT-TE Walker, Commander Cody, Droids", "LEGO Star Wars 75337 AT-TE Walker New Sealed"),
    ("LEGO Minecraft 21265 The Crafting Table, Steve, Alex, Creeper", "LEGO Minecraft Crafting Table 21265 BNIB"),
    ("LEGO Disney Stitch 43249, Lilo & Stitch", "LEGO Disney 43249 Stitch New Sealed"),
    ("LEGO Icons 10355 Blacktron Renegade + Imperial Dropship & Coin", "LEGO Icons 10355 Blacktron Renegade New Sealed"),
    ("LEGO BrickHeadz 40495 Harry, Hermione, Ron & Hagrid", "LEGO Brickheadz Harry Potter 40495 New Sealed"),
    ("LEGO Pokémon Iconic Trainer Moments Poké Ball 72154 Set for Adults, Display Model Kit, Pikachu & Eevee Figures, 2386 pieces", "LEGO Pokemon 72154 Iconic Trainer Moments Poke Ball 2386pcs New Sealed"),
    ("Warhammer Age of Sigmar Skaventide", "Warhammer Age of Sigmar Skaventide Model Kit New"),
    ("LEGO BrickHeadz 40547 Obi-Wan Kenobi & Darth Vader", "LEGO BrickHeadz 40547 Obi-Wan & Darth Vader New Sealed"),
    ("Apple AirPods Pro 3 Wireless Headphones", "Apple AirPods Pro 3 In-Ear Headphones New Sealed"),
    ("Bowers & Wilkins Pi8 Headphones", "Bowers & Wilkins Pi8 True Wireless Headphones New"),
    ("DJI Osmo Pocket 3 Creator Combo", "DJI Osmo Pocket 3 Creator Combo Camera & Mic 2 New"),
    ("DJI Osmo Pocket 3", "DJI Osmo Pocket 3 (Mic 2 Included) New"),
    ("Turtle Beach Stealth 700 Gen 3 Wireless Gaming Headset Xbox", "Turtle Beach Stealth 700 Gen 3 Wireless Xbox Gaming Headset Noise Cancelling Mic New"),
    ("Warhammer 40k Arks of Omen: Angron", "Warhammer 40k Arks of Omen Angron Book New"),
    ("Warhammer 40k Imperial Armour Compendium", "Warhammer 40k Imperial Armour Compendium Book New"),
    ("Warhammer 40,000 Core Rulebook 10th Edition Hardback", "Warhammer 40k 10th Edition Core Rulebook Hardback BNIB"),
    ("Warhammer Age of Sigmar Core Rules 4th Edition", "Warhammer Age of Sigmar Core Rules 4th Edition New"),
    ("Jellycat Odell Octopus - Little", "Jellycat Odell Octopus Little BNWT"),
    ("Jellycat Odell Octopus Little", "Jellycat Little Odell Octopus BNWT"),
    ("Jellycat Amuseable Nordic Spruce Christmas Tree Little", "Jellycat Amuseable Nordic Spruce Christmas Tree Little New with Tags"),
    ("Fleetwood Mac Rumours Vinyl LP", "Fleetwood Mac Rumours LP Vinyl Brand New MINT"),
    ("Mario Kart World Nintendo Switch 2", "Mario Kart World Nintendo Switch 2 New Sealed Mint"),
    ("Thrustmaster T248 Racing Wheel PS5", "Thrustmaster T248 PS5 New Sealed"),
])
def test_ordinary_words_that_took_a_price_away(ours, genuine):
    assert same_product(ours, genuine)


@pytest.mark.parametrize("ours, theirs", [
    ("Warhammer 40,000: Leviathan", "Warhammer 40k Leviathan Miniatures New"),
    ("Warhammer Age of Sigmar: Skaventide", "Warhammer Age of Sigmar Skaventide Miniatures New"),
    ("Warhammer Quest Cursed City", "Warhammer Quest Cursed City Miniatures New"),
    ("Warhammer 40,000 Kill Team: Hivestorm", "Warhammer 40k Kill Team Hivestorm Miniatures New"),
    ("Warhammer 40,000 Core Rulebook 10th Edition Hardback", "Warhammer 40k 9th Edition Core Rulebook Hardback New"),
    ("Warhammer 40,000 Core Rulebook 10th Edition", "Warhammer 40k 10th Edition Datacards New"),
    ("Warhammer 40,000 Core Rulebook 10th Edition", "Warhammer Age of Sigmar Core Rulebook 4th Edition New"),
    ("Bose QuietComfort Ultra", "Bose QuietComfort Ultra Earbuds New"),
    ("LEGO BrickHeadz 40495 Harry, Hermione, Ron & Hagrid", "LEGO BrickHeadz 40495 Hagrid BNIB"),
    ("LEGO Pokemon 72153 Venusaur, Charizard and Blastoise Building Kit for Adults", "LEGO Pokemon 72153 Charizard New"),
    ("DJI Osmo Pocket 3 Creator Combo", "DJI Osmo Pocket 3 Creator Combo Mic New"),
    ("Sennheiser Momentum 4 Wireless", "Sennheiser Momentum True Wireless 4 New Sealed"),
    ("Fleetwood Mac Rumours Vinyl LP", "Fleetwood Mac Rumours Vinyl LP New Mint Green Vinyl"),
])
def test_and_those_that_still_do(ours, theirs):
    assert not same_product(ours, theirs)


@pytest.mark.parametrize("small", ["Jellycat Snow Dragon (23cm)", "Jellycat Snow Dragon Small"])
def test_one_seller_who_says_66cm_is_enough(hunt, small):
    name = "Jellycat Snow Dragon"
    price = _toy(hunt, name=name, market=600, comps=_comps(*((f"{name} 66cm BNWT", 600),) * 2, *((f"{name} BNWT", 600),) * 5))
    assert price(f"{name} BNWT") is None and price(f"{name} 66cm BNWT") == 600
    _deal(hunt, "d2", small, 48, 44)
    hunt.it.book.forget()
    assert price(f"{name} BNWT") in (None, 48)
    for kind in ("keyword", "product"):
        entry = WatchItem(user_id=1, kind=kind, term=name, note=name if kind == "product" else "", product_key=product_key(name) if kind == "product" else "")
        found = hunt.it.book.price_of_entry(1, entry)
        assert (found[0].market, found[1]) == (48, 2), kind


def test_the_page_says_which_size_a_price_is_of(hunt):
    name = "Jellycat Snow Dragon"
    _toy(hunt, name=name, market=600, comps=_comps(*((f"{name} 66cm BNWT", 600),) * 3))
    entry = WatchItem(user_id=1, kind="product", term=name, note=name, product_key=product_key(name))
    assert hunt.it.book.price_of_entry(1, entry)[0].size == "really big"
    _deal(hunt, "d2", "Jellycat Storm Octopus (23cm)", 30, 27)
    hunt.it.book.forget()
    assert hunt.it.book.price_of(1, "Jellycat Storm Octopus 23cm BNWT").size == "", "the title says it"


def test_the_price_of_the_size_an_auction_names_comes_first(hunt):
    name = "Garmin Fenix 8"
    price = _toy(hunt, "old", name, market=650, when=NOW - timedelta(days=20), comps=[])
    price = _toy(hunt, "new", name, field="51mm", market=780, when=NOW - timedelta(days=2), comps=_comps((f"{name} 51mm New", 780), (f"{name} 51mm AMOLED New", 779)))
    assert price(f"{name} 51mm New") == 780 and price(f"{name} 43mm New") == 650


def test_a_watch_post_whose_sales_are_of_another_size_has_no_price(hunt):
    name = "Garmin Fenix 8"
    price = _toy(hunt, name=name, field="43mm", market=720, comps=_comps((f"{name} 51mm AMOLED New", 780), (f"{name} 47mm New", 720), (f"{name} 43mm New", 620)))
    assert price(f"{name} 43mm New") is None and price(f"{name} 51mm New") is None
