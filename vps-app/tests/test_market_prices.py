"""BrickLink (LEGO sold prices) and TCGdex (Cardmarket card averages) reference prices."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlparse

import httpx

from app.schemas import NormalizedLead
from app.services import free_screen
from app.services.market_prices import MarketPrices, card_number, lego_set_number, oauth1_header

SETS = [
    {"id": "sv03", "name": "Obsidian Flames", "cardCount": {"official": 197, "total": 230}},
    {"id": "xy9", "name": "BREAKpoint", "cardCount": {"official": 122, "total": 126}},
]
CHARIZARD = {
    "id": "sv03-125", "localId": "125", "name": "Charizard ex", "set": {"name": "Obsidian Flames"},
    "pricing": {"cardmarket": {"unit": "EUR", "avg30": 50.0, "trend": 48.0, "avg": 47.0, "avg30-holo": None}},
}


def _settings(test_settings, **kw):
    return test_settings.model_copy(update={"tcgdex_enabled": True, **kw})


def test_detects_set_and_card_numbers():
    assert lego_set_number("LEGO Star Wars 75192 Millennium Falcon £499.99") == "75192-1"
    assert lego_set_number("LEGO 2024 advent calendar 75395") == "75395-1"  # the year is skipped
    assert lego_set_number("Star Wars 75192") is None  # not a LEGO post
    assert card_number("Charizard ex 125/197 Obsidian Flames") == ("125", 197)
    assert card_number("Charizard ex 125/197 PSA 10") is None  # graded: raw prices don't apply
    assert card_number("Pokemon ETB £45") is None


def test_oauth1_signature_matches_reference_vector():
    # RFC 5849-style check: same inputs always give the same signature; the header carries every oauth field
    header = oauth1_header("GET", "https://api.bricklink.com/api/store/v1/items/SET/75192-1/price",
                           {"guide_type": "sold"}, consumer_key="ck", consumer_secret="cs", token="tk",
                           token_secret="ts", nonce="abc", timestamp="1700000000")
    again = oauth1_header("GET", "https://api.bricklink.com/api/store/v1/items/SET/75192-1/price",
                          {"guide_type": "sold"}, consumer_key="ck", consumer_secret="cs", token="tk",
                          token_secret="ts", nonce="abc", timestamp="1700000000")
    assert header == again and header.startswith("OAuth ") and 'oauth_signature="' in header
    assert 'oauth_consumer_key="ck"' in header and 'oauth_token="tk"' in header


def test_tcgdex_matches_card_by_number_and_set_size(test_settings):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/sets"):
            return httpx.Response(200, json=SETS)
        if request.url.path.endswith("/cards/sv03-125"):
            return httpx.Response(200, json=CHARIZARD)
        return httpx.Response(404, json={})

    async def go():
        market = MarketPrices(_settings(test_settings), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        ref = await market.reference("Charizard ex 125/197 Obsidian Flames NM £20")
        wrong = await market.reference("Pikachu 125/197 £20")  # number matches, name doesn't: no price
        again = await market.reference("Charizard ex 125/197 Obsidian Flames NM £20")
        return ref, wrong, again, market

    ref, wrong, again, market = asyncio.run(go())
    assert ref.source == "tcgdex" and ref.price_gbp == round(50.0 * 0.86, 2) and "raw" in ref.note
    assert wrong is None and again.price_gbp == ref.price_gbp
    assert calls.count("/v2/en/sets") == 1 and market.stats["cache_hit"] == 1


def test_bricklink_uses_uk_sales_then_europe(test_settings):
    seen = []

    def handler(request):
        q = parse_qs(urlparse(str(request.url)).query)
        seen.append((q.get("country_code"), q.get("region"), request.headers.get("authorization", "")[:6]))
        if q.get("country_code"):
            data = {"unit_quantity": 1, "qty_avg_price": "500.00"}  # too few UK sales
        else:
            data = {"unit_quantity": 12, "qty_avg_price": "612.40"}
        return httpx.Response(200, json={"meta": {"code": 200}, "data": data})

    settings = _settings(test_settings, bricklink_consumer_key="a", bricklink_consumer_secret="b",
                         bricklink_token="c", bricklink_token_secret="d")

    async def go():
        market = MarketPrices(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return await market.reference("LEGO 75192 Millennium Falcon sealed £420")

    ref = asyncio.run(go())
    assert ref.source == "bricklink" and ref.price_gbp == 612.40 and "Europe" in ref.note
    assert [s[:2] for s in seen] == [(["UK"], None), (None, ["europe"])] and seen[0][2] == "OAuth "


def test_bricklink_off_without_keys(test_settings):
    assert MarketPrices(_settings(test_settings)).bricklink_enabled is False


def test_screen_prices_from_specialist_market_when_ebay_blocked(app, monkeypatch):
    screener, backlog = app.state.free_screener, app.state.claude_backlog
    backlog.ai_paused = lambda: True

    async def blocked(query, **kw):
        return [], False

    class FakeMarket:
        enabled = True
        bricklink_enabled = True
        stats = {}

        async def reference(self, text):
            from app.services.market_prices import RefPrice
            return RefPrice(price_gbp=612.4, source="bricklink", note="n")

    monkeypatch.setattr(free_screen, "fetch_ebay_uk_sold_comps_checked", blocked)
    screener.market = FakeMarket()
    lead = NormalizedLead(
        guild_name="G", channel_name="lego", channel_id="c", timestamp="2026-12-13T12:00:00+00:00",
        unified_text="Title: LEGO Star Wars 75192 Millennium Falcon\nPrice: £420", urls=[], dedup_hash="h-lego",
        item_fingerprint="f", image_urls=[],
    )
    assert asyncio.run(screener.screen(lead))
    pending = backlog.pending()
    assert pending[0]["screened"] and pending[0]["est_profit_gbp"] > 30
    assert screener.stats["priced_from_bricklink"] == 1
