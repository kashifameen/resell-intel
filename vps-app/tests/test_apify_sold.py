"""Apify sold prices: only when asked, inside the free monthly allowance, token never in the URL."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx

from app.services import ebay_uk
from app.services.apify_sold import ApifySold

ITEMS = [
    {"soldPrice": "120.00", "soldCurrency": "GBP", "title": "LEGO 75192", "url": "https://www.ebay.co.uk/itm/111?nordt=true", "endedAt": "2026-12-10", "condition": "New"},
    {"soldPrice": "130.00", "soldCurrency": "GBP", "title": "LEGO 75192", "url": "https://www.ebay.co.uk/itm/222", "endedAt": "2026-12-09", "condition": "New"},
    {"soldPrice": "125.00", "soldCurrency": "GBP", "title": "LEGO 75192", "url": "https://www.ebay.co.uk/itm/333", "endedAt": "2026-12-08", "condition": "New"},
    {"soldPrice": "199.00", "soldCurrency": "GBP", "title": "LEGO 75192", "url": "https://www.ebay.co.uk/itm/444", "listingType": "best_offer_accepted", "isBestOfferAccepted": True},
]


def _apify(test_settings, handler, *, hour=23, **kw):
    settings = test_settings.model_copy(update={"apify_token": "tok-123", **kw})
    now = lambda: datetime(2026, 12, 13, hour, 0, tzinfo=timezone.utc)  # noqa: E731
    return ApifySold(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)), now=now)


def test_off_without_token(test_settings):
    assert ApifySold(test_settings).enabled is False
    assert asyncio.run(ApifySold(test_settings).sold_comps("lego 75192")) is None


def test_sold_comps_parsed_and_usage_recorded(test_settings):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json=ITEMS[:4])

    apify = _apify(test_settings, handler, apify_results_per_check=4)
    comps = asyncio.run(apify.sold_comps("lego  75192 falcon"))
    assert [c.price_gbp for c in comps] == [120.0, 130.0, 125.0, 199.0]
    assert comps[0].url == "https://www.ebay.co.uk/itm/111" and "Best Offer" in comps[3].condition
    body = json.loads(seen[0].content)
    assert body["domain"] == "co.uk" and body["query"] == "lego 75192 falcon" and body["max_items"] == 4 and body["condition"] == "new"
    assert "tok-123" not in str(seen[0].url) and seen[0].headers["authorization"] == "Bearer tok-123"
    assert apify.allowance()["month_used"] == 2 and apify.status()["results"] == 4


def test_allowance_spreads_month_and_releases_hourly(test_settings):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(201, json=ITEMS[:3])

    # 1,200/month on 13 Dec: 19 days left -> ~63 today, released hourly; at 00:00 only ~2.6 is out
    early = _apify(test_settings, handler, hour=0)
    assert early.allowance()["today_allowance"] == round(1200 / 19, 1)
    assert asyncio.run(early.sold_comps("lego 75192")) is not None and calls == [1]  # 2.5 units fit
    assert asyncio.run(early.sold_comps("lego 75192")) is None and calls == [1]  # the rest is not released yet
    calls.clear()
    early.path.unlink()
    late = _apify(test_settings, handler, hour=23)
    assert asyncio.run(late.sold_comps("lego 75192")) is not None and calls == [1]


def test_monthly_cap_is_hard(test_settings):
    apify = _apify(test_settings, lambda r: httpx.Response(201, json=ITEMS[:3]))
    apify.path.write_text(json.dumps({"month": "2026-12", "results": 1200, "day": "2026-12-13", "today": 0, "before_today": 1200}))
    assert apify.allowance()["can_spend"] is False
    assert asyncio.run(apify.sold_comps("lego 75192")) is None and apify.stats["skipped_allowance"] == 1


def test_ebay_lookup_uses_apify_only_when_asked_and_drops_best_offers(test_settings, monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(201, json=ITEMS)

    apify = _apify(test_settings, handler, apify_results_per_check=4)
    monkeypatch.setattr(ebay_uk, "APIFY", apify)
    monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", False)  # home offline, no VPS attempt
    comps, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("lego 75192"))
    assert (comps, ok) == ([], False) and calls == []  # not asked: allowance untouched
    comps, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("lego 75192", paid_fallback=True))
    assert ok and [c.price_gbp for c in comps] == [120.0, 130.0, 125.0] and calls == [1]  # Best Offer dropped
    again, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 75192", paid_fallback=True))
    assert ok and len(again) == 3 and calls == [1]  # cached: no second charge


def test_cheaper_tool_first_and_the_old_one_is_the_backup(test_settings):
    tools = []

    def handler(request):
        cheap = "scrape.badger" in str(request.url)
        tools.append("cheap" if cheap else "backup")
        return httpx.Response(500) if cheap else httpx.Response(201, json=ITEMS[:2])

    apify = _apify(test_settings, handler)
    assert len(asyncio.run(apify.sold_comps("lego 75192"))) == 2 and tools == ["cheap", "backup"]
    assert apify.allowance()["month_used"] == 2 and apify.stats["used_backup"] == 1


def test_reads_the_cheaper_tools_rows():
    row = {"title": "LEGO 75192", "price": 549.99, "currency": "GBP", "condition": "Brand new", "sold_date": "21 Dec 2026",
           "url": "https://www.ebay.co.uk/itm/111?x=1", "image": "https://i.ebayimg.com/a.jpg", "buying_format": "Buy It Now"}
    comp = ApifySold._comp(row)
    assert comp.price_gbp == 549.99 and comp.url.endswith("/itm/111") and comp.sold_date == "21 Dec 2026"
    assert "Best Offer" in ApifySold._comp({**row, "buying_format": "Best offer accepted"}).condition
