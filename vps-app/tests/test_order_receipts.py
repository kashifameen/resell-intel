"""Order e-mails laid out like those of UK shops, all invented: no real order, name or address.

The reader is an AI, so what is tested is everything around it: what it gets to see, and what is made of its usual slips, such as the
price of a whole line given as the price of one, a missed "Qty: 2", or a shop named in another way in the next e-mail.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import pytest

from app.models import LedgerEntry
from app.services import order_lines
from app.services.inbound_mail import message_text
from app.services.order_importer import READER_SEES, InboundEmail, OrderEmailExtractor, html_to_text, import_email
from app.services.order_lines import Line, Totals, beside, forwarded_date, money, off, order_number, paid, settle, subtotals_in, units
from app.services.stacking import shop_key
from tests.test_review_fixes import _deal, _rows

NOW = datetime.now(timezone.utc)
AMAZON = """<html><body><div style="display:none">&zwnj;&nbsp;&#847;&zwnj;&nbsp;&#847;</div><table>
<tr><td>Hello, thank you for shopping with us.</td></tr>
<tr><td>Order #<a href="https://www.amazon.co.uk/x">202-1234567-7654321</a></td></tr>
<tr><td><a href="https://www.amazon.co.uk/dp/B0X">Ninja CREAMi Ice Cream Maker NC300UK</a><br>Quantity: 2<br>£149.00</td></tr>
<tr><td>LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser<br>Quantity: 1<br>£399.99</td></tr>
<tr><td>Item Subtotal:</td><td>£697.99</td></tr><tr><td>Postage &amp; Packing:</td><td>£0.00</td></tr><tr><td><b>Order Total:</b></td><td>£697.99</td></tr>
</table></body></html>"""
ARGOS = """<html><style>p{color:red}</style><body><h1>Thanks for your order</h1><p>Your order number is <b>AB12345678</b></p><table>
<tr><td>LEGO Technic Bugatti Tourbillon 42172</td></tr><tr><td>Cat no: 415/8823</td></tr><tr><td>Qty: 2</td><td>£359.98</td></tr>
<tr><td>Delivery</td><td>£3.95</td></tr><tr><td>Total</td><td>£363.93</td></tr></table></body></html>"""
SMYTHS = """<html><body><p>Order Number: 5012345678</p><table><tr><th>Item</th><th>Qty</th><th>Price</th><th>Total</th></tr>
<tr><td>Pokémon TCG: Prismatic Evolutions Elite Trainer Box</td><td>3</td><td>£54.99</td><td>£164.97</td></tr>
<tr><td>Hot Wheels Ultimate Garage</td><td>1</td><td>£89.99</td><td>£89.99</td></tr></table>
<p>Subtotal £254.96</p><p>Delivery £0.00</p><p>Order Total £254.96</p></body></html>"""
TOPPS = """Thank you for your purchase!
Order #UK123456

Order summary
------------
2025-26 Topps Chrome UEFA Club Competitions Hobby Box × 2

£629.98

Subtotal

£629.98

Shipping

£4.99

Total

£634.97 GBP
"""
JOHN_LEWIS = """<html><body><p>Order number: 987654321</p><table><tr><td>Sony PlayStation 5 Pro Console</td></tr><tr><td>Quantity 1</td><td>£699.99</td></tr>
<tr><td>Sony DualSense Wireless Controller, White</td></tr><tr><td>Quantity 2</td><td>£119.98</td></tr>
<tr><td>Items total</td><td>£819.97</td></tr><tr><td>Delivery</td><td>FREE</td></tr><tr><td>Order total</td><td>£819.97</td></tr></table></body></html>"""
POKEMON = """<html><body><h2>We've received your order</h2><p>Order Number: P0012345678</p><table>
<tr><td>Pokémon TCG: Mega Evolution Pokémon Center Elite Trainer Box</td><td>SKU: 100-10351</td><td>Qty: 2</td><td>£59.99</td></tr>
<tr><td>Subtotal</td><td>£119.98</td></tr><tr><td>Shipping</td><td>£0.00</td></tr><tr><td>Total</td><td>£119.98</td></tr></table></body></html>"""
SHOPIFY = """<html><body><h2>Thank you for your purchase!</h2><p>Order #1482</p><table>
<tr><td><span>One Piece Card Game OP-13 Booster Box&nbsp;×&nbsp;3</span><br><span>Sealed / English</span></td><td>£254.97</td></tr>
<tr><td>Discount (SAVE10)</td><td>-£25.50</td></tr><tr><td>Subtotal</td><td>£254.97</td></tr><tr><td>Shipping</td><td>£0.00</td></tr><tr><td>Total</td><td>£229.47</td></tr></table></body></html>"""


class Answer:
    """The reader, answering as told, and keeping what it was shown."""

    def __init__(self, shop, number, *items, **more):
        self.said = {"is_retail_purchase": True, "retailer": shop, "order_number": number, "cashback_gbp": 0, **more,
                     "items": [dict(zip(("title", "quantity", "unit_price_gbp"), i)) if isinstance(i, tuple) else i for i in items]}

    async def extract(self, email):
        return self.said


def _read(app, answer, body="", n=1, at=NOW, source="email", subject="Your order"):
    mail = InboundEmail(internet_message_id=f"<{n}@x>", subject=subject, sender="Shop <orders@shop.example>", body_text=html_to_text(body) if "<" in body else body, received_at=at)
    return asyncio.run(import_email(app.state.session_factory, 1, mail, answer, source=source))


def _held(app):
    return [(r.title, r.quantity_bought, r.actual_buy_gbp) for r in _rows(app)]


@pytest.mark.parametrize("body,answer,held", [
    (AMAZON, Answer("Amazon.co.uk", "202-1234567-7654321", ("Ninja CREAMi Ice Cream Maker NC300UK", 2, 149), ("LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", 1, 399.99)),
     [("Ninja CREAMi Ice Cream Maker NC300UK", 2, 149.0), ("LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", 1, 399.99)]),
    # the price of both read as the price of one, and £3.95 delivery is part of what they cost
    (ARGOS, Answer("Argos", "AB12345678", ("LEGO Technic Bugatti Tourbillon 42172", 2, "£359.98"), delivery_gbp=3.95, order_total_gbp=363.93),
     [("LEGO Technic Bugatti Tourbillon 42172", 2, 181.97)]),
    # the quantity overlooked on one line only
    (SMYTHS, Answer("Smyths Toys Superstores", "5012345678", ("Pokémon TCG: Prismatic Evolutions Elite Trainer Box", 1, 54.99), ("Hot Wheels Ultimate Garage", 1, 89.99)),
     [("Pokémon TCG: Prismatic Evolutions Elite Trainer Box", 3, 54.99), ("Hot Wheels Ultimate Garage", 1, 89.99)]),
    # one item at the price of two, the way Shopify prints it
    (TOPPS, Answer("Topps UK", "#UK123456", ("2025-26 Topps Chrome UEFA Club Competitions Hobby Box", 1, 629.98), goods_total_gbp=629.98, delivery_gbp=4.99, order_total_gbp=634.97),
     [("2025-26 Topps Chrome UEFA Club Competitions Hobby Box", 2, 317.49)]),
    # one line right, the other one's total taken for the price of one
    (JOHN_LEWIS, Answer("John Lewis & Partners", "987654321", ("Sony PlayStation 5 Pro Console", 1, 699.99), ("Sony DualSense Wireless Controller, White", 2, 119.98)),
     [("Sony PlayStation 5 Pro Console", 1, 699.99), ("Sony DualSense Wireless Controller, White", 2, 59.99)]),
    (POKEMON, Answer("Pokémon Center UK", "P0012345678", ("Pokémon TCG: Mega Evolution Pokémon Center Elite Trainer Box", "Qty: 2", "59.99")),
     [("Pokémon TCG: Mega Evolution Pokémon Center Elite Trainer Box", 2, 59.99)]),
    # the count left in the name, and 10% off with a code, printed as a negative number
    (SHOPIFY, Answer("Card Shop", "1482", ("One Piece Card Game OP-13 Booster Box × 3", 3, 254.97), goods_total_gbp=254.97, discount_gbp=-25.5, order_total_gbp=229.47),
     [("One Piece Card Game OP-13 Booster Box", 3, 76.49)]),
], ids=["amazon", "argos", "smyths", "topps", "john-lewis", "pokemon-center", "shopify"])
def test_each_shops_receipt_lands_in_the_ledger_once_with_its_units(app, client, body, answer, held):
    first = _read(app, answer, body)
    assert _held(app) == held and first.ledger_rows == len(held) and first.purchases == 1
    # the forwarded copy, which has a Message-ID of its own, and the mailbox's copy
    for n, source in ((2, "forwarded"), (3, "email")):
        again = _read(app, answer, body, n=n, source=source)
        assert (again.ledger_rows, again.skipped_duplicates) == (0, 1)
    assert _held(app) == held
    page = client.get("/holdings").text
    assert held[0][0].split(":")[-1].split("(")[0].strip()[:20] in page


# ---- duplicates ------------------------------------------------------------------------------------------------------------------
def test_the_same_order_from_a_shop_with_another_name(app):
    for n, shop in enumerate(("Amazon.co.uk", "Amazon UK", "Amazon", "")):
        _read(app, Answer(shop, "202-1234567-7654321", ("Ninja Creami NC300UK", 1, 149)), "order 202-1234567-7654321", n=n)
    assert _held(app) == [("Ninja Creami NC300UK", 1, 149.0)]
    assert shop_key("Pokémon Center") == shop_key("Pokemon Center UK") and shop_key("Smyths Toys Superstores") == shop_key("Smyths")


def test_short_numbers_of_two_shops_are_two_orders(app):
    for n, shop in enumerate(("Card Shop", "Other Cards")):
        _read(app, Answer(shop, "1001", ("One Piece OP-13 Booster Box", 1, 85)), "Order #1001", n=n)
    assert len(_rows(app)) == 2


def test_a_voucher_read_in_one_copy_only(app):
    """The next e-mail about the order prints the price without the voucher's share."""
    item = ("Ninja Creami NC300UK", 2, 100)
    _read(app, Answer("Argos", "AB12345678", item, goods_total_gbp=200, discount_gbp=20, order_total_gbp=180), "order AB12345678")
    _read(app, Answer("Argos", "AB12345678", item), "order AB12345678", n=2)
    assert _held(app) == [("Ninja Creami NC300UK", 2, 90.0)] and _rows(app)[0].printed_unit_gbp == 100


def test_an_order_first_read_as_fewer_units_gets_the_missing_ones(app):
    one, three = Answer("Smyths", "5012345678", ("Prismatic Evolutions Elite Trainer Box", 1, 54.99)), Answer("Smyths", "5012345678", ("Prismatic Evolutions Elite Trainer Box", 3, 54.99))
    _read(app, one, "order 5012345678")
    _read(app, three, "order 5012345678", n=2)
    assert sum(q for _, q, _ in _held(app)) == 3
    _read(app, three, "order 5012345678", n=3)
    split = Answer("Smyths", "5012345678", *[("Prismatic Evolutions Elite Trainer Box", 1, 54.99)] * 3)
    _read(app, split, "order 5012345678", n=4)
    assert sum(q for _, q, _ in _held(app)) == 3  # three lines of one are the same three


def _log(app, **more):
    with app.state.session_factory() as db:
        row = LedgerEntry(**{"user_id": 1, "title": "Ninja CREAMi NC300UK Ice Cream Maker", "retailer": "Argos", "quantity_bought": 1, "actual_buy_gbp": 149.0, "bought_at": NOW - timedelta(hours=2),
                             "source": "manual", "cashback_earned_gbp": 6.0, **more})
        db.add(row)
        db.commit()
        return row.id


CREAMI = ("Ninja NC300UK Creami Ice Cream Maker", 1, 149.0)


def test_a_purchase_logged_by_hand_is_not_added_again(app):
    _log(app)
    result = _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    row, = _rows(app)
    assert (result.ledger_rows, result.skipped_duplicates) == (0, 1)
    assert (row.title, row.order_number, row.actual_buy_gbp, row.cashback_earned_gbp, row.source) == ("Ninja CREAMi NC300UK Ice Cream Maker", "AB12345678", 149.0, 6.0, "manual")
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678", n=2)
    assert len(_rows(app)) == 1
    _read(app, Answer("Argos", "CD99999999", CREAMI), "order CD99999999", n=3)  # and a second order is a second one
    assert len(_rows(app)) == 2


def test_one_logged_by_hand_and_two_on_the_receipt(app):
    _log(app)
    _read(app, Answer("Argos", "AB12345678", (CREAMI[0], 2, 149.0)), "order AB12345678")
    assert [r.quantity_bought for r in _rows(app)] == [1, 1] and {r.order_number for r in _rows(app)} == {"AB12345678"}
    _read(app, Answer("Argos", "AB12345678", (CREAMI[0], 2, 149.0)), "order AB12345678", n=2)
    assert len(_rows(app)) == 2


def test_three_logged_at_once_and_bought_in_three_orders(app):
    _log(app, quantity_bought=3, cashback_earned_gbp=9.0)
    for n in range(3):
        _read(app, Answer("Argos", f"AB1234567{n}", CREAMI), f"order AB1234567{n}", n=n)
    rows = _rows(app)
    assert sum(r.quantity_bought for r in rows) == 3 and round(sum(r.cashback_earned_gbp for r in rows), 2) == 9.0
    assert sorted(r.order_number for r in rows) == ["AB12345670", "AB12345671", "AB12345672"]


@pytest.mark.parametrize("more", [
    {"retailer": "Currys"}, {"actual_buy_gbp": 99.0}, {"bought_at": NOW - timedelta(days=9)}, {"title": "Ninja CREAMi Deluxe NC501UK Ice Cream Maker"},
    {"order_number": "ZZ1"}, {"user_id": 1, "source": "email"}])
def test_what_is_not_the_purchase_logged_by_hand(app, more):
    _log(app, **more)
    assert _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678").ledger_rows == 1


def test_an_email_about_two_orders(app):
    body = "Order #202-1111111-1111111 Kettle £30.00 Order #202-2222222-2222222 Toaster £40.00"
    answer = Answer("Amazon", "202-1111111-1111111", {"title": "Smeg Kettle", "quantity": 1, "unit_price_gbp": 30, "order_number": "202-1111111-1111111"},
                    {"title": "Smeg Toaster", "quantity": 1, "unit_price_gbp": 40, "order_number": "202-2222222-2222222"}, {"title": "Smeg Blender", "quantity": 1, "unit_price_gbp": 50, "order_number": "made-up-99"})
    _read(app, answer, body)
    assert [r.order_number for r in _rows(app)] == ["202-1111111-1111111", "202-2222222-2222222", "202-1111111-1111111"]


def test_the_matched_deal_is_marked_bought_once(app):
    _deal(app, title="Ninja CREAMi NC300UK Ice Cream Maker", price=199.0, buy=149.0)
    _log(app, deal_id="d", quantity_bought=2)
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    assert [(r.quantity_bought, r.deal_id) for r in _rows(app)] == [(1, "d"), (1, "d")]


# ---- the arithmetic --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value,n", [(2, 2), (2.0, 2), ("2", 2), ("2.0", 2), ("x2", 2), ("Qty: 2", 2), ("2 units", 2), (None, 1), ("", 1), (0, 1), (-3, 1), (True, 1), ("lots", 1), (5012345678901, 1)])
def test_units(value, n):
    assert units(value) == n


@pytest.mark.parametrize("value,gbp", [(19.99, 19.99), ("£19.99", 19.99), ("1,299.00", 1299.0), ("£1,299", 1299.0), ("GBP 19.99 each", 19.99), (None, 0), ("free", 0), (-5, 0), ("-£5.00", 0), (float("nan"), 0), (float("inf"), 0)])
def test_money(value, gbp):
    assert money(value) == gbp


def test_what_was_taken_off():
    assert [off(v) for v in (5, -5, "-£5.00", "£5.00", "−£5.00", None, 0)] == [5, 5, 5, 5, 5, 0, 0]


def _settled(*lines, **totals):
    totals = Totals(**totals)
    return [(line.title, line.quantity, round(line.unit, 2)) for line in paid(settle([Line(*line) for line in lines], totals), totals)]


def test_the_totals_settle_it():
    assert _settled(("LEGO 75367", 2, 399.99), goods=799.98) == [("LEGO 75367", 2, 399.99)]
    assert _settled(("LEGO 75367", 2, 799.98), goods=799.98) == [("LEGO 75367", 2, 399.99)]
    assert _settled(("LEGO 75367", 2, 799.98), total=803.93, delivery=3.95) == [("LEGO 75367", 2, 401.96)]  # no subtotal printed
    assert _settled(("2 x LEGO 75367", 1, 799.98), goods=799.98) == [("2 x LEGO 75367", 1, 799.98)]  # the name alone does not say it: "3 x Booster Packs"
    assert _settled(("2 x LEGO 75367", 1, 399.99), goods=799.98) == [("LEGO 75367", 2, 399.99)]
    assert _settled(("2 x LEGO 75367", 2, 399.99)) == [("LEGO 75367", 2, 399.99)]


@pytest.mark.parametrize("lines,totals", [
    ([("Topps Match Attax Packs x36", 1, 36.0)], {"goods": 36.0}),  # what is in the box
    ([("LEGO 75367", 2, 799.98)], {}),  # nothing to check it with
    ([("LEGO 75367", 2, 799.98)], {"goods": 500.0}),  # nothing fits: left as it was read
    ([("LEGO 75367", 1, 399.99)], {"goods": 399.99, "total": 299.99}),  # £100 paid with a gift card is no discount
    ([("LEGO 75367", 1, 399.99)], {"goods": 399.99, "discount": 390.0, "total": 9.99}),  # nor is nearly all of it
])
def test_what_is_left_as_it_was_read(lines, totals):
    assert _settled(*lines, **totals) == lines


def test_a_pack_size_beside_a_line_that_needs_putting_right():
    assert _settled(("Topps Match Attax Packs x36", 1, 36.0), ("LEGO 75367", 2, 799.98), goods=835.98) == [("Topps Match Attax Packs x36", 1, 36.0), ("LEGO 75367", 2, 399.99)]


def test_the_pennies_of_three_for_100():
    assert _settled(("Booster Box", 3, 100.0), goods=100.0) == [("Booster Box", 3, 33.33)]


@pytest.mark.parametrize("text,title,n", [
    ("Ninja Creami NC300UK\nColour: Grey\nQty: 2\n£149.00", "Ninja Creami NC300UK", 2), ("Booster Box × 3 £254.97", "Booster Box", 3), ("2 x LEGO 75367 £799.98", "LEGO 75367", 2),
    ("Elite Trainer Box 3 £54.99 £164.97", "Elite Trainer Box", 3), ("Elite Trainer Box 3 £54.99 £54.99", "Elite Trainer Box", 0), ("Booster Box 36 x 10 cards £99.00", "Booster Box", 0),
    ("Topps Packs x36 £36.00", "Topps Packs x36", 0), ("LEGO 75367 £399.99\nNinja Creami\nQty: 2", "LEGO 75367", 0), ("Nothing like it\nQty: 2", "LEGO 75367", 0)])
def test_the_count_printed_beside_a_product(text, title, n):
    others = [Line("Ninja Creami", 1, 1)] if "LEGO 75367 £399.99" in text else []
    assert beside(text, [Line(title, 1, 1), *others])[0].printed == n


@pytest.mark.parametrize("said,text,number", [
    ("#1482", "Order #1482 confirmed", "1482"), ("20212345677654321", "Order 202-1234567-7654321", "20212345677654321"), ("", "Your order number is AB12345678", "AB12345678"),
    ("", "ORDER # 202-1234567-7654321 of today", "202-1234567-7654321"), ("", "Order 1111111 and order 2222222", ""), ("", "in order to help", ""), ("99", "no number here", "99")])
def test_order_number(said, text, number):
    assert order_number(said, text) == number


# ---- what the reader gets to see ---------------------------------------------------------------------------------------------------
def test_a_long_receipt_reaches_the_reader_whole(test_settings):
    """Invisible filler and long tracking addresses used to fill the part that is read, and the last products fell outside it."""
    row = '<tr><td><a href="https://click.example/{0}">LEGO Set {0}</a> <span>https://click.example/' + "x" * 300 + "</span></td></tr><tr><td>Qty: 1</td><td>£9.99</td></tr>"
    body = "<div>" + "&#847;&zwnj;&nbsp;" * 3000 + "</div><table>" + "".join(row.format(75000 + n) for n in range(40)) + "</table>"
    asked = []

    class Models:
        def generate_content(self, model, contents, config):
            asked.append(contents)
            return type("R", (), {"text": '{"is_retail_purchase": false, "items": []}', "usage_metadata": None})()

    reader = OrderEmailExtractor(test_settings, genai_client=type("C", (), {"models": Models()})())
    asyncio.run(reader.extract(InboundEmail(internet_message_id="<1>", subject="s", sender="x", body_text=html_to_text(body), received_at=NOW)))
    assert "LEGO Set 75039" in asked[0] and "LEGO Set 75000\nQty: 1 £9.99" in asked[0] and "click.example" not in asked[0]
    assert READER_SEES >= 14_000


def _message(plain, page):
    mail = EmailMessage()
    mail["Subject"] = "Your order"
    if plain is not None:
        mail.set_content(plain)
    if page is not None:
        (mail.add_alternative if plain is not None else mail.set_content)(page, subtype="html")
    return mail


def test_the_part_of_the_mail_that_holds_the_order():
    page = "<p>LEGO 75367</p><p>£399.99</p>"
    assert "£399.99" in message_text(_message("Free delivery when you spend £30!", page.replace("</p>", "</p><p>Total £399.99</p>")))
    assert "£399.99" in message_text(_message("Your e-mail program cannot show this message. View it in your browser.", page))
    assert message_text(_message("LEGO 75367 £399.99 (plain)", page)).strip().endswith("(plain)")
    assert message_text(_message("Confirmation code: 123456", "<p>code</p>")).strip() == "Confirmation code: 123456"
    assert message_text(_message(None, page)) == "LEGO 75367\n£399.99" and message_text(_message(None, "<p>https://mail.example/confirm/abcdefghijkl</p>")) == "https://mail.example/confirm/abcdefghijkl"


def test_made_up_mails_are_read_quickly():
    import time

    nasty = ["<" * 200_000, "<td" * 60_000, "<!--" * 50_000, "https://" * 30_000, "order " * 40_000, "x " * 100_000, "2 £1.00 " * 30_000, "sub total " * 25_000, " " * 200_000, "qty " * 60_000, "from: a\n" + "date: " * 30_000, "qty 2\n" * 40_000, "LEGO 75367 Venator × 2 £1.00\n" * 8_000]
    for text in nasty:
        start = time.perf_counter()
        plain = order_lines.tidy(html_to_text(text))[:20_000]
        order_number("", plain), subtotals_in(plain), beside(plain, [Line(f"LEGO 75367 Venator {n}", 1, 1) for n in range(20)]), order_lines.forwarded_date(plain)
        assert time.perf_counter() - start < 2, text[:10]


# ---- found in review: right answers that were changed, and orders that were counted twice or not at all ------------------------------
RANGES = {
    "Pokemon Center": ["Pokémon TCG: Mega Evolution—Phantasmal Flames Elite Trainer Box", "Pokémon TCG: Mega Evolution—Phantasmal Flames Booster Bundle",
                       "Pokémon TCG: Mega Evolution—Phantasmal Flames Booster Display Box (36 Packs)"],
    "Topps UK": ["2025-26 Topps Chrome UEFA Club Competitions Hobby Box", "2025-26 Topps Chrome UEFA Club Competitions Value Box", "Topps Match Attax 2025/26 Booster Packs x36"],
    "Smyths": ["LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser Set", "3 x Prismatic Evolutions Booster Packs Pokemon TCG", "LEGO Classic Baseplate 32 x 32"],
    "John Lewis": ["Sony DualSense Wireless Controller, White", "Sony DualSense Wireless Controller, Midnight Black", "Apple AirPods Pro (3rd generation)"]}
LAYOUTS = {
    "below": lambda t, q, p: f"<tr><td>{t}</td></tr><tr><td>Qty: {q}</td><td>£{p:.2f}</td></tr>",
    "table": lambda t, q, p: f"<tr><td>{t}</td><td>{q}</td><td>£{p:.2f}</td><td>£{q * p:.2f}</td></tr>",
    "shopify": lambda t, q, p: f"<tr><td>{t} × {q}</td><td>£{q * p:.2f}</td></tr>",
    "above": lambda t, q, p: f"<div>Qty: {q}</div><div>{t}</div><div>£{p:.2f}</div>",
    "first": lambda t, q, p: f"<tr><td>{q} x {t}</td><td>£{q * p:.2f}</td></tr>"}


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("shop", RANGES)
def test_an_answer_that_adds_up_is_never_changed(shop, layout):
    import random

    dice = random.Random(f"{shop}{layout}")
    for _ in range(40):
        items = [(t, dice.choice([1, 1, 2, 3]), dice.choice([24.99, 26.99, 49.99, 149.0])) for t in dice.sample(RANGES[shop], dice.randint(1, 3))]
        goods = round(sum(q * p for _, q, p in items), 2)
        mail = order_lines.tidy(html_to_text("<p>Order number AB12345678</p><table>" + "".join(LAYOUTS[layout](*i) for i in items) + f"</table><p>Subtotal £{goods:.2f}</p><p>Total £{goods:.2f}</p>"))
        for said in ({"goods": goods, "total": goods}, {"goods": goods}, {"total": goods}, {}):
            out = settle(beside(mail, [Line(t, q, p, at=n) for n, (t, q, p) in enumerate(items)]), Totals(printed=subtotals_in(mail), **said))
            assert [(line.quantity, line.unit) for line in out] == [(q, p) for _, q, p in items], (mail, said)


def test_a_line_total_read_as_one_unit_is_still_put_right(app):
    """"Hobby Box × 2 £629.98" read as one at £629.98 adds up just as well: here the e-mail's own words decide."""
    _read(app, Answer("Topps UK", "UK123456", ("2025-26 Topps Chrome UEFA Club Competitions Hobby Box", 1, 629.98), goods_total_gbp=629.98, delivery_gbp=4.99, order_total_gbp=634.97), TOPPS)
    assert _held(app) == [("2025-26 Topps Chrome UEFA Club Competitions Hobby Box", 2, 317.49)]


@pytest.mark.parametrize("row,title,quantity,unit", [
    ("2 x LEGO 75367 £799.98", "LEGO 75367", 2, 399.99), ("2 x LEGO 75367\n£799.98", "LEGO 75367", 2, 399.99), ("3 x Booster Packs\nQuantity: 1\n£799.98", "3 x Booster Packs", 1, 799.98)])
def test_a_count_before_the_name(app, row, title, quantity, unit):
    _read(app, Answer("Argos", "AB12345678", (row.split(" £")[0].split("\n")[0], 1, 799.98), order_total_gbp=799.98), f"order AB12345678\n{row}\nTotal £799.98")
    assert _held(app) == [(title, quantity, unit)]


def test_two_subtotals_in_one_mail():
    bundle = ("Prismatic Evolutions Booster Bundle", 2, 26.99)
    for totals in ({"printed": (53.98, 53.98)}, {"goods": 53.98, "printed": (53.98, 53.98)}, {"goods": 26.99, "printed": (53.98, 53.98), "total": 107.96}):
        assert _settled(bundle, bundle, **totals) == [bundle, bundle]
    assert _settled(("Ninja CREAMi", 2, 149.0), goods=149.0, printed=(298.0,)) == [("Ninja CREAMi", 2, 149.0)]  # the reader gave the price of one as the subtotal
    assert subtotals_in("Subtotal\n£53.98\nItem Subtotal: £12.00\nSubtotal (ex VAT) £10.00\nGrand total £99.00") == (53.98, 12.0)


def test_a_gift_card_read_as_a_discount():
    card = {"goods": 100.0, "delivery": 4.99, "total": 54.99, "discount": 50.0}
    assert _settled(("Booster Box", 1, 100.0), **card, text="Subtotal £100.00\nGift card -£50.00\nTotal £54.99") == [("Booster Box", 1, 104.99)]
    assert _settled(("Booster Box", 1, 100.0), **card, text="Subtotal £100.00\nDiscount -£50.00\nTotal £54.99") == [("Booster Box", 1, 54.99)]


def test_a_subtotal_printed_after_the_voucher():
    assert _settled(("OP-13 Booster Box", 3, 84.99), goods=229.47, discount=25.5, delivery=4.99, total=234.46) == [("OP-13 Booster Box", 3, 78.15)]
    assert _settled(("Tin", 6, 16.67), goods=100.0, discount=20.0, total=80.0) == [("Tin", 6, 13.34)]  # 16.67 is a rounded price


@pytest.mark.parametrize("said,mail,number", [
    ("N/A", "International order number AB12345678 national", "AB12345678"), ("na", "national", "na"), ("20212345677654321", "Order #202-1234567-7654321", "20212345677654321"), ("UK123456", "Order #UK123456", "UK123456")])
def test_an_order_number_has_a_digit(said, mail, number):
    assert order_number(said, mail) == number


def test_one_number_written_in_two_ways(app):
    for n, number in enumerate(("20212345677654321", "202-1234567-7654321", "#202-1234567-7654321")):
        _read(app, Answer("Amazon", number, CREAMI), "Order #202-1234567-7654321", n=n)
    assert [q for _, q, _ in _held(app)] == [1]


@pytest.mark.parametrize("first,second", [((2, 314.99), (2, 629.98)), ((2, 629.98), (2, 314.99))])
def test_a_copy_read_with_the_price_of_all(app, first, second):
    for n, (qty, price) in enumerate((first, second)):
        _read(app, Answer("Topps UK", "UK123456", ("Topps Chrome Hobby Box", qty, price)), "Order UK123456", n=n)
    assert [q for _, q, _ in _held(app)] == [2]


@pytest.mark.parametrize("price,said", [
    (24.99, {"goods_total_gbp": 24.99, "delivery_gbp": 4.99, "order_total_gbp": 29.98}), (24.99, {"goods_total_gbp": 24.99, "discount_gbp": 5.0, "order_total_gbp": 19.99})])
def test_logged_by_hand_without_the_delivery_or_the_voucher(app, price, said):
    _log(app, title="Prismatic Evolutions Booster Bundle", actual_buy_gbp=price)
    _read(app, Answer("Argos", "AB12345678", ("Prismatic Evolutions Booster Bundle", 1, price), **said), "order AB12345678")
    assert [(q, p) for _, q, p in _held(app)] == [(1, price)]


def test_the_black_one_is_not_the_white_one_logged_by_hand(app):
    _log(app, title="Sony DualSense Controller White", actual_buy_gbp=59.99)
    _read(app, Answer("Argos", "AB12345678", ("Sony DualSense Controller Black", 1, 59.99)), "order AB12345678")
    _read(app, Answer("Argos", "AB12345679", ("Sony DualSense Controller White", 1, 59.99)), "order AB12345679", n=2)
    assert sorted(t for t, _, _ in _held(app)) == ["Sony DualSense Controller Black", "Sony DualSense Controller White"]


@pytest.mark.parametrize("in_the_mail,held", [(3, 1), (2, 1), (1, 1)])
def test_units_sold_before_the_mail_was_read_stay_sold(app, in_the_mail, held):
    parent = _log(app, quantity_bought=1)
    _log(app, quantity_bought=2, split_from_id=parent, sold_at=NOW, actual_sell_gbp=200.0)
    for n in range(2):  # and its forwarded copy
        _read(app, Answer("Argos", "AB12345678", (CREAMI[0], in_the_mail, CREAMI[2])), "order AB12345678", n=n)
    assert sum(r.quantity_bought for r in _rows(app) if not r.is_sold) == held and sum(r.quantity_bought for r in _rows(app)) == 3


def test_logged_twice_the_number_and_sold(app):
    _log(app, quantity_bought=2, sold_at=NOW, actual_sell_gbp=200.0)
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    assert [(r.quantity_bought, r.is_sold) for r in _rows(app)] == [(2, True)]


def test_cashback_is_counted_once_and_never_lost(app):
    for n, (qty, back) in enumerate(((1, 0), (1, 5.0), (3, 5.0))):  # told by a later e-mail, and the order grew
        _read(app, Answer("Argos", "AB12345678", (CREAMI[0], qty, CREAMI[2]), cashback_gbp=back), "order AB12345678", n=n)
    assert sum(r.quantity_bought for r in _rows(app)) == 3 and sum(r.cashback_earned_gbp for r in _rows(app)) == 5.0


def test_cashback_of_a_purchase_half_logged_by_hand(app):
    _log(app, cashback_earned_gbp=6.0)
    _read(app, Answer("Argos", "AB12345678", (CREAMI[0], 2, CREAMI[2]), cashback_gbp=12.0), "order AB12345678")
    assert [r.cashback_earned_gbp for r in _rows(app)] == [6.0, 6.0]


def test_a_mail_without_a_price_and_then_one_with(app):
    _read(app, Answer("Argos", "AB12345678", (CREAMI[0], 1, 0)), "order AB12345678")
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678", n=2)
    assert [(q, p) for _, q, p in _held(app)] == [(1, CREAMI[2])]


def test_a_price_the_user_put_right_is_no_second_purchase(app, client):
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    row = _rows(app)[0]
    assert client.post(f"/holdings/{row.id}", data={"title": row.title, "actual_buy_gbp": "139"}, follow_redirects=False).status_code == 303
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678", n=2)
    assert [(q, p) for _, q, p in _held(app)] == [(1, 139.0)]


def test_bought_pressed_after_the_mail_was_read(app, client):
    _deal(app, title=CREAMI[0], price=199.0, buy=CREAMI[2])
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    press = {"quantity_bought": "1", "actual_buy_gbp": str(CREAMI[2])}
    assert "in your ledger already" in client.post("/deals/d/bought", data=press).text
    assert [(r.quantity_bought, r.order_number, bool(r.target_exit_platform)) for r in _rows(app)] == [(1, "AB12345678", True)]


def test_another_number_of_units_is_another_purchase(app, client):
    _deal(app, title=CREAMI[0], price=199.0, buy=CREAMI[2])
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    assert "in your ledger already" not in client.post("/deals/d/bought", data={"quantity_bought": "2", "actual_buy_gbp": str(CREAMI[2])}).text
    assert sorted(r.quantity_bought for r in _rows(app)) == [1, 2]


@pytest.mark.parametrize("head,day", [
    ("From: Argos <a@argos.co.uk>\nDate: Thu, 3 Dec 2026 at 10:15\nSubject: x", (2026, 12, 3)), ("From: Argos\nSent: 03 December 2026 10:15\nTo: me", (2026, 12, 3)),
    ("*From:* Argos\n*Date:* December 3, 2026 at 10:15:00 GMT", (2026, 12, 3)), ("From: Argos\nDate: 2026-12-03 10:15", (2026, 12, 3)), ("From: Argos\nDate: 03/12/2026", (2026, 12, 3)),
    ("Delivery date: 3 December 2026", None), ("From: Argos\nDate: 31 February 2026", None), ("From: Argos\nDate: soon enough", None)])
def test_the_day_of_a_forwarded_mail(head, day):
    from datetime import date

    assert order_lines.forwarded_date(head) == (date(*day) if day else None)


def test_an_order_forwarded_late_keeps_its_day(app):
    then = NOW - timedelta(days=40)
    _read(app, Answer("Argos", "AB12345678", CREAMI), f"From: Argos <a@b.c>\nDate: {then:%d %B %Y} 10:15\nSubject: Your order\norder AB12345678")
    assert _rows(app)[0].bought_at.date() == then.date()


def test_a_big_order_and_a_senseless_one(app):
    _read(app, Answer("Argos", "AB12345678", (CREAMI[0], 600, 1.5)), "order AB12345678")
    assert _held(app)[0][1:] == (600, 1.5)
    with pytest.raises(ValueError):  # the queue keeps it and shows it as unreadable
        _read(app, Answer("Argos", "AB12345679", (CREAMI[0], 100_000, 1.5)), "order AB12345679", n=2)


# ---- found in the second review --------------------------------------------------------------------------------------
def test_the_price_of_two_beside_a_labelled_count(app):
    body = "Order AB12345678\nLEGO Technic Bugatti Tourbillon 42172\nQty: 2 £359.98\nSubtotal £359.98\nDelivery £3.95\nTotal £363.93"
    _read(app, Answer("Argos", "AB12345678", ("LEGO Technic Bugatti Tourbillon 42172", 1, 359.98), goods_total_gbp=359.98, delivery_gbp=3.95, order_total_gbp=363.93), body)
    assert [(q, p) for _, q, p in _held(app)] == [(2, 181.97)]


@pytest.mark.parametrize("price,off,row", [(220.0, 10.0, "Credit card ending 1234 £210.00"), (130.0, 5.0, "Paid by Visa ending 1234 £125.00"), (50.0, 5.0, "Credit card ending 1234 £45.00"),
                                           (20.0, 10.0, "Credit card ending 1234 £10.00")])
def test_a_voucher_is_not_taken_for_a_gift_card(app, price, off, row):
    body = f"Order AB12345678\nLEGO Icons Rivendell 10316\nQty: 1\nSubtotal £{price:.2f}\nDiscount -£{off:.2f}\nTotal £{price - off:.2f}\n{row}"
    _read(app, Answer("Argos", "AB12345678", ("LEGO Icons Rivendell 10316", 1, price), goods_total_gbp=price, discount_gbp=off, order_total_gbp=price - off), body)
    assert [(q, p) for _, q, p in _held(app)] == [(1, price - off)]


def test_forwarded_from_a_phone():
    for signature in ("Sent from my iPhone", "Sent from Outlook for iOS"):
        assert forwarded_date(f"{signature}\n\nBegin forwarded message:\n\nFrom: Argos <a@argos.co.uk>\nDate: 14 November 2026 at 10:15:00 GMT\nSubject: Your order") == date(2026, 11, 14)


def test_the_price_typed_after_the_mail_is_kept(app, client):
    _deal(app, title=CREAMI[0], price=199.0, buy=CREAMI[2])
    _read(app, Answer("Argos", "AB12345678", CREAMI), "order AB12345678")
    said = client.post("/deals/d/bought", data={"quantity_bought": "1", "actual_buy_gbp": "129.00"}).text
    row, = _rows(app)
    assert (row.actual_buy_gbp, row.printed_unit_gbp) == (129.0, CREAMI[2]) and "£129.00 each" in said


@pytest.mark.parametrize("rows", ["Quantity: 2\n£149.00", "Qty: 2\n£149.00 each\n£298.00", "2 @ £149.00\n£298.00", "Qty: 2 £298.00"])
def test_the_price_of_two_read_as_one_however_it_is_printed(app, rows):
    body = f"Order AB12345678\nNinja CREAMi Ice Cream Maker NC300UK\n{rows}\nSubtotal £298.00\nOrder total £298.00"
    _read(app, Answer("Argos", "AB12345678", ("Ninja CREAMi Ice Cream Maker NC300UK", 1, 298.0), goods_total_gbp=298.0, order_total_gbp=298.0), body)
    assert [(q, p) for _, q, p in _held(app)] == [(2, 149.0)]


# ---- the shops of the new lanes ----------------------------------------------------------------------------------------------------
WARHAMMER = """Thank you for your order
Order Number: GWUK-10234567
Order Date: 24/12/2026
Items
Warhammer 40,000: Combat Patrol – Blood Angels
Product code: 99120101999
Qty: 2
£180.00
The Horus Heresy: Ashes of the Imperium (Limited Edition)
Product code: 60040181999
Qty: 1
£60.00
Pre-order – expected 09/01/2027
Subtotal
£240.00
Standard Delivery
£0.00
Order Total
£240.00
"""
WARHAMMER_TABLE = """<html><body><p>Order Number: <b>GW20931</b></p><table><tr><th>Item</th><th>Price</th><th>Quantity</th><th>Total</th></tr>
<tr><td>Space Marines: 10 x Intercessors</td><td>£37.50</td><td>2</td><td>£75.00</td></tr>
<tr><td>Warhammer 40,000 – Leviathan</td><td>£150.00</td><td>1</td><td>£150.00</td></tr></table>
<p>Subtotal: £225.00</p><p>Delivery: £0.00</p><p>Gift card: -£25.00</p><p>Total: £200.00</p></body></html>"""
JELLYCAT = """<html><body><h2>Your order is confirmed</h2><p>Order #JC1045678</p><table>
<tr><td>Amuseables Birthday Cake Bag<br>One Size (28 cm)</td><td>x 2</td><td>£130.00</td></tr>
<tr><td>Bashful Beige Bunny<br>Medium - 31 cm</td><td>x 1</td><td>£25.00</td></tr>
<tr><td>Subtotal</td><td>£155.00</td></tr><tr><td>UK Standard Delivery</td><td>£0.00</td></tr><tr><td>Total</td><td>£155.00</td></tr></table></body></html>"""
WATERSTONES = """Thank you for your order from Waterstones.com
Your order number is 0123456789
Onyx Storm: Waterstones Exclusive Edition (Hardback)
Rebecca Yarros
Quantity: 3
Price: £25.00
You save £5.00
Item total: £60.00
Sub total: £60.00
Delivery: £2.99
Total to pay: £62.99
You have earned 3 Waterstones Plus stamps"""
BOOTS = """<html><body><p>Thanks for your order</p><p>Order number 300123456</p><table>
<tr><td>Jean Paul Gaultier Le Male Elixir Parfum 125ml Gift Set</td><td>Qty 2</td><td>£110.00</td></tr>
<tr><td>Oral-B iO9 Electric Toothbrush Black Onyx</td><td>Qty 1</td><td>£149.99</td></tr>
<tr><td>Items total</td><td>£259.99</td></tr><tr><td>Advantage Card points spent</td><td>-£20.00</td></tr><tr><td>Delivery</td><td>£0.00</td></tr><tr><td>Total</td><td>£239.99</td></tr>
<tr><td>You will collect 959 Advantage Card points worth £9.59</td></tr></table></body></html>"""
POP_MART = """<html><body><h2>Order Confirmation</h2><p>Order No.: POPUK20261224001234</p><table>
<tr><td>THE MONSTERS - Big into Energy Series-Vinyl Plush Pendant Blind Box</td><td>Whole set</td><td>£132.00</td><td>x1</td></tr>
<tr><td>SKULLPANDA Tell Me What You Want Series Figures</td><td>Single box</td><td>£12.00</td><td>x6</td></tr></table>
<p>Subtotal £204.00</p><p>Shipping £0.00</p><p>Total £204.00</p></body></html>"""
CP, ASHES, MARINES, LEVIATHAN = "Warhammer 40,000: Combat Patrol – Blood Angels", "The Horus Heresy: Ashes of the Imperium (Limited Edition)", "Space Marines: 10 x Intercessors", "Warhammer 40,000 – Leviathan"
CAKE, BUNNY, ONYX, ELIXIR, BRUSH = "Amuseables Birthday Cake Bag", "Bashful Beige Bunny Medium - 31 cm", "Onyx Storm: Waterstones Exclusive Edition (Hardback)", "Jean Paul Gaultier Le Male Elixir Parfum 125ml Gift Set", "Oral-B iO9 Electric Toothbrush Black Onyx"
WHOLE_SET, SINGLE = "THE MONSTERS - Big into Energy Series-Vinyl Plush Pendant Blind Box (Whole set)", "SKULLPANDA Tell Me What You Want Series Figures"


@pytest.mark.parametrize("body,shops,number,money_read,reads,held", [
    # as it should be read, the price of both as the price of one, and the quantity missed
    (WARHAMMER, ("Warhammer", "Games Workshop", "warhammer.com"), "GWUK-10234567", {"goods_total_gbp": 240, "order_total_gbp": 240},
     [[(CP, 2, 90.0), (ASHES, 1, 60.0)], [(CP, 2, 180.0), (ASHES, 1, 60.0)], [(CP, 1, 180.0), (ASHES, 1, 60.0)]], [(CP, 2, 90.0), (ASHES, 1, 60.0)]),
    # ... and the ten in the product's name taken for the quantity, in both ways. The gift card is a way of paying
    (WARHAMMER_TABLE, ("Games Workshop", "Warhammer"), "GW20931", {"goods_total_gbp": 225, "discount_gbp": 25, "order_total_gbp": 200},
     [[(MARINES, 2, 37.5), (LEVIATHAN, 1, 150)], [(MARINES, 2, 75), (LEVIATHAN, 1, 150)], [(MARINES, 10, 7.5), (LEVIATHAN, 1, 150)], [(MARINES, 10, 37.5), (LEVIATHAN, 1, 150)]], [(MARINES, 2, 37.5), (LEVIATHAN, 1, 150.0)]),
    # "x 2" and the size on the row below the name
    (JELLYCAT, ("Jellycat", "Jellycat UK"), "JC1045678", {"goods_total_gbp": 155, "order_total_gbp": 155},
     [[(CAKE, 2, 65), (BUNNY, 1, 25)], [(CAKE, 2, 130), (BUNNY, 1, 25)], [(CAKE, 1, 130), (BUNNY, 1, 25)]], [(CAKE, 2, 65.0), (BUNNY, 1, 25.0)]),
    # the list price instead of the price paid, once with a total the reader worked out from it; £2.99 delivery is shared out
    (WATERSTONES, ("Waterstones", "Waterstones.com"), "0123456789", {"goods_total_gbp": 60, "delivery_gbp": 2.99, "order_total_gbp": 62.99},
     [[(ONYX, 3, 20)], [(ONYX, 3, 25)], [(ONYX, 3, 60)], [(ONYX, 1, 60)]], [(ONYX, 3, 21.0)]),
    (WATERSTONES, ("Waterstones",), "0123456789", {"goods_total_gbp": 75, "delivery_gbp": 2.99, "order_total_gbp": 62.99}, [[(ONYX, 3, 25)]], [(ONYX, 3, 21.0)]),
    # Advantage Card points are a way of paying, not £20 off
    (BOOTS, ("Boots", "Boots.com"), "300123456", {"goods_total_gbp": 259.99, "discount_gbp": 20, "order_total_gbp": 239.99},
     [[(ELIXIR, 2, 55), (BRUSH, 1, 149.99)], [(ELIXIR, 2, 110), (BRUSH, 1, 149.99)], [(ELIXIR, 1, 110), (BRUSH, 1, 149.99)]], [(ELIXIR, 2, 55.0), (BRUSH, 1, 149.99)]),
    # "£12.00 x6"
    (POP_MART, ("POP MART", "Pop Mart UK"), "POPUK20261224001234", {"goods_total_gbp": 204, "order_total_gbp": 204},
     [[(WHOLE_SET, 1, 132), (SINGLE, 6, 12)], [(WHOLE_SET, 1, 132), (SINGLE, 1, 12)], [(WHOLE_SET, 1, 132), (SINGLE, 1, 72)], [(WHOLE_SET, 1, 132), (SINGLE, 6, 72)]], [(WHOLE_SET, 1, 132.0), (SINGLE, 6, 12.0)]),
], ids=["warhammer", "games-workshop-table", "jellycat", "waterstones", "waterstones-made-up-total", "boots", "pop-mart"])
def test_receipts_of_the_new_shops(app, client, body, shops, number, money_read, reads, held):
    """Every slip of the reader comes to the same lines, and the next copy adds nothing, whatever the shop is called in it."""
    for start, items in enumerate(reads):
        with app.state.session_factory() as db:
            db.query(LedgerEntry).delete()
            db.commit()
        for n, (shop, source) in enumerate([(s, "email") for s in shops] + [(shops[0], "forwarded"), ("", "email")]):
            again = _read(app, Answer(shop, number, *items, **money_read), body, n=start * 10 + n, source=source)
            assert again.ledger_rows == (0 if n else len(held))
        assert _held(app) == held, items
        assert {r.order_number for r in _rows(app)} == {number}
    assert "do not add up" not in client.get("/settings").text


@pytest.mark.parametrize("row,read,held", [
    ("Skullpanda Figures\n£12.00 x6", (1, 12.0), (6, 12.0)), ("Skullpanda Figures\n£12.00 x 6", (1, 72.0), (6, 12.0)), ("Skullpanda Figures £12.00 × 6", (6, 72.0), (6, 12.0)),
    ("Skullpanda Figures\n6 x £12.00", (1, 12.0), (6, 12.0)), ("Skullpanda Figures 6 x £12.00 £72.00", (1, 72.0), (6, 12.0)),
    # how many are in the box is no quantity
    ("Citadel Paints: 6 x Pots £72.00", (6, 12.0), (1, 72.0)), ("Skullpanda Booster Bundle (6 packs) £72.00", (6, 12.0), (1, 72.0)), ("Space Marines: 6 x Intercessors\nQty: 1\n£72.00", (6, 12.0), (1, 72.0)),
    ("Skullpanda Booster Bundle (6 packs)\nQty: 2\n£36.00", (6, 12.0), (2, 36.0)),
    # ... but six of a pack of six, with the price of one, are six
    ("Skullpanda Booster Bundle (6 packs) £12.00", (6, 12.0), (6, 12.0)), ("Skullpanda Figures\nQty: 6\n£72.00", (6, 12.0), (6, 12.0)),
    # paid in parts: one at £72
    ("Skullpanda Figures £72.00\nPay in 3 x £24.00 with Klarna", (1, 72.0), (1, 72.0)), ("Skullpanda Figures £72.00\n3 x £24.00 interest-free", (1, 72.0), (1, 72.0)),
    # the price before a reduction
    ("Skullpanda Figures\nQty: 6\nRRP £15.00\n£12.00", (6, 15.0), (6, 12.0)), ("Skullpanda Figures\nQty: 6\nWas £15.00 Now £12.00", (6, 15.0), (6, 12.0))])
def test_counts_prices_and_pack_sizes(app, row, read, held):
    title = row.split("\n")[0].split(" £")[0].split(" 6 x £")[0]
    _read(app, Answer("Pop Mart", "PM123456", (title, *read), goods_total_gbp=72.0, order_total_gbp=72.0), f"Order PM123456\n{row}\nSubtotal £72.00\nTotal £72.00")
    assert [(q, p) for _, q, p in _held(app)] == [held]


def test_two_ways_to_add_up_are_no_reason_to_choose_one():
    lines = [Line("Bag", 1, 30.0, prices=(30.0, 20.0)), Line("Bunny", 1, 30.0, at=1, prices=(30.0, 20.0))]
    assert [(line.unit) for line in settle(lines, Totals(goods=50.0))] == [30.0, 30.0]  # which of the two was reduced?
    assert [(line.unit) for line in settle(lines, Totals(goods=40.0))] == [20.0, 20.0]


def _looks(app):
    from app.services import mail_queue

    with app.state.session_factory() as db:
        return [m["subject"] for m in mail_queue.subjects(db, 1)["given_up"] if m["logged"]]


def test_an_order_that_does_not_add_up_is_marked_for_a_look(app, client):
    """Logged as it was read, and named in Settings: a line may have been left out, or a price misread."""
    answer = Answer("Waterstones", "0123456789", (ONYX, 2, 20.0), goods_total_gbp=60.0, order_total_gbp=60.0)
    _read(app, answer, "Order number 0123456789\nOnyx Storm: Waterstones Exclusive Edition (Hardback)\nTotal £60.00", subject="Your Waterstones order")
    assert _held(app) == [(ONYX, 2, 20.0)] and _looks(app) == ["0123456789: the lines come to £40.00, the e-mail says £60.00"]
    page = client.get("/settings").text
    assert "In your ledger, but the prices do not add up. Please check the quantity and price of this order:" in page and "the lines come to £40.00" in page and "by hand:" not in page
    _read(app, answer, "Order number 0123456789\nOnyx Storm\nTotal £60.00", n=2)  # the forwarded copy says it no second time
    assert len(_looks(app)) == 1
    from app.services import mail_queue

    with app.state.session_factory() as db:
        number, = [m["id"] for m in mail_queue.subjects(db, 1)["given_up"]]
    assert client.post("/settings/order-emails/done", data={"ids": str(number)}, follow_redirects=False).status_code == 303
    assert _looks(app) == [] and "do not add up" not in client.get("/settings").text and len(_rows(app)) == 1


@pytest.mark.parametrize("said,text", [
    ({"goods_total_gbp": 40.0, "order_total_gbp": 40.0}, "Total £40.00"), ({}, "nothing about the money"), ({"goods_total_gbp": 40.0, "delivery_gbp": 3.0, "order_total_gbp": 43.0}, "Total £43.00"),
    ({"goods_total_gbp": 40.0, "discount_gbp": 4.0, "order_total_gbp": 36.0}, "Total £36.00"), ({"order_total_gbp": 15.0}, "Paid with gift card £25.00\nTotal £15.00"),
    ({"goods_total_gbp": 40.0, "delivery_gbp": 50.0, "order_total_gbp": 90.0}, "Total £90.00")])  # delivery dearer than the goods is not shared out, but it does add up
def test_an_order_that_adds_up_is_not(app, said, text):
    _read(app, Answer("Waterstones", "0123456789", (ONYX, 2, 20.0), **said), f"Order number 0123456789\n{text}")
    assert _looks(app) == [] and len(_rows(app)) == 1


def test_short_numbers_of_one_shop_with_two_names(app):
    for n, shop in enumerate(("Warhammer", "Games Workshop", "Warhammer.com", "Games Workshop Ltd")):
        _read(app, Answer(shop, "10231", (LEVIATHAN, 1, 150.0)), "Order Number 10231", n=n)
    assert len(_rows(app)) == 1
    _read(app, Answer("Element Games", "10231", (LEVIATHAN, 1, 150.0)), "Order Number 10231", n=9)
    assert len(_rows(app)) == 2


PS5 = "Sony PlayStation 5 Pro Console"


@pytest.mark.parametrize("rows,left_to_pay", [
    ("Qty: 1\n£699.99\nGift card -£500.00\nTotal £199.99", 199.99), ("Qty: 1\n£699.99\nGift card\n-£500.00\nTotal £199.99", 199.99),
    ("Qty: 1\n£699.99\nGift card ending 1111 -£200.00\nGift card ending 2222 -£300.00\nTotal £199.99", 199.99), ("Qty: 1 £699.99 Gift card -£500.00 Total £199.99", 199.99),
    ("Qty: 1\n£699.99\nDeposit paid £10.00\nTotal £10.00", 10.0), ("Qty: 1\n£699.99\nPoints used -£40.00\nYou pay £659.99", 659.99),
])
def test_what_was_left_to_pay_is_not_the_price(app, rows, left_to_pay):
    """The confirmation, and then the dispatch e-mail without a subtotal: one console at what it cost."""
    answer = Answer("Argos", "0123456789", (PS5, 1, 699.99), order_total_gbp=left_to_pay)
    _read(app, answer, f"Order number 0123456789\n{PS5}\n{rows}")
    assert _held(app) == [(PS5, 1, 699.99)] and (left_to_pay == 10.0 or _looks(app) == [])
    _read(app, Answer("Argos", "0123456789", (PS5, 1, 699.99), order_total_gbp=699.99), f"Order number 0123456789\n{PS5} £699.99\nTotal £699.99", n=2)
    assert _held(app) == [(PS5, 1, 699.99)]


@pytest.mark.parametrize("rows", [
    " £699.99\nPaid with PayPal\n3 x £233.33\nTotal £699.99", "\n£699.99\n3 x £233.33\nTotal £699.99", " £699.99\nTotal £699.99\n£233.33 x 3", " £699.99\n3 x £233.33\nPay in 3 with Klarna\nTotal £699.99",
])
def test_paying_in_parts_is_one_console(app, rows):
    _read(app, Answer("Argos", "0123456789", (PS5, 1, 699.99), order_total_gbp=699.99), f"Order 0123456789\n{PS5} £699.99\nTotal £699.99")
    _read(app, Answer("Argos", "0123456789", (PS5, 1, 699.99), order_total_gbp=699.99), f"Order 0123456789\n{PS5}{rows}", n=2)
    assert _held(app) == [(PS5, 1, 699.99)]


def test_six_paid_with_paypal_are_six(app):
    _read(app, Answer("Pop Mart", "PM123456", ("Skullpanda Figures", 1, 72.0), order_total_gbp=72.0), "Order PM123456\nSkullpanda Figures\n6 x £12.00\nPaid with PayPal\nTotal £72.00")
    assert _held(app) == [("Skullpanda Figures", 6, 12.0)]


def test_shark_and_ninja_are_one_shop_for_an_order_number(app):
    for n, shop in enumerate(("Ninja", "SharkNinja", "ninjakitchen.co.uk")):
        _read(app, Answer(shop, "SN1234567", ("Ninja Creami NC300UK", 1, 149)), "order SN1234567", n=n)
    assert _held(app) == [("Ninja Creami NC300UK", 1, 149.0)]
