"""Sneakers and streetwear (user, 28 Dec 2026: "Don't drop anything from now on, populate all sections if they have good resell value").

They were left out until then, whatever they sold for: Palace and Oakley's drop of 26 Dec stood in two channels that nobody read. All
posts are invented, in the words and layout of the monitors. No test asks eBay, a shop or the AI."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text as sql

from app.database import _open_shoe_channels
from app.models import BacklogLead, Deal, DropItem
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, SoldCompItem
from app.services import auctions, new_release, streetwear
from app.services.channel_picker import score_channel
from app.services.demand import KEEP_DAYS, Demand, is_order_log, order_name
from app.services.drop_calendar import read_entry
from app.services.drop_day import still_to_come
from app.services.lanes import NO_EDGE, SNEAKERS, STREETWEAR, lane_of, why_not_worth
from app.services.model_check import caution
from app.services.normalizer import classify_deal_category, normalize_ingest_payload, why_excluded
from app.services.postage import parcel_size
from app.services.product_key import comparable, product_key
from app.services.same_item import agreeing, search_words
from app.services.search_guard import NEW_LANES, SearchGuard
from app.services.shop_list import known_shop, sold_by_known_shop
from app.services.watchlist import hit_alert
from test_hobby_boxes import launch, sale  # noqa: F401  (the fixture that lets the worker have a post)

DSM = "https://shop.doverstreetmarket.com/products/"
FLEECE, TODAY = "Palace - Men's Oakley Fleece - (Black Camo)", date(2026, 12, 28)


def post(title, url, price="£198.00", channel="dsml", n=1, was="", **fields):
    fields = {"Price": price, **({"Was": was} if was else {}), **fields}
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="77", category_name="🔔SNEAKER MONITORS HUB🔔", message_id=str(n), timestamp="",
                         embeds=[EmbedPayload(title=title, url=url, fields=[EmbedFieldPayload(name=k, value=v) for k, v in fields.items()])])


def order(name, channel="cybersole-checkout-log", n=1):
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="78", category_name="🔔SNEAKER MONITORS HUB🔔", message_id=f"{channel}-{name}-{n}", timestamp="", content="<@123> cooked",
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
    FLEECE, "Supreme®/Umbro® Reversible Track Jacket", "Supreme Box Logo Hooded Sweatshirt Black", "Nike Kobe 6 Protro 'Coals'", "Nike Mind 002 Black", "Travis Scott x Air Jordan 1 Low OG Velvet Brown",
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
    assert counter.top(now=now) == [{"title": "Palace x Oakley Fleece Black/Camo", "orders": 13}]  # this app's own words, never the log's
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
    assert answer["products"] == [{"title": "Nike Kobe 6", "orders": 3}] and "123" not in str(answer)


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
    assert title.startswith("LIMITED DROP: Palace") and "No matching eBay UK sales found, value unknown" in body and "profit" not in body.lower()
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
    ("On Cloudmonster All Black", "On Cloudmonster 2 All Black Mens UK 9 New"), ("Nike Vaporfly 3 Hyper Pink", "Nike Alphafly 3 Hyper Pink UK 9 BNIB"), ("Kith x HOKA Clifton 9 Black", "Kith x HOKA Bondi 9 Black UK 9 BNIB"),
    ("JJJJound x Saucony ProGrid Triumph 4", "JJJJound x Saucony ProGrid Triumph 5 UK 9"), ("Nike Mercurial Superfly 10 Elite FG Black", "Nike Mercurial Vapor 16 Elite FG Black UK 9"), ("Salomon Speedcross 3 Black", "Salomon Speedcross 6 Black UK 9"),
    ("Nike Ja 2 Black", "Nike Sabrina 2 Black UK 9"), ("adidas Gazelle Indoor Pink", "adidas Gazelle Bold Pink UK 5"), ("Converse Run Star Hike Black", "Converse Run Star Motion Black UK 5"), ("Nike Air Foamposite One Black", "Nike Air Foamposite Pro Black UK 9"),
    ("Air Jordan 1 Retro High OG 'Chicago'", "Air Jordan 1 Retro High Off-White Chicago UK 9"), ("Nike Dunk Low Pine Green", "Nike Dunk Low Off White Pine Green UK 8 BNIB"),
    ("adidas Arsenal 25/26 Home Shirt", "Arsenal 2025/26 Away Shirt Adidas L BNWT"), ("Supreme Nylon Hooded Jacket Black", "Supreme Nylon Hoodie Black L BNWT")])
def test_these_are_two_products(title, sale):
    assert streetwear.why_not(title, sale)


@pytest.mark.parametrize("title,sale", [
    ("Air Force 1 '07 White", "NIKE AIR FORCE 1 07 WHITE TRAINERS MENS UK 9 NEW BOXED"), ("adidas Yeezy Slide 'Onyx'", "Yeezy Slides Onyx Black uk 9 BNIB"), ("adidas Yeezy Foam RNR 'Onyx'", "yeezy foam runner onyx UK 10 bnwt"),
    ("Travis Scott x Air Jordan 1 Low OG Velvet Brown", "Jordan 1 Travis Scott Velvet Brown UK 9 BNIB StockX verified"), ("Corteiz x Nike Air Max 95 SP 'Gutta Green'", "Nike Air Max 95 Corteiz Rules The World Gutta Green UK 8 DS"),
    ("Balenciaga Triple S Sneakers Black", "Balenciaga Triple S Trainers Black Mens EU 43 New RRP £850"), ("C.P. Company x adidas Italia SPZL", "Adidas Italia SPZL CP Company UK 8 New BNIB"), ("Birkenstock Boston Suede Taupe", "Birkenstock Boston Suede Leather Taupe 43 BNIB"),
    ("The North Face 1996 Retro Nuptse Jacket Black", "The North Face Mens 1996 Retro Nuptse 700 Puffer Jacket Black Medium BNWT"), ("Barbour Ashby Wax Jacket - Olive", "Barbour Ashby Waxed Jacket Olive MWX0339OL71 Size M BNWT RRP £229"),
    ("Trapstar Decoded Hooded Puffer 2.0 Jacket - Black", "Trapstar Decoded 2.0 Puffer Jacket Hooded Black Size L New"), ("Corteiz Alcatraz Hoodie - Black", "CRTZ Corteiz Alcatraz Hoody Blk/White Large Brand New w/ bag"),
    ("PUMA Manchester City 24/25 Fourth Shirt 'Definitely City' Oasis", "Man City Oasis Definitely City 4th Shirt 2024-25 Puma XL New With Tags"), ("Canada Goose Freestyle Gilet Men - Navy", "Canada Goose Mens Freestyle Vest Body Warmer Navy M BNWT"),
    ("New Balance 530 White Silver Navy", "NB MR530SG White / Silver / Navy trainers UK 6 brand new"), ("HOKA Clifton 9 Black / White", "Hoka One One Clifton 9 Mens Trainers Black White 1127895-BWHT UK 9 BNIB"),
    ("Dr. Martens 1460 Smooth Leather Lace Up Boots Black", "Doc Martens 1460 8 Eye Boot Black Smooth 11822006 UK 7 BNIB"), ("Arc'teryx Atom Hoody Men's Black Sapphire", "Arcteryx Atom Hooded Jacket Black Sapphire Mens Medium new tags"),
    ("Stone Island 63051 Cotton Fleece Crewneck Sweatshirt Navy", "Stone Island Crew Neck Sweatshirt 63051 Navy Size M BNWT"), ("Reebok Club C 85 Vintage Chalk", "Reebok Club C 85 Vintage Chalk UK 9 BNIB")])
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
    (STREETWEAR, "Palace Winter 2026 Week 7", False), (SNEAKERS, "Nike Kobe 6 Protro 'Reverse Grinch'", False), (SNEAKERS, "adidas Samba OG Black", None),
    (SNEAKERS, "Nike Kobe Air Force 1 Low Protro 'Coals'", None),  # offered at under half the shop's price before it was out in Britain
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


# ---- what three independent reviews found (28 Dec 2026): one test for each -------------------------------------------------
@pytest.mark.parametrize("title", [
    "Apple MacBook Air 13.6\" M4 16GB 256GB Midnight 2025", "Samsung Galaxy Tab S10 Ultra 14.6\" 256GB WiFi Grey", "Amazon Kindle Colorsoft 6 inch 32GB Black", "Marvel Legends Series Doctor Doom 6-Inch Collectible",
    "Paradox Rift Elite Trainer Box (Iron Valiant)", "Pokemon Prismatic Evolutions Elite Trainer Box Costco", "HyperX Cloud 3 Wireless Headset Black", "Slam Dunk Manga Complete Box Set Volumes 1-20",
    "Two Point Campus Collector's Edition", "iPad Mini II 128GB", "NVIDIA Quadro P6000 24GB", "Acer Predator Helios Neo 16 RTX 5070 Gaming Laptop", "Meta Oculus Rift S PC VR Headset", "Bondi Sands Gradual Tanning Foam Gift Set",
    "Slam Dunk 20th Anniversary Limited Edition Box Set", "Predator: Badlands Limited Edition 4K Ultra HD", "WWE 2K26 Superstar Collector's Edition", "LEGO x Nike Dunk Trickshot 43021 Building Set", "LEGO x adidas Originals Superstar 10282",
    "Air Jordan 1 'Chicago' Sneaker Night Light Lamp", "Air Jordan 4 'Bred' 3D Wall Art", "Air Jordan 1 Chicago Christmas Tree Ornament", "Air Jordan 1 Chicago Mini Sneaker Bluetooth Speaker", "Jellyfish Lava Lamp",
    "Kobe 8 Year Single Malt Whisky 70cl", "Squishmallows 24 inch Janet the Jellyfish", "Rab Ascent 900 Down Sleeping Bag with Recycled Nylon Lining", "Sky Stream Set-Top Box 4K Dolby Atmos", "One Piece Starter Deck Uta",
])
def test_goods_with_a_word_that_is_also_a_shoes_name_stay_what_they_were(title):
    assert lane_of(title) not in (SNEAKERS, STREETWEAR)


@pytest.mark.parametrize("title", ["Nike Dunk Low Retro Panda", "adidas Campus 00s Black", "adidas Superstar White UK 9", "Timberland 6 Inch Premium Boot Wheat", "Nike P-6000 Metallic Silver", "HOKA Bondi 8 Black",
                                   "UGG Classic Mini II Boot Chestnut", "Nike Air Rift Black White", "Slam Jam x Nike Dunk Low", "Atmos x Nike Air Max 1 Elephant", "adidas Predator Elite FG Football Boots",
                                   "MM6 Maison Margiela x Salomon Cross Low", "Reebok Club C 85 Vintage Chalk", "Veja V-10 White Black", "Autry Medalist Low White Green", "Mizuno Wave Rider 10 OG", "Merrell Hydro Moc 1TRL", "KEEN Jasper Rocks SP",
                                   "Bad Bunny x adidas Ballerina 'Cream White'", "Air Rift Tabi 'Panda'", "Maison Mihara Yasuhiro Peterson OG Sole Black", "Rick Owens DRKSHDW Ramones Low", "Bape Sta Low M2 Green Camo", "Kith x Birkenstock Boston London Mocha"])
def test_the_shoe_of_that_name_is_still_one(title):
    assert lane_of(title) == SNEAKERS


def test_an_x_between_two_names_is_no_number_and_a_word_of_a_brand_is_no_partner():
    assert streetwear.read("Jordan x Travis Scott Fragment Hoodie").models == frozenset() and "jordan10" in streetwear.read("Air Jordan X Retro Steel").models
    for title in ("Gucci Ophidia GG Supreme Canvas Tote Bag", "Union Berlin adidas Home Shirt 26/27", "Air Jordan X Retro Steel"):
        assert not streetwear.is_collaboration(title), title
    assert streetwear.is_collaboration("Union LA x Air Jordan 4 Off Noir")
    assert not streetwear.edge("Adidas x LEGO Superstar Trainers") and not streetwear.edge("adidas x Arsenal Samba") and streetwear.edge("Nike x Jacquemus Moon Shoe SP White")
    a, b = "adidas x Wales Bonner Samba Silver", "Wales Bonner x adidas Samba Silver"
    assert streetwear.edge(a) and streetwear.edge(b) and streetwear.collection(a) == streetwear.collection(b)


def test_who_wears_it_is_read_and_not_guessed_from_a_colours_name():
    assert streetwear.why_not("adidas Samba OG J White Black", "adidas Samba OG White Black UK 9 BNIB") and streetwear.why_not("adidas Gazelle Navy", "adidas Gazelle J Navy UK 4 New")
    for title in ("Supreme x Nike SB Dunk Low 'Baby Blue'", "Nike NOCTA Air Force 1 Low 'Certified Lover Boy'"):
        assert not streetwear.read(title).ages, title
    assert streetwear.read("Nike Dunk Low Baby Shoes").ages


def test_a_colour_that_came_out_twice_is_worth_its_cheaper_release():
    old = [sale(p, "Nike Air Jordan 4 Retro White Cement 840606-192 UK 9 BNIB", n) for n, p in enumerate((410, 420, 430, 440, 450))]
    new = [sale(235, "Nike Air Jordan 4 White Cement FV5029-100 UK 9 BNIB", 9)]
    assert [c.price_gbp for c in streetwear.considered("Air Jordan 4 Retro 'White Cement'", old + new, TODAY)] == [235]
    assert streetwear.why_not("Air Jordan 4 Retro White Cement FV5029-100", old[0].title)


def test_an_old_season_does_not_price_this_weeks_drop():
    hood = "Supreme Box Logo Hooded Sweatshirt Black"
    undated, dated = [sale(p, "Supreme Box Logo Hooded Sweatshirt Black L", n) for n, p in enumerate((410, 490, 500))], [sale(325, "Supreme Box Logo Hooded Sweatshirt Black FW26 L", 8)]
    assert [c.price_gbp for c in streetwear.considered(hood, undated + dated, TODAY)] == [325] and streetwear.considered(hood, undated, TODAY) == []


def test_the_dear_sizes_and_the_liked_colours_do_not_price_the_others():
    kobe = "Nike Kobe 6 Protro 'Coals'"
    sizes = [sale(p, f"Nike Kobe 6 Protro Coals UK {s} BNIB", s) for s, p in ((12, 350), (13, 340), (6, 330), (8, 220), (9, 224), (10, 228))]
    assert max(c.price_gbp for c in streetwear.considered(kobe, sizes, TODAY)) == 228
    plain = [sale(p, f"New Balance 650R {c} UK 9 BNIB", p) for p, c in ((88, "White Black"), (90, "White Navy"), (92, "White Green"), (94, "White Red"), (42, "Orange"), (40, "Yellow"))]
    assert {42, 40} <= {c.price_gbp for c in agreeing("New Balance Men's 650R Leather Low-Top Trainers", plain)} or not agreeing("New Balance Men's 650R Leather Low-Top Trainers", plain)


@pytest.mark.parametrize("title,price,was", [("Nike Air Max Plus TN Black", 99.99, 179.99), ("Nike Air Max 95 OG Neon", 99.99, 174.99), ("Nike Tech Fleece Full-Zip Hoodie Black", 50.0, 109.99), ("C.P. Company Goggle Soft Shell Jacket Black", 210.0, 560.0)])
def test_what_sells_all_year_is_looked_at_when_it_is_well_reduced(title, price, was):
    assert streetwear.edge(title, price, was) and not streetwear.edge(title, was, was)


@pytest.mark.parametrize("url,retailer,seller,theirs", [
    ("https://www.size.co.uk/product/x/", "", "", True), ("https://www.amazon.co.uk/dp/B0", "", "Amazon.co.uk", True), ("https://www.amazon.co.uk/dp/B0", "", "KicksKing Ltd", False), ("https://palace-outlet-sale.shop/p/1", "", "", False),
    ("https://www.hotukdeals.com/deals/x-1", "size? (via HotUKDeals)", "", True), ("https://www.hotukdeals.com/deals/x-1", "StockX (via HotUKDeals)", "", False), ("https://www.hotukdeals.com/deals/x-1", "", "", False)])
def test_whose_price_it_is(url, retailer, seller, theirs):
    assert sold_by_known_shop(url, retailer, seller) is theirs


@pytest.mark.parametrize("host,deals", [("moncler-outlet-uk.shop", 0), ("www.flannels.com", 1)])
def test_a_strangers_big_old_price_makes_no_bargain(app, launch, monkeypatch, host, deals):  # noqa: F811
    heard(app, monkeypatch)
    comps = [sale(p, f"Moncler Maya Down Jacket Black Size {s} BNWT", n) for n, (p, s) in enumerate(((980, 3), (985, 4), (990, 2), (1000, 5)), 1)]
    assert len(launch(comps, post("Moncler Maya Down Jacket Black", f"https://{host}/p/1", "£189.00", "frasers-discount", was="£1290.00"))[0]) == deals


def test_an_early_word_of_a_drop_says_so_and_leaves_the_day_itself_its_own_notice(app, launch, monkeypatch):  # noqa: F811
    told, jordan = heard(app, monkeypatch), "Travis Scott x Air Jordan 1 Low OG Velvet Brown"
    launch([], post(jordan, "https://www.size.co.uk/product/ts/1/", "£139.99", Status="Dropping Friday 11am"))
    launch([], post(jordan, "https://www.footpatrol.com/product/ts/1/", "£139.99", n=2))
    assert [h.tag for h in told] == ["COMING DROP", "LIMITED DROP"]
    assert "The shop says: " in told[0].note and "Friday 11am" in told[0].note and "Nobody can buy it yet" in hit_alert(told[0])[1]


def test_what_is_left_over_is_called_that(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post("BAPE x adidas Superstar White", "https://www.size.co.uk/product/bape/1/", "£52.00", was="£130.00"))
    launch([], post("BAPE x adidas Superstar White - UK 8", "https://www.size.co.uk/product/bape/2/", "£52.00", n=2, was="£130.00"))
    title, body = hit_alert(told[0])
    assert len(told) == 1 and title.startswith("COLLABORATION REDUCED") and "Reduced from £130.00 (60% off)" in body and "sells out" not in body
    assert {d[0] for d in drops(app)} == {"BAPE x adidas Superstar White"}


def test_the_logs_alone_take_one_place_and_a_known_loss_none(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    monkeypatch.setattr(streetwear, "bought", lambda title: 40)
    for n, name in enumerate(("Nike Mind 001 Mules Black", "Nike Mind 002 Black")):
        launch([], post(name, f"https://www.size.co.uk/product/mind/{n}/", "£85.00", n=n))
    assert [h.tag for h in told] == ["SELLING FAST"] and "proves no profit" in hit_alert(told[0])[1]
    with app.state.session_factory() as db:
        db.add(Deal(title=FLEECE, buy_price_gbp=198, avg_sold_price_gbp=140, fee_amount_gbp=0, net_profit_gbp=-62, net_roi_pct=-31, category="clothes",
                    ingested_at=datetime.now(timezone.utc) - timedelta(days=60)))
        db.commit()
    launch([], post(FLEECE, DSM + "again", n=9))
    assert len(told) == 1 and "Sold for about £140" in next(d[3] for d in drops(app) if d[0] == FLEECE)


def test_the_logs_give_away_nobody_and_count_nothing_twice(app):
    counter, now = Demand(app.state.session_factory), datetime(2026, 12, 28, 11, tzinfo=timezone.utc)
    for n, name in enumerate(("kash_reseller bagged Nike Kobe 6 Protro Coals", "New order for John Smith: Nike Kobe 6 Protro Coals", "Nike Kobe 6 Protro Coals (bought by @kash)", "Nike Kobe 6 Protro Coals - kash#1234", "Nike Kobe 6 Protro Coals someone@example.com")):
        assert counter.observe(order(name, n=n), now), name
        assert not counter.observe(order(name, n=n), now), name  # the forwarder sent it again
    assert counter.bought("Nike Kobe 6 Protro 'Coals'", now) == 5
    with app.state.session_factory() as db:
        stored = str([tuple(r) for r in db.execute(sql("SELECT product_key, title FROM wear_orders"))]).lower()
    assert not any(word in stored + str(counter.top(now=now)).lower() for word in ("kash", "john", "smith", "example", "@", "#"))
    many = order("Nike Kobe 6 Protro Coals", n=99)
    assert counter.observe(many.model_copy(update={"embeds": many.embeds * 3}), now) and counter.bought("Nike Kobe 6 Protro 'Coals'", now) == 8


def test_a_log_the_owner_switched_off_is_not_counted(app, client, monkeypatch):
    monkeypatch.setattr(app.state.channel_picker, "decide", lambda *a, **k: (False, "skipped by admin"))
    client.post("/api/ingest", json=order("Nike Kobe 6 Protro Coals").model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret})
    assert streetwear.bought("Nike Kobe 6 Protro 'Coals'") == 0


@pytest.mark.parametrize("title,other,worth,deals", [
    ("Air Jordan 4 Retro 'White Cement'", "Travis Scott x Air Jordan 4 Cactus Jack UK 9", 900, 0), ("Nike Kobe 6 Protro 'Coals'", "Nike Kobe 6 Protro Reverse Grinch UK 9 BNIB", 400, 0),
    ("Nike Kobe 6 Protro 'Coals'", "", 400, 0), ("Nike Kobe 6 Protro 'Coals'", "Nike Kobe 6 Protro Coals UK 9 BNIB", 300, 1)])
def test_the_hourly_check_does_not_price_a_shoe_from_another_shoes_sales(app, monkeypatch, title, other, worth, deals):
    async def quiet(deal, *a, **k):
        return True

    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", quiet)
    page = "https://www.size.co.uk/product/kobe/1/"
    with app.state.session_factory() as db:
        row = BacklogLead(dedup_hash="h1", channel_name="uk-deals", raw_text=f"[Embed 1]\nTitle: {title}\nURL: {page}\nPrice: £179.99", buy_url=page, buy_price_gbp=179.99, search_query=title)
        db.add(row)
        db.commit()
        number = row.id
    comps = [{"price_gbp": worth + 3 * i, "title": other, "url": f"https://www.ebay.co.uk/itm/11000000{i}"} for i in range(4)] if other else []
    assert asyncio.run(app.state.claude_backlog.import_valuations({"valuations": [{"id": number, "title": title, "avg_sold_price_gbp": worth, "comps": comps}]}))["deals"] == deals


def test_shoes_and_clothes_together_leave_the_older_lanes_their_searches(app):
    guard = SearchGuard(app.state.settings.model_copy(update={"lane_search_caps": "vinyl:2/3"}), app.state.session_factory)
    assert not guard._lane_full(SNEAKERS)
    assert guard._lane_full(SNEAKERS, Counter({SNEAKERS: 1, STREETWEAR: 2})) and not guard._lane_full("vinyl", Counter({SNEAKERS: 1, STREETWEAR: 2}))


# ---- what the second review found (28 Dec 2026) --------------------------------------------------------------------------
TRAVIS, SIZE = "Travis Scott x Air Jordan 1 Low OG Velvet Brown", "https://www.size.co.uk/product/ts/1/"
MONDAY = datetime(2026, 12, 28, 9, 0, tzinfo=ZoneInfo("Europe/London"))


def said(*lines):
    return "\n".join(("[Embed 1]", f"Title: {TRAVIS}", f"URL: {SIZE}", "Price: £139.99", *lines))


@pytest.mark.parametrize("line,day", [
    ("Status: Dropping today 11am", "2026-12-28"), ("Release Date: 29 December 2026", "2026-12-29"), ("Launch: 02/01/2027 08:00", "2027-01-02"), ("Status: Dropping Friday 11am", "2027-01-01"), ("Status: Coming Soon", ""),
    ("Status: Not yet released", ""), ("Status: Upcoming", ""), ("Release: Friday 1 January 11:00", "2027-01-01"), ("Drops tomorrow at 9", "2026-12-29"), ("Live <t:1798797600:F>", "2027-01-01"), ("Launching at 11:00", "2026-12-28"),
    ("Will be released on 2 January", "2027-01-02"), ("Launch: 28/12/2026 11:00", "2026-12-28"), ("Status: Available Friday 11am", "2027-01-01"), ("Dropping today", "2026-12-28"), ("Status: Out of Stock\nRelease Date: 2 January 2027", "2027-01-02")])
def test_a_drop_that_is_still_to_come(line, day):
    coming = still_to_come(TRAVIS, said(line), MONDAY)
    assert coming is not None and coming.day == day and TRAVIS not in coming.words


@pytest.mark.parametrize("lines", [
    ("Status: In Stock", "Delivery: Next day delivery available Monday to Friday"), ("Release: Friday 26 December 11:00",), ("Info: UK 12 not available",), ("Delivery: Estimated dispatch 4 January 2027",), ("Not available for click & collect",),
    ("New drops Friday",), ("View upcoming drops",), ("Live chat available Monday - Friday",), ("Order now, get it out Tuesday",), ("New drops every Friday",), ("Free delivery on Monday",), ("Status: In Stock", "Release Date: 2 January 2027"),
    ("Dropping today 8am",), ("Out now",), ("Out today",), ("Released 26 December 2026",), ("Release Date: 28/12/2026 08:00",), ("Sale ends Friday",), ("Status: Sold out", "Restock Friday"), ("Release Year: 2026",), ()])
def test_what_says_nothing_of_a_day_to_come(lines):
    assert still_to_come(TRAVIS, said(*lines), MONDAY) is None


@pytest.mark.parametrize("field,line", [("Status", "Dropping {day} 11am"), ("Status", "Coming Soon"), ("Release Date", "{date}")])
def test_an_announcement_is_no_buy_and_the_opening_is_told_and_priced(app, launch, monkeypatch, field, line):  # noqa: F811
    """Also when eBay has sales already: nobody can buy it yet, so no search, no deal and no "buy"."""
    told, soon = heard(app, monkeypatch), datetime.now(ZoneInfo("Europe/London")) + timedelta(days=2)
    comps = [sale(p, f"Travis Scott x Air Jordan 1 Low OG Velvet Brown UK {s} BNIB", n) for n, (p, s) in enumerate(((430, 8), (445, 9), (450, 10), (440, 7)), 1)]
    alerts, _, _ = launch(comps, post(TRAVIS, SIZE, "£139.99", "uk-early-info", **{field: line.format(day=f"{soon:%A}", date=f"{soon:%-d %B %Y}")}))
    assert alerts == [] and launch.queries == [] and [h.tag for h in told] == ["COMING DROP"] and "Nobody can buy it yet" in hit_alert(told[0])[1]
    assert len(launch(comps, post(TRAVIS, SIZE, "£139.99", "uk-early-info", n=2, Status="In Stock"))[0]) == 1  # the same page, minutes later


def test_announcements_and_leftovers_take_no_place_of_the_drop_itself(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    day = f"{datetime.now(ZoneInfo('Europe/London')) + timedelta(days=2):%A}"
    for n, name in enumerate(("Palace x Umbro Track Jacket Navy", "Supreme/The North Face Nuptse Jacket Red", "JJJJound x New Balance 990v3 Brown")):
        launch([], post(name, f"{DSM}soon-{n}", "£150.00", n=n, Status=f"Dropping {day} 11am"))
    for n, name in enumerate(("BAPE x adidas Superstar White", "Stussy x Nike Air Max 95 Green")):
        launch([], post(name, f"https://www.size.co.uk/product/left/{n}/", "£52.00", n=n, was="£130.00"))
    assert [h.tag for h in told] == ["COMING DROP", "COMING DROP", "COLLABORATION REDUCED"]
    for n, name in enumerate((TRAVIS, "Supreme/Nike SB Dunk Low White", "Kith x New Balance 1300 Navy", "Union LA x Air Jordan 4 Off Noir")):
        launch([], post(name, f"https://www.size.co.uk/product/now/{n}/", "£139.99", n=n, Status="In Stock"))
    assert [h.tag for h in told][3:] == ["LIMITED DROP"] * 3
    launch([], post("Palace x Umbro Track Jacket Navy", f"{DSM}soon-0", "£150.00", n=50, Status="In Stock"))  # the day's places are gone, but this one was promised
    assert len(told) == 7 and told[-1].title.startswith("Palace x Umbro")


def test_what_leaves_nothing_after_postage_is_a_known_loss(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    with app.state.session_factory() as db:
        db.add(Deal(title=FLEECE, buy_price_gbp=198, avg_sold_price_gbp=229, fee_amount_gbp=29.8, net_profit_gbp=-3.27, net_roi_pct=-1.6, category="clothes", ingested_at=datetime.now(timezone.utc) - timedelta(days=60)))
        db.commit()
    launch([], post(FLEECE, DSM + "fleece"))
    assert told == [] and "Sold for about £229" in drops(app)[0][3]


def test_a_pair_typed_by_hand_with_its_price_is_looked_at():
    typed = lambda words: normalize_ingest_payload(IngestPayload(guild_name="G", channel_name="early-info", channel_id="5", message_id="1", timestamp="", content=words))  # noqa: E731
    for words in (f"{TRAVIS} - £139.99\n{SIZE}\nLIVE NOW", "Air Jordan 4 Retro White Cement £184.99 https://www.jdsports.co.uk/product/jordan/1/", "New Balance 650R trainers £16 was £155 https://www.houseoffraser.co.uk/brand/x-1"):
        lead, reason = typed(words)
        assert lead is not None, (words, reason)
    for words in ("adidas Samba OG Black £90 https://www.size.co.uk/product/samba/", "Travis Scott x Air Jordan 1 £139 / Nike Dunk Panda £99 / Samba £90 https://www.size.co.uk/sale/"):
        assert typed(words) == (None, "ordinary_shoes"), words


def test_two_orders_of_one_shoe_in_one_post_both_count(app):
    counter, now = Demand(app.state.session_factory), datetime(2026, 12, 28, 11, tzinfo=timezone.utc)
    pair = order("Nike Kobe 6 Protro Coals")
    three = pair.model_copy(update={"embeds": [*pair.embeds * 2, *order("PALACE OAKLEY FLEECE BLACK CAMO").embeds]})
    assert counter.observe(three, now) and counter.bought("Nike Kobe 6 Protro 'Coals'", now) == 2 and counter.bought(FLEECE, now) == 1


def test_nobodys_name_is_shown_kept_or_counted_as_another_shoe(app, client):
    now = datetime.now(timezone.utc)
    names = ("Nike Kobe 6 Protro Coals - jd1995", "Nike Kobe 6 Protro Coals (JD1995)", "JD1995 | Nike Kobe 6 Protro Coals", "Nike Kobe 6 Protro Coals - John Smith", "Nike Kobe 6 Protro Coals - Priya Patel", "Nike Kobe 6 Protro Coals - Jordan Brown")
    for n, name in enumerate(names):
        assert app.state.demand.observe(order(name, n=n), now), name
    assert streetwear.bought("Nike Kobe 6 Protro 'Coals' IO6261-001") == len(names)
    assert streetwear.described("Nike Kobe 6 Protro Coals M145TQ") == "Nike Kobe 6"
    for channel in ("success", "general"):  # a member's own post, with the link of a shop
        client.post("/api/ingest", json=post("Priya Patel Nike Kobe 6 Protro Coals", "https://www.nike.com/gb/t/kobe", channel=channel).model_dump() | {"category_name": "MEMBERS"}, headers={"X-API-Key": app.state.settings.ingest_secret})
    with app.state.session_factory() as db:
        kept = str([tuple(r) for r in db.execute(sql("SELECT product_key, title FROM wear_orders"))]).lower()
    shown = str(client.get("/api/wear-orders").json()).lower()
    assert "nike kobe 6" in shown and not any(word in kept + shown for word in ("jd1995", "john", "smith", "priya", "patel", "brown", "kash"))


# ---- what the review of the prices found (28 Dec 2026) -------------------------------------------------------------------
def prices(title, *sales):
    return [c.price_gbp for c in agreeing(title, [sale(p, t, n) for n, (p, t) in enumerate(sales, 1)], TODAY)]


@pytest.mark.parametrize("title", [
    "Oakley Flight Deck L Prizm Snow Goggles Matte Black", "Oakley MOD5 MIPS Snow Helmet Matte White", "Salomon Huck Knife Snowboard 155cm", "adidas XT 1.0 Cricket Bat Short Handle", "YSL Beauty Advent Calendar 2026 Boots Exclusive",
    "KAWS Companion Skateboard Deck Set", "Nike Air Hybrid 2 Golf Stand Bag", "Reebok Professional Deck Workout Bench", "Dior Holiday Makeup Set with Couture Pouch", "The North Face Base Camp Duffel Bag Large", "Patagonia Black Hole Duffel 55L",
    "UFC Champion Belt Full Size Adult Leather", "WWE Superstar Championship Title Belt Replica Limited Edition", "Wilson NBA Champion Basketball Michael Jordan 23 Signature Ball", "Coleman Classic Short Camping Stove"])
def test_goods_that_nobody_wears_are_priced_as_they_always_were(title):
    assert lane_of(title) not in (SNEAKERS, STREETWEAR) and why_not_worth(title, 100.0, None, "https://www.argos.co.uk/product/1") != NO_EDGE


@pytest.mark.parametrize("title,lane", [
    ("Palace - Men's Oakley Backpack - (Black)", STREETWEAR), ("Palace Oakley Ski Goggles White", STREETWEAR), ("Supreme/The North Face Duffle Bag Red", STREETWEAR), ("Stussy 8 Ball Fleece Jacket Black", STREETWEAR),
    ("Fear of God Essentials Hoodie Cocoa", STREETWEAR), ("Puma LaMelo Ball MB.05", SNEAKERS), ("UGG Classic Short II Boot Chestnut", SNEAKERS)])
def test_a_drops_own_bag_and_a_name_that_sounds_like_goods_stay_worn(title, lane):
    assert lane_of(title) == lane


CAT, FOUND = "Air Jordan 4 Retro 'Black Cat'", "Air Jordan 1 Retro High OG 'Lost and Found'"


def test_one_sale_under_another_code_does_not_throw_away_the_good_ones():
    good = [(p, "Air Jordan 1 Retro High OG Lost and Found DZ5485-612 UK 9 New") for p in (330, 333, 336, 338, 341, 345)] + [(336, "Jordan 1 High OG Lost and Found UK 9 New")]
    assert 165 not in prices(FOUND, *good, (165, "Jordan 1 High OG Lost and Found FD1437-612 UK 5 New")) and len(prices(FOUND, *good, (165, "Jordan 1 High OG Lost and Found FD1437-612 UK 5 New"))) == 7
    assert len(prices(FOUND, *good, (320, "Jordan 1 High OG Lost and Found FD1437-612 new"))) >= 7  # about the same price: nothing to choose between


def test_sales_that_name_no_release_do_not_outvote_the_one_that_is_out_now():
    old = [(p, "Jordan 4 Retro Black Cat UK 9 new") for p in (590, 595, 600, 605, 610)]
    assert prices(CAT, (195, "Air Jordan 4 Retro Black Cat FV5029-010 UK 9"), (198, "Air Jordan 4 Black Cat FV5029-010 UK 8"), *old) == [195, 198]
    assert prices(CAT, (195, "Air Jordan 4 Retro Black Cat FV5029-010 UK 9"), *old) == [195]


def test_a_box_logo_is_worth_what_this_seasons_sold_for():
    hood = "Supreme Box Logo Hooded Sweatshirt Black"
    this, last, undated = ([(p, f"{hood} {season} Size L BNWT".replace("  ", " ")) for p in some] for season, some in (("FW26", (172, 175, 178)), ("FW25", (325, 330, 335, 340)), ("", (410, 420, 430, 440))))
    assert prices(hood + " FW26", *this, *undated) == prices(hood, *this, *last) == [172, 175, 178]


def test_a_womens_shoe_is_priced_from_womens_sizes():
    title = "Nike Air Jordan 1 Retro High OG Women's 'Satin Bred'"
    sales = [(p, f"Nike Air Jordan 1 Retro High OG Womens Satin Bred UK {s} BNIB") for p, s in ((205, 3.5), (208, 4), (209, 4.5), (210, 5), (212, 5.5), (215, 6), (150, 8), (155, 8.5))]
    kept = prices(title, *sales)
    assert {205, 208, 209, 210, 212, 215} <= set(kept)


@pytest.mark.parametrize("title,sales,deals", [
    (CAT, [(600, "Air Jordan 4 Black Cat CU1110-010 UK 9"), (610, "Jordan 4 Retro Black Cat CU1110-010 UK 8 new"), (605, "Jordan 4 Black Cat CU1110-010 UK 10 new"), (195, "Air Jordan 4 Retro Black Cat FV5029-010 UK 9"), (198, "Jordan 4 Black Cat FV5029-010 UK 8 BNIB")], 0),
    ("Supreme Box Logo Hooded Sweatshirt Black", [(p, "Supreme Box Logo Hooded Sweatshirt Black Size L BNWT") for p in (415, 420, 430, 440)], 0),
    (CAT, [(p, "Air Jordan 4 Retro Black Cat FV5029-010 UK 9") for p in (300, 305, 310)], 1)])
def test_the_hourly_check_leaves_the_same_sales_out_as_the_quick_one(app, monkeypatch, title, sales, deals):
    async def quiet(deal, *a, **k):
        return True

    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", quiet)
    page = "https://www.size.co.uk/product/cat/1/"
    with app.state.session_factory() as db:
        row = BacklogLead(dedup_hash="h2", channel_name="uk-deals", raw_text=f"[Embed 1]\nTitle: {title}\nURL: {page}\nPrice: £189.99", buy_url=page, buy_price_gbp=189.99, search_query=title)
        db.add(row)
        db.commit()
        number = row.id
    comps = [{"price_gbp": p, "title": t, "url": f"https://www.ebay.co.uk/itm/12000000{i}"} for i, (p, t) in enumerate(sales)]
    asyncio.run(app.state.claude_backlog.import_valuations({"valuations": [{"id": number, "title": title, "avg_sold_price_gbp": 600, "comps": comps}]}))
    with app.state.session_factory() as db:
        assert [d.avg_sold_price_gbp for d in db.query(Deal) if d.qualified] == [305.0] * deals


@pytest.mark.parametrize("sold,told_of", [((298, 300, 305, 310, 315), True), ((150, 300, 305, 310, 315), False)])
def test_sales_that_do_not_say_the_season_are_told_as_that(app, launch, monkeypatch, sold, told_of):  # noqa: F811
    told, hood = heard(app, monkeypatch), "Supreme Box Logo Hooded Sweatshirt Black"
    alerts = launch([sale(p, f"{hood} Size L BNWT", n) for n, p in enumerate(sold, 1)], post(hood, "https://uk.supreme.com/products/box-logo", "£158.00", "supreme-uk"))[0]
    assert alerts == [] and len(told) == told_of and "do not say which season" in drops(app)[0][3]
    if told_of:
        title, body = hit_alert(told[0])
        assert title.startswith("LIMITED DROP: Supreme") and "Sold for £298 to £315" in body and "value unknown" in body


def test_reduced_trainers_leave_a_search_for_the_drop(app):
    guard, cut, good = SearchGuard(app.state.settings, app.state.session_factory), "New Balance Men's 650R Leather Low-Top Trainers", "Travis Scott x Air Jordan 1 Low OG Velvet Brown"
    monkey = SimpleNamespace(paid_plan=True, spare=lambda **k: 50, has_spare=lambda **k: True, left_today=lambda: 100, on_pace=lambda: 50, day_total=lambda: 136)
    from app.services import ebay_uk
    before, ebay_uk.COMPSAPI = ebay_uk.COMPSAPI, monkey
    try:
        assert [guard.spend("uk-deals", cut) for _ in range(2)] == ["", ""]
        assert guard.spend("uk-deals", cut) and guard.has_to_wait("uk-deals", cut) and not guard.has_to_wait("uk-deals", good)
        assert guard.spend("uk-deals", good) == "" and guard.spend("uk-deals", good)  # three an hour for both kinds together, as before
        guard.refund("uk-deals", cut)
        assert guard.spend("uk-deals", cut) == ""
        guard._data["recent"], guard._data["lanes_cuts"] = [], 5
        assert guard.spend("uk-deals", cut) and guard.spend("uk-deals", good) == ""
    finally:
        ebay_uk.COMPSAPI = before


# ---- what the last check found (28 Dec 2026) -----------------------------------------------------------------------------
@pytest.mark.parametrize("lines", [
    # sizes and counts are no dates
    ("Available: UK 8.5, UK 9, UK 9.5",), ("Available: 8.5, 9, 10.5",), ("Description: Available in UK 8.5 and UK 9.5",), ("Live in UK 7.5 and up",), ("Drop: 2/4",), ("Customer service available 24/7",),
    # it is there, whatever its release date
    ("Release Date: 28 December 2026", "Sizes: UK 7 [ATC](https://www.size.co.uk/cart/1:1) | UK 8 [ATC](https://www.size.co.uk/cart/2:1)"), ("Status: Live", "Release Date: 28/12/2026"), ("Status: LIVE NOW", "Release Date: 29 December 2026"),
    ("Type: Restock", "Release Date: 29 December 2026"), ("Status: Pre-order", "Release Date: 4 January 2027"), ("Release Date: 28/12/2026", "Sizes: UK 7 (12) | UK 8 (3)"), ("Release Date: 28 December 2026",), ("Live early. Release Friday.",),
    # the end of an offer
    ("Offer: Extra 10% off live until <t:1798797600:F>",), ("Info: Available until <t:1798797600:F>",), ("Offer live, closes <t:1798797600:F>",), ("Status: Live (until <t:1798797600:R>)",), ("On sale from Friday to Monday",), ("Sale live until 4 January",),
    # something else is to come
    ("Info: More colours coming soon",), ("Info: Not on sale in stores, online only",), ("Online exclusive. Coming soon to stores",), ("Matching hoodie coming soon",), ("Matching hoodie out Friday",), ("Reviews: Not yet available",), ("If not live, refresh",),
    ("Not live yet on the front page but ATC works",), ("Not out of stock yet, be quick",), ("Check out Friday's deals, this one is £139",), ("Style with our upcoming SS27 range",), ("Available on Tuesday for click & collect",), ("Footer: UK Drop Monitor - Tomorrow at 09:00",),
    ("Date: 28/12/2026 10:05",), ("Drops <t:99999999999999:F>",), ("Release Date: 31 February 2027",)])
def test_a_shoe_that_is_there_is_not_taken_for_one_to_come(lines):
    assert still_to_come(TRAVIS, said(*lines), MONDAY) is None


@pytest.mark.parametrize("line,day", [
    ("Release Date: 2026-12-31T08:00:00.000Z", "2026-12-31"), ("Release Date: 12/31/2026", "2026-12-31"), ("Release Date: 31-12-2026", "2026-12-31"), ("Release Date (UK): 31 December 2026", "2026-12-31"), ("Release Date: 08:00 31 December 2026", "2026-12-31"),
    ("Date: <t:1798797600:F>", "2027-01-01"), ("Start Date: 31 December 2026 08:00", "2026-12-31"), ("Dropping in store and online this Thursday 11am", "2026-12-31"), ("Dropping Thursday 11am, sizes UK 6-12", "2026-12-31"), ("Launches on SNKRS Thursday 8am", "2026-12-31"),
    ("Drops at Size? on Thursday at 8am", "2026-12-31"), ("dropping tmrw 11am", "2026-12-29"), ("Drops in 30 minutes", "2026-12-28"), ("Tomorrow 11am - Palace x Oakley", "2026-12-29"), ("Status: Coming Soon\nStock: 1240\nRelease Date: 31 December 2026", "2026-12-31"),
    ("Dropping at 11:00 CET", "2026-12-28"), ("Release Date: January 2027", ""), ("Release Date: TBC", ""), ("Dropping next week", ""), (f"{TRAVIS} releases 31 December", "2026-12-31")])
def test_the_ways_a_drop_is_announced(line, day):
    coming = still_to_come(TRAVIS, said(line), MONDAY)
    assert coming is not None and coming.day == day
    assert still_to_come(TRAVIS, said("Dropping at 10:00 CET"), MONDAY) is None  # that is 9:00 here


def later(app, days=0, **more):
    """As if that much time had gone by, and the app was started anew since."""
    gone, watch = timedelta(days=days, **more), app.state.worker_pool.new_release
    back = lambda at: f"{datetime.fromisoformat(at) - gone:%Y-%m-%dT%H:%M}" if at else ""  # noqa: E731
    for entry in watch._limited.values():
        entry["at"] -= gone.total_seconds()
        entry["day"] = (datetime.fromisoformat(entry["day"]) - gone).date().isoformat() if days else entry["day"]
        entry["pieces"], entry["opened"] = {n: back(at) for n, at in entry.get("pieces", {}).items()}, [back(at) for at in entry.get("opened", [])]
    watch._save()
    watch._limited = watch._load()
    with app.state.session_factory() as db:
        for number, day, hour in db.execute(sql("SELECT id, out_on, out_at FROM drop_items WHERE out_on != ''")).all():
            at = back(f"{day}T{hour or '11:00'}")
            db.execute(sql("UPDATE drop_items SET out_on = :day, out_at = :hour WHERE id = :id"), {"id": number, "day": at[:10], "hour": at[11:]})
        db.commit()


def test_the_opening_that_was_promised_is_told_whatever_came_in_between(app, launch, monkeypatch):  # noqa: F811
    told, dunk = heard(app, monkeypatch), ("Supreme/Nike SB Dunk Low White", "https://www.size.co.uk/product/dunk/1/", "£114.99")
    day = f"{datetime.now(ZoneInfo('Europe/London')) + timedelta(days=3):%A}"
    launch([], post(*dunk, n=1, Status=f"Dropping {day} 11am"))
    launch([], post(*dunk, n=2, channel="other-monitor", Type="New Product"))  # the page is loaded: still that announcement
    assert [h.tag for h in told] == ["COMING DROP"] and launch.queries == []
    later(app, 1)
    launch([], post("Supreme/Nike Arc Crewneck Grey", "https://www.size.co.uk/product/arc/1/", "£148.00", n=3, Status="In Stock"))
    assert [h.tag for h in told] == ["COMING DROP", "LIMITED DROP"]
    later(app, 2)
    for n in (4, 5):
        launch([], post(*dunk, n=n, channel=f"monitor-{n}", Status="In Stock"))
    assert [h.tag for h in told] == ["COMING DROP", "LIMITED DROP", "LIMITED DROP"] and told[-1].title == dunk[0]
    later(app, 1)
    launch([], post(*dunk, n=6, channel="monitor-6", Status="In Stock"))
    assert len(told) == 3  # the opening was told, and a start of the app does not forget that


def test_a_page_that_is_loaded_in_the_morning_waits_for_its_hour_and_a_moved_day_counts(app, launch, monkeypatch):  # noqa: F811
    told, dunk = heard(app, monkeypatch), ("Supreme/Nike SB Dunk Low White", "https://www.size.co.uk/product/dunk/1/", "£114.99")
    now = datetime.now(timezone.utc)
    launch([], post(*dunk, n=1, Launch=f"<t:{int((now + timedelta(days=2, hours=2)).timestamp())}:F>"))
    launch([], post(*dunk, n=2, channel="monitor-2", Launch=f"<t:{int((now + timedelta(days=1, hours=2)).timestamp())}:F>"))  # a day earlier than they said
    later(app, 1)
    loaded = {"Type": "New Product", "Sizes": "UK 6 / UK 7 / UK 8"}
    launch([], post(*dunk, n=3, channel="monitor-3", **loaded))  # two hours before it opens
    assert [h.tag for h in told] == ["COMING DROP"] and launch.queries == []
    later(app, hours=3)
    launch([], post(*dunk, n=4, channel="monitor-4", **loaded))
    assert [h.tag for h in told] == ["COMING DROP", "LIMITED DROP"] and launch.queries


def test_the_public_lists_never_show_the_words_of_a_log(app, client):
    names = ("Pokemon 151 Elite Trainer Box - John Smith", "Nike Dunk Low Panda John Smith", "Nike Kobe 6 Protro Coals - John Smith", "Labubu Big Into Energy - kash_reseller")
    for n, name in enumerate(names):
        client.post("/api/ingest", json=order(name, n=n).model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret})
    for title in ("Palace Oakley Fleece - John Smith", "John Smith's Palace Oakley Fleece"):  # a member's post with a shop's link, where members do not write as a rule
        client.post("/api/ingest", json=order("PALACE OAKLEY FLEECE BLACK CAMO", n=9).model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret})
        client.post("/api/ingest", json=post(title, DSM + "fleece").model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret})
    logged, worn = client.get("/api/sneaker-log").json(), client.get("/api/wear-orders").json()
    for n in range(4):  # the same member three times and more
        client.post("/api/ingest", json=order("Nike Vomero 5 Black / John Smith", n=n).model_dump(), headers={"X-API-Key": app.state.settings.ingest_secret})
    logged, worn = client.get("/api/sneaker-log").json(), client.get("/api/wear-orders").json()
    assert not any(word in str([p["title"] for p in logged["products"]] + worn["products"]).lower() for word in ("john", "smith", "kash"))
    assert "Nike Dunk Low" in str(logged) and "Fleece" in str(worn)


UNCODED = [sale(p, f"Nike Air Jordan 4 Retro Black Cat UK {size} BNIB", size) for p, size in ((560, 8), (590, 9), (600, 10), (620, 11))]
KOBE, LOGO = "Nike Kobe 6 Protro 'Reverse Grinch'", "Supreme Box Logo Hooded Sweatshirt Black"


def pairs(title, *sales, end="BNIB"):
    return [sale(p, f"{title.replace(chr(39), '')} UK {size} {end}", n) for n, (p, size) in enumerate(sales, 1)]


@pytest.mark.parametrize("title,price,sales,alert,note", [
    # the release of 2020 does not price the one of today, whether or not one of the new ones was sold, and whatever the post says
    (CAT, "£189.99", [sale(195, "Air Jordan 4 Retro Black Cat FV5029-010 UK 5.5", 1), *(sale(p, "Air Jordan 4 Black Cat CU1110-010 UK 9 new", p) for p in (590, 600, 610))], 0, "of another release"),
    (CAT, "£189.99", [sale(p, "Air Jordan 4 Black Cat CU1110-010 UK 9 new", p) for p in (590, 600, 610)], 0, "of another release"),
    (CAT + " FV5029-010", "£189.99", [*(sale(p, "Air Jordan 4 Black Cat CU1110-010 UK 9 new", p) for p in (590, 600, 610)), *(sale(p, "Jordan 4 Retro Black Cat UK 9 new", p) for p in (595, 603, 605))], 0, "of another release"),
    (CAT, "£189.99", [sale(p, "Air Jordan 4 Black Cat FV5029-010 UK 9 new", p) for p in (290, 300, 310)], 1, ""),
    # usual sizes decide, and one cheaper pair decides nothing
    (KOBE, "£179.99", pairs(KOBE, (195, 9), (198, 10), (285, 6), (290, 6.5), (288, 12.5), (292, 13), (300, 14)), 0, ""),
    (KOBE, "£179.99", [*pairs(KOBE, (285, 8), (288, 8.5), (290, 9), (295, 10), (300, 10.5), (310, 11)), sale(218, "Nike Kobe 6 Protro Reverse Grinch FV4921-600 UK 8 BNIB", 20)], 1, ""),
    (KOBE, "£179.99", [sale(p, f"Nike Kobe 6 Protro Reverse Grinch {size} New", p) for p, size in ((195, "US 10"), (198, "Size 9"), (200, "9.5UK"), (290, "US 6"), (292, "EU 39"), (295, "US 13"), (300, "14 US"))], 0, ""),
    ("Palace - Men's Oakley Fleece - (Black Camo)", "£198.00", [sale(p, "Palace x Oakley Fleece Black Camo Size L BNWT", p) for p in (180, 330, 620)], 0, "too far apart to go by"),
    # what shows the earlier release was itself no sale to go by: worn, or of 2020. And 2016's code is 2016's, whatever it sells for
    (CAT, "£189.99", [*UNCODED, sale(430, "Nike Air Jordan 4 Black Cat CU1110-010 UK 9 used good condition", 9)], 0, "of another release"),
    (CAT, "£189.99", [*UNCODED, sale(605, "Nike Air Jordan 4 Black Cat 2020 UK 9 BNIB", 9)], 0, "of another release"),
    (CAT, "£189.99", UNCODED, 0, "of another release"),
    ("Air Jordan 4 Retro 'White Cement'", "£209.99", [sale(p, "Air Jordan 4 Retro White Cement 840606-192 UK 9 BNIB", p) for p in (315, 325, 330)], 0, "of another release"),
    ("Supreme®/The North Face® Mountain Parka Black", "£398.00", [*(sale(p, "Supreme x The North Face Mountain Parka Black L BNWT", p) for p in (640, 650, 660)), sale(655, "Supreme The North Face Mountain Parka Black FW18 M BNWT", 9)], 0, "of an earlier season"),
    # a style number that Nike goes on using is no sign of it, nor are children's pairs
    ("Travis Scott x Air Jordan 1 Low OG 'Velvet Brown'", "£129.99", [sale(p, "Travis Scott Air Jordan 1 Low Velvet Brown DM7866-202 UK 9 BNIB", p) for p in (390, 400, 410)], 1, ""),
    ("Air Jordan 1 Retro High OG 'Shattered Backboard'", "£164.99", [sale(p, "Air Jordan 1 Retro High OG Shattered Backboard DZ5485-008 UK 9 BNIB", p) for p in (270, 275, 280)], 1, ""),
    (KOBE, "£179.99", [*pairs(KOBE + " FV4921-600", (290, 7), (300, 8), (305, 9), (310, 10), (318, 11)), sale(140, "Nike Kobe 6 Protro Reverse Grinch FV4920-600 UK 4.5 BNIB", 8), sale(145, "Nike Kobe 6 Protro Reverse Grinch FV4920-600 UK 5 BNIB", 9)], 1, ""),
    (KOBE + " FV4921-600", "£179.99", [*pairs(KOBE, (300, 8), (305, 8.5), (310, 9), (315, 10), (320, 11)), sale(145, "Nike Kobe 6 Protro Reverse Grinch FV4920-600 UK 5 BNIB", 9)], 1, ""),
    # Supreme's bags come back every season as well, and a waist bag is no backpack
    ("Supreme Waist Bag Black", "£78.00", [sale(128, "Supreme Waist Bag Black FW18 BNWT", 1), sale(135, "Supreme Waist Bag SS18 Black Brand New", 2), sale(140, "Supreme Waist Bag FW17 Black DS", 3), sale(132, "Supreme SS19 Waist Bag Black New", 4)], 0, None),
    ("Supreme Backpack Black", "£148.00", [sale(p, "Supreme Backpack Black BNWT", p) for p in (230, 235, 240)], 0, "which season"),
    ("Supreme Shoulder Bag Red", "£68.00", [sale(p, "Supreme Shoulder Bag Black BNWT", p) for p in (128, 131, 135)], 0, None),
    ("Supreme Waist Bag Black FW23", "£78.00", [sale(p, "Supreme Waist Bag Black FW23 BNWT", p) for p in (128, 131, 135)], 1, ""),
    # last winter's box logo says nothing of this one
    (LOGO, "£158.00", [sale(p, f"{LOGO} FW23 Size L BNWT", p) for p in (325, 330, 335)], 0, None),
    (LOGO, "£158.00", [*(sale(p, f"{LOGO} FW23 Size L BNWT", p) for p in (325, 330, 335)), *(sale(p, f"{LOGO} Size M BNWT", p) for p in (172, 174, 175, 176, 178, 180))], 0, None)])
def test_only_sales_of_this_very_release_name_a_profit(app, launch, monkeypatch, title, price, sales, alert, note):  # noqa: F811
    heard(app, monkeypatch)
    alerts = launch(sales, post(title, DSM + "x" if "Palace" in title else "https://uk.supreme.com/products/x" if "Supreme" in title else "https://www.size.co.uk/product/x/1/", price))[0]
    assert len(alerts) == alert
    if note:
        assert note in drops(app)[0][3]


def test_last_winters_season_is_not_this_winters():
    last, undated = [(p, f"{LOGO} FW25 Size L BNWT") for p in (325, 330, 335)], [(p, f"{LOGO} Size M BNWT") for p in (172, 175, 178, 180)]
    assert prices(LOGO, *last) == prices(LOGO, *last, *undated) == [] and prices(LOGO + " FW25", *last, *undated) == [325, 330, 335]
    assert [streetwear._in_the_shops(s, day) for s, day in (("fw26", TODAY), ("ss26", TODAY), ("fw26", date(2027, 1, 20)), ("fw26", date(2027, 3, 1)), ("ss27", date(2027, 3, 1)))] == [True, False, True, False, True]


@pytest.mark.parametrize("title", [
    "Smith Rally Moto Goggle Red", "Everlast Punching Bag", "Shoei X-Fourteen Helmet Red", "Arc'teryx Mantis 26 Backpack Black", "Gucci GG Marmont Leather Belt Black", "Chrome Hearts Leather Wallet",
    "Nike Elite All Court 8P Basketball DO8258-855", "Nike Kids Academy Shin Guard DX4610-100", "UGG Comforter Set Queen", "UGG Pillow Sheepskin", "Merrell Hydration Pack 12L"])
def test_a_single_labels_goods_that_nobody_wears_go_by_the_ordinary_rules(title):
    assert lane_of(title) not in (SNEAKERS, STREETWEAR)


@pytest.mark.parametrize("title,season", [
    ("Supreme Skateboard Deck Arc Logo Red", True), ("Supreme Backpack Black FW26", True), ("Supreme Box Logo Belt Black", True), ("Palace Tri-Ferg Backpack Black", True), ("Supreme Smith Rally Moto Goggle Red", False), ("Supreme Shoei X-Fourteen Helmet Red", False)])
def test_supremes_and_palaces_bags_and_boards_are_searched_for_and_priced_by_their_season(title, season):
    assert lane_of(title) == STREETWEAR and streetwear.edge(title) and streetwear.names_one(title) and streetwear.every_season(title) == season


@pytest.mark.parametrize("title,lane", [
    ("Aime Leon Dore x New Balance Cricket Sweater Cream", STREETWEAR), ("Malbon Golf Club x adidas Samba Green", SNEAKERS), ("Nike SB Dunk Low Pro 'Beauty and the Beast' Special Box", SNEAKERS), ("The North Face x Undercover Soukuu Hike Backpack 38L Black", STREETWEAR),
    ("Nike Kobe 6 Protro Basketball Shoes Reverse Grinch", SNEAKERS)])
def test_a_drop_with_a_word_that_sounds_like_goods(title, lane):
    assert lane_of(title) == lane and streetwear.edge(title)


@pytest.mark.parametrize("title,price,was", [("The North Face 1996 Retro Nuptse Puffer Black", 170, 315), ("Patagonia Retro-X Fleece Natural", 120, 190), ("Carhartt WIP Nimbus Pullover Black", 60, 145), ("Burberry Check Cashmere Scarf", 180, 420)])
def test_a_good_winter_coat_well_reduced_is_looked_at(title, price, was):
    assert streetwear.edge(title, price, was) and not streetwear.edge(title, was, was) and streetwear.names_one(title)


# ---- what the look at the last version found (28 Dec 2026) ---------------------------------------------------------------
@pytest.mark.parametrize("title,day", [
    (f"{TRAVIS} - Launching 31 December", "2026-12-31"), (f"COMING SOON: {TRAVIS}", ""), (f"[COMING SOON] {TRAVIS}", ""), (f"{TRAVIS} - Coming Soon", ""), (f"UPCOMING: {TRAVIS}", ""), (f"{TRAVIS} dropping Thursday 8am", "2026-12-31"),
    (TRAVIS, None), ("Nike Kobe 6 Protro 'Coming Soon Pack' Black", None), ("Nike Air Max Drops of Jupiter", None), ("Supreme Friday Tee Black", None), (f"{TRAVIS} - Released 26 December", None)])
def test_the_title_itself_may_say_that_it_is_to_come(title, day):
    coming = still_to_come(title, f"[Embed 1]\nTitle: {title}\nURL: {SIZE}\nPrice: £139.99", MONDAY)
    assert coming is None if day is None else coming.day == day


@pytest.mark.parametrize("words,day", [
    ("Palace x Oakley Fleece £198 dropping tomorrow 11am {url}", "2026-12-29"), ("{ts} £139.99 dropping Thursday 8am {url}", "2026-12-31"), ("{ts} drops tomorrow 8am - £139.99 {url}", "2026-12-29"), ("Palace Oakley fleece £198 live now {url}", None)])
def test_a_line_typed_by_a_person_may_say_it_too(words, day):
    from app.routers.ingest import _title_of
    text = words.format(ts=TRAVIS, url=SIZE)
    coming = still_to_come(_title_of(text, [SIZE]), text, MONDAY)
    assert coming is None if day is None else coming.day == day


@pytest.mark.parametrize("line,at", [
    ("Info: Available to buy from 8am on Thursday 31 December", "2026-12-31T08:00"), ("Info: Thursday 31 December, 8am", "2026-12-31T08:00"), ("Status: Countdown page is live\nLaunch: Thursday 31 December 08:00", "2026-12-31T08:00"),
    ("Status: PREVIEW\nPreview to: 2026-12-31T08:00:00.000Z", "2026-12-31T08:00"), ("Release Date: Thursday 31 December\nStock: 1240", "2026-12-31T08:00"), ("Description: Friday 1st January. 11am GMT online, 11am in-store London.", "2027-01-01T11:00"),
    ("Description: 📅 02/01/27 ⏰ 8:00 AM", "2027-01-02T08:00"), ("Mark your calendars: 2nd January, 8AM.", "2027-01-02T08:00"), ("Launch: END. Launches | 02 Jan 2027 | 00:01", "2027-01-02T00:01"),
    ("Early links - drops 8am tomorrow\nSizes: UK 6 (12) | UK 7 (40)", "2026-12-29T08:00"), ("Tomorrow's drop: 11am online", "2026-12-29T11:00"), ("Status: Not available until 2 January", "2027-01-02T08:00"),
    ("Release Date: 2/1/2027, 8:00:00 AM", "2027-02-01T08:00"), ("Release Date: 29 December 2026", "2026-12-29T08:00"), ("Travis Scotts tonight 6pm", "2026-12-28T18:00")])
def test_more_ways_a_drop_is_announced_with_its_hour(line, at):
    coming = still_to_come(TRAVIS, said(line), MONDAY)
    assert coming is not None and coming.at == at


@pytest.mark.parametrize("lines", [
    ("Release Date: 29 December 2026", "Sizes: S - [ATC](https://a.co.uk/cart/1:1) M - [ATC](https://a.co.uk/cart/2:1)"), ("Release Date: 29 December 2026", "Sizes: Small [1+] / Medium [1+]"), ("Release Date: 29 December 2026", "Stock: UK 7 - HIGH / UK 8 - LOW"),
    ("Release Date: 29 December 2026", "Sizes: UK 7 - 12 / UK 8 - 4"), ("Release Date: 29 December 2026", "Sizes: UK 6: 14 left"), ("Release Date: 29 December 2026", "Sizes: 🟢 UK 7 | 🔴 UK 8"), ("Release Date: 29 December 2026", "Info: Available online now"),
    ("Release Date: 29 December 2026", "Info: In-store and online now"), ("Release: LIVE", "Date: 29 December 2026"), ("Info: Released 29 December in Asia, available here today",)])
def test_sizes_in_any_writing_show_that_it_is_there(lines):
    assert still_to_come(TRAVIS, said(*lines), MONDAY) is None


def test_a_page_keeps_to_the_hour_it_was_announced_for():
    loaded = said("Type: New Product", "Sizes: UK 6 / UK 7")
    assert still_to_come(TRAVIS, loaded, MONDAY, known="2026-12-28T11:00").at == "2026-12-28T11:00"
    assert still_to_come(TRAVIS, loaded, MONDAY.replace(hour=11), known="2026-12-28T11:00") is None and still_to_come(TRAVIS, loaded, MONDAY) is None
    assert still_to_come(TRAVIS, said("Status: In Stock"), MONDAY, known="2026-12-28T11:00") is None


@pytest.mark.parametrize("line", ["LIVE" + "!" * 60 + " grab a pair before Friday", "Drops " + "-" * 60 + " new hoodie Friday 11am", "Dropping " + "on at from the " * 600, "Dropping " + "~ " * 4000, "UK 8 (" * 900, "🟢 " * 3000, "Info: " * 1000, "\n" * 6000,
                                  "the pair " * 800 + "dropping Friday", "dropping " * 700, "Travis Scott " * 500 + "Friday 11am", "x\n" * 3000, "- \n" * 2000, " " * 6000, "|\n" * 3000, "UK 8\n" * 1200, "Dropped\n" * 800, "📅" * 4000, "📅\n" * 3000, "📅 " * 3000, "📅 ⏰🔥 " * 1500, "📅⏰ - " * 1500, "Info: 📅 " * 900, "⏰ 8am tomorrow " * 400, "Sizes 6, " * 700])
def test_no_line_takes_long_to_read(line):
    import time
    start = time.process_time()
    still_to_come(TRAVIS, said(line), MONDAY), still_to_come(line, line, MONDAY)
    assert time.process_time() - start < 1.5


OFFERS = ["Valid until Sunday 11:59pm", "Ending Sunday 11:59pm", "Reserve in store until Sunday 6pm", "Giveaway Sunday 8pm", "Voucher expires tomorrow 9am", "Pick up in store tomorrow 9am", "Held in basket until tomorrow 9am", "Must be ordered before tomorrow 5pm",
          "Members only until Friday 9am", "Open today 10am - 6pm", "Stock checked today 11:15am", "Missed Friday's drop? Still sizes here", "Leftovers from Saturday's drop", "Still up from Saturday's 8am release", "Today's drop still has sizes",
          "Dropped Saturday, still sizes", "Released on Saturday", "Launched Thursday", "Order now, arriving Wednesday 30 December", "Arriving tomorrow", "Order by 9pm, arriving tomorrow 11am",
          "Dropped Saturday 11am, still sizes", "Released Friday 8am, still all sizes", "Friday's 11am drop: still sizes", "last chance tonight 11pm", "last day Sunday 6pm", "closes tonight 11:58pm", "student discount Sunday 11pm", "delivers Tuesday 9am",
          "SNKRS Saturday 8am sold out instantly", "Saturday's drop. Restocked 8:45am", "In stores tomorrow 9am - 6pm", "JD Saturday 9am had a full size run", "Foot Locker today 10am - 8pm", "Saturday's drop is back at Footlocker, 8:45am restock", "Friday's 11am drop, now £120",
          "Dropped on SNKRS Saturday, still sizes here", "Dropped online Saturday and still sat", "Launched at Size? on Saturday, still sizes here", "Dropped at 8am on Saturday, still there", "These dropped on SNKRS Friday 8am"]
# (on lines of their own, where a calendar or a clock might be taken for the hour of a drop)
ENDS = ["20% off with code XMAS20 at checkout\n⏰ 11:59pm tonight", "⏰ 11:59pm tonight", "📅 Today\n⏰ Ends 11:59pm", "📅 31 December\n⏰ Ends 11:59pm", "Offer ends:\n📅 3 January 2027", "⏰ 9pm tonight for next day delivery", "Winter sale\n📅 31 December - 4 January", "Code EXTRA20 until\n📅 31 December",
        "📅 31 December - 4 January", "📅 Valid until 31 December", "£50 off\n⏰ 11:30pm tonight", "Half price\n⏰ 9pm tonight", "Was £190 now £139.99\n⏰ 11pm tonight", "Free next day delivery\n⏰ 9pm tonight", "Use XMAS20 at checkout\n📅 4 January", "📅 29/12/2026 - 04/01/2027", "Reduced from £190\n📅 4 January", "Use XMAS20\n⏰ 9pm tonight", "Flash deal\n⏰ 9pm tonight", "Price drop\n📅 4 January"]


@pytest.mark.parametrize("line", OFFERS)
def test_an_offers_end_a_collection_or_the_last_drop_is_no_day_to_come(line):
    from app.routers.ingest import _title_of
    assert still_to_come(TRAVIS, said("Info: " + line), MONDAY) is None and still_to_come(TRAVIS, said(line), MONDAY) is None
    for text in (f"Palace x Oakley Fleece Black Camo £198 {SIZE}\n{line}", f"Palace x Oakley Fleece Black Camo £198 {line} {SIZE}", f"Palace x Oakley Fleece Black Camo {line} £198 {SIZE}"):
        assert still_to_come(_title_of(text, [SIZE]), text, MONDAY) is None


@pytest.mark.parametrize("lines", ENDS)
def test_a_calendar_or_a_clock_beside_an_offer_is_its_end(lines):
    assert still_to_come(TRAVIS, said("Dover Street Market London\n" + lines), MONDAY) is None and still_to_come(TRAVIS, said("Description: " + lines), MONDAY) is None


@pytest.mark.parametrize("here", ["LIVE ON SIZE? 🔥", "LIVE", "Sizes: 6, 7, 8, 9, 10", "Low stock", "Only UK 10 left", "Full size run", "Just dropped", "Reduced online", "JD Status members can buy already", "Live at Footlocker", "Still available"])
@pytest.mark.parametrize("elsewhere", ["SNKRS Friday 8am", "In stores Friday 9am", "General release tomorrow 8am"])
def test_what_can_be_bought_here_does_not_wait_for_another_shop(here, elsewhere):
    assert still_to_come(TRAVIS, said(here, elsewhere), MONDAY) is None and still_to_come(TRAVIS, said(elsewhere), MONDAY) is not None
    assert still_to_come(TRAVIS, said(here, "Dropping Friday 8am"), MONDAY) is not None or "Still" in here  # (that word says when *this* one comes)


@pytest.mark.parametrize("hour,lines", [
    (16, "Released today at 8am, UK 7, 8 and 9 left at JD"), (19, "Dropped today at 8am, few sizes left"), (20, "Dropped at 11am, S and M left"), (16, "Out at 8am today, UK 10 only"), (16, "Launch Time: 08:00\nStatus: ACTIVE\nSizes: UK 7 [LOW]"), (16, "Release Time: 8:00 AM\nRelease Date: 28/12/2026"),
    (9, "Released at midnight, UK 7 and 8 left at END"), (9, "Launch: 00:01\nSizes: UK 7, UK 8"), (17, "Dropped this afternoon, UK 7 and 8 left"), (17, "Released this afternoon at Size?\nUK 7, 8"), (17, "Out this afternoon at JD\nUK 7, 8"), (20, "Dropped tonight, sizes left"), (20, "Dropping today at 8am")])
def test_what_came_out_today_is_there_in_the_evening(hour, lines):
    assert still_to_come(TRAVIS, said(lines), MONDAY.replace(hour=hour, minute=30)) is None


@pytest.mark.parametrize("lines,at", [
    ("Thursday 31 December 8am GMT\nSNKRS, Size?, JD\nSizes: UK 6 - 12\nRetail: £139.99\nResell: £600", "2026-12-31T08:00"), ("⏰ 8am tomorrow\n🛒 SNKRS\nSizes UK 3 - 12", "2026-12-29T08:00"), ("Tomorrow 8am on SNKRS\nAvailable at Size?, JD and END", "2026-12-29T08:00"),
    ("SNKRS RESTOCK\nTomorrow 8am", "2026-12-29T08:00"), ("SNKRS tomorrow 8am\nSizes UK 6-12", "2026-12-29T08:00"), ("Tomorrow 8am\nLow stock expected", "2026-12-29T08:00"), ("Tomorrow 8am\nFull size run", "2026-12-29T08:00"), ("Tomorrow 8am\nThey're already going for £400", "2026-12-29T08:00"), ("Sizes: UK 6 - UK 12\nSNKRS Thursday 8am", "2026-12-31T08:00"),
    ("11am today\nOnline and in store", "2026-12-28T11:00"), ("TODAY 11AM", "2026-12-28T11:00"), ("6pm tonight\nPassword needed", "2026-12-28T18:00"), ("Tonight 6pm", "2026-12-28T18:00"), ("Today at 6pm", "2026-12-28T18:00"),
    ("SNKRS 31 December 8am", "2026-12-31T08:00"), ("SNKRS 31st Dec, 8am", "2026-12-31T08:00"), ("Thursday 31 December 8am at END", "2026-12-31T08:00"), ("Thursday 8am - SNKRS / Size? / END", "2026-12-31T08:00")])
@pytest.mark.parametrize("described", ["", "Description: "])
def test_a_release_card_with_its_shops_and_sizes_is_an_announcement(described, lines, at):
    assert still_to_come(TRAVIS, said(described + lines), MONDAY).at == at


def test_the_label_in_front_of_the_day_may_be_the_goods_own():
    assert still_to_come("Palace x Oakley Fleece Black", said("Palace TODAY 11AM\nHoodies, tees, fleece"), MONDAY).at == "2026-12-28T11:00"
    assert still_to_come("Corteiz x Nike Air Max 95 Gutta Green", said("Corteiz tonight 6pm\nPassword needed"), MONDAY).at == "2026-12-28T18:00"


@pytest.mark.parametrize("line", ["LIVE", "🚨 LIVE 🚨", "Live on site", "Dropped early", "Just dropped", "They're up", "Restocked", "Status: LIVE", "Description: Status: Live!!", "Status: Available", "Checkouts going through"])
def test_an_announced_page_that_goes_up_early_is_there(line):
    assert still_to_come(TRAVIS, said(line), MONDAY, known="2026-12-31T11:00") is None
    assert still_to_come(TRAVIS, said("Status: Coming Soon", "Sizes: UK 7"), MONDAY, known="2026-12-31T11:00") is not None


@pytest.mark.parametrize("hour,line,at", [
    (9, "Dropping at midnight", "2026-12-29T00:00"), (14, "Dropping tonight at 00:01", "2026-12-29T00:01"), (14, "Dropping tonight", "2026-12-28T18:00"), (14, "Live tonight", "2026-12-28T18:00"), (20, "Dropping tonight", None), (20, "Drops tonight at 12am", "2026-12-29T00:00"), (20, "Launch: 00:00", "2026-12-29T00:00"),
    (20, "Dropping at 8am", "2026-12-29T08:00"), (14, "Dropping at 11am", None), (0, "Launch: 00:01", None), (9, "Live today", None),
    (9, "Dropping later today", "2026-12-28T18:00"), (15, "Dropping later today", "2026-12-28T18:00"), (9, "Dropping in an hour", "2026-12-28T10:03"), (9, "Dropping in half an hour", "2026-12-28T09:33"), (15, "8am tomorrow", "2026-12-29T08:00"), (15, "8am tomorrow on SNKRS", "2026-12-29T08:00"), (9, "Not live until Friday 8am", "2027-01-01T08:00")])
def test_tonight_and_midnight_are_the_coming_ones(hour, line, at):
    coming = still_to_come(TRAVIS, said(line), MONDAY.replace(hour=hour, minute=3))
    assert (coming.at if coming else None) == at


@pytest.mark.parametrize("lines,at", [
    ("📅 Tomorrow\n⏰ 11am", "2026-12-29T11:00"), ("Description: 📅 Tomorrow\n⏰ 11am", "2026-12-29T11:00"), ("📅 This Friday\n⏰ 8am", "2027-01-01T08:00"), ("📅 This Saturday\n📍 SNKRS\n💷 £139.99", "2027-01-02T08:00"), ("📅 On 1 January\n⏰ 8am", "2027-01-01T08:00"), ("📅 Tomorrow", "2026-12-29T08:00"),
    ("📅 Tomorrow (29th December)\n⏰ 11am", "2026-12-29T11:00"), ("📅 New Year's Day\n⏰ 8am", "2027-01-01T08:00"), ("📅 EU/UK: 1 January 2027", "2027-01-01T08:00"), ("Description: 📅 Date: 1 January 2027", "2027-01-01T08:00"), ("📅 At 8am on Friday", "2027-01-01T08:00"),
    ("📅 31 December 2026\nStyle Code DM7866-202", "2026-12-31T08:00"), ("📅 Thursday 31st December\n⏰ 8AM\n🎯 Resale £300+\nCode: DM7866-202", "2026-12-31T08:00"), ("📅 31 December 2026\n⏰ 8am\nLast chance to enter the raffle today", "2026-12-31T08:00"),
    *((f"📅 31 December 2026\n⏰ 8am\n{more}", "2026-12-31T08:00") for more in ("Online only, until sold out", "No code needed", "Page will be password protected until launch", "Hold until spring for best profit", "Discount codes will not work", "This won't be hitting the sale")),
    ("🎟 Raffle ends 30 December\n📅 31 December 8am online FCFS\n💷 £139.99", "2026-12-31T08:00"), ("🎟 Raffle closes 30 December\n📅 31 December\n⏰ 8am\n👟 Sizes UK 6-12", "2026-12-31T08:00"), ("🔐 Code on Instagram\n📅 Friday 1 January\n⏰ 6pm", "2027-01-01T18:00"),
    ("When? Friday 1 January 11am\nWhere? Online and in store", "2027-01-01T11:00"), ("Restock tomorrow 8am on SNKRS", "2026-12-29T08:00"),
    *((f"{icon}{words}", at) for icon in ("📅 ", "🗓️ ", "") for words, at in (("Dropping Thursday 31 December 11am", "2026-12-31T11:00"), ("Drops Friday 11am", "2027-01-01T11:00"), ("Drops <t:1798704000:F>", "2026-12-31T08:00"), ("Launching Thursday 31 December at 8am", "2026-12-31T08:00"),
        ("Release date 31 December", "2026-12-31T08:00"), ("Available from 31 December", "2026-12-31T08:00"), ("Goes live tomorrow 8am", "2026-12-29T08:00"), ("Release (UK): 31 December 2026", "2026-12-31T08:00"), ("Release Date - 31/12/2026", "2026-12-31T08:00"))),
    ("Pre-orders open tomorrow 11am", "2026-12-29T11:00"), ("Pre-orders open tmrw 11am", "2026-12-29T11:00"), ("Pre-orders open 11am Friday", "2027-01-01T11:00"), ("Pre-order live tomorrow 9am", "2026-12-29T09:00"), ("Available to pre-order tomorrow 9am", "2026-12-29T09:00"),
    ("Pre-orders open 31 December", "2026-12-31T08:00"), ("Release Date: 26 February 2027\nPre-orders open tomorrow 9am", "2026-12-29T09:00"), ("Pre-orders open: <t:1798704000:F>", "2026-12-31T08:00"), ("Pre-orders go live Friday 9am", "2027-01-01T09:00"), ("Pre-orders open today at 6pm", "2026-12-28T18:00"),
    ("These go live tomorrow 11am", "2026-12-29T11:00"), ("They go live Friday 8am", "2027-01-01T08:00"), ("Jordans go live Friday 9am", "2027-01-01T09:00"), ("DSML tomorrow 11am", "2026-12-29T11:00"), ("SNKRS tomorrow 8am", "2026-12-29T08:00"), ("Nike SNKRS tomorrow 8am", "2026-12-29T08:00"),
    ("Footpatrol tomorrow 8am", "2026-12-29T08:00"), ("In stores tomorrow 9am", "2026-12-29T09:00"), ("In-store and online tomorrow 9am", "2026-12-29T09:00"), ("Online from tomorrow 11am", "2026-12-29T11:00"), ("General release Friday 8am", "2027-01-01T08:00"), ("Limited drop tomorrow 11am", "2026-12-29T11:00"),
    ("Palace x Oakley this Friday 11am", "2027-01-01T11:00"), ("Palace week 5 tomorrow 11am", "2026-12-29T11:00"), ("Friday's drop: Palace x Oakley 11am", "2027-01-01T11:00"), ("This Friday's drop: 11am", "2027-01-01T11:00"), ("Tomorrow's drop, 11am", "2026-12-29T11:00"), ("Tomorrow's drop", "2026-12-29T08:00"), ("Tomorrow's drop: Palace x Oakley", "2026-12-29T08:00"),
    ("📅 31 December 2026\n⏰ 8AM\nFree delivery over £100", "2026-12-31T08:00"),
    ("Tomorrow's drop: 11am online", "2026-12-29T11:00"), ("Friday's 11am drop - be ready", "2027-01-01T11:00"), ("Live links for tomorrow's 8am drop", "2026-12-29T08:00"), ("Travis Scotts tonight 6pm, be ready", "2026-12-28T18:00"),
    ("📅 31 December 2026\n⏰ 8AM", "2026-12-31T08:00"), ("🗓️ Friday 1st January\n⏰ 11AM GMT", "2027-01-01T11:00"), ("📅 Release Date: 31 December 2026", "2026-12-31T08:00"), ("⏰ 8AM GMT tomorrow", "2026-12-29T08:00"), ("📅 Today\n⏰ 11AM", "2026-12-28T11:00"),
    ("Status: ACTIVE\nMethod: LEO\nLaunch Date: 30/12/2026 08:00", "2026-12-30T08:00"), ("Status: ACTIVE\nLaunch: <t:1798797600:F>", "2027-01-01T10:00"), ("Pre-orders open Friday 11am", "2027-01-01T11:00"), ("Info: Available to pre-order from Friday 11am", "2027-01-01T11:00"),
    ("Release Date: 02/01/2027, 8:00:00 am", "2027-01-02T08:00"), ("Release Date: 2/1/2027, 8:00:00 AM", "2027-02-01T08:00"), ("Released this Friday", "2027-01-01T08:00"), ("Landing Thursday", "2026-12-31T08:00")])
def test_and_these_are(lines, at):
    coming = still_to_come(TRAVIS, said(lines), MONDAY)
    assert coming is not None and coming.at == at


@pytest.mark.parametrize("status", ["Status: Pre-order available", "Info: Available to pre-order", "Info: Pre-orders open", "Status: Preorder live", "Info: Open for pre-order", "Status: Available for pre-order",
                                    "Pre-order", "PRE-ORDER", "Description: Pre-order", "Pre-orders open at size?", "Pre-orders open on SNKRS", "Pre-order live today", "Type: Pre-order Launch", "Pre-orders open until Friday", "Pre-order: Yes", "Status: Pre Order", "Pre Order: Yes", "Pre orders are open", "Pre-order at Size?", "You can pre-order these at size?", "Pre-order today!", "Pre-order here", "Pre-order £139.99", "Pre-orders just opened"])
def test_what_can_be_ordered_beforehand_is_for_sale(status):
    assert still_to_come(TRAVIS, said(status, "Release Date: 26 February 2027"), MONDAY) is None


@pytest.mark.parametrize("title", [TRAVIS + " [Pre-Order]", TRAVIS + " - Pre-Order", "Pre-order: " + TRAVIS, TRAVIS + " (PRE ORDER)", "Pre-Order " + TRAVIS])
def test_nor_does_the_title_of_a_pre_order_wait_for_the_day_it_is_sent_out(title):
    assert still_to_come(title, f"[Embed 1]\nTitle: {title}\nPrice: £139.99\nRelease Date: 26 February 2027", MONDAY) is None
    for line in ("Pre-orders open Friday", "Status: Coming Soon", "Dropping tomorrow 9am"):
        assert still_to_come(title, f"[Embed 1]\nTitle: {title}\nPrice: £139.99\n{line}\nRelease Date: 26 February 2027", MONDAY) is not None


def test_a_page_that_goes_up_a_minute_early_is_there_and_a_mere_count_before_the_day_is_not():
    known, sizes = "2026-12-28T09:01", "Sizes: UK 6 / UK 7"
    assert still_to_come(TRAVIS, said("Type: New Product", sizes), MONDAY, known=known) is None and still_to_come(TRAVIS, said("Type: New Product", sizes), MONDAY, known="2026-12-28T09:30") is not None
    assert still_to_come(TRAVIS, said("Stock: 45", sizes), MONDAY, known="2027-01-01T11:00") is not None  # loaded beforehand
    for more in ("Stock: 45", sizes, "Sizes: UK 7 (12) / UK 8 (3)"):  # the monitor repeats the hour, one minute before it
        assert still_to_come(TRAVIS, said("Launch: 09:01", more), MONDAY) is None and still_to_come(TRAVIS, said("Launch: 09:31", more), MONDAY).at == "2026-12-28T09:31"
    assert still_to_come(TRAVIS, said("Dropping at 9:05"), MONDAY).at == "2026-12-28T09:05"  # somebody's word, and no page yet
    assert still_to_come(TRAVIS, said("Dropping in 9 minutes", sizes), MONDAY, known="2026-12-28T09:09") is not None  # it says itself that it is not there
    assert still_to_come(TRAVIS, said("Status: Coming Soon", "Launch: 09:09", sizes), MONDAY) is not None


def test_another_shop_hours_later_is_another_chance():
    promise = {"at": "2026-12-31T08:00", "pieces": {"1": "2026-12-31T08:00", "2": "2026-12-31T08:03", "3": "2026-12-31T11:00"}, "opened": ["2026-12-31T08:00"]}
    assert new_release._opens_now(promise, 2, "2026-12-31T08:04", 0) is None and new_release._opens_now(promise, 9, "2026-12-31T11:05", 0) == "2026-12-31T11:00"


def test_pieces_that_open_within_minutes_of_each_other_are_one_opening(app, launch, monkeypatch):  # noqa: F811
    told, now = heard(app, monkeypatch), datetime.now(timezone.utc)
    pieces = [(f"Palace - Men's Oakley {name}", DSM + f"p{n}", "£198.00") for n, name in enumerate(("Fleece - (Black Camo)", "Track Jacket - (Navy)", "Jacket - (White)"))]
    for n, piece in enumerate(pieces):
        launch([], post(*piece, n=n, Launch=f"<t:{int((now + timedelta(days=1, minutes=n)).timestamp())}:F>"))
    later(app, 1, minutes=5)
    for n, piece in enumerate(pieces):
        launch([], post(*piece, n=10 + n, channel="monitor-2", Status="In Stock"))
    assert [h.tag for h in told] == ["COMING DROP", "LIMITED DROP"]


@pytest.mark.parametrize("sale,sizes", [
    ("Nike Air Jordan 4 UK 9 White Cement", [9]), ("Nike Air Max 95 UK 9", [9]), ("JJJJound New Balance 990v3 UK 9 Brown", [9]), ("New Balance M990GL6 UK 10", [10]), ("Yeezy 350 V2 UK 9", [9]), ("Kobe 6 EU 44 UK 9", [9]), ("Kobe 6 US 12 UK 11", [11]),
    ("Jordan 4 9.5UK", [9.5]), ("Air Jordan 4 UK stock", []), ("Kobe 6 US 10", [9]), ("Dunk Low Size 9", [9]), ("Jordan 1 EU 44", [9]), ("Jordan 4 GS 4.5 UK", [4.5]),
    ("JJJJound 990v3 Brown 9 UK 44 EU New", [9]), ("Samba OG 9 UK 10 US 44 EU", [9]), ("Size 9 UK 10 US", [9]), ("Jordan 4 6 UK 7 US", [6]), ("White Cement 5 UK 38 EU", [5]), ("Dunk Low Pro SB 9 UK", [9]), ("Air Jordan 4 Retro 9 UK", [9]), ("Handball Spezial 9 UK", [9]), ("Samba OG 44 EU", [9]), ("Kobe 6 Size 44 New", [9]),
    ("UK 9 / US 10 / EU 44", [9]), ("Jordan 4 UK 9 / 44 EU", [9]), ("Air Max 1 9 UK", [9]), ("Air Max 95 US 8W", [5.5]), ("Jordan 1 US 6Y", []), ("Kobe 6 Size 9 UK Seller", [9]), ("Shox R4 UK 9", [9]), ("Gel-Kayano 14 UK 9 / 44 EU", [9]), ("Samba UK 7-11", [7, 11]),
    ("Samba UK 8.5 / 42 2/3", [8.5]), ("Samba UK 9 (43 1/3)", [9]), ("Samba UK 8 1/2", [8.5]), ("Samba UK 8½", [8.5]), ("XT-6 UK 9 - 43 1/3", [9]), ("Jordan 1 US M 9.5 / W 11", [8.5]), ("Jordan 1 US W 11 / M 9.5", [8.5])])
def test_the_number_in_front_of_uk_is_no_size_where_one_stands_behind_it(sale, sizes):
    assert streetwear._sizes_of(sale) == sizes


CEMENT, WAS = "Air Jordan 4 Retro 'White Cement'", "£124.99"


@pytest.mark.parametrize("title,price,was,sales,alert,note", [
    # sizes: these are no children's pairs, and UK 9 is a usual one
    (CEMENT, "£189.99", "", [(225, "Nike Air Jordan 4 UK 9 White Cement FV5029-100 BNIB"), (219, "Nike Air Jordan 4 UK 8.5 White Cement FV5029-100 New"), (345, "Air Jordan 4 Retro OG White Cement UK 9 DS"), (330, "Jordan 4 Retro White Cement UK 10 Brand New"), (350, "Air Jordan 4 Retro OG White Cement Size UK 8")], 0, None),
    ("JJJJound x New Balance 990v3 Brown", "£249.99", "", [(335, "JJJJound x New Balance 990v3 UK 9 Brown New"), (330, "JJJJound New Balance 990v3 UK 8.5 Brown BNIB"), (338, "New Balance x JJJJound 990v3 UK 10 Brown"), (520, "New Balance 990v3 JJJJound Brown UK 13"), (510, "New Balance 990v3 JJJJound Brown UK 5"), (525, "New Balance 990v3 JJJJound Brown UK 12.5")], 0, None),
    # one new pair, or pairs that say the year, beside the old ones that say nothing
    (CEMENT, "£189.99", "", [(219, "Nike Air Jordan 4 UK 8.5 White Cement FV5029-100 New"), (345, "Air Jordan 4 Retro OG White Cement UK 9 DS"), (330, "Jordan 4 Retro White Cement UK 10 Brand New"), (350, "Air Jordan 4 Retro OG White Cement Size UK 8")], 0, "of another release"),
    (CEMENT, "£189.99", "", [(222, "Air Jordan 4 Retro White Cement 2026 UK 8.5 New"), (320, "Air Jordan 4 Retro OG White Cement UK 9 DS"), (330, "Jordan 4 Retro White Cement UK 10 Brand New"), (325, "Air Jordan 4 OG White Cement UK 8 deadstock")], 0, "of another release"),
    # Nike's old numbers that are still in use, and what sells below the shop's full price, are no treasure of years ago
    ("Air Jordan 1 Low 'Reverse Black Toe'", "£65.00", WAS, [(108, "Nike Air Jordan 1 Low Reverse Black Toe 553558-163 UK 9 New"), (112, "Air Jordan 1 Low Reverse Black Toe UK 8 BNIB"), (110, "Jordan 1 Low Reverse Black Toe 553558-163 UK 10")], 1, ""),
    ("Air Jordan 13 Retro 'Wolf Grey'", "£110.00", "£189.99", [(188, "Air Jordan 13 Retro Wolf Grey 414571-160 UK 9 New"), (190, "Jordan 13 Wolf Grey UK 8 BNIB"), (192, "Air Jordan 13 Wolf Grey 414571-160 UK 10")], 1, ""),
    # but these are
    ("Nike SB Dunk Low Pro 'Pigeon'", "£119.99", "", [(340, "Nike SB Dunk Low Pigeon 304292-011 UK 9"), (350, "Nike SB Dunk Low Pigeon 304292-011 UK 10 DS"), (345, "Nike Dunk Low Pro SB Pigeon UK 8 304292-011")], 0, "of another release"),
    ("Travis Scott x Air Jordan 4 Retro 'Cactus Jack'", "£199.99", "", [(610, "Travis Scott Air Jordan 4 Cactus Jack 308497-406 UK 9"), (625, "Travis Scott x Air Jordan 4 Retro Cactus Jack UK 8 New"), (640, "Travis Scott Air Jordan 4 Cactus Jack 308497-406 UK 10 BNIB")], 0, "of another release"),
    ("Air Jordan 1 Retro High OG 'Royal'", "£169.99", "", [(262, "Air Jordan 1 Retro High OG Royal 2017 555088-007 UK 9 DS"), (265, "Air Jordan 1 Retro High OG Royal UK 10 New"), (260, "Air Jordan 1 Retro High OG Royal UK 8 DS")], 0, "of another release"),
    ("Supreme®/The North Face® Nuptse Jacket Black", "£398.00", "", [(620, "Supreme The North Face Nuptse Jacket Black L FW16"), (610, "Supreme The North Face Nuptse Jacket Black M BNWT"), (615, "Supreme The North Face Nuptse Black Jacket L New"), (625, "Supreme The North Face Nuptse Jacket Black XL")], 0, "of an earlier season"),
    ("Air Jordan 4 Retro 'White Cement'", "£99.99", "£189.99", [(204, "Air Jordan 4 Retro White Cement 840606-192 UK 9"), (206, "Air Jordan 4 White Cement 840606-192 UK 8 DS"), (205, "Jordan 4 White Cement UK 10 840606-192")], 0, "of another release"),
    (CEMENT, "£189.99", "", [(219, "Nike Air Jordan 4 UK 8.5 White Cement FV5029-100 New"), (310, "Air Jordan 4 Retro OG White Cement UK 9 DS"), (315, "Jordan 4 Retro White Cement UK 10 Brand New"), (316, "Air Jordan 4 Retro OG White Cement Size UK 8")], 0, "of another release"),
    # one dated pair that went cheaper takes nothing from those with this very number
    ("Travis Scott x Air Jordan 1 Low OG 'Velvet Brown' DM7866-202", "£139.99", "", [*((p, f"Travis Scott Air Jordan 1 Low Velvet Brown DM7866-202 UK {n}") for n, p in ((8, 420), (9, 430), (10, 440), (8.5, 425))), (360, "Travis Scott Air Jordan 1 Low Velvet Brown 2025 UK 7 New")], 1, ""),
    ("Nike Kobe 6 Protro 'Coals' IO6261-001", "£179.99", "", [*((p, f"Nike Kobe 6 Protro Coals IO6261-001 UK {n}") for n, p in ((8, 300), (9, 305), (10, 310))), (255, "Nike Kobe 6 Protro Coals 2026 UK 7")], 1, ""),
    # the size row the other way round
    ("JJJJound x New Balance 990v3 Brown", "£249.99", "", [(335, "JJJJound New Balance 990v3 Brown 9 UK 44 EU New"), (330, "JJJJound New Balance 990v3 Brown 8.5 UK 43 EU BNIB"), (338, "New Balance JJJJound 990v3 Brown 10 UK 45 EU"), (520, "New Balance 990v3 JJJJound Brown UK 13"), (510, "New Balance 990v3 JJJJound Brown UK 5"), (525, "New Balance 990v3 JJJJound Brown UK 12.5")], 0, None),
    ("Wales Bonner x adidas Samba OG 'Silver'", "£149.99", "", [(215, "Wales Bonner x adidas Silver Samba OG 9 UK"), (210, "Wales Bonner adidas Silver Samba OG 8.5 UK New"), (220, "adidas Wales Bonner Silver Samba 10 UK"), (320, "Wales Bonner adidas Silver Samba OG UK 12"), (325, "Wales Bonner adidas Silver Samba OG UK 5"), (330, "Wales Bonner adidas Silver Samba OG UK 12.5")], 0, None),
    # style numbers still in use, and a pair of 2023 that comes back
    ("Air Jordan 4 Retro Women's 'Metallic Gold'", "£119.99", "£189.99", [(245, "Air Jordan 4 Retro Womens Metallic Gold AQ9129-170 UK 5 New"), (240, "Air Jordan 4 Metallic Gold Womens AQ9129-170 UK 6"), (250, "Jordan 4 Metallic Gold Womens UK 5.5 New")], 1, ""),
    ("Nike Kobe 8 Protro 'Halo'", "£169.99", "", [(260, "Nike Kobe 8 Protro Halo UK 9 New"), (265, "Nike Kobe 8 Protro Halo UK 10 BNIB"), (255, "Kobe 8 Protro Halo UK 8.5 New"), (250, "Nike Kobe 8 Protro Halo 2023 UK 8 New")], 1, ""),
    ("Nike Kobe 6 Protro 'Coals'", "£179.99", "", [*((p, f"Nike Kobe 6 Protro Coals 2026 UK {n} New") for n, p in ((9, 300), (8, 305), (10, 310))), (250, "Nike Kobe 6 Coals Protro IO6261-001 UK 7")], 1, ""),
    # two dated ones that agree are a release of their own, and the cheaper of two counts
    ("Nike Kobe 8 Protro 'Halo'", "£169.99", "", [(300, "Nike Kobe 8 Protro Halo FJ9364-100 UK 9 New"), (305, "Nike Kobe 8 Protro Halo FJ9364-100 UK 10 BNIB"), (310, "Kobe 8 Protro Halo FJ9364-100 UK 8.5 New"), (205, "Nike Kobe 8 Protro Halo 2026 UK 8 New"), (208, "Nike Kobe 8 Protro Halo 2026 UK 9 New")], 0, None),
    # the style number of the pairs of 2020 says enough, also where they cost only half as much again
    ("Air Jordan 4 Retro 'Fire Red'", "£204.99", "", [(300, "Nike Air Jordan 4 Retro Fire Red DC7770-160 UK 9 New"), (310, "Air Jordan 4 OG Fire Red DC7770-160 UK 10 BNIB"), (315, "Nike Air Jordan 4 Retro Fire Red DC7770-160 UK 8 Brand New")], 0, "of another release"),
    ("Nike Kobe 6 Protro 'Grinch' IO1111-300", "£179.99", "", [(275, "Nike Kobe 6 Protro Grinch UK 9 New"), (280, "Nike Kobe 6 Protro Grinch UK 10 BNIB"), (270, "Kobe 6 Protro Grinch UK 8.5 New"), (285, "Nike Kobe 6 Protro Grinch CW2190-300 UK 8")], 0, "of another release"),
    # reduced, and sold for less than it cost before: no sought-after pair of ten years ago
    ("Air Jordan 14 Retro 'Black Toe'", "£119.99", "£209.99", [(175, "Air Jordan 14 Retro Black Toe 487471-160 UK 9 New"), (180, "Air Jordan 14 Black Toe UK 10 New"), (178, "Jordan 14 Retro Black Toe 487471-160 UK 8 BNIB")], 1, ""),
    ("Nike Air Foamposite One 'Metallic Red'", "£109.99", "£219.99", [(175, "Nike Air Foamposite One Metallic Red 314996-610 UK 9 New"), (180, "Nike Air Foamposite One Metallic Red 314996-610 UK 10"), (178, "Nike Foamposite One Metallic Red UK 8 BNIB")], 1, ""),
    # the only release there is, with the style number it has had since 2019
    ("Air Jordan 11 Retro Women's 'Neapolitan'", "£129.99", "£209.99", [(240, "Nike Air Jordan 11 Retro Neapolitan Womens AR0715-101 UK 5 New"), (245, "Air Jordan 11 Neapolitan Women's UK 5.5 BNIB"), (250, "Nike Air Jordan 11 Neapolitan Womens UK 6"), (243, "Jordan 11 Neapolitan Womens UK 4")], 1, ""),
    # a pair of 2020 that went for twice as much says that these are not of 2020
    ("Air Jordan 4 Retro 'Black Cat'", "£149.99", "£204.99", [*((p, f"Nike Air Jordan 4 Retro Black Cat UK {n} BNIB") for n, p in ((7, 245), (8, 250), (9, 252), (10, 255), (11, 260))), (560, "Nike Air Jordan 4 Black Cat CU1110-010 UK 9 New")], 1, ""),
    # thirds of the European size are no British ones
    ("Wales Bonner x adidas Samba OG 'Silver'", "£149.99", "", [(185, "Wales Bonner x adidas Samba OG Silver UK 8.5 / 42 2/3 New"), (190, "adidas Wales Bonner Samba OG Silver UK 9 / 43 1/3 BNIB"), (290, "Wales Bonner adidas Samba OG Silver UK 4 / 36 2/3 New"), (295, "Wales Bonner adidas Samba OG Silver UK 5 / 38 New"), (300, "Wales Bonner adidas Samba OG Silver UK 12 / 47 1/3 New")], 0, None),
    # a restock: the year it first came out, beside the number it still has
    ("Nike Kobe 6 Protro 'Reverse Grinch'", "£179.99", "", [(295, "Nike Kobe 6 Protro Reverse Grinch FV4921-600 UK 9 New"), (300, "Nike Kobe 6 Protro Reverse Grinch FV4921-600 UK 10"), (290, "Kobe 6 Protro Reverse Grinch UK 8.5 BNIB"), (305, "Nike Kobe 6 Protro Reverse Grinch 2023 UK 9 New")], 1, ""),
    # Supreme's and Palace's things without a name of their own, by this season's sales
    ("Supreme Leather Wallet Black FW26", "£118.00", "", [(p, "Supreme Leather Wallet Black FW26 BNWT") for p in (200, 205, 210)], 1, ""),
    ("Supreme Windstopper Gloves Black FW26", "£68.00", "", [(p, "Supreme Windstopper Gloves Black FW26 New") for p in (130, 132, 135)], 1, ""),
    ("Palace Tri-Ferg Skateboard Deck 8.25", "£55.00", "", [(p, "Palace Tri-Ferg Skateboard Deck 8.25 New") for p in (98, 100, 105)], 0, "which season")])
def test_what_the_last_look_at_the_prices_found(app, launch, monkeypatch, title, price, was, sales, alert, note):  # noqa: F811
    heard(app, monkeypatch)
    page = "https://uk.supreme.com/products/x" if "Supreme" in title else DSM + "x" if "Palace" in title else "https://www.footlocker.co.uk/en/product/x/1.html" if was else "https://www.size.co.uk/product/x/1/"
    alerts = launch([sale(p, name, n) for n, (p, name) in enumerate(sales, 1)], post(title, page, price, was=was))[0]
    assert len(alerts) == alert
    if note:
        assert note in drops(app)[0][3]


@pytest.mark.parametrize("title,words", [
    ("Palace Tri-Ferg Skateboard Deck 8.5 AW26", "palace tri ferg deck"), ("Supreme Neck Pouch Red FW26", "supreme neck pouch"), ("Supreme Duffel Bag Black FW26", "supreme duffel black"), ("Supreme Waist Bag Black", "supreme waist black bag"),
    ("Supreme Ski Goggles Black FW26", "supreme black goggles"), ("Air Jordan 11 Retro 'Space Jam'", "jordan 11 space jam"), ("Air Jordan 11 Retro Low 'Space Jam'", "jordan 11 low space jam"),
    ("Corteiz x Nike Shox R4 'Black Widow'", "corteiz shox r4 widow"), ("Supreme®/Nike® Shox Ride 2 White", "supreme shox ride 2 white"), ("Kith x Asics Gel-Lyte III 'Marvel Venom'", "kith marvel gel lyte iii venom"), ("Off-White x Air Jordan 1 Retro High OG 'Alaska'", "off white jordan 1 high alaska"),
    ("Virgil Abloh Archive x Air Jordan 1 'Alaska'", "virgil abloh jordan 1 alaska"), ("Balenciaga Triple S White", "balenciaga triple s white"), ("Awake NY x Jordan Air Ship 'Navy'", "awake air ship navy")])
def test_only_words_that_sellers_write_are_searched_for(title, words):
    assert search_words(title) == words


@pytest.mark.parametrize("title", ["Supreme®/Nike® SB Air Max CB 94 Low", "Travis Scott x Jordan Jumpman Jack TR 'Bright Cactus'", "NOCTA x Nike Hot Step 2 'Total Orange'", "Travis Scott x Nike Zoom Field Jaxx", "Supreme®/Nike® Air Max Goadome", "Stussy x Nike LD-1000", "Awake NY x Jordan Air Ship"])
def test_a_shoe_of_two_labels_needs_no_name_that_is_known_here(app, launch, monkeypatch, title):  # noqa: F811
    told = heard(app, monkeypatch)
    assert streetwear.kind_of(title) == SNEAKERS and streetwear.edge(title, 150, 150)
    launch([], post(title, "https://www.size.co.uk/product/x/1/", "£158.00"))
    with app.state.session_factory() as db:
        assert db.query(DropItem).count() == 1  # on the Limited Drops page
    assert [h.tag for h in told] == (["LIMITED DROP"] if streetwear.is_collaboration(title) else [])  # Stussy and Awake are listed without an alert


@pytest.mark.parametrize("title", ["Supreme®/Nike® Umbrella Black", "Nike x Stussy Water Bottle", "Palace x adidas Football", "Supreme/Nike Collection", "Supreme x Spalding Basketball", "Nike Pegasus 41"])
def test_and_what_is_no_shoe_does_not_become_one(title):
    assert streetwear.kind_of(title) != SNEAKERS


@pytest.mark.parametrize("text,hour,opens", [
    ("Live later today on SNKRS", 9, "2026-12-28T18:00"),
    ("Out later today on SNKRS", 9, "2026-12-28T18:00"),
    ("Live at midnight tonight on END", 9, "2026-12-29T00:00"),
    ("Release: Tonight 00:01", 10, "2026-12-29T00:01"),
    ("Release Time: 08:00\nRelease Date: 31/12/2026", 9, "2026-12-31T08:00"),
    ("Release Time: 08:00\nRelease Date: 31/12/2026", 18, "2026-12-31T08:00"),
    ("Launch Time: 08:00 GMT\nLaunch Date: 31 December 2026", 20, "2026-12-31T08:00"),
    ("Live at 8am on SNKRS", 20, "2026-12-29T08:00"),
    ("Launch: 8am SNKRS", 21, "2026-12-29T08:00"),
    ("Thursday 31 December\n8am GMT", 9, "2026-12-31T08:00"),
    ("Available at SNKRS, Size?, JD\nThursday 31 December 8am", 9, "2026-12-31T08:00"),
    ("Live at 8am on SNKRS", 9, None),
    ("Launch Time: 08:00\nSizes: UK 7, UK 8", 20, None),
    ("Dropped at 8am", 20, None),
    ("Discord exclusive 10% off with code RESELL10\n⏰ Tonight 9pm", 9, None),
    ("Instagram code SAVE20 for 20% off\n⏰ 9pm tonight", 9, None),
    ("Sale ends\nTonight 11pm", 9, None),
    ("Was £190\n⏰ Today 8pm", 9, None),
    ("£89.99 today only\nTonight 9pm", 9, None),
    ("Click & collect\nToday 2pm", 9, None),
    ("Available at Size? in UK 7, 8, 9\nSNKRS Thursday 8am", 9, None),
    ("Restock on SNKRS\nTomorrow 8am", 9, "2026-12-29T08:00"),
    ("RESTOCK ON SNKRS 🚨\nTomorrow 8am", 9, "2026-12-29T08:00"),
    ("Restock at END\nTomorrow 9am", 9, "2026-12-29T09:00"),
    ("UK 6-12\nThursday 31 December 8am on SNKRS", 9, "2026-12-31T08:00"),
    ("£139.99\nUK 6-12\n31st December 8am\nSNKRS", 9, "2026-12-31T08:00"),
    ("UK 6, 7, 8, 9, 10, 11\nThursday 31 December 8am on SNKRS", 9, "2026-12-31T08:00"),
    ("SNKRS tomorrow 8am\nBe up early", 9, "2026-12-29T08:00"),
    ("Raffle ends tonight\nReleases Thursday 31 December 8am", 9, "2026-12-31T08:00"),
    ("Raffle closes tonight\nDropping Thursday 8am", 9, "2026-12-31T08:00"),
    ("Raffle ends tonight\n📅 Thursday 31 December 8am", 9, "2026-12-31T08:00"),
    ("Release Time: 08:00\nAvailable Sizes: UK 7, UK 8, UK 9", 20, None),
    ("Launch Time: 08:00\nTotal Stock: 23", 20, None),
    ("Launch Time: 00:00\nLaunch Date: 28/12/2026\nSizes: UK 7, UK 8", 0, None),
    ("Launch Time: 07:00\nLaunch Date: 28/12/2026\nSizes: UK 7, UK 8", 7, None),
    ("Launch Time: 07:00\nLaunch Date: 28/12/2026\nSizes: UK 7, UK 8", 6, "2026-12-28T07:00"),
    ("Release Time: 08:00\nRelease Date: Today", 9, None),
    ("Collection: Winter 26 Week 6\nToday 11am", 9, "2026-12-28T11:00"),
    ("Release Time: 08:00\nUK 7\nUK 8\nUK 9", 20, None),
    ("SNKRS tomorrow 8am\nOnly 3 left at Size?", 9, None),
])
def test_what_the_check_of_the_last_edit_found(text, hour, opens):
    found = still_to_come("Travis Scott x Air Jordan 1 Low 'Velvet Brown'", text, datetime(2026, 12, 28, hour, 0, tzinfo=ZoneInfo("Europe/London")))
    assert (found and found.at) == opens


@pytest.mark.parametrize("title, why", [
    ('Free The Youth x Air Jordan 3 "From Ghana With Love"', "made with Free The Youth"), ('Air Jordan 3 Retro OG x Free The Youth "From Ghana With Love"', "made with Free The Youth"),
    ("Air Jordan 3 Retro 'Black Cement' Youth", ""), ("Nike Dunk Low Youth Trainers", "")])
def test_a_label_called_youth_makes_no_childrens_shoe(title, why):  # the research list of 28 Dec 2026 had it, and it was left out as "not what we buy"
    assert streetwear.edge(title) == why


@pytest.mark.parametrize("title, said", [
    ("Shox R419 x Corteiz | Nike Shox R419 x Corteiz | Men's Shoes", "Nike Shox R419 x Corteiz | Men's Shoes"), ("Nike x Corteiz | Apparel Collection | Men's Tracksuit Jacket", "Nike x Corteiz | Apparel Collection | Men's Tracksuit Jacket"),
    ("Palace Tri-Ferg Hood | Palace Tri-Ferg Hood", "Palace Tri-Ferg Hood"), ("Travis Scott x Air Jordan 1 Low - UK 6", "Travis Scott x Air Jordan 1 Low"), ("", "")])
def test_a_name_said_twice_is_said_once(title, said):
    assert streetwear.without_size(title) == said


@pytest.mark.parametrize("line, said_so", [
    ("Release Date: 31 December 2026", False), ("Dropping Thursday", False), ("Dropping Thursday 11am", True), ("Release Date: 2026-12-31T08:00:00.000Z", True), ("Release Date: 2026-12-31", False), ("Drops <t:1798704000:F>", True),
    ("Release Time: 08:00\nRelease Date: 31 December 2026", True), ("Drops in 30 minutes", True), ("Drops in 3 days", False)])
def test_whether_the_shop_named_the_hour(line, said_so):
    coming = still_to_come(TRAVIS, said(*line.split("\n")), MONDAY)
    assert coming is not None and coming.day and coming.hour_said is said_so


def test_the_page_says_when_the_hour_is_only_the_usual_one(app, client, launch, monkeypatch):  # noqa: F811
    heard(app, monkeypatch)
    dunk = ("Supreme/Nike SB Dunk Low White", "https://www.size.co.uk/product/dunk/1/", "£114.99")
    day = f"{datetime.now(ZoneInfo('Europe/London')) + timedelta(days=3):%A}"
    launch([], post(*dunk, n=1, Status=f"Dropping {day}"))
    assert "(usual hour, not confirmed)" in client.get("/drops").text
    launch([], post(*dunk, n=2, channel="other-monitor", Type="New Product"))  # it says nothing of the day: as before
    assert "(usual hour, not confirmed)" in client.get("/drops").text
    launch([], post(*dunk, n=3, channel="third-monitor", Status=f"Dropping {day} 9am"))
    page = client.get("/drops").text
    assert "09:00" in page and "not confirmed" not in page


@pytest.mark.parametrize("lines, at, named", [
    (("Drops in 3 days (31 December, 9am)",), "2026-12-31T09:00", True), (("Drops in 2 days at 8am",), "2026-12-30T08:00", True), (("Drops in 3 days",), "2026-12-31T08:00", False),])
def test_the_hour_is_the_shops_or_the_usual_one(lines, at, named):
    """"In 3 days" was the minute at which the post was read."""
    coming = still_to_come(TRAVIS, said(*lines), MONDAY)
    assert (coming.at, coming.hour_said) == (at, named)


def test_a_countdown_counts_its_hours():
    coming = still_to_come(TRAVIS, said("Drops in 2d 4h 12m"), MONDAY)
    assert coming.at == f"{MONDAY + timedelta(days=2, hours=4, minutes=12):%Y-%m-%dT%H:%M}" and coming.hour_said


@pytest.mark.parametrize("later_on", ["Release Date: {date}", "Status: Coming Soon"])
def test_a_later_post_that_says_less_takes_nothing_back(app, client, launch, monkeypatch, later_on):  # noqa: F811
    """"Coming soon" from another channel gave the announced shoe a Buy button, and a bare date the usual hour."""
    heard(app, monkeypatch)
    dunk, day = ("Supreme/Nike SB Dunk Low White", "https://www.size.co.uk/product/dunk/1/", "£114.99"), datetime.now(ZoneInfo("Europe/London")) + timedelta(days=3)
    launch([], post(*dunk, n=1, Status=f"Dropping {day:%A} 7am"))
    label, _, value = later_on.format(date=f"{day:%-d %B %Y}").partition(": ")
    launch([], post(*dunk, n=2, channel="other-monitor", **{label: value}))
    page = client.get("/drops?kind=coming").text
    assert "07:00" in page and "Open shop page" in page and "not confirmed" not in page and "Dispatch" not in page


def test_a_postponed_shoe_does_not_get_its_old_day_back():
    known = f"{MONDAY + timedelta(days=3):%Y-%m-%d}T11:00"
    assert still_to_come(TRAVIS, said("Status: Coming Soon"), MONDAY, known=known).at == known
    assert still_to_come(TRAVIS, said("Release Date: January 2027"), MONDAY, known=known).at == ""


@pytest.mark.parametrize("hour", ["07:00", "8am until sold out", "08:00 to 08:30", "9:00:00 AM", "05:00 PM", "09:00 CET", "10:00 AM ET", "00:00", "23:59", "TBC"])
@pytest.mark.parametrize("day", ["30/12/2026", "2026-12-30", "30 December 2026", "Wednesday 30 December"])
def test_an_hour_on_its_own_line_never_takes_the_day_away(day, hour):
    """Joining the two lines lost the day for "8am until sold out", and looking the hour up took New York's for ours. The page says "not confirmed"."""
    coming = still_to_come(TRAVIS, said(f"Launch Date: {day}", f"Launch Time: {hour}"), MONDAY)
    assert (coming.at, coming.hour_said) == ("2026-12-30T08:00", False)


def test_an_hour_abroad_does_not_hold_a_shoe_back_that_is_there():
    post_ = said("Launch Date: 2026-12-30", "Launch Time: 09:00 CET")
    assert still_to_come(TRAVIS, post_, datetime(2026, 12, 30, 7, 55, tzinfo=ZoneInfo("Europe/London"))).at == "2026-12-30T08:00"
    assert still_to_come(TRAVIS, post_, datetime(2026, 12, 30, 8, 2, tzinfo=ZoneInfo("Europe/London"))) is None


def test_an_open_pre_order_with_day_and_hour_apart_is_for_sale():
    for sign in ("Pre-Order: Yes", "Pre-order here", "Pre-order: £139.99"):
        assert still_to_come(TRAVIS, said(sign, "Release Date: 11/01/2027", "Release Time: 00:00"), MONDAY) is None


@pytest.mark.parametrize("line, at", [("Drops in 1 day and 14 hours", timedelta(days=1, hours=14)), ("Drops in 2 days & 4 hours", timedelta(days=2, hours=4)), ("Drops in 1 hour and 45 minutes", timedelta(hours=1, minutes=45))])
def test_a_countdown_joined_by_and(line, at):
    assert still_to_come(TRAVIS, said(line), MONDAY).at == f"{MONDAY + at:%Y-%m-%dT%H:%M}"
