"""24 Dec 2026: the calendar of things that go on sale at a set time (services/drop_calendar.py). The pages here are short made-up
excerpts in the two shops' format, read on 24 Dec 2026."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Drop, User
from app.services import drop_calendar as dc
from app.services.drop_calendar import DropCalendar, _Unfit, drop_key, moment, read_entry, read_mattel, read_superrare, robots_allow, wanted_warhammer
from app.services.raffles import LONDON
from app.services.sources import save_switches, shops_paused, source_status

NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
SRG, MATTEL = "https://superraregames.com", "https://uk.creations.mattel.com"
ROBOTS = "# a note to assistants that is not for us\nUser-agent: *\nAllow: /\nDisallow: /cart/\nDisallow: /checkout\nDisallow: /*/*?*ls=\nDisallow: /recommendations/products\n"


def srg_page(button="2026-11-12 00:00", text="RELEASING 12TH NOVEMBER 2026, 6PM GMT", copies="4,000", most="2"):
    return (f'<html><script>var a = "RELEASING 1ST MAY 2020, 1AM GMT";</script><button data-release-date="{button}">Notify me</button>'
            f"<li>Release Date: <strong>12th November, 2026</strong></li><p>Maximum order: <strong>{most}</strong> per customer</p>"
            f"<ul><li>{copies} copies</li></ul><p><b>{text}</b></p><button data-release-date=\"\">Add</button><button data-release-date=\"2027-01-01 00:00\">Another game</button></html>")


def mattel_page(when="December 8 2026, 01:00:30 AM PDT", handle="hw-rlc-imaginary-gt", coming="true", text=""):
    return (f'<html><div data-handle="{handle}" class="card"><span>Hot Wheels</span><div data-coming-soon="{coming}" data-coming-soon-date="{when}"></div></div>'
            f"<p>{text}</p></html>")


def product(title="SRG#170: Paper Harbour (Switch)", tags=(), url=f"{SRG}/products/paper-harbour", **extra):
    return {"id": title, "title": title, "url": url, "price": 37.2, "image": "", "type": " ".join(["Game", *tags]), "published": "", **extra}


def listed(title, handle, n, price="37.20", tags=(), published="2026-11-04T17:00:00+00:00"):
    return {"id": n, "title": title, "handle": handle, "product_type": "Game", "tags": list(tags), "published_at": published, "images": [{"src": "https://cdn.shopify.com/a.jpg"}],
            "variants": [{"id": n * 10, "title": "Default Title", "price": price, "compare_at_price": None, "available": False}]}


# ---- reading the pages ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("page,at,stated", [
    (srg_page(), "2026-11-12T18:00", True),
    (srg_page(text="RELEASE DATE: 12TH NOVEMBER 2026, 5:30PM GMT"), "2026-11-12T17:30", True),
    (srg_page(button="2027-07-08 00:00", text="Releasing 8th July 2027, 6PM GMT"), "2027-07-08T18:00", True),  # they write GMT in summer too, and mean the clock on the wall
    (srg_page(text="RELEASING 12TH NOVEMBER 2026"), "2026-11-12T18:00", False),  # no hour on the page: the usual one, and it says so
    (srg_page(text="RELEASING 5TH NOVEMBER 2026, 3PM GMT"), "2026-11-12T18:00", False),  # the button was moved and the text was not
    (srg_page(text="RELEASING 12TH NOVEMBER 2026, 1PM EST"), "2026-11-12T18:00", False),
    (srg_page(button=""), "2026-11-12T18:00", True),  # the text is all there is
    (srg_page(button="soon"), "2026-11-12T18:00", True),
    (srg_page(text="RELEASING 12TH NOVEMBER 2026, 99PM GMT"), "2026-11-12T18:00", False),
])
def test_a_super_rare_page_gives_day_hour_copies_and_limit(page, at, stated):
    opening = read_superrare(page, product())
    assert (opening.at, opening.stated, opening.run_size, opening.per_customer) == (at, stated, 4000, 2)


def test_a_super_rare_page_without_a_date_gives_nothing():
    assert read_superrare("<html><button data-release-date=\"\">Add</button><p>In stock now</p></html>", product()) is None
    assert read_superrare('<button data-release-date=""><p>RELEASING 41ST NOVEMBER 2026, 6PM GMT</p>', product()) is None
    opening = read_superrare('<button data-release-date="2026-11-12 00:00">', product())
    assert (opening.run_size, opening.per_customer) == (None, None)  # not said, not guessed


@pytest.mark.parametrize("when,at,stated", [
    ("December 8 2026, 01:00:30 AM PDT", "2026-12-08T09:00", True),  # they write PDT in December too; the UK shop said 9:00
    ("July 14 2027, 09:00:00 AM PDT", "2027-07-14T17:00", True),
    # America changes its clocks two to three weeks before us in spring and a week after us in autumn: seven hours, not eight
    ("March 13 2027, 09:00:00 AM PST", "2027-03-13T17:00", True), ("March 16 2027, 09:00:00 AM PDT", "2027-03-16T16:00", True), ("March 30 2027, 09:00:00 AM PDT", "2027-03-30T17:00", True),
    ("October 30 2027, 09:00:00 AM PDT", "2027-10-30T17:00", True), ("November 2 2027, 09:00:00 AM PDT", "2027-11-02T16:00", True), ("November 9 2027, 09:00:00 AM PST", "2027-11-09T17:00", True),
    ("December 8 2026, 05:00:00 PM PST", "2026-12-09T01:00", True),  # the next day here
    ("December 8 2026, 09:00:00 AM GMT", "2026-12-08T09:00", True),
    ("December 8 2026, 09:00:00 AM CET", "2026-12-08", False), ("December 8 2026, 09:00:00 AM", "2026-12-08", False),  # whose nine o'clock?
])
def test_mattels_pacific_time_becomes_uk_time(when, at, stated):
    opening = read_mattel(mattel_page(when), product(tags=["brand_RLC", "limit_2"]))
    assert (opening.at, opening.stated, opening.per_customer) == (at, stated, 2)


def test_a_mattel_page_without_an_hour_gives_the_day_and_one_with_nothing_gives_nothing():
    car = product(url=f"{MATTEL}/products/hw-rlc-imaginary-gt", tags=["max_per_order_10"])
    assert read_mattel("<p>Launches <b>December 8, 2026</b></p>", car) == dc.Opening("2026-12-08", False, None, 10)
    assert read_mattel("<p>In stock</p>", car) is None and read_mattel(mattel_page("not a date at all"), car) is None
    # two products on the page are coming: only this one's date counts
    both = mattel_page("December 1 2026, 01:00:00 AM PST", handle="another-car") + mattel_page()
    assert read_mattel(both, car).at == "2026-12-08T09:00"
    assert read_mattel(both, {**car, "url": f"{MATTEL}/products/third-car"}) is None


@pytest.mark.parametrize("title,wanted", [
    ("SRG#164: Paper Harbour (Switch)", True), ("SRG# 107/108: Two Lamps Double Pack", True), ("PS5#31 - Night Orchard (PS5)", True), ("PS5 #22: Night Orchard (PS5)", True),
    ("Sw2#02: Night Orchard", True), ("[Special Edition] SE#03: Night Orchard", True), ("[Deluxe Edition] DE#10: Night Orchard", True), ("[Collector's Edition] CE#6: Night Orchard", True),
    ("[Steelbook] SRG#88: Night Orchard (Switch)", True),
    ("[Steelbook Case] SRG#100: Night Orchard (Switch)", False), ("TC#164: Night Orchard - Trading Card Booster Pack", False), ("SW2 TC#04: Night Orchard - Trading Card Pack", False),
    ("MTC#48: A, B, C - Trading Card Bundle", False), ("PB#49: A, B, C (Switch)", False), ("[Special Edition] SW2 PB#02: A & B", False), ("PS5 Bundle #8: A & B (PS5)", False),
    ("PS5#23: Night Orchard (PS5) [REPRINT]", False), ("UNSEALED [Deluxe Edition] DE#4: Night Orchard (Switch)", False), ("Super Rare Mystery Box (2026)", False),
    ("Super Rare Club Membership (2027)", False), ("Night Orchard (Deluxe Double Vinyl)", False), ("Night Orchard Switch Thumb Grips", False),
])
def test_only_the_numbered_games_are_wanted(title, wanted):
    assert dc.wants_superrare(product(title)) is wanted


@pytest.mark.parametrize("title,tags,wanted,lane", [
    ("Hot Wheels RLC Exclusive Imaginary GT", ["brand_RLC", "limit_2"], True, "diecast"), ("RLC Exclusive Imaginary Van", [], True, "diecast"),
    ("Hot Wheels Elite 64 Imaginary Coupe", ["max_per_order_10"], True, "diecast"), ("Monster High Skullector Nobody Doll", ["limit_2"], True, "doll"),
    ("Monster High Moonlight Doll", ["limit_2"], True, "doll"), ("Hot Wheels Film Night Van", ["limit_1"], True, "diecast"),
    ("Masters of the Universe Origins Nobody Figure", [], False, "collectible"), ("Hot Wheels R/C 1:64 Rally", ["max_per_order_2"], False, "diecast"),
    ("Barbie Signature Nobody Doll", ["max_per_order_10"], False, "doll"), ("1-Year RLC Digital Membership", ["brand_RLC", "limit_1"], False, "diecast"),
    ("Hot Wheels Transformer", ["limit_20"], False, "diecast"),
])
def test_which_mattel_lines_are_wanted(title, tags, wanted, lane):
    assert dc.wants_mattel(product(title, tags)) is wanted and dc._mattel_lane(title) == lane


# ---- robots.txt -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("robots,path,allowed", [
    (ROBOTS, "/products.json?limit=50", True), (ROBOTS, "/products/a", True), (ROBOTS, "/cart/1:1", False), (ROBOTS, "/collections/a?b=1&ls=2", False),
    ("User-agent: *\nDisallow: /products.json", "/products.json?limit=50", False), ("User-agent: *\nDisallow: /", "/products/a", False),
    ("User-agent: *\nDisallow: /*.json$", "/products.json?limit=50", True), ("User-agent: *\nDisallow: /*.json$", "/products.json", False),
    ("User-agent: *\nDisallow: /products/\nAllow: /products/", "/products/a", True),  # as long as each other: allowed
    ("User-agent: *\nDisallow:", "/products/a", True), ("User-agent: OtherBot\nDisallow: /", "/products/a", True),
    ("User-agent: OtherBot\nUser-agent: Shop-Stock-Reader\nDisallow: /\n\nUser-agent: *\nAllow: /", "/products/a", False),  # our own group counts, not the one for all
    ("User-agent: Shop-Stock-Reader\nAllow: /\n\nUser-agent: *\nDisallow: /", "/products/a", True),
    ("<html><title>Just a moment...</title></html>", "/products/a", False), ("", "/products/a", False),  # no robots.txt: nothing is allowed
    # a byte-order mark before the first line, also one that was read as three letters; our name as the app sends it; letters written as codes
    ("\ufeffUser-agent: *\nDisallow: /\n\nUser-agent: OtherBot\nDisallow: /cart", "/products/a", False),
    ("\u00ef\u00bb\u00bfUser-agent: *\nDisallow: /\n\nUser-agent: OtherBot\nDisallow: /cart", "/products/a", False),
    ("User-agent: shop-stock-reader/1.0\nDisallow: /\n\nUser-agent: *\nAllow: /", "/products/a", False),
    ("User-agent: shop-stock-reader-pro\nDisallow: /\n\nUser-agent: *\nAllow: /", "/products/a", True),  # somebody else
    ("User-agent: *\nDisallow: /products/%61", "/products/abc", False), ("User-agent: *\nDisallow: /products/a b", "/products/a%20b", False),
    ("User-agent: *\nAllow: /%70%72%6f/\nDisallow: /pro/abc", "/pro/abcd", False),  # and codes do not make a rule longer
])
def test_what_robots_txt_lets_us_read(robots, path, allowed):
    assert robots_allow(robots, SRG + path) is allowed


# ---- the world: two shops, a clock and a phone ------------------------------------------------------------------
class World:
    def __init__(self, app, tmp_path):
        self.app, self.now, self.asked, self.told, self.reached = app, NOW, [], [], True
        app.state.settings.version_file_path = str(tmp_path / "version.json")
        self.shops = {"superraregames.com": {"/robots.txt": ROBOTS, "/products.json": []}, "uk.creations.mattel.com": {"/robots.txt": ROBOTS, "/products.json": []}}
        self.calendar = self.fresh()
        with app.state.session_factory() as db:
            self.user = db.execute(select(User.id)).scalars().first()

    def fresh(self) -> DropCalendar:
        """As after a restart: the same database and file, another object."""
        async def notify(user_id, title, body, drops):
            self.told.append((title, body, drops))
            return self.reached

        client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        self.calendar = DropCalendar(self.app.state.settings, self.app.state.session_factory, notify, http_client=client, now=lambda: self.now)
        return self.calendar

    def answer(self, request):
        self.asked.append((self.now, request))
        body = self.shops[request.url.host].get(request.url.path, 404)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, json={"products": body}) if isinstance(body, list) else httpx.Response(200, text=body)

    def paths(self, host="superraregames.com"):
        return [r.url.path for _, r in self.asked if r.url.host == host]

    def run(self, minutes: int, tell=False):
        """The app's two loops, minute by minute (every five minutes when it is about days)."""
        every = 5 if minutes >= 24 * 60 else 1

        async def go():
            for _ in range(minutes // every):
                if tell:
                    await self.calendar.tell()
                await self.calendar.step()
                self.now += timedelta(minutes=every)
        asyncio.run(go())

    def tell(self, at: str = "") -> list:
        """What is sent at this UK time."""
        if at:
            self.now = datetime.fromisoformat(at).replace(tzinfo=LONDON).astimezone(timezone.utc)
        before = len(self.told)
        asyncio.run(self.calendar.tell())
        return self.told[before:]

    def add(self, title="Paper Harbour", opens="2026-11-12T18:00", **extra):
        found = {"key": drop_key("game", title), "lane": "game", "title": title, "edition": "", "shop": "Super Rare Games", "url": f"{SRG}/products/{title.lower().replace(' ', '-')}",
                 "image": "", "price_gbp": 37.2, "opens_at_uk": opens, "time_stated": True, "run_size": 4000, "per_customer": 2, "members_only": False, "alerts": True, "source": "superrare"}
        return self.calendar.put({**found, **extra})

    def rows(self) -> list[Drop]:
        with self.app.state.session_factory() as db:
            return list(db.execute(select(Drop).order_by(Drop.id)).scalars())


@pytest.fixture()
def world(app, tmp_path):
    return World(app, tmp_path)


@pytest.fixture()
def app(test_settings):
    from app.main import create_app
    from app.services.worker import get_or_create_runtime_settings

    app = create_app(test_settings)
    with app.state.session_factory() as db:
        for user in db.execute(select(User)).scalars().all():
            get_or_create_runtime_settings(db, test_settings, user.id)
    return app


# ---- reading the shops ----------------------------------------------------------------------------------------
def test_a_new_game_is_found_with_its_hour_and_price(world):
    world.shops["superraregames.com"] |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1), listed("TC#170: Paper Harbour - Trading Card Booster Pack", "tc-170", 2, "3.30")],
                                          "/products/paper-harbour": srg_page()}
    world.run(60)
    assert world.paths() == ["/robots.txt", "/products.json", "/products/paper-harbour"]  # robots.txt first, and the card pack's page never
    row, = world.rows()
    assert (row.title, row.opens_at_uk, row.time_stated, row.price_gbp, row.run_size, row.per_customer) == ("SRG#170: Paper Harbour (Switch)", "2026-11-12T18:00", True, 37.2, 4000, 2)
    assert (row.lane, row.shop, row.source, row.url, row.image) == ("game", "Super Rare Games", "superrare", f"{SRG}/products/paper-harbour", "https://cdn.shopify.com/a.jpg")
    ask = world.asked[0][1]
    assert ask.headers["user-agent"] == dc.USER_AGENT and "resell" not in dc.USER_AGENT and "@" not in dc.USER_AGENT


def test_a_members_car_says_so(world):
    world.shops["uk.creations.mattel.com"] |= {"/products.json": [listed("Hot Wheels RLC Exclusive Imaginary GT", "hw-rlc-imaginary-gt", 1, "37.00", ["brand_RLC", "limit_2"])],
                                               "/products/hw-rlc-imaginary-gt": mattel_page()}
    world.run(40)
    row, = world.rows()
    assert (row.opens_at_uk, row.members_only, row.lane, row.per_customer, row.shop) == ("2026-12-08T09:00", True, "diecast", 2, "Mattel Creations")
    (_, body, _), = world.tell("2026-12-07T18:00")
    assert "members only, needs the RLC membership" in body


def test_one_list_and_five_pages_an_hour_spread_out(world):
    games = {f"game-{n}": listed(f"SRG#{170 + n}: Imaginary {n} (Switch)", f"game-{n}", n) for n in range(1, 8)}
    world.shops["superraregames.com"] |= {"/products.json": list(games.values()), **{f"/products/{h}": srg_page() for h in games}}
    world.run(58)
    paths = world.paths()
    assert paths[:2] == ["/robots.txt", "/products.json"] and len(paths) == 7  # and five pages
    world.run(60 * 23)
    paths, times = world.paths(), [at for at, r in world.asked if r.url.host == "superraregames.com"]
    assert min(b - a for a, b in zip(times, times[1:])) >= timedelta(minutes=8)
    assert paths.count("/robots.txt") == 1 and 23 <= paths.count("/products.json") <= 24
    assert all(paths.count(f"/products/{h}") == 1 for h in games) and len(world.rows()) == 7  # each page once
    world.run(60)
    assert world.paths().count("/robots.txt") == 2  # and again after a day


def test_what_is_in_the_shop_already_is_no_drop(world):
    """published_at says when the page went up, not when the sale opens."""
    world.shops["superraregames.com"] |= {
        "/products.json": [listed("SRG#150: Old Harbour (Switch)", "old", 1, published="2026-09-01T17:00:00+00:00"), listed("SRG#169: Last Harbour (Switch)", "last", 2),
                           listed("SRG#168: No Date (Switch)", "none", 3)],
        "/products/last": srg_page("2026-10-29 00:00", "RELEASING 29TH OCTOBER 2026, 6PM GMT"), "/products/none": "<p>In stock</p>"}
    world.run(60 * 5)
    assert not world.rows() and "/products/old" not in world.paths()
    assert world.paths().count("/products/last") == world.paths().count("/products/none") == 1


def test_a_page_that_says_coming_without_a_date_is_looked_at_again(world):
    shop = world.shops["uk.creations.mattel.com"]
    shop |= {"/products.json": [listed("Hot Wheels Elite 64 Imaginary Coupe", "coupe", 1)], "/products/coupe": '<div data-coming-soon="true" data-coming-soon-date=""></div>'}
    world.run(60 * 23)
    assert world.paths("uk.creations.mattel.com").count("/products/coupe") == 1 and not world.rows()
    shop["/products/coupe"] = mattel_page(handle="coupe")
    world.run(60 * 3)
    assert [r.opens_at_uk for r in world.rows()] == ["2026-12-08T09:00"]


def test_the_page_is_read_again_the_day_before_and_a_moved_date_is_told_once_more(world):
    shop = world.shops["superraregames.com"]
    shop |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": srg_page()}
    world.run(60 * 24 * 5, tell=True)  # until the 10th, noon
    assert len(world.told) == 1 and world.paths().count("/products/paper-harbour") == 1
    shop["/products/paper-harbour"] = srg_page("2026-11-13 00:00", "RELEASING 13TH NOVEMBER 2026, 5PM GMT")
    world.run(60 * 14, tell=True)
    row, = world.rows()
    assert row.opens_at_uk == "2026-11-13T17:00" and world.paths().count("/products/paper-harbour") == 2
    assert [t for t, _, _ in world.told][1:] == ["NEW TIME FRI 13 NOV 17:00: SRG#170: Paper Harbour (Switch) - £37.20"] and "it was Thu 12 Nov 18:00" in world.told[1][1]
    world.run(60 * 24 * 4, tell=True)
    assert len(world.told) == 3 and world.told[2][0].startswith("OPENS AT 17:00")
    assert world.paths().count("/products/paper-harbour") == 3  # the day before the new date


def test_a_page_the_shop_takes_down_takes_the_drop_with_it(world):
    shop = world.shops["superraregames.com"]
    shop |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": srg_page()}
    world.run(60)
    del shop["/products/paper-harbour"]
    world.run(60 * 24 * 6)
    assert not world.rows()


def test_a_second_sale_on_an_old_page_is_checked_once(world):
    world.shops["superraregames.com"]["/products/harbour"] = "<p>nothing about a date</p>"
    world.add("Paper Harbour", opens="2026-11-01T18:00", url=f"{SRG}/products/harbour")
    world.add("Paper Harbour, second printing", opens="2026-11-07T18:00", url=f"{SRG}/products/harbour")
    world.run(60 * 24 * 2)
    assert len(world.rows()) == 2 and world.paths().count("/products/harbour") == 1


def test_errors_are_tried_three_times_an_hour_apart(world):
    world.shops["superraregames.com"] |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": 503}
    world.run(60 * 8)
    assert world.paths().count("/products/paper-harbour") == 3 and not world.rows()
    world.shops["superraregames.com"]["/products.json"] = "<html>not a list"
    world.run(120)
    assert world.calendar.status()["shops"]["Super Rare Games"]["last_error"] == "not a product list"


def test_a_shop_that_says_slow_down_is_left_alone_longer_each_time(world):
    shop = world.shops["superraregames.com"]
    shop["/products.json"] = 429
    pauses = []
    for _ in range(3):
        while not world.calendar.paused().get("drop_superrare_enabled"):
            world.run(1)
        pauses.append(round((world.calendar.paused()["drop_superrare_enabled"] - world.now.timestamp()) / 60))
        assert world.calendar.resting_hosts() == {"superraregames.com"}
        world.now += timedelta(minutes=pauses[-1] + 1)
    assert pauses == [54, 109, 219]
    shop["/products.json"] = httpx.Response(429, headers={"Retry-After": "172800"})  # they name two days: two days it is
    world.run(10)
    asked = len(world.paths())
    world.run(60 * 47)
    assert len(world.paths()) == asked
    shop["/products.json"] = []
    world.run(120)
    assert world.calendar.state["superrare"]["slow_downs"] == 0 and not world.calendar.paused()


@pytest.mark.parametrize("status", [401, 403, 430, 451])
@pytest.mark.parametrize("where", ["/robots.txt", "/products.json", "/products/paper-harbour"])
def test_a_refusal_is_final_for_a_day_also_after_a_restart(world, status, where):
    world.shops["superraregames.com"] |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": srg_page(), where: status}
    world.run(60)
    asked = world.paths()
    assert asked[-1] == where and asked.count(where) == 1
    world.fresh()
    world.run(60 * 22)
    assert world.paths() == asked and "refused" in world.calendar.status()["shops"]["Super Rare Games"]["last_error"]
    assert "/products.json" in world.paths("uk.creations.mattel.com")  # the other shop goes on
    if where == "/products/paper-harbour":  # and the page is not forgotten
        world.shops["superraregames.com"][where] = srg_page()
        world.run(60 * 4)
        assert len(world.rows()) == 1


@pytest.mark.parametrize("robots,reads", [
    ("User-agent: *\nDisallow: /products.json", ["/robots.txt"]), ("User-agent: shop-stock-reader\nDisallow: /", ["/robots.txt"]),
    ("User-agent: *\nDisallow: /products/", ["/robots.txt", "/products.json"]),
    ("\ufeffUser-agent: *\nDisallow: /\n\nUser-agent: OtherBot\nDisallow: /cart", ["/robots.txt"]), ("User-agent: shop-stock-reader/1.0\nDisallow: /", ["/robots.txt"]),
    ("<html>Checking your browser</html>", ["/robots.txt"]), (404, ["/robots.txt"]), (500, ["/robots.txt"]), (httpx.Response(301, headers={"Location": "https://other.example/"}), ["/robots.txt"]),
])
def test_nothing_is_read_that_robots_txt_closes(world, robots, reads):
    world.shops["superraregames.com"] |= {"/robots.txt": robots, "/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": srg_page()}
    world.run(58)
    assert world.paths() == reads and world.calendar.status()["shops"]["Super Rare Games"]["last_error"]


def test_a_shop_that_closes_its_list_later_is_obeyed_the_same_day(world):
    world.run(60 * 24)
    world.shops["superraregames.com"]["/robots.txt"] = "User-agent: *\nDisallow: /"
    world.run(10)
    asked = len(world.paths())
    world.run(60 * 12)
    assert len(world.paths()) == asked


def test_a_product_address_that_leads_elsewhere_is_not_opened(world):
    world.shops["superraregames.com"]["/products.json"] = [listed("SRG#170: A", "../cart", 1), listed("SRG#171: B", "b?ls=1", 2), listed("SRG#172: C", "c/../../checkout", 3)]
    world.run(120)
    assert set(world.paths()) == {"/robots.txt", "/products.json"}


def test_restarts_do_not_make_more_reads(world):
    world.shops["superraregames.com"] |= {"/products.json": [listed(f"SRG#{n}: Imaginary {n} (Switch)", f"g{n}", n) for n in range(1, 4)], **{f"/products/g{n}": srg_page() for n in range(1, 4)}}
    for _ in range(30):
        world.run(2)
        world.fresh()
    times = [at for at, r in world.asked if r.url.host == "superraregames.com"]
    assert len(times) <= 8 and min(b - a for a, b in zip(times, times[1:])) >= timedelta(minutes=8)


def test_a_damaged_state_file_only_means_starting_afresh(world):
    for text in ("{", "[]", '{"superrare": {"list_at": "x", "waiting": [], "seen": 5}, "mattel": 3}'):
        world.calendar.path.write_text(text)
        assert world.fresh().state["superrare"]["waiting"] == {}
    world.run(20)
    assert world.paths() == ["/robots.txt", "/products.json"]


def test_a_page_built_to_hang_the_reader_does_not():
    began = time.monotonic()
    for page in ("<script" * 140_000, "<" * 1_000_000, "<li>" + " " * 900_000, "Maximum order:" + " " * 900_000, "Maximum order:<strong>" * 40_000, "RELEASING 1 " * 80_000, 'data-coming-soon-date="' * 40_000):
        read_superrare(page, product())
        read_mattel(page, product())
    robots_allow("User-agent: a\n" * 40_000 + "Disallow: /*a*b*c*d\n" * 40_000, SRG + "/products/" + "a" * 300)
    assert time.monotonic() - began < 8


# ---- the clock ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("opens,utc", [
    ("2027-03-27T18:00", "2027-03-27T18:00"), ("2027-03-28T18:00", "2027-03-28T17:00"),  # the clocks went forward that night
    ("2027-10-30T18:00", "2027-10-30T17:00"), ("2027-10-31T18:00", "2027-10-31T18:00"),
    ("2027-07-01", "2027-07-01T07:00"),  # a day without an hour starts at eight
])
def test_uk_wall_time_is_the_right_moment_on_both_sides_of_a_clock_change(opens, utc):
    assert moment(opens) == datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("day", ["2027-03-28", "2027-10-31"])
def test_the_messages_are_on_time_when_the_clocks_change(world, day):
    """Seen the week before, in the other time: still 18:00 on the wall, and the evening before is 18:00 on the wall too."""
    world.now = datetime.fromisoformat(f"{day}T12:00+00:00") - timedelta(days=30)
    world.add(opens=f"{day}T18:00")
    eve = (datetime.fromisoformat(day) - timedelta(days=1)).date()
    assert not world.tell(f"{eve}T17:59") and len(world.tell(f"{eve}T18:00")) == 1
    assert not world.tell(f"{day}T17:44") and world.tell(f"{day}T17:45")[0][0].startswith("OPENS AT 18:00")


# ---- telling --------------------------------------------------------------------------------------------------
def test_a_drop_is_told_twice_and_no_more(world):
    world.add()
    (title, body, drops), = world.tell()
    assert title == "OPENS THU 12 NOV 18:00: Paper Harbour - £37.20" and len(drops) == 1
    assert "Goes on sale Thu 12 Nov 18:00 UK time at Super Rare Games" in body and "£37.20 · 4,000 copies · 2 per customer" in body
    assert "Resale value not checked" in body and "HIGH PRIORITY" not in title + body and "profit" not in (title + body).lower()
    for at in ("2026-11-05T12:01", "2026-11-11T18:00", "2026-11-12T12:00", "2026-11-12T17:44"):
        assert not world.tell(at)
    (title, body, _), = world.tell("2026-11-12T17:45")
    assert title == "OPENS AT 18:00: Paper Harbour - £37.20"
    for at in ("2026-11-12T17:46", "2026-11-12T18:00", "2026-11-12T18:20", "2026-11-13T09:00"):
        assert not world.tell(at)


def test_a_restart_repeats_nothing(world):
    world.add()
    assert len(world.tell()) == 1
    world.fresh()
    assert not world.tell() and len(world.tell("2026-11-12T17:50")) == 1
    world.fresh()
    assert not world.tell("2026-11-12T17:51")


def test_it_is_written_down_before_it_is_sent(world):
    """A restart in the middle of sending: better one message missing than the same one twice."""
    world.add()

    async def stopped(user_id, title, body, url):
        assert world.rows()[0].told_for == "2026-11-12T18:00"
        raise asyncio.CancelledError

    world.calendar.notify = stopped
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(world.calendar.tell())
    world.fresh()
    assert not world.tell()


def test_nothing_is_sent_late(world):
    world.add()
    assert world.tell("2026-11-12T18:20")[0][0].startswith("OPEN SINCE 18:00")  # the app was down when it opened
    world.add("Night Orchard")
    assert not world.tell("2026-11-12T18:31") and not world.tell("2026-11-12T23:00")


def test_one_that_opens_within_two_hours_gets_the_last_message_only(world):
    world.add(opens="2026-11-05T13:30")
    assert not world.tell() and not world.tell("2026-11-05T13:14") and len(world.tell("2026-11-05T13:15")) == 1


def test_far_off_ones_wait_for_the_evening_before(world):
    world.add(opens="2027-01-20T18:00")
    assert not world.tell() and not world.tell("2027-01-19T17:59")
    assert len(world.tell("2027-01-19T18:00")) == 1 and not world.tell("2027-01-19T18:01")


def test_several_at_once_are_one_message(world):
    for n in range(10):
        world.add(f"Harbour {n}", opens=f"2026-11-{12 + n}T18:00", time_stated=n > 0)
    (title, body, drops), = world.tell()
    assert title == "10 DROPS COMING, THE FIRST THU 12 NOV 18:00" and len(set(drops)) == 10
    assert "Thu 12 Nov 18:00 (usual hour): Harbour 0, £37.20, 4,000 copies" in body and "and 2 more" in body and body.count("\n") == 9
    world.add("Harbour 0b")
    (title, _, _), = world.tell("2026-11-12T17:45")
    assert title == "2 DROPS OPEN AT 18:00"


def test_editions_whose_pages_are_still_to_be_read_are_waited_for(world):
    games = [("SRG#170: Paper Harbour (Switch)", "a"), ("PS5#40: Paper Harbour (PS5)", "b"), ("[Deluxe Edition] DE#11: Paper Harbour (Switch)", "c")]
    world.shops["superraregames.com"] |= {"/products.json": [listed(t, h, n) for n, (t, h) in enumerate(games, 1)], **{f"/products/{h}": srg_page() for _, h in games}}
    world.run(90, tell=True)
    assert [t for t, _, _ in world.told] == ["3 DROPS COMING, THE FIRST THU 12 NOV 18:00"]


def test_an_hour_moved_after_the_last_message_is_told_again(world):
    world.add()
    world.tell()
    assert len(world.tell("2026-11-12T17:45")) == 1
    assert world.add(opens="2026-11-12T19:00") == "moved"
    assert not world.tell("2026-11-12T17:50")  # it opens within two hours: the message just before it is enough
    assert world.tell("2026-11-12T18:45")[0][0].startswith("OPENS AT 19:00")


def test_the_same_time_said_with_more_certainty_is_no_news(world):
    world.add(time_stated=False)
    assert "usual hour" in world.tell()[0][1]
    assert world.add() == "same" and not world.tell() and world.rows()[0].time_stated
    assert world.add(opens="2026-11-12", time_stated=False, price_gbp=None, run_size=None) == "same"  # a list that does not know the hour undoes nothing
    row, = world.rows()
    assert (row.opens_at_uk, row.time_stated, row.price_gbp, row.run_size) == ("2026-11-12T18:00", True, 37.2, 4000)


def test_a_day_without_an_hour_is_told_in_the_morning(world):
    world.add(opens="2026-11-12", time_stated=False)
    assert "The hour is not known" in world.tell()[0][1]
    assert not world.tell("2026-11-12T07:59")
    assert world.tell("2026-11-12T08:00")[0][0].startswith("OPENS TODAY") and not world.tell("2026-11-12T08:01")
    world.add("Night Orchard", opens="2026-11-12", time_stated=False)
    assert not world.tell("2026-11-12T12:00")


def test_a_message_that_reached_no_phone_is_tried_again(world):
    world.add()
    world.reached = False
    assert len(world.tell()) == 1 and world.rows()[0].told_for == ""
    world.now += timedelta(minutes=1)
    assert not world.tell()  # not every minute
    world.now += timedelta(minutes=5)
    world.reached = True
    assert len(world.tell()) == 1
    world.now += timedelta(minutes=30)
    assert not world.tell()


def test_only_who_has_alerts_on_and_has_not_muted_it(world):
    from app.services.worker import get_or_create_runtime_settings

    app = world.app
    world.add()
    world.calendar.muted = lambda user_id, title, url: "Harbour" in title
    assert not world.tell()
    world.calendar.muted = lambda user_id, title, url: False
    world.add("Night Orchard")
    with app.state.session_factory() as db:
        for user in db.execute(select(User)).scalars().all():
            get_or_create_runtime_settings(db, app.state.settings, user.id).notify_high_roi = False
        db.commit()
    assert not world.tell()
    with app.state.session_factory() as db:
        get_or_create_runtime_settings(db, app.state.settings, world.user).notify_high_roi = True
        db.commit()
    world.now += timedelta(minutes=10)
    assert len(world.tell()) == 1


def test_what_is_only_shown_is_never_told_and_a_switch_silences_its_source(world):
    world.add(alerts=False)
    world.add("Night Orchard", source="mattel")
    world.app.state.settings.drop_mattel_enabled = False
    assert not world.tell() and not world.tell("2026-11-12T17:45")
    assert [i["name"] for i in world.calendar.coming()] == ["Paper Harbour"]
    world.run(30)
    assert not world.paths("uk.creations.mattel.com") and world.paths()


# ---- the research list ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,kind,verdict", [
    ("Fire Caste Special Edition", "book", "alert"), ("Bjorn: The Fell-Handed (Limited)", "book", "alert"), ("The Horus Heresy: Era of Ruin Legacy Edition", "", "alert"),
    ("Black Library: Night Lords Premium Edition", "", "alert"), ("Ashes of Nowhere Collector’s Edition", "novel", "alert"),
    ("Warhammer 40,000 Battleforce: Blood Angels", "", "show"), ("Emperor's Children Army Set", "miniatures", "show"), ("Christmas Battle Group: Skaven", "box", "show"),
    ("Kill Team: Tomb World box, while stocks last", "", "show"), ("Fire Caste Special Edition", "", "show"),  # nobody said that it is a book
    ("Fire Caste (Hardback)", "book", ""), ("Gaunt's Ghosts Omnibus", "book", ""), ("Codex: Space Marines Collector's Edition", "book", ""), ("Battletome: Skaven Limited Edition", "book", ""),
    ("Necromunda Core Rulebook Special Edition", "book", ""), ("Combat Patrol: Orks", "box", ""), ("Citadel Paint Set, limited", "paint", ""), ("Orks Dice Set, while stocks last", "dice", ""),
    ("Datasheet Cards: Orks (Limited)", "cards", ""), ("Made to Order: Eisenhorn Special Edition", "book", ""), ("Eisenhorn Special Edition, print on demand", "book", ""),
    ("Intercessors", "miniatures", ""), ("Commissar Limited Edition miniature", "miniature", ""), ("Spearhead: Skaven box", "box", ""), ("Christmas Jumper", "clothes", ""), ("", "", ""),
])
def test_what_counts_of_games_workshops_releases(title, kind, verdict):
    assert wanted_warhammer(title, kind) == verdict


ENTRY = {"lane": "warhammer", "kind": "book", "title": "Fire Caste", "edition": "Special Edition", "opens": "2026-12-30", "price_gbp": None, "url": "", "limited_words": "while stocks last"}
XMAS = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("change,opens,stated", [
    ({}, "2026-12-30T15:00", False),  # a Wednesday
    ({"opens": "2026-12-30T14:00"}, "2026-12-30T14:00", True), ({"opens": "2026-12-30T14:00", "time_stated": False}, "2026-12-30T14:00", False),
    ({"opens": "2027-01-02"}, "2027-01-02T10:00", False), ({"opens": "2027-01-02", "title": "Orks Army Set", "edition": "", "kind": "box"}, "2027-01-02T10:00", False),  # Saturdays
    ({"opens": "2026-12-31"}, "2026-12-31", False),  # a Thursday: nobody knows
    ({"opens": "2026-12-30", "title": "Orks Army Set", "edition": "", "kind": "box"}, "2026-12-30", False),
    ({"opens": "2026-12-30T15:00:00Z"}, "2026-12-30T15:00", True), ({"opens": "2027-04-01T15:00:00Z"}, "2027-04-01T16:00", True), ({"opens": "2026-12-30T10:00-05:00"}, "2026-12-30T15:00", True),
    ({"opens": "2026-12-30T00:00"}, "2026-12-30T15:00", False),  # midnight: an hour nobody filled in
    ({"lane": "game", "opens": "2026-12-30", "title": "Paper Harbour"}, "2026-12-30", False),
])
def test_an_hour_nobody_stated_is_the_usual_one_and_says_so(change, opens, stated):
    entry = read_entry({**ENTRY, **change}, XMAS)
    assert (entry["opens_at_uk"], entry["time_stated"]) == (opens, stated)


def test_where_a_warhammer_entry_leads():
    entry = read_entry(ENTRY, XMAS)
    assert (entry["url"], entry["shop"], entry["alerts"]) == ("https://www.warhammer.com/en-GB/home", "Warhammer", True)
    entry = read_entry({**ENTRY, "url": "https://www.warhammer-community.com/en-gb/articles/abc/"}, XMAS)
    assert entry["alerts"] and entry["shop"] == "Warhammer" and "articles" in entry["url"]
    assert not read_entry({**ENTRY, "url": "https://unheard-of-books.example/fire-caste"}, XMAS)["alerts"]  # shown by its address, but nobody is sent there in a hurry
    assert read_entry({**ENTRY, "url": "https://unheard-of-books.example/fire-caste"}, XMAS)["shop"] == "unheard-of-books.example"


@pytest.mark.parametrize("change,why", [
    ({"title": "Fire Caste <script>alert(1)</script>"}, "title"), ({"title": "Fire Caste https://bad.example"}, "title"), ({"title": "x" * 201}, "title"), ({"title": ""}, "title"),
    ({"title": None}, "title"), ({"title": ["Fire Caste"]}, "title"), ({"edition": {"a": 1}}, "edition"), ({"edition": "e" * 81}, "edition"), ({"limited_words": "see www.bad.example"}, "limited_words"),
    ({"lane": "footwear"}, "lane"), ({"lane": ["book"]}, "lane"), ({"lane": None}, "lane"),
    ({"url": "http://www.warhammer.com/a"}, "url"), ({"url": "javascript:alert(1)"}, "url"), ({"url": "https://127.0.0.1/a"}, "url"), ({"url": "https://user:pw@www.warhammer.com/a"}, "url"),
    ({"url": "https://www.ebay.co.uk/itm/1"}, "url"), ({"url": "https://www.vinted.co.uk/items/1"}, "url"), ({"url": "https://t.co/abc"}, "url"), ({"url": 'https://www.warhammer.com/"onclick="x'}, "url"),
    ({"url": "https://www.warhammer.com/" + "a" * 500}, "url"), ({"url": 5}, "url"),
    ({"opens": "2026-12-23"}, "date out of range"), ({"opens": "2027-04-24"}, "date out of range"), ({"opens": "30/12/2026"}, "opens"), ({"opens": "2026-02-30"}, "opens"),
    ({"opens": "2026-12-30T15"}, "opens"), ({"opens": "2026-12-30T25:00"}, "opens"), ({"opens": 20261230}, "opens"), ({"opens": None}, "opens"), ({"opens": "tomorrow"}, "opens"),
    ({"opens": "2026-12-30T15:00:00+99:00"}, "opens"),
    ({"price_gbp": "£50"}, "price_gbp"), ({"price_gbp": -1}, "price_gbp"), ({"price_gbp": True}, "price_gbp"), ({"price_gbp": float("nan")}, "price_gbp"), ({"price_gbp": float("inf")}, "price_gbp"),
    ({"run_size": 1.5}, "run_size"), ({"run_size": "4000"}, "run_size"), ({"per_customer": 0}, "per_customer"), ({"members_only": "yes"}, "members_only"), ({"time_stated": 1}, "time_stated"),
    ({"title": "Fire Caste, used, very good condition"}, "not what we buy"), ({"lane": "game", "title": "Paper Harbour (pre-owned)"}, "not what we buy"),
    ({"lane": "game", "title": "Super Rare Club Membership"}, "not what we buy"), ({"lane": "collectible", "title": "Nike Air Max 1 trainers"}, "not what we buy"),
    ({"lane": "vinyl", "title": "Paper Harbour live, two tickets"}, "not what we buy"), ({"lane": "collectible", "title": "Charizard ex 199/165 PSA 10"}, "not what we buy"),
    ({"lane": "game", "title": "TC#170: Paper Harbour - Trading Card Booster Pack", "url": f"{SRG}/products/tc"}, "not what we buy"),
    ({"title": "Codex: Orks", "edition": "Collector's Edition"}, "warhammer we do not follow"), ({"lane": "collectible", "title": "Warhammer 40,000 Combat Patrol: Orks"}, "warhammer we do not follow"),
])
def test_an_entry_that_is_not_what_it_should_be_is_left_out(change, why):
    with pytest.raises(_Unfit, match=f"^{why}$"):
        read_entry({**ENTRY, **change}, XMAS)


@pytest.mark.parametrize("entry", [None, 5, "text", [], {}])
def test_an_entry_that_is_no_entry(entry):
    with pytest.raises(_Unfit):
        read_entry(entry, XMAS)


def test_control_marks_are_taken_out_and_other_lanes_need_limiting_words():
    entry = read_entry({**ENTRY, "title": "Fire\u202e\x00\n Caste"}, XMAS)
    assert entry["title"] == "Fire Caste"
    game = {**ENTRY, "lane": "game", "title": "Paper Harbour", "edition": "", "limited_words": "", "url": "https://store.nintendo.co.uk/en/a"}
    assert not read_entry(game, XMAS)["alerts"] and read_entry({**game, "limited_words": "Nintendo Store exclusive"}, XMAS)["alerts"]
    assert read_entry({**game, "edition": "Collector's Edition"}, XMAS)["alerts"]


def test_the_same_drop_in_two_days_words_is_one_row_and_a_new_day_moves_it(world):
    world.now = XMAS
    take = lambda *items: asyncio.run(world.calendar.take_in_research(list(items)))
    assert take(ENTRY) == 1 and len(world.tell()) == 1
    assert take({**ENTRY, "title": "Warhammer 40,000: Fire Caste Special Edition", "edition": ""}) == 1 and len(world.rows()) == 1 and not world.tell()
    world.now += timedelta(days=1)
    assert take({**ENTRY, "opens": "2027-01-06"}) == 1
    row, = world.rows()
    assert row.opens_at_uk == "2027-01-06T15:00" and world.tell()[0][0].startswith("NEW TIME WED 6 JAN 15:00") and not world.tell()


def _take(world, *items) -> list[Drop]:
    asyncio.run(world.calendar.take_in_research(list(items)))
    return world.rows()


def test_a_name_written_anew_each_day_is_one_drop_with_one_message(world):
    world.now, told = XMAS, []
    for title in ("Warhammer 40,000: Fire Caste", "Fire Caste by Peter Fehervari", "Fire Caste (Peter Fehervari)", "Black Library: Fire Caste novel", "Fire Caste"):
        row, = _take(world, {**ENTRY, "title": title})
        told += world.tell()
        world.now += timedelta(days=1)
    assert row.title == "Fire Caste" and len(told) == 1
    row, = _take(world, {**ENTRY, "title": "Fire Caste by Peter Fehervari", "opens": "2027-01-06"})  # moved, and under another name
    assert row.title == "Fire Caste" and row.opens_at_uk == "2027-01-06T15:00" and world.tell()[0][0].startswith("NEW TIME WED 6 JAN 15:00") and not world.tell()


GAME = {"lane": "game", "kind": "game", "title": "Paper Harbour", "opens": "2026-12-30T18:00", "url": "https://store.nintendo.co.uk/en/a", "limited_words": "limited"}


@pytest.mark.parametrize("one,other", [
    ({}, {"title": "Paper Harbour II"}), ({}, {"title": "Paper Harbour 2"}), ({}, {"title": "Paper Harbour Collector's Edition"}), ({}, {"title": "Paper Harbour", "edition": "Deluxe Edition"}),
    ({}, {"title": "Paper Lantern Harbour Town"} | {"opens": "2027-01-20T18:00"}), ({}, {"title": "Paper Harbour Soundtrack", "url": "https://www.smythstoys.com/p/1"}),
    ({"title": "Hot Wheels RLC Exclusive"}, {"title": "Hot Wheels RLC Exclusive Datsun", "url": "https://store.nintendo.co.uk/en/b"}), ({}, {"title": "Paper Harbour Soundtrack"}),
    ({"title": "Stand by Me"}, {"title": "Stand by You"}), ({"title": "Paper"}, {"title": "Paper Harbour"}), ({}, {"title": "Harbour Lights"}),
])
def test_names_alike_of_two_drops_stay_two(world, one, other):
    world.now = XMAS
    _take(world, {**GAME, **one})
    assert len(_take(world, {**GAME, **other})) == 2


def test_a_series_added_to_the_name_is_the_same_drop(world):
    world.now = XMAS
    _take(world, {**GAME, "title": "Hot Wheels RLC Exclusive Skyline"})
    row, = _take(world, {**GAME, "title": "Hot Wheels RLC Exclusive Nissan Skyline"})
    assert row.title == "Hot Wheels RLC Exclusive Skyline"


def test_two_names_in_one_list_are_two_drops(world):
    world.now, both = XMAS, ({**GAME, "title": "Paper Harbour"}, {**GAME, "title": "Paper Harbour Switch Pro Pad"})
    assert len(_take(world, *both)) == 2 and len(_take(world, *reversed(both))) == 2


def test_sixty_entries_at_most_and_one_bad_one_costs_no_other(world):
    world.now = XMAS
    items = [{**ENTRY, "title": f"Imaginary Tale {n}"} for n in range(100)]
    items[3] = {**ENTRY, "title": 7}
    assert asyncio.run(world.calendar.take_in_research(items)) == 59 and len(world.rows()) == 59
    assert world.calendar.status()["research"] == {"enabled": True, "read_at": "2026-12-24T12:00+00:00", "listed": 59, "left_out": {"title": 1}}
    for junk in ("text", {"a": 1}, 5):
        assert asyncio.run(world.calendar.take_in_research(junk)) == 0
    world.app.state.settings.drop_research_enabled = False
    assert asyncio.run(world.calendar.take_in_research([{**ENTRY, "title": "Another"}])) == 0 and len(world.rows()) == 59


def test_a_long_list_lets_posts_and_alerts_in_between_and_is_told_in_one_message(world):
    world.now, seen = XMAS, []
    names = ("Amaryllis", "Bobcat", "Clementine", "Dragon", "Eleanor", "Foxglove", "Gustav", "Hyacinth")

    async def meanwhile():
        while len(world.rows()) < len(names):
            seen.append((len(world.rows()), await world.calendar.tell()))
            await asyncio.sleep(0)

    async def both():
        other = asyncio.create_task(meanwhile())
        await asyncio.sleep(0)
        await world.calendar.take_in_research([{**ENTRY, "title": f"{name} Rising"} for name in names])
        await other

    asyncio.run(both())
    assert len({stored for stored, _ in seen}) >= len(names) - 1 and not any(told for _, told in seen)
    assert len(world.tell()) == 1 and len(world.rows()) == len(names)


def test_the_shops_own_page_knows_better_than_the_list(world):
    entry = {"lane": "game", "title": "Paper Harbour for Switch", "opens": "2026-11-14", "url": f"{SRG}/products/paper-harbour", "limited_words": "limited to 5,000"}
    asyncio.run(world.calendar.take_in_research([entry]))
    assert world.rows()[0].source == "research"
    world.add()
    asyncio.run(world.calendar.take_in_research([entry]))
    row, = world.rows()
    assert (row.source, row.opens_at_uk, row.run_size, row.title) == ("superrare", "2026-11-12T18:00", 4000, "Paper Harbour")


def feed(monkeypatch, app, payload):
    async def issue():
        return 200, {"updated_at": f"{len(calls)}", "body": f"Daily.\n```json\n{json.dumps(payload)}\n```\n"}, ""

    calls = []
    monkeypatch.setattr(app.state.release_radar, "_fetch_issue", issue)
    return asyncio.run(app.state.release_radar.poll_feed())


def test_a_feed_without_releases_keeps_its_other_lists(app, monkeypatch):
    """A list with only "drops" or only "retiring" was marked as read and thrown away."""
    soon = (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat()
    entry = {"lane": "game", "title": "Paper Harbour", "edition": "Collector's Edition", "opens": f"{soon}T18:00", "url": f"{SRG}/products/paper-harbour", "price_gbp": 112.8}
    result = feed(monkeypatch, app, {"drops": [entry]})
    assert result["drops"] == 1 and result["releases"] == 0
    with app.state.session_factory() as db:
        assert [d.title for d in db.execute(select(Drop)).scalars()] == ["Paper Harbour"]
    assert app.state.release_radar.status()["feed"]["imported_at"]


def test_a_feed_with_only_retiring_sets_reaches_the_watchlist(app, monkeypatch):
    taken = []

    async def take(sets):
        taken.extend(sets)
        return len(sets)

    monkeypatch.setattr(app.state.retiring_lego, "take_in_research", take)
    app.state.settings.retiring_lego_enabled = True
    assert feed(monkeypatch, app, {"retiring": [{"number": "75367", "name": "Venator", "rrp_gbp": 559.99}]})["status"] == "ok" and len(taken) == 1
    assert feed(monkeypatch, app, {"origin": "nothing in it"}) is None


# ---- the page, the switches and /health -------------------------------------------------------------------------
def put_now(app, **extra):
    day = (datetime.now(timezone.utc).astimezone(LONDON) + timedelta(days=5)).date().isoformat()
    found = {"key": extra.get("title", "k"), "lane": "game", "title": "Paper Harbour", "edition": "", "shop": "Super Rare Games", "url": f"{SRG}/products/paper-harbour", "image": "",
             "price_gbp": 37.2, "opens_at_uk": f"{day}T18:00", "time_stated": True, "run_size": 4000, "per_customer": 2, "members_only": False, "alerts": True, "source": "superrare"}
    app.state.drop_calendar.put({**found, **extra})
    return day


def test_the_page_lists_what_is_coming_soonest_first(app, client):
    assert 'id="drops"' not in client.get("/raffles").text  # nothing coming, no empty section
    day = put_now(app)
    put_now(app, title="Imaginary GT", lane="diecast", shop="Mattel Creations", url=f"{MATTEL}/products/gt", members_only=True, opens_at_uk=f"{day}T09:00", source="mattel", time_stated=False)
    put_now(app, title="Some Plush", lane="jellycat", url="", opens_at_uk=day, time_stated=False, source="research", alerts=False, price_gbp=None, run_size=None)
    put_now(app, title="Next Year's Game", url=f"{SRG}/products/far", opens_at_uk=(datetime.now(timezone.utc) + timedelta(days=60)).strftime("%Y-%m-%dT18:00"))
    page = client.get("/raffles").text
    section = page[page.index('id="drops"'):page.index("</section>", page.index('id="drops"'))]
    assert section.index("Some Plush") < section.index("Imaginary GT") < section.index("Paper Harbour") and "Next Year" not in section
    for words in ("Coming drops", "Hot Wheels · Mattel Creations", "members only, needs the RLC membership", "usual time, not confirmed", "hour not known", "no alert for this one",
                  "4,000 copies · 2 per customer", "£37.20", f'href="{SRG}/products/paper-harbour" target="_blank" rel="noopener noreferrer"'):
        assert " ".join(words.split()) in " ".join(section.split()), words


def test_hostile_text_is_shown_as_text(app, client):
    put_now(app, title='<img src=x onerror=alert(1)>', edition='"><script>alert(2)</script>', shop="<b>Shop</b>", url="javascript:alert(3)")
    page = client.get("/raffles").text
    assert "<img src=x" not in page and "<script>alert(2)" not in page and "<b>Shop</b>" not in page and "javascript:alert(3)" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_health_says_how_the_calendar_is_doing(world, client):
    world.app.state.drop_calendar = world.calendar
    world.run(20)
    world.add()
    status = world.calendar.status()
    assert (status["upcoming"], status["next_opening"]) == (1, "2026-11-12T18:00")
    shop = status["shops"]["Super Rare Games"]
    assert shop["enabled"] and shop["last_read"] and shop["next"] > shop["last_read"] and shop["last_error"] is None and shop["pages_waiting"] == 0
    health = client.get("/health").json()["drop_calendar"]
    assert set(health["shops"]) == {"Super Rare Games", "Mattel Creations"} and "research" in health


def test_the_admin_can_switch_each_source(app, client):
    page = client.get("/settings").text
    for key in dc.SETTINGS.values():
        assert key in page and getattr(Settings(), key) is True
    save_switches(app.state.session_factory, app.state.settings, {"drop_superrare_enabled": False})
    assert not app.state.drop_calendar.is_on("superrare") and app.state.drop_calendar.is_on("mattel")
    app.state.drop_calendar.state["mattel"]["paused_until"] = time.time() + 3600
    assert "uk.creations.mattel.com" in app.state.link_checker.resting()
    group, = [g for g in source_status(app.state.settings, None, shops_paused(app.state)) if g["name"].startswith("Drop calendar")]
    assert [(s["key"], s["enabled"], bool(s["paused"]), s["searches"]) for s in group["sources"]] == [
        ("drop_superrare_enabled", False, False, None), ("drop_mattel_enabled", True, True, None), ("drop_research_enabled", True, False, None),
        ("drop_topps_enabled", True, False, None)]


def test_a_drop_message_goes_out_like_the_others_but_never_as_high_priority(app, monkeypatch):
    import app.main as main

    sent = []

    async def send(settings, factory, **kwargs):
        sent.append(kwargs)
        return True

    monkeypatch.setattr(main, "send_user_alert", send)
    with app.state.session_factory() as db:
        user = db.execute(select(User.id)).scalars().first()
        db.add(row := Drop(key="k", lane="game", title="Paper Harbour", shop="Super Rare Games", url=f"{SRG}/products/paper-harbour", opens_at_uk="2026-11-12T18:00", source="superrare"))
        db.commit()
        number = row.id
    calendar = app.state.drop_calendar
    assert asyncio.run(calendar.notify(user, "OPENS AT 18:00: Paper Harbour", "body", [number]))
    assert asyncio.run(calendar.notify(user, "2 DROPS OPEN AT 18:00", "body", [number, number + 1]))
    one, two = sent
    assert one["kind"] == "drop" and one["click_url"].endswith(f"/drops?show=d{number}#drop-d{number}") and one["links"][0] == ("Shop page", f"{SRG}/products/paper-harbour")
    assert two["click_url"].endswith(f"/drops?show=d{number},d{number + 1}#drop-d{number}") and two["links"][0] == ("Shop page", "")


# ---- the second review, 26 Dec 2026 ----
def _taken_down_after_the_first_message(world):
    shop = world.shops["superraregames.com"]
    shop |= {"/products.json": [listed("SRG#170: Paper Harbour (Switch)", "paper-harbour", 1)], "/products/paper-harbour": srg_page()}
    world.run(60 * 24 * 5, tell=True)
    page, products = shop.pop("/products/paper-harbour"), shop["/products.json"]
    shop["/products.json"] = []
    world.run(60 * 24, tell=True)
    assert world.rows()[0].taken_off and len(world.told) == 1
    return shop, page, products


def test_a_drop_the_shop_puts_back_is_told_as_it_opens(world):
    shop, page, products = _taken_down_after_the_first_message(world)
    shop["/products/paper-harbour"], shop["/products.json"] = page, products
    world.run(60 * 48, tell=True)
    assert not world.rows()[0].taken_off and [t for t, _, _ in world.told][1:] == ["OPENS AT 18:00: SRG#170: Paper Harbour (Switch) - £37.20"]


def test_a_page_that_stays_away_is_asked_for_once_a_day(world):
    shop, _, products = _taken_down_after_the_first_message(world)
    shop["/products.json"] = products  # the list has it, its page is not found
    before = world.paths().count("/products/paper-harbour")
    world.run(60 * 24, tell=True)
    assert world.paths().count("/products/paper-harbour") - before <= 2 and world.rows()[0].taken_off


@pytest.mark.parametrize("url", [f"{SRG}/products/paper-harbour", ""])
def test_the_research_list_does_not_bring_back_what_its_shop_took_down(world, url):
    """The shop's own page says whether it is back, and when it opens."""
    shop, page, products = _taken_down_after_the_first_message(world)
    world.app.state.settings.drop_research_enabled = True
    entry = {"lane": "game", "title": "SRG#170: Paper Harbour (Switch)", "opens": "2026-11-12T18:00", "url": url}
    row, = _take(world, entry)
    assert row.taken_off and row.source == "superrare"
    world.run(60 * 12, tell=True)
    assert len(world.told) == 1
    shop["/products/paper-harbour"], shop["/products.json"] = page, products
    world.run(60 * 36, tell=True)
    row, = _take(world, entry)
    assert not row.taken_off and row.source == "superrare" and [t.split(": ")[0] for t, _, _ in world.told][1:] == ["OPENS AT 18:00"]


def test_another_shop_can_take_the_place_of_the_one_that_took_it_down(world):
    _taken_down_after_the_first_message(world)
    world.app.state.settings.drop_research_enabled = True
    row, = _take(world, {"lane": "game", "title": "SRG#170: Paper Harbour (Switch)", "opens": "2026-11-12T18:00", "url": "https://www.game.co.uk/paper-harbour", "limited_words": "limited to 4,000"})
    assert not row.taken_off and row.source == "research" and row.url.startswith("https://www.game.co.uk")
    world.run(60 * 48, tell=True)
    assert len(world.told) == 2 and world.told[1][0].startswith("OPENS AT 18:00")


def test_the_one_phone_that_failed_is_tried_again_and_the_other_is_left_alone(world):
    with world.app.state.session_factory() as db:
        db.add(User(email="two@example.com", password_hash="x", is_admin=False))
        db.commit()
        one, two = db.execute(select(User.id).order_by(User.id)).scalars()
    got, down = [], {two}

    async def notify(user_id, title, body, drops):
        if user_id not in down:
            got.append((user_id, title.split(":")[0]))
        return user_id not in down

    world.calendar.notify = notify
    world.add()
    world.tell("2026-11-12T17:45")
    world.tell("2026-11-12T17:46")
    assert got == [(one, "OPENS AT 18")]
    world.tell("2026-11-12T17:51")  # still down
    down.clear()
    for minute in range(52, 60):
        world.tell(f"2026-11-12T17:{minute}")
    assert got == [(one, "OPENS AT 18"), (two, "OPENS AT 18")] and world.rows()[0].told_to == f",{one},{two},"
    world.calendar._late = [dc._Late(two, {world.rows()[0].id: "2026-11-12T18:00"}, True, world.now, {})]
    world.tell("2026-11-12T19:00")  # too late to be of use
    assert len(got) == 2


# ---- the check of those fixes, 26 Dec 2026 ----
@pytest.fixture()
def two_phones(world):
    """Two users, the second of whom has no phone set up. What each got, and how often the second was tried."""
    with world.app.state.session_factory() as db:
        db.add(User(email="two@example.com", password_hash="x", is_admin=False))
        db.commit()
        one, two = db.execute(select(User.id).order_by(User.id)).scalars()
    world.got, world.tries, world.down = {one: [], two: []}, [], {two}

    async def notify(user_id, title, body, drops):
        world.tries.append(user_id)
        if user_id not in world.down:
            world.got[user_id].append((title, body))
        return user_id not in world.down

    world.calendar.notify = notify
    return one, two


def test_a_user_without_a_phone_holds_up_nobodys_new_time(world, two_phones):
    one, two = two_phones
    world.add()
    for _ in range(60 * 30):
        world.tell()
        world.now += timedelta(minutes=1)
    assert len(world.got[one]) == 1 and world.tries.count(two) == dc.MOST_TRIES + 1
    told_at = world.rows()[0].told_at
    assert dc._aware(told_at) <= dc._aware(world.rows()[0].first_seen) + timedelta(hours=1)
    world.add(opens="2026-11-13T18:00")
    world.tell()
    assert world.got[one][1][0].startswith("NEW TIME FRI 13 NOV 18:00")


def test_a_first_message_that_comes_late_is_no_new_time(world, two_phones):
    one, two = two_phones
    world.add()
    world.tell()
    world.down.clear()
    for _ in range(12):
        world.now += timedelta(minutes=1)
        world.tell()
    assert world.got[two] == world.got[one] and len(world.got[two]) == 1 and "it was" not in world.got[two][0][1] and not world.got[two][0][0].startswith("NEW TIME")


@pytest.mark.parametrize("entry,alerts", [
    ({"lane": "diecast", "title": "Hot Wheels 2026 Mainline Porsche 911 #123/250", "url": "https://www.smythstoys.com/uk/en-gb/p/1"}, False),
    ({"lane": "collectible", "title": "Batman Edition 1/12 Scale Figure", "url": "https://www.smythstoys.com/uk/en-gb/p/2"}, False),
    ({"lane": "jellycat", "title": "Jellycat Bartholomew Bear No. 25/26", "url": "https://www.jellycat.com/p"}, False),
    ({"lane": "book", "title": "The Glass Harbour", "limited_words": "hardback, first print run of 30,000 copies"}, False),
    ({"lane": "book", "title": "The Glass Harbour", "limited_words": "only 10 copies per store"}, False),
    ({"lane": "book", "title": "The Glass Harbour", "limited_words": "750 copies, sprayed edges"}, True), ({"lane": "book", "title": "The Glass Harbour", "limited_words": "edition of 500"}, True),
    ({"lane": "book", "title": "The Glass Harbour", "run_size": 500}, True), ({"lane": "book", "title": "The Glass Harbour", "limited_words": "signed and numbered"}, True)])
def test_a_series_number_or_a_big_print_run_wakes_nobody(entry, alerts):
    assert read_entry({"opens": "2026-11-12T10:00", "url": "https://www.waterstones.com/book/the-glass-harbour/1", **entry}, NOW)["alerts"] is alerts
