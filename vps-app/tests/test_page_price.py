"""The card says what its page asks now (services/page_price.py). It only says so: nothing is hidden, sent or searched for."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, PagePrice, PricePoint, SeenLead
from app.services.page_price import PagePrices
from tests.test_one_card import ETB, ETB_URL, NOW, _add, _card, _deal, _ids


def _winner(app, **kw):
    kw = {"title": ETB, "url": ETB_URL, "shop": "Argos", "category": "trading_cards", "net": 35.0, "sold": 110.0, "price": 49.99, "hours": 3, **kw}
    _add(app, _deal("w", **kw))


def _line(app, deal_id: str = "w") -> str:
    page = TestClient(app).get("/").text
    assert _ids(page) == [deal_id]  # whatever was read, the deal is still there
    found = re.search(r"<p data-page-now[^>]*>(.*?)</p>", _card(page, deal_id))
    return found[1] if found else ""


def _send(app, price: str, *, url: str = ETB_URL, title: str = ETB, channel: str = "pokemon-restocks", hours: float = 0) -> dict:
    return TestClient(app).post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json={
        "guild_name": "g", "channel_id": channel, "channel_name": channel, "content": "", "timestamp": (NOW - timedelta(hours=hours)).isoformat(),
        "embeds": [{"title": title, "url": url, "description": f"Price: £{price}"}]}).json()


def test_a_dearer_price_is_on_the_card_with_what_is_left(app):
    _winner(app)
    prices = PagePrices(app.state.session_factory)
    assert prices.note(ETB_URL, ETB, 64.99) and prices.stats == {"noted": 1}
    assert re.fullmatch(r"Now £64\.99 on this page, seen (?:just now|1m ago): £20\.00 profit\.", _line(app))
    assert prices.note(ETB_URL, ETB, 94.99) and _line(app).endswith("no profit at that price.")
    assert prices.note(ETB_URL, ETB, 44.99) and "Now £44.99" in _line(app) and "£40.00 profit" in _line(app)
    assert prices.note(ETB_URL, ETB, 49.99) and _line(app) == ""  # back at its price: nothing to say
    with app.state.session_factory() as db:
        assert db.query(PagePrice).count() == 1  # one row a page, however often it is posted


def test_a_repeat_within_the_day_puts_the_new_price_on_the_card_and_changes_nothing_else(app):
    """£49.99, £94.99, £49.99 within hours: the reviewers' case. The winner stays, and no deal, alert or price point comes of it."""
    _winner(app)
    assert _send(app, "49.99")["status"] == "queued"
    with app.state.session_factory() as db:
        before = db.query(Deal).count(), db.query(PricePoint).count(), db.query(SeenLead).count()
    assert _send(app, "94.99")["reason"] == "duplicate_24h" and "Now £94.99" in _line(app)
    assert _send(app, "59.99", channel="argos-deals")["reason"] == "duplicate_24h" and "Now £59.99" in _line(app)
    assert _send(app, "49.99")["reason"] == "duplicate_24h" and _line(app) == ""
    with app.state.session_factory() as db:
        assert (db.query(Deal).count(), db.query(PricePoint).count(), db.query(SeenLead).count()) == before


@pytest.mark.parametrize(("url", "title", "price"), [
    ("https://www.argos.co.uk/product/7654321", ETB, 94.99),  # another page
    (ETB_URL, "Pokemon TCG Prismatic Evolutions Booster Bundle", 24.99),  # another product on the page
    (ETB_URL, ETB, 50.29),  # pennies
    (ETB_URL, ETB, 5.0), (ETB_URL, ETB, 499.9),  # a deposit, a case of ten
    ("", ETB, 94.99), (ETB_URL, ETB, 0), (ETB_URL, ETB, None),
])
def test_what_is_not_this_products_new_price_is_not_said(app, url, title, price):
    _winner(app)
    PagePrices(app.state.session_factory).note(url, title, price)
    assert _line(app) == ""


def test_another_version_of_the_page_is_another_page(app):
    page = "https://cardshop.co.uk/products/topps-chrome-pl"
    _winner(app, url=f"{page}?variant=11", shop="Card Shop")
    prices = PagePrices(app.state.session_factory)
    assert not prices.note(f"{page}?variant=12", ETB, 94.99) and not prices.note(page, ETB, 94.99) and _line(app) == ""
    assert prices.note(f"{page}?utm_source=x&variant=11", ETB, 54.99) and "Now £54.99" in _line(app)


@pytest.mark.parametrize(("deal", "price", "said"), [
    ({"title": f"{ETB} - With Voucher"}, 64.99, False), ({"title": f"{ETB} - With Voucher"}, 44.99, True),
    ({"price": 63.70}, 91.00, False), ({"price": 63.70}, 80.00, True),  # £63.70 is £91 with the 30% code: that is no new price
])
def test_the_price_before_the_voucher_is_no_new_price(app, deal, price, said):
    _winner(app, **deal)
    PagePrices(app.state.session_factory).note(ETB_URL, ETB, price)
    assert bool(_line(app)) is said


def test_a_voucher_named_only_in_the_post_counts_too(app):
    _winner(app)
    with app.state.session_factory() as db:
        db.get(Deal, "w").raw_text = "Price: £49.99\nApply the 40% voucher on the page"
        db.commit()
    PagePrices(app.state.session_factory).note(ETB_URL, ETB, 83.0)
    assert _line(app) == ""


def test_a_price_read_before_the_post_is_old_news(app):
    _winner(app)
    PagePrices(app.state.session_factory).note(ETB_URL, ETB, 94.99, when=NOW - timedelta(hours=9))
    assert _line(app) == ""


def test_only_pages_on_the_feed_are_noted_and_old_ones_go(app):
    _winner(app, link_status="expired")
    prices = PagePrices(app.state.session_factory)
    assert not prices.note(ETB_URL, ETB, 64.99)
    with app.state.session_factory() as db:
        db.get(Deal, "w").link_status = "live"
        db.add(PagePrice(key="old", title="x", price_gbp=1, seen_at=NOW - timedelta(days=31)))
        db.commit()
    prices._looked = float("-inf")
    assert prices.note(ETB_URL, ETB, 64.99)
    with app.state.session_factory() as db:
        assert [row.price_gbp for row in db.query(PagePrice)] == [64.99]


def test_the_card_drawn_anew_after_a_click_says_it_too(app, client):
    _winner(app)
    PagePrices(app.state.session_factory).note(ETB_URL, ETB, 64.99)
    assert "Now £64.99 on this page" in client.post("/deals/w/status", data={"status": "watching"}).text


def test_a_post_that_comes_in_late_does_not_overwrite_a_newer_price(app):
    """After a lost connection the forwarder sends the posts of the last hours, channel by channel."""
    _winner(app, hours=8)
    _send(app, "49.99", hours=7)
    _send(app, "59.99", hours=1)
    assert "Now £59.99 on this page, seen 1h ago" in _line(app)
    _send(app, "94.99", hours=5, channel="argos-deals")
    assert "Now £59.99 on this page, seen 1h ago" in _line(app)


@pytest.mark.parametrize(("title", "asked", "price"), [(ETB, 91.00, 63.70), (f"{ETB} - With Voucher", 91.00, 70.00)])
def test_a_lower_price_that_needs_a_code_is_said_with_the_code(app, title, asked, price):
    _winner(app, price=asked)
    PagePrices(app.state.session_factory).note(ETB_URL, title, price)
    assert f"Now £{price:.2f} on this page with a code, seen" in _line(app)
