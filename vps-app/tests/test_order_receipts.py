"""Order e-mails laid out like those of UK shops, all invented: no real order, name or address.

The reader is an AI, so what is tested is everything around it: what it gets to see, and what is made of its usual slips, such as the
price of a whole line given as the price of one, a missed "Qty: 2", or a shop named in another way in the next e-mail.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import pytest

from app.models import LedgerEntry
from app.services import order_lines
from app.services.inbound_mail import message_text
from app.services.order_importer import READER_SEES, InboundEmail, OrderEmailExtractor, html_to_text, import_email
from app.services.order_lines import Line, beside, money, off, order_number, settle, units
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
    {"order_number": "ZZ1"}, {"user_id": 1, "source": "email"}, {"quantity_bought": 2, "sold_at": NOW, "actual_sell_gbp": 200.0}])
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
    return [(line.title, line.quantity, line.unit) for line in settle([Line(*line) for line in lines], **totals)]


def test_the_totals_settle_it():
    assert _settled(("LEGO 75367", 2, 399.99), goods=799.98) == [("LEGO 75367", 2, 399.99)]
    assert _settled(("LEGO 75367", 2, 799.98), goods=799.98) == [("LEGO 75367", 2, 399.99)]
    assert _settled(("LEGO 75367", 2, 799.98), total=803.93, delivery=3.95) == [("LEGO 75367", 2, 401.97)]  # no subtotal printed
    assert _settled(("2 x LEGO 75367", 1, 799.98), goods=799.98) == [("LEGO 75367", 2, 399.99)]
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
    assert "£399.99" in message_text(_message("Your e-mail program cannot show this message. View it in your browser.", page))
    assert message_text(_message("LEGO 75367 £399.99 (plain)", page)).strip().endswith("(plain)")
    assert message_text(_message("Confirmation code: 123456", "<p>code</p>")).strip() == "Confirmation code: 123456"
    assert message_text(_message(None, page)) == "LEGO 75367\n£399.99" and message_text(_message(None, "<p>https://mail.example/confirm/abcdefghijkl</p>")) == "https://mail.example/confirm/abcdefghijkl"


def test_made_up_mails_are_read_quickly():
    import time

    nasty = ["<" * 200_000, "<td" * 60_000, "<!--" * 50_000, "https://" * 30_000, "order " * 40_000, "x " * 100_000, "2 £1.00 " * 30_000, "sub total " * 25_000, " " * 200_000, "qty " * 60_000]
    for text in nasty:
        start = time.perf_counter()
        plain = order_lines.tidy(html_to_text(text))[:20_000]
        order_number("", plain), order_lines.subtotal_in(plain), beside(plain, [Line("LEGO 75367 Venator", 1, 1)] * 20)
        assert time.perf_counter() - start < 2, text[:10]
