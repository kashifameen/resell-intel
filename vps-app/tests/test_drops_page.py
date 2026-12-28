"""26 Dec 2026: "I'm receiving push notifications for vinyl and other new-lane drops, but I can't actually see or browse them in the web app."
"Make it so it's not unique to vinyl but everything outside of the normal Lego cards etc is in a seperate category no need to granularly seperate it."
The Limited Drops page, and that whatever sends a message about a drop has put it there first and opens it there."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import AppSettings, Drop, DropItem, Raffle, SeenLead, SentAlert, User
from app.services import drop_board, drop_calendar, drop_items, notifier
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
            Raffle(id="mario", title="Nintendo Mario Kart World Console Bundle", source="radar", release_date=FAR, preorder_state="open", valuation_state="valued", recommendation="enter", retail_price_gbp=429.0,
                   est_profit_gbp=40.0, entry_url="https://store.nintendo.co.uk/en/mario"),
            Raffle(id="draw2", title="Taylor Swift Signed Vinyl", retailer="A Shop", entry_url="https://shop.example.co.uk/draw", closes_at=NOW + timedelta(days=1), valuation_state="valued", recommendation="enter"),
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
    card = cards(client.get("/drops").text)[f"i{filled['slug']}"]
    text = words(card)
    assert "Blood Records" in text and "£29.99" in text and "Bicep - Slug" in text and "Numbered / Capped" in text and "/500" in text and "Dispatch around" in text
    assert 'href="https://blood-records.co.uk/cart/1:1"' in card and 'href="https://blood-records.co.uk/products/slug"' in card
    assert "data-long-wait" not in card and "data-silent" not in card


def test_an_open_vault_is_marked_silent_with_its_close_and_its_long_wait(client, filled):
    card = cards(client.get("/drops").text)[f"i{filled['flo']}"]
    text = words(card)
    assert "Open Timed Vault" in text and "Open Vault — Silent" in text and "2+ month wait" in text and "Vault closes" in text and "Dispatch around" in text and "data-run" not in card
    assert 'href="https://bad-world.co.uk/products/flo"' in card


def test_a_capped_one_with_a_long_wait_is_flagged_too(client, filled):
    found = cards(client.get("/drops").text)
    assert "data-long-wait" in found[f"i{filled['suede']}"] and "/1,000" in found[f"i{filled['suede']}"]
    assert "Run not stated" in found[f"i{filled['inxs']}"] and "Silent: no copy limit stated" in found[f"i{filled['inxs']}"]


@pytest.mark.parametrize("address,has,has_not", [
    ("", {"slug", "flo", "suede", "inxs", "metroid", "ashes", "topps", "d1", "d2", "rmario", "rdraw2"}, {"rskip", "rdraw", "rradar"}),
    ("?kind=capped", {"slug", "suede", "d1"}, {"flo", "inxs", "metroid", "d2", "rmario"}), ("?kind=vault", {"flo"}, {"slug", "suede", "inxs", "metroid"}),
    ("?kind=coming", {"d1", "d2", "rmario"}, {"slug", "metroid", "rdraw2", "rradar", "rskip"}),
    ("?lane=vinyl", {"slug", "ashes", "metroid", "d1"}, {"rskip"}), ("?lane=nonsense&kind=x&page=-3", {"slug", "ashes"}, {"rskip"}), ("?page=0", {"slug"}, set())])
def test_one_list_holds_everything_but_lego_and_cards(client, filled, address, has, has_not):
    reply = client.get(f"/drops{address}")
    found = set(cards(reply.text))
    name = lambda k: f"i{filled[k]}" if k in filled else k  # noqa: E731
    assert reply.status_code == 200 and {name(k) for k in has} <= found and not {name(k) for k in has_not} & found


@pytest.mark.parametrize("title,url,ours", [
    ("LEGO Icons Rivendell 10316", "", False), ("UCS Falcon", "https://www.lego.com/en-gb/product/x", False), ("Pokemon 30th Anniversary Box", "", False), ("2026 Topps Chrome Hobby Box", "", False),
    ("Panini Prizm Mega Box", "", False), ("Nintendo Mario Kart World Console Bundle", "", True), ("Taylor Swift Signed Vinyl", "", True), ("Fire Caste Special Edition", "", True), ("RLC Exclusive Skyline", "", True),
    ("Magic: The Gathering | Marvel's Spider-Man Commander Deck", "", False), ("Magic: The Gathering Final Fantasy Gift Bundle", "", False), ("Disney Lorcana Illumineer's Trove Fabled", "", False),
    ("One Piece Card Game OP-13 Double Pack Set", "", False), ("MTG Final Fantasy Bundle", "", False), ("Riftbound: Origins Champion Deck", "", False), ("Elite Trainer Box Prismatic", "", False),
    ("LEGO Harry Potter Hardback", "", False), ("LEGO Game Boy 72046", "", False), ("One Piece Vol 1 Collector's Edition Hardback", "", True), ("Dragon Ball Z Steelbook", "", True),
    ("LEGO Party! Nintendo Switch", "", True), ("LEGO Star Wars: The Skywalker Saga PS4", "", True), ("LEGO Voyagers video game", "", True), ("LEGO Nintendo Entertainment System 71374", "", False),
    ("Panini World Cup 2026 Sticker Album Hardcover Edition", "", False), ("Topps Chrome Switch Hitters Mega Box", "", False), ("Topps Star Wars Manga Hobby", "", False), ("Topps Now PS5 FC 26 Card", "", False),
    ("Pokemon Mega Evolution Hardcover Binder Collection", "", False), ("Harry Potter Hardcover Collection", "", True), ("Pokemon Red & Blue Vinyl Soundtrack", "", True), ("Union Arena", "", False),
    ("Nintendo Switch 2 Pokemon Legends Z-A Console Bundle", "", True), ("LEGO Party! Nintendo Switch 2 Collector's Edition", "", True), ("Charli XCX - Brat Signed Holo Vinyl", "", True)])
def test_lego_and_card_draws_have_their_own_page(title, url, ours):
    assert drop_board.is_lego_or_cards(title, url) is not ours


def test_the_list_is_not_split_by_what_a_thing_is(client, filled):
    page = client.get("/drops").text
    assert re.findall(r'data-kind-link="(\w+)"', page) == ["capped", "coming", "vault"] and "Limited Drops</h1>" in page
    assert not any(name in page for name in ("Vinyl &amp; Drops", "Warhammer &amp; Books", "Games &amp; Collectibles", "Upcoming Radar", "lane="))
    assert 'href="/raffles"' in page[page.index("<h1"):page.index('aria-label="Which ones"')]  # where the LEGO and card ones are
    for path in ("/", "/raffles", "/settings"):
        page = client.get(path).text
        bar = page[page.index('id="tabBar"'):page.index('id="moreSheet"')]
        assert 'href="/drops"' in bar and 'href="/drops"' in page[page.index('aria-label="Pages"'):page.index("</nav>")] and 'href="/drops"' in page[page.index('id="moreSheet"'):]
        assert "Limited Drops" in page and "Vinyl &amp; Drops" not in page and "Vinyl & Drops" not in page


def test_what_is_coming_is_in_the_order_of_its_dates(app, client, filled):
    page = client.get("/drops?kind=coming").text
    assert list(cards(page))[-1] == "rmario" and "Est. profit £40" in page and "Pre-orders open now" in page and "members only" in page and "4,000" in page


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
    page = client.get("/drops").text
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
    page = client.get("/drops").text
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
    first, second = client.get("/drops").text, client.get("/drops?page=2").text
    assert len(cards(first)) == drop_board.A_PAGE and "data-later" in first and len(cards(second)) == 5 and "data-later" not in second and not cards(first).keys() & cards(second).keys()


def test_a_release_with_pre_orders_open_says_how_long_it_ties_up_money(client, filled):
    found = cards(client.get("/drops?kind=coming").text)
    assert "data-long-wait" in found["rmario"] and "data-long-wait" not in found["d1"]


def test_what_a_shop_no_longer_lists_is_not_there_to_buy(app, client, filled):
    """A shop that stopped answering: nobody said that it has sold out."""
    with app.state.session_factory() as db:
        for name in ("inxs", "suede"):
            db.get(DropItem, filled[name]).seen_at = NOW - timedelta(days=12)
        db.commit()
    page = client.get("/drops").text
    here, gone = cards(page[:page.index("data-gone-list")]), cards(page[page.index("data-gone-list"):])
    assert "may have gone" in gone[f"i{filled['inxs']}"] and f"i{filled['suede']}" in here  # not out for eighty days: a pre-order


def test_all_that_has_gone_can_be_seen_and_is_counted(app, client):
    urls = drop_items.put(app.state.session_factory, [item(f"r{n}", f"Artist {n} - Album") for n in range(drop_board.A_PAGE + 5)])
    drop_items.gone(app.state.session_factory, urls)
    page = client.get("/drops").text
    assert f"({drop_board.A_PAGE + 5})</summary>" in page and len(cards(page)) == drop_board.A_FEW and 'href="/drops?kind=gone"' in page
    first, second = client.get("/drops?kind=gone").text, client.get("/drops?kind=gone&page=2").text
    assert len(cards(first)) == drop_board.A_PAGE and "data-later" in first and len(cards(second)) == 5 and "/drops?kind=gone&amp;page=2" in first


def test_a_draw_that_was_told_stays_after_it_has_closed(app, client, filled):
    with app.state.session_factory() as db:
        draw, skip = db.get(Raffle, "draw2"), db.get(Raffle, "skip")
        draw.status, draw.closes_at = "closed", None  # (no time was ever given)
        draw.told_to = skip.told_to = ",1,"
        db.commit()
    page = client.get("/drops").text
    assert "rskip" in cards(page[:page.index("data-gone-list")]) and "Closed" in cards(page[page.index("data-gone-list"):])["rdraw2"]


# ---- what the page says of the user's own phone ----
def test_told_and_silent_are_each_users_own(app, client, filled):
    sessions = app.state.session_factory
    with sessions() as db:
        other = User(email="other@example.com", display_name="Other", password_hash="x")
        db.add(other)
        db.commit()
        other_id = other.id
        record = Drop(key="rec", lane="vinyl", title="FLO - Club", edition="Red Vinyl", shop="x", url="https://bad-world.co.uk/products/z", opens_at_uk=SOON, source="research", alerts=True)
        unknown = Drop(key="unk", lane="book", title="A Book", shop="x", url="https://example.co.uk/products/z", opens_at_uk=SOON, source="research", alerts=False)
        db.add_all([record, unknown])
        for row in (db.get(Drop, 1), record, db.get(Raffle, "mario"), db.get(DropItem, filled["flo"])):
            drop_items.note_told(row, other_id)
            row.told_at = row.notified_at = NOW
        db.commit()
        numbers = record.id, unknown.id
    found = cards(client.get("/drops").text)
    assert not any("data-told" in found[k] for k in ("d1", "rmario", f"i{filled['flo']}", f"d{numbers[0]}"))
    assert "Silent: no copy limit stated" in found[f"d{numbers[0]}"] and "Listed only, no alert" in found[f"d{numbers[1]}"] and "Silent" not in found[f"d{numbers[1]}"]
    with sessions() as db:
        for row in (db.get(Drop, numbers[0]), db.get(Raffle, "mario")):
            drop_items.note_told(row, me(app))
            drop_items.note_told(row, me(app))
            assert row.told_to == f",{other_id},{me(app)},"
        db.commit()
    found = cards(client.get("/drops").text)
    assert all("data-told" in found[k] and "data-silent" not in found[k] for k in (f"d{numbers[0]}", "rmario"))  # told for the watchlist: not silent


def test_a_signed_record_is_not_called_silent(app, client):
    numbers = drop_items.put(app.state.session_factory, [item("s", "FLO - Club (Signed LP)"), item("v", "FLO - Night (Signed LP)", edition="vault", out_on=FAR)])
    found = cards(client.get("/drops").text)
    signed, vault = (f"i{n}" for n in numbers.values())
    assert "data-silent" not in found[signed] and "Open Vault — Silent" in found[vault]


# ---- two things on one page of a shop ----
def test_two_books_posted_with_the_shops_list_page_are_two(app):
    sessions, page = app.state.session_factory, "https://www.warhammer.com/en-GB/pre-orders"
    book = dict(source="limited", lane="warhammer", shop="Warhammer")
    one, two, again = (drop_items.put(sessions, [item("x", title, url=page, **book)])[page] for title in ("Ashes of the Imperium", "Fire Caste", "Ashes of the  Imperium"))
    assert one == again != two
    own = "https://www.warhammer.com/en-GB/shop/ashes-of-the-imperium"
    assert drop_items.put(sessions, [item("x", "Ashes", url=own, **book)])[own] == drop_items.put(sessions, [item("x", "Ashes, Limited Edition", url=own, **book)])[own]


# ---- the A-List ----
def names(app):
    with app.state.session_factory() as db:
        return [r.vinyl_artists for r in db.execute(select(AppSettings).where(AppSettings.user_id == me(app))).scalars()] or [db.execute(select(AppSettings)).scalars().first().vinyl_artists]


def test_an_artist_goes_on_the_list_with_one_tap(app, client, filled):
    page = client.get("/drops").text
    assert "data-add-artist" in cards(page)[f"i{filled['flo']}"] and "data-add-artist" not in cards(page)[f"i{filled['slug']}"]
    reply = client.post("/drops/a-list", data={"artist": "FLO", "back": "vault"}, follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == "/drops?kind=vault&listed=FLO"
    page = client.get(reply.headers["location"]).text
    assert "FLO is on your A-List" in page and "data-a-list" in cards(page)[f"i{filled['flo']}"] and "data-silent" not in cards(page)[f"i{filled['flo']}"]
    client.post("/drops/a-list", data={"artist": "flo"})
    client.post("/drops/a-list", data={"artist": "  "})
    client.post("/drops/a-list", data={"artist": "Tyler, The Creator", "back": "https://evil.example"})
    assert names(app) == ["FLO\nTyler The Creator"]
    assert "data-just-listed" not in client.get("/drops?listed=Nobody").text


def test_signing_in_comes_back_to_the_page_not_to_the_form(app, anon_client, client, filled):
    anon_client.cookies.clear()
    asked = {"follow_redirects": False}
    assert anon_client.post("/drops/a-list", data={"artist": "FLO", "back": "vault"}, **asked).headers["location"] == "/login?next=/drops?kind=vault"
    assert anon_client.post("/drops/a-list", data={"artist": "FLO", "back": "//evil.example"}, **asked).headers["location"] == "/login?next=/drops"
    assert anon_client.post("/settings/artists", data={"vinyl_artists": "FLO"}, **asked).headers["location"] == "/login?next=/settings"
    assert f'href="/login?next=/drops%3Fshow%3Di{filled["slug"]}"' in anon_client.get(f"/drops?show=i{filled['slug']}").text  # what the alert was about is still there after it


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
    done = asyncio.run(drops("Bad World", "https://bad-world.co.uk", "shop-badworld-new", [record("a", "Bicep - Slug", copies=500, pressing="limited to 500 copies"), record("b", "FLO - Club", pre_order=True, out_on=FAR)]))
    one, = phone
    (card,) = opened(one).values()
    assert "Bicep - Slug" in card and "/500" in card and one["url"].endswith("#drop-i1") and dict(one["links"])["Buy"] == "https://bad-world.co.uk/products/a"
    assert done.told.keys() == {"https://bad-world.co.uk/products/a"} and done.silent == {"https://bad-world.co.uk/products/b"} and not done.missed and "FLO - Club" in one["page"].text  # listed, and nobody was told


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
    assert phone == [] and "FLO - Therapy At The Club" in client.get("/drops").text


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


def test_a_coming_record_nobody_waits_for_is_told_when_somebody_does(app, client, phone):
    calendar = app.state.drop_calendar
    app.state.settings.drop_research_enabled = True
    with app.state.session_factory() as db:
        db.add_all([Drop(key="r", lane="vinyl", title="FLO - Club", edition="Red Vinyl", shop="Bad World", url="https://bad-world.co.uk/products/z", opens_at_uk=f"{SOON}T18:00", time_stated=True, source="research", alerts=True),
                    Drop(key="n", lane="vinyl", title="Bicep - Slug", numbered=True, shop="Bad World", url="https://bad-world.co.uk/products/y", opens_at_uk=f"{SOON}T18:00", time_stated=True, source="research", alerts=True)])
        db.commit()
    asyncio.run(calendar.tell())
    one, = phone
    assert list(opened(one)) == ["d2"] and "Numbered" in opened(one)["d2"]
    with app.state.session_factory() as db:
        quiet, loud = db.get(Drop, 1), db.get(Drop, 2)
        assert (quiet.told_for, quiet.told_at, quiet.told_to) == ("", None, "") and loud.told_to == f",{me(app)}," and loud.told_for
    client.post("/settings/artists", data={"vinyl_artists": "FLO"})
    asyncio.run(calendar.tell())
    assert len(phone) == 2 and list(opened(phone[1])) == ["d1"]


def test_one_users_broken_settings_do_not_cost_the_others_a_drop(app, phone, monkeypatch):
    calendar = app.state.drop_calendar
    with app.state.session_factory() as db:
        db.add(User(email="other@example.com", display_name="Other", password_hash="x"))
        db.add(Drop(key="n", lane="game", title="Paper Harbour", shop="Super Rare Games", url="https://superraregames.com/products/y", opens_at_uk=f"{SOON}T18:00", time_stated=True, source="research", alerts=True))
        db.commit()
    app.state.settings.drop_research_enabled = True
    ours = me(app)

    def wants(user_id, drop):
        if user_id == ours:
            raise RuntimeError("their list cannot be read")
        return True

    monkeypatch.setattr(calendar, "wants", wants)
    asyncio.run(calendar.tell())
    with app.state.session_factory() as db:
        assert len(phone) == 1 and f",{ours}," not in db.get(Drop, 1).told_to != ""


def test_a_drop_the_shop_took_down_still_opens_from_its_alert(app, client, filled):
    calendar = app.state.drop_calendar
    with app.state.session_factory() as db:
        db.get(Drop, 1).told_for = db.get(Drop, 1).opens_at_uk
        db.commit()
    calendar._forget(1)
    calendar._forget(2)
    with app.state.session_factory() as db:
        assert db.get(Drop, 1).taken_off and db.get(Drop, 2) is None
    page = client.get("/drops?show=d1").text
    assert "Taken off by the shop" in cards(page)["d1"] and "data-show-gone" not in page
    assert "d1" not in cards(client.get("/drops?kind=coming").text) and "Paper Harbour" not in client.get("/raffles").text
    assert all(1 not in {d.id for d in due} for due in calendar._due(NOW + timedelta(days=2)))


@pytest.mark.parametrize("more,run,numbered", [
    ({"limited_words": "limited to 750 copies"}, 750, False), ({"limited_words": "hand-numbered edition of 1,500"}, 1500, True), ({"limited_words": "hand-numbered"}, None, True),
    ({"edition": "Numbered Edition"}, None, True), ({"run_size": 300, "limited_words": "limited to 750 copies"}, 300, False), ({"limited_words": "limited edition"}, None, False)])
def test_a_run_that_stands_in_the_words_of_the_research_list(app, more, run, numbered):
    entry = drop_calendar.read_entry({"title": "FLO - Club", "lane": "vinyl", "url": "https://bad-world.co.uk/products/z", "opens": SOON, **more}, NOW)
    assert entry["run_size"] == run and entry["numbered"] is numbered
    app.state.drop_calendar.put(entry)
    with app.state.session_factory() as db:
        assert drop_board.is_told(db.get(Drop, 1), []) is bool(run or numbered)


# ---- the other messages ----
def test_a_holding_and_an_auction_open_themselves(app, phone, client):
    assert asyncio.run(app.state.holdings_check.alert(me(app), "Target reached", "x", True, 12)) and asyncio.run(app.state.auction_hunter.alert(me(app), "Auction ending", "x", True, 7))
    assert asyncio.run(app.state.auction_hunter.alert(me(app), "3 auctions", "x", False))
    assert [m["url"] for m in phone] == ["/holdings#holding-12", "/auctions?show=7#auction-7", "/auctions"]
    assert "data-show-gone" in phone[1]["page"].text and "data-show-gone" not in phone[2]["page"].text  # over since


def test_a_watchlist_message_is_noted_on_the_records_card(app, phone, client, filled):
    hit = WatchHit(0, me(app), "INXS", None, "INXS - All Juiced Up", 30.0, None, "https://bad-world.co.uk/products/inxs", "Recordstore", "x", "")
    assert asyncio.run(app.state.worker_pool.watchlist.notify(hit))
    card = cards(client.get("/drops").text)[f"i{filled['inxs']}"]
    assert "data-told" in card and "data-silent" not in card


def test_a_draws_message_is_noted_for_who_got_it(app, phone, client, filled):
    with app.state.session_factory() as db:
        raffle = db.get(Raffle, "mario")
    assert "data-told" not in cards(client.get("/drops").text)["rmario"]
    assert asyncio.run(app.state.raffle_scanner.notify(raffle, kind="preorder"))
    assert "data-told" in cards(client.get("/drops").text)["rmario"]


# ---- the second review, 26 Dec 2026 ----
ARCADIA = "https://assai.co.uk/products/arcadia"


def limited(app):
    with app.state.session_factory() as db:
        return list(db.execute(select(DropItem).order_by(DropItem.id)).scalars())


@pytest.mark.parametrize("first,second", [
    (("Sleep Token - Even in Arcadia (Numbered Limited Edition 2LP Vinyl)", "?variant=1", "Limited to 500 copies"), ("Sleep Token - Even in Arcadia (Signed Limited Edition 2LP Vinyl)", "?variant=2", "Limited to 100 copies")),
    (("Bicep - Slug (Red Limited Edition Vinyl)", "?variant=1", "Limited to 500 copies"), ("Bicep - Slug (Blue Limited Edition Vinyl)", "?variant=2", "Limited to 300 copies"))])
def test_two_pressings_on_one_page_are_two_and_both_are_told(app, phone, launch, first, second):  # noqa: F811
    for title, variant, about in (first, second):
        launch([], post(title, ARCADIA + variant, "£39.99", about))
    one, two = limited(app)
    assert [m["url"] for m in phone] == [f"/drops?show=i{r.id}#drop-i{r.id}" for r in (one, two)]
    assert one.run_size == 500 and two.run_size != 500 and one.url.endswith("=1") and two.url.endswith("=2")


def test_the_same_pressing_posted_again_is_one(app):
    sessions, base = app.state.session_factory, dict(source="limited", lane="vinyl", shop="Assai Records")
    put = lambda title, variant, **more: drop_items.put(sessions, [item("x", title, url=ARCADIA + variant, **{**base, **more})])[ARCADIA + variant]  # noqa: E731
    one = put("Bicep - Slug (Limited Edition Vinyl)", "?variant=1", run_size=500)
    assert put("Bicep - Slug Red, back in stock", "?variant=1") == one == put("Bicep - Slug", "") == put("Bicep - Slug, Exclusive LP", "?variant=2")
    red = put("Bicep - Slug (Signed)", "?variant=3", run_size=100)
    assert red != one and put("Bicep - Slug (Signed)", "?variant=3", run_size=100) == red
    drop_items.gone(sessions, [ARCADIA])  # the shop has none left of any
    assert [r.in_stock for r in limited(app)] == [False, False]


@pytest.mark.parametrize("page", ["https://www.waterstones.com/campaign/special-editions", "https://www.warhammer.com/en-GB/shop/new-and-exclusive", "https://www.hmv.com/pre-orders/vinyl",
                                  "https://www.warhammer.com/en-GB/plp?categories=x", "https://www.game.co.uk/pre-order.html", "https://shop.example.co.uk/a-page-nobody-thought-of"])
def test_two_products_of_any_list_page_are_two(app, page):
    sessions, base = app.state.session_factory, dict(source="limited", lane="book", shop="Waterstones", url=page)
    one, two = (drop_items.put(sessions, [item("x", title, **base)])[page] for title in ("The Secret History Signed Limited Edition Hardback", "Fourth Wing Collector's Edition Hardback"))
    assert one != two and drop_items.put(sessions, [item("x", "The Secret History, Signed Limited Edition Hardback", **base)])[page] == one
    drop_items.told_page(sessions, [(page, "Fourth Wing Collector's Edition")], 1)
    assert [r.told_to for r in limited(app)] == ["", ",1,"]


@pytest.mark.parametrize("about,messages", [("Pre-order", 1), ("Limited to 500 copies", 1)])
def test_a_watchlist_hit_on_a_post_is_the_only_message_about_it(app, phone, launch, client, about, messages):  # noqa: F811
    """The hit goes out as the post comes in, before the record is on the list."""
    url = "https://www.roughtrade.com/en-gb/product/flo"
    hit = WatchHit(0, me(app), "FLO Therapy", None, "FLO - Therapy At The Club (Limited Edition Vinyl)", 39.99, None, url, "Rough Trade", "x", "")
    assert asyncio.run(app.state.worker_pool.watchlist.notify(hit))
    launch([], post("FLO - Therapy At The Club (Limited Edition Vinyl)", url, "£39.99", about))
    row, = limited(app)
    assert len(phone) == messages and drop_items.was_told(row, me(app)) and "Silent" not in cards(client.get("/drops").text)[f"i{row.id}"]


@pytest.mark.parametrize("about,run", [
    ("Limited to 500 copies. In stock now", 500), ("Limited to 500 copies in total. Pre-order", 500), ("Pre-order. 500 copies in total", 500), ("Edition size: 300. Pre-order", 300),
    ("Pre-order. Limited quantity: only 500 copies pressed", 500), ("Hand-numbered, limited to 500 copies, only 40 left", 500), ("Hand-numbered edition of 300. Stock: 12", 300),
    ("Limited edition of 750, strictly one per household while stock lasts. Pre-order now", 750)])
def test_a_run_beside_words_about_the_stock_is_told(app, phone, launch, about, run):  # noqa: F811
    launch([], post("Sleep Token - Even in Arcadia (Limited Edition 2LP Vinyl)", "https://www.roughtrade.com/en-gb/product/x", "£39.99", about))
    row, = limited(app)
    assert row.run_size == run and row.edition == "capped" and len(phone) == 1


@pytest.mark.parametrize("about", ["Stock: 120 available", "Total stock: 500 copies", "120 in total", "Quantity: 250", "Sizes: 12 (40)", "Ships tomorrow\nStock: 500", "**In stock:** 500"])
def test_a_stock_checkers_count_is_no_run(app, phone, launch, about):  # noqa: F811
    launch([], post("Sleep Token - Even in Arcadia (Limited Edition 2LP Vinyl)", "https://www.roughtrade.com/en-gb/product/x", "£39.99", about))
    row, = limited(app)
    assert row.run_size is None and row.edition != "capped" and phone == []


def test_a_draw_somebody_else_posted_too_is_not_closed(app, client, filled):
    with app.state.session_factory() as db:
        db.add_all([Raffle(id=f"ps{n}", status=status, title="PS5 30th Anniversary Console", entry_url=f"https://shop.example.co.uk/{n}", source="", created_at=NOW) for n, status in enumerate(("open", "closed"))])
        db.add(Raffle(id="old", status="closed", title="PS5 Told Console", entry_url="https://shop.example.co.uk/9", source="", created_at=NOW, told_to=",1,"))
        db.commit()
    found = cards(client.get("/drops").text)
    assert "rps0" in found and "rps1" not in found and "Closed" in found["rold"]


def test_a_post_nobody_has_seen_for_a_month_is_not_among_what_went_lately(app, client):
    for days, title in ((16, "Metroid Prime 4 Collector's Edition"), (45, "Zelda Collector's Edition")):
        url = f"https://www.game.co.uk/en/{days}"
        n = drop_items.put(app.state.session_factory, [item("x", title, url=url, source="limited", lane="game", shop="GAME")], NOW - timedelta(days=days))[url]
    page = client.get("/drops").text
    assert "Metroid Prime 4" in page and "Zelda" not in page and "Zelda" in client.get(f"/drops?show=i{n}").text


@pytest.mark.parametrize("show", ["i²", "d²", "i1,i²", "r²", "i٣"])
def test_a_mangled_address_is_no_error(client, filled, show):
    assert client.get("/drops", params={"show": show}).status_code == 200


def researched(app, **more):
    app.state.settings.drop_research_enabled = True
    asyncio.run(app.state.drop_calendar.take_in_research([{"lane": "vinyl", "title": "Bicep - Slug", "edition": "Red Vinyl", "opens": f"{SOON}T18:00", "url": "https://bad-world.co.uk/products/slug", **more}]))
    asyncio.run(app.state.drop_calendar.tell())
    with app.state.session_factory() as db:
        return db.execute(select(Drop)).scalars().one()


@pytest.mark.parametrize("more,run", [({"run_size": 500}, 500), ({"limited_words": "only 500 copies pressed"}, 500), ({"limited_words": "edition of 300, hand-stamped"}, 300), ({"edition": "Hand-numbered Vinyl"}, None)])
def test_a_coming_record_with_a_number_is_told_whatever_the_words(app, client, phone, more, run):
    row = researched(app, **more)
    assert row.run_size == run and row.alerts and len(phone) == 1 and "Listed only" not in client.get("/drops").text


@pytest.mark.parametrize("words", ["vault open for 72 hours", "made to order", "timed edition"])
def test_a_coming_vault_is_told_to_whoever_has_the_artist_on_the_list(app, client, phone, words):
    client.post("/settings/artists", data={"vinyl_artists": "Bicep"})
    assert researched(app, limited_words=words).alerts and len(phone) == 1


@pytest.mark.parametrize("more", [{"edition": "Hand-numbered Vinyl", "limited_words": "vault open for 72 hours, made to order"}, {"limited_words": "hand-numbered, made to order, order window closes 20 January"}])
def test_a_coming_vault_whose_copies_get_a_number_is_still_a_vault(app, client, phone, more):
    row = researched(app, **more)
    assert not row.numbered and phone == [] and 'data-tone="capped"' not in client.get("/drops").text


def test_words_left_out_of_todays_list_take_no_alert_back(app, phone):
    researched(app, limited_words="limited to 500 copies")
    assert researched(app, run_size=500).alerts and len(phone) == 1
    app.state.drop_calendar._now = lambda: drop_calendar.moment(f"{SOON}T18:00") - timedelta(minutes=10)
    asyncio.run(app.state.drop_calendar.tell())
    assert len(phone) == 2


# ---- the check of those fixes, 26 Dec 2026 ----
WARHAMMER_LIST = "https://www.warhammer.com/en-GB/pre-orders"


def a_day_later(app):
    """One address is one offer for 24 hours, whatever is posted with it: that is the app's own rule for every post."""
    with app.state.session_factory() as db:
        db.query(SeenLead).delete()
        db.commit()


def test_an_alert_about_one_book_says_nothing_of_another_on_the_list(app, phone, launch):  # noqa: F811
    for name in ("Ashes of the Imperium", "Era of Ruin"):
        launch([], post(f"The Horus Heresy: {name} Limited Edition", WARHAMMER_LIST, "£55.00", "Pre-order"))
        a_day_later(app)
    one, two = limited(app)
    assert [m["url"] for m in phone] == [f"/drops?show=i{r.id}#drop-i{r.id}" for r in (one, two)]


@pytest.mark.parametrize("told,row,same", [
    ("The Horus Heresy: Ashes of the Imperium Limited Edition", "The Horus Heresy: Era of Ruin Limited Edition", False),
    ("The Horus Heresy: Era of Ruin (Limited Edition)", "The Horus Heresy: Era of Ruin Limited Edition", True)])
def test_a_watchlist_hit_marks_only_the_book_it_was_about(app, told, row, same):
    sessions = app.state.session_factory
    n = drop_items.put(sessions, [item("x", row, url=WARHAMMER_LIST, source="limited", lane="warhammer", shop="Warhammer")])[WARHAMMER_LIST]
    with sessions() as db:
        db.add(SentAlert(user_id=1, shelf="watchlist", title="x", product_title=told, product_url=WARHAMMER_LIST, reached=True))
        db.commit()
    drop_items.note_alerted(sessions, n, WARHAMMER_LIST, row)
    assert drop_items.told_users(sessions, n) == ({1} if same else set())
    drop_items.told_page(sessions, [(WARHAMMER_LIST, told)], 2)
    assert drop_items.told_users(sessions, n) == ({1, 2} if same else set())


def test_two_pressings_posted_with_one_address_are_both_told(app, phone, launch):  # noqa: F811
    launch([], post("Sleep Token - Even in Arcadia (Limited Edition Red Vinyl)", ARCADIA, "£39.99", "Limited to 500 copies. Pre-order"))
    a_day_later(app)
    launch([], post("Sleep Token - Even in Arcadia (Signed Limited Edition Vinyl)", ARCADIA, "£59.99", "Limited to 100 copies. Pre-order"))
    assert [r.run_size for r in limited(app)] == [500, 100] and len(phone) == 2


@pytest.mark.parametrize("url,first,second", [
    ("https://www.game.co.uk/kingdom-come-deliverance-ii-collectors", "KCD2 Collector's Edition Xbox", "Kingdom Come: Deliverance II Collector's Edition"),
    ("https://www.waterstones.com/book/a-court-of-thorns-and-roses/9781526605399", "ACOTAR Signed Numbered Limited Edition", "A Court of Thorns and Roses Numbered Limited Edition"),
    ("https://www.roughtrade.com/en-gb/product/queens", "QOTSA Limited Edition Numbered LP", "Queens of the Stone Age - Songs for the Deaf Limited Edition LP")])
def test_a_short_name_and_the_full_one_are_one_product(app, url, first, second):
    one, two = (drop_items.put(app.state.session_factory, [item("x", title, url=url, source="limited", lane="game", shop="A Shop")])[url] for title in (first, second))
    assert one == two


def test_a_second_pressing_on_a_page_our_own_watcher_lists(app, phone, launch):  # noqa: F811
    sessions = app.state.session_factory
    n = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia", url=ARCADIA, source="shop", lane="vinyl", shop="Assai Records", run_size=500, edition="capped")])[ARCADIA]
    drop_items.told(sessions, [n], me(app))
    launch([], post("Sleep Token - Even in Arcadia (Signed Limited Edition 2LP Vinyl)", f"{ARCADIA}?variant=2", "£59.99", "Limited to 100 copies. Pre-order"))
    own, signed = limited(app)
    assert own.run_size == 500 and "variant" not in own.url and signed.run_size == 100 and [m["url"] for m in phone] == [f"/drops?show=i{signed.id}#drop-i{signed.id}"]
    assert drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia", url=ARCADIA, source="shop", lane="vinyl", shop="Assai Records", run_size=500, edition="capped")])[ARCADIA] == own.id


def test_what_the_shop_lists_after_a_channel_had_another_pressing_of_the_page(app):
    sessions = app.state.session_factory
    signed = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia (Signed)", url=f"{ARCADIA}?variant=2", source="limited", lane="vinyl", shop="Assai Records", run_size=100, edition="capped")])
    drop_items.told(sessions, signed.values(), 1)
    n = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia", url=ARCADIA, source="shop", lane="vinyl", shop="Assai Records", run_size=500, edition="capped")])[ARCADIA]
    one, two = limited(app)
    assert n == two.id != one.id and (one.run_size, one.told_to, two.run_size, two.told_to) == (100, ",1,", 500, "")
    drop_items.gone(sessions, [ARCADIA])
    assert not any(r.in_stock for r in limited(app))


def test_a_pressing_posted_again_stays_itself(app):
    sessions, base = app.state.session_factory, dict(source="limited", lane="vinyl", shop="Assai Records")
    for title, variant, run in (("Bicep - Slug (Red Limited Edition Vinyl)", "?variant=1", 500), ("Bicep - Slug (Blue Limited Edition Vinyl)", "?variant=2", 300), ("Bicep - Slug (Blue Limited Edition Vinyl)", "", None)):
        drop_items.put(sessions, [item("x", title, url=ARCADIA + variant, run_size=run, **base)])
    assert [(r.title[14:18].strip(), r.run_size) for r in limited(app)] == [("Red", 500), ("Blue", 300)]


def test_a_numbered_record_stays_numbered_when_a_later_post_leaves_it_out(app, phone, launch):  # noqa: F811
    url = "https://www.roughtrade.com/en-gb/product/arcadia"
    out = (NOW + timedelta(days=150)).strftime("%-d %B %Y")
    for title in ("Sleep Token - Even in Arcadia (Numbered Limited Edition 2LP Vinyl)", "Sleep Token - Even in Arcadia Limited Edition 2LP Vinyl"):
        launch([], post(title, url, "£39.99", f"Pre-order. Released {out}"))
        a_day_later(app)
    row, = limited(app)
    assert row.numbered and row.edition == "capped"


def test_telling_a_second_user_weeks_later_does_not_tell_the_first_again(app):
    sessions, at = app.state.session_factory, NOW - timedelta(days=20)
    n, = drop_items.put(sessions, [item("flo", "FLO - Therapy")], at).values()
    drop_items.told(sessions, [n], 1, at)
    drop_items.told(sessions, [n], 2)
    assert drop_items.told_users(sessions, n) == {1, 2}
    url = limited(app)[0].url
    drop_items.gone(sessions, [url])
    drop_items.put(sessions, [item("flo", "FLO - Therapy")], NOW + timedelta(days=30))  # back after weeks: that is news to both
    drop_items.told(sessions, [n], 2, NOW + timedelta(days=30))
    assert drop_items.told_users(sessions, n) == {2}


@pytest.mark.parametrize("line", ["Stock - 120 copies", "Stock (UK): 120 copies", "Availability: In stock (120 copies)", "Hurry, only 100 copies in stock", "Only 20 copies in stock", "Limited edition LP | Qty: 45", "Stock | 120 copies",
                                  "Limited per customer. Max Qty: 10", "HMV Leeds: 15 copies in", "Remaining quantity: 45", "Low stock: only 20 copies left", "Limited stock of 200 copies", "120/500 left",
                                  "Only 20 copies available"])
def test_what_is_in_stock_is_no_run_however_it_is_written(app, phone, launch, line):  # noqa: F811
    launch([], post("Sleep Token - Even in Arcadia (Limited Edition 2LP Vinyl)", "https://www.roughtrade.com/en-gb/product/x", "£39.99", f"Pre-order\n{line}"))
    row, = limited(app)
    assert row.run_size is None and row.edition == "vault" and phone == []


@pytest.mark.parametrize("more", [{"edition": "Signed Vinyl", "limited_words": "made to order, vault closes Sunday 15 November"}, {"edition": "Signed LP", "limited_words": "pre-orders close on Sunday"}])
def test_a_coming_signed_vault_is_only_listed(app, client, phone, more):
    row = researched(app, **more)
    assert row.uncapped and phone == [] and f"d{row.id}" in cards(client.get("/drops").text)


def test_a_coming_signed_record_that_is_no_vault_is_told(app, client, phone):
    row = researched(app, edition="Signed Vinyl", limited_words="signed by the band")
    assert not row.uncapped and len(phone) == 1


def test_what_the_version_before_stored_as_numbered_is_still_told(app, client, phone):
    row = researched(app, edition="Hand-Numbered Vinyl")
    with app.state.session_factory() as db:
        db.get(Drop, row.id).numbered = False  # as the new column starts out
        db.commit()
    assert "Numbered / Capped" in cards(client.get("/drops").text)[f"d{row.id}"]


# ---- the last check, 26 Dec 2026 ----
PS5_LIST, BLACK_LIBRARY = "https://www.game.co.uk/en/ps5/collectors-editions", "https://www.warhammer.com/en-GB/shop/black-library"


@pytest.mark.parametrize("page,first,second", [
    (PS5_LIST, "Ghost of Yotei Collector's Edition PS5", "Death Stranding 2 Collector's Edition PS5"),
    ("https://www.waterstones.com/books/special-editions", "The Secret History Signed Limited Edition Hardback", "Fourth Wing Signed Limited Edition Hardback"),
    (BLACK_LIBRARY, "The Horus Heresy: Ashes of the Imperium Limited Edition", "The Horus Heresy: Era of Ruin Limited Edition")])
def test_two_products_of_a_shelf_are_two_and_both_are_told(app, phone, launch, page, first, second):  # noqa: F811
    for title in (first, second):
        launch([], post(title, page, "£89.99", "Pre-order"))
        a_day_later(app)
    one, two = limited(app)
    assert [m["url"] for m in phone] == [f"/drops?show=i{r.id}#drop-i{r.id}" for r in (one, two)]


@pytest.mark.parametrize("first,second,same", [
    ("Fourth Wing Limited Edition Hardback", "Rebecca Yarros - Fourth Wing Limited Edition", True),
    ("Rebecca Yarros - Fourth Wing Limited Edition", "Fourth Wing Limited Edition Hardback", True),
    ("The Horus Heresy: Era of Ruin Limited Edition", "Horus Heresy Era of Ruin (Limited Edition)", True),
    ("Fourth Wing Limited Edition Hardback", "Fourth Wing Signed Limited Edition Hardback", False),
    ("Siege of Terra Limited Edition", "Siege of Terra Volume 2 Limited Edition", False),
    ("Siege of Terra Limited Edition", "Siege of Terra II Limited Edition", False),
    ("Dune Limited Edition", "Dune Messiah Limited Edition", False),
    ("Era of Ruin Limited Edition", "Ashes of the Imperium Limited Edition", False)])
def test_other_words_for_what_a_list_page_holds(app, phone, launch, first, second, same):  # noqa: F811
    for title in (first, second):
        launch([], post(title, "https://www.warhammer.com/en-GB/shop/new-and-exclusive", "£55.00", "Pre-order"))
        a_day_later(app)
    assert len(limited(app)) == len(phone) == (1 if same else 2)


def test_two_runs_of_one_name_on_a_list_page_are_two(app):
    page, base = "https://www.hmv.com/pre-orders/vinyl", dict(source="limited", lane="vinyl", shop="HMV")
    for run in (500, 300, 500, None):
        drop_items.put(app.state.session_factory, [item("x", "Bicep - Slug (Limited Edition Vinyl)", url=page, run_size=run, **base)])
    assert [r.run_size for r in limited(app)] == [500, 300]


def test_a_shop_takes_over_the_pressing_a_channel_had_told_already(app):
    """The signed /100 posted first, then the /500, then the shop's own page with its /500: that one is no third message."""
    sessions = app.state.session_factory
    posted = dict(source="limited", lane="vinyl", shop="Assai Records", edition="capped")
    signed = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia (Signed)", url=f"{ARCADIA}?variant=2", run_size=100, **posted)])
    plain = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia (Limited Edition Vinyl)", url=f"{ARCADIA}?variant=1", run_size=500, **posted)])
    drop_items.told(sessions, [*signed.values(), *plain.values()], 1)
    for _ in range(2):
        n = drop_items.put(sessions, [item("x", "Sleep Token - Even in Arcadia Vinyl LP", url=ARCADIA, source="shop", lane="vinyl", shop="Assai Records", run_size=500, edition="capped")])[ARCADIA]
        assert drop_items.told_users(sessions, n) == {1}
    assert [(r.run_size, r.told_to) for r in limited(app)] == [(100, ",1,"), (500, ",1,")]


@pytest.mark.parametrize("more,alerts", [
    (dict(edition="Edition of 500"), True), (dict(edition="Sprayed edges, 750 copies"), True), (dict(edition="Lettered", run_size=26), True), (dict(run_size=10_000), True),
    (dict(edition="Sprayed Edges"), False), (dict(edition="Sprayed Edges", run_size=12_000), False), (dict(edition="Sprayed Edges", limited_words="only 10 copies per store"), False)])
def test_where_the_number_of_a_research_entry_may_stand(more, alerts):
    entry = dict(lane="book", title="The Glass Harbour", url="https://www.waterstones.com/book/the-glass-harbour/1", opens=f"{SOON}T15:00")
    assert drop_calendar.read_entry({**entry, **more}, NOW)["alerts"] is alerts


def test_a_release_has_a_day_and_no_closing_time(app, client):
    """The radar keeps the end of the release day in ``closes_at``; seen on the live page as "Out 18 Mar 2027, Closes Thu 18 Mar 23:59"."""
    with app.state.session_factory() as db:
        for n, days in (("new", 40), ("gone", -1)):
            day = NOW + timedelta(days=days)
            db.add(Raffle(id=n, title=f"Metro 2039 Collector's Edition {n}", source="radar", release_date=day.date().isoformat(), closes_at=day.replace(hour=23, minute=59), preorder_state="open", valuation_state="valued",
                          recommendation="enter", retail_price_gbp=259.95, est_profit_gbp=47.0, entry_url="https://www.game.co.uk/metro", told_to=",1,"))
        db.commit()
    found = cards(client.get("/drops?show=rnew,rgone").text)
    assert "Out " in found["rnew"] and "Closes" not in found["rnew"]
    assert "Released" in found["rgone"] and "Closed" not in found["rgone"]


# ---- 28 Dec 2026: the first real shoe drops on the page ----
SHOX = "Nike Shox R419 x Corteiz Men's Shoes IQ9951-002"
SHOX_IN_THE_APP = "Shox R419 x Corteiz | Nike Shox R419 x Corteiz | Men's Shoes"


def worn(n, title, days=2, hour="08:00", **more):
    return item(n, title, **{**dict(source="limited", lane="sneakers", artist="", shop="Nike", url=f"https://www.nike.com/gb/launch/{n}", price_gbp=174.99, pre_order=True,
                                    out_on=(NOW + timedelta(days=days)).astimezone(drop_board.LONDON).date().isoformat(), out_at=hour), **more})


def test_an_announced_shoe_goes_on_sale_and_is_no_pre_order(app, client):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX)])
    for address in ("/drops", "/drops?kind=coming"):
        card, = cards(client.get(address).text).values()
        said = words(card)
        assert re.search(r"On sale \w{3} \d+ \w{3} 08:00", said) and "Open shop page" in said and "Dispatch" not in said and "Pre-order" not in said, said


@pytest.mark.parametrize("days, hour, says, button", [(-1, "08:00", "Opened", "Buy"), (0, "", "On sale", "Open shop page"), (-1, "", "Opened", "Buy"), (40, "11:00", "On sale", "Open shop page")])
def test_and_after_its_hour_it_can_be_bought(app, client, days, hour, says, button):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX, days, hour)])
    said = words(next(iter(cards(client.get("/drops").text).values())))
    assert re.search(rf"\b{says} \w{{3}} \d+ \w{{3}}", said) and re.search(rf"\b{button}\b", said) and ("hour not known" in said) == (not hour) and "Dispatch" not in said and "wait" not in said, said


def test_a_shoe_with_two_pages_in_one_shop_is_one_card(app, client):
    numbers = drop_items.put(app.state.session_factory, [worn("thread/f9af3c23", SHOX_IN_THE_APP), worn("r/IQ9951-002", SHOX), worn("t/io8717-010", "Nike x Corteiz Men's Tracksuit Jacket IO8717-010", price_gbp=None, lane="streetwear"),
                                                         worn("t/io8719-010", "Nike x Corteiz Men's Tracksuit Bottoms IO8719-010", price_gbp=None, lane="streetwear")])
    drop_items.told(app.state.session_factory, [numbers["https://www.nike.com/gb/launch/thread/f9af3c23"]], me(app))
    page = client.get("/drops").text
    assert len(cards(page)) == 3 and "IQ9951-002" in page and "| Nike Shox" not in page


@pytest.mark.parametrize("other", [
    worn("r/IQ9951-100", "Nike Shox R419 x Corteiz Men's Shoes IQ9951-100"), worn("t/white", "Nike Shox R419 x Corteiz White Men's Shoes"), worn("t/later", SHOX_IN_THE_APP, days=9), worn("t/size", SHOX_IN_THE_APP, shop="size?")])
def test_another_colour_day_or_shop_keeps_its_own_card(app, client, other):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX), other])
    assert len(cards(client.get("/drops").text)) == 2


# ---- what the independent review of that found ----

@pytest.mark.parametrize("seen, days", [(12, 0), (26, 0), (30, 1)])
def test_a_shoe_announced_long_ago_is_not_gone_on_its_day(app, client, seen, days):
    """Nobody posts it again before it opens. From midnight of its day on it was "Not seen for a while, may have gone"."""
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX, days, "23:59")], now=datetime.now(timezone.utc) - timedelta(days=seen))
    said = words(next(iter(cards(client.get("/drops?kind=coming").text).values())))
    assert "On sale" in said and "Open shop page" in said and "may have gone" not in said


def test_colours_that_only_the_page_tells_apart_all_stay(app, client):
    drop_items.put(app.state.session_factory, [worn(f"{n}/", "Nike Air Max 95 x Corteiz") for n in ("111111", "222222", "333333")])
    assert len(cards(client.get("/drops").text)) == 3
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX), worn("thread/a", SHOX_IN_THE_APP), worn("thread/b", SHOX_IN_THE_APP)])
    assert len(cards(client.get("/drops").text)) == 5  # one of the two may be the other colour


def test_a_page_that_may_be_either_of_two_colours_stays(app, client):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX), worn("r/IQ9951-100", "Nike Shox R419 x Corteiz Men's Shoes IQ9951-100"), worn("thread/a", SHOX_IN_THE_APP)])
    assert len(cards(client.get("/drops").text)) == 3


def test_the_alerts_own_page_shows_the_shoe_once_too(app, client):
    numbers = drop_items.put(app.state.session_factory, [worn("thread/f9af3c23", SHOX_IN_THE_APP), worn("r/IQ9951-002", SHOX)])
    for number in numbers.values():
        assert list(cards(client.get(f"/drops?show=i{number}").text)) == [f"i{number}"]


def test_the_usual_hour_is_not_given_out_as_the_shops(app, client):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX, hour_said=False)])
    assert "08:00 (usual hour, not confirmed)" in words(next(iter(cards(client.get("/drops").text).values())))
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX)])  # a post that says nothing of it changes nothing
    assert "not confirmed" in client.get("/drops").text
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX, hour_said=True)])
    assert "not confirmed" not in client.get("/drops").text


def test_a_shoe_with_a_far_date_is_no_open_pre_order(app, client):
    drop_items.put(app.state.session_factory, [worn("r/IQ9951-002", SHOX, 65, edition="vault")])
    assert "pre-order" not in words(next(iter(cards(client.get("/drops").text).values()))).lower() and not cards(client.get("/drops?kind=vault").text)
