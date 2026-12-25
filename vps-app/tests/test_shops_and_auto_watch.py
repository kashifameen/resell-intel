"""More shops, cross-shop price drops and the watchlist that fills itself (user, 23 Dec)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from math import ceil
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.models import Deal, PriceDrop, PricePoint, Raffle, SoldComp, User, WatchItem
from app.services import ebay_uk
from app.services.auto_watch import AutoWatch, WeeklySweep, buy_target
from app.services.price_history import PriceHistory
from app.services.product_key import comparable, product_key
from app.services.search_guard import OVER_CAP, RESERVED, WEEKLY_CHECK, SearchGuard, bucket
from app.services.shop_filter import score, weekly_target, why_skip
from app.services.shop_list import SHOP_GUILD, SHOPS, TCG, TOYS, VINYL, shop_channel
from app.services.shop_watch import ShopWatch, shop_payload
from app.services.sources import KEYS
from conftest import login, register_user

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
KETTLE, ETB = "Brabantia Cordless Kettle Matt Black", "Pokemon Prismatic Evolutions Elite Trainer Box"


class Comps:
    """The eBay search account, as the search guard sees it."""

    paid_plan = True

    def __init__(self, total=136, used=0):
        self.total, self.used, self.aside = total, used, lambda: 0

    def day_total(self):
        return self.total

    def left_today(self):
        return self.total - self.used

    def on_pace(self):
        return self.left_today()

    def spare(self, *, for_shops=False):
        return max(0, ceil(self.left_today() - 0.6 * self.total - (0 if for_shops else self.aside()))) if self.paid_plan else 0

    def has_spare(self, *, for_shops=False):
        return self.spare(for_shops=for_shops) > 0


@pytest.fixture()
def comps(monkeypatch):
    account = Comps()
    monkeypatch.setattr(ebay_uk, "COMPSAPI", account)
    return account


@pytest.fixture()
def guard(app, comps):
    clock = SimpleNamespace(now=NOW.timestamp())
    guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name, lambda: clock.now)
    guard.clock, comps.aside = clock, guard.set_aside

    def spend(channel, title=ETB, **kw):
        why = SearchGuard.spend(guard, channel, title, **kw)
        comps.used += not why
        return why

    guard.spend = spend
    return guard


@pytest.fixture()
def history(app):
    return PriceHistory(app.state.session_factory)


def lego(number=10316, name="Rivendell", price=100.0, was=None, available=True, pid=None, published=""):
    return {"id": pid or number, "handle": f"lego-{number}", "title": f"LEGO Icons {name} {number}", "published_at": published,
            "variants": [{"price": str(price), "compare_at_price": str(was) if was else None, "available": available}]}


def sealed(name, price=50.0, available=True, published="", **kw):
    handle = name.lower().replace(" ", "-")
    return {"id": handle, "handle": handle, "title": name, "published_at": published,
            "variants": [{"price": str(price), "available": available}], **kw}


# ------------------------------------------------------------------------------------------------ one key per product
@pytest.mark.parametrize("title,other", [
    ("LEGO Marvel Daily Bugle 76178", "LEGO 76178 Super Heroes: Daily Bugle (3772 pieces)"),
    ("Sony WH-1000XM5 Wireless Headphones Black", "SONY WH1000XM5 noise cancelling headphones"),
    ("Pokémon TCG: Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions - Elite Trainer Box (Sealed)"),
    ("Pokemon Surging Sparks Booster Box (36x Packs)", "Pokemon TCG Surging Sparks Booster Box"),
])
def test_the_same_product_has_one_key_at_every_shop(title, other):
    assert product_key(title) and product_key(title) == product_key(other) and comparable(title, other)


@pytest.mark.parametrize("title,other", [
    ("LEGO Marvel Daily Bugle 76178", "LEGO Marvel Daily Bugle 76342"),
    ("Sony WH-1000XM4 Headphones", "Sony WH-1000XM5 Headphones"),
    ("Pokemon Surging Sparks Elite Trainer Box", "Pokemon Surging Sparks Booster Box"),
    ("One Piece OP-09 Emperors in the New World Booster Box", "One Piece OP-05 Emperors in the New World Booster Box"),
])
def test_another_version_is_never_the_same_product(title, other):
    assert product_key(title) != product_key(other) or not comparable(title, other)


@pytest.mark.parametrize("title", [
    "LEGO Daily Bugle", "Pokemon Elite Trainer Box", "Light Kit for LEGO 76178", "Livery Sticker Set for LEGO 11375",
    "Pokemon Prismatic Evolutions Booster Box Case (6 Boxes)", "Mystery Pokemon Booster Bundle", "Charizard ex 199/165"])
def test_a_title_that_could_be_several_things_gets_no_key(title):
    assert product_key(title) == ""


# ------------------------------------------------------------------------------------------- cross-shop price drops
def see(history, shop, price, title="LEGO Marvel Daily Bugle 76178", was=None, days_ago=5, page=""):
    url = f"https://{shop.lower().replace(' ', '')}.example/{page or 'p/' + title.lower().replace(' ', '-')}"
    return history.observe(url, title, shop, price, was, now=NOW - timedelta(days=days_ago))


def test_a_new_page_well_under_the_other_shops_is_a_price_drop(history):
    see(history, "Jadlam", 300)
    see(history, "Toy Barnhaus", 310)
    signal = see(history, "Brand New Shop", 199, days_ago=0)
    assert signal.kind == "shops" and signal.strong and round(signal.pct) == 35 and signal.points == 2
    assert signal.text == "📉 35% under the £305.00 average at 2 other shops"
    assert [d.shop for d in history.recent_drops(days=4000)] == ["Brand New Shop"]
    assert see(history, "Another Shop", 260, days_ago=0) is None  # 15% under is no drop


def test_one_other_shop_is_not_an_average(history):
    see(history, "Jadlam", 300)
    assert see(history, "Brand New Shop", 199, days_ago=0) is None


def test_a_different_model_never_makes_a_price_drop(history):
    """Two Daily Bugles share a name: one sells for £70, the other for £425."""
    see(history, "Jadlam", 300)
    see(history, "Toy Barnhaus", 310)
    assert see(history, "Brand New Shop", 70, title="LEGO Marvel Daily Bugle 76342", days_ago=0) is None
    assert see(history, "Brand New Shop", 70, title="LEGO Marvel Daily Bugle", days_ago=0, page="a") is None  # no number: not known
    assert see(history, "Brand New Shop", 25, title="Light Kit for LEGO Daily Bugle 76178", days_ago=0, page="b") is None


def test_one_overpriced_shop_does_not_make_the_rest_look_cheap(history):
    see(history, "Jadlam", 60)
    see(history, "Toy Barnhaus", 62)
    see(history, "Scalper", 200)
    assert see(history, "Brand New Shop", 58, days_ago=0) is None


def test_the_same_shop_twice_is_one_shop(history):
    see(history, "Smyths Toys UK (via HotUKDeals)", 300, page="a")
    see(history, "Smyths", 310, page="b")
    assert see(history, "Brand New Shop", 199, days_ago=0) is None


def test_old_prices_drop_out_of_the_average(history):
    see(history, "Jadlam", 300, days_ago=90)
    see(history, "Toy Barnhaus", 310, days_ago=90)
    assert see(history, "Brand New Shop", 199, days_ago=0) is None


def test_an_rrp_two_shops_agree_on_counts_and_one_shops_own_was_price_does_not(history):
    alone = see(history, "BargainMax", 59.99, was=99.99, days_ago=0)
    assert alone.kind == "clearance" and not alone.strong
    see(history, "Jadlam", 99.99, title="LEGO Icons Mayor Manor 11383")
    agreed = see(history, "BargainMax", 59.99, title="LEGO Icons Mayor Manor 11383", was=99.99, days_ago=0)
    assert agreed.kind == "rrp" and agreed.strong and "RRP" in agreed.text


def test_an_rrp_drop_must_be_the_cheapest_price_about(history):
    see(history, "Jadlam", 50.0, was=99.99, title="LEGO Icons Mayor Manor 11383")
    signal = see(history, "BargainMax", 59.99, title="LEGO Icons Mayor Manor 11383", was=99.99, days_ago=0)
    assert signal is None or not signal.strong


def shelf(title, price, was=None, url="", shop="s"):
    return {"title": title, "url": url or f"https://{shop}.example/{title.lower().replace(' ', '-')}", "price": price, "was": was}


def test_a_shops_list_is_compared_and_each_drop_is_reported_once(history, app):
    for shop, price in (("Jadlam", 300), ("Toy Barnhaus", 310)):
        assert history.observe_shop(shop, [shelf("LEGO Marvel Daily Bugle 76178", price, shop=shop)])[0] == {}
    item = shelf("LEGO Daily Bugle 76178", 199, shop="new")
    drops, usual = history.observe_shop("New Shop", [item, shelf("LEGO Botanicals Orchid 10311", 40)])
    assert list(drops) == [item["url"]] and usual == {item["url"]: 305.0}
    assert history.observe_shop("New Shop", [item])[0] == {}  # an hour later: already reported
    assert history.observe_shop("New Shop", [{**item, "price": 180}])[0]  # cheaper again
    with app.state.session_factory() as db:
        assert db.query(PriceDrop).count() == 1
        assert db.query(PricePoint).count() == 5  # an unchanged price is not stored every hour


def test_prices_stored_before_there_were_keys_are_used_too(history, app):
    with app.state.session_factory() as db:
        for i, shop in enumerate(("Jadlam", "Toy Barnhaus")):
            db.add(PricePoint(key=str(i), title="LEGO Marvel Daily Bugle 76178", shop=shop, price_gbp=300, seen_at=NOW - timedelta(days=3)))
        db.commit()
    assert see(history, "New Shop", 199, days_ago=0) is None
    assert history.fill_in_keys() == 2 and history.fill_in_keys() == 0
    assert see(history, "Newer Shop", 199, days_ago=0).strong


def test_a_discord_post_with_a_cross_shop_drop_gets_a_proper_check(app, client):
    """Not on any watchlist and on a page never seen: the drop alone gets it past the filters for ordinary posts."""
    history = app.state.price_history
    now = datetime.now(timezone.utc)
    for shop in ("Jadlam", "Toy Barnhaus"):
        history.observe(f"https://{shop[:3]}.example/p", "Brabantia KX4500 Cordless Kettle Matt Black", shop, 90.0, now=now - timedelta(days=2))
    body = {"guild_name": "g", "channel_name": "deals", "channel_id": "9", "message_id": "m1", "timestamp": now.isoformat(),
            "embeds": [{"title": "Brabantia KX4500 Cordless Kettle Matt Black", "url": "https://www.newshop.co.uk/kettle-kx4500",
                        "fields": [{"name": "Price", "value": "£40.00"}, {"name": "Retailer", "value": "New Shop"}]}]}
    client.post("/api/ingest", json=body, headers={"X-API-Key": "super-secret-ingest-key"})
    assert app.state.worker_pool.stats["ingest_price_drop"] == 1
    assert history.recent_drops()[0].why == "📉 56% under the £90.00 average at 2 other shops"


# --------------------------------------------------------------------------------------- how much a new shop may search
JAD, BARGAIN = shop_channel("Jadlam", "restock"), shop_channel("BargainMax", "new")


def test_a_new_shop_gets_five_searches_an_hour_whatever_it_posts(guard):
    kinds = ("new", "restock", "price-drop", "clearance")
    results = [guard.spend(shop_channel("Jadlam", kinds[i % 4]), ETB) for i in range(8)]  # hyped, and still held
    assert results.count("") == 5 and results[-1] == OVER_CAP
    assert bucket(JAD) == "shop-jadlam" and guard.today(JAD) == 5 and guard.room(JAD) == 0
    guard.clock.now += 3601
    assert guard.spend(JAD, ETB) == ""


def test_all_the_new_shops_share_ten_an_hour_and_a_fifth_of_the_day(guard, comps):
    comps.total = 100
    channels = [shop_channel(s.name, "new") for s in SHOPS[:6]]
    assert [guard.spend(c) for c in channels for _ in range(3)].count("") == 10
    guard.clock.now += 3601
    assert [guard.spend(c) for c in channels for _ in range(3)].count("") == 10
    guard.clock.now += 3601
    assert guard.held_today() == 20 and [guard.spend(c) for c in channels] == [OVER_CAP] * 6


def test_new_shops_never_touch_the_reserve(guard, comps):
    comps.used = 60  # 40% of the day gone or more: only the reserve is left
    comps.total = 100
    assert guard.spend(JAD, ETB) == RESERVED and guard.spend(WEEKLY_CHECK, ETB) == RESERVED
    assert guard.spend("some-discord-channel", ETB) == "" and guard.spend("proven-1", KETTLE) == ""


def test_a_new_shop_never_gets_a_second_search_and_a_proven_one_is_an_ordinary_channel(guard, comps):
    assert guard.spend(JAD, ETB) == "" and guard.spend(JAD, ETB, second=True) == OVER_CAP
    guard.is_proven = lambda name: name == "shop-jadlam-restock"
    comps.used = 90  # into the reserve
    assert [guard.spend(shop_channel("Jadlam", "new"), KETTLE) for _ in range(20)].count("") == 20
    assert guard.spend(BARGAIN, ETB) == RESERVED


def test_weak_channels_leave_the_shops_their_slice(guard, comps):
    comps.total, comps.used = 100, 29
    assert guard.set_aside() == 10
    assert guard.spend("weak-channel", KETTLE) == "" and guard.spend("weak-channel", KETTLE) == RESERVED
    assert guard.spend(JAD, ETB) == ""
    for shop in SHOPS:
        setattr(guard.settings, shop.setting, False)
    assert guard.set_aside() == 0  # nothing is held back for shops that are switched off


# ------------------------------------------------------------------------------------------------ reading the shops
class Shop:
    """One switched-on shop whose product list the test can change."""

    def __init__(self, app, guard, history, name="Jadlam", known=lambda text: False, answer=lambda payload: {"status": "queued"}):
        self.products, self.sent, self.calls, self.answered = [], [], [], True
        settings = app.state.settings
        for s in SHOPS:
            setattr(settings, s.setting, s.name == name)
        settings.shop_watch_magicmadhouse = False
        self.shop = next(s for s in SHOPS if s.name == name)

        async def handle(payload):
            self.sent.append((payload.channel_name, payload.embeds[0].title, payload.embeds[0].description))
            return answer(payload)

        def respond(request):
            self.calls.append(str(request.url))
            first = f"/collections/{self.shop.lists[0][0]}/products.json"
            page = self.products if request.url.path == first and "page=" not in str(request.url) else []
            return httpx.Response(200, json={"products": page})

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.watch = ShopWatch(settings, handle, watchlist=app.state.watchlist, http_client=self.client, known=known, guard=guard,
                               history=history)

    def read(self, *products):
        self.products, self.sent[:] = list(products), []
        if self.answered:  # what the last round sent on has had its search by now
            self.watch.finished([url for url, _ in self.watch.out.values()])
        asyncio.run(self.watch.poll())
        return self.sent


def test_the_first_read_only_learns_what_is_there(app, guard, history):
    shop = Shop(app, guard, history)
    assert shop.read(lego(price=100)) == []
    assert shop.read(lego(price=100)) == []
    assert shop.read(lego(price=65)) == [("shop-jadlam-price-drop", "LEGO Icons Rivendell 10316", "Price down from £100.00")]
    assert shop.read(lego(price=65)) == []  # its search was this hour's: not sent again


def test_only_the_best_listings_are_sent_and_the_rest_wait_their_turn(app, guard, history):
    shop = Shop(app, guard, history)
    sets = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100) for i in range(8)]
    shop.read(*sets)
    sale = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100 - 30 - i * 3) for i in range(8)]
    sent = shop.read(*sale)
    assert len(sent) == 5 and [t.split()[-1] for _, t, _ in sent] == ["10307", "10306", "10305", "10304", "10303"]  # deepest first
    assert len(shop.watch.waiting) == 3
    for _ in range(5):
        guard.spend(JAD)
    assert shop.read(*sale) == []  # the hour's five are used
    guard.clock.now += 3601
    gone = [*sale[:1], lego(10301, "Set Number B", price=67, available=False), *sale[2:]]
    assert sorted(t.split()[-1] for _, t, _ in shop.read(*gone)) == ["10300", "10302"]  # sold out: no longer worth a search


def test_junk_never_reaches_a_search(app, guard, history):
    shop = Shop(app, guard, history, name="Titan Cards")
    shop.read(sealed("Pokemon Old Product Elite Trainer Box"))
    assert shop.read(
        sealed("Pokemon Old Product Elite Trainer Box"),
        sealed("Charizard ex 199/165 Single Card", 60), sealed("PSA 10 Pikachu Graded Slab", 200),
        sealed("Pokemon Surging Sparks Booster Pack", 4), sealed("Ultra Pro Pokemon Card Sleeves", 12),
        sealed("Pokemon Surging Sparks Booster Box Case (6x)", 480), sealed("Friday Night Tournament", 15, product_type="Event Ticket"),
        sealed("Pokemon Prismatic Evolutions Elite Trainer Box Damaged Box", 60),
        sealed("Pokemon Phantasmal Flames Elite Trainer Box", 49.99),
    ) == [("shop-titan-cards-new", "Pokemon Phantasmal Flames Elite Trainer Box", "New on the shop")]


def test_an_old_product_that_turns_up_again_is_a_restock(app, guard, history):
    shop = Shop(app, guard, history, name="Titan Cards")
    shop.read(sealed("Pokemon Old Product Elite Trainer Box"))
    sent = shop.read(sealed("Pokemon Old Product Elite Trainer Box"), sealed("Pokemon Evolving Skies Elite Trainer Box", published="2024-01-01T09:00:00Z"))
    assert [c for c, _, _ in sent] == ["shop-titan-cards-restock"]


def test_a_drop_against_the_other_shops_is_found_on_the_first_read(app, guard, history):
    now = datetime.now(timezone.utc)
    for other in ("Toy Barnhaus", "BargainMax"):
        history.observe(f"https://{other[:3]}.example/r", "LEGO Icons Rivendell 10316", other, 400.0, now=now - timedelta(days=1))
    shop = Shop(app, guard, history)
    assert shop.read(lego(price=250)) == [
        ("shop-jadlam-clearance", "LEGO Icons Rivendell 10316", "📉 38% under the £400.00 average at 2 other shops")]


def test_a_product_the_app_knows_goes_straight_through_without_a_search_slot(app, guard, history):
    """The rest of the app then shows it as a restock or an "Also at" shop, instead of a second alert."""
    shop = Shop(app, guard, history, known=lambda text: "10316" in text)
    shop.read(lego(price=100, available=False))
    for _ in range(5):
        guard.spend(JAD)
    assert shop.read(lego(price=100)) == [("shop-jadlam-restock", "LEGO Icons Rivendell 10316", "Back in stock")]


def test_a_shops_post_is_never_left_for_the_hourly_check(app, monkeypatch):
    from app.services.normalizer import normalize_ingest_payload

    pool = app.state.worker_pool
    pool.settings.deal_ai_enabled = False

    async def refused(lead, *a):
        lead.not_priced = OVER_CAP
        return None

    monkeypatch.setattr(pool.fast_price, "price", refused)
    monkeypatch.setattr(pool, "_leave_for_claude", lambda lead: left.append(lead.channel_name))
    left = []
    for channel in (JAD, "some-channel"):
        payload = shop_payload("Jadlam", "restock", title=ETB, url="https://shop.example/etb", price=50).model_copy(update={"channel_name": channel})
        asyncio.run(pool.process_lead(normalize_ingest_payload(payload)[0]))
    assert left == ["some-channel"]


@pytest.mark.parametrize("title,price,kind,reason", [
    ("LEGO Star Wars AT-AT 75440", 45, TOYS, ""), ("LEGO Star Wars AT-AT", 45, TOYS, "LEGO without a set number"),
    ("Topps Premier League 26/27 Hobby Box", 90, TCG, ""), ("Pokemon Booster Box (36x Packs) Surging Sparks", 140, TCG, ""),
    ("Radiohead - Kid A Signed Vinyl LP", 120, VINYL, "too dear to risk"), ("LEGO 76178 Light Kit", 30, TOYS, "accessory"),
])
def test_the_free_checks(title, price, kind, reason):
    assert why_skip({"title": title, "price": price, "url": "https://s.example/p", "type": ""}, kind) == reason


def test_a_price_above_the_other_shops_is_not_worth_a_look():
    etb = {"title": ETB, "price": 120.0, "was": None}
    assert score(etb, TCG, "restock") > 0 and score(etb, TCG, "restock", usual=60.0) == 0
    assert score({"title": "LEGO City Bus 60500", "price": 30.0, "was": None}, TOYS, "new") == 0  # an ordinary set at full price


# ------------------------------------------------------------------------------------------------ switches and counts
def test_every_shop_has_its_own_switch_and_shows_its_searches(app, client, guard, monkeypatch):
    assert {s.setting for s in SHOPS} <= KEYS
    app.state.search_guard = guard
    monkeypatch.setattr(app.state.comps_api, "status", lambda: {
        "enabled": True, "left": 4000, "left_today": 100, "day_total": 136, "renews_text": "22 January", "last_error": None})
    guard.spend(JAD), guard.spend(BARGAIN), guard.spend(BARGAIN), guard.spend("some-discord-channel"), guard.spend("hotukdeals-lego-deals")
    login(client)
    page = client.get("/settings").text
    for shop in SHOPS:
        assert f'name="{shop.setting}"' in page
    counts = {key: page.split(f'data-searches="{key}"')[1].split("</span>")[0].split(">")[-1] for key in
              ("shop_watch_jadlam", "shop_watch_bargainmax", "shop_watch_assai", "discord_posts_enabled", "deal_feeds_enabled")}
    assert list(counts.values()) == ["1", "2", "0", "1", "1"]
    assert "may use 27 a day between them, 10 an hour and 5 an hour each" in page and "#shop-bargainmax" in page

    keep = {k: "1" for k in KEYS - {"shop_watch_jadlam"}}
    resp = client.post("/settings/sources", data={**keep, "shown": sorted(KEYS), "back": "settings"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/settings")
    assert app.state.settings.shop_watch_jadlam is False and app.state.settings.shop_watch_bargainmax is True
    client.post("/settings/sources", data={"shown": ["reddit_enabled"]})  # an older page that did not show the rest
    assert app.state.settings.shop_watch_bargainmax is True


def test_discord_can_be_switched_off(app, client):
    app.state.settings.discord_posts_enabled = False
    body = {"guild_name": "g", "channel_name": "deals", "channel_id": "9", "message_id": "m1", "content": f"{ETB} £50 https://shop.example/x"}
    resp = client.post("/api/ingest", json=body, headers={"X-API-Key": "super-secret-ingest-key"})
    assert resp.json()["reason"] == "switched_off"


# ------------------------------------------------------------------------------------------- the auto-watchlist: winners
@pytest.fixture()
def auto(app):
    app.state.settings.auto_watch_enabled = True
    return AutoWatch(app.state.session_factory, app.state.settings, app.state.watchlist)


def win(app, deal_id="w1", title="LEGO Icons Rivendell 10316", buy=100.0, value=200.0, sold=14, url="https://shop.example/rivendell", **kw):
    row = dict(id=deal_id, title=title, retailer="Jadlam", buy_url=url, category="LEGO", buy_price_gbp=buy, avg_sold_price_gbp=value,
               shipping_gbp=4.5, fee_amount_gbp=26.0, net_profit_gbp=69.5, net_roi_pct=69.5, qualified=True, sold_30d_count=sold,
               channel_name="deals", raw_text="")
    with app.state.session_factory() as db:
        deal = Deal(**{**row, **kw})
        deal.comps = [SoldComp(marketplace="eBay UK", price_gbp=value, url=f"https://www.ebay.co.uk/itm/{i}") for i in range(4)]
        db.add(deal)
        db.commit()
    return deal_id


def entries(app):
    with app.state.session_factory() as db:
        return db.query(WatchItem).order_by(WatchItem.id).all()


def test_a_fast_high_priority_deal_is_put_on_the_watchlist(app, auto):
    assert auto.consider(win(app)) == 1
    item, = entries(app)
    assert (item.source, item.kind, item.term, item.product_key) == ("auto", "sku", "LEGO 10316", "lego:10316")
    assert item.sold_30d == 14 and item.value_gbp == 200.0
    left = item.expires_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert timedelta(days=29, hours=23) < left <= timedelta(days=30)
    # £200 less 13% fees and postage with packaging, less £15 minimum profit; and no more than a 25% ROI allows
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    with app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings, item.user_id))
    from app.services.postage import with_postage

    payout = 200 * 0.87 - with_postage(runtime, item.note, 100.0, "LEGO").default_shipping_gbp
    assert item.payout_gbp == round(payout, 2) and item.target_price_gbp == round(min(payout - 15, payout / 1.25), 2)


def test_the_target_leaves_the_minimum_profit(app):
    runtime = SimpleNamespace(platform_fee_pct=10.0, default_shipping_gbp=5.0, min_net_profit_gbp=20.0, min_roi_pct=10.0,
                              size_based_postage=False, packaging_gbp=1.0)
    assert buy_target(100.0, runtime, "LEGO 10316") == (64.0, 84.0)  # 100 - 10 fees - 5 postage - 1 packaging - 20 profit


@pytest.mark.parametrize("change", [
    {"sold": 9}, {"sold": None}, {"net_profit_gbp": 20.0}, {"qualified": False}, {"title": "LEGO Rivendell"}])
def test_slow_ordinary_or_unclear_deals_are_not_added(app, auto, change):
    assert auto.consider(win(app, **change)) == 0 and entries(app) == []


def test_a_fresh_win_refreshes_the_entry_instead_of_adding_another(app, auto):
    auto.consider(win(app))
    with app.state.session_factory() as db:
        db.query(WatchItem).update({"expires_at": datetime.now(timezone.utc) + timedelta(days=2)})
        db.commit()
    assert auto.consider(win(app, "w2", title="LEGO 10316 Rivendell Lord of the Rings", value=250.0, url="https://other.example/r")) == 0
    item, = entries(app)
    assert item.value_gbp == 250.0 and item.expires_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc) + timedelta(days=29)


def test_an_entry_leaves_after_thirty_days_without_a_win(app, auto, client):
    auto.consider(win(app))
    with app.state.session_factory() as db:
        user = db.query(User).first()
        db.add(WatchItem(user_id=user.id, kind="sku", term="76178", created_at=NOW - timedelta(days=400)))  # by hand: stays
        db.commit()
    now = datetime.now(timezone.utc)
    assert auto.expire(now + timedelta(days=29)) == 0 and len(entries(app)) == 2
    with app.state.session_factory() as db:  # past its date but not cleaned up yet: already silent and off the page
        db.query(WatchItem).filter(WatchItem.source == "auto").update({"expires_at": now - timedelta(minutes=1)})
        db.commit()
    app.state.watchlist.invalidate()
    assert app.state.watchlist.check(post("LEGO Icons Rivendell 10316", 90), ["https://new.example/r"], "deals") == []
    login(client)
    assert "data-auto" not in client.get("/watchlist").text
    assert auto.expire() == 1 and [w.term for w in entries(app)] == ["76178"]


def test_your_own_entry_wins_and_a_removed_one_stays_away(app, auto, client):
    login(client)
    client.post("/watchlist", data={"term": "10316", "target_price_gbp": "80"})
    assert auto.consider(win(app)) == 0 and len(entries(app)) == 1

    auto.consider(win(app, "w2", title="LEGO Icons Eiffel Tower 10307", url="https://shop.example/eiffel"))
    item = next(w for w in entries(app) if w.source)
    client.post(f"/watchlist/{item.id}/delete")
    assert "10307" not in client.get("/watchlist").text
    assert auto.consider(win(app, "w3", title="LEGO Icons Eiffel Tower 10307", url="https://shop.example/eiffel2")) == 0
    assert app.state.watchlist.check(post("LEGO Icons Eiffel Tower 10307", 50), ["https://x.example/e"], "deals") == []


def test_the_page_tells_auto_entries_apart_and_keep_makes_one_yours(app, auto, client):
    login(client)
    client.post("/watchlist", data={"term": "76178"})
    auto.consider(win(app))
    page = client.get("/watchlist").text
    assert page.count("data-auto") == 1 and "14 sold in 30 days" in page and "without a fresh win" in page and "Added from" in page
    item = next(w for w in entries(app) if w.source)
    client.post(f"/watchlist/{item.id}/keep")
    assert "data-auto" not in client.get("/watchlist").text
    kept = next(w for w in entries(app) if w.id == item.id)
    assert kept.source == "" and kept.expires_at is None and auto.expire(datetime.now(timezone.utc) + timedelta(days=90)) == 0
    other = register_user(app, "second@example.com")
    assert other.post(f"/watchlist/{item.id}/keep", follow_redirects=False).status_code == 404


def test_auto_entries_do_not_use_up_your_own_allowance(app, auto, client, monkeypatch):
    monkeypatch.setattr("app.routers.watchlist.MAX_ITEMS_PER_USER", 1)
    auto.consider(win(app))
    login(client)
    assert client.post("/watchlist", data={"term": "76178"}, follow_redirects=False).status_code == 303
    assert client.post("/watchlist", data={"term": "10307"}, follow_redirects=False).status_code == 400


def post(title, price):
    return f"[Embed 1]\nTitle: {title}\nURL: https://new.example/r\nPrice: £{price:.2f}\nRetailer: New Shop"


def test_an_auto_entry_alerts_on_the_exact_product_at_or_under_its_target(app, auto):
    auto.consider(win(app))
    watch, item = app.state.watchlist, entries(app)[0]
    check = lambda title, price, url="https://new.example/r": watch.check(post(title, price).replace("https://new.example/r", url), [url], "deals")  # noqa: E731
    assert check("LEGO Icons Rivendell 10316", item.target_price_gbp + 5) == []
    assert check("Light Kit for LEGO Rivendell 10316", 20, "https://new.example/light") == []
    assert check("LEGO Icons Rivendell 10316", 100, "https://shop.example/rivendell") == []  # the deal it came from, posted again
    hit, = check("LEGO Rivendell 10316 The Lord of the Rings", 90)
    assert hit.source == "auto" and hit.profit_gbp == round(item.payout_gbp - 90, 2)
    assert check("LEGO Rivendell 10316 The Lord of the Rings", 90) == []  # once
    from app.services.watchlist import hit_alert

    title, body = hit_alert(hit)[:2]
    assert title.startswith("AUTO WATCHLIST HIT") and f"£{hit.profit_gbp:.2f} profit" in body


def test_one_alert_for_one_deal(app, auto, monkeypatch):
    """The watchlist alert already said the profit, so the deal alert for the same page is held back."""
    from app.services import worker

    sent = []

    async def send(deal, *a, **k):
        sent.append(deal.id)
        return {"fcm": True}

    monkeypatch.setattr(worker, "send_deal_notifications", send)
    auto.consider(win(app))
    watch = app.state.watchlist
    assert watch.check(post("LEGO Icons Rivendell 10316", 90), ["https://new.example/r"], "deals")
    for deal_id, url in (("w2", "https://new.example/r?utm=1"), ("w3", "https://elsewhere.example/r")):
        win(app, deal_id, url=url)
        with app.state.session_factory() as db:
            deal = db.get(Deal, deal_id)
            _ = deal.comps
        asyncio.run(worker.dispatch_user_notifications(deal, app.state.settings, app.state.session_factory, already_told=watch.already_told))
    assert sent == ["w3"]


def test_the_worker_adds_winners_by_itself(app, monkeypatch):
    async def quiet(*a, **k):
        return {}

    monkeypatch.setattr("app.services.worker.send_deal_notifications", quiet)
    app.state.settings.auto_watch_enabled = True
    win(app)
    with app.state.session_factory() as db:
        deal = db.get(Deal, "w1")
        _ = deal.comps
    asyncio.run(app.state.worker_pool._announce(deal))
    assert [w.term for w in entries(app)] == ["LEGO 10316"]
    app.state.settings.auto_watch_enabled = False
    win(app, "w2", title="LEGO Icons Eiffel Tower 10307")
    assert app.state.auto_watch.consider("w2") == 0


# ------------------------------------------------------------------------------------------- the weekly release check
class Pool:
    """Prices whatever it is given from a table, spending a search each time as the real one does."""

    def __init__(self, guard, table):
        self.guard, self.table, self.asked = guard, table, []
        self.fast_price = SimpleNamespace(price=self._radar)

    def _look(self, lead):
        title = next(line for line in lead.unified_text.splitlines() if line.startswith("Title:"))[7:]
        lead.not_priced = self.guard.spend(lead.channel_name, title)
        if lead.not_priced:
            return None
        self.asked.append(title)
        return next((v for name, v in self.table.items() if name in title), None)

    async def process_lead(self, lead):
        found = self._look(lead)
        return SimpleNamespace(avg_sold_price_gbp=found[0], sold_30d_count=found[1]) if found else None

    async def _radar(self, lead, runtime):
        found = self._look(lead)
        return SimpleNamespace(research=SimpleNamespace(avg_sold_price_gbp=found[0], sold_30d_count=found[1])) if found else None


def target(title, price=50.0, group="lego", was=None):
    return {"group": group, "title": title, "url": f"https://shop.example/{title.lower().replace(' ', '-')}", "price": price, "was": was,
            "image": "", "shop": "Jadlam", "seen": 0}


def sweep(app, auto, guard, targets, table, now=lambda: NOW):
    app.state.settings.weekly_sweep_enabled = True
    pool = Pool(guard, table)
    found = {product_key(t["title"]): t for t in targets}
    return WeeklySweep(app.state.settings, app.state.session_factory, auto, guard, pool, lambda: found, now=now), pool


def test_the_weekly_check_adds_what_sells_well_above_retail(app, auto, guard):
    table = {"10316": (120.0, 12), "10307": (120.0, 4), "10311": (120.0, 1), "21325": (58.0, 30)}
    names = [f"LEGO Icons Set {n}" for n in (10316, 10307, 10311, 21325, 31386)]
    job, pool = sweep(app, auto, guard, [target(n) for n in names], table)
    assert asyncio.run(job.tick()) == 5
    assert sorted(w.term for w in entries(app)) == ["LEGO 10307", "LEGO 10316"]  # fast, and steady
    assert {w.source for w in entries(app)} == {"radar"}
    results = {c["title"][-5:]: c["result"] for c in job.state["checked"]}
    assert "too slow" in results["10311"] and "not enough above retail" in results["21325"] and results["31386"] == "no usable eBay sales"
    assert job.status()["checked"] == 5 and job.status()["added"] == 2


def test_the_weekly_check_keeps_to_its_searches_and_to_once_a_week(app, auto, guard):
    clock = SimpleNamespace(now=NOW)
    names = [target(f"LEGO Icons Set {10300 + i}") for i in range(30)]
    job, pool = sweep(app, auto, guard, names, {}, now=lambda: clock.now)
    assert asyncio.run(job.tick()) == 5 and asyncio.run(job.tick()) == 0  # five an hour, like any new shop
    for _ in range(6):
        guard.clock.now += 3601
        asyncio.run(job.tick())
    assert len(pool.asked) == 18 and len(set(pool.asked)) == 18
    again = WeeklySweep(app.state.settings, app.state.session_factory, auto, guard, pool, job.shop_targets, now=lambda: clock.now)
    guard.clock.now += 3601
    assert asyncio.run(again.tick()) == 0  # a restart does not start the week again
    clock.now += timedelta(days=7)
    guard.clock.now += 7 * 86400
    assert asyncio.run(again.tick()) == 5 and len(set(pool.asked)) == 23  # next week: the ones not tried yet


def test_the_weekly_check_waits_when_only_the_reserve_is_left(app, auto, guard, comps):
    comps.used = 100
    job, pool = sweep(app, auto, guard, [target("LEGO Icons Rivendell 10316")], {"10316": (120.0, 12)})
    assert asyncio.run(job.tick()) == 0 and pool.asked == [] and job.state["tried"] == {}


SIGNED = [f"The {name} Chronicles Signed Limited Edition Hardback" for name in ("Amaryllis", "Bobcat", "Clementine", "Dragon", "Eleanor")]


def test_a_full_lane_does_not_hold_up_the_weekly_check(app, auto, guard):
    """Others took the book lane's searches of the hour: the sets behind the books in line are checked all the same."""
    assert [guard.spend(JAD, SIGNED[i]) for i in range(2)] == ["", ""]
    names = [*(target(t, 90.0) for t in SIGNED), *(target(f"LEGO Icons Set {10300 + i}") for i in range(4))]
    job, pool = sweep(app, auto, guard, names, {})
    assert asyncio.run(job.tick()) == 4 and all("LEGO" in t for t in pool.asked) and job.wants() == 3
    guard.clock.now += 3601
    assert asyncio.run(job.tick()) == 2 and pool.asked[4:] == SIGNED[:2]  # the lane's next two
    guard.clock.now += 3601
    assert asyncio.run(job.tick()) == 0 and job.wants() == 0  # its four a day are used: nothing is kept free for the rest


def test_what_the_weekly_check_tried_is_known_by_its_name_too(app, auto, guard):
    """An update can give a product another key: that is no reason to pay for it again."""
    job, pool = sweep(app, auto, guard, [target("LEGO Icons Set 10316"), target("LEGO Icons Set 10307")], {})
    asyncio.run(job.tick())
    state = json.loads(job.path.read_text())
    assert len(state["checked"]) == 2
    for tried in ({f"old key {i}": day for i, day in enumerate(state["tried"].values())},  # what the version before wrote ...
                  {("old key" if k.startswith("lego") else k): day for k, day in state["tried"].items()}):  # ... and this one
        job.path.write_text(json.dumps({**state, "tried": tried}))
        after = WeeklySweep(app.state.settings, app.state.session_factory, auto, guard, pool, job.shop_targets, now=lambda: NOW)
        assert after.targets() == []


def test_the_radars_releases_are_checked_and_take_turns_with_the_shops(app, auto, guard):
    with app.state.session_factory() as db:
        for title, when, price in (("Pokemon Perfect Order Elite Trainer Box", "2026-12-20", 50.0),
                                   ("Pokemon Far Off Elite Trainer Box", "2027-06-01", 50.0), ("Pokemon No Price Elite Trainer Box", "2026-12-20", None)):
            db.add(Raffle(id=title[8:14], title=title, source="radar", status="open", release_date=when, retail_price_gbp=price,
                          entry_url="https://shop.example/etb", retailer="A Shop"))
        db.commit()
    job, pool = sweep(app, auto, guard, [target("LEGO Icons Set 10316"), target("LEGO Icons Set 10307", 90.0),
                                         target("Pokemon Phantasmal Flames Elite Trainer Box", group="cards")],
                      {"Perfect Order": (110.0, 40)})
    assert [t["title"] for _, t in job.targets()] == [
        "Pokemon Perfect Order Elite Trainer Box", "Pokemon Phantasmal Flames Elite Trainer Box", "LEGO Icons Set 10307", "LEGO Icons Set 10316"]
    asyncio.run(job.tick())
    item, = entries(app)
    assert (item.kind, item.source, item.product_key.split(":")[0]) == ("product", "radar", "name")


def test_what_counts_as_a_weekly_target():
    old = "2024-01-01T00:00:00Z"
    lego_set = {"title": "LEGO Icons Rivendell 10316", "price": 400.0, "published": old}
    assert weekly_target({**lego_set, "price": 200.0}, TOYS) == "lego" and weekly_target(lego_set, TOYS) == ""  # too dear to try
    assert weekly_target({"title": "LEGO City Bus 60500", "price": 40.0, "published": datetime.now(timezone.utc).isoformat()}, TOYS) == ""
    fresh = {"title": "One Piece OP-15 Booster Box", "price": 100.0, "published": datetime.now(timezone.utc).isoformat()}
    assert weekly_target(fresh, TCG) == "cards" and weekly_target({**fresh, "published": old}, TCG) == ""


def test_health_shows_the_new_parts(client):
    body = client.get("/health").json()
    assert set(body["auto_watch"]["weekly_check"]) >= {"week", "checked", "of"}
    assert len(body["shop_watch"]["shops"]) == len(SHOPS) + 1 and "waiting_for_a_search" in body["shop_watch"]
    assert json.dumps(body)


# ------------------------------------------------------------------------------- found by the review before it went live
@pytest.mark.parametrize("title,other,same", [
    ("Samsung 990 Pro 2TB NVMe SSD MZ-V9P2T0", "Samsung 990 Pro 4TB NVMe SSD MZ-V9P2T0", False),
    ("MSI GeForce RTX 5070 Ti Gaming", "MSI GeForce RTX 5070 Gaming", False),
    ("Pokemon Surging Sparks Booster Box (36 Packs)", "Pokemon Surging Sparks Booster Box (18 Packs)", False),
    ("Sony WH-1000XM5 Headphones", "Sony WH-1000XM5 Headphones Replacement Ear Pads", False),
    ("LEGO Star Wars AT-AT 75313", "LEGO 75313 AT-AT Wall Mount", False),
    ("Pokemon Scarlet & Violet 8: Surging Sparks Elite Trainer Box", "Pokemon TCG Surging Sparks Elite Trainer Box", True),
    ("Disney Lorcana: Azurite Sea Illumineer's Trove", "Lorcana Azurite Sea Illumineers Trove", True),
])
def test_versions_sizes_and_extras_are_told_apart_both_ways(title, other, same):
    for a, b in ((title, other), (other, title)):
        assert (bool(product_key(a)) and product_key(a) == product_key(b) and comparable(a, b)) is same


def test_a_pages_own_price_drop_is_noticed_by_the_shop_reader(history):
    item = shelf("LEGO Icons Rivendell 10316", 300, shop="jadlam")
    history.observe_shop("Jadlam", [item], now=NOW - timedelta(days=9))
    signals, _ = history.observe_shop("Jadlam", [{**item, "price": 180}], now=NOW)
    assert signals[item["url"]].kind == "drop" and round(signals[item["url"]].pct) == 40


def test_a_shops_page_posted_on_discord_is_not_a_second_shop(history):
    url = "https://www.jadlamracingmodels.com/products/rivendell"
    history.observe_shop("Jadlam", [{**shelf("LEGO Icons Rivendell 10316", 300), "url": url}], now=NOW - timedelta(days=3))
    history.observe(url, "LEGO Icons Rivendell 10316", "Jadlamracingmodels", 300, now=NOW - timedelta(days=2))
    assert see(history, "New Shop", 199, title="LEGO Icons Rivendell 10316", days_ago=0) is None
    for name in ("Some Shop", "someshop.co.uk online"):  # nor is any other page under two names
        history.observe("https://x.example/p/10307", "LEGO Icons Eiffel Tower 10307", name, 300 if name == "Some Shop" else 310, now=NOW - timedelta(days=2))
    assert see(history, "New Shop", 199, title="LEGO Icons Eiffel Tower 10307", days_ago=0) is None


def test_a_discord_channel_named_after_a_shop_is_not_a_shop_watcher(app, guard, client):
    guard.is_proven = lambda name: False
    assert bucket("⚡┇shop-disney-online") == "shop-disney-online" and not guard.is_held("⚡┇shop-disney-online")
    assert guard.used_by("discord-*") == 0 and guard.spend("shop-disney-online", ETB) == "" and guard.used_by("discord-*") == 1
    # nor does a stranger's post skip the filters by using a shop watcher's channel name
    body = {"guild_name": "Someone", "channel_name": JAD, "channel_id": "9", "message_id": "m1", "timestamp": datetime.now(timezone.utc).isoformat(),
            "embeds": [{"title": "PSA 10 Charizard Graded Slab", "url": "https://x.example/p", "fields": [{"name": "Price", "value": "£40.00"}]}]}
    resp = client.post("/api/ingest", json=body, headers={"X-API-Key": "super-secret-ingest-key"})
    assert resp.json()["status"] == "ignored"


def test_searches_still_on_their_way_count_as_used(test_settings):
    """Several workers start at once: each must see the others' searches, or together they eat into the reserve."""
    from app.services.compsapi import CompsApi

    test_settings.compsapi_key = "k"
    seen = []

    async def run():
        gate = asyncio.Event()

        async def respond(request):
            await gate.wait()
            return httpx.Response(200, json={"items": []}, headers={"X-Quota-Monthly": "5000", "X-Quota-Used": "10"})

        api = CompsApi(test_settings, httpx.AsyncClient(transport=httpx.MockTransport(respond)), now=lambda: NOW)
        api._save({**api._load(), "paid": True, "quota": 5000, "used": 0})
        before, total = api.left_today(), api.day_total()
        jobs = [asyncio.create_task(api.sold_comps("lego 10316")) for _ in range(3)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        seen.extend([before - api.left_today(), total - api.day_total(), before - total + total - api.left_today()])
        gate.set()
        await asyncio.gather(*jobs)
        assert api._in_flight == 0

    asyncio.run(run())
    assert seen == [3, 0, 3]


def test_the_shops_share_ends_where_the_reserve_begins(guard, comps):
    comps.total, comps.used = 100, 37
    assert guard.room_together() == 3 and [guard.spend(JAD) for _ in range(4)] == ["", "", "", RESERVED]


def test_a_proven_shop_does_not_use_up_the_others_share(guard, comps):
    comps.total = 1000
    guard.is_proven = lambda name: name.startswith("shop-bargainmax-")
    for _ in range(9):
        guard.spend(BARGAIN)
    assert guard.held_today() == 0 and guard.room_together() == 10


def test_a_shops_failed_search_does_not_close_a_hyped_product_for_a_week(guard, app):
    from app.models import SearchMiss

    guard.remember_dead_end("etb", JAD, ETB)
    guard.remember_dead_end("kettle", JAD, KETTLE)
    with app.state.session_factory() as db:
        days = {row.title: round((row.until.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds() / 86400) for row in db.query(SearchMiss)}
    assert days == {ETB: 1, KETTLE: 7}


def test_a_shop_proves_itself_on_its_own_searches(app):
    picker = app.state.channel_picker
    names = ("Rivendell 10316", "Eiffel Tower 10307", "Titanic 10294", "Notre-Dame 21061", "Orient Express 21344", "Concorde 10318")
    for i, name in enumerate(names):  # restocks of what the app had already priced
        win(app, f"m{i}", title=f"LEGO Icons {name}", channel_name=JAD, model_used="Saved price from 1 Dec (no new lookup)")
    picker.refresh()
    assert not any(picker.is_proven(shop_channel("Jadlam", kind)) for kind in ("new", "restock"))
    for i in range(6):  # one product found again and again
        win(app, f"r{i}", channel_name=JAD, model_used="eBay sales")
    picker.refresh()
    assert not picker.is_proven(JAD)
    for i, name in enumerate(names):
        win(app, f"o{i}", title=f"LEGO Icons {name}", channel_name=shop_channel("Jadlam", "new"), model_used="eBay sales")
    picker.refresh()
    assert picker.is_proven(JAD)  # its different finds count together, whatever kind of post they were


def test_an_unproven_shops_winner_gets_its_last_look_only_from_the_spare_searches(app, guard, comps):
    from app.services.market_check import MarketCheck

    asked = []

    class Api(Comps):
        async def fetch(self, url, params):
            asked.append(url)
            return {"items": []}

    api = Api()
    check = MarketCheck(api, app.state.settings, app.state.session_factory)
    check.guard = guard
    win(app, "shop", channel_name=JAD), win(app, "discord", channel_name="deals")
    with app.state.session_factory() as db:
        shop, discord = db.get(Deal, "shop"), db.get(Deal, "discord")
        _ = shop.comps, discord.comps
    comps.used = 100  # into the reserve
    asyncio.run(check.look(shop))
    assert asked == [] and guard.today(JAD) == 0
    asyncio.run(check.look(discord))
    assert len(asked) == 2 and guard.today("deals") == 2
    comps.used = 0
    asyncio.run(check.look(shop))
    assert len(asked) == 4 and guard.today(JAD) == 2


def test_an_old_settings_page_leaves_the_new_switches_alone(app, client):
    app.state.settings.shop_watch_jadlam = app.state.settings.shop_watch_totalcards = True
    login(client)
    client.post("/settings/sources", data={"watchlist_enabled": "1"})  # opened before the update: no list of what it showed
    assert app.state.settings.shop_watch_jadlam is True and app.state.settings.shop_watch_totalcards is False


@pytest.mark.parametrize("title,reason", [
    ("LEGO Icons Sherlock Holmes: Book Nook 10351", ""), ("LEGO Botanicals Lucky Bamboo 10344", ""),
    ("LEGO Scooby-Doo The Mystery Machine 75904", ""), ("LEGO Mystery Box 5 Sets 10344", "case, bundle or mystery lot"),
    ("LEGO Storage Brick 40174", "accessory"), ("LEGO Darth Vader Keyring 850996", "accessory")])
def test_real_sets_with_odd_names_are_kept(title, reason):
    assert why_skip({"title": title, "price": 60, "url": "https://s.example/p", "type": ""}, TOYS) == reason


def test_singles_and_used_stock_never_get_through_as_known_products(app, guard, history):
    shop = Shop(app, guard, history, name="Titan Cards", known=lambda text: True)
    single, slab, used = "Charizard ex 199/165 Single Card", "PSA 10 Pikachu Graded Slab", "Pokemon Surging Sparks Booster Box Damaged"
    shop.read(*(sealed(t, 100) for t in (single, slab, used, ETB)))
    assert [t for _, t, _ in shop.read(*(sealed(t, 60) for t in (single, slab, used, ETB)))] == [ETB]


def test_a_product_taken_off_the_list_and_put_back_is_a_restock(app, guard, history):
    shop = Shop(app, guard, history, name="Titan Cards")
    other = sealed("Pokemon Other Product Elite Trainer Box")
    shop.read(sealed(ETB, published="2024-01-01T09:00:00Z"), other)
    assert shop.read(other) == [] and shop.read() == []  # an empty list is a list too
    assert shop.read(sealed(ETB, published="2024-01-01T09:00:00Z")) == [("shop-titan-cards-restock", ETB, "Back in stock")]


def test_a_page_that_could_not_be_read_makes_nothing_sold_out_or_new(app, guard, history):
    shop = Shop(app, guard, history, name="Titan Cards")
    shop.read(sealed(ETB))
    good = shop.client
    for bad in (httpx.Response(500), httpx.Response(200, text="<html>Just a moment</html>")):
        shop.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request, bad=bad: bad))
        assert shop.read(sealed(ETB)) == []
    shop.watch.http_client = good
    assert shop.read(sealed(ETB)) == []


def test_an_old_product_moving_up_a_long_list_is_not_back_in_stock():
    from app.services.shop_watch import ShopifyProducts

    shop = ShopifyProducts("Total Cards", "https://totalcards.net", "shop_watch_totalcards")
    item = lambda pid, when: {"id": pid, "title": ETB, "url": "u", "price": 50.0, "was": None, "available": True, "image": "", "published": when}  # noqa: E731
    shop.changes([item("1", "")], whole=False)
    fresh = datetime.now(timezone.utc).isoformat()
    assert [c.kind for c in shop.changes([item("1", ""), item("2", "2024-01-01T00:00:00Z"), item("3", fresh)], whole=False)] == ["new"]


def test_a_shop_that_answers_430_is_left_alone_for_a_day(app, guard, history):
    shop, calls = Shop(app, guard, history), []
    shop.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(1) or httpx.Response(430)))
    shop.read(), shop.read()
    assert len(calls) == 1
    shop.watch._save(shop.watch._snapshot())
    after_update = ShopWatch(app.state.settings, None, http_client=shop.watch.http_client, guard=guard)
    asyncio.run(after_update.poll())
    assert len(calls) == 1  # an update does not ask it again


def test_a_listing_whose_search_was_refused_or_failed_takes_its_place_again(app, guard, history):
    shop = Shop(app, guard, history)
    shop.read(lego(price=100))
    assert len(shop.read(lego(price=60))) == 1 and shop.watch.waiting == {}
    url = "https://www.jadlamracingmodels.com/products/lego-10316"
    assert shop.watch.put_back([url.replace("www.", "")]) and list(shop.watch.waiting) == [url]  # the app's links have no "www."
    assert len(shop.read(lego(price=60))) == 1  # the next hour's round sends it again
    assert shop.watch.put_back([url]) and len(shop.read(lego(price=60))) == 1
    assert not shop.watch.put_back([url]) and shop.watch.waiting == {}  # three goes, then it is let go


def test_a_listing_waits_in_the_queue_while_its_lane_is_full(app, guard, history):
    """The books share two searches an hour and four a day with every weak channel. Sent on now, the third would be refused, and after three
    such goes within minutes it was dropped for three days."""
    shop, sets = Shop(app, guard, history), [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100) for i in range(2)]
    books = [sealed(t, 40.0, product_type="Pokemon Books") for t in SIGNED]
    shop.read(*sets)
    first = shop.read(*sets, *books)
    assert len(first) == 2 and len(shop.watch.waiting) == 3 and all("Signed" in title for _, title, _ in first)
    assert guard.lanes_of(item.payload for _, item in shop.watch.out.values()) == {"book": 2}
    assert [guard.spend(channel, title) for channel, title, _ in first] == ["", ""]
    cheaper = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=99 - 20) for i in range(2)]
    sent = shop.read(*cheaper, *books)
    assert len(sent) == 2 and all("LEGO" in title for _, title, _ in sent) and len(shop.watch.waiting) == 3  # behind the books, and not held up
    assert [guard.spend(channel, title) for channel, title, _ in sent] == ["", ""]
    assert shop.read(*cheaper, *books) == [] and {item.tries for item in shop.watch.waiting.values()} == {0}
    guard.clock.now += 3601
    assert len(shop.read(*cheaper, *books)) == 2 and len(shop.watch.waiting) == 1


def test_the_worker_gives_a_failed_shop_search_back(app, client, monkeypatch):
    from app.services.normalizer import normalize_ingest_payload

    pool, given = app.state.worker_pool, []
    pool.settings.deal_ai_enabled = False
    monkeypatch.setattr(app.state.shop_watch, "put_back", lambda urls: given.append(urls) or True)

    async def nothing(lead, *a):
        lead.not_priced = reason
        return None

    monkeypatch.setattr(pool.fast_price, "price", nothing)
    payload = shop_payload("Jadlam", "price-drop", title=ETB, url="https://www.jadlamracingmodels.com/products/etb", price=50)
    for reason in (RESERVED, "not_priced_few_matches"):
        asyncio.run(pool.process_lead(normalize_ingest_payload(payload)[0]))
    assert len(given) == 1 and given[0][0].endswith("jadlamracingmodels.com/products/etb")


def test_a_shops_second_price_cut_in_a_day_is_not_a_repeat(app, monkeypatch):
    from app.routers.ingest import handle_payload

    queued = []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    cut = lambda price: shop_payload("Jadlam", "price-drop", title=ETB, url="https://www.jadlamracingmodels.com/products/etb", price=price, was=80)  # noqa: E731
    results = [asyncio.run(handle_payload(app, cut(price)))["status"] for price in (60, 60, 45)]
    assert results == ["queued", "ignored", "queued"] and len(queued) == 2


def test_a_signed_record_at_full_price_is_not_thrown_out_for_having_no_discount(app, monkeypatch):
    from app.routers.ingest import handle_payload

    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    record = shop_payload("Assai Records", "restock", title="Fontaines D.C. Romance Signed Dinked Vinyl LP", url="https://assai.co.uk/products/romance", price=32)
    assert asyncio.run(handle_payload(app, record))["status"] == "queued"


def test_what_the_shop_watchers_know_outlives_an_update(app, guard, history):
    shop = Shop(app, guard, history)
    sets = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100) for i in range(8)]
    shop.read(*sets)
    shop.read(*[lego(10300 + i, f"Set Number {chr(65 + i)}", price=60) for i in range(8)])
    shop.watch.finished([url for url, _ in shop.watch.out.values()])  # all five had their answer before the update
    shop.watch._save(shop.watch._snapshot())
    after = Shop(app, guard, history)
    assert len(after.watch.waiting) == 3 and len(after.watch.sent) == 5
    guard.clock.now += 3601
    # what waited goes out, a price cut made during the update is noticed, and nothing already checked is sent again
    now = [lego(10300, "Set Number A", price=40)] + [lego(10300 + i, f"Set Number {chr(65 + i)}", price=60) for i in range(1, 8)]
    assert len(after.read(*now)) == 4
    after.watch.path.write_text("not json", encoding="utf-8")
    assert Shop(app, guard, history).read(*now) == []


def test_a_waiting_listing_follows_the_shops_price(app, guard, history):
    shop = Shop(app, guard, history)
    shop.read(lego(price=100), lego(10307, "Eiffel Tower", price=100))
    for _ in range(5):
        guard.spend(JAD)
    shop.read(lego(price=65), lego(10307, "Eiffel Tower", price=65))
    shop.read(lego(price=63))  # one is a little cheaper, the other is off the list
    item, = shop.watch.waiting.values()
    assert item.price == 63 and [f.value for f in item.payload.embeds[0].fields if f.name == "Price"] == ["£63.00"]


def test_the_memory_answers_for_a_whole_list_as_it_does_for_one(app):
    memory = app.state.worker_pool.product_memory
    win(app)
    with app.state.session_factory() as db:
        db.add(Raffle(id="r", title="Pokemon Perfect Order Elite Trainer Box", source="radar", status="open", recommendation="enter",
                      retail_price_gbp=50.0, est_resale_low_gbp=90.0, release_date="2026-12-20"))
        db.commit()
    texts = [post(t, 50) for t in ("LEGO Icons Rivendell 10316", "LEGO Icons Rivendell 10999", "Pokemon Perfect Order Elite Trainer Box", KETTLE)]
    assert memory.knows_which(texts) == [memory.knows(t) for t in texts] == [True, False, True, False]
    assert memory.knows_which(texts, radar=False) == [True, False, False, False]


def test_an_auto_entry_needs_a_clear_price_and_a_shop(app, auto):
    auto.consider(win(app))
    watch, name = app.state.watchlist, "LEGO Icons Rivendell 10316"
    assert watch.check(f"{name} save £80 today, was £400 https://new.example/r", ["https://new.example/r"], "deals") == []
    assert watch.check(f"Title: {name}\nURL: https://www.ebay.co.uk/itm/12345\nPrice: £90.00", ["https://www.ebay.co.uk/itm/12345"], "deals") == []
    assert len(watch.check(post(name, 90), ["https://new.example/r"], "deals")) == 1


def test_a_cheaper_price_gets_through_and_the_same_one_stays_quiet(app, auto):
    auto.consider(win(app))
    watch, user = app.state.watchlist, entries(app)[0].user_id
    check = lambda price, url="https://new.example/r": len(watch.check(  # noqa: E731
        post("LEGO Icons Rivendell 10316", price).replace("https://new.example/r", url), [url], "deals"))
    assert [check(100), check(99.5), check(80)] == [1, 0, 1]
    assert [check(95, "https://b.example/r"), check(80), check(95, "https://b.example/r")] == [1, 0, 0]  # not only the last page
    told = lambda title, price: watch.already_told(user, title, "https://new.example/r", price)  # noqa: E731
    assert told("LEGO Icons Rivendell 10316", 80) and not told("LEGO Icons Rivendell 10316", 60)
    assert not told("LEGO Icons Eiffel Tower 10307", 80)  # another product on the same page is news


def test_your_own_entry_speaks_for_an_auto_one(app, auto, client):
    auto.consider(win(app))
    login(client)
    client.post("/watchlist", data={"term": "10316"})
    hit, = app.state.watchlist.check(post("LEGO Icons Rivendell 10316", 90), ["https://new.example/r"], "deals")
    assert hit.source == ""
    auto.consider(win(app, "w2", url="https://other.example/r"))
    assert [w.source for w in entries(app)] == [""]  # and the app's own entry makes way for yours


def test_switching_the_auto_watchlist_off_silences_it(app, auto):
    auto.consider(win(app))
    app.state.settings.auto_watch_enabled = False
    assert app.state.watchlist.check(post("LEGO Icons Rivendell 10316", 90), ["https://new.example/r"], "deals") == []


def test_the_apps_own_weekly_check_looks_at_the_radars_products(app, guard):
    """Each of them is on the release radar, which the app takes as "already known": here that must not rule them out."""
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        for title, advice in (("Pokemon Perfect Order Elite Trainer Box", "enter"), ("Pokemon Dull Release Elite Trainer Box", "skip")):
            db.add(Raffle(id=title[8:14], title=title, source="radar", status="open", recommendation=advice, retail_price_gbp=50.0,
                          est_resale_low_gbp=90.0, release_date=now.date().isoformat(), entry_url="https://shop.example/etb"))
        db.commit()
    assert [t["title"] for _, t in app.state.weekly_sweep.targets()] == ["Pokemon Perfect Order Elite Trainer Box"]


def test_one_product_ebay_will_not_answer_for_does_not_hold_up_the_week(app, auto, guard):
    job, pool = sweep(app, auto, guard, [target("LEGO Icons Set 10316"), target("LEGO Icons Set 10307")], {"10307": (120.0, 12)})
    real = pool.process_lead

    async def flaky(lead):
        found = await real(lead)
        lead.lookup_failed = "10316" in lead.unified_text
        return found

    pool.process_lead = flaky
    asyncio.run(job.tick())
    assert [w.term for w in entries(app)] == ["LEGO 10307"] and [c["title"] for c in job.state["checked"]] == ["LEGO Icons Set 10307"]
    asyncio.run(job.tick())
    assert job.targets() == []  # two goes, then it is left for another week


def test_the_hourly_checks_winners_are_watched_too(app, monkeypatch):
    sent = []

    async def send(deal, *a, already_told=None, **k):
        sent.append(already_told)
        return False

    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", send)
    app.state.settings.auto_watch_enabled = True
    win(app)
    with app.state.session_factory() as db:
        deal = db.get(Deal, "w1")
        _ = deal.comps
    asyncio.run(app.state.claude_backlog._notify(deal))
    assert sent == [app.state.watchlist.already_told] and [w.term for w in entries(app)] == ["LEGO 10316"]


def test_no_reader_names_the_project():
    from app.services import alert_speed, deal_feeds, drop_calendar, link_checker, reddit_feed, shop_watch

    names = [reader.USER_AGENT.lower() for reader in (alert_speed, deal_feeds, drop_calendar, link_checker, reddit_feed, shop_watch)]
    assert not [name for name in names if "resell" in name or "mozilla" in name or "@" in name]


@pytest.mark.parametrize("left,counted,requests", [(87, None, 6), (84, None, 3), (83, 12, 2), (82, 12, 0)])
def test_winners_that_arrive_together_do_not_reach_the_reserve(app, guard, monkeypatch, left, counted, requests):
    """Six known products of one shop come back at once and six workers take their last look: 136 a day, 82 of them kept."""
    from app.services.compsapi import CompsApi
    from app.services.market_check import MarketCheck

    app.state.settings.compsapi_key, asked = "k", []

    async def respond(request):
        asked.append(request)
        await asyncio.sleep(0.01)
        return httpx.Response(200, json={"items": []})

    api = CompsApi(app.state.settings, httpx.AsyncClient(transport=httpx.MockTransport(respond)), now=lambda: NOW.replace(hour=23))
    api._save({**api._load(), "paid": True, "quota": 136 * 30, "used": 136 - left, "today": 136 - left})
    guard.today("any")  # starts the guard's day
    guard._data["spare"], api.spare_used = 136 - left, guard.spare_used
    api._share_left = lambda: left - len([r for r in asked if getattr(r, "done", False)])
    api.day_total = lambda: 136
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)
    check = MarketCheck(api, app.state.settings, app.state.session_factory)
    check.guard = guard
    deals = []
    for i in range(6):
        win(app, f"b{i}", title=f"LEGO Icons Set Number {10300 + i}", channel_name=JAD, sold=counted)
        with app.state.session_factory() as db:
            deals.append(db.get(Deal, f"b{i}"))
            _ = deals[-1].comps

    async def all_at_once():
        await asyncio.gather(*(check.look(d) for d in deals))

    asyncio.run(all_at_once())
    assert len(asked) == requests and guard.today(JAD) == requests and api._in_flight == 0


def test_the_last_look_counts_only_the_searches_it_makes(app, guard, comps, monkeypatch):
    from app.services.market_check import MarketCheck

    class Api(Comps):
        paused = False

        async def fetch(self, url, params):
            return {"items": []}

    api = Api()
    check = MarketCheck(api, app.state.settings, app.state.session_factory)
    check.guard = guard
    win(app, sold=None, channel_name="Claude LEGO hunt")
    with app.state.session_factory() as db:
        deal = db.get(Deal, "w1")
        _ = deal.comps
    monkeypatch.setattr(ebay_uk, "is_cached", lambda query: True)
    asyncio.run(check.look(deal))
    assert guard.today("Claude LEGO hunt") == 2 and guard.used_by("discord-*") == 0  # its sales were in memory already
    api.paused = True
    asyncio.run(check.look(deal))
    assert guard.today("Claude LEGO hunt") == 2


# ------------------------------------------------------------------------------------------------ and by the second review
OLD = "2024-01-01T09:00:00Z"


class Lists(Shop):
    """A shop whose lists and pages can each be set: {("collection", page): products, or a status code}."""

    def __init__(self, app, guard, history, name="Titan Cards", **kw):
        super().__init__(app, guard, history, name=name, **kw)
        self.lists, self.on_read = {}, None

        def respond(request):
            where = (request.url.path.split("/")[2], int(request.url.params.get("page", 1)))
            self.calls.append(where)
            if self.on_read:
                self.on_read(where)
            answer = self.lists.get(where, [])
            return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(200, json={"products": answer})

        self.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))

    def look(self, **lists):
        return [(c.rsplit("-", 1)[-1], t) for c, t, _ in self.read()]


SEALED, ONE_PIECE = "pokemon-sealed-products", "one-piece-card-game"


def many(first, last):
    return [sealed(f"Pokemon Filler Number {i} Card Sleeves", 5) for i in range(first, last)]


def test_a_box_with_its_pack_count_in_the_title_is_priced(app, monkeypatch):
    from app.schemas import SoldCompItem
    from app.services.normalizer import normalize_ingest_payload
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    asked = []

    async def sales(query, **kw):
        asked.append(query)
        return [SoldCompItem(price_gbp=250 + i, title="Pokemon Mega Evolution Phantasmal Flames Booster Box", sold_date="2026-12-20",
                             url=f"https://www.ebay.co.uk/itm/{i}") for i in range(6)], True

    monkeypatch.setattr("app.services.fast_price.fetch_ebay_uk_sold_comps_checked", sales)
    app.state.settings.fast_price_enabled = True
    payload = shop_payload("The Card Vault", "new", title="Pokemon TCG - Mega Evolution - Phantasmal Flames - Booster Box (36x Packs)",
                           url="https://www.thecardvault.co.uk/products/pf", price=154.25)
    with app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
    found = asyncio.run(app.state.worker_pool.fast_price.price(normalize_ingest_payload(payload)[0], runtime))
    assert found is not None and len(asked) == 1 and "36" not in asked[0] and found.research.avg_sold_price_gbp > 240


def test_back_in_stock_at_a_lower_price_the_same_day_is_not_a_repeat(app, monkeypatch):
    from app.routers.ingest import handle_payload

    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    seen = lambda kind, price: asyncio.run(handle_payload(app, shop_payload(  # noqa: E731
        "Titan Cards", kind, title=ETB, url="https://titancards.co.uk/products/etb", price=price)))["status"]
    assert [seen("new", 140), seen("restock", 90), seen("restock", 90)] == ["queued", "queued", "ignored"]


def test_a_shops_listing_is_never_taken_for_a_raffle(app, monkeypatch):
    from app.routers.ingest import handle_payload

    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    record = shop_payload("Crash Records", "new", title="Nadia Reid - Enter Now Brightness: Limited Vinyl LP DINKED EDITION 316 *SIGNED*",
                          url="https://www.crashrecords.co.uk/products/nadia", price=30)
    result = asyncio.run(handle_payload(app, record))
    assert result["status"] == "queued" and result.get("reason") != "raffle"


def test_stopping_in_the_middle_of_a_shop_loses_nothing(app, guard, history):
    shop = Lists(app, guard, history)
    shop.look()
    shop.lists[SEALED, 1] = [sealed(ETB)]

    async def stop_halfway():
        reading = asyncio.Event()
        real = shop.watch._pause

        async def pause():
            if any(c == SEALED for c, _ in shop.calls[2:]):  # the first list has been read, the second is next
                reading.set()
                await asyncio.sleep(30)
            await real()

        shop.watch._pause = pause
        shop.watch._task = asyncio.create_task(shop.watch.poll())
        await asyncio.wait_for(reading.wait(), 5)
        await shop.watch.stop()

    asyncio.run(stop_halfway())
    after = Lists(app, guard, history)
    after.lists = shop.lists
    assert after.look() == [("new", ETB)]


def test_a_listing_still_being_searched_at_a_restart_is_sent_again(app, guard, history):
    forgotten = []
    shop = Lists(app, guard, history)
    shop.look()
    shop.lists[SEALED, 1] = [sealed(ETB), sealed("Pokemon Phantasmal Flames Booster Box")]
    assert len(shop.look()) == 2
    shop.watch.finished(["https://titancards.co.uk/products/pokemon-phantasmal-flames-booster-box"])  # this one had its answer
    shop.watch._save(shop.watch._snapshot())
    after = Lists(app, guard, history)
    after.lists, after.watch.forget = shop.lists, lambda payload: forgotten.append(payload.embeds[0].title)
    assert after.look() == [("new", ETB)] and forgotten == [ETB]


def test_a_listing_handed_back_is_let_through_the_repeat_check(app, monkeypatch):
    from app.routers.ingest import forget_shop_post, handle_payload

    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    for kind in ("new", "price-drop"):
        listing = shop_payload("Titan Cards", kind, title=ETB, url="https://titancards.co.uk/products/etb", price=50, was=80)
        assert [asyncio.run(handle_payload(app, listing))["status"] for _ in range(2)] == ["queued", "ignored"]
        forget_shop_post(app.state.session_factory, listing)
        assert asyncio.run(handle_payload(app, listing))["status"] == "queued"


def test_a_product_slipping_between_two_pages_is_not_back_in_stock(app, guard, history):
    shop, box = Lists(app, guard, history), sealed(ETB, published=OLD)
    first, second = many(0, 250), many(250, 300)
    shop.lists = {(SEALED, 1): first, (SEALED, 2): [box, *second]}
    shop.look()
    shop.lists = {(SEALED, 1): first, (SEALED, 2): second}  # it moved to page 1 after that was read
    assert shop.look() == []
    shop.lists = {(SEALED, 1): [*first[1:], box], (SEALED, 2): second}
    assert shop.look() == []
    shop.lists = {(SEALED, 1): first, (SEALED, 2): second}
    assert shop.look() == shop.look() == []  # two reads without it: gone
    shop.lists = {(SEALED, 1): first, (SEALED, 2): [box, *second]}
    assert shop.look() == [("restock", ETB)]


def test_one_list_that_is_gone_does_not_stop_the_others(app, guard, history):
    shop, box = Lists(app, guard, history), sealed(ETB, published=OLD)
    shop.lists = {(SEALED, 1): 404, (ONE_PIECE, 1): [box]}
    shop.look()
    shop.lists[ONE_PIECE, 1] = [box, sealed("One Piece OP-15 Booster Box")]
    assert shop.look() == [("new", "One Piece OP-15 Booster Box")]
    shop.lists[ONE_PIECE, 1] = []
    assert shop.look() == []
    shop.lists[ONE_PIECE, 1] = [box]
    assert shop.look() == [("restock", ETB)]  # noticed although the other list still cannot be read


def test_a_return_seen_while_a_later_page_fails_is_reported_when_it_works_again(app, guard, history):
    shop, box = Lists(app, guard, history), sealed(ETB, published=OLD)
    good = many(0, 250)
    shop.lists = {(SEALED, 1): good, (SEALED, 2): many(250, 260)}
    shop.look()
    shop.lists = {(SEALED, 1): [box, *good[1:]], (SEALED, 2): 502}
    assert shop.look() == []
    shop.lists[SEALED, 2] = many(250, 260)
    assert shop.look() == [("restock", ETB)]


def test_an_empty_list_read_every_hour_counts_as_read(app, guard, history, monkeypatch):
    shop, clock = Lists(app, guard, history, name="Crash Records"), SimpleNamespace(now=NOW.timestamp())
    monkeypatch.setattr("app.services.shop_watch.time.time", lambda: clock.now)
    for _ in range(3):
        assert shop.look() == []
        clock.now += 40 * 3600
    shop.lists["dinked-exclusive-editions", 1] = [sealed("Fontaines D.C. Romance Signed Dinked Vinyl LP", 32)]
    assert shop.look() == [("new", "Fontaines D.C. Romance Signed Dinked Vinyl LP")]


def test_a_waiting_listing_further_down_a_long_list_keeps_its_place(app, guard, history):
    shop = Lists(app, guard, history, name="Collectors Edge")
    page = many(0, 250)
    shop.lists["sealed", 1] = page
    shop.look()
    for _ in range(5):
        guard.spend(shop_channel("Collectors Edge", "new"))
    shop.lists["sealed", 1] = [sealed(ETB), *page[1:]]
    assert shop.look() == [] and len(shop.watch.waiting) == 1
    shop.lists["sealed", 1] = page  # on the second page now, which is not read
    assert shop.look() == [] and len(shop.watch.waiting) == 1
    guard.clock.now += 3601
    assert shop.look() == [("new", ETB)]


def test_a_fault_in_one_shop_leaves_the_others_their_turn(app, guard, history, monkeypatch):
    shop = Lists(app, guard, history)
    app.state.settings.shop_watch_totalcards = True  # read before Titan Cards
    real = shop.watch._take_in

    async def faulty(which, *a):
        if which.name == "Total Cards":
            raise RuntimeError("database is locked")
        await real(which, *a)

    monkeypatch.setattr(shop.watch, "_take_in", faulty)
    shop.lists[SEALED, 1] = [sealed(ETB)]
    shop.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"products": [sealed(ETB)]})))
    shop.look()
    assert shop.watch.stats["Titan Cards: read"] == 1 and shop.watch.stats["Total Cards: failed"] == 1


@pytest.mark.parametrize("title,reason", [
    ("Pokemon TCG: Lost Origin - Elite Trainer Box (Minor corner damage)", "used or damaged"),
    ("Pokemon SWSH05 Battle Styles Booster Box (36 Booster Packs)", ""), ("Pokemon TCG Crown Zenith SWSH12.5 Elite Trainer Box ft. Lucario", ""),
    ("Pokemon Lucario V SWSH214 Promo", "single or graded card")])
def test_titles_the_second_review_tripped_over(title, reason):
    assert why_skip({"title": title, "price": 60, "url": "https://s.example/p", "type": ""}, TCG) == reason


def test_a_curly_apostrophe_is_an_apostrophe():
    from app.services.shop_watch import parse_shopify_products

    trove, = parse_shopify_products({"products": [sealed("Disney - Lorcana TCG - Winterspell - Illumineer\u2019s Trove", 55)]}, "https://s.example")
    assert why_skip(trove, TCG) == "" and trove["title"].endswith("Illumineer's Trove")


@pytest.mark.parametrize("a,b", [
    ("Match Attax 25/26 - Full Box", "Match Attax 25/26 - Starter Pack"),
    ("Nike Premier League Flight Football 25/26", "Nike Premier League Academy Football 25/26"),
    ("Pokemon Sun & Moon - Base Set Booster Box", "Pokemon Mega Evolution Base Set Booster Box"),
    ("Pokemon Scarlet & Violet Base Set Booster Box", "Pokemon Sword & Shield - Base Set - Booster Box"),
    ("PNY GeForce RTX 5080 16GB Graphics Card", "ASUS ROG Astral GeForce RTX 5080 16GB OC Graphics Card"),
    ("Ravensburger Paris Skyline 1000-Piece Jigsaw Puzzle", "Ravensburger Disney Villains 1000-Piece Jigsaw Puzzle"),
    ("Pink Floyd The Wall 180gm Vinyl LP", "Blur Parklife 180gm Vinyl LP"),
    ("Magic The Gathering: The Hobbit - Gift Bundle", "Magic The Gathering: The Hobbit - Bundle"),
    ("Anker Bike Light 1000-Lumen Front", "Lezyne Macro Drive 1000-Lumen Headlight")])
def test_what_many_products_share_does_not_make_them_one(a, b):
    from app.services.product_key import comparable, product_key

    keys = product_key(a), product_key(b)
    assert keys[0] != keys[1] or not keys[0] or not comparable(a, b)


def test_a_jigsaws_piece_count_does_not_match_it_to_another_jigsaw():
    from app.schemas import SoldCompItem
    from app.services.model_check import model_numbers
    from app.services.same_item import is_same_item

    other = SoldCompItem(price_gbp=40, title="Ravensburger Disney Villains 1000-Piece Jigsaw Puzzle New", sold_date="2026-12-20", url="")
    assert not is_same_item("Ravensburger Paris Skyline 1000-Piece Jigsaw Puzzle", other)
    assert model_numbers("Sony WH-1000XM5, XP9407/37, LU250UKT") == ["xp9407", "wh-1000xm5", "lu250ukt"]


def test_a_page_with_a_small_and_a_big_version_is_compared_with_nothing(app, guard, history):
    def page(small: bool):
        product = sealed("Pokemon Shrouded Fable Booster Bundle", 24.45, published=OLD)
        product["variants"] = [{"title": "Bundle", "price": "24.45", "available": small, "compare_at_price": None},
                               {"title": "Display of 10", "price": "229.50", "available": True, "compare_at_price": None}]
        return product

    shop = Lists(app, guard, history)
    shop.lists[SEALED, 1] = [page(small=False)]
    shop.look()
    with app.state.session_factory() as db:
        for point in db.execute(select(PricePoint)).scalars():
            point.seen_at -= timedelta(days=2)
            assert point.product_key == ""  # nor is another shop's bundle compared with this page
        db.commit()
    shop.lists[SEALED, 1] = [page(small=True)]
    (channel, _, note), = shop.read()
    assert channel == "shop-titan-cards-restock" and "%" not in note and history.recent_drops() == []
    url = "https://titancards.co.uk/products/pokemon-shrouded-fable-booster-bundle"
    assert history.observe(url, "Pokemon Shrouded Fable Booster Bundle", "Titan Cards", 24.45, shop_post=True) is None


def test_an_entry_you_removed_stays_removed(app, auto, client):
    from app.services.auto_watch import MAX_AUTO_PER_USER

    deal = win(app)
    auto.consider(deal)
    login(client)
    row, = entries(app)
    client.post(f"/watchlist/{row.id}/delete")
    client.post("/watchlist", data={"term": "lego icons"})
    auto.consider(deal)
    with app.state.session_factory() as db:
        mine = next(w for w in db.execute(select(WatchItem)).scalars() if not w.source)
        db.delete(mine)
        db.commit()
    assert auto.consider(deal) == 0
    with app.state.session_factory() as db:
        for i in range(MAX_AUTO_PER_USER):
            db.add(WatchItem(user_id=row.user_id, kind="sku", term=f"n{i}", source="auto", product_key=f"model:n{i}",
                             last_win_at=datetime.now(timezone.utc)))
        db.commit()
    auto.consider(win(app, "w2", title="LEGO Icons Eiffel Tower 10307", url="https://shop.example/eiffel"))
    assert auto.consider(deal) == 0


@pytest.mark.parametrize("term,switch_off,kept", [
    ("lego icons", True, True), ("https://shop.example/riv", False, True), ("10316", True, False), ("10316", False, False)])
def test_what_counts_as_watching_a_product_yourself(app, auto, client, term, switch_off, kept):
    deal = win(app, url="https://shop.example/riv")
    auto.consider(deal)
    login(client)
    client.post("/watchlist", data={"term": term})
    if switch_off:
        with app.state.session_factory() as db:
            next(w for w in db.execute(select(WatchItem)).scalars() if not w.source).active = False
            db.commit()
    auto.consider(deal)
    assert any(w.source for w in entries(app)) == kept


def test_an_hour_without_ebay_does_not_use_up_the_weekly_check(app, auto, guard):
    sets = [f"LEGO Icons Set {10300 + i}" for i in range(6)]
    job, pool = sweep(app, auto, guard, [target(t) for t in sets], {str(10300 + i): (120.0, 12) for i in range(6)})
    clock, real, down = SimpleNamespace(now=NOW), pool.process_lead, [True]
    job._now = lambda: clock.now

    async def process(lead):
        found = await real(lead)
        lead.lookup_failed = down[0]
        return None if down[0] else found

    pool.process_lead = process
    for _ in range(5):
        assert asyncio.run(job.tick()) == 0
        clock.now += timedelta(hours=1)
        guard.clock.now += 3601
    assert job.state["checked"] == [] and job.state["tried"] == {}
    down[0] = False
    clock.now += timedelta(hours=3)
    assert asyncio.run(job.tick()) >= 5


@pytest.mark.parametrize("post_text", [
    "LEGO Icons Rivendell 10316 £100 discount at checkout https://www.argos.co.uk/product/1",
    "LEGO Icons Rivendell 10316 reduced by £100 https://www.argos.co.uk/product/1",
    "LEGO Icons Rivendell 10316 is £100 cheaper today https://www.argos.co.uk/product/1",
    "LEGO Icons Rivendell 10316 for £2.50 a month https://www.argos.co.uk/product/1",
    "LEGO Icons Rivendell 10316 £4/month https://www.argos.co.uk/product/1",
    "Title: LEGO Icons Rivendell 10316\nURL: https://www.argos.co.uk/product/1\nBack in stock\nTitle: LEGO Flowers 10311\nPrice: £40.00"])
def test_an_amount_that_is_not_the_price_is_never_a_promised_profit(app, auto, post_text):
    auto.consider(win(app))
    assert app.state.watchlist.check(post_text, ["https://www.argos.co.uk/product/1"], "deals") == []


def test_a_typed_price_is_still_read():
    from app.services.fast_price import read_plain_post

    said = lambda t: read_plain_post(f"LEGO Icons Rivendell 10316 {t} https://www.argos.co.uk/product/1", ["https://www.argos.co.uk/product/1"])  # noqa: E731
    assert said("now £120").price == said("£120 at Argos").price == said("£120, save £80").price == 120


@pytest.mark.parametrize("name,host", [("Sports Direct", "sportsdirect.com"), ("Marks & Spencer", "marksandspencer.com"),
                                       ("Currys PC World", "currys.co.uk"), ("B&M", "bmstores.co.uk"), ("Smyths Toys", "smythstoys.com")])
def test_a_shop_under_two_names_is_one_shop(name, host):
    from app.services.price_history import shop_id

    assert shop_id(name) == shop_id(host)


def test_an_alert_that_did_not_arrive_does_not_silence_the_deal(app, auto):
    auto.consider(win(app))
    watch = app.state.watchlist

    async def fails(hit):
        raise httpx.ConnectError("no network")

    for notify, held in ((fails, False), (lambda hit: asyncio.sleep(0, False), False), (lambda hit: asyncio.sleep(0, True), True)):
        watch.notify, watch._recent = notify, {}
        with app.state.session_factory() as db:
            for w in db.execute(select(WatchItem)).scalars():
                w.last_hit_url = ""
            db.commit()
        watch.invalidate()
        hit, = watch.check(post("LEGO Icons Rivendell 10316", 90), ["https://new.example/r"], "deals")
        asyncio.run(watch.send(hit))
        assert watch.already_told(hit.user_id, "LEGO Icons Rivendell 10316", "https://new.example/r", 90) == held


def test_an_update_does_not_send_the_same_alerts_again(app, auto, tmp_path):
    from app.services.watchlist import Watchlist

    auto.consider(win(app))
    start = lambda: Watchlist(app.state.session_factory, path=tmp_path / "alerts.json")  # noqa: E731
    check = lambda watch, page: len(watch.check(  # noqa: E731
        post("LEGO Icons Rivendell 10316", 90).replace("https://new.example/r", page), [page], "deals"))
    watch = start()
    assert [check(watch, p) for p in ("https://a.example/1", "https://b.example/2")] == [1, 1]
    after = start()
    assert [check(after, p) for p in ("https://a.example/1", "https://b.example/2", "https://c.example/3")] == [0, 0, 1]
    (tmp_path / "alerts.json").write_text("not json", encoding="utf-8")
    assert start()._recent == {}


def test_a_kept_entry_does_not_change_what_your_other_entries_see(app, auto, client):
    """An entry the app made and you kept is matched on the product's own title: the next one still sees the whole post."""
    auto.consider(win(app))
    login(client)
    row, = entries(app)
    client.post(f"/watchlist/{row.id}/keep")
    client.post("/watchlist", data={"term": "rivendell"})
    hits = app.state.watchlist.check(post("LEGO Icons Rivendell 10316", 90) + "\nWas: £430", ["https://new.example/r"], "deals")
    assert len(hits) == 2 and hits[0].title == hits[1].title and hits[0].price_gbp == hits[1].price_gbp == 90


# ------------------------------------------------------------------------------- "too many requests": the shops' live answer
def test_a_shop_that_says_slow_down_is_asked_less_and_less(app, guard, history, monkeypatch):
    shop, clock = Lists(app, guard, history), SimpleNamespace(now=NOW.timestamp())
    monkeypatch.setattr("app.services.shop_watch.time.time", lambda: clock.now)
    shop.lists[SEALED, 1] = 429
    waits = []
    for _ in range(7):
        before = len(shop.calls)
        shop.look()
        assert len(shop.calls) == before + 1  # one request, then nothing more this round
        waits.append(round((shop.watch.refused_until["Titan Cards"] - clock.now) / 3600, 1))
        clock.now = shop.watch.refused_until["Titan Cards"] - 1
        shop.look()
        assert len(shop.calls) == before + 1
        clock.now += 1
    assert waits == [0.9, 1.8, 3.7, 7.3, 14.7, 24.0, 24.0]
    shop.lists[SEALED, 1] = [sealed(ETB)]
    shop.look()
    assert shop.watch.slow_downs == {} and shop.watch.paused() == {}


def test_a_timeout_or_a_server_error_does_not_end_the_growing_pause(app, guard, history, monkeypatch):
    shop, clock = Lists(app, guard, history), SimpleNamespace(now=NOW.timestamp())
    monkeypatch.setattr("app.services.shop_watch.time.time", lambda: clock.now)

    def answer(reply):
        def respond(request):
            if isinstance(reply, Exception):
                raise reply
            return httpx.Response(reply, text="<h1>Too many requests</h1><style>a{}</style> from 203.0.113.9, try later")
        shop.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        shop.look()
        wait = shop.watch.refused_until.get("Titan Cards", 0) - clock.now
        clock.now += max(wait, 0) + 1
        return round(max(wait, 0) / 3600, 1)

    assert [answer(r) for r in (429, 429, httpx.ConnectTimeout("slow"), 429, 500, 429)] == [0.9, 1.8, 0, 3.7, 0, 7.3]
    assert shop.watch.status()["last_429"] == {
        "shop": "Titan Cards", "list": "one category", "said": "Too many requests from (address), try later"}


def test_a_shop_gets_the_wait_it_asks_for(app, guard, history):
    shop = Lists(app, guard, history)
    shop.watch.http_client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(429, headers={"Retry-After": "200000"})))
    shop.look()
    assert shop.watch.refused_until["Titan Cards"] - datetime.now(timezone.utc).timestamp() > 199_000
    assert list(shop.watch.paused()) == ["shop_watch_titancards"] and "Titan Cards" in shop.watch.status()["left_alone_until"]
    after = Lists(app, guard, history)
    assert after.watch.slow_downs == {"Titan Cards": 1} and after.look() == [] and after.calls == []  # an update does not reset it


def test_the_reads_are_spread_over_the_hour(app, guard):
    for s in SHOPS:
        setattr(app.state.settings, s.setting, True)
    watch = ShopWatch(app.state.settings, None, guard=guard)
    reads = sum(pages for s in watch.shopify for _, pages in s.lists) + 2
    assert 45 <= watch._spread() <= 90 and watch._spread() * reads < 3600
    for s in SHOPS[1:]:
        setattr(app.state.settings, s.setting, False)
    assert watch._spread() == 90  # one shop does not take the whole hour


def test_a_find_is_sent_on_when_its_shop_has_been_read_not_after_the_round(app, guard, history):
    shop = Lists(app, guard, history)
    shop.look()
    app.state.settings.shop_watch_jadlam = True
    shop.lists[SEALED, 1] = [sealed(ETB)]
    at = []
    shop.on_read = lambda where: at.append(len(shop.sent))
    for s in shop.watch.shopify:
        s.read_at = datetime.now(timezone.utc).timestamp() - (20 if s.name == "Titan Cards" else 10)  # longest ago goes first
    shop.look()
    assert at[-1] == 1  # already on its way while the next shop is read


def test_an_answer_still_awaited_is_not_forgotten_when_more_is_sent(app, guard, history):
    shop = Lists(app, guard, history)
    shop.look()
    shop.lists[SEALED, 1] = [sealed(ETB)]
    shop.look()
    shop.lists[SEALED, 1] = [sealed(ETB), sealed("Pokemon Phantasmal Flames Booster Box")]
    shop.answered = False
    shop.look()
    assert len(shop.watch.out) == 2
    assert shop.watch.put_back(["https://titancards.co.uk/products/" + sealed(ETB)["handle"]]) and len(shop.watch.waiting) == 1


def test_searches_still_under_way_count_against_the_hour(app, guard, history):
    """Finds are sent on after every shop, faster than the searches are counted: together they must still keep to the limit."""
    shop = Shop(app, guard, history)
    shop.answered = False
    sets = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100) for i in range(12)]
    shop.read(*sets)
    sale = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=60) for i in range(12)]
    assert len(shop.read(*sale)) == 5 and shop.read(*sale) == []
    done = [url for url, _ in shop.watch.out.values()][:2]
    shop.watch.finished(done)  # two were answered from what was known: they used no search
    assert len(shop.read(*sale)) == 2


def test_the_shops_leave_room_for_the_weekly_check(app, auto, guard, history):
    shop = Shop(app, guard, history)
    sets = [lego(10300 + i, f"Set Number {chr(65 + i)}", price=100) for i in range(8)]
    shop.read(*sets)
    shop.watch.weekly_wants = lambda: 3
    guard.settings.shop_search_cap_all = 6
    assert len(shop.read(*[lego(10300 + i, f"Set Number {chr(65 + i)}", price=60) for i in range(8)])) == 3
    job, _ = sweep(app, auto, guard, [target("LEGO Icons Set 10316"), target("LEGO Icons Set 10307")], {})
    assert job.wants() == 0
    guard.settings.shop_search_cap_all = 3
    asyncio.run(job.tick())
    assert job.wants() == 2  # no search to be had: the shops leave some next time


def test_settings_says_when_a_shop_is_paused(app, client, guard, history):
    login(client)
    watch = app.state.shop_watch
    watch.refused_until["Jadlam"] = datetime(2099, 1, 5, 14, 30, tzinfo=timezone.utc).timestamp()
    page = client.get("/settings").text
    assert "paused by the shop" in page and "Mon 14:30" in page and page.count("paused by the shop") == 1


def test_a_find_with_a_basket_link_gets_its_search_too(app, guard, history):
    """Found in review: the queue read the shop's name from the last field of the post. Since that is the basket link, as with every
    real Shopify product, the find was thrown away."""
    def real(product):
        return {**product, "variants": [{**v, "id": 51449454788706} for v in product["variants"]]}

    shop = Shop(app, guard, history)
    shop.read(real(lego(price=100)))
    sent, = shop.read(real(lego(price=65)))
    assert sent[0] == "shop-jadlam-price-drop" and shop.watch.waiting == {} and guard.today(sent[0]) == 0
    (_, item), = shop.watch.out.values()
    assert [f.name for f in item.payload.embeds[0].fields][-1] == "Cart"
