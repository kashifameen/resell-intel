"""Forwarder -> /api/ingest schema contract, retries/backoff, whole-word exclusions, and the end-to-end loop."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.models import Deal
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.normalizer import is_excluded_category, is_ignored_channel, normalize_ingest_payload
from tests.test_forwarder import _load_forwarder_module


def _discord_message():
    embed = SimpleNamespace(
        title="LEGO Icons Orchid 10311",
        description="Price drop live now",
        url="https://www.argos.co.uk/product/9186911?utm_source=monitor",
        author=SimpleNamespace(name="Argos Monitor", url="https://argos.co.uk"),
        footer=SimpleNamespace(text="UK Monitors"),
        image=SimpleNamespace(url="https://img.example.com/orchid.png"),
        thumbnail=SimpleNamespace(url="https://img.example.com/thumb.png"),
        fields=[SimpleNamespace(name="Price", value="£27.99", inline=True), SimpleNamespace(name="RRP", value="£44.99", inline=True)],
    )
    return SimpleNamespace(
        id=1234567890123,
        guild=SimpleNamespace(id=999, name="UK Cooks"),
        channel=SimpleNamespace(id=4321, name="🧱┇lego-deals"),
        content="Orchid back down!",
        embeds=[embed],
        attachments=[SimpleNamespace(url="https://cdn.discordapp.com/attachments/1/2/shot.png")],
        created_at=datetime(2026, 12, 12, 9, 30, tzinfo=timezone.utc),
    )


def test_forwarder_payload_matches_ingest_schema_exactly():
    mod = _load_forwarder_module()
    payload = mod.build_payload(_discord_message())

    # No keys the server doesn't know about (would be silently dropped) ...
    assert set(payload) <= set(IngestPayload.model_fields)
    for embed in payload["embeds"]:
        assert set(embed) <= set(EmbedPayload.model_fields)
        for field in embed["fields"]:
            assert set(field) <= set(EmbedFieldPayload.model_fields)
    # ... and every server field is populated by the forwarder (drift in the other direction)
    assert set(IngestPayload.model_fields) <= set(payload)
    assert set(EmbedPayload.model_fields) <= set(payload["embeds"][0])

    parsed = IngestPayload.model_validate(payload)
    assert parsed.message_id == "1234567890123"
    assert parsed.attachments == ["https://cdn.discordapp.com/attachments/1/2/shot.png"]
    assert parsed.timestamp == "2026-12-12T09:30:00+00:00"

    lead, reason = normalize_ingest_payload(parsed)
    assert reason is None
    assert lead.canonical_url == "https://argos.co.uk/product/9186911"
    assert "Price: £27.99" in lead.unified_text
    assert "Author: Argos Monitor" in lead.unified_text


@pytest.mark.asyncio
async def test_forwarder_retries_with_backoff_on_503_and_429_but_not_401(monkeypatch):
    mod = _load_forwarder_module()
    sleeps: list[float] = []

    async def _fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(mod.asyncio, "sleep", _fake_sleep)
    statuses = iter([503, 429, 202])
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        code = next(statuses)
        headers = {"Retry-After": "7"} if code == 429 else {}
        return httpx.Response(code, headers=headers, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=1, watch_channel_ids=set(), vps_ingest_url="https://x/api/ingest",
            ingest_secret="k", http_client=http, max_retries=5,
        )
        assert await fwd.forward_payload({"channel_name": "a", "embeds": []}) is True
    assert calls["n"] == 3
    assert 0.8 <= sleeps[0] <= 1.2  # 1s base with jitter
    assert sleeps[1] == 7.0  # honours Retry-After on 429

    calls["n"] = 0
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (calls.__setitem__("n", calls["n"] + 1), httpx.Response(401))[1])) as http:
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=1, watch_channel_ids=set(), vps_ingest_url="https://x/api/ingest",
            ingest_secret="bad", http_client=http,
        )
        assert await fwd.forward_payload({"channel_name": "a", "embeds": []}) is False
    assert calls["n"] == 1

    assert mod.backoff_delay(10, base=1.0, cap=30.0) <= 36.0


def test_whole_word_channel_and_text_exclusions():
    ignored = {"general", "shows", "football-boots", "tickets", "sneakers"}
    assert is_ignored_channel("general", ignored)
    assert is_ignored_channel("#general-chat", ignored)
    assert is_ignored_channel("🎫┇tickets", ignored)
    assert is_ignored_channel("tv-shows", ignored)
    assert is_ignored_channel("👟│football-boots", ignored)
    assert not is_ignored_channel("boots-deals", ignored)
    assert not is_ignored_channel("showstoppers", ignored)
    assert not is_ignored_channel("generally-good-deals", ignored)
    assert not is_ignored_channel("", ignored)

    assert not is_excluded_category("Boots No7 Protect & Perfect Gift Set £25 boots.com", ["https://boots.com/no7-gift"])
    assert not is_excluded_category("Car boot sale LEGO bundle £40", [])
    assert not is_excluded_category("Bootstrap Paradox Blu-ray £3", [])
    assert is_excluded_category("Nike Mercurial football boots UK 9 £45", [])
    assert is_excluded_category("UGG boots clearance £60", [])
    assert is_excluded_category("Hoka Clifton 9 £80", [])
    assert is_excluded_category("Yeezy slide restock", [])
    # a StockX quick link beside a real shop link is a price lookup, not a sneaker post
    panini = "Panini Disney Lorcana Sticker Box £49.99"
    assert not is_excluded_category(panini, ["https://www.paninistore.com/uk/box", "https://stockx.com/search?s=panini"])
    assert is_excluded_category("Jordan drop", ["https://stockx.com/air-jordan-1"])
    for sneaker in ("Adidas Samba OG £90", "Travis Scott collab UK 9 £150", "Gel-Kayano 14 trainers £120"):
        assert is_excluded_category(sneaker, ["https://www.endclothing.com/p", "https://stockx.com/search?s=x"])
    assert is_excluded_category("Jordan drop", ["https://stockx.com/air-jordan-1", "https://www.ebay.co.uk/sch/x"])


def test_ingest_keeps_boots_retailer_channel_and_drops_footwear(client, test_settings):
    headers = {"X-API-Key": test_settings.ingest_secret}
    queued = []
    client.app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True

    r_boots = client.post(
        "/api/ingest",
        json={"guild_name": "UK Cooks", "channel_name": "boots-deals", "channel_id": "7",
              "content": "Boots Electric Toothbrush £29.99 https://www.boots.com/oral-b-io2", "embeds": []},
        headers=headers,
    )
    assert r_boots.json()["status"] == "queued"

    r_foot = client.post(
        "/api/ingest",
        json={"guild_name": "UK Cooks", "channel_name": "uk-deals", "channel_id": "8",
              "content": "Adidas Predator football boots £39 https://www.jdsports.co.uk/p/123", "embeds": []},
        headers=headers,
    )
    assert r_foot.json()["reason"] == "excluded_category"

    r_sneaker_channel = client.post(
        "/api/ingest",
        json={"guild_name": "UK Cooks", "channel_name": "👟┇sneakers-uk", "channel_id": "9",
              "content": "Anything £50 https://www.argos.co.uk/product/1", "embeds": []},
        headers=headers,
    )
    assert r_sneaker_channel.json()["reason"] == "ignored_channel"
    assert len(queued) == 1


def test_worker_queue_drops_oldest_when_full(client):
    pool = client.app.state.worker_pool
    from app.schemas import NormalizedLead
    import asyncio

    small = asyncio.LifoQueue(maxsize=2)
    pool.queue = small

    def lead(n):
        return NormalizedLead(guild_name="g", channel_name=f"c{n}", channel_id="1", timestamp="", unified_text="x",
                              dedup_hash=str(n), item_fingerprint=str(n))

    assert pool.enqueue_nowait(lead(1)) and pool.enqueue_nowait(lead(2)) and pool.enqueue_nowait(lead(3))
    remaining = [small.get_nowait().channel_name for _ in range(small.qsize())]
    assert remaining == ["c3", "c2"]  # newest first (LIFO); oldest c1 dropped


@pytest.mark.asyncio
async def test_end_to_end_forwarder_to_ingest_to_worker_to_dashboard(test_settings, monkeypatch):
    """Discord message -> forwarder JSON -> POST /api/ingest (X-API-Key) -> queue -> worker -> SQLite -> dashboard."""
    import json as _json

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.research import MarketResearchEngine
    from tests.conftest import login

    responses = [
        {"is_product_lead": True, "title": "LEGO Icons Orchid 10311", "brand": "LEGO", "sku": "10311", "buy_price_gbp": 27.99,
         "retailer": "Argos", "buy_url": "https://www.argos.co.uk/product/9186911", "stock_urgency": "Price Drop",
         "search_query": "LEGO 10311 Orchid", "category": "lego_toys"},
        {"avg_sold_price_gbp": 41.0, "comps": [  # LEGO needs sales that carry the set number
             {"marketplace": "eBay UK", "price_gbp": 41.0, "title": "LEGO 10311 Orchid new", "url": ""},
             {"marketplace": "eBay UK", "price_gbp": 41.0, "title": "Lego Icons Orchid 10311 sealed", "url": ""}], "value_driver": "Popular gift set", "sell_through_velocity": "High",
         "risk_liquidity_notes": "Box damage risk", "retail_availability": "Argos only"},
    ]

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(text=_json.dumps(responses.pop(0) if responses else {"active_count": 5, "sold_90d_count": 60}))

    async def _no_comps(query, **kw):
        return []

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_sold_comps", _no_comps)
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=FakeModels()))
    app = create_app(custom_settings=test_settings, custom_research_engine=engine)
    pool = app.state.worker_pool
    captured = []
    pool.enqueue_nowait = lambda lead: captured.append(lead) or True

    mod = _load_forwarder_module()
    payload = mod.build_payload(_discord_message())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://deals.kashjelly.vip") as http:
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.kashjelly.vip/api/ingest",
            ingest_secret=test_settings.ingest_secret, http_client=http,
        )
        assert await fwd.forward_payload(payload) is True
    assert len(captured) == 1

    deal = await pool.process_lead(captured[0])
    assert deal is not None
    assert deal.category == "lego_toys"
    assert deal.best_exit_platform == "Vinted UK"
    assert deal.payout_matrix_json.count("platform") == 4

    with app.state.session_factory() as db:
        stored = db.get(Deal, deal.id)
        assert stored.title == "LEGO Icons Orchid 10311"
        assert stored.channel_name == "🧱┇lego-deals"

    web = login(TestClient(app))
    html = web.get("/?hide_dq=0").text
    assert "LEGO Icons Orchid 10311" in html
    assert "Best Exit" in html


def test_strict_contract_rejects_unknown_keys(client, test_settings):
    import pytest
    from pydantic import ValidationError

    mod = _load_forwarder_module()
    payload = mod.build_payload(_discord_message())
    IngestPayload.model_validate(payload)  # the real forwarder payload passes under extra="forbid"
    assert set(payload) == set(IngestPayload.model_fields)  # exact match both ways (incl. category_name)

    with pytest.raises(ValidationError):
        IngestPayload.model_validate({**payload, "unexpected": 1})
    with pytest.raises(ValidationError):
        IngestPayload.model_validate({**payload, "embeds": [{**payload["embeds"][0], "colour": 3}]})
    r = client.post("/api/ingest", json={**payload, "unexpected": 1}, headers={"X-API-Key": test_settings.ingest_secret})
    assert r.status_code == 422


def test_channel_rule_from_spec():
    ignored = {"boots", "shows", "general"}
    assert is_ignored_channel("👟┇sneakers-boots", ignored)
    assert not is_ignored_channel("boots-deals", ignored)  # Boots UK retailer deals
    assert not is_ignored_channel("tv-shows-merch", ignored)
    assert is_ignored_channel("tv_shows", ignored)
    assert is_ignored_channel("General | Chat", ignored)
    assert is_ignored_channel("general·uk", ignored)
    assert not is_ignored_channel("general-deals", ignored)


@pytest.mark.parametrize("text,excluded", [
    ("Boots No7 Protect & Perfect serum £25", False),
    ("Hiking boots size 9 £30", True),
    ("Hoka Clifton 9 £60", True),
    ("Hokanson print £20", False),
    ("Saucony Endorphin £70", True),
    ("Sauconyish £5", False),
])
def test_footwear_text_rules(text, excluded):
    assert is_excluded_category(text, []) is excluded


@pytest.mark.parametrize("text,category", [
    ("Harvest moon game £20", "retail_tech"),
    ("Coffee coaster set £8", "retail_tech"),
    ("North Face puffer vest £40", "clothes"),
    ("Barbour wax coat £60", "clothes"),
])
def test_category_word_boundaries(text, category):
    from app.services.normalizer import classify_deal_category

    got, _ = classify_deal_category("finds", text)
    assert (got == "clothes") is (category == "clothes")


def test_concurrent_identical_posts_queue_once(app, test_settings):
    import asyncio
    import httpx

    queued = []
    app.state.worker_pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    body = {"channel_id": "4", "channel_name": "lego-deals", "content": "LEGO 10311 Orchid £24.99 https://www.argos.co.uk/product/1"}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
            h = {"X-API-Key": test_settings.ingest_secret}
            return await asyncio.gather(*(http.post("/api/ingest", json=body, headers=h) for _ in range(5)))

    results = [r.json() for r in asyncio.run(go())]
    assert sum(r.get("status") == "queued" for r in results) == 1
    assert sum(r.get("reason") == "duplicate_24h" for r in results) == 4
    assert len(queued) == 1
