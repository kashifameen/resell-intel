"""Held stock: what it is worth, only leftover searches, one alert when the target is met, and each user's own list."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.models import Deal, LedgerEntry, PortfolioPoint
from app.schemas import SoldCompItem
from app.services import ebay_uk, holdings
from app.services.holdings import HoldingsCheck, fees_for, held_entries, points, portfolio, query_for, target_price, unit_net
from app.services.payouts import EBAY_BUSINESS
from app.services.search_guard import HOLDINGS, SearchGuard
from app.services.worker import get_or_create_runtime_settings
from tests.conftest import register_user

EVENING = datetime(2026, 12, 23, 21, 30, tzinfo=timezone.utc)
ETB = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"


class Comps:
    """Stands in for the price service: how many searches nobody else needs, and what each one says."""

    def __init__(self, spare=30, enabled=True, paid_plan=True, paused=False):
        self.left, self.enabled, self.paid_plan, self.paused, self.asked, self.sales = spare, enabled, paid_plan, paused, [], {}

    def spare(self, for_shops=False):
        assert not for_shops
        return self.left

    async def sold_comps(self, query):
        self.asked.append(query)
        self.left -= 1
        return self.sales.get(query, [])


def _sales(title, *prices):
    return [SoldCompItem(marketplace="eBay UK", sold_date=(EVENING - timedelta(days=i + 1)).date().isoformat(), condition="Brand New", price_gbp=p, title=title,
                     url=f"https://www.ebay.co.uk/itm/{5000 + i}") for i, p in enumerate(prices)]


@pytest.fixture()
def held(app, client, monkeypatch, tmp_path):
    """The check with a clock at 21:30 UTC, a stand-in for the price service and a list of the alerts sent."""
    clock, told, comps = SimpleNamespace(now=EVENING), [], Comps()
    settings = app.state.settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "v.txt")})
    guard = SearchGuard(settings, app.state.session_factory)

    async def alert(user_id, title, body, sure, number=0):
        told.append((user_id, title, body, sure))
        return clock.sends if hasattr(clock, "sends") else True

    monkeypatch.setattr(ebay_uk, "COMPSAPI", comps)
    ebay_uk._SOLD_CACHE.clear()
    check = HoldingsCheck(settings, app.state.session_factory, comps, guard, alert=alert, now=lambda: clock.now,
                          runtime_for=lambda db, uid: get_or_create_runtime_settings(db, settings, uid))
    return SimpleNamespace(check=check, comps=comps, clock=clock, told=told, guard=guard, factory=app.state.session_factory)


def _hold(held, title=ETB, buy=55.0, qty=1, user_id=1, **kw):
    with held.factory() as db:
        e = LedgerEntry(user_id=user_id, title=title, quantity_bought=qty, actual_buy_gbp=buy, bought_at=EVENING - timedelta(days=30), **kw)
        db.add(e)
        db.commit()
        return e.id


def _entry(held, entry_id):
    with held.factory() as db:
        return db.get(LedgerEntry, entry_id)


# ---- the sums ----------------------------------------------------------------------------------------------------------
def test_the_target_from_a_roi_is_the_price_that_leaves_it_after_all_costs(app, client):
    with app.state.session_factory() as db:
        rt = get_or_create_runtime_settings(db, app.state.settings, 1)
        for platform in ("eBay UK Private Seller", EBAY_BUSINESS):
            e = LedgerEntry(user_id=1, title=ETB, quantity_bought=2, actual_buy_gbp=60, cashback_earned_gbp=10, target_roi_pct=40, target_exit_platform=platform)
            assert e.unit_cost_gbp == 55
            cfg = fees_for(e, rt)
            assert unit_net(e, target_price(e, cfg), cfg) == pytest.approx(55 * 0.4, abs=0.02)
        e.target_sell_gbp = 123.456
        assert target_price(e, cfg) == 123.46  # a price the user typed comes first
        e.target_sell_gbp = e.target_roi_pct = None
        assert target_price(e, cfg) is None


def test_the_portfolio_adds_up_and_unpriced_stock_counts_for_what_it_cost(app, client):
    with app.state.session_factory() as db:
        rt = get_or_create_runtime_settings(db, app.state.settings, 1)
        rows = [LedgerEntry(user_id=1, title=ETB, quantity_bought=3, actual_buy_gbp=50, value_gbp=90, value_confidence="high"),
                LedgerEntry(user_id=1, title="Something nobody sells", quantity_bought=2, actual_buy_gbp=20)]
        p = portfolio(db, 1, rt, rows, now=EVENING)
        first = p.rows[0]
        assert first.profit == round(first.unit_profit * 3, 2) and first.value == round(150 + first.profit, 2)
        assert p.units == 5 and p.unpriced_units == 2 and p.cost == 190 and p.value == round(first.value + 40, 2) and p.profit == first.profit
        assert p.roi_pct == round(first.profit / 150 * 100, 1)  # the unpriced line does not water it down
        assert portfolio(db, 1, rt, []).roi_pct is None


# ---- whose searches it may use -------------------------------------------------------------------------------------------
def test_searches_are_only_the_ones_left_over_late_in_the_day(held):
    check, comps = held.check, held.comps
    assert check.allowance() == 10  # at most ten a day
    comps.left = 8
    assert check.allowance() == 5  # and never the last three
    comps.left = 3
    assert check.allowance() == 0
    comps.left = 30
    held.clock.now = EVENING.replace(hour=20, minute=59)
    assert check.allowance() == 0
    held.clock.now = EVENING
    for change in ({"enabled": False}, {"paid_plan": False}, {"paused": True}):
        for k, v in change.items():
            setattr(comps, k, v)
        assert check.allowance() == 0, change
        comps.enabled, comps.paid_plan, comps.paused = True, True, False
    check.settings = check.settings.model_copy(update={"holdings_refresh_enabled": False})
    assert check.allowance() == 0


def test_the_leftovers_are_what_the_real_quota_calls_spare(app, held):
    """With the real quota: nothing is spare while only the 60% reserve and the shops' share remain."""
    from app.services.compsapi import CompsApi

    api = CompsApi(held.check.settings, now=lambda: EVENING)
    held.check.comps = api
    day = {"month": "2026-12", "quota": 5009, "day": "2026-12-23"}
    api._save({**api._load(), **day, "used": 0, "today": 0})
    budget = api.left_today()
    reserve = api.settings.search_reserve_share if hasattr(api, "settings") else held.check.settings.search_reserve_share
    assert reserve == pytest.approx(0.6) and budget > 100
    assert held.check.allowance() <= 10
    # live deals took so much today that only the reserve is left: held stock gets nothing, though searches remain
    api._save({**api._load(), **day, "used": budget, "today": budget - 5})
    assert api.left_today() > 0 and held.check.allowance() == 0


def test_ten_searches_a_day_at_most_and_not_counted_as_discords(held):
    before = held.guard.used_by("discord")
    for n in range(14):
        _hold(held, f"LEGO Icons Set 103{n:02d}")
    asyncio.run(held.check.tick())
    assert len(held.comps.asked) == 10 and all(q.startswith("lego 103") for q in held.comps.asked)
    asyncio.run(held.check.tick())
    assert len(held.comps.asked) == 10 and held.guard.used_by(HOLDINGS) == 10 and held.guard.used_by("discord") == before
    assert held.check.status()["searches_today"] == 10 and held.check.status()["waiting_for_a_search"] == 4


def test_one_search_covers_every_line_of_a_product_and_lasts_a_week(held):
    a, b = _hold(held), _hold(held, buy=48)
    query = query_for(_entry(held, a))[0]
    held.comps.sales[query] = _sales(f"{ETB} Sealed", 95, 96, 98, 99, 101, 104, 97, 100)
    asyncio.run(held.check.tick())
    assert held.comps.asked == [query]
    for i in (a, b):
        e = _entry(held, i)
        assert 95 <= e.value_low_gbp <= e.value_gbp <= e.value_high_gbp <= 104 and e.value_comps == 8 and e.value_confidence in ("high", "medium")
        assert e.valued_at is not None and e.value_sold_30d == 8
    held.clock.now = EVENING + timedelta(days=6)
    asyncio.run(held.check.tick())
    assert len(held.comps.asked) == 1
    held.clock.now = EVENING + timedelta(days=8)
    held.comps.left = 30
    assert set(held.check.due()) == {query} and {i for i, _ in held.check.due()[query]} == {a, b}


def test_other_products_sales_never_price_a_holding(held):
    i = _hold(held)
    query = query_for(_entry(held, i))[0]
    held.comps.sales[query] = _sales("Pokemon TCG Prismatic Evolutions Booster Bundle", 40, 42, 41) + _sales("Prismatic Evolutions ETB EMPTY BOX", 5, 6)
    asyncio.run(held.check.tick())
    e = _entry(held, i)
    assert e.value_gbp is None and e.value_note == holdings.NO_SALES and e.value_checked_at is not None
    assert held.check.due() == {}  # not asked again this week


def test_no_answer_waits_two_hours_and_stays_counted(held, monkeypatch):
    async def nothing(query):
        held.comps.asked.append(query)
        return None

    held.comps.sold_comps = nothing
    _hold(held), _hold(held, "LEGO Icons Optimus Prime 10302")
    asyncio.run(held.check.tick())
    asyncio.run(held.check.tick())
    assert len(held.comps.asked) == 1 and held.guard.used_by(HOLDINGS) == 1 and held.check.allowance() == 0


def test_what_cannot_be_searched_safely_says_why_and_costs_nothing(held):
    lego, light, short = _hold(held, "LEGO Marvel Daily Bugle"), _hold(held, "Light kit for LEGO 76178 Daily Bugle"), _hold(held, "Mystery box")
    asyncio.run(held.check.tick())
    assert held.comps.asked == []
    assert "set number is missing" in _entry(held, lego).value_note and "accessory" in _entry(held, light).value_note
    assert "too short" in _entry(held, short).value_note
    assert query_for(LedgerEntry(title="LEGO Marvel Daily Bugle", sku="76178"))[0] == "lego 76178"


def test_only_admins_stock_uses_paid_searches(app, held):
    register_user(app, "friend@example.com")
    _hold(held, user_id=2)
    asyncio.run(held.check.tick())
    assert held.comps.asked == []
    held.check.settings = held.check.settings.model_copy(update={"holdings_admins_only": False})
    asyncio.run(held.check.tick())
    assert len(held.comps.asked) == 1


# ---- prices the app already has ------------------------------------------------------------------------------------------
def _deal(held, deal_id="d1", title=ETB, price=99.0, when=EVENING - timedelta(hours=2), confidence="high", **kw):
    with held.factory() as db:
        db.add(Deal(id=deal_id, title=title, buy_price_gbp=55, avg_sold_price_gbp=price, fee_amount_gbp=0, shipping_gbp=4.5, net_profit_gbp=20, net_roi_pct=30,
                    qualified=True, value_low_gbp=price - 4, value_market_gbp=price, value_high_gbp=price + 5, price_confidence=confidence, comps_used=8,
                    ingested_at=when, sold_30d_count=12, **kw))
        db.commit()


def test_a_fresh_deal_for_the_same_product_prices_it_for_nothing(held):
    i = _hold(held)
    _deal(held)
    _deal(held, "d2", "Pokemon TCG Prismatic Evolutions Booster Bundle", 44)
    assert held.check.value_free() == 1
    e = _entry(held, i)
    assert (e.value_gbp, e.value_low_gbp, e.value_high_gbp, e.value_sold_30d, e.value_confidence) == (99, 95, 104, 12, "high")
    asyncio.run(held.check.tick())
    assert held.comps.asked == []  # nothing left to look up


def test_a_shaky_or_older_price_never_replaces_a_good_one_of_this_week(held):
    i = _hold(held)
    _deal(held, when=EVENING - timedelta(days=2))
    held.check.value_free()
    _deal(held, "d2", price=300, when=EVENING - timedelta(hours=1), confidence="low")
    _deal(held, "d3", price=70, when=EVENING - timedelta(days=4))
    held.check.value_free()
    assert _entry(held, i).value_gbp == 99


def test_someone_elses_private_deal_and_ai_guesses_are_not_used(app, held):
    register_user(app, "friend@example.com")
    i = _hold(held)
    _deal(held, owner_user_id=2)
    _deal(held, "d2", price=150, price_basis="ai_estimate")
    assert held.check.value_free() == 0 and _entry(held, i).value_gbp is None


# ---- alerts --------------------------------------------------------------------------------------------------------------
def _reprice(held, entry_id, price, confidence="high", note=""):
    with held.factory() as db:
        e = db.get(LedgerEntry, entry_id)
        e.value_gbp = e.value_low_gbp = e.value_market_gbp = e.value_high_gbp = price
        e.value_confidence, e.value_note, e.valued_at, e.value_comps = confidence, note, held.clock.now, 6
        held.check._mark_targets(db, [e])
        db.commit()
    asyncio.run(held.check._tell())


def test_one_alert_when_the_target_is_met_and_another_only_after_a_real_fall(held):
    i = _hold(held, target_sell_gbp=100, qty=2)
    _reprice(held, i, 95)
    assert held.told == []
    _reprice(held, i, 101)
    user_id, title, body, sure = held.told[0]
    assert user_id == 1 and title == f"Time to sell: {ETB}" and sure and "£101.00" in body and "£100.00" in body and "all 2" in body
    for price in (103, 99, 102, 98, 101):  # wobbling round the target is not news
        _reprice(held, i, price)
    assert len(held.told) == 1
    _reprice(held, i, 90)
    _reprice(held, i, 105)
    assert len(held.told) == 2


def test_a_low_confidence_price_says_so_with_the_reason(held):
    i = _hold(held, target_roi_pct=20)
    _reprice(held, i, 140, "low", "only 1 sold price")
    _, title, body, sure = held.told[0]
    assert not sure and title.startswith("Check first") and "Low confidence: only 1 sold price" in body


def test_no_alert_at_night_and_one_that_failed_is_tried_again(held):
    held.clock.now = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)
    i = _hold(held, target_sell_gbp=80)
    _reprice(held, i, 90)
    assert held.told == []
    held.clock.now, held.clock.sends = datetime(2026, 12, 24, 8, 5, tzinfo=timezone.utc), False
    asyncio.run(held.check._tell())
    held.clock.sends = True
    asyncio.run(held.check._tell())
    asyncio.run(held.check._tell())
    assert len(held.told) == 2 and _entry(held, i).target_told_at is not None


def test_sold_stock_is_never_alerted_or_searched(held):
    i = _hold(held, target_sell_gbp=80, sold_at=EVENING, actual_sell_gbp=100)
    asyncio.run(held.check.tick())
    assert held.comps.asked == [] and held.told == []
    with held.factory() as db:
        assert held_entries(db) == [] and db.get(LedgerEntry, i).value_gbp is None


# ---- the chart -------------------------------------------------------------------------------------------------------------
def test_one_point_a_day_and_a_last_one_at_zero(held):
    i = _hold(held, qty=2)
    _reprice(held, i, 100)
    held.check.draw(), held.check.draw()
    held.clock.now += timedelta(days=1)
    _reprice(held, i, 110)
    held.check.draw()
    with held.factory() as db:
        db.get(LedgerEntry, i).sold_at, db.get(LedgerEntry, i).actual_sell_gbp = held.clock.now, 110
        db.commit()
    held.clock.now += timedelta(days=1)
    held.check.draw(), held.check.draw()
    held.clock.now += timedelta(days=1)
    held.check.draw()
    with held.factory() as db:
        got = points(db, 1, days=4000)
        assert [p["units"] for p in got] == [2, 2, 0] and got[1]["value"] > got[0]["value"] > got[0]["cost"] and got[2]["cost"] == 0


# ---- the page --------------------------------------------------------------------------------------------------------------
def test_adding_editing_and_seeing_your_own_stock(app, client):
    with app.state.session_factory() as db:
        db.add(Deal(id="d1", title=ETB, buy_price_gbp=55, avg_sold_price_gbp=99, fee_amount_gbp=0, shipping_gbp=4.5, net_profit_gbp=20, net_roi_pct=30, qualified=True,
                    value_low_gbp=95, value_market_gbp=99, value_high_gbp=104, price_confidence="high", comps_used=8, ingested_at=datetime.now(timezone.utc)))
        db.commit()
    assert "Nothing held right now" in client.get("/holdings").text
    r = client.post("/holdings", data={"title": f"  {ETB} ", "actual_buy_gbp": "£1,055.50", "quantity_bought": "3", "bought_at": "2026-11-02", "target_roi_pct": "40%"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/holdings#holding-1"
    with app.state.session_factory() as db:
        e = db.get(LedgerEntry, 1)
        assert (e.title, e.actual_buy_gbp, e.quantity_bought, e.target_roi_pct, e.value_gbp) == (ETB, 1055.5, 3, 40, 99) and e.bought_at.date() == date(2026, 11, 2)
    client.post("/holdings/1", data={"title": ETB, "actual_buy_gbp": "55", "quantity_bought": "2", "bought_at": "2026-11-02", "target_sell_gbp": "95", "target_roi_pct": "40"})
    page = client.get("/holdings").text
    assert "At your target" in page and "data-at-target" in page and "/listing/ledger/1" in page and "2 × £55.00" in page
    with app.state.session_factory() as db:
        e = db.get(LedgerEntry, 1)
        assert e.target_sell_gbp == 95 and e.target_roi_pct is None and e.target_told_at is not None  # they are looking at it: no alert too
    client.post("/holdings/1", data={"title": "LEGO Icons Optimus Prime 10302", "target_sell_gbp": ""})
    with app.state.session_factory() as db:
        e = db.get(LedgerEntry, 1)
        assert e.value_gbp is None and e.valued_at is None and e.target_sell_gbp is None and e.actual_buy_gbp == 55  # another product: the old price is gone


@pytest.mark.parametrize("data", [
    {"title": "ab", "actual_buy_gbp": "5"}, {"title": "Thing one", "actual_buy_gbp": ""}, {"title": "Thing one", "actual_buy_gbp": "nan"},
    {"title": "Thing one", "actual_buy_gbp": "inf"}, {"title": "Thing one", "actual_buy_gbp": "-5"}, {"title": "Thing one", "actual_buy_gbp": "5", "quantity_bought": "0"},
    {"title": "Thing one", "actual_buy_gbp": "5", "quantity_bought": "1.5"}, {"title": "Thing one", "actual_buy_gbp": "5", "bought_at": "2099-01-01"},
    {"title": "Thing one", "actual_buy_gbp": "5", "bought_at": "soon"}, {"title": "Thing one", "actual_buy_gbp": "1e9"},
])
def test_nonsense_is_refused_and_nothing_is_saved(app, client, data):
    assert client.post("/holdings", data=data).status_code in (400, 422)
    with app.state.session_factory() as db:
        assert db.query(LedgerEntry).count() == 0


def test_holdings_are_private(app, client, anon_client):
    client.post("/holdings", data={"title": "LEGO Icons Optimus Prime 10302", "actual_buy_gbp": "120"})
    other = register_user(app, "other@example.com")
    assert "10302" not in other.get("/holdings").text
    assert other.post("/holdings/1", data={"actual_buy_gbp": "1"}).status_code == 404
    assert anon_client.get("/holdings", follow_redirects=False).status_code in (302, 303)
    assert anon_client.post("/holdings", data={"title": "Thing one", "actual_buy_gbp": "1"}, follow_redirects=False).status_code in (302, 303)
    status = client.get("/health").json()["holdings"]
    assert "10302" not in str(status) and "120" not in str(status) and status["enabled"] is True


def test_an_older_database_gains_the_new_columns(tmp_path, test_settings):
    from sqlalchemy import create_engine, inspect

    from app.database import init_db
    from app.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    new = [c.name for c in LedgerEntry.__table__.columns if c.name.startswith(("value", "target_", "sale_", "split_")) and c.name != "target_exit_platform"]
    assert len(new) == 19
    with engine.begin() as c:
        for table in ("portfolio_points", "ledger_expenses", "retailer_discounts"):
            c.execute(text(f"DROP TABLE {table}"))
        c.execute(text("ALTER TABLE app_settings DROP COLUMN high_priority_on_stacked"))
        for name in new:
            c.execute(text(f"ALTER TABLE ledger_entries DROP COLUMN {name}"))
        c.execute(text("INSERT INTO ledger_entries (user_id, title, created_at, bought_at, quantity_bought, actual_buy_gbp, retailer, sku, target_exit_platform, cashback_earned_gbp, order_number, source) "
                       "VALUES (1, 'Kept', '2026-11-01 00:00:00', '2026-11-01 00:00:00', 1, 10, '', '', '', 0, '', 'manual')"))
    init_db(engine, test_settings)
    assert set(new) <= {c["name"] for c in inspect(engine).get_columns("ledger_entries")} and inspect(engine).has_table(PortfolioPoint.__tablename__)
    assert inspect(engine).has_table("ledger_expenses") and inspect(engine).has_table("retailer_discounts")
    assert "high_priority_on_stacked" in {c["name"] for c in inspect(engine).get_columns("app_settings")}
    with engine.begin() as c:
        assert c.execute(text("SELECT title, value_gbp FROM ledger_entries")).one() == ("Kept", None)


def test_one_members_impossible_price_or_broken_alert_stops_nobody_else(app, held):
    register_user(app, "friend@example.com")
    bad, good = _hold(held, user_id=2, title="LEGO 10311 Orchid", buy=float("inf")), _hold(held, user_id=1)
    _reprice(held, bad, 500.0), _reprice(held, good, 500.0)
    with app.state.session_factory() as db:
        for e in db.execute(select(LedgerEntry)).scalars():
            e.target_hit_at, e.target_told_at, e.target_roi_pct = held.check._now(), None, 10.0
        db.commit()
    told = []

    async def alert(user_id, *_):
        if user_id == 2:
            raise RuntimeError("their topic is broken")
        told.append(user_id)
        return True

    held.check.alert = alert
    asyncio.run(held.check._tell())
    held.check.draw()
    assert told == [1]
    with app.state.session_factory() as db:
        assert set(db.execute(select(PortfolioPoint.user_id)).scalars()) == {1}
