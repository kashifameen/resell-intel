"""Tests for UK Private Seller 0% default fee migration and deep-discount LEGO leeway."""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.database import build_session_factory, create_app_engine, ensure_admin_user, init_db
from app.models import AppSettings, User
from app.schemas import ExtractedLead, MarketResearchResult, SoldCompItem
from app.services import lego
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi


def test_default_platform_fee_is_zero_and_migrates_legacy_13pct(tmp_path):
    assert Settings(_env_file=None).default_platform_fee_pct == 0.0
    db_path = tmp_path / "private_fee.db"
    settings = Settings(database_url=f"sqlite:///{db_path}", default_platform_fee_pct=0.0, admin_password="StrongPassword123!")
    engine = create_app_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    init_db(engine)

    # Seed a legacy 13% business-rate row and a custom 5% row
    with session_factory() as db:
        db.add(User(id=99, email="custom@example.com", password_hash="x", display_name="Custom"))
        db.flush()
        db.add(AppSettings(user_id=None, platform_fee_pct=13.0))
        db.add(AppSettings(user_id=99, platform_fee_pct=5.0))
        db.commit()

    ensure_admin_user(session_factory, settings)

    with session_factory() as db:
        rows = {r.user_id: r.platform_fee_pct for r in db.execute(select(AppSettings)).scalars()}
        assert rows[None] == 0.0
        assert rows[99] == 5.0  # custom user rate is preserved


def test_deep_discount_lego_leeway_qualifies_river_steamboat_at_private_fee():
    post_text = "Title: LEGO Ideas 21356 River Steamboat\nPrice: £144.99\nWas: £289.99\nhttps://www.lego.com/en-gb/product/river-steamboat-21356"
    assert lego.deep_discount_pct(144.99, post_text) == 50.0

    runtime = SimpleNamespace(
        platform_fee_pct=0.0,
        default_shipping_gbp=6.50,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
        default_cashback_pct=0.0,
    )
    ext = ExtractedLead(
        is_product_lead=True,
        title="LEGO Ideas 21356 River Steamboat",
        brand="LEGO",
        sku="21356",
        buy_price_gbp=144.99,
        retailer="LEGO",
        search_query="lego 21356",
        category="lego",
    )
    comp = SoldCompItem(
        title="LEGO Ideas 21356 River Steamboat New Sealed",
        price_gbp=185.0,
        url="https://www.ebay.co.uk/itm/123456789012",
        source="eBay UK",
    )
    res = MarketResearchResult(avg_sold_price_gbp=185.0, comps=[comp], model_used="eBay UK sold listings")
    roi = calculate_uk_roi(
        buy_price_gbp=144.99,
        avg_sold_price_gbp=185.0,
        fee_pct=0.0,
        shipping_gbp=6.50,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
    )
    # Without leeway, 23.1% ROI < 25% min_roi_pct -> not qualified
    assert roi.qualified is False

    payout = compute_payout_matrix(144.99, 185.0, FeeConfig(postage_gbp=6.50))
    analysis = LeadAnalysis(ext, res, roi, payout, SaturationResult())
    enforced = lego.enforce(analysis, runtime, post_text, ["https://www.lego.com/en-gb/product/river-steamboat-21356"])

    assert enforced.roi.qualified is True
    assert enforced.roi.net_profit_gbp == 33.51
    assert enforced.roi.net_roi_pct == 23.1
    assert "Deep LEGO discount (50% off RRP)" in enforced.research.price_basis_note


def test_lego_without_set_number_or_accessory_still_disqualified_even_at_50pct_off():
    runtime = SimpleNamespace(
        platform_fee_pct=0.0,
        default_shipping_gbp=6.50,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
        default_cashback_pct=0.0,
    )
    ext = ExtractedLead(
        is_product_lead=True,
        title="LED Light Kit for LEGO 21356 River Steamboat",
        brand="LEGO",
        sku="21356",
        buy_price_gbp=20.0,
        retailer="Shop",
        search_query="lego 21356",
        category="lego",
    )
    comp = SoldCompItem(title="LEGO 21356 River Steamboat New", price_gbp=185.0, url="https://www.ebay.co.uk/itm/123456789012")
    res = MarketResearchResult(avg_sold_price_gbp=185.0, comps=[comp], model_used="eBay UK sold listings")
    roi = calculate_uk_roi(buy_price_gbp=20.0, avg_sold_price_gbp=185.0, fee_pct=0.0, shipping_gbp=6.50, min_roi_pct=25.0, min_net_profit_gbp=15.0)
    payout = compute_payout_matrix(20.0, 185.0, FeeConfig(postage_gbp=6.50))
    enforced = lego.enforce(LeadAnalysis(ext, res, roi, payout, SaturationResult()), runtime, "Title: LED Light Kit for LEGO 21356\nPrice: £20\nWas: £55")
    assert enforced.roi.qualified is False
    assert "accessory" in enforced.roi.disqualification_reason.lower()
