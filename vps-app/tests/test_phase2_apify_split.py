"""Phase 2 tests: Apify 70/30 split and sold-price overflow when CompsAPI holds searches for winners."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.schemas import NormalizedLead, SoldCompItem
from app.services import ebay_uk
from app.services.apify_sold import ApifySold
from app.services.fast_price import FastPrice
from app.services.search_guard import RESERVED


def test_apify_70_30_split_reserves_30pct_for_auctions(tmp_path):
    now = lambda: datetime(2027, 1, 1, 18, 0, tzinfo=timezone.utc)
    s = Settings(
        apify_token="tok-test",
        apify_monthly_results=1200,
        apify_results_per_check=5,
        apify_auctions_enabled=True,
        version_file_path=str(tmp_path / "version.txt"),
    )
    apify = ApifySold(s, now=now)
    assert apify.can_spend_sold() is True

    # Simulate 840 sold results already used (70% of 1200): sold overflow stops, leaving 30% for auctions
    data = apify._load()
    data["results"] = 840.0
    data["auctions_month"] = 0.0
    apify._save(data)
    assert apify.can_spend_sold() is False

    # If auctions are off, 100% (up to 1200) is available for sold checks
    s_off = s.model_copy(update={"apify_auctions_enabled": False})
    apify_off = ApifySold(s_off, now=now)
    assert apify_off.can_spend_sold() is True


@pytest.mark.asyncio
async def test_fast_price_uses_apify_overflow_when_compsapi_reserved(monkeypatch, app):
    fp = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))

    class StubGuard:
        def never(self, ch): return False
        def never_early(self, ch): return False
        def one_search_only(self, *a, **kw): return False
        def is_dead_end(self, *a, **kw): return False
        def has_proven_itself(self, ch): return False
        def spend(self, *a, **kw): return RESERVED
        def spend_on_cut(self, *a, **kw): return False

    class StubComps:
        paid_plan = True
        def left_today(self): return 50

    class StubApify:
        enabled = True
        def can_spend_sold(self): return True
        async def sold_comps(self, query):
            return [
                SoldCompItem(title="LEGO Ideas 21356 River Steamboat New Sealed", price_gbp=240.0, url="https://www.ebay.co.uk/itm/111111111111"),
                SoldCompItem(title="LEGO Ideas 21356 River Steamboat Brand New", price_gbp=245.0, url="https://www.ebay.co.uk/itm/222222222222"),
                SoldCompItem(title="LEGO Ideas 21356 River Steamboat Sealed", price_gbp=250.0, url="https://www.ebay.co.uk/itm/333333333333"),
            ]

    fp.guard = StubGuard()
    monkeypatch.setattr(ebay_uk, "COMPSAPI", StubComps())
    monkeypatch.setattr(ebay_uk, "APIFY", StubApify())

    lead = NormalizedLead(
        dedup_hash="apify-overflow-test-1",
        channel_id="ch-1",
        channel_name="hotukdeals-lego-deals",
        guild_name="Main",
        timestamp="2027-01-01T17:00:00Z",
        item_fingerprint="lego-21356",
        unified_text="Title: LEGO Ideas 21356 River Steamboat\nPrice: £140.00\nURL: https://www.smythstoys.com/uk/en-gb/lego-21356",
        urls=["https://www.smythstoys.com/uk/en-gb/lego-21356"],
    )
    rt = SimpleNamespace(
        platform_fee_pct=0.0,
        default_shipping_gbp=4.5,
        min_roi_pct=25.0,
        min_net_profit_gbp=30.0,
        default_cashback_pct=0.0,
        ebay_business_fee_pct=12.8,
        ebay_business_fixed_gbp=0.30,
        ebay_business_reg_pct=0.35,
        stockx_fee_pct=9.5,
        stockx_proc_pct=3.0,
        stockx_shipping_gbp=4.0,
    )
    result = await fp.price(lead, rt)
    assert result is not None, f"not_priced={lead.not_priced!r} stats={dict(fp.stats)}"
    assert result.roi.qualified is True
    assert lead.searches == 0  # zero CompsAPI credits spent
    assert fp.stats["apify_overflow_used"] == 1
