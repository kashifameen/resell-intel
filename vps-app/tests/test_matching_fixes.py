"""What an independent review of the resell lanes found in the matching, the valuation and the lane rules (25 Dec 2026)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import BacklogLead, Deal, Raffle
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import lanes
from app.services.alert_tier import alert_tier
from app.services.claude_backlog import is_backlog_junk
from app.services.edition_guard import other_edition, undecided
from app.services.monitor_embed import MonitorPost, retailer_name
from app.services.new_release import KEPT_FOR_COLLECTORS, LIMITED_A_DAY, is_limited_release
from app.services.postage import parcel_size
from app.services.prefilter import opens_reserve
from app.services.product_key import comparable
from app.services.same_item import agreeing, is_same_item
from test_limited_preorders import heard
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)

WAYLAND, ELEMENT, STONES = "https://www.waylandgames.co.uk/p/1", "https://elementgames.co.uk/p/2", "https://www.waterstones.com/product/"
ARGOS = "https://www.argos.co.uk/product/1234567"


def post(title, price, url=ARGOS, about="", **fields):
    fields = {"Price": f"£{price:.2f}", "Old Price": f"£{price * 2:.2f}", **fields}
    return IngestPayload(guild_name="G", channel_name="online-flips", channel_id="9", message_id="1", timestamp="", embeds=[EmbedPayload(
        title=title, url=url, description=about, image_url="", fields=[EmbedFieldPayload(name=k, value=v) for k, v in fields.items()])])


def sales(*rows):
    """(price, how many, title), each a little dearer than the one before."""
    titles = [(price * (1 + i / 50), title) for price, n, title in rows for i in range(n)]
    return [SoldCompItem(marketplace="eBay UK", title=title, price_gbp=round(price, 2), condition="Brand New", url=f"https://www.ebay.co.uk/itm/44{i:010d}",
                         sold_date=f"{datetime.now(timezone.utc) - timedelta(days=1 + i % 20):%d %b %Y}") for i, (price, title) in enumerate(titles)]


def same(title, sale):
    return is_same_item(title, SoldCompItem(title=sale, price_gbp=50, condition="Brand New"))


def deals(app):
    with app.state.session_factory() as db:
        return [(d.title, alert_tier(d).name, d.avg_sold_price_gbp) for d in db.execute(select(Deal).order_by(Deal.ingested_at)).scalars()]


# ---- which lane a post belongs to ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,url", [
    ("Magic: The Gathering Final Fantasy Collector Booster Box", WAYLAND), ("One Piece OP-13 Booster Box", ELEMENT), ("Riftbound Origins Booster Box", WAYLAND),
    ("Flesh and Blood High Seas Booster Box", WAYLAND), ("Disney Lorcana Fabled Illumineer's Trove", WAYLAND), ("2x Final Fantasy Collector Booster Box", WAYLAND),
    ("Star Wars Unlimited Secrets of Power Booster Box", ELEMENT), ("Yu-Gi-Oh! Rarity Collection First Edition Booster Box", ""),
    ("Magic The Gathering Universes Beyond Warhammer 40,000 Commander Deck Set", "")])
def test_a_sealed_card_box_belongs_to_no_lane_whoever_sells_it(title, url):
    assert lanes.held_lane(title, url) == "" and lanes.why_not_worth(title, 100, None, url) == ""
    assert opens_reserve(title, url) == opens_reserve(title)


@pytest.mark.parametrize("title,url", [("Catan Seafarers Expansion", STONES), ("Paddington Bear Large Soft Toy", STONES), ("Remarkable Paper Pro Tablet", STONES),
                                       ("Star Wars Legion Clone Wars Core Set", ELEMENT), ("Marvel Crisis Protocol Core Set", WAYLAND), ("Bandai Gundam Perfect Grade Unicorn 1/60", WAYLAND)])
def test_a_shop_that_sells_all_sorts_does_not_refuse_what_names_no_lane(title, url):
    assert lanes.held_lane(title, url)  # still held to the lane's few searches
    assert lanes.why_not_worth(title, 60, None, url) == ""


def test_the_shop_still_says_what_an_ordinary_book_or_box_is():
    book = "https://www.waterstones.com/book/iron-flame/rebecca-yarros/9780349437033"
    assert lanes.why_not_worth("Iron Flame by Rebecca Yarros", 25, None, book) == lanes.NO_EDGE
    assert lanes.why_not_worth("Iron Flame by Rebecca Yarros Hardback", 25, None, STONES) == lanes.NO_EDGE
    assert lanes.why_not_worth("Warhammer 40k Combat Patrol: Necrons", 80, None, WAYLAND) == lanes.NO_EDGE
    assert lanes.why_not_worth("Leviathan Dreadnought", 80, None, "https://www.warhammer.com/en-GB/shop/x") == lanes.NO_EDGE


@pytest.mark.parametrize("title", [
    "Cricut Explore 3 Cutting Machine with Smart Vinyl", "Cricut Maker 4 + Vinyl Starter Bundle", "LPS Littlest Pet Shop Generation 7 Collector Set", "LPS Collector Pet Pack",
    "Monster High Skullector Doll The Monsters Bride of Frankenstein", "Barbie Signature Molly Doll", "American Girl Molly Doll"])
def test_a_lane_word_in_the_name_of_other_goods_is_no_lane(title):
    assert not lanes.lanes(title)


@pytest.mark.parametrize("title,lane", [
    ("Barbie The Album Vinyl LP", lanes.VINYL), ("Pink Floyd The Wall 2 LPs", lanes.VINYL), ("Pop Mart Mega Space Molly 400%", lanes.POPMART), ("Space Molly 1000%", lanes.POPMART),
    ("The Monsters Tasty Macarons Series Blind Box", lanes.POPMART), ("Magic: The Gathering The Visual Guide Hardback", lanes.BOOK), ("One Piece Box Set 1 Paperback", lanes.BOOK),
    ("Yu-Gi-Oh! Early Days Collection Nintendo Switch", lanes.GAME)])
def test_a_lane_keeps_what_is_its_own(title, lane):
    assert lanes.lane_of(title) == lane


def test_a_long_number_in_a_title_does_not_stop_the_app():
    started = time.perf_counter()
    is_backlog_junk("Title: Dyson vacuum " + "1" * 560 + " - filter")
    lanes.never_worth("Dyson vacuum " + "1" * 3000 + " - filter", 40)
    assert time.perf_counter() - started < 0.1  # half a second and more before


# ---- which sales show what it is worth --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,sale,worth", [
    ("Stanley Quencher H2.0 FlowState Tumbler 40oz", 25, "Stanley Quencher H2.0 FlowState Tumbler 40oz by Lainey Wilson New", 82),
    ("Beats Studio Pro Wireless Headphones", 130, "Beats Studio Pro Wireless Headphones by Kim Kardashian New Sealed", 265),
    ("Barbour Beadnell Waxed Jacket Olive", 130, "Barbour Beadnell Waxed Jacket Olive by Alexa Chung New With Tags", 255),
    ("The Name of the Wind Hardback Patrick Rothfuss", 90, "The Name of the Wind Patrick Rothfuss Hardback by Centipede Press", 250),
    ("Hollow Knight Silksong Nintendo Switch", 24, "Hollow Knight + Hollow Knight Silksong Nintendo Switch New", 78),
    ("Jimmy Choo Eau de Parfum 100ml", 28, "Jimmy Choo Mens EDP 100ml New Sealed", 74),
    ("Pop Mart Hirono Echo Series Whole Set", 95, "Pop Mart Hirono Echo Sealed Carton", 250),
    ("Pop Mart Labubu Pin For Love Series Whole Set", 196, "Labubu Pin For Love Whole Set of 28 Sealed", 330),
    ("Pop Mart Labubu Big Into Energy Series Whole Set", 105, "Pop Mart Labubu Big Into Energy Sealed Case of 12", 215),
    ("Pop Mart The Monsters x Coca Cola Series Whole Set", 160, "Pop Mart Labubu Coca Cola Vinyl Face Plush Whole Set Sealed", 330),
    ("Throne of Glass Box Set by Sarah J. Maas", 48, "Throne of Glass Hardback Box Set Sarah J Maas New Sealed", 125)])
def test_a_dearer_edition_never_sets_the_price_of_the_plain_one(app, launch, title, price, sale, worth):  # noqa: F811
    alerts, _, _ = launch(sales((worth, 5, sale)), post(title, price))
    assert alerts == [] and deals(app) == []


@pytest.mark.parametrize("title,price,sale,worth", [
    ("LEGO Icons Orchid Plant 10311 Gift Set for Adults", 25, "LEGO Icons Orchid 10311 New Sealed", 78),
    ("2025 Topps Chrome Formula 1 Hobby Box", 150, "2025 Topps Chrome F1 Hobby Box Guaranteed Autograph Sealed", 290),
    ("2025 Topps Chrome Formula 1 Hobby Box", 150, "2025 Topps Chrome Formula 1 Hobby Box 1 Autograph Sealed", 290),
    ("Pokemon TCG Charizard ex Premium Collection", 25, "Pokemon TCG Charizard ex Premium Collection Gift Set New Sealed", 78),
    ("Dior Sauvage Eau de Parfum 100ml", 40, "Dior Sauvage EDP 100ml Mens New Sealed", 95),
    ("Throne of Glass Hardback Box Set by Sarah J. Maas", 48, "Throne of Glass Hardback Box Set Sarah J Maas New Sealed", 125)])
def test_what_says_nothing_new_costs_no_deal(app, launch, title, price, sale, worth):  # noqa: F811
    alerts, _, _ = launch(sales((worth, 5, sale)), post(title, price))
    assert len(alerts) == 1 and [tier for _, tier, _ in deals(app)] == ["high"]


@pytest.mark.parametrize("title,sale", [
    ("Dune Frank Herbert Hardback", "Dune Frank Herbert Hardback by Centipede Press"), ("American Gods Neil Gaiman Hardback", "American Gods Neil Gaiman Hardback by Hill House"),
    ("Emma Jane Austen Hardback", "Emma Jane Austen Hardback by Coralie Bickford-Smith"), ("Fourth Wing Hardback", "Fourth Wing Hardback by Dymocks"),
    ("Babel R.F. Kuang Hardback", "Babel RF Kuang Hardback by Juniper"), ("Harry Potter and the Goblet of Fire Hardback", "Harry Potter and the Goblet of Fire Jim Kay Hardback New"),
    ("Coraline Hardback", "Coraline Hardback Neil Gaiman Dave McKean"),
    ("God of War Ragnarok PS5", "God of War + God of War Ragnarok PS5"), ("Hades 2 Nintendo Switch", "Hades and Hades 2 Nintendo Switch"),
    ("Red Dead Redemption 2 PS4", "Red Dead Redemption & Red Dead Redemption 2 PS4"), ("Dune Messiah Frank Herbert Folio Society", "Folio Society Dune + Dune Messiah Frank Herbert"),
    ("Coach Eau de Parfum 90ml", "Coach Mens EDP 90ml"), ("Dolce & Gabbana Devotion Eau de Parfum 100ml", "Dolce & Gabbana Devotion EDP 100ml For Men")])
def test_who_printed_it_a_second_game_and_the_other_scent_are_another_product(title, sale):
    assert not same(title, sale) and not same(sale, title)


def test_two_games_are_not_compared_with_one():
    both, one = "God of War + God of War Ragnarok PS5", "God of War Ragnarok PS5"
    assert other_edition(both, one) and not comparable(both, one) and not comparable(one, both)  # (another shop's price for the one)


@pytest.mark.parametrize("title,sale", [
    ("Dungeon Crawler Carl by Matt Dinniman (Hardback)", "Dungeon Crawler Carl Matt Dinniman Hardback New"), ("Dungeon Crawler Carl Hardback", "Dungeon Crawler Carl Hardback by Matt Dinniman"),
    ("Chanel Coco Mademoiselle Eau de Parfum 100ml", "Chanel Coco Mademoiselle EDP 100ml Womens"), ("Creed Aventus Eau de Parfum 100ml", "Creed Aventus EDP 100ml Mens Sealed"),
    ("Hollow Knight Silksong Nintendo Switch", "Hollow Knight Silksong Nintendo Switch New & Sealed"), ("Beauty and the Beast Hardback", "Beauty and the Beast Hardback New")])
def test_the_writer_and_the_usual_words_still_say_nothing_new(title, sale):
    assert same(title, sale)


def _two_bindings(name):
    return sales((108, 5, f"{name} Hardback Box Set Sarah J Maas New Sealed"), (36, 6, f"{name} Paperback Box Set Sarah J Maas New"))


@pytest.mark.parametrize("title,name", [
    ("A Court of Thorns and Roses (ACOTAR) Box Set by Sarah J. Maas", "A Court of Thorns and Roses"), ("A Court of Thorns and Roses Box Set by Sarah J. Maas", "ACOTAR"),
    ("Throne of Glass (TOG) Box Set by Sarah J. Maas", "Throne of Glass"), ("Throne of Glass Box Set by Sarah J. Maas", "Throne of Glass")])
def test_a_short_name_does_not_hide_that_the_sales_are_of_two_bindings(title, name):
    sold = _two_bindings(name)
    assert undecided(title, [s.title for s in sold]) == "binding" and agreeing(title, sold) == []


def test_what_every_sale_says_and_the_post_does_not_is_asked_for():
    assert undecided("Iron Flame by Rebecca Yarros", ["Iron Flame Rebecca Yarros Hardback"] * 3) == "binding"
    assert not undecided("Iron Flame by Rebecca Yarros", ["Iron Flame Rebecca Yarros Hardback", "Iron Flame Rebecca Yarros Hardback New", "Iron Flame Rebecca Yarros"])
    assert not undecided("Iron Flame by Rebecca Yarros Hardback", ["Iron Flame Rebecca Yarros Hardback"] * 3)
    assert undecided("Pop Mart Labubu Have A Seat Series", ["Labubu Have A Seat Vinyl Plush Pendant New"] * 3) == "form"
    assert not undecided("Pop Mart Labubu Have A Seat Vinyl Plush Pendant Blind Box", ["Labubu Have A Seat Vinyl Plush Pendant Blind Box"] * 3)
    assert undecided("Pop Mart Dimoo World Series Whole Set", ["Dimoo World Whole Set of 12"] * 3) == "how many"
    assert not undecided("Pop Mart Dimoo World Series Whole Set of 12", ["Dimoo World Whole Set of 12"] * 3)
    assert not undecided("Pop Mart Dimoo World Series Whole Set", ["Dimoo World Whole Set of 6"] * 3)


def test_a_gift_set_and_a_signature_still_count_where_they_mean_something():
    assert other_edition("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml Gift Set") and other_edition("ghd Air Hair Dryer", "ghd Air Hair Dryer Gift Set with Brush")
    assert other_edition("2025 Topps Chrome F1 Hobby Box", "2025 Topps Chrome F1 Hobby Box signed by Lando Norris")
    assert other_edition("Funko Pop Batman 01", "Funko Pop Batman 01 autographed")


# ---- what the post says beside its title --------------------------------------------------------------------------------------------------
CREED, IRON, TOPPS = "Creed Aventus Eau de Parfum 100ml", "Iron Flame by Rebecca Yarros", "Topps Chrome Premier League 2025/26 Hobby Box"
LABUBU, ACOTAR = "Pop Mart Labubu Big Into Energy Series Whole Set", "A Court of Thorns and Roses Box Set by Sarah J. Maas"


@pytest.mark.parametrize("title,price,sale,worth,where", [
    (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"Size": "50ml"}), (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"Type": "Tester"}),
    (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"about": "Unboxed tester, no cap"}), (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"about": "Tester, plain white box"}),
    (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"url": "https://www.boots.com/creed-aventus-edp-50ml-10236548"}),
    (IRON, 30, "Iron Flame Rebecca Yarros Hardback Sprayed Edges New", 92, {"Format": "Paperback"}), (IRON, 30, "Iron Flame Rebecca Yarros New", 92, {"Format": "Paperback"}),
    (IRON, 30, "Iron Flame Rebecca Yarros Hardback New", 92, {"about": "Paperback, 640 pages"}),
    (ACOTAR, 35, "A Court of Thorns and Roses Hardback Box Set Sarah J Maas New", 108, {"url": "https://www.waterstones.com/book/x/sarah-j-maas/paperback/9781526657077"}),
    ("Olivia Rodrigo - GUTS LP", 25, "Olivia Rodrigo GUTS LP Vinyl New Sealed", 82, {"Format": "CD"}),
    ("Elden Ring Collector's Edition PS5", 60, "Elden Ring Collector's Edition PS5 New Sealed", 160, {"about": "Download code in box, no game disc"}),
    (LABUBU, 80, "Pop Mart Labubu Big Into Energy Whole Set Sealed", 160, {"Variant": "Single Box"}), (TOPPS, 100, f"{TOPPS} Sealed", 260, {"Variant": "Hobby Pack"}),
    ("Jellycat Bashful Beige Bunny Medium", 25, "Jellycat Bashful Beige Bunny Medium BNWT", 88, {"url": "https://www.jellycat.com/bashful-beige-bunny-small-bas6b/"}),
    ("Le Creuset Signature Round Casserole Volcanic", 100, "Le Creuset Signature Round Casserole Volcanic 28cm New", 250, {"Size": "18cm"})])
def test_what_stands_beside_the_title_counts(app, launch, title, price, sale, worth, where):  # noqa: F811
    alerts, _, _ = launch(sales((worth, 5, sale)), post(title, price, **where))
    assert alerts == [] and deals(app) == []


@pytest.mark.parametrize("title,price,sale,worth,where,called", [
    (CREED, 110, "Creed Aventus EDP 100ml New Sealed", 225, {"Size": "100ml", "about": "Comes with a free tester. Also in 50ml"}, CREED),
    ("Creed Aventus Eau de Parfum", 110, "Creed Aventus EDP 100ml New Sealed", 225, {"Size": "100ml"}, CREED),  # it says it, only not in the title
    (IRON, 30, "Iron Flame Rebecca Yarros Hardback New", 92, {"Format": "Hardback"}, f"{IRON} Hardback"),
    (f"{IRON} Hardback", 30, "Iron Flame Rebecca Yarros Hardback New", 92, {"about": "Hardback. Also available in paperback"}, f"{IRON} Hardback"),
    ("Elden Ring Collector's Edition PS5", 60, "Elden Ring Collector's Edition PS5 New Sealed", 160, {"about": "With steelbook, and a download code for the soundtrack"}, "Elden Ring Collector's Edition PS5"),
    (TOPPS, 100, f"{TOPPS} Sealed", 260, {"Variant": "Hobby Box (20 packs)"}, TOPPS), ("LEGO Icons Orchid 10311", 25, "LEGO Icons Orchid 10311 New Sealed", 78, {"Size": "Small"}, "LEGO Icons Orchid 10311")])
def test_what_agrees_with_the_title_costs_no_deal(app, launch, title, price, sale, worth, where, called):  # noqa: F811
    alerts, _, _ = launch(sales((worth, 5, sale)), post(title, price, **where))
    assert len(alerts) == 1 and [(name, tier) for name, tier, _ in deals(app)] == [(called, "high")]


def test_only_its_own_embed_is_read(app, launch):  # noqa: F811
    payload = post(CREED, 110)
    payload.embeds.append(post("Creed Aventus Eau de Parfum 50ml", 80, Size="50ml", Type="Tester").embeds[0])
    alerts, _, _ = launch(sales((225, 5, "Creed Aventus EDP 100ml New Sealed")), payload)
    assert len(alerts) == 1


# ---- answered from memory -----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("first,paid,worth,then,price,where", [
    ("Throne of Glass Hardback Box Set by Sarah J. Maas", 70, 140, "Throne of Glass Box Set by Sarah J. Maas", 48, {"url": "https://www.waterstones.com/book/x/sarah-j-maas/paperback/9781526657077"}),
    ("Throne of Glass Hardback Box Set by Sarah J. Maas", 70, 140, "Throne of Glass Box Set by Sarah J. Maas", 48, {}),
    ("God of War + God of War Ragnarok PS5", 35, 95, "God of War Ragnarok PS5", 30, {}), (CREED, 110, 225, CREED, 60, {"Size": "50ml"}), (CREED, 110, 225, CREED, 60, {"about": "Tester, no box"})])
def test_a_stored_price_is_not_copied_to_another_edition(app, launch, first, paid, worth, then, price, where):  # noqa: F811
    launch(sales((worth, 5, first.replace(" by", "") + " New")), post(first, paid))
    assert len(deals(app)) == 1
    again = post(then, price, **{"url": "https://www.johnlewis.com/p1", **where})
    again.message_id = "2"
    alerts, _, _ = launch([], again)
    assert len(alerts) == 1 and len(deals(app)) == 1


def test_a_stored_price_is_still_used_for_the_same_thing(app, launch):  # noqa: F811
    launch(sales((225, 5, "Creed Aventus EDP 100ml New Sealed")), post(CREED, 110))
    again = post(CREED, 95, "https://www.johnlewis.com/p1", Size="100ml")
    again.message_id = "2"
    searched = len(launch.queries)
    alerts, _, _ = launch([], again)
    assert len(alerts) == 2 and len(launch.queries) == searched and [worth for _, _, worth in deals(app)] == [deals(app)[0][2]] * 2


@pytest.mark.parametrize("radar,rrp,worth,title,price,same_thing", [
    ("Warhammer Combat Patrol: Space Marines", 105, 190, "Warhammer 40k Combat Patrol: Chaos Space Marines", 80, False),
    ("Pokemon Phantasmal Flames Pokemon Center ETB", 55, 140, "Pokemon TCG Phantasmal Flames ETB", 50, False),
    ("Pokemon Phantasmal Flames ETB", 55, 140, "Pokemon TCG Phantasmal Flames ETB", 50, True),
    ("Pop Mart Labubu Big Into Energy Series Whole Set", 105, 260, "POP MART The Monsters Labubu Big Into Energy Series Whole Set", 100, True)])
def test_the_radars_guess_is_for_that_product_only(app, launch, radar, rrp, worth, title, price, same_thing):  # noqa: F811
    with app.state.session_factory() as db:
        db.add(Raffle(title=radar, status="open", source="radar", recommendation="enter", retail_price_gbp=rrp, est_resale_low_gbp=worth, est_resale_high_gbp=worth + 20))
        db.commit()
    launch([], post(title, price, "https://www.smythstoys.com/uk/p/1"))
    assert bool(deals(app)) is same_thing


# ---- the hourly check -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,about,price,sale,worth,kept", [
    ("Jellycat Bashful Bunny Beige Medium", "", 25, "Jellycat Bashful Luxe Bunny Luna Medium", 90, False), ("Pop Mart Labubu Big Into Energy Series Whole Set", "", 100, "Pop Mart Labubu Have A Seat Whole Set", 290, False),
    ("Atmosphere by Taylor Jenkins Reid", "Format: Paperback", 10, "Atmosphere Taylor Jenkins Reid Hardback", 60, False),
    ("Jellycat Bashful Bunny Beige Medium", "", 25, "Jellycat Medium Bashful Beige Bunny BNWT", 90, True), ("LEGO Icons Orchid 10311 Gift Set", "", 25, "LEGO 10311 Orchid New Sealed", 80, True),
    ("Ninja Blast Portable Blender BC151UKNV 530ml", "", 20, "Ninja Blast BC151UKNV Portable Blender New", 70, True)])
def test_a_valuation_of_the_hourly_check_is_held_to_the_name(app, monkeypatch, title, about, price, sale, worth, kept):
    async def quiet(deal, *a, **k):
        return True

    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", quiet)
    backlog = app.state.claude_backlog
    lead = NormalizedLead(guild_name="G", channel_name="online-flips", channel_id="c1", timestamp="2026-12-24T12:00:00+00:00", urls=[ARGOS], canonical_url=ARGOS, dedup_hash="h1", item_fingerprint="f1",
                          unified_text=f"[Embed 1]\nTitle: {title}\nURL: {ARGOS}\n{about}\nPrice: £{price:.2f}")
    assert backlog.offer(lead, buy_price=price, query=title, est_profit=50)
    with app.state.session_factory() as db:
        row = db.query(BacklogLead).one().id
    comps = [{"price_gbp": worth + 3 * i, "title": sale, "url": f"https://www.ebay.co.uk/itm/11000000{i}"} for i in range(4)]
    done = asyncio.run(backlog.import_valuations({"valuations": [{"id": row, "title": title, "avg_sold_price_gbp": worth, "comps": comps}]}))
    assert done["deals"] == int(kept)


# ---- the notice of a limited edition, and the postage ------------------------------------------------------------------------------------
HMV, NINTENDO, BOOKS = "https://hmv.com/store/", "https://store.nintendo.co.uk/en/", "https://www.waterstones.com/book/"


def _limited(title, url):
    return is_limited_release(MonitorPost(title=title, product_url=url, retailer=retailer_name(url), price=60.0), "Pre-order now", checked=False)


@pytest.mark.parametrize("title,url", [
    ("Philips Hue Dimmer Switch Special Edition", ARGOS), ("Loungefly Disney Stitch Limited Edition Mini Backpack", HMV + "x"), ("HyperX Limited Edition Mechanical Keyboard Red Switch", ARGOS),
    ("DJI 4K Limited Edition Drone", ARGOS), ("GoPro 4K Special Edition Bundle", ARGOS), ("Samsung 4K TV Special Edition 55 inch", ARGOS), ("Moleskine Limited Edition Notebook Harry Potter", BOOKS + "x"),
    ("Wicked Limited Edition Water Bottle", HMV + "x"), ("Seagate Game Drive for Xbox Special Edition 2TB", ARGOS), ("Turtle Beach Rematch Controller Nintendo Switch 2 Special Edition", ARGOS),
    ("Crosley Vinyl Record Player Limited Edition", HMV + "x"), ("Vinyl Record Storage Special Edition", HMV + "x"), ("Super Mario Watch Limited Edition", NINTENDO + "x"), ("Jellycat Limited Edition Gift Bag", "https://www.selfridges.com/x"),
    ("Numbered Bookends Special Edition", BOOKS + "x"), ("Paperblanks Special Edition Diary 2027 Book", BOOKS + "x"), ("Wicked Limited Edition Ornament", HMV + "x")])
def test_ordinary_goods_are_no_limited_release(title, url):
    assert not _limited(title, url)


@pytest.mark.parametrize("title,url", [
    ("Metroid Prime 4 Beyond Collector's Edition Nintendo Switch 2", NINTENDO + "x"), ("Xenoblade Chronicles X Limited Edition", NINTENDO + "x"), ("Game & Watch: The Legend of Zelda Limited Edition", NINTENDO + "x"),
    ("Watch Dogs Legion Collector's Edition PS5", "https://www.game.co.uk/x"), ("God of War Limited Edition DualSense Wireless Controller", "https://direct.playstation.com/en-gb/x"),
    ("The Thing 4K Ultra HD Limited Edition", HMV + "film/x"), ("Night Watch Signed Edition Hardback", BOOKS + "x"), ("The Notebook Nicholas Sparks Signed Edition Hardback", BOOKS + "x"),
    ("Onyx Storm Signed Edition Hardback with bookmark", BOOKS + "x"), ("Oasis Definitely Maybe Limited Edition Picture Disc Vinyl", HMV + "x")])
def test_a_limited_release_is_still_one(title, url):
    assert _limited(title, url)


def test_ordinary_editions_never_use_up_the_day_of_the_collectors(app, launch, monkeypatch):  # noqa: F811
    told, names = heard(app, monkeypatch), ("Babel", "Yellowface", "Circe", "Piranesi", "Tress", "Heartless")
    for n, name in enumerate(names):
        one = post(f"{name} Signed Numbered Edition Hardback", 30, f"{BOOKS}{n}", "Pre-order", **{"Old Price": "£30.00"})
        one.message_id = str(n)
        launch([], one)
    assert len(told) == LIMITED_A_DAY - KEPT_FOR_COLLECTORS == 4
    launch([], post("Metroid Prime 4 Beyond Collector's Edition Nintendo Switch 2", 110, NINTENDO + "metroid-prime-4", "Pre-order", **{"Old Price": "£110.00"}))
    assert len(told) == 5 and "Metroid" in told[-1].title


@pytest.mark.parametrize("title,price,size", [
    ("Ninja SLUSHi Professional Frozen Drink Maker FS301UK", 180, "large"), ("Ninja CREAMi NC300UK with 3 Tubs", 150, "large"), ("Shark TurboBlade Tower Fan TF200UK", 100, "large"),
    ("Shark Stratos Anti Hair Wrap Pet Pro Upright NZ860UKT", 200, "large"), ("Dyson V15 Detect Absolute", 400, "large"), ("Sage Bambino Plus Espresso Machine with Milk Frother", 300, "large"),
    ("Le Creuset Signature Cast Iron Round Casserole 28cm", 200, "large"), ("Jellycat Bashful Beige Bunny Really Big", 80, "large"), ("Warhammer 40,000: Leviathan", 150, "medium"),
    ("Warhammer The Horus Heresy: Age of Darkness", 180, "medium"), ("Warhammer 40,000 Battleforce: Space Marines", 125, "medium"), ("The Wheel of Time Complete Hardback Box Set 14 Books", 90, "medium"),
    ("The Beatles in Mono 14LP Vinyl Box Set", 200, "medium"), ("Pop Mart MEGA Labubu 1000%", 500, "medium"),
    ("Ninja Blast Portable Blender BC151UKNV", 40, "small"), ("Ninja CREAMi Deluxe Pints 4 Pack", 25, "small"), ("Shark FlexStyle Air Styler HD440UK", 150, "small"), ("Shark PowerDetect Filter Kit", 20, "small"),
    ("Dyson Supersonic Hair Dryer Hot Pink", 250, "medium"), ("Leviathan Wakes James S.A. Corey Hardback", 15, "small"), ("Radiohead OK Computer 2LP Vinyl", 30, "small"), ("Jellycat Bashful Beige Bunny Medium", 25, "small"),
    ("A Court of Thorns and Roses Paperback Box Set", 30, "small"), ("Ninja Gaiden 4 PS5", 40, "large_letter")])
def test_heavy_things_are_priced_with_a_heavy_label(title, price, size):
    assert parcel_size(title, price) == size
