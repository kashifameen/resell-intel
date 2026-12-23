"""Buy-link checker: page classification, the 2-strike hide rule, feed filtering and the batch runner."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient

from app.models import Deal, User, UserDealState
from app.services.link_checker import (LinkCheck, apply_check, classify_buy_link, classify_page, classify_product_json,
                                       due_deal_ids, run_link_check)

from conftest import login

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _deal(deal_id: str, *, title: str = "Pokemon 151 Booster Bundle", buy_url: str = "https://shop.example.com/p/151",
          link_status: str = "unchecked", ingested_at: datetime | None = None, **extra) -> Deal:
    return Deal(
        id=deal_id, guild_name="UK Cooks", channel_name="tcg", channel_id="1", raw_text=title, title=title,
        retailer="Smyths", buy_url=buy_url, buy_price_gbp=30.0, avg_sold_price_gbp=55.0,
        fee_pct_used=13.0, fee_amount_gbp=7.15, shipping_gbp=3.0, net_profit_gbp=14.85, net_roi_pct=49.5,
        link_status=link_status, ingested_at=ingested_at or datetime.now(timezone.utc), **{"qualified": True, **extra},
    )


# ---------------------------------------------------------------- classification

def test_http_404_and_410_are_expired():
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/p/1", 404, "").status == "expired"
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/p/1", 410, "").status == "expired"


def test_redirect_to_homepage_or_search_is_expired():
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/", 200, "<html>home</html>").status == "expired"
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/search?q=x", 200, "<html></html>").status == "expired"


def test_blocked_or_errors_are_unknown_never_dead():
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/p/1", 429, "").status == "unknown"
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/p/1", 403, "").status == "unknown"
    assert classify_page("https://shop.example.com/p/1", "https://shop.example.com/p/1", 503, "").status == "unknown"


def test_captcha_page_is_unknown():
    body = "<html><title>Pardon Our Interruption</title> please verify you are a human captcha</html>"
    result = classify_page("https://www.ebay.co.uk/itm/123", "https://www.ebay.co.uk/itm/123", 200, body)
    assert result.status == "unknown"


def test_ebay_ended_listing_is_expired():
    body = "<html><div>This listing was ended by the seller because the item is no longer available.</div></html>"
    result = classify_page("https://www.ebay.co.uk/itm/123", "https://www.ebay.co.uk/itm/123", 200, body)
    assert result.status == "expired"


def test_vinted_closed_item_is_sold():
    body = '<script>{"item":{"id":5,"is_closed":true,"title":"Jacket"}}</script>'
    result = classify_page("https://www.vinted.co.uk/items/5-jacket", "https://www.vinted.co.uk/items/5-jacket", 200, body)
    assert result.status == "sold"


def test_json_ld_availability():
    out = '<script type="application/ld+json">{"@type":"Product","offers":{"availability":"https://schema.org/OutOfStock"}}</script>'
    live = '<script type="application/ld+json">{"@type":"Product","offers":{"availability":"https://schema.org/InStock"}}</script>'
    url = "https://shop.example.com/p/1"
    assert classify_page(url, url, 200, out).status == "sold"
    assert classify_page(url, url, 200, live).status == "live"


def test_plain_product_page_is_live():
    url = "https://shop.example.com/p/1"
    assert classify_page(url, url, 200, "<html><h1>Booster</h1><button>Add to basket</button></html>").status == "live"


# ---------------------------------------------------------------- strike rule

def test_two_dead_results_hide_and_live_restores():
    deal = _deal("d1")
    apply_check(deal, LinkCheck("sold", "out of stock"), NOW)
    assert deal.link_status != "sold" and deal.link_dead_strikes == 1  # one blip never hides
    apply_check(deal, LinkCheck("unknown", "HTTP 429"), NOW + timedelta(minutes=20))
    assert deal.link_dead_strikes == 1  # unknown neither adds nor clears a strike
    apply_check(deal, LinkCheck("sold", "out of stock"), NOW + timedelta(minutes=40))
    assert deal.link_status == "sold" and deal.link_dead_since is not None
    apply_check(deal, LinkCheck("live", "in stock"), NOW + timedelta(days=1))
    assert deal.link_status == "live" and deal.link_dead_strikes == 0 and deal.link_dead_since is None


# ---------------------------------------------------------------- feed

def test_feed_hides_dead_deals_but_personal_tabs_keep_them(client: TestClient, app):
    with app.state.session_factory() as db:
        admin = db.query(User).filter(User.is_admin.is_(True)).one()
        db.add(_deal("live-1", title="Still Selling Booster Box"))
        db.add(_deal("dead-1", title="Sold Out Elite Trainer Box", link_status="sold", link_status_detail="Out of stock",
                     link_checked_at=NOW))
        db.add(UserDealState(user_id=admin.id, deal_id="dead-1", status="bought"))
        db.commit()

    feed = client.get("/")
    assert "Still Selling Booster Box" in feed.text
    assert "Sold Out Elite Trainer Box" not in feed.text
    assert "Sold / expired" in feed.text  # admin audit tab

    bought = client.get("/?filter=bought")
    assert "Sold Out Elite Trainer Box" in bought.text
    assert "Sold out" in bought.text and "(may be gone)" in bought.text

    gone = client.get("/?filter=gone")
    assert "Sold Out Elite Trainer Box" in gone.text
    assert "Still Selling Booster Box" not in gone.text

    report = client.get("/reports/dead-1")
    assert report.status_code == 200 and "Sold out" in report.text


def test_gone_tab_is_admin_only(app):
    with app.state.session_factory() as db:
        db.add(_deal("dead-2", title="Ended Listing Hoodie", link_status="expired"))
        db.commit()
    guest = TestClient(app)
    page = guest.get("/?filter=gone")
    assert page.status_code == 200
    assert "Ended Listing Hoodie" not in page.text
    assert "Sold / expired" not in page.text


# ---------------------------------------------------------------- batch runner

def _mock_client(routes: dict[str, tuple[int, str]], hits: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        status, body = routes.get(str(request.url), (200, "<button>Add to basket</button>"))
        return httpx.Response(status, text=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_run_link_check_respects_due_age_and_batch(app, test_settings):
    test_settings.link_check_batch = 2
    old = NOW - timedelta(days=test_settings.link_check_max_age_days + 5)
    with app.state.session_factory() as db:
        db.add(_deal("a", buy_url="https://a.example.com/p/1", ingested_at=NOW - timedelta(hours=3)))
        db.add(_deal("b", buy_url="https://b.example.com/p/1", ingested_at=NOW - timedelta(hours=2)))
        db.add(_deal("c", buy_url="https://c.example.com/p/1", ingested_at=NOW - timedelta(hours=1)))
        db.add(_deal("too-old", buy_url="https://old.example.com/p/1", ingested_at=old))
        db.add(_deal("fresh-check", buy_url="https://f.example.com/p/1", ingested_at=NOW - timedelta(hours=1),
                     link_status="live", link_checked_at=NOW - timedelta(minutes=10), qualified=False))
        db.add(_deal("no-url", buy_url="", ingested_at=NOW - timedelta(hours=1)))
        db.commit()

    hits: list[str] = []
    routes = {"https://a.example.com/p/1": (404, ""), "https://b.example.com/p/1": (404, ""), "https://c.example.com/p/1": (404, "")}

    async def go(now):
        async with _mock_client(routes, hits) as http:
            return await run_link_check(app.state.session_factory, test_settings, http_client=http, now=now, gap_seconds=0)

    counts = asyncio.run(go(NOW))
    assert counts["checked"] == 2 and counts["expired"] == 2 and counts["hidden"] == 2  # a 404 is certain: no second strike
    assert not any("old.example.com" in h or "f.example.com" in h for h in hits)

    # second pass 25 min later: only c is left (a and b are hidden and re-checked once a day)
    counts = asyncio.run(go(NOW + timedelta(minutes=25)))
    assert counts["checked"] == 1
    counts = asyncio.run(go(NOW + timedelta(minutes=50)))
    with app.state.session_factory() as db:
        statuses = {d.id: d.link_status for d in db.query(Deal).all()}
    assert sum(1 for k in ("a", "b", "c") if statuses[k] == "expired") >= 2
    assert statuses["too-old"] == "unchecked" and statuses["fresh-check"] == "live"


def test_admin_link_check_button(client: TestClient, app):
    with app.state.session_factory() as db:
        db.add(_deal("btn-1", buy_url="https://btn.example.com/p/1"))
        db.commit()
    hits: list[str] = []
    app.state.link_checker.http_client = _mock_client({}, hits)
    resp = client.post("/admin/link-check")
    assert resp.status_code == 200
    assert "Checked 1: 1 live" in resp.text
    assert hits == ["https://btn.example.com/p/1"]
    assert client.get("/health").json()["link_checker"]["last_counts"]["checked"] == 1


# ---------------------------------------------------------------- faster, stricter checks

def test_shop_product_data_gives_sold_out_and_price_rises():
    assert classify_product_json({"available": False, "price": 4499}, 44.99) == LinkCheck("sold", "sold out", certain=True)
    dearer = classify_product_json({"available": True, "price": 8999}, 44.99)
    assert dearer.status == "expired" and "£89.99" in dearer.detail and dearer.certain
    assert classify_product_json({"available": True, "price": 4499}, 44.99).status == "live"
    assert classify_product_json({"available": True, "price": 3999}, 44.99).status == "live"  # cheaper is fine
    assert classify_product_json({"title": "not product data"}, 44.99) is None


def test_shop_product_link_is_checked_through_its_product_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".js"):
            return httpx.Response(200, json={"available": False, "price": 4499})
        return httpx.Response(200, text="<html>add to basket</html>")

    async def go(url):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
            return await classify_buy_link(url, http, 44.99)

    assert asyncio.run(go("https://cards.example.com/products/prismatic-etb")).status == "sold"
    assert asyncio.run(go("https://www.argos.example.com/product/123")).status == "live"  # not a shop product path


def test_certain_result_hides_at_once_and_unverifiable_deals_go_stale():
    deal = _deal("x", ingested_at=NOW - timedelta(hours=1))
    apply_check(deal, LinkCheck("expired", "HTTP 404", certain=True), NOW)
    assert deal.link_status == "expired"

    blocked = _deal("y", ingested_at=NOW - timedelta(hours=60))
    apply_check(blocked, LinkCheck("unknown", "HTTP 403"), NOW)
    assert blocked.link_status == "unknown"  # one blocked check is not enough
    apply_check(blocked, LinkCheck("unknown", "HTTP 403"), NOW + timedelta(hours=2))
    assert blocked.link_status == "expired" and "2 days" in blocked.link_status_detail

    recent = _deal("z", ingested_at=NOW - timedelta(hours=5))
    for i in range(3):
        apply_check(recent, LinkCheck("unknown", "HTTP 403"), NOW + timedelta(hours=i))
    assert recent.link_status == "unknown"  # still fresh: stays on the feed

    old_page = _deal("w", ingested_at=NOW - timedelta(days=6))
    apply_check(old_page, LinkCheck("live", "page reachable"), NOW)
    assert old_page.link_status == "expired"
    confirmed = _deal("v", ingested_at=NOW - timedelta(days=6))
    apply_check(confirmed, LinkCheck("live", "in stock"), NOW)
    assert confirmed.link_status == "live"  # confirmed in stock: age does not matter


def test_checker_skips_hidden_deals_and_takes_winners_first(app, test_settings):
    with app.state.session_factory() as db:
        db.add(_deal("loser", ingested_at=NOW - timedelta(hours=3), qualified=False))
        db.add(_deal("winner", ingested_at=NOW - timedelta(hours=1)))
        db.add(_deal("hidden", ingested_at=NOW - timedelta(hours=1), status="passed"))
        db.commit()
    assert [row[0] for row in due_deal_ids(app.state.session_factory, test_settings, NOW)] == ["winner", "loser"]


def test_winners_are_rechecked_every_half_hour_and_a_slow_down_stops_that_shop(app, test_settings):
    from app.services.link_checker import is_due

    winner = _deal("w", link_status="live", link_checked_at=NOW - timedelta(minutes=35))
    other = _deal("o", link_status="live", link_checked_at=NOW - timedelta(minutes=35), qualified=False)
    assert is_due(winner, NOW) and not is_due(other, NOW)

    with app.state.session_factory() as db:
        for i in range(3):
            db.add(_deal(f"s{i}", buy_url=f"https://cards.example.com/products/p{i}", ingested_at=NOW - timedelta(hours=1)))
        db.commit()
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        return httpx.Response(429)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
            return await run_link_check(app.state.session_factory, test_settings, http_client=http, now=NOW, gap_seconds=0)

    counts = asyncio.run(go())
    assert len(hits) == 1 and hits[0].endswith(".js")  # one request, then the shop is left alone
    assert counts["unknown"] == 1 and counts["rate_limited_left"] == 2


def test_the_checker_says_what_it_is_and_leaves_a_resting_shop_alone(app, test_settings):
    """It used to call itself Chrome, and went on asking shops that had told the shop reader to slow down."""
    with app.state.session_factory() as db:
        db.add(_deal("rests", buy_url="https://www.titancards.co.uk/products/a", ingested_at=NOW - timedelta(hours=1)))
        db.add(_deal("confirmed", buy_url="https://titancards.co.uk/products/c", ingested_at=NOW - timedelta(hours=60), qualified=True,
                     link_status="live", link_checked_at=NOW - timedelta(hours=1)))
        db.add(_deal("old-rests", buy_url="https://titancards.co.uk/products/b", ingested_at=NOW - timedelta(hours=60)))
        db.add(_deal("asked", buy_url="https://asked.example.com/p/1", ingested_at=NOW - timedelta(hours=1)))
        db.commit()
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(200, text="<html>Add to basket</html>")

    async def go(now):
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            return await run_link_check(app.state.session_factory, test_settings, http_client=http, now=now, gap_seconds=0,
                                        resting=frozenset({"titancards.co.uk"}))

    counts = asyncio.run(go(NOW))
    assert counts["checked"] == 2 and counts["unknown"] == 1 and [r.url.host for r in seen] == ["asked.example.com"]
    assert seen[0].headers["user-agent"].startswith("link-checker/") and "Mozilla" not in seen[0].headers["user-agent"]
    asyncio.run(go(NOW + timedelta(hours=3)))
    with app.state.session_factory() as db:
        assert db.get(Deal, "rests").link_checked_at is None  # its turn comes when the rest is over
        assert db.get(Deal, "confirmed").link_status == "live"  # in stock an hour before the shop asked us to slow down
        assert db.get(Deal, "old-rests").link_status == "expired"  # nobody could confirm it for two days: hidden, as before


def test_the_shop_reader_tells_the_checker_which_shops_are_resting(app):
    watch = app.state.shop_watch
    assert app.state.link_checker.resting() == frozenset()
    watch.refused_until["Titan Cards"] = datetime.now(timezone.utc).timestamp() + 600
    watch.refused_until["Jadlam"] = datetime.now(timezone.utc).timestamp() - 5
    watch.refused_until["Magic Madhouse"] = datetime.now(timezone.utc).timestamp() + 600  # read through its sitemap
    assert app.state.link_checker.resting() == {"titancards.co.uk", "magicmadhouse.co.uk"}
