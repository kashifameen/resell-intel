"""Paid eBay searches go where the wins are, and a slow seller is never HIGH PRIORITY (user, 23 Dec)."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import AppSettings, Deal, SearchMiss, SoldComp
from app.schemas import NormalizedLead, SoldCompItem
from app.services import alert_tier as tiers
from app.services import ebay_uk, fast_price
from app.services.channel_picker import is_priority_channel, set_priority_channels
from app.services.compsapi import read_sale
from app.services.notifier import build_deal_alert
from app.services.sales_speed import backfill, rating, sales_line, sold_in_30_days
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED, SearchGuard, read_caps
from conftest import login

CAPPED, WEAK = "🏷️┇70-90-discount", "🏷️┇50-70-discount"
KETTLE, ETB = "Brabantia Cordless Kettle Matt Black", "Pokemon Prismatic Evolutions Elite Trainer Box"


@pytest.fixture()
def guard(app, monkeypatch):
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(has_spare=lambda: guard.spare, left_today=lambda: 300, day_total=lambda: 400, on_pace=lambda: guard.pace,
                                                             paid_plan=True))
    clock = SimpleNamespace(now=datetime(2026, 12, 23, 12, tzinfo=timezone.utc).timestamp())
    ebay_uk.COMPSAPI.spare = lambda **_: 9 if guard.spare else 0
    guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name, lambda: clock.now)
    guard.spare, guard.pace, guard.clock = True, 50, clock
    return guard


# ------------------------------------------------------------------------------------------------ who may search
def test_the_zero_win_channel_is_held_to_two_an_hour_whatever_it_posts(guard, app):
    assert read_caps(app.state.settings.channel_search_caps) == {
        "70-90-discount": 2,
        "restock-oos-monitor": 0,
        "ps-direct-uk-online": 0,
        "ebay-tcg-new-listings": 2,
    }
    assert [guard.spend(CAPPED, t) for t in (KETTLE, ETB, ETB, KETTLE)] == ["", "", OVER_CAP, OVER_CAP]
    # an update must not hand it a fresh hour
    again = SearchGuard(app.state.settings, app.state.session_factory, clock=lambda: guard.clock.now)
    assert again.spend(CAPPED, ETB) == OVER_CAP and again.status()["today_by_channel"] == {"70-90-discount": 2}
    guard.clock.now += 3601
    assert guard.spend(CAPPED, KETTLE) == "" and guard.spend(CAPPED, KETTLE, second=True) == OVER_CAP


def test_a_burst_cannot_use_up_the_day(guard):
    assert [guard.spend(WEAK, KETTLE) for _ in range(12)].count("") == 10
    assert [guard.spend("proven-1", KETTLE) for _ in range(45)].count("") == 40


def test_most_of_the_day_is_kept_for_winning_channels_and_products(guard):
    guard.spare = False
    assert guard.spend(WEAK, KETTLE) == RESERVED
    assert guard.spend(WEAK, ETB) == "" and guard.spend("proven-1", KETTLE) == ""


def test_the_reserve_is_sixty_percent(test_settings, tmp_path):
    from app.services.compsapi import CompsApi

    api = CompsApi(test_settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "v.txt")}),
                   now=lambda: datetime(2027, 1, 21, 12, tzinfo=timezone.utc))  # last day: all that is left is today's
    for today, spare in ((390, True), (410, False)):
        api._save({**api._load(), "quota": 1000, "used": today, "today": today})
        assert api.left_today() == 1000 - today and api.has_spare() is spare


def test_a_paid_quota_is_spread_until_its_billing_date(test_settings, tmp_path):
    """It renews on the billing date, not on the 1st: 4,100 searches were about to be spent in nine days (23 Dec)."""
    from app.services.compsapi import CompsApi

    clock = SimpleNamespace(now=datetime(2026, 12, 23, 1, tzinfo=timezone.utc))
    settings = test_settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "v.txt")})
    api = CompsApi(settings, now=lambda: clock.now)
    # as the older version left it, 340 searches into the day
    api.path.write_text('{"month": "2026-12", "quota": 5009, "used": 909, "day": "2026-12-23", "today": 340}')
    assert api.paid_plan and api.renews() == date(2027, 1, 22) and api.left_today() == 4100 // 30
    api._save({**api._load(), "used": 4309})  # 700 left on 31 December
    clock.now = datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc)
    assert api.status()["left"] == 700 and api.left_today() == 700 // 21 and api.paid_plan  # still the paid plan
    clock.now = datetime(2027, 1, 22, 9, tzinfo=timezone.utc)
    assert api.renews() == date(2027, 2, 22)
    api._save({**api._load(), "quota": 5700, "used": 700})  # their figures after it renews
    assert api.left_today() == 5000 // 31


def test_a_free_key_still_starts_again_on_the_first(test_settings, tmp_path):
    from app.services.compsapi import CompsApi

    settings = test_settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "v.txt")})
    api = CompsApi(settings, now=lambda: datetime(2027, 1, 1, 9, tzinfo=timezone.utc))
    api.path.write_text('{"month": "2026-12", "quota": 100, "used": 100, "day": "2026-12-31", "today": 9}')
    assert not api.paid_plan and api.renews() == date(2027, 2, 1) and api.status()["left"] == 100


# ------------------------------------------------------------------------------------------------ dead ends
def test_dead_ends_last_a_week_or_a_day_for_products_that_gain_sales(guard, app):
    def days(product):
        with app.state.session_factory() as db:
            return round((db.get(SearchMiss, guard._key(product)).until.replace(tzinfo=timezone.utc)
                          - datetime.now(timezone.utc)).total_seconds() / 86400)

    guard.remember_dead_end("kettle", WEAK, KETTLE)
    guard.remember_dead_end("etb", WEAK, ETB)
    guard.remember_dead_end("held back", WEAK, KETTLE, thorough=False)
    assert (days("kettle"), days("etb"), days("held back")) == (7, 1, 1)
    assert guard.is_dead_end("kettle") and not guard.is_dead_end("toaster")
    with app.state.session_factory() as db:
        db.get(SearchMiss, guard._key("kettle")).until = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert not guard.is_dead_end("kettle")


def _lead(title, price, n, channel=WEAK):
    url = f"https://www.argos.co.uk/product/{n}"
    return NormalizedLead(guild_name="G", channel_name=channel, channel_id="1", timestamp="", urls=[url], item_fingerprint="f",
                          unified_text=f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £{price}", dedup_hash=f"h{n}")


def _price(app, monkeypatch, guard, lead, sales):
    asked = []

    async def fetch(query, **_):
        asked.append(query)
        return sales, True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    fast = fast_price.FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    fast.guard = guard
    runtime = AppSettings(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)
    return asyncio.run(fast.price(lead, runtime)), len(asked)


def _sale(price, day, title=KETTLE, units=1, n=0):
    return SoldCompItem(price_gbp=price, title=title, sold_date=day, units=units, url=f"https://www.ebay.co.uk/itm/12345678{n:04d}")


def test_a_product_without_usable_sales_is_not_searched_twice(app, monkeypatch, guard):
    first = _lead(KETTLE, 30, 1)
    assert _price(app, monkeypatch, guard, first, [])[1] >= 1 and first.not_priced == "not_priced_few_matches"
    repeat = _lead(KETTLE, 28, 2, "other-channel")
    assert _price(app, monkeypatch, guard, repeat, []) == (None, 0) and repeat.not_priced == DEAD_END


def test_a_big_price_drop_reopens_a_dead_end(app, monkeypatch, guard):
    one = [_sale(60, "2026-12-20")]
    lead = _lead(KETTLE, 55, 1)
    _price(app, monkeypatch, guard, lead, one)
    assert lead.no_profit  # even the one sale made nothing at £55
    assert _price(app, monkeypatch, guard, _lead(KETTLE, 50, 2), one)[1] == 0
    assert _price(app, monkeypatch, guard, _lead(KETTLE, 20, 3), one)[1] >= 1


def test_a_capped_post_waits_for_the_hourly_check_and_is_logged(app, monkeypatch, guard):
    pool, kept, logged = app.state.worker_pool, [], []
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled = False, True
    pool.settings = pool.fast_price.settings = app.state.settings
    pool.fast_price.guard = guard
    monkeypatch.setattr(pool, "_leave_for_claude", kept.append)
    monkeypatch.setattr(pool.blocked, "add", lambda channel, reason, *a: logged.append(reason))

    async def nothing(query, **_):
        return [], True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", nothing)
    names = ("Brabantia Cordless Kettle Black", "Tefal Fast Boil Toaster", "Bosch Hand Blender White")
    for n, name in enumerate(names):
        asyncio.run(pool.process_lead(_lead(name, 30, n, CAPPED)))
    assert logged == ["not_priced_few_matches", "not_priced_few_matches", OVER_CAP] and len(kept) == 3
    asyncio.run(pool.process_lead(_lead(names[0], 29, 9, CAPPED)))
    assert logged[-1] == DEAD_END and len(kept) == 3  # the hourly check already had it


# ------------------------------------------------------------------------------------------------ sales speed
def test_sales_are_counted_over_thirty_days():
    today = date(2026, 12, 23)
    sales = [_sale(50, "2026-12-20"), _sale(50, "2026-11-23"), _sale(50, "2026-11-22"), _sale(50, "18 Dec 2026")]
    assert sold_in_30_days(sales, today) == 3
    assert sold_in_30_days([_sale(50, "2026-12-20", units=30)], today) == 10  # 30 copies over 90 days
    assert sold_in_30_days([_sale(50, "Recent")], today) is None and sold_in_30_days([], today) is None
    assert [rating(n) for n in (None, 0, 2, 3, 9, 10)] == ["", "slow", "slow", "steady", "steady", "fast"]
    row = {"item_id": "123456789012", "native_price": 10, "native_currency": "GBP"}
    assert read_sale({**row, "units_sold": 4}).units == 4 and read_sale(row).units == 1


def _deal(**extra):
    day = datetime.now(timezone.utc).date()
    fields = dict(id="s1", channel_name="proven-1", title=KETTLE, retailer="Argos", buy_url="https://www.argos.co.uk/product/1",
                  buy_price_gbp=40.0, avg_sold_price_gbp=110.0, fee_amount_gbp=14.3, net_profit_gbp=50.0, net_roi_pct=125.0, qualified=True,
                  also_at_json="[]", stock_urgency="", link_status="unchecked", raw_text="",
                  comps=[SoldComp(price_gbp=p, title=KETTLE, sold_date=(day - timedelta(days=i)).isoformat())
                         for i, p in enumerate((113.75, 110.0, 105.0))])
    return Deal(**{**fields, **extra})


def test_a_slow_seller_is_never_high_priority():
    assert tiers.alert_tier(_deal(sold_30d_count=14)).name == tiers.HIGH
    assert tiers.alert_tier(_deal()).name == tiers.HIGH  # unknown is not slow
    slow = tiers.alert_tier(_deal(sold_30d_count=2, stock_urgency="Restock"))
    assert slow.name == tiers.WATCH and slow.reasons[0] == "slow seller: 2 sold in 30 days"


def test_the_alert_gives_the_median_and_how_many_sold():
    text = "\n".join(build_deal_alert(_deal(sold_30d_count=14), "https://x/r").lines)
    assert "eBay median £110.00 · 14 sold in 30 days (fast seller) · last £113.75 on " in text
    assert sales_line(_deal(sold_30d_count=60)).split(" · ")[1] == "60+ sold in 30 days (fast seller)"
    assert sales_line(_deal()).startswith("Last sold £113.75")  # not counted: the old line


def test_a_priced_deal_stores_its_speed(app, monkeypatch, guard):
    day = datetime.now(timezone.utc).date()
    sales = [_sale(100 + i, (day - timedelta(days=i * 20)).isoformat(), n=i) for i in range(4)]
    analysis, _ = _price(app, monkeypatch, guard, _lead(KETTLE, 40, 1), sales)
    assert analysis.research.sold_30d_count == 2 and "2 sold in 30 days: slow seller" in analysis.research.sell_through_velocity


def test_deals_priced_before_this_get_a_speed(app):
    with app.state.session_factory() as db:
        db.add(_deal(ingested_at=datetime.now(timezone.utc), model_used="eBay UK sold listings (fast check, no AI)"))
        db.add(_deal(id="s2", ingested_at=datetime.now(timezone.utc), model_used="Claude"))
        db.commit()
    assert backfill(app.state.session_factory) == 1 and backfill(app.state.session_factory) == 0
    with app.state.session_factory() as db:
        assert db.get(Deal, "s1").sold_30d_count == 3 and db.get(Deal, "s2").sold_30d_count is None


@pytest.mark.parametrize("found,urgency,count", [(2, "", 2), (0, "", None), (2, "Hot list", None)])
def test_an_uncounted_winner_is_counted_before_its_alert(app, monkeypatch, found, urgency, count):
    from app.services.market_check import MarketCheck

    async def sold(query, **_):
        return [_sale(100, datetime.now(timezone.utc).date().isoformat(), n=i) for i in range(found)], True

    async def fetch(*a, **k):
        return {"items": []}

    monkeypatch.setattr(ebay_uk, "fetch_ebay_uk_sold_comps_checked", sold)
    api = SimpleNamespace(paid_plan=True, left_today=lambda: 50, fetch=fetch)
    with app.state.session_factory() as db:
        db.add(_deal(stock_urgency=urgency))
        db.commit()
        deal = db.get(Deal, "s1")
        _ = deal.comps
    deal = asyncio.run(MarketCheck(api, app.state.settings, app.state.session_factory).enrich(deal))
    assert deal.sold_30d_count == count


# ------------------------------------------------------------------------------------------------ settings and channels
def test_no_channel_is_a_priority_pick_any_more(app):
    set_priority_channels(app.state.settings.priority_channels)
    assert not is_priority_channel("⚡┇restock-oos-monitor")
    assert not app.state.channel_picker.is_proven("⚡┇restock-oos-monitor")


def test_settings_show_the_searches_left(app, client, monkeypatch):
    monkeypatch.setattr(app.state.comps_api, "status", lambda: {
        "enabled": True, "month_used": 905, "month_quota": 5009, "left": 4104, "left_today": 137,
        "renews_text": "22 January", "last_error": None})
    monkeypatch.setattr(app.state.search_guard, "status", lambda: {
        "today_by_channel": {"70-90-discount": 2}, "fixed_caps": {"70-90-discount": 2}})
    login(client)
    page = client.get("/settings").text
    assert "4,104" in page and "renew around 22 January" in page and "137" in page
    assert "#70-90-discount (max 2 an hour)" in page


def test_the_card_and_report_show_the_speed(app, client):
    with app.state.session_factory() as db:
        db.add(_deal(sold_30d_count=1, ingested_at=datetime.now(timezone.utc)))
        db.commit()
    login(client)
    assert 'data-speed="slow"' in client.get("/").text and "1 sold in 30 days" in client.get("/reports/s1").text
