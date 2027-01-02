"""Regression tests for the 4 mistakes from 1–2 Jan 2027 posts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import Settings
from app.models import Raffle
from app.schemas import IngestPayload, NormalizedLead
from app.services import ebay_uk
from app.services.fast_price import FastPrice, _ebay_avg_market_and_delivery
from app.services.normalizer import is_single_card, normalize_ingest_payload
from app.services.raffles import free_to_ask, invite_lead
from app.services.recent_products import RecentProducts
from app.services.same_item import search_words
from app.services.search_guard import OVER_CAP, SearchGuard


# ------------------------------------------------------------------ 1. #ebay-tcg-new-listings Avg Market Price + daily cap

@pytest.mark.asyncio
async def test_ebay_tcg_avg_market_price_skips_when_gap_under_15(monkeypatch, app):
    fp = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    called = []

    class StubComps:
        paid_plan = True
        def left_today(self): return 100
        async def sold_comps(self, q):
            called.append(q)
            return []

    monkeypatch.setattr(ebay_uk, "COMPSAPI", StubComps())

    text = (
        "Title: Pokémon Pitch Black ETB\n"
        "Price: £63.10\n"
        "Delivery Cost: £3.38\n"
        "Avg Market Price: £60.64\n"
        "URL: https://www.ebay.co.uk/itm/316123456789"
    )
    avg_mkt, delivery = _ebay_avg_market_and_delivery(text)
    assert avg_mkt == 60.64
    assert delivery == 3.38

    lead = NormalizedLead(
        dedup_hash="ebay-tcg-gap-1",
        channel_id="ch-ebay",
        channel_name="🔔｜ebay-tcg-new-listings",
        guild_name="Second server",
        timestamp="2027-01-02T08:00:00Z",
        item_fingerprint="pitch-black-etb",
        unified_text=text,
        urls=["https://www.ebay.co.uk/itm/316123456789"],
    )
    rt = SimpleNamespace(
        platform_fee_pct=0.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=30.0,
        default_cashback_pct=0.0, ebay_business_fee_pct=12.8, ebay_business_fixed_gbp=0.30,
        ebay_business_reg_pct=0.35, stockx_fee_pct=9.5, stockx_proc_pct=3.0, stockx_shipping_gbp=4.0,
    )
    res = await fp.price(lead, rt)
    assert res is None
    assert lead.not_priced == "ebay_market_gap_under_15"
    assert called == []  # zero paid searches spent


def test_ebay_tcg_new_listings_has_small_hourly_and_daily_cap(app, tmp_path, monkeypatch):
    t = [1_800_000_000.0]
    s = Settings(
        channel_search_caps="70-90-discount:2,restock-oos-monitor:0",
        version_file_path=str(tmp_path / "version.txt"),
    )

    class StubComps:
        paid_plan = True
        def left_today(self): return 120
        def day_total(self): return 138
        def has_spare(self, **kw): return True
        def on_pace(self): return 50

    monkeypatch.setattr(ebay_uk, "COMPSAPI", StubComps())
    guard = SearchGuard(s, app.state.session_factory, clock=lambda: t[0])

    # Hourly cap is 2/hour
    assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon Pitch Black ETB") == ""
    assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon Black Bolt ETB") == ""
    assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon White Flare ETB") == OVER_CAP

    # Even across 3 more hours, daily cap stops it at 6/day
    for _ in range(2):
        t[0] += 3700
        assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon Pitch Black ETB") == ""
        assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon Black Bolt ETB") == ""
    t[0] += 3700
    assert guard.spend("🔔｜ebay-tcg-new-listings", "Pokemon Perfect Order ETB") == OVER_CAP


# ------------------------------------------------------------------ 2. Graded shop name ignored on sealed box

def test_graded_shop_name_and_url_do_not_refuse_sealed_etb():
    payload = IngestPayload(
        guild_name="Main",
        channel_name="⚡┇pokemon-aio-scraper",
        channel_id="ch-poke",
        message_id="m-graded-gallery",
        embeds=[
            {
                "author_name": "The Graded Gallery",
                "title": "Flowing Fists Pokemon Center Elite Trainer Box (Exclusive)",
                "url": "https://thegradedgallery.co.uk/products/flowing-fists-pokemon-center-etb",
                "fields": [{"name": "Price", "value": "£56.99"}],
            }
        ],
    )
    lead, reason = normalize_ingest_payload(payload)
    assert reason is None
    assert lead is not None
    assert not is_single_card(lead.unified_text, lead.urls)

    # Real graded cards stay refused
    assert is_single_card("Title: Charizard ex SIR PSA 10 Graded Pokemon Card\nPrice: £120", [])
    assert is_single_card("Title: Pikachu Promo ACE 10 Slab\nPrice: £80", [])


# ------------------------------------------------------------------ 3. Staff bare-link ASIN invite enrichment

def test_staff_bare_amazon_link_inherits_recent_asin_and_marks_invite_only():
    recent = RecentProducts()
    monitor_post = IngestPayload(
        guild_name="Main",
        channel_name="⚡┇pokemon-aio-scraper",
        channel_id="ch-poke",
        message_id="m-prismatic-1",
        embeds=[
            {
                "title": "Prismatic Evolutions Premium Figure Collection",
                "url": "https://www.amazon.co.uk/dp/B0FH8BD6S6",
                "description": "Invite Only — ASIN B0FH8BD6S6",
                "fields": [{"name": "Price", "value": "£69.99"}],
            }
        ],
    )
    recent.remember_payload(monitor_post)

    staff_post = IngestPayload(
        guild_name="Main",
        channel_name="📢┇flip-news-releases",
        channel_id="ch-staff",
        message_id="m-staff-invite",
        content="Request invite if you haven't already https://www.amazon.co.uk/dp/B0FH8BD6S6",
    )
    enriched, did_enrich = recent.enrich_staff_payload(staff_post)
    assert did_enrich is True
    assert "Prismatic Evolutions Premium Figure Collection" in enriched.content
    assert "£69.99" in enriched.content

    lead = invite_lead(enriched)
    assert lead is not None
    assert lead.by_invitation is True

    # Even without a settled resale price, a staff invite-only post is still shown/alerted
    raffle = Raffle(
        id="r-staff-invite-1",
        title="Prismatic Evolutions Premium Figure Collection",
        retailer="Amazon UK",
        channel_name="📢┇flip-news-releases",
        entry_url="https://www.amazon.co.uk/dp/B0FH8BD6S6",
        retail_price_gbp=69.99,
        raw_text=lead.unified_text,
        est_profit_gbp=None,
        recommendation="maybe",
        status="open",
        source="discord",
    )
    assert free_to_ask(raffle) is True


# ------------------------------------------------------------------ 4. Search words preserved for Pokemon sets & % stripped

def test_search_words_keeps_full_pokemon_sets_and_strips_leading_discount_pct():
    assert search_words("Pokémon Pitch Black ETB") == "pitch black elite trainer box"
    assert search_words("Pokémon Perfect Order ETB") == "perfect order elite trainer box"
    assert search_words("Pokémon Black Bolt ETB") == "black bolt elite trainer box"
    assert search_words("Pokémon White Flare ETB") == "white flare elite trainer box"
    assert search_words("57% | The North Face Horizon Cap") == "the north face horizon cap"
