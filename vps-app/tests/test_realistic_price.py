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
