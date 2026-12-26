"""24 Dec 2026, phase 3 of the v2 upgrades: LEGO's own list of sets that retire soon, watched at 30% off."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.models import User, WatchItem
from app.services.auto_watch import AutoWatch
from app.services.retiring_lego import LIST_URL, RetiringLego, imported, parse_page
from app.services.shop_list import SHOPS
from app.services.shop_watch import ShopWatch, ShopifyProducts, parse_shopify_products
from app.services.watchlist import Watchlist, hit_alert
from conftest import login

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
VENATOR, WICKET, KEYRING = ("75367", "Venator-Class Republic Attack Cruiser™", "Star Wars™"), ("75430", "Wicket the Ewok™", "Star Wars™"), ("40797", "Eeyore", "Disney™")


def lego_page(*sets, pages=1, flags=("retiringSoon",), currency="GBP"):
    """The part of LEGO's page the reader uses, as it was on 24 Dec 2026. Each set: ((number, name, theme), rrp, price)."""
    state = {"ROOT_QUERY": {"__typename": "Query"}, "ProductListingPage:1": {"__typename": "ProductListingPage", "pagination": {"currentPage": 1, "totalPages": pages}}}
    for (number, name, theme), rrp, price in sets:
        state[f"SingleVariantProduct:{number}"] = {
            "__typename": "SingleVariantProduct", "productCode": number, "name": name, "brandCategory": {"name": theme}, "slug": f"a-set-{number}",
            "variant": {"__ref": f"ProductVariant:9{number}"}}
        state[f"ProductVariant:9{number}"] = {
            "__typename": "ProductVariant", "price": {"centAmount": round(price * 100), "currencyCode": currency}, "listPrice": {"centAmount": round(rrp * 100)},
            "attributes": {"availabilityStatus": "E_AVAILABLE", "featuredFlags": [{"key": f} for f in flags]}}
    return ('<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {"__APOLLO_STATE__": state}}})
            + "</script></html>")


@pytest.fixture()
def world(app, tmp_path):
    """A reader whose LEGO answers with ``world.pages``; its clock and alerts are ours."""
    settings, told, asked = app.state.settings, [], []
    settings.version_file_path = str(tmp_path / "version.json")

    async def notify(hit):
        told.append(hit)
        return True

    async def tell(user_id, title, body, hits):
        told.append((title, body))
        return True

    def answer(request):
        asked.append(request)
        page = int(request.url.params.get("page", 1))
        body = world.pages[page - 1]
        return httpx.Response(body, text="no") if isinstance(body, int) else httpx.Response(200, text=body)

    watchlist = Watchlist(app.state.session_factory, notify=notify)
    watchlist.tell = tell
    auto = AutoWatch(app.state.session_factory, settings, watchlist)
    world = RetiringLego(settings, auto, watchlist, httpx.AsyncClient(transport=httpx.MockTransport(answer)), lambda: world.clock)
    world.clock, world.pages, world.told, world.asked, world.auto = NOW, [], told, asked, auto

    def rows():
        with app.state.session_factory() as db:
            return {w.product_key: w for w in db.execute(select(WatchItem).where(WatchItem.dismissed.is_(False))).scalars()}

    world.rows = rows
    return world


def poll(world, *pages):
    world.pages = list(pages) or world.pages
    return asyncio.run(world.poll())


def test_the_list_is_read_with_its_uk_prices():
    rows, pages = parse_page(lego_page((VENATOR, 559.99, 559.99), (WICKET, 109.99, 76.99), pages=5))
    assert pages == 5 and rows[0] == {"number": "75367", "title": "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", "rrp": 559.99, "price": 559.99,
                                      "url": "https://www.lego.com/en-gb/product/a-set-75367", "in_stock": True}
    assert rows[1]["rrp"] == 109.99 and rows[1]["price"] == 76.99
    assert parse_page(lego_page((VENATOR, 559.99, 559.99), flags=("new",)))[0] == []  # only recommended there
    assert parse_page(lego_page((VENATOR, 559.99, 559.99), currency="USD"))[0] == []
    for broken in ("", "<html>Just a moment...</html>", '<script id="__NEXT_DATA__">{"props": 1}</script>', '<script id="__NEXT_DATA__">{</script>'):
        with pytest.raises(ValueError):
            parse_page(broken)


def test_each_set_is_watched_at_30_per_cent_off(world):
    assert poll(world, lego_page((VENATOR, 559.99, 559.99), pages=2), lego_page((WICKET, 109.99, 109.99), (KEYRING, 10.99, 10.99), pages=2)) == 2
    rows = world.rows()
    assert set(rows) == {"lego:75367", "lego:75430"}  # £10.99 is too little to hold
    row = rows["lego:75367"]
    assert (row.source, row.term, row.target_price_gbp, row.rrp_gbp) == ("retiring", "LEGO 75367", 391.99, 559.99) and world.told == []
    assert [str(r.url) for r in world.asked] == [LIST_URL, f"{LIST_URL}?page=2"] and "personal stock tracker" in world.asked[0].headers["user-agent"]
    assert not world.due() and poll(world, lego_page((VENATOR, 559.99, 559.99))) == 0 and len(world.rows()) == 2  # read again: nothing twice


@pytest.mark.parametrize("title,price,url,hit", [
    ("LEGO 75367 Star Wars Venator-Class Republic Attack Cruiser", 389.99, "https://www.argos.co.uk/product/1234567", True),
    ("LEGO 75367 Star Wars Venator-Class Republic Attack Cruiser", 449.99, "https://www.argos.co.uk/product/1234567", False),
    ("Light Kit for LEGO 75367 Venator", 29.99, "https://www.amazon.co.uk/dp/B0DXXX1234", False),
    ("LEGO Star Wars Venator-Class Republic Attack Cruiser", 289.99, "https://www.argos.co.uk/product/1234567", False),  # no number: which set?
    ("LEGO 75367 Star Wars Venator", 300.00, "https://www.ebay.co.uk/itm/1234567890", False),
])
def test_a_clearance_price_anywhere_sets_off_the_alert(world, title, price, url, hit):
    poll(world, lego_page((VENATOR, 559.99, 559.99)))
    hits = world.watchlist.check(f"Title: {title}\nURL: {url}\nPrice: £{price:.2f}", [url], "price-errors")
    assert bool(hits) is hit
    if hit:
        head, body = hit_alert(hits[0])
        assert head.startswith("RETIRING LEGO WATCHLIST HIT: LEGO 75367 - £389.99") and "30% under its £559.99 UK retail price" in body and "not a quick flip" in body
        assert "profit" not in body  # none is promised


def test_legos_own_sale_is_one_message_and_not_one_a_week(world):
    sale = [((str(75400 + n), "Republic Gunship", "Star Wars"), 50.0 + n, 30.0) for n in range(6)]
    poll(world, lego_page(*sale))
    (title, body), = world.told
    assert title == "6 retiring LEGO sets at your price at LEGO" and "and 1 more" in body and "LEGO Star Wars 75405" in body
    world.clock += timedelta(days=8)
    world.watchlist._recent.clear()
    poll(world)
    assert len(world.told) == 1  # the same offers a week later
    sale[0] = (sale[0][0], 50.0, 25.0)
    poll(world, lego_page(*sale))
    assert len(world.told) == 2 and world.told[1].price_gbp == 25.0  # one that got cheaper is told by itself


def test_anything_lego_does_not_get_the_list_at_full_price(app, world):
    """Found in review: "6 retiring LEGO sets at 30%+ off" for six at their full price, as the user also watches "lego star wars"."""
    with app.state.session_factory() as db:
        db.add(WatchItem(user_id=1, kind="keyword", term="lego star wars"))
        db.commit()
    poll(world, lego_page(*[((str(75400 + n), "Republic Gunship", "Star Wars"), 50.0 + n, 50.0 + n) for n in range(6)]))
    assert world.told == []


def test_a_refusal_is_left_alone_for_a_week_and_half_a_list_changes_nothing(world):
    assert poll(world, lego_page((VENATOR, 559.99, 559.99), pages=2), 403) == 0
    assert world.rows() == {} and world.last_error == "answered 403" and not world.due()
    world.clock += timedelta(days=6)
    assert not world.due()
    world.clock += timedelta(days=2)
    assert world.due()
    poll(world, "<html>a new design</html>")
    assert world.last_error == "not LEGO's list" and not world.due()
    world.clock += timedelta(days=2)
    assert world.due()
    world.settings.retiring_lego_enabled = False
    assert not world.due()


def test_what_the_user_took_off_or_added_stays_their_way(app, world):
    with app.state.session_factory() as db:
        user = db.execute(select(User)).scalars().first().id
        db.add(WatchItem(user_id=user, kind="sku", term="75430", target_price_gbp=60.0))
        db.commit()
    poll(world, lego_page((VENATOR, 559.99, 559.99), (WICKET, 109.99, 109.99)))
    assert "lego:75430" not in world.rows()  # their own entry has it
    with app.state.session_factory() as db:
        db.execute(select(WatchItem).where(WatchItem.source == "retiring")).scalar_one().dismissed = True
        db.commit()
    poll(world)
    assert "lego:75367" not in world.rows()


def test_an_entry_priced_from_real_sales_wins(app, world):
    poll(world, lego_page((WICKET, 109.99, 109.99)))
    world.auto.add_target("LEGO 75430 Star Wars Wicket the Ewok", 220.0, 14, url="https://www.argos.co.uk/product/1", price=99.0, shop="Argos")
    row = world.rows()["lego:75430"]
    assert row.source == "radar" and row.value_gbp == 220.0
    poll(world)
    assert world.rows()["lego:75430"].source == "radar" and len(world.rows()) == 1


def test_these_entries_never_push_out_a_winner(app, world, monkeypatch):
    monkeypatch.setattr("app.services.auto_watch.MAX_AUTO_PER_USER", 2)
    monkeypatch.setattr("app.services.auto_watch.MAX_RETIRING", 3)
    for n, name in enumerate(("Rivendell", "Barad-dur")):
        world.auto.add_target(f"LEGO Icons {name} {10316 + n}", 700.0, 14, url=f"https://www.argos.co.uk/product/{n}", price=400.0, shop="Argos")
    poll(world, lego_page(*[((str(75400 + n), "Republic Gunship", "Star Wars"), 50.0 + n, 50.0 + n) for n in range(6)]))
    rows = world.rows()
    assert sum(r.source == "radar" for r in rows.values()) == 2
    assert {k for k, r in rows.items() if r.source == "retiring"} == {"lego:75405", "lego:75404", "lego:75403"}  # the dearest first


def test_a_shop_that_had_it_cheap_all_along_is_noticed(app, world):
    """The shop's list was read before the set was watched: nothing changes there, and still the user must hear of it, once."""
    shop = next(s for s in SHOPS if s.name == "BargainMax")
    adapter = ShopifyProducts(shop.name, shop.base_url, shop.setting, shop.lists, shop.kind)
    products = parse_shopify_products({"products": [{"id": 1, "handle": "lego-75430-wicket", "title": "LEGO Star Wars Wicket the Ewok 75430",
                                                     "variants": [{"id": 1, "price": "74.99", "available": True}]}]}, adapter.base_url)
    watch = ShopWatch(world.settings, None, watchlist=world.watchlist)

    async def hear(first):
        from collections import Counter
        await watch._take_in(adapter, products, {}, first, True, Counter())

    watch.sent[products[0]["url"]] = (74.99, __import__("time").time())  # it had its look last week
    asyncio.run(hear(True))
    assert world.told == []
    poll(world, lego_page((WICKET, 109.99, 109.99)))
    asyncio.run(hear(False))
    asyncio.run(hear(False))
    hit, = world.told
    assert hit.price_gbp == 74.99 and hit.shop == "BargainMax"


def test_the_research_list_can_bring_sets_too(app, world):
    assert [s["number"] for s in imported([{"number": "75367", "title": "Venator", "theme": "Star Wars", "rrp_gbp": 559.99}, {"number": "x", "rrp_gbp": 50},
                                           {"number": "75430", "rrp_gbp": 0.5}, {"number": 75430, "rrp_gbp": True}, "junk"])] == ["75367"]
    radar = app.state.release_radar
    radar.retiring = world
    result = asyncio.run(radar.import_items({"releases": [], "retiring": [{"number": "75367", "title": "Venator", "rrp_gbp": 559.99}]}))
    assert result["status"] == "ok" and world.rows()["lego:75367"].target_price_gbp == 391.99
    assert world.asked == []


def test_a_research_list_does_not_change_legos_own_price(world):
    poll(world, lego_page((("75367", "Venator", "Star Wars"), 559.99, 559.99)))
    sets = imported([{"number": "75367", "title": "Venator", "rrp_gbp": 799.99}, {"number": "75368", "title": "Vader Mech", "rrp_gbp": 40}])
    asyncio.run(world.take_in_research(sets))
    assert world.rows()["lego:75367"].rrp_gbp == 559.99 and world.rows()["lego:75368"].rrp_gbp == 40.0
    world.clock += timedelta(days=60)  # LEGO has not answered for two months
    asyncio.run(world.take_in_research(sets))
    assert world.rows()["lego:75367"].rrp_gbp == 799.99


def test_the_page_shows_them_in_their_own_list(app, client, world):
    poll(world, lego_page((VENATOR, 559.99, 559.99)))
    page = login(client).get("/watchlist").text
    assert "Retiring LEGO sets" in page and "Auto · retiring soon" in page and "UK retail price £559.99" in page and "at or under £391.99" in page
    assert client.get("/health").json()["retiring_lego"]["enabled"] is True


def test_a_shops_clearance_of_many_sets_is_one_message(app, world):
    """Found in review: an hourly shop read that found 20 retiring sets at 30% off sent 20 alerts one after the other."""
    from app.services.shop_watch import ShopWatch, ShopifyProducts

    poll(world, lego_page(*[((str(75400 + n), "Republic Gunship", "Star Wars"), 100.0, 100.0) for n in range(8)]))
    world.told.clear()

    async def handle(payload):
        return {"status": "queued"}

    async def read():
        watch = ShopWatch(world.settings, handle, known=lambda text: False)
        watch.watchlist = world.watchlist
        sets = [{"id": str(n), "handle": f"s{n}", "title": f"LEGO Star Wars {75400 + n} Republic Gunship", "variants": [{"id": 51449454788706 + n, "price": "64.99", "available": True}]} for n in range(8)]
        shop = ShopifyProducts("BargainMax", "https://www.bargainmax.co.uk", "shop_watch_bargainmax")
        await watch._take_in(shop, shop.read_page(json.dumps({"products": sets}))[0], {}, True, True, Counter())

    asyncio.run(read())
    (title, body), = world.told
    assert title == "8 retiring LEGO sets at your price at BargainMax" and "and 3 more" in body and "(RRP £100.00)" in body


@pytest.mark.parametrize("term", ["lego", "lego star wars"])
def test_anything_lego_does_not_keep_the_target_price_quiet(app, world, term):
    """Found in review: with a keyword of their own the user was never told that a set had come down to its target price."""
    with app.state.session_factory() as db:
        db.add(WatchItem(user_id=1, kind="keyword", term=term))
        db.commit()
    poll(world, lego_page((VENATOR, 559.99, 559.99)))
    assert world.told == [] and world.rows()["lego:75367"].target_price_gbp == 391.99
    world.clock += timedelta(days=8)
    poll(world, lego_page((VENATOR, 559.99, 349.99)))
    hit, = world.told
    assert hit.source == "retiring" and hit.price_gbp == 349.99


def test_a_muted_set_is_not_in_the_one_message_either(world):
    world.watchlist.muted = lambda hit: "75400" in hit.title
    poll(world, lego_page(*[((str(75400 + n), "Republic Gunship", "Star Wars"), 50.0 + n, 30.0) for n in range(6)]))
    (title, body), = world.told
    assert title.startswith("5 retiring LEGO sets") and "75400" not in body
