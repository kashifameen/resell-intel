"""What the last look at the newest code of the v2 upgrade found (24 Dec), each with the reviewers' own examples."""

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, inspect

from app.database import _ensure_sqlite_columns
from app.models import Base, LedgerEntry, OAuthMailAccount, WaitingEmail
from app.schemas import SoldCompItem
from app.security import TokenCipher
from app.services import ebay_uk, mail_queue
from app.services.lego import names_two_sets
from app.services.listing import ending, fit_title, number_of, product_name
from app.services.normalizer import is_second_hand, is_single_card
from app.services.order_importer import import_email, sync_microsoft_account
from app.services.product_key import comparable, plain_title, product_key
from app.services.purchase_match import is_of, still_of
from app.services.same_item import is_same_item, names_product, search_words
from tests.test_ask_estimate import runtime
from tests.test_compsapi import SALE, _api
from tests.test_free_fixes_23_dec import _comp, lane, lead_of  # noqa: F401
from tests.test_inbound_mail import _token
from tests.test_recheck_fixes import Order, _mail
from tests.test_review_fixes import _rows

SONY = "[Embed 1]\nTitle: Sony WH-1000XM6 Wireless Headphones Black\nURL: https://www.amazon.co.uk/dp/B0D1234567\n"
PHONE = SONY.replace("Sony WH-1000XM6 Wireless Headphones Black", "Apple iPhone 15 Pro 256GB Black")
DYSON = "Title: Dyson V15 Detect\nPrice: £399\nURL: https://www.argos.co.uk/product/1\nDescription: "


# ---- second-hand and single cards --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said", [
    "Price: £179.00\nDescription: Amazon Warehouse £199, 10% off at checkout", "Price: £179.00\nRetailer: Amazon Resale - £3.99 delivery", "Price: £349.00 → £179.00\nAmazon Resale: £179.00",
    "Price: £349\nSeller: Amazon Resale (£349 new)", "Price: £179\nSold by: Amazon Warehouse £10 voucher at checkout", "Amazon Resale £249 → £179", "Price: £179\nAmazon Resale £50 cheaper than new",
    "Price: £179.00\nDescription: Under £180 at Amazon Warehouse!", "Price: £179.00\nDescription: Less than £180 from Amazon Resale, was £349", "Price: £179\nSeller: Amazon Resale £150",
    "Price: £179.00\nDescription: Headphones in like new condition, original packaging", "Price: £179.00\nDescription: Customer sent it back in like new condition",
    "Price: £179.00\nDescription: cosmetically in like new condition", "looks and works like new condition £249", "Price: £179.00\nDescription: never seen it this low, Amazon Resale",
    "Price: £499.00\nDescription: Trade in: £150 | Condition: Used - Very Good", "Price: £499.00\nDescription: No trade-in needed, refurbished by Apple", "£499 or £349 with trade-in - Certified Refurbished",
    "Price: £499.00\nDescription: Trade in • Used • Refurbished", "Price: £499.00\nDescription: Trade in your old phone - this one is refurbished",
])
def test_goods_that_are_not_new_are_refused_however_the_post_says_it(said):
    assert is_second_hand(SONY + said) and is_second_hand(PHONE + said)


def test_a_cleaner_that_is_like_new_is_not_a_cleaner_for_things_that_look_like_new():
    for used in ("Dyson V15 Detect cordless cleaner in like new condition £289", "Title: Dyson V15 Detect Cordless Vacuum Cleaner\nPrice: £289\nDescription: in like new condition",
                 "Title: Vax Platinum Carpet Cleaner\nPrice: £89\nDescription: Machine in like new condition, returned unused", "Title: Bissell SpotClean (like new) £79",
                 "Samsung Galaxy S25 256GB £349 with trade in (refurbished)", "GAME trade-in console, pre-owned", "Sony WH-1000XM6 under £180 at Amazon Warehouse"):
        assert is_second_hand(used), used
    for new in ("Bissell SpotClean - carpets like new £99", "Title: Crep Protect Cure Kit keeps trainers like new £12.99"):
        assert not is_second_hand(new), new


@pytest.mark.parametrize("said", [
    "No Amazon Warehouse stock, brand new", "Brand new and never from Amazon Warehouse", "New sealed, no Amazon Warehouse returns here", "isn't one of those Amazon Resale ones", "Subscription renewed £84.99 a year after",
    "Air condition: good for rooms up to 25m2", "Voucher condition: good until 31 December", "Trade in your used phone for up to £300 off", "Trade in any refurbished phone, get £100 more", "vs £219 at Amazon Warehouse",
    "Cheaper than £380 at Amazon Warehouse", "Amazon Warehouse £349",
])
def test_new_goods_are_not_refused_for_what_is_said_of_other_things(said):
    assert not is_second_hand(DYSON + said)


def test_a_card_number_next_to_a_year_is_no_date():
    for card in ("Pokemon Charizard 4/102 / 1999 Base Set", "Pokemon Charizard ex 199/165 / 2023", "Pokemon Charizard ex 199/165/2023 Scarlet & Violet 151", "Pokemon Pikachu 025/165 / 3 left", "Pokemon Card Game SV2a/201/165 Charizard ex SAR"):
        assert is_single_card(card), card
    for sealed in ("LEGO Pokemon Eevee 72151 pre-order 01/01/2027", "Pokemon ETB expected 1/12/26", "Pokemon Mega Evolution Booster Box release 14 / 11 / 2026", "Topps Chrome Premier League 25/26 Hobby Box"):
        assert not is_single_card(sealed), sealed


def test_no_hostile_post_holds_up_the_checks():
    for text in ("trade in your " * 570, "no amazon " * 800, "carpets " * 1000 + "like new", "your " * 1600 + "like new condition", "1/1/" * 2000, "sold by " * 1000 + "amazon resale", "title: cleaner\n" + "your trainers " * 570):
        start = time.perf_counter()
        is_second_hand(text), is_single_card("pokemon " + text)
        assert time.perf_counter() - start < 1, text[:30]


# ---- one product and another -------------------------------------------------------------------------------------------------------
T700 = "Crucial T700 2TB Gen5 NVMe M.2 SSD"
SAME = [
    ("Palm Angels Men's Hinkley Rectangle Sunglasses", "Palm Angels Hinkley Sunglasses New"), ("Ray-Ban Round Metal Sunglasses", "Ray-Ban Round Metal Sunglasses New"), ("Oakley Holbrook Men's Square Sunglasses", "Oakley Holbrook Sunglasses New"),
    (T700 + " Non-Heatsink", T700 + " New"), ("WD_BLACK SN850X 4TB NVMe SSD (Without Heatsink)", "WD BLACK SN850X 4TB NVMe SSD New"), (T700 + " with Heatsink", T700 + " Heatsink New"),
    ("Apple AirPods Pro (3)", "Apple AirPods Pro 3 New Sealed"), ("Sonos Roam Portable Speaker (2)", "Sonos Roam 2 Portable Speaker"), ("Pokemon Phantasmal Flames Elite Trainer Box (2)", "Pokemon Phantasmal Flames Elite Trainer Box"),
    ("Ring Video Doorbell", "Ring Video Doorbell New Sealed"), ("Blink Video Doorbell", "Blink Video Doorbell New"), ("Ring Battery Video Doorbell Plus", "Ring Battery Doorbell Plus"),
    ("Samsung Galaxy Watch Ultra 47mm LTE Titanium Silver Smartwatch", "Samsung Galaxy Watch Ultra 47mm Titanium Silver"), ("Apple Watch Ultra 3 GPS + Cellular 49mm Black", "Apple Watch Ultra 3 49mm Black"),
]
OTHER = [
    ("Ray-Ban Round Metal Sunglasses", "Ray-Ban Square Metal Sunglasses"), ("Tom Ford Women's Square Sunglasses", "Tom Ford Mens Sunglasses New Black"), ("Michael Kors Rectangular Sunglasses", "Michael Kors Sunglasses New"),
    ("Celine Triomphe Round Sunglasses", "Celine Triomphe Square Sunglasses"), ("Palm Angels Square Sunglasses", "Palm Angels Hinkley Sunglasses"), ("Prada Square Sunglasses", "Prada Sunglasses"),
    (T700 + " Non-Heatsink", T700 + " with Heatsink"), (T700, T700 + " with Heatsink"), (T700 + " with Heatsink", T700), ("WD_BLACK SN850X 4TB NVMe SSD (Without Heatsink)", "WD BLACK SN850X 4TB NVMe SSD Heatsink"),
    ("Bose QuietComfort Ultra Headphones (2)", "Bose QuietComfort Ultra Headphones"), ("Apple AirPods Pro (3)", "Apple AirPods Pro New Sealed"), ("Echo Dot (5)", "Amazon Echo Dot"), ("Google Nest Hub (2)", "Google Nest Hub New"),
    ("Ring Video Doorbell", "Ring Video Doorbell Pro"), ("Ring Video Doorbell", "Ring Peephole Cam"), ("Ring Video Doorbell", "Ring Video Doorbell Chime"),
    ("Samsung Galaxy Watch 8 44mm LTE", "Samsung Galaxy Watch 8 44mm"), ("Samsung Galaxy Watch 8 44mm", "Samsung Galaxy Watch 8 44mm LTE"),
]


@pytest.mark.parametrize("post,sale,same", [(a, b, True) for a, b in SAME] + [(a, b, False) for a, b in OTHER])
def test_the_versions_of_one_name_are_kept_apart(post, sale, same):
    assert is_same_item(plain_title(post), SoldCompItem(title=sale, price_gbp=1)) is same


def test_round_and_square_sunglasses_are_not_one_product_in_the_stock_either():
    a, b = OTHER[0]
    assert product_key(a) != product_key(b) and not comparable(a, b)


def test_a_short_name_that_is_all_there_is_can_still_be_searched(app, lane):  # noqa: F811
    assert names_product("Ring Video Doorbell") and not names_product("Booster Box")
    lane.sales = [_comp(p, "Ring Video Doorbell New Sealed") for p in (80, 81, 82)]
    assert asyncio.run(lane.pool.fast_price.price(lead_of("Ring Video Doorbell", price=45), runtime(app))) is not None and len(lane.asked) == 1


def test_the_free_gifts_number_is_not_a_second_lego_set():
    for one in ("LEGO Icons Barad-dur 10333 + free GWP 40693", "LEGO City 60335 Train Station (works with 60337)", "LEGO Mario 71440 needs Starter Course 71439", "LEGO Star Wars Millennium Falcon 75192 SKU 12345"):
        assert not names_two_sets(one), one
    for two in ("LEGO 75441 £42, LEGO 72150 £36", "LEGO 10313 + 10342"):
        assert names_two_sets(two), two


def test_the_first_set_of_a_card_era_is_searched_by_the_eras_name():
    for title in ("Booster Box English", "Booster Packs", "Base Set Booster Box", "Cards Booster Bundle", "Build & Battle Box", "Special Collection", "2025 Elite Trainer Box"):
        assert "mega evolution" in search_words(f"Pokemon TCG Mega Evolution {title}"), title
    for title in ("Phantasmal Flames Booster Box", "Perfect Order Booster Bundle", "Ascended Heroes Elite Trainer Box"):
        assert "evolution" not in search_words(f"Pokemon TCG Mega Evolution {title}"), title


def test_an_order_is_linked_to_its_own_version_only():
    named = lambda title: SimpleNamespace(title=title, buy_url="", sku="")  # noqa: E731
    for bought, deal in (("Sage Oracle Coffee Machine", "Sage the Oracle Touch Coffee Machine"), ("Asus ROG Ally X", "ASUS ROG Xbox Ally X"), ("Garmin Instinct 3 45mm", "Garmin Instinct 3 45mm AMOLED"),
                         ("Apple Watch Series 10 46mm GPS + Cellular", "Apple Watch Series 10 46mm GPS + Cellular Stainless Steel"), ("Makita 18V Cordless Drill Driver", "Makita 18V Cordless Impact Driver Drill"),
                         ("WD My Passport 2TB", "WD My Passport SSD 2TB"), ("KitchenAid Artisan Mixer", "KitchenAid Artisan Hand Mixer")):
        assert not is_of(bought, named(deal)), bought
    for held, deal, same in (("Blink Outdoor 4", "Blink Outdoor 4 Security Camera", True), ("Sony ZV-E10 II", "Sony ZV-E10 II Camera", True), ("Tamagotchi Uni", "Tamagotchi Uni Virtual Pet", True),
                             ("Kodak Charmera Blind Box", "Kodak Charmera Camera Blind Box", True), ("Yoto Mini", "Yoto Mini Kids Audio Player", True), ("Nintendo Switch 2", "Nintendo Switch 2 Camera", False),
                             ("Garmin Lily 2", "Garmin Lily 2 Active", False), ("Amazon Fire HD 8", "Amazon Fire HD 8 Kids", False), ("Dyson V15 Detect", "Dyson V15 Detect Pet", False)):
        assert still_of(held, named(deal)) is same, deal


@pytest.mark.parametrize("rows,whole", [(60, False), (59, True)])
def test_a_full_page_of_sales_is_not_taken_for_all_there_are(test_settings, tmp_path, monkeypatch, rows, whole):
    """One price in dollars in a full page used to make it look like the whole answer, and the second search was left out."""
    items = [{**SALE, "item_id": str(n), "native_currency": "USD" if n == 0 else "GBP"} for n in range(rows)]
    api = _api(test_settings, tmp_path, lambda request: httpx.Response(200, json={"items": items}))
    found = asyncio.run(api.sold_comps("sony wh-1000xm6"))
    assert len(found) == rows - 1 and found.all_of_them is whole
    monkeypatch.setattr(ebay_uk, "_SOLD_CACHE", {})
    ebay_uk._cache_put("sony wh-1000xm6", list(found), whole=found.all_of_them)
    assert ebay_uk.was_all("sony wh-1000xm6") is whole and not ebay_uk.was_all("another search")


# ---- the title for eBay ------------------------------------------------------------------------------------------------------------
def title_for(name):
    title, left = fit_title(name, ending(name), "", number_of(name, "", ""))
    assert len(title) <= 80 and "\u2063" not in title and "\u2064" not in title and "  " not in title
    return title, left


@pytest.mark.parametrize("name,says", [
    ("Taylor Swift - The Tortured Poets Department (Phantom Clear Vinyl 2LP)", "Phantom Clear Vinyl 2LP"), ("Oasis - (What's the Story) Morning Glory? (30th Anniversary Deluxe Edition Vinyl 3LP)", "30th Anniversary Deluxe Edition Vinyl 3LP"),
    ("Pink Floyd - The Dark Side of the Moon (50th Anniversary Remaster Vinyl LP)", "50th Anniversary Remaster Vinyl LP"), ("Funko Pop! Harry Potter - Hermione in Yule Ball Dress (Metallic Glow in the Dark Special Edition)", "Metallic Glow in the Dark"),
    ("Pokemon TCG: Mega Charizard X ex Ultra Premium Collection (Store Display Shipper Box of 4)", "Mega Charizard X ex Ultra Premium Collection Box of 4"),
    ("PlayStation 5 Slim 1TB Disc Console with Call of Duty Black Ops 7 and EA Sports FC 26 and Second DualSense Controller", "Call of Duty Black Ops 7 EA Sports FC 26"),
    ("Nintendo Switch 2 Console with Mario Kart World and Pokemon Legends Z-A and Joy-Con 2 Charging Grip and Carry Case", "Pokemon Legends Z-A"),
])
def test_what_tells_it_from_the_plain_one_stays_in_the_title(name, says):
    assert says in title_for(name)[0]


def test_a_flaw_the_shop_names_is_never_dropped_for_brand_new_sealed():
    for name, flaw in (("Pokemon Prismatic Evolutions Super Premium Collection (small tear in the wrap)", "small tear in the wrap"), ("LEGO Icons 10316 The Lord of the Rings: Rivendell (one small dent on the box)", "one small dent on the box"),
                       ("Pokemon 30th Anniversary ETB Elite Trainer Box (tiny holes in seal)", "tiny holes in seal")):
        title, _ = title_for(name)
        assert flaw in title and "New" not in title and not title.endswith("Sealed"), title
    for name in ("The Legend of Zelda: Tears of the Kingdom Nintendo Switch", "Leitz One Hole Punch Black"):
        assert "Brand New" in title_for(name)[0]


def test_a_light_kit_is_never_listed_as_the_lego_set():
    for name in ("BRIKSMAX Led Lighting Kit for Bugatti Chiron - Compatible with Lego 42083 Building Blocks Model - Not Include The Lego Set",
                 "Briksmax LED Light Kit for LEGO 75192 Millennium Falcon - Compatible with LEGO Star Wars Building Blocks Model - Not Include LEGO Set"):
        title, left = title_for(name)
        assert "Lego Set" not in title.title() and any("Not Include" in words for words in left) and "Kit for" in title


def test_the_controllers_colour_does_not_become_the_consoles():
    title, left = title_for("PlayStation 5 Slim Disc Edition 1TB with EA Sports FC 26 and Extra DualSense Controller (White)")
    assert "White" not in title and "White" in left and "EA Sports FC 26" in title


@pytest.mark.parametrize("name,clean", [
    ("LEGO Icons Concorde 10318 (Brand New, Sealed)", "LEGO Icons Concorde 10318"), ("Pokemon Journey Together Booster Bundle (new, sealed)", "Pokemon Journey Together Booster Bundle"),
    ("Pokemon Journey Together Booster Box (English, sealed)", "Pokemon Journey Together Booster Box (English)"), ("Pokemon Journey Together Booster Box (36 packs, sealed)", "Pokemon Journey Together Booster Box (36 packs)"),
    ("Ninja Kettle (1.2L, new)", "Ninja Kettle (1.2L)"),
])
def test_no_empty_brackets_are_left_where_the_condition_stood(name, clean):
    assert product_name(name) == clean and "( " not in title_for(name)[0] and " )" not in title_for(name)[0]


# ---- order e-mails -----------------------------------------------------------------------------------------------------------------
def _columns(engine):
    return {(table, column["name"]) for table in inspect(engine).get_table_names() for column in inspect(engine).get_columns(table)}


def test_the_live_apps_database_gets_every_column(tmp_path):
    """``schema_main.sql`` is the database of the version that is live, before this upgrade (8d2a46f)."""
    file = tmp_path / "live.db"
    with sqlite3.connect(file) as db:
        db.executescript((Path(__file__).parent / "fixtures" / "schema_main.sql").read_text())
    engine = create_engine(f"sqlite:///{file}")
    before = _columns(engine)
    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns(engine)
    wanted = {(table.name, column.name) for table in Base.metadata.tables.values() for column in table.columns}
    assert wanted <= _columns(engine) and before <= _columns(engine) and len(wanted - before) > 20


def test_a_copy_that_ran_the_upgrade_early_gets_the_newest_column_too(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'early.db'}")
    Base.metadata.create_all(bind=engine)
    at = datetime(2026, 12, 20, tzinfo=timezone.utc)
    with engine.begin() as db:
        db.execute(WaitingEmail.__table__.insert(), [{"user_id": 1, "internet_message_id": f"<{n}>", "received_at": at, "next_try_at": due} for n, due in enumerate((None, at))])
        db.exec_driver_sql("ALTER TABLE waiting_emails DROP COLUMN given_up_at")
    _ensure_sqlite_columns(engine)
    with engine.begin() as db:
        assert [bool(row[0]) for row in db.exec_driver_sql("SELECT given_up_at FROM waiting_emails ORDER BY id")] == [True, False]


def _buy(app, n, number, *items, at=None, source="email"):
    order = Order(*items)
    order.number = number
    return asyncio.run(import_email(app.state.session_factory, 1, _mail(n, at=at or datetime.now(timezone.utc)), order, source=source))


@pytest.mark.parametrize("number", ["N/A", "Unknown", "None", "Not provided", "ABC123"])
def test_two_orders_without_a_number_stay_two(app, number):
    for n in (1, 2):
        assert _buy(app, n, number, ("Nintendo Switch 2 Console", "", 395.99)).ledger_rows == 1


def test_the_same_number_a_year_later_is_another_order(app):
    now = datetime.now(timezone.utc)
    assert _buy(app, 1, "1001", ("Nintendo Switch 2 Console", "", 395.99), at=now - timedelta(days=300)).ledger_rows == 1
    assert _buy(app, 2, "1001", ("Nintendo Switch 2 Console", "", 395.99), at=now).ledger_rows == 1
    assert _buy(app, 3, "1001", ("Nintendo Switch 2 Console", "", 395.99), at=now - timedelta(days=1)).skipped_duplicates == 1


@pytest.mark.parametrize("one,other", [
    ("Nintendo Switch Lite Blue", "Nintendo Switch Lite Grey"), ("PlayStation 5 Slim Digital Console", "PlayStation 5 Slim Disc Console"),
    ("Pokemon TCG Paldean Fates Elite Trainer Box Skeledirge", "Pokemon TCG Paldean Fates Elite Trainer Box Quaquaval"), ("Nike Tech Fleece Hoodie Black Medium", "Nike Tech Fleece Hoodie Black Large"),
])
def test_another_product_on_the_same_order_is_kept(app, one, other):
    _buy(app, 1, "9", (one, "", 199.99))
    _buy(app, 2, "9", (other, "", 199.99), (one, "", 199.99))
    assert [r.title for r in _rows(app)] == [one, other]


def test_a_copy_with_the_words_in_another_order_is_still_a_copy(app):
    _buy(app, 1, "9", ("LEGO Star Wars 75367 Venator", "", 399.99), ("Ninja Creami Ice Cream Maker NC300UK", "", 149))
    again = _buy(app, 2, "9", ("Ninja NC300UK Creami Ice Cream Maker", "", 149), ("LEGO 75367 Star Wars Venator-Class Republic Attack Cruiser", "", 399.99))
    assert again.ledger_rows == 0 and len(_rows(app)) == 2


def test_a_copy_of_an_order_that_was_partly_sold_is_still_a_copy(app):
    class Three(Order):
        async def extract(self, email):
            answer = await super().extract(email)
            answer["items"][0]["quantity"] = 3
            return answer

    for n in (1, 2):
        order = Three(("LEGO Star Wars 75367 Venator", "", 399.99))
        order.number = "77"
        asyncio.run(import_email(app.state.session_factory, 1, _mail(n), order))
        if n == 1:
            with app.state.session_factory() as db:
                bought = db.query(LedgerEntry).one()
                bought.quantity_bought = 2
                db.add(LedgerEntry(user_id=1, title=bought.title, retailer=bought.retailer, order_number="77", source="email", quantity_bought=1, actual_buy_gbp=399.99, bought_at=bought.bought_at,
                                   split_from_id=bought.id, sold_at=bought.bought_at, actual_sell_gbp=500))
                db.commit()
    assert sum(r.quantity_bought for r in _rows(app)) == 3


def _mailbox_with(app, mails, page=50, empty_pages=0):
    """A pretend Microsoft mailbox of (name, time) pairs; the answer syncs it once and gives the names that were read."""
    now = datetime.now(timezone.utc)
    secrets = TokenCipher(app.state.settings.token_encryption_key, app.state.settings.session_secret)
    with app.state.session_factory() as db:
        account = OAuthMailAccount(user_id=1, email="me@example.com", encrypted_access_token=secrets.encrypt("a"), encrypted_refresh_token=secrets.encrypt("r"), expires_at=now + timedelta(hours=9),
                                   last_synced_at=min(t for _, t in mails) if mails else now - timedelta(days=1))
        db.add(account)
        db.commit()
        number = account.id
    pages = []

    def graph(request):
        q = request.url.params
        since, at = (q["since"], int(q["page"])) if "page" in q else (q["$filter"].split("ge ")[1], 0)
        pages.append(at)
        rest = [(n, t) for n, t in mails if f"{t:%Y-%m-%dT%H:%M:%SZ}" >= since]
        out = {"value": [{"internetMessageId": f"<{n}>", "subject": n, "receivedDateTime": f"{t:%Y-%m-%dT%H:%M:%SZ}", "body": {"contentType": "text", "content": "order"}} for n, t in rest[at:at + page]]}
        if len(rest) > at + page or at < empty_pages * page:
            out["@odata.nextLink"] = f"https://graph.example/me/messages?page={at + page}&since={since}"
        return httpx.Response(200, json=out)

    class Reads(Order):
        async def extract(self, email):
            read.append(email.subject)
            return {"is_retail_purchase": False}

    read = []

    def sync():
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(graph)) as web:
                await sync_microsoft_account(app.state.session_factory, app.state.settings, number, Reads(), http_client=web)

        read.clear()
        pages.clear()
        asyncio.run(go())
        with app.state.session_factory() as db:
            account = db.get(OAuthMailAccount, number)
            return list(read), len(pages), account.last_error, account.last_synced_at
    return sync


def test_a_flood_of_emails_in_one_hour_does_not_hide_the_orders_after_it(app):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    flood = [(f"news {n}", now - timedelta(days=2) + timedelta(seconds=5 * n)) for n in range(700)]
    sync = _mailbox_with(app, flood + [(f"order {n}", now - timedelta(minutes=9 - n)) for n in range(5)])
    rounds = [sync() for _ in range(4)]
    assert [len(names) for names, *_ in rounds] == [200, 200, 200, 105] and rounds[-1][0][-5:] == [f"order {n}" for n in range(5)]
    assert all(error == "" for _, _, error, _ in rounds) and sync()[0] == []


def test_a_mailbox_that_answers_with_empty_pages_only_is_reported_and_not_an_error(app, monkeypatch):
    monkeypatch.setattr("app.services.order_importer.MOST_PAGES", 40)
    names, pages, error, _ = _mailbox_with(app, [], empty_pages=99)()
    assert names == [] and pages == 40 and "log them by hand" in error


def test_half_an_emoji_without_a_message_id_is_taken_in(app, client):
    for field in ("subject", "text", "from"):
        body = json.dumps({"message_id": "", "from": "a", "subject": "toys", "text": "b", field: "toys XX"}).replace("XX", "\\ud83c")
        answer = client.post(f"/api/inbound-email/{_token(app)}", content=body, headers={"X-Webhook-Secret": "inbound-webhook-secret", "Content-Type": "application/json"})
        assert answer.status_code == 202, answer.text


def test_done_on_an_old_page_never_takes_another_order_off_the_list(app):
    def given_up(n):
        row = mail_queue.keep(app.state.session_factory, 1, _mail(n))
        with app.state.session_factory() as db:
            db.get(WaitingEmail, row).next_try_at = None
            db.commit()
        return row

    first = given_up(1)
    with app.state.session_factory() as db:
        mail_queue.forget_given_up(db, 1, [first])
    second = given_up(2)
    with app.state.session_factory() as db:
        mail_queue.forget_given_up(db, 1, [first])  # the page from before
        assert second != first and db.get(WaitingEmail, second) is not None
