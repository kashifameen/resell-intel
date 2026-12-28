"""What the second review round of the resell lanes found outside the title matching (25 Dec). Every shop post and e-mail is invented."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, Drop, Raffle, RetailerDiscount
from app.services import one_card, page_price
from app.services.drop_calendar import message
from app.services.normalizer import is_excluded_category
from app.services.notifier import _header_title, build_deal_alert
from app.services.page_price import PagePrices
from app.services.raffles import is_raffle_post, raffle_alert_text
from app.services.stacking import shop_key
from test_hobby_boxes import Guess, launch  # noqa: F401
from tests.conftest import login, register_user
from tests.test_drop_calendar import ENTRY, GAME, XMAS, _take, put_now, world  # noqa: F401
from tests.test_invites import INVITES_OPEN, post
from tests.test_one_card import _add, _deal
from tests.test_order_receipts import Answer, _held, _read
from tests.test_page_price import _send
from tests.test_shops_and_auto_watch import auto, win  # noqa: F401


# ------------------------------------------------------------- a size or console that stands beside the title
@pytest.mark.parametrize(("title", "fact", "field", "link"), [
    ("Paco Rabanne 1 Million Eau de Toilette", " 100ml", "Size: 100ml", "r"),
    ("Dior Sauvage Eau de Parfum", " 100ml", "", "dior-sauvage-eau-de-parfum-100ml"),
    ("Le Creuset Signature Cast Iron Round Casserole Volcanic", " 24cm", "Size: 24cm", "r"),
    ("Mario Kart World", " Switch 2", "Platform: Nintendo Switch 2", "r"),
    ("Jellycat Bartholomew Bear", " Really Big", "Size: Really Big", "r"),
])
def test_an_entry_hits_the_next_post_that_says_its_size_in_a_field_or_the_link(app, auto, title, fact, field, link):  # noqa: F811
    assert auto.consider(win(app, title=title + fact, buy=40.0, value=120.0)) == 1
    url = f"https://new.example/{link}"
    post = lambda beside, url=url: f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £35.00\nRetailer: New Shop" + (f"\n{beside}" if beside else "")  # noqa: E731
    hit, = app.state.watchlist.check(post(field), [url], "deals")
    assert hit.source == "auto" and hit.profit_gbp and hit.title == title + fact
    if link != "r":
        assert app.state.watchlist.could_want(title, url, 35.0)
    app.state.watchlist._told[(hit.user_id, "new.example/" + link, hit.product_key)]  # and the deal of that name is not told again
    assert app.state.watchlist.already_told(hit.user_id, title + fact, url, 35.0)


@pytest.mark.parametrize("beside", ["Size: 50ml", "Size: 30ml", ""])
def test_another_size_or_none_is_not_the_product_the_entry_was_priced_for(app, auto, beside):  # noqa: F811
    auto.consider(win(app, title="Paco Rabanne 1 Million Eau de Toilette 100ml", buy=40.0, value=120.0))
    url = "https://new.example/r"
    text = f"[Embed 1]\nTitle: Paco Rabanne 1 Million Eau de Toilette\nURL: {url}\nPrice: £35.00\nRetailer: New Shop\n{beside}"
    assert app.state.watchlist.check(text, [url], "deals") == []
    # and "100ml" in the title with another size beside it: nobody knows what is sold
    assert beside == "" or app.state.watchlist.check(text.replace("Toilette\n", "Toilette 100ml\n"), [url], "deals") == []


@pytest.mark.parametrize(("bare", "told", "field"), [
    ("Paco Rabanne 1 Million Eau de Toilette", "Paco Rabanne 1 Million Eau de Toilette 100ml", "Size: 100ml"),
    ("Jellycat Bartholomew Bear", "Jellycat Bartholomew Bear Really Big", "Size: Really Big"),
    ("Mario Kart World", "Mario Kart World Switch 2", "Platform: Nintendo Switch 2"),
])
def test_a_page_is_one_product_whether_a_monitor_names_the_size_or_not(app, bare, told, field):
    url = "https://www.argos.co.uk/product/1234567"
    _add(app, _deal("a", title=told, url=url, shop="Argos", price=45.0, net=30.0, hours=3), _deal("b", title=bare, url=url, shop="Argos", price=41.0, net=34.0, hours=2))
    app.state.page_prices = PagePrices(app.state.session_factory)
    for beside in (f"\n{field}", ""):
        _send(app, f"60.00{beside}", url=url, title=bare)
        with app.state.session_factory() as db:
            assert len(one_card.feed_cards(db, None)) == 1
            deals = db.query(Deal).all()
            page_price.attach(db, deals)
            assert [d.page_now["price"] for d in deals] == [60.0, 60.0]


def test_two_sizes_or_consoles_on_one_page_stay_two():
    for a, b in (("Dior Sauvage Eau de Parfum 60ml", "Dior Sauvage Eau de Parfum 100ml"), ("Hogwarts Legacy PS5", "Hogwarts Legacy Nintendo Switch"),
                 ("Jellycat Bartholomew Bear Small", "Jellycat Bartholomew Bear Really Big"), ("Jellycat Bartholomew Bear Huge", "Jellycat Bashful Bunny")):
        assert not one_card.same_page_product(a, b) and not one_card.same_page_product(b, a)


# ------------------------------------------------------------------------------------------ the drop calendar
def _two_days(world, one: dict, other: dict) -> tuple[list[str], list[tuple[str, str]]]:
    """What is told and what stands in the calendar after one list and, a day later, the next."""
    world.now, told = XMAS, []
    for item in (one, other):
        rows = _take(world, item)
        told += [title for title, _, _ in world.tell()]
        world.now += timedelta(days=1)
    return told, [(row.title, row.opens_at_uk) for row in rows]


@pytest.mark.parametrize(("one", "other", "first", "then"), [
    ({"title": "Hollow Knight", "shop": "Fangamer", "url": ""}, "Hollow Knight Silksong", "2026-12-29T15:00", "2027-01-04T15:00"),
    ({"title": "Labubu The Monsters", "lane": "popmart", "url": ""}, "Labubu The Monsters Wacky Mart", "2026-12-31T10:00", "2027-01-05T10:00"),
    ({"title": "Labubu The Monsters", "lane": "popmart", "url": ""}, "Labubu The Monsters Wacky Mart", "2026-12-31T10:00", "2026-12-31T18:00"),
    ({**ENTRY, "title": "Gaunt's Ghosts Anarch"}, "Gaunt's Ghosts Anarch Interceptor City", "2026-12-30T15:00", "2027-01-06T15:00"),
    ({"title": "Radiohead In Rainbows", "lane": "vinyl", "url": ""}, "Radiohead In Rainbows Zoetrope", "2026-12-31T15:00", "2026-12-31T15:00"),
])
def test_a_second_drop_with_a_longer_name_does_not_take_the_place_of_the_first(world, one, other, first, then):  # noqa: F811
    one = {**GAME, **one, "opens": first}
    told, rows = _two_days(world, one, {**one, "title": other, "opens": then})
    assert rows == [(one["title"], first), (other, then)] and len(told) == 2 and not any("NEW TIME" in title for title in told)


BOOK_PAGE = "https://www.waterstones.com/book/quicksilver/callie-hart/9781399745421"


@pytest.mark.parametrize(("one", "other"), [
    ({**ENTRY, "title": "Longshot"}, {"title": "Longshot (Rob Young)"}),
    ({**ENTRY, "title": "Longshot"}, {"title": "Longshot - Rob Young"}),
    ({**ENTRY, "title": "Ciaphas Cain: Vainglorious"}, {"title": "Vainglorious"}),
    ({"lane": "book", "title": "Quicksilver", "edition": "Special Edition", "opens": "2026-12-31T15:00", "url": BOOK_PAGE}, {"edition": "Signed Special Edition"}),
])
def test_one_drop_under_two_names_is_told_once(world, one, other):  # noqa: F811
    told, rows = _two_days(world, one, {**one, **other})
    assert len(told) == len(rows) == 1


def test_two_editions_on_one_page_are_two_when_one_list_names_both(world):  # noqa: F811
    world.now, book = XMAS, {"lane": "book", "title": "Quicksilver", "edition": "Special Edition", "opens": "2026-12-31T15:00", "url": BOOK_PAGE}
    assert len(_take(world, book, {**book, "edition": "Signed Special Edition"})) == 2


def test_a_long_name_keeps_its_edition_in_the_message():
    book = Drop(id=1, lane="book", title="The Strength of the Few by James Islington", edition="Goldsboro Signed Numbered Edition", shop="Goldsboro Books", url=BOOK_PAGE,
                opens_at_uk="2026-12-31T10:00", time_stated=True, price_gbp=30.0, run_size=1000)
    title, body = message([book], XMAS, soon=False)
    assert title == "OPENS THU 31 DEC 10:00: The Strength of the Few by James… (Goldsboro Signed Numbered Edition) - £30.00"
    assert "The Strength of the Few by James Islington (Goldsboro Signed Numbered Edition)" in body
    assert "James Islington (Goldsboro Signed Numbered Edition), £30.00, 1,000 copies" in message([book, book], XMAS, soon=False)[1]
    book.title, book.edition = "An Uncommonly Long Name of a Book Without Any Edition That Goes On And On", ""
    assert message([book], XMAS, soon=False)[0] == "OPENS THU 31 DEC 10:00: An Uncommonly Long Name of a Book Without Any Edition That Goes On… - £30.00"


# --------------------------------------------------------------------------------- gift cards and cashback
@pytest.mark.parametrize(("lines", "save", "kept"), [
    ([("Games Workshop", "gamesworkshop", 0, 3), ("Warhammer", "warhammer", 7, 0)], ("Warhammer", 7, 0), (7, 3)),
    ([("Warhammer", "warhammer", 7, 0), ("Games Workshop", "gamesworkshop", 0, 3)], ("Warhammer", 7, 0), (7, 3)),
    ([("theperfumeshop.com", "theperfumeshop", 0, 4), ("The Perfume Shop", "perfume", 10, 0)], ("The Perfume Shop", 10, 0), (10, 4)),
    ([("Games Workshop", "gamesworkshop", 0, 3)], ("Warhammer", 7, 0), (7, 3)),  # the other name was the only line
    ([("Games Workshop", "gamesworkshop", 0, 3), ("Warhammer", "warhammer", 0, 5)], ("Warhammer", 0, 5), (0, 5)),
    ([("Argos", "argos", 4, 0)], ("Argos", 0, 3), (0, 3)),  # his own line under its own name: what he saves is what counts
])
def test_the_other_lines_rate_is_kept_or_named_whichever_came_first(app, client, lines, save, kept):
    login(client)
    with app.state.session_factory() as db:
        for shop, key, gift, back in lines:
            db.add(RetailerDiscount(user_id=1, shop=shop, shop_key=key, gift_pct=gift, gift_via="Jam" if gift else "", cashback_pct=back, cashback_via="Top" if back else ""))
            db.flush()
        db.commit()
    shop, gift, back = save
    page = client.post("/settings/discounts", data={"shop": shop, "gift_pct": gift or "", "gift_via": "Jam", "cashback_pct": back or "", "cashback_via": "Top"}).text
    with app.state.session_factory() as db:
        row, = db.query(RetailerDiscount)
        assert (row.shop, row.gift_pct, row.cashback_pct, row.shop_key) == (shop, *kept, shop_key(shop))
    other = next((name for name, *_ in lines if name != shop), "")
    assert (f"{other} (" in page and f"is the same shop as {shop}" in page) if other else "is the same shop as" not in page


# ----------------------------------------------------------------------------------------- order e-mails
CONSOLE, SET, CASE = "PlayStation 5 Pro Console", "LEGO Technic Bugatti Tourbillon 42172", "Labubu Big Into Energy Case of 6"


@pytest.mark.parametrize(("answer", "body", "held"), [
    ((CASE, 6, 89.99), f"Order #1599\n{CASE} × 6\n£539.94\nTotal\n£539.94", (6, 89.99)),
    ((f"{CASE} × 6", 6, 89.99), f"Order #1599\n{CASE} × 6\n£539.94\nTotal\n£539.94", (6, 89.99)),
    ((CASE, 6, 89.99), f"Order #1599\n{CASE}\n£539.94\nTotal\n£539.94", (1, 539.94)),  # no count is printed: one case
    ((SET, 1, 359.98), f"Order #1482\n{SET} × 2\n£359.98\nSubtotal\n£359.98\nTotal\n£359.98", (2, 179.99)),
    (("Velvet Cushion", 1, 19.99), "Order #1483\nVelvet Cushion 45 × 45\n£19.99\nTotal\n£19.99", (1, 19.99)),
    ((CONSOLE, 1, 699.99), f"Order #1484\n{CONSOLE}\nQty: 1\n£699.99\nTrade-in\n-£350.00\nTotal £349.99", (1, 699.99)),
    ((CONSOLE, 1, 699.99), f"Order #1484\n{CONSOLE}\nQty: 1\n£699.99\nTrade-in: £350.00\nTotal £349.99", (1, 699.99)),
    ((CONSOLE, 1, 699.99), f"Order #1484\n{CONSOLE}\nQty: 1\nWas £699.99\nNow - £649.99\nTotal £649.99", (1, 649.99)),  # a dash before a price is no minus
])
def test_a_count_after_a_number_and_an_amount_taken_off(app, client, answer, body, held):
    _read(app, Answer("Some Shop", body[7:11], answer, order_total_gbp=float(body.rsplit("£", 1)[1])), body)
    assert [(quantity, unit) for _, quantity, unit in _held(app)] == [held]


# ------------------------------------------------------------------------------------------------ footwear
def _out(title: str, url: str = "https://www.zavvi.com/p/1/", more: str = "") -> bool:
    return is_excluded_category(f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £40{more}", [url])


@pytest.mark.parametrize("title", ["Vans x One Piece Old Skool", "Converse x Pokemon Chuck Taylor", "Puma x Pokemon RS-X", "Reebok x Pokemon Club C"])
def test_a_collaboration_of_shoes_comes_in_since_28_dec(title):
    assert not _out(title)


@pytest.mark.parametrize("title", ["adidas x LEGO Ultraboost DNA", "Vans x LEGO Sk8-Hi"])
def test_a_collaboration_that_names_only_the_shoe_stays_out(title):
    assert _out(title)


@pytest.mark.parametrize("title", ["Scholl Pescura Heel Sandals", "Totes Ladies Slippers", "Kids Wellies Blue"])
def test_what_the_chemist_sells_for_the_feet_stays_out(title):
    assert _out(title, "https://www.boots.com/p/1", "\nRetailer: Boots")


@pytest.mark.parametrize(("title", "url"), [
    ("LEGO adidas Originals Superstar", "https://www.lego.com/x"), ("Hot Wheels Classic Delivery Vans 5 Pack", "https://www.zavvi.com/p/1/"),
    ("Funko Pop Vans Old Skool Figure", "https://www.zavvi.com/p/1/"), ("Scholl Gel Activ Insoles for Shoes", "https://www.boots.com/p/1"), ("Totes Slipper Socks Gift Set", "https://www.boots.com/p/1"),
    ("Soap & Glory Boots Star Gift", "https://www.boots.com/p/1"), ("Kitsch Hair Slides", "https://www.boots.com/p/1"), ("Topps Chrome Superstar Autographs Hobby Box", "https://www.zavvi.com/p/1/"),
])
def test_what_only_sounds_like_a_shoe_comes_in(title, url):
    assert not _out(title, url, "\nRetailer: Boots" if "boots.com" in url else "")


# ------------------------------------------------------------------------------------------- raffles and invitations
@pytest.mark.parametrize(("text", "draw"), [
    ("Dont skip this raffle", True), ("Cant avoid the raffle this time", True), ("Raffle No. 3 is open", True), ("Raffle no.4: Prismatic Evolutions", True),
    ("Raffle: no\n", False), ("Raffle: No.", False), ("Skip the raffle", False), ("No raffle. 3 per customer", False), ("No. 1 seller, no raffle", False),
])
def test_dont_skip_and_a_raffles_number_are_no_denial(text, draw):
    for more in ("", " £89.99"):
        assert is_raffle_post(f"Pokemon Elite Trainer Box limited edition\n{text}{more}", ["https://www.zavvi.com/p/1/"]) is draw


ELITE = post("Pokemon Center Elite Trainer Box Prismatic Evolutions", about="Request an invitation", Price="£54.99")


def _silent(monkeypatch, answers):
    """Gemini's estimates, one after the other; an exception is a call that failed."""
    async def ground(self, **kw):
        self.asked += 1
        said = answers.pop(0)
        if isinstance(said, Exception):
            raise said
        return said, []

    monkeypatch.setattr(Guess, "_generate_grounded", ground)


def _state(app):
    with app.state.session_factory() as db:
        return db.query(Raffle).one()


def test_an_invitation_is_told_when_its_estimate_fails_and_the_estimate_is_tried_again(app, launch, monkeypatch):  # noqa: F811
    good = '{"est_resale_low_gbp": 150, "est_resale_high_gbp": 190, "hype": "high", "reasons": ["Demand: high"]}'
    _silent(monkeypatch, [TimeoutError(), "no JSON", good])
    _, told, engine = launch([], ELITE)
    assert len(told) == 1 and "Invite-only" in told[0] and "profit unknown, asking is free" in told[0] and _state(app).valuation_state == "retry"
    body = raffle_alert_text(_state(app))[1]
    assert "£0" not in body and "Retail £54.99" in body and "ask for an invitation" in body
    assert 'data-state="retry"' in TestClient(app).get("/raffles").text
    scanner = app.state.worker_pool.raffle_scanner
    assert asyncio.run(scanner.revalue_pending()) == 0 and _state(app).valuation_state == "retry2"
    assert asyncio.run(scanner.revalue_pending()) == 1 and _state(app).est_profit_gbp > 30
    assert len(told) == 2 and engine.asked == 3 and "unknown" not in told[1] and "profit" in told[1]  # what the first message was waiting for
    asyncio.run(scanner.revalue_pending())
    assert len(told) == 2 and engine.asked == 3


def test_a_failed_estimate_is_asked_for_twice_more_and_never_over_the_ceiling(app, launch, monkeypatch):  # noqa: F811
    _silent(monkeypatch, [TimeoutError()] * 9)
    _, _, engine = launch([], ELITE)
    scanner = app.state.worker_pool.raffle_scanner
    monkeypatch.setattr(Guess, "can_search", lambda self: False)
    asyncio.run(scanner.revalue_pending())
    assert engine.asked == 1 and _state(app).valuation_state == "retry"
    monkeypatch.setattr(Guess, "can_search", lambda self: True)
    for _ in range(4):
        asyncio.run(scanner.revalue_pending())
    assert engine.asked == 3 and _state(app).valuation_state == "failed"


def test_an_invitation_the_ai_could_not_even_read_is_told(app, launch, monkeypatch):  # noqa: F811
    async def broken(self, **kw):
        raise TimeoutError

    monkeypatch.setattr(Guess, "_call_model", broken)
    _silent(monkeypatch, [TimeoutError()])
    _, told, _ = launch([], INVITES_OPEN)
    assert len(told) == 1 and "Prismatic Evolutions" in told[0] and "asking is free" in told[0] and "http" not in told[0]


# ------------------------------------------------------------------------------------------- phone alerts
def _ninja(**more):
    return Deal(**{**dict(id="n", title="Ninja CREAMi NC501UK", retailer="Argos", buy_url="https://www.argos.co.uk/product/1", buy_price_gbp=119.0, avg_sold_price_gbp=224.15,
                          net_profit_gbp=66.02, net_roi_pct=55.5, fee_amount_gbp=29.14, qualified=True, category="home", best_exit_platform="Vinted UK", best_exit_net_gbp=105.15, best_exit_roi_pct=88.4), **more})


def test_the_alert_names_the_profit_the_card_shows(app, monkeypatch):
    """Without sales on Vinted its figure is eBay's price without fees: £39 more that nobody has paid."""
    alert = build_deal_alert(_ninja(), "https://x/reports/n")
    text = "\n".join(alert.lines)
    assert "+£66 (56%)" in alert.headline and "Est. profit £66.02" in text and "£224.15 on eBay UK" in text and "105" not in text and "Vinted" not in text
    text = "\n".join(build_deal_alert(_ninja(vinted_price_gbp=230.0), "https://x/reports/n").lines)
    assert "Est. profit £66.02" in text and "Best on Vinted UK: +£105.15 / 88% ROI" in text
    with app.state.session_factory() as db:
        db.add(RetailerDiscount(user_id=1, shop="Argos", shop_key="argos", gift_pct=3, gift_via="Jam"))
        db.commit()
    app.state.discounts.forget()
    text = "\n".join(build_deal_alert(_ninja(), "https://x/reports/n", user_id=1).lines)
    assert "Raw profit £66.02 (56% ROI) · Stacked profit £69.59" in text


def test_a_title_on_the_phone_keeps_its_letters():
    assert _header_title("HIGH: +£42 – Pokémon TCG: Collector’s Box… “Mega” × 2 ½ Pop Mart™", 200) == "HIGH: +GBP 42 - Pokemon TCG: Collector's Box... \"Mega\" x 2 Pop Mart"


# ------------------------------------------------------------------------------------------------- the pages
def test_an_order_that_does_not_add_up_is_marked_in_the_ledger_and_holdings(app, client):
    book, paints = "Fire Caste (Special Edition)", "Warhammer 40k Space Marines Battleforce Box"
    login(client)
    _read(app, Answer("Warhammer", "77123456", (book, 1, 45.0), (paints, 1, 95.0), order_total_gbp=215.0), f"Order 77123456\n{book} £45.00\n{paints} £95.00\nTotal £215.00")
    _read(app, Answer("Argos", "88123456", ("LEGO Star Wars 75375", 1, 60.0), order_total_gbp=60.0), "Order 88123456\nLEGO Star Wars 75375 £60.00\nTotal £60.00", n=2)
    for path in ("/ledger", "/holdings"):
        page = client.get(path).text
        assert "do not add up" in page and "the lines come to £140.00, the e-mail says £215.00" in page and 'href="/holdings#holding-1"' in page
        assert page.count("data-check-price") == 2  # its two lines, not the order that is right
    assert "Target and details" in client.get("/settings").text
    number, = [i for i in re.findall(r'name="ids" value="(\d+)"', client.get("/ledger").text)]
    answer = client.post("/settings/order-emails/done", data={"ids": number, "back": "/ledger"}, follow_redirects=False)
    assert answer.headers["location"] == "/ledger" and "data-check-price" not in client.get("/holdings").text and "data-price-check" not in client.get("/ledger").text
    assert client.post("/settings/order-emails/done", data={"ids": "1", "back": "https://evil.example"[:20]}, follow_redirects=False).headers["location"] == "/settings#mail"


def test_long_words_may_wrap_on_a_phone(app, client):
    with app.state.session_factory() as db:
        db.add(_ninja(sell_through_velocity="9 matching sales in eBay UK's recent sold results. 9 sold in 30 days: steady seller."))
        db.commit()
    page = login(client).get("/reports/n").text
    assert re.search(r'class="badge badge-good max-w-full whitespace-normal">Velocity: 9 matching', page)
    member = register_user(app, "second@example.com")
    assert re.search(r'break-words[^>]*>[\w-]+, [\w-]+', member.get("/settings").text)


def test_the_expected_cashback_is_one_tap_in_the_purchase_form(app, client):
    with app.state.session_factory() as db:
        db.add_all([_ninja(), RetailerDiscount(user_id=1, shop="Argos", shop_key="argos", gift_pct=4, gift_via="Jam")])
        db.commit()
    page = login(client).get("/log/n").text
    assert "data-use-cashback" in page and "data-cashback-sum>4.76<" in page and "Not counted until it is in the field" in page


def test_a_drop_without_a_price_says_so(app, client):
    put_now(app, title="Fire Caste", price_gbp=None)
    page = login(client).get("/raffles").text
    assert "price not given" in page
