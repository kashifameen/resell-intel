"""Regression tests for the 6 mistakes found in 31 Dec 2026 refused posts (1 Jan 2027)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.models import Deal
from app.schemas import IngestPayload, NormalizedLead
from app.services.active_flips import ActiveFlips, is_restock_post
from app.services.argos_stock import split_argos_stock_payload
from app.services.drop_calendar import DropCalendar
from app.services.normalizer import is_excluded_category, normalize_ingest_payload
from app.services.price_cuts import PriceCuts
from app.services.same_item import search_words
from app.services.streetwear import edge, is_half_price_retro_jordan
from app.services.topps_calendar import take_staff


# ---- 1. YETI Rambler 25 0z -> 25oz + 70%+ off no-sales alert ----
def test_fix1_yeti_25_0z_normalized_to_25oz_and_70pct_no_sales_alerts(app, monkeypatch):
    q = search_words("YETI Rambler 25 0z stainless-steel straw mug 710ml")
    assert "25oz" in q and "0z" not in q

    async def live_page(*args, **kwargs):
        return False

    monkeypatch.setattr("app.services.price_cuts.page_says_gone", live_page)
    sent = []

    async def notify(hit):
        sent.append(hit)
        return True

    from app.models import AppSettings
    from sqlalchemy import update

    with app.state.session_factory() as db:
        db.execute(update(AppSettings).values(platform_fee_pct=0.0))
        db.commit()
    app.state.settings.default_platform_fee_pct = 0.0
    cuts = PriceCuts(app.state.settings, app.state.session_factory, None, notify)
    lead = NormalizedLead(
        guild_name="Main",
        channel_name="70-90-discount",
        channel_id="c1",
        timestamp=datetime.now(timezone.utc).isoformat(),
        unified_text=(
            "[Embed 1]\n"
            "Title: YETI Rambler 25 0z stainless-steel straw mug 710ml\n"
            "URL: https://www.selfridges.com/GB/en/product/yeti-rambler-25-0z-mug_R04123/\n"
            "Price: £10.00\n"
            "Was: £38.00\n"
            "Retailer: Selfridges"
        ),
        urls=["https://www.selfridges.com/GB/en/product/yeti-rambler-25-0z-mug_R04123/"],
        canonical_url="https://www.selfridges.com/GB/en/product/yeti-rambler-25-0z-mug_R04123/",
        dedup_hash="yeti-25-0z",
        item_fingerprint="yeti-25-0z",
        searched="yeti rambler 25oz",
        too_few_sales=True,
    )
    told = asyncio.run(cuts.consider(lead))
    assert told
    assert len(sent) == 1
    assert "eBay could not settle the price" in sent[0].note


# ---- 2. WD_BLACK SN770 2TB sold by Amazon at 66.9% off gets a price-cut search ----
def test_fix2_amazon_self_60pct_known_make_gets_price_cut_search(app):
    async def notify(hit):
        return True

    cuts = PriceCuts(app.state.settings, app.state.session_factory, None, notify)
    lead = NormalizedLead(
        guild_name="Main",
        channel_name="50-percent-off-deals",
        channel_id="c2",
        timestamp=datetime.now(timezone.utc).isoformat(),
        unified_text=(
            "[Embed 1]\n"
            "Title: WD_BLACK SN770 2TB NVMe M.2 SSD\n"
            "URL: https://www.amazon.co.uk/dp/B09QV5KJHV\n"
            "Price: £138.39\n"
            "Was: £418.38\n"
            "Seller: Amazon"
        ),
        urls=["https://www.amazon.co.uk/dp/B09QV5KJHV"],
        canonical_url="https://www.amazon.co.uk/dp/B09QV5KJHV",
        dedup_hash="wd-sn770-2tb",
        item_fingerprint="wd-sn770-2tb",
    )
    assert cuts.worth_a_look(lead) is True

    # 3rd-party seller on Amazon at 66.9% off must NOT get the Amazon-self price-cut search
    third_party = lead.model_copy(
        update={
            "unified_text": lead.unified_text.replace("Seller: Amazon", "Seller: Random Tech Store"),
            "dedup_hash": "wd-sn770-3p",
        }
    )
    assert cuts.worth_a_look(third_party) is False


# ---- 3. Adult Retro Jordans under half usual shop price ----
def test_fix3_adult_retro_jordans_under_half_price_pass_and_get_price_cut_search(app):
    title = "Nike Air Jordan 3 Retro OG Trainers - Sail, Black University Red & Pale Ivory (Sizes 6 - 11)"
    assert is_half_price_retro_jordan(title, 68.40) is True
    assert edge(title, 68.40)
    # Full-price GR Jordan 3 stays ordinary/refused
    assert is_half_price_retro_jordan(title, 189.99) is False
    # Kids / GS Jordan 3 stays refused
    assert is_half_price_retro_jordan("Nike Air Jordan 3 Retro OG Junior GS Trainers", 68.40) is False

    text = (
        f"[Embed 1]\nTitle: {title}\n"
        "URL: https://www.endclothing.com/gb/air-jordan-3-retro-og-dn3707-160.html\n"
        "Price: £68.40\nRetailer: End Clothing"
    )
    urls = ["https://www.endclothing.com/gb/air-jordan-3-retro-og-dn3707-160.html"]
    assert is_excluded_category(text, urls, "hotukdeals-trending-deals") is False

    async def notify(hit):
        return True

    from app.models import AppSettings
    from sqlalchemy import update

    with app.state.session_factory() as db:
        db.execute(update(AppSettings).values(platform_fee_pct=0.0))
        db.commit()
    app.state.settings.default_platform_fee_pct = 0.0
    cuts = PriceCuts(app.state.settings, app.state.session_factory, None, notify)
    lead, reason = normalize_ingest_payload(
        IngestPayload(
            guild_name="Main",
            channel_name="hotukdeals-trending-deals",
            channel_id="c3",
            message_id="m3",
            embeds=[
                {
                    "title": title,
                    "url": urls[0],
                    "fields": [{"name": "Price", "value": "£68.40"}, {"name": "Retailer", "value": "End Clothing"}],
                }
            ],
        )
    )
    assert reason is None and lead is not None
    assert cuts.worth_a_look(lead) is True


# ---- 4. Argos in-store stock checker multi-product split + last known shop price ----
def test_fix4_argos_instore_stock_checker_splits_and_uses_last_known_price(app):
    with app.state.session_factory() as db:
        db.add(
            Deal(
                id="argos-known-xbox",
                title="Xbox X25 Console",
                sku="9949911",
                retailer="Argos",
                buy_url="https://www.argos.co.uk/product/9949911",
                buy_price_gbp=449.99,
                avg_sold_price_gbp=540.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=80.0,
                net_roi_pct=17.8,
                qualified=True,
                status="new",
                channel_name="xbox-online",
            )
        )
        db.add(
            Deal(
                id="argos-known-zelda",
                title="Nintendo Switch Zelda Anniversary",
                sku="9720185",
                retailer="Argos",
                buy_url="https://www.argos.co.uk/product/9720185",
                buy_price_gbp=319.99,
                avg_sold_price_gbp=410.0,
                fee_amount_gbp=0.0,
                net_profit_gbp=80.0,
                net_roi_pct=25.0,
                qualified=True,
                status="new",
                channel_name="nintendo-online",
            )
        )
        db.commit()

    payload = IngestPayload(
        guild_name="Main",
        channel_name="argos-instore-stock-checker",
        channel_id="c4",
        message_id="m4",
        embeds=[
            {
                "title": "Xbox X25 Console | M1 | SKU: 9949911",
                "fields": [{"name": "Stores", "value": "Manchester Arndale (2), Salford (1)"}],
            },
            {
                "title": "Nintendo Switch Zelda Anniversary | M1 | SKU: 9720185",
                "fields": [{"name": "Stores", "value": "Birmingham Bullring (1)"}],
            },
        ],
    )
    parts = split_argos_stock_payload(payload, app.state.session_factory)
    assert len(parts) == 2
    assert parts[0].embeds[0].title == "Xbox X25 Console"
    assert any(f.name == "Price" and f.value == "£449.99" for f in parts[0].embeds[0].fields)
    assert any(f.name == "Shops with stock" and "Manchester Arndale" in f.value for f in parts[0].embeds[0].fields)
    assert parts[1].embeds[0].title == "Nintendo Switch Zelda Anniversary"
    assert any(f.name == "Price" and f.value == "£319.99" for f in parts[1].embeds[0].fields)
    assert any(f.name == "Shops with stock" and "Birmingham Bullring" in f.value for f in parts[1].embeds[0].fields)


# ---- 5. Restocks of products on staff #active-flips go ahead of ordinary posts ----
def test_fix5_active_flips_restock_is_favoured_by_search_guard(app):
    af = ActiveFlips()
    added = af.hear(
        "🔥┇active-flips",
        "- Nintendo Switch 2 The Legend of Zelda 40th Anniversary Edition Console - Retail £434.99",
    )
    assert added == 1
    title = "Nintendo Switch 2 The Legend of Zelda 40th Anniversary Edition Console"
    assert af.matches(title) is True
    assert is_restock_post("EE UK\nType: Restock\n434.99 GBP", "xbox-online") is True

    guard = app.state.worker_pool.fast_price.guard
    guard.active_flips = af
    assert guard._favoured("xbox-online", title) is True
    assert guard._favoured("xbox-online", "Ordinary Random USB Cable 1m") is False


# ---- 6. #online-flips __Tomorrow__ list splits into one reminder per product ----
def test_fix6_online_flips_tomorrow_list_splits_into_per_product_reminders(app):
    posted = datetime(2026, 12, 31, 14, 55, tzinfo=timezone.utc)

    async def _noop(*args, **kwargs):
        return True

    cal = DropCalendar(app.state.settings, app.state.session_factory, _noop, now=lambda: posted)
    content = (
        "__Tomorrow__\n"
        "- Pokemon 30th Mini Tins pack - Retail £38 and resell £90\n"
        "- Nintendo Switch Zelda 40th Anniversary Pro Controller, retail £80 and resell £130 - £140\n"
    )
    count, told = take_staff(cal, content, content, [], posted)
    assert count == 2
    assert told is True
    from app.models import Drop
    from sqlalchemy import select

    with app.state.session_factory() as db:
        rows = db.execute(select(Drop)).scalars().all()
    titles = [u.title for u in rows]
    assert any("30th Mini Tins" in t for t in titles)
    assert any("Zelda" in t and "Controller" in t for t in titles)
    for item in rows:
        assert item.opens_at_uk == "2027-01-01"
        assert "staff estimate" in item.edition
        assert item.price_gbp in (38.0, 80.0)
