"""Posts blocked on 29 Dec 2026, read on the 30th, that a wrong rule stopped or searched badly, as they came in."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.models import Raffle
from app.schemas import EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import ebay_uk, streetwear
from app.services.card_box import is_release_box
from app.services.lanes import lanes, why_not_worth
from app.services.model_check import model_numbers
from app.services.monitor_embed import read_monitor_post
from app.services.new_release import NewReleaseAlert, is_limited_release
from app.services.normalizer import _what_it_is, flatten_payload
from app.services.prefilter import is_hype, opens_reserve
from app.services.raffles import RaffleScanner, parse_closes_at
from app.services.said_elsewhere import full_title
from app.services.same_item import is_multi, is_same_item, search_words
from app.services.streetwear import kind_of, read, why_not
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)
from test_matching_fixes import deals, post, sales


def fits(title, sale):
    return is_same_item(title, SoldCompItem(title=sale, price_gbp=50.0, condition="Brand New"))


# ---- Topps' own shop leaves "Hobby Box" out --------------------------------------------------------------------------

RED_DEVILS = """[Embed 1]
Author: Topps UK
Title: Topps® The Red Devils Manchester United 2026/27
URL: https://uk.topps.com/products/topps-r-the-red-devils-manchester-united-2026-27
Price: 130.0 GBP
Type: New Product
Cart Limit: 6"""
MASTERWORK_DRAW = """[Embed 1]
Author: EQL Raffles / fanaticscollectibleslondon.runfair.com
Title: 2026 Topps Star Wars Masterwork
URL: https://fanaticscollectibleslondon.runfair.com/en-GB/gb/2026-topps-star-wars-masterwork
Price: 455.0 GBP
Type: Raffle Now Live
SKU: FGC007431
Raffle Times: **Raffle Start:** <t:1798545600>
**Raffle End:** <t:1798563600>
Stores: Fanatics Collectibles London
Sizes: 2026 Topps Star Wars Masterworks
Sizes"""


def whole(text):
    post = read_monitor_post(text, [])
    return full_title(post.title, text, post.product_url)


@pytest.mark.parametrize("text, name", [(RED_DEVILS, "Topps® The Red Devils Manchester United 2026/27 - Hobby Box"), (MASTERWORK_DRAW, "2026 Topps Star Wars Masterwork - Hobby Box")])
def test_a_topps_release_is_named_as_its_sellers_name_it(text, name):
    assert whole(text) == name
    assert is_release_box(name)
    assert search_words(name).endswith("hobby box")


def test_and_priced_from_sales_of_that_box():
    assert fits(whole(MASTERWORK_DRAW), "2026 Topps Star Wars Masterwork Hobby Box Factory Sealed")
    assert not fits(whole(MASTERWORK_DRAW), "2026 Topps Star Wars Masterwork Hobby Box Case Sealed")
    assert not fits(whole(MASTERWORK_DRAW), "2026 Topps Star Wars Masterwork Darth Vader Auto /25")


@pytest.mark.parametrize("title, price, url", [
    ("2026 Bowman Draft Baseball - Mega Box", "£155.00", "https://uk.topps.com/products/x"),  # its kind is named
    ("2027 Topps Collector Kit", "£120.00", "https://uk.topps.com/products/x"), ("2026 Topps Series 1 Complete Set", "£120.00", "https://uk.topps.com/products/x"),
    ("Topps Now Cooper Flagg", "£120.00", "https://uk.topps.com/products/x"), ("2026 Topps Chrome Cooper Flagg 12/25", "£400.00", "https://uk.topps.com/products/x"),
    ("Topps Aston Martin 2026 Season Review", "£45.00", "https://uk.topps.com/products/x"),  # too cheap for one
    ("2026 Topps Star Wars Masterwork", "£455.00", "https://www.example-cards.co.uk/products/x"),  # another shop may mean a pack of it
    ("Nike Air Max 95", "£175.00", "https://fanaticscollectibleslondon.runfair.com/x")])
def test_nothing_else_becomes_a_hobby_box(title, price, url):
    assert "Hobby Box" not in full_title(title, f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: {price}", url)


TOPPS = "https://uk.topps.com/products/x"


@pytest.fixture()
def paid(monkeypatch):
    """The plan the live app has: a second search with fewer words is allowed."""
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(paid_plan=True, has_spare=lambda **_: True, left_today=lambda: 100, day_total=lambda: 136, on_pace=lambda **_: 50,
                                                             spare=lambda **_: 50, was_all=lambda *_: False, status=dict))


@pytest.mark.parametrize("title", ["2026 Topps Museum Collection World Baseball Classic", "2025-26 Topps Chrome UEFA Club Competitions", "2026 Topps Stadium Club Baseball"])
def test_a_collection_and_a_club_that_are_names_of_a_release(title):
    assert full_title(title, f"[Embed 1]\nTitle: {title}\nURL: {TOPPS}\nPrice: £395.00", TOPPS) == f"{title} - Hobby Box"


def test_the_page_that_tells_of_a_release_to_come_is_not_a_box_on_sale():
    """A member's "Release Date - Tomorrow, 4pm" with the price: told as a deal, it silenced the release itself."""
    title, url = "2026 Topps Star Wars Masterwork", "https://uk.topps.com/pages/topps-masterwork-star-wars"
    assert full_title(title, f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £455", url) == title


@pytest.mark.parametrize("sold", ["Topps The Red Devils Manchester United 2026/27 Hobby Box Sealed", "Topps The Red Devils Manchester United 2026/27 Box Brand New Sealed",
                                  "Topps The Red Devils Manchester United 26/27 Box Factory Sealed"])
def test_it_is_priced_whether_or_not_the_sellers_say_hobby(app, launch, paid, sold):  # noqa: F811
    launch(sales((210, 5, sold)), post("Topps® The Red Devils Manchester United 2026/27", 130, TOPPS))
    assert [205 < value < 230 for _, _, value in deals(app)] == [True]
    assert launch.queries[0] == "topps red devils manchester united 2026 27 hobby box"
    assert launch.queries[1:] == ([] if "Hobby" in sold else ["topps red devils manchester united box"])


CHROME = "2026 Topps Chrome® Baseball"


@pytest.mark.parametrize("title, sold", [
    (CHROME, "2026 Topps Chrome Baseball Sapphire Edition Box Factory Sealed"), (CHROME, "2026 Topps Chrome Baseball Jumbo Box Sealed"), (CHROME, "2026 Topps Chrome Baseball Value Box Sealed"),
    (CHROME, "2026 Topps Chrome Baseball Update Box Sealed"), (CHROME, "2025 Topps Chrome Baseball Box Sealed"), (CHROME, "2026 Topps Chrome Baseball Box Topper Aaron Judge Auto"),
    ("2026 Topps Chrome Football", "2026 Topps Chrome Black Football Box Sealed"), ("2026 Topps Chrome UEFA Champions League", "2026 Topps Chrome UEFA Women's Champions League Box Sealed"),
    ("2026 Topps Chrome® Baseball Update Series Sapphire Edition", "2026 Topps Chrome Baseball Update Box Sealed"), ("2026 Topps Star Wars Masterwork", "2026 Topps Star Wars Masterwork Hayden Christensen Auto Box Hit")])
def test_but_never_from_another_box(app, launch, paid, title, sold):  # noqa: F811
    launch(sales((460, 5, sold)), post(title, 240, TOPPS))
    assert not any(value for _, _, value in deals(app))


def test_the_right_boxes_outvote_nobody_and_are_not_outvoted(app, launch, paid):  # noqa: F811
    launch(sales((450, 4, "Topps Chrome Premier League 2026/27 Sapphire Edition Box Factory Sealed"), (255, 3, "Topps Chrome Premier League 26/27 Hobby Box Sealed")),
           post("Topps Chrome Premier League 2026/27", 200, TOPPS))
    assert [250 < value < 275 for _, _, value in deals(app)] == [True]


def test_a_box_whose_sellers_leave_hobby_out_is_still_judged_as_a_box(app, launch, paid):  # noqa: F811
    """£78 on £455: enough for a sealed box, not by the ordinary 25%. And its name does not price another shop's pack."""
    alerts, _, _ = launch(sales((600, 4, "2026 Topps Star Wars Masterwork Box Factory Sealed")), post("2026 Topps Star Wars Masterwork", 455, TOPPS))
    assert [d.qualified for d in alerts] == [True] and alerts[0].title.endswith("Hobby Box")


def test_two_shops_asking_more_are_judged_by_the_bar_for_boxes(app, test_settings):
    told, title = [], "2026 Topps Star Wars Masterwork"

    async def notify(hit):
        told.append(hit)
        return True

    history = SimpleNamespace(asks=lambda name, shop: [{"price": 620.0}, {"price": 700.0}] if name.endswith("Hobby Box") else [])
    lead = NormalizedLead(guild_name="G", channel_name="topps-uk-scraper", channel_id="1", timestamp="", dedup_hash="h", item_fingerprint="f", urls=[TOPPS],
                          unified_text=f"[Embed 1]\nAuthor: Topps UK\nTitle: {title}\nURL: {TOPPS}\nPrice: 455.0 GBP")
    assert asyncio.run(NewReleaseAlert(test_settings, app.state.session_factory, history, notify).consider(lead))
    assert told[0].term == f"{title} - Hobby Box"


@pytest.mark.parametrize("field", ["Variant: Jumbo Box", "Sizes: Hobby Box\nJumbo Box", "Type: Value Box"])
def test_nor_what_the_post_calls_something_else(field):
    url = "https://uk.topps.com/products/x"
    assert "Hobby Box" not in full_title("2026 Topps Star Wars Masterwork", f"[Embed 1]\nTitle: 2026 Topps Star Wars Masterwork\nURL: {url}\nPrice: £455\n{field}", url)


def test_the_shops_name_is_no_part_of_the_title():
    text, _ = flatten_payload(IngestPayload(channel_name="online-flips", content="", embeds=[EmbedPayload(
        title="2026 Topps Star Wars Masterwork | Official Topps Store", url="https://uk.topps.com/pages/topps-masterwork-star-wars")]))
    assert "Title: 2026 Topps Star Wars Masterwork\n" in text


# ---- draws -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, at", [
    (MASTERWORK_DRAW, datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)), ("Ends: <t:1798556400:R>", datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)),
    ("Raffle Start: <t:1798545600>", None), ("Ends soon, starts <t:1798545600>", None)])
def test_a_draw_ends_when_its_monitor_says(text, at):
    assert parse_closes_at(text) == at


def test_a_draw_stored_before_its_end_was_read_leaves_too(app, test_settings):
    later = MASTERWORK_DRAW.replace("1798563600", f"{datetime.now(timezone.utc).timestamp() + 7200:.0f}")
    with app.state.session_factory() as db:
        db.add_all([Raffle(title="over", raw_text=MASTERWORK_DRAW.replace("1798563600", "1700000000")), Raffle(title="open", raw_text=later), Raffle(title="no word of it", raw_text="Enter the draw")])
        db.commit()
    assert RaffleScanner(test_settings, app.state.session_factory, None).close_finished() == 1
    with app.state.session_factory() as db:
        assert {r.title: (r.status, r.closes_at is not None) for r in db.query(Raffle)} == {"over": ("closed", True), "open": ("open", True), "no word of it": ("open", False)}


# ---- one thing, not several ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["Insta360 X4 Air 8K 360 Degree Action Camera", "Citizen Eco-Drive Watch BJ6569-59X", "Lenovo Yoga Slim 7x Snapdragon X2 Elite 32GB 1TB".replace("7x", "7"),
                                   "Xbox X25 Console", "OPPO Find X9 Pro 512GB"])
def test_a_model_name_is_no_count(title):
    assert not is_multi(title)


@pytest.mark.parametrize("title", ["Xbox x2 Wireless Controllers", "Insta360 X5 x2", "Pokemon Booster Bundle x3", "2x Pokemon Elite Trainer Box", "Topps Hobby Box - 12x", "Citizen 2 x Watch",
                                   "Pokemon 151-2x Booster Bundle Sealed", "Topps Chrome 2025-2x Hobby Box"])
def test_a_count_still_is(title):
    assert is_multi(title)


# ---- Insta360 --------------------------------------------------------------------------------------------------------

def test_insta360_is_the_maker_and_no_model():
    assert model_numbers("Insta360 X4 Air 8K 360 Degree Action Camera") == []
    assert search_words("Insta360 X4 Air 8K 360 Degree Action Camera - w/Code") == search_words("Insta360 X4 Air 8K 360 Degree Action Camera") == "insta360 x4 air"
    assert search_words("Insta360 GO 3S 4K Action Camera 128GB").startswith("insta360 go 3s")
    assert search_words("Insta360 X5 - Waterproof 8K 360 Action Camera") == search_words("Insta 360 X5 4K Ultra HD Video Camera") == "insta360 x5"


@pytest.mark.parametrize("title, sale", [
    ("Insta360 X4 Air 8K 360 Degree Action Camera", "Insta360 X4 8K 360 Action Camera"), ("Insta360 X4 Air 8K 360 Degree Action Camera", "Insta360 X5 8K 360 Action Camera"),
    ("Insta360 Ace Pro 2 Action Camera", "Insta360 Ace Pro Action Camera"), ("Insta360 Link 2 Webcam", "Insta360 Link Webcam"), ("Insta360 GO Ultra Camera", "Insta360 GO 3S Camera"),
    ("Insta360 X4 Air Charging Case", "Insta360 X4 Air Camera"), ("Insta360 X5 Lens Guards", "Insta360 X5 Camera"), ("Insta360 ONE R 360 Edition", "Insta360 ONE R 4K Edition")])
def test_another_of_their_cameras_does_not_price_it(title, sale):
    assert not fits(title, sale) and not fits(sale, title)


@pytest.mark.parametrize("title, sale", [
    ("Insta360 X4 Air 8K 360 Degree Action Camera", "Insta360 X4 Air 8K 360 Action Camera Brand New Sealed"), ("Insta360 X4 Air 8K 360 Degree Action Camera", "Insta360 X4 Air Action Camera Sealed"),
    ("Insta360 X5", "Insta360 X5 8K 360 Action Camera New"), ("Insta360 X5 - Waterproof 8K 360 Action Camera", "Insta 360 X5 New Sealed"),
    ("Insta360 Ace Pro 2 4K Ultra HD Action Camera - Black", "Insta360 Ace Pro 2 Camera New")])
def test_the_same_one_does(title, sale):
    assert fits(title, sale)


@pytest.mark.parametrize("title", ["Insta360 X5", "Insta360 GO 3S"])
def test_a_short_name_is_enough_when_the_post_says_the_maker_too(app, launch, title):  # noqa: F811
    payload = post(title, 200)
    payload.embeds[0].author_name = "Insta360"
    payload.embeds[0].footer_text = "House of Resell In-House"
    launch(sales((300, 5, f"{title} Action Camera New Sealed")), payload)
    assert [value > 290 for _, _, value in deals(app)] == [True]


# ---- search words ----------------------------------------------------------------------------------------------------

def test_words_that_find_nothing_are_not_searched():
    assert search_words("De'Longhi EC260 Stilosa Manual Pump Espresso Coffee Machine, Green") == search_words("DE LONGHI EC260 Stilosa") == "delonghi ec260"
    assert search_words("Pokemon TCG: Pokemon Day 2026 Collection") == "pokemon day 2026 collection"
    assert search_words("Pokemon Violet (Nintendo Switch)") == "pokemon violet"
    assert streetwear.search_words("X LIL YACHTY AIR FORCE 1 MID TM SCARLET/DEEP ROYAL BLUE-WHITE-CLEAR IW9834-600") == "lil yachty air force 1 mid scarlet"
    assert streetwear.search_words("Off White Men's Diag Skate Diagonal Graphic Long Sleeve T-Shirt") == "off white diag long sleeve"


# ---- hyped by another spelling ---------------------------------------------------------------------------------------

def test_playstation5_in_one_word():
    title = "PlayStation5 Digital Edition Console - 825GB & Grand Theft Auto VI with additional DualSense Wireless Controller - White"
    assert is_hype(title) and opens_reserve(title)


def test_limited_edition_with_a_hyphen():
    perfume = "Marc Jacobs Daisy Murakami Green Limited-Edition Eau de Parfum for Women 50ml"
    assert is_hype(perfume) and not opens_reserve(perfume)  # as with a space: a word anybody may use opens nothing
    record = "Queen - Greatest Hits Limited-Edition Vinyl LP"
    assert why_not_worth(record, 25.0, 0) == why_not_worth(record.replace("-Edition", " Edition"), 25.0, 0) == ""
    text = f"[Embed 1]\nTitle: {record}\nURL: https://www.roughtrade.com/x\nPrice: £25.00"
    assert is_limited_release(read_monitor_post(text, []), text, checked=True)


# ---- shoes and clothes -----------------------------------------------------------------------------------------------

BOOTS = "Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots"


@pytest.mark.parametrize("sale", ["Puma Ultra 6 Pro FG/AG UK 9 BNIB", "Puma Ultra 6 Pro MG Boots UK 9 New", "Puma Ultra 6 Pro FG Football Boots Size 9 New", "Puma Ultra 6 Pro Firm-Ground UK 9 New",
                                  "Puma Ultra 6 Pro Mixed Ground Football Boots UK 9 New"])
def test_football_boots_by_the_code_of_their_sole(sale):
    assert why_not(BOOTS, sale, "New with box") == ""


@pytest.mark.parametrize("sale", ["Puma Ultra 6 Match FG/AG UK 9 BNIB", "Puma Ultra 6 Pro FG/AG Junior UK 4 BNIB", "Puma Ultra 5 Pro FG/AG UK 9 BNIB",
                                  "Puma Ultra 6 Pro SG UK 9 BNIB", "Puma Ultra 6 Pro TF UK 9 BNIB", "Puma Ultra 6 Pro Soft Ground UK 9 BNIB"])
def test_not_other_boots(sale):
    assert why_not(BOOTS, sale, "New with box") != ""


def test_another_sole_is_another_boot(app, launch):  # noqa: F811
    """Pro Direct sells the firm-ground one off; the soft-ground one is dearer and is found by the same search."""
    launch(sales((150, 5, "Nike Tiempo Legend X Elite SG-Pro UK 9 BNIB")), post("Nike Tiempo Legend X Elite FG", 70, "https://www.prodirectsport.com/products/x-1", **{"Old Price": "£240.00"}))
    assert deals(app) == []


@pytest.mark.parametrize("title, sale", [("adidas F50 Firm Ground Football Boots", "adidas F50 Pro FG UK 9 BNIB"), ("Puma King Firm Ground Football Boots", "Puma King Pro FG/AG UK 9 BNIB"),
                                         ("Nike Mercurial Football Boots", "Nike Mercurial Pro FG UK 9 BNIB"), ("Puma Ultra 6 FG/AG Football Boots", "Puma Ultra 6 Pro FG/AG UK 9 BNIB")])
def test_a_boot_that_does_not_say_its_class_is_not_the_pro(title, sale):
    assert not fits(title, sale)


def test_the_pro_after_the_code_of_the_sole_is_no_class():
    assert fits("Nike Tiempo Legend 10 Elite SG-Pro Football Boots", "Nike Tiempo Legend 10 Elite SG UK 9 BNIB")


def test_a_boot_with_a_short_name():
    assert fits("adidas F50 Pro MG", "adidas F50 Pro MG UK 9 BNIB") and not fits("adidas F50 Pro MG", "adidas F50 Elite FG UK 9 BNIB")


def test_the_x_of_an_adidas_boot_is_no_partner():
    assert streetwear.edge("adidas X Crazyfast League FG") == ""


def test_an_ordinary_shoe_is_no_football_boot():
    assert "football" not in read("adidas Megaride S2 Shoes").versions
    assert not kind_of("Nike 500 mg Vitamin Bottle")


def test_a_word_of_the_print_said_twice():
    title = "Off White Men's Diag Skate Diagonal Graphic Long Sleeve T-Shirt"
    assert why_not(title, "Off-White Diag Skate Long Sleeve T-Shirt Medium BNWT", "New with tags") == ""
    assert why_not(title, "Off-White Arrows Long Sleeve T-Shirt Medium BNWT", "New with tags") != ""


@pytest.mark.parametrize("title, sale", [
    ("Aime Leon Dore Wool Overshirt Navy", "Aime Leon Dore x Woolrich Wool Overshirt Navy M BNWT"), ("Nike Kobe 6 Protro Mambacita Black Mamba", "Nike Kobe 6 Protro Black Mamba UK 9 New"),
    ("Balenciaga Men's Triple S Trainers White", "Balenciaga Triple S White Clear Sole UK 9 New"), ("Nike Air Max 95 White Clear", "Nike Air Max 95 White UK 9 New")])
def test_a_name_that_only_begins_like_another_word_stays_a_name(title, sale):
    assert why_not(title, sale, "New with box") != ""


def test_a_club_whose_name_begins_with_live():
    assert why_not("Adidas Liverpool Home Shirt 2026/27 NOW LIVE", "Adidas Liverpool Home Shirt 2026/27 M BNWT", "New with tags") == ""


def test_a_label_that_calls_it_a_football_top():
    assert why_not("Corteiz Football Top Black", "Corteiz Football Top Black M BNWT", "New with tags") == ""
    assert why_not("Corteiz Football Top Black", "Corteiz Alcatraz Top Black M BNWT", "New with tags") != ""


def test_clear_at_the_end_of_the_colours():
    post = "X LIL YACHTY AIR FORCE 1 MID TM SCARLET/DEEP ROYAL BLUE-WHITE-CLEAR IW9834-600"
    assert why_not(post, "Nike Air Force 1 Mid Lil Yachty Scarlet Deep Royal Blue White Clear UK 8 BNIB", "New with box") == ""


def test_the_evo_is_another_shoe():
    assert why_not("adidas Adizero Adios Pro 3 Shoes", "Adidas Adizero Adios Pro Evo 3 UK 9 New", "New with box") != ""
    assert why_not("adidas Adizero SL Shoes White", "Adidas Adizero Evo SL White UK 9 New", "New with box") != ""
    assert why_not("adidas Adizero Evo SL Shoes White", "Adidas Adizero Adios Evo SL White UK 9 New", "New with box") == ""
    assert streetwear.search_words("ADIZERO ADIOS PRO EVO 3 Shoes") == "adidas adizero evo 3"


# ---- no goods -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["Pokémon TCG Flowing Fists Pre-release - 23/01/2027", "Pokemon Flowing Fists Pre-Release Event Entry"])
def test_a_seat_at_a_pre_release_evening(title):
    assert _what_it_is(f"[Embed 1]\nTitle: {title}\nPrice: £27.00", [], "pokemon-aio-scraper")[0] == "tickets"


@pytest.mark.parametrize("title", ["Pokémon TCG Flowing Fists Pre-release Build & Battle Box - 23/01/2027", "Pokemon Flowing Fists Booster Box - Pre-Release 23/01/2027", "Pokemon Flowing Fists Elite Trainer Box (Released 24/01/2027)",
                                   "Pokemon Mega Charizard UPC Pre-Release 23/01/2027", "Topps Chrome Pre-Release - 23/01/2027", "Riftbound Pre-Release Kit"])
def test_a_box_from_one_is_a_product(title):
    assert _what_it_is(f"[Embed 1]\nTitle: {title}\nPrice: £27.00", [], "pokemon-aio-scraper")[0] == ""


def test_an_album_to_download():
    assert why_not_worth("Jazz Fusion Album Download - Mark Wingfield - Shades Of Light (2027) - Free for a limited time", 16.0, 0) != ""
    record = "Mark Wingfield - Shades Of Light Limited Edition Vinyl LP (with Album Download)"
    assert why_not_worth(record, 16.0, 0) == ""
