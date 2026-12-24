"""Dead Buy links: another shop takes over when one had the product, the admin's Dead button, the one-off hide,
restocks of a dead winner, and the trust and age labels on each card."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from app.models import Deal
from app.services.dead_links import retire, switch_to_other_shop
from app.services.link_checker import link_badge, run_link_check, time_ago
from app.services.product_memory import ProductMemory
from app.services.reprice import hide_reported_dead

from conftest import login, register_user

RUNTIME = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)
TITLE = "Pokemon TCG 30th Celebration Ultra Premium Collection"
DEAD_URL = "https://www.character.com/products/pokemon-tcg-30th-celebration-ultra-premium-collection-day-collection"


def _deal(deal_id="d1", *, buy_url=DEAD_URL, also_at=None, **extra) -> Deal:
    fields = dict(
        id=deal_id, guild_name="G", channel_name="online-flips", channel_id="1",
        raw_text=f"[Embed 1]\nTitle: {TITLE}\nURL: {buy_url}\nPrice: £169.99", title=TITLE, retailer="Character",
        buy_url=buy_url, buy_price_gbp=169.99, avg_sold_price_gbp=335.0, fee_pct_used=13.0, fee_amount_gbp=43.55,
        shipping_gbp=4.5, net_profit_gbp=116.96, net_roi_pct=68.8, qualified=True,
        also_at_json=json.dumps(also_at or []), ingested_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    fields.update(extra)
    return Deal(**fields)


def test_dead_link_moves_to_the_cheapest_other_shop_and_reprices():
    deal = _deal(also_at=[{"retailer": "Smyths", "url": "https://www.smythstoys.com/uk/p/1", "price_gbp": 189.99},
                          {"retailer": "Argos", "url": "https://www.argos.co.uk/product/9", "price_gbp": 179.99}])
    assert switch_to_other_shop(deal, RUNTIME)
    assert deal.retailer == "Argos" and deal.buy_url.endswith("/product/9") and deal.buy_price_gbp == 179.99
    assert deal.net_profit_gbp < 116.96 and deal.qualified  # less profit at the dearer shop, still a winner
    assert [a["retailer"] for a in deal.also_at] == ["Smyths"]
    assert deal.link_status == "unchecked" and "moved to Argos" in deal.price_basis_note


def test_dead_link_with_no_other_shop_leaves_the_feed():
    deal = _deal()
    assert retire(deal, "page not found", RUNTIME) == "gone"
    assert deal.link_status == "expired" and deal.link_status_detail == "page not found"


def test_link_checker_switches_shop_instead_of_hiding(app, test_settings):
    with app.state.session_factory() as db:
        db.add(_deal(also_at=[{"retailer": "Argos", "url": "https://www.argos.co.uk/product/9", "price_gbp": 169.99}]))
        db.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
            return await run_link_check(app.state.session_factory, test_settings, http_client=http, gap_seconds=0)

    counts = asyncio.run(go())
    assert counts["moved_to_other_shop"] == 1 and counts.get("hidden", 0) == 0
    with app.state.session_factory() as db:
        deal = db.get(Deal, "d1")
        assert deal.retailer == "Argos" and deal.link_status == "unchecked"


def test_one_off_hide_of_links_found_dead_by_hand(app, test_settings):
    with app.state.session_factory() as db:
        db.add_all([_deal("dead"), _deal("fine", buy_url="https://www.argos.co.uk/product/1")])
        db.commit()
    assert hide_reported_dead(app.state.session_factory, test_settings, urls=(DEAD_URL,)) == {"moved": 0, "gone": 1}
    with app.state.session_factory() as db:
        assert db.get(Deal, "dead").link_status == "expired" and db.get(Deal, "fine").link_status == "unchecked"


def test_admin_dead_button_retires_a_deal_and_members_cannot(app, client: TestClient):
    with app.state.session_factory() as db:
        db.add(_deal())
        db.commit()
    member = register_user(app, "member@example.com")
    assert member.post("/deals/d1/dead").status_code == 403

    admin = login(client)
    assert "data-dead-link" in admin.get("/?hide_dq=0").text
    resp = admin.post("/deals/d1/dead")
    assert resp.status_code == 200 and "Listing ended" in resp.text and "data-dead-link" not in resp.text
    assert "deal-d1" not in admin.get("/?hide_dq=0").text  # off the feed
    assert "deal-d1" in admin.get("/?filter=gone&hide_dq=0").text


def test_restock_of_a_winner_whose_link_died_becomes_a_new_deal(app):
    with app.state.session_factory() as db:
        db.add(_deal(buy_url="https://www.argos.co.uk/product/9", link_status="expired", before_move_json='{"net_profit_gbp": 99}',
                     ingested_at=datetime.now(timezone.utc) - timedelta(hours=2)))
        db.commit()
    post = f"[Embed 1]\nTitle: {TITLE}\nURL: https://www.argos.co.uk/product/9\nPrice: £169.99"
    lead = SimpleNamespace(unified_text=post, urls=[], guild_name="G", channel_name="argos-online", channel_id="1")
    result = ProductMemory(app.state.session_factory).handle(lead, RUNTIME)
    assert result.action == "deal" and result.deal.stock_urgency == "Restock"  # before: skipped as a repeat
    assert result.deal.before_move_json in (None, "", "{}")  # what the old card earned before it moved shop says nothing about this one


def test_card_labels_say_how_far_to_trust_the_link():
    now = datetime.now(timezone.utc)
    confirmed = _deal(link_status="live", link_status_detail="in stock at £169.99", link_checked_at=now)
    assert link_badge(confirmed)["tone"] == "ok"
    blocked = _deal(link_status="unknown", link_status_detail="HTTP 403", link_unknown_streak=1, link_checked_at=now)
    assert link_badge(blocked)["label"] == "Unverified link"
    assert link_badge(_deal(link_status="live", link_status_detail="page reachable", link_checked_at=now)) is None
    assert time_ago(now - timedelta(minutes=5), now) == "5m ago"
    assert time_ago(now - timedelta(hours=3), now) == "3h ago"
    assert time_ago(now - timedelta(days=2), now) == "2d ago"


def test_out_of_stock_button_marks_the_deal_sold_out_or_moves_it(app, client: TestClient):
    with app.state.session_factory() as db:
        db.add(_deal("oos"))
        db.add(_deal("oos-alt", buy_url="https://www.character.com/products/other",
                     also_at=[{"retailer": "Argos", "url": "https://www.argos.co.uk/product/9", "price_gbp": 169.99}]))
        db.commit()
    member = register_user(app, "member2@example.com")
    assert member.post("/deals/oos/out-of-stock").status_code == 403

    admin = login(client)
    assert "data-out-of-stock" in admin.get("/?hide_dq=0").text
    resp = admin.post("/deals/oos/out-of-stock")
    assert resp.status_code == 200 and "Sold out" in resp.text and "data-out-of-stock" not in resp.text
    with app.state.session_factory() as db:
        deal = db.get(Deal, "oos")
        assert deal.link_status == "sold" and "out of stock" in deal.link_status_detail
    assert 'id="deal-oos"' not in admin.get("/?hide_dq=0").text

    admin.post("/deals/oos-alt/out-of-stock")  # another shop had it: the deal moves there instead
    with app.state.session_factory() as db:
        moved = db.get(Deal, "oos-alt")
        assert moved.retailer == "Argos" and moved.link_status == "unchecked"
