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
                buy_url=url, buy_price_gbp=price, avg_sold_price_gbp=75.0, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=3, net_profit_gbp=net,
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
    assert "1 deal<" in page and re.search(r"Everything <small>1<", page) and re.search(r"Clothes <small>1<", page)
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
