"""Phase 2 and 3 upgrades: price-drop detection, shop watchers, source switches, Reddit through its official API,
packaging cost and the real ROI by month."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.models import LedgerEntry, PricePoint
from app.services.accounts import by_month as monthly_real_roi
from app.services.postage import packaging_cost, with_postage
from app.services.price_history import PriceHistory, page_key
from app.services.reddit_feed import RedditFeed, parse_listing
from app.services.shop_watch import ShopifyProducts, ShopWatch, SitemapTail, slug_title
from app.services.shop_list import SHOPS
from app.services.sources import apply_switches, save_switches, source_status

URL = "https://www.argos.co.uk/product/123"


# ------------------------------------------------------------------------------------------- price history
def test_price_drop_needs_its_own_history_and_clearance_needs_a_was_price(app):
    history = PriceHistory(app.state.session_factory, drop_pct=30.0)
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert history.observe(URL, "LEGO 10300", "Argos", 150.0, now=now) is None
    assert history.observe(URL, "LEGO 10300", "Argos", 150.0, now=now + timedelta(hours=1)) is None  # same price: no new point
    assert history.observe(URL + "?utm=1", "LEGO 10300", "Argos", 149.0, now=now + timedelta(days=2)) is None
    assert history.observe(URL, "LEGO 10300", "Argos", 120.0, now=now + timedelta(days=3)) is None  # 20% under: not enough

    drop = history.observe(URL, "LEGO 10300", "Argos", 89.0, now=now + timedelta(days=4))
    assert drop.kind == "drop" and drop.pct > 30 and drop.points == 3 and drop.text.startswith("📉")

    clearance = history.observe("https://shop.example/p/9", "Thing", "Shop", 30.0, was_price=60.0, now=now)
    assert clearance.kind == "clearance" and clearance.text == "🏷 50% off the shop's £60.00"
    assert history.observe("https://shop.example/p/10", "Thing", "Shop", 50.0, was_price=60.0, now=now) is None

    with app.state.session_factory() as db:
        assert db.query(PricePoint).filter(PricePoint.key == page_key(URL)).count() == 4
    assert page_key("https://www.argos.co.uk/product/123/") == page_key(URL) and page_key("nonsense") == ""


def test_a_price_drop_post_skips_the_no_margin_filter_and_marks_the_lead(client, app):
    headers = {"X-API-Key": app.state.settings.ingest_secret}
    history = app.state.price_history
    for days, price in ((6, 60.0), (4, 60.0)):
        history.observe("https://www.very.co.uk/kettle/1.prd", "Kettle", "Very", price,
                        now=datetime.now(timezone.utc) - timedelta(days=days))
    queued = []
    app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    payload = {
        "guild_name": "G", "channel_name": "very-online", "channel_id": "5", "category_name": "ONLINE FLIP MONITORS HUB",
        "message_id": "9", "content": "", "timestamp": "2026-12-20T10:00:00+00:00",
        "embeds": [{"title": "Breville Kettle", "url": "https://www.very.co.uk/kettle/1.prd",
                    "fields": [{"name": "Price", "value": "£29.99"}, {"name": "Old Price", "value": "£34.99"}]}],
    }
    resp = client.post("/api/ingest", json=payload, headers=headers)
    assert resp.status_code == 202 and resp.json()["status"] == "queued"  # £34.99 old price alone would be no-margin
    assert app.state.worker_pool.stats["ingest_price_drop"] == 1
    assert queued and queued[0].price_signal.startswith("📉 50% under its usual £60.00")


# -------------------------------------------------------------------------------------------- shop watchers
def _products(*rows):
    return json.dumps({"products": [
        {"id": i, "title": t, "handle": h, "product_type": typ, "tags": [],
         "variants": [{"price": price, "compare_at_price": was, "available": avail}], "images": [{"src": "https://img/x.jpg"}]}
        for i, t, h, typ, price, was, avail in rows]})


def test_shopify_watcher_posts_new_restocked_and_cheaper_products_only():
    shop = ShopifyProducts("Total Cards", "https://totalcards.net", "shop_watch_totalcards")
    first = _products((1, "Pokemon ETB", "etb", "Box", "49.99", None, True), (2, "Pokemon Tin", "tin", "Tin", "19.99", None, False),
                      (3, "Booster Bundle", "bundle", "Box", "29.99", None, True))
    assert shop.events(first) == []  # the first read only learns what is there

    second = _products((1, "Pokemon ETB", "etb", "Box", "49.99", None, True),  # unchanged
                       (2, "Pokemon Tin", "tin", "Tin", "19.99", None, True),  # back in stock
                       (3, "Booster Bundle", "bundle", "Box", "22.99", None, True),  # 23% cheaper
                       (4, "Friday Night Event", "fnm", "Event", "5.00", None, True),  # not a product
                       (5, "New UPC", "upc", "Box", "119.99", "139.99", True),  # new
                       (6, "Pre-order placeholder", "soon", "Box", "0.00", None, True))  # no price yet
    events = shop.events(second)
    kinds = {e.channel_name: e.embeds[0] for e in events}
    assert set(kinds) == {"shop-total-cards-restock", "shop-total-cards-price-drop", "shop-total-cards-new"}
    new = kinds["shop-total-cards-new"]
    assert new.title == "New UPC" and new.url == "https://totalcards.net/products/upc"
    assert {f.name: f.value for f in new.fields} == {"Price": "£119.99", "Old Price": "£139.99", "Retailer": "Total Cards"}
    drop = {f.name: f.value for f in kinds["shop-total-cards-price-drop"].fields}
    assert drop["Price"] == "£22.99" and drop["Old Price"] == "£29.99"
    assert shop.events(second) == []  # nothing changed since


def test_sitemap_tail_reads_only_the_last_products_page_and_reports_new_pages():
    site = SitemapTail("Magic Madhouse", "https://magicmadhouse.co.uk/xmlsitemap.php", "shop_watch_magicmadhouse")
    index = ("<sitemapindex xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
             "<sitemap><loc>https://magicmadhouse.co.uk/xmlsitemap.php?type=products&amp;page=1</loc></sitemap>"
             "<sitemap><loc>https://magicmadhouse.co.uk/xmlsitemap.php?type=products&amp;page=2</loc></sitemap>"
             "<sitemap><loc>https://elsewhere.example/xmlsitemap.php?type=products&amp;page=3</loc></sitemap>"
             "<sitemap><loc>https://magicmadhouse.co.uk/xmlsitemap.php?type=news</loc></sitemap></sitemapindex>")
    assert site.last_page(index) == "https://magicmadhouse.co.uk/xmlsitemap.php?type=products&page=2"
    page = lambda *urls: "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"
    assert site.new_pages(page("https://magicmadhouse.co.uk/a/", "https://magicmadhouse.co.uk/b/")) == []
    fresh = site.new_pages(page("https://magicmadhouse.co.uk/a/", "https://magicmadhouse.co.uk/pokemon-prismatic-evolutions-etb/"))
    assert fresh == ["https://magicmadhouse.co.uk/pokemon-prismatic-evolutions-etb/"]
    assert slug_title(fresh[0]) == "pokemon prismatic evolutions etb"


@pytest.mark.asyncio
async def test_a_shop_that_refuses_is_left_alone_for_a_day(test_settings):
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert "personal stock tracker" in request.headers["user-agent"]  # says what it is
        return httpx.Response(403, text="blocked")

    async def handle(payload):
        return {"status": "queued"}

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        watch = ShopWatch(test_settings, handle, http_client=client)
        await watch.poll()
        assert len(calls) == len(SHOPS) + 1  # one request to each shop (and Magic Madhouse), then it stops
        await watch.poll()
        assert len(calls) == len(SHOPS) + 1  # none is asked again
    assert any("refused (HTTP 403)" in key for key in watch.status())


# ------------------------------------------------------------------------------------------ source switches
def switches(settings) -> list[dict]:
    return [row for group in source_status(settings) for row in group["sources"]]


def test_source_switches_apply_at_once_and_survive_a_restart(client, app):
    settings = app.state.settings
    assert settings.deal_feed_trending is True
    page = client.get("/settings/integrations").text
    assert "Deal sources and alert channels" in page and "HotUKDeals trending" in page and "needs keys" in page

    keep_on = {row["key"]: "1" for row in switches(settings) if row["key"] not in ("deal_feed_trending", "reddit_enabled")}
    resp = client.post("/settings/sources", data=keep_on)
    assert resp.status_code == 200 and "deal_feed_trending" in resp.text
    assert settings.deal_feed_trending is False and settings.reddit_enabled is False and settings.deal_feeds_enabled is True
    assert "trending" not in app.state.deal_feeds.tags

    fresh = settings.model_copy(update={"deal_feed_trending": True})
    assert apply_switches(app.state.session_factory, fresh)["deal_feed_trending"] is False and fresh.deal_feed_trending is False
    assert save_switches(app.state.session_factory, fresh, {"not_a_source": True}) == []


def test_only_the_admin_can_change_sources(app, client):
    from conftest import register_user

    other = register_user(app, "second@example.com")
    assert other.post("/settings/sources", data={}, follow_redirects=False).status_code == 303
    assert app.state.settings.watchlist_enabled is True


def test_telegram_and_discord_are_off_until_keys_are_added_and_can_be_switched_off(app):
    rows = {r["key"]: r for r in switches(app.state.settings)}
    assert rows["discord_alerts_enabled"]["ready"] is False and rows["reddit_enabled"]["ready"] is False
    assert rows["deal_feeds_enabled"]["ready"] is True


# --------------------------------------------------------------------------------------------------- reddit
NOW = datetime.now(timezone.utc).timestamp()
LISTING = {"data": {"children": [
    {"data": {"name": "t3_a", "title": "LEGO 10300 DeLorean £119.99 (was £169.99) at Argos", "url": "https://www.argos.co.uk/product/1?x=1",
              "created_utc": NOW, "selftext": ""}},
    {"data": {"name": "t3_b", "title": "Discussion: best deals?", "url": "https://www.reddit.com/r/x/comments/1", "created_utc": NOW}},
    {"data": {"name": "t3_c", "title": "US deal $20", "url": "https://www.amazon.com/dp/1", "created_utc": NOW}},
    {"data": {"name": "t3_d", "title": "NSFW £5", "url": "https://shop.example/x", "over_18": True}},
]}}


def test_reddit_listing_keeps_link_posts_and_reads_uk_prices():
    rows = parse_listing(LISTING)
    assert [r["id"] for r in rows] == ["t3_a", "t3_c"]
    assert rows[0]["price"] == 119.99 and rows[0]["was_price"] == 169.99 and rows[0]["link"] == "https://www.argos.co.uk/product/1"
    assert rows[1]["price"] is None


@pytest.mark.asyncio
async def test_reddit_stays_silent_without_keys_and_uses_only_the_official_api(test_settings):
    seen, handled = [], []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "www.reddit.com":
            assert request.url.path == "/api/v1/access_token" and request.headers["authorization"].startswith("Basic ")
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.url.host == "oauth.reddit.com" and request.headers["authorization"] == "Bearer tok"
        assert "uk-deal-reader" in request.headers["user-agent"]
        return httpx.Response(200, json=LISTING)

    async def handle(payload):
        handled.append(payload)
        return {"status": "queued"}

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        no_keys = RedditFeed(test_settings.model_copy(update={"reddit_client_id": "", "reddit_client_secret": ""}), handle, http_client=client)
        assert await no_keys.poll() == {} and seen == []  # nothing is requested until the user adds their keys

        feed = RedditFeed(test_settings.model_copy(update={"reddit_client_id": "id", "reddit_client_secret": "s", "reddit_enabled": True,
                                                             "reddit_subreddits": "hotukdeals, r/UKDeals, bad name!"}),
                          handle, http_client=client)
        assert feed.subreddits == ["hotukdeals", "UKDeals"]
        counts = await feed.poll()
    assert counts["subreddits_read"] == 2 and counts["new_items"] == 1 and counts["no_uk_price"] == 1
    assert len([r for r in seen if r.url.host == "www.reddit.com"]) == 1  # one login, reused
    assert handled[0].channel_name == "reddit-hotukdeals-deals" and handled[0].embeds[0].url == "https://www.argos.co.uk/product/1"
    assert not any(".json" in str(r.url) or ".rss" in str(r.url) for r in seen)


# -------------------------------------------------------------------------------- packaging and real ROI
def test_packaging_is_counted_with_postage():
    base = SimpleNamespace(default_shipping_gbp=4.5, packaging_gbp=0.8, platform_fee_pct=13.0)
    sized = with_postage(base, "Nintendo Switch 2 Console", 395.0)
    assert sized.default_shipping_gbp == pytest.approx(6.5 + 0.8) and sized.platform_fee_pct == 13.0
    assert with_postage(SimpleNamespace(default_shipping_gbp=4.5), "Funko Pop", 12.0).default_shipping_gbp == 4.5
    assert packaging_cost(SimpleNamespace(packaging_gbp=None)) == 0.0 and packaging_cost(SimpleNamespace(packaging_gbp="x")) == 0.0


def test_packaging_setting_saves(client, app):
    form = {"min_roi_pct": "25", "min_net_profit_gbp": "15", "platform_fee_pct": "13", "default_shipping_gbp": "4.5",
            "packaging_gbp": "0.75"}
    assert client.post("/settings", data=form).status_code == 200
    assert 'name="packaging_gbp"' in client.get("/settings").text and 'value="0.75"' in client.get("/settings").text
    assert client.post("/settings", data={**form, "packaging_gbp": "-1"}).status_code == 400


def test_real_roi_by_month():
    def entry(buy, sell, profit, sold, qty=1):
        return LedgerEntry(user_id=1, title="x", quantity_bought=qty, actual_buy_gbp=buy, actual_sell_gbp=sell,
                           realized_profit_gbp=profit, sold_at=sold, cashback_earned_gbp=0.0)

    dec, nov = datetime(2026, 12, 5, tzinfo=timezone.utc), datetime(2026, 11, 20, tzinfo=timezone.utc)
    rows = monthly_real_roi([entry(100, 180, 50, dec), entry(50, 60, -5, dec, qty=2), entry(20, 40, 12, nov),
                             entry(30, None, None, None)])
    assert [r["label"] for r in rows] == ["Dec 2026", "Nov 2026"]
    assert rows[0]["items"] == 3 and rows[0]["spent"] == 200.0 and rows[0]["profit"] == 45.0 and rows[0]["roi_pct"] == 22.5
    assert rows[1]["roi_pct"] == 60.0


# ----------------------------------------------------------------------- the 20 Dec trims (user's review)
def test_budget_carry_forward_and_reddit_are_off_and_the_cap_is_six_dollars_by_default():
    from app.config import Settings
    from app.services.ai_budget import AIBudget

    s = Settings(_env_file=None)
    assert s.ai_carry_forward_share == 0.0 and s.reddit_enabled is False and s.ai_monthly_budget_usd == 6.0
    budget = AIBudget(s.model_copy(update={"ai_budget_month_overrides": ""}),
                      clock=lambda: datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc))
    assert budget.carry_forward() == 0.0 and budget.allowance_today() == pytest.approx(6.0 / 10)  # spread, not released
    assert budget.allowance_so_far() == pytest.approx(0.6 / 24)


def test_packaging_is_in_every_selling_route():
    from app.services.payouts import FeeConfig, compute_payout_matrix

    plain = SimpleNamespace(default_shipping_gbp=4.5, packaging_gbp=0.0)
    packed = SimpleNamespace(default_shipping_gbp=4.5, packaging_gbp=1.0)
    before = {r.platform: r.net_profit_gbp for r in compute_payout_matrix(50, 100, FeeConfig.from_settings(plain)).rows}
    after = compute_payout_matrix(50, 100, FeeConfig.from_settings(packed)).rows
    assert len(after) == 3
    for row in after:  # eBay private, eBay business, Vinted (buyer pays postage, you still pay the box)
        assert row.net_profit_gbp == pytest.approx(before[row.platform] - 1.0) and "packaging" in row.fee_breakdown

    sized = with_postage(packed, "Funko Pop", 12.0)  # sized settings already carry packaging inside the postage figure
    cfg = FeeConfig.from_settings(sized)
    assert cfg.postage_gbp == 4.5 and cfg.packaging_gbp == 1.0  # not counted twice


@pytest.mark.asyncio
async def test_shop_watcher_only_feeds_products_already_tracked(test_settings):
    handled, watched = [], []

    async def handle(payload):
        handled.append(payload.embeds[0].title)
        return {"status": "queued"}

    class Watch:
        notify = None

        def check(self, text, urls, channel):
            watched.append(urls[0])
            return []

    bodies = iter([_products((1, "Pokemon ETB", "etb", "Box", "49.99", None, False), (2, "Random Sleeves", "sleeves", "Acc", "4.99", None, False)),
                   _products((1, "Pokemon ETB", "etb", "Box", "49.99", None, True), (2, "Random Sleeves", "sleeves", "Acc", "4.99", None, True))])

    def respond(request: httpx.Request) -> httpx.Response:
        if "totalcards" in request.url.host:
            return httpx.Response(200, text=next(bodies))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        watch = ShopWatch(test_settings, handle, watchlist=Watch(), http_client=client, known=lambda text: "Pokemon ETB" in text)
        await watch.poll()
        counts = await watch.poll()
    assert handled == ["Pokemon ETB"]  # the tracked product restocked: it goes to the feed
    assert sorted(watched) == ["https://totalcards.net/products/etb", "https://totalcards.net/products/sleeves"]  # every change is checked
    assert counts["Total Cards: not tracked, watchlist only"] == 1


def test_a_second_source_posting_the_same_product_raises_confidence(app):
    from app.models import Deal
    from app.services import alert_tier as tiers
    from app.services.product_memory import ProductMemory

    tiers.configure(SimpleNamespace(), lambda name: False)
    title = "LEGO Icons 10300 Back to the Future Time Machine"
    with app.state.session_factory() as db:
        db.add(Deal(id="s1", guild_name="Discord group", channel_name="lego-online", channel_id="1",
                    raw_text=f"[Embed 1]\nTitle: {title}\nURL: https://www.argos.co.uk/product/1\nPrice: £119.99",
                    title=title, retailer="Argos", buy_url="https://www.argos.co.uk/product/1", buy_price_gbp=119.99,
                    avg_sold_price_gbp=230.0, fee_pct_used=13.0, fee_amount_gbp=29.9, shipping_gbp=6.5,
                    net_profit_gbp=73.0, net_roi_pct=61.0, qualified=True, price_confidence="medium", confidence_score=60))
        db.commit()
        assert tiers.alert_tier(db.get(Deal, "s1")).name == tiers.WATCH
    runtime = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)
    lead = SimpleNamespace(guild_name="HotUKDeals", channel_name="hotukdeals-lego-deals", channel_id="2",
                           unified_text=f"[Embed 1]\nTitle: {title}\nURL: https://www.argos.co.uk/product/1\nPrice: £119.99",
                           urls=["https://www.argos.co.uk/product/1"])
    memory = ProductMemory(app.state.session_factory)
    assert memory.handle(lead, runtime).action == "skip"  # same shop and price: no second card
    with app.state.session_factory() as db:
        deal = db.get(Deal, "s1")
        assert deal.seen_in == "HotUKDeals"
        tier = tiers.alert_tier(deal)
        assert tier.name == tiers.HIGH and "also posted on HotUKDeals" in tier.why


def test_price_history_link_only_appears_once_a_page_has_history(client, app):
    url = "https://www.debenhams.com/product/lego-76178"
    client.post("/watchlist", data={"term": "76178"}, follow_redirects=False)
    app.state.watchlist.check(f"[Embed 1]\nTitle: LEGO 76178 Daily Bugle\nURL: {url}\nPrice: £104.99", [url], "x")
    assert "data-price-history" not in client.get("/watchlist").text  # nothing stored yet: no link
    now = datetime.now(timezone.utc)
    app.state.price_history.observe(url, "LEGO 76178", "Debenhams", 299.99, now=now - timedelta(days=5))
    app.state.price_history.observe(url, "LEGO 76178", "Debenhams", 104.99, now=now)
    assert "data-price-history" in client.get("/watchlist").text
    page = client.get("/price-history", params={"url": url})
    assert page.status_code == 200 and "£104.99" in page.text and "£299.99" in page.text
    assert client.get("/price-history", params={"url": "javascript:alert(1)"}).status_code == 400


def test_sneaker_log_counts_products_but_nothing_reaches_the_feed(client, app, test_settings):
    from app.models import Deal

    headers = {"X-API-Key": test_settings.ingest_secret}
    monitor = {"guild_name": "g", "channel_name": "nike-gb-active", "channel_id": "901", "category_name": "🔔SNEAKER MONITORS HUB🔔",
               "message_id": "m1", "content": "", "embeds": [{"title": "Air Jordan 4 Retro 'Bred'", "url": "https://www.nike.com/gb/t/x",
                                                               "fields": [{"name": "Price", "value": "£189.99"}]}]}
    checkout = {"guild_name": "g", "channel_name": "cybersole-checkout-log", "channel_id": "902", "category_name": "🔔SNEAKER MONITORS HUB🔔",
                "message_id": "m2", "content": "<@123> cooked", "embeds": [{"title": "Successful Checkout!", "fields": [
                    {"name": "Product", "value": "Air Jordan 4 Retro 'Bred'"}, {"name": "Size", "value": "UK 9"}]}]}
    vinted = {**monitor, "channel_name": "used-shoes", "channel_id": "903", "category_name": "👕 VINTED HUB 👕", "message_id": "m3"}
    for body in (monitor, checkout, {**checkout, "message_id": "m4"}, vinted):
        assert client.post("/api/ingest", json=body, headers=headers).json()["status"] == "ignored"
    report = client.get("/api/sneaker-log").json()
    assert report["active"] and report["products_total"] == 1
    top = report["products"][0]
    assert top["title"] == "Air Jordan 4 Retro 'Bred'" and top["mentions"] == 3 and top["checkouts"] == 2
    assert top["price_gbp"] == 189.99 and top["shop"] == "nike.com" and "123" not in str(report)
    with app.state.session_factory() as db:
        assert db.query(Deal).count() == 0
    app.state.sneaker_log.settings = test_settings.model_copy(update={"sneaker_log_until": "2020-01-01"})
    assert client.post("/api/ingest", json={**monitor, "message_id": "m5"}, headers=headers).json()["status"] == "ignored"
    assert client.get("/api/sneaker-log").json()["products"][0]["mentions"] == 3  # stopped by itself
