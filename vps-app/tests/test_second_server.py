"""A second Discord server is counted and compared with the main one, and nothing else comes of its posts."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select

from app.models import BacklogLead, BlockedPost, Deal, Raffle, ServerChannel, ServerPost
from app.schemas import IngestPayload
from app.services.second_server import MAIN, OWN, SECOND, ServerCompare, without_its_name
from tests.test_forwarder import _load_forwarder_module

ETB = "Pokemon Prismatic Evolutions Elite Trainer Box"
ETB_URL = "https://www.argos.co.uk/product/7643829"


MESSAGES = count(1)


def post(title=ETB, url=ETB_URL, price=54.99, channel="pokemon-restocks", at=None, server="Second Test Server", cid=""):
    return {"guild_name": server, "channel_name": channel, "channel_id": cid or f"id-{channel}", "category_name": "MONITORS", "message_id": str(next(MESSAGES)),
            "content": "", "timestamp": (at or datetime.now(timezone.utc)).isoformat(),
            "embeds": [{"title": title, "url": url, "description": "In stock", "fields": [{"name": "Price", "value": f"£{price:.2f}"}]}]}


NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
LEGO = dict(title="LEGO Star Wars Venator 75367", url="https://www.johnlewis.com/lego-75367/p1", price=399.99)
SMYTHS = "https://www.smythstoys.com/uk/en-gb/p/254321"


def heard(compare, which, now=NOW, **kw):
    """A post that comes in ``now``; posted then too, unless ``at`` says otherwise."""
    kw.setdefault("at", now)
    if which == MAIN:
        kw.setdefault("server", "Main")
    taken = compare.hear(which, IngestPayload(**post(**kw)), now=now)
    compare.flush(now)
    return taken


def begin(compare, when, until=None, servers=(SECOND, MAIN)):
    """The second server is heard for the first time, and somebody chats on both until ``until``. The count starts three days later."""
    until = until or when
    while True:
        for server in servers:
            chat = post(at=when, channel="chat", **({"server": "Main"} if server == MAIN else {}))
            chat["embeds"], chat["content"] = [], "good morning"
            assert compare.hear(server, IngestPayload(**chat), now=when)
        if when >= until:
            return compare.flush(when)
        when = min(until, when + timedelta(hours=2))


@pytest.fixture
def session_factory(app):
    return app.state.session_factory


@pytest.fixture
def compare(session_factory):
    made = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(made, NOW - timedelta(days=33), NOW)
    return made


def ago(**time):
    return NOW - timedelta(**time)


def counts(compare, now=NOW):
    return {k: v for k, v in compare.report(now)["products"].items() if v and k != "still_open"}


def first(compare, now=NOW):
    who = compare.report(now)["who_is_first"]
    return who["second"], who["main"], who["minutes_second_is_ahead"]


# ---- counting and comparing ------------------------------------------------------------------------------------------
def test_the_second_server_had_it_first(compare):
    heard(compare, SECOND, ago(minutes=20))
    heard(compare, MAIN, ago(minutes=5))
    assert counts(compare) == {"main": 1, "second": 1, "on_both": 1} and first(compare) == (1, 0, 15.0)
    channel = compare.report(NOW)["channels"][0]
    assert (channel["first"], channel["only_here"]) == (1, 0)


def test_the_main_server_had_it_first(compare):
    heard(compare, MAIN, ago(minutes=20))
    heard(compare, SECOND, ago(minutes=5))
    assert first(compare) == (0, 1, -15.0)


@pytest.mark.parametrize("hours,times", [(24, 10), (8, 42), (30, 20), (100, 6)])
@pytest.mark.parametrize("leads,follows", [(SECOND, MAIN), (MAIN, SECOND)])
def test_the_faster_one_is_first_however_often_it_is_repeated(compare, hours, times, leads, follows):
    for n in range(times, 0, -1):
        start = ago(hours=hours * n) + timedelta(minutes=(n * 37) % 50)
        heard(compare, leads, start)
        heard(compare, follows, start + timedelta(minutes=10))
    second, main, ahead = first(compare)
    assert (main if leads == SECOND else second) == 0 and second + main >= 1 and ahead == (10 if leads == SECOND else -10)
    assert counts(compare)["main"] == counts(compare)["second"] == counts(compare)["on_both"] == (times if hours > 72 else 1)


def test_the_time_of_a_post_is_read_in_any_zone(compare):
    heard(compare, SECOND, ago(minutes=20), at=ago(minutes=20).astimezone(timezone(timedelta(hours=1))))
    heard(compare, MAIN, ago(minutes=10))
    assert first(compare) == (1, 0, 10.0)


def test_what_the_reader_caught_up_on_says_nothing_about_who_was_first(compare):
    """After a break it reads the main server's missed posts, never the second one's."""
    heard(compare, MAIN, ago(minutes=30), at=ago(hours=3))
    heard(compare, SECOND, ago(minutes=10))
    assert counts(compare) == {"second": 1, "on_both": 1} and first(compare) == (0, 0, None)


DYSON = dict(title="Dyson V15 Detect Vacuum", url="https://www.currys.co.uk/p/1", price=399)


def test_the_first_three_days_count_for_nothing(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    heard(compare, MAIN, ago(hours=98))
    assert compare.report(ago(hours=97))["since"] is None
    begin(compare, ago(hours=96), ago(hours=1))
    heard(compare, SECOND, ago(hours=95))
    heard(compare, SECOND, ago(hours=30), **LEGO)
    r = compare.report(ago(hours=29))
    assert (r["counting"], r["since"]) == (False, ago(hours=24).isoformat()) and "products" not in r
    heard(compare, SECOND, ago(hours=1), **DYSON)
    r = compare.report(NOW)
    assert counts(compare) == {"second": 1, "only_second": 1} and r["products"]["still_open"] == 1 and (r["days"], r["silent_since"], r["settling_until"]) == (1.0, None, None)


def test_a_server_that_left_does_not_let_the_main_one_run_ahead(session_factory):
    """The month is over, or the reader was off: the main server alone would win every day."""
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=20), ago(days=10))
    heard(compare, SECOND, ago(days=11))
    for days in range(12, 0, -1):
        heard(compare, MAIN, ago(days=days), title=f"LEGO Star Wars Set {75300 + days}", url=f"https://www.johnlewis.com/lego-{75300 + days}/p{days}")
    r = compare.report(NOW)
    assert (r["products"]["main"], r["products"]["second"], r["days"], r["silent_since"]) == (4, 1, 7.0, ago(days=10).isoformat())  # of the 12th to the 9th day before
    heard(compare, SECOND, NOW, **DYSON)  # it is back, and the main server may have had this while nobody counted
    heard(compare, MAIN, NOW, **DYSON)
    r = compare.report(NOW)
    assert (r["products"]["main"], r["products"]["second"]) == (4, 1) and r["settling_until"] == (NOW + timedelta(days=3)).isoformat() and r["silent_since"] is None
    begin(compare, NOW + timedelta(hours=1), NOW + timedelta(days=4))
    heard(compare, SECOND, NOW + timedelta(days=4), **LEGO)
    assert compare.report(NOW + timedelta(days=4))["products"]["second"] == 2


def test_a_break_is_not_in_the_days_and_its_deals_are_not_set_against_the_second_server(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=12), ago(days=7))  # counted from the 9th to the 7th day before
    begin(compare, ago(days=5), NOW)  # and from the 2nd
    heard(compare, MAIN, NOW, channel="deals")
    with session_factory() as db:
        for days in (10, 8, 6, 4, 3, 1):
            db.add(Deal(title=ETB, buy_url=ETB_URL, channel_id="id-deals", buy_price_gbp=50, avg_sold_price_gbp=110, net_profit_gbp=40, fee_amount_gbp=0, net_roi_pct=0, qualified=True, ingested_at=ago(days=days)))
        db.commit()
    r = compare.report(NOW)
    assert (r["days"], r["winners"]["found_on_main"], r["since"]) == (4.0, 2, ago(days=9).isoformat())


def test_a_break_before_the_count_began_starts_it_anew(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=6), ago(days=5))
    r = compare.report(ago(days=3))
    assert (r["counting"], r["since"], r["silent_since"]) == (False, None, ago(days=5).isoformat())
    begin(compare, ago(days=3), ago(days=1))
    assert (r := compare.report(ago(days=1)))["counting"] is False and r["since"] == NOW.isoformat()


def test_without_the_main_server_nothing_is_only_on_the_second(session_factory):
    """30 Dec 2026: the reader's account lost the main server. Counted on, the second one would have won everything."""
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=8), ago(days=2))
    begin(compare, ago(days=2), ago(hours=1), servers=(SECOND,))
    heard(compare, SECOND, ago(days=2) - timedelta(hours=1), **LEGO)
    for hours, one in ((47, {}), (40, {}), (20, DYSON)):  # an hour after the main one's last post, too: that is told once the two hours are over
        heard(compare, SECOND, ago(hours=hours), **one)
    r = compare.report(NOW)
    assert (r["products"]["second"], r["products"]["only_second"], r["days"], r["main_silent"], r["silent_since"]) == (1, 1, 3.0, True, None)
    begin(compare, NOW, NOW + timedelta(days=4))  # back after two days: what it had posted meanwhile is not known
    heard(compare, SECOND, NOW + timedelta(days=1), **DYSON)
    r = compare.report(NOW + timedelta(days=1))
    assert (r["products"]["second"], r["days"], r["main_silent"], r["settling_until"]) == (1, 3.0, False, (NOW + timedelta(days=3)).isoformat())
    heard(compare, SECOND, NOW + timedelta(days=4), **DYSON)
    r = compare.report(NOW + timedelta(days=4))
    assert (r["products"]["second"], r["days"], r["settling_until"]) == (2, 4.0, None)


def test_a_short_break_of_the_main_server_is_left_out_and_starts_nothing_anew(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=5), ago(hours=8))
    begin(compare, ago(hours=8), ago(hours=1), servers=(SECOND,))
    heard(compare, SECOND, ago(hours=5), **DYSON)
    assert compare.report(ago(hours=4))["main_silent"] is True and counts(compare, ago(hours=4)) == {}
    begin(compare, ago(minutes=5), servers=(MAIN,))
    heard(compare, SECOND, ago(minutes=2), **LEGO)
    r = compare.report(NOW)
    assert (r["products"]["only_second"], r["main_silent"], r["settling_until"], r["days"]) == (1, False, None, 1.7)


def _named_while_the_main_one_is_gone(session_factory, away, then=timedelta(days=7)):
    """The user, 30 Dec 2026: main server lost, second one named that evening. ``away`` later the main one is back at NOW."""
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, NOW - away, NOW, servers=(SECOND,))
    heard(compare, SECOND, NOW - timedelta(hours=1), **LEGO)
    before = compare.report(NOW)
    begin(compare, NOW + timedelta(minutes=5), NOW + then)
    return compare, before


@pytest.mark.parametrize("away", [timedelta(hours=70), timedelta(days=5)])
def test_named_while_the_main_server_is_gone_it_settles_from_the_day_that_one_is_back(session_factory, away):
    compare, before = _named_while_the_main_one_is_gone(session_factory, away)
    assert (before["counting"], before["since"], before["main_silent"], "days" in before) == (False, None, True, False)
    back = NOW + timedelta(minutes=5)
    half_a_day = compare.report(back + timedelta(hours=12))
    assert half_a_day["since"] == (back + timedelta(days=3)).isoformat() and not half_a_day["main_silent"]
    heard(compare, SECOND, back + timedelta(days=2), **DYSON)  # the main server may have had it while it was away
    heard(compare, SECOND, back + timedelta(days=4))
    r = compare.report(NOW + timedelta(days=7))
    assert (r["days"], r["products"]["second"], r["products"]["only_second"], r["since"]) == (4.0, 1, 1, (back + timedelta(days=3)).isoformat())


def test_both_were_silent_and_the_second_one_is_back_first(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=9), ago(days=5))
    begin(compare, ago(days=3), ago(hours=1), servers=(SECOND,))
    begin(compare, NOW, NOW + timedelta(days=1))
    heard(compare, SECOND, NOW + timedelta(hours=5), **DYSON)
    r = compare.report(NOW + timedelta(days=1))
    assert (r["days"], r["products"]["second"], r["settling_until"]) == (1.0, 0, (NOW + timedelta(days=3)).isoformat())


@pytest.mark.parametrize("away,days", [(20, 6.2), (5, 6.8), (1.5, 7.0)])
def test_a_break_of_some_hours_is_taken_out_of_the_days_with_all_that_was_posted_in_it(session_factory, away, days):
    """A product every half hour, five minutes later on the main server: what came in the first two hours of its break is no gain either."""
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=10), ago(days=4))
    begin(compare, ago(days=4) + timedelta(hours=away), NOW)
    begin(compare, ago(days=4), ago(days=4) + timedelta(hours=away), servers=(SECOND,))
    for n in range(int(away * 2) + 4):
        at = ago(days=4) - timedelta(hours=1) + timedelta(minutes=30 * n + 1)
        one = dict(title=f"LEGO Star Wars Set {75300 + n}", url=f"https://www.johnlewis.com/lego-{75300 + n}/p{n}")
        heard(compare, SECOND, at, **one)
        if away < 2 or not ago(days=4) < at + timedelta(minutes=5) < ago(days=4) + timedelta(hours=away):
            heard(compare, MAIN, at + timedelta(minutes=5), **one)
    r = compare.report(NOW)
    assert (r["products"]["only_second"], r["days"], r["settling_until"]) == (0, days, None)


def test_a_break_while_it_settles_does_not_shorten_the_settling(session_factory):
    compare = ServerCompare(session_factory, SimpleNamespace(second_server="Second Test Server"))
    begin(compare, ago(days=1), ago(hours=10))
    begin(compare, ago(hours=5), NOW)
    assert compare.report(NOW)["since"] == (NOW + timedelta(days=2)).isoformat()


def test_leads_of_more_than_half_a_day_say_nothing(compare):
    heard(compare, SECOND, ago(hours=20))
    heard(compare, MAIN, ago(hours=5))
    assert counts(compare)["on_both"] == 1 and first(compare) == (0, 0, None)


@pytest.mark.parametrize("tool", ["https://tool.example/v3/x?u={}", "https://go.example.net/redirect?user=7&url={}", "https://tool.example/a?ref={}", "https://www.google.co.uk/search?q={}&tbm=shop"])
def test_what_stands_behind_a_link_tool_is_told_apart(compare, tool):
    """Several monitors send every link through one address, and the app knows a page by what stands before the "?"."""
    from urllib.parse import quote

    heard(compare, MAIN, ago(minutes=9), url=tool.format(quote(ETB_URL)))
    for minutes, one in ((8, LEGO), (7, DYSON)):
        heard(compare, SECOND, ago(minutes=minutes), **{**one, "url": tool.format(quote(one["url"]))})
    assert counts(compare) == {"main": 1, "second": 2, "only_second": 2}


def test_a_page_is_the_same_with_and_without_a_link_tool(compare):
    heard(compare, SECOND, ago(minutes=9), url="https://tool.example/v3/x?u=www.argos.co.uk%2Fproduct%2F7643829")
    heard(compare, MAIN, ago(minutes=3), title="Prismatic Evolutions ETB")
    assert counts(compare)["on_both"] == 1 and first(compare) == (1, 0, 6.0)


def test_a_price_filled_in_later_makes_it_one_readable_post(compare):
    p = post(at=ago(minutes=5), url="https://bit.ly/3xyz", title="Restock now")
    compare.hear(SECOND, IngestPayload(**p), now=ago(minutes=5))
    compare.flush(NOW)
    assert compare.report(NOW)["unclear"] == 1
    p["embeds"] = post()["embeds"]
    for _ in range(2):
        compare.hear(SECOND, IngestPayload(**p), now=ago(minutes=4))
        compare.flush(NOW)
    r = compare.report(NOW)
    assert (r["unclear"], [(c["posts"], c["products"]) for c in r["channels"] if c["name"] == "pokemon-restocks"]) == (0, [(1, 1)])


def test_a_caught_up_post_of_the_main_server_takes_back_who_was_first(compare):
    heard(compare, SECOND, ago(minutes=60))
    heard(compare, MAIN, ago(minutes=55))
    heard(compare, MAIN, ago(minutes=30), at=ago(hours=3))
    assert counts(compare)["on_both"] == 1 and first(compare) == (0, 0, None)


def test_the_same_product_at_another_shop_is_another_offer_and_is_said_to_be_known(compare):
    heard(compare, SECOND, ago(minutes=9))
    heard(compare, MAIN, ago(minutes=5), url=SMYTHS)
    assert counts(compare) == {"main": 1, "second": 1, "other_shop": 1} and first(compare) == (0, 0, None)
    heard(compare, MAIN, ago(minutes=2))
    assert counts(compare) == {"main": 2, "second": 1, "on_both": 1} and first(compare) == (1, 0, 7.0)


def test_one_offer_behind_several_links_is_one(compare):
    for minutes, url in ((9, "https://amzn.to/3abcd12"), (8, "https://www.amazon.co.uk/dp/B0DLPL7LC5"), (7, "https://www.amazon.co.uk/Pokemon-Elite/dp/B0DLPL7LC5?tag=x-21")):
        heard(compare, SECOND, ago(minutes=minutes), url=url)
    assert counts(compare) == {"second": 1, "only_second": 1}


def test_one_product_stands_once_on_the_list(compare):
    for days, url, price in ((20, ETB_URL, 54.99), (15, ETB_URL, 49.99), (10, SMYTHS, 52.99), (5, ETB_URL, 54.99)):
        heard(compare, SECOND, ago(days=days), url=url, price=price)
    r = compare.report(NOW)
    assert r["products"]["only_second"] == 4
    assert [(p["title"], p["times"], sorted(p["shops"])) for p in r["only_second"]] == [(ETB, 4, ["Argos", "Smyths"])]


def test_another_product_is_only_on_the_second(compare):
    heard(compare, MAIN, ago(minutes=5))
    heard(compare, SECOND, ago(minutes=5), **LEGO)
    r = compare.report(NOW)
    assert counts(compare) == {"main": 1, "second": 1, "only_second": 1}
    assert [(p["title"], p["price_gbp"], p["profit_gbp"], p["channel"]) for p in r["only_second"]] == [(LEGO["title"], 399.99, None, "pokemon-restocks")]


def test_every_product_of_a_post_is_counted_on_either_server(compare):
    several = post(at=ago(minutes=9))
    several["embeds"] = [post(**one)["embeds"][0] for one in ({}, LEGO, dict(title="Dyson V15 Detect Vacuum", url="https://www.currys.co.uk/p/1", price=399))]
    compare.hear(MAIN, IngestPayload(**{**several, "guild_name": "Main"}), now=ago(minutes=9))
    for minutes, one in ((8, {}), (7, LEGO)):
        heard(compare, SECOND, ago(minutes=minutes), **one)
    assert counts(compare) == {"main": 3, "second": 2, "on_both": 2}
    compare.hear(SECOND, IngestPayload(**{**several, "message_id": "another"}), now=ago(minutes=5))
    compare.flush(NOW)
    assert counts(compare) == {"main": 3, "second": 3, "on_both": 3} and compare.report(NOW)["channels"][0]["posts"] == 3


@pytest.mark.parametrize("hours", [40, 70])
def test_what_the_main_server_had_in_the_last_three_days_is_on_both(compare, hours):
    heard(compare, MAIN, ago(hours=hours))
    heard(compare, SECOND, NOW)
    assert counts(compare)["on_both"] == 1 and first(compare) == (0, 0, None)


def test_a_week_later_it_is_another_restock(compare):
    heard(compare, MAIN, ago(days=7))
    heard(compare, SECOND, NOW)
    assert counts(compare) == {"main": 1, "second": 1, "only_second": 1}


def test_what_the_apps_own_sources_had_is_no_gain(compare):
    heard(compare, OWN, ago(hours=5), server="shops")
    heard(compare, SECOND, NOW)
    heard(compare, SECOND, ago(hours=9), **LEGO)
    heard(compare, OWN, ago(hours=1), server="shops", **LEGO)
    assert counts(compare) == {"second": 2, "in_app": 2} and compare.report(NOW)["only_second"] == []


def test_repeats_within_a_day_count_once_with_the_lowest_price(compare, session_factory):
    for minutes, price in ((30, 54.99), (20, 49.99), (10, 59.99)):
        heard(compare, SECOND, ago(minutes=minutes), price=price)
    with session_factory() as db:
        row = db.execute(select(ServerPost)).scalar_one()
        channel = db.execute(select(ServerChannel).where(ServerChannel.name == "pokemon-restocks")).scalar_one()
    assert row.price_gbp == 49.99 and (channel.posts, channel.products, channel.different) == (3, 3, 1)


@pytest.mark.parametrize("change,why", [
    ({"title": "Used Nintendo Switch OLED, good condition", "url": "https://www.cashconverters.co.uk/p/1"}, None),
    ({"title": "Taylor Swift Eras Tour 2 tickets Wembley", "url": "https://www.ticketmaster.co.uk/event/1", "channel": "tickets"}, None),
    ({"title": "Samsung 65 inch QLED TV", "url": "https://www.currys.co.uk/p/2"}, "bulky"),
    ({"fields": [{"name": "Price", "value": "£54.99"}, {"name": "Status", "value": "Out of Stock"}]}, "sold_out"),
    ({"url": "https://www.pokemoncenter.com/product/1-2/x", "fields": [{"name": "Price", "value": "$54.99"}]}, "foreign"),
])
def test_what_nobody_here_can_buy_is_no_product(compare, change, why):
    fields = change.pop("fields", None) if (change := dict(change)) else None
    p = post(at=NOW, **change)
    if fields:
        p["embeds"][0]["fields"], p["embeds"][0]["description"] = fields, ""
    compare.hear(SECOND, IngestPayload(**p), now=NOW)
    compare.flush(NOW)
    assert counts(compare) == {} and not any(k.endswith(":product") for k in compare.stats)
    assert why is None or compare.stats[f"second:{why}"] == 1


def test_a_restock_after_a_sold_out_notice_is_who_was_first(compare):
    gone = post(at=ago(hours=5), server="Main")
    gone["embeds"][0].update(description="", fields=[{"name": "Price", "value": "£54.99"}, {"name": "Status", "value": "Out of Stock"}])
    compare.hear(MAIN, IngestPayload(**gone), now=ago(hours=5))
    heard(compare, SECOND, ago(minutes=30))
    heard(compare, MAIN, ago(minutes=5))
    assert first(compare) == (1, 0, 25.0)


def test_chatter_is_counted_without_its_words_or_its_writer(compare, session_factory):
    p = post(at=NOW)
    p["embeds"], p["content"] = [], "morning <@123456789> did anyone get one? mail me at someone@example.com"
    compare.hear(SECOND, IngestPayload(**p), now=NOW)
    compare.flush(NOW)
    with session_factory() as db:
        assert db.execute(select(func.count(ServerPost.id))).scalar_one() == 0
        assert db.execute(select(ServerChannel.posts).where(ServerChannel.name == "pokemon-restocks")).scalar_one() == 1


def test_an_offer_the_app_cannot_read_is_told(compare):
    heard(compare, SECOND, ago(minutes=5), title="Restock now", url="https://bit.ly/3xyz")
    assert compare.report(NOW)["unclear"] == 1


@pytest.mark.parametrize("price,profit,pays", [(50, 40.0, 1), (30, 60.0, 1), (89.99, 0.01, 0)])
def test_the_profit_is_for_the_price_that_was_posted_and_from_the_newest_deal(compare, session_factory, price, profit, pays):
    with session_factory() as db:
        for days, buy, net in ((20, 50, 90.0), (2, 50, 40.0), (9, 50, 70.0)):
            db.add(Deal(title=ETB, buy_url=ETB_URL, channel_name="x", buy_price_gbp=buy, avg_sold_price_gbp=110, net_profit_gbp=net, fee_amount_gbp=0, net_roi_pct=0, qualified=True, ingested_at=ago(days=days)))
        db.commit()
    heard(compare, SECOND, ago(minutes=3), price=price)
    r = compare.report(NOW)
    assert (r["only_second"][0]["price_gbp"], r["only_second"][0]["profit_gbp"]) == (price, profit)
    assert (r["winners"]["on_second"], r["winners"]["only_second"]) == (pays, pays)


def test_the_best_of_the_list_stands_first(compare, session_factory):
    with session_factory() as db:
        for title, url, net in ((ETB, ETB_URL, 41.5), (LEGO["title"], LEGO["url"], -12.0)):
            db.add(Deal(title=title, buy_url=url, channel_id="id-pokemon-restocks", buy_price_gbp=50, avg_sold_price_gbp=110, net_profit_gbp=net, fee_amount_gbp=0, net_roi_pct=0, qualified=net > 0,
                        ingested_at=ago(minutes=1)))
        db.commit()
    heard(compare, MAIN, ago(minutes=1), title="Dyson V15 Detect Vacuum", url="https://www.currys.co.uk/p/1", price=399, channel="#old-name", cid="id-pokemon-restocks")
    heard(compare, SECOND, ago(minutes=3), price=50)
    heard(compare, SECOND, ago(minutes=2), **{**LEGO, "price": 50})
    r = compare.report(NOW)
    assert r["winners"]["found_on_main"] == 1 and [p["profit_gbp"] for p in r["only_second"]] == [41.5, -12.0]


def test_channels_are_told_apart_by_their_number_and_keep_their_count_when_renamed(compare):
    heard(compare, SECOND, ago(minutes=9), channel="drops", cid="71")
    heard(compare, SECOND, ago(minutes=8), channel="drops", cid="72", **LEGO)
    heard(compare, MAIN, ago(minutes=2))
    heard(compare, SECOND, ago(minutes=1), channel="🎄drops-uk", cid="71")
    assert {c["name"]: (c["different"], c["first"], c["only_here"]) for c in compare.report(NOW)["channels"] if c["name"] != "chat"} == {"🎄drops-uk": (1, 1, 0), "drops": (1, 0, 1)}


def test_old_offers_go_but_the_counts_stay(compare, session_factory):
    heard(compare, MAIN, ago(days=5))
    heard(compare, SECOND, ago(days=5))
    heard(compare, SECOND, NOW, **LEGO)
    with session_factory() as db:
        assert db.execute(select(func.count(ServerPost.id)).where(ServerPost.server.startswith("m"))).scalar_one() == 0
    assert counts(compare) == {"main": 1, "second": 2, "on_both": 1, "only_second": 1}
    compare.settings.second_server = ""
    compare.flush(NOW + timedelta(days=90))  # also when no server is named any more
    with session_factory() as db:
        assert db.execute(select(func.count(ServerPost.id))).scalar_one() == 0


def test_another_server_starts_afresh_and_the_first_is_found_again(compare):
    heard(compare, SECOND, NOW)
    compare.settings.second_server = "Another One"
    assert heard(compare, SECOND, NOW, **LEGO) is False  # the reader still sends the old one's posts for a moment
    assert compare.store_channels([{"id": "1", "name": "x"}], "Second Test Server") == 0
    assert compare.report(NOW) == {"on": True, "since": None, "silent_since": None, "main_silent": False, "counting": False, "channels": []}
    compare.settings.second_server = " second  test SERVER "
    assert counts(compare) == {"second": 1, "only_second": 1}


@pytest.mark.parametrize("change", [{"second_server": ""}, {"discord_posts_enabled": False}])
def test_nothing_is_kept_while_no_server_is_named_or_the_main_one_is_switched_off(session_factory, change):
    compare = ServerCompare(session_factory, SimpleNamespace(**{"second_server": "Second Test Server", **change}))
    assert not heard(compare, MAIN) and not heard(compare, SECOND) and compare.store_channels([{"id": "1", "name": "x"}]) == 0
    with session_factory() as db:
        assert db.execute(select(func.count(ServerChannel.id))).scalar_one() == 0


def test_a_fault_while_writing_loses_that_post_only(compare, monkeypatch):
    real = compare._keep
    monkeypatch.setattr(compare, "_keep", lambda db, server, found, *rest: 1 / 0 if "LEGO" in found["title"] else real(db, server, found, *rest))
    for one in (LEGO, {}, DYSON):
        compare.hear(SECOND, IngestPayload(**post(at=NOW, **one)), now=NOW)
    compare.flush(NOW)
    assert counts(compare) == {"second": 2, "only_second": 2}
    odd = {**post(server="Main"), "timestamp": "0001-01-01T00:00:00+05:00"}
    compare.hear(MAIN, IngestPayload(**odd), now=NOW)
    compare.flush(NOW)
    assert counts(compare)["on_both"] == 1


def test_what_waits_when_another_server_is_named_is_not_counted_for_it(compare):
    compare.hear(SECOND, IngestPayload(**post(at=NOW)), now=NOW)
    compare.settings.second_server = "Another One"
    compare.flush(NOW)
    assert compare.report(NOW)["channels"] == []


@pytest.mark.asyncio
async def test_a_busy_database_loses_nothing_and_does_not_hold_up_the_end(compare, monkeypatch):
    from sqlalchemy.exc import OperationalError

    real, asked = compare._count, []

    def busy(read):
        asked.append(len(read))
        raise OperationalError("database is locked", None, Exception())

    monkeypatch.setattr(compare, "_count", busy)
    for one in ({}, LEGO, DYSON):
        compare.hear(SECOND, IngestPayload(**post(at=NOW, **one)), now=NOW)
    compare.flush(NOW)
    await compare.stop()
    assert compare.status()["waiting"] == 3 and asked == [3, 3]  # not each post by itself: every try waits five seconds
    compare._writing.acquire()  # a count that still hangs at the database
    monkeypatch.setattr("app.services.second_server.STOP_SECONDS", 0.05)
    await compare.stop()
    compare._writing.release()
    monkeypatch.setattr(compare, "_count", real)
    await compare.start()
    compare.flush(NOW)
    await compare.stop()
    assert counts(compare) == {"second": 3, "only_second": 3}


@pytest.mark.asyncio
async def test_a_long_queue_does_not_hold_up_the_end(compare, monkeypatch):
    from app.services import second_server

    monkeypatch.setattr(second_server, "STOP_SECONDS", 0)
    for _ in range(200):
        compare.hear(SECOND, IngestPayload(**post(at=NOW)), now=NOW)
    await compare.stop()
    assert compare.status()["waiting"] == 200


def test_a_fault_in_one_post_does_not_lose_the_next(compare, monkeypatch):
    from app.services import second_server

    real = second_server.products_in
    monkeypatch.setattr(second_server, "products_in", lambda payload: 1 / 0 if "LEGO" in payload.embeds[0].title else real(payload))
    compare.hear(SECOND, IngestPayload(**post(at=NOW, **LEGO)), now=NOW)
    compare.hear(SECOND, IngestPayload(**post(at=NOW)), now=NOW)
    compare.flush(NOW)
    assert counts(compare) == {"second": 1, "only_second": 1}


def test_a_post_waits_in_memory_and_never_at_the_database(compare, monkeypatch):
    monkeypatch.setattr(compare, "session_factory", lambda: 1 / 0)
    assert compare.hear(MAIN, IngestPayload(**post(server="Main")))
    compare.flush()  # (what it cannot write is told in the log, and is gone)
    assert compare.status()["waiting"] == 0


def test_one_reader_at_a_time_works_it_out(compare, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    made, real = [], compare._work_out
    monkeypatch.setattr(compare, "_work_out", lambda now: made.append(1) or real(now))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: compare.public(), range(16)))
    assert len(made) == 1


# ---- the app ---------------------------------------------------------------------------------------------------------
API = {"X-API-Key": "super-secret-ingest-key"}


@pytest.fixture
def named(client, app):
    assert client.post("/settings/integrations", data={"second_server": "Second Test Server"}).status_code == 200
    begin(app.state.server_compare, datetime.now(timezone.utc) - timedelta(days=5), datetime.now(timezone.utc))
    return client


def products(app):
    app.state.server_compare.flush()
    with app.state.session_factory() as db:
        return db.execute(select(ServerPost.title)).scalars().all()


def test_nothing_but_a_count_comes_of_a_post_of_the_second_server(named, app, monkeypatch):
    app.state.settings.second_server_live = False

    async def never(*args, **kwargs):
        raise AssertionError("a post of the second server must not go this way")

    monkeypatch.setattr("app.routers.ingest.handle_payload", never)
    before = app.state.worker_pool.stats.copy()
    assert named.post("/api/forwarder/second", json=post(), headers=API).json() == {"status": "counted"}
    assert named.post("/api/forwarder/second/channels", json={"channels": [{"id": "7", "name": "quiet-one", "category": "INFO"}]}, headers=API).json()["stored"] == 1
    assert app.state.worker_pool.stats == before and app.state.worker_pool.queue.qsize() == 0
    with app.state.session_factory() as db:
        for table in (Deal, BacklogLead, BlockedPost):
            assert db.execute(select(func.count(table.id))).scalar_one() == 0
    assert products(app) == [ETB]
    assert "pokemon-restocks" not in named.get("/api/channels").text


def _reader_says(app, channels, minutes=(3, 0)):
    for ago_ in minutes:
        app.state.forwarder_monitor.record_heartbeat({"connected": True, "guild": "Main", "channels_watched": channels}, now=datetime.now(timezone.utc) - timedelta(minutes=ago_))


def test_it_stands_in_while_the_main_server_is_gone_and_only_then(named, app):
    """The owner, 30 Dec 2026, with the main server lost: "just pull data from [the second one's] channels for now"."""
    app.state.settings.second_server_live = False
    send = lambda **kw: named.post("/api/forwarder/second", json=post(**kw), headers=API).json()
    _reader_says(app, 484)
    assert send() == {"status": "counted"}
    _reader_says(app, 0, minutes=(1, 0))
    assert send() == {"status": "counted"}  # the reader has only just started
    _reader_says(app, 484)
    _reader_says(app, 0)
    assert send(**DYSON)["status"] != "counted" and app.state.worker_pool.stats["second_server_stood_in"] == 1
    page = named.get("/settings/second-server").text
    assert "stands in for it" in page
    app.state.settings.second_server_stands_in = False
    assert send(**LEGO) == {"status": "counted"} and "stands in for it" not in named.get("/settings/second-server").text
    app.state.settings.second_server_stands_in = True
    _reader_says(app, 484)
    assert send(**LEGO) == {"status": "counted"}
    assert sorted(products(app)) == sorted([ETB, DYSON["title"], LEGO["title"]])  # counted all the same


def test_a_stand_in_post_goes_through_the_same_gates_and_does_not_name_its_server(named, app, monkeypatch):
    seen = []

    async def handle(app_, payload):
        seen.append((payload.guild_name, payload.channel_name, payload.embeds[0].title))
        return {"status": "queued"}

    monkeypatch.setattr("app.routers.ingest.handle_payload", handle)
    _reader_says(app, 0)
    assert named.post("/api/forwarder/second", json=post(), headers=API).json() == {"status": "queued"}
    assert seen == [("Second server", "pokemon-restocks", ETB)]
    assert named.post("/api/forwarder/second", json=post(server="A third one"), headers=API).json() == {"status": "off"} and len(seen) == 1
    assert app.state.forwarder_monitor.last_ingest_at is None  # the alert that the main server is silent stays


BRAND = "Zebra Quartz Resellers"


def _signed(**kw):
    """A post that has its server's name everywhere a monitor puts it."""
    one = post(server=BRAND, cid=str(7_000 + next(MESSAGES)), **kw)
    embed = one["embeds"][0]
    url = embed["url"]
    one["content"] = f"ZEBRA-QUARTZ RESELLERS find! Join https://discord.gg/zebraquartz {one['content']}"
    one["attachments"] = ["https://cdn.discordapp.com/attachments/1/zebra%20quartz%20resellers.png"]
    embed.update(footer_text=f"{BRAND} | v2.1", author_name="ZebraQuartz Monitors", author_url="https://zebraquartz.example/", image_url="https://cdn.zebraquartz.example/a.png",
                 url=f"https://links.zebra-quartz.example/go?url={url}", description=f"In stock. Set-up: https://zebraquartz.example/help via zebraquartzresellers")
    embed["fields"].append({"name": "Zebra Quartz links", "value": f"[{BRAND}](https://zebraquartz.example/atc) [Page]({url})"})
    return one


@pytest.mark.parametrize("typed", [BRAND, "zebra quartz", "zebra", "123456789012345678"])
def test_its_name_is_nowhere_a_stranger_can_read(client, app, monkeypatch, typed):
    """What a post says is public, and more than half of all monitors sign their posts with the server's name."""
    from fastapi.testclient import TestClient

    from app.services import fast_price
    from app.services.fast_price import FastPrice
    from app.services.notifier import build_deal_alert
    from tests.test_fast_price import _comp

    async def sales(query, **kw):
        return [_comp(p, n=n) for n, p in enumerate((100, 105, 110))], True

    told = []

    async def tell(deal, settings, **kw):
        alert = build_deal_alert(deal, "https://deals.example/r/1", alert_reason=kw["alert_reason"], user_id=1)
        told.append(repr((alert.headline, alert.lines, alert.links)))
        return {}

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", sales)
    monkeypatch.setattr("app.services.worker.send_deal_notifications", tell)
    pool = app.state.worker_pool
    pool.fast_price = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True, "deal_ai_enabled": False}))
    app.state.settings.deal_ai_enabled = False  # as in production
    client.post("/settings/integrations", data={"second_server": typed})
    _reader_says(app, 0)
    say = lambda **kw: client.post("/api/forwarder/second", json=_signed(**kw), headers=API).json()
    assert say(title="Used Nintendo Switch OLED, good condition", channel="restocks")["status"] == "ignored"
    assert say(title="Raffle: Pokemon 151 Ultra Premium Collection, enter the free draw now", url="https://www.smythstoys.com/uk/en-gb/draw/1", channel="uk-raffles")["status"] != "counted"
    assert say(**LEGO, channel="lego")["status"] == say(channel="zebra-quartz-pokemon-restocks")["status"] == "queued"
    end = time.monotonic() + 10
    while pool.queue._unfinished_tasks and time.monotonic() < end:
        time.sleep(0.05)
    with app.state.session_factory() as db:
        deals = db.execute(select(Deal)).scalars().all()
        assert any(d.title == ETB and d.buy_url == ETB_URL and d.qualified for d in deals)
        for table in (Deal, BacklogLead, BlockedPost, Raffle):
            for row in db.execute(select(table)).scalars():
                assert "zebra" not in " ".join(str(getattr(row, c.name)) for c in table.__table__.columns).lower(), table
    assert "Prismatic" in " ".join(told) and "zebra" not in " ".join(told).lower()
    guest, seen = TestClient(app), {}
    for path in (f"/api/blocked?day={datetime.now(timezone.utc):%Y-%m-%d}", "/api/backlog", "/api/raffles", "/api/channels", "/raffles", "/health", "/", "/api/second-server"):
        seen[path] = guest.get(path).text
        assert "zebra" not in seen[path].lower(), path
    assert "Nintendo Switch OLED" in seen[next(iter(seen))] and "Prismatic" in seen["/"]


def test_a_product_that_is_called_like_the_server_keeps_its_name():
    one = IngestPayload(**post(title="Lantern Lamp by Lantern", url="https://www.johnlewis.com/lantern-lamp/p7", channel="lantern-finds", server="Lantern Lights Club"))
    out = without_its_name(one, "lantern")
    assert (out.embeds[0].title, out.embeds[0].url, out.channel_name, out.guild_name) == ("Lantern Lamp by Lantern", "https://www.johnlewis.com/lantern-lamp/p7", "finds", "Second server")
    plain = IngestPayload(**post(server="Second Test Server"))
    assert without_its_name(plain, "second test server").model_dump() == {**plain.model_dump(), "guild_name": "Second server"}


def test_used_goods_single_cards_and_chat_of_the_stand_in_are_left_out_as_ever(named, app):
    _reader_says(app, 0)
    for one in (dict(title="Used Nintendo Switch OLED, good condition", channel="restocks"), dict(title="Charizard ex 199/165 Special Illustration Rare", channel="tcg-singles"),
                dict(title="who is going saturday", channel="general-chat")):
        assert named.post("/api/forwarder/second", json=post(**one), headers=API).json()["status"] == "ignored"
    with app.state.session_factory() as db:
        assert db.execute(select(func.count(Deal.id))).scalar_one() == 0


@pytest.mark.parametrize("given, kept", [
    ("https://www.amazon.co.uk/dp/B0ABCDEFGH?tag=zebraquartz-21&th=1", "https://www.amazon.co.uk/dp/B0ABCDEFGH?th=1"),
    ("https://www.amazon.co.uk/dp/B0ABCDEFGH?tag=zebra-21", "https://www.amazon.co.uk/dp/B0ABCDEFGH?tag=zebra-21"),  # a word of a longer name: it says nothing by itself
    ("https://www.argos.co.uk/product/1234567?utm_source=ZebraQuartzResellers", "https://www.argos.co.uk/product/1234567"),
    ("https://tool.example/r?u=https%3A%2F%2Fwww.amazon.co.uk%2Fdp%2FB0ABCDEFGH%3Ftag%3Dzebraquartz-21", "https://www.amazon.co.uk/dp/B0ABCDEFGH"),
    ("https://zebraquartz.example/r?u=https%3A%2F%2Fwww.argos.co.uk%2Fproduct%2F1234567%3Futm_source%3Dzebra-quartz", "https://www.argos.co.uk/product/1234567"),
    ("https://zebraquartz.example/r/ab12", ""),
    ("https://www.argos.co.uk/product/1234567?a=1%202&b=x", "https://www.argos.co.uk/product/1234567?a=1%202&b=x"),
])
def test_a_shops_link_loses_the_tag_with_the_name_and_not_itself(given, kept):
    one = IngestPayload(**post(server=BRAND))
    one.embeds[0].url, one.content = given, f"Buy: {given}"
    out = without_its_name(one, BRAND)
    assert (out.embeds[0].url, out.content) == (kept, f"Buy: {kept}".strip() if kept else out.content)
    assert "zebraquartz" not in out.content.lower()


def test_the_key_is_asked_for(named):
    for path, body in (("/api/forwarder/second", post()), ("/api/forwarder/second/channels", {"channels": []})):
        assert named.post(path, json=body).status_code == 401
        assert named.post(path, json=body, headers={"X-API-Key": "wrong"}).status_code == 401


def test_the_main_servers_posts_are_counted_only_while_a_second_is_named(client, app):
    client.post("/api/ingest", json=post(server="Main"), headers=API)
    assert products(app) == []
    client.post("/settings/integrations", data={"second_server": "Second Test Server"})
    client.post("/api/ingest", json=post(server="Main", title="LEGO Star Wars Venator 75367", url="https://www.johnlewis.com/lego-75367/p1", price=399.99), headers=API)
    assert products(app) == ["LEGO Star Wars Venator 75367"]


def test_the_reader_is_told_the_name_and_only_with_the_key(named, app):
    beat = {"connected": True, "guild": "Main", "second": {"found": True, "channels": 41, "sent_1h": 12}}
    assert named.post("/api/forwarder/heartbeat", json=beat).status_code == 401
    assert named.post("/api/forwarder/heartbeat", json=beat, headers=API).json() == {"status": "ok", "second_server": "Second Test Server"}
    assert "41 channels, 12 posts" in named.get("/settings/second-server").text
    named.post("/settings/integrations", data={"clear_second_server": "1"})
    assert named.post("/api/forwarder/heartbeat", json=beat, headers=API).json()["second_server"] == ""


def test_saving_another_key_keeps_what_was_counted(named, app):
    named.post("/api/forwarder/second", json=post(), headers=API)
    named.post("/settings/integrations", data={"second_server": "Second Test Server", "reddit_client_id": "abc"})
    assert products(app) == [ETB]
    assert app.state.server_compare.report()["products"]["second"] == 1


def test_strangers_get_numbers_and_no_names(named, app):
    from fastapi.testclient import TestClient

    named.post("/api/forwarder/second", json=post(), headers=API)
    assert products(app) == [ETB]
    guest = TestClient(app)
    text = guest.get("/api/second-server").text
    assert guest.get("/api/second-server").json()["products"]["second"] == 1
    for word in ("Second Test", "pokemon", "Prismatic", "argos", "MONITORS", "54.99"):
        assert word.lower() not in text.lower() and word.lower() not in guest.get("/health").text.lower()
    assert guest.get("/settings/second-server", follow_redirects=False).status_code == 303


def test_the_page_shows_it_and_escapes_it(named, app):
    named.post("/api/forwarder/second", json=post(title="Pokemon <script>alert(1)</script> Elite Trainer Box"), headers=API)
    assert len(products(app)) == 1
    page = named.get("/settings/second-server").text
    assert "Second Test Server" in page and "Only on the second server" in page and "#pokemon-restocks" in page
    assert "<script>alert(1)" not in page


def test_the_page_says_when_the_count_starts_and_is_found_from_the_settings(client, app):
    client.post("/settings/integrations", data={"second_server": "Second Test Server"})
    assert "/settings/second-server" in client.get("/settings/integrations").text
    assert "Waiting for your Discord reader" in client.get("/settings/second-server").text
    begin(app.state.server_compare, datetime.now(timezone.utc))
    assert "The count starts" in client.get("/settings/second-server").text


@pytest.mark.parametrize("days", [0, 4])
def test_the_page_promises_no_date_while_the_main_server_is_gone(client, app, days):
    client.post("/settings/integrations", data={"second_server": "Second Test Server"})
    now = datetime.now(timezone.utc)
    begin(app.state.server_compare, now - timedelta(days=days), now, servers=(SECOND,))
    _reader_says(app, 0)
    page = client.get("/settings/second-server").text
    assert "Nothing comes from the main server" in page and "The count starts on" not in page and "After 0" not in page


# ---- the reader at home ----------------------------------------------------------------------------------------------
class Http:
    def __init__(self, *answers):
        self.sent, self.answers = [], list(answers)

    async def post(self, url, json=None, headers=None, **kw):
        self.sent.append((url, json, headers))
        answer = self.answers.pop(0) if self.answers else httpx.Response(202, json={"status": "ok"})
        if isinstance(answer, Exception):
            raise answer
        return answer


def guild(id, name, channels=()):
    return SimpleNamespace(id=id, name=name, text_channels=list(channels), channels=list(channels))


def reader(*guilds, http=None, second="second test server"):
    mod = _load_forwarder_module()
    mod.SECOND_RETRY_SECONDS = 0
    client = mod.ReadOnlyForwarderClient(target_guild_id=1, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest", ingest_secret="k",
                                         http_client=http or Http(), second_url=mod.default_second_url("https://deals.example.com/api/ingest"))
    type(client).guilds = property(lambda self: list(guilds))
    client.second_name = second
    return client


def message(guild_, content="hello"):
    return SimpleNamespace(guild=guild_, channel=SimpleNamespace(id=5, name="drops"), content=content, embeds=[], attachments=[], id=9, created_at=NOW)


@pytest.mark.parametrize("wanted, found", [("second test server", 2), ("second test", 2), ("2", 2), ("main", None), ("1", None), ("nobody", None), ("", None)])
def test_the_server_is_found_by_name_and_never_the_main_one(wanted, found):
    client = reader(guild(1, "Main"), guild(2, "Second Test Server"), guild(3, "Friends"), second=wanted)
    assert getattr(client.second_guild(), "id", None) == found


def test_a_part_of_the_name_that_fits_two_servers_picks_neither():
    client = reader(guild(1, "Main"), guild(2, "Second Test Server"), guild(3, "Second Test Club"), second="second test")
    assert client.second_guild() is None and client.second_status()["several"] is True
    client.second_name = "second test club"
    assert client.second_guild().id == 3 and client.second_status()["several"] is False


@pytest.mark.asyncio
async def test_its_posts_go_to_their_own_address_and_a_third_servers_nowhere():
    http, main, second, third = Http(), guild(1, "Main"), guild(2, "Second Test Server"), guild(3, "Friends")
    client = reader(main, second, third, http=http)
    for g in (second, third):
        await client.on_message(message(g))
    await asyncio.sleep(0.05)
    assert [url for url, *_ in http.sent] == ["https://deals.example.com/api/forwarder/second"]
    assert http.sent[0][2]["X-API-Key"] == "k" and client.second_status() == {"found": True, "several": False, "channels": 0, "sent_1h": 1}


@pytest.mark.asyncio
async def test_a_price_filled_in_later_is_sent_for_either_server_and_to_its_own_address():
    http, main, second, third = Http(), guild(1, "Main"), guild(2, "Second Test Server"), guild(3, "Friends")
    client = reader(main, second, third, http=http)
    for g in (main, second, third):
        before, after = message(g, "PS5 Pro"), message(g, "PS5 Pro £699 https://www.argos.co.uk/product/1234567")
        before.created_at = after.created_at = datetime.now(timezone.utc)
        await client.on_message_edit(before, after)
    await asyncio.sleep(0.05)
    assert sorted(url.rsplit("/api/", 1)[1] for url, *_ in http.sent) == ["forwarder/second", "ingest"]


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["", "second test server", "nobody"])
async def test_the_main_servers_posts_go_the_same_way_as_ever(second):
    http, main = Http(), guild(1, "Main")
    await reader(main, guild(2, "Second Test Server"), http=http, second=second).on_message(message(main))
    await asyncio.sleep(0.05)
    assert [url for url, *_ in http.sent] == ["https://deals.example.com/api/ingest"]


@pytest.mark.asyncio
async def test_back_in_the_main_server_it_fetches_what_it_missed():
    main, other = guild(1, "Main"), guild(2, "Second Test Server")
    client, fetched = reader(main, other), []

    async def catch_up(g, **kw):
        fetched.append(g.name)

    client.catch_up = catch_up
    for joined in (other, main):
        await client.on_guild_join(joined)
    await asyncio.sleep(0)
    assert fetched == ["Main"]


@pytest.mark.asyncio
async def test_the_heartbeats_answer_switches_it_on_and_off():
    http = Http(httpx.Response(202, json={"status": "ok", "second_server": "Second  Test Server"}), httpx.Response(202, json={"status": "ok"}),
                httpx.Response(202, json={"status": "ok", "second_server": ""}), httpx.Response(202, text="fine"))
    client = reader(guild(1, "Main"), guild(2, "Second Test Server"), http=http, second="")
    client.heartbeat_url = "https://deals.example.com/api/forwarder/heartbeat"
    client.heartbeat_payload = lambda: {}
    names = []
    for _ in range(4):
        assert await client.send_heartbeat() is True
        names.append(client.second_name)
    assert names == ["second test server", "second test server", "", ""]  # an answer that says nothing changes nothing


@pytest.mark.asyncio
@pytest.mark.parametrize("answers, tries, ok", [([httpx.ConnectError("x")], 2, True), ([httpx.Response(502), httpx.Response(502)], 2, False), ([httpx.Response(401)], 1, False)])
async def test_a_post_that_does_not_arrive_is_tried_once_more(answers, tries, ok):
    http = Http(*answers)
    assert await reader(http=http).send_second({"content": "x"}) is ok
    assert len(http.sent) == tries
