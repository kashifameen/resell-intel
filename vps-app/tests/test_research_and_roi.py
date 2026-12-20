"""Tests for UK ROI math, two-tier Gemini research, eBay UK parser, and push notifications."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import AppSettings, Deal
from app.schemas import NormalizedLead
from app.services.ebay_uk import parse_ebay_uk_sold_html
from app.services.notifier import send_deal_notifications
from app.services.research import (
    MarketResearchEngine,
    calculate_uk_roi,
    extract_json_object,
)


def test_calculate_uk_roi_qualifying_and_boundary():
    # Buy £60, Avg Sold £100 -> Fee 13% = £13, Ship £4.50 -> Net = £22.50, ROI = 37.5%
    roi = calculate_uk_roi(
        buy_price_gbp=60.0,
        avg_sold_price_gbp=100.0,
        fee_pct=13.0,
        shipping_gbp=4.50,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
    )
    assert roi.fee_amount_gbp == 13.0
    assert roi.net_profit_gbp == 22.5
    assert roi.net_roi_pct == 37.5
    assert roi.qualified is True

    # High ROI % (50%) but Net Profit < £15 -> Must NOT qualify
    small_profit = calculate_uk_roi(
        buy_price_gbp=20.0,
        avg_sold_price_gbp=40.0,
        fee_pct=13.0,
        shipping_gbp=4.50,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
    )
    assert small_profit.net_profit_gbp == 10.3
    assert small_profit.net_roi_pct == 51.5
    assert small_profit.qualified is False


def test_extract_json_object_handles_fenced_and_prose_wrapped_text():
    raw = 'Here are the verified UK sold prices:\n```json\n{"avg_sold_price_gbp": 145.5, "comps": []}\n```\nHope this helps.'
    parsed = extract_json_object(raw)
    assert parsed["avg_sold_price_gbp"] == 145.5


def test_parse_ebay_uk_sold_html_and_bot_check_fallback():
    sample_html = """
    <ul>
      <li class="s-item">
        <div class="s-item__title">Pokemon Prismatic Evolutions ETB Sealed UK</div>
        <div class="s-item__price">£115.00</div>
        <span class="s-item__caption--signal">Sold 12 Dec 2026</span>
        <span class="SECONDARY_INFO">Brand New</span>
        <a class="s-item__link" href="https://www.ebay.co.uk/itm/123456?hash=item123">Link</a>
      </li>
    </ul>
    """
    comps = parse_ebay_uk_sold_html(sample_html)
    assert len(comps) == 1
    assert comps[0].price_gbp == 115.0
    assert comps[0].marketplace == "eBay UK"
    assert comps[0].url == "https://www.ebay.co.uk/itm/123456"

    challenge_html = "<html><body><h1>Pardon Our Interruption</h1><p>Checking your browser...</p></body></html>"
    assert parse_ebay_uk_sold_html(challenge_html) == []


def test_classify_deal_category_and_instant_alert_rules():
    from app.services.normalizer import classify_deal_category
    from app.services.worker import should_notify_deal

    assert classify_deal_category("🃏┇tcg-singles", "Lugia V PSA 10", "https://vinted.co.uk/items/1") == ("trading_cards", "vinted")
    assert classify_deal_category("🧥┇outerwear", "Ralph Lauren Fleece", "https://vinted.co.uk/items/2") == ("clothes", "vinted")
    assert classify_deal_category("📦┇lego-sealed", "LEGO 75367", "https://argos.co.uk/product/75367") == ("lego_toys", "retail")

    # Deal that did NOT meet High ROI gate, but user subscribed to Trading Cards instant alerts
    card_deal = Deal(
        id="tcg1",
        category="trading_cards",
        source_platform="vinted",
        title="Charizard ex SIR",
        retailer="Vinted UK",
        buy_price_gbp=40.0,
        avg_sold_price_gbp=45.0,
        fee_amount_gbp=5.85,
        shipping_gbp=4.5,
        net_profit_gbp=-5.35,
        net_roi_pct=-13.4,
        qualified=False,
    )
    prefs_tcg = AppSettings(id=1, notify_high_roi=True, notify_categories="trading_cards")
    # Disqualified deals never alert, even in a subscribed category
    assert should_notify_deal(card_deal, prefs_tcg) == (False, "")

    card_deal.qualified = True
    should_send, reason = should_notify_deal(card_deal, prefs_tcg)
    assert should_send is True
    assert "Trading Cards" in reason

    prefs_only_roi = AppSettings(id=1, notify_high_roi=True, notify_categories="")
    assert should_notify_deal(card_deal, prefs_only_roi) == (False, "")

    gem_dq = Deal(id="g1", category="trading_cards", title="x", retailer="r", buy_price_gbp=40.0,
                  avg_sold_price_gbp=120.0, net_profit_gbp=60.0, net_roi_pct=150.0, qualified=False, is_gem=True)
    assert should_notify_deal(gem_dq, prefs_tcg) == (False, "")


@pytest.mark.asyncio
async def test_listing_url_verification_rejects_hallucinated_and_dead_links():
    from app.services.ebay_uk import is_suspicious_listing_url, verify_listing_url

    assert is_suspicious_listing_url("https://www.ebay.co.uk/itm/316000000000") is True
    assert is_suspicious_listing_url("https://www.ebay.co.uk/itm/1234567890ab") is True
    assert is_suspicious_listing_url("https://www.ebay.co.uk/itm/example-pokemon-card") is True
    assert is_suspicious_listing_url("https://www.ebay.co.uk/itm/") is True
    assert is_suspicious_listing_url(
        "https://www.ebay.co.uk/itm/11193166053",
        buy_url="https://vinted.co.uk/items/11193166053-pokemon",
    ) is True
    assert is_suspicious_listing_url("https://www.ebay.co.uk/itm/406924660623") is False

    def handler(request: httpx.Request) -> httpx.Response:
        if "406924660623" in str(request.url):
            return httpx.Response(200, text="<html><body><h1>LEGO Minecraft Frog House</h1></body></html>")
        if "999888777666" in str(request.url):
            return httpx.Response(200, text="<html><body>We looked everywhere. Looks like this page is missing.</body></html>")
        return httpx.Response(404, text="Not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        assert await verify_listing_url("https://www.ebay.co.uk/itm/406924660623?trk=1", http_client=mock_http) == "https://www.ebay.co.uk/itm/406924660623"
        assert await verify_listing_url("https://www.ebay.co.uk/itm/999888777666", http_client=mock_http) == ""
        assert await verify_listing_url("https://www.ebay.co.uk/itm/325812934102", http_client=mock_http) == ""


@pytest.mark.asyncio
async def test_two_tier_gemini_pipeline_calls_report_model_only_when_qualified(test_settings, monkeypatch):
    calls: list[dict] = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "config": config})
            if len(calls) == 1:
                # Tier 1 extraction
                return SimpleNamespace(
                    text=json.dumps(
                        {
                            "is_product_lead": True,
                            "title": "Nintendo Switch OLED Zelda Edition",
                            "brand": "Nintendo",
                            "sku": "HEG-S-KDAAA",
                            "buy_price_gbp": 219.99,
                            "retailer": "Argos",
                            "buy_url": "https://www.argos.co.uk/product/112233",
                            "stock_urgency": "Low Stock / Act Fast",
                            "search_query": "Nintendo Switch OLED Zelda Edition UK",
                        }
                    )
                )
            if len(calls) == 2:
                # Tier 1 grounded sold-price research
                return SimpleNamespace(
                    text=json.dumps(
                        {
                            "avg_sold_price_gbp": 340.0,
                            "comps": [
                                {
                                    "marketplace": "eBay UK",
                                    "sold_date": "2026-12-11",
                                    "condition": "New Sealed",
                                    "price_gbp": 345.0,
                                    "title": "Switch OLED Zelda Sealed",
                                    "url": "https://www.ebay.co.uk/itm/999",
                                }
                            ],
                            "value_driver": "Discontinued limited edition console.",
                            "sell_through_velocity": "High — 10+ sold this week",
                            "risk_liquidity_notes": "Argos 30-day return window.",
                            "retail_availability": "OOS at Currys and John Lewis.",
                        }
                    )
                )
            if len(calls) == 4:
                return SimpleNamespace(text=json.dumps({"active_count": 12, "sold_90d_count": 90}))
            # Tier 2 report model (gemini-3.8-flash)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "avg_sold_price_gbp": 342.0,
                        "comps": [],
                        "value_driver": "Discontinued collector's edition with strong Q4 gifting demand.",
                        "sell_through_velocity": "Very High — ~2 units/day on eBay UK",
                        "risk_liquidity_notes": "30-day Argos returns; keep seal intact.",
                        "retail_availability": "Sold out across major UK retailers.",
                    }
                )
            )

    fake_client = SimpleNamespace(models=FakeModels())

    async def _no_ebay(query: str, **kw):
        return []

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _no_ebay)

    # The paid extras are off by default (cost); this test covers them when switched on
    paid = test_settings.model_copy(update={"report_tier2_enabled": True, "saturation_ai_fallback": True})
    engine = MarketResearchEngine(paid, genai_client=fake_client)
    lead = NormalizedLead(
        guild_name="UK Cooks",
        channel_name="console-alerts",
        channel_id="10",
        timestamp="2026-12-12T12:00:00Z",
        unified_text="Nintendo Switch OLED Zelda £219.99 https://www.argos.co.uk/product/112233",
        urls=["https://argos.co.uk/product/112233"],
        canonical_url="https://argos.co.uk/product/112233",
        dedup_hash="abc123",
        item_fingerprint="url:https://argos.co.uk/product/112233",
    )
    runtime = AppSettings(
        id=1,
        min_roi_pct=25.0,
        min_net_profit_gbp=15.0,
        platform_fee_pct=13.0,
        default_shipping_gbp=4.50,
        ignored_channels="",
    )

    result = await engine.analyze_lead(lead, runtime)
    assert result is not None
    extracted, research, roi = result

    # 4th call: gemini-3.8-flash Search-Grounded saturation fallback (eBay counts blocked in tests)
    assert len(calls) == 4
    assert calls[0]["model"] == "gemini-3.5-flash-lite"
    assert calls[1]["model"] == "gemini-3.8-flash"  # grounded UK comps on the research model
    assert calls[2]["model"] == "gemini-3.8-flash"
    assert calls[3]["model"] == "gemini-3.8-flash"
    # Verify no response_mime_type was combined with google_search tool
    assert getattr(calls[1]["config"], "response_mime_type", None) is None
    assert getattr(calls[2]["config"], "response_mime_type", None) is None
    assert roi.qualified is True
    assert roi.net_profit_gbp > 70.0
    assert "collector's edition" in research.value_driver
    assert result.saturation.label == "Low Competition"
    assert result.saturation.source == "ai_search"
    assert result.payout.best is not None
    assert result.payout.best.platform == "Vinted UK"


@pytest.mark.asyncio
async def test_send_deal_notifications_ntfy_and_telegram(test_settings):
    sent_requests: list[tuple[str, dict, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_requests.append((str(request.url), dict(request.headers), request.content.decode("utf-8", errors="ignore")))
        return httpx.Response(200, json={"id": "msg1", "ok": True})

    deal = Deal(
        id="abc12345",
        title="Sony WH-1000XM5 Midnight Blue",
        brand="Sony",
        sku="WH1000XM5L",
        retailer="Currys",
        buy_url="https://www.currys.co.uk/products/123",
        buy_price_gbp=179.0,
        avg_sold_price_gbp=255.0,
        fee_pct_used=13.0,
        fee_amount_gbp=33.15,
        shipping_gbp=4.50,
        net_profit_gbp=38.35,
        net_roi_pct=21.4,
        qualified=True,
    )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as mock_http:
        results = await send_deal_notifications(deal, test_settings, http_client=mock_http)

    assert results == {"ntfy": True, "telegram": True}
    ntfy_req = next(r for r in sent_requests if "http://ntfy/resell-deals-test123" in r[0])
    assert ntfy_req[1].get("click") == "https://deals.kashjelly.vip/reports/abc12345"
    actions = ntfy_req[1].get("actions", "")
    assert "view, Buy, " in actions and "view, eBay sold, " in actions and "view, Price history, " in actions
    assert any("api.telegram.org" in url for url, _, _ in sent_requests)


def test_parse_ebay_uk_sold_html_new_card_markup_keeps_only_real_listings():
    html = """
    <ul class="srp-results">
      <li class="s-card" data-listingid="123456789012">
        <div class="s-card__title"><span>New listing</span>LEGO Icons Orchid 10311</div>
        <div class="s-card__subtitle">Brand new</div>
        <span class="s-card__price">£34.99</span>
        <div class="s-card__caption">Sold  9 Dec 2026</div>
        <a class="su-link" href="https://www.ebay.co.uk/itm/123456789012?_skw=lego&hash=x">x</a>
      </li>
      <li class="s-card" data-listingid="">
        <div class="s-card__title">Shop on eBay</div><span class="s-card__price">£20.00</span>
      </li>
      <li class="s-card">
        <div class="s-card__title">No link card</div><span class="s-card__price">£11.00</span>
      </li>
    </ul>
    """
    comps = parse_ebay_uk_sold_html(html)
    assert len(comps) == 1
    c = comps[0]
    assert c.url == "https://www.ebay.co.uk/itm/123456789012"
    assert c.price_gbp == 34.99 and c.sold_date == "9 Dec 2026" and c.title == "LEGO Icons Orchid 10311"
