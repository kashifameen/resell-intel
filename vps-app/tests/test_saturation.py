"""eBay UK Active vs 90-day Sold saturation scoring with Gemini Search Grounding fallback."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import Deal
from app.schemas import ExtractedLead
from app.services import ebay_uk
from app.services.research import (
    SATURATION_HIGH,
    SATURATION_LOW,
    SATURATION_MODERATE,
    MarketResearchEngine,
    score_saturation,
)


def test_parse_result_count_heading_bot_wall_and_zero():
    html = '<h1 class="srp-controls__count-heading"><span class="BOLD">1,234</span> results for lego 10311</h1>'
    assert ebay_uk.parse_ebay_result_count(html) == 1234
    assert ebay_uk.parse_ebay_result_count("<html>Pardon our interruption...</html>") is None
    assert ebay_uk.parse_ebay_result_count("<html><h3>No exact matches found</h3></html>") == 0
    assert ebay_uk.parse_ebay_result_count("") is None


def test_score_saturation_thresholds():
    assert score_saturation(5, 90) == SATURATION_LOW  # 0.17 months of supply
    assert score_saturation(50, 60) == SATURATION_MODERATE  # exactly 2.5 months
    assert score_saturation(100, 30) == SATURATION_HIGH == "High Dump Risk — Fast Flip Only"
    assert score_saturation(3, 0) == SATURATION_HIGH  # nothing selling
    assert score_saturation(None, 10) == ""


@pytest.mark.asyncio
async def test_fetch_listing_counts_and_rate_limit():
    def ok(request):
        sold = request.url.params.get("LH_Sold") == "1"
        n = "300" if sold else "40"
        return httpx.Response(200, text=f'<h1 class="srp-controls__count-heading"><span class="BOLD">{n}</span> results</h1>')

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as http:
        assert await ebay_uk.fetch_ebay_uk_listing_counts("lego 10311", http_client=http) == (40, 300)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(429))) as http:
        assert await ebay_uk.fetch_ebay_uk_listing_counts("lego 10311", http_client=http) == (None, None)


@pytest.mark.asyncio
async def test_research_saturation_uses_ebay_then_ai_fallback(test_settings, monkeypatch):
    calls = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append((model, config))
            return SimpleNamespace(text=json.dumps({"active_count": 400, "sold_90d_count": 60}))

    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=FakeModels()))
    item = ExtractedLead(is_product_lead=True, title="Stanley Quencher 40oz", search_query="stanley quencher 40oz")

    async def _live(q, **kw):
        return 10, 120

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_listing_counts", _live)
    res = await engine.research_saturation(item, allow_ai_fallback=True)
    assert (res.active_count, res.sold_90d_count, res.label, res.source) == (10, 120, SATURATION_LOW, "ebay")
    assert calls == []

    async def _blocked(q, **kw):
        return None, None

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_listing_counts", _blocked)
    assert (await engine.research_saturation(item, allow_ai_fallback=False)).label == ""
    res = await engine.research_saturation(item, allow_ai_fallback=True)
    assert (res.label, res.source) == (SATURATION_HIGH, "ai_search")
    model, config = calls[0]
    assert model == "gemini-3.8-flash"
    assert config.tools and getattr(config, "response_mime_type", None) is None


def test_saturation_badges_on_card_and_report(client):
    with client.app.state.session_factory() as db:
        db.add(Deal(
            id="sat-01", title="Stanley Quencher 40oz", retailer="Argos", buy_price_gbp=30.0, avg_sold_price_gbp=45.0,
            fee_amount_gbp=5.85, net_profit_gbp=4.65, net_roi_pct=15.5, qualified=False, category="retail_tech",
            active_listings_count=400, sold_90d_count=60, saturation_label=SATURATION_HIGH, saturation_source="ai_search",
        ))
        db.commit()
    assert "High Dump Risk — Fast Flip Only" in client.get("/?hide_dq=0").text
    report = client.get("/reports/sat-01").text
    assert "High Dump Risk — Fast Flip Only" in report
    assert "Market Saturation" in report and "400" in report and "Google Search grounding" in report
