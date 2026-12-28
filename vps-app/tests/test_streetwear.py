"""Sneakers and streetwear (user, 28 Dec 2026: "Don't drop anything from now on, populate all sections if they have good resell value").

They were left out until then, whatever they sold for: Palace and Oakley's drop of 26 Dec stood in two channels that nobody read. All
posts are invented, in the words and layout of the monitors. No test asks eBay, a shop or the AI."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text as sql

from app.database import _open_shoe_channels
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, SoldCompItem
from app.services import auctions, streetwear
from app.services.channel_picker import score_channel
from app.services.demand import KEEP_DAYS, Demand, is_order_log, order_name
from app.services.drop_calendar import read_entry
from app.services.lanes import NO_EDGE, SNEAKERS, STREETWEAR, lane_of, why_not_worth
from app.services.model_check import caution
from app.services.normalizer import classify_deal_category, normalize_ingest_payload, why_excluded
from app.services.postage import parcel_size
from app.services.product_key import comparable, product_key
from app.services.same_item import agreeing, search_words
from app.services.search_guard import NEW_LANES, SearchGuard
from app.services.shop_list import known_shop
from app.services.watchlist import hit_alert
from test_hobby_boxes import launch, sale  # noqa: F401  (the fixture that lets the worker have a post)

DSM = "https://shop.doverstreetmarket.com/products/"
FLEECE, TODAY = "Palace - Men's Oakley Fleece - (Black Camo)", date(2026, 12, 28)


def post(title, url, price="£198.00", channel="dsml", n=1, was="", **fields):
    fields = {"Price": price, **({"Was": was} if was else {}), **fields}
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="77", category_name="🔔SNEAKER MONITORS HUB🔔", message_id=str(n), timestamp="",
                         embeds=[EmbedPayload(title=title, url=url, fields=[EmbedFieldPayload(name=k, value=v) for k, v in fields.items()])])


def order(name, channel="cybersole-checkout-log", n=1):
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="78", category_name="🔔SNEAKER MONITORS HUB🔔", message_id=str(n), timestamp="", content="<@123> cooked",
                         embeds=[EmbedPayload(title="Successful Checkout!", fields=[EmbedFieldPayload(name="Product", value=name), EmbedFieldPayload(name="Size", value="UK 9")])])


# ---- what it is ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,lane", [
    (FLEECE, STREETWEAR), ("Supreme®/Umbro® Reversible Track Jacket", STREETWEAR), ("Palace Oakley Scar Sunglasses", STREETWEAR), ("Nike Kobe VI Protro 'Coals'", SNEAKERS),
    ("New Balance 990v6 Grey", SNEAKERS), ("Travis Scott x Air Jordan 1 Low OG Velvet Brown", SNEAKERS),
    # what only sounds like it
    ("Samsung 990 PRO 2TB NVMe M.2 SSD", ""), ("Acer 49\" Predator X49 OLED 240Hz Gaming Monitor", ""), ("Cloud Nine The Original Iron Hair Straightener", ""), ("Philips Lumea IPL 9900 Series BRP958/00", ""),
    ("Magic: The Gathering | Marvel's Spider-Man Commander Deck", ""), ("One Piece ST-37 Starter Deck Sealed", ""), ("Star Wars The Black Series Darth Vader Helmet", ""), ("Upper Deck Marvel Metal Universe Hobby Box", ""),
    ("Reebok GX40 Cross Trainer", ""), ("Hand-numbered edition of 1500", ""), ("Hydro Flask Micro Hydro 6.7oz", ""), ("Ray-Ban Meta Wayfarer Smart Glasses", ""), ("Star Wars Stormtrooper Socks 3 Pack", ""),
    ("Hot Wheels x Nike Air Max Delivery Van", ""), ("Pokemon Elite Trainer Box", ""),
])
def test_what_is_a_shoe_or_a_garment(title, lane):
    assert (lane_of(title) if lane_of(title) in (SNEAKERS, STREETWEAR) else "") == lane


def test_the_goods_of_a_labels_own_shop_get_its_name_and_the_style_code_joins_the_title():
    assert streetwear.titled("TRI-FERG HOOD BLACK", "https://shop.palaceskateboards.com/products/x") == "Palace TRI-FERG HOOD BLACK"
    assert streetwear.titled("Palace TRI-FERG HOOD", "https://shop.palaceskateboards.com/products/x") == "Palace TRI-FERG HOOD"
    assert streetwear.titled("Nike Kobe 6 Protro", "https://www.nike.com/gb/t/kobe-6-protro-shoes/IO6261-001") == "Nike Kobe 6 Protro IO6261-001"
    assert streetwear.titled("Air Jordan 4 Retro White Cement", "https://a.co.uk/p/1", [("SKU", "`FV5029-100`")]) == "Air Jordan 4 Retro White Cement FV5029-100"
    assert streetwear.titled("LEGO 76178 Daily Bugle", "https://www.lego.com/x", [("SKU", "FV5029-100")]) == "LEGO 76178 Daily Bugle"
    lead, why = normalize_ingest_payload(post("TRI-FERG HOOD BLACK", "https://shop.palaceskateboards.com/products/tri-ferg", "£138.00", "palace-uk"))
    assert why is None and "Palace TRI-FERG HOOD BLACK" in lead.unified_text


# ---- worth a search? ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title", [
    FLEECE, "Supreme®/Umbro® Reversible Track Jacket", "Supreme Box Logo Hooded Sweatshirt Black", "Nike Kobe 6 Protro 'Coals'", "Nike Mind 001 Mules Black", "Travis Scott x Air Jordan 1 Low OG Velvet Brown",
    "Air Jordan 4 Retro 'White Cement'", "Air Jordan 1 Retro High OG 'Shattered Backboard'", "Nike SB Dunk Low 'Jarritos'", "Corteiz x Nike Shox R419 Black Widow", "LorenzOG x Nike Air Max 95",
])
def test_what_usually_sells_above_the_shops_price_is_looked_at(title):
    assert streetwear.edge(title) and why_not_worth(title, 150.0, "", None) == ""


@pytest.mark.parametrize("title", [
    "adidas Originals Samba OG Shoes Black", "Nike Dunk Low Panda", "New Balance 9060 Sea Salt", "Nike Tech Fleece Hoodie Black", "Palace Joggers Black", "Kith Classic Tee", "Air Jordan 4 Retro GS 'White Cement'",
    "Palace Oakley Fleece Replica", "The North Face 1996 Retro Nuptse Jacket Black", "Barbour Bedale Wax Jacket Olive",
])
def test_ordinary_shoes_and_clothes_get_no_search(title):
    assert streetwear.edge(title) == "" and why_not_worth(title, 100.0, "", None)


def test_laces_are_no_shoes():
    assert not streetwear.edge("Nike Air Jordan 4 Laces White Cement") and why_excluded("Title: Nike Air Jordan 4 Laces White Cement\nPrice: £9", ["https://www.size.co.uk/x"])


def test_a_deep_cut_counts_for_what_keeps_its_price_and_less_for_what_does_not():
    assert streetwear.edge("Arc'teryx Beta LT Jacket Black", 210, 400) and not streetwear.edge("Arc'teryx Beta LT Jacket Black", 300, 400)
    assert streetwear.edge("adidas Samba OG Black", 30, 90) and not streetwear.edge("adidas Samba OG Black", 45, 90)
    assert not streetwear.edge("Nike France 2025 Dri-FIT Match Home Shirt", 32, 120) and streetwear.edge("Nike France 2025 Dri-FIT Match Home Shirt", 24, 120)
    assert not streetwear.edge("Supreme Socks White", 8, 20)  # £12 saved pays no fee and no stamp
    assert why_not_worth("adidas Samba OG Black", 45.0, "", 90.0) == NO_EDGE


# ---- the same one? --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,sale_title,same", [
    ("Palace Oakley Fleece Black Camo", "Palace x Oakley Fleece Black Camo Size L BNWT", True),
    ("Palace Oakley Fleece Black Camo", "Palace x Oakley Snow Jacket Black Camo L", False),
    ("Palace Oakley Fleece Black Camo", "Oakley Fleece Black Camo L", False),
    ("Nike Kobe 6 Protro Coals IO6261-001", "Nike Kobe 6 Protro 'Coals' IO6261-001 UK 9 Brand New", True),
    ("Nike Kobe 6 Protro Coals IO6261-001", "Nike Kobe 6 Protro Reverse Grinch FV4921-600 UK 9", False),
    ("Air Jordan 4 Retro White Cement", "Air Jordan 4 Retro White Cement UK 10 New", True),
    ("Air Jordan 4 Retro White Cement", "Air Jordan 4 Retro White Cement GS UK 5", False),
    ("Air Jordan 4 Retro White Cement", "Air Jordan 4 Retro White Cement UK 10 used good condition", False),
    ("Air Jordan 4 Retro White Cement", "Air Jordan 3 Retro White Cement UK 10 New", False),
    ("Travis Scott x Air Jordan 1 Low Velvet Brown", "Air Jordan 1 Low Velvet Brown UK 9", False),
    ("The North Face 1996 Retro Nuptse Jacket Black", "North Face Denali Fleece Jacket Black L", False),
    ("The North Face Men's Denali Fleece Jacket", "North Face Mens Denali Fleece Jacket Black L BNWT", True),
])
def test_only_sales_of_this_colour_model_and_age_count(title, sale_title, same):
    assert streetwear.same(title, sale_title, "Brand New", TODAY) is same


def test_a_known_shoe_whose_colour_the_shop_leaves_out_is_worth_the_cheaper_half_of_its_plain_colours():
    """House of Fraser, 24 Dec: Yeezy Quantum £22 (was £220), New Balance 650R £16 (was £155). Neither post says a colour."""
    title = "New Balance Men's 650R Leather Low-Top Trainers"
    assert streetwear.colour_unsaid(title) and not streetwear.names_one(title) and streetwear.edge(title, 16, 155) and search_words(title) == "new balance 650"
    sold = [(50, "White Black"), (54, "Navy"), (58, "Green"), (62, "Black"), (66, "White Grey"), (70, "Red White"), (140, "Aime Leon Dore Green"), (52, "White used")]
    comps = [SoldCompItem(price_gbp=p, title=f"New Balance 650R {c} UK 9", condition="Pre-owned" if "used" in c else "Brand New") for p, c in sold]
    assert sorted(c.price_gbp for c in agreeing(title, comps)) == [50, 54, 58]
    assert streetwear.same("Yeezy Men's Quantum Performance-ready Sneakers", "Adidas Yeezy QNTM Barium UK 9 New") and streetwear.same("Women's UGG Classic Short II", "UGG Classic Short II Boots Chestnut UK 5 New")
    assert not streetwear.same("Yeezy Men's Quantum Performance-ready Sneakers", "Yeezy Boost 700 UK 9 New") and not streetwear.colour_unsaid("Nike trainers") and not streetwear.colour_unsaid("Palace Hoodie")
    assert product_key(title) == ""  # no drop is told of it, no order counted
    deal = SimpleNamespace(title=title, category="clothes", net_profit_gbp=30, qualified=True, buy_price_gbp=16, avg_sold_price_gbp=54, comps=[], raw_text="x", sku="N/A", brand="New Balance", buy_url="", bundle_items=None)
    assert "doesn't say the colour" in caution(deal)[1]


@pytest.mark.parametrize("title", ["Boxing Day Deals - Puma Ultra 5 Ultimate Boots £42 / Adidas Copa Pure 2 Elite £40 + more", "Dr Martens Winter Sale - Extra 10% Off With Code (400+ Items)", "Up to 50% off Nike trainers"])
def test_a_post_about_a_whole_sale_is_no_pair_of_shoes(title):
    assert not streetwear.edge(title, 20, 200)


def test_the_rest_of_the_app_asks_the_same_rules():
    title = "Palace Oakley Fleece Black Camo"
    comps = [SoldCompItem(price_gbp=p, title=t, condition="Brand New") for p, t in (
        (300, "Palace Oakley Fleece Black Camo M"), (320, "Palace x Oakley Fleece Black Camo L"), (310, "Palace Oakley Fleece Black Camo XL BNWT"), (900, "Palace Oakley Fleece Black Camo S"), (90, "Palace Fleece Black"))]
    assert [c.price_gbp for c in agreeing(title, comps)] == [300, 320, 310]
    assert product_key(title) == product_key("Palace x Oakley Fleece - Black Camo") != product_key("Palace x Oakley Hoodie - Black Camo") and product_key("Palace Hoodie") == ""
    assert comparable(title, "Palace x Oakley Fleece - Black Camo") and not comparable(title, "Palace x Oakley Snow Jacket - Black Camo")
    assert search_words("Air Jordan 4 Retro 'White Cement' FV5029-100") == "jordan 4 white cement" and search_words("Air Jordan 4 Retro 'White Cement' FV5029-100", by_name=True) == "fv5029 100"
    assert search_words("The North Face 1996 Retro Nuptse Jacket") == "the north face 1996 nuptse"


# ---- the filters ------------------------------------------------------------------------------------------------------------
def test_shoes_that_sell_well_come_in_and_the_others_say_why_not():
    def why(title, url="https://www.size.co.uk/product/x/", **kw):
        return normalize_ingest_payload(post(title, url, **kw))[1]

    assert why("Travis Scott x Air Jordan 1 Low OG Velvet Brown") is None and why("Nike Kobe 6 Protro 'Coals'", "https://www.nike.com/launch/t/kobe-6") is None
    assert why("adidas Samba OG Black") == "ordinary_shoes" and why("adidas Samba OG Black", price="£30.00", was="£90.00") is None
    assert why("Women's UGG Classic Short II", price="£70.00", was="£190.00") is None and why("Women's UGG Classic Short II", price="£170.00", was="£190.00") == "ordinary_shoes"
    assert why("Oasis Live '25 tour tickets", "https://www.ticketmaster.co.uk/event/1") == "excluded_category"
    assert why("Travis Scott x Air Jordan 1 Low OG Velvet Brown", "https://www.kickgame.co.uk/products/x")  # a reseller at a reseller's price
    assert why("Travis Scott x Air Jordan 1 Low OG Velvet Brown worn once, used")  # new stock only
    text, urls = "[Embed 1]\nTitle: Travis Scott x Air Jordan 1 Low\nPrice: £900", ["https://stockx.com/x"]
    assert "no shop link" in why_excluded(text, urls)


def test_auctions_still_leave_footwear_out():
    """The owner's rule for the auctions, 25 Dec: "no second-hand/single cards/footwear/tickets". Nobody took that back."""
    assert auctions.why_left_out("Travis Scott x Air Jordan 1 Low OG Velvet Brown UK 9 Brand New") == "footwear or tickets"


def test_it_is_filed_under_clothes_and_shoes():
    assert classify_deal_category("adidas x Pokemon Campus Trainers", "Title: adidas x Pokemon Campus Trainers", "")[0] == "clothes"


@pytest.mark.parametrize("name,category,read", [
    ("dsml", "🔔SNEAKER MONITORS HUB🔔", True), ("unfiltered-shopify-uk-eu", "🔔SNEAKER MONITORS HUB🔔", True), ("nike-gb-active", "🔔SNEAKER MONITORS HUB🔔", True), ("supreme-uk", "🔔SNEAKER MONITORS HUB🔔", True),
    ("mesh-raffles", "👟 SNEAKER HUB 👟", True), ("inhouse-shopify-uk", "👟 SNEAKER HUB 👟", True), ("early-info", "👟 SNEAKER HUB 👟", True),
    ("sneaker-chat", "👟 SNEAKER HUB 👟", False), ("faqs", "👟 SNEAKER HUB 👟", False), ("read", "👟 SNEAKER HUB 👟", False), ("cybersole-checkout-log", "🔔SNEAKER MONITORS HUB🔔", False),
    ("filtered-shopify-us-ca", "🔔SNEAKER MONITORS HUB🔔", False), ("patta-nl", "🔔SNEAKER MONITORS HUB🔔", False), ("inhouse-shopify-eu", "👟 SNEAKER HUB 👟", False), ("used-shoes", "👕 VINTED HUB 👕", False),
])
def test_the_sneaker_sections_are_read_but_not_their_chat_or_other_countries(name, category, read):
    assert score_channel(name, category)[0] is read


def test_the_stored_list_of_ignored_channels_loses_its_shoe_words_once(app):
    with app.state.session_factory() as db:
        db.execute(sql("UPDATE app_settings SET ignored_channels = 'general, sneakers, trainers,footwear, shoes, football-boots, my-own, tickets'"))
        _open_shoe_channels(db.connection())
        assert set(db.execute(sql("SELECT ignored_channels FROM app_settings")).scalars()) <= {"general, my-own, tickets"}


def test_the_two_lanes_have_their_own_small_share_of_the_searches(app):
    settings = app.state.settings.model_copy(update={"lane_search_caps": "vinyl:2/3"})  # an .env from before
    assert SearchGuard(settings, app.state.session_factory).lane_caps == {**NEW_LANES, "vinyl": (2, 3)} and NEW_LANES == {SNEAKERS: (3, 7), STREETWEAR: (3, 7)}


# ---- how many people bought it --------------------------------------------------------------------------------------------
def test_orders_are_counted_from_the_checkout_logs_without_anybodys_name(app):
    counter, now = Demand(app.state.session_factory), datetime(2026, 12, 28, 11, tzinfo=timezone.utc)
    assert is_order_log("💸┇cybersole-checkout-log") and not is_order_log("dsml") and order_name("2x Jordan Hydro XI Space Jam Men's Slides - 9") == "Jordan Hydro XI Space Jam Men's Slides"
    for n in range(8):
        assert counter.observe(order("PALACE OAKLEY FLEECE BLACK CAMO", n=n), now - timedelta(days=1))
    for n in range(5):
        assert counter.observe(order("Palace x Oakley Fleece Petrol", "nsb-checkout-log", n), now)
    assert not counter.observe(order("ちいかわ ぬいぐるみ"), now) and not counter.observe(post(FLEECE, DSM + "x"), now)
    assert counter.bought(FLEECE, now) == 13 and Demand(app.state.session_factory).bought(FLEECE, now) == 13  # also after a restart
    assert counter.bought("Palace Oakley Snow Jacket Black Camo", now) == 0 and counter.bought(FLEECE, now + timedelta(days=1)) == 5
    assert counter.top(now=now) == [{"title": "PALACE OAKLEY FLEECE BLACK CAMO", "orders": 13}]
    counter.observe(order("Nike Kobe 6 Protro Coals"), now + timedelta(days=KEEP_DAYS + 1))
    with app.state.session_factory() as db:
        assert db.execute(sql("SELECT count(*) FROM wear_orders WHERE day < '2026-12-29'")).scalar() == 0


def test_a_shoe_that_everybody_orders_is_looked_at_whatever_it_is():
    assert not streetwear.edge("adidas Samba OG Leopard", buyers=11) and streetwear.edge("adidas Samba OG Leopard", buyers=12) == "12 orders in two days"


def test_the_posts_of_a_log_reach_the_counter(app, client):
    for n in range(3):
        assert client.post("/api/ingest", json=order("Nike Kobe VI Protro \"Coals\"", n=n).model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret}).json()["status"] == "ignored"
    assert streetwear.bought("Nike Kobe 6 Protro 'Coals' IO6261-001") == 3
    answer = client.get("/api/wear-orders").json()
    assert answer["products"] == [{"title": 'Nike Kobe VI Protro "Coals"', "orders": 3}] and "123" not in str(answer)


# ---- a drop that eBay cannot price yet -----------------------------------------------------------------------------------
def heard(app, monkeypatch):
    told = []

    async def notify(hit):
        told.append(hit)
        return True

    monkeypatch.setattr(app.state.worker_pool.new_release, "notify", notify)
    return told


def drops(app):
    with app.state.session_factory() as db:
        return [tuple(r) for r in db.execute(sql("SELECT title, lane, shop, note FROM drop_items ORDER BY id"))]


def test_the_missed_palace_drop_is_told_once_and_every_piece_is_on_the_page(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    pieces = [(FLEECE, "£198.00"), ("Palace - Men's Oakley Snow Jacket - (Black Camo)", "£298.00"), ("Palace - Men's Oakley Hoodie - (Black)", "£148.00")]
    for n, (title, price) in enumerate(pieces):
        launch([], post(title, f"{DSM}palace-{n}", price, n=n))
        assert launch.answer["status"] == "queued"
    assert [h.price_gbp for h in told] == [198.0] and told[0].page.startswith("/drops?show=")
    title, body = hit_alert(told[0])
    assert title.startswith("LIMITED DROP: Palace") and "No sales yet, value unknown" in body and "profit" not in body.lower()
    assert [(d[1], d[2]) for d in drops(app)] == [(STREETWEAR, "Dover Street Market")] * 3 and "Made by Palace and Oakley" in drops(app)[0][3]


def test_a_single_label_is_listed_and_told_only_when_people_are_buying_it(app, launch, monkeypatch):  # noqa: F811
    told, hood = heard(app, monkeypatch), "https://shop.palaceskateboards.com/products/tri-ferg-hood"
    launch([], post("TRI-FERG HOOD BLACK", hood, "£138.00", "palace-uk"))
    assert told == [] and [d[0] for d in drops(app)] == ["Palace TRI-FERG HOOD BLACK"]
    monkeypatch.setattr(streetwear, "bought", lambda title: 40)
    launch([], post("TRI-FERG HOOD NAVY", hood + "-navy", "£138.00", "palace-uk", n=2))
    assert len(told) == 1 and "40 orders in the group's checkout logs" in hit_alert(told[0])[1]


def test_three_collections_a_day_and_no_place_of_the_limited_editions_taken(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    names = ["Travis Scott x Air Jordan 1 Low OG Velvet Brown", "Palace x Umbro Track Jacket Navy", "Supreme/The North Face Nuptse Jacket Red", "JJJJound x New Balance 990v3 Brown"]
    for n, name in enumerate(names):
        launch([], post(name, f"{DSM}item-{n}", "£150.00", n=n))
    assert len(told) == 3 and len(drops(app)) == 4
    for n in range(4):
        launch([], IngestPayload(guild_name="G", channel_name="uk-pre-orders", channel_id="9", message_id=f"g{n}", timestamp="", embeds=[EmbedPayload(
            title=f"{['Hades II', 'Silksong', 'Saros', 'Marathon'][n]} Collector's Edition PS5", url=f"https://www.game.co.uk/en/{n}", description="Pre-order", fields=[EmbedFieldPayload(name="Price", value="£149.99")])]))
    assert len(told) == 7


def test_no_notice_of_a_strangers_shop_an_ordinary_pair_or_what_sells_for_less(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post(FLEECE, "https://palace-outlet-sale.shop/p/1"))
    launch([], post("adidas Samba OG Black", "https://www.size.co.uk/product/samba/", "£90.00", n=2))
    launch([sale(120, "Palace x Oakley Fleece Black Camo Size L")], post(FLEECE, DSM + "fleece", n=3))
    assert told == [] and drops(app) == [] and known_shop("https://www.kickgame.co.uk/x") == ""


def test_what_sold_enough_is_an_ordinary_deal(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    alerts, _, _ = launch([sale(p, f"Palace x Oakley Fleece Black Camo {s} BNWT", n) for n, (p, s) in enumerate(((330, "M"), (345, "L"), (350, "XL"), (340, "S")), 1)], post(FLEECE, DSM + "fleece"))
    deal, = alerts
    assert told == [] and deal.qualified and deal.category == "clothes" and launch.queries == ["palace oakley black camo fleece"]


HOF = "https://www.houseoffraser.co.uk/brand/"
CUTS = [("New Balance Men's 650R Leather Low-Top Trainers", HOF + "new-balance/x-117262", "£16.00", "£155.00", "New Balance 650R {} UK 9", (62, 66, 70, 74, 80, 84), ("White Black", "Navy", "Green", "Black", "Grey", "Red White")),
        ("Yeezy Men's Quantum Performance-ready Sneakers", HOF + "yeezy/yeezy-mens-quantum-110398", "£22.00", "£220.00", "Adidas Yeezy QNTM {} UK 9", (95, 105, 110, 125, 128, 140), ("Barium", "Flash Orange", "Onyx", "Sea Teal", "Barium", "Onyx"))]


@pytest.mark.parametrize("title,url,price,was,sold,prices,colours", CUTS, ids=["new-balance", "yeezy"])
def test_the_house_of_fraser_bargains_become_deals_at_a_careful_price(app, launch, monkeypatch, title, url, price, was, sold, prices, colours):  # noqa: F811
    heard(app, monkeypatch)
    comps = [sale(p, sold.format(c), n) for n, (p, c) in enumerate(zip(prices, colours), 1)]
    deal, = launch(comps, post(title, url, price, "frasers-discount", was=was))[0]
    assert deal.qualified and prices[0] <= deal.avg_sold_price_gbp <= prices[2]


def test_four_times_the_price_needs_an_old_price_that_explains_it(app, launch, monkeypatch):  # noqa: F811
    heard(app, monkeypatch)
    title, url, _, _, sold, prices, colours = CUTS[0]
    comps = [sale(p + 60, sold.format(c), n) for n, (p, c) in enumerate(zip(prices, colours), 1)]
    assert launch(comps, post(title, url, "£16.00", "frasers-discount", was="£60.00"))[0] == []


# ---- what a second and a third blind exam showed ------------------------------------------------------------------
@pytest.mark.parametrize("title,sale", [
    ("Barbour Ashby Jacket Olive", "Barbour Ashby Gilet Olive M BNWT"), ("Carhartt WIP Detroit Vest Hamilton Brown", "Carhartt WIP Detroit Jacket Hamilton Brown L BNWT"),
    ("The North Face 1996 Retro Nuptse Jacket Black", "The North Face 1996 Retro Nuptse Vest Black M BNWT"), ("Stone Island Crinkle Reps R-NY Hooded Down Jacket - Black", "Stone Island Crinkle Reps R-NY Down Gilet Black Large New Tags"),
    ("The North Face 1996 Retro Nuptse Jacket - TNF Black", "The North Face 1996 Retro Nuptse Jacket Summit Gold / TNF Black Medium BNWT"), ("Nike Tech Fleece Joggers - Dark Grey Heather/Black", "Nike Tech Fleece Joggers Black/Black Mens L BNWT"),
    ("Air Jordan 11 Retro 'Legend Blue' 2024", "Nike Air Jordan 11 Retro Low Legend Blue UK 9 New in box"), ("Air Jordan 11 Low Bred", "Air Jordan 11 Bred UK 9 BNIB"), ("Air Jordan 1 Low Chicago", "Air Jordan 1 Chicago UK 9 BNIB"),
    ("Air Force 1 High '07 White", "Nike Air Force 1 07 White UK 9 BNIB"), ("Nike Air Max Plus Hyper Blue", "Nike Air Max Plus III 3 Hyper Blue UK 9 New"), ("adidas Samba OG Black White", "adidas Samba Classic Black White UK 9 BNIB"),
    ("adidas Arsenal 25/26 Home Shirt", "Arsenal 2025/26 Away Shirt Adidas L BNWT"), ("Supreme Nylon Hooded Jacket Black", "Supreme Nylon Hoodie Black L BNWT")])
def test_these_are_two_products(title, sale):
    assert streetwear.why_not(title, sale)


@pytest.mark.parametrize("title,sale", [
    ("Air Force 1 '07 White", "NIKE AIR FORCE 1 07 WHITE TRAINERS MENS UK 9 NEW BOXED"), ("adidas Yeezy Slide 'Onyx'", "Yeezy Slides Onyx Black uk 9 BNIB"), ("adidas Yeezy Foam RNR 'Onyx'", "yeezy foam runner onyx UK 10 bnwt"),
    ("Travis Scott x Air Jordan 1 Low OG Velvet Brown", "Jordan 1 Travis Scott Velvet Brown UK 9 BNIB StockX verified"), ("Corteiz x Nike Air Max 95 SP 'Gutta Green'", "Nike Air Max 95 Corteiz Rules The World Gutta Green UK 8 DS"),
    ("Balenciaga Triple S Sneakers Black", "Balenciaga Triple S Trainers Black Mens EU 43 New RRP £850"), ("C.P. Company x adidas Italia SPZL", "Adidas Italia SPZL CP Company UK 8 New BNIB"), ("Birkenstock Boston Suede Taupe", "Birkenstock Boston Suede Leather Taupe 43 BNIB"),
    ("The North Face 1996 Retro Nuptse Jacket Black", "The North Face Mens 1996 Retro Nuptse 700 Puffer Jacket Black Medium BNWT"), ("Barbour Ashby Wax Jacket - Olive", "Barbour Ashby Waxed Jacket Olive MWX0339OL71 Size M BNWT RRP £229"),
    ("Trapstar Decoded Hooded Puffer 2.0 Jacket - Black", "Trapstar Decoded 2.0 Puffer Jacket Hooded Black Size L New"), ("Corteiz Alcatraz Hoodie - Black", "CRTZ Corteiz Alcatraz Hoody Blk/White Large Brand New w/ bag"),
    ("PUMA Manchester City 24/25 Fourth Shirt 'Definitely City' Oasis", "Man City Oasis Definitely City 4th Shirt 2024-25 Puma XL New With Tags"), ("Canada Goose Freestyle Gilet Men - Navy", "Canada Goose Mens Freestyle Vest Body Warmer Navy M BNWT")])
def test_these_are_one_product_in_two_sellers_words(title, sale):
    assert streetwear.why_not(title, sale) == ""


# ---- what the card says -------------------------------------------------------------------------------------------------------
def test_boots_and_puffers_go_as_a_medium_parcel_and_the_size_is_pointed_out():
    assert [parcel_size(t) for t in (FLEECE, "Nike Kobe 6 Protro Coals", "Supreme The North Face Nuptse Jacket", "Palace Oakley Snow Jacket", "Timberland 6 Inch Premium Boots Supreme")] == ["small", "small", "medium", "medium", "medium"]
    deal = SimpleNamespace(title="Nike Kobe 6 Protro Coals", category="clothes", net_profit_gbp=60, qualified=True, buy_price_gbp=180, avg_sold_price_gbp=290, comps=[], raw_text="x", sku="N/A", brand="Nike", buy_url="", bundle_items=None)
    assert caution(deal) == (False, "⚠️ Sizes sell for different prices: look at what yours sold for before buying")


def test_a_watch_for_a_brand_hears_of_shoes_only_when_it_names_shoes(app, client):
    told = []

    async def notify(hit):
        told.append(hit.term)
        return True

    app.state.watchlist.notify = notify
    for term in ("samba", "black"):
        client.post("/watchlist", data={"term": term}, follow_redirects=False)
    body = post("adidas Samba OG Black", "https://www.size.co.uk/product/samba/", "£90.00").model_dump()
    assert client.post("/api/ingest", json=body, headers={"X-API-Key": app.state.settings.ingest_secret}).json()["reason"] == "ordinary_shoes"
    assert told == ["samba"]


# ---- announced beforehand: the daily research list -------------------------------------------------------------------------------
@pytest.mark.parametrize("lane,title,told", [
    (SNEAKERS, "Corteiz x Nike Shox R419 Black Widow", True), (STREETWEAR, "Palace x Oakley Snow Collection", True), (STREETWEAR, "Supreme x The North Face Spring Collection", True),
    (STREETWEAR, "Palace Winter 2026 Week 7", False), (SNEAKERS, "Nike Kobe Air Force 1 Low Protro 'Coals'", False), (SNEAKERS, "adidas Samba OG Black", None),
])
def test_a_drop_with_a_date_is_on_the_calendar_and_a_collaboration_is_told_before_it_opens(lane, title, told):
    entry = {"lane": lane, "kind": "drop", "title": title, "edition": "", "opens": "2027-01-01T11:00", "url": "https://www.nike.com/gb/launch/t/x" if lane == SNEAKERS else "https://shop.palaceskateboards.com/", "price_gbp": None}
    now = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)
    if told is None:
        with pytest.raises(ValueError):
            read_entry(entry, now)
    else:
        row = read_entry(entry, now)
        assert row["alerts"] is told and row["lane"] == lane and row["opens_at_uk"] == "2027-01-01T11:00"
