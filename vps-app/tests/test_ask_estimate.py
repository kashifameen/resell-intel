"""What to do when eBay UK has fewer than three clean sales: the other shops' stored prices, always labelled, never HIGH PRIORITY."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import fast_price
from app.services.alert_tier import WATCH, alert_tier
from app.services.ask_estimate import COLLECTABLE, HYPED, ORDINARY, AskEstimator, agreed_rrp, hype_tier
from app.services.fast_price import FastPrice
from app.services.normalizer import flatten_payload
from app.services.worker import get_or_create_runtime_settings, snapshot_settings

BOX = "Pokemon Destined Rivals Booster Box"
SET = "LEGO Icons Rivendell 10316"
KETTLE = "Ninja Foodi Kettle KT200UK"


@pytest.fixture()
def shops(app):
    history = app.state.price_history

    def listing(title, *prices, was=None, days_ago=0):
        for n, price in enumerate(prices):
            history.observe_shop(f"Shop {chr(65 + n)}", [{"title": title, "price": price, "was": was, "url": f"https://shop{n}.example/{abs(hash(title))}"}],
                                 now=datetime.now(timezone.utc) - timedelta(days=days_ago))
        return AskEstimator(app.state.settings, history)

    return listing


def sold(*prices, title=BOX):
    day = f"{datetime.now(timezone.utc) - timedelta(days=1):%d %b %Y}"
    return [SoldCompItem(marketplace="eBay UK", title=title + " Sealed", price_gbp=p, sold_date=day, condition="Brand New",
                         url=f"https://www.ebay.co.uk/itm/11{n:010d}") for n, p in enumerate(prices)]


def runtime(app):
    with app.state.session_factory() as db:
        return snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))


def lead(title, price, sales=(), shop="https://www.johnlewis.com/p/9"):
    text, urls = flatten_payload(IngestPayload(guild_name="G", channel_name="online-flips", channel_id="1", message_id="1", timestamp="", embeds=[EmbedPayload(
        title=title, url=shop, description="", image_url="", fields=[EmbedFieldPayload(name="Price", value=f"£{price:.2f}")])]))
    return NormalizedLead(dedup_hash="h1", item_fingerprint="f1", guild_name="G", channel_name="online-flips", channel_id="1", timestamp="",
                          unified_text=text, urls=urls, image_urls=[], few_sales=list(sales))


def test_how_hyped_a_thing_is():
    assert hype_tier(BOX) == hype_tier("2026 Topps Chrome Marvel Studios Hobby Box") == HYPED
    assert hype_tier(SET) == COLLECTABLE and hype_tier(KETTLE) == ORDINARY


def test_one_other_shop_proves_nothing(shops):
    assert shops(BOX, 200.0).estimate(BOX, "John Lewis") is None
    assert shops(BOX, 200.0, 210.0).estimate(BOX, "Shop A") is None  # the poster's own price does not count


def test_the_cheapest_shop_counts_and_hype_decides_how_much(shops):
    a = shops(BOX, 200.0, 240.0, 220.0).estimate(BOX, "John Lewis")
    assert (a.low, a.market, a.high, a.cheapest) == (180.0, 200.0, 220.0, 200.0) and a.tier == HYPED
    b = shops(SET, 400.0, 420.0).estimate(SET, "John Lewis")
    assert b.market == 360.0 and b.low == 320.0  # collectable: 10% under
    c = shops(KETTLE, 100.0, 110.0).estimate(KETTLE, "John Lewis", sold(95, title=KETTLE))
    assert c.market == 80.0  # ordinary goods: 20% under


def test_ordinary_goods_nobody_buys_get_no_price(shops):
    assert shops(KETTLE, 100.0, 110.0).estimate(KETTLE, "John Lewis") is None


def test_a_real_sale_is_never_beaten_by_what_shops_ask(shops):
    a = shops(BOX, 200.0, 240.0).estimate(BOX, "John Lewis", sold(150))
    assert a.market == a.low == 150.0 and "only 1 clean eBay UK sale was found (£150)" in a.note


def test_the_rrp_says_whether_it_is_wanted(shops):
    assert agreed_rrp([("A", 100.0), ("B", 103.0), ("C", 180.0)]) == 103.0 and agreed_rrp([("A", 100.0), ("A", 100.0)]) is None
    wanted = shops(SET, 450.0, 460.0).estimate(SET, "John Lewis", was_price=None)
    assert wanted.market == 405.0
    dear = shops("LEGO Icons Eiffel Tower 10307", 300.0, 310.0, was=500.0).estimate("LEGO Icons Eiffel Tower 10307", "John Lewis")
    assert dear.rrp == 500.0 and dear.market == 255.0 and "well under the RRP" in dear.note  # 85%: everyone is selling it off


def test_old_prices_do_not_count(shops):
    assert shops(BOX, 200.0, 240.0, days_ago=40).estimate(BOX, "John Lewis") is None


def test_it_says_what_it_is(shops, app):
    analysis = shops(BOX, 200.0, 240.0).price(lead(BOX, 100.0), runtime(app))
    research = analysis.research
    assert research.price_basis == "ask_estimate" and research.price_confidence == "low"
    assert research.price_basis_note.startswith("Retail Ask Estimate (Low eBay Comps): ") and "Shop A £200" in research.price_basis_note
    assert (research.value_low_gbp, research.value_market_gbp, research.value_high_gbp) == (180.0, 200.0, 220.0)
    assert "other UK shops ask" in research.confidence_note and analysis.roi.qualified


def test_no_profit_no_card(shops, app):
    asks = shops(BOX, 200.0, 240.0)
    assert asks.price(lead(BOX, 190.0), runtime(app)) is None and asks.stats["no_profit"] == 1


def test_a_failure_never_reaches_the_worker(app):
    asks = AskEstimator(app.state.settings, None)  # no history at all
    assert asks.price(lead(BOX, 100.0), runtime(app)) is None and asks.stats["failed"] == 1


# ---------------------------------------------------------------------------------------- in the fast lane
def fast(app, monkeypatch, sales):
    async def lookup(query, **kw):
        fast.queries.append(query)
        return sales, True

    fast.queries = []
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", lookup)
    lane = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    lane.asks = AskEstimator(app.state.settings, app.state.price_history)
    return lane


def test_two_sales_are_checked_against_the_shops(app, monkeypatch, shops):
    """Two people paid £395 and £400, but two shops have it for £300: that is what the next buyer will compare with."""
    shops(SET, 300.0, 320.0)
    lane = fast(app, monkeypatch, sold(395, 400, title=SET))
    result = asyncio.run(lane.price(lead(SET, 150.0), runtime(app)))
    assert result.research.price_basis == "ask_estimate" and result.research.avg_sold_price_gbp == 270.0
    assert "less than the two sales" in result.research.price_basis_note


def test_two_sales_stand_when_the_shops_are_dearer(app, monkeypatch, shops):
    shops(SET, 440.0, 450.0)
    result = asyncio.run(fast(app, monkeypatch, sold(395, 400, title=SET)).price(lead(SET, 150.0), runtime(app)))
    assert result.research.price_basis == "verified" and result.research.avg_sold_price_gbp == 395 and result.research.price_confidence == "low"


def test_too_few_sales_are_kept_for_the_estimate(app, monkeypatch):
    found = lead(BOX, 100.0)
    assert asyncio.run(fast(app, monkeypatch, sold(150)).price(found, runtime(app))) is None
    assert [s.price_gbp for s in found.few_sales] == [150.0]


def test_a_box_of_100_packs_is_never_priced_from_boxes_of_50(app, monkeypatch):
    """23 Dec: the count was dropped from the title before the sales were compared."""
    title = "Panini FIFA World Cup 2026 Stickers Box (100x Packs)"
    fifty = sold(40, 41, 42, 43, title="Panini FIFA World Cup 2026 Stickers Box 50 Packs")
    hundred = sold(88, 90, 91, 92, title="Panini FIFA World Cup 2026 Stickers Box 100 Packs")
    assert asyncio.run(fast(app, monkeypatch, fifty).price(lead(title, 45.0), runtime(app))) is None
    result = asyncio.run(fast(app, monkeypatch, fifty + hundred).price(lead(title, 45.0), runtime(app)))
    assert 88 <= result.research.avg_sold_price_gbp <= 92 and result.research.comps_used == 4


def test_a_card_from_shop_prices_is_never_high_priority():
    from types import SimpleNamespace
    from app.services import alert_tier as tiers

    tiers.configure(SimpleNamespace(tier_high_min_profit_gbp=30.0, tier_high_min_roi_pct=40.0), lambda name: True)
    try:
        for urgency in ("", "Restock", "Hot list", "New release"):
            deal = SimpleNamespace(title=BOX, net_profit_gbp=90.0, net_roi_pct=90.0, best_exit_net_gbp=None, buy_price_gbp=100.0, qualified=True,
                                   avg_sold_price_gbp=200.0, value_low_gbp=180.0, price_confidence="low", confidence_score=25, price_basis="ask_estimate",
                                   confidence_note="priced from what other UK shops ask, not from eBay sales", stock_urgency=urgency, comps=[],
                                   sold_30d_count=None, channel_name="online-flips", price_signal="", ingested_at=datetime.now(timezone.utc))
            assert alert_tier(deal).name == WATCH, urgency
    finally:
        tiers.configure(SimpleNamespace(), lambda name: False)
