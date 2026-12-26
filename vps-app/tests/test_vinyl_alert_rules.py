"""26 Dec 2026: who is told about a record at once, and which ones are only listed on /drops ("so I don't get spammed with uncapped pre-orders
that tie up cash for months"). The shops, their robots.txt and their pages as they were that day; no real network."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.models import AppSettings, Deal, DropItem, User, WatchItem
from app.services import drop_items, new_release
from app.services.shop_list import SHOPS
from app.services.shop_watch import MAX_RECORD_PAGES, ShopWatch
from app.services.vinyl_drops import VinylDrops
from app.services.watchlist import hit_alert
from test_vinyl_drops import WORLD, Web, world

VAULT_WORDS = "FLO's album pressed on a double LP via Bad World"
NOW = datetime.now(timezone.utc)
CLOSES = (NOW + timedelta(days=4)).replace(microsecond=0)
OUT = (NOW + timedelta(days=76)).date().isoformat()


def vault_page(closes=CLOSES, out=OUT, more=""):
    return (f'<main><h1>FLO</h1><vault-product-countdown data-end-timestamp="{int(closes.timestamp())}"><p>Vault Closes In:</p></vault-product-countdown>'
            f'Release Date: <time datetime="{out}" class="metafield-date">x</time>{more}</main>')


class Shops(Web):
    """Bad World with its product pages and a robots.txt, and Assai as an ordinary record shop."""

    def __init__(self):
        super().__init__()
        self.vaults, self.robots, self.assai = {}, httpx.Response(200, text="User-agent: *\nDisallow: /cart\nAllow: /"), []

    def __call__(self, request):
        url = str(request.url)
        if url == f"{WORLD}/robots.txt":
            self.asked.append(url)
            return self.robots
        if url.startswith(f"{WORLD}/products/"):
            self.asked.append(url)
            handle = url.rsplit("/", 1)[-1]
            return httpx.Response(self.refuse[url]) if url in self.refuse else httpx.Response(200, text=self.vaults[handle]) if handle in self.vaults else httpx.Response(404)
        if "assai" in request.url.host:
            self.asked.append(url)
            return httpx.Response(200, json={"products": self.assai if "page=1" in url or "page=" not in url else []})
        return super().__call__(request)

    def pages_read(self):
        return [u.rsplit("/", 1)[-1] for u in self.asked if u.startswith(f"{WORLD}/products/")]


@pytest.fixture()
def web():
    return Shops()


@pytest.fixture()
def shops(app, web, tmp_path, monkeypatch):
    settings = app.state.settings
    settings.version_file_path = str(tmp_path / "version.json")
    for shop in SHOPS:
        setattr(settings, shop.setting, shop.name in ("Bad World", "Assai Records"))
    settings.shop_watch_magicmadhouse = False
    told = []

    async def handle(payload):
        return {"status": "queued"}

    async def notify(hit):
        told.append(hit)
        return True

    def make():
        watch = ShopWatch(settings, handle, http_client=httpx.AsyncClient(transport=httpx.MockTransport(web)), known=lambda text: False)
        watch.drops = VinylDrops(settings, app.state.session_factory, notify)
        watch.drops.watched, watch.drops.book = app.state.watchlist.own_entry if hasattr(app.state, "watchlist") else app.state.worker_pool.watchlist.own_entry, app.state.auction_hunter.book
        watch.told, watch.again = told, make
        return watch

    return make()


def poll(watch):
    asyncio.run(watch.poll())


def rows(app):
    with app.state.session_factory() as db:
        return {r.url.rsplit("/", 1)[-1]: r for r in db.execute(select(DropItem)).scalars()}


def a_list(app, names):
    with app.state.session_factory() as db:
        user = db.execute(select(User).order_by(User.id)).scalars().first()
        row = db.execute(select(AppSettings).where(AppSettings.user_id == user.id)).scalars().first() or db.execute(select(AppSettings)).scalars().first()
        row.vinyl_artists = names
        db.commit()


def after_first_read(web, watch, *new):
    web.world = [world("old", "Sabaton - Legends", about="black vinyl", days=300)]
    poll(watch)
    web.asked.clear()
    web.world += new
    poll(watch)


FLO = lambda **kw: world("flo", "FLO - Therapy At The Club", about=VAULT_WORDS, tags=["Pre-Order"], **kw)  # noqa: E731


def test_an_open_vault_is_listed_with_its_clock_and_nobody_is_told(app, web, shops):
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    assert shops.told == [] and shops.untold == {}  # and it is not taken for one whose message failed
    row = rows(app)["flo"]
    assert row.edition == "vault" and row.closes_at.replace(tzinfo=timezone.utc) == CLOSES and row.out_on == OUT and row.told_to == "" and row.told_at is None
    assert row.artist == "FLO" and row.shop == "Bad World" and row.price_gbp == 45.0 and row.in_stock and row.cart_url.startswith(f"{WORLD}/cart/")
    for _ in range(3):
        poll(shops)
    assert shops.told == [] and web.pages_read().count("flo") == 1  # its page is read once


def test_a_capped_one_is_told_at_once_and_loudly(app, web, shops):
    after_first_read(web, shops, world("poppy", about="splatter LP, hand-numbered and limited to 500 copies"))
    hit, = shops.told
    title, body = hit_alert(hit)
    row = rows(app)["poppy"]
    assert title.startswith("LIMITED VINYL /500: Poppy") and "Numbered. 500 copies, and no more" in body and not hit.quiet
    assert row.edition == "capped" and row.run_size == 500 and row.numbered and row.told_to == f",{hit.user_id}," and hit.page == f"/drops?show=i{row.id}#drop-i{row.id}"


@pytest.mark.parametrize("copies,quiet", [("2,000", False), ("2,001", True), ("7,000", True)])
def test_a_large_run_is_told_too_but_not_as_loudly(app, web, shops, copies, quiet):
    after_first_read(web, shops, world("poppy", about=f"splatter LP limited to {copies} copies"))
    assert [h.quiet for h in shops.told] == [quiet]


def test_an_open_vault_by_an_a_list_artist_is_told(app, web, shops):
    a_list(app, "Sleep Token\nFLO")
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO(), world("rida", "Flo Rida - Low", about="red vinyl via Bad World", tags=["Pre-Order"]))
    hit, = shops.told
    title, body = hit_alert(hit)
    assert title.startswith("A-LIST VINYL: FLO - Therapy At The Club") and "On your A-List: FLO" in body and "as many are made as are ordered" in body
    assert "in 11 weeks. Your money is tied up until then" in body and "no profit is promised" in body


def test_an_artist_put_on_the_list_later_is_told_while_the_vault_is_open(app, web, shops):
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    a_list(app, "flo")
    poll(shops)
    poll(shops)
    assert [h.term for h in shops.told] == ["FLO - Therapy At The Club - Bad World Vinyl"]  # once


def test_and_not_once_it_has_closed(app, web, shops):
    web.vaults["flo"] = vault_page(closes=NOW - timedelta(hours=1))
    after_first_read(web, shops, FLO())
    a_list(app, "FLO")
    poll(shops)
    assert shops.told == []


def test_the_users_own_watchlist_entry_is_a_reason_and_one_message_is_enough(app, web, shops):
    with app.state.session_factory() as db:
        me = db.execute(select(User.id).order_by(User.id)).scalars().first()
        db.add(WatchItem(user_id=me, kind="keyword", term="therapy at the club", target_price_gbp=50.0))
        db.commit()
    app.state.worker_pool.watchlist.invalidate()
    shops.watchlist = app.state.worker_pool.watchlist
    twice = []

    async def tell(hits, *a, **k):
        twice.extend(hits)
        return len(hits)

    shops.watchlist.send_all = tell
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    assert [h.tag for h in shops.told] == ["WATCHLIST VINYL"] and "Fits your watchlist entry: therapy at the club" in shops.told[0].note and twice == []


def test_a_price_over_the_users_target_is_no_match(app, web, shops):
    with app.state.session_factory() as db:
        me = db.execute(select(User.id).order_by(User.id)).scalars().first()
        db.add(WatchItem(user_id=me, kind="keyword", term="therapy at the club", target_price_gbp=30.0))
        db.commit()
    app.state.worker_pool.watchlist.invalidate()
    after_first_read(web, shops, FLO())
    assert shops.told == []


def deal(app, **more):
    with app.state.session_factory() as db:
        db.add(Deal(**{**dict(id="flo", title="FLO - Therapy At The Club - Bad World Vinyl", retailer="Bad World", buy_url=f"{WORLD}/products/flo", buy_price_gbp=45.0, avg_sold_price_gbp=130.0,
                              net_profit_gbp=60.0, net_roi_pct=130.0, fee_amount_gbp=16.0, shipping_gbp=4.5, qualified=True, price_basis="verified", comps_used=4, value_market_gbp=130.0, value_low_gbp=115.0, ingested_at=NOW), **more}))
        db.commit()


def test_ebay_sales_the_app_already_has_are_a_reason_when_they_clear_the_bar(app, web, shops):
    deal(app)
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    hit, = shops.told
    title, body = hit_alert(hit)
    assert title.startswith("VINYL OVER YOUR PROFIT BAR: FLO") and "Sells for about £130.00 on eBay (4 sales)" in body and "no profit is promised" not in body
    assert "Sells for about £130.00" in rows(app)["flo"].note


@pytest.mark.parametrize("more", [dict(value_market_gbp=60.0, avg_sold_price_gbp=60.0), dict(comps_used=1), dict(ingested_at=NOW - timedelta(days=45))], ids=["too little", "one sale", "old"])
def test_sales_that_prove_too_little_are_none(app, web, shops, more):
    deal(app, **more)
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    assert shops.told == []


# ---- reading Bad World's pages ----
def test_robots_txt_is_asked_first_and_obeyed(app, web, shops):
    web.robots = httpx.Response(200, text="User-agent: *\nDisallow: /products/")
    web.vaults["flo"] = vault_page()
    after_first_read(web, shops, FLO())
    assert web.pages_read() == [] and rows(app)["flo"].edition == "vault" and rows(app)["flo"].closes_at is None  # its "Pre-Order" tag says enough


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.Response(200, text="<html>Just a moment</html>"), httpx.Response(403)])
def test_without_a_robots_txt_to_go_by_no_page_is_read(app, web, shops, answer):
    web.robots = answer
    after_first_read(web, shops, FLO())
    assert web.pages_read() == [] and shops.told == [] and "flo" in rows(app)


def test_only_a_handful_of_pages_an_hour_and_the_new_ones_first(app, web, shops):
    web.world = [world(f"r{n}", f"Artist {n} - Album", about="red vinyl via Bad World", days=100) for n in range(12)]
    web.vaults = {f"r{n}": "<main></main>" for n in range(12)} | {"flo": vault_page()}
    poll(shops)
    assert len(web.pages_read()) == MAX_RECORD_PAGES and shops.told == []
    web.world.append(FLO())
    web.asked.clear()
    poll(shops)
    assert web.pages_read()[0] == "flo" and len(web.pages_read()) == MAX_RECORD_PAGES
    for _ in range(3):
        poll(shops)
    assert sorted(set(shops.facts)) == sorted(f"{WORLD}/products/{h}" for h in web.vaults) and len(web.pages_read()) == 8  # each of them once
    again = shops.again()  # and an update does not make it read them again
    web.asked.clear()
    poll(again)
    assert web.pages_read() == []


def test_a_refused_page_stops_the_reading_and_the_record_is_still_listed(app, web, shops):
    web.refuse[f"{WORLD}/products/flo"] = 429
    web.vaults["poppy"] = "<main></main>"
    after_first_read(web, shops, FLO(), world("poppy", about="red vinyl via Bad World"))
    assert web.pages_read() == ["flo"] and "Bad World" in shops.refused_until and {"flo", "poppy"} <= rows(app).keys()


def test_a_cap_only_the_page_states_is_found_before_the_alert(app, web, shops):
    web.vaults["flo"] = vault_page(more="<p>Strictly limited to 750 copies</p>")
    after_first_read(web, shops, FLO())
    assert [h.tag for h in shops.told] == ["LIMITED VINYL /750"] and rows(app)["flo"].edition == "capped"


# ---- the list ----
def test_the_first_read_fills_the_list_without_a_message(app, web, shops):
    web.world = [world("a", "A - One", days=200), world("b", "B - Two", about="red vinyl", days=10), world("gone", "C - Three", available=False), world("shirt", "A Tour T-Shirt", about="as on the vinyl")]
    poll(shops)
    found = rows(app)
    assert shops.told == [] and set(found) == {"a", "b"}
    assert found["a"].first_seen < found["b"].first_seen  # by when the shop listed them: a record from June is not new


def test_one_whose_sale_opens_months_after_it_was_listed_is_new_today(app, web, shops):
    after_first_read(web, shops, world("late", "A - Late", days=150))
    assert shops.told and rows(app)["late"].changed_at.replace(tzinfo=timezone.utc) > NOW - timedelta(minutes=5)


def test_an_empty_answer_does_not_sell_everything_out(app, web, shops):
    web.world = [world("a", "A - One")]
    poll(shops)
    web.world = []
    poll(shops)
    assert rows(app)["a"].in_stock


def test_what_sells_out_or_leaves_the_shop_says_so_and_can_come_back(app, web, shops):
    web.world = [world("a", "A - One"), world("b", "B - Two")]
    poll(shops)
    web.world = [world("a", "A - One", available=False)]
    poll(shops)
    assert not rows(app)["a"].in_stock and not rows(app)["b"].in_stock
    web.world = [world("a", "A - One")]
    poll(shops)
    assert rows(app)["a"].in_stock and rows(app)["a"].id == 1


def assai(handle, title, about, days=0, sort="Vinyl"):
    return {**world(handle, title, about=about, days=days), "vendor": "Assai Records", "product_type": sort}


def test_a_record_shops_exclusives_are_listed_from_now_on_and_told_when_capped(app, web, shops):
    web.assai = [assai("old", "Suede - Night Thoughts Vinyl LP", "red vinyl", 100), assai("obi", "Leon Bridges Leon Vinyl LP Assai Obi Edition", "Limited to 200 copies. Hand-numbered", 100)]
    web.world = [world("w", days=100)]
    poll(shops)
    assert shops.told == [] and set(rows(app)) == {"w", "obi"}  # of hundreds that were there before only those with a number
    web.assai += [assai("new", "SOPHIE Vinyl LP Assai Obi Edition", "Limited to 100 copies"), assai("plain", "PINS - Dreams Vinyl LP", "Exclusive blue vinyl"), assai("cap", "Assai Baseball Cap", "limited to 50", sort="Merchandise")]
    poll(shops)
    assert [h.tag for h in shops.told] == ["LIMITED VINYL /100"] and rows(app)["plain"].edition == "unstated" and rows(app)["plain"].told_to == "" and "cap" not in rows(app)


def test_a_store_that_cannot_be_written_does_not_stop_the_alert(app, web, shops, monkeypatch):
    monkeypatch.setattr(drop_items, "key_of", lambda url: 1 / 0)
    after_first_read(web, shops, world("poppy"))
    assert [h.page for h in shops.told] == [""]  # the alert then opens under Past alerts


def test_a_title_without_its_artist_gets_it_from_the_description(app, web, shops):
    """Bad World calls it "petal"; its description begins with the artist."""
    a_list(app, "Ariana Grande")
    after_first_read(web, shops, world("petal", "petal", about="Ariana Grande's 2026 studio album petal pressed to vinyl via Bad World", tags=["Pre-Order"]))
    assert hit_alert(shops.told[0])[0].startswith("A-LIST VINYL: Ariana Grande - petal - Bad World Vinyl") and rows(app)["petal"].title == "Ariana Grande - petal"


# ---- records posted in the Discord channels ----
def test_a_record_the_shop_watch_told_is_not_told_again_from_a_channel(app, web, shops):
    after_first_read(web, shops, world("poppy"))
    told = drop_items.told_users(app.state.session_factory, rows(app)["poppy"].id)
    assert told == {shops.told[0].user_id}
    alert = app.state.worker_pool.new_release
    number = rows(app)["poppy"].id
    assert alert._who_wants("Poppy - Negative Spaces Limited Edition Vinyl", f"{WORLD}/products/poppy", number, any_record=True) == []
    assert alert._who_wants("Poppy - Negative Spaces Limited Edition Vinyl", f"{WORLD}/products/other", 0, any_record=True) != []


def test_from_a_channel_a_record_without_a_number_needs_the_a_list(app):
    alert = app.state.worker_pool.new_release
    assert alert._who_wants("FLO - Therapy (Limited Edition Vinyl)", "https://hmv.com/x", 0, any_record=False) == []
    a_list(app, "FLO")
    assert len(alert._who_wants("FLO - Therapy (Limited Edition Vinyl)", "https://hmv.com/x", 0, any_record=False)) == 1
    assert new_release._SIGNED_RE.search("Hand-Signed LP") and not new_release._SIGNED_RE.search("Unsigned LP")
