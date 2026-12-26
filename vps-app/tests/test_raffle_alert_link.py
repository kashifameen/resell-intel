"""The user, 25 Dec: "I got a notification for duskblood but when I clicked onto it, it went nowhere"."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Raffle
from app.services import notifier

SHOP = "https://www.thegamecollection.net/products/the-duskbloods-collectors-edition-switch-2"


@pytest.fixture()
def app(test_settings):
    app = create_app(test_settings)
    with app.state.session_factory() as db:
        for i, name in (("other", "Metro 2039 CE"), ("dusk", "The Duskbloods - Collector's Edition (Switch 2)")):
            db.add(Raffle(id=i, title=name, source="radar", valuation_state="valued", recommendation="enter", release_date="2027-03-18", entry_url=SHOP,
                          retail_price_gbp=150, est_resale_low_gbp=215, est_resale_high_gbp=260, est_profit_gbp=31, hype="medium"))
        db.commit()
    return app


def _alert(app, monkeypatch, kind=""):
    sent = []

    async def post(client, url, body, headers, links):
        sent.append(headers)
        return httpx.Response(200)

    monkeypatch.setattr(notifier, "_post_ntfy", post)
    with app.state.session_factory() as db:
        raffle = db.get(Raffle, "dusk")
    assert asyncio.run(app.state.raffle_scanner.notify(raffle, kind=kind))
    return sent[0]


def test_a_tap_opens_that_release_and_not_the_top_of_the_list(app, monkeypatch):
    headers = _alert(app, monkeypatch)
    assert headers["Click"] == "https://deals.kashjelly.vip/raffles?show=dusk#raffle-dusk"
    assert headers["Actions"] == f"view, Open shop page, {SHOP}"
    page = TestClient(app).get(headers["Click"].removeprefix("https://deals.kashjelly.vip")).text
    assert page.count('id="raffle-dusk"') == 1 and page.count("data-shown") == 1 and "data-show-gone" not in page
    assert "data-shown" in page[page.index('id="raffle-dusk"'):][:200]


def test_a_pre_order_that_is_open_opens_it_here_with_the_shop_on_a_button(app, monkeypatch):
    """Until 26 Dec it opened the shop: "make every push notification deep-link straight to that item in the web app"."""
    headers = _alert(app, monkeypatch, "preorder")
    assert headers["Click"].endswith("/raffles?show=dusk#raffle-dusk") and headers["Actions"] == f"view, Open shop page, {SHOP}"


def test_one_that_closed_since_says_so(app):
    with app.state.session_factory() as db:
        db.get(Raffle, "dusk").closes_at = datetime.now(timezone.utc) - timedelta(hours=1)
        db.commit()
    client = TestClient(app)
    page = client.get("/raffles?show=dusk").text
    assert "has closed or is no longer listed" in page and page.count('id="raffle-dusk"') == 1 and "data-over" in page  # and what it was is still there
    assert 'id="raffle-dusk"' not in client.get("/raffles").text
    assert "data-show-gone" in client.get('/raffles?show="><script>x').text and "<script>x" not in client.get('/raffles?show="><script>x').text
    assert "data-show-gone" not in client.get("/raffles").text
