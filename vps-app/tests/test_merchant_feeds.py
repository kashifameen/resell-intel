"""24 Dec 2026, phase 3 of the v2 upgrades: official affiliate product files (Awin CSV and JSON)."""

from __future__ import annotations

import asyncio
import csv
import gzip
import io
import json
import logging
import time
import zipfile
from types import SimpleNamespace

import httpx
import pytest

from app.models import User, WatchItem
from app.services.integrations import save_integrations
from app.services.merchant_feeds import FeedError, MerchantFeeds, feed_urls, read_product, read_rows
from app.services.price_history import PriceHistory
from app.services.search_guard import SearchGuard, is_strict
from app.services.watchlist import Watchlist
from conftest import login
from test_shops_and_auto_watch import comps, guard  # noqa: F401

KEY = "0123456789abcdefsecret"
FEED = f"https://productdata.awin.com/datafeed/download/apikey/{KEY}/language/en/fid/123,456/columns/aw_deep_link,product_name/format/csv/compression/gzip/"
COLUMNS = ["aw_deep_link", "product_name", "aw_product_id", "merchant_image_url", "description", "merchant_category", "search_price", "merchant_name",
           "currency", "in_stock", "rrp_price", "merchant_deep_link"]
RIVENDELL = "LEGO Icons Rivendell 10316"


def row(title=RIVENDELL, price="280.00", host="www.argos.co.uk", number=1, **kw):
    return {"aw_deep_link": f"https://www.awin1.com/pclick.php?p={number}&a=1&m=2", "product_name": title, "aw_product_id": str(number), "merchant_image_url": f"https://{host}/i/{number}.jpg",
            "description": 'Line one,\nline "two"', "merchant_category": "Toys", "search_price": price, "merchant_name": "Argos", "currency": "GBP", "in_stock": "1",
            "rrp_price": "", "merchant_deep_link": f"https://{host}/product/{number}?utm_source=awin&awc=9_1&colour=red", **kw}


def packed(*rows, delimiter=","):
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, delimiter=delimiter)
    writer.writeheader()
    writer.writerows(rows)
    return gzip.compress(out.getvalue().encode())


# ---- the file ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("pack", ["gzip", "plain", "zip", "pipes", "bom", "json", "json lines", "json lines gzip", "json in an object"])
def test_every_way_the_networks_pack_a_file(pack):
    rows = [row(number=1), row(number=2, title="Pokémon ETB")]
    data = {
        "gzip": lambda: packed(*rows), "plain": lambda: gzip.decompress(packed(*rows)), "pipes": lambda: packed(*rows, delimiter="|"),
        "bom": lambda: b"\xef\xbb\xbf" + gzip.decompress(packed(*rows)), "json": lambda: json.dumps(rows, indent=1).encode(),
        "json lines": lambda: "\n".join(map(json.dumps, rows)).encode(), "json lines gzip": lambda: gzip.compress("\n".join(map(json.dumps, rows)).encode()),
        "json in an object": lambda: json.dumps({"products": rows}).encode(),
    }
    if pack == "zip":
        file = io.BytesIO()
        with zipfile.ZipFile(file, "w") as z:
            z.writestr("datafeed.csv", gzip.decompress(packed(*rows)))
        file.seek(0)
    else:
        file = io.BytesIO(data[pack]())
    got = list(read_rows(file))
    assert [r["product_name"] for r in got] == [RIVENDELL, "Pokémon ETB"] and got[0]["search_price"] == "280.00"


@pytest.mark.parametrize("data,why", [
    (b"<html>Please log in</html>", "not a product file"), (b"", "not a product file"), (b"id,colour\n1,red\n", "no product name"),
    (packed(*[row(number=n) for n in range(200)])[:300], "damaged"), (b"PK\x03\x04nonsense", "damaged"), (b"[{\"title\": ", "not valid JSON"),
    (b"product_name,search_price\n" + b"x" * 1_100_000, "too big"),
])
def test_a_file_that_is_not_one(data, why):
    with pytest.raises(FeedError, match=why):
        list(read_rows(io.BytesIO(data)))


def test_a_broken_line_is_not_the_end_of_the_file():
    text = "product_name,search_price\nA,1\nB,2,3\n\"" + "x" * 200_000 + "\",3\nD,4\n"
    assert [r["product_name"] for r in read_rows(io.BytesIO(text.encode()))][-1] == "D"


# ---- one product ---------------------------------------------------------------------------------------------------
def test_a_product_is_read_with_the_shops_own_link():
    p = read_product(row(rrp_price="429.99"))
    assert p["url"] == "https://www.argos.co.uk/product/1?colour=red" and p["shop"] == "Argos"  # no tracking, and not through the network
    assert (p["title"], p["price"], p["was"], p["available"]) == (RIVENDELL, 280.0, 429.99, True)
    google = {"title": "LEGO 10316", "link": "https://www.very.co.uk/p/1.prd", "price": "429.99 GBP", "sale_price": "1,299.00 GBP", "availability": "in stock", "condition": "new"}
    assert read_product(google)["price"] == 429.99
    p = read_product({**google, "sale_price": "299.99 GBP"})
    assert (p["price"], p["was"], p["shop"]) == (299.99, 429.99, "Very")
    through = row(merchant_deep_link="", aw_deep_link="https://www.awin1.com/cread.php?awinmid=1&ued=https%3A%2F%2Fwww.currys.co.uk%2Fproducts%2Fx-1.html")
    assert read_product(through)["url"] == "https://www.currys.co.uk/products/x-1.html"
    assert read_product(row(stock_quantity="0"))["available"]  # "in_stock" says yes; this column is often just empty


@pytest.mark.parametrize("change,why", [
    ({"in_stock": "0"}, "out of stock"), ({"in_stock": "no"}, "out of stock"), ({"currency": "EUR"}, "not in pounds"), ({"search_price": "€280.00", "currency": ""}, "not in pounds"),
    ({"search_price": "280.00 USD", "currency": ""}, "not in pounds"), ({"search_price": ""}, "no price"), ({"search_price": "4.99"}, "too cheap"), ({"search_price": "1,999.00"}, "too dear"),
    ({"condition": "Refurbished"}, "not new"), ({"condition": "used"}, "not new"), ({"product_name": "Sony WH-1000XM5 (Refurbished)"}, "not new"), ({"product_name": ""}, "no name"),
    ({"merchant_deep_link": ""}, "no shop link"), ({"merchant_deep_link": "javascript:alert(1)"}, "no shop link"), ({"merchant_deep_link": "http://127.0.0.1/admin"}, "no shop link"),
])
def test_what_does_not_count(change, why):
    assert why in read_product(row(**change))


def test_only_https_addresses_are_read():
    assert feed_urls(f"{FEED}\n {FEED} http://a.example/x https://localhost/feed https://10.0.0.1/f ftp://x https://b.example/f?key=1,2") == [FEED, "https://b.example/f?key=1,2"]


# ---- into the app --------------------------------------------------------------------------------------------------
@pytest.fixture()
def feeds(app, guard, tmp_path):  # noqa: F811
    settings = app.state.settings
    settings.affiliate_feeds_enabled, settings.affiliate_feed_urls, settings.version_file_path = True, FEED, str(tmp_path / "version.json")
    asked, sent, told = [], [], []

    def answer(request):
        asked.append(request)
        return feeds.answer(request) if callable(feeds.answer) else httpx.Response(200, content=feeds.answer, headers={"ETag": '"1"'})

    async def handle(payload):
        sent.append(payload)
        return {"status": "queued"}

    async def notify(hit):
        told.append(hit)
        return True

    def make():
        feeds = MerchantFeeds(settings, app.state.session_factory, handle, history, guard, watchlist=Watchlist(app.state.session_factory, notify=notify),
                              http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
        feeds.asked, feeds.sent, feeds.told, feeds.make, feeds.history = asked, sent, told, make, history
        return feeds

    history = PriceHistory(app.state.session_factory)
    for shop, price in (("Smyths", 429.99), ("John Lewis", 419.99), ("Very", 425.0)):  # what the other shops ask
        history.observe_shop(shop, [{"title": RIVENDELL, "price": price, "url": f"https://www.{shop.replace(' ', '').lower()}.co.uk/p/1", "was": None}])
    feeds = make()
    return feeds


def run(feeds, *rows, **kw):
    if rows:
        feeds.answer = packed(*rows)
    for state in feeds.feeds.values():
        state["due"] = 0
    asyncio.run(feeds.run_once())


def test_a_price_far_under_the_other_shops_goes_to_the_search_queue(feeds):
    run(feeds, row(), row("LEGO Icons Barad-dur 10333", "399.99", number=2), row("Russell Hobbs Kettle Black", "29.99", number=3), row("A3 Paper", "3.00", number=4))
    payload, = feeds.sent
    embed = payload.embeds[0]
    assert embed.title == RIVENDELL and embed.url == "https://www.argos.co.uk/product/1?colour=red" and embed.fields[-1].value == "Argos"
    assert "34% under" in embed.description and "product feed" in embed.description
    assert payload.channel_name == "shop-merchant-feeds-price-drop" and is_strict(payload.channel_name)  # counted and capped like a shop
    status = feeds.status()
    assert status["feeds"][0]["rows"] == 4 and status["feeds"][0]["kept"] == 2 and status["feeds"][0]["left_out"] == {"nothing to compare it with": 1, "too cheap or too dear": 1}
    run(feeds, row())
    assert len(feeds.sent) == 1  # the same price again is no news


def test_nothing_is_read_when_it_is_off_or_not_due(feeds):
    feeds.answer = packed(row())
    feeds.settings.affiliate_feeds_enabled = False
    asyncio.run(feeds.run_once())
    feeds.settings.affiliate_feeds_enabled, feeds.settings.affiliate_feed_urls = True, ""
    asyncio.run(feeds.run_once())
    assert feeds.asked == []
    feeds.settings.affiliate_feed_urls = FEED
    asyncio.run(feeds.run_once())
    asyncio.run(feeds.run_once())
    assert len(feeds.asked) == 1 and "affiliate-feed-reader" in feeds.asked[0].headers["user-agent"]


def test_finds_wait_for_the_search_guard_and_never_go_round_it(feeds, guard, monkeypatch):  # noqa: F811
    monkeypatch.setattr(guard, "room", lambda channel: 0)
    run(feeds, row())
    assert feeds.sent == [] and len(feeds.waiting) == 1
    asyncio.run(feeds.run_once())
    assert feeds.sent == []
    after = feeds.make()  # an update in between
    monkeypatch.setattr(guard, "room", lambda channel: 1)
    asyncio.run(after.send_waiting())
    assert len(feeds.sent) == 1 and after.waiting == {}
    asyncio.run(after.send_waiting())
    assert after.put_back(["https://argos.co.uk/product/1"]) and len(after.waiting) == 1  # its search was refused
    asyncio.run(after.send_waiting())
    after.finished(["https://argos.co.uk/product/1"])
    assert after.out == {} and not after.put_back(["https://argos.co.uk/product/1"])


def test_the_guard_holds_the_feeds_to_a_shops_share(app, guard):  # noqa: F811
    channel = "shop-merchant-feeds-price-drop"
    allowed = sum(not guard.spend(channel, f"LEGO Icons Set {10300 + n}") for n in range(20))
    assert allowed == app.state.settings.shop_search_cap and guard.is_held(channel) and SearchGuard.today(guard, channel) == allowed


def test_a_find_that_sold_out_or_got_dearer_is_dropped(feeds, guard, monkeypatch):  # noqa: F811
    monkeypatch.setattr(guard, "room", lambda channel: 0)
    run(feeds, row())
    run(feeds, row(price="420.00"))
    assert feeds.waiting == {}
    feeds.history.observe_shop("Smyths", [])


def test_a_watched_product_is_told_without_a_search(app, feeds):
    with app.state.session_factory() as db:
        user = db.query(User).first().id
        db.add_all([WatchItem(user_id=user, kind="keyword", term="dyson airwrap", target_price_gbp=320.0), WatchItem(user_id=user, kind="keyword", term="lego")])
        db.commit()
    run(feeds, row("Dyson Airwrap Origin Hair Styler", "299.99", number=5), row("LEGO Icons Barad-dur 10333", "399.99", number=2))
    assert [h.title for h in feeds.told] == ["Dyson Airwrap Origin Hair Styler"]  # "anything LEGO" does not get a whole file at once
    run(feeds, row("Dyson Airwrap Origin Hair Styler", "299.99", number=5), row("LEGO Icons Barad-dur 10333", "399.99", number=2), row("LEGO Icons Eiffel Tower 10307", "499.99", number=6))
    assert [h.title for h in feeds.told][1:] == ["LEGO Icons Eiffel Tower 10307"]


@pytest.mark.parametrize("answer,said", [
    (lambda r: httpx.Response(403), "answered 403: check the address and its key"), (lambda r: httpx.Response(200, text="<html>Error</html>"), "not a product file"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError(f"cannot reach {r.url}")), "could not be fetched (ConnectError)"),
])
def test_a_feed_that_fails_says_so_and_never_shows_its_key(feeds, caplog, answer, said):
    caplog.set_level(logging.DEBUG)
    feeds.answer = answer
    asyncio.run(feeds.run_once())
    assert said in feeds.status()["feeds"][0]["error"]
    assert KEY not in caplog.text + json.dumps(feeds.status()) + feeds.path.read_text()
    feeds.answer = packed(row())
    asyncio.run(feeds.run_once())
    assert len(feeds.asked) == 1  # not again until it is due


def test_a_file_that_has_not_changed_is_not_read_again(feeds):
    run(feeds, row())
    feeds.answer = lambda r: httpx.Response(304) if r.headers.get("if-none-match") == '"1"' else httpx.Response(500)
    run(feeds)
    assert feeds.stats["unchanged"] == 1 and not feeds.status()["feeds"][0].get("error")


def test_a_file_that_is_too_big_is_left(feeds):
    feeds.settings.affiliate_feed_max_mb = 0
    run(feeds, row())
    assert "bigger than" in feeds.status()["feeds"][0]["error"] and feeds.sent == []


def test_the_whole_way_through_the_app(app, feeds, monkeypatch):
    """The find enters the app the way a shop's listing does, and is refused twice as a repeat."""
    from app.routers.ingest import handle_payload

    queued = []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    feeds.handle = lambda payload: handle_payload(app, payload)
    run(feeds, row())
    lead, = queued
    assert lead.channel_name == "shop-merchant-feeds-price-drop" and RIVENDELL in lead.unified_text and len(feeds.out) == 1


def test_settings_keep_the_address_secret(app, client):
    page = login(client).get("/settings/integrations").text
    assert "Affiliate product feed addresses" in page and "affiliate_feeds_enabled" in page
    save_integrations(app.state.session_factory, app.state.settings, {"affiliate_feed_urls": FEED}, set())
    app.state.settings.affiliate_feed_urls = FEED
    assert KEY not in client.get("/settings/integrations").text and KEY not in client.get("/health").text and KEY not in client.get("/settings").text
    assert app.state.worker_pool.merchant_feeds is app.state.merchant_feeds


def test_twenty_thousand_products_do_not_hold_up_the_app(feeds):
    line = lambda n: row(f"Steelcraft Storage Unit Model {n}", "49.99", number=n)  # noqa: E731
    feeds.answer = packed(*[line(n) for n in range(20_000)], row(number=99_999))
    longest = SimpleNamespace(gap=0.0)

    async def beat():
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.01)
            longest.gap = max(longest.gap, time.monotonic() - before)

    async def both():
        ticking = asyncio.create_task(beat())
        await feeds.run_once()
        ticking.cancel()

    started = time.monotonic()
    asyncio.run(both())
    assert len(feeds.sent) == 1 and time.monotonic() - started < 60 and longest.gap < 1.5
    print("took", round(time.monotonic() - started, 1), "longest pause", round(longest.gap, 3))
