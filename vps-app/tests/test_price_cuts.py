"""27 Dec 2026: a well-known make at a fraction of its old price is told even when no eBay search is left for it.

The user, about a YETI straw mug for £8 at Selfridges (was £42): "going forward I want to be notified of great deals like this in the app".
The first post is the real one; no test asks eBay, a shop or the AI."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import BlockedPost, SentAlert, User
from app.schemas import NormalizedLead, SoldCompItem
from app.services.monitor_embed import read_monitor_post
from app.services.price_cuts import PriceCuts, is_great_cut, one_each
from app.services.sales_speed import Known
from app.services.search_guard import OVER_CAP, RESERVED
from app.services.watchlist import hit_alert
from app.services.worker import get_or_create_runtime_settings
from conftest import login, register_user

MUG_URL = "https://www.selfridges.com/GB/en/product/yeti-rambler-35oz-stainless-steel-straw-mug-994ml_R04153480-S/"


def text_of(title, price, was, url=MUG_URL, maker="", more=""):
    return (f"[Embed 1]\n{f'Author: {maker}' + chr(10) if maker else ''}Title: {title}\nURL: {url}\nCurrent Price: £{price:.2f}\nWas: ~~£{was:.2f}~~\n"
            f"Saving: £{was - price:.2f} ({(1 - price / was) * 100:.0f}% off)\n{more}Footer: House of Resell In-House")


MUG = text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", 8, 42, maker="YETI")


def lead_of(text, url=MUG_URL, channel="70-90-discount", **more):
    return NormalizedLead(dedup_hash=str(abs(hash((text, channel)))), channel_name=channel, channel_id="9", message_id="1", unified_text=text, urls=[url], canonical_url=url,
                          item_fingerprint=text[:60], guild_name="House of Resell", timestamp="", **more)


@pytest.fixture()
def cuts(app, monkeypatch):
    """The live one, with what it tells written down; ``cuts.answer``: whether it got through."""
    cuts = app.state.worker_pool.price_cuts
    cuts.heard, cuts.answer = [], True

    async def notify(hit):
        cuts.heard.append(hit)
        return cuts.answer

    monkeypatch.setattr(cuts, "notify", notify)
    return cuts


def tell(cuts, text=MUG, **more):
    return asyncio.run(cuts.consider(lead_of(text, **more)))


def test_the_mug_is_told_and_nothing_is_promised(cuts):
    assert tell(cuts) == "a big price cut: £8.00, was £42.00"
    hit, = cuts.heard
    title, body = hit_alert(hit)
    assert title == "BIG PRICE CUT: YETI Rambler 35oz Stainless-Steel Straw Mug 994ml - £8.00, 81% off at Selfridges"
    assert "£8.00, was £42.00 (81% off)" in body and "If it sells for £25, 60% of its old price, you make about £9 each after fees and postage" in body
    assert "Not checked on eBay" in body and "HIGH" not in title + body and hit.url == MUG_URL


def great(text, url=MUG_URL):
    post = read_monitor_post(text, [url])
    return is_great_cut(post, text, [url], 70)


ARGOS, AMAZON = "https://www.argos.co.uk/product/9", "https://www.amazon.co.uk/dp/B0F2J7QK9M"


@pytest.mark.parametrize("title, price, was", [
    ("Smeg PBF00BLUK Black Compact Personal Bottle Blender", 60, 199.99), ("Stanley Quencher H2.0 Tumbler 1.18L", 12, 45), ("Le Creuset Signature Cast Iron Round Casserole 20cm", 80, 285),
    ("Emma Bridgewater Black Toast Half Pint Mug", 6, 24), ("Jo Malone London English Pear Cologne 100ml", 35, 122), ("Philips Sonicare DiamondClean 9000", 50, 220), ("The Dyson Supersonic Hair Dryer", 90, 330),
])
def test_a_make_people_look_for_far_under_its_old_price(title, price, was):
    assert great(text_of(title, price, was, ARGOS), ARGOS)


@pytest.mark.parametrize("title, price, was, url", [
    ("3.5mm x 16mm (Pack of 10) Black Self Drilling Pan Head Screws", 2.99, 69.99, AMAZON),  # an old price alone proves nothing
    ("Apollo Beech Wood Rolling Pin - Beige", 9, 84, ARGOS), ("Tabor Large Terracotta Flower Pot", 8, 49, ARGOS), ("Philips MASTER PL-L 18W 4 Pin Fluorescent Light", 7.31, 36.02, ARGOS),
    ("OtterBox Statement Studio Case for iPad Air 11-Inch (M2)", 24.2, 96.48, ARGOS), ("Silicone Case for Apple AirPods Pro", 2, 20, ARGOS), ("Replacement Filter for Dyson V8", 3, 25, ARGOS),
    ("Dyson V8 Replacement Battery", 10, 60, ARGOS), ("YETI Rambler T-Shirt", 8, 40, ARGOS), ("Stanley Combination Spanner", 5, 40, ARGOS), ("Up to 80% off Le Creuset", 20, 100, ARGOS),
    ("YETI Rambler 35oz Straw Mug", 15, 42, ARGOS),  # 64% off
    ("YETI Rambler 35oz Straw Mug", 8, 42, "https://yeti-outlet-sale.shop/mug"),  # a shop nobody knows
    ("Ninja Foodi Air Fryer", 50, 230, ARGOS), ("Ninja Tabi Trainers", 20, 100, ARGOS), ("LEGO Kids Hoodie Black Age 8", 8, 40, ARGOS),
])
def test_what_is_no_great_deal_or_no_product_for_it(title, price, was, url):
    assert not great(text_of(title, price, was, url), url)


def test_somebody_elses_price_at_amazon_is_no_proof():
    text = text_of("YETI Rambler 35oz Straw Mug", 8, 42, AMAZON, more="Seller: BestDealzz\n")
    post = read_monitor_post(text, [AMAZON])
    post.seller = "BestDealzz"
    assert not is_great_cut(post, text, [AMAZON], 70)


def test_it_has_to_be_worth_the_trouble(cuts):
    assert tell(cuts, text_of("YETI Rambler Straw Cap", 2, 12)) == "" and cuts.heard == []


def test_what_another_shop_asks_counts_for_more_than_the_old_price(cuts, monkeypatch):
    monkeypatch.setattr(cuts, "history", SimpleNamespace(asks=lambda title, shop: [{"price": 24.4}, {"price": 38.0}]))
    assert tell(cuts)
    assert "If it sells for £24, the lowest price another UK shop asks" in hit_alert(cuts.heard[0])[1]
    cuts._told.clear()
    monkeypatch.setattr(cuts, "history", SimpleNamespace(asks=lambda title, shop: [{"price": 15.0}]))  # sold for that by everybody
    assert tell(cuts) == ""


def sold(price):
    return SoldCompItem(title="Yeti Rambler 35oz Straw Mug", price_gbp=price, sold_date="", url="https://www.ebay.co.uk/itm/1")


def test_the_few_sales_ebay_has_are_believed(cuts):
    assert tell(cuts, too_few_sales=True)  # 70%+ off known make still tells the user marked "eBay could not settle the price"
    assert "eBay could not settle the price" in hit_alert(cuts.heard[-1])[1]
    cuts._told.clear()
    cuts.heard.clear()
    assert tell(cuts, too_few_sales=True, few_sales=[sold(14)]) == ""
    assert tell(cuts, too_few_sales=True, few_sales=[sold(24), sold(31)])
    assert "If it sells for £24, what the cheapest of its few eBay sales made" in cuts.heard[0].note and "Only 2 eBay UK sales found" in cuts.heard[0].note


def test_a_real_price_under_the_profit_bar_is_told_as_such(cuts):
    """eBay says £25: £9 on an £8 mug. That is under the user's £15, and one can buy ten."""
    assert asyncio.run(cuts.consider(lead_of(MUG), Known(25.0, 14, "high")))
    body = hit_alert(cuts.heard[0])[1]
    assert "If it sells for £25, its last checked price, you make about £9 each" in body and "14 sold on eBay UK in the last 30 days" in body and "Not checked" not in body
    cuts._told.clear()
    assert asyncio.run(cuts.consider(lead_of(MUG), Known(15.0))) == ""  # and eBay goes before any guess
    assert asyncio.run(cuts.consider(lead_of(MUG), Known(60.0))) == ""  # over the bar: the ordinary alert's business


# "a 9 profit I could just buy loads only reason why I have a threshold because the trading cards are generally only 1 per person"
PAD = "Crayola Light Up Tracing Pad"


def known(title, price, sales=12, sure="high", value=30.0, more="", url="https://www.argos.co.uk/product/9"):
    return lead_of(text_of(title, price, price + 1, url, more=more), url), Known(value, sales, sure)


def test_a_steady_seller_that_can_be_bought_ten_times_needs_no_deep_cut(cuts):
    assert asyncio.run(cuts.consider(*known(PAD, 12)))
    title, body = hit_alert(cuts.heard[0])
    assert title.startswith("WORTH BUYING SEVERAL: Crayola Light Up Tracing Pad - £12.00") and "BIG PRICE CUT" not in title
    assert "12 sold on eBay UK in the last 30 days" in body and "no limit of one each" in body


@pytest.mark.parametrize("lead", [
    known("Pokemon TCG Paldean Fates Booster Bundle", 12), known("Topps Chrome Match Attax Tin", 12), known(PAD, 12, more="Limit 1 per customer\n"),
    known(PAD, 12, more="Strictly one per household\n"), known(PAD, 12, sales=1), known(PAD, 12, sales=None), known(PAD, 12, sure="low"),
    known(PAD, 17), known(PAD, 12, value=22.0), known("Lacoste Slim Fit Joggers", 12), known(PAD, 12, url="https://pads.example/1"),
], ids=["cards", "more cards", "limit 1", "one a household", "slow", "not counted", "unsure price", "under 50%", "under £8", "clothes", "unknown shop"])
def test_but_not_cards_nor_what_is_limited_to_one_nor_what_hardly_sells(cuts, lead):
    assert asyncio.run(cuts.consider(*lead)) == "" and cuts.heard == []


def test_the_users_own_bar_holds_for_a_deep_cut_limited_to_one(cuts):
    assert tell(cuts, MUG + "\nMax 1 per customer") == ""  # £9
    assert tell(cuts, text_of("Smeg Personal Blender Black", 60, 199.99, more="Limited to one per person\n"))  # £40


@pytest.mark.parametrize("text, one", [("Limit 1 per customer", True), ("1 item per person", True), ("max 1", True), ("Limited to one", True), ("Pro Max 1TB", False), ("Pro Max 1 TB", False),
                                       ("max 10 per customer", False), ("limit 2 per customer", False), ("Buy one get one free", False)])
def test_what_says_one_each(text, one):
    assert one_each("Ninja Blender", text) is one


@pytest.mark.parametrize("from_memory", [False, True])
def test_the_worker_tells_a_priced_mug_that_misses_the_bar(app, cuts, monkeypatch, from_memory):
    from app.services.product_memory import MemoryResult

    pool = app.state.worker_pool
    app.state.settings.deal_ai_enabled = False
    if from_memory:
        monkeypatch.setattr(pool.product_memory, "handle", lambda *_a: MemoryResult("skip", why="no profit", known=Known(25.0)))
    else:
        from app.services import fast_price

        monkeypatch.setattr(app.state.settings, "fast_price_enabled", True)
        pool.settings = pool.fast_price.settings = app.state.settings

        async def search(*_args, **_kwargs):
            return [SoldCompItem(title="YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", price_gbp=p, sold_date="2026-12-20", url=f"https://www.ebay.co.uk/itm/{n}", condition="New")
                    for n, p in enumerate((24, 25, 25, 26, 25, 24))], True

        monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", search)
    deal = asyncio.run(pool.process_lead(lead_of(MUG)))
    assert from_memory or (deal is not None and not deal.qualified)
    assert len(cuts.heard) == 1 == pool.stats["price_cut_told"] and "its last checked price" in cuts.heard[0].note


def test_each_product_once_until_it_gets_much_cheaper(cuts):
    assert tell(cuts) and tell(cuts, channel="90-100-discount") == "" and tell(cuts, text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", 7.5, 42)) == ""
    assert tell(cuts, text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", 5, 42))
    assert tell(cuts, text_of("YETI Rambler 25oz Stainless-Steel Straw Mug 739ml", 7, 38)), "another size is another product"
    assert len(cuts.heard) == 3


def test_six_a_day_and_none_when_switched_off(cuts):
    names = ["Quencher", "Classic Bottle", "IceFlow Bottle", "Adventure Bowl", "Classic Lunch Box", "Quencher ProTour", "Adventure Cooler", "Classic Growler"]
    assert [bool(tell(cuts, text_of(f"Stanley {name}", 10 + n, 60 + n, f"{MUG_URL}{n}"), url=f"{MUG_URL}{n}")) for n, name in enumerate(names)] == [True] * 6 + [False] * 2
    cuts._told.clear()
    cuts.settings.price_cut_alerts_per_day = 0
    assert tell(cuts) == ""


def test_a_message_that_reached_nobody_does_not_count_and_a_restart_forgets_nothing(app, cuts):
    cuts.answer = False
    assert tell(cuts) == "" and cuts._told == []
    cuts.answer = True
    assert tell(cuts)
    again = PriceCuts(app.state.settings, app.state.session_factory, None, cuts.notify)
    assert tell(again) == "" and again._told == cuts._told


@pytest.mark.parametrize("field, value", [("notify_high_roi", False), ("notify_min_tier", "HIGH")])
def test_who_wants_no_such_alerts_gets_none(app, cuts, field, value):
    from app.services.alert_tier import HIGH

    with app.state.session_factory() as db:
        for user in db.execute(select(User)).scalars():
            setattr(get_or_create_runtime_settings(db, app.state.settings, user.id), field, HIGH if value == "HIGH" else value)
        db.commit()
    assert tell(cuts) == ""


def test_the_post_that_was_dropped_now_reaches_the_phone_and_stays_in_the_app(app, client, monkeypatch):
    """From the Discord post to "Past alerts": the day's spare searches are gone, as on 26 Dec at 13:34."""
    from app.services import notifier

    app.state.settings.ntfy_base_url, app.state.settings.ntfy_topic = "https://ntfy.example", "a-long-secret-topic-1234"
    app.state.settings.deal_ai_enabled, app.state.settings.backlog_min_priority = False, 9
    sent = []

    async def post(_client, url, body, headers, links):
        sent.append(body)
        return SimpleNamespace(status_code=200, text="", is_success=True)

    monkeypatch.setattr(notifier, "_post_ntfy", post)
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: True)
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: False)
    monkeypatch.setattr(app.state, "comps_api", SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90, on_pace=lambda: 0))
    app.state.settings.price_cut_searches_per_day = 0  # and so are those kept for such a cut (tests/test_price_cut_check.py)
    payload = {"guild_name": "House of Resell", "channel_name": "70-90-discount", "channel_id": "9", "message_id": "1", "timestamp": "", "content": "", "embeds": [{
        "title": "Rambler 35oz Stainless-Steel Straw Mug 994ml", "url": MUG_URL, "author_name": "YETI", "description": "", "footer_text": "House of Resell In-House",
        "fields": [{"name": "Current Price", "value": "£8.00"}, {"name": "Was", "value": "~~£42.00~~"}, {"name": "Saving", "value": "£34.00 (81% off)"}]}]}
    login(client)
    answer = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=payload).json()
    assert answer.get("reason") == "searches_kept_for_better_posts", answer
    for _ in range(60):
        if app.state.worker_pool.stats["price_cut_told"]:
            break
        time.sleep(0.05)
        client.get("/health")
    with app.state.session_factory() as db:
        kept = db.execute(select(SentAlert)).scalars().all()
        blocked = {b.reason: b.why for b in db.execute(select(BlockedPost)).scalars()}
    assert len(sent) == 1 and [a.shelf for a in kept] == ["deal"] and kept[0].reached and "BIG PRICE CUT" in kept[0].title
    assert blocked["told_price_cut"].startswith("told the user, a big price cut")
    page = client.get("/alerts/sent?shelf=deal").text
    assert "BIG PRICE CUT" in page and MUG_URL in page and "ebay.co.uk" in page


@pytest.mark.parametrize("why, told", [(RESERVED, 1), (OVER_CAP, 1), ("not_priced_too_cheap", 1), ("not_priced_no_brand", 0), ("not_priced_few_matches", 0)])
def test_a_post_whose_search_was_refused_in_the_worker_is_told_too(app, cuts, monkeypatch, why, told):
    pool = app.state.worker_pool
    app.state.settings.deal_ai_enabled = False

    async def no_price(lead, *_args, **_kwargs):
        lead.not_priced = why
        return None

    monkeypatch.setattr(pool.fast_price, "price", no_price)
    assert asyncio.run(pool.process_lead(lead_of(MUG))) is None
    assert len(cuts.heard) == told == pool.stats["price_cut_told"]


# ---- what an independent review found on the same day -----------------------------------------------------------------------------------
def test_a_hotukdeals_post_is_told_and_its_own_price_is_no_other_shops(app, cuts):
    """231 of the 837 posts blocked on 26 Dec came from there, and the price history keeps each under "HotUKDeals" before anybody looks at it."""
    link = "https://www.hotukdeals.com/deals/yeti-rambler-1"
    app.state.price_history.observe(link, "YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", "Selfridges (via HotUKDeals)", 8.0, 42.0)
    text = "Title: YETI Rambler 35oz Stainless-Steel Straw Mug 994ml\nPrice: £8.00\nOld Price: £42.00\nRetailer: {}\nURL: " + link
    assert tell(cuts, text.format("yeti-outlet-sale.shop (via HotUKDeals)"), url=link) == ""  # nobody knows that shop
    assert tell(cuts, text.format("Selfridges (via HotUKDeals)"), url=link)
    assert "If it sells for £25, 60% of its old price" in cuts.heard[0].note


@pytest.mark.parametrize("sales, told", [([34], 1), ([24, 31], 1), ([15], 0), ([], 0)])
def test_one_or_two_sales_that_leave_nine_pounds_do_not_silence_it(app, cuts, monkeypatch, sales, told):
    pool = app.state.worker_pool
    app.state.settings.deal_ai_enabled = False

    async def under_the_bar(lead, *_args, **_kwargs):
        lead.not_priced, lead.no_profit, lead.too_few_sales, lead.seen_sales = "no_profit_at_best_sale", True, True, [sold(p) for p in sales]

    monkeypatch.setattr(pool.fast_price, "price", under_the_bar)
    assert asyncio.run(pool.process_lead(lead_of(MUG))) is None
    assert len(cuts.heard) == told == pool.stats["price_cut_told"]


def test_routine_sellers_never_take_the_places_of_the_big_cuts(cuts):
    names = ["Ravensburger Marble Run", "Tefal Ice Cream Maker", "Hornby Mallard Model", "Osprey Water Bottle", "Thermos King Flask"]
    assert [bool(asyncio.run(cuts.consider(*known(n, 12)))) for n in names] == [True] * 3 + [False] * 2
    assert tell(cuts)


def alerted(app, price, title="YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", shelf="deal"):
    from app.services import sent_alerts

    with app.state.session_factory() as db:
        user = db.execute(select(User.id)).scalars().first()
    assert sent_alerts.keep(app.state.session_factory, user, "deal", "an alert", "", about=sent_alerts.About(title=title, url=MUG_URL, price=price, shelf=shelf))


@pytest.mark.parametrize("price, shelf, told", [(8, "watchlist", 0), (6, "deal", 0), (20, "deal", 1), (6, "auction", 1)])
def test_nobody_hears_twice_of_one_product_at_one_price(app, cuts, price, shelf, told):
    """A watchlist hit seconds before, or an ordinary alert for a cheaper one this week. Far cheaper than then is news."""
    alerted(app, price, shelf=shelf)
    tell(cuts)
    assert len(cuts.heard) == told


@pytest.mark.parametrize("status, certain, told", [("sold", True, 0), ("sold", False, 0), ("live", True, 1), ("unknown", False, 1)])
def test_a_page_that_says_sold_out_is_not_told(app, cuts, monkeypatch, status, certain, told):
    from app.services import alert_speed
    from app.services.link_checker import LinkCheck

    async def look(url, *_args, **_kwargs):
        assert url == MUG_URL
        return LinkCheck(status, "", certain=certain)

    monkeypatch.setattr(alert_speed, "classify_buy_link", look)
    monkeypatch.setattr(cuts.settings, "alert_stock_check_enabled", True)
    assert bool(tell(cuts)) == bool(told) == bool(cuts._told) and len(cuts.heard) == told  # and a restock may be told


def test_a_second_user_with_a_lower_bar_is_told_as_well(app, client, cuts):
    register_user(app, "second@example.com")
    with app.state.session_factory() as db:
        ids = list(db.execute(select(User.id).order_by(User.id)).scalars())
        get_or_create_runtime_settings(db, app.state.settings, ids[1]).min_net_profit_gbp = 5.0
        db.commit()
    assert asyncio.run(cuts.consider(lead_of(MUG), Known(25.0, 14, "high")))  # £9: no ordinary alert went to anybody
    assert [h.user_id for h in cuts.heard] == ids


@pytest.mark.parametrize("why, words", [("not_priced_odd_prices", "6 eBay UK sales seen, £15 to £60"), ("not_priced_no_ebay", "Not checked on eBay"), ("not_priced_unclear_post", "Not checked on eBay")])
def test_a_search_that_settles_nothing_says_no_more_against_it_than_none(app, cuts, monkeypatch, why, words):
    pool = app.state.worker_pool
    app.state.settings.deal_ai_enabled = False

    async def no_price(lead, *_args, **_kwargs):
        lead.not_priced, lead.seen_sales = why, [sold(p) for p in (15, 30, 31, 32, 33, 60)] if "odd" in why else []

    monkeypatch.setattr(pool.fast_price, "price", no_price)
    asyncio.run(pool.process_lead(lead_of(MUG)))
    assert words in cuts.heard[0].note


@pytest.mark.parametrize("why, told", [("not_priced_too_cheap", 1), (OVER_CAP, 0)])  # over the cap it goes back in the watchers' own queue
def test_our_own_shop_watchers_deep_cuts_under_ten_pounds_are_told(app, cuts, monkeypatch, why, told):
    from app.services import worker

    pool = app.state.worker_pool
    app.state.settings.deal_ai_enabled = False
    monkeypatch.setattr(worker, "is_strict", lambda _channel: True)

    async def no_price(lead, *_args, **_kwargs):
        lead.not_priced = why

    monkeypatch.setattr(pool.fast_price, "price", no_price)
    asyncio.run(pool.process_lead(lead_of(MUG)))
    assert len(cuts.heard) == told


def test_the_warning_is_on_the_phone_however_long_the_name_is(cuts):
    name = "Smeg PBF00BLUK Personal Bottle Blender 600ml with Two BPA-Free Travel Bottles, 300W Motor, 50s Retro Style, Black, 2 Speeds plus Pulse"
    assert tell(cuts, text_of(name, 40, 199.99))
    body = hit_alert(cuts.heard[0])[1]
    assert "Not checked on eBay: look at what it sells for" in body[:240] and name in body  # the Android app sends 240 letters


def test_an_estimate_is_called_one(cuts):
    deal = SimpleNamespace(avg_sold_price_gbp=25.0, sold_30d_count=14, price_confidence="medium", price_basis="ask_estimate")
    assert not Known.of(deal).sells
    assert asyncio.run(cuts.consider(lead_of(MUG), Known.of(deal)))
    assert "an estimate" in cuts.heard[0].note and "Not a price the app saw people pay" in cuts.heard[0].note and "checked price" not in cuts.heard[0].note


def test_a_lost_decimal_point_is_no_old_price(cuts):
    assert tell(cuts, text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", 8, 4200)) == ""


def test_an_update_while_it_is_being_sent_does_not_send_it_again(cuts, monkeypatch):
    async def cut_off(_hit):
        raise asyncio.CancelledError

    monkeypatch.setattr(cuts, "notify", cut_off)
    with pytest.raises(asyncio.CancelledError):
        tell(cuts)
    assert len(cuts._told) == 1


# ---- which goods (services/makes.py) ---------------------------------------------------------------------------------------------------
def test_makes_count_with_their_own_goods_only():
    """Titles an independent reader wrote: [is it a deal worth telling, title, maker]. Cases, straps, codes, shoes by perfume houses, returned
    ones and toys that only share a name have to stay silent; a deal missed is the lesser harm, a wrong one costs money."""
    import json
    from pathlib import Path

    from app.services.makes import is_wanted

    rows = json.loads((Path(__file__).parent / "fixtures" / "make_titles.json").read_text(encoding="utf-8"))
    wrong = [title for good, title, maker in rows if not good and is_wanted(title, maker)]
    kept = [is_wanted(title, maker) for good, title, maker in rows if good]
    assert len(wrong) <= 25, wrong  # of 1,100; most of them a matter of taste (a make's own battery or charger)
    assert sum(kept) / len(kept) >= 0.8


def test_an_old_price_too_good_to_be_true_names_no_profit(cuts):
    assert tell(cuts, text_of("Sony SRSXB100L.CE7 Bluetooth Speaker - Blue", 34, 260, "https://ao.com/product/1"), url="https://ao.com/product/1")
    note = cuts.heard[0].note
    assert "too high to be true" in note and "you make" not in note and "Not checked on eBay" in note and cuts.heard[0].profit_gbp is None


@pytest.mark.parametrize("title", ["Apple Watch " * 330, "Dyson with " * 360, "lego " * 800, "(" * 4000, "Oral-B iO " + "x " * 1990, "mug " * 1000 + "lid", "a" * 4000, "Stanley " + "- " * 1990, "new " * 1000])
def test_a_hostile_title_is_read_at_once(title):
    from app.services.makes import is_wanted

    started = time.process_time()
    is_wanted(title)
    assert time.process_time() - started < 0.5


@pytest.mark.parametrize("title, maker", [
    ("OtterBox Exo Edge Apple Watch 44mm Case", ""), ("Samsung Galaxy Watch 6 Sport Band M/L Graphite", ""), ("Swan Nordic Kettle Sage Green 1.7L", ""), ("Sage Green 1.7L Kettle", "Tower"),
    ("Apple iPhone 16 128GB on iD Mobile 100GB Data £49 Upfront £24.99 a month", ""), ("Apple iPhone 13 128GB with Charger - Grade B", ""), ("YETI Rambler Mug with Custom Name Engraving", ""),
    ("Stanley Cup Dupe 40oz Tumbler with Handle", ""), ("LED Ring Light Camera Tripod 10 inch", ""), ("Lighting Kit LEGO 10294 Titanic BriksMax", ""), ("Samsung Care+ 2 Year Cover Galaxy Watch", "")])
def test_none_of_these_is_the_thing_itself(title, maker):
    from app.services.makes import is_wanted

    assert not is_wanted(title, maker)


@pytest.mark.parametrize("title, maker", [
    ("The Quencher H2.0 FlowState Tumbler 1.2L", "STANLEY"), ("Oral-B iO9 Electric Toothbrush Black Onyx", ""), ("JBL Charge 5 Portable Bluetooth Speaker, up to 20 Hours Playtime, Black", ""),
    ("Dyson V8 Cordless Vacuum with HEPA Filter", ""), ("Oral-B iO 6 Electric Toothbrush at Boots", ""), ("Funko Pop! Shrek Puss in Boots 10-Inch", ""), ("Men's Citizen Promaster Diver Eco-Drive Watch", "Citizen"),
    ("Sony® WH-1000XM5 Wireless Headphones", ""), ("Penhaligon’s Halfeti Eau de Parfum 100ml", ""), ("Apple AirPods Pro 3 with MagSafe Charging Case", ""), ("DualSense Wireless Controller - Midnight Black", "Sony"),
])
def test_these_are_told_too(title, maker):
    from app.services.makes import is_wanted

    assert is_wanted(title, maker)


def test_an_old_price_argos_never_asked_is_none(cuts):
    pop = "Funko Pop! Marvel: Loki Vinyl Figure"
    assert tell(cuts, text_of(pop, 8.10, 84, ARGOS), url=ARGOS) == "" == tell(cuts, text_of(pop, 9, 84, ARGOS), url=ARGOS)  # £9, less 10%: plus £75
    assert tell(cuts, text_of("Smeg PBF00BLUK Black Compact Personal Bottle Blender", 60, 199.99, ARGOS), url=ARGOS)


def test_the_small_bottles_price_against_the_big_ones_old_price(cuts):
    pear = "Jo Malone London English Pear & Freesia Cologne"
    assert tell(cuts, text_of(pear + " 100ml", 17, 122)) and not tell(cuts, text_of(pear + " 50ml", 17, 122, more="Sizes: 9ml, 30ml, 50ml, 100ml\n"))
    cuts._told.clear()
    assert tell(cuts, text_of(pear + " 100ml", 17, 122, more="Size: 30ml\n")) == ""


def test_a_steady_seller_is_no_gift_card_and_no_pair_of_shoes(cuts):
    for name in ("Clarks Leather Loafers", "Xbox Gift Card £25", "Braun Kettle - Graded", "Personalised Photo Frame", "Argos Clearance Toys"):
        assert asyncio.run(cuts.consider(*known(name, 12))) == "", name


@pytest.mark.parametrize("url, shop", [("https://www.screwfix.com/p/makita-dhp486z/123fx", True), ("https://www.tkmaxx.com/uk/en/p/1", True), ("https://www.xbox.com/en-gb/x", True),
                                       ("https://x.com/deals/status/1", False), ("https://www.x.com/deals", False), ("https://stockx.com/yeti", False), ("https://twitter.com/a", False)])
def test_x_com_is_no_part_of_another_shops_address(url, shop):
    from app.services.monitor_embed import is_shop_url

    assert is_shop_url(url) is shop


# ---- 27 Dec, the second independent review: the path a post takes -------------------------------------------------------------------------
PAGE = "https://www.argos.co.uk/product/{}"
STRAW = "YETI Rambler 35oz Stainless-Steel Straw Mug 994ml"  # with maker="YETI", as the post of 26 Dec had it on a line of its own too


@pytest.mark.parametrize("title", [
    "Charizard ex Super Premium Collection", "Team Rocket's Mewtwo ex League Battle Deck", "White Flare Binder Collection", "Black Bolt Tech Sticker Collection", "WWE Slam Attax 2026 Tin", "Turbo Attax Collector Tin",
    "Hello Kitty and Friends Trading Cards Tin", "Minecraft Trading Cards Tin", "Iono's Bellibolt ex Premium Collection", "Celebrations Ultra Premium Collection", "Universes Beyond Marvel Spider-Man Bundle",
    "Garbage Pail Kids Series 1 Blaster", "Kayou My Little Pony Cards Box", "Leaf Metal Football Box", "Futera Unique Football 2026 Box", "Merlin Heritage UEFA 2026", "Cardfight Vanguard Booster", "Wacky Packages Box",
    "Skylanders Battlecast Pack", "Battle Styles Build & Battle Box", "Kuromi Trading Card Pack"])
def test_every_kind_of_card_keeps_the_users_own_bar(title):
    assert one_each(title, "")


@pytest.mark.parametrize("title", ["Crayola Light Up Tracing Pad", "YETI Rambler 35oz Straw Mug", "Nerf Elite 2.0 Commander Blaster", "Le Creuset Mug Set", "LEGO Botanicals Collection Wreath 10340", "Philips Sonicare Series 3000", "Tefal Jamie Oliver Collection Pan"])
def test_what_only_sounds_like_cards_can_be_bought_several_times(title):
    assert not one_each(title, "")


@pytest.mark.parametrize("words", [
    "Cart Limit: 1", "Cart Limit: 1\n24 left in stock", "Limit: 1 each", "Max Qty: 1", "Limit per customer: 1", "One per transaction", "You can only buy one", "1 per card", "Limited to a single unit per customer", "Limit: **1**",
    "One per member", "Max quantity: 1", "Maximum order quantity: 1", "Max per customer: 1", "Max per order: 1", "1pp", "1x per customer", "1/customer", "only 1 each", "ONE EACH", "1 per basket", "limit is 1", "max order 1",
    "Limit - 1", "Limit x1", "one-per-customer", "ONLY 1 PER ORDER", "ONE PER PERSON", "Limit 1 per person max", "Limited to one piece per customer", "no more than one per household", "Limit of 1"])
def test_every_way_of_writing_one_per_customer(words):
    assert one_each("Crayola Light Up Tracing Pad", f"Title: Crayola Light Up Tracing Pad\nPrice: £12.00\n{words}\nStock: 20+")


@pytest.mark.parametrize("words", [
    "Cart Limit: 40", "Cart Limit: 24", "Cart Limit: 10", "Cart Limit: No Limit", "Limited one-day sale", "Limited one time offer", "Max 1.2L", "max 1 hour", "Limited to one week only", "limited to 1 month", "max 2 per person",
    "Limited One Piece figure", "Limited Edition of 1,500", "Max 1000W", "Limit: 12", "£1 per order delivery", "2.1 per person", "Limited to 1 of 500", "Only 1 left in stock", "Brita MAXTRA PRO All-in-1", "limit is 150 a minute", "Limit Break (1)"])
def test_what_is_no_limit_of_one(words):
    assert not one_each("Crayola Light Up Tracing Pad", f"Title: Crayola Light Up Tracing Pad\nPrice: £12.00\n{words}\nStock: 20+")


def test_one_mug_under_five_names_is_told_once(cuts):
    assert tell(cuts)
    assert tell(cuts, text_of("YETI Rambler 35oz Straw Mug £8 at Selfridges", 8, 42)) == ""  # Reddit, the same page
    for n, title in enumerate(["YETI Rambler 35 oz Straw Mug", "Yeti Rambler Mug 35oz", "Yeti 35oz Rambler Straw Mug - Black", "YETI Rambler 35 oz (994 ml) Straw Mug, Stainless Steel"]):
        link = f"https://www.hotukdeals.com/deals/yeti-{n}"
        assert tell(cuts, f"Title: {title}\nPrice: £8.00\nOld Price: £42.00\nRetailer: Selfridges (via HotUKDeals)\nURL: {link}", url=link) == "", title
    assert tell(cuts, text_of("YETI Rambler 20oz Straw Mug 591ml", 8, 42, PAGE.format(20)), url=PAGE.format(20)), "another size at the same price"
    assert len(cuts.heard) == 2


def test_two_lego_sets_at_one_price_are_two_products(cuts):
    for n, title in enumerate(["LEGO Speed Champions 76934 Ferrari F40 Supercar", "LEGO Speed Champions 76916 Porsche 963"]):
        assert tell(cuts, text_of(title, 12, 60, PAGE.format(n)), url=PAGE.format(n))


def keep_alert(app, *, title="", url="", price=None, items=(), shelf="watchlist"):
    from app.services import sent_alerts

    with app.state.session_factory() as db:
        user_id = db.execute(select(User.id).order_by(User.id)).scalars().first()
    assert sent_alerts.keep(app.state.session_factory, user_id, shelf, "an alert", "", about=sent_alerts.About(title=title, url=url, price=price, shelf=shelf, items=list(items)))


def test_an_ordinary_alert_for_the_same_offer_under_another_name_counts(app, cuts):
    keep_alert(app, title="YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", url=MUG_URL, price=12.0, shelf="deal")
    link = "https://www.hotukdeals.com/deals/yeti-9"
    assert tell(cuts, f"Title: Yeti 35oz Rambler Straw Mug - Black\nPrice: £12.00\nOld Price: £60.00\nRetailer: Selfridges (via HotUKDeals)\nURL: {link}", url=link) == ""


def test_a_watchlist_message_about_several_products_counts_for_each(app, cuts):
    keep_alert(app, items=[("LEGO Speed Champions 76934 Ferrari F40 Supercar: £8.00", PAGE.format(1)), ("LEGO City 60400 Go-Karts and Race Drivers: £9.50", PAGE.format(2))])
    assert tell(cuts, text_of("LEGO Speed Champions 76934 Ferrari F40 Supercar", 8, 70, PAGE.format(1)), url=PAGE.format(1)) == ""
    assert tell(cuts, text_of("LEGO Speed Champions 76916 Porsche 963", 12, 60, PAGE.format(3)), url=PAGE.format(3))


def priced(app, monkeypatch, prices, text=MUG, name="YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", ours=False):
    """The whole way: the quick price check with these eBay sales, and what the worker makes of its answer."""
    from app.services import fast_price, worker

    async def search(*_args, **_kwargs):
        return [SoldCompItem(title=name, price_gbp=p, sold_date="2026-12-20", url=f"https://www.ebay.co.uk/itm/{n + 100}", condition="New") for n, p in enumerate(prices)], True

    pool, api = app.state.worker_pool, SimpleNamespace(paid_plan=True, has_spare=lambda *_a, **_k: True, left_today=lambda: 90, day_total=lambda: 136, spare=lambda **_k: 50, refresh_quota=None)
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled, app.state.settings.apify_min_buy_gbp = False, True, 5.0
    pool.settings = pool.fast_price.settings = app.state.settings
    monkeypatch.setattr("app.services.ebay_uk.COMPSAPI", api)
    monkeypatch.setattr(pool.fast_price.guard, "spend", lambda *_a, **_k: "")
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", search)
    monkeypatch.setattr(worker, "is_strict", lambda _channel: ours)
    return asyncio.run(pool.process_lead(lead_of(text, text.split("URL: ")[1].split()[0])))


@pytest.mark.parametrize("prices", [(14, 14, 15, 15, 16, 16, 38, 39, 40, 41), (14, 14, 15, 15, 16, 38, 39, 40, 41, 41)])  # £36 was promised, and half of them made £16 or less: a loss
def test_no_profit_is_promised_that_most_sales_did_not_make(app, cuts, monkeypatch, prices):
    priced(app, monkeypatch, prices, text_of(STRAW, 12, 60, maker="YETI"))
    assert cuts.heard == []


@pytest.mark.parametrize("prices", [(15, 16, 16, 26, 27, 27, 28, 28, 29, 30), (15, 15, 16, 16, 25, 26, 26, 27, 27)])
def test_a_mug_that_usually_makes_nine_pounds_is_told(app, cuts, monkeypatch, prices):
    priced(app, monkeypatch, prices, text_of(STRAW, 8, 42, maker="YETI"))
    assert len(cuts.heard) == 1


def test_sales_that_agree_are_not_called_far_apart(app, cuts, monkeypatch):
    priced(app, monkeypatch, [50] * 6, text_of(STRAW, 12, 99, maker="YETI"))
    note = cuts.heard[0].note
    assert "over 4 times this price" in note and "6 eBay UK sales seen, £50 to £50" in note and "far apart" not in note and "you make" not in note and "too high to be true" not in note


@pytest.mark.parametrize("prices", [(26,), (24, 31)])
def test_a_mug_that_fell_from_twenty_to_eight_pounds_is_told(app, cuts, monkeypatch, prices):
    priced(app, monkeypatch, prices, text_of(STRAW, 20, 42, maker="YETI"))
    assert cuts.heard == []
    priced(app, monkeypatch, prices, text_of(STRAW, 8, 42, maker="YETI"))
    assert len(cuts.heard) == 1 and "eBay" in cuts.heard[0].note


@pytest.mark.parametrize("prices", [(31,), (45,), (31, 45), (40, 60)])
def test_our_own_watchers_tell_the_better_sale_too(app, cuts, monkeypatch, prices):
    priced(app, monkeypatch, prices, text_of("LEGO Speed Champions 76934 Ferrari F40 Supercar", 12, 60, PAGE.format(7)), name="LEGO Speed Champions 76934 Ferrari F40 Supercar New Sealed", ours=True)
    assert len(cuts.heard) == 1


def test_an_offer_somebody_typed_is_worth_several_too(cuts):
    lead, _ = known("Crayola Light Up Tracing Pad", 12)
    typed = lead.model_copy(update={"unified_text": "Crayola Light Up Tracing Pad £12 https://www.argos.co.uk/product/9", "urls": [ARGOS]})
    assert asyncio.run(cuts.consider(typed, Known(30.0, 14, "high")))
    assert "Under your profit bar, but the post names no limit of one each" in cuts.heard[0].note


def test_a_card_over_somebodys_own_lower_bar_is_not_called_unlimited(app, cuts):
    register_user(app, "second@example.com")
    with app.state.session_factory() as db:
        ids = list(db.execute(select(User.id).order_by(User.id)).scalars())
        get_or_create_runtime_settings(db, app.state.settings, ids[1]).min_net_profit_gbp = 5.0
        db.commit()
    text = text_of("Pokemon TCG Paldean Fates Booster Bundle", 14, 15, ARGOS, more="Limit: 1 per customer\n")
    asyncio.run(cuts.consider(lead_of(text, ARGOS), Known(33.0, 14, "high")))
    assert [h.user_id for h in cuts.heard] == [ids[1]]
    assert "no limit" not in cuts.heard[0].note and "Under your" not in cuts.heard[0].note and "over your own profit bar" in cuts.heard[0].note


@pytest.mark.parametrize("basis, real", [("verified", True), ("mixed", False), ("ai_found", False), ("ai_estimate", False), ("ask_estimate", False), ("", False)])
def test_only_sales_the_app_opened_are_a_checked_price(basis, real):
    assert Known.of(SimpleNamespace(avg_sold_price_gbp=25.0, sold_30d_count=9, price_confidence="high", price_basis=basis)).real is real


def test_an_old_post_says_how_old_it_is(cuts):
    from datetime import datetime, timedelta, timezone

    old = lead_of(MUG).model_copy(update={"timestamp": (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat()})
    assert asyncio.run(cuts.consider(old)) and "Posted 20h ago" in hit_alert(cuts.heard[0])[1][:240]


@pytest.mark.parametrize("url, shop", [
    ("https://www.screwfix.com/p/1", True), ("https://www.xbox.com/en-GB/games", True), ("https://www.tkmaxx.com/uk/en/p/1", True), ("https://screwfix.com/p/1", True), ("https://x.com/a/status/1", False), ("https://m.x.com/a", False),
    ("https://hbx.com/brands/medicom-toy/1", True), ("https://www.timex.com/watches/1", True), ("https://fixupx.com/a/status/1", False), ("https://fixvx.com/a", False), ("https://x.com./a", False), ("https://help.x.com/a", False), ("https://www.dropbox.com/s/1", False), ("https://www.netflix.com/title/1", False)])
def test_shops_with_an_x_at_the_end_and_x_itself(url, shop):
    from app.services.monitor_embed import is_shop_url

    assert is_shop_url(url) is shop


def test_a_database_from_before_gains_the_column_and_old_rows_are_read(app):
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import text

    from app.database import _ensure_sqlite_columns
    from app.models import SearchMiss

    guard = app.state.worker_pool.fast_price.guard
    with app.state.session_factory() as db:
        engine = db.get_bind()
        db.add(SearchMiss(key=guard._key("yeti mug"), title="YETI mug", until=datetime.now(timezone.utc) + timedelta(days=2), best_gbp=26.0))
        db.commit()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE search_misses DROP COLUMN seen_json"))
    _ensure_sqlite_columns(engine)
    assert guard.seen_sales("yeti mug") == [] == guard.seen_sales("never seen") and guard.few_sales("yeti mug") is None
    guard.remember_dead_end("yeti mug", "a", "YETI mug", seen=[sold(26)])
    assert [s.price_gbp for s in guard.seen_sales("yeti mug")] == [26] and guard.few_sales("yeti mug") is None


BOOTS = "https://www.boots.com/"


@pytest.mark.parametrize("a, b, url, other", [
    ("Rituals The Ritual of Sakura Gift Set Large", "Rituals The Ritual of Ayurveda Gift Set Large", BOOTS + "a", BOOTS + "b"),
    ("JBL Go 3 Bluetooth Speaker", "JBL Go 4 Bluetooth Speaker", "", ""), ("Oral-B iO3 Electric Toothbrush Black", "Oral-B iO5 Electric Toothbrush Black", "", ""),
    ("Dior Sauvage Eau de Toilette 60ml", "Dior Sauvage Eau de Parfum 60ml", "", ""), ("Philips Hue E27 White Bulb", "Philips Hue E14 White Bulb", "", ""),
    ("Braun Series 5 Electric Shaver", "Braun Series 7 Electric Shaver", "", ""), ("Jellycat Bashful Bunny Small", "Jellycat Bashful Bunny Medium", "", ""),
    ("Tonies Paw Patrol Chase", "Tonies Paw Patrol Marshall", BOOTS + "a", BOOTS + "b"), ("YETI Rambler 20oz Tumbler with MagSlider Lid", "YETI Rambler 20oz Mug with MagSlider Lid", "", ""),
])
def test_two_products_in_a_sale_at_one_price_are_two(a, b, url, other):
    from app.services.price_cuts import PriceCuts

    assert not PriceCuts._same(a, b, 8.0, 8.0, url, other) and not PriceCuts._same(b, a, 8.0, 8.0, other, url)


@pytest.mark.parametrize("title, text, one", [
    ("TP-Link AX1500 WiFi 6 Booster RE505X", "", False), ("Clarins Radiance-Plus Golden Glow Booster 15ml", "", False), ("Hornby Merlin Locomotive", "", False),
    ("Yankee Candle Premium Collection Gift Set", "", False), ("YETI Mug Gift Set", "Contains one each of the 10oz and 14oz mugs", False), ("Oral-B iO3", "Order limit: 1-3", False),
    ("Merlin Chrome 25/26 Hobby", "", True), ("Zenith Booster Pack", "", True), ("Play Boosters x36", "", True), ("Mewtwo Premium Collection", "", True), ("Oral-B iO3", "Order limit: 1", True),
    ("Oral-B iO3", "Limit: 1 - online only", True), ("Oral-B iO3", "Strictly one each", True),
])
def test_only_cards_and_limits_count_as_one_each(title, text, one):
    from app.services.price_cuts import one_each

    assert one_each(title, text) is one


@pytest.mark.parametrize("title", ["LEGO 10497 Galaxy Explorer Stand", "LEGO 42143 Ferrari Daytona SP3 Wheels", "LEGO 75192 Millennium Falcon Table"])
def test_a_stand_for_a_set_is_not_told_with_what_the_set_sells_for(title):
    from app.services.monitor_embed import read_monitor_post
    from app.services.price_cuts import is_great_cut

    text = f"Retailer: Debenhams\nTitle: {title}\nURL: https://www.debenhams.com/product/lego_p-1\nPrice: £22.00\nWas: £75.00"
    whole = text.replace(title, "LEGO 10497 Galaxy Explorer")
    urls = ["https://www.debenhams.com/product/lego_p-1"]
    assert not is_great_cut(read_monitor_post(text, urls), text, urls, 70) and is_great_cut(read_monitor_post(whole, urls), whole, urls, 70)


@pytest.mark.parametrize("title, good", [
    ("Apple iPhone 16 128GB SIM Free Black", True), ("Samsung Galaxy S25 Dual SIM 256GB", True), ("Apple iPhone 16 Unlimited Data Three SIM £26", False),
    ("BaByliss Air Volumising Brush 1000W Hair Dryer", True), ("Shark FlexStyle Round Brush", False), ("Lamy Safari Fountain Pen Blue Ink", True), ("Parker Quink Fountain Pen Ink Bottle 57ml", False),
    ("Barbie The Movie Signature Doll in Pink Gingham", True), ("Playmobil The Movie", False), ("Makita DTD153Z Impact Driver with free Hoodie", True), ("Hot Wheels Monster Trucks Boys Hoodie", False),
    ("Creed Aventus EDP 100ml with 1.7ml Sample", True), ("Tom Ford Oud Wood EDP 2ml Vial", False), ("LEGO Creator Expert 10255 Assembly Square", True), ("Dyson V8 Bin Assembly", False),
    ("Xbox Wireless Controller Carbon Black", True), ("Xbox Gaming Headset Stereo Wired", False), ("PS5 Gaming Headset with Noise Cancelling Mic", False), ("Razer Kraken V3 X Gaming Headset for PS5, PC, Xbox", True),
    ("Sage 1.7L Cordless Kettle Matt", False), ("Sage the Barista Express Espresso Machine", True), ("Sage the Smart Kettle", True), ("Dior Sauvage EDT 100ml (Boots)", True), ("Hugo Boss Chelsea Boots", False),
])
def test_what_a_make_sells_itself(title, good):
    from app.services.makes import is_wanted

    assert is_wanted(title) is good
