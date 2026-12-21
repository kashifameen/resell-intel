"""Sealed LEGO only: unsealed posts are dropped, LEGO is priced on New sales, and the daily Claude LEGO hunt feed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.models import BacklogLead, Deal
from app.schemas import ExtractedLead, IngestPayload, BundleItem
from app.services import ebay_uk
from app.services.links import ebay_sold_url
from app.services.normalizer import is_unsealed_lego, normalize_ingest_payload
from app.services.worker import is_unsealed_lego_extract


@pytest.mark.parametrize("text,expected", [
    ("LEGO 75192 Millennium Falcon used, no box £450", True),
    ("Loose LEGO minifigures job lot £20", True),
    ("LEGO 10294 Titanic built once, complete £350", True),
    ("LEGO 42115 opened box, bags sealed £200", True),
    ("LEGO 75367 Venator sealed BNIB £299.99", False),
    ("LEGO Star Wars 75375 £59.99 used code SAVE10 at checkout", False),
    ("LEGO pre-orders opened at lego.com", False),
    ("Used iPhone 13 128GB £250", False),
])
def test_is_unsealed_lego(text, expected):
    assert is_unsealed_lego(text) is expected


def test_ingest_drops_unsealed_lego():
    payload = IngestPayload(guild_name="G", channel_name="lego-deals", channel_id="1",
                            content="LEGO 75192 Millennium Falcon used, no box £450 https://www.vinted.co.uk/items/1")
    lead, reason = normalize_ingest_payload(payload)
    assert lead is None and reason == "unsealed_lego"


def test_ai_reading_of_used_lego_is_dropped():
    used = ExtractedLead(title="LEGO 75192 Millennium Falcon", items=[BundleItem(name="LEGO 75192", condition="Used")])
    sealed = ExtractedLead(title="LEGO 75192 Millennium Falcon", items=[BundleItem(name="LEGO 75192", condition="New / Sealed")])
    assert is_unsealed_lego_extract(used) and not is_unsealed_lego_extract(sealed)
    assert not is_unsealed_lego_extract(None)


def test_lego_priced_on_new_sales_only(monkeypatch):
    seen = []

    async def fake_get(url, client, headers):
        seen.append(url)
        return 200, "<html></html>", "home"

    monkeypatch.setattr(ebay_uk, "_get_ebay_html", fake_get)
    asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 75367 Venator"))
    asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("Nintendo Switch OLED"))
    assert "LH_ItemCondition=1000" in seen[0] and "LH_ItemCondition" not in seen[1]
    assert "LH_ItemCondition=1000" in ebay_sold_url(SimpleNamespace(sku="75367", brand="LEGO", title="LEGO 75367",
                                                                    search_query="LEGO 75367", avg_sold_price_gbp=0))


def _finds_body(finds):
    return "Updated.\n\n```json\n" + json.dumps({"finds": finds}) + "\n```\n"


GOOD = {
    "title": "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", "set_number": "75367",
    "retailer": "Argos", "buy_url": "https://www.argos.co.uk/product/9999", "buy_price_gbp": 299.99,
    "avg_sold_price_gbp": 520, "notes": "Retiring, UCS",
    "comps": [{"price_gbp": p, "title": "LEGO 75367 sealed", "url": f"https://www.ebay.co.uk/itm/{n}"}
              for n, p in ((1, 500), (2, 520), (3, 540))],
}


def test_lego_hunt_feed_creates_deals_once(app, monkeypatch):
    backlog = app.state.claude_backlog
    backlog.settings.lego_hunt_feed_issue = 5
    finds = [
        GOOD,
        {**GOOD, "title": "LEGO 10294 Titanic used, no box", "buy_url": "https://www.ebay.co.uk/itm/7", "set_number": "10294"},
        {"title": "no price", "buy_url": "https://x.example/1"},
    ]
    responses = [
        (200, {"updated_at": "2026-12-14T10:45:00Z", "body": _finds_body(finds)}, '"h1"'),
        (200, {"updated_at": "2026-12-15T10:45:00Z", "body": _finds_body([GOOD])}, '"h2"'),
    ]

    async def fake_fetch(issue_no=None, state=None):
        assert issue_no == 5 and state is backlog.hunt_feed
        return responses.pop(0)

    sent = []

    async def fake_notify(deal, settings, session_factory, **kw):
        sent.append(deal.id)
        return True

    monkeypatch.setattr(backlog, "_fetch_issue", fake_fetch)
    monkeypatch.setattr("app.services.worker.dispatch_user_notifications", fake_notify)
    assert asyncio.run(backlog.poll_hunt()) == {"deals": 1, "skipped": 1, "duplicates": 0, "ignored": 1}
    # next day, same offer at the same price: not a new deal
    assert asyncio.run(backlog.poll_hunt()) == {"deals": 0, "skipped": 0, "duplicates": 1, "ignored": 0}
    with app.state.session_factory() as db:
        deal = db.query(Deal).one()
        assert deal.category == "lego_toys" and deal.buy_price_gbp == 299.99 and deal.avg_sold_price_gbp == 520
        assert "LEGO hunt" in deal.model_used and deal.qualified
        assert not db.query(BacklogLead).filter(BacklogLead.status == "pending").count()  # never shown to the hourly run
    assert sent == [deal.id]
    assert backlog.status()["lego_hunt"]["imported_at"]
