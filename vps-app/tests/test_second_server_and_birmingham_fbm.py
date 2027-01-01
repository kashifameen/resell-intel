"""Tests for second-server live forwarding (with background comparison) and Birmingham-only Facebook Marketplace."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models import Deal
from app.schemas import IngestPayload
from app.services.channel_picker import score_channel
from app.services.local_marketplace import (
    is_birmingham_fb_marketplace,
    is_birmingham_location,
    is_fb_marketplace_channel,
)
from app.services.monitor_embed import retailer_name
from app.services.normalizer import classify_deal_category, normalize_ingest_payload
from app.services.reprice import hide_second_hand, sweep_feed


def _fb_payload(
    title: str = "Milwaukee M18 Fuel Combi Drill",
    price: str = "£85",
    location: str = "Birmingham, UK",
    channel: str = "fb-marketplace",
    url: str = "https://www.facebook.com/marketplace/item/1234567890/",
    description: str = "Good used condition, collection only.",
) -> IngestPayload:
    return IngestPayload(
        guild_name="Second server",
        channel_name=channel,
        channel_id="fbm-1",
        category_name="MONITORS",
        message_id="m-fbm-1",
        content="",
        timestamp=datetime.now(timezone.utc).isoformat(),
        embeds=[
            {
                "title": title,
                "url": url,
                "description": description,
                "fields": [
                    {"name": "Price", "value": price},
                    {"name": "Location", "value": location},
                ],
            }
        ],
    )


def test_second_server_forwards_live_while_still_comparing(app, client, monkeypatch):
    """When second_server_live is True (default), posts are both counted for comparison AND forwarded."""
    app.state.settings.second_server = "Second Test Server"
    assert app.state.settings.second_server_live is True
    forwarded = []

    async def fake_handle(app_, payload):
        forwarded.append((payload.guild_name, payload.channel_name, payload.embeds[0].title))
        return {"status": "queued"}

    monkeypatch.setattr("app.routers.ingest.handle_payload", fake_handle)
    # Main server is healthy and online
    app.state.forwarder_monitor.record_heartbeat({"connected": True, "guild": "Main", "channels_watched": 456})

    body = {
        "guild_name": "Second Test Server",
        "channel_name": "fb-marketplace",
        "channel_id": "c-fbm",
        "category_name": "MONITORS",
        "message_id": "msg-live-1",
        "content": "",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "embeds": [
            {
                "title": "Nintendo Switch OLED",
                "url": "https://www.facebook.com/marketplace/item/999888777/",
                "description": "Collection Birmingham",
                "fields": [{"name": "Price", "value": "£140"}, {"name": "Location", "value": "Birmingham"}],
            }
        ],
    }
    res = client.post("/api/forwarder/second", json=body, headers={"X-API-Key": app.state.settings.ingest_secret})
    assert res.status_code == 202
    assert res.json() == {"status": "queued"}
    # Server name stripped before reaching handle_payload
    assert forwarded == [("Second server", "fb-marketplace", "Nintendo Switch OLED")]
    assert app.state.worker_pool.stats["second_server_forwarded"] == 1


@pytest.mark.parametrize(
    "name,expected",
    [
        ("fb-marketplace", True),
        ("facebook-marketplace-uk", True),
        ("fbm-alerts", True),
        ("marketplace-deals", True),
        ("fb-marketplace-chat", False),
        ("vinted-alerts", False),
        ("gumtree-finds", False),
        ("depop-marketplace", False),
    ],
)
def test_channel_picker_watches_fb_marketplace_only(name, expected):
    watch, _ = score_channel(name, "MONITORS")
    assert watch is expected


def test_birmingham_location_matching_and_guards():
    assert is_birmingham_location("Location: Birmingham, UK")
    assert is_birmingham_location("Location: Solihull")
    assert is_birmingham_location("Location: Sutton Coldfield")
    assert is_birmingham_location("Collection from B15 2TT")
    assert not is_birmingham_location("Location: Manchester, UK")
    assert not is_birmingham_location("Location: London\nBought in Birmingham originally")
    assert not is_birmingham_location("Location: Birmingham, AL, USA")
    assert not is_birmingham_location("Vitamin B12 1000mcg 180 tablets £12")
    assert is_fb_marketplace_channel("fb-marketplace")
    assert not is_fb_marketplace_channel("vinted-alerts")


def test_normalizer_allows_birmingham_fb_marketplace_and_blocks_others():
    # Birmingham FB Marketplace passes (even when item description says 'used')
    lead, reason = normalize_ingest_payload(_fb_payload(location="Birmingham, UK"))
    assert reason is None and lead is not None
    assert is_birmingham_fb_marketplace(lead.channel_name, lead.unified_text, lead.urls)

    # Solihull / B postcode passes
    lead_sol, reason_sol = normalize_ingest_payload(_fb_payload(location="Solihull B91 3AA"))
    assert reason_sol is None and lead_sol is not None

    # Non-Birmingham FB Marketplace rejected immediately (0 AI/CompsAPI spend)
    lead_mcr, reason_mcr = normalize_ingest_payload(_fb_payload(location="Manchester, UK"))
    assert lead_mcr is None and reason_mcr == "fb_marketplace_not_birmingham"

    # US Birmingham rejected
    lead_us, reason_us = normalize_ingest_payload(_fb_payload(location="Birmingham, AL"))
    assert lead_us is None and reason_us == "fb_marketplace_not_birmingham"

    # Vinted in Birmingham STILL strictly blocked as second_hand
    vinted_payload = _fb_payload(
        channel="vinted-alerts",
        url="https://www.vinted.co.uk/items/123456-milwaukee-drill",
        location="Birmingham, UK",
    )
    lead_v, reason_v = normalize_ingest_payload(vinted_payload)
    assert lead_v is None and reason_v == "second_hand"


def test_fb_marketplace_classification_retailer_and_reprice_preservation(app):
    cat, platform = classify_deal_category(
        "fb-marketplace",
        "Milwaukee M18 Fuel Combi Drill",
        "https://www.facebook.com/marketplace/item/1234567890/",
    )
    assert platform == "facebook_marketplace"
    assert cat == "retail_tech"
    assert retailer_name("https://www.facebook.com/marketplace/item/1234567890/") == "FB Marketplace"

    with app.state.session_factory() as db:
        db.add(
            Deal(
                id="fbm-bham-1",
                title="Milwaukee M18 Fuel Drill (Used)",
                retailer="FB Marketplace",
                buy_url="https://www.facebook.com/marketplace/item/1234567890/",
                buy_price_gbp=85.0,
                avg_sold_price_gbp=160.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=65.0,
                net_roi_pct=76.5,
                qualified=True,
                status="new",
                source_platform="facebook_marketplace",
                channel_name="fb-marketplace",
                raw_text="Location: Birmingham, UK",
            )
        )
        db.add(
            Deal(
                id="vinted-1",
                title="Used Drill",
                retailer="Vinted",
                buy_url="https://www.vinted.co.uk/items/999",
                buy_price_gbp=50.0,
                avg_sold_price_gbp=100.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=40.0,
                net_roi_pct=80.0,
                qualified=True,
                status="new",
                source_platform="vinted",
                channel_name="vinted-alerts",
            )
        )
        db.commit()

    hide_second_hand(app.state.session_factory)
    sweep_feed(app.state.session_factory)

    with app.state.session_factory() as db:
        assert db.get(Deal, "fbm-bham-1").status == "new"
        assert db.get(Deal, "vinted-1").status == "passed"


def test_source_group_badge_labels_main_and_second_server_privately(app, client):
    app.state.settings.second_server = "Partner Group Alpha"
    with app.state.session_factory() as db:
        db.add(
            Deal(
                id="src-main-1",
                guild_name="Main Server",
                title="LEGO 75367 Venator",
                retailer="John Lewis",
                buy_url="https://www.johnlewis.com/lego-75367/p1",
                buy_price_gbp=350.0,
                avg_sold_price_gbp=520.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=160.0,
                net_roi_pct=45.7,
                qualified=True,
                status="new",
                channel_name="lego-deals",
            )
        )
        db.add(
            Deal(
                id="src-second-1",
                guild_name="Second server",
                title="Milwaukee M18 Combi Drill",
                retailer="FB Marketplace",
                buy_url="https://www.facebook.com/marketplace/item/11223344/",
                buy_price_gbp=85.0,
                avg_sold_price_gbp=160.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=70.0,
                net_roi_pct=82.4,
                qualified=True,
                status="new",
                source_platform="facebook_marketplace",
                channel_name="fb-marketplace",
            )
        )
        db.commit()

    # Signed-in user sees "Resell Intel" for main deals and their configured second server name for second-server deals
    feed_html = client.get("/").text
    assert "Resell Intel" in feed_html
    assert "Partner Group Alpha" in feed_html

    report_second = client.get("/reports/src-second-1").text
    assert "Partner Group Alpha" in report_second

    # Helper hides second server's configured name from guests
    badge_fn = app.state.templates.env.globals["source_group_badge"]
    with app.state.session_factory() as db:
        d_main = db.get(Deal, "src-main-1")
        d_second = db.get(Deal, "src-second-1")
        assert badge_fn(d_main, is_guest=False) == {"label": "Resell Intel", "is_second": False}
        assert badge_fn(d_second, is_guest=False) == {"label": "Partner Group Alpha", "is_second": True}
        assert badge_fn(d_second, is_guest=True) == {"label": "Second server", "is_second": True}


def test_posted_value_parser_handles_cex_resell_and_ignores_rrp():
    from app.services.posted_value import extract_posted_resale_value

    # CeX Cash preferred over CeX Voucher when both appear
    v = extract_posted_resale_value("Price: £120\nCeX Voucher: £210\nCeX Cash: £175")
    assert v is not None and v.value_gbp == 175.0 and v.label == "CeX Cash" and v.is_cex is True

    # CeX Value alone
    v2 = extract_posted_resale_value("Nintendo Switch OLED\nPrice: £130\nCeX Value: £195")
    assert v2 is not None and v2.value_gbp == 195.0 and v2.label == "CeX Value" and v2.is_cex is True

    # Range takes conservative lower bound
    v3 = extract_posted_resale_value("Price: £50\nResell: £80-£100")
    assert v3 is not None and v3.value_gbp == 80.0 and v3.is_cex is False

    # Shop RRP / Was / Old Price / Retail MUST NOT count as a resale value
    assert extract_posted_resale_value("Price: £50\nWas: £120\nRRP: £130\nRetail: £130") is None


def test_fast_price_skips_ebay_search_when_cex_value_is_posted(app, monkeypatch):
    import asyncio
    from app.services import ebay_uk
    from app.services.price_basis import POSTED_VALUE
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    app.state.settings.fast_price_enabled = True
    called = []

    async def fail_if_searched(*args, **kwargs):
        called.append(args)
        raise AssertionError("eBay / CompsAPI search must NOT run when CeX value is already in the post")

    monkeypatch.setattr(ebay_uk, "fetch_ebay_uk_sold_comps_checked", fail_if_searched)

    lead, reason = normalize_ingest_payload(
        _fb_payload(
            title="PlayStation 5 Slim Console",
            price="£250",
            location="Birmingham, UK",
            description="Good condition.\nCeX Value: £340",
        )
    )
    assert reason is None and lead is not None

    with app.state.session_factory() as db:
        rt = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))

    result = asyncio.run(app.state.worker_pool.fast_price.price(lead, rt))
    assert result is not None
    assert called == []  # 0 eBay searches spent!
    assert result.research.price_basis == POSTED_VALUE
    assert result.research.avg_sold_price_gbp == 340.0
    assert result.roi.net_profit_gbp == 90.0  # £340 CeX - £250 buy (£0 fee, £0 postage)
    assert result.roi.qualified is True


def test_ebay_new_listings_channel_keeps_ebay_buy_url(app):
    from app.services.monitor_embed import first_ebay_item_url, is_ebay_item_url, retailer_name
    from app.services.product_memory import ProductMemory
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    ebay_url = "https://www.ebay.co.uk/itm/296845123456"
    assert is_ebay_item_url(ebay_url) is True
    assert is_ebay_item_url("https://www.ebay.co.uk/sch/i.html?_nkw=pokemon") is False
    assert retailer_name(ebay_url) == "eBay UK"

    # Seed an older retail deal (G3toys) in DB so ProductMemory matches it
    with app.state.session_factory() as db:
        db.add(
            Deal(
                id="g3toys-30th-upc",
                guild_name="Main",
                title="Pokémon TCG 30th Celebration Ultra Premium Collection - Day (sealed)",
                retailer="G3toys",
                buy_url="https://www.g3toys.co.uk/product/pokemon-30th-upc-day",
                buy_price_gbp=169.99,
                avg_sold_price_gbp=335.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=158.51,
                net_roi_pct=93.2,
                qualified=True,
                status="new",
                link_status="sold",
                price_basis="verified",
                channel_name="pokemon-restocks",
            )
        )
        db.commit()
        rt = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
        rt.platform_fee_pct = 0.0
        rt.min_roi_pct = 25.0

    lead, reason = normalize_ingest_payload(
        IngestPayload(
            guild_name="Second server",
            channel_name="🔔｜ebay-tcg-new-listings",
            channel_id="ebay-tcg-1",
            message_id="m-ebay-30th-upc",
            embeds=[
                {
                    "title": "Pokémon TCG 30th Celebration Ultra Premium Collection - Day (sealed)",
                    "url": ebay_url,
                    "fields": [{"name": "Price", "value": "£255.00"}],
                }
            ],
        )
    )
    assert reason is None and lead is not None
    assert first_ebay_item_url(lead.unified_text, lead.urls) == ebay_url

    mem = ProductMemory(app.state.session_factory)
    res = mem.handle(lead, rt)
    assert res is not None and res.action == "deal" and res.deal is not None
    assert res.deal.buy_url == ebay_url
    assert res.deal.retailer == "eBay UK"


def test_second_server_product_in_keeps_ebay_itm_link():
    from app.services.second_server import product_in

    ebay_url = "https://www.ebay.co.uk/itm/316543210987"
    payload = IngestPayload(
        guild_name="Second server",
        channel_name="🔔｜ebay-tcg-new-listings",
        channel_id="ebay-tcg-1",
        message_id="m-ebay-sec-1",
        embeds=[
            {
                "title": "Pokémon TCG 30th Celebration Ultra Premium Collection - Day (sealed)",
                "url": ebay_url,
                "fields": [{"name": "Price", "value": "£255.00"}],
            }
        ],
    )
    prod, why = product_in(payload)
    assert why == ""
    assert prod is not None
    assert prod["price"] == 255.0



