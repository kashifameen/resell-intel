"""The app must keep answering: 23 Dec, a slow "seen this before?" lookup froze it and most eBay lookups timed out."""

import asyncio
import time

from sqlalchemy import event

from app.models import Deal, SoldComp
from app.services.freeze_watch import FreezeWatch
from app.services.product_memory import ProductMemory


def _deal(i, title):
    return Deal(id=f"d{i}", title=title, brand="b", qualified=True, buy_price_gbp=50, avg_sold_price_gbp=90, net_profit_gbp=20,
                net_roi_pct=40, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=6.5, price_basis="verified", raw_text=f"Title: {title}",
                comps=[SoldComp(marketplace="eBay UK", price_gbp=90, title=title, url=f"https://www.ebay.co.uk/itm/{i}")])


def test_the_memory_lookup_does_not_load_every_deal_with_its_sales(app):
    factory = app.state.session_factory
    with factory() as db:
        db.add_all([_deal(i, f"Bose speaker model {i} black") for i in range(120)])
        db.commit()
    asked = []
    event.listen(app.state.engine, "before_cursor_execute", lambda c, cur, statement, *a: asked.append(statement.lower()))
    memory = ProductMemory(factory)
    assert memory.knows("Title: Bose speaker model 77 black") and not memory.knows("Title: Shark vacuum cleaner model 77 red")
    assert not any("sold_comps" in q for q in asked)
    asked.clear()
    assert memory.knows("Title: Bose speaker model 5 black")
    assert not any("select deals.id, deals.raw_text" in q for q in asked)  # names are worked out once per deal


def test_a_renamed_deal_is_recognised_by_its_new_name(app):
    factory = app.state.session_factory
    with factory() as db:
        db.add(_deal(1, "Bose speaker model 1 black"))
        db.commit()
    memory = ProductMemory(factory)
    assert not memory.knows("Title: Philips shaver model 9 blue")
    with factory() as db:
        db.get(Deal, "d1").title = "Philips shaver model 9 blue"
        db.commit()
    assert memory.knows("Title: Philips shaver model 9 blue")


def test_a_freeze_is_counted_and_named():
    async def go():
        watch = FreezeWatch()
        watch.start()
        await asyncio.sleep(0.3)
        assert watch.status()["freezes"] == 0
        time.sleep(2)  # something holding up the whole app
        await asyncio.sleep(0.3)
        status = watch.status()
        await watch.stop()
        return status

    status = asyncio.run(go())
    assert status["freezes"] == 1 and status["longest_s"] >= 1 and status["stuck_in"]
