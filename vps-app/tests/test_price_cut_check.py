"""29 Dec 2026: a big price cut is checked on eBay before it is told. A coffee grinder at £41.97 (was £149) came with "Not checked on eBay", with 94
of the day's searches left. The user: "Why did this not go via eBay to check price", and "yes, check big price cuts on eBay first"."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Deal
from app.schemas import SoldCompItem
from app.services import ebay_uk, fast_price
from app.services.search_guard import RESERVED, SearchGuard
from test_price_cuts import ARGOS, MUG, MUG_URL, STRAW, cuts, lead_of, text_of  # noqa: F401 (cuts: a fixture)

CURRYS = "https://www.currys.co.uk/products/kitchenaid-5kbgr100bm-cordless-coffee-grinder-black-10260001.html"
GRINDER = text_of("KITCHENAID 5KBGR100BM Cordless Coffee Grinder - Black", 41.97, 149, CURRYS, maker="KITCHENAID")
WEAK = "70-90-discount"


@pytest.fixture()
def ebay(app, cuts, monkeypatch):  # noqa: F811
    """The live server at 07:45 on 29 Dec: 137 searches a day, 43 used, 11 of them by weaker channels, and what is let out for those is gone.
    ``ebay.sold``: the prices each search finds; ``ebay.asked``: what was searched for."""
    pool, settings = app.state.worker_pool, app.state.settings
    settings.deal_ai_enabled, settings.fast_price_enabled, settings.apify_min_buy_gbp = False, True, 10.0
    pool.settings = pool.fast_price.settings = settings
    api = SimpleNamespace(paid_plan=True, enabled=True, total=137, left=94, open=0)
    api.day_total, api.left_today = lambda: api.total, lambda: api.left
    api.spare = api.on_pace = lambda **_: api.open
    api.has_spare, api.released = lambda **_: api.open > 0, lambda: 0.4
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)
    monkeypatch.setattr(app.state, "comps_api", api)
    guard = SearchGuard(settings, app.state.session_factory)
    guard._roll()
    guard._data["spare"] = 11
    monkeypatch.setattr(pool.fast_price, "guard", guard)
    ebay = SimpleNamespace(sold=[], asked=[], ok=True, api=api, guard=guard, name="", fallback=[])

    async def search(query, *, paid_fallback=False, **_k):
        ebay.asked.append(query)
        ebay.fallback.append(paid_fallback)
        prices = ebay.sold.pop(0) if ebay.sold else []
        return [SoldCompItem(title=ebay.name, price_gbp=p, sold_date="2026-12-20", url=f"https://www.ebay.co.uk/itm/{n + 100}", condition="New") for n, p in enumerate(prices)], ebay.ok

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", search)
    monkeypatch.setattr(ebay_uk, "is_cached", lambda _query: False)
    monkeypatch.setattr(ebay_uk, "was_all", lambda _query: False)
    ebay.run = lambda text=GRINDER, url=CURRYS, channel=WEAK, **more: asyncio.run(pool.process_lead(lead_of(text, url, channel, **more)))
    return ebay


def deals(app):
    with app.state.session_factory() as db:
        return db.execute(select(Deal)).scalars().all()


GRINDER_SOLD = "KitchenAid 5KBGR100BM Cordless Coffee Grinder Black New"


def test_the_grinder_is_searched_for_and_becomes_an_ordinary_deal(app, cuts, ebay):  # noqa: F811
    ebay.name, ebay.sold = GRINDER_SOLD, [[84, 85, 86, 88, 90]]
    deal = ebay.run()
    assert len(ebay.asked) == 1 and "5kbgr100bm" in ebay.asked[0] and ebay.fallback == [True]
    assert deal.qualified and 84 <= deal.avg_sold_price_gbp <= 90 and cuts.heard == []  # its own alert, with the real price
    assert ebay.guard.spare_used() == 12 and ebay.guard.status()["big_price_cuts"] == "1/8" and ebay.guard.last_hour(WEAK) == 1


def test_one_that_sells_for_too_little_is_not_told(app, cuts, ebay):  # noqa: F811
    ebay.name, ebay.sold = GRINDER_SOLD, [[44, 45, 46, 46, 47]]  # the guess, 60% of £149, was £89
    assert ebay.run() is None or not deals(app)[0].qualified
    assert len(ebay.asked) == 1 and cuts.heard == []


def test_nobody_sold_one_and_both_searches_say_so(app, cuts, ebay):  # noqa: F811
    assert ebay.run(MUG, MUG_URL) is None
    assert len(ebay.asked) == 2 and len(ebay.asked[1].split()) < len(ebay.asked[0].split()) and cuts.heard == []


def test_the_eight_pound_mug_is_checked_too_and_found_by_the_shorter_search(app, cuts, ebay):  # noqa: F811
    ebay.name, ebay.sold = "YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", [[], [25, 26, 26, 27, 27]]
    ebay.run(MUG, MUG_URL)
    assert len(ebay.asked) == 2 and ebay.fallback == [True, True]  # nothing under £10 has a search otherwise
    note = cuts.heard[0].note
    assert "its last checked price" in note and "sold on eBay UK in the last 30 days" in note and "Not checked" not in note and "old price" not in note


@pytest.mark.parametrize("how", ["hour", "day", "spare", "reserve", "off"])
def test_no_search_may_be_had_and_it_is_told_as_before(app, cuts, ebay, how):  # noqa: F811
    guard = ebay.guard
    if how == "hour":  # the user: "a strict hourly cap on 70-90-discount"
        guard._data["recent"] = [[round(time.time()), WEAK]] * 2
    elif how == "day":
        guard._data["cuts"] = 8
    elif how == "spare":
        guard._data["spare"] = 54  # the weaker channels' 40% is gone
    elif how == "reserve":
        ebay.api.left = 21  # the hobby boxes' eight and the proven channels' last tenth
    else:
        app.state.settings.price_cut_searches_per_day = 0
    assert ebay.run() is None and ebay.asked == []
    assert "Not checked on eBay" in cuts.heard[0].note and "60% of its old price" in cuts.heard[0].note


def test_when_the_shorter_search_has_to_wait_silence_is_no_answer(app, cuts, ebay):  # noqa: F811
    ebay.guard._data["recent"] = [[round(time.time()), WEAK]]  # one of the two an hour is used
    assert ebay.run(MUG, MUG_URL) is None
    assert len(ebay.asked) == 1 and "eBay could not settle what it sells for" in cuts.heard[0].note
    ebay.guard._data["recent"].clear()
    cuts._told.clear()
    ebay.name, ebay.sold = "YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", [[], [25, 26, 26, 27, 27]]
    ebay.run(MUG, MUG_URL)  # and it is remembered as no dead end
    assert len(ebay.asked) == 3 and len(cuts.heard) == 2


def test_a_search_that_fails_is_given_back_tried_once_more_and_then_told(app, cuts, ebay):  # noqa: F811
    ebay.ok = False
    assert ebay.run() is None and cuts.heard == [] and app.state.worker_pool.stats["lookup_retried"] == 1
    assert ebay.guard.cut_searches_left() == 8 and ebay.guard.spare_used() == 11 and ebay.guard.last_hour(WEAK) == 0
    assert ebay.run(retried=True) is None
    assert len(ebay.asked) == 2 and "eBay could not settle" in cuts.heard[0].note


@pytest.mark.parametrize("text, url, why", [
    (text_of("Apollo Beech Wood Rolling Pin - Beige", 12, 84, ARGOS, maker="Apollo"), ARGOS, RESERVED),  # no make anybody looks for
    (text_of("KITCHENAID 5KBGR100BM Cordless Coffee Grinder - Black", 80, 149, CURRYS, maker="KITCHENAID"), CURRYS, RESERVED),  # 46% off
    (text_of(STRAW, 9, 24, maker="YETI"), MUG_URL, "not_priced_too_cheap"),
])
def test_nothing_else_gets_a_search_early(app, cuts, ebay, text, url, why):  # noqa: F811
    lead = lead_of(text, url, WEAK)
    assert asyncio.run(app.state.worker_pool.process_lead(lead)) is None
    assert ebay.asked == [] and cuts.heard == [] and (lead.big_cut, lead.not_priced) == (False, why)


def test_a_post_without_its_maker_line_is_checked_by_the_make_in_its_title(app, cuts, ebay):  # noqa: F811
    ebay.name, ebay.sold = GRINDER_SOLD, [[84, 85, 86, 88, 90]]
    assert ebay.run(GRINDER.replace("Author: KITCHENAID\n", "")).qualified


def test_what_was_told_is_not_searched_for_again(app, cuts, ebay):  # noqa: F811
    asyncio.run(cuts.consider(lead_of(GRINDER, CURRYS)))
    assert len(cuts.heard) == 1
    ebay.run(channel="another-channel")
    assert ebay.asked == [] and len(cuts.heard) == 1


def test_a_day_of_big_cuts_that_do_not_pay_uses_eight_searches(app, cuts, ebay):  # noqa: F811
    ebay.name = "nothing like it"
    for n in range(12):
        ebay.sold = [[44, 45, 46, 46, 47]]
        ebay.name = f"KitchenAid 5KBGR{n}00BM Cordless Coffee Grinder Black New"
        ebay.run(GRINDER.replace("5KBGR100BM", f"5KBGR{n}00BM"), CURRYS.replace("5kbgr100bm", f"5kbgr{n}00bm"), f"weak-{n}")
    assert len(ebay.asked) == 8 and ebay.guard.spare_used() == 19
    assert 0 < len(cuts.heard) <= 4 and all("Not checked on eBay" in hit.note for hit in cuts.heard)
    again = SearchGuard(app.state.settings, app.state.session_factory)  # an update does not hand it a fresh day
    assert again.cut_searches_left() == 0
    again._clock = lambda: time.time() + 86400
    assert again.cut_searches_left() == 8


def test_our_own_shop_watchers_cheap_one_is_told_when_its_search_must_wait(app, cuts, ebay):  # noqa: F811
    ebay.run(MUG, MUG_URL, channel="shop-jadlam")  # the shops have a slice of their own, and nothing beside it
    assert ebay.asked == [] and len(cuts.heard) == 1


# ---- what an independent review found on the same day -----------------------------------------------------------------------------------
LEGO_SET = text_of("LEGO Technic Ferrari Daytona SP3 Set 42143", 90, 350, ARGOS, maker="LEGO")


@pytest.mark.parametrize("text, url, channel", [(LEGO_SET, ARGOS, WEAK), (MUG, MUG_URL, "good-channel")])
def test_never_out_of_the_reserve_whoever_posts_it_and_whatever_it_is(app, ebay, text, url, channel):
    """A hyped product, and a proven channel's £8 mug: both used to be booked on the 60%."""
    ebay.guard.is_proven = lambda name: name == "good-channel"
    ebay.run(text, url, channel)
    assert ebay.asked and ebay.guard.spare_used() == 11 + len(ebay.asked) and ebay.guard.cut_searches_left() == 8 - len(ebay.asked)


def test_an_ordinary_search_is_none_of_the_eight(app, ebay):
    ebay.api.open = 5
    ebay.name, ebay.sold = GRINDER_SOLD, [[84, 85, 86, 88, 90]]
    assert ebay.run().qualified and ebay.guard.cut_searches_left() == 8 and ebay.guard.spare_used() == 12


def test_the_second_search_counts_towards_the_eight_too(app, cuts, ebay):  # noqa: F811
    ebay.guard._data["cuts"] = 7
    ebay.run(MUG, MUG_URL)
    assert len(ebay.asked) == 1 and ebay.guard.cut_searches_left() == 0 and "eBay could not settle" in cuts.heard[0].note


def test_what_the_shops_and_the_lanes_have_left_is_theirs(app, cuts, ebay, monkeypatch):  # noqa: F811
    """14:00 on a day the proven channels used a lot: of the 27 left, 8 are for hobby boxes, 14 for the proven channels, and 5 for the shops."""
    ebay.api.left = 27
    monkeypatch.setattr(ebay.guard, "set_aside", lambda: 13)
    ebay.run(MUG, MUG_URL)
    assert ebay.asked == [] and "Not checked on eBay" in cuts.heard[0].note


def test_a_refused_lookup_is_given_back_where_it_was_taken(app, ebay):
    ebay.ok = False
    ebay.run()
    assert ebay.guard.cut_searches_left() == 8 and ebay.guard.spare_used() == 11 and ebay.guard.last_hour(WEAK) == 0


def test_a_winners_last_look_is_counted_there_too(app, ebay):
    from app.services.market_check import MarketCheck

    async def nothing(*_a, **_k):
        return None

    ebay.name, ebay.sold = GRINDER_SOLD, [[84, 85, 86, 88, 90]]
    deal = ebay.run()
    ebay.api.fetch = nothing
    check = MarketCheck(ebay.api, app.state.settings, app.state.session_factory)
    check.guard = ebay.guard
    asyncio.run(check._look(deal))
    assert ebay.guard.cut_searches_left() <= 5 and ebay.guard.spare_used() == 11 + 8 - ebay.guard.cut_searches_left()


@pytest.mark.parametrize("sold, told", [([84, 85, 86, 88, 90], 1), ([44, 45, 46, 46, 47], 0)])
@pytest.mark.parametrize("at_its_cap", [False, True])
def test_two_channels_in_the_same_second_are_one_look_and_one_alert(app, cuts, ebay, monkeypatch, sold, told, at_its_cap):  # noqa: F811
    from app.services import worker

    alerts = []

    async def send(deal, *_a, **_k):
        alerts.append(deal)
        return {"ntfy": True}

    async def slowly(query, **_k):
        ebay.asked.append(query)
        await asyncio.sleep(0.05)
        return [SoldCompItem(title=GRINDER_SOLD, price_gbp=p, sold_date="2026-12-20", url=f"https://www.ebay.co.uk/itm/{n + 100}", condition="New") for n, p in enumerate(sold)], True

    monkeypatch.setattr(worker, "send_deal_notifications", send)
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", slowly)
    if at_its_cap:
        ebay.guard._data["recent"] = [[round(time.time()), WEAK]] * 2
    pool = app.state.worker_pool

    async def both():
        await asyncio.gather(*(pool.process_lead(lead_of(GRINDER, CURRYS, channel)) for channel in ("50-70-discount", WEAK)))

    asyncio.run(both())
    assert len(ebay.asked) == 1 and len(alerts) == told and cuts.heard == []


def test_a_perfume_that_does_not_say_its_strength_is_told_as_before(app, cuts, ebay):  # noqa: F811
    """Its sales could not say which one it is, so there is no search, and that is no reason to keep quiet."""
    ebay.run(text_of("Tom Ford Oud Wood 50ml", 50, 190, CURRYS, maker="Tom Ford"), CURRYS)
    assert ebay.asked == [] and "Not checked on eBay" in cuts.heard[0].note


def test_but_not_when_our_own_shop_watcher_found_it(app, cuts, ebay):  # noqa: F811
    ebay.run(text_of("Tom Ford Oud Wood 50ml", 50, 190, CURRYS, maker="Tom Ford"), CURRYS, channel="shop-jadlam")
    assert ebay.asked == [] and cuts.heard == []


def test_without_its_maker_line_it_gets_no_ordinary_search(app, cuts, ebay):  # noqa: F811
    """The name of a House of Resell post without one fits other makers' goods. A big cut names a known make, and may have one of the eight; no other."""
    ebay.api.open, ebay.guard._data["cuts"] = 5, 8
    ebay.run(text_of("KITCHENAID 5KBGR100BM Cordless Coffee Grinder - Black", 41.97, 149, CURRYS, maker=""), CURRYS)
    assert ebay.asked == [] and "Not checked on eBay" in cuts.heard[0].note


def test_what_the_long_name_did_not_find_is_looked_up_by_the_shorter_one(app, cuts, ebay):  # noqa: F811
    """The mug at £20 last week, from a channel with one search a post: nothing under its long name, so no more searches for a week. At £8 it gets both."""
    ebay.api.open = 5
    ebay.run(text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", 20, 42, MUG_URL, maker="YETI"), MUG_URL)
    assert len(ebay.asked) == 1 and cuts.heard == []
    ebay.name, ebay.sold, ebay.api.open = "YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", [[], [25, 26, 26, 27, 27]], 0
    ebay.guard._data["recent"].clear()
    ebay.run(MUG, MUG_URL)
    assert len(ebay.asked) == 3 and "its last checked price" in cuts.heard[0].note


@pytest.mark.parametrize("left, status", [(8, "queued"), (0, "ignored")])
def test_from_the_discord_post_on_it_goes_to_the_check(app, client, cuts, ebay, monkeypatch, left, status):  # noqa: F811
    """Such a post was dropped on arrival: no search was let out for its channel at that hour."""
    app.state.settings.price_cut_searches_per_day, app.state.settings.backlog_min_priority = left, 9
    queued = []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: True)
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: False)
    payload = {"guild_name": "House of Resell", "channel_name": WEAK, "channel_id": "9", "message_id": "1", "timestamp": datetime.now(timezone.utc).isoformat(), "content": "", "embeds": [{
        "title": "Rambler 35oz Stainless-Steel Straw Mug 994ml", "url": MUG_URL, "author_name": "YETI", "description": "", "footer_text": "House of Resell In-House",
        "fields": [{"name": "Current Price", "value": "£8.00"}, {"name": "Was", "value": "~~£42.00~~"}, {"name": "Saving", "value": "£34.00 (81% off)"}]}]}
    answer = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=payload).json()
    assert answer["status"] == status and len(queued) == (status == "queued"), answer
    assert app.state.worker_pool.stats["ingest_big_cut_checked_first"] == len(queued)


def test_on_as_it_comes(monkeypatch):
    monkeypatch.delenv("PRICE_CUT_SEARCHES_PER_DAY", raising=False)
    assert Settings(_env_file=None).price_cut_searches_per_day == 8


# ---- and what the check of those mends found ---------------------------------------------------------------------------------------------
def mug_at(price, was=60):
    return text_of("YETI Rambler 35oz Stainless-Steel Straw Mug 994ml", price, was, MUG_URL, maker="YETI")


@pytest.mark.parametrize("sold, told", [([45], ["Only 1 eBay UK sale found"]), ([], [])])
@pytest.mark.parametrize("channel", [WEAK, "shop-jadlam"])
def test_no_search_now_and_what_was_found_before_still_counts(app, cuts, ebay, monkeypatch, sold, told, channel):  # noqa: F811
    """Its long name was searched for by a channel with one search a post. Told with a higher guess and "Not checked on eBay" it would be wrong,
    and a shop's listing would go back in the queue for a search it may never have."""
    back = []
    monkeypatch.setattr(app.state.worker_pool, "_put_back", back.append)
    monkeypatch.setattr(ebay.guard, "set_aside", lambda: 5)
    ebay.api.open, ebay.name, ebay.sold = 5, "YETI Rambler 35oz Stainless Steel Straw Mug 994ml New", [sold]
    ebay.run(mug_at(13, 20), MUG_URL, channel)  # no big cut
    assert len(ebay.asked) == 1 and cuts.heard == []
    ebay.api.open, ebay.guard._data["recent"] = 0, [[round(time.time()), channel]] * 9
    ebay.run(mug_at(11), MUG_URL, channel)
    assert len(ebay.asked) == 1 and back == [] and len(cuts.heard) == len(told)
    assert all(words in heard.note and "Not checked" not in heard.note for words, heard in zip(told, cuts.heard))


def test_a_shops_cut_that_found_no_sale_is_remembered(app, cuts, ebay, monkeypatch):  # noqa: F811
    """One search a post for a shop's channel, so the second is not missing: the answer is final, and nothing goes back in its queue."""
    back = []
    monkeypatch.setattr(app.state.worker_pool, "_put_back", back.append)
    monkeypatch.setattr(ebay.guard, "set_aside", lambda: 5)
    ebay.api.open = 5
    for _ in range(2):
        ebay.run(mug_at(13), MUG_URL, "shop-jadlam")
    assert len(ebay.asked) == 1 and back == [] and cuts.heard == []


def test_a_second_try_starts_with_a_clean_slate(app, ebay, monkeypatch):
    """The first try had one of the eight, and eBay did not answer. If the second has an ordinary search, its last look is an ordinary one too."""
    from app.services import worker

    again, pool = [], app.state.worker_pool
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0)
    monkeypatch.setattr(pool, "enqueue_nowait", again.append)
    ebay.ok = False

    async def first():
        await pool.process_lead(lead_of(GRINDER, CURRYS, WEAK))
        await asyncio.sleep(0.05)

    asyncio.run(first())
    assert len(ebay.asked) == 1 and [(lead.retried, lead.cut_search) for lead in again] == [(True, False)]
