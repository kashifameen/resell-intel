"""What a second look at the last review's fixes found (24 Dec): faults they had brought in, and what they had left half done."""

import asyncio
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import Deal, LedgerEntry, LedgerExpense, MutedProduct, OAuthMailAccount, User, WaitingEmail
from app.security import TokenCipher
from app.services import mail_queue, mutes, order_importer, stock
from app.services.ai_budget import AIBudgetExceeded
from app.services.inbound_mail import ForwardedReceiptHandler
from app.services.integrations import reseal
from app.services.listing import brand_from_name, ending, fit_title, number_of, sold_sealed
from app.services.model_check import model_numbers
from app.services.normalizer import is_second_hand
from app.services.order_importer import InboundEmail, import_email, sync_microsoft_account
from app.services.product_key import product_key
from app.services.product_memory import Name
from app.services.purchase_match import is_of, still_of
from app.services.same_item import agreeing, is_same_item, names_product
from app.services.sent_forms import SentForms, fingerprint
from tests.conftest import login, register_user
from tests.test_ask_estimate import BOX, SET, lead, runtime, shops  # noqa: F401
from tests.test_review_fixes import NOW, OPTIMUS, _deal, _line, _rows, sales
from tests.test_search_guard import _lead, guard  # noqa: F401


def one(title, sale):
    return is_same_item(title, sales("", (100, 1, sale))[0])


# ---- prices ------------------------------------------------------------------------------------------------------------------
DECKS = {"MTG Final Fantasy {} Commander Deck": ("VI", "VII", "X", "XIV"), "Magic FF{} Commander Deck New": ("VI", "VII", "X", "XIV"),
         "MTG Final Fantasy Commander Deck {} Sealed": ("Revival Trance", "Limit Break", "Counter Blitz", "Scions & Spellcraft"),
         "Magic: The Gathering Final Fantasy Commander Deck ({})": ("FFVI", "FFVII", "FFX", "FFXIV")}


def test_each_final_fantasy_deck_is_a_product_of_its_own():
    titles = [[pattern.format(which) for which in names] for pattern, names in DECKS.items()]
    for ours in titles:
        for theirs in titles:
            for i, title in enumerate(ours):
                assert [one(title, sale) for sale in theirs] == [i == n for n in range(4)], (title, theirs)
        assert len({product_key(t) for t in ours}) == 4
    assert one("Final Fantasy VII Rebirth PS5", "Final Fantasy VII Rebirth PS5 New") and not one("Final Fantasy VII Remake PS5", "Final Fantasy XVI PS5")


@pytest.mark.parametrize("title,others", [
    ("Rituals Advent Calendar 2026", ("Rituals Advent Calendar 2026 Deluxe New Sealed", "Rituals 2026 Advent Calendar Premium House New", "Rituals Advent Calendar 2026 Exclusive New")),
    ("Stanley Quencher H2.0 Tumbler 40oz", ("Stanley Quencher H2.0 Tumbler 40oz Barbie New", "Stanley Quencher H2.0 Tumbler 40oz Starbucks New",
                                            "Stanley Quencher H2.0 Tumbler 40oz Valentines Red New")),
    ("Azul Board Game - Next Move Games", ("Azul Summer Pavilion Board Game Next Move New & Sealed", "Azul Queens Garden Board Game Next Move New Sealed",
                                           "Azul Stained Glass of Sintra Board Game Next Move New")),
])
def test_dearer_versions_alone_never_make_a_price(title, others):
    """Three of them went for the same money, which used to be taken as proof that they were the plain one."""
    dear = [(70 + 2 * i, 2 + i, words) for i, words in enumerate(others)]
    assert agreeing(title, sales(title, *dear)) == []
    assert len(agreeing(title, sales(title, (31, 1), *dear))) == 1 and len(agreeing(title, sales(title, (31, 1), (33, 2), *dear))) == 2


def test_esim_says_something_about_a_watch_and_nothing_about_a_phone():
    assert one("Apple iPhone 17 256GB Black", "Apple iPhone 17 256GB Black eSIM Unlocked")
    assert not one("Apple iPad Air 11 M3 128GB Blue", "Apple iPad Air 11 M3 128GB Blue eSIM") and not one("Google Pixel Watch 4 45mm Black", "Google Pixel Watch 4 45mm Black eSIM")
    assert one("Google Pixel Watch 4 45mm LTE Black", "Google Pixel Watch 4 45mm LTE eSIM Black")
    for name in ("Samsung Galaxy Tab S10 FE 128GB Grey", "Samsung Galaxy Watch 8 44mm Graphite", "Samsung Galaxy Tab S11 Ultra 256GB", "Apple iPad Pro 11 M5 256GB"):
        for word in ("5G", "4G", "LTE", "4G LTE", "Cellular"):
            assert not one(name, f"{name} {word} New Sealed"), (name, word)
        assert one(f"{name} 5G", f"{name} 5G New Sealed") and one(name, f"{name} New Sealed")
    assert one("Samsung Galaxy S25 Ultra 256GB Black", "Samsung Galaxy S25 Ultra 5G 256GB Black")


def test_a_computer_with_the_card_in_it_is_not_the_card():
    card = "NVIDIA GeForce RTX 5080 16GB Graphics Card"
    assert not one(card, "Gaming PC NVIDIA GeForce RTX 5080 16GB 32GB DDR5 2TB NVMe SSD") and not one(card, 'MSI 18" Gaming Laptop NVIDIA GeForce RTX 5080 16GB 32GB RAM')
    assert one("PNY GeForce RTX 5070 12GB", "PNY GeForce RTX 5070 12GB GDDR7 PCIe 5.0 PC Graphics Card")
    assert one("ASUS ROG Strix G16 Laptop RTX 5070 32GB 1TB", "ASUS ROG Strix G16 Gaming Laptop RTX 5070 32GB 1TB SSD")


def test_near_names_that_cost_more():
    assert not one("Apple iPad 11-inch 128GB Blue", "Apple iPad Air 11-inch M3 128GB Blue") and not one("Apple MacBook 13 256GB", "Apple MacBook Air 13 M4 256GB")
    assert one("Apple iPad Air 11-inch M3 128GB", "Apple iPad 11-inch M3 Air 128GB") and one("Ninja Air Fryer AF100UK", "Ninja AF100UK Air Fryer 3.8L")
    assert not one("Philips OneBlade replacement heads QP220", "Philips OneBlade QP220 shaver") and one("Philips OneBlade QP6551 with 2 replacement blades", "Philips OneBlade QP6551")
    for box in ("Scarlet & Violet Booster Box", "Scarlet & Violet Elite Trainer Box - Koraidon", "TCG Miraidon ex Premium Collection Box", "TCG Koraidon ex Tin", "Black & White Booster Box"):
        assert names_product(f"Pokemon {box}"), box
    assert not names_product("Pokemon TCG English Booster Box") and not names_product("Pokemon ex Premium Collection")
    assert not names_product("Pokemon Elite Trainer Box") and names_product("Pokemon Phantasmal Flames Elite Trainer Box") and names_product("Pokemon Day 2026 Collection")


def test_a_bands_number_is_no_model():
    assert model_numbers("Blink-182 One More Time Vinyl LP") == [] and model_numbers("Audio-Technica AT-LP120XUSB Vinyl Turntable") == ["at-lp120xusb"]
    assert not one("Blink-182 One More Time Vinyl LP", "Blink 182 Enema of the State Vinyl LP")
    assert product_key("Blink-182 One More Time Vinyl LP") != product_key("Blink-182 Enema of the State Vinyl LP")


HONEST = ["Title: Sony WH-1000XM6\nDescription: Brand new and sealed. Sold by Sony, dispatched from Amazon Warehouse.",
          "Title: Shark FlexStyle HD440UK\nDescription: Compare: Amazon £199 | Amazon Warehouse £171 | Argos £189",
          "Title: Apple AirPods Pro 3\nDescription: New, not Amazon Warehouse stock", "Title: Elemis Balm\nDescription: leaves skin soft, nourished and renewed",
          "Bissell SpotClean 1558E £99\nLifts stains out of carpets and sofas - like new in minutes", "Title: Karcher K5\nDescription: patios (like new!)",
          "Title: Meta Quest 3S\nDescription: 3 months Horizon+ (auto-renewed at £7.99/month)", "Title: Dyson V15\nDescription: Brand new - not renewed",
          "Title: Pokemon ETB\nDescription: if a customer returns items the discount is taken off the refund", "Dyson V15 brand new, not renewed"]


def test_a_new_product_is_not_second_hand_for_what_its_blurb_says():
    assert [text for text in HONEST if is_second_hand(text)] == []
    for text in ("[Embed 1]\nTitle: Dyson V15\nDescription: x\nCondition: Used - Like New", "Title: Bose QC45\nSold by: Amazon Resale", "Title: Customer Returns Pallet Dyson"):
        assert is_second_hand(text), text


@pytest.mark.parametrize("text", [
    "Title: Sony WH-1000XM6\nDescription: Sold by Amazon Resale. Condition: Like New", "Title: Sony WH-1000XM6\nDescription: £289 from Amazon Warehouse, condition: Like New",
    "Title: Sony WH-1000XM6\nDescription: Dispatched from and sold by Amazon Resale", "Title: Sony WH-1000XM6\nMerchant: Amazon Warehouse", "Title: Sony WH-1000XM6\nItem condition: Like New",
    "Dyson Airwrap i.d. £219\nAmazon Resale, like new condition\nhttps://www.amazon.co.uk/dp/B0D1234567", "@everyone\nSony WH-1000XM6 (Like New) £229",
    "PRICE DROP\nApple iPad 11th Gen 128GB (Renewed) £219", "New deal\nApple iPhone 16 128GB Black - Renewed £419", "Title: Dyson V15\nDescription: **Condition:** Like New",
    "Title: Dyson V15\nDescription: was £449, now £289 at Amazon Warehouse"])
def test_second_hand_goods_are_seen_wherever_the_post_says_so(text):
    assert is_second_hand(text)


@pytest.mark.parametrize("text", [
    "Title: Crep Protect Cure Kit\nDescription: keeps your trainers in like new condition", "Title: Vax Platinum\nDescription: returns carpets to a like-new condition",
    "Title: Dyson V15\nDescription: Sold by Dyson, dispatched from Amazon Warehouse", "Title: Dyson V15\nDescription: Argos £299, Amazon Warehouse £171",
    "Title: Dyson V15\nDescription: This is not Amazon Warehouse stock", "Title: Dyson V15\nDescription: £299, compared to £251 at Amazon Warehouse"])
def test_a_new_one_is_not_taken_for_second_hand(text):
    assert not is_second_hand(text)


def test_the_second_hand_check_stays_quick():
    import time

    for text in ("\n" * 8000, "(\n" * 4000, "title:" + " " * 8000, "title: a" + " -" * 4000, "sold by " * 1000, "amazon warehouse " * 500, "not amazon " * 800, "condition " * 800,
                 "amazon warehouse\n" * 480, "like new " * 900, "£ " * 4000, "(renewed" * 1000):
        start = time.process_time()
        is_second_hand(text)
        assert time.process_time() - start < 0.5, text[:9]


def test_blank_lines_are_read_once():
    """8,000 of them took 0.17 s here and 0.56 s on a slower machine: every blank line looked for "Title:" behind all the others."""
    import time

    from app.services import free_screen, lego, monitor_embed, normalizer, product_memory, said_elsewhere

    blank = "\n" * 40000
    start = time.process_time()
    normalizer._title_line(blank), said_elsewhere.split_told("PS5" + " " * 40000 + "x")
    for pattern in (monitor_embed._TITLE_RE, product_memory._TITLE_RE, lego._TITLE_RE, free_screen._TITLE_LINE_RE):
        assert pattern.search(blank) is None and pattern.search("\n \n  \tTitle:  Dyson V15 \n")[1].strip() == "Dyson V15"
    assert time.process_time() - start < 0.5


def test_a_price_error_on_a_known_dead_end_is_left_for_claude(app, monkeypatch, guard, shops):  # noqa: F811
    """Two shops ask £400 and two sales went for about that: at £85 it is a price error or another product, so somebody has to look."""
    from app.services import fast_price

    asks, pool, kept = shops(SET, 400.0, 420.0), app.state.worker_pool, []
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled = False, True
    pool.settings = pool.fast_price.settings = app.state.settings
    pool.fast_price.guard, pool.ask_estimator, pool.fast_price.asks = guard, asks, asks
    monkeypatch.setattr(pool, "_leave_for_claude", lambda post: kept.append(post.unified_text.split("Price: ")[1].split()[0]))

    async def fetch(query, **_):
        return sales(SET, (395, 3), (520, 8)), True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    for n, price in enumerate((330, 85)):
        asyncio.run(pool.process_lead(_lead(SET, price, n, "price-errors")))
    assert any("85" in price for price in kept)


def test_what_the_memory_takes_for_the_same_product():
    """It uses the price of the last time again, so eight words in ten alike is not enough."""
    same = lambda a, b: Name.of(a, "").is_same(Name.of(b, ""))  # noqa: E731
    for a, b in (("Sapphire PULSE AMD Radeon RX 9070 XT 16GB GDDR6 Graphics Card", "Sapphire Pulse AMD Radeon RX 9070 16GB GDDR6 Graphics Card"),
                 ("Magic The Gathering Final Fantasy X Commander Deck", "Magic The Gathering Final Fantasy VII Commander Deck"),
                 ("Samsung T7 Portable SSD 1TB USB 3.2 Gen 2 - Blue", "Samsung T7 Shield 1TB Portable SSD USB 3.2 Gen 2 Blue"),
                 ("Amazon Echo Dot (5th Gen) Smart Speaker with Alexa - Glacier White", "Amazon Echo Dot 5th Gen With Clock Glacier White Alexa Speaker"),
                 ("Shark FlexStyle 5-in-1 Air Styler & Hair Dryer HD440UK", "Shark FlexStyle 5-in-1 Air Styler & Hair Dryer HD440UK Certified Refurbished"),
                 ("Topps Match Attax Extra 2024/25 Booster Pack", "Topps Match Attax 2024/25 Booster Pack")):
        assert not same(a, b) and not same(b, a), (a, b)
    box = "2026 Topps Chrome Marvel Studios Value Box"
    for said in (" - Factory Sealed", " PRESALE", " - IN STOCK", " - UK Stock"):
        assert same(box, box + said) and same(box + said, box) and one(box + said, box), said
    assert one(f"{box} (Pre-Order, releases 18 December)", box)
    assert same("Pokemon TCG Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions Elite Trainer Box - In Stock")


@pytest.mark.parametrize("said", [" | Argos", " *LIVE*", " - Clearance", " - Sale", " - New Release", " - Back In Stock", " - instore C&C only", " | John Lewis", " (New Release)", " | Argos *LIVE*"])
def test_a_known_winner_is_known_whatever_the_shop_adds(said):
    for name in ("Topps Chrome UEFA Club Competitions 2025/26 Hobby Box", "Sony WH-1000XM6 Wireless Headphones Black", "Samsung T7 Portable SSD 1TB Blue", "Ninja CREAMi Deluxe Ice Cream Maker NC501UK",
                 "LEGO Icons Rivendell 10316"):
        for a, b in ((name, name + said), (name + said, name)):
            assert Name.of(a, "").is_same(Name.of(b, "")), (a, b)


def test_a_version_at_the_end_of_a_name_is_no_shop_talk():
    for a, b in (("Fleetwood Mac Rumours Vinyl LP", "Fleetwood Mac Rumours Vinyl LP - Live"), ("Nespresso Vertuo Coffee Machine White", "Nespresso Vertuo Coffee Machine White - Next"),
                 ("Dyson V15 Detect Cordless Vacuum", "Dyson V15s Detect Cordless Vacuum"), ("Topps Chrome Premier League 2025/26 Box", "Topps Chrome Premier League 2025/26 Box - Exclusive Jumbo")):
        assert not Name.of(a, "").is_same(Name.of(b, "")), (a, b)


def test_sales_that_set_the_price_also_count_for_the_speed():
    from app.services.holdings import value_from_sales

    title = "Ergobaby Embrace Baby Carrier Grey"
    found = sales(title, (70, 2), (72, 4), (71, 5, title + " Newborn Snuggle"), (73, 6, title + " Zorgo"))
    priced, sold = value_from_sales(title, found)
    assert priced.count == sold == len(agreeing(title, found))


# ---- a purchase and its deal ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bought,deal,same", [
    ("Ninja Foodi MAX Dual Zone Air Fryer 9.5L AF400UK", "Ninja Foodi Max Dual Zone Digital Air Fryer 9.5L AF400UK", True),
    ("Nintendo Switch 2 + Mario Kart World", "Nintendo Switch 2 Console + Mario Kart World Bundle", True),
    ("Sony PlayStation 5 Pro Console", "Sony PlayStation 5 Pro Console 2TB", True),
    ("PlayStation 5 Slim Digital Edition Console", "PlayStation 5 Digital Edition Slim 825GB", True),
    ("Rivendell 10316", "LEGO Icons The Lord of the Rings: Rivendell 10316", True),
    ("Pokemon TCG: Phantasmal Flames Elite Trainer Box", "Pokemon TCG Prismatic Evolutions Elite Trainer Box", False),
    ("Pokemon Elite Trainer Box", "Pokemon Phantasmal Flames Elite Trainer Box", False),
    ("Nintendo Switch 2", "Nintendo Switch 2 Console + Mario Kart World Bundle", False),
    ("PlayStation 5 Slim Digital Edition Console", "PlayStation 5 Slim Disc Edition 1TB", False),
    ("LEGO Star Wars Millennium Falcon Building Set", "LEGO Star Wars Millennium Falcon 75192", False),
    ("LEGO 75192 light kit", "LEGO Star Wars Millennium Falcon 75192", False),
    ("Sony WH-1000XM5 Wireless Headphones Black", "Sony WH-1000XM6 Wireless Headphones Black", False),
    ("Pokemon TCG: Prismatic Evolutions Booster Pack", "Pokemon TCG: Prismatic Evolutions Booster Bundle", False),
    ("Destined Rivals Booster Bundle", "Pokemon TCG Destined Rivals Booster Pack", False),
    ("Magic: The Gathering Spider-Man Bundle", "Magic: The Gathering Spider-Man Play Booster Box", False),
    ("Samsung 990 PRO 2TB NVMe SSD", "Samsung 990 PRO NVMe SSD 4TB", False),
    ("Seagate Expansion 2TB Portable Hard Drive", "Seagate Expansion 4TB Portable Hard Drive", False),
    ("Nintendo Switch 2 Pokemon Legends: Z-A", "Nintendo Switch 2 Pokemon Legends: Z-A Bundle", False),
    ("PS5 EA Sports FC 26", "PS5 Console EA Sports FC 26 Bundle", False),
    ("Apple Watch Series 11 GPS 42mm Jet Black Aluminium", "Apple Watch Series 11 GPS + Cellular 42mm Jet Black Aluminium", False),
    ("Apple iPad Air 11 M3 128GB Wi-Fi", "Apple iPad Air 11 M3 128GB Wi-Fi + Cellular", False),
    ("Samsung Galaxy Watch8 40mm Bluetooth Graphite", "Samsung Galaxy Watch8 40mm LTE Graphite", False),
    ("Amazon Echo Dot 5th Gen", "Amazon Echo Dot 5th Gen with Clock", False),
    ("Insta360 X5 Action Camera", "Insta360 X5 Action Camera Essentials Bundle", False),
    ("Ninja Woodfire Outdoor Grill OG701UK", "Ninja Woodfire Outdoor Grill & Cover Bundle OG701UK", False),
    ("Ninja Foodi Dual Zone Air Fryer AF300UK", "Ninja AF300UK Dual Zone Air Fryer Replacement Drawer & Crisper Plate", False),
    ("PlayStation 5 Slim Console", "PlayStation 5 Slim Digital Edition Console", False),
    ("Garmin Forerunner 265", "Garmin Forerunner 265S", False),
])
def test_what_was_bought_and_the_deal_it_belongs_to(bought, deal, same):
    assert is_of(bought, SimpleNamespace(title=deal, buy_url="", sku="N/A")) is same


def test_a_shorter_name_keeps_its_deal():
    deal = lambda title: SimpleNamespace(title=title, buy_url="", sku="N/A")  # noqa: E731
    assert still_of("Ninja Creami", deal("Ninja CREAMi NC300UK Ice Cream Maker")) and still_of("AirPods Pro 3", deal("Apple AirPods Pro 3 Wireless Earbuds with ANC, USB-C"))
    for name, other in (("Ninja Creami Tubs", "Ninja CREAMi NC300UK Ice Cream Maker"), ("Apple iPhone 17", "Apple iPhone 17 Pro 256GB"), ("Falcon", "LEGO Star Wars Millennium Falcon 75192"),
                        ("iPad 11 128GB", "Apple iPad Air 11 128GB M3"), ("Xbox Series S Console", "Xbox Series X Console"), ("Apple AirPods 4", "Apple AirPods 4 with Active Noise Cancellation"),
                        ("Dyson Supersonic Hair Dryer", "Dyson Supersonic Nural Hair Dryer"), ("Ninja Creami Ice Cream Maker", "Ninja Creami Deluxe Ice Cream Maker"),
                        ("Sony DualSense Wireless Controller", "Sony DualSense Edge Wireless Controller"), ("Sage Barista Express", "Sage Barista Express Impress")):
        assert not still_of(name, deal(other)), name


class Order:
    def __init__(self, *items):
        self.items, self.calls, self.fails, self.number = items, 0, {}, ""

    async def extract(self, email):
        self.calls += 1
        if self.fails.get(email.subject):
            raise self.fails[email.subject]
        return {"is_retail_purchase": True, "retailer": "Argos", "order_number": self.number or email.internet_message_id, "cashback_gbp": 0,
                "items": [{"title": t, "sku": s, "quantity": 1, "unit_price_gbp": p} for t, s, p in self.items]}


def _mail(n=1, subject="order", at=NOW):
    return InboundEmail(internet_message_id=f"<{n}>", subject=subject, sender="x@shop.example", body_text="order", received_at=at)


def test_a_lego_order_without_a_number_takes_nothing_from_a_set_of_the_same_name(app):
    _deal(app, title="LEGO Star Wars Millennium Falcon 75192", price=690.0, buy=549.0)
    with app.state.session_factory() as db:
        db.get(Deal, "d").sku = "75192"
        db.commit()
    asyncio.run(import_email(app.state.session_factory, 1, _mail(), Order(("LEGO Star Wars Millennium Falcon Building Set", "", 134.99), ("LEGO Millennium Falcon Set 75192", "", 549))))
    app.state.holdings_check.value_free()
    small, big = _rows(app)
    assert (small.deal_id, small.sku, small.value_gbp) == (None, "", None) and (big.deal_id, big.value_gbp) == ("d", 690.0)
    assert not stock._same_product(small, big)


# ---- e-mails that fail once ----------------------------------------------------------------------------------------------------
def _mailbox(app, mails):
    secrets = TokenCipher(app.state.settings.token_encryption_key, app.state.settings.session_secret)
    with app.state.session_factory() as db:
        account = OAuthMailAccount(user_id=1, email="me@example.com", encrypted_access_token=secrets.encrypt("a"), encrypted_refresh_token=secrets.encrypt("r"),
                                   expires_at=datetime.now(timezone.utc) + timedelta(hours=9))
        db.add(account)
        db.commit()
        number = account.id

    def graph(request):
        since = datetime.fromisoformat(re.search(r"ge (\S+)", request.url.params["$filter"]).group(1).replace("Z", "+00:00"))
        return httpx.Response(200, json={"value": [
            {"internetMessageId": f"<{i}>", "subject": subject, "receivedDateTime": f"{at:%Y-%m-%dT%H:%M:%SZ}", "from": {"emailAddress": {"name": "s", "address": "s@x"}},
             "body": {"contentType": "text", "content": "order"}} for i, (subject, at) in enumerate(mails) if at >= since]})

    async def sync(reader):
        async with httpx.AsyncClient(transport=httpx.MockTransport(graph)) as web:
            result = await sync_microsoft_account(app.state.session_factory, app.state.settings, number, reader, http_client=web)
        with app.state.session_factory() as db:
            return result, db.get(OAuthMailAccount, number).last_error

    return sync


def _due(app, **changes):
    """Move the waiting e-mails on in time, and give them back."""
    with app.state.session_factory() as db:
        rows = list(db.scalars(select(WaitingEmail).order_by(WaitingEmail.id)))
        for row in rows:
            for name, value in {"next_try_at": datetime.now(timezone.utc) - timedelta(seconds=1), **changes}.items():
                setattr(row, name, value)
        db.commit()
        return [(r.subject, r.tries) for r in rows]


def _mail_note(app):
    with app.state.session_factory() as db:
        return mail_queue.subjects(db, 1)


def test_an_email_that_could_not_be_read_is_kept_and_tried_again(app):
    now = datetime.now(timezone.utc)
    sync, reader = _mailbox(app, [("Smyths 5531", now - timedelta(days=3)), ("Argos 8812", now - timedelta(days=2))]), Order((OPTIMUS, "", 100))
    queue = mail_queue.MailQueue(app.state.session_factory, reader)
    reader.fails["Smyths 5531"] = RuntimeError("busy")
    result, note = asyncio.run(sync(reader))
    assert (result.failed, len(_rows(app)), reader.calls, note) == (1, 1, 2, "") and _mail_note(app)["waiting"] == ["Smyths 5531"]
    asyncio.run(sync(reader)), asyncio.run(queue.read_due())
    assert reader.calls == 2  # not paid for again within minutes, by either way in
    reader.fails.clear()
    assert _due(app) == [("Smyths 5531", 1)]
    asyncio.run(queue.read_due())
    first = next(r for r in _rows(app) if r.internet_message_id == "<0>")
    assert first.bought_at.date() == (now - timedelta(days=3)).date() and _mail_note(app) == {"waiting": [], "given_up": []} and _due(app) == []
    asyncio.run(sync(reader)), asyncio.run(queue.read_due())
    assert len(_rows(app)) == 2 and reader.calls == 3


def test_a_busy_mailbox_does_not_push_a_failed_order_out(app):
    now = datetime.now(timezone.utc)
    mails = [("Argos 8812", now - timedelta(minutes=30))]
    sync, reader = _mailbox(app, mails), Order((OPTIMUS, "", 100))
    reader.fails["Argos 8812"] = RuntimeError("busy")
    asyncio.run(sync(reader))
    mails[:] = []  # two hundred newer ones came in: it is not in the list any more
    asyncio.run(sync(reader))
    assert _mail_note(app)["waiting"] == ["Argos 8812"]
    reader.fails.clear()
    _due(app)
    asyncio.run(mail_queue.MailQueue(app.state.session_factory, reader).read_due())
    assert len(_rows(app)) == 1


def test_an_email_that_never_works_is_given_up_and_said_but_not_while_only_the_money_is_out(app, client):
    queue = mail_queue.MailQueue(app.state.session_factory, reader := Order((OPTIMUS, "", 100)))
    mail_queue.keep(app.state.session_factory, 1, _mail(subject="Smyths <b>5531</b>", at=datetime.now(timezone.utc)))
    reader.fails["Smyths <b>5531</b>"] = AIBudgetExceeded("all")
    for _ in range(9):
        _due(app)
        asyncio.run(queue.read_due())
    assert _due(app) == [("Smyths <b>5531</b>", 1)]
    page = client.get("/settings").text
    assert "Not read yet, the app keeps trying: Smyths &lt;b&gt;5531" in page and "by hand" not in page
    reader.fails["Smyths <b>5531</b>"] = ValueError("nonsense")
    for _ in range(5):
        _due(app)
        asyncio.run(queue.read_due())
    note = _mail_note(app)
    assert note["waiting"] == [] and [m["subject"] for m in note["given_up"]] == ["Smyths <b>5531</b>"]
    page, asked = client.get("/settings").text, reader.calls
    assert "Please log this order by hand" in page and "5531" in page
    asyncio.run(queue.read_due())
    with app.state.session_factory() as db:
        assert reader.calls == asked and db.scalar(select(WaitingEmail)).body == ""
    assert client.post("/settings/order-emails/done", data={"ids": str(note["given_up"][0]["id"])}, follow_redirects=False).status_code == 303
    assert _mail_note(app)["given_up"] == [] and "by hand:" not in client.get("/settings").text


def test_a_forwarded_order_survives_a_restart_and_keeps_its_date(app):
    """The sender was told it had arrived, so it is ours to keep: it used to wait in the app's memory only."""
    arrived = datetime.now(timezone.utc) - timedelta(days=2)

    class Envelope:
        original_content = b"From: x@shop.example\r\nSubject: order\r\nMessage-ID: <9>\r\n\r\nyour order"
        content, mail_from = b"", "x@shop.example"

    with app.state.session_factory() as db:
        Envelope.rcpt_tos = [f"{db.get(User, 1).forwarding_token}@{app.state.settings.forwarding_email_domain}"]
    reader = Order((OPTIMUS, "", 100))
    reader.fails["order"] = AIBudgetExceeded("all")
    queue = mail_queue.MailQueue(app.state.session_factory, reader)
    handler = ForwardedReceiptHandler(app.state.session_factory, app.state.settings, queue)

    async def deliver():
        said = await handler.handle_DATA(None, None, Envelope)
        await handler.drain()
        return said

    assert asyncio.run(deliver()).startswith("250") and not _rows(app) and _mail_note(app)["waiting"] == ["order"]
    assert asyncio.run(deliver()).startswith("250") and reader.calls == 1  # delivered twice, read once
    reader.fails.clear()
    _due(app, received_at=arrived)
    asyncio.run(mail_queue.MailQueue(app.state.session_factory, reader).read_due())  # another start of the app
    [line] = _rows(app)
    assert line.bought_at.date() == arrived.date() and reader.calls == 2


def test_the_sender_keeps_an_email_there_is_no_room_for(app, client, monkeypatch):
    monkeypatch.setattr(mail_queue, "MOST", 2)
    for n in (1, 2, 2):
        assert mail_queue.keep(app.state.session_factory, 1, _mail(n))
    assert mail_queue.keep(app.state.session_factory, 1, _mail(3)) is None
    with app.state.session_factory() as db:
        token = db.get(User, 1).forwarding_token
    sent = {"message_id": "<4>", "from": "x@shop.example", "subject": "order", "text": "order"}
    assert client.post(f"/api/inbound-email/{token}", json=sent, headers={"X-Webhook-Secret": "inbound-webhook-secret"}).status_code == 503


def test_a_relay_that_sends_the_same_email_over_and_over_costs_one_look(app, client):
    app.state.mail_queue.extractor = reader = Order((OPTIMUS, "", 100))
    reader.fails["order"] = RuntimeError("busy")
    with app.state.session_factory() as db:
        token = db.get(User, 1).forwarding_token
    sent = {"message_id": "<5>", "from": "x@shop.example", "subject": "order", "text": "order"}
    for _ in range(5):
        r = client.post(f"/api/inbound-email/{token}", json=sent, headers={"X-Webhook-Secret": "inbound-webhook-secret"})
        assert (r.status_code, r.json()) == (202, {"status": "waiting"})
    assert reader.calls == 1


# ---- the books ---------------------------------------------------------------------------------------------------------------
def _sold(app):
    return [(r.deal_id, r.is_sold) for r in _rows(app)]


def test_mark_sold_says_which_one_it_was_and_a_second_tap_sells_nothing(app, client):
    for deal_id in ("old", "new"):
        _deal(app, deal_id, title=OPTIMUS, price=189.0, buy=130.0)
    _line(app, OPTIMUS, 125, "old", days=23), _line(app, OPTIMUS, 130, "new", days=1)
    page = client.post("/deals/new/status", data={"status": "bought"}).text
    token = re.search(r'name="once" value="(\d+)"', page).group(1)
    first, second = (client.post("/deals/new/profit", data={"actual_sell_gbp": "180", "once": token}) for _ in range(2))
    assert first.status_code == second.status_code == 200 and first.text == second.text
    assert _sold(app) == [("old", True), ("new", False)]
    said = re.search(r"data-said[^>]*>([^<]+)<", first.text).group(1)
    assert "£180.00" in said and "£125.00" in said and "Profit £" in said and "You still hold 1." in said


def test_mark_sold_buys_nothing_when_the_product_is_in_stock_already(app, client):
    _deal(app, title=OPTIMUS, price=189.0, buy=130.0)
    _line(app, OPTIMUS, 119.99, qty=3)
    card = client.post("/deals/d/profit", data={"actual_sell_gbp": "180"})
    assert card.status_code == 200 and "You still hold 2." in card.text
    assert [(r.actual_buy_gbp, r.quantity_bought, r.is_sold, r.deal_id) for r in _rows(app)] == [(119.99, 2, False, None), (119.99, 1, True, None)]
    client.post("/deals/d/profit", data={"actual_sell_gbp": "180"})
    client.post("/deals/d/profit", data={"actual_sell_gbp": "180"})
    assert sum(r.quantity_bought for r in _rows(app)) == 3 and all(r.is_sold for r in _rows(app))
    client.post("/deals/d/profit", data={"actual_sell_gbp": "180"})  # nothing left: then it was bought from this deal
    assert [(r.actual_buy_gbp, r.is_sold) for r in _rows(app) if r.deal_id == "d"] == [(130.0, True)]


def test_a_corrected_total_leaves_the_earlier_tax_year_alone(app):
    _deal(app, title=OPTIMUS)
    with app.state.session_factory() as db:
        for i, (when, profit) in enumerate(((datetime(2026, 3, 1, tzinfo=timezone.utc), 40.0), (datetime(2026, 11, 1, tzinfo=timezone.utc), 45.0))):
            db.add(LedgerEntry(user_id=1, deal_id="d", title=OPTIMUS, quantity_bought=1, actual_buy_gbp=130, actual_sell_gbp=180, sold_at=when, realized_profit_gbp=profit,
                               sale_fees_gbp=0, sale_postage_gbp=50 - profit, sale_packaging_gbp=0, bought_at=when - timedelta(days=9 - i)))
        db.commit()
        rows = list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.id)))
        made = lambda: [r.realized_profit_gbp for r in rows]  # noqa: E731
        stock.correct_profit(rows, 88.0)
        assert made() == [40.0, 48.0] and stock.sale_costs(rows[1]) != stock.sale_costs(rows[0])
        stock.correct_profit(rows, 70.0)
        assert made() == [40.0, 30.0]
        stock.correct_profit(rows, 95.0)  # more than the newest sale's own costs: the rest is the one before it
        assert made() == [45.0, 50.0] and all(min(stock.sale_costs(r)) >= 0 for r in rows)


def test_made_counts_only_what_was_sold(app, client):
    _deal(app, title=OPTIMUS)
    line = _line(app, OPTIMUS, 130, "d")
    with app.state.session_factory() as db:
        db.get(LedgerEntry, line).realized_profit_gbp = 99.0  # from before sales needed a price
        db.commit()
    assert "£99.00" not in client.get("/").text


def test_a_cost_without_a_date_is_of_the_uk_day(app, client, monkeypatch):
    from app.routers import accounts

    monkeypatch.setattr(accounts, "day", lambda raw: datetime(2026, 4, 5, 23, 30, tzinfo=timezone.utc))  # 00:30 on 6 April here
    client.post("/ledger/costs", data={"category": "postage", "amount_gbp": "5"})
    with app.state.session_factory() as db:
        assert db.scalars(select(LedgerExpense.spent_on)).one() == date(2026, 4, 6)


def test_a_problem_after_the_save_is_not_the_forms_problem(app, client, monkeypatch):
    def broken(**_):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(app.state.holdings_check, "value_free", broken)
    assert client.post("/holdings", data={"title": "Thing one", "actual_buy_gbp": "5"}, follow_redirects=False).status_code == 303 and len(_rows(app)) == 1


# ---- forms that are remembered ---------------------------------------------------------------------------------------------------
def test_remembered_forms_hold_no_text_and_have_a_limit(app, client, monkeypatch):
    from fastapi import Response

    monkeypatch.setattr("app.services.sent_forms.MAX_BYTES", 5_000)
    monkeypatch.setattr("app.services.sent_forms.IN_ALL", 30)
    kept = SentForms()
    for user in range(20):
        for n in range(10):
            kept.keep((user, "/x", str(n)), fingerprint([("title", "x" * 100_000)]), Response("y" * 400, status_code=200))
    assert len(kept) <= 13 and kept._bytes <= 5_000 and kept.get((19, "/x", "9")).fields == fingerprint([("title", "x" * 100_000)])
    assert kept.get((0, "/x", "0")) is None and fingerprint([("a", "bc")]) != fingerprint([("ab", "c")])
    monkeypatch.setattr("app.services.sent_forms.KEPT_SECONDS", 0)
    assert kept.get((19, "/x", "9")) is None and len(kept) == 0 and kept._bytes == 0


def test_a_big_form_leaves_nothing_big_behind(app):
    bob = register_user(app, "bob@example.com")
    bob.post("/holdings", data={"title": "Thing", "actual_buy_gbp": "5", "once": "t", "junk": "z" * 300_000}, follow_redirects=False)
    [sent] = app.state.sent_forms._sent.values()
    assert len(sent.fields) == 32 and len(sent.body) < 1000


# ---- keys, mutes, the listing kit ---------------------------------------------------------------------------------------------
def test_keys_saved_under_an_empty_secret_are_found_again(app):
    from app.models import IntegrationSecret

    with app.state.session_factory() as db:
        db.add(IntegrationSecret(key="telegram_chat_id", value_encrypted=TokenCipher("", "").encrypt("12345")))
        db.commit()
    settings = app.state.settings.model_copy(update={"token_encryption_key": "", "session_secret": "c" * 40})
    assert reseal(app.state.session_factory, settings) == 1
    with app.state.session_factory() as db:
        assert TokenCipher("", "c" * 40).decrypt(db.get(IntegrationSecret, "telegram_chat_id").value_encrypted) == "12345"


def test_muting_again_after_the_first_one_ended_starts_a_new_mute(app):
    _deal(app, title=OPTIMUS)
    with app.state.session_factory() as db:
        deal = db.get(Deal, "d")
        for ago, start in ((50, 50), (45, 50), (0, 0)):  # again while it lasts: the same mute; after it ended: a new one
            mutes.mute(db, 1, deal, NOW - timedelta(days=ago))
            row = db.scalars(select(MutedProduct)).one()
            if ago == 50:
                row.created_at = NOW - timedelta(days=50)
            db.flush()
            assert abs(row.created_at.replace(tzinfo=timezone.utc) - (NOW - timedelta(days=start))) < timedelta(minutes=1), ago


@pytest.mark.parametrize("name,words", [
    ("Pokémon TCG: Mega Evolution—Phantasmal Flames Elite Trainer Box (9 Booster Packs, 1 Foil Promo Card & Premium Accessories)", "Phantasmal Flames Elite Trainer Box"),
    ("Pokémon TCG: Scarlet & Violet—Destined Rivals Elite Trainer Box (9 Booster Packs, 1 Full Art Foil Promo Card & Premium Accessories)", "Destined Rivals Elite Trainer Box"),
    ("Pokémon TCG: Scarlet & Violet—White Flare Elite Trainer Box (9 Booster Packs, 1 Full Art Foil Promo Card & Premium Accessories)", "White Flare Elite Trainer Box"),
    ("Pokemon TCG Scarlet & Violet Black Bolt SV11B Japanese Booster Box (20 Booster Packs)", "Black Bolt SV11B Japanese Booster Box"),
    ("LEGO Speed Champions Lamborghini Lambo V12 Vision GT Race Car Toy for 9 Plus Year Old Boys & Girls, Collectible Model Set with Driver Minifigure 76923", "Vision GT Race Car"),
    ("LEGO DUPLO Town Big Interactive Train Set With App Control 10428 Toddler Toy for 2+ Year Olds", "App Control 10428 New Sealed"),
    ("LEGO City Police Station with Van, Garbage Truck & Helicopter Toy 60316, Gifts for 6 Plus Year Old Kids, Boys & Girls with 5 Minifigures and Dog Toy", "Helicopter 60316 New Sealed"),
    ("Dyson Corrale Hair Straightener Bright Nickel/Rich Copper with 2 Year Guarantee", "Rich Copper Brand New"),
    ("Hot Wheels City Ultimate Garage Playset, Toy for Kids 3 Years Old & Up", "Ultimate Garage Playset Brand New"),
    ("Fisher-Price Little People Farm Playset, Toddler Toy for Kids 1 to 5 Years Old", "Little People Farm Playset Brand New"),
    ("Hot Wheels Monster Trucks Arena Smashers Playset, Gift for Kids 4 to 8 Years Old", "Arena Smashers Playset Brand New"),
    ("Monster High Skulltimate Secrets Doll, Gifts for Girls and Boys 4 Years Old and Up", "Skulltimate Secrets Doll Brand New"),
    ("LEGO DUPLO My First Animal Train Toy for Toddlers 1.5+ Years Old 10955", "My First Animal Train 10955"),
])
def test_a_long_name_keeps_what_buyers_search_for(name, words):
    title, _ = fit_title(name, ending(name), "", number_of(name, "", ""))
    assert words in title.replace("—", " ") and len(title) <= 80 and not re.search(r"\b(?:olds?|boys|girls|year)\b", title, re.IGNORECASE), title


@pytest.mark.parametrize("name,words", [
    ("Panini Premier League 2025/26 Official Sticker Collection Full Sealed Box (50 Packets)", ("50 Packets",)),
    ("Panini Premier League 2025/26 Official Sticker Collection Full Sealed Box (100 Packets)", ("100 Packets",)),
    ("Magic: The Gathering Final Fantasy Play Booster Box (30 Packs, Japanese Version)", ("30 Packs", "Japanese")),
    ("TP-Link Deco X55 AX3000 Whole Home Mesh Wi-Fi 6 System, Up to 6,500 sq ft Coverage, Dual Band (3 Pack)", ("Deco X55", "3 Pack")),
    ("DeWalt DCF887N 18V XR Brushless Compact Impact Driver 3-Speed 205Nm with LED Light (Batteries and Charger Not Included)", ("DCF887N", "No Batteries")),
    ("LEGO Minifigures Series 27 71051 Collectible Figures for Kids 5+ (Box of 36 Minifigures)", ("71051", "Box of 36")),
    ("Glenfiddich 18 Year Old Single Malt Scotch Whisky 70cl", ("18 Year Old",)),
    ("Lagavulin 16 Year Old Islay Single Malt Scotch Whisky 70cl", ("16 Year Old",)),
    ("Macallan 12 Year Old Double Cask Highland Single Malt Scotch Whisky 70cl Gift Boxed", ("12 Year Old",)),
    ("Taylor's 20 Year Old Tawny Port 75cl", ("20 Year Old",)),
])
def test_a_title_keeps_what_a_buyer_would_send_it_back_over(name, words):
    title, _ = fit_title(name, ending(name), "", number_of(name, "", ""))
    assert all(w in title for w in words) and len(title) <= 80, title


def test_what_it_fits_is_not_who_made_it():
    for name in ("Air Fryer Silicone Trivet Compatible for Ninja Crispi", "Silicone Case for Apple AirPods Pro 3", "Filter Set Compatible with Dyson V11", "Elden Ring PS5"):
        assert brand_from_name(name) == [], name
    assert brand_from_name("Ninja Crispi Glass Container") == ["Ninja"] and brand_from_name("Ring Outdoor Camera Battery") == ["Ring"]
    assert brand_from_name("Apple Silicone Case for iPhone 17 Pro") == ["Apple"]


def test_a_hifi_is_not_a_sealed_disc():
    for name in ("Panasonic SC-DM202 Micro Hi-Fi System with CD DAB Radio Bluetooth", "Sony ZS-PS50 CD Boombox", "Roberts Radio CD Player Boombox"):
        assert not sold_sealed(name), name
    for name in ("Radiohead OK Computer Vinyl LP", "System of a Down Toxicity Vinyl LP", "Taylor Swift Midnights CD"):
        assert sold_sealed(name), name


def test_only_an_answer_to_a_form_is_marked_as_one(app, client):
    """Loading such a page again would send its form again, so app.js opens Settings afresh instead."""
    assert "data-answer" not in client.get("/settings").text.split("<head>")[0]
    answer = client.post("/settings/password", data={"current_password": "wrong", "new_password": "a good long one", "confirm_password": "a good long one"})
    assert "data-answer" in answer.text.split("<head>")[0]
    assert TestClient(app).get("/login").status_code == 200 and login(TestClient(app)) is not None
