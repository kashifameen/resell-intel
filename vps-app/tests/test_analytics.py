"""What each paid search bought, the channel table, when drops land, and the what-if replay (user, 23 Dec: phase 4)."""

import asyncio
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import AppSettings, BlockedPost, Deal, LedgerEntry, MutedProduct, SearchEvent, SoldComp
from app.schemas import NormalizedLead, SoldCompItem
from app.services import analytics as an
from app.services import ebay_uk, fast_price
from app.services.analytics import Check, History, Priced, Rules, channels, compare, heatmap, load, replay
from app.services.mutes import key_of
from app.services.search_guard import OVER_CAP, RESERVED, SearchGuard, bucket
from app.services.search_log import REFUSED_A_DAY, SearchLog
from app.services.shop_list import _BUCKETS, SHOP_KINDS
from conftest import login, register_user

NOW = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)
WEAK, STRONG = "50-70-discount", "online-flips"
KETTLE = "Brabantia Cordless Kettle Matt Black"
TODAY = Rules(min_profit=15, min_roi=25)


def ago(**k):
    return NOW - timedelta(**k)


_ids = iter(range(10_000))


def deal(net=30.0, roi=60.0, sold=12, score=80, won=True, solid=True, is_new=False, box=False, replayable=True, at=None):
    return Priced(f"d{next(_ids)}", "Thing", net, roi, sold, is_new, score, box, replayable, won, solid, (at or ago(days=1)).astimezone(an.UK))


def check(at, channel=WEAK, searches=1, d=None, outcome=None, **k):
    return Check(at, channel, searches, outcome or ("won" if d and d.won else "priced" if d else "no_price"), deal=d, title=k.pop("title", d.title if d else "x"), **k)


def history(*checks, **k):
    return History(ago(days=30), sorted(checks, key=lambda c: c.at), counted_from=ago(days=30), **k)


# ------------------------------------------------------------------------------------------------ the replay
def test_the_numbers_of_a_replay_are_the_ones_worked_out_by_hand():
    good, thin, slow = deal(net=40), deal(net=16, roi=30), deal(net=50, sold=2, solid=False)
    h = history(check(ago(hours=9), d=good, look=2), check(ago(hours=8), d=thin, look=2), check(ago(hours=7), d=slow, look=2), check(ago(hours=6)), check(ago(hours=5), searches=2))
    now = replay(h, TODAY)
    assert (len(now.alerts), now.proven, now.used, now.saved) == (3, 2, 12, 0)
    # a higher bar saves only the last looks at what is no longer a win: the search itself is what tells its price
    higher = replay(h, Rules(min_profit=20, min_roi=25))
    assert (len(higher.alerts), higher.proven, higher.saved) == (2, 1, 2)
    quick = replay(h, Rules(min_profit=15, min_roi=25, min_speed=3))
    assert (len(quick.alerts), quick.proven, quick.saved) == (2, 2, 2) and quick.average == 28.0


def test_an_hourly_limit_leaves_out_what_came_after_it():
    minutes = [0, 10, 20, 59, 61]
    h = history(*(check(ago(minutes=100 - m), d=deal(), look=2) for m in minutes))
    two = replay(h, Rules(min_profit=15, min_roi=25, cap_other=2))
    # 0 and 10 go through, 20 and 59 are over the limit, at 61 the first is more than an hour old
    assert (len(two.alerts), two.not_searched, two.missed_wins, two.saved) == (3, 2, 2, 6)
    assert len(replay(h, Rules(min_profit=15, min_roi=25, cap_other=0)).alerts) == 0


def test_proven_channels_shops_and_single_channels_have_limits_of_their_own():
    h = history(*(check(ago(minutes=50 - n), STRONG, favoured=True, d=deal()) for n in range(6)), *(check(ago(minutes=50 - n), WEAK, d=deal()) for n in range(6)),
                *(check(ago(minutes=50 - n), "shop-smyths", d=deal()) for n in range(6)), unproven_shops={"shop-smyths"})
    out = replay(h, Rules(min_profit=15, min_roi=25, cap_proven=5, cap_other=4, shop_cap=3))
    assert [sum(c.channel == name for c in out.alerts) for name in (STRONG, WEAK, "shop-smyths")] == [5, 4, 3]
    out = replay(h, Rules(min_profit=15, min_roi=25, cap_proven=5, cap_other=4, shop_cap=3, fixed=((WEAK, 1), (STRONG, 0))))
    assert [sum(c.channel == name for c in out.alerts) for name in (STRONG, WEAK, "shop-smyths")] == [0, 1, 3]


def test_a_refused_post_is_only_searched_where_the_limit_is_raised_and_nothing_is_made_up_about_it():
    h = history(check(ago(minutes=30), searches=0, outcome="refused", reason=OVER_CAP), check(ago(minutes=20), searches=0, outcome="refused", reason=RESERVED))
    assert replay(h, TODAY).used == 0  # it was refused under these very limits
    more = replay(h, Rules(min_profit=15, min_roi=25, cap_other=20), TODAY)
    assert (more.more_searched, more.saved, len(more.alerts)) == (1, -1, 0)  # the day's reserve is not a limit an hour


def test_a_deal_that_did_not_clear_the_bar_then_needs_its_last_look():
    h = history(check(ago(hours=3), d=deal(net=12, roi=40, won=False)))
    lower = replay(h, Rules(min_profit=10, min_roi=25))
    assert len(lower.alerts) == 1 and lower.saved == -2


def test_a_restock_needs_its_own_search_when_the_first_one_was_never_made():
    h = history(check(ago(minutes=200)), check(ago(minutes=199), d=deal(), title="Etb"), check(ago(minutes=90), searches=0, d=deal(), title="ETB", reused=True),
                check(ago(minutes=80), searches=0, d=deal(), title="ETB", reused=True))
    assert replay(h, TODAY).used == 2
    out = replay(h, Rules(min_profit=15, min_roi=25, cap_other=1))
    assert (len(out.alerts), out.not_searched, out.used, out.saved) == (2, 1, 2, 0)


def test_speed_confidence_boxes_and_hidden_deals():
    def alerts(d, **k):
        return len(replay(history(check(ago(hours=1), d=d)), Rules(**{"min_profit": 15, "min_roi": 25, **k})).alerts)

    assert alerts(deal(sold=None)) == 1 and alerts(deal(sold=None), min_speed=1) == 0 and alerts(deal(sold=1, is_new=True), min_speed=10) == 1
    assert replay(history(check(ago(hours=1), d=deal(sold=None))), Rules(15, 25, min_speed=1)).no_count == 1
    assert alerts(deal(score=59), min_confidence=60) == 0 and alerts(deal(score=60), min_confidence=60) == 1
    assert alerts(deal(roi=12, box=True), box_roi=8) == 1 and alerts(deal(roi=12), box_roi=8) == 0 and alerts(deal(roi=12, box=True), box_roi=8, min_roi=5) == 1
    assert alerts(deal(net=500, won=False, replayable=False), min_profit=0, min_roi=0) == 0  # taken off for another reason: never comes back


def test_the_comparison_names_the_best_that_come_and_go():
    big, small, near = deal(net=90), deal(net=17), deal(net=12, won=False)
    h = history(*(check(ago(hours=n + 1), d=d) for n, d in enumerate((big, small, near))))
    up = compare(h, Rules(20, 25), TODAY)
    assert [c.deal.id for c in up["lost"]] == [small.id] and not up["gained"] and up["lost_count"] == 1
    down = compare(h, Rules(10, 25), TODAY)
    assert [c.deal.id for c in down["gained"]] == [near.id] and not down["lost"] and not down["same"] and compare(h, TODAY, TODAY)["same"]


def test_with_no_limits_and_no_bar_a_replay_uses_exactly_what_was_used():
    import random

    rnd = random.Random(7)
    checks = []
    for _ in range(800):
        d = deal(net=rnd.uniform(1, 90), roi=rnd.uniform(1, 90)) if rnd.random() < .5 else None
        checks.append(check(ago(minutes=rnd.uniform(1, 40_000)), rnd.choice([WEAK, STRONG]), rnd.choice([1, 2]), d, look=2 if d else 0))
    h = history(*checks)
    free = replay(h, Rules(0, 0, cap_proven=10**6, cap_other=10**6))
    assert free.saved == 0 and len(free.alerts) == sum(c.deal is not None for c in checks) and free.used == free.really_used == sum(c.searches + c.look for c in checks)
    caps = [replay(h, Rules(0, 0, cap_other=n)) for n in range(0, 6)]
    assert [c.used for c in caps] == sorted(c.used for c in caps) and caps[0].used == 0  # a higher limit never uses fewer
    for bar in (0, 20, 50, 100):
        out = replay(h, Rules(bar, 0, cap_other=10**6))
        assert out.used == sum(c.searches for c in checks) + 2 * len(out.alerts) and all(c.deal.net >= bar for c in out.alerts)


# ------------------------------------------------------------------------------------------------ channels and the week
def test_the_channel_table():
    h = history(check(ago(hours=5), STRONG, d=deal(net=40), look=2), check(ago(hours=4), STRONG), check(ago(hours=3), STRONG, searches=0, d=deal(net=60)),
                check(ago(hours=2), WEAK, searches=2), check(ago(hours=1), WEAK, d=deal(net=2, won=False)), check(ago(hours=1), WEAK, searches=0, outcome="refused", reason=OVER_CAP),
                check(ago(hours=1), "holdings-check", outcome="holding"))
    total, rows = channels(h)
    strong, weak, held = (next(r for r in rows if r.name == name) for name in (STRONG, WEAK, "holdings-check"))
    assert rows[0] is strong and (strong.searches, strong.wins, strong.free_wins, strong.per_100, strong.dead_share, strong.average) == (4, 2, 1, 25.0, 50.0, 50.0)
    assert (weak.searches, weak.wins, weak.per_100, weak.dead_share, weak.average, weak.refused) == (3, 0, 0.0, 50.0, None, 1)
    assert (held.searches, held.dead_share, held.label) == (1, None, "Your own stock, priced again")
    assert (total.searches, total.wins, total.per_100, total.dead_share) == (8, 2, 12.5, 50.0)


def test_channels_are_only_judged_from_the_day_dead_ends_were_kept():
    h = history(check(ago(days=20), d=deal()), check(ago(days=2)))
    h.counted_from = ago(days=10)
    total, _ = channels(h)
    assert (total.searches, total.wins, total.dead_share) == (1, 0, 100.0) and not h.complete


def test_drops_are_placed_in_uk_time():
    summer, winter = datetime(2026, 7, 6, 23, 30, tzinfo=timezone.utc), datetime(2026, 12, 21, 9, 5, tzinfo=timezone.utc)
    heat = heatmap(history(check(summer, d=deal(net=20, at=summer)), check(winter, d=deal(net=30, at=winter)), check(winter, d=deal(net=50, at=winter)), check(winter, d=deal(won=False, at=winter))))
    assert heat["cells"][1][0] == {"n": 1, "profit": 20.0}  # 23:30 UTC on a Monday in July is half past midnight on Tuesday
    assert heat["cells"][0][9] == {"n": 2, "profit": 80.0} and heat["total"] == 3 and heat["max"] == 2
    assert heat["best"][0] == {"day": "Mon", "hour": 9, "n": 2, "profit": 80.0}


# ------------------------------------------------------------------------------------------------ reading the database
def stored(db, title="Thing", at=None, **k):
    values = dict(title=title, channel_name=f"🏷️┇{WEAK}", ingested_at=at or ago(hours=2), buy_price_gbp=50, avg_sold_price_gbp=100, fee_amount_gbp=0, shipping_gbp=5, net_profit_gbp=45.0,
                  net_roi_pct=90.0, qualified=True, price_basis="verified", price_confidence="high", confidence_score=85, value_low_gbp=92, sold_30d_count=12,
                  model_used="eBay UK sold listings (fast check, no AI)")
    d = Deal(**{**values, **k})
    db.add(d)
    db.flush()
    return d


def test_the_past_is_worked_out_and_the_record_takes_over_from_its_first_day(app):
    with app.state.session_factory() as db:
        stored(db, "before", ago(days=9), live_market_json='{"checked_at": "2026-12-14T10:00:00+00:00", "ebay_live": 3}')
        stored(db, "too far back", ago(days=20))
        after = stored(db, "after", ago(days=1))
        stored(db, "known price", ago(hours=20), model_used="Saved price from 22 Dec (no new lookup)")
        for n, (day, reason, why) in enumerate([(8, "not_priced_few_matches", "searched: kettle"), (8, OVER_CAP, ""), (8, "non_product_chatter", ""), (1, "not_priced_few_matches", "searched: toaster")]):
            db.add(BlockedPost(day=ago(days=day).strftime("%Y-%m-%d"), fingerprint=str(n), channel=WEAK, reason=reason, why=why, title="x", last_at=ago(days=day)))
        db.add_all([SearchEvent(at=ago(days=3), channel=WEAK, title="nothing", searches=2, outcome="no_price"),
                    SearchEvent(at=ago(days=1), channel=WEAK, title="after", searches=1, outcome="won", deal_id=after.id),
                    SearchEvent(at=ago(days=1), channel=WEAK, title="after", searches=3, outcome="last_look", deal_id=after.id),
                    SearchEvent(at=ago(hours=9), channel=WEAK, title="since deleted", searches=1, outcome="won", deal_id="gone")])
        db.commit()
    h = load(app.state.session_factory, 14, now=NOW)
    found = [(c.title, c.searches, c.look, c.outcome) for c in h.checks]
    assert found == [("before", 1, 2, "won"), ("x", 1, 0, "no_price"), ("x", 0, 0, "refused"), ("nothing", 2, 0, "no_price"), ("after", 1, 3, "won"),
                     ("known price", 0, 0, "won"), ("since deleted", 1, 0, "won")]
    assert h.recorded_from == ago(days=3) and h.counted_from == datetime(2026, 12, 15, tzinfo=timezone.utc) and not h.complete
    assert load(app.state.session_factory, 7, now=NOW).complete


def test_what_is_not_an_offer_to_everyone_is_left_out(app):
    with app.state.session_factory() as db:
        stored(db, "mine only", owner_user_id=1)
        stored(db, "tracker", status="passed")
        stored(db, "second hand", source_platform="vinted")
        stored(db, "wrong set", qualified=False, disqualification_reason="The shop's post gives set 76342, not 76178.")
        stored(db, "thin", qualified=False, net_profit_gbp=5, disqualification_reason="Net profit £5.00 is below your £15.00 minimum gate")
        db.commit()
    h = load(app.state.session_factory, 7, now=NOW)
    assert {c.title: c.deal.replayable for c in h.checks} == {"wrong set": False, "thin": True}


def test_a_proven_winner(app):
    with app.state.session_factory() as db:
        rows = {"good": {}, "ai price": {"price_basis": "ai_estimate"}, "unsure": {"price_confidence": "low"}, "not at the cautious price": {"value_low_gbp": 50},
                "slow": {"sold_30d_count": 2}, "nobody counted": {"sold_30d_count": None}}
        for title, k in rows.items():
            stored(db, title, **k)
        sold = stored(db, "sold it myself", price_basis="ai_estimate")
        db.add(LedgerEntry(user_id=1, deal_id=sold.id, title="x", retailer="y", quantity_bought=1, actual_buy_gbp=5, actual_sell_gbp=20, realized_profit_gbp=11))
        box = stored(db, "2026 Topps Chrome Marvel Studios Hobby Box", sold_30d_count=2)
        db.add_all([SoldComp(deal_id=box.id, price_gbp=100, title="b", url="u", sold_date=ago(days=n).date().isoformat()) for n in (1, 2)])
        db.commit()
    solid = {c.title for c in load(app.state.session_factory, 7, now=NOW).checks if c.deal.solid}
    assert solid == {"good", "nobody counted", "sold it myself", "2026 Topps Chrome Marvel Studios Hobby Box"}


def test_an_old_post_in_a_feed_counts_when_it_reached_the_app():
    assert an._dropped(ago(minutes=3), NOW).minute == 57 and an._dropped(ago(days=3), NOW) == NOW and an._dropped(None, NOW) == NOW
    assert an._dropped(NOW + timedelta(hours=1), NOW) == NOW  # a clock that runs ahead


# ------------------------------------------------------------------------------------------------ writing it down
@pytest.fixture()
def paid(app, monkeypatch):
    """A paid plan, the quick price check, and the search log, with made-up eBay answers."""
    api = SimpleNamespace(has_spare=lambda **_: True, left_today=lambda: 300, day_total=lambda: 400, on_pace=lambda **_: 50, spare=lambda **_: 50, paid_plan=True, paused=False)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)
    pool = app.state.worker_pool
    pool.settings.fast_price_enabled, pool.settings.deal_ai_enabled = True, False
    pool.fast_price = fast_price.FastPrice(pool.settings)
    pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: name == STRONG)
    world = SimpleNamespace(pool=pool, guard=pool.fast_price.guard, sales=[], ok=True, asked=[])

    async def fetch(query, **_):
        world.asked.append(query)
        return world.sales, world.ok

    async def announce(d):
        return d

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    monkeypatch.setattr(pool, "_announce", announce)

    def post(title, price, n, channel=WEAK):
        url = f"https://www.argos.co.uk/product/{n}"
        lead = NormalizedLead(guild_name="G", channel_name=channel, channel_id="1", timestamp="", urls=[url], item_fingerprint="f",
                              unified_text=f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £{price}", dedup_hash=f"h{n}")
        found = asyncio.run(pool.process_lead(lead))
        pool.search_log.flush()
        return lead, found

    def rows():
        with app.state.session_factory() as db:
            return [(e.channel, e.title, e.searches, e.outcome, e.reason, e.deal_id, e.favoured) for e in db.execute(select(SearchEvent).order_by(SearchEvent.id)).scalars()]

    world.post, world.rows = post, rows
    return world


def sale(price, n, title=KETTLE):
    return SoldCompItem(price_gbp=price, title=title, sold_date=(datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d"), url=f"https://www.ebay.co.uk/itm/12345678{n:04d}")


def test_every_check_says_what_its_searches_bought(paid):
    lead, _ = paid.post(KETTLE, 30, 1)
    assert paid.rows() == [(WEAK, KETTLE, len(paid.asked), "no_price", "not_priced_few_matches", "", False)] and lead.searches == paid.guard.today(WEAK) == len(paid.asked)
    paid.sales = [sale(p, n, "Dualit Classic Toaster Cream") for n, p in enumerate((90, 92, 95, 91), 1)]
    paid.asked.clear()
    _, won = paid.post("Dualit Classic Toaster Cream", 30, 2, STRONG)
    assert won.qualified and paid.rows()[-1] == (STRONG, won.title, len(paid.asked), "won", "", won.id, True)
    # the same product again is a dead end or a known price: no search, so nothing to write down
    before = len(paid.rows())
    paid.post(KETTLE, 30, 3)
    assert len(paid.rows()) == before


def test_a_refused_search_and_one_given_back(paid):
    paid.guard.caps[WEAK] = 0
    paid.post(KETTLE, 30, 1)
    assert paid.rows() == [(WEAK, KETTLE, 0, "refused", OVER_CAP, "", False)] and not paid.asked
    paid.guard.caps.clear()
    paid.ok = False  # eBay's prices cannot be reached: the search is given back, and the second go counts for itself
    lead, _ = paid.post("Dualit Classic Toaster Cream", 60, 2)
    assert lead.lookup_failed and lead.searches == 0 == paid.guard.today(WEAK) and len(paid.rows()) == 1


def test_a_shops_own_listing_that_waits_is_not_written_down_each_time(paid, monkeypatch):
    shop = f"{sorted(_BUCKETS)[0]}-{SHOP_KINDS[0]}"
    paid.guard.caps[bucket(shop)] = 0
    monkeypatch.setattr(paid.pool, "_put_back", lambda lead: None)
    paid.post(KETTLE, 30, 1, shop)
    assert paid.rows() == []


def test_the_last_look_and_held_stock_are_written_down_too(app, monkeypatch):
    from app.services.market_check import MarketCheck

    log = SearchLog(app.state.session_factory)

    async def fetch(url, params):
        return {"items": []}

    api = SimpleNamespace(paid_plan=True, paused=False, left_today=lambda: 50, fetch=fetch)
    market = MarketCheck(api, app.state.settings, app.state.session_factory)
    market.log = log
    asyncio.run(market.look(Deal(id="d1", title=KETTLE, qualified=True, channel_name=WEAK, avg_sold_price_gbp=90, sold_30d_count=4, buy_price_gbp=20, live_market_json="{}")))
    log.flush()
    with app.state.session_factory() as db:
        assert [(e.outcome, e.searches, e.deal_id) for e in db.execute(select(SearchEvent)).scalars()] == [("last_look", 2, "d1")]
    assert app.state.holdings_check.log is app.state.search_log is app.state.worker_pool.search_log is app.state.worker_pool.market_check.log


def test_the_log_never_gets_in_the_way(app):
    def broken():
        raise RuntimeError("database is locked")

    log = SearchLog(broken)
    log.add(WEAK, "x", 1, "won")
    assert log.stats["failed"] == 1
    log = SearchLog(app.state.session_factory)
    for _ in range(REFUSED_A_DAY + 5):
        log._refused = (NOW.strftime("%Y-%m-%d"), log._refused[1])
        if log._refused[1] < REFUSED_A_DAY - 3:
            log._refused = (NOW.strftime("%Y-%m-%d"), REFUSED_A_DAY - 3)
        log.add(WEAK, "x", 0, "refused", now=NOW)
    with app.state.session_factory() as db:
        assert db.query(SearchEvent).count() == 3


def test_old_records_are_dropped(app):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        for days, outcome in ((401, "won"), (399, "won"), (31, "refused"), (29, "refused")):
            db.add(SearchEvent(at=now - timedelta(days=days), channel=WEAK, title=f"{days}", searches=1, outcome=outcome))
        db.commit()
    SearchLog(app.state.session_factory).add(WEAK, "new", 1, "won")
    with app.state.session_factory() as db:
        assert {e.title for e in db.query(SearchEvent)} == {"399", "29", "new"}


def test_inside_the_event_loop_it_is_written_by_another_thread(app):
    log, wrote = SearchLog(app.state.session_factory), []
    real = log.flush
    log.flush = lambda: (wrote.append(threading.current_thread()), real())

    async def run():
        log.add(WEAK, "x", 1, "won")
        assert not wrote or wrote[0] is not threading.main_thread()
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert wrote and wrote[0] is not threading.main_thread() and log.stats["kept"] == 1


# ------------------------------------------------------------------------------------------------ the page
def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_the_page_is_for_the_admin(app, client, anon_client):
    assert client.get("/analytics").status_code == 200 and 'href="/analytics"' in client.get("/").text
    assert anon_client.get("/analytics", follow_redirects=False).status_code in (302, 303)
    assert anon_client.get("/analytics/what-if", follow_redirects=False).status_code in (302, 303)
    other = register_user(app, "other@example.com")
    assert other.get("/analytics").status_code == 403 == other.get("/analytics/what-if").status_code and 'href="/analytics"' not in other.get("/").text


def test_the_page_answers_from_the_database_and_changes_nothing(app, client, monkeypatch):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        for n, net in enumerate((20, 30, 60, 90)):
            stored(db, f"Thing <b>{n}</b>", now - timedelta(hours=n + 1), net_profit_gbp=net, channel_name=STRONG if n else WEAK)
        db.commit()
        before = db.query(AppSettings).first().min_net_profit_gbp

    async def never(*a, **k):
        raise AssertionError("a look back must not ask anyone")

    monkeypatch.setattr(app.state.comps_api, "fetch", never)
    app.state.analytics.forget()
    page = client.get("/analytics?days=7")
    words = text_of(page.text)
    assert "Under these rules, you would have received 4 alerts, 4 proven winners, and saved 0 CompsAPI searches." in words
    assert f"#{STRONG}" in words and "<b>" not in page.text.replace("&lt;b&gt;", "") and 'data-chart="heatmap"' in page.text
    answer = client.get("/analytics/what-if", params={"days": 7, "min_profit": 50, "min_roi": 25, "cap_other": 10, "cap_proven": 40})
    words = text_of(answer.text)
    assert "you would have received 2 alerts, 2 proven winners, and saved 0" in words and "You would no longer get (2)" in words and "Thing &lt;b&gt;1&lt;/b&gt;" in answer.text
    one = text_of(client.get("/analytics/what-if", params={"days": 7, "channel": f"🏷️┇{STRONG}", "channel_cap": 0, "min_profit": 15, "min_roi": 25}).text)
    assert "received 1 alert, 1 proven winner, and saved 3 CompsAPI searches" in one
    with app.state.session_factory() as db:
        assert db.query(AppSettings).first().min_net_profit_gbp == before
    assert app.state.search_guard.caps.get(STRONG) is None and app.state.search_guard.today(STRONG) == 0


def rules_of(app, **k):
    """The admin's saved settings, changed."""
    with app.state.session_factory() as db:
        from app.services.worker import get_admin_user_id, get_or_create_runtime_settings

        row = get_or_create_runtime_settings(db, app.state.settings, get_admin_user_id(db))
        for name, value in k.items():
            setattr(row, name, value)
        db.commit()
    app.state.analytics.forget()


def test_only_what_the_alerts_page_lets_out_counts_as_an_alert(app, client, monkeypatch):
    """The replay and worker.dispatch_user_notifications must agree on every deal."""
    from app.services import worker

    now = datetime.now(timezone.utc)
    kinds = {"strong": {"sold": 6}, "slow": {"sold": 6, "sold_30d_count": 1}, "moderate": {"net_profit_gbp": 20, "net_roi_pct": 40, "sold": 6}, "unsure": {"price_confidence": "low", "sold": 6},
             "one source": {}, "gem": {"is_gem": True, "saturation_label": "Low"}, "toy": {"category": "lego_toys", "sold": 6}, "restock": {"stock_urgency": "Restock", "net_profit_gbp": 20, "net_roi_pct": 40},
             "back price": {"value_low_gbp": 60, "sold": 6}}
    with app.state.session_factory() as db:
        for n, (title, k) in enumerate(kinds.items()):
            k = {"saturation_label": "High", **k}
            sold = k.pop("sold", 0)
            row = stored(db, title, now - timedelta(hours=n + 1), **k)
            db.add_all([SoldComp(deal_id=row.id, price_gbp=100, title=title, url=f"u{n}-{i}", sold_date=(now - timedelta(days=i + 1)).date().isoformat()) for i in range(sold)])
        db.commit()
    told = []

    async def send(deal, *a, **k):
        told.append(deal.title)
        return {"ntfy": True}

    async def yes(*a, **k):
        return True

    monkeypatch.setattr(worker, "send_deal_notifications", send)
    monkeypatch.setattr(worker, "still_buyable", yes)
    sizes = set()
    for choice in ({}, {"notify_min_tier": "high"}, {"notify_high_roi": False}, {"notify_high_roi": False, "notify_categories": "lego_toys"},
                   {"notify_min_tier": "high", "notify_high_roi": False, "notify_categories": "lego_toys"}):
        rules_of(app, **{"notify_min_tier": "watchlist", "notify_high_roi": True, "notify_categories": "", **choice})
        told.clear()
        with app.state.session_factory() as db:
            deals = db.execute(select(Deal)).scalars().all()
            for d in deals:
                d.comps, d.also_at_json  # loaded while the session is open
        for d in deals:
            asyncio.run(worker.dispatch_user_notifications(d, app.state.settings, app.state.session_factory))
        history = app.state.analytics.history(7)
        with app.state.session_factory() as db:
            today = app.state.analytics.todays_rules(db.query(AppSettings).first())
        out = replay(history, today)
        assert sorted(c.title for c in out.alerts) == sorted(told), choice
        sizes.add(len(told))
        words = text_of(client.get("/analytics?days=7").text)
        kind = "HIGH PRIORITY alert" if today.high_only else "alert"
        assert f"you would have received {len(told)} {kind}{'' if len(told) == 1 else 's'}, " in words
        assert out.quiet == len(kinds) - len(told) and (f"{out.quiet} more deals cleared the bar without an alert" in words) == (out.quiet > 1)
    assert len(sizes) >= 4 and {"strong"} <= {c.title for c in history.checks}


def test_a_muted_product_and_an_empty_shelf_give_no_alert(app, client):
    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        stored(db, "Dualit Classic Toaster Cream", now - timedelta(hours=2))
        stored(db, "Dualit Classic Toaster Cream", now - timedelta(days=5))  # before it was muted
        stored(db, "gone before the alert", now - timedelta(hours=3), link_status="sold", link_dead_since=now - timedelta(hours=3) + timedelta(seconds=4))
        stored(db, "gone later", now - timedelta(hours=4), link_status="sold", link_dead_since=now - timedelta(hours=1), notified_at=now - timedelta(hours=4))
        db.add(MutedProduct(user_id=1, product_key=key_of("Dualit Classic Toaster Cream"), title="x", until=now + timedelta(days=20), created_at=now - timedelta(days=1)))
        db.commit()
    app.state.analytics.forget()
    words = text_of(client.get("/analytics?days=7").text)
    assert "you would have received 2 alerts" in words and "2 more deals cleared the bar without an alert" in words
    assert "In this time the app really sent alerts for 1 deal." in words


def test_a_lower_bar_says_what_today_s_bar_threw_away(app, client):
    now = datetime.now(timezone.utc)
    rules_of(app, min_net_profit_gbp=30, min_roi_pct=25)
    with app.state.session_factory() as db:
        stored(db, "Kettle", now - timedelta(hours=1))
        for n, days in enumerate((1, 2, 3, 20)):
            db.add(BlockedPost(day=(now - timedelta(days=days)).strftime("%Y-%m-%d"), fingerprint=str(n), channel=WEAK, reason="no_margin_at_rrp", why="", title=f"t{n}", last_at=now - timedelta(days=days)))
        db.commit()

    def words(profit):
        return text_of(client.get("/analytics/what-if", params={"days": 7, "min_profit": profit, "min_roi": 25}).text)

    assert "At least 3 posts were thrown away on arrival, because they could not reach your profit bar. They are not counted here." in words(15)
    assert "thrown away" not in words(30) and "thrown away" not in words(50)
    assert "searches used 0" in words(15).lower() or "saved 0" in words(15)  # nothing is made up about what they were worth


@pytest.mark.parametrize("profit, roi", [(12.5, 22.5), (15, 25), (17.35, 22.3), (0, 0), (120.5, 130)])
def test_the_sliders_start_at_exactly_the_rules_of_today(app, client, profit, roi):
    now = datetime.now(timezone.utc)
    rules_of(app, min_net_profit_gbp=profit, min_roi_pct=roi)
    with app.state.session_factory() as db:
        for n, (net, r) in enumerate(((12.2, 40), (30, 22.2), (40, 60))):
            stored(db, f"d{n}", now - timedelta(hours=n + 1), net_profit_gbp=net, net_roi_pct=r)
        db.commit()
    page = client.get("/analytics?days=7").text
    start = {}
    for tag in re.findall(r'<input type="range"[^>]*>', page):
        at = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        assert at["value"] == at["data-start"] and float(at["value"]) <= float(at["max"])
        steps = float(at["value"]) / float(at["step"])
        assert abs(steps - round(steps)) < 1e-6, at  # a browser moves a value that is not on a step
        start[at["name"]] = at["value"]
    answer = text_of(client.get("/analytics/what-if", params={"days": 7, "channel": "", **start}).text)
    assert "These are your rules now" in answer and "You would also get" not in answer
    first = re.search(r"you would have received (\d+) alert", text_of(page)).group(1)
    assert f"you would have received {first} alert" in answer


def test_every_slider_has_its_own_name_for_a_screen_reader(app, client):
    with app.state.session_factory() as db:
        stored(db, "Kettle", datetime.now(timezone.utc) - timedelta(hours=1))
        db.commit()
    app.state.analytics.forget()
    form = re.search(r'<form id="what-if-form".*?</form>', client.get("/analytics?days=7").text, re.S).group(0)
    ranges = re.findall(r'<input type="range"[^>]*>', form)
    names = [re.search(r'aria-label="([^"]+)"', tag).group(1) for tag in ranges]
    assert len(names) == len(set(names)) == 7 and "<output" not in form  # a label names the first field in it, and an output is one
    for tag in ranges:
        own = re.search(r' id="([^"]+)"', tag).group(1)
        hint = re.search(r'aria-describedby="([^"]+)"', tag)
        assert f'for="{own}"' in form and (hint is None or f'id="{hint.group(1)}"' in form)


def test_a_drag_sends_one_request_and_a_refused_one_is_said(app, client):
    """The limit is 150 a minute for one address (app/protect.py), so a request goes out when the slider stops."""
    with app.state.session_factory() as db:
        stored(db, "Kettle", datetime.now(timezone.utc) - timedelta(hours=1))
        db.commit()
    app.state.analytics.forget()
    page = client.get("/analytics?days=7").text
    assert int(re.search(r'hx-trigger="input delay:(\d+)ms', page).group(1)) >= 400  # 60 s / 0.4 s is the limit
    assert re.search(r'<p id="what-if-problem" role="status" hidden', page)
    script = client.get("/static/charts.js").text
    assert "htmx:responseError" in script and "status === 429" in script and "what-if-problem" in script


def test_a_search_ebay_never_answered_is_not_counted_as_paid(app):
    with app.state.session_factory() as db:
        for n, reason in enumerate(("not_priced_no_ebay", "not_priced_few_matches")):
            db.add(BlockedPost(day=ago(days=1).strftime("%Y-%m-%d"), fingerprint=str(n), channel=WEAK, reason=reason, why="searched: toaster", title=reason, last_at=ago(days=1)))
        db.commit()
    h = load(app.state.session_factory, 7, now=NOW)
    assert [(c.title, c.searches) for c in h.checks] == [("not_priced_few_matches", 1)] and channels(h)[0].searches == 1


def test_an_alert_keeps_the_figures_it_was_sent_with():
    now = {"title": "Kettle", "net_profit_gbp": -3.0, "net_roi_pct": -4.0, "best_exit_net_gbp": -3.0, "qualified": False, "disqualification_reason": "Net loss of £3.00", "buy_price_gbp": 85.0}
    before = {"net_profit_gbp": 45.0, "net_roi_pct": 90.0, "best_exit_net_gbp": 47.0, "qualified": True, "disqualification_reason": "", "buy_price_gbp": 50.0, "title": "not a figure"}
    kept = an._as_alerted(SimpleNamespace(_mapping={**now, "before_move_json": json.dumps(before)}))
    assert (kept.net_profit_gbp, kept.best_exit_net_gbp, kept.qualified, kept.buy_price_gbp, kept.title) == (45.0, 47.0, True, 50.0, "Kettle")
    assert an._as_alerted(SimpleNamespace(_mapping={**now, "before_move_json": "{}"})).net_profit_gbp == -3.0


def test_a_winner_that_moved_to_a_dearer_shop_is_still_a_winner(app):
    from app.services.dead_links import retire
    from app.services.worker import get_or_create_runtime_settings

    with app.state.session_factory() as db:
        d = stored(db, KETTLE, ago(days=2), buy_url="https://www.argos.co.uk/product/1", notified_at=ago(days=2),
                   also_at_json=json.dumps([{"retailer": "Smyths", "price_gbp": 120, "url": "https://www.smythstoys.com/p/1"}]))
        assert retire(d, "404", get_or_create_runtime_settings(db, app.state.settings, 1)) == "moved" and not d.qualified
        db.commit()
    h = load(app.state.session_factory, 7, now=NOW)
    assert len(h.wins) == 1 and h.wins[0].deal.net == 45.0 and len(replay(h, TODAY).alerts) == 1 and h.sent == 1


def test_odd_numbers_and_an_empty_database(client):
    assert "nothing to look back on yet" in client.get("/analytics?days=12345").text
    assert "received 0 alerts" in text_of(client.get("/analytics/what-if").text)
    for bad in ({"min_profit": -1}, {"min_roi": "nan"}, {"cap_other": 10**9}, {"min_speed": "x"}, {"days": "x"}):
        assert client.get("/analytics/what-if", params=bad).status_code == 422, bad


def test_a_month_of_posts_is_answered_quickly(app):
    import time

    with app.state.session_factory() as db:
        db.bulk_save_objects([Deal(id=f"q{n}", title=f"Thing {n}", channel_name=WEAK, ingested_at=ago(minutes=n * 7), buy_price_gbp=50, avg_sold_price_gbp=100, fee_amount_gbp=0,
                                   shipping_gbp=5, net_profit_gbp=45, net_roi_pct=90, qualified=n % 3 == 0, model_used=an.FAST_CHECK) for n in range(6000)])
        db.commit()
    began = time.process_time()
    h = load(app.state.session_factory, 30, now=NOW)
    read = time.process_time()
    compare(h, Rules(20, 30, cap_other=2), TODAY)
    assert len(h.checks) == 6000 and read - began < 3 and time.process_time() - read < 1.5
