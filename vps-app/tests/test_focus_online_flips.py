"""Tests for focusing on the #online-flips channel."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.schemas import IngestPayload, NormalizedLead
from app.services.fast_price import FastPrice, read_plain_post
from app.services.search_guard import SearchGuard


def test_read_plain_post_parses_online_flips_with_retail_and_resell_prices():
    text = (
        "Fire Caste Warhammer Special Edition\n"
        "Retail: Approx £50\n"
        "Resell: £95-£120\n"
        "Buy: https://www.warhammer.com/en-GB/shop/fire-caste-special-edition"
    )
    urls = ["https://www.warhammer.com/en-GB/shop/fire-caste-special-edition"]
    post = read_plain_post(text, urls)
    assert post is not None
    assert post.price == 50.0
    assert "Fire Caste" in post.title
    assert post.product_url == urls[0]


@pytest.mark.asyncio
async def test_online_flips_post_with_retail_and_resell_prices_directly_without_search(app):
    fp = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    text = (
        "Fire Caste Warhammer Special Edition\n"
        "Retail: £50.00\n"
        "Resell: £95-£120\n"
        "https://www.warhammer.com/en-GB/shop/fire-caste-special-edition"
    )
    lead = NormalizedLead(
        dedup_hash="online-flips-1",
        channel_id="ch-online-flips",
        channel_name="🐬┇online-flips",
        guild_name="Main",
        timestamp="2027-01-02T11:00:00Z",
        item_fingerprint="fire-caste-warhammer",
        unified_text=text,
        urls=["https://www.warhammer.com/en-GB/shop/fire-caste-special-edition"],
    )
    rt = SimpleNamespace(
        platform_fee_pct=0.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=30.0,
        default_cashback_pct=0.0, ebay_business_fee_pct=12.8, ebay_business_fixed_gbp=0.30,
        ebay_business_reg_pct=0.35, stockx_fee_pct=9.5, stockx_proc_pct=3.0, stockx_shipping_gbp=4.0,
    )
    res = await fp.price(lead, rt)
    assert res is not None
    assert res.roi.qualified is True
    assert res.roi.buy_price_gbp == 50.0
    assert res.roi.avg_sold_price_gbp == 95.0
    assert lead.searches == 0


def test_search_guard_favours_products_written_up_in_online_flips(app, tmp_path):
    guard = SearchGuard(
        app.state.settings.model_copy(update={"version_file_path": str(tmp_path / "version.txt")}),
        app.state.session_factory,
    )

    class StubFlipNotes:
        def of(self, title, url=""):
            return [{"title": title}] if "Fire Caste" in title else []

    guard.flip_notes = StubFlipNotes()
    assert guard.is_favoured("hotukdeals-trending-deals", "Fire Caste Warhammer Special Edition", "") is True
    assert guard.is_favoured("hotukdeals-trending-deals", "Ordinary Kettle 1.7L", "") is False


def test_online_flips_not_blocked_as_duplicate_by_earlier_monitor_post(client, app, monkeypatch):
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    url = "https://www.warhammer.com/en-GB/shop/fire-caste-special-edition-999"
    # First: monitor channel posts the same link
    r1 = client.post(
        "/api/ingest",
        json=IngestPayload(
            guild_name="Main",
            channel_name="hotukdeals-trending-deals",
            channel_id="ch-hukd",
            message_id="m-hukd-1",
            content=f"Fire Caste Warhammer Special Edition £50.00 {url}",
        ).model_dump(),
        headers={"X-API-Key": app.state.settings.ingest_secret},
    )
    assert r1.status_code in (200, 202)

    # Second: staff write it up in #online-flips — must NOT be ignored as duplicate_24h
    r2 = client.post(
        "/api/ingest",
        json=IngestPayload(
            guild_name="Main",
            channel_name="🐬┇online-flips",
            channel_id="ch-online-flips",
            message_id="m-of-1",
            content=f"Fire Caste Warhammer Special Edition\nRetail: £50.00\nResell: £95-£120\n{url}",
        ).model_dump(),
        headers={"X-API-Key": app.state.settings.ingest_secret},
    )
    assert r2.status_code in (200, 202)
    assert r2.json().get("reason") != "duplicate_24h"
