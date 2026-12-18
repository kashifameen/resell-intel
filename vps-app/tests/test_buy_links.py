"""Buy Now always opens a shop at the post's price: hidden deals stay hidden, eBay/Vinted listings are not buys,
and monitor embeds (URL:/Price: fields) are read directly."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.models import Deal
from app.services.free_screen import search_phrase
from app.services.monitor_embed import first_shop_url, is_shop_url, read_monitor_post
from app.services.reprice import sweep_feed_once
from app.services.research import calculate_uk_roi
from app.services.worker import apply_monitor_post

AMAZON_EMBED = """[Embed 1]
Title: LEGO Technic 42151 Bugatti Bolide
URL: https://www.amazon.co.uk/LEGO-42151-Bugatti/dp/B0BNVNS1Q5?tag=monitor-21&th=1
Current Price: £17.80
Old Price: £46.86
Discount: 62%
ASIN: B0BNVNS1Q5
Seller: FBA
Keepa: https://keepa.com/#!product/2-B0BNVNS1Q5"""

RESTOCK_EMBED = """[Embed 1]
Title: Sony WH-1000XM5 Headphones Black
URL: https://www.johnlewis.com/sony-wh-1000xm5/p6113565
Price: £149 ~~£209.99~~ (29% off)
Stock: 5
eBay Solds: https://www.ebay.co.uk/sch/i.html?_nkw=Sony+WH-1000XM5&LH_Sold=1&LH_Complete=1"""

SOLD_POST = """[Embed 1]
Title: SOLD! Prismatic Evolutions Booster Bundle
URL: https://www.ebay.co.uk/itm/147734058309
Price: £25"""


def _deal(i, url, *, title="LEGO 10311 Orchid", raw="x", channel="online-flips", retailer="Argos", platform="retail"):
    return Deal(id=i, guild_name="G", channel_name=channel, channel_id="1", raw_text=raw, title=title,
                retailer=retailer, buy_url=url, buy_price_gbp=25, avg_sold_price_gbp=65, fee_amount_gbp=8,
                net_profit_gbp=27, net_roi_pct=108, qualified=True, source_platform=platform,
                ingested_at=datetime.now(timezone.utc))


# ---------------------------------------------------------------- the embed reader

def test_reads_amazon_price_drop_embed():
    post = read_monitor_post(AMAZON_EMBED)
    assert post.price == 17.80 and post.was_price == 46.86 and post.discount_pct == 62
    assert post.asin == "B0BNVNS1Q5" and "FBA" in post.seller
    assert post.product_url == "https://www.amazon.co.uk/dp/B0BNVNS1Q5"
    assert "£17.80" in post.summary() and "62% off" in post.summary()


def test_reads_restock_embed():
    post = read_monitor_post(RESTOCK_EMBED)
    assert post.price == 149 and post.was_price == 209.99 and post.discount_pct == 29 and post.stock == 5
    assert post.product_url.startswith("https://www.johnlewis.com/")
    assert post.ebay_query == "Sony WH-1000XM5"
    assert search_phrase(RESTOCK_EMBED) == "Sony WH-1000XM5"


def test_sold_post_has_nothing_to_buy():
    post = read_monitor_post(SOLD_POST)
    assert post is not None and not post.product_url
    assert not first_shop_url(SOLD_POST)


def test_shop_urls():
    assert is_shop_url("https://www.argos.co.uk/product/9186911")
    for url in ("https://www.ebay.co.uk/itm/1", "https://www.vinted.co.uk/items/1", "https://discord.com/channels/1",
                "https://www.amazon.co.uk/gp/aws/cart/add.html?ASIN.1=B0", ""):
        assert not is_shop_url(url)


# ---------------------------------------------------------------- the worker uses the post, not the AI's eBay link

RUNTIME = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=20.0, min_net_profit_gbp=10.0)


def _analysis(buy_url, buy_price):
    roi = calculate_uk_roi(buy_price_gbp=buy_price, avg_sold_price_gbp=260.0, fee_pct=13.0, shipping_gbp=4.5,
                           min_roi_pct=20.0, min_net_profit_gbp=10.0)
    return SimpleNamespace(extracted=SimpleNamespace(buy_url=buy_url, retailer="eBay"), roi=roi, payout=None)


def test_worker_swaps_ebay_buy_link_for_the_shop_and_post_price():
    analysis = _analysis("https://www.ebay.co.uk/itm/999", 209.99)
    assert apply_monitor_post(analysis, RESTOCK_EMBED, [], RUNTIME)
    assert analysis.extracted.buy_url.startswith("https://www.johnlewis.com/")
    assert analysis.extracted.retailer == "John Lewis"
    assert analysis.roi.buy_price_gbp == 149 and analysis.payout is not None


def test_worker_drops_a_lead_whose_only_link_is_an_ebay_listing():
    assert not apply_monitor_post(_analysis("https://www.ebay.co.uk/itm/999", 25), SOLD_POST, [], RUNTIME)


def test_worker_keeps_in_store_leads_with_no_link():
    analysis = _analysis("", 25)
    assert apply_monitor_post(analysis, "Instore at Tesco, LEGO 10311 £25", [], RUNTIME)


# ---------------------------------------------------------------- hidden means hidden, and the one sweep

def test_feed_hides_passed_deals(client, app):
    with app.state.session_factory() as db:
        shown = _deal("show-1", "https://www.argos.co.uk/p/1", title="LEGO Shown Set 11111")
        hidden = _deal("hide-1", "https://www.argos.co.uk/p/2", title="LEGO Hidden Set 22222")
        hidden.status = "passed"
        db.add_all([shown, hidden])
        db.commit()
    page = client.get("/").text
    assert "LEGO Shown Set 11111" in page and "LEGO Hidden Set 22222" not in page


def test_sweep_hides_and_fixes_once(app, test_settings):
    with app.state.session_factory() as db:
        db.add_all([
            _deal("vinted", "https://www.vinted.co.uk/items/1", platform="vinted"),
            _deal("tracker", "https://ebay.co.uk/itm/147734058309", channel="tcg-investments-ebay-tracker",
                  raw=SOLD_POST, title="Prismatic Evolutions Booster Bundle"),
            _deal("ebay-only", "https://www.ebay.co.uk/itm/555", raw="Great deal £25 https://www.ebay.co.uk/itm/555"),
            _deal("fixable", "https://www.ebay.co.uk/itm/666", raw=RESTOCK_EMBED, title="Sony WH-1000XM5"),
            _deal("good", "https://www.argos.co.uk/p/1"),
            _deal("instore", "", raw="Instore at Tesco"),
        ])
        db.commit()
    counts = sweep_feed_once(app.state.session_factory, test_settings)
    assert counts["fixed_link"] == 1 and counts["hidden"] == 3
    with app.state.session_factory() as db:
        status = {i: db.get(Deal, i).status for i in ("vinted", "tracker", "ebay-only", "fixable", "good", "instore")}
        assert status == {"vinted": "passed", "tracker": "passed", "ebay-only": "passed", "fixable": "new",
                          "good": "new", "instore": "new"}
        fixed = db.get(Deal, "fixable")
        assert fixed.buy_url.startswith("https://www.johnlewis.com/") and fixed.retailer == "John Lewis"
        db.get(Deal, "good").status = "new"
        db.add(_deal("later", "https://www.vinted.co.uk/items/9", platform="vinted"))
        db.commit()
    sweep_feed_once(app.state.session_factory, test_settings)  # flag file: runs once
    with app.state.session_factory() as db:
        assert db.get(Deal, "later").status == "new"


def test_report_shows_the_post_summary(client, app):
    with app.state.session_factory() as db:
        db.add(_deal("post-1", "https://www.amazon.co.uk/dp/B0BNVNS1Q5", raw=AMAZON_EMBED, retailer="Amazon UK"))
        db.commit()
    page = client.get("/reports/post-1").text
    assert 'id="from-post"' in page and "£17.80" in page and "62% off" in page
