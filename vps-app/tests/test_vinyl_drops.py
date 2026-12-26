"""24 Dec 2026, phase 3 of the v2 upgrades: limited pressings from Bad World and Blood Records."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

from app.services.link_checker import classify_buy_link
from app.services.shop_list import SHOPS, known_shop, product_data_allowed
from app.services.shop_watch import USER_AGENT, LabelPages, ShopWatch, parse_shopify_products
from app.services.sources import KEYS
from app.services import new_release
from app.services.vinyl_drops import VinylDrops, edition_of, facts_of, is_record, is_signed, limited_pressing, pressing_title, record_page
from app.services.watchlist import hit_alert

BLOOD, WORLD = "https://blood-records.co.uk", "https://bad-world.co.uk"
NUMBERED = "Everything Everything’s new album ‘Poison Pop’ comes exclusively pressed on a zoetrope picture disc LP, hand-numbered and limited to 500 copies."


@pytest.mark.parametrize("title,about,label,want", [
    ("Everything Everything - Poison Pop", NUMBERED, "Blood Records", "numbered, limited to 500 copies"),
    ("Man's Best Friend", "<p>comes to carbonated &#39;pink champagne&#39; edition liquid LP, limited to 5,000 copies.</p>", "Bad World", "limited to 5,000 copies"),
    ("Sabaton - Legends (Deluxe)", "a special deluxe edition pressed exclusively on transparent amber with black liquid vinyl", "Bad World", "pressed only for Bad World"),
    ("Poppy - Negative Spaces", "this pink and white swirl edition with black liquid, via Bad World", "Bad World", "pressed only for Bad World"),
    ("Clovis", "A limited edition LP. The fourth LP in just 16 months", "Bad World", "limited edition"),
    # open editions, and things that are no record
    ("Idols II", "The long-awaited second album on black vinyl features 6 new songs", "Bad World", ""),
    ("Bass Persuades", "Out now on vinyl. Followed by a limited engagement at the Hollywood Bowl", "Bad World", ""),
    ("Bicep T-Shirt", "Exclusive print, limited to 500 copies", "Blood Records", ""),
    ("Bicep - Slug CD", "Hand-numbered, limited to 500 copies", "Blood Records", ""),
    ("Gig at the Garage", "Exclusive show, limited to 500 people", "Blood Records", ""),
    # as real shops write it
    ("OsamaSon - Jump Out", "OsamaSon's Jump Out pressed on an exclusive 'Atlantic Red' liquid-filled LP.", "Bad World", "pressed only for Bad World"),
    ("Take Me Back To Eden", "comes pressed to granite-filled LP with grey and cream A/B effect disc 2 via Bad World. The album", "Bad World", "pressed only for Bad World"),
    ("Lizzy McAlpine - Angel", "comes pressed to double paper angel-filled vinyl exclusively on Bad World, with the chain", "Bad World", "pressed only for Bad World"),
    ("Bicep - Slug", "Splatter LP. Only 500 worldwide.", "Blood Records", "limited to 500 copies"), ("Bicep - Slug", "Splatter LP. One of 500.", "Blood Records", "limited to 500 copies"),
    ("Bicep - Slug", "Splatter LP, strictly limited: 750 copies", "Blood Records", "limited to 750 copies"), ("Bicep - Slug", "Splatter LP limited pressing", "Blood Records", "limited edition"),
    ("Bicep - Slug (LP + CD)", NUMBERED, "Blood Records", "numbered, limited to 500 copies"), ("The Beatles - Magical Mystery Tour", NUMBERED, "Blood Records", "numbered, limited to 500 copies"),
    ("Bicep - Slug", "<ul><li>180g red vinyl LP</li><li>Original artwork</li><li>Limited to 500 copies</li></ul>", "Blood Records", "limited to 500 copies"),
    ("Bicep - Slug LP", "<p>No repress</p><p>Limited to 500 copies</p>", "Blood Records", "limited to 500 copies"), ("Bicep - Slug LP", "No repress - limited to 500 copies worldwide", "Blood Records", "limited to 500 copies"),
    ("Bicep - Slug LP", "Not to be missed - limited to 1,000 copies", "Blood Records", "limited to 1,000 copies"), ("Bicep - Slug LP", "Original artwork and hand-numbered sleeve", "Blood Records", "numbered"),
    ("Bicep - Slug LP", "<li>Red vinyl</li><li>Exclusive to Bad World</li>", "Bad World", "pressed only for Bad World"),
    ("Bicep - Slug", "Black vinyl LP. One of 2024's best albums", "Blood Records", ""), ("Bicep - Slug", "Black vinyl LP. A new pressing of 1994's classic", "Blood Records", ""),
    ("Bicep - Slug", "About the band. " * 400 + NUMBERED, "Blood Records", "numbered, limited to 500 copies"),  # after a long story
    # words that say the opposite, or are about something else
    ("Bicep - Slug", "Open edition black vinyl LP. This edition is not numbered.", "Blood Records", ""), ("Bicep - Slug", "Unnumbered open edition on black vinyl", "Blood Records", ""),
    ("Bicep - Slug", "Black vinyl LP. Please note this is not a limited edition.", "Blood Records", ""), ("Bicep - Slug", "Black vinyl LP. Orders are limited to 10 per customer.", "Blood Records", ""),
    ("Bicep - Slug", "Repress on standard black vinyl after the limited edition sold out.", "Blood Records", ""), ("Bicep - Slug", "Black vinyl LP. Shipped by Bad World from the UK.", "Bad World", ""),
    ("Bicep - Slug", "Standard black vinyl LP. Includes an exclusive interview with the band.", "Blood Records", ""), ("Bicep - Slug", "Black vinyl LP. Recorded exclusively at Abbey Road.", "Blood Records", ""),
    ("Bicep - Slug (used)", NUMBERED, "Blood Records", ""), ("Bicep - Slug (damaged sleeve)", NUMBERED, "Blood Records", ""), ("Bicep Tour Poster", NUMBERED, "Blood Records", ""),
])
def test_what_counts_as_a_limited_pressing(title, about, label, want):
    assert limited_pressing(title, about, label) == want


def test_the_label_is_part_of_the_name():
    """So that the ordinary edition's eBay sales can never price it."""
    from app.schemas import SoldCompItem
    from app.services.same_item import is_same_item

    sold = lambda t: SoldCompItem(marketplace="eBay UK", sold_date="20 Dec 2026", condition="Brand New", price_gbp=90, title=t, url="https://www.ebay.co.uk/itm/223456780001")  # noqa: E731
    title = pressing_title("Bicep - Slug", "Blood Records")
    assert title == "Bicep - Slug - Blood Records Vinyl" and pressing_title(title, "Blood Records") == title
    assert is_same_item(title, sold("Bicep Slug Blood Records Vinyl New")) and not is_same_item(title, sold("Bicep Slug Vinyl LP New Sealed"))


def record(name="Bicep - Slug", about=NUMBERED, price="29.99", stock="InStock", variant="51449454788706", **kw):
    offer = {"@type": "Offer", "availability": f"http://schema.org/{stock}", "price": price, "priceCurrency": "GBP", "url": f"{BLOOD}/products/x?variant={variant}"}
    data = {"@context": "http://schema.org/", "@type": "Product", "name": name, "category": "Vinyl", "description": about, "image": f"{BLOOD}/a.png", "offers": offer, **kw}
    return ('<script type="application/ld+json">{"@type": "Organization", "name": "Blood Records"}</script>'
            f'<script type="application/ld+json">{json.dumps(data)}</script>')


def test_a_record_is_read_from_its_own_page():
    got = record_page(f"{BLOOD}/products/bicep", record(), "Blood Records")
    assert got["title"] == "Bicep - Slug - Blood Records Vinyl" and got["price"] == 29.99 and got["available"] and got["id"] == "bicep"
    assert got["cart"] == f"{BLOOD}/cart/51449454788706:1" and got["pressing"] == "numbered, limited to 500 copies"
    assert record_page(f"{BLOOD}/products/bicep", record(stock="OutOfStock"), "Blood Records")["available"] is False
    two = [{"priceCurrency": "GBP", "price": p, "availability": f"http://schema.org/{s}", "url": f"?variant={v}"} for p, s, v in (("24.99", "OutOfStock", 1), ("39.99", "InStock", 2))]
    got = record_page(f"{BLOOD}/products/bicep", record(offers=two), "Blood Records")
    assert got["price"] == 39.99 and got["cart"] == ""  # which of the two is the user's choice
    for page in ("", "<html>Just a moment...</html>", record(price="x"), record().replace("GBP", "USD"), '<script type="application/ld+json">[1]</script>'):
        assert record_page(f"{BLOOD}/products/bicep", page, "Blood Records") is None


class Web:
    """The two labels' shops, and a note of every address asked for."""

    def __init__(self):
        self.pages, self.world, self.asked, self.refuse = {}, [], [], {}

    def __call__(self, request):
        url = str(request.url)
        self.asked.append(url)
        assert request.headers["user-agent"] == USER_AGENT
        assert not (request.url.host == "blood-records.co.uk" and ("json" in url or ".js" in url or "/cart" in url)), "their robots.txt says no"
        if url in self.refuse:
            return httpx.Response(self.refuse[url])
        if url.startswith(f"{WORLD}/products.json"):
            return httpx.Response(200, json={"products": self.world})
        if url == f"{BLOOD}/sitemap.xml":
            return httpx.Response(200, text=f"<sitemapindex><sitemap><loc>{BLOOD}/sitemap_agentic_discovery.xml</loc></sitemap><sitemap><loc>{BLOOD}/sitemap_products_1.xml?from=1&amp;to=9"
                                            f"</loc></sitemap><sitemap><loc>{BLOOD}/sitemap_pages_1.xml</loc></sitemap></sitemapindex>")
        if url.startswith(f"{BLOOD}/sitemap_products_1.xml"):
            return httpx.Response(200, text="<urlset><url><loc>" + BLOOD + "/</loc></url>" + "".join(f"<url><loc>{BLOOD}/products/{h}</loc></url>" for h in self.pages) + "</urlset>")
        handle = url.rsplit("/", 1)[-1]
        return httpx.Response(200, text=self.pages[handle]) if handle in self.pages else httpx.Response(404)

    def record_pages(self):
        return [u.rsplit("/", 1)[-1] for u in self.asked if u.startswith(f"{BLOOD}/products/")]


@pytest.fixture()
def web():
    return Web()


@pytest.fixture()
def labels(app, web, tmp_path):
    """A shop watcher with only the two labels on. ``labels.told``: the alerts; ``labels.sent``: what went on to be searched."""
    settings = app.state.settings
    settings.version_file_path = str(tmp_path / "version.json")
    for shop in SHOPS:
        setattr(settings, shop.setting, bool(shop.label))
    settings.shop_watch_magicmadhouse = False

    def make():
        sent, told = [], []

        async def handle(payload):
            sent.append(payload)
            return {"status": "queued"}

        async def notify(hit):
            told.append(hit)
            return True

        watch = ShopWatch(settings, handle, http_client=httpx.AsyncClient(transport=httpx.MockTransport(web)), known=lambda text: False)
        watch.drops, watch.sent_on, watch.told = VinylDrops(settings, app.state.session_factory, notify), sent, told
        return watch

    watch = make()
    watch.again = make
    return watch


def world(handle, title="Poppy - Negative Spaces", price="45.00", available=True, about="black liquid vinyl via Bad World, limited to 500 copies", days=0, tags=()):
    when = datetime.now(timezone.utc) - timedelta(days=days)
    return {"id": handle, "handle": handle, "title": title, "body_html": f"<p>{about}</p>", "published_at": when.isoformat(), "tags": list(tags),
            "variants": [{"id": 51449454788706, "price": price, "available": available}]}


def test_bad_worlds_new_record_is_told_at_once_and_uses_no_search(web, labels):
    web.world = [world("old", "Sabaton - Legends")]
    asyncio.run(labels.poll())
    assert labels.told == []  # the first read only learns what is there
    web.world += [world("poppy"), world("idols", "Idols II", about="on black vinyl, 6 new songs")]
    asyncio.run(labels.poll())
    hit, = labels.told
    title, body = hit_alert(hit)
    assert title == "LIMITED VINYL /500: Poppy - Negative Spaces - Bad World Vinyl - £45.00" and hit.cart_url == f"{WORLD}/cart/51449454788706:1"
    assert "500 copies, and no more" in body and "no profit is promised" in body
    assert not labels.waiting and not labels.sent_on and labels.shop_reads["Bad World"]["left_out"]["open edition"] == 1
    web.world[1] = world("poppy", available=False)
    asyncio.run(labels.poll())
    web.world[1] = world("poppy")
    asyncio.run(labels.poll())
    assert len(labels.told) == 1  # it came and went
    assert labels.again().told_drops.keys() == {f"{WORLD}/products/poppy"}  # and an update does not make it forget


def test_a_record_listed_before_its_sale_is_told_when_the_sale_opens(web, labels):
    web.world = [world("poppy", available=False)]
    asyncio.run(labels.poll())
    asyncio.run(labels.poll())
    assert labels.told == []
    web.world = [world("poppy")]
    asyncio.run(labels.poll())
    assert [h.term for h in labels.told] == ["Poppy - Negative Spaces - Bad World Vinyl"]


def test_one_that_is_back_after_weeks_may_have_its_price_looked_up(web, labels):
    web.world = [world("poppy", available=False, days=200)]
    asyncio.run(labels.poll())
    web.world = [world("poppy", days=200)]
    asyncio.run(labels.poll())
    assert len(labels.told) == 1 and list(labels.waiting) == [f"{WORLD}/products/poppy"]
    assert labels.waiting[f"{WORLD}/products/poppy"].payload.embeds[0].title == "Poppy - Negative Spaces - Bad World Vinyl"


def test_a_whole_wall_of_records_is_one_message(web, labels):
    web.world = [world("old", "Sabaton - Legends")]
    asyncio.run(labels.poll())
    web.world += [world(f"r{n}", f"Artist {n} - Album") for n in range(18)]
    asyncio.run(labels.poll())
    hit, = labels.told
    title, body = hit_alert(hit)
    assert title == "LIMITED VINYL: 18 records at Bad World" and "Artist 0 - Album: £45.00" in body and "and 10 more" in body and hit.url == WORLD
    assert len(labels.told_drops) == 18


def test_blood_records_is_read_from_its_sitemap_and_pages_only(web, labels):
    web.pages = {f"r{n}": record(f"Artist {n} - Album", stock="OutOfStock") for n in range(12)}
    asyncio.run(labels.poll())
    assert web.record_pages() == ["r11", "r10", "r9", "r8", "r7"] and labels.told == []  # the newest few, and nothing of the old ones
    web.asked.clear()
    web.pages["bicep"] = record()
    asyncio.run(labels.poll())
    assert web.record_pages()[0] == "bicep" and len(web.record_pages()) == 5
    hit, = labels.told
    assert hit.term == "Bicep - Slug - Blood Records Vinyl" and hit.title == "numbered, limited to 500 copies" and hit.shop == "Blood Records"
    web.asked.clear()
    web.pages["r11"] = record("Artist 11 - Album")  # its sale opens
    asyncio.run(labels.poll())
    assert "bicep" not in web.record_pages() and [h.term for h in labels.told][1:] == ["Artist 11 - Album - Blood Records Vinyl"]
    assert not labels.waiting and not labels.sent_on


def test_what_was_known_of_blood_records_survives_an_update(web, labels):
    web.pages = {"r1": record("Artist 1 - Album", stock="OutOfStock")}
    asyncio.run(labels.poll())
    web.pages |= {"bicep": record(), "shirt": record("Bicep T-Shirt")}
    after = labels.again()
    asyncio.run(after.poll())
    assert [h.term for h in after.told] == ["Bicep - Slug - Blood Records Vinyl"]
    shop = next(s for s in after.shopify if isinstance(s, LabelPages))
    assert set(shop.coming) == {f"{BLOOD}/products/r1"}


def test_a_refusal_stops_the_round_and_loses_nothing(web, labels):
    web.pages = {"r1": record("Artist 1 - Album")}
    asyncio.run(labels.poll())
    web.pages |= {"bicep": record(), "jacob": record("Jacob Alon - Rays")}
    web.refuse[f"{BLOOD}/products/bicep"] = web.refuse[f"{BLOOD}/products/jacob"] = 429
    web.asked.clear()
    asyncio.run(labels.poll())
    assert len(web.record_pages()) == 1 and "Blood Records" in labels.refused_until and labels.told == []
    asyncio.run(labels.poll())
    assert len(web.record_pages()) == 1  # left alone
    web.refuse.clear()
    labels.refused_until.clear()
    asyncio.run(labels.poll())
    assert len(labels.told) == 2


def test_a_page_that_never_works_is_given_up(web, labels):
    web.pages = {"r1": record("Artist 1 - Album")}
    asyncio.run(labels.poll())
    web.pages["broken"] = "<html>nothing here</html>"
    for _ in range(8):
        asyncio.run(labels.poll())
    assert web.record_pages().count("broken") == 5
    shop = next(s for s in labels.shopify if isinstance(s, LabelPages))
    shop.coming[f"{BLOOD}/products/r1"] = [time.time() - 40 * 86400, 0, 0.0, False, False]
    asyncio.run(labels.poll())
    assert shop.coming == {}


def test_every_waiting_page_gets_its_turn(web, labels):
    """Found in review: with more than five records waiting for their sale, the newest five were read for ever and the others never."""
    web.pages = {"r0": record("Artist 0 - Album", stock="OutOfStock")}
    asyncio.run(labels.poll())
    web.pages |= {f"r{n}": record(f"Artist {n} - Album", stock="OutOfStock") for n in range(1, 12)}
    web.asked.clear()
    for _ in range(3):
        asyncio.run(labels.poll())
    assert set(web.record_pages()) == {f"r{n}" for n in range(12)}
    web.pages["r1"] = record("Artist 1 - Album")
    for _ in range(3):
        asyncio.run(labels.poll())
    assert [h.term for h in labels.told] == ["Artist 1 - Album - Blood Records Vinyl"]


def test_a_page_that_failed_at_the_first_look_is_no_news_later(web, labels):
    web.pages = {"r1": record("Artist 1 - Album"), "r2": record("Artist 2 - Album")}
    web.refuse[f"{BLOOD}/products/r2"] = 502
    for _ in range(7):  # an error of the shop's, however often, is not the page's fault
        asyncio.run(labels.poll())
    web.refuse.clear()
    asyncio.run(labels.poll())
    assert labels.told == [] and next(s for s in labels.shopify if isinstance(s, LabelPages)).coming == {}


def test_a_message_that_did_not_go_out_is_tried_again(web, labels):
    web.world = [world("idols", days=30)]
    asyncio.run(labels.poll())
    web.world += [world("poppy"), world("angel", "Lizzy McAlpine - Angel", about="limited edition of 500 LP")]
    notify, refused = labels.drops.notify, []

    async def down(hit):
        refused.append(hit)
        return False

    labels.drops.notify = down
    asyncio.run(labels.poll())
    assert len(refused) == 2 and labels.told == []
    after = labels.again()  # an update in between
    web.world[2]["variants"][0]["available"] = False  # sold out by now
    asyncio.run(after.poll())
    assert [h.url for h in after.told] == [f"{WORLD}/products/poppy"]
    asyncio.run(after.poll())
    assert len(after.told) == 1 and after.untold == {}


@pytest.mark.parametrize("title,price", [("Stevie Wonder - Talking Book", "35.00"), ("Black Flag - Damaged", "35.00"), ("Kraftwerk - Radiator", "35.00"), ("Radiohead - The Box", "149.00")])
def test_an_albums_name_or_price_does_not_hide_it(web, labels, title, price):
    web.world = [world("idols", days=30)]
    asyncio.run(labels.poll())
    web.world.append(world("new", title, price=price, about="limited edition of 500 LP"))
    asyncio.run(labels.poll())
    assert [h.term for h in labels.told] == [f"{title} - Bad World Vinyl"] and labels.waiting == {}


def test_only_the_record_whose_message_failed_is_told_again(web, labels):
    web.world = [world("idols", days=30)]
    asyncio.run(labels.poll())
    web.world += [world("poppy"), world("angel", "Lizzy McAlpine - Angel", about="limited edition of 500 LP")]
    notify = labels.drops.notify

    async def flaky(hit):
        return False if "poppy" in hit.url else await notify(hit)

    labels.drops.notify = flaky
    asyncio.run(labels.poll())
    labels.drops.notify = notify
    asyncio.run(labels.poll())
    assert [h.url.rsplit("/", 1)[-1] for h in labels.told] == ["angel", "poppy"]


def test_the_stock_check_reads_the_page_and_not_the_forbidden_data(web):
    client = httpx.AsyncClient(transport=httpx.MockTransport(web))
    web.pages = {"bicep": record(stock="OutOfStock")}
    asked = []

    async def look(url):
        async def read(client, url, headers):
            asked.append(url)
            return type("P", (), {"status_code": 200, "text": record(stock="OutOfStock"), "url": url, "content_type": "text/html"})()

        import app.services.link_checker as lc
        old, lc.read_page = lc.read_page, read
        try:
            return await classify_buy_link(url, client)
        finally:
            lc.read_page = old

    assert asyncio.run(look(f"{BLOOD}/products/bicep")).status in ("sold", "expired")
    assert asked == [f"{BLOOD}/products/bicep"]
    asyncio.run(look(f"{WORLD}/products/poppy"))
    assert asked[1] == f"{WORLD}/products/poppy.js" and not product_data_allowed("https://www.blood-records.co.uk/products/x")


def test_both_have_a_name_and_a_switch(app):
    assert known_shop(f"{BLOOD}/products/x") == "Blood Records" and known_shop(f"{WORLD}/products/x") == "Bad World"
    assert {"shop_watch_badworld", "shop_watch_bloodrecords"} <= set(KEYS)
    assert {"Bad World", "Blood Records"} <= app.state.shop_watch.status()["shops"].keys() and app.state.shop_watch.drops is not None
    assert "pressing" not in parse_shopify_products({"products": [world("x")]}, "https://assai.co.uk")[0]


# ---- found by the review of 26 Dec 2026: Blood Records on /drops ----
def rows(app):
    from sqlalchemy import select

    from app.models import DropItem

    with app.state.session_factory() as db:
        return {r.url.rsplit("/", 1)[-1]: r for r in db.execute(select(DropItem)).scalars()}


def blood(watch):
    return next(s for s in watch.shopify if isinstance(s, LabelPages))


def test_what_was_on_sale_before_is_listed_a_handful_an_hour_and_not_told(app, web, labels):
    web.pages = {f"r{n}": record(f"Artist {n} - Album") for n in range(30)}
    for _ in range(6):
        asyncio.run(labels.poll())
    assert set(rows(app)) == {f"r{n}" for n in range(10, 30)} and labels.told == [] and len(web.record_pages()) == 20  # each once, five a round


def test_a_record_that_sells_out_at_blood_records_says_so(app, web, labels):
    web.pages = {"r1": record("Artist 1 - Album"), "r2": record("Artist 2 - Album"), "r3": record("Artist 3 - Album")}
    asyncio.run(labels.poll())
    web.pages["r1"] = record("Artist 1 - Album", stock="OutOfStock")
    del web.pages["r2"]  # its page is gone altogether
    asyncio.run(labels.poll())
    assert rows(app)["r1"].in_stock and not rows(app)["r2"].in_stock  # r1 was read less than six hours ago
    shop = blood(labels)
    shop.on_sale = {u: at - 7 * 3600 for u, at in shop.on_sale.items()}
    after = labels.again
    asyncio.run(labels.poll())
    assert not rows(app)["r1"].in_stock and rows(app)["r3"].in_stock and set(shop.on_sale) == {f"{BLOOD}/products/r3"} and labels.told == [] and after


def test_records_on_sale_leave_room_for_new_ones(app, web, labels):
    web.pages = {f"r{n}": record(f"Artist {n} - Album") for n in range(8)}
    asyncio.run(labels.poll())
    asyncio.run(labels.poll())
    shop = blood(labels)
    shop.on_sale = {u: at - 7 * 3600 for u, at in shop.on_sale.items()}
    web.pages |= {f"n{n}": record(f"New {n} - Album") for n in range(6)}
    web.asked.clear()
    asyncio.run(labels.poll())
    assert [p[0] for p in web.record_pages()] == ["n"] * 4 + ["r"]


def test_an_update_from_the_old_version_lists_what_is_on_sale(app, web, labels):
    web.pages = {"r1": record("Artist 1 - Album"), "r2": record("Artist 2 - Album")}
    asyncio.run(labels.poll())
    from sqlalchemy import delete

    from app.models import DropItem

    with app.state.session_factory() as db:
        db.execute(delete(DropItem))
        db.commit()
    data = json.loads(labels.path.read_text())
    for name in ("on_sale", "unlisted", "cut"):
        data["shops"]["Blood Records"].pop(name)
    data["shops"]["Blood Records"]["coming"] = {f"{BLOOD}/products/old": [time.time(), 0]}
    labels.path.write_text(json.dumps(data))
    after = labels.again()
    asyncio.run(after.poll())
    assert set(rows(app)) == {"r1", "r2"} and after.told == []
    asyncio.run(after.poll())
    assert not blood(after).unlisted


@pytest.mark.parametrize("title,yes", [('Signed, Sealed & Delivered: Exclusive Red Vinyl LP', False), ('Signed Sealed Delivered LP', False), ('Blue Vinyl LP + Signed Print', True), ('Album (Signed)', True)])
def test_signed_as_a_fact_and_not_as_a_song(title, yes):
    assert bool(is_signed({"title": title})) is yes


@pytest.mark.parametrize("title,yes", [
    ('The Used - In Love And Death', True), ('Used To This LP', True), ('Artist - Album (Used)', False), ('Artist - Album LP used', False),
    ('Used vinyl: Artist - Album', False), ('We Used To Wait 12"', True), ('Artist - Album - Used copy', False), ('Artist - Album (damaged)', False)])
def test_used_as_a_condition_and_not_as_a_name(title, yes):
    assert is_record(title, "", "pressed to vinyl", label=True) is yes


@pytest.mark.parametrize("title,new", [
    ('USED Radiohead - OK Computer LP', False), ('Used: Radiohead - OK Computer LP', False), ('[USED] Radiohead - OK Computer LP', False),
    ('Radiohead - OK Computer LP [USED]', False), ('Radiohead - OK Computer LP, Used VG+', False), ('Radiohead - Kid A 2LP (VG+, Used)', False),
    ('Radiohead - Kid A LP - Used Very Good', False), ('Used 12" - New Order - Blue Monday', False), ('Used - Radiohead - Kid A LP', False),
    ('(Used) Radiohead - Kid A LP', False), ('Radiohead - Kid A Used LP', False), ('The Used - In Love and Death LP', True), ('The Used LP', True),
    ('Olivia Rodrigo - Used To Be Mine 7"', True), ('Sam Fender - People Watching LP', True), ('Used to This (Vinyl)', True), ('Kelis - Used to Love Me LP', True),
    ('THE USED - LIES FOR THE LIARS VINYL', True), ('Used Songs 1973-1980 - Tom Waits LP', True)])
def test_second_hand_however_it_is_written(title, new):
    assert is_record(title) is new


@pytest.mark.parametrize("title,yes", [
    ('Bicep - Chroma LP (Signed & Sealed)', True), ('Bicep - Chroma Signed, Sealed LP', True), ('Stevie Wonder - Signed, Sealed & Delivered', False),
    ('Stevie Wonder - Signed, Sealed And Delivered LP', False), ('Stevie Wonder - Signed, Sealed, Delivered LP', False),
    ("Stevie Wonder - Signed Sealed & Delivered I'm Yours", False), ('Bicep - Signed LP', True)])
def test_signed_and_sealed_is_signed(title, yes):
    assert is_signed({"title": title}) is yes


@pytest.mark.parametrize("title,new", [
    ('Arctic Monkeys - AM LP (Used - Very Good)', False), ('Pink Floyd - Animals LP USED', False), ('Nick Drake - Pink Moon LP (Used)', False),
    ('Nick Drake - Pink Moon LP - Used - VG+', False), ('Nick Drake - Pink Moon Vinyl LP, used', False), ('Pre-Owned: Oasis - Definitely Maybe 2LP', False),
    ('PRE-OWNED Oasis - Definitely Maybe 2LP', False), ('Oasis - Definitely Maybe 2LP (2nd Hand)', False), ('Oasis - Definitely Maybe 2LP Second Hand', False),
    ('Oasis - Definitely Maybe LP - B-Grade', False), ('Oasis - Definitely Maybe LP (Damaged Sleeve)', False), ('Oasis LP (creased corner)', False),
    ('Oasis - Definitely Maybe LP (Used/VG)', False), ('Oasis - Definitely Maybe LP [VG+/VG+ USED]', False), ('Used LP: Oasis - Definitely Maybe', False),
    ('Used Vinyl - Oasis', False), ('USED VINYL: Oasis - Definitely Maybe', False), ('The Used - The Used (20th Anniversary) LP', True), ('The Used - Medz LP', True),
    ('The Used - Vulnerable (Red Vinyl)', True), ('THE USED - MEDZ VINYL LP', True), ('Gotye - Somebody That I Used To Know 7"', True),
    ('The Beatles - Things We Said Today / I Used 7"', False), ('Damaged Goods - Gang Of Four 7"', True), ('Gang Of Four - Damaged Goods 7" Vinyl', True),
    ('Gang Of Four - 7" (Damaged Goods)', True), ('Black Flag - Damaged LP', True), ('The Slackers - Used To Be LP', True), ('Fever Ray - Used LP Vinyl', False),
    ('Elastica - Never Here (Used To) 7"', True), ('Creased Records - Vol 1 LP', True), ('EX:Re - Ex:Re LP', True), ('Used Ex Library LP - Elgar', False),
    ('Pavement - Used (Unreleased) LP', False), ('Mint Royale - On The Ropes LP', True), ('Sugababes - The Used Ones Vinyl', True),
    ('Sleaford Mods - Second Hand LP', False), ('Mystery Jets - Serotonin LP', True), ('USED - Radiohead - Amnesiac 2x10" Vinyl', False), ('Used Mint - Blur LP', False),
    ('Radiohead - Amnesiac 2x10" - Used Mint (M-)', False), ('Radiohead - Kid A 2LP (Used - Good)', False), ('Radiohead - Kid A 2LP (Used - Like New)', False),
    ('Radiohead - Kid A 2LP (Used VG+)', False), ('Radiohead - Kid A 2LP (Used: VG+)', False), ('Radiohead - Kid A 2LP (Used - VG+/VG)', False),
    ('Radiohead - Kid A 2LP (Used Vinyl)', False), ('Radiohead - Kid A 2LP (Used, VG+)', False), ('Radiohead - Kid A 2LP (used - near mint)', False),
    ('Radiohead - Kid A 2LP (Used Near Mint)', False), ('Radiohead - Kid A 2LP (Used 2009 Pressing)', False), ('Radiohead - Kid A 2LP (Used, Near Mint)', False),
    ('Radiohead - Kid A 2LP (Used / Near Mint)', False), ('Radiohead - Kid A 2LP (Used Good)', False), ('Radiohead - Kid A 2LP (Used; NM)', False),
    ('Radiohead - Kid A 2LP (Used stock)', False), ('Radiohead - Kid A 2LP (Used UK 1st press)', False), ('Radiohead - Kid A 2LP (Used original)', False),
    ('Radiohead - Kid A 2LP (used, excellent)', False), ('Radiohead - Kid A 2LP (used - excellent condition)', False), ('Radiohead - Kid A 2LP (Used Excellent)', False),
    ('Radiohead - Kid A 2LP Used Excellent', False), ('Radiohead - Kid A 2LP [Used - Very Good Plus]', False), ('Radiohead - Kid A 2LP - Used Copy', False),
    ('Kid A LP Used - VG+', False), ('Kid A LP - Used, VG', False), ('Kid A LP - Used (VG+)', False), ('Used • Radiohead - Kid A LP', False),
    ('Used / Radiohead - Kid A LP', False), ('USED LP | Radiohead - Kid A', False), ('USED | Radiohead - Kid A LP', False), ('Radiohead - Kid A LP | Used', False),
    ('Radiohead - Kid A LP | Used | VG+', False), ('Gang Of Four (Damaged Goods EP) 12"', True), ('Various - Damaged Goods Records (Damaged Goods) LP', True),
    ('The Damned - Damned Damned Damned LP', True), ('Joe Strummer (Damaged Box) LP', False), ('Gotye - Making Mirrors (Used To Know) LP', True),
    ('Elliott Smith (Used To Be) LP', True)])
def test_new_or_used_in_the_exam(title, new):
    assert is_record(title) is new


@pytest.mark.parametrize("title,yes", [
    ('Wet Leg - moisturizer LP + Signed Print', True), ('Wet Leg - moisturizer (Signed LP)', True), ('Wet Leg Signed & Sealed LP', True),
    ('Signed, Sealed Vinyl - Wet Leg', True), ('Stevie Wonder - Signed, Sealed & Delivered LP', False),
    ('Stevie Wonder - Signed Sealed and Delivered (Limited Vinyl)', False), ("Stevie Wonder - Signed, Sealed, Delivered I'm Yours", False),
    ('Stevie Wonder: Signed, Sealed + Delivered LP', False), ('Stevie Wonder - Signed-Sealed-Delivered', False),
    ("Peter Frampton - Signed, Sealed, Delivered (I'm Yours)", False), ('Wet Leg - Unsigned LP', False), ('Wet Leg LP (Autographed)', True),
    ('Wet Leg - Hand-Signed Edition', True), ('Stevie Wonder - Signed Sealed & Delivered 180g LP', False), ('Stevie Wonder - Signed Sealed Delivered', False),
    ('Signed, Sealed, Delivered: Motown LP', False), ('Stevie Wonder - Signed, Sealed... Delivered', False)])
def test_signed_in_the_exam(title, yes):
    assert is_signed({"title": title}) is yes


@pytest.mark.parametrize("post,known", [
    ('X - Y Vinyl\nPrice: £29.99\nStock: 120\nLimited to 500 copies', '500/capped/'), ('X - Y Vinyl\nLimited to 500 copies. In stock now', '500/capped/'),
    ('X - Y Vinyl\nLimited to 500 copies, in stock now', '500/capped/'), ('X - Y Vinyl\nLimited to 500 copies. Only 20 left!', '500/capped/'),
    ('X - Y Vinyl\nLimited to 500 copies | Only 20 left', '500/capped/'), ('X - Y Vinyl\nLimited pressing of 1000. Low stock', '1000/capped/'),
    ('X - Y Vinyl\n500 copies only, low stock', '500/capped/'), ('X - Y Vinyl\nOnly 500 copies, selling fast, limited stock', '500/capped/'),
    ('X - Y Vinyl\n1,000 copies worldwide - very limited stock', '1000/capped/'), ('X - Y Vinyl\nSplatter vinyl, 300 copies only, few left', '300/capped/'),
    ('X - Y Vinyl\nJust 300 copies, not many left', '300/capped/'), ('X - Y Vinyl\nStrictly 300 copies - limited stock remaining', '300/capped/'),
    ('X - Y Vinyl\nHand-numbered, limited stock', '#/capped/'), ('X - Y Vinyl\nSigned & numbered. Stock: 25', '#/capped/'),
    ('X - Y Vinyl\nPre-order\nStock: 45', '/vault/'), ('X - Y Vinyl\nPre-order\nOnly 20 copies in stock', '/vault/'),
    ('X - Y Vinyl\nPre-order\nOnly 20 copies available', '/vault/'), ('X - Y Vinyl\nPre-order\nAvailable: 45 copies', '/vault/'),
    ('X - Y Vinyl\nPre-order\n300 copies available worldwide', '300/capped/'), ('X - Y Vinyl\nPre-order\n500 copies available', '500/capped/'),
    ('X - Y Vinyl\nPre-order. Released 12 February 2027. Stock: 45', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order. In stock 12 February 2027', '/unstated/2027-02-12'), ('X - Y Vinyl\nPre-order | In stock 12/02/2027', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nExpected in stock: 12/02/2027', '/unstated/2027-02-12'), ('X - Y Vinyl\nPre-order\nBack in stock 2027-02-12', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nRelease date: 12/02/2027 | Stock: 45', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nRelease date: 12/02/2027, limited stock', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order, released 12/02/2027, low stock', '/unstated/2027-02-12'), ('X - Y Vinyl\nVault closes in 3 days, stock: unlimited', '/vault/'),
    ('X - Y Vinyl\nLimited availability - 500 copies', '500/capped/'), ('X - Y Vinyl\nIndie exclusive - 500 copies - limited availability', '500/capped/'),
    ('X - Y Vinyl\nAvailability: In stock\nLimited to 500', '500/capped/'), ('X - Y Vinyl\nLimited edition LP\n500 copies in total', '500/capped/'),
    ('X - Y Vinyl\nTotal: 120', '/unstated/'), ('X - Y Vinyl\nNumbered edition /500\nStock: 12', '500#/capped/'),
    ('X - Y Vinyl\nLtd. to 500 copies worldwide. Stock is limited.', '500/capped/'), ('X - Y Vinyl\nLtd. Edition of 300. Remaining: 12', '300/capped/'),
    ('X - Y Vinyl\nLimited to only 300. 40 left in stock', '300/capped/'), ('X - Y Vinyl\nLimited to 300 with only 40 left', '300/capped/'),
    ('X - Y Vinyl\nLimited edition of just 300, 40 left', '300/capped/'), ('X - Y Vinyl\nEdition of 300 - 12 in stock', '300/capped/'),
    ('X - Y Vinyl\nRun of 300 / 12 in stock', '300/capped/'), ('X - Y Vinyl\n300 pressed worldwide, 12 in stock', '300/capped/'),
    ('X - Y Vinyl\n300 worldwide, 12 in stock', '300/capped/'), ('X - Y Vinyl\n1 of 300, 12 in stock', '300/capped/'),
    ('X - Y Vinyl\n300 made, 12 in stock', '300/capped/'), ('X - Y Vinyl\n/300 - low stock', '300/capped/'),
    ('X - Y Vinyl\nPrice: £29.99 (12 left)\nLimited to 300', '300/capped/'), ('X - Y Vinyl\nRestock! Limited to 300 copies', '300/capped/'),
    ('X - Y Vinyl\nBack in stock: hand-numbered 2LP', '#/capped/'), ('X - Y Vinyl\nStock level (May vary): 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock may be limited, 45 copies available', '/unstated/'), ('X - Y Vinyl\nUpdated 26 Dec 2026 | Stock: 45 copies available', '/unstated/'),
    ('X - Y Vinyl\n26 Dec 2026 - only 20 copies in stock', '/unstated/'), ('X - Y Vinyl\nOnly 45 copies left as of 26 December', '/unstated/'),
    ('X - Y Vinyl\nStock checked 26 Dec 2026: only 45 copies', '/unstated/'), ('X - Y Vinyl\nOnly 45 copies in stock, may sell out fast', '/unstated/'),
    ('X - Y Vinyl\nBack in print, 500 copies on red vinyl', '500/capped/'), ('X - Y Vinyl\nLimited to 500 copies, once they are gone they are gone', '500/capped/'),
    ('X - Y Vinyl\nMarble vinyl stock - 45 copies', '/unstated/'), ('X - Y Vinyl\nStock (Marble) - 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock (Marbled Red LP) - 45 copies', '/unstated/'), ('X - Y Vinyl\nStock (UK) - 120 copies', '/unstated/'),
    ('X - Y Vinyl\nMarbled Vinyl: 45 copies in stock', '/unstated/'), ('X - Y Vinyl\nMarbled Vinyl - 45 copies (in stock)', '/unstated/'),
    ('X - Y Vinyl\nMarket stock: 45 copies', '/unstated/'), ('X - Y Vinyl\nStock: Marble LP - 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock: Marble LP (45 copies)', '/unstated/'), ('X - Y Vinyl\nStock: Red LP (45 copies)', '/unstated/'),
    ('X - Y Vinyl\nStock: Marbled LP - 45 units', '/unstated/'), ('X - Y Vinyl\nMarbled LP [45 units] in stock', '/unstated/'),
    ('X - Y Vinyl\nStock: 45 (26 Dec 2026)', '/unstated/'), ('X - Y Vinyl\nStock as of 26 Dec: 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock 26 Dec 2026 - 45 copies', '/unstated/'), ('X - Y Vinyl\nStock on 26 December, 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock update 26 December - 45 copies', '/unstated/'), ('X - Y Vinyl\nMarch stock: 45 copies', '/unstated/'),
    ('X - Y Vinyl\nStock due March - 45 copies', '/unstated/'), ('X - Y Vinyl\nIn stock: January - 45 copies', '/unstated/'),
    ('X - Y Vinyl\nNumbered edition - 45 copies in stock', '#/capped/'), ('X - Y Vinyl\nHand-numbered. Stock: 45', '#/capped/'),
    ('X - Y Vinyl\n500 copies only - limited availability', '500/capped/'), ('X - Y Vinyl\n500 copies only, limited availability', '500/capped/'),
    ('X - Y Vinyl\nOnly 500 copies. Limited availability.', '500/capped/'), ('X - Y Vinyl\nLimited availability, only 500 copies', '500/capped/'),
    ('X - Y Vinyl\nOnly 500 copies, very few remaining', '500/capped/'), ('X - Y Vinyl\nLimited 500 copies, few remaining', '500/capped/'),
    ('X - Y Vinyl\nOnly 300 copies, 1 per customer, limited availability', '300/capped/'), ('X - Y Vinyl\nOne of 500 copies, limited availability', '500/capped/'),
    ('X - Y Vinyl\nAvailable: Friday 10am - 500 copies only', '500/capped/'), ('X - Y Vinyl\nAvailable - 500 copies worldwide', '500/capped/'),
    ('X - Y Vinyl\nAvailable: 500 copies only', '500/capped/'), ('X - Y Vinyl\nAvailable: Friday 10am, 500 copies only', '500/capped/'),
    ('X - Y Vinyl\nAvailable - only 500 copies', '500/capped/'), ('X - Y Vinyl\nNow available: 500 copies on splatter vinyl', '500/capped/'),
    ('X - Y Vinyl\nNow available - 500 copies on splatter vinyl', '500/capped/'), ('X - Y Vinyl\nNow available – only 500 copies on splatter', '500/capped/'),
    ('X - Y Vinyl\nPre-orders now available - just 300 copies', '300/capped/'), ('X - Y Vinyl\nVault closes Sunday - limited availability', '/vault/'),
    ('X - Y Vinyl\nPre-order window closes Sunday, limited availability', '/vault/'), ('X - Y Vinyl\nMade to order, availability: open', '/vault/'),
    ('X - Y Vinyl\nAvailability: Pre-order, made to order', '/vault/'), ('X - Y Vinyl\nTimed edition - available: 48 hours', '/vault/'),
    ('X - Y Vinyl\nNow available - timed edition, open for 48 hours', '/vault/'), ('X - Y Vinyl\nAvailability: 12/02/2027', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nAvailability: 12 February 2027', '/unstated/2027-02-12'), ('X - Y Vinyl\nPre-order\nAvailable: 12 February 2027', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nAvailable: 2027-02-12', '/unstated/2027-02-12'), ('X - Y Vinyl\nPre-order\nAvailable - 12.02.2027', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nAvailable: 12-02-2027', '/unstated/2027-02-12'), ('X - Y Vinyl\nPre-order\nAvailable: 12.02.27', '/unstated/2027-02-12'),
    ('X - Y Vinyl\nPre-order\nIn stock 12-02-27', '/unstated/2027-02-12'), ('X - Y Vinyl\nTotal: £34.98 inc delivery\nLimited to 500', '500/capped/')])
def test_a_channels_post_in_the_exam(post, known):
    """What is left of a post without its stock lines: copies, "#" for numbered / the edition / when it is out."""
    title, today = post.split("\n")[0], date(2026, 12, 26)
    facts = facts_of(title, new_release.without_stock(post), sort="pre-order" if new_release._PRE_ORDER_RE.search(post) else "", today=today)
    assert f"{facts['copies'] or ''}{'#' if facts['numbered'] else ''}/{edition_of(facts, today)}/{facts['out_on']}" == known


@pytest.mark.parametrize("title,new", [
    ('The Used - In Love and Death (Red Vinyl LP)', True), ('Secondhand Serenade - A Twist In My Story LP', True),
    ('The Beatles - Second Hand Songs? Live at the BBC 3LP', True), ('Used To Be Young - The Remixes 12" Vinyl', True), ("I'm Not Used To This - Marika Hackman LP", True),
    ('The Beatles - Abbey Road LP (Used - Very Good)', False), ('The Clash - London Calling 2LP (1979 Original, EX/VG+)', False),
    ('Led Zeppelin - IV LP (Pre-Loved)', False), ('Kraftwerk - Autobahn (Vinyl, VG+/VG+, 1974 UK Pressing)', False), ('Steely Dan - Aja (2nd Hand LP)', False),
    ('The Who - Tommy 2LP, cover VG, vinyl EX', False), ('Led Zeppelin III LP - 1970 plum label original, VG', False)])
def test_new_or_used_in_everyday_words(title, new):
    assert is_record(title) is new


@pytest.mark.parametrize("title,yes", [
    ('Stevie Wonder - Signed, Sealed & Delivered LP', False), ('Craig David - Signed Sealed Delivered 12" Vinyl', False)])
def test_signed_in_everyday_words(title, yes):
    assert is_signed({"title": title}) is yes


@pytest.mark.parametrize("post,known", [
    ('**Turnstile - Never Enough**\n**Price:** £27.99\n**Stock:** 34\n**Limited to:** 500', '500/capped/'),
    ('RSD 2027 | Doves - B-Sides\nQuantity pressed: 1,500\n£34.99', '1500/capped/'),
    ('Four Tet - Three (Transparent)\nTotal pressing 1000 copies.\nOur stock: 25\nPrice £28.99', '1000/capped/'),
    ('Phoebe Bridgers - Punisher\nJust landed: 15 copies\nPrice: £24.99', '/unstated/'),
    ('Stereolab - Dots and Loops 3LP\nOur allocation: 50 copies\n£34.99', '/unstated/'),
    ('Brandon Sanderson - Isles of the Emberdark (Waterstones exclusive)\nPublished 4 February 2027\n£22', '/unstated/2027-02-04'),
    ('Gorillaz - The Mountain (24 Hour Edition)\nOn sale for 24 hours only\n£30\nNo limit on copies', '/vault/'),
    ('The Strokes - Is This It (Red)\nLimited to 500 per store\nStock: 90\n£25', '/unstated/'), ('Low Roar - Maybe Tomorrow\n500 x clear blue\n£29', '500/capped/'),
    ('Pre-order: Haken - Affinity\n300x orange 2LP\n£33.99\nRelease date 29.01.2027', '300/capped/2027-01-29'),
    ('Paramore - Riot! (Silver)\n£28.99\nOnly 20 available', '/unstated/')])
def test_a_channels_post_in_everyday_words(post, known):
    test_a_channels_post_in_the_exam(post, known)
