"""Listing photos drive item identification; bundles are priced item by item and summed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.models import AppSettings, Deal
from app.schemas import EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services.listing_images import ListingImage, fetch_listing_images, is_safe_public_url
from app.services.normalizer import collect_image_urls
from app.services.research import MarketResearchEngine
from app.services.worker import build_deal_from_analysis

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2048


def test_collect_image_urls_prefers_embed_photos_and_skips_non_images():
    payload = IngestPayload(
        content="Pokemon bundle £60",
        embeds=[EmbedPayload(title="Bundle", image_url="https://cdn.example.com/main.jpg", thumbnail_url="https://cdn.example.com/thumb.png")],
        attachments=["https://cdn.discordapp.com/attachments/1/2/photo2.webp?ex=1", "https://cdn.discordapp.com/attachments/1/2/notes.txt",
                     "http://insecure.example.com/x.jpg"],
    )
    assert collect_image_urls(payload) == [
        "https://cdn.example.com/main.jpg",
        "https://cdn.example.com/thumb.png",
        "https://cdn.discordapp.com/attachments/1/2/photo2.webp?ex=1",
    ]


def test_image_urls_must_be_public_https():
    assert is_safe_public_url("https://media.vinted.net/a.jpg")
    for bad in ("http://cdn.example.com/a.jpg", "https://ntfy/a.jpg", "https://localhost/a.jpg",
                "https://10.0.0.5/a.jpg", "https://169.254.169.254/latest", "https://[::1]/a.jpg", "file:///etc/passwd"):
        assert not is_safe_public_url(bad), bad


def test_fetch_listing_images_downloads_only_real_images_under_the_cap():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok.jpg":
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        if request.url.path == "/page.html":
            return httpx.Response(200, text="<html>not an image</html>", headers={"content-type": "text/html"})
        if request.url.path == "/huge.jpg":
            return httpx.Response(200, content=JPEG * 2000, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_listing_images(
                ["https://img.example.com/ok.jpg", "https://img.example.com/page.html", "https://img.example.com/huge.jpg",
                 "https://img.example.com/missing.jpg", "https://192.168.1.2/ok.jpg"],
                max_images=4, max_mb=1.0, http_client=client,
            )

    images = asyncio.run(go())
    assert [i.url for i in images] == ["https://img.example.com/ok.jpg"]
    assert images[0].mime_type == "image/jpeg"


def test_fetch_listing_images_falls_back_to_marketplace_og_image():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.vinted.co.uk":
            return httpx.Response(200, text='<meta property="og:image" content="https://images1.vinted.net/t/photo.jpg">')
        if request.url.host == "images1.vinted.net":
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_listing_images([], buy_url="https://www.vinted.co.uk/items/123-bundle", http_client=client)

    assert [i.url for i in asyncio.run(go())] == ["https://images1.vinted.net/t/photo.jpg"]


RUNTIME = AppSettings(id=1, min_roi_pct=25.0, min_net_profit_gbp=15.0, platform_fee_pct=13.0, default_shipping_gbp=4.50, ignored_channels="")


def _lead() -> NormalizedLead:
    return NormalizedLead(
        guild_name="UK Cooks", channel_name="vinted-tcg", channel_id="7", timestamp="2026-12-13T10:00:00Z",
        unified_text="Pokemon bundle job lot £60 https://www.vinted.co.uk/items/555-pokemon-bundle",
        urls=["https://www.vinted.co.uk/items/555-pokemon-bundle"], canonical_url="https://www.vinted.co.uk/items/555-pokemon-bundle",
        dedup_hash="h1", item_fingerprint="url:x", image_urls=["https://cdn.example.com/bundle.jpg"],
    )


@pytest.fixture()
def bundle_engine(test_settings, monkeypatch):
    calls: list[dict] = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "contents": contents})
            if len(calls) == 1:
                return SimpleNamespace(text=json.dumps({
                    "is_product_lead": True, "category": "trading_cards", "title": "Pokemon TCG bundle: 2 ETBs + Charizard card",
                    "brand": "Pokemon", "sku": "N/A", "buy_price_gbp": 60, "retailer": "Vinted UK",
                    "buy_url": "https://www.vinted.co.uk/items/555-pokemon-bundle", "stock_urgency": "Live Listing",
                    "search_query": "pokemon bundle",
                    "items": [
                        {"name": "Scarlet & Violet 151 Elite Trainer Box", "brand": "Pokemon", "identifier": "N/A", "quantity": 2,
                         "condition": "New / Sealed", "search_query": "pokemon 151 elite trainer box sealed"},
                        {"name": "Charizard ex 199/165", "brand": "Pokemon", "identifier": "199/165", "quantity": 1,
                         "condition": "Near Mint", "search_query": "charizard ex 199/165"},
                    ],
                }))
            return SimpleNamespace(text=json.dumps({
                "items": [{"index": 0, "unit_sold_price_gbp": 999.0, "comps": []},
                          {"index": 1, "unit_sold_price_gbp": 85.0, "note": "AI estimate", "comps": [
                              {"marketplace": "Cardmarket", "sold_date": "10 Dec 2026", "condition": "NM", "price_gbp": 85.0, "title": "Charizard ex SIR", "url": ""}]}],
                "value_driver": "Sealed 151 product sells fast individually.",
                "sell_through_velocity": "High", "risk_liquidity_notes": "Check seals.", "retail_availability": "OOS",
            }))

    scraped = {
        "pokemon 151 elite trainer box sealed": [
            SoldCompItem(price_gbp=v, title=f"151 ETB sold {v}", url=f"https://www.ebay.co.uk/itm/{n}")
            for n, v in enumerate((70.0, 74.0, 80.0), start=100)
        ],
    }
    queries: list[str] = []

    async def fake_comps(query, **kwargs):
        queries.append(query)
        return list(scraped.get(query, []))

    async def fake_images(urls, **kwargs):
        return [ListingImage(url=urls[0], data=JPEG, mime_type="image/jpeg")]

    async def no_verify(url, **kwargs):
        return url

    async def no_saturation(*a, **k):
        raise AssertionError("bundles skip saturation counts")

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", fake_comps)
    monkeypatch.setattr("app.services.research.fetch_listing_images", fake_images)
    monkeypatch.setattr("app.services.research.verify_listing_url", no_verify)
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=FakeModels()))
    monkeypatch.setattr(engine, "research_saturation", no_saturation)
    return engine, calls, queries


def test_bundle_photo_is_split_and_each_item_priced(bundle_engine):
    engine, calls, queries = bundle_engine
    analysis = asyncio.run(engine.analyze_lead(_lead(), RUNTIME))
    assert analysis is not None

    # the listing photo went to the vision model alongside the prompt
    first = calls[0]["contents"]
    assert isinstance(first, list) and len(first) == 2 and isinstance(first[1], str)
    assert "PHOTOS ARE THE SOURCE OF TRUTH" in first[1]
    assert analysis.extracted.used_image and analysis.extracted.is_bundle

    # each item searched on its own
    assert queries == ["pokemon 151 elite trainer box sealed", "charizard ex 199/165"]
    etb, zard = analysis.research.bundle_items
    assert etb.price_source == "ebay_sold" and etb.est_price_gbp == 74.0  # median of real sales beats the AI's 999
    assert etb.subtotal_gbp == 148.0
    assert zard.price_source == "ai_estimate" and zard.est_price_gbp == 85.0

    # combined value = sum of items; postage counted per distinct parcel
    assert analysis.research.avg_sold_price_gbp == 233.0
    assert analysis.roi.avg_sold_price_gbp == 233.0
    assert analysis.roi.shipping_gbp == 2.4  # card bundle: 2 large letters at £1.20
    assert analysis.roi.buy_price_gbp == 60.0 and analysis.roi.qualified
    assert any(c.title.startswith("[Charizard ex 199/165]") for c in analysis.research.comps)


def test_bundle_is_stored_and_rendered(bundle_engine, client, app):
    engine, _, _ = bundle_engine
    analysis = asyncio.run(engine.analyze_lead(_lead(), RUNTIME))
    deal = build_deal_from_analysis(analysis, lead_meta={"guild_name": "UK Cooks", "channel_name": "vinted-tcg", "channel_id": "7", "raw_text": "x"})
    with app.state.session_factory() as db:
        db.add(deal)
        db.commit()
        deal_id = deal.id
        stored = db.get(Deal, deal_id)
        assert stored.identified_from_image and stored.image_url == "https://cdn.example.com/bundle.jpg"
        items = stored.bundle_items
        assert [i["name"] for i in items] == ["Scarlet & Violet 151 Elite Trainer Box", "Charizard ex 199/165"]
        assert items[0]["verified_sales"] == 3 and items[0]["subtotal_gbp"] == 148.0

    report = client.get(f"/reports/{deal_id}").text
    assert "Bundle breakdown" in report and "Charizard ex 199/165" in report and "eBay sold median" in report
    assert "Sold separately (total)" in report and "£233.00" in report
    feed = client.get("/").text
    assert "📦 Bundle · 3 items" in feed and "🖼 From photo" in feed


def test_single_item_without_photos_keeps_text_path(test_settings, monkeypatch):
    seen: list = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            seen.append(contents)
            return SimpleNamespace(text=json.dumps({"is_product_lead": True, "title": "LEGO 75367", "buy_price_gbp": 300,
                                                    "items": [{"name": "LEGO Star Wars 75367", "quantity": 1}]}))

    async def no_images(urls, **kwargs):
        return []

    monkeypatch.setattr("app.services.research.fetch_listing_images", no_images)
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=FakeModels()))
    lead = _lead().model_copy(update={"image_urls": []})
    extracted = asyncio.run(engine.extract_lead(lead, []))
    assert isinstance(seen[0], str)  # plain text prompt, no image parts
    assert not extracted.is_bundle and not extracted.used_image


def test_bundle_parcel_rate_by_category(test_settings):
    from app.schemas import ExtractedLead
    from app.services.research import bundle_parcel_rate

    assert bundle_parcel_rate(ExtractedLead(category="trading_cards"), RUNTIME, test_settings) == 1.20
    assert bundle_parcel_rate(ExtractedLead(category="lego_toys"), RUNTIME, test_settings) == 4.50
