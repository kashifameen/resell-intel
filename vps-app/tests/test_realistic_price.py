"""Realistic sold prices: rare high sales don't make a loser look like a win."""

from __future__ import annotations

from types import SimpleNamespace

from app.models import Deal, SoldComp
from app.services.free_screen import potential_profit
from app.services.price_basis import realistic_price, verified_median
from app.services.reprice import reprice_once
from app.services.research import _resolve_avg_sold_price
from app.schemas import SoldCompItem


def test_realistic_price_rules():
    assert realistic_price([15, 200])[0] == 15  # two sales: the lower one
    value, note = realistic_price([14, 15, 16, 19, 200])
    assert value == 15.5 and "£200" in note  # rare sale left out
    value, note = realistic_price([10, 12, 30, 40])
    assert value == 11.5 and "lower end" in note  # wide spread: lower quartile
    assert realistic_price([50]) == (50.0, "")
    assert realistic_price([100, 110, 120]) == (110.0, "")
    assert realistic_price([]) == (0.0, "")


def test_verified_median_uses_realistic_price():
    comps = [SimpleNamespace(price_gbp=p, url=f"https://www.ebay.co.uk/itm/{i}") for i, p in enumerate((15, 200))]
    assert verified_median(comps)[0] == 15


def test_ai_average_never_above_the_comps_and_no_plain_mean():
    comps = [SoldCompItem(price_gbp=p) for p in (15, 16, 200)]
    assert _resolve_avg_sold_price(120, comps) == 15
    assert _resolve_avg_sold_price(None, comps) == 15
    assert _resolve_avg_sold_price(12, comps) == 12


def test_free_screen_not_fooled_by_one_rare_sale():
    assert potential_profit(20, [15, 16, 200], fee_pct=13, shipping=4.5) < 0


def test_recent_deals_repriced_once(app, test_settings):
    with app.state.session_factory() as db:
        deal = Deal(id="rp1", title="Pokemon card", retailer="Vinted", buy_price_gbp=20, avg_sold_price_gbp=107.5,
                    net_profit_gbp=69.5, net_roi_pct=347.5, qualified=True, fee_amount_gbp=14.0)
        for i, p in enumerate((15, 16, 200)):
            deal.comps.append(SoldComp(marketplace="eBay UK", sold_date="Recent", condition="", price_gbp=p,
                                       title="card", url=f"https://www.ebay.co.uk/itm/{i}"))
        db.add(deal)
        db.commit()
    counts = reprice_once(app.state.session_factory, test_settings)
    assert counts["repriced"] == 1 and counts["no_longer_qualified"] == 1
    with app.state.session_factory() as db:
        deal = db.get(Deal, "rp1")
        assert deal.avg_sold_price_gbp == 15 and not deal.qualified and "Re-priced from £107.50" in deal.price_basis_note
    assert reprice_once(app.state.session_factory, test_settings)["repriced"] == 1  # flag: not run twice


def _deal(db, deal_id, comps, *, avg=107.5, days_old=0, bundle=False, qualified=True):
    from datetime import datetime, timedelta, timezone
    import json as _json

    deal = Deal(id=deal_id, title="item", retailer="r", buy_price_gbp=20, avg_sold_price_gbp=avg,
                net_profit_gbp=60, net_roi_pct=300, qualified=qualified, fee_amount_gbp=14.0,
                ingested_at=datetime.now(timezone.utc) - timedelta(days=days_old),
                bundle_items_json=_json.dumps([{"name": "a"}, {"name": "b"}]) if bundle else "[]")
    for i, p in enumerate(comps):
        deal.comps.append(SoldComp(marketplace="eBay UK", sold_date="Recent", condition="", price_gbp=p, title="x",
                                   url=f"https://www.ebay.co.uk/itm/{deal_id}{i}"))
    db.add(deal)


def test_v2_reprices_every_deal(app, test_settings):
    with app.state.session_factory() as db:
        _deal(db, "one", [15])
        _deal(db, "old", [15, 16, 200], days_old=30)
        _deal(db, "bundle", [15, 16], bundle=True)
        _deal(db, "ai", [])
        db.commit()
    counts = reprice_once(app.state.session_factory, test_settings)
    assert counts["repriced"] == 2 and counts["capped_by_one_sale"] == 1
    assert counts["bundles_skipped"] == 1 and counts["ai_only"] == 1 and counts["ai_only_qualified"] == 1
    from app.services.reprice import AI_ONLY_NOTE, reprice_recent

    reprice_recent(app.state.session_factory, test_settings)  # a rerun adds nothing twice
    with app.state.session_factory() as db:
        assert db.get(Deal, "one").avg_sold_price_gbp == 15 and not db.get(Deal, "one").qualified
        assert db.get(Deal, "old").avg_sold_price_gbp == 15
        assert db.get(Deal, "bundle").avg_sold_price_gbp == 107.5
        ai = db.get(Deal, "ai")
        assert ai.avg_sold_price_gbp == 107.5 and ai.price_basis_note.count(AI_ONLY_NOTE) == 1


def test_one_comp_caps_ai_figure():
    assert _resolve_avg_sold_price(120, [SoldCompItem(price_gbp=15)]) == 15


def test_backlog_import_never_above_claudes_own_sales(app):
    from app.models import BacklogLead
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    backlog = app.state.claude_backlog
    with app.state.session_factory() as db:
        row = BacklogLead(dedup_hash="h", guild_name="g", channel_name="c", channel_id="", raw_text="card £20",
                          buy_url="", image_url="", search_query="card", buy_price_gbp=20, status="pending")
        db.add(row)
        db.commit()
        rt = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
        analysis = backlog._analysis(row, {"title": "card", "avg_sold_price_gbp": 120, "comps": [
            {"price_gbp": p, "title": "card"} for p in (15, 16, 200)]}, rt)
    assert analysis.research.avg_sold_price_gbp == 15
