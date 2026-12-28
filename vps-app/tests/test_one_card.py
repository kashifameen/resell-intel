"""The feed shows each product once, with its newest price (services/one_card.py)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, User, UserDealState
from app.services import one_card
from app.services.one_card import Post, group, same_product

NOW = datetime.now(timezone.utc)
JEANS = "Diesel D-Strukt Slim Jeans (House of Fraser, colcode 64955642)"
JEANS_URL = "https://www.houseoffraser.co.uk/brand/diesel/d-strukt-slim-jeans-649556#colcode=64955642"
BUNDLE = "Pokemon TCG Mega Evolution Delta Reign Booster Bundle (6 packs, sealed)"


def _deal(deal_id: str, price: float = 30.0, hours: float = 1, *, title: str = JEANS, url: str = JEANS_URL, shop: str = "House of Fraser", ok: bool = True,
          net: float = 30.0, **kw) -> Deal:
    return Deal(id=deal_id, guild_name="g", channel_name=kw.pop("channel", "frasers-discount"), channel_id="1", raw_text=title, title=title, retailer=shop,
                buy_url=url, buy_price_gbp=price, avg_sold_price_gbp=kw.pop("sold", 75.0), fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=3, net_profit_gbp=net,
                net_roi_pct=60, qualified=ok, ingested_at=NOW - timedelta(hours=hours), category=kw.pop("category", "clothes"), **kw)


def _add(app, *deals) -> None:
    with app.state.session_factory() as db:
        db.add_all(deals)
        db.commit()


def _ids(page: str) -> list[str]:
    return re.findall(r'data-deal="([^"]+)"', page)


def _card(page: str, deal_id: str) -> str:
    return re.search(rf'<article id="deal-{deal_id}".*?</article>', page, re.DOTALL)[0]


def _post(title: str, url: str = "", shop: str = "Argos", price: float = 20, hours: float = 1, **kw) -> Post:
    return Post(id=kw.pop("id", f"{title}{url}{hours}"), title=title, url=url, shop=shop, channel="c", price=price, when=NOW - timedelta(hours=hours),
                qualified=kw.pop("qualified", True), category="retail_tech", dead=kw.pop("dead", False), mine=kw.pop("mine", False),
                bundle=kw.pop("bundle", False), **kw)


def test_the_jeans_posted_five_times_are_one_card(app):
    """24 Dec: five cards for one pair of jeans, £37 on three days and £30 on two."""
    _add(app, _deal("d5", 30, 4), _deal("d4", 30, 32), _deal("d3", 37, 50), _deal("d2", 37, 74), _deal("d1", 37, 120))
    page = TestClient(app).get("/").text
    assert _ids(page) == ["d5"]
    card = _card(page, "d5")
    assert "Posted 5× · was £37.00" in card and card.count('href="/reports/d3"') == 1
    assert "1 deal<" in page and re.search(r"Everything <small>1<", page) and re.search(r"Clothes &amp; shoes <small>1<", page)
    assert re.search(r">Winners</dt><dd[^>]*>1<", page) and re.search(r">Checked</dt><dd[^>]*>5<", page)


@pytest.mark.parametrize("sort", ["newest", "profit", "roi", "speed", "confidence"])
def test_the_newest_post_is_the_card_in_every_order(app, sort):
    _add(app, _deal("new", 37, 2, net=20), _deal("old", 30, 30, net=40), _deal("other", 10, 5, title=BUNDLE, url="https://a.co.uk/p/1", net=25, category="trading_cards"))
    page = TestClient(app).get(f"/?sort={sort}").text
    assert sorted(_ids(page)) == ["new", "other"]
    assert _ids(page) == (["other", "new"] if sort == "profit" else ["new", "other"])


@pytest.mark.parametrize(("title", "other"), [
    ("Ring Pan-Tilt Indoor Plug-In CCTV Security Camera - White", "Ring Pan-Tilt Indoor Plug-In CCTV Security Camera - Black"),
    ("Dreamland Luxury Faux Fur Husky Heated Throw - Large", "Dreamland Luxury Faux Fur Husky Heated Throw - Small"),
    (JEANS, JEANS.replace("64955642", "64955655")),
    ("Levi's 501 Original Fit Jeans W32 L32", "Levi's 501 Original Fit Jeans W34 L32"),
    ("Samsung 990 Pro 1TB SSD", "Samsung 990 Pro 2TB SSD"),
    ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions Booster Bundle"),
    ("LEGO Star Wars 75355 X-Wing", "LEGO Star Wars 75355 X-Wing Display Stand"),
    ("LEGO 76178 Daily Bugle", "LEGO 10326 Natural History Museum"),
    ("EA Sports FC 27 (Xbox Series X)", "EA Sports FC 27 (PS5)"),
])
def test_two_products_stay_two_cards(title, other):
    a, b = _post(title, "https://shop.co.uk/p/1"), _post(other, "https://shop.co.uk/p/2")
    assert not same_product(a, b) and not same_product(b, a) and len(group([a, b])) == 2


@pytest.mark.parametrize(("title", "other"), [
    ("Dune: Awakening Day One Edition PS5", "Dune: Awakening Day One Edition (PlayStation 5)"),
    ("LEGO 40899 ASTRO BOT (PlayStation Direct)", "LEGO PlayStation 40899 Astro Bot"),
    (BUNDLE, "Pokemon TCG Mega Evolution Delta Reign Booster Bundle (6 packs)"),
])
def test_one_product_at_two_shops_is_one_card(title, other):
    a, b = _post(title, "https://one.co.uk/p/1"), _post(other, "https://two.co.uk/p/2", shop="Smyths")
    assert same_product(a, b) and same_product(b, a) and len(group([a, b])) == 1


def test_a_name_that_fits_many_things_is_one_product_only_on_one_page():
    shirt = _post("Nike T-Shirt", "https://jd.co.uk/p/1", "JD")
    assert not same_product(shirt, _post("Nike T-Shirt", "https://jd.co.uk/p/2", "JD", hours=5))
    assert not same_product(shirt, _post("Nike T-Shirt", "", "Sports Direct", hours=5))
    assert same_product(shirt, _post("Nike T-Shirt", "https://jd.co.uk/p/1", "JD", hours=5))
    instore = _post("Costco Mini Tin 5 Pack", "", "Costco")
    assert same_product(instore, _post("Costco Mini Tin 5 Pack", "", "Costco", hours=30))


def test_one_address_for_many_products_does_not_make_them_one():
    """PlayStation Direct: every product has the same address, and only what follows the "?" differs."""
    url = "https://www.playstation.com/api/pdp-redirect/?locale=en-gb&id="
    assert not same_product(_post("PS5 Disc Console 1TB - EA SPORTS FC 26 Bundle", url + "1"), _post("LEGO 40899 ASTRO BOT (PlayStation Direct)", url + "2"))


def test_a_cheaper_shop_is_named_on_the_card(app):
    _add(app, _deal("mm", 38.95, 2, title=BUNDLE, url="https://magicmadhouse.co.uk/p/1", shop="Magic Madhouse", category="trading_cards"),
         _deal("cc", 28.75, 6, title=BUNDLE, url="https://chaoscards.co.uk/p/1", shop="Chaos Cards", category="trading_cards"))
    page = TestClient(app).get("/").text
    assert _ids(page) == ["mm"]
    assert re.search(r"data-cheaper[^>]*>Cheaper at Chaos Cards: £28\.75, posted 6h ago\. <a href=\"/reports/cc\"", _card(page, "mm"))
    # found by the other shop's name too, and the script on the page can find it as well
    assert _ids(TestClient(app).get("/?q=chaos").text) == ["mm"] and "chaos" in re.search(r'data-words="([^"]*)"', _card(page, "mm"))[1]


def test_a_cheaper_price_of_weeks_ago_is_no_longer_offered(app):
    _add(app, _deal("mm", 38.95, 2, title=BUNDLE, url="https://magicmadhouse.co.uk/p/1", shop="Magic Madhouse"),
         _deal("cc", 28.75, 24 * 9, title=BUNDLE, url="https://chaoscards.co.uk/p/1", shop="Chaos Cards"))
    page = TestClient(app).get("/").text
    assert _ids(page) == ["mm"] and "data-cheaper" not in page and "£28.75 at Chaos Cards, 9d ago" in page


def test_a_price_that_is_over_leaves_the_winners(app):
    """The same page asked £30 yesterday and £60 today: the £30 card must not stand on the feed as if it were still so."""
    _add(app, _deal("old", 30, 30), _deal("new", 60, 1, ok=False, net=-5))
    guest = TestClient(app)
    assert _ids(guest.get("/").text) == []
    page = guest.get("/?hide_dq=0").text
    assert _ids(page) == ["new"] and "was £30.00" in _card(page, "new")
    assert re.search(r">Winners</dt><dd[^>]*>0<", page)


def test_a_loser_at_another_shop_does_not_hide_the_winner(app):
    _add(app, _deal("win", 28, 9, title=BUNDLE, url="https://a.co.uk/p/1", shop="Chaos Cards"),
         _deal("dear", 60, 1, title=BUNDLE, url="https://b.co.uk/p/1", shop="Argos", ok=False, net=2))
    guest = TestClient(app)
    assert _ids(guest.get("/").text) == ["win"] and _ids(guest.get("/?hide_dq=0").text) == ["win"]
    # and it is not listed a second time among those that lost
    assert _ids(guest.get("/?filter=disqualified").text) == [] and _ids(guest.get("/?filter=near_miss").text) == []


def test_a_loser_from_the_same_page_that_costs_no_more_keeps_the_winner(app):
    """A second look that valued it lower is an opinion, not a new price: nothing is hidden for it."""
    _add(app, _deal("win", 30, 30), _deal("again", 30, 1, ok=False, net=2))
    assert _ids(TestClient(app).get("/").text) == ["win"]


def test_a_sold_out_page_takes_its_earlier_posts_along(app):
    _add(app, _deal("new", 30, 1, link_status="sold"), _deal("old", 30, 30),
         _deal("else", 30, 40, url="https://www.sportsdirect.com/p/1", shop="Sports Direct"))
    page = TestClient(app).get("/").text
    assert _ids(page) == ["else"] and "data-cheaper" not in page


def test_out_of_stock_does_not_bring_the_day_before_back(app, client):
    _add(app, _deal("new", 30, 1), _deal("old", 30, 30), _deal("older", 37, 60), _deal("ring", 20, 3, title="Ring Battery Video Doorbell Pro", url="https://argos.co.uk/p/9", shop="Argos"))
    assert client.post("/deals/new/out-of-stock").status_code == 200
    with app.state.session_factory() as db:
        assert {d.id: d.link_status for d in db.query(Deal)} == {"new": "sold", "old": "sold", "older": "sold", "ring": "unchecked"}
    assert _ids(client.get("/").text) == ["ring"]


def test_moved_to_another_shop_it_is_not_cheaper_at_the_shop_that_sold_out(app, client):
    _add(app, _deal("new", 30, 1, also_at_json='[{"retailer": "Flannels", "url": "https://www.flannels.com/p/1", "price_gbp": 34}]'), _deal("old", 28, 30))
    assert client.post("/deals/new/out-of-stock").status_code == 200
    page = client.get("/").text
    assert _ids(page) == ["new"] and "Flannels" in _card(page, "new") and "data-cheaper" not in page


def test_dismissing_the_card_covers_the_posts_before_it(app, client):
    _add(app, _deal("new", 30, 1), _deal("old", 37, 30))
    assert "Posted 2×" in client.post("/deals/new/status", data={"status": "watching"}).text  # the card drawn anew still says so
    client.post("/deals/new/status", data={"status": "passed"})
    assert _ids(client.get("/").text) == [] and _ids(client.get("/?filter=passed").text) == ["new"]
    assert re.search(r"Everything <small>0<", client.get("/").text)
    assert _ids(TestClient(app).get("/").text) == ["new"]  # only for the one who dismissed it
    client.post("/deals/new/status", data={"status": "new"})  # Undo
    assert _ids(client.get("/").text) == ["new"]
    client.post("/deals/new/status", data={"status": "passed"})
    _add(app, _deal("newest", 25, 0.1))
    assert _ids(client.get("/").text) == ["newest"]  # a later post is news again


def test_what_you_did_with_an_earlier_post_is_on_the_card(app, client):
    _add(app, _deal("new", 30, 1), _deal("old", 37, 30))
    client.post("/deals/old/status", data={"status": "bought"})
    page = client.get("/").text
    assert _ids(page) == ["new"] and "✓ Bought before" in page and "(bought)" in page
    assert _ids(client.get("/?filter=bought").text) == ["old"]  # your own lists show the post itself
    assert "Bought before" not in TestClient(app).get("/").text


def test_your_own_scan_is_a_card_of_its_own(app, client):
    with app.state.session_factory() as db:
        me = db.query(User).filter(User.is_admin.is_(True)).one().id
    _add(app, _deal("shared", 30, 10), _deal("scan", 80, 1, owner_user_id=me, ok=False, net=-20), _deal("scan2", 25, 2, owner_user_id=me))
    assert _ids(client.get("/").text) == ["scan2", "shared"]
    assert _ids(client.get("/?filter=scans").text) == ["scan", "scan2"]


def test_new_deals_are_counted_by_product(app):
    since = (NOW - timedelta(hours=3)).isoformat()
    _add(app, _deal("a", 30, 1), _deal("b", 37, 2), _deal("c", 20, 1, title="Ring Battery Video Doorbell Pro", url="https://argos.co.uk/p/9", shop="Argos"), _deal("d", 37, 9))
    assert TestClient(app).get("/feed/new", params={"since": since}).json() == {"count": 2}


def test_the_newest_is_the_one_posted_last_not_the_one_valued_last(app):
    """The hourly check values old posts late: a post of this morning is no newer price than one of noon."""
    _add(app, _deal("noon", 30, 2, posted_at=NOW - timedelta(hours=2)), _deal("late", 37, 1, posted_at=NOW - timedelta(hours=8)))
    assert _ids(TestClient(app).get("/").text) == ["noon"]


def test_categories_and_gems_count_products(app):
    _add(app, _deal("j2", 30, 1), _deal("j1", 37, 30), _deal("p2", 30, 2, title=BUNDLE, url="https://a.co.uk/p/1", category="trading_cards", is_gem=True),
         _deal("p1", 30, 40, title=BUNDLE, url="https://a.co.uk/p/1", category="trading_cards", is_gem=True))
    guest = TestClient(app)
    page = guest.get("/?category=clothes").text
    assert _ids(page) == ["j2"] and re.search(r"Everything <small>2<", page) and re.search(r"Sealed TCG <small>1<", page)
    assert _ids(guest.get("/?filter=gems").text) == ["p2"]


def test_a_long_feed_is_drawn_quickly(app):
    """Every post is compared with those that share its name only, and a title is worked out once."""
    posts = [_post(f"Ring Battery Video Doorbell Pro {4000 + n % 300}", f"https://argos.co.uk/p/{n % 300}", hours=n / 10, id=str(n)) for n in range(3000)]
    group(posts)
    import time

    start = time.process_time()
    cards = group(posts)
    assert len(cards) == 300 and time.process_time() - start < 1.5


# ---- what an independent reviewer found before it went live (24 Dec), with their examples ----------------------------------------------
ETB = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
ETB_URL = "https://www.argos.co.uk/product/1234567"


SONY = "Sony WH-1000XM5 Wireless Headphones"


def test_a_post_that_names_no_colour_does_not_make_black_and_silver_one(app):
    cards = group([_post(SONY, "https://amazon.co.uk/dp/B0AAAAAAA1", "Amazon", 260, 1, qualified=False), _post(f"{SONY} - Black", "https://argos.co.uk/p/1", "Argos", 180, 5),
                   _post(f"{SONY} - Silver", "https://currys.co.uk/p/1", "Currys", 170, 9)])
    assert [len(c.posts) for c in cards] == [2, 1] and cards[0].head().shop == "Argos" and cards[0].cheaper_than(cards[0].head()) is None


HOF = "https://www.houseoffraser.co.uk/brand"


@pytest.mark.parametrize(("title", "url", "other"), [
    ("Women's Athletics Tank Vest", f"{HOF}/nike/womens-athletics-tank-vest-341122", f"{HOF}/fear-of-god/womens-athletics-tank-vest-6"),
    ("Lacoste Men's Slim Fit Joggers", f"{HOF}/lacoste/tracksuit-bottoms-595028", f"{HOF}/lacoste/tracksuit-bottoms-595031"),
    ("Pokemon TCG 30th Celebration Mini Tin", "https://magicmadhouse.co.uk/30th-mini-tin-pikachu", "https://magicmadhouse.co.uk/30th-mini-tin-eevee"),
])
def test_two_pages_of_one_shop_are_two_products_however_alike_the_titles(title, url, other):
    assert len(group([_post(title, url, "S"), _post(title, other, "S", hours=5)])) == 2


@pytest.mark.parametrize(("url", "other"), [
    ("https://www.amazon.co.uk/dp/B0DYR8D7YC", "https://www.amazon.co.uk/Pokemon-Elite-Trainer/dp/B0DYR8D7YC/ref=sr_1_1?tag=x"), ("https://www.hotukdeals.com/deals/etb-1", "https://www.hotukdeals.com/deals/etb-2"),
    (ETB_URL, f"{ETB_URL}?utm_source=x"), (f"{ETB_URL}?variant=5", ETB_URL),
])
def test_one_page_under_two_addresses_is_one_product(url, other):
    assert len(group([_post(ETB, url), _post(ETB, other, hours=5)])) == 1


@pytest.mark.parametrize(("title", "other", "one"), [
    ("Ring Battery Video Doorbell (Newest Gen) Retinal 2K & Chime - Speckled Grey", "Ring Battery Video Doorbell Retinal 2K with Chime - Speckled Grey", True),
    ("Mario Kart World Nintendo Switch 2 - Free C&C", "Mario Kart World (Nintendo Switch 2)", True),
    ("Sony DualSense PS5 Wireless Controller - Midnight Black", "PS5 DualSense Wireless Controller - Midnight Black", True),
    ("Pokemon Prismatic Evolutions Elite Trainer Box", "Pokemon Prismatic Evolutions Booster Bundle", False),  # a page that lists many products
    ("Sony DualSense Wireless Controller - Midnight Black", "Sony DualSense Wireless Controller - White", False),
    ("Levi's 501 Jeans W32 L32", "Levi's 501 Original Jeans W34 L32", False),
])
def test_one_page_with_the_title_worded_differently(title, other, one):
    new, old = _post(other, "https://www.argos.co.uk/product/8467030", price=89.99, qualified=False), _post(title, "https://www.argos.co.uk/product/8467030", price=44.99, hours=30)
    cards = group([new, old])
    assert (len(cards) == 1) is one and (old.id in cards[0].over) is one


def test_a_later_price_through_hotukdeals_ends_the_earlier_one():
    """Every post there has an address of its own, so the shop stands for the page."""
    def post(n, shop, price, hours, **kw):
        return _post("Dune: Awakening Day One Edition PS5", f"https://www.hotukdeals.com/deals/dune-{n}", f"{shop} (via HotUKDeals)", price, hours, id=str(n), **kw)

    old, dearer = post(1, "Amazon", 20, 30), post(2, "Amazon", 35, 6, qualified=False)
    assert group([old, dearer])[0].over == {"1"}
    card = group([old, dearer, post(3, "Argos", 30, 1)])[0]
    assert card.head().id == "3" and card.cheaper_than(card.head()) is None


def test_only_what_a_shop_asked_last_can_be_cheaper_there():
    def post(url, shop, price, hours):
        return _post("LEGO 40899 ASTRO BOT", url, shop, price, hours, id=shop + str(price))

    argos, boots, dearer = post("https://argos.co.uk/1", "Argos", 30, 1), post("https://boots.com/1", "Boots", 20, 30), post("https://boots.com/2", "Boots", 35, 6)
    assert group([argos, boots])[0].cheaper_than(argos) == boots
    (card,) = group([argos, boots, dearer])
    assert card.cheaper_than(argos) is None


@pytest.mark.parametrize(("title", "other"), [
    ("Pokemon TCG Journey Together Booster Box (18 packs), sealed", "Pokemon TCG Journey Together Booster Box (36 packs), sealed"),
    ("Pokemon Destined Rivals Booster Box 36x Packs", "Pokemon Destined Rivals Booster Box 18x Packs"),
    ("Pokemon Scarlet Nintendo Switch", "Pokemon Violet Nintendo Switch"), ("Pokemon Sword (Nintendo Switch)", "Pokemon Shield (Nintendo Switch)"),
])
def test_half_a_box_and_the_other_of_two_games_have_their_own_card(title, other):
    assert len(group([_post(title, "https://one.co.uk/1", "One"), _post(other, "https://two.co.uk/1", "Two", hours=4)])) == 2


def test_a_dismissed_product_stays_dismissed_when_the_dismissed_posts_link_dies(app, client):
    dune = dict(title="Dune: Awakening Day One Edition PS5", category="retail_tech")
    _add(app, _deal("smyths", 21.99, 2, url="https://www.hotukdeals.com/deals/dune-1", shop="Smyths", **dune), _deal("amazon", 26.99, 5, url="https://www.hotukdeals.com/deals/dune-2", shop="Amazon", **dune))
    assert _ids(client.get("/").text) == ["smyths"]
    client.post("/deals/smyths/status", data={"status": "passed"})
    assert _ids(client.get("/").text) == []
    with app.state.session_factory() as db:
        db.get(Deal, "smyths").link_status = "expired"
        db.commit()
    assert _ids(client.get("/").text) == []


def test_bought_before_is_still_said_when_that_posts_link_has_died(app, client):
    _add(app, _deal("new", 30, 1, title=BUNDLE, url="https://chaoscards.co.uk/p/1", shop="Chaos Cards"), _deal("old", 32, 30, title=BUNDLE, url="https://magicmadhouse.co.uk/p/1", shop="Magic Madhouse"))
    client.post("/deals/old/status", data={"status": "bought"})
    assert "data-bought-before" in _card(client.get("/").text, "new")
    with app.state.session_factory() as db:
        db.get(Deal, "old").link_status = "sold"
        db.commit()
    assert "data-bought-before" in _card(client.get("/").text, "new")
    assert "data-bought-before" not in _card(TestClient(app).get("/").text, "new")


def test_an_older_post_valued_late_is_not_announced_as_a_new_deal(app, client):
    _add(app, _deal("noon", 30, 2, posted_at=NOW - timedelta(hours=2)))
    since = (NOW - timedelta(minutes=30)).replace(tzinfo=None).isoformat()
    _add(app, _deal("late", 37, 0.1, posted_at=NOW - timedelta(hours=8)))
    assert _ids(client.get("/").text) == ["noon"] and client.get(f"/feed/new?since={since}").json()["count"] == 0
    _add(app, _deal("fresh", 28, 0.05, posted_at=NOW - timedelta(minutes=3)))
    assert client.get(f"/feed/new?since={since}").json()["count"] == 1 and _ids(client.get("/").text) == ["fresh"]


@pytest.mark.parametrize(("title", "stays"), [
    ("Beats Solo 4 On-Ear Headphones - Slate Blue - With Voucher", True), ("Beats Solo 4 On-Ear Headphones - Slate Blue (W/Voucher)", True),
    ("Beats Solo 4 On-Ear Headphones - Slate Blue - Discount at Checkout", True), ("Beats Solo 4 On-Ear Headphones - Slate Blue - (£70.93 With Code Via App)", True),
    ("Beats Solo 4 On-Ear Headphones - Slate Blue", False),
])
def test_the_pages_own_price_does_not_end_the_price_with_a_voucher(title, stays):
    def post(n, title, price, hours, **kw):
        return _post(title, f"https://www.hotukdeals.com/deals/beats-{n}", "Amazon (via HotUKDeals)", price, hours, id=str(n), **kw)

    (card,) = group([post(1, title, 70.93, 20), post(2, "Beats Solo 4 On-Ear Headphones - Slate Blue", 99.99, 3, qualified=False)])
    assert (card.head().id == "1") is stays
    (card,) = group([post(1, title, 70.93, 20), post(2, title, 99.99, 3, qualified=False)])  # with the voucher, and still dearer
    assert card.over == {"1"}


# ---- the second round of review, on the fixes above -------------------------------------------------------------------------------------
@pytest.mark.parametrize(("title", "other"), [
    ("Samsung Galaxy S25 Ultra 256GB", "Samsung Galaxy S25 Ultra 512GB"), ("Samsung Galaxy S25", "Samsung Galaxy S25 Ultra"),
    ("Pokemon TCG 30th Celebration Sylveon ex Box", "Pokemon TCG 30th Celebration Umbreon ex Box"), ("Dior Sauvage Eau de Toilette 60ml", "Dior Sauvage Eau de Toilette 100ml"),
    ("Pokemon TCG 30th Celebration Mini Tin Pikachu", "Pokemon TCG 30th Celebration Mini Tin Eevee"), ("Funko Pop Resident Evil Wesker", "Funko Pop Resident Evil Leon"),
    ("JBL Tune 520BT Wireless Headphones", "JBL Tune 770NC Wireless Headphones"), ("Bose QuietComfort Ultra Headphones", "Bose QuietComfort Ultra Earbuds"),
    ("Men's Nike Air Max 90 Jacket", "Women's Nike Air Max 90 Jacket"),
])
def test_one_page_that_sells_several_keeps_them_apart(title, other):
    """A dearer size on the same page must not take the winner off the feed."""
    winner, dearer = _post(title, "https://www.samsung.com/uk/buy", price=40, hours=30), _post(other, "https://www.samsung.com/uk/buy", price=84, hours=2, qualified=False)
    cards = group([dearer, winner])
    assert len(cards) == 2 and not any(c.over for c in cards)


@pytest.mark.parametrize(("title", "other"), [
    ("PlayStation 5 Digital Console with FC 26 Voucher", "PlayStation 5 Digital Console"), ("Sony DualSense Wireless Controller with Fortnite Code", "Sony DualSense Wireless Controller"),
    ("Meta Quest 3S 128GB with Batman Code", "Meta Quest 3S 128GB"),
])
def test_a_game_that_comes_as_a_code_is_no_discount(title, other):
    assert not one_card.needs_code(title)
    assert len(group([_post(title, "https://www.hotukdeals.com/deals/1", "Amazon (via HotUKDeals)"), _post(other, "https://www.hotukdeals.com/deals/2", "Amazon (via HotUKDeals)", hours=9)])) == 2


def test_what_was_dismissed_stays_so_when_a_later_post_regroups_the_cards(app, client):
    tin = dict(title="Pokemon TCG 30th Celebration Mini Tin", category="trading_cards")
    _add(app, _deal("mm1", 9, 120, url="https://magicmadhouse.co.uk/30th-mini-tin-pikachu", shop="Magic Madhouse", **tin), _deal("cc", 9, 48, url="https://chaoscards.co.uk/prod/30th-mini-tin", shop="Chaos Cards", **tin))
    assert _ids(client.get("/").text) == ["cc"]
    client.post("/deals/cc/status", data={"status": "passed"})
    _add(app, _deal("mm2", 9, 1, url="https://magicmadhouse.co.uk/30th-mini-tin-eevee", shop="Magic Madhouse", **tin))
    assert _ids(client.get("/").text) == ["mm2"] and sorted(_ids(TestClient(app).get("/").text)) == ["mm1", "mm2"]


@pytest.mark.parametrize(("url", "other"), [
    ("https://thecardvault.co.uk/products/prismatic-etb", "https://thecardvault.co.uk/collections/pokemon/products/prismatic-etb"),
    ("https://www.johnlewis.com/pokemon-etb/p115263608", "https://www.johnlewis.com/pokemon-tcg-prismatic-etb/p115263608"),
    ("https://www.smythstoys.com/uk/en-gb/toys/pokemon/etb/p/245553", "https://www.smythstoys.com/uk/en-gb/p/245553"),
    ("https://www.argos.co.uk/product/8467030", "https://www.argos.co.uk/product/8467030/pokemon-etb"),
    ("https://www.currys.co.uk/products/etb-10234567.html", "https://www.currys.co.uk/products/pokemon-etb-10234567.html"),
    ("https://www.very.co.uk/etb/1600123456.prd", "https://www.very.co.uk/pokemon-etb/1600123456.prd"),
])
def test_one_shop_page_under_two_addresses(url, other):
    assert len(group([_post(ETB, url), _post(ETB, other, hours=5)])) == 1 and one_card.page_of(url).id == one_card.page_of(other).id


def test_hotukdeals_posts_that_name_no_shop_are_not_one_shop():
    old, new = (_post(ETB, f"https://www.hotukdeals.com/deals/etb-{n}", "HotUKDeals", price, hours, id=str(n)) for n, price, hours in ((1, 45, 8), (2, 60, 1)))
    (card,) = group([old, new])
    assert not card.over and card.head() == new and card.cheaper_than(new) == old


# ---- the last look before it went live ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("status", "detail", "ids"), [("expired", "price is now £45.00", ["mon"]), ("sold", "sold out at the shop", []), ("expired", "HTTP 404", [])])
def test_the_end_of_a_sale_brings_the_normal_price_back(app, status, detail, ids):
    """£45, then £36 for two days, then £45 again: the link checker calls the £36 post dead, and the page still sells at £45."""
    page = dict(title=ETB, url="https://thecardvault.co.uk/products/prismatic-etb", shop="The Card Vault", category="trading_cards")
    _add(app, _deal("mon", 45, 60, link_status="live", **page), _deal("wed", 36, 6, link_status=status, link_status_detail=detail, **page))
    assert _ids(TestClient(app).get("/").text) == ids


def test_the_link_checker_says_so_in_these_words(app):
    from app.services.link_checker import classify_product_json
    page = dict(title=ETB, url="https://thecardvault.co.uk/products/prismatic-etb", shop="The Card Vault")
    ended, still = (classify_product_json({"available": True, "price": 4500}, asked) for asked in (36.0, 45.0))
    _add(app, _deal("mon", 45, 60, link_status=still.status, link_status_detail=still.detail, **page),
         _deal("wed", 36, 6, link_status=ended.status, link_status_detail=ended.detail, **page))
    assert ended.status == "expired" and _ids(TestClient(app).get("/").text) == ["mon"]


@pytest.mark.parametrize(("price", "text", "dearer", "ids"), [
    (63.70, "", 91.0, ["w"]), (63.70, "", 85.0, []),  # £63.70 is £91 with Argos' 30% code
    (49.99, "Price: £49.99\nApply the 40% voucher on the page", 83.0, ["w"]), (49.99, "Price: £49.99\nProduct code: 123", 83.0, []),
])
def test_the_shelf_price_does_not_end_a_price_with_a_code(app, price, text, dearer, ids):
    throw = dict(title="Dreamland Luxury Faux Fur Husky Heated Throw - Large", url="https://www.argos.co.uk/product/9522204", shop="Argos", category="retail_tech")
    winner = _deal("w", price, 30, **throw)
    winner.raw_text = text or throw["title"]
    _add(app, winner, _deal("later", dearer, 2, ok=False, net=-5, **throw))
    assert _ids(TestClient(app).get("/").text) == ids


def test_bought_long_ago_is_still_said(app, client):
    _add(app, _deal("new", 30, 1, title=BUNDLE, url="https://chaoscards.co.uk/p/1", shop="Chaos Cards"),
         _deal("old", 32, 24 * 40, title=BUNDLE, url="https://magicmadhouse.co.uk/p/1", shop="Magic Madhouse", link_status="sold"))
    client.post("/deals/old/status", data={"status": "bought"})
    assert "data-bought-before" in _card(client.get("/").text, "new")


def test_the_deals_of_years_do_not_slow_the_feed_down(app):
    """Dead deals are never removed. Only those on a page that is on the feed are looked at, and no title of the others is worked out."""
    with app.state.session_factory() as db:
        db.add_all([_deal(f"d{i}", 20, 2 + i % 400, title=f"LEGO City {10000 + i} Set Number {i}", url=f"https://shop{i % 40}.co.uk/p/{i}", link_status="sold") for i in range(3000)])
        db.add(_deal("live", 20, 500))
        db.commit()
        one_card._key.cache_clear()
        assert [c.head().id for c in one_card.feed_cards(db, None)] == ["live"]
        assert one_card._key.cache_info().currsize <= 2


def test_two_colour_codes_of_one_page_are_one_card(app):
    """The live feed on 24 Dec: the jeans the user asked about came under two colour codes, with one title."""
    other = JEANS_URL.replace("64955642", "64955655")
    _add(app, _deal("d5", 30, 7, url=other), _deal("d4", 30, 34, url=other), _deal("d3", 37, 60), _deal("d2", 37, 74), _deal("d1", 37, 120))
    page = TestClient(app).get("/").text
    assert _ids(page) == ["d5"] and "Posted 5× · was £37.00" in _card(page, "d5")


def test_a_dearer_colour_does_not_end_the_cheaper_one(app):
    other = JEANS_URL.replace("64955642", "64955655")
    _add(app, _deal("win", 30, 30), _deal("dearer", 60, 2, url=other, ok=False, net=-5))
    assert _ids(TestClient(app).get("/").text) == ["win"]
    assert len(group([_post(JEANS, JEANS_URL), _post(JEANS.replace("64955642", "64955655"), other, hours=4)])) == 2  # where the title names the colour
