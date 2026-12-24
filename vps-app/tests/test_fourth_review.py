"""What the fourth and last review of the v2 upgrade found (24 Dec), each with the reviewers' own examples."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.models import Deal, OAuthMailAccount, ProcessedEmail, User, WaitingEmail
from app.security import TokenCipher
from app.services import mail_queue, order_importer
from app.services.listing import brand_from_name, ending, fit_title, number_of, product_name
from app.services.normalizer import is_second_hand
from app.services.order_importer import InboundEmail, OrderEmailExtractor, import_email, sync_microsoft_account
from app.services.product_memory import Name
from app.services.purchase_match import is_of, still_of
from app.services.same_item import is_same_item
from tests.test_recheck_fixes import Order, _due, _mail, _mail_note, _mailbox
from tests.test_review_fixes import OPTIMUS, _deal, _rows, sales


def title_for(name):
    return fit_title(name, ending(name), "", number_of(name, "", ""))


# ---- the title for eBay ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,says,never", [
    ("Pokemon TCG Scarlet & Violet Prismatic Evolutions Elite Trainer Box (9 Booster Packs, English)", "Prismatic Evolutions Elite Trainer Box", "English"),
    ("Magic The Gathering Tarkir Dragonstorm Collector Booster Box (12 Packs, English Version)", "Tarkir Dragonstorm Collector Booster Box", ""),
    ("Magic: The Gathering Modern Horizons 3 Collector Booster Box - 12 Packs (180 Magic Cards) (English Version)", "Modern Horizons 3 Collector Booster Box", ""),
    ("Yu-Gi-Oh! Trading Card Game Quarter Century Stampede Booster Box - 24 Packs, 1st Edition, English, Factory Sealed", "Quarter Century Stampede Booster Box", ""),
    ("Topps Chrome Bundesliga 2025/26 Hobby Box (20 Packs, 4 Cards per Pack, German Version)", "German", ""),
    ("DeWalt DCB184 18V XR Lithium-Ion Slide Battery Pack 5.0Ah with LED Charge Indicator, Black and Yellow (Charger Not Included)", "Battery", "No Batteries"),
    ("DeWalt DCB118-GB XR FlexVolt Fast Charger for 18V and 54V Li-Ion Batteries, 240V UK Plug (Battery Not Included)", "Charger", "No Batteries"),
    ("Samsung Galaxy S25 Ultra 5G AI Mobile Phone, 512GB Storage, 12GB RAM, Titanium Black, SIM Free (Charger Not Included)", "512GB", "No Batteries"),
    ("Samsung Galaxy S26 Ultra 5G AI Smartphone, 512GB Storage, 12GB RAM, Cobalt Violet, SIM Free Android Phone, 200MP Camera (UK Version)", "Galaxy S26 Ultra", ""),
    ("Samsung Galaxy Tab S11 Ultra 14.6 Inch Android Tablet, 256GB Storage, 12GB RAM, Grey, S Pen Included, 3 Year Manufacturer Extended Warranty (UK Version)", "Tab S11 Ultra", ""),
    ("LEGO Technic Control+ App-Controlled Top Gear Rally Car 42109 Racing Toy with Bluetooth (6 AA Batteries Not Included) 463 Pieces", "42109", "AA"),
    ("Nintendo Switch 2 Joy-Con 2 Pair Light Purple and Light Green Wireless Controllers (Charging Grip Not Included)", "Light Purple", "Grip"),
    ("Milwaukee M18 FUEL M18FPD3-0 18V Brushless Percussion Drill, 158 Nm, 2 Speed, Red and Black (Body Only, No Battery or Charger)", "Percussion Drill", ""),
    ("PlayStation DualSense Wireless Controller - God of War 20th Anniversary Limited Edition for PS5, PC, Mac and Mobile", "God of War", ""),
    ("Nintendo Switch 2 Console + Mario Kart World Bundle (Digital Download), 7.9 Inch 1080p Screen, 256GB Storage", "Mario Kart World Bundle", ""),
])
def test_a_long_name_keeps_what_the_buyer_looks_for_and_says_nothing_untrue(name, says, never):
    title, _ = title_for(name)
    assert len(title) <= 80 and says in title and "\u2063" not in title and "\u2064" not in title and "  " not in title
    assert not never or never not in title


def test_what_is_not_in_the_box_is_said_or_listed_as_left_out():
    tool, left = title_for("Ryobi ONE+ 18V R18PD3-0 Cordless Combi Drill (Battery Not Included, Charger Not Included) 50Nm, 24 Torque Settings - Hyper Green")
    assert tool.count("No Batter") == 1 and "R18PD3-0" in tool
    for name in ("Nespresso Vertuo Pop+ ENV90 Automatic Pod Coffee Machine by De'Longhi with Milk Frother (Capsules Not Included) Aqua Mint",
                 "Philips Sonicare W2c Optimal White Brush Heads 8 Pack Black HX6068/13 Standard Size (Toothbrush Handle Not Included)"):
        title, left = title_for(name)
        assert "Not Included" not in title and any("Not Included" in words for words in left)


def test_ninja_turtles_were_not_made_by_the_maker_of_the_air_fryer():
    for name in ("Magic The Gathering Teenage Mutant Ninja Turtles Booster Box", "Teenage Mutant Ninja Turtles Shredder's Revenge PS5"):
        assert "Ninja" not in brand_from_name(product_name(name))
    assert brand_from_name("Ninja CREAMi NC300UK") == ["Ninja"]


# ---- second-hand -------------------------------------------------------------------------------------------------------------------
SONY = "[Embed 1]\nTitle: Sony WH-1000XM6 Wireless Headphones Black\nURL: https://www.amazon.co.uk/dp/B0F3PT1VBL\n"


@pytest.mark.parametrize("post", [
    SONY + "Price: £249.00\nSold by: Amazon\nAmazon Warehouse: £219.00", SONY + "Price: £249.00\nNew: £249.00\nAmazon Resale: £219.00",
    SONY + "Price: £249.00\nCompare: Currys £299\nAmazon Warehouse £219", SONY + "Price: £249.00\nSold by: Amazon\nDispatched from: Amazon Warehouse",
    SONY + "Price: £89.99\n3P New: £95\nAmazon Warehouse Deals: £74.21\nBuy Box: £89.99", SONY + "Price: £379\nDescription: £379 Amazon, £289 Amazon Warehouse",
    SONY + "Price: £379\nDescription: Now £20 cheaper than Amazon Warehouse", "Ninja Crispi £99 at Argos\nhttps://www.argos.co.uk/product/1\nCheaper than Amazon Warehouse",
    "Ninja Crispi £129 at Argos (Amazon Warehouse £119)", "Title: LEGO 10302 Optimus Prime\nDescription: Amazon.co.uk: £129.99 Amazon Warehouse: £110",
    "Title: Crep Protect Ultimate Shoe Cleaning Kit\nDescription: Get your trainers back in like new condition\nPrice: £12",
    "Title: Bissell SpotClean HydroSteam 3689E\nDescription: Carpets, sofas and stairs in like new condition\nPrice: £129",
    "Title: Chef'sChoice Trizor XV Knife Sharpener\nDescription: Get your old knives into like new condition in minutes\nPrice: £99",
    "Title: Liquid Leather Repair Kit\nDescription: Helps your sofa look in like new condition\nPrice: £9", "Title: Cuprinol Decking Restorer 2.5L\nDescription: Gives grey decking a like new condition",
    "Title: Samsung Galaxy S26 256GB\nDescription: Trade in a phone in like new condition for up to £400 off\nPrice: £699",
    "Title: Samsung Galaxy S26\nDescription: Trade in your used phone and get £300 off.\nPrice: £799", "Title: Apple iPhone 16 128GB\nDescription: Brand new, not a renewed or refurbished handset\nPrice: £599",
])
def test_a_new_product_is_not_refused_for_what_its_post_says_about_others(post):
    assert not is_second_hand(post)


@pytest.mark.parametrize("post", [
    *(SONY + f"Price: £179.00\nCondition: {said}" for said in ("Good", "Acceptable", "Fair", "Open-Box", "Very Good", "Used - Good", "UsedLikeNew", "Certified - Recertified")),
    *(SONY + f"Price: £179.00\nDescription: {said}" for said in ("Amazon Resale £179 (Amazon £299)", "Amazon Resale £179, Currys £299", "£179 at Amazon Warehouse", "Sold and dispatched by Amazon Resale",
                                                                 "item is in like new condition", "like new condition", "Compared to new, Amazon Warehouse is £50 less")),
    *(f"Bose QC Ultra £179\nhttps://www.amazon.co.uk/dp/B0\n{said}" for said in ("Never seen it this low, Amazon Resale", "No brainer, £79 at Amazon Warehouse", "Not many left at Amazon Warehouse for £79")),
    "Lowest ever\nBose QC Ultra £179 at Amazon Resale (Currys £299)", "Title: Renewed Apple iPhone 15 Pro 256GB\nPrice: £499", "Title: Apple iPhone 15 Pro 256GB Renewed Unlocked\nPrice: £499",
    "Price drop!\nApple iPhone 15 Pro 256GB (Renewed Premium) £499", "Price drop!\nApple iPhone 15 Pro 256GB Renewed £499", "Dyson V15 like new £239 collect",
])
def test_used_and_renewed_goods_are_refused_however_the_post_says_it(post):
    assert is_second_hand(post)


# ---- the same product ----------------------------------------------------------------------------------------------------------------
def remembered(a, b):
    return Name.of(a, "").is_same(Name.of(b, "")) or Name.of(b, "").is_same(Name.of(a, ""))


@pytest.mark.parametrize("a,b", [
    ("Pokemon Phantasmal Flames Elite Trainer Box - Pokemon Center", "Pokemon Phantasmal Flames Elite Trainer Box"), ("Pokemon Journey Together Booster - Box", "Pokemon Journey Together Booster"),
    ("Beauty Advent Calendar 2026 - Harrods", "Beauty Advent Calendar 2026 - Marks & Spencer"), ("Beauty Advent Calendar 2026 - Argos", "Beauty Advent Calendar 2026 - Tesco"),
    ("Call of Duty Black Ops 7 | Xbox", "Call of Duty Black Ops 7"), ("Fleetwood Mac Rumours Vinyl | Live", "Fleetwood Mac Rumours Vinyl"), ("Fleetwood Mac Rumours Vinyl *Live*", "Fleetwood Mac Rumours Vinyl"),
    ("Samsung Galaxy Tab S10 FE+ 128GB Wi-Fi Grey", "Samsung Galaxy Tab S10 FE 128GB Wi-Fi Grey"), ("PlayStation Store Gift Card £100", "PlayStation Store Gift Card £50"),
])
def test_the_memory_keeps_two_versions_apart(a, b):
    assert not remembered(a, b)


def test_the_memory_still_knows_a_winner_under_a_shops_ending():
    for ends in (" | Argos", " - Currys", " *LIVE*", " - Clearance", " | Very", " - Smyths Toys"):
        assert remembered("Pokemon Phantasmal Flames Elite Trainer Box" + ends, "Pokemon Phantasmal Flames Elite Trainer Box"), ends


def test_a_bracket_full_of_shop_words_costs_no_time():
    started = time.perf_counter()
    for n in (25, 100, 800):
        Name.of("Pokemon Prismatic Evolutions Elite Trainer Box (" + "new sealed " * n + "UK stockist)", "")
    for said in ("*live " * 1300, "- " * 4000, "| " * 4000, " " * 8000, "(" * 8000):
        Name.of("Dyson V15 " + said, "")
    assert time.perf_counter() - started < 1
    assert remembered("Pokemon Prismatic Evolutions Elite Trainer Box (new, sealed)", "Pokemon Prismatic Evolutions Elite Trainer Box ( Factory Sealed )")


@pytest.mark.parametrize("dear,cheap", [
    ("Samsung Galaxy Tab S10 FE+ 128GB", "Samsung Galaxy Tab S10 FE 128GB"), ("Polaroid Now+", "Polaroid Now"), ("Beats Studio Buds+", "Beats Studio Buds"), ("Elgato Stream Deck +", "Elgato Stream Deck"),
    ("Apple iPhone 16+ 128GB", "Apple iPhone 16 128GB"), ("Samsung Galaxy S25+ 256GB", "Samsung Galaxy S25 256GB"), ("Samsung Galaxy Tab S11 5G 256GB Grey", "Samsung Galaxy Tab S11 256GB Grey"),
    ("Apple iPad Air 11 M3 Wi-Fi + Cellular 128GB Blue", "Apple iPad Air 11 M3 Wi-Fi 128GB Blue"), ("Samsung Galaxy Watch8 40mm 4G Graphite", "Samsung Galaxy Watch8 40mm Graphite"),
    ("Steam Digital Wallet Gift Card £50", "Steam Digital Wallet Gift Card £20"), ("Amazon Fire HD 10 Kids Tablet 32GB", "Amazon Fire HD 10 Tablet 32GB"),
])
def test_the_dearer_version_never_prices_the_cheaper_one(dear, cheap):
    for title, sale in ((dear, cheap), (cheap, dear)):
        assert not is_same_item(title, sales("", (100, 1, sale))[0]) and not is_of(title, SimpleNamespace(title=sale, buy_url="", sku=""))


def test_a_plus_before_another_word_is_still_a_bundle():
    assert is_same_item("Samsung Galaxy Tab A9+ 64GB", sales("", (100, 1, "Samsung Galaxy Tab A9 Plus 64GB New Sealed"))[0])
    assert not is_same_item("Nintendo Switch 2", sales("", (100, 1, "Nintendo Switch 2 + Mario Kart World"))[0])


def _of(title, deal):
    deal = SimpleNamespace(title=deal, buy_url="", sku="")
    return is_of(title, deal), still_of(title, deal)


@pytest.mark.parametrize("bought,deal", [
    ("Dyson V15 Detect Absolute Cordless Vacuum Cleaner", "Dyson V15 Detect Absolute"), ("Samsung 990 PRO 2TB", "Samsung 990 PRO 2TB NVMe M.2 SSD"), ("Amazon Kindle Paperwhite 16GB - Black", "Kindle Paperwhite 16GB Black"),
    ("Fire TV Stick 4K Max", "Amazon Fire TV Stick 4K Max"), ("Ticket to Ride: Europe Board Game", "Ticket to Ride Europe"), ("Sage Bambino Plus Espresso Machine", "Sage Bambino Plus"),
    ("Nespresso Vertuo Next", "Nespresso Vertuo Next Coffee Machine"), ("GoPro HERO13 Black Action Camera", "GoPro Hero 13 Black"),
    ("Makita DHP484Z 18V LXT Brushless Combi Drill Body Only", "Makita DHP484Z 18V Combi Drill"), ("Nintendo Switch 2 & Mario Kart World Bundle", "Nintendo Switch 2 + Mario Kart World"),
])
def test_a_purchase_finds_its_deal_when_one_name_only_says_more_about_it(bought, deal):
    assert _of(bought, deal) == (True, True) and _of(deal, bought) == (True, True)


def test_a_line_the_user_named_shortly_stays_with_its_deal():
    for short, deal in (("Karcher K4 Power Control", "Karcher K4 Power Control Pressure Washer"), ("Garmin Forerunner 165", "Garmin Forerunner 165 Running Watch"),
                        ("Ninja Crispi", "Ninja Crispi Portable Glass Air Fryer"), ("Amazon Kindle Paperwhite 16GB", "Kindle Paperwhite 16GB")):
        assert _of(short, deal)[1], short
    for short, deal in (("Garmin Lily 2", "Garmin Lily 2 Active"), ("Sage Oracle", "Sage Oracle Touch"), ("Shark PowerDetect", "Shark PowerDetect Pet"), ("Nintendo Switch 2", "Nintendo Switch 2 Camera"),
                        ("Canon EOS R50", "Canon EOS R50 V")):
        assert not any(_of(short, deal)), short


@pytest.mark.parametrize("game,console", [("NINTENDO SWITCH 2 Mario Kart World", "Nintendo Switch 2 + Mario Kart World"), ("PS5 Astro Bot", "PS5 + Astro Bot"),
                                          ("PLAYSTATION PS5 EA Sports FC 26", "PlayStation 5 + EA Sports FC 26"), ("Nintendo Switch 2 Pro Controller", "Nintendo Switch 2 + Pro Controller")])
def test_a_game_is_not_the_console_that_comes_with_it(game, console):
    assert _of(game, console) == _of(console, game) == (False, False)


# ---- order e-mails -------------------------------------------------------------------------------------------------------------------
def test_an_ai_call_that_never_answers_costs_one_try_of_one_email(app, monkeypatch):
    monkeypatch.setattr(order_importer, "READ_WITHIN", 0.05)

    class Hangs(Order):
        async def extract(self, email):
            if email.subject == "hangs":
                self.calls += 1
                await asyncio.sleep(3600)
            return await super().extract(email)

    reader, now = Hangs((OPTIMUS, "", 100)), datetime.now(timezone.utc)
    for n, subject in enumerate(("hangs", "order B")):
        mail_queue.keep(app.state.session_factory, 1, _mail(n, subject, now - timedelta(minutes=9 - n)))
    _due(app)
    asyncio.run(asyncio.wait_for(mail_queue.MailQueue(app.state.session_factory, reader).read_due(), 5))
    assert len(_rows(app)) == 1 and _due(app) == [("hangs", 2)]


def test_the_ai_client_for_emails_has_a_time_limit(test_settings):
    client = OrderEmailExtractor(test_settings.model_copy(update={"gemini_api_key": "x"}))._get_client()
    assert client._api_client._http_options.timeout == 60_000


def test_done_takes_away_only_what_the_page_showed(app, client):
    now, reader = datetime.now(timezone.utc), Order((OPTIMUS, "", 100))
    queue = mail_queue.MailQueue(app.state.session_factory, reader)
    names = ["Your Argos order 1", "Smyths Toys order 2", "Weekly offers", "Your bank statement", "LinkedIn", "Football club", "Parcel", "Currys order 8"]
    for n, name in enumerate(names):
        reader.fails[name] = RuntimeError("API key expired")
        mail_queue.keep(app.state.session_factory, 1, _mail(n, name, now - timedelta(days=9 - n)))
    for _ in range(5):
        _due(app)
        asyncio.run(queue.read_due())
    page = client.get("/settings").text
    assert all(name in page for name in names) and "3 more" in page and "x@shop.example" in page and f"{now - timedelta(days=9):%-d %b}" in page
    shown = [m["id"] for m in _mail_note(app)["given_up"]]
    assert f'name="ids" value="{",".join(map(str, shown))}"' in page
    late = mail_queue.keep(app.state.session_factory, 1, _mail(99, "Smyths order B", now))
    with app.state.session_factory() as db:
        db.get(WaitingEmail, late).next_try_at = None
        db.add(User(id=2, email="b@example.com", password_hash="x"))
        db.flush()
        other = WaitingEmail(user_id=2, internet_message_id="<o>", subject="someone else's", next_try_at=None)
        db.add(other)
        db.commit()
        other = other.id
    for ids in ("", "nonsense,²,-1", ",".join(map(str, [*shown, other]))):
        assert client.post("/settings/order-emails/done", data={"ids": ids}, follow_redirects=False).status_code == 303
    with app.state.session_factory() as db:
        assert sorted(db.scalars(select(WaitingEmail.subject))) == ["Smyths order B", "someone else's"]


def test_half_an_emoji_in_a_subject_does_not_stop_the_mailbox(app):
    now = datetime.now(timezone.utc)
    assert InboundEmail("<1>", "toys \ud83c", "x\udc00", "a\ud83cb").subject == "toys ?"
    mails = [("Argos order 1", now - timedelta(hours=5)), ("Last chance \\ud83c", now - timedelta(hours=4))]
    sync, reader = _mailbox(app, mails), Order((OPTIMUS, "", 100))
    mails[1] = ("Last chance \ud83c", mails[1][1])
    reader.fails["Last chance ?"] = RuntimeError("busy")
    original = httpx.Response

    def raw(status, json):  # httpx cannot write a lone half, so it goes over the wire the way Graph would send it: escaped
        import json as j
        return original(status, content=j.dumps(json).encode())

    httpx.Response, keep = raw, httpx.Response
    try:
        result, note = asyncio.run(sync(reader))
    finally:
        httpx.Response = keep
    assert (result.failed, len(_rows(app)), note) == (1, 1, "") and _mail_note(app)["waiting"] == ["Last chance ?"]


def test_an_order_read_late_belongs_to_the_deal_of_that_day(app):
    now = datetime.now(timezone.utc)
    _deal(app, "bought", title="LEGO Star Wars Millennium Falcon 75192", price=690.0, buy=549.0)
    _deal(app, "later", title="LEGO Star Wars Millennium Falcon 75192", price=690.0, buy=449.0)
    with app.state.session_factory() as db:
        db.get(Deal, "bought").ingested_at, db.get(Deal, "later").ingested_at = now - timedelta(days=20.1), now - timedelta(hours=5)
        db.commit()
    asyncio.run(import_email(app.state.session_factory, 1, _mail(at=now - timedelta(days=20)), Order(("LEGO Star Wars Millennium Falcon 75192", "75192", 549))))
    assert [r.deal_id for r in _rows(app)] == ["bought"]


def test_the_forwarded_copy_of_an_order_is_not_a_second_purchase(app):
    reader = Order((OPTIMUS, "", 100), ("Ninja Crispi", "", 99.99))
    reader.number = "1"
    first = asyncio.run(import_email(app.state.session_factory, 1, _mail(1, "FW: Your Argos order 1"), reader))
    second = asyncio.run(import_email(app.state.session_factory, 1, _mail(2, "Your Argos order 1"), reader))
    assert (first.ledger_rows, second.ledger_rows, second.skipped_duplicates, len(_rows(app))) == (2, 0, 1, 2)
    with app.state.session_factory() as db:
        assert len(list(db.scalars(select(ProcessedEmail.id)))) == 2  # and it is not read again
    more = Order((OPTIMUS, "", 100), (OPTIMUS, "", 100), ("Ninja Crispi", "", 89.99))
    more.number = "1"
    asyncio.run(import_email(app.state.session_factory, 1, _mail(3, "Your Argos order 1 has changed"), more))
    assert len(_rows(app)) == 4  # the second one of the same, and one at another price
    for n, number in ((4, "75367"), (5, "75375")):
        order = Order((f"LEGO Star Wars {number} Venator", "", 50))
        order.number = "2"
        asyncio.run(import_email(app.state.session_factory, 1, _mail(n), order))
    assert len(_rows(app)) == 6  # one digit apart is another set


def test_a_mailbox_with_a_long_backlog_is_read_to_its_end_in_steps(app):
    now, reader = datetime.now(timezone.utc).replace(microsecond=0), Order((OPTIMUS, "", 100))
    secrets = TokenCipher(app.state.settings.token_encryption_key, app.state.settings.session_secret)
    with app.state.session_factory() as db:
        account = OAuthMailAccount(user_id=1, email="me@example.com", encrypted_access_token=secrets.encrypt("a"), encrypted_refresh_token=secrets.encrypt("r"), expires_at=now + timedelta(hours=9))
        db.add(account)
        db.commit()
        number = account.id
    mails = [(n, now - timedelta(days=13) + timedelta(minutes=36 * n)) for n in range(430)]

    def graph(request):
        q = request.url.params
        if "page" in q:
            since, at = q["since"], int(q["page"])
        else:
            assert q["$orderby"] == "receivedDateTime asc"
            since, at = q["$filter"].split("ge ")[1], 0
        rest = [(n, t) for n, t in mails if f"{t:%Y-%m-%dT%H:%M:%SZ}" >= since]
        out = {"value": [{"internetMessageId": f"<{n}>", "subject": f"mail {n}", "receivedDateTime": f"{t:%Y-%m-%dT%H:%M:%SZ}", "body": {"contentType": "text", "content": "order"}} for n, t in rest[at:at + 50]]}
        if len(rest) > at + 50:
            out["@odata.nextLink"] = f"https://graph.example/me/messages?page={at + 50}&since={since}"
        return httpx.Response(200, json=out)

    seen = []

    class Reads(Order):
        async def extract(self, email):
            seen.append(email.subject)
            return {"is_retail_purchase": False}

    async def sync():
        async with httpx.AsyncClient(transport=httpx.MockTransport(graph)) as web:
            await sync_microsoft_account(app.state.session_factory, app.state.settings, number, Reads(), http_client=web)

    read_up_to = []
    for _ in range(4):
        asyncio.run(sync())
        with app.state.session_factory() as db:
            read_up_to.append(db.get(OAuthMailAccount, number).last_synced_at)
    assert seen == [f"mail {n}" for n in range(430)] and read_up_to == sorted(read_up_to) and reader.calls == 0
    assert read_up_to[0].replace(tzinfo=timezone.utc) == mails[199][1]
