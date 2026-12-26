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
    (b"product_name,search_price\n" + b"x" * 1_100_000, "too big"), (b"product_name,search_price\rA,1\rB,2\r", "cannot be read"),
])
def test_a_file_that_is_not_one(data, why):
    with pytest.raises(FeedError, match=why):
        list(read_rows(io.BytesIO(data)))


def test_a_json_array_on_one_line_and_lines_with_lists_in_them():
    many = [{**row(number=n), "description": "x" * 400} for n in range(3000)]
    assert len(list(read_rows(io.BytesIO(json.dumps(many).encode())))) == 3000
    google = [{"title": f"LEGO {n}", "price": "20.00 GBP", "shipping": [{"country": "GB", "price": "3.95 GBP"}]} for n in range(3)]
    assert len(list(read_rows(io.BytesIO("\n".join(map(json.dumps, google)).encode())))) == 3


def test_a_damaged_gzip_is_an_error_and_no_crash():
    import random

    dice, whole = random.Random(5), packed(*[row(number=n) for n in range(400)])
    for _ in range(60):
        bad = bytearray(whole)
        for _ in range(3):
            bad[dice.randrange(12, len(bad))] = dice.randrange(256)
        try:
            list(read_rows(io.BytesIO(bytes(bad))))
        except FeedError:
            pass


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
    ({"currency": "EUR"}, "not in pounds"), ({"search_price": "€280.00", "currency": ""}, "not in pounds"),
    ({"search_price": "280.00 USD", "currency": ""}, "not in pounds"), ({"search_price": "EUR280.00", "currency": ""}, "not in pounds"), ({"search_price": "280.00EUR", "currency": ""}, "not in pounds"),
    ({"search_price": "280,00 kr", "currency": ""}, "not in pounds"), ({"currency": "Euro"}, "not in pounds"), ({"product_name": "Dyson Airwrap (Grade A)"}, "not new"),
    ({"product_name": "Dyson Airwrap - Like New"}, "not new"), ({"merchant_category": "Refurbished > Hair"}, "not new"), ({"search_price": ""}, "no price"), ({"search_price": "4.99"}, "too cheap"), ({"search_price": "1,999.00"}, "too dear"),
    ({"condition": "Refurbished"}, "not new"), ({"condition": "used"}, "not new"), ({"product_name": "Sony WH-1000XM5 (Refurbished)"}, "not new"), ({"product_name": ""}, "no name"),
    ({"merchant_deep_link": ""}, "no shop link"), ({"merchant_deep_link": "javascript:alert(1)"}, "no shop link"), ({"merchant_deep_link": "http://127.0.0.1/admin"}, "no shop link"),
])
def test_what_does_not_count(change, why):
    assert why in read_product(row(**change))


@pytest.mark.parametrize("said,there", [
    ("1", True), ("yes", True), ("in stock", True), ("https://schema.org/InStock", True), ("12", True), ("10.0", True), ("", True),
    ("0", False), ("0.0", False), ("no", False), ("out-of-stock", False), ("Temporarily out of stock", False), ("No Stock", False), ("https://schema.org/OutOfStock", False), ("sold out", False)])
def test_every_way_to_say_it_is_in_stock(said, there):
    assert read_product(row(in_stock=said))["available"] is there


def test_prices_as_feeds_write_them():
    assert read_product(row(price="£280.00 inc VAT", currency=""))["price"] == 280.0 and read_product(row(price="280,50", currency="gbp"))["price"] == 280.5
    assert read_product(row(rrp_price="0.00", product_price_old="429.99"))["was"] == 429.99  # an empty column that says "0.00"
    assert read_product(row("Hugo Boss Eau de Parfum 60ml", "79.00", base_price="131.67"))["was"] is None  # that one is for 100 ml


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

    async def tell(user_id, title, body, hits):
        told.append((title, body))
        return True

    def make():
        feeds = MerchantFeeds(settings, app.state.session_factory, handle, history, guard, watchlist=Watchlist(app.state.session_factory, notify=notify),
                              http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
        feeds.watchlist.tell = tell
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
    monkeypatch.setattr(guard, "room", lambda channel: 0), monkeypatch.setattr(guard, "room_together", lambda: 5)
    run(feeds, row())
    assert feeds.sent == [] and len(feeds.waiting) == 1
    asyncio.run(feeds.run_once())
    assert feeds.sent == []
    after = feeds.make()  # an update in between
    monkeypatch.setattr(guard, "room", lambda channel: 1), monkeypatch.setattr(guard, "room_together", lambda: 5)
    asyncio.run(after.send_waiting())
    assert len(feeds.sent) == 1 and after.waiting == {}
    asyncio.run(after.send_waiting())
    assert after.put_back(["https://argos.co.uk/product/1"]) and len(after.waiting) == 1  # its search was refused
    asyncio.run(after.send_waiting())
    after.finished(["https://argos.co.uk/product/1"])
    assert after.out == {} and not after.put_back(["https://argos.co.uk/product/1"])


def test_a_find_of_a_full_lane_waits_and_the_next_one_goes(feeds, guard, monkeypatch):  # noqa: F811
    styler = "Shark FlexStyle 5-in-1 Air Styler HD440UK"
    for shop in ("Smyths", "John Lewis", "Very"):
        feeds.history.observe_shop(shop, [{"title": styler, "price": 299.0, "url": f"https://www.{shop.replace(' ', '').lower()}.co.uk/p/2", "was": None}])
    monkeypatch.setattr(guard, "room_for_feeds", lambda *_: 5)
    assert [guard.spend(shop, styler) for shop in ("shop-jadlam-restock",) * 3] == [""] * 3  # the lane's three of this hour
    run(feeds, row(), row(styler, "149.00", number=2))
    assert [p.embeds[0].title for p in feeds.sent] == [RIVENDELL] and [f.tries for f in feeds.waiting.values()] == [0]
    guard.clock.now += 3601
    asyncio.run(feeds.send_waiting())
    assert [p.embeds[0].title for p in feeds.sent] == [RIVENDELL, styler] and feeds.waiting == {}


def test_the_guard_holds_the_feeds_to_a_shops_share(app, guard):  # noqa: F811
    channel = "shop-merchant-feeds-price-drop"
    allowed = sum(not guard.spend(channel, f"LEGO Icons Set {10300 + n}") for n in range(20))
    assert allowed == app.state.settings.shop_search_cap and guard.is_held(channel) and SearchGuard.today(guard, channel) == allowed


def test_a_find_that_sold_out_or_got_dearer_is_dropped(feeds, guard, monkeypatch):  # noqa: F811
    monkeypatch.setattr(guard, "room", lambda channel: 0), monkeypatch.setattr(guard, "room_together", lambda: 5)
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


# ---- found in review -----------------------------------------------------------------------------------------------
def watch(app, feeds, *items):
    with app.state.session_factory() as db:
        user = db.query(User).first().id
        db.add_all([WatchItem(user_id=user, **{"kind": "keyword", **i}) for i in items])
        db.commit()
    feeds.watchlist.invalidate()


BUNNIES = [row(f"Jellycat Bashful Bunny Style {chr(65 + n % 26)}{chr(65 + n // 26)}", f"{20 + n % 7}.00", number=100 + n) for n in range(150)]
SETS = [row(f"LEGO City Fire Station {60300 + n}", "39.99", number=n) for n in range(150)]


def test_a_new_entry_does_not_set_off_an_alert_for_everything_that_was_there(app, feeds):
    fans = [row(f"Steelcraft Desk Fan Model {n}", "49.99", number=n) for n in range(50)]
    run(feeds, *fans)
    assert not feeds.status()["feeds"][0].get("kept")
    watch(app, feeds, {"term": "steelcraft desk fan"})
    run(feeds, *fans)
    assert feeds.told == []
    run(feeds, *fans, row("Steelcraft Desk Fan Model 99", "49.99", number=99))
    assert [h.title for h in feeds.told] == ["Steelcraft Desk Fan Model 99"]


def test_one_that_was_too_dear_to_hold_is_asked_about_again_the_next_time(app, feeds):
    watch(app, feeds, {"kind": "sku", "term": "LEGO 60300", "product_key": "lego:60300", "source": "retiring", "note": "LEGO City Fire Station 60300", "target_price_gbp": 45.0, "rrp_gbp": 60.0})
    dear = [True]
    feeds.watchlist.not_wanted = lambda hit: dear[0]
    run(feeds, *SETS)
    run(feeds, *SETS)
    assert feeds.told == []
    dear.clear()
    dear.append(False)
    for _ in range(3):
        run(feeds, *SETS)
    assert [h.title for h in feeds.told] == ["LEGO City Fire Station 60300"], "eBay pays more now, and the shop's list has not changed"


def test_what_is_too_dear_for_one_user_is_told_once_to_the_other(app, feeds, monkeypatch):
    with app.state.session_factory() as db:
        first = db.query(User).first()
        two = User(email="two@example.com", password_hash=first.password_hash, is_admin=True)
        db.add(two)
        db.commit()
        one, other = first.id, two.id
        db.add(WatchItem(user_id=other, kind="sku", term="LEGO 60300", product_key="lego:60300", source="retiring", note="LEGO City Fire Station 60300", target_price_gbp=45.0, rrp_gbp=60.0))
        db.commit()
    watch(app, feeds, {"term": "fire station 60300", "target_price_gbp": 45.0})
    dear, clock = {other}, [time.time()]
    monkeypatch.setattr("app.services.watchlist.time.time", lambda: clock[0])
    feeds.watchlist.not_wanted = lambda hit: hit.user_id in dear
    for n in range(6):
        run(feeds, *SETS[:20])
        clock[0] += 13 * 3600
        if n == 2:
            feeds._save()
            feeds = feeds.make()  # a restart in between
            feeds.watchlist.not_wanted = lambda hit: hit.user_id in dear
    assert [h.user_id for h in feeds.told] == [one], "their own entry repeats after 12 hours only when there is something new"
    dear.clear()
    run(feeds, *SETS[:20])
    run(feeds, *SETS[:20])
    assert [h.user_id for h in feeds.told] == [one, other]


def test_one_that_was_too_dear_is_asked_about_while_the_shops_file_stays_the_same(app, feeds):
    watch(app, feeds, {"kind": "sku", "term": "LEGO 60300", "product_key": "lego:60300", "source": "retiring", "note": "LEGO City Fire Station 60300", "target_price_gbp": 45.0, "rrp_gbp": 60.0})
    asked, dear = [], {"yes"}
    feeds.watchlist.not_wanted = lambda hit: asked.append(hit.title) or ("dear" if dear else "")
    run(feeds, *SETS)
    feeds.answer = lambda r: httpx.Response(304) if r.headers.get("if-none-match") == '"1"' else httpx.Response(500)
    feeds._save()
    feeds = feeds.make()  # what was kept back outlives a restart
    feeds.watchlist.not_wanted = lambda hit: asked.append(hit.title) or ("dear" if dear else "")
    run(feeds)
    assert feeds.told == [] and asked == ["LEGO City Fire Station 60300"] * 2
    dear.clear()
    for _ in range(3):
        run(feeds)
    assert [h.title for h in feeds.told] == ["LEGO City Fire Station 60300"] and len(asked) == 3, "told once, and then no longer asked about"


def test_what_the_page_of_an_alert_asks_now_is_noted(app, feeds):
    from app.models import PagePrice
    from app.services.page_price import PagePrices

    feeds.page_prices = PagePrices(app.state.session_factory)
    watch(app, feeds, {"kind": "sku", "term": "LEGO 60300", "product_key": "lego:60300", "source": "retiring", "note": "LEGO City Fire Station 60300", "target_price_gbp": 45.0, "rrp_gbp": 60.0})
    run(feeds, *SETS)
    for price in ("52.99", "47.99", "39.99"):
        feeds.page_prices._looked = float("-inf")
        run(feeds, row("LEGO City Fire Station 60300", price, number=0), row(SETS[1]["product_name"], price, number=1), *SETS[2:])
        with app.state.session_factory() as db:
            item, noted = db.query(WatchItem).one(), db.query(PagePrice).one()
            assert noted.price_gbp == float(price) and noted.title == "LEGO City Fire Station 60300", "of the page of the alert only"
            assert (item.hits, item.last_hit_price_gbp, len(feeds.told)) == (1, 39.99, 1)


def test_only_prices_that_changed_are_noted(app, feeds):
    asked = []
    feeds.page_prices = SimpleNamespace(note=lambda url, title, price: asked.append((title, price)))
    run(feeds, *SETS)
    run(feeds, *SETS)
    assert asked == []
    run(feeds, row(SETS[0]["product_name"], "12.34", number=0), *SETS[1:])
    assert asked == [(SETS[0]["product_name"], 12.34)]


def test_what_was_kept_back_by_an_older_version_is_no_trouble(app, feeds):
    run(feeds, *SETS)
    feeds.refused = {name: {"x": [1]} for name in feeds.prices}
    feeds._save()
    feeds = feeds.make()
    assert list(feeds.refused.values()) == [{}] and feeds.prices


def test_an_entry_with_a_target_is_told_of_what_was_there_all_along(app, feeds):
    run(feeds, *SETS)
    watch(app, feeds, {"term": "fire station 60300", "target_price_gbp": 45.0})
    run(feeds, *SETS)
    run(feeds, *SETS)
    assert [h.title for h in feeds.told] == ["LEGO City Fire Station 60300"]


@pytest.mark.parametrize("between", [[], SETS[:1]])
def test_an_empty_or_cut_file_makes_nothing_new(app, feeds, between):
    watch(app, feeds, {"term": "lego"})
    if between:
        run(feeds, *SETS)
    feeds.answer = packed(*between)
    run(feeds)
    run(feeds, *SETS)
    assert feeds.told == []


def test_a_range_that_stays_small_is_the_new_range(app, feeds):
    watch(app, feeds, {"term": "lego"})
    for rows in (SETS, SETS[:1], SETS[:1], SETS[:1], SETS[:3]):
        run(feeds, *rows)
    assert sorted(h.title for h in feeds.told) == ["LEGO City Fire Station 60301", "LEGO City Fire Station 60302"]  # sold out for three reads, and back


def test_many_hits_at_one_shop_are_one_message(app, feeds):
    watch(app, feeds, {"term": "bashful bunny", "target_price_gbp": 30.0})
    run(feeds, *BUNNIES)
    (title, body), = feeds.told
    assert title == "150 products on your watchlist at Argos" and "and 145 more" in body


def test_two_feeds_of_one_shop_do_not_drop_each_others_finds(feeds, guard, monkeypatch):  # noqa: F811
    toys, tech = "https://a.example/toys", "https://a.example/tech"
    feeds.settings.affiliate_feed_urls = f"{toys} {tech}"
    files = {"/toys": packed(row()), "/tech": packed(row("LEGO Icons Barad-dur 10333", "399.99", number=2))}
    feeds.answer = lambda r: httpx.Response(200, content=files[r.url.path])
    monkeypatch.setattr(guard, "room_for_feeds", lambda channel, wants: 0)
    run(feeds)
    run(feeds)
    assert [f.payload.embeds[0].title for f in feeds.waiting.values()] == [RIVENDELL]
    files["/toys"] = packed(row(in_stock="0"))  # sold out, and nothing else of the shop in this file
    run(feeds)
    assert feeds.waiting == {}


def test_a_watched_name_does_not_let_in_used_goods_shoes_or_single_cards(app, feeds):
    watch(app, feeds, *({"term": t, "target_price_gbp": 320.0} for t in ("dyson airwrap", "charizard", "nike dunk")))
    run(feeds, row("Dyson Airwrap Origin B-Grade", "199.99", number=5), row("Dyson Airwrap Complete - Damaged Box", "249.99", number=6), row("Dyson Airwrap Complete", "249.99", number=9, merchant_category="Refurbished"),
        row("Pokemon Charizard ex 199/165 PSA 10 Graded Card", "299.99", number=7), row("Nike Dunk Low Trainers", "79.99", number=8))
    assert feeds.told == [] and not feeds.status()["feeds"][0].get("kept")


def test_one_bad_feed_does_not_stop_the_others(feeds, monkeypatch):
    bad, good = "https://a.example/bad", "https://a.example/good"
    feeds.settings.affiliate_feed_urls = f"{bad} {good}"
    feeds.answer = lambda r: httpx.Response(200, content=packed(row()))
    download = feeds._download

    async def broken(url, *a):
        if url == bad:
            raise RuntimeError(f"no luck with {url}")
        return await download(url, *a)

    monkeypatch.setattr(feeds, "_download", broken)
    asyncio.run(feeds.run_once())
    assert len(feeds.sent) == 1 and [f.get("error") for f in feeds.status()["feeds"]] == ["could not be read (RuntimeError)", None]


def test_two_sizes_on_one_page_are_no_price_drop(feeds):
    big, small = row("Apple iPad Air 256GB", "399.00", number=1, rrp_price="599.00"), row("Apple iPad Air 128GB", "259.00", number=1, rrp_price="499.00")
    for _ in range(2):
        run(feeds, big, {**small, "in_stock": "0"})
    feeds.sent.clear()
    run(feeds, {**big, "in_stock": "0"}, small)
    assert not any("its usual" in p.embeds[0].description for p in feeds.sent)


def test_the_weekly_check_goes_before_the_feeds_and_they_get_a_third(guard, monkeypatch):  # noqa: F811
    channel = "shop-merchant-feeds-price-drop"
    assert guard.room_for_feeds(channel, 0) > 0
    with monkeypatch.context() as m:
        m.setattr(guard, "shops_first", lambda wants: wants)
        assert guard.room_for_feeds(channel, guard.room_together() - 1) == 1 and guard.room_for_feeds(channel, 1000) == 0
    third = int(guard.settings.shop_search_day_share * comps_day(guard)) // 3
    monkeypatch.setattr(guard, "today", lambda name: third if name == channel else 0)
    assert guard.room_for_feeds(channel, 0) == 0


def comps_day(guard):  # noqa: F811
    from app.services import ebay_uk

    return ebay_uk.COMPSAPI.day_total()


@pytest.mark.parametrize("dear_first", [True, False])
def test_the_cheaper_colour_of_a_page_counts_in_any_order(app, feeds, dear_first):
    watch(app, feeds, {"term": "sony wh 1000xm5", "target_price_gbp": 220.0})
    rows = [row("Sony WH-1000XM5 Headphones Black", "299.00", number=5), row("Sony WH-1000XM5 Headphones Silver", "199.00", number=5)]
    run(feeds, *(rows if dear_first else rows[::-1]))
    assert [(h.title, h.price_gbp) for h in feeds.told] == [("Sony WH-1000XM5 Headphones Silver", 199.0)]


def test_an_own_keyword_does_not_hide_the_apps_target(app, feeds):
    watch(app, feeds, {"term": "lego"}, {"kind": "sku", "term": "LEGO 75367", "product_key": "lego:75367", "source": "retiring", "target_price_gbp": 391.99, "rrp_gbp": 559.99,
                                         "note": "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser"})
    run(feeds, row("LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", "349.99", number=5))
    assert [h.source for h in feeds.told] == ["retiring"]


@pytest.mark.parametrize("title", ["Dyson Airwrap B-Stock", "Dyson V8 Customer Return", "Apple iPhone 15 128GB Black Unlocked - Very Good", "Apple iPhone 15 128GB (Excellent)"])
def test_other_words_for_not_new(title):
    assert read_product(row(title)) == "not new"
