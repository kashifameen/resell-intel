"""26 Dec 2026: "I'm receiving push notifications for vinyl and other new-lane drops, but I can't actually see or browse them in the web app."
The Vinyl & Drops page, and that whatever sends a message about a drop has put it there first and opens it there."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import AppSettings, Drop, DropItem, Raffle, User
from app.services import drop_board, drop_items, notifier
from app.services.vinyl_drops import VinylDrops
from app.services.watchlist import WatchHit
from conftest import login
from test_hobby_boxes import launch  # noqa: F401
from test_limited_preorders import FOR_SALE, post

HOME = "https://deals.kashjelly.vip"
NOW = datetime.now(timezone.utc)
SOON, FAR = (NOW + timedelta(days=20)).date().isoformat(), (NOW + timedelta(days=80)).date().isoformat()


def me(app):
    with app.state.session_factory() as db:
        return db.execute(select(User.id).order_by(User.id)).scalars().first()


def item(n, title, **more):
    return {**dict(source="label", lane="vinyl", title=title, artist=title.split(" - ")[0], shop="Bad World", url=f"https://bad-world.co.uk/products/{n}", price_gbp=45.0, edition="unstated"), **more}


ITEMS = [
    item("slug", "Bicep - Slug", shop="Blood Records", url="https://blood-records.co.uk/products/slug", price_gbp=29.99, edition="capped", run_size=500, numbered=True, out_on=SOON, pre_order=True,
         cart_url="https://blood-records.co.uk/cart/1:1", image="https://cdn.example/slug.png"),
    item("flo", "FLO - Therapy At The Club", edition="vault", pre_order=True, out_on=FAR, closes_at=NOW + timedelta(days=4)),
    item("suede", "Suede - Night Thoughts", shop="Crash Records", edition="capped", run_size=1000, out_on=FAR, pre_order=True),
    item("inxs", "INXS - All Juiced Up", shop="Recordstore"),
    item("metroid", "Metroid Prime 4 Collector's Edition", source="limited", lane="game", shop="Nintendo", url="https://store.nintendo.co.uk/en/metroid", price_gbp=89.99, note="No sales yet, value unknown"),
    item("ashes", "Ashes of the Imperium Limited Edition", source="limited", lane="warhammer", shop="Warhammer", url="https://www.warhammer.com/ashes", price_gbp=60.0),
    item("topps", "2026 Topps Chrome Hobby Box", source="unsold", lane="cards", shop="Topps", url="https://uk.topps.com/topps", price_gbp=315.0),
]


@pytest.fixture()
def filled(app):
    numbers = drop_items.put(app.state.session_factory, ITEMS)
    with app.state.session_factory() as db:
        opens = (NOW + timedelta(days=3)).strftime("%Y-%m-%dT18:00")
        db.add_all([
            Drop(key="srg", lane="game", title="Paper Harbour", edition="Switch", shop="Super Rare Games", url="https://superraregames.com/products/x", price_gbp=37.2, opens_at_uk=opens, run_size=4000,
                 per_customer=2, time_stated=True, source="superrare"),
            Drop(key="rlc", lane="diecast", title="RLC Exclusive Skyline", shop="Mattel Creations", url="https://uk.creations.mattel.com/products/y", price_gbp=30.0, opens_at_uk=opens, members_only=True, source="mattel"),
            Raffle(id="draw", title="2026 Topps Chrome Marvel Studios Hobby Box", retailer="Topps", entry_url="https://uk.topps.com/draw", retail_price_gbp=315.0, closes_at=NOW + timedelta(days=1), valuation_state="valued",
                   est_profit_gbp=60.0, recommendation="enter"),
            Raffle(id="radar", title="Pokemon 30th Anniversary Box", source="radar", release_date=SOON, preorder_state="open", valuation_state="valued", recommendation="enter", retail_price_gbp=120.0, est_profit_gbp=40.0,
                   entry_url="https://www.pokemoncenter.com/x"),
            Raffle(id="skip", title="A Dull Box", source="radar", release_date=SOON, recommendation="skip", valuation_state="valued")])
        db.commit()
    app.state.settings.drop_superrare_enabled = app.state.settings.drop_mattel_enabled = True
    return {url.rsplit("/", 1)[-1]: number for url, number in numbers.items()}


def cards(page):
    """The page's cards by id, each with its own words only."""
    parts = re.split(r'<article id="drop-([^"]+)"', page)
    return {parts[i]: re.sub(r"\s+", " ", parts[i + 1].split("</article>")[0]) for i in range(1, len(parts), 2)}


def words(card):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", "<article " + card))


def test_a_capped_record_shows_everything_that_was_asked_for(client, filled):
    card = cards(client.get("/drops?lane=vinyl").text)[f"i{filled['slug']}"]
    text = words(card)
    assert "Blood Records" in text and "£29.99" in text and "Bicep - Slug" in text and "Numbered / Capped" in text and "/500" in text and "Dispatch around" in text
    assert 'href="https://blood-records.co.uk/cart/1:1"' in card and 'href="https://blood-records.co.uk/products/slug"' in card
    assert "data-long-wait" not in card and "data-silent" not in card


def test_an_open_vault_is_marked_silent_with_its_close_and_its_long_wait(client, filled):
    card = cards(client.get("/drops?lane=vinyl").text)[f"i{filled['flo']}"]
    text = words(card)
    assert "Open Timed Vault" in text and "Open Vault — Silent" in text and "2+ month wait" in text and "Vault closes" in text and "Dispatch around" in text and "data-run" not in card
    assert 'href="https://bad-world.co.uk/products/flo"' in card


def test_a_capped_one_with_a_long_wait_is_flagged_too(client, filled):
    found = cards(client.get("/drops?lane=vinyl").text)
    assert "data-long-wait" in found[f"i{filled['suede']}"] and "/1,000" in found[f"i{filled['suede']}"]
    assert "Run not stated" in found[f"i{filled['inxs']}"] and "Silent: no copy limit stated" in found[f"i{filled['inxs']}"]


@pytest.mark.parametrize("address,has,has_not", [
    ("", {"slug", "flo", "suede", "inxs", "metroid", "ashes", "topps", "d1", "d2", "rdraw", "rradar"}, {"rskip"}),
    ("?lane=vinyl", {"slug", "flo", "suede", "inxs"}, {"metroid", "ashes", "topps", "d1", "rdraw", "rradar"}),
    ("?lane=books", {"ashes"}, {"slug", "metroid", "d1", "rradar"}),
    ("?lane=games", {"metroid", "topps", "d1", "d2", "rdraw"}, {"slug", "ashes", "rradar"}),
    ("?lane=radar", {"d1", "d2", "rradar"}, {"slug", "metroid", "rdraw", "rskip"}),
    ("?lane=vinyl&kind=capped", {"slug", "suede"}, {"flo", "inxs"}), ("?lane=vinyl&kind=vault", {"flo"}, {"slug", "suede", "inxs"}),
    ("?lane=nonsense&kind=x&page=-3", {"slug", "ashes"}, {"rskip"})])
def test_each_pill_holds_its_own(client, filled, address, has, has_not):
    reply = client.get(f"/drops{address}")
    found = set(cards(reply.text))
    name = lambda k: f"i{filled[k]}" if k in filled else k  # noqa: E731
    assert reply.status_code == 200 and {name(k) for k in has} <= found and not {name(k) for k in has_not} & found


def test_the_pills_are_in_the_page_and_the_page_in_the_menus(client, filled):
    page = client.get("/drops").text
    assert re.findall(r'data-pill-link="(\w+)"', page) == ["vinyl", "books", "games", "radar"]
    assert all(name in page for name in ("Warhammer &amp; Books", "Games &amp; Collectibles", "Upcoming Radar"))
    for path in ("/", "/raffles"):
        page = client.get(path).text
        bar = page[page.index('id="tabBar"'):page.index('id="moreSheet"')]
        assert 'href="/drops"' in bar and 'href="/drops"' in page[page.index('aria-label="Pages"'):page.index("</nav>")] and 'href="/drops"' in page[page.index('id="moreSheet"'):]


def test_the_radar_is_in_the_order_of_its_dates(app, client, filled):
    page = client.get("/drops?lane=radar").text
    assert list(cards(page))[-1] == "rradar" and "Est. profit £40" in page and "Pre-orders open now" in page and "members only" in page and "4,000" in page


def test_an_empty_page_and_a_guest(app, anon_client, client, filled):
    anon_client.cookies.clear()
    page = anon_client.get("/drops").text
    assert "Bicep - Slug" in page and "data-silent" not in page and "data-add-artist" not in page and "data-edit-artists" not in page
    assert anon_client.post("/drops/a-list", data={"artist": "FLO"}, follow_redirects=False).headers["location"].startswith("/login")
    with app.state.session_factory() as db:
        for model in (DropItem, Drop, Raffle):
            db.query(model).delete()
        db.commit()
    assert "Nothing here yet" in client.get("/drops").text


def test_what_a_shop_wrote_cannot_become_part_of_the_page(app, client):
    drop_items.put(app.state.session_factory, [item("x", '<script>alert(1)</script> - "><img src=x>', url="https://bad-world.co.uk/products/x", cart_url="javascript:alert(1)", image="javascript:alert(2)", shop="<b>Shop</b>")])
    page = client.get("/drops").text
    assert "<script>alert" not in page and "javascript:" not in page and "<img src=x>" not in page and "<b>Shop" not in page


# ---- after it has gone ----
def test_one_that_sold_out_is_still_there_from_its_alert(app, client, filled):
    drop_items.gone(app.state.session_factory, ["https://blood-records.co.uk/products/slug"])
    name = f"i{filled['slug']}"
    page = client.get("/drops?lane=vinyl").text
    assert name in cards(page[page.index("data-gone-list"):]) and name not in cards(page[:page.index("data-gone-list")])
    page = client.get(f"/drops?show={name}").text
    assert page.count(f'id="drop-{name}"') == 1 and "data-shown" in cards(page)[name] and "Sold out" in cards(page)[name] and page.index("data-from-alert") < page.index(f'id="drop-{name}"')
    assert "Checkout" not in cards(page)[name]


@pytest.mark.parametrize("show", ["i999999", "x", "i", '"><script>x', "i1e9", "i" + "9" * 400, ",,,", "r../../etc"])
def test_an_address_that_leads_nowhere_says_so(client, filled, show):
    reply = client.get("/drops", params={"show": show})
    assert reply.status_code == 200 and "data-show-gone" in reply.text and "<script>x" not in reply.text


def test_a_closed_vault_is_no_longer_among_those_to_buy(app, client, filled):
    with app.state.session_factory() as db:
        db.get(DropItem, filled["flo"]).closes_at = NOW - timedelta(hours=1)
        db.commit()
    page = client.get("/drops?lane=vinyl").text
    assert "Vault closed" in cards(page[page.index("data-gone-list"):])[f"i{filled['flo']}"]


def test_old_things_leave_the_page_and_later_the_list(app, client, filled):
    sessions = app.state.session_factory
    with sessions() as db:
        row = db.get(DropItem, filled["slug"])
        row.in_stock, row.changed_at, row.seen_at = False, NOW - timedelta(days=20), NOW - timedelta(days=20)
        old = db.get(DropItem, filled["metroid"])
        old.seen_at = old.changed_at = NOW - timedelta(days=12)
        db.commit()
    page = client.get("/drops").text
    assert f"i{filled['slug']}" not in cards(page) and "may have gone" in cards(page[page.index("data-gone-list"):])[f"i{filled['metroid']}"]
    assert drop_items.tidy(sessions) == 0 and drop_items.tidy(sessions, NOW + timedelta(days=45)) == 1  # sixty days after it was last seen


def test_a_long_list_comes_in_pages(app, client):
    drop_items.put(app.state.session_factory, [item(f"r{n}", f"Artist {n} - Album") for n in range(drop_board.A_PAGE + 5)])
    first, second = client.get("/drops?lane=vinyl").text, client.get("/drops?lane=vinyl&page=2").text
    assert len(cards(first)) == drop_board.A_PAGE and "data-later" in first and len(cards(second)) == 5 and "data-later" not in second and not cards(first).keys() & cards(second).keys()


# ---- the A-List ----
def names(app):
    with app.state.session_factory() as db:
        return [r.vinyl_artists for r in db.execute(select(AppSettings).where(AppSettings.user_id == me(app))).scalars()] or [db.execute(select(AppSettings)).scalars().first().vinyl_artists]


def test_an_artist_goes_on_the_list_with_one_tap(app, client, filled):
    page = client.get("/drops?lane=vinyl").text
    assert "data-add-artist" in cards(page)[f"i{filled['flo']}"] and "data-add-artist" not in cards(page)[f"i{filled['slug']}"]
    reply = client.post("/drops/a-list", data={"artist": "FLO", "back": "vinyl"}, follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == "/drops?lane=vinyl&listed=FLO"
    page = client.get(reply.headers["location"]).text
    assert "FLO is on your A-List" in page and "data-a-list" in cards(page)[f"i{filled['flo']}"] and "data-silent" not in cards(page)[f"i{filled['flo']}"]
    client.post("/drops/a-list", data={"artist": "flo"})
    client.post("/drops/a-list", data={"artist": "  "})
    client.post("/drops/a-list", data={"artist": "Tyler, The Creator", "back": "https://evil.example"})
    assert names(app) == ["FLO\nTyler The Creator"]
    assert "data-just-listed" not in client.get("/drops?listed=Nobody").text


def test_the_list_is_kept_in_settings(app, client):
    page = client.get("/settings").text
    assert 'id="artists"' in page and 'action="/settings/artists"' in page
    reply = client.post("/settings/artists", data={"vinyl_artists": "Sleep Token\r\n\r\nTyler, The Creator\r\nsleep token\r\n<b>x</b>"}, follow_redirects=False)
    assert reply.headers["location"] == "/settings?artists=saved#artists" and names(app) == ["Sleep Token\nTyler, The Creator\n<b>x</b>"]
    page = client.get("/settings?artists=saved").text
    assert "Sleep Token\nTyler, The Creator\n&lt;b&gt;x" in page and "<b>x</b>" not in page


def test_the_other_settings_form_leaves_the_list_alone(app, client):
    client.post("/settings/artists", data={"vinyl_artists": "FLO"})
    client.post("/settings", data={"min_roi_pct": "15", "min_net_profit_gbp": "30", "platform_fee_pct": "12.8", "default_shipping_gbp": "5"})
    assert names(app) == ["FLO"]


# ---- every message about a drop has its place in the app first ----
@pytest.fixture()
def phone(app, monkeypatch):
    """Every message, with the page a tap opens as it was at that very moment."""
    got = []

    async def send(settings, sessions, *, click_url, title, links, **kw):
        assert click_url.startswith(f"{HOME}/"), f"{title} opens {click_url}"
        got.append({"title": title, "url": click_url.removeprefix(HOME), "links": links, "page": got_client.get(click_url.removeprefix(HOME))})
        return True

    from fastapi.testclient import TestClient

    got_client = TestClient(app)
    login(got_client)
    monkeypatch.setattr(notifier, "_send_user_alert", send)
    return got


def opened(message):
    """The cards at the top of the page, "From your alert"."""
    assert message["page"].status_code == 200 and "data-show-gone" not in message["page"].text
    return {k: v for k, v in cards(message["page"].text).items() if v.lstrip().startswith("data-drop-card") and "data-shown" in v}


def record(handle, title, **more):
    return {"id": handle, "title": title, "url": f"https://bad-world.co.uk/products/{handle}", "price": 45.0, "available": True, "cart": "", "image": "", "label": "Bad World", "record": True, "pressing": "",
            "artist": title.split(" - ")[0], **more}


def test_new_records(app, phone):
    drops = app.state.shop_watch.drops
    assert isinstance(drops, VinylDrops)
    told, silent = asyncio.run(drops("Bad World", "https://bad-world.co.uk", "shop-badworld-new", [record("a", "Bicep - Slug", copies=500, pressing="limited to 500 copies"), record("b", "FLO - Club", pre_order=True, out_on=FAR)]))
    one, = phone
    (card,) = opened(one).values()
    assert "Bicep - Slug" in card and "/500" in card and one["url"].endswith("#drop-i1") and dict(one["links"])["Buy"] == "https://bad-world.co.uk/products/a"
    assert told == {"https://bad-world.co.uk/products/a"} and silent == {"https://bad-world.co.uk/products/b"} and "FLO - Club" in one["page"].text  # listed, and nobody was told


def test_many_new_records_in_one_message(app, phone):
    asyncio.run(app.state.shop_watch.drops("Bad World", "https://bad-world.co.uk", "shop-badworld-new", [record(f"r{n}", f"Artist {n} - Album", copies=300) for n in range(9)]))
    one, = phone
    assert len(opened(one)) == 9 and "9 records at Bad World" in one["title"]


@pytest.mark.parametrize("payload,words", [
    (FOR_SALE[0], "Metroid Prime 4"), (post("The Horus Heresy: Ashes of the Imperium Limited Edition", "https://www.blacklibrary.com/x", "£60.00", "Pre-order"), "Ashes of the Imperium"),
    (post("Pop Mart Labubu Big into Energy Series Whole Set", "https://www.popmart.com/gb/products/1", "£132.00", "New series, launches today"), "Labubu"),
    (post("Sleep Token - Even in Arcadia (Numbered Limited Edition 2LP Vinyl)", "https://www.roughtrade.com/en-gb/product/x", "£39.99", "Pre-order"), "Sleep Token")], ids=["Nintendo", "Warhammer", "Pop Mart", "Rough Trade"])
def test_limited_editions_from_the_channels(app, phone, launch, payload, words):  # noqa: F811
    launch([], payload)
    one, = [m for m in phone if "LIMITED EDITION" in m["title"]]
    (card,) = opened(one).values()
    assert words in card and one["url"].startswith("/drops?show=i")


def test_a_record_without_a_number_from_a_channel_is_only_listed(app, phone, client, launch):  # noqa: F811
    launch([], post("FLO - Therapy At The Club (Limited Edition Vinyl)", "https://www.roughtrade.com/en-gb/product/y", "£39.99", "Pre-order. Ships in 12 weeks"))
    assert phone == [] and "FLO - Therapy At The Club" in client.get("/drops?lane=vinyl").text


def test_the_drop_calendar(app, phone, filled):
    calendar = app.state.drop_calendar
    with app.state.session_factory() as db:
        ids = sorted(db.execute(select(Drop.id)).scalars())
    assert asyncio.run(calendar.notify(me(app), "OPENS AT 18:00", "body", ids[:1])) and asyncio.run(calendar.notify(me(app), "2 DROPS", "body", ids))
    one, two = phone
    assert list(opened(one)) == ["d1"] and "Paper Harbour" in opened(one)["d1"] and ("Shop page", "https://superraregames.com/products/x") in one["links"]
    assert set(opened(two)) == {"d1", "d2"}


@pytest.mark.parametrize("kind", ["", "preorder", "closing"])
@pytest.mark.parametrize("which", ["draw", "radar"])
def test_draws_and_the_radar(app, phone, filled, which, kind):
    with app.state.session_factory() as db:
        raffle = db.get(Raffle, which)
    assert asyncio.run(app.state.raffle_scanner.notify(raffle, kind=kind))
    one, = {m["url"]: m for m in phone}.values()
    assert one["url"] == f"/raffles?show={which}#raffle-{which}" and f'id="raffle-{which}"' in one["page"].text and "data-shown" in one["page"].text


def test_every_kind_of_watchlist_message(app, phone):
    watchlist = app.state.worker_pool.watchlist
    for source in ("", "auto", "release", "retiring", "limited", "unsold", "drop"):
        hit = WatchHit(0, me(app), "Bicep", None, "Bicep - Slug", 30.0, None, "https://blood-records.co.uk/products/slug", "Blood Records", "x", source)
        assert asyncio.run(watchlist.notify(hit)), source
    assert len(phone) == 7 and all(m["page"].status_code == 200 and "Bicep" in m["page"].text for m in phone)  # without a place of its own: under Past alerts


def test_a_records_message_is_sent_once_to_a_user_whoever_finds_it(app, phone, launch):  # noqa: F811
    launch([], post("Sleep Token - Even in Arcadia (Numbered Limited Edition 2LP Vinyl)", "https://bad-world.co.uk/products/arcadia", "£39.99", "Pre-order"))
    n = len(phone)
    asyncio.run(app.state.shop_watch.drops("Bad World", "https://bad-world.co.uk", "c", [record("arcadia", "Sleep Token - Even in Arcadia", copies=500)]))
    assert n == 1 and len(phone) == 1


# ---- coming records ----
def test_a_coming_record_without_a_number_is_only_listed(app, client):
    wants = app.state.drop_calendar.wants
    record, capped, book = (Drop(id=n, lane=lane, title=title, edition=edition, run_size=run, opens_at_uk="2027-01-10", url="", shop="x", alerts=True)
                            for n, (lane, title, edition, run) in enumerate([("vinyl", "FLO - Club", "Red Vinyl", None), ("vinyl", "FLO - Club", "Red Vinyl", 750), ("book", "A Book", "", None)], 1))
    assert not wants(me(app), record) and wants(me(app), capped) and wants(me(app), book)
    client.post("/settings/artists", data={"vinyl_artists": "FLO"})
    assert wants(me(app), record)
