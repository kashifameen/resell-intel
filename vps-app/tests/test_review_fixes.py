"""What the last review of the v2 branch found in prices, searches, books and sign-in (24 Dec), so that it stays put right."""

import asyncio
import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import security
from app.config import Settings
from app.main import create_app
from app.models import Deal, IntegrationSecret, LedgerEntry, LedgerExpense, OAuthMailAccount, SoldComp, UserDealState
from app.protect import Pace
from app.schemas import SoldCompItem
from app.security import TokenCipher
from app.services import mail_queue, stock
from app.services.accounts import statement, tax_year_period
from app.services.channel_picker import ChannelPicker
from app.services.market_check import MarketCheck
from app.services.order_importer import InboundEmail, import_email
from app.services.normalizer import is_second_hand
from app.services.payouts import EBAY_PRIVATE
from app.services.price_basis import ASK_ESTIMATE
from app.services.same_item import agreeing, is_same_item, names_product
from app.services.search_guard import DEAD_END
from app.services.tax import uk_day
from app.services.valuation import HIGH, value_sales
from tests.conftest import login
from tests.test_ask_estimate import BOX, fast, lead, runtime, shops, sold  # noqa: F401
from tests.test_holdings import ETB, _entry, _hold, _sales, held  # noqa: F401
from tests.test_mail import FakeExtractor, mail_app  # noqa: F401
from tests.test_search_guard import guard  # noqa: F401

NOW = datetime.now(timezone.utc)
BUNDLE = "Pokemon TCG Prismatic Evolutions Booster Bundle"
OPTIMUS = "LEGO Icons Optimus Prime 10302"


def sales(title, *rows):
    """(price, days ago) or (price, days ago, another title)."""
    return [SoldCompItem(marketplace="eBay UK", title=r[2] if len(r) > 2 else title + " New", price_gbp=r[0], condition="Brand New",
                         sold_date=f"{NOW - timedelta(days=r[1]):%d %b %Y}", url=f"https://www.ebay.co.uk/itm/{7000 + i}") for i, r in enumerate(rows)]


def value(title, *rows):
    return value_sales(title, agreeing(title, sales(title, *rows)))


# ---- prices ------------------------------------------------------------------------------------------------------------------
def test_after_a_crash_the_new_price_counts_and_nobody_is_sure():
    old = [(95 + i % 4, 20 + 2 * i) for i in range(12)]
    for recent in ([(48, 1), (50, 2), (47, 3), (49, 5)], [(48, 1), (50, 2)]):
        found = value(BUNDLE, *recent, *old)
        assert found.price < 60 and found.confidence != HIGH, recent


def test_one_dear_sale_does_not_set_the_price():
    for rows in ([(160, 3), (105, 45), (102, 50), (99, 70)], [(160, 1), (104, 33), (103, 41), (102, 50), (99, 70)]):
        assert value(OPTIMUS, *rows).price < 115, rows


@pytest.mark.parametrize("title,said", [
    ("Bose QuietComfort Ultra Headphones Black", ("Bose QuietComfort Ultra Headphones Spatial Audio Black", "Bose QuietComfort Ultra Wireless Headphones with Immersive Audio Black",
                                                  "Bose QuietComfort Ultra Headphones World-Class Noise Cancelling Black")),
    ("Logitech G PRO X Superlight 2 Mouse Black", ("Logitech G PRO X Superlight 2 LIGHTSPEED Mouse Black", "Logitech G PRO X Superlight 2 Mouse HERO 2 Sensor Black",
                                                   "Logitech G Pro X Superlight 2 Lightweight Esports Mouse Black")),
    ("Apple iPhone 17 256GB Black", ("Apple iPhone 17 256GB Black eSIM", "Apple iPhone 17 256GB Black Dual SIM eSIM Unlocked", "Apple iPhone 17 256GB Black New")),
])
def test_praise_in_a_title_does_not_make_it_another_product(title, said):
    assert len(agreeing(title, sales(title, *[(100 + 2 * i, 3 + i, words) for i, words in enumerate(said)]))) == len(said)


def test_another_model_stays_another_model():
    others = ("Samsung T7 Shield 1TB Portable SSD", "Samsung T7 Shield 1TB SSD Rugged", "Samsung T7 Shield 1TB Black")
    assert not agreeing("Samsung T7 1TB Portable SSD", sales("", *[(100 + i, 3 + i, words) for i, words in enumerate(others)]))


@pytest.mark.parametrize("title", ["Zotac RTX 5080 16GB", "NVIDIA GeForce RTX 5090 Founders Edition", "Sony WH-1000XM5", "PNY GeForce RTX 5080 16GB Graphics Card"])
def test_a_short_name_with_a_model_number_is_enough(title):
    assert names_product(title) and is_same_item(title, sales(title, (100, 1))[0])


def test_graphics_cards_match_in_any_order_but_not_across_versions():
    one = lambda a, b: is_same_item(a, sales("", (100, 1, b))[0])  # noqa: E731
    assert one("MSI GeForce RTX 5070 Ventus 3X OC 12GB", "MSI GeForce RTX 5070 12GB Ventus 3X OC Graphics Card")
    assert not one("PNY RTX 5070 Ti 16GB", "PNY GeForce RTX 5070 16GB") and not one("PNY RTX 5070 12GB", "PNY RTX 5070 Ti 12GB")


def test_a_final_fantasy_magic_deck_goes_by_its_own_name():
    deck = "Magic The Gathering Final Fantasy Commander Deck Limit Break"
    one = lambda b: is_same_item(deck, sales("", (100, 1, b))[0])  # noqa: E731
    assert one("MTG Final Fantasy Commander Deck Limit Break (FFVII)") and one("Magic Final Fantasy VII Limit Break Commander Deck")
    assert not one("MTG Final Fantasy X Commander Deck Counter Blitz (FFX)")


def test_shop_prices_far_above_the_post_are_not_believed(app, shops):  # noqa: F811
    asks = shops(BOX, 230.0, 240.0)
    assert asks.price(lead(BOX, 130.0), runtime(app)).research.price_basis == ASK_ESTIMATE
    assert asks.price(lead(BOX, 45.0), runtime(app)) is None  # five times the price: a pack on the page of a box
    assert asks.stats["too_good_to_be_true"] == 1


def test_renewed_and_reconditioned_goods_are_second_hand():
    for text in ("Ninja Air Fryer AF100UK (Renewed)", "Dyson V8 Vacuum - Renewed", "Title: Bose QC45 Renewed\nPrice: £120", "Reconditioned Dyson Airwrap",
                 "Apple Certified Renewed iPad", "Sold by Amazon Warehouse", "Sony WH-1000XM5 [Like New]", "Condition: Like New", "Nintendo Switch 2 (Used - Very Good)"):
        assert is_second_hand(text), text
    for text in ("Renewed interest in LEGO Icons 10302", "Keeps your trainers like new", "Free customer returns within 30 days", "Warehouse clearance: Ninja AF100UK",
                 "Renew your membership", "Very good price for a new Switch 2", "Topps Chrome 2026 Hobby Box - new release"):
        assert not is_second_hand(text), text


# ---- searches ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("found,first,second,estimated", [
    (sold(118), 140.0, 115.0, False),  # its only sale was a loss
    (sold(60, 75, 90, 105, 120, 135, 150, 165, 180, 60), 110.0, 100.0, False),  # sales all over the place
    ([], 215.0, 130.0, True),  # nobody sold one: then the shops may say
])
def test_what_ebay_showed_to_lose_money_is_never_priced_from_shops(app, monkeypatch, guard, shops, found, first, second, estimated):  # noqa: F811
    """The second post of a dead end: no search, and an estimate only where eBay really had too little to say."""
    shops(BOX, 230.0, 240.0)
    lane = fast(app, monkeypatch, found)
    lane.guard = guard
    one, two = lead(BOX, first), lead(BOX, second)
    assert asyncio.run(lane.price(one, runtime(app))) is None
    asked = len(fast.queries)
    assert asyncio.run(lane.price(two, runtime(app))) is None and len(fast.queries) == asked and two.not_priced == DEAD_END
    assert two.too_few_sales is estimated and two.few_sales == []


def test_the_one_sale_seen_before_still_caps_the_estimate(app, monkeypatch, guard, shops):  # noqa: F811
    asks = shops(BOX, 230.0, 240.0)
    lane = fast(app, monkeypatch, sold(180))
    lane.guard = guard
    asyncio.run(lane.price(lead(BOX, 120.0), runtime(app)))
    again = lead(BOX, 110.0)
    asyncio.run(lane.price(again, runtime(app)))
    assert [s.price_gbp for s in again.few_sales] == [180.0]
    result = asks.price(again, runtime(app))
    assert result.research.avg_sold_price_gbp <= 180.0 and "no clean" not in result.research.price_basis_note


def test_shop_price_guesses_prove_no_channel_and_get_no_paid_last_look(app, client):
    with app.state.session_factory() as db:
        for i in range(3):
            db.add(Deal(id=f"g{i}", title=f"{BOX} {i}", retailer="Argos", buy_url=f"https://x.example/{i}", buy_price_gbp=130.0, avg_sold_price_gbp=230.0,
                        fee_amount_gbp=0, net_profit_gbp=75.0, net_roi_pct=57.0, qualified=True, channel_name="50-70-discount", channel_id="9",
                        guild_name="G", price_basis=ASK_ESTIMATE))
        db.commit()
        picker = ChannelPicker(app.state.session_factory)
        assert picker.stats("50-70-discount") == (0, 0) and not picker.is_proven("50-70-discount")
        guess = db.get(Deal, "g0")
        look = MarketCheck(SimpleNamespace(paid_plan=True, left_today=lambda: 50), app.state.settings, app.state.session_factory)
        sure = db.get(Deal, "g1")
        sure.price_basis = "verified"
        assert look._due(sure) and not look._due(guess)
        for d in db.scalars(select(Deal)):
            d.price_basis = "verified"
        db.commit()
        picker.refresh()
        assert picker.is_proven("50-70-discount")


def test_a_product_without_an_answer_lets_the_others_go_first(held):  # noqa: F811
    first, second = _hold(held, title=ETB), _hold(held, title=OPTIMUS)
    price = held.comps.sold_comps
    stuck = []

    async def sold_comps(query):
        if not stuck or query == stuck[0]:  # whichever goes first never gets an answer
            stuck[:] = [query]
            held.comps.asked.append(query)
            return None
        held.comps.sales[query] = _sales(OPTIMUS, 180, 181, 182, 183) + _sales(ETB, 90, 91, 92, 93)
        return await price(query)

    held.comps.sold_comps = sold_comps
    asyncio.run(held.check.tick())
    held.clock.now += timedelta(days=1)
    asyncio.run(held.check.tick())
    assert len(set(held.comps.asked)) == 2 and sum(bool(_entry(held, i).value_gbp) for i in (first, second)) == 1


# ---- the books ---------------------------------------------------------------------------------------------------------------
def _deal(app, deal_id="d", title=ETB, price=95.0, buy=50.0, comps=9):
    with app.state.session_factory() as db:
        db.add(Deal(id=deal_id, title=title, retailer="Argos", buy_url=f"https://x.example/{deal_id}", buy_price_gbp=buy, avg_sold_price_gbp=price, value_market_gbp=price,
                    fee_amount_gbp=0, shipping_gbp=4.5, net_profit_gbp=price - buy - 4.5, net_roi_pct=50, qualified=True, best_exit_platform=EBAY_PRIVATE,
                    price_basis="verified", price_confidence="high", comps_used=comps,
                    comps=[SoldComp(marketplace="eBay UK", title=title, price_gbp=price, condition="Brand New", sold_date=f"{NOW - timedelta(days=i + 1):%d %b %Y}",
                                    url=f"https://www.ebay.co.uk/itm/{i}") for i in range(comps)]))
        db.commit()


def _rows(app):
    with app.state.session_factory() as db:
        return list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.id)))


def _line(app, title, buy, deal_id=None, qty=1, days=5):
    with app.state.session_factory() as db:
        e = LedgerEntry(user_id=1, title=title, deal_id=deal_id, quantity_bought=qty, actual_buy_gbp=buy, bought_at=NOW - timedelta(days=days))
        db.add(e)
        db.commit()
        return e.id


def test_a_sale_never_takes_another_product_of_the_same_deal(app, client):
    _deal(app)
    box, bundle = _line(app, ETB, 50, "d", days=9), _line(app, BUNDLE, 27, "d")
    assert client.post(f"/ledger/{bundle}/sold", data={"actual_sell_gbp": "40"}, follow_redirects=False).status_code == 303
    assert {r.id: r.is_sold for r in _rows(app)} == {box: False, bundle: True}


def test_two_purchases_of_one_product_are_still_sold_oldest_first(app, client):
    _deal(app)
    old, new = _line(app, ETB, 50, "d", days=9), _line(app, "Pokemon Prismatic Evolutions ETB Elite Trainer Box", 60)
    client.post(f"/ledger/{new}/sold", data={"actual_sell_gbp": "90"})
    assert {r.id: r.is_sold for r in _rows(app)} == {old: True, new: False}


def test_a_holding_takes_no_price_from_a_deal_of_something_else(app, client):
    _deal(app)
    bundle, box = _line(app, BUNDLE, 27, "d"), _line(app, ETB, 50, "d")
    app.state.holdings_check.value_free()
    prices = {r.id: r.value_gbp for r in _rows(app)}
    assert prices[bundle] is None and prices[box] == 95.0
    client.post(f"/holdings/{box}", data={"title": "LEGO Technic Bugatti Bolide 42151", "quantity_bought": "1", "actual_buy_gbp": "50"})
    assert {r.id: r.value_gbp for r in _rows(app)}[box] is None


def test_the_target_filled_in_from_todays_price_is_no_news(app, client, monkeypatch):
    _deal(app, title=OPTIMUS, price=189.0, buy=130.0)
    assert 'value="189.00"' in client.get("/log/d").text
    assert client.post("/deals/d/bought", data={"actual_buy_gbp": "130", "target_sell_gbp": "189.00"}).status_code == 200
    row = _rows(app)[0]
    assert row.value_gbp == 189.0 and row.target_hit_at is not None  # met on the first look: only a later crossing is an alert


def test_the_made_box_shares_a_total_and_an_unchanged_one_changes_nothing(app, client):
    _deal(app, title=OPTIMUS, price=189.0, buy=130.0)
    client.post("/deals/d/bought", data={"actual_buy_gbp": "130", "quantity": "5", "quantity_bought": "5"})
    entry = _rows(app)[0]
    with app.state.session_factory() as db:
        db.get(LedgerEntry, entry.id).quantity_bought = 5
        db.commit()
    for units, price in ((2, 189), (3, 180)):
        assert client.post(f"/ledger/{entry.id}/sold", data={"actual_sell_gbp": str(price), "quantity_sold": str(units)}, follow_redirects=False).status_code == 303
    figures = lambda: [(r.realized_profit_gbp, stock.sale_costs(r)) for r in _rows(app)]  # noqa: E731
    before = figures()
    total = round(sum(p for p, _ in before), 2)
    card = client.post("/deals/d/profit", data={"realized_profit_gbp": f"{total:.2f}"})
    assert card.status_code == 200 and figures() == before and "Made £" in card.text
    client.post("/deals/d/profit", data={"realized_profit_gbp": f"{total + 50:.2f}"})
    assert round(sum(p for p, _ in figures()), 2) == round(total + 50, 2) and len({p for p, _ in figures()}) == len(before)


def test_a_profit_needs_a_sale(app, client):
    _deal(app)
    refused = client.post("/deals/d/profit", data={"realized_profit_gbp": "50"})
    assert refused.status_code == 400 and "price it sold for" in refused.text and not _rows(app)
    _line(app, ETB, 50, "d")
    assert client.post("/deals/d/profit", data={"realized_profit_gbp": "50"}).status_code == 400
    assert not _rows(app)[0].is_sold and _rows(app)[0].realized_profit_gbp is None
    card = client.post("/deals/d/profit", data={"actual_sell_gbp": "90"}).text
    assert _rows(app)[0].is_sold and 'name="realized_profit_gbp"' in card


class TwoItems(FakeExtractor):
    async def extract(self, email):
        self.calls += 1
        if "broken" in email.subject:
            return {"is_retail_purchase": True, "retailer": "Smyths", "items": [{"title": "Kettle", "quantity": float("inf")}], "order_number": "1"}
        items = [{"title": ETB, "quantity": 1, "unit_price_gbp": 50}, {"title": ETB, "quantity": 1, "unit_price_gbp": 51}, {"title": BUNDLE, "quantity": 1, "unit_price_gbp": 27}]
        return {"is_retail_purchase": True, "retailer": "Smyths", "order_number": email.subject, "cashback_gbp": 0, "items": items if "two" in email.subject else items[2:]}


def test_an_order_with_two_items_of_one_deal_is_imported(app, client):
    _deal(app)
    mail = InboundEmail(internet_message_id="<1>", subject="two", sender="Smyths <x@smyths.example>", body_text="order", received_at=NOW)
    result = asyncio.run(import_email(app.state.session_factory, 1, mail, TwoItems()))
    assert result.ledger_rows == 3 and [r.deal_id for r in _rows(app)] == ["d", "d", None]  # a bundle is not that deal
    with app.state.session_factory() as db:
        assert db.scalars(select(UserDealState.status)).all() == ["bought"]


def test_one_unreadable_email_does_not_stop_the_mailbox(mail_app):  # noqa: F811
    app, mock, _ = mail_app
    from tests.test_mail import _follow_ms

    web = login(TestClient(app))
    _follow_ms(web, "/mail/microsoft/connect")
    app.state.order_extractor = reader = TwoItems()
    body = {"from": {"emailAddress": {"name": "S", "address": "x@smyths.example"}}, "body": {"contentType": "text", "content": "order"}, "receivedDateTime": "2026-12-12T10:00:00Z"}
    mock.messages = [{"internetMessageId": "<1>", "subject": "broken", **body}, {"internetMessageId": "<2>", "subject": "one", **body}]
    from app.services.order_importer import sync_microsoft_account

    with app.state.session_factory() as db:
        account = db.scalars(select(OAuthMailAccount.id)).one()
    asyncio.run(sync_microsoft_account(app.state.session_factory, app.state.settings, account, reader, http_client=app.state.oauth_http_client))
    with app.state.session_factory() as db:
        row = db.get(OAuthMailAccount, account)
        assert row.last_synced_at is not None and not row.last_error
        assert mail_queue.subjects(db, 1) == {"waiting": ["broken"], "given_up": []}  # tried again later, and named in Settings
    assert [r.title for r in _rows(app)] == [BUNDLE]


def test_the_day_is_the_uk_day():
    late = datetime(2026, 4, 5, 23, 30, tzinfo=timezone.utc)  # 00:30 on 6 April here
    assert uk_day(late).isoformat() == "2026-04-06" and uk_day(datetime(2026, 7, 1)).isoformat() == "2026-07-01"
    bought = [LedgerEntry(user_id=1, title=ETB, quantity_bought=1, actual_buy_gbp=500.0, bought_at=late, cashback_earned_gbp=0.0)]
    assert statement(bought, [], tax_year_period(2026)).purchases == 500.0 and statement(bought, [], tax_year_period(2025)).purchases == 0


# ---- sign-in and keys --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("old_secret", ["dev-session-secret-change-me", "replace_with_generated_session_secret"])
def test_saved_keys_survive_the_change_to_a_real_secret(tmp_path, old_secret):
    """The old app could run on the public example. The keys saved then must open under whatever secret comes next."""
    env = dict(database_url=f"sqlite:///{tmp_path}/d.db", version_file_path=str(tmp_path / "v.txt"), token_encryption_key="", _env_file=None)
    first = create_app(custom_settings=Settings(session_secret="a" * 40, **env))
    old = TokenCipher("", old_secret)
    with first.state.session_factory() as db:
        db.add(IntegrationSecret(key="telegram_chat_id", value_encrypted=old.encrypt("12345")))
        db.commit()
    made = create_app(custom_settings=Settings(session_secret=old_secret, **env)).state.settings
    assert made.telegram_chat_id == "12345" and made.session_secret not in ("", old_secret)
    after = create_app(custom_settings=Settings(session_secret="b" * 40, **env))  # and then the owner sets one
    assert after.state.settings.telegram_chat_id == "12345"
    with after.state.session_factory() as db:
        sealed = db.get(IntegrationSecret, "telegram_chat_id").value_encrypted
    assert not old.decrypt(sealed) and TokenCipher("", "b" * 40).decrypt(sealed) == "12345"


def test_no_scans_means_none(test_settings):
    assert Pace(0, 60).wait("a") > 0 and Pace(-1, 60).wait("a") > 0 and Pace(1, 60).wait("a") == 0
    app = create_app(custom_settings=test_settings.model_copy(update={"scans_per_day_admin": 0}))
    photo = {"image": ("a.jpg", io.BytesIO(b"\xff\xd8\xff"), "image/jpeg")}
    assert login(TestClient(app)).post("/api/scan", files=photo, headers={"Accept": "application/json"}).status_code == 429


def test_a_wrong_password_takes_as_long_for_an_old_account(monkeypatch):
    work = []
    real = security.hashlib.scrypt
    old = security.hash_password("a good long one").split("$")
    monkeypatch.setattr(security, "_SCRYPT_P", 5)
    monkeypatch.setattr(security.hashlib, "scrypt", lambda *a, **kw: work.append(kw["n"] * kw["p"]) or real(*a, **kw))

    def cost(password, stored):
        work.clear()
        ok = asyncio.run(security.check_password(password, stored))
        return ok, sum(work)

    cost("x", "")  # makes the stand-in
    unknown = cost("wrong", "")
    assert cost("wrong", "$".join(old)) == unknown == (False, 5 * security._SCRYPT_N)
    assert cost("a good long one", "$".join(old))[0]


def test_a_cost_and_a_purchase_sent_twice_are_kept_once(client, app):
    _deal(app, "tap", title="LEGO Icons Rivendell 10316", price=420.0, buy=300.0)
    cost = {"category": "postage", "amount_gbp": "5", "once": "t1"}
    assert [client.post("/ledger/costs", data=cost, follow_redirects=False).status_code for _ in range(2)] == [303, 303]
    bought = {"title": "LEGO Icons Rivendell 10316", "actual_buy_gbp": "300", "quantity_bought": "1", "once": "t2"}
    assert [client.post("/deals/tap/bought", data=bought).status_code for _ in range(2)] == [200, 200]
    with app.state.session_factory() as db:
        assert len(db.execute(select(LedgerExpense)).scalars().all()) == 1
        assert len(db.execute(select(LedgerEntry)).scalars().all()) == 1


def test_the_pages_show_uk_days(client, app):
    """Bought and sold at half past midnight on 6 April, British time: still 5 April in UTC, which is the tax year before."""
    late = datetime(2026, 4, 5, 23, 30, tzinfo=timezone.utc)
    with app.state.session_factory() as db:
        db.add(LedgerEntry(user_id=1, title="Held", actual_buy_gbp=10, quantity_bought=1, bought_at=late))
        db.add(LedgerEntry(user_id=1, title="Gone", actual_buy_gbp=10, quantity_bought=1, bought_at=late, sold_at=late,
                           actual_sell_gbp=30, realized_profit_gbp=20))
        db.commit()
    assert "Bought 6 Apr 2026" in client.get("/holdings").text
    page = client.get("/ledger?tax_year=2026").text
    assert "6 Apr 2026" in page and "Bought 5 Apr 2026" not in page
    from app.routers.ledger import compute_ledger_summary
    with app.state.session_factory() as db:
        entries = db.execute(select(LedgerEntry)).scalars().all()
        assert compute_ledger_summary(entries, 2026)["realized_tax_year_gbp"] == 20 and compute_ledger_summary(entries, 2025)["realized_tax_year_gbp"] == 0


def test_a_moved_deal_keeps_its_first_figures_when_it_is_worked_out_again(app):
    from app.services.worker import _REANALYZE_KEEP
    assert "before_move_json" in _REANALYZE_KEEP
