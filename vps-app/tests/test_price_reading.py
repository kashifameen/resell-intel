"""Prices as different channels write them, and the per-channel record of the ones we could not read."""
import pytest

from app.services.fast_price import read_plain_post
from app.services.monitor_embed import read_monitor_post
from app.services.worker import ChannelActivity

UK = "https://www.argos.co.uk/product/1"


@pytest.mark.parametrize("line,price,was", [
    ("**Price:** £12.50", 12.5, None),
    ("💷 Price (inc VAT): £12", 12, None),
    ("Description: Price: 12.99 GBP", 12.99, None),
    ("Price\n£12.99", 12.99, None),
    ("Price: ~~£20.00~~ £12.00", 12, 20),
    ("Price: £20.00 → £12.00", 12, 20),
    ("Retail Price: £1,049.99", 1049.99, None),
    ("Price: 44.99", 44.99, None),
    ("Price: £12.99\nWas: £20", 12.99, 20),
    ("Price: 44.99 EUR", None, None),
    ("Price: 44.99€", None, None),
    ("Price: $44.99", None, None),
    ("Old Price: £20", None, 20),
    ("Price drop: £5", None, None),
    ("Price: £12.99 to £19.99", 19.99, 12.99),  # a range: the dearer one, never the cheaper
])
def test_price_styles(line, price, was):
    post = read_monitor_post(f"[Embed 1]\nTitle: Some Lego Thing\nURL: {UK}\n{line}")
    assert (post.price, post.was_price) == (price, was)


def test_a_bare_number_needs_a_uk_shop():
    assert read_monitor_post("Title: A thing\nURL: https://www.shop.com/products/a\nPrice: 44.99").price is None


@pytest.mark.parametrize("text,price", [
    ("Lego Millennium Falcon Set 34.99 GBP", 34.99), ("Lego Millennium Falcon Set £35 plus £3.99 delivery", 35),
    ("Lego Millennium Falcon Set save £50", None), ("Lego Millennium Falcon Set £10 off", None),
    ("Lego Millennium Falcon Set £35 or £40", None),
])
def test_typed_posts(text, price):
    post = read_plain_post(f"{text} {UK}", [UK])
    assert (post.price if post else None) == price


def test_unread_prices_are_kept_per_channel():
    log = ChannelActivity()
    log.note_price("1", "a", f"[Embed 1]\nTitle: Thing\nURL: {UK}\nPrice: £5", [UK])
    for _ in range(2):
        log.note_price("1", "a", "[Embed 1]\nTitle: Thing\nKostet 5.99 https://x.example/1.99", [])
    log.note_price("1", "a", "[Embed 1]\nTitle: Thing", [])
    assert dict(log.counts["1"]) == {"price_read": 1, "price_missed": 2, "price_not_in_post": 1}
    assert log.missed_prices["1"] == [["Kostet 5.99 …"]]
