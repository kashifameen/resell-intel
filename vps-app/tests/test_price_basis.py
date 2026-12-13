"""AI-estimated prices are labelled on the card and explained on the report."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.models import AppSettings, Deal, SoldComp
from app.schemas import ExtractedLead, SoldCompItem
from app.services.price_basis import AI_ESTIMATE, MIXED, VERIFIED, classify_bundle, classify_single, price_basis
from app.services.research import MarketResearchEngine


def _c(price, url="", mp="eBay UK"):
    return SoldCompItem(price_gbp=price, url=url, marketplace=mp, title="x")


def test_classify_single():
    basis, note = classify_single([_c(70, "https://www.ebay.co.uk/itm/1"), _c(80, "https://www.ebay.co.uk/itm/2")], query="lego 75367", model="Gemini")
    assert basis == VERIFIED and "Median of 2 sold listings (£70.00–£80.00)" in note and "“lego 75367”" in note

    basis, note = classify_single([_c(70, "https://www.ebay.co.uk/itm/1"), _c(90)], query="q", model="Gemini")
    assert basis == MIXED and "Only 1 sale could be verified" in note

    basis, note = classify_single([_c(60, mp="Vinted UK"), _c(64, "https://vertexaisearch.cloud.google.com/x")], query="pokemon etb", model="Gemini")
    assert basis == AI_ESTIMATE
    assert "Gemini searched Google for “pokemon etb”" in note and "2 recent sales on Vinted UK and eBay UK at £60.00–£64.00" in note

    basis, note = classify_single([], query="q", model="Gemini")
    assert basis == AI_ESTIMATE and "no comparable sales" in note


def test_classify_bundle():
    items = [{"name": "ETB", "price_source": "ebay_sold"}, {"name": "Charizard", "price_source": "ai_estimate"}, {"name": "Tin", "price_source": ""}]
    basis, note = classify_bundle(items)
    assert basis == MIXED
    assert "1 of 3 items from real eBay UK sales" in note and "1 AI estimate from web search (Charizard)" in note and "Tin" in note
    assert classify_bundle([{"name": "a", "price_source": "ebay_sold"}])[0] == VERIFIED


def test_pipeline_prices_from_real_sales_when_enough_exist(test_settings, monkeypatch):
    class FakeModels:
        def __init__(self):
            self.n = 0

        def generate_content(self, *, model, contents, config):
            self.n += 1
            if self.n == 1:
                return SimpleNamespace(text=json.dumps({"is_product_lead": True, "title": "LEGO 75367", "buy_price_gbp": 300,
                                                        "search_query": "lego 75367"}))
            return SimpleNamespace(text=json.dumps({"avg_sold_price_gbp": 999.0, "comps": []}))  # AI overshoots

    async def scraped(query, **kw):
        return [_c(p, f"https://www.ebay.co.uk/itm/{i}") for i, p in enumerate((520.0, 540.0, 600.0))]

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", scraped)
    test_settings.gemini_report_model = test_settings.gemini_model  # single tier
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=FakeModels()))
    runtime = AppSettings(id=1, min_roi_pct=25.0, min_net_profit_gbp=15.0, platform_fee_pct=13.0, default_shipping_gbp=4.5, ignored_channels="")
    analysis = asyncio.run(engine.analyze_extracted(
        ExtractedLead(is_product_lead=True, title="LEGO 75367", buy_price_gbp=300.0, search_query="lego 75367"), runtime))
    assert analysis.research.avg_sold_price_gbp == 540.0 and analysis.roi.avg_sold_price_gbp == 540.0
    assert analysis.research.price_basis == VERIFIED


def _deal(deal_id, title, comps, **extra):
    d = Deal(id=deal_id, guild_name="g", channel_name="c", channel_id="1", raw_text=title, title=title, retailer="Argos",
             buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=30.0, avg_sold_price_gbp=55.0, fee_pct_used=13.0,
             fee_amount_gbp=7.15, shipping_gbp=4.5, net_profit_gbp=13.35, net_roi_pct=44.5, qualified=True, **extra)
    for price, url in comps:
        d.comps.append(SoldComp(marketplace="eBay UK", sold_date="Recent", condition="New", price_gbp=price, title=title, url=url))
    return d


def test_card_and_report_label_ai_estimates(client: TestClient, app):
    with app.state.session_factory() as db:
        db.add(_deal("ai-1", "Guessed Air Fryer", [(55.0, "")], price_basis=AI_ESTIMATE,
                     price_basis_note="AI estimate. Gemini searched Google for “ninja af400” and reported 1 recent sale on eBay UK at £55.00."))
        db.add(_deal("real-1", "Proven Lego Set", [(54.0, "https://www.ebay.co.uk/itm/1"), (56.0, "https://www.ebay.co.uk/itm/2")]))
        db.commit()

    feed = client.get("/").text
    ai_card = feed[feed.index('id="deal-ai-1"'):]
    ai_card = ai_card[: ai_card.index("</article>")]
    assert "⚠ AI estimate" in ai_card and "~£55.00" in ai_card
    real_card = feed[feed.index('id="deal-real-1"'):]
    real_card = real_card[: real_card.index("</article>")]
    assert "✓ Real sales" in real_card and "AI estimate" not in real_card

    report = client.get("/reports/ai-1").text
    assert "How the sold price was worked out" in report
    assert "Gemini searched Google for “ninja af400”" in report
    assert "Profit and ROI on this page use this estimate" in report

    # older deals without a stored explanation still get one, derived from their comps
    legacy = client.get("/reports/real-1").text
    assert "✓ Real sales" in legacy and "Re-run research to recalculate" in legacy


def test_price_basis_for_legacy_ai_deal():
    deal = SimpleNamespace(price_basis="", price_basis_note="", bundle_items=[], comps=[SimpleNamespace(url="", price_gbp=40.0, marketplace="Vinted UK")])
    pb = price_basis(deal)
    assert pb["basis"] == AI_ESTIMATE and pb["label"] == "AI estimate" and "Vinted UK" in pb["note"]
