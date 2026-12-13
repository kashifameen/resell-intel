"""eBay sold results must be the same item as the listing photo (a puffer isn't a trench coat)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app.models import AppSettings, Deal
from app.schemas import ExtractedLead, NormalizedLead, SoldCompItem
from app.services.ebay_uk import parse_ebay_uk_sold_html
from app.services.links import ebay_sold_url
from app.services.listing_images import ListingImage
from app.services.research import MarketResearchEngine

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2048
RUNTIME = AppSettings(id=1, min_roi_pct=25.0, min_net_profit_gbp=15.0, platform_fee_pct=13.0, default_shipping_gbp=4.5, ignored_channels="")


def _comp(n, price, title):
    return SoldCompItem(price_gbp=price, title=title, url=f"https://www.ebay.co.uk/itm/{100000 + n}",
                        image_url=f"https://i.ebayimg.com/images/g/{n}/s-l500.jpg")


COMPS = [
    _comp(1, 120.0, "The North Face Nuptse 1996 puffer jacket black M"),
    _comp(2, 45.0, "Burberry style beige trench coat women"),
    _comp(3, 130.0, "North Face 1996 Retro Nuptse black down jacket"),
    _comp(4, 60.0, "Mens double breasted wool overcoat navy"),
]


def test_parser_keeps_sold_listing_thumbnail():
    html = """<ul><li class="s-card" data-listingid="123456789012"><div class="s-card__image"><img src="https://i.ebayimg.com/images/g/abc/s-l500.webp"></div>
    <div class="s-card__title">Nuptse 1996 black</div><span class="s-card__price">£120.00</span>
    <a href="https://www.ebay.co.uk/itm/123456789012">x</a></li></ul>"""
    assert parse_ebay_uk_sold_html(html)[0].image_url == "https://i.ebayimg.com/images/g/abc/s-l500.webp"


class _Models:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list = []

    def generate_content(self, *, model, contents, config):
        self.calls.append(contents)
        return SimpleNamespace(text=self.replies.pop(0) if self.replies else "{}")


def test_mismatched_styles_are_dropped_using_photos(test_settings, monkeypatch):
    async def thumbs(urls, **kw):
        return [ListingImage(url=urls[0], data=JPEG, mime_type="image/jpeg")]

    monkeypatch.setattr("app.services.research.fetch_listing_images", thumbs)
    models = _Models([json.dumps({"matches": [0, 2], "reason": "trench and overcoat are different styles"})])
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models))
    photo = [ListingImage(url="https://cdn.example.com/coat.jpg", data=JPEG, mime_type="image/jpeg")]
    extracted = ExtractedLead(title="The North Face Nuptse 1996 puffer black", brand="The North Face")

    kept, rejected = asyncio.run(engine.filter_comps_to_listing(extracted, COMPS, photo))
    assert [c.title for c in kept] == [COMPS[0].title, COMPS[2].title] and rejected == 2
    sent = models.calls[0]
    assert len(sent) == 1 + 4 + 1  # listing photo + 4 sold thumbnails + prompt
    assert "a puffer jacket is not a trench coat" in sent[-1] and "(photo attached)" in sent[-1]


def test_check_failure_keeps_comps(test_settings):
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=_Models(["not json at all"])))
    kept, rejected = asyncio.run(engine.filter_comps_to_listing(ExtractedLead(title="x"), COMPS, None))
    assert kept == COMPS and rejected == 0


def test_price_comes_only_from_matching_sales(test_settings, monkeypatch):
    replies = [
        json.dumps({"is_product_lead": True, "category": "clothes", "title": "TNF Nuptse 1996 puffer black", "brand": "The North Face",
                    "buy_price_gbp": 60, "search_query": "The North Face Nuptse 1996 puffer black -trench -overcoat -blazer"}),
        json.dumps({"matches": [0, 2]}),
        json.dumps({"avg_sold_price_gbp": 80.0, "comps": []}),  # AI average dragged down by the wrong coats
    ]
    models = _Models(replies)
    queries: list[str] = []

    async def scraped(query, **kw):
        queries.append(query)
        return [c.model_copy() for c in COMPS]

    async def photos(urls, **kw):
        return [ListingImage(url=urls[0] if urls else "", data=JPEG, mime_type="image/jpeg")]

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", scraped)
    monkeypatch.setattr("app.services.research.fetch_listing_images", photos)
    test_settings.gemini_report_model = test_settings.gemini_model
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models))
    lead = NormalizedLead(guild_name="g", channel_name="vinted-clothes", channel_id="1", timestamp="t",
                          unified_text="North Face coat £60 https://www.vinted.co.uk/items/9", urls=["https://www.vinted.co.uk/items/9"],
                          dedup_hash="d", item_fingerprint="f", image_urls=["https://cdn.example.com/coat.jpg"])
    analysis = asyncio.run(engine.analyze_lead(lead, RUNTIME))

    assert "SEARCH QUERY RULES" in models.calls[0][-1]
    assert queries == ["The North Face Nuptse 1996 puffer black -trench -overcoat -blazer"]
    assert {c.title for c in analysis.research.comps} == {COMPS[0].title, COMPS[2].title}
    assert analysis.research.avg_sold_price_gbp == 125.0  # median of the two matching puffers, not £80
    assert analysis.research.comps_rejected == 2
    assert "2 eBay results that didn't match the listing photo were left out" in analysis.research.price_basis_note


def test_report_links_use_the_stored_search():
    deal = Deal(title="North Face coat great condition", brand="The North Face", sku="N/A", avg_sold_price_gbp=125.0,
                search_query="The North Face Nuptse 1996 puffer black -trench")
    assert "_nkw=The+North+Face+Nuptse+1996+puffer+black+-trench" in ebay_sold_url(deal)
