"""Tests for the Argos unposted-code safeguard (code_price.needs_unposted_code, alert_tier, and UI badge)."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Deal
from app.services.alert_tier import HIGH, WATCH, alert_tier, is_sniper
from app.services.code_price import needs_unposted_code
from tests.conftest import login


def _argos_deal(**overrides):
    base = dict(
        id="argos-1",
        title="Braun NEVO 17010C Electric Foil Shaver",
        retailer="Argos",
        buy_url="https://www.argos.co.uk/product/9969283",
        buy_price_gbp=200.0,
        avg_sold_price_gbp=342.50,
        net_profit_gbp=93.48,
        net_roi_pct=46.7,
        best_exit_platform="eBay UK Private Seller",
        best_exit_net_gbp=93.48,
        best_exit_roi_pct=46.7,
        value_low_gbp=292.60,
        value_market_gbp=342.50,
        value_high_gbp=380.0,
        fee_pct_used=0.0,
        shipping_gbp=4.50,
        cashback_gbp=0.0,
        qualified=True,
        link_status="live",
        sold_30d_count=15,
        price_confidence="high",
        confidence_score=80,
        price_basis="verified",
        channel_name="🏷️┇70-90-discount",
        raw_text="Title: Braun NEVO 17010C\nPrice: £200.00\nWas: £840.00\nhttps://www.argos.co.uk/product/9969283",
        also_at_json="[]",
        seen_in="",
        is_gem=False,
        price_signal="",
        stock_urgency="",
        before_move_json="{}",
        comps=[SimpleNamespace(price_gbp=340.0) for _ in range(5)],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_argos_discount_without_code_is_downgraded_from_sniper_and_high():
    deal = _argos_deal()
    assert needs_unposted_code(deal) is True
    assert is_sniper(deal) is False
    tier = alert_tier(deal)
    assert tier.name == WATCH and tier.sniper is False
    assert "checkout code" in tier.why.lower()


def test_argos_with_actual_code_in_post_still_qualifies_for_sniper_and_high():
    deal = _argos_deal(
        raw_text="Title: Braun NEVO 17010C\nPrice: £200.00\nUse code BRAUN50 at checkout\nhttps://www.argos.co.uk/product/9969283"
    )
    assert needs_unposted_code(deal) is False
    assert is_sniper(deal) is True
    tier = alert_tier(deal)
    assert tier.name == HIGH and tier.sniper is True


def test_normal_argos_rrp_restock_is_not_flagged_as_code_needed():
    etb = _argos_deal(
        title="Pokemon Prismatic Evolutions ETB",
        buy_price_gbp=49.99,
        avg_sold_price_gbp=105.0,
        net_profit_gbp=50.51,
        net_roi_pct=101.0,
        best_exit_net_gbp=50.51,
        best_exit_roi_pct=101.0,
        value_low_gbp=95.0,
        channel_name="pokemon-restocks",
        raw_text="Title: Pokemon Prismatic Evolutions ETB\nPrice: £49.99\nhttps://www.argos.co.uk/product/1234567",
    )
    assert needs_unposted_code(etb) is False
    assert is_sniper(etb) is True
    assert alert_tier(etb).name == HIGH


def test_code_needed_badge_renders_on_feed_and_report(test_settings):
    app = create_app(custom_settings=test_settings)
    with app.state.session_factory() as db:
        db.add(
            Deal(
                id="argos-braun-1",
                title="Braun NEVO 17010C Electric Foil Shaver",
                retailer="Argos",
                buy_url="https://www.argos.co.uk/product/9969283",
                buy_price_gbp=200.0,
                avg_sold_price_gbp=342.50,
                fee_amount_gbp=0.0,
                net_profit_gbp=93.48,
                net_roi_pct=46.7,
                best_exit_platform="eBay UK Private Seller",
                best_exit_net_gbp=93.48,
                best_exit_roi_pct=46.7,
                qualified=True,
                channel_name="70-90-discount",
                raw_text="Title: Braun NEVO 17010C\nPrice: £200.00\nWas: £840.00",
                sold_30d_count=12,
                price_confidence="high",
            )
        )
        db.commit()

    web = login(TestClient(app))
    feed = web.get("/").text
    report = web.get("/reports/argos-braun-1").text
    assert "data-code-needed" in feed and "Code needed" in feed
    assert "data-code-needed" in report and "Code needed" in report
