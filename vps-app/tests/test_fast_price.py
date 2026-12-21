"""The no-AI fast lane: clear posts are priced straight from eBay sold listings."""

import asyncio

import pytest

from app.schemas import NormalizedLead, SoldCompItem
from app.services import fast_price
from app.services.fast_price import FastPrice, is_same_item

TITLE = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"


def _comp(price, title="Pokemon Prismatic Evolutions Elite Trainer Box ETB Sealed", n=1, condition="Brand New"):
    return SoldCompItem(marketplace="eBay UK", sold_date="20 Dec 2026", condition=condition, price_gbp=price, title=title,
                        url=f"https://www.ebay.co.uk/itm/12345678{n:04d}")


def _lead(title=TITLE, price="49.99"):
    text = f"[Embed 1]\nTitle: {title}\nURL: https://www.argos.co.uk/product/1\nPrice: £{price}"
    return NormalizedLead(guild_name="G", channel_name="c", channel_id="1", timestamp="", unified_text=text,
                          urls=["https://www.argos.co.uk/product/1"], dedup_hash="h", item_fingerprint="f")


@pytest.mark.parametrize("title,comp,same", [
    (TITLE, "Pokemon Prismatic Evolutions ETB New Sealed", True),
    (TITLE, "Pokemon Prismatic Evolutions Elite Trainer Box CASE sealed", False),
    (TITLE, "2x Pokemon Prismatic Evolutions Elite Trainer Box", False),
    (TITLE, "Pokemon Prismatic Evolutions Elite Trainer Box EMPTY", False),
    (TITLE, "Pokemon Surging Sparks Elite Trainer Box", False),
    ("LEGO Star Wars 75192 Millennium Falcon Building Set", "LEGO 75192 Star Wars Millennium Falcon BNISB", True),
    ("LEGO Star Wars 75192 Millennium Falcon Building Set", "LEGO 75257 Star Wars Millennium Falcon", False),
    (TITLE, "Pokemon Prismatic Evolutions Pokemon Center Elite Trainer Box ETB Factory Sealed", False),
    (TITLE, "Pokémon Center Prismatic Evolutions Elite Trainer Box", False),
    ("LEGO 10316 Rivendell", "LEGO Candle Stick 37762 From Lord Of The Rings Rivendell Set 10316", False),
    ("LEGO 10316 Rivendell", "LEGO Icons The Lord of the Rings: Rivendell (10316) 6167 pcs 18+ Box", True),
    ("Nintendo Switch 2 Pro Controller", "MOBAPAD M12 Pro Controller for Nintendo Switch 2 with TMR", False),
    ("Nintendo Switch 2 Pro Controller", "Nintendo Switch 2 Pro Controller Resident Evil Requiem Edition New", False),
    ("Apple AirPods Pro 2nd Generation", "Apple AirPods Pro 2nd Generation USB-C Left Earpiece Only", False),
    ("Apple AirPods Pro 2nd Generation", "Apple AirPods 2nd Generation", False),
    ("Apple AirPods 2nd Generation", "Apple AirPods Pro 2nd Generation", False),
])
def test_match_is_strict(title, comp, same):
    assert is_same_item(title, _comp(10, comp)) is same


def test_used_and_best_offer_sales_never_price_a_new_item():
    assert not is_same_item(TITLE, _comp(10, condition="Pre-owned"))
    assert not is_same_item(TITLE, _comp(10, condition="New · Best Offer (asking price)"))


def _run(app, monkeypatch, comps, ok=True, lead=None):
    async def fake(query, **kw):
        return comps, ok

    class Engine:
        calls = 0

        async def analyze_lead(self, lead, runtime):
            Engine.calls += 1
            return None

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fake)
    pool = app.state.worker_pool
    pool.fast_price = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    pool.research_engine = Engine()
    lead = lead or _lead()
    return asyncio.run(pool.process_lead(lead)), Engine.calls, lead, pool


def test_clear_winner_is_priced_with_no_ai(app, monkeypatch):
    deal, ai, _, pool = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate((100, 105, 110))])
    assert ai == 0 and deal.qualified and deal.avg_sold_price_gbp == 105 and deal.price_basis == "verified"
    assert deal.buy_url == "https://www.argos.co.uk/product/1" and "no AI" in deal.model_used
    assert pool.fast_price.stats["winners"] == 1


def test_clear_loser_costs_no_ai(app, monkeypatch):
    deal, ai, _, _ = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate((50, 52, 54))])
    assert ai == 0 and not deal.qualified


@pytest.mark.parametrize("comps,ok,reused", [
    ([], False, False),                                                  # eBay could not be read
    ([_comp(100, n=1), _comp(105, n=2)], True, True),                    # too few sales
    ([_comp(p, n=i) for i, p in enumerate((60, 100, 200))], True, True),  # prices all over the place
    ([_comp(p, n=i) for i, p in enumerate((400, 410, 420))], True, True),  # too good to be true
])
def test_anything_doubtful_goes_to_the_ai(app, monkeypatch, comps, ok, reused):
    deal, ai, lead, _ = _run(app, monkeypatch, comps, ok)
    assert deal is None and ai == 1 and bool(lead.sold_query) is reused


def test_multipacks_go_to_the_ai(app, monkeypatch):
    _, ai, _, _ = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate((100, 105, 110))], lead=_lead("3 x " + TITLE))
    assert ai == 1


def test_real_sales_are_remembered_for_two_weeks(app):
    from datetime import datetime, timedelta, timezone

    from app.models import Deal
    from app.services.product_memory import ProductMemory

    def add(basis, qualified):
        with app.state.session_factory() as db:
            db.query(Deal).delete()
            db.add(Deal(title=TITLE, buy_price_gbp=60, avg_sold_price_gbp=62, fee_amount_gbp=8, shipping_gbp=4.5,
                        net_profit_gbp=0, net_roi_pct=0, qualified=qualified, price_basis=basis,
                        ingested_at=datetime.now(timezone.utc) - timedelta(days=10)))
            db.commit()
        return ProductMemory(app.state.session_factory).knows(_lead().unified_text)

    assert add("verified", False) and add("verified", True)
    assert not add("ai_estimate", True) and not add("ai_estimate", False)


def test_one_odd_sale_cannot_veto_many_good_ones(app, monkeypatch):
    prices = (15, 95, 98, 100, 101, 102, 104, 105, 108, 260)
    deal, ai, _, _ = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate(prices)])
    assert ai == 0 and 95 <= deal.avg_sold_price_gbp <= 105


def test_many_sales_that_disagree_still_go_to_the_ai(app, monkeypatch):
    prices = (40, 45, 50, 60, 90, 110, 130, 140, 150)
    _, ai, _, _ = _run(app, monkeypatch, [_comp(p, n=i) for i, p in enumerate(prices)])
    assert ai == 1
