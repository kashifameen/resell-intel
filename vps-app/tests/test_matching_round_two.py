"""What the second review of the resell lanes found in the matching and the prices (25 Dec 2026): facts that stand beside the title, words that say
nothing, one silent sale among those that tell, and stored prices of a thing that was told otherwise."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.models import BacklogLead, Deal, PricePoint, Raffle
from app.schemas import NormalizedLead
from app.services.checkout import CODES_LABEL
from app.services.edition_guard import leaves_out, one_kind, other_edition, two_in_one, without_asides
from app.services.links import ebay_on_sale_url
from app.services.postage import parcel_size
from app.services.price_history import PriceHistory
from app.services.product_key import product_key
from app.services.reprice import KEYS_FLAG, rekey_products
from app.services.said_elsewhere import contradicts_itself, full_title, other_height, told_height
from app.services.same_item import agreeing, of_several_kinds, search_words
from app.services.watchlist import hit_alert
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)
from test_limited_preorders import heard
from test_matching_fixes import ARGOS, deals, post, sales, same

AMAZON, POP, NOTINO = "https://www.amazon.co.uk/dp/1526657078", "https://www.popmart.com/gb/products/1/x", "https://www.notino.co.uk/creed/aventus/p-123/"
CREED = "Creed Aventus Eau de Parfum 100ml"


def field(name, value, title="Anything"):
    return f"[Embed 1]\nTitle: {title}\nURL: {ARGOS}\nPrice: £20.00\n{name}: {value}"


def priced(app, launch, sold, payload):  # noqa: F811
    launch(sold, payload)
    return deals(app)


# ---- what stands beside the title ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,beside,sale,worth", [
    ("PlayStation 5 Slim Console", 250, {"Edition": "Digital"}, "Sony PlayStation 5 PS5 Slim Digital Edition Console New", 380),
    ("Xbox Series S 512GB Console", 150, {"Type": "Digital"}, "Microsoft Xbox Series S 512GB Console New", 250),
    ("Pokemon TCG Prismatic Evolutions Elite Trainer Box", 50, {"Type": "Booster Packs"}, "Pokemon TCG Prismatic Evolutions Elite Trainer Box New", 110),
    ("One Piece Card Game OP-13 Booster Box", 70, {"Type": "Booster Packs"}, "One Piece Card Game OP-13 Booster Box New", 140),
    ("PULSE Elite Wireless Headset", 70, {"Platform": "PlayStation 5"}, "Sony PULSE Elite Wireless Headset New", 140),
    ("Samsung 990 Pro 2TB SSD Heatsink", 110, {"Platform": "PS5"}, "Samsung 990 Pro 2TB SSD Heatsink New", 200),
    ("Disney Store Stitch Weighted Plush", 18, {"Size": "38cm"}, "Disney Store Stitch Weighted Plush New", 60),
    ("Dune Part Two Limited Edition Steelbook", 22, {"Format": "4K Ultra HD"}, "Dune Part Two Limited Edition Steelbook 4K New", 75),
    ("Metroid Prime 4 Beyond Nintendo Switch 2 Edition", 25, {"Platform": "Nintendo Switch"}, "Metroid Prime 4 Beyond Nintendo Switch 2 Edition New Sealed", 58)])
def test_a_field_that_says_nothing_new_does_not_cost_the_deal(app, launch, title, price, beside, sale, worth):  # noqa: F811
    assert len(priced(app, launch, sales((worth, 6, sale)), post(title, price, **beside))) == 1 and len(launch.queries) == 1


@pytest.mark.parametrize("about", ["Arrives in a white box with ribbon.", "Full retail box, not a tester", "Includes a 1.7ml tester so you can try it first"])
def test_talk_of_a_tester_is_not_a_tester(app, launch, about):  # noqa: F811
    assert len(priced(app, launch, sales((228, 6, "Creed Aventus EDP 100ml New Sealed")), post(CREED, 110, NOTINO, about))) == 1


@pytest.mark.parametrize("title,text", [
    (CREED, field("Description", "Great price for this one.\n\nUnboxed tester, no cap.", CREED)), (CREED, f"Tester version, plain white box\n{field('Shop', 'Notino', CREED)}"),
    (CREED, field("Footer", "Tester", CREED)), (CREED, field("Condition", "Tester", CREED))])
def test_a_tester_is_one_wherever_the_post_says_so(title, text):
    told = full_title(title, text, NOTINO)
    assert not told or other_edition(told, "Creed Aventus EDP 100ml New Sealed")


@pytest.mark.parametrize("label", ["Size", "Volume", "Available Sizes", "Size(s)", "Variant", "Capacity"])
def test_the_size_below_the_title_is_read_under_any_label(label):
    assert full_title(CREED, field(label, "50ml", CREED), NOTINO) == "" and contradicts_itself(field(label, "50ml", CREED))
    assert "100ml" in full_title("Creed Aventus Eau de Parfum", field(label, "100ml", "Creed Aventus Eau de Parfum"), NOTINO)
    assert full_title(CREED, field("Shop", "Notino", CREED), NOTINO + "?variant=50ml") == ""


def test_a_hobby_pack_is_still_no_hobby_box():
    assert full_title("2025 Topps Chrome Hobby Box", field("Variant", "Hobby Pack", "2025 Topps Chrome Hobby Box"), ARGOS) == ""


def test_the_height_below_the_title_is_held_against_the_sales_that_name_one(app, launch):  # noqa: F811
    cat = "Squishmallows Cam the Cat"
    assert told_height(cat, field("Size", "25cm", cat)) == 25.0 and not told_height(f"{cat} 16 inch", field("Size", "25cm", cat))
    assert other_height(25.0, f"{cat} 16 inch New") and not other_height(40.0, f"{cat} 16 inch New") and not other_height(25.0, f"{cat} New")
    assert priced(app, launch, sales((45, 6, f"{cat} 16 inch New")), post(cat, 10, Size="25cm")) == []


def test_a_phone_without_its_storage_is_worth_the_smallest_one(app, launch):  # noqa: F811
    sold = sales((610, 4, "Google Pixel 10 Pro 128GB Unlocked New Sealed"), (745, 8, "Google Pixel 10 Pro 256GB Unlocked New Sealed"))
    assert {c.price_gbp < 700 for c in agreeing("Google Pixel 10 Pro", sold)} == {True}
    assert {c.price_gbp < 700 for c in agreeing("Google Pixel 10 Pro 256GB", sold)} == {False}
    assert all(d.avg_sold_price_gbp < 700 for d in _all(app, launch, sold, post("Google Pixel 10 Pro", 420, Size="128GB")))


def _all(app, launch, sold, payload):  # noqa: F811
    launch(sold, payload)
    with app.state.session_factory() as db:
        found = db.query(Deal).all()
        assert found
        return found


def test_what_other_shops_ask_is_found_with_the_size_from_a_field():
    """The size in a field was looked for in the other shops' titles, so nobody's price was found and two dear sales had no brake."""
    from app.services.ask_estimate import AskEstimator

    class History:
        def asks(self, title, shop, days=30):
            return [] if "24cm" in title else [{"shop": s, "price": p, "was": None, "days": 1} for s, p in (("Argos", 120.0), ("Very", 125.0))]

    pan = "Le Creuset Signature Cast Iron Round Casserole Volcanic"
    asks = AskEstimator.__new__(AskEstimator)
    asks.history = History()
    assert asks.second_opinion(f"{pan} 24cm", "Boots", 215.0)[0] == 215.0
    assert asks.second_opinion(f"{pan} 24cm", "Boots", 215.0, bare=pan)[0] < 125


def test_a_post_that_contradicts_itself_is_no_other_shops_price(app):
    history, now = PriceHistory(app.state.session_factory), datetime.now(timezone.utc)
    history.observe(ARGOS, CREED, "Argos", 60.0, None, now=now, unclear=True)
    history.observe(ARGOS + "9", CREED, "Argos", 160.0, None, now=now)
    assert [a["price"] for a in history.asks(CREED, "Boots")] == [160.0]


# ---- words behind the name ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,sale,worth", [
    ("Mario Kart World Nintendo Switch 2 (Game Card)", 40, "Mario Kart World Nintendo Switch 2 New Sealed", 80),
    ("Dragon Age: The Veilguard Deluxe Edition PS5 - Physical Disc", 20, "Dragon Age The Veilguard Deluxe Edition PS5 New Sealed", 55),
    ("Ghost of Yotei PS5 with Pre-order Bonus", 45, "Ghost of Yotei PS5 New Sealed", 90),
    ("Pop Mart Labubu Exciting Macaron Blind Box Collectible", 17.5, "Pop Mart Labubu Exciting Macaron Blind Box New", 50),
    ("Taylor Swift The Life of a Showgirl Vinyl with Lyric Booklet", 25, "Taylor Swift The Life of a Showgirl Vinyl LP New Sealed", 60),
    ("PlayStation 5 Digital Edition - Fortnite Flowering Chaos (Digital Game Voucher)", 300, "PS5 Digital Edition Fortnite Flowering Chaos New", 430),
    ("Ninja CREAMi 4 Tubs & Lids Ice Cream Maker NC300UK", 120, "Ninja CREAMi Ice Cream Maker NC300UK New", 200)])
def test_what_a_shop_writes_behind_the_name_does_not_cost_the_deal(app, launch, title, price, sale, worth):  # noqa: F811
    assert same(title, sale)
    assert len(priced(app, launch, sales((worth, 6, sale)), post(title, price))) == 1


def test_only_what_says_nothing_is_left_out():
    assert search_words("Dragon Age: The Veilguard Deluxe Edition PS5 - Physical Disc") == search_words("Dragon Age: The Veilguard Deluxe Edition PS5")
    for title in ("Metroid Prime 4 Beyond Nintendo Switch 2 (Game-Key Card)", "Sony PS5 Slim Console - Disc", "Ninja CREAMi Tubs & Lids 4 Pack", "Jellycat Bashful Bunny Baby"):
        assert without_asides(title) == title
    assert not same("Ghost of Yotei PS5", "Ghost of Yotei PS5 Pre-order Bonus DLC Code")


@pytest.mark.parametrize("post_title,sale", [
    ("Hollow Knight Silksong Nintendo Switch", "Hollow Knight, Hollow Knight Silksong Nintendo Switch New"), ("Super Mario Galaxy 2 Nintendo Switch", "Super Mario Galaxy, Super Mario Galaxy 2 Nintendo Switch New"),
    ("Hades II Nintendo Switch 2", "Hades, Hades II Nintendo Switch 2")])
def test_two_games_joined_by_a_comma_are_two(post_title, sale):
    assert two_in_one(sale) and not two_in_one(post_title) and not same(post_title, sale)


def test_a_comma_before_the_console_joins_nothing():
    assert not two_in_one("Hollow Knight Silksong, Nintendo Switch") and same("Hollow Knight Silksong Nintendo Switch", "Hollow Knight Silksong, Nintendo Switch New")


# ---- perfumes -------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Xerjoff Naxos EDP 100ml", "Initio Oud for Greatness EDP 90ml", "Aramis EDT 110ml", "Lattafa Fakhar Black EDP 100ml", "Ralph Lauren Ralph's Club EDP 100ml"])
def test_for_men_says_nothing_new_of_a_scent_there_is_one_of(name):
    assert same(name, f"{name} Mens New Sealed") and same(name, f"{name} Aftershave for Him New")


@pytest.mark.parametrize("name", ["Jimmy Choo EDP 100ml", "Coach EDP 90ml", "Clinique Happy EDP 100ml", "Dolce & Gabbana Devotion EDP 100ml"])
def test_for_men_is_another_scent_where_there_are_two(name):
    assert not same(name, f"{name} Mens New Sealed")


def test_the_sales_themselves_show_that_there_are_two_scents():
    name = "Hypothetic Nights EDP 100ml"
    his, hers, silent = f"{name} Mens New", f"{name} Womens New", f"{name} New"
    assert agreeing(name, sales((90, 4, his), (45, 4, hers))) == []
    assert {c.title for c in agreeing(name, sales((90, 4, his), (45, 4, silent)))} == {silent}
    assert len(agreeing(name, sales((90, 4, his), (88, 4, silent)))) == 8


def test_eau_forte_is_a_strength_of_its_own(app, launch):  # noqa: F811
    forte = "Dior Sauvage Eau Forte 60ml"
    assert not leaves_out(forte) and leaves_out("Dior Sauvage 60ml") == "strength"
    assert same(forte, "Dior Sauvage Eau Forte 60ml New Sealed") and not same(forte, "Dior Sauvage EDP 60ml New Sealed") and not same("Dior Sauvage EDP 60ml", "Dior Sauvage Eau Forte 60ml New")
    assert same("YSL Libre Intense 90ml", "YSL Libre Intense EDP 90ml New") and not same("YSL Libre Intense 90ml", "YSL Libre EDP 90ml New")
    assert not leaves_out("Parfums de Marly Delina Exclusif 75ml") and same("Parfums de Marly Delina Exclusif 75ml", "Parfums de Marly Delina Exclusif EDP 75ml New")
    assert len(priced(app, launch, sales((95, 6, "Dior Sauvage Eau Forte 60ml New Sealed")), post(forte, 40, NOTINO))) == 1


# ---- one sale that says nothing, among those that do -----------------------------------------------------------------------------------
TOG = "Throne of Glass Box Set by Sarah J. Maas"
HARD, SILENT = "Throne of Glass Hardback Box Set Sarah J Maas New Sealed", "Throne of Glass Box Set Sarah J Maas New Sealed"


@pytest.mark.parametrize("title,price,sold", [
    (TOG, 48, ((125, 6, HARD), (46, 1, SILENT))),
    ("Pop Mart The Monsters x Coca Cola Series Whole Set", 95, ((230, 7, "Pop Mart Labubu Coca Cola Vinyl Face Plush Whole Set Sealed"), (225, 1, "Labubu Coca Cola Whole Set Sealed New"))),
    ("Pop Mart Labubu Pin For Love Series Whole Set", 196, ((335, 5, "Labubu Pin For Love Whole Set A-Z 28 Pieces Sealed"), (330, 3, "Labubu Pin For Love Whole Set Sealed")))])
def test_one_silent_seller_does_not_say_what_the_post_leaves_out(app, launch, title, price, sold):  # noqa: F811
    sold = sales(*sold)
    assert agreeing(title, sold) == [] and of_several_kinds(title, sold)
    assert priced(app, launch, sold, post(title, price, AMAZON)) == []


def test_hb_says_which_binding_it_is():
    assert len(agreeing("Onyx Storm (The Empyrean Book 3) - Rebecca Yarros HB", sales((40, 4, "Onyx Storm Rebecca Yarros Hardback New"), (40, 2, "Onyx Storm Rebecca Yarros HB")))) == 6


def test_silent_sales_that_agree_do_say_it():
    three = sales((60, 4, SILENT), (125, 1, HARD))
    assert {c.title for c in agreeing(TOG, three)} == {SILENT}
    assert one_kind(TOG, sales((60, 4, SILENT)), sales((60, 4, SILENT))) and not of_several_kinds("Throne of Glass Hardback Box Set by Sarah J. Maas", sales((125, 6, HARD)))


# ---- prices from memory, from the radar, from other shops, from the hourly check ------------------------------------------------------
def test_two_shops_that_word_a_book_differently_each_find_its_price_again(app, launch):  # noqa: F811
    hard, silent = "Iron Flame Rebecca Yarros Signed Special Edition Hardback", "Iron Flame Rebecca Yarros Signed Special Edition"
    sold = sales((85, 4, f"{hard} New"), (85, 4, f"{silent} New"))
    for n, title in enumerate((hard, silent, hard, silent)):
        one = post(title, 28 - n, f"https://www.argos.co.uk/product/{n}")
        one.message_id = str(n)
        launch(sold, one)
    assert app.state.worker_pool.product_memory.stats["priced_from_another_edition"] <= 1 and len(deals(app)) == 4


def test_a_shop_that_adds_game_card_to_the_name_finds_the_stored_price(app, launch):  # noqa: F811
    game = "Mario Kart World Nintendo Switch 2"
    assert len(priced(app, launch, sales((80, 6, f"{game} New Sealed")), post(game, 45))) == 1
    other, searched = post(f"{game} (Game Card)", 40, "https://www.johnlewis.com/p1"), len(launch.queries)
    other.message_id = "2"
    assert len(priced(app, launch, [], other)) == 2 and len(launch.queries) == searched


def test_a_small_toy_does_not_take_the_big_ones_stored_price(app, launch):  # noqa: F811
    cat = "Squishmallows Cam the Cat"
    assert len(priced(app, launch, sales((45, 6, f"{cat} New With Tags")), post(cat, 12, Size="40cm"))) == 1
    small = post(cat, 10, "https://www.johnlewis.com/p1", Size="25cm")
    small.message_id = "2"
    assert len(priced(app, launch, [], small)) == 1
    again = post(cat, 11, "https://www.very.co.uk/p1", Size="40cm")
    again.message_id = "3"
    assert len(priced(app, launch, [], again)) == 2


@pytest.mark.parametrize("radar,worth,title,price,kept", [
    ("One Piece Card Game OP-15 Booster Box Japanese", 150, "One Piece Card Game OP-15 Booster Box", 85, False),
    ("Throne of Glass Hardback Box Set by Sarah J. Maas", 120, "Throne of Glass Box Set by Sarah J. Maas", 48, False),
    ("Magic The Gathering Final Fantasy Commander Deck Limit Break Collector's Edition", 130, "Magic The Gathering Final Fantasy Commander Deck Limit Break", 40, False),
    ("Pokemon Ascended Heroes Booster Bundle Display", 100, "Pokemon TCG Ascended Heroes Booster Bundle", 27, False),
    ("Funko Pop Star Wars Darth Vader 01 Chase", 45, "Funko Pop Star Wars Darth Vader 01", 12, False),
    ("Pokemon Phantasmal Flames ETB", 300, "Pokemon TCG Phantasmal Flames ETB", 50, False),  # six times the price, on a guess
    ("One Piece Card Game OP-15 Booster Box", 150, "One Piece Card Game OP-15 Booster Box", 85, True)])
def test_the_radars_guess_for_a_dearer_version_is_not_used(app, launch, radar, worth, title, price, kept):  # noqa: F811
    with app.state.session_factory() as db:
        db.add(Raffle(title=radar, status="open", source="radar", recommendation="enter", retail_price_gbp=250, est_resale_low_gbp=worth, est_resale_high_gbp=worth + 20))
        db.commit()
    assert bool(priced(app, launch, [], post(title, price, "https://www.smythstoys.com/uk/p/1"))) is kept


@pytest.mark.parametrize("asked,ask,title,price,beside,about", [
    ("Elden Ring Nightreign Collector's Edition PS5", 180, "Elden Ring Nightreign Collector's Edition PS5", 80, {"Platform": "Xbox Series X"}, ""),
    ("Elden Ring Nightreign Collector's Edition PS5", 180, "Elden Ring Nightreign Collector's Edition PS5", 80, {}, "Download code in box, no game disc"),
    ("Pop Mart The Monsters x Coca Cola Series Whole Set", 175, "Pop Mart The Monsters x Coca Cola Series Whole Set", 75, {"Type": "Figures"}, ""),
    ("Pop Mart Mega Space Molly Series 90", 190, "Pop Mart Mega Space Molly Series 90", 70, {}, "")])
def test_what_shops_ask_for_another_edition_is_no_estimate(app, launch, asked, ask, title, price, beside, about):  # noqa: F811
    for n, (shop, host) in enumerate((("Selfridges", "www.selfridges.com"), ("Smyths Toys", "www.smythstoys.com"))):
        for ago in (6, 3):
            app.state.price_history.observe_shop(shop, [{"title": asked, "price": ask + 5 * n, "was": None, "url": f"https://{host}/p/{n}"}], now=datetime.now(timezone.utc) - timedelta(days=ago))
    assert len(app.state.price_history.asks(asked, "Amazon UK")) == 2
    assert priced(app, launch, [], post(title, price, AMAZON, about, **beside)) == []


@pytest.mark.parametrize("title,below,price,sale,worth", [
    ("Pop Mart Labubu Big Into Energy Series Whole Set", "Variant: Single Box", 25, "Pop Mart Labubu Big Into Energy Whole Set of 6 Sealed", 203),
    ("Elden Ring Nightreign Collector's Edition PS5", "Platform: Xbox Series X", 80, "Elden Ring Nightreign Collectors Edition PS5 New Sealed", 233)])
def test_the_hourly_check_prices_no_post_that_contradicts_itself(app, monkeypatch, title, below, price, sale, worth):
    async def quiet(deal, *a, **k):
        return True

    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", quiet)
    backlog, text = app.state.claude_backlog, f"[Embed 1]\nTitle: {title}\nURL: {ARGOS}\nPrice: £{price:.2f}"
    lead = NormalizedLead(guild_name="G", channel_name="online-flips", channel_id="c1", timestamp="2026-12-24T12:00:00+00:00", urls=[ARGOS], canonical_url=ARGOS, dedup_hash="h1", item_fingerprint="f1",
                          unified_text=f"{text}\n{below}")
    assert not backlog.offer(lead, buy_price=price, query=title, est_profit=50)
    assert backlog.offer(lead.model_copy(update={"unified_text": text}), buy_price=price, query=title, est_profit=50)
    with app.state.session_factory() as db:  # one that waited since before
        row = db.query(BacklogLead).one()
        row.raw_text, number = f"{text}\n{below}", row.id
        db.commit()
    comps = [{"price_gbp": worth + 3 * i, "title": sale, "url": f"https://www.ebay.co.uk/itm/11000000{i}"} for i in range(4)]
    assert asyncio.run(backlog.import_valuations({"valuations": [{"id": number, "title": title, "avg_sold_price_gbp": worth, "comps": comps}]}))["deals"] == 0


# ---- postage, keys, the notice ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,size", [
    ("Ninja Foodi 3-in-1 Hand Blender CI100UK", 60, "small"), ("Ninja StaySharp Kitchen Knife Set", 80, "small"), ("Ninja Kitchen Scissors", 15, "small"), ("AeroPress Clear Coffee Maker", 35, "small"),
    ("Hario V60 Coffee Maker", 25, "small"), ("Bodum Chambord French Press Coffee Maker", 25, "small"), ("Le Creuset Stoneware Mini Casserole", 18, "small"), ("Staub Cast Iron Mini Cocotte 10cm", 55, "small"),
    ("Shark ChillPill Personal Fan & Mist", 60, "small"), ("Shark TurboBlade Tower Fan TF200UK", 100, "large"), ("Shark FlexBreeze Pro Mist Portable Fan", 150, "large"),
    ("Le Creuset Cast Iron Round Casserole 28cm", 190, "large"), ("Ninja Foodi Power Blender 3-in-1 CB350UK", 100, "large"), ("De'Longhi Magnifica Evo Coffee Machine", 300, "large")])
def test_what_fits_in_one_hand_is_no_large_parcel(title, price, size):
    assert parcel_size(title, price) == size


def test_names_written_by_an_older_version_are_worked_out_again(app, test_settings, tmp_path):
    settings, title = test_settings.model_copy(update={"version_file_path": str(tmp_path / "data" / "version.json")}), "Creed Aventus Eau de Parfum 50ml"
    assert rekey_products(app.state.session_factory, settings)["prices"] == 0 and (tmp_path / "data" / KEYS_FLAG).exists()
    with app.state.session_factory() as db:  # rolled back for a day: the older version knew no sizes
        db.add_all([PricePoint(key="a", title=title, price_gbp=90, product_key="name:aventus creed"), PricePoint(key="b", title="LEGO 76178", price_gbp=9, product_key="lego:76178")])
        db.commit()
    assert rekey_products(app.state.session_factory, settings)["prices"] == 1
    assert PriceHistory(app.state.session_factory).fill_in_keys() == 1
    with app.state.session_factory() as db:
        assert {p.product_key for p in db.query(PricePoint)} == {product_key(title), "lego:76178"}
    assert rekey_products(app.state.session_factory, settings)["prices"] == 0


def test_the_notice_of_a_limited_edition_has_its_code_and_no_empty_page(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post("Metroid Prime 4: Beyond Collector's Edition Nintendo Switch 2", 89.99, "https://store.nintendo.co.uk/en/metroid-prime-4", "Pre-order now. Use code BEYOND10 at checkout",
                    **{"Old Price": "£89.99"}))
    hit, = told
    assert hit.source == "limited" and hit.codes == ("BEYOND10",)
    assert f"{CODES_LABEL}: BEYOND10" in hit_alert(hit)[1] and "check what other sellers ask" in hit_alert(hit)[1]
    assert "LH_Sold" not in ebay_on_sale_url(hit.term) and "LH_ItemCondition=1000" in ebay_on_sale_url(hit.term)


def test_the_limited_notice_links_to_what_is_on_sale_now(app, monkeypatch):
    sent = []

    async def take(*a, **k):
        sent.append(k)
        return True

    from app.services.watchlist import WatchHit
    from test_matching_fixes import NINTENDO
    monkeypatch.setattr("app.main.send_user_alert", take)
    with app.state.session_factory() as db:
        from app.models import User
        user = db.query(User).first().id
    for source in ("limited", "auto"):
        hit = WatchHit(item_id=0, user_id=user, term="Metroid Prime 4 Collector's Edition", target_price_gbp=None, title="Metroid Prime 4 Collector's Edition", price_gbp=89.99, was_price_gbp=None,
                       url=NINTENDO + "x", shop="Nintendo", channel_name="uk", source=source, note="No sales yet, value unknown", cart_url="https://store.nintendo.co.uk/cart/1:1")
        assert asyncio.run(app.state.worker_pool.new_release.notify(hit))
    assert [label for label, _ in sent[0]["links"]][:3] == ["Checkout", "Buy", "eBay now"] and [label for label, _ in sent[1]["links"]][:3] == ["Checkout", "Buy", "eBay sold"]
