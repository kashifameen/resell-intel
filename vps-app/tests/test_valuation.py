"""The price engine: a recency-weighted middle, odd prices left out, a three-point range, and how sure the price is."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app.database import Base, init_db
from app.models import Deal, SoldComp
from app.schemas import MarketResearchResult
from app.services import alert_tier as tiers
from app.services.alert_tier import HIGH, WATCH, alert_tier
from app.services.notifier import build_deal_alert
from app.services.price_basis import AI_ESTIMATE, ASK_ESTIMATE, MIXED, VERIFIED, realistic_price
from app.services.valuation import (age_in_days, backfill, confidence_of, floor_net, judge, judge_deal, put_on, quantile, range_line, sale_day,
                                    title_tightness, value_prices, value_sales, weight_of)

TODAY = date(2026, 12, 23)
SET = "LEGO Icons Rivendell 10316"


def sale(price, days=3, title=SET + " New Sealed", n=1):
    day = f"{TODAY - timedelta(days=days):%d %b %Y}" if days is not None else ""
    return SoldComp(price_gbp=price, sold_date=day, title=title, url=f"https://www.ebay.co.uk/itm/{n}", marketplace="eBay UK", condition="Brand new")


# ------------------------------------------------------------------------------------------------ the pieces
def test_dates_as_ebay_and_the_api_write_them():
    assert sale_day("21 Dec 2026") == sale_day("2026-12-21T10:00:00Z") == date(2026, 12, 21)
    assert sale_day("") is None and sale_day("recently") is None
    assert age_in_days("21 Dec 2026", TODAY) == 2 and age_in_days("2027-01-02", TODAY) == 0 and age_in_days(None, TODAY) is None


def test_the_last_fourteen_days_count_most():
    assert weight_of(0) == weight_of(14) == 1.0
    assert weight_of(28) == pytest.approx(0.5) and weight_of(42) == pytest.approx(0.25)
    assert weight_of(400) == 0.03  # old, but never nothing
    assert weight_of(28) > weight_of(None) > weight_of(42)  # no date: like a month ago
    assert weight_of(1, units=4) == 2.0 and weight_of(1, units=1000) == 3.0  # one listing that sold many never drowns the rest


def test_quantiles_with_equal_weights_are_the_usual_ones():
    prices = [10, 20, 30, 40, 50]
    assert [quantile(prices, [1] * 5, q) for q in (0, 0.25, 0.5, 0.75, 1)] == pytest.approx([10, 20, 30, 40, 50])
    assert quantile([10, 20], [1, 1], 0.5) == pytest.approx(15) and quantile([], [], 0.5) == 0 and quantile([7], [0.1], 0.9) == 7
    assert quantile([100, 100, 100, 60], [0.05, 0.05, 0.05, 1], 0.5) == pytest.approx(60, abs=6)  # the heavy one decides


# ------------------------------------------------------------------------------------------------ what it is worth
def test_a_three_point_range_from_agreeing_sales():
    v = value_prices([100, 102, 104, 106, 108, 110, 112], [1, 2, 3, 4, 5, 6, 7])
    assert v.low < v.market < v.high and (v.low, v.market, v.high) == (103, 106, 109) and v.price == v.market
    assert v.confidence == "high" and v.reasons == [] and v.count == 7


def test_recent_sales_move_the_price_and_old_ones_hardly():
    old, new = [150, 152, 148, 151, 149], [100, 102, 98]
    v = value_prices(old + new, [70, 75, 80, 85, 88, 2, 4, 6])
    assert 98 <= v.price <= 103  # £150 is what it was worth in October
    assert value_prices(old + new).price > 120  # (without dates nobody can tell)


@pytest.mark.parametrize("prices,odd", [
    ([100, 101, 99, 102, 98, 100, 480], 480),   # a job lot, or a shill bid
    ([100, 101, 99, 102, 98, 100, 160], 160),   # a rare variant
    ([100, 101, 99, 102, 98, 100, 12], 12),     # an empty box
    ([100, 101, 99, 102, 98, 100, 55], 55),     # a damaged one
])
def test_odd_prices_are_left_out(prices, odd):
    v = value_prices(prices, [2] * len(prices))
    assert v.left_out == 1 and odd not in [prices[i] for i in v.kept] and 98 <= v.price <= 101 and "left out" in v.note


def test_ordinary_ebay_variation_is_kept():
    v = value_prices([100, 100, 100, 100, 100, 115, 88], [2] * 7)
    assert v.left_out == 0  # all but two the same: that does not make £115 an oddity


def test_two_recent_low_sales_are_the_market_and_not_oddities():
    v = value_prices([100, 100, 101, 99, 100, 62, 60], [40, 45, 50, 38, 41, 2, 5])
    assert v.price <= 62 and {5, 6} <= set(v.kept) and v.confidence == "low"  # priced at what people pay now, and unsure
    v = value_prices([100, 98, 101, 99, 100, 62, 60], [1, 2, 3, 4, 3, 2, 5])
    assert v.left_out == 0 and v.price < 100  # just as fresh as the others: they count


def test_few_sales_are_priced_carefully():
    assert value_prices([80]).price == 80
    two = value_prices([100, 80], [1, 2])
    assert (two.price, two.low, two.high) == (80, 80, 100) and two.confidence == "low" and "only 2 sold prices found" in two.why
    assert value_prices([]).price == 0 and value_prices([0, -3]).confidence == "low"


def test_scattered_prices_are_priced_at_the_lower_end():
    v = value_prices([40, 60, 80, 100, 120, 105], [2] * 6)
    assert v.wide and v.price == v.low < v.market and v.confidence == "low" and "disagree" in v.why


def test_a_price_nobody_paid_lately_is_the_lower_one_and_unsure():
    v = value_prices([100, 104, 108, 112, 116, 120], [70, 72, 75, 80, 85, 88])
    assert v.price == v.low and v.confidence == "low" and "the newest sale is 70 days old" in v.why


def test_the_plain_helper_still_returns_a_price_and_a_note():
    price, note = realistic_price([100, 100, 100, 300])
    assert price == 100 and "unusually high" in note


# ------------------------------------------------------------------------------------------------ how sure
def test_confidence_falls_with_few_old_scattered_or_loosely_matching_sales():
    ages = [1, 3, 5, 8, 9, 12, 13, 14]
    good = value_prices([100, 101, 99, 102, 98, 100, 101, 99], ages)
    assert good.confidence == "high" and good.score >= 90
    assert value_prices([100, 101, 99, 102], ages[:4]).confidence == "medium"
    assert value_prices([100, 101, 99, 102, 98, 100, 101, 99], [40 + a for a in ages]).confidence == "medium"
    assert value_prices([100, 101, 99, 102, 98, 100, 101, 99]).confidence != "low"  # undated, but plenty and agreeing
    loose = value_prices([100, 101, 99, 102, 98, 100, 101, 99], ages, tightness=0.3)
    assert loose.confidence == "medium" and "only match loosely" in loose.why
    split = value_prices([100, 101, 99, 102, 98, 160, 161, 163], ages)
    assert split.confidence != "high" and "odd prices" in split.why


def test_every_low_confidence_says_why():
    for prices, ages in (([50], [1]), ([50, 60], [1, 1]), ([20, 90, 40, 60], [1] * 4), ([50] * 9, [90] * 9), ([50, 80, 81], [None] * 3)):
        v = value_prices(prices, ages)
        assert v.confidence == "low" and v.why, (prices, v)


def test_title_tightness():
    assert title_tightness(SET, ["LEGO 10316 Lord of the Rings NEW"]) == 1.0  # the set number says it all
    near = title_tightness("Pokemon Surging Sparks Booster Bundle", ["Pokemon Surging Sparks Booster Bundle Sealed"])
    far = title_tightness("Pokemon Surging Sparks Booster Bundle", ["Evercade Alpha Bartop Arcade Machine"])
    assert near > 0.8 > 0.4 > far


def test_how_the_price_was_reached_limits_the_confidence():
    many = [sale(100 + n, n, n=n) for n in range(8)]
    assert judge(SET, 104, VERIFIED, many, today=TODAY).confidence == "high"
    ai = judge(SET, 104, AI_ESTIMATE, many, today=TODAY)
    assert ai.confidence == "low" and "AI estimate" in ai.why
    assert judge(SET, 104, MIXED, many, today=TODAY).confidence == "low"
    ask = judge(SET, 104, ASK_ESTIMATE, [], today=TODAY)
    assert ask.confidence == "low" and "other UK shops ask" in ask.why
    assert judge(SET, 104, VERIFIED, [], today=TODAY).confidence == "low"
    assert judge("Two sets", 200, VERIFIED, [], bundle=True).confidence == "medium"
    capped = judge(SET, 60, VERIFIED, many, today=TODAY)
    assert capped.low == capped.market == 60  # priced below its sales on purpose: the range says so too


# ------------------------------------------------------------------------------------------------ on deals and alerts
def deal(prices=(300, 302, 304, 306, 308, 310, 312, 314), days=2, **extra):
    d = Deal(id="v1", title=SET, buy_price_gbp=150.0, avg_sold_price_gbp=307.0, net_profit_gbp=110.0, net_roi_pct=73.0, qualified=True, retailer="Argos",
             fee_amount_gbp=0.0, shipping_gbp=4.5, buy_url="https://www.argos.co.uk/product/1", channel_name="lego-online", raw_text="Title: x", also_at_json="[]", stock_urgency="",
             link_status="unchecked", price_basis=VERIFIED, ingested_at=datetime(2026, 12, 23, tzinfo=timezone.utc))
    d.comps = [sale(p, days, n=n) for n, p in enumerate(prices)]
    judge_deal(d, TODAY)
    for k, v in extra.items():
        setattr(d, k, v)
    return d


@pytest.fixture(autouse=True)
def usual_tiers():
    tiers.configure(SimpleNamespace(tier_high_min_profit_gbp=30.0, tier_high_min_roi_pct=40.0), lambda name: False)
    yield
    tiers.configure(SimpleNamespace(), lambda name: False)


def test_high_priority_needs_a_price_we_are_sure_of():
    assert alert_tier(deal()).name == HIGH
    few = alert_tier(deal(prices=(300, 310)))
    assert few.name == WATCH and "low price confidence: only 2 sold prices found" in few.why


@pytest.mark.parametrize("extra", [{"stock_urgency": "Restock"}, {"stock_urgency": "Hot list"}, {"stock_urgency": "New release"}])
def test_no_shortcut_to_high_priority_with_low_confidence(extra):
    assert alert_tier(deal(**extra)).name == HIGH
    assert alert_tier(deal(prices=(300,), **extra)).name == WATCH


def test_high_priority_rests_on_the_conservative_price_not_on_the_best_case():
    d = deal(value_low_gbp=200.0, value_market_gbp=307.0, value_high_gbp=500.0)
    assert floor_net(d) == 3.0 and alert_tier(d).name == WATCH  # £110 at the market price, £3 at the careful one
    d = deal(value_low_gbp=190.0, value_high_gbp=900.0, stock_urgency="Restock")
    assert floor_net(d) < 0 and alert_tier(d).name == WATCH
    assert floor_net(deal(value_low_gbp=None)) == 110.0
    vinted = deal(value_low_gbp=300.0, avg_sold_price_gbp=307.0, best_exit_net_gbp=130.0)
    assert floor_net(vinted) == 123.0  # on the route the profit is shown for


def test_the_alert_shows_the_range_and_the_reason():
    text_ = "\n".join(build_deal_alert(deal(), "https://app/reports/v1").lines)
    assert "cautious" in text_ and "market" in text_ and "best case" in text_ and "High confidence" in text_
    low = "\n".join(build_deal_alert(deal(prices=(300, 310)), "https://app/reports/v1").lines)
    assert "Low confidence (only 2 sold prices found" in low
    ask = "\n".join(build_deal_alert(deal(prices=(), price_basis=ASK_ESTIMATE, price_confidence="low", confidence_note="shops"), "https://x").lines)
    assert "Retail Ask Estimate (Low eBay Comps)" in ask


def test_card_and_report_show_range_confidence_and_reason(client, app):
    with app.state.session_factory() as db:
        good, bad = deal(), deal(prices=(300, 310))
        good.id, bad.id = "good", "bad"
        bad.title, bad.buy_url = "LEGO 10326 Natural History Museum", "https://shop.co.uk/p/10326"  # each product has one card
        db.add_all([good, bad])
        db.commit()
    feed = client.get("/?show=all").text
    card = lambda i: feed[feed.index(f'id="deal-{i}"'):].split("</article>")[0]  # noqa: E731
    assert 'data-confidence="high"' in card("good") and "data-range" in card("good") and "data-low-confidence" not in card("good")
    assert 'data-confidence="low"' in card("bad") and "only 2 sold prices found" in card("bad").split("data-low-confidence")[1]
    page = client.get("/reports/good").text
    assert all(word in page for word in ("Conservative", "Market", "Optimistic", "High confidence", "At the conservative price the profit would be"))
    assert "never marked High Priority" in client.get("/reports/bad").text


def test_the_report_never_shows_more_profit_at_the_conservative_price(client, app):
    """The headline counts eBay's fees and postage, but the line under it used Vinted: £24.03 at £96, and £37.82 at £92.81."""
    with app.state.session_factory() as db:
        row = deal()
        row.id, row.buy_price_gbp, row.avg_sold_price_gbp, row.value_low_gbp, row.value_market_gbp = "v", 54.99, 96.0, 92.81, 96.0
        row.fee_pct_used, row.fee_amount_gbp, row.shipping_gbp, row.net_profit_gbp, row.net_roi_pct = 13.0, 12.48, 4.5, 24.03, 43.7
        row.best_exit_platform, row.best_exit_net_gbp, row.cashback_gbp = "Vinted UK", 41.01, 0.0
        db.add(row)
        db.commit()
    page = client.get("/reports/v").text
    assert "£24.03" in page and "At the conservative price the profit would be £21.25." in page


def test_research_results_carry_the_range():
    r = MarketResearchResult(avg_sold_price_gbp=1)
    put_on(r, value_sales(SET, [sale(p, 1) for p in (100, 101, 102, 103, 104, 105)], TODAY))
    assert (r.value_low_gbp, r.value_market_gbp, r.value_high_gbp) == (101.25, 102.5, 103.75) and r.price_confidence == "high" and r.comps_used == 6


# ------------------------------------------------------------------------------------------------ deals from before
def test_old_deals_get_a_range_without_a_new_price(app):
    with app.state.session_factory() as db:
        for n in range(5):
            d = deal(price_confidence="", confidence_score=0, value_low_gbp=None, value_market_gbp=None, value_high_gbp=None)
            d.id = f"old{n}"
            db.add(d)
        db.commit()
    assert confidence_of(d).level == "high"  # worked out on the spot until then
    assert [backfill(app.state.session_factory, batch=3) for _ in range(3)] == [3, 2, 0]
    with app.state.session_factory() as db:
        for d in db.execute(select(Deal)).scalars():
            assert d.price_confidence == "high" and d.value_low_gbp < d.value_market_gbp < d.value_high_gbp
            assert d.avg_sold_price_gbp == 307.0 and d.net_profit_gbp == 110.0


def test_an_old_database_gets_the_new_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    Base.metadata.create_all(engine)
    new = ("value_low_gbp", "value_market_gbp", "value_high_gbp", "comps_used", "price_confidence", "confidence_score", "confidence_note")
    with engine.begin() as c:
        c.execute(text("DROP INDEX IF EXISTS ix_deals_price_confidence"))
        for name in new:
            c.execute(text(f"ALTER TABLE deals DROP COLUMN {name}"))
    assert not set(new) & {col["name"] for col in inspect(engine).get_columns("deals")}
    init_db(engine)
    assert set(new) <= {col["name"] for col in inspect(engine).get_columns("deals")}
    init_db(engine)  # and again, harmlessly
    with sessionmaker(engine)() as db:
        assert db.execute(select(Deal)).scalars().all() == []


def test_range_line_says_nothing_it_does_not_know():
    d = deal(prices=(), value_low_gbp=None, value_market_gbp=None, value_high_gbp=None)
    assert "Range" not in range_line(d) and "Low confidence" in range_line(d)
    assert json.dumps(range_line(deal()))
