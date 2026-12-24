"""What a second look at the last review's fixes found (24 Dec): faults they had brought in, and what they had left half done."""

import asyncio
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import Deal, LedgerEntry, LedgerExpense, MutedProduct, OAuthMailAccount
from app.security import TokenCipher
from app.services import mutes, order_importer, stock
from app.services.ai_budget import AIBudgetExceeded
from app.services.inbound_mail import ForwardedReceiptHandler
from app.services.integrations import reseal
from app.services.listing import ending, fit_title, number_of, sold_sealed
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


def test_a_computer_with_the_card_in_it_is_not_the_card():
    card = "NVIDIA GeForce RTX 5080 16GB Graphics Card"
    assert not one(card, "Gaming PC NVIDIA GeForce RTX 5080 16GB 32GB DDR5 2TB NVMe SSD") and not one(card, 'MSI 18" Gaming Laptop NVIDIA GeForce RTX 5080 16GB 32GB RAM')
    assert one("PNY GeForce RTX 5070 12GB", "PNY GeForce RTX 5070 12GB GDDR7 PCIe 5.0 PC Graphics Card")
    assert one("ASUS ROG Strix G16 Laptop RTX 5070 32GB 1TB", "ASUS ROG Strix G16 Gaming Laptop RTX 5070 32GB 1TB SSD")


def test_near_names_that_cost_more():
    assert not one("Apple iPad 11-inch 128GB Blue", "Apple iPad Air 11-inch M3 128GB Blue") and not one("Apple MacBook 13 256GB", "Apple MacBook Air 13 M4 256GB")
    assert one("Apple iPad Air 11-inch M3 128GB", "Apple iPad 11-inch M3 Air 128GB") and one("Ninja Air Fryer AF100UK", "Ninja AF100UK Air Fryer 3.8L")
    assert not one("Philips OneBlade replacement heads QP220", "Philips OneBlade QP220 shaver") and one("Philips OneBlade QP6551 with 2 replacement blades", "Philips OneBlade QP6551")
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


def test_the_second_hand_check_stays_quick():
    import time

    for text in ("\n" * 8000, "(\n" * 4000, "title:" + " " * 8000, "title: a" + " -" * 4000, "sold by " * 1000):
        start = time.perf_counter()
        is_second_hand(text)
        assert time.perf_counter() - start < 0.5, text[:9]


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
])
def test_what_was_bought_and_the_deal_it_belongs_to(bought, deal, same):
    assert is_of(bought, SimpleNamespace(title=deal, buy_url="", sku="N/A")) is same


def test_a_shorter_name_keeps_its_deal():
    deal = lambda title: SimpleNamespace(title=title, buy_url="", sku="N/A")  # noqa: E731
    assert still_of("Ninja Creami", deal("Ninja CREAMi NC300UK Ice Cream Maker")) and still_of("AirPods Pro 3", deal("Apple AirPods Pro 3 Wireless Earbuds with ANC, USB-C"))
    for name, other in (("Ninja Creami Tubs", "Ninja CREAMi NC300UK Ice Cream Maker"), ("Apple iPhone 17", "Apple iPhone 17 Pro 256GB"), ("Falcon", "LEGO Star Wars Millennium Falcon 75192"),
                        ("iPad 11 128GB", "Apple iPad Air 11 128GB M3")):
        assert not still_of(name, deal(other)), name


class Order:
    def __init__(self, *items):
        self.items, self.calls, self.fails = items, 0, {}

    async def extract(self, email):
        self.calls += 1
        if self.fails.get(email.subject):
            raise self.fails[email.subject]
        return {"is_retail_purchase": True, "retailer": "Argos", "order_number": "1", "cashback_gbp": 0,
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


def test_an_email_that_could_not_be_read_is_asked_for_again(app, monkeypatch):
    monkeypatch.setattr(order_importer, "_failed", {})
    now = datetime.now(timezone.utc)
    sync, reader = _mailbox(app, [("Smyths 5531", now - timedelta(days=3)), ("Argos 8812", now - timedelta(days=2))]), Order((OPTIMUS, "", 100))
    reader.fails["Smyths 5531"] = RuntimeError("busy")
    result, note = asyncio.run(sync(reader))
    assert (result.failed, len(_rows(app)), reader.calls) == (1, 1, 2) and "Smyths 5531" in note and "log it by hand" in note
    result, note = asyncio.run(sync(reader))
    assert reader.calls == 2 and "Smyths 5531" in note  # not paid for again within minutes, and still said
    key = (1, "<0>")
    order_importer._failed[key] = (*order_importer._failed[key][:2], now)
    reader.fails.clear()
    result, note = asyncio.run(sync(reader))
    assert len(_rows(app)) == 2 and note == "" and not order_importer._failed
    asyncio.run(sync(reader))
    assert len(_rows(app)) == 2 and reader.calls == 3


def test_an_email_that_never_works_is_given_up_after_three_days_but_not_when_only_the_money_is_out(app, monkeypatch):
    monkeypatch.setattr(order_importer, "_failed", {})
    now = datetime.now(timezone.utc)
    sync, reader = _mailbox(app, [("Smyths 5531", now - timedelta(days=5))]), Order((OPTIMUS, "", 100))
    reader.fails["Smyths 5531"] = AIBudgetExceeded("all")
    for _ in range(3):
        result, note = asyncio.run(sync(reader))
        assert note and not order_importer._failed
    reader.fails["Smyths 5531"] = ValueError("nonsense")
    asyncio.run(sync(reader))
    order_importer._failed[(1, "<0>")] = (now - timedelta(days=4), 6, now)
    result, note = asyncio.run(sync(reader))
    assert note == "" and result.failed == 0
    asked = reader.calls
    asyncio.run(sync(reader))
    assert reader.calls == asked


def test_a_forwarded_email_is_tried_again_and_the_relay_is_told(app, monkeypatch):
    waits = []
    handler = ForwardedReceiptHandler(app.state.session_factory, app.state.settings, reader := Order((OPTIMUS, "", 100)))
    reader.fails["order"] = RuntimeError("busy")

    async def go():
        monkeypatch.setattr(asyncio.get_running_loop(), "call_later", lambda after, step: waits.append((after, step)))
        await handler._process(1, "x@shop.example", "order", "text", "<9>")
        assert len(waits) == 1 and not _rows(app)
        reader.fails.clear()
        waits.pop()[1]()
        await handler.drain()

    asyncio.run(go())
    assert len(_rows(app)) == 1 and handler._waiting == 0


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
])
def test_a_long_name_keeps_what_buyers_search_for(name, words):
    title, _ = fit_title(name, ending(name), "", number_of(name, "", ""))
    assert words in title.replace("—", " ") and len(title) <= 80 and not re.search(r"\b(?:olds?|boys|girls|year)\b", title, re.IGNORECASE), title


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
