"""Part 2 (1 Jan 2027): Trainer pricing, one-value-per-shoe cache, 24h late sweep, Euro guard, size bands, 14d recency & trend, day-after recheck, and card display."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import BlockedPost, Deal, SoldComp
from app.schemas import NormalizedLead, SoldCompItem
from app.services.late_sweep import EMERGENCY_BUFFER, LOOKBACK_HOURS, LateDaySweep
from app.services.trainer_pricing import (
    EU_NOTE,
    TOO_FEW_SALES,
    VALUE_NOT_KNOWN,
    TrainerValueCache,
    is_euro_post,
    paying_size_bands,
    pick_trainer_median,
    shoe_value_key,
    size_band_summary,
    trainer_card_summary,
)
from tests.conftest import login


def _comp(title: str, price: float, days_ago: int = 3, today: date | None = None) -> SoldCompItem:
    d = (today or date(2027, 1, 1)) - timedelta(days=days_ago)
    return SoldCompItem(
        title=title,
        price_gbp=price,
        sold_date=d.isoformat(),
        url=f"https://www.ebay.co.uk/itm/1234567{days_ago:02d}{int(price)}",
        source="eBay UK",
    )


def test_2a_one_value_per_shoe_by_style_code_and_name_reused(test_settings):
    app = create_app(custom_settings=test_settings)
    cache = TrainerValueCache(app.state.session_factory)
    today = date(2027, 1, 1)
    now = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)

    assert shoe_value_key("Nike Kobe 6 Protro IQ3902-002 UK 9") == "code:IQ3902-002"
    assert shoe_value_key("Nike Kobe 6 Protro IQ3902-002") == shoe_value_key("Kobe 6 IQ3902-002 UK 10")
    assert shoe_value_key("Travis Scott x Air Jordan 1 Low OG Shy Pink").startswith("name:")

    sales = [
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 8", 290, 2, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 9", 300, 3, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 10", 310, 4, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 9.5", 295, 5, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 8.5", 305, 6, today),
    ]
    stored = cache.put("Nike Kobe 6 Protro IQ3902-002", sales, now=now, uk_shop_url="https://www.size.co.uk/p/1", buy_price_gbp=175.0)
    assert stored.median_gbp == 300.0
    assert stored.status == "valued"

    # Reused for a later post of the same shoe without a new search
    reused = cache.get("Kobe 6 IQ3902-002 Restock UK 10", now=now + timedelta(hours=6))
    assert reused is not None and reused.median_gbp == 300.0


def test_2b_late_sweep_24h_lookback_and_hyped_trainers_go_first(test_settings):
    assert LOOKBACK_HOURS == 24
    app = create_app(custom_settings=test_settings)
    now = datetime(2027, 1, 1, 21, 30, tzinfo=timezone.utc)
    morning = now - timedelta(hours=18)  # 18h ago: would have been lost under old 12h lookback!

    with app.state.session_factory() as db:
        db.add_all([
            BlockedPost(
                day="2027-01-01",
                fingerprint="fp-trainer-morning",
                channel="sneaker-drops",
                reason="searches_kept_for_winners",
                title="Kobe 6 Protro Basketball Shoes IQ3902-002",
                text="Title: Kobe 6 Protro Basketball Shoes IQ3902-002\nPrice: £175.00\nhttps://www.size.co.uk/product/kobe/1/",
                last_at=morning,
            ),
            BlockedPost(
                day="2027-01-01",
                fingerprint="fp-ordinary-shoe",
                channel="sneaker-drops",
                reason="searches_kept_for_winners",
                title="Nike Dunk Low Retro Panda",
                text="Title: Nike Dunk Low Retro Panda\nPrice: £110.00\nhttps://www.size.co.uk/product/panda/2/",
                last_at=morning,
            ),
            BlockedPost(
                day="2027-01-01",
                fingerprint="fp-other-deal",
                channel="online-flips",
                reason="searches_kept_for_winners",
                title="Sony WH-1000XM5 Headphones",
                text="Title: Sony WH-1000XM5 Headphones\nPrice: £199.00\nWas: £349.00\nhttps://www.currys.co.uk/products/1.html",
                last_at=now - timedelta(hours=2),
            ),
        ])
        db.commit()

    sweep = LateDaySweep(app.state.session_factory, test_settings, app.state.worker_pool, comps_api=None, clock=lambda: now)
    cands = sweep.pick_candidates(now)
    titles = [c["title"] for c in cands]
    assert titles[0] == "Kobe 6 Protro Basketball Shoes IQ3902-002"  # hyped morning trainer goes FIRST
    assert "Nike Dunk Low Retro Panda" not in titles  # ordinary shoes stay excluded
    assert "Sony WH-1000XM5 Headphones" in titles


def test_2c_euro_post_never_becomes_uk_deal(test_settings):
    assert is_euro_post("Title: Travis Scott x Jordan 1 Low\nPrice: €180.00\nhttps://www.bstn.com/eu_de/p/1") is True
    assert is_euro_post("Title: Travis Scott x Jordan 1 Low\nPrice: £155.00\nhttps://www.size.co.uk/p/1") is False

    test_settings.fast_price_enabled = True
    app = create_app(custom_settings=test_settings)
    fp = app.state.worker_pool.fast_price
    lead = NormalizedLead(
        guild_name="G",
        channel_name="eu-sneakers",
        channel_id="1",
        message_id="m1",
        timestamp="2027-01-01T10:00:00Z",
        unified_text="Title: Kobe 6 Protro IQ3902-002\nPrice: €190.00\nURL: https://www.bstn.com/eu_de/p/1",
        urls=["https://www.bstn.com/eu_de/p/1"],
        dedup_hash="eu1",
        item_fingerprint="eu1",
    )
    rt = SimpleNamespace(platform_fee_pct=0.0, default_shipping_gbp=4.50, min_roi_pct=25.0, min_net_profit_gbp=15.0)
    res = asyncio.run(fp.price(lead, rt))
    assert res is None
    assert lead.not_priced == "eu_shop_import_costs"
    assert lead.no_profit is True


def test_2d_size_bands_and_no_mixing_or_kids():
    today = date(2027, 1, 1)
    title = "Nike Kobe 6 Protro IQ3902-002"
    sales = [
        # UK 3-6.5 (only 2 sales -> too few sales)
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 6", 240, 2, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 6.5", 250, 3, today),
        # UK 7-11 (4 sales -> median £295)
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 8", 290, 2, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 9", 295, 3, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 10", 295, 4, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 11", 310, 5, today),
        # UK 11.5+ (3 sales -> median £340)
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 11.5", 330, 2, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 12", 340, 3, today),
        _comp("Nike Kobe 6 Protro IQ3902-002 UK 13", 350, 4, today),
        # Children's GS pair (must be excluded!)
        _comp("Nike Kobe 6 Protro IQ3902-002 GS UK 5", 130, 2, today),
    ]
    bands = {b["band"]: b for b in size_band_summary(title, sales, today=today)}
    assert bands["UK 3-6.5"]["label"] == TOO_FEW_SALES and bands["UK 3-6.5"]["median_gbp"] is None
    assert bands["UK 7-11"]["median_gbp"] == 295.0 and bands["UK 7-11"]["count"] == 4
    assert bands["UK 11.5+"]["median_gbp"] == 340.0 and bands["UK 11.5+"]["count"] == 3

    paying = paying_size_bands(list(bands.values()), buy_price_gbp=175.0, fee_pct=0.0, shipping_gbp=6.50, min_net_profit_gbp=30.0, min_roi_pct=25.0)
    assert [p["band"] for p in paying] == ["UK 7-11", "UK 11.5+"]


def test_2e_prefer_last_14_days_when_5_plus_and_detect_falling_price():
    today = date(2027, 1, 1)
    sales = [
        # 5 recent sales (<=14d) around £240
        _comp("Shoe UK 9", 235, 2, today),
        _comp("Shoe UK 9", 240, 4, today),
        _comp("Shoe UK 9", 240, 6, today),
        _comp("Shoe UK 9", 245, 9, today),
        _comp("Shoe UK 9", 240, 12, today),
        # 4 older sales (>14d) around £310
        _comp("Shoe UK 9", 300, 20, today),
        _comp("Shoe UK 9", 310, 25, today),
        _comp("Shoe UK 9", 315, 30, today),
        _comp("Shoe UK 9", 310, 35, today),
    ]
    chosen, med_14d, falling, note = pick_trainer_median(sales, today=today)
    assert chosen == 240.0
    assert med_14d == 240.0
    assert falling is True
    assert "Price falling" in note


def test_2f_no_sales_yet_and_day_after_recheck_once(test_settings):
    app = create_app(custom_settings=test_settings)
    cache = TrainerValueCache(app.state.session_factory)
    rel_day = date(2027, 1, 1)
    row = cache.put(
        "Tom Sachs x NikeCraft Mars Yard 3.0",
        [],
        now=datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc),
        release_date=rel_day,
        uk_shop_url="https://www.size.co.uk/product/mars-yard/1/",
        buy_price_gbp=230.0,
    )
    assert row.status == "no_sales_yet"
    # Same day: not due yet
    assert cache.due_for_day_after_recheck(today=rel_day) == []
    # Next day: due once
    due = cache.due_for_day_after_recheck(today=rel_day + timedelta(days=1))
    assert len(due) == 1 and due[0].shoe_key == row.shoe_key
    cache.mark_rechecked(row.shoe_key)
    # After recheck: never due again
    assert cache.due_for_day_after_recheck(today=rel_day + timedelta(days=2)) == []


def test_2g_trainer_card_renders_sizes_that_pay_and_sort_by_return_pct(test_settings):
    app = create_app(custom_settings=test_settings)
    today = date.today()
    with app.state.session_factory() as db:
        deal = Deal(
            id="trainer-card-1",
            title="Nike Kobe 6 Protro IQ3902-002",
            category="clothes",
            retailer="Size?",
            buy_url="https://www.size.co.uk/product/kobe/1/",
            buy_price_gbp=175.0,
            avg_sold_price_gbp=295.0,
            fee_pct_used=0.0,
            fee_amount_gbp=0.0,
            shipping_gbp=6.50,
            net_profit_gbp=113.50,
            net_roi_pct=64.9,
            best_exit_platform="eBay UK Private Seller",
            best_exit_net_gbp=113.50,
            best_exit_roi_pct=64.9,
            qualified=True,
            sold_30d_count=12,
            price_confidence="high",
            raw_text="Title: Nike Kobe 6 Protro IQ3902-002\nPrice: £175.00",
        )
        db.add(deal)
        for i, sz in enumerate(("UK 8", "UK 9", "UK 10", "UK 11")):
            db.add(
                SoldComp(
                    deal_id="trainer-card-1",
                    title=f"Nike Kobe 6 Protro IQ3902-002 {sz}",
                    price_gbp=295.0 + i,
                    sold_date=(today - timedelta(days=i + 1)).isoformat(),
                    url=f"https://www.ebay.co.uk/itm/9990001110{i}",
                    marketplace="eBay UK",
                )
            )
        db.commit()

    web = login(TestClient(app))
    html = web.get("/?category=clothes&sort=roi").text
    assert "Sizes that pay:" in html
    assert "UK 7-11" in html
    assert "Return % (ROI)" in html

    # Value not known yet note when avg_sold == 0
    unknown_deal = SimpleNamespace(title="Travis Scott x Air Jordan 1 Low OG Shy Pink", buy_price_gbp=130.0, avg_sold_price_gbp=0.0, comps=[], raw_text="Price: £130.00", buy_url="https://www.size.co.uk/p/2")
    s = trainer_card_summary(unknown_deal)
    assert s is not None and s["status_note"] == VALUE_NOT_KNOWN
    # Euro note on EU post
    eu_deal = SimpleNamespace(title="Nike Kobe 6 Protro IQ3902-002", buy_price_gbp=175.0, avg_sold_price_gbp=295.0, comps=[], raw_text="Price: €190.00", buy_url="https://www.bstn.com/eu_de/p/1")
    s_eu = trainer_card_summary(eu_deal)
    assert s_eu is not None and s_eu["eu_note"] == EU_NOTE
