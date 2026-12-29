"""29 Dec 2026: reminders of Topps UK's releases (services/topps_calendar.py). The posts are real ones of 28 Dec 2026, shortened."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import BlockedPost, Drop, User
from app.routers.ingest import handle_payload
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services import topps_calendar as tc
from app.services.drop_calendar import CARDS, TOPPS, DropCalendar, _Unfit, read_entry
from app.services.scarcity import LONDON

SCRAPER, FLIPS = "⚡┇topps-uk-scraper", "🐬┇online-flips"
PAGE = "https://uk.topps.com/pages/"


def uk(when: str) -> datetime:
    return datetime.fromisoformat(when).replace(tzinfo=LONDON).astimezone(timezone.utc)


def calendar_post(title, slug, *dates, at="2026-12-28T11:41", author="Topps UK Release Calendar", url=""):
    return IngestPayload(guild_name="g", channel_name=SCRAPER, channel_id="71", category_name="TCG", timestamp=uk(at).isoformat(), embeds=[EmbedPayload(
        title=title, url=url or PAGE + slug, author_name=author, footer_text="Monitors v2.0.0 | HOUSE OF RESELL x Zephyr Monitors [11:41:52]",
        fields=[EmbedFieldPayload(name="Type", value="New Product"), *(EmbedFieldPayload(name=n, value=v) for n, v in dates),
                EmbedFieldPayload(name="Links", value="[StockX](https://stockx.com/search?s=x)")])])


KIT = calendar_post("2027 Topps Collector Kit", "topps-collector-kit", ("Release Date", "2027-01-07"), at="2026-12-28T11:02")
UPDATE = calendar_post("2026 Topps Update Series Baseball", "topps-updates-baseball", ("Release Date", "<t:1791986400>"), at="2026-12-28T11:17")
SAPPHIRE = calendar_post("2026 Topps Chrome® Baseball Update Series Sapphire Edition", "topps-chrome-updates-baseball-sapphire-edition", ("Release Date", "2027-01-06"))
BOWMAN = calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-04"), at="2026-12-28T11:51")


def typed_post(words, slug="", preview="", at="2026-12-28T14:09", channel=FLIPS):
    return IngestPayload(guild_name="g", channel_name=channel, channel_id="72", category_name="FLIPS", timestamp=uk(at).isoformat(), content=words,
                         embeds=[EmbedPayload(title=preview, url=PAGE + slug, description=preview)] if preview else [])


COMPOSITE = typed_post("""**__⭐ 2026 Topps Composite Formula 1  ⭐__**

⏰ **Release Date** - Tomorrow, 2pm
➡️**Price:** See below
➡️**Resell:** Around £200
➡️**Risk Rating:** 0/5
📎Information - https://uk.topps.com/pages/topps-composite-formula-1
📎Link - Topps UK scraper in TCG Hub will ping the link on release

Second release tomorrow, usually smaller stock so expect a super fast sell out. Previous retail was £150 and resell is around £200.""",
                       "topps-composite-formula-1", "Topps Composite Formula 1®")
DEVILS = typed_post("""**__⭐ Topps® The Red Devils Manchester United 2026/27  ⭐__**

⏰ **Release Date** - Tomorrow, 1pm
➡️**Price:** See below
📎Information - https://uk.topps.com/pages/topps-the-red-devils-manchester-united""",
                    "topps-the-red-devils-manchester-united", "Topps The Red Devils Manchester United", at="2026-12-28T19:12")
BASKETBALL = typed_post("""__⭐** 2026-27 Topps Chrome Basketball - PRE-ORDER**⭐__
⏰ **Release Date** - Tomorrow, 3pm
📎 Information - https://uk.topps.com/pages/topps-chrome-basketball

__Jumbo Box__
➡️ **Price**:  Around £630
__Hobby Box__
➡️ **Price**:  Around £330""", "topps-chrome-basketball", "Topps Chrome® Basketball Hobby Boxes | Official Topps Store", at="2026-12-28T13:59")


class World:
    def __init__(self, app):
        self.app, self.now, self.told, self.reached = app, uk("2026-12-28T11:00"), [], True

        async def notify(user_id, title, body, drops):
            self.told.append((title, body, drops))
            return self.reached

        self.calendar = app.state.drop_calendar = DropCalendar(app.state.settings, app.state.session_factory, notify, now=lambda: self.now)

    def post(self, *payloads) -> list[dict]:
        results = []
        for payload in payloads:
            self.now = datetime.fromisoformat(payload.timestamp)
            results.append(asyncio.run(handle_payload(self.app, payload)))
        return results

    def tell(self, at: str) -> list:
        self.now, before = uk(at), len(self.told)
        asyncio.run(self.calendar.tell())
        return self.told[before:]

    def rows(self) -> list[Drop]:
        with self.app.state.session_factory() as db:
            return list(db.execute(select(Drop).order_by(Drop.opens_at_uk, Drop.id)).scalars())

    def kept(self) -> list[tuple]:
        return [(r.title, r.edition, r.opens_at_uk, r.time_stated, r.alerts) for r in self.rows()]


@pytest.fixture()
def world(test_settings):
    from app.main import create_app
    from app.services.worker import get_or_create_runtime_settings

    app = create_app(test_settings)
    with app.state.session_factory() as db:
        for user in db.execute(select(User)).scalars().all():
            get_or_create_runtime_settings(db, test_settings, user.id)
    return World(app)


# ---- the release calendar's posts ---------------------------------------------------------------------------------
def test_the_four_real_calendar_posts(world):
    results = world.post(KIT, UPDATE, SAPPHIRE, BOWMAN)
    assert [r["reason"] for r in results] == ["release_calendar"] * 4
    assert world.kept() == [("2026 Bowman's Best Baseball", "Pre-order", "2027-01-04", False, True),
                            ("2026 Topps Chrome® Baseball Update Series Sapphire Edition", "", "2027-01-06", False, True),
                            ("2027 Topps Collector Kit", "", "2027-01-07", False, False)]  # listed, and no phone rings for it. The one of 14 October is over
    assert {(r.lane, r.shop, r.source) for r in world.rows()} == {(CARDS, "Topps UK", TOPPS)}
    with world.app.state.session_factory() as db:  # for the daily check
        said = {p.title: p.why for p in db.execute(select(BlockedPost).where(BlockedPost.reason == "release_calendar")).scalars()}
    assert said == {"2026 Bowman's Best Baseball": "reminder: pre-order Mon 4 Jan", "2026 Topps Chrome® Baseball Update Series Sapphire Edition": "reminder: Wed 6 Jan",
                    "2027 Topps Collector Kit": "listed: Thu 7 Jan", "2026 Topps Update Series Baseball": "no card release with a day ahead"}


def test_a_day_without_an_hour_is_told_the_evening_before_and_in_the_morning(world):
    world.post(KIT, SAPPHIRE, BOWMAN)
    assert not world.tell("2026-12-28T12:00") and not world.tell("2027-01-03T17:59")  # a week ahead it is no reminder
    (title, body, ids), = world.tell("2027-01-03T18:00")
    assert title == "OPENS MON 4 JAN: 2026 Bowman's Best Baseball (Pre-order)" and "at Topps UK" in body and "The hour is not known" in body
    assert not world.tell("2027-01-03T18:01") and not world.tell("2027-01-04T07:59")
    (title, body, _), = world.tell("2027-01-04T08:00")
    assert title == "OPENS TODAY: 2026 Bowman's Best Baseball (Pre-order)" and not world.tell("2027-01-04T08:01")
    assert world.tell("2027-01-05T18:00")[0][0].startswith("OPENS WED 6 JAN: 2026 Topps Chrome® Baseball Update") and world.tell("2027-01-06T08:00")
    assert not world.tell("2027-01-06T18:00") and not world.tell("2027-01-07T08:00")  # the kit
    assert len(world.told) == 4


@pytest.mark.parametrize("said,opens", [
    ("2027-01-07", "2027-01-07"), ("<t:1799420400>", "2027-01-08T15:00"), ("<t:1799420400:F>", "2027-01-08T15:00"), ("2027-01-08T15:00:00Z", "2027-01-08T15:00"),
    ("2027-01-08T10:00:00-05:00", "2027-01-08T15:00"), ("2027-01-08 15:00", "2027-01-08T15:00"),
    ("<t:1799366400>", "2027-01-08"), ("2027-01-08T00:00:00", "2027-01-08"),  # midnight: the monitor does not know the hour
    ("2027-04-20T23:00:00Z", "2027-04-21"), ("2027-04-21T00:00:00Z", "2027-04-21"),  # midnight in London, and in UTC, in summer
    ("7 January 2027", "2027-01-07"), ("Friday, 10am", "2027-01-01T10:00"), ("Tomorrow at 3", "2026-12-29"),  # nobody means three in the night
    ("Tomorrow, 9am EST", "2026-12-29T14:00"), ("Today, 3pm", "2026-12-28T15:00"),
    ("TBC", ""), ("January 2027", ""), ("2026-12-27", ""), ("2028-01-07", ""), ("Now live", ""), ("Today, 11:30", ""), ("2027-13-45", ""), ("<t:99999999999>", ""), ("", ""),
])
def test_the_ways_a_date_is_written(said, opens):
    now = uk("2026-12-28T11:41")
    assert tc._opens(said, now, now) == opens


def test_one_page_has_a_pre_order_and_a_release(world):
    world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-04"), ("Release Date", "2027-01-27")))
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2027-01-04"), ("", "2027-01-27")]
    world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Release Date", "2027-02-03"), at="2026-12-29T09:00"))  # put off
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2027-01-04"), ("", "2027-02-03")]


def test_a_day_that_moves_after_it_was_told_is_told_as_a_new_one(world):
    world.post(BOWMAN)
    world.tell("2027-01-03T18:00")
    world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-11"), at="2027-01-03T20:00"))
    assert not world.tell("2027-01-03T20:01") and not world.tell("2027-01-04T05:59")
    (title, body, _), = world.tell("2027-01-04T08:00")
    assert title.startswith("NEW TIME MON 11 JAN") and "it was Mon 4 Jan" in body
    assert world.tell("2027-01-11T08:00")[0][0].startswith("OPENS TODAY")


@pytest.mark.parametrize("payload", [
    calendar_post("Topps NOW® Lamine Yamal", "topps-now", ("Release Date", "2027-01-07")),  # one card
    calendar_post("Pokemon Day Kit", "x", ("Release Date", "2027-01-07")),
    calendar_post("2027 Topps Series 1 Baseball", "", ("Release Date", "2027-01-07"), url="https://uk.topps.com/"),
    calendar_post("2027 Topps Series 1 Baseball", "topps-series-1", ("Release Date", "TBC"))])
def test_what_gets_no_place_on_the_calendar(world, payload):
    assert world.post(payload)[0]["reason"] == "release_calendar" and not world.rows()


@pytest.mark.parametrize("payload", [
    calendar_post("2027 Topps Series 1 Baseball", "x", ("Release Date", "2027-01-07"), url="https://www.topps.com/pages/topps-series-1"),  # the American shop
    calendar_post("Topps Flagship Premier League 2026/27 Super Tin 3", "x", ("Price", "19.99 GBP"), ("Release Date", "2027-01-07"), author="Topps UK_ALT2")])
def test_other_posts_go_on_as_before(world, payload):
    assert world.post(payload)[0].get("reason") != "release_calendar" and not world.rows()


# ---- what members type --------------------------------------------------------------------------------------------
def test_the_hour_comes_from_the_typed_post(world):
    results = world.post(BASKETBALL, COMPOSITE)
    assert all(r.get("reason") != "release_calendar" for r in results)  # they are priced, or not, as before
    assert world.kept() == [("2026 Topps Composite Formula 1", "", "2026-12-29T14:00", True, True), ("2026-27 Topps Chrome Basketball", "Pre-order", "2026-12-29T15:00", True, True)]
    assert not world.tell("2026-12-28T17:59")
    (title, body, ids), = world.tell("2026-12-28T18:00")  # both in one message
    assert title == "2 DROPS COMING, THE FIRST TUE 29 DEC 14:00" and len(ids) == 2
    assert body.splitlines()[:2] == ["Tue 29 Dec 14:00: 2026 Topps Composite Formula 1", "Tue 29 Dec 15:00: 2026-27 Topps Chrome Basketball (Pre-order)"]
    world.post(DEVILS)
    (title, body, _), = world.tell("2026-12-28T19:13")  # typed after that: at once
    assert title == "OPENS TUE 29 DEC 13:00: Topps® The Red Devils Manchester United 2026/27" and "hour" not in body
    assert not world.tell("2026-12-29T08:00")
    assert [world.tell(f"2026-12-29T{at}")[0][0].split(":")[0] + at for at in ("12:45", "13:45", "14:45")] == ["OPENS AT 1312:45", "OPENS AT 1413:45", "OPENS AT 1514:45"]
    assert not world.tell("2026-12-29T15:10") and len(world.told) == 5


def test_an_hour_learned_after_the_evenings_message_is_told_at_once_and_is_no_new_time(world):
    world.post(calendar_post("Topps The Red Devils Manchester United", "topps-the-red-devils-manchester-united", ("Release Date", "2026-12-29")))
    assert "The hour is not known" in world.tell("2026-12-28T18:00")[0][1]
    world.post(DEVILS)
    assert len(world.rows()) == 1
    (title, body, _), = world.tell("2026-12-28T19:13")
    assert title.startswith("OPENS TUE 29 DEC 13:00") and "it was" not in body and not world.tell("2026-12-28T19:14")
    world.post(calendar_post("Topps The Red Devils Manchester United", "topps-the-red-devils-manchester-united", ("Release Date", "2026-12-29"), at="2026-12-28T20:00"))
    assert world.rows()[0].opens_at_uk == "2026-12-29T13:00"  # the calendar's next post does not undo it
    assert not world.tell("2026-12-28T20:01") and not world.tell("2026-12-29T08:00") and world.tell("2026-12-29T12:45")


def test_an_hour_learned_on_the_day_itself(world):
    world.post(calendar_post("Topps The Red Devils Manchester United", "topps-the-red-devils-manchester-united", ("Release Date", "2026-12-29")))
    assert world.tell("2026-12-28T18:00") and world.tell("2026-12-29T08:00")[0][0].startswith("OPENS TODAY")
    world.post(typed_post(DEVILS.content.replace("Tomorrow, 1pm", "Today, 3pm"), at="2026-12-29T10:00"))
    assert world.tell("2026-12-29T10:01")[0][0].startswith("OPENS TUE 29 DEC 15:00") and world.tell("2026-12-29T14:45")[0][0].startswith("OPENS AT 15:00")


def test_a_second_release_of_the_same_page_is_told_again(world):
    world.post(COMPOSITE)
    assert world.tell("2026-12-28T18:00") and world.tell("2026-12-29T13:45")
    world.post(typed_post(COMPOSITE.content.replace("Tomorrow, 2pm", "Tomorrow, 4pm"), at="2027-01-20T12:00"))
    assert len(world.rows()) == 1 and world.tell("2027-01-20T18:00")[0][0].startswith("OPENS THU 21 JAN 16:00") and world.tell("2027-01-21T15:45")


@pytest.mark.parametrize("words", [
    "⭐ 2026 Topps Composite Formula 1 ⭐\nhttps://uk.topps.com/pages/topps-composite-formula-1\nRelease was at 2pm, all gone now",  # no date line
    "⭐ 2026 Topps Composite Formula 1 ⭐\n⏰ Release Date - Tomorrow, 2pm\nNo page yet",
    "Tomorrow's Topps\n⏰ Release Date - Tomorrow, 2pm\nhttps://uk.topps.com/pages/topps-composite-formula-1\nhttps://uk.topps.com/pages/topps-chrome-basketball",  # whose hour is it?
    "⭐ Topps Composite ⭐\n⏰ Release Date - Tomorrow, 2pm\n⭐ Topps Chrome ⭐\n⏰ Release Date - Friday, 3pm\nhttps://uk.topps.com/pages/topps-composite-formula-1",
    "⭐ Pokemon 151 ⭐\n⏰ Release Date - Tomorrow, 2pm\nhttps://www.pokemoncenter.com/en-gb/product/1",
    "⭐ 2026 Topps Composite Formula 1 ⭐\n⏰ Release Date - TBC\nhttps://uk.topps.com/pages/topps-composite-formula-1",
    "⭐ 2026 Topps Composite Formula 1 ⭐\n⏰ Release Date -\n➡️Delivery: tomorrow\nhttps://uk.topps.com/pages/topps-composite-formula-1"])
def test_typed_posts_that_say_too_little(world, words):
    world.post(typed_post(words))
    assert not world.rows()


def test_tomorrow_is_the_day_after_the_post_was_written(world):
    world.now = uk("2026-12-29T09:00")  # it comes in late, after the home server was off
    asyncio.run(handle_payload(world.app, COMPOSITE))
    assert world.rows()[0].opens_at_uk == "2026-12-29T14:00"


def test_a_draw_that_is_typed_so_is_told_as_a_draw_and_reminded_of(world):
    world.post(typed_post("⭐ 2026 Topps McLaren 1K ⭐\n⏰ Release Date - Tomorrow, 2pm\nEQL raffle, enter here: https://uk.topps.com/pages/topps-mclaren-1k"))
    assert [k[2] for k in world.kept()] == ["2026-12-29T14:00"]


# ---- what the review of this change found -------------------------------------------------------------------------
# The calendar's own post for this release, of 23 December: a pre-order, although the member wrote "Release Date" five days later
DEVILS_CALENDAR = calendar_post("Topps® The Red Devils Manchester United 2026/27", "topps-the-red-devils-manchester-united", ("Pre-Order Date", "<t:1798549200>"), at="2026-12-23T14:35")


def said(words: str, link: str = PAGE + "topps-composite-formula-1", heading: str = "⭐ 2026 Topps Composite Formula 1 ⭐", at: str = "2026-12-28T14:09") -> IngestPayload:
    return typed_post(f"{heading}\n⏰ **Release Date** - {words}\n📎Information - {link}", at=at)


@pytest.mark.parametrize("posts", [(DEVILS_CALENDAR, DEVILS), (DEVILS, calendar_post(
    "Topps® The Red Devils Manchester United 2026/27", "topps-the-red-devils-manchester-united", ("Pre-Order Date", "<t:1798549200>"), at="2026-12-28T19:30"))])
def test_a_member_who_calls_the_pre_order_a_release_means_the_same_opening(world, posts):
    world.post(*posts)
    assert world.kept() == [("Topps® The Red Devils Manchester United 2026/27", "Pre-order", "2026-12-29T13:00", True, True)]
    assert len(world.tell("2026-12-28T19:31")) == 1 and not world.tell("2026-12-29T08:00") and len(world.tell("2026-12-29T12:45")) == 1


def test_the_hour_goes_to_the_opening_of_that_day(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Pre-Order Date", "2026-12-29"), ("Release Date", "2027-01-27")))
    world.post(said("Tomorrow, 2pm"))
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2026-12-29T14:00"), ("", "2027-01-27")]
    world.post(said("Tomorrow, 4pm", at="2027-01-26T12:00"))
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2026-12-29T14:00"), ("", "2027-01-27T16:00")]


@pytest.mark.parametrize("link", [
    "https://evil.example\\@uk.topps.com/pages/topps-composite-formula-1", "https://me:pw@uk.topps.com/pages/topps-composite-formula-1",
    "http://uk.topps.com:8443/pages/topps-composite-formula-1?utm_source=x#top", "**https://uk.topps.com/pages/topps-composite-formula-1**",
    "||https://uk.topps.com/pages/topps-composite-formula-1||", "https://uk.topps.com/en-gb/Pages/topps-composite-formula-1/"])
def test_the_link_is_always_the_page_at_topps_and_the_release_is_there_once(world, link):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2026-12-29")), said("Tomorrow, 2pm", link))
    row, = world.rows()
    assert (row.url, row.opens_at_uk) == ("https://uk.topps.com/pages/topps-composite-formula-1", "2026-12-29T14:00")


def test_a_registered_mark_in_the_link_makes_no_second_release(world):
    world.post(calendar_post("2026 Topps Chrome® Basketball", "topps-chrome®-basketball", ("Release Date", "2026-12-29")))
    world.post(said("Tomorrow, 3pm", PAGE + "topps-chrome%C2%AE-basketball", "2026 Topps Chrome Basketball"))
    assert [k[2] for k in world.kept()] == ["2026-12-29T15:00"]


@pytest.mark.parametrize("words, opens", [
    ("Thursday 7th, 2pm", "2027-01-07T14:00"), ("Thursday the 7th, 2pm", "2027-01-07T14:00"), ("Monday 4th, 2pm", "2027-01-04T14:00"), ("Monday 28th, 5pm", "2026-12-28T17:00"),
    ("Thursday 7th January, 2pm", "2027-01-07T14:00"), ("Thursday, 2pm", "2026-12-31T14:00"), ("Tomorrow, 2pm - 2nd release", "2026-12-29T14:00"),
    ("Tomorrow (29th December), 2pm", "2026-12-29T14:00"), ("Tomorrow, Tuesday 29th December, 2pm", "2026-12-29T14:00"), ("Tomorrow, 29/12, 2pm", "2026-12-29T14:00"),
    ("~~Tomorrow, 2pm~~ Thursday, 3pm", "2026-12-31T15:00"),
    ("Tomorrow @2pm", "2026-12-29T14:00"), ("Tomorrow, @14:00 UK", "2026-12-29T14:00"), ("Thursday (7th), 2pm", "2027-01-07T14:00"), ("Thursday, 7th - 2pm", "2027-01-07T14:00"),
    ("Tomorrow, Tuesday 29th, 2pm", "2026-12-29T14:00"), ("Tomorrow (Tues 29th) 2pm", "2026-12-29T14:00"), ("Friday, 2nd release, 2pm", "2027-01-01T14:00"),
    ("Tuesday, 2nd restock, 2pm", "2026-12-29T14:00"), ("Wednesday, 1st come first served, 2pm", "2026-12-30T14:00"), ("Thursday 7th midday", "2027-01-07T12:00"),
    ("Thursday 7th for 2pm", "2027-01-07T14:00"), ("Thursday the 7th of January, 2pm", "2027-01-07T14:00"),
    ("Thursday (next week), 2pm", ""), ("Thursday, next week, 2pm", ""), ("Thursday next week, 2pm", ""), ("Next week Thursday, 2pm", ""), ("Next Thursday, 2pm", ""), ("Monday 5th, 2pm", ""), ("~~Tomorrow, 2pm~~ POSTPONED", "")])  # this week's or the week after? No Monday is a 5th
def test_how_people_name_a_day(world, words, opens):
    world.post(said(words))
    assert [k[2] for k in world.kept()] == ([opens] if opens else [])


def test_a_day_nobody_can_be_sure_of_leaves_the_calendars_day_alone(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2027-01-07")), said("Next Thursday, 2pm"))
    assert [k[2] for k in world.kept()] == ["2027-01-07"]


@pytest.mark.parametrize("post", [
    typed_post("2026 Topps Chrome Premier League Hobby Box\nRelease Date - Tomorrow, 9am\nInformation - https://uk.topps.com/pages/topps-chrome-pl\nLink - https://www.zavvi.com/p/123"),
    typed_post("Pokemon 30th Elite Trainer Box\nRelease Date - Tomorrow, 9am\nhttps://www.pokemoncenter.com/en-gb/product/1\nAlso keep an eye on https://uk.topps.com/pages/topps-composite-formula-1",
               "topps-composite-formula-1", "Topps Composite Formula 1®"),
    typed_post("2026 Topps Composite Formula 1\nRelease Date - Tomorrow, 9am\nUK: https://uk.topps.com/pages/topps-composite-formula-1\nUS: https://www.topps.com/pages/topps-composite-formula-1")])
def test_the_hour_of_another_shop_is_not_told_as_topps_uks(world, post):
    world.post(post)
    assert not world.rows()


def test_links_to_resale_sites_do_no_harm(world):
    world.post(said("Tomorrow, 2pm\nSold: https://www.ebay.co.uk/sch/i.html?_nkw=topps and https://stockx.com/x"))
    assert len(world.rows()) == 1


def test_emoji_pings_and_addresses_stay_out_of_the_title(world):
    world.post(typed_post("<@&123456789012345678> @everyone\n<a:alert:469127348487454730> **2026 Topps Composite Formula 1** <@&123456789012345678>, ask someone@example.com\n"
                          "<:TTWarning:1034178155872784494>  **Release Date** - Tomorrow, 2pm\nhttps://uk.topps.com/pages/topps-composite-formula-1"))
    (title, _, opens, *_), = world.kept()
    assert title.startswith("2026 Topps Composite Formula 1") and opens == "2026-12-29T14:00" and not any(c in title for c in "@<>:") and "1234" not in title


def test_the_calendars_name_for_a_release_stays(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2026-12-29")), said("Tomorrow, 2pm", heading="Topps restock tomorrow 👀"))
    assert [k[0] for k in world.kept()] == ["2026 Topps Composite Formula 1"]


@pytest.mark.parametrize("heading, title", [
    ("**[2026 Topps Composite Formula 1](https://uk.topps.com/pages/topps-composite-formula-1)**", "2026 Topps Composite Formula 1"),
    ("2026 Topps Composite Formula 1 [free box](https://evil.example/login)", "2026 Topps Composite Formula 1 free box"),
    ("https://uk.topps.com/pages/topps-composite-formula-1", "Topps Composite Formula 1"), ("Another banger tomorrow", "Topps Composite Formula 1")])
def test_no_link_stands_in_the_title_and_the_page_gives_a_name_when_nothing_else_does(world, heading, title):
    world.post(said("Tomorrow, 2pm", heading=heading))
    assert [k[0] for k in world.kept()] == [title]


def test_a_members_day_long_before_the_release_is_its_pre_order(world):
    world.post(calendar_post("Topps® The Red Devils Manchester United 2026/27", "topps-the-red-devils-manchester-united", ("Release Date", "2027-01-19")), DEVILS)
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2026-12-29T13:00"), ("", "2027-01-19")]
    assert world.tell("2026-12-28T19:13") and world.tell("2026-12-29T12:45") and world.tell("2027-01-18T18:00") and world.tell("2027-01-19T08:00")


def test_a_pre_order_that_is_put_off_a_day_leaves_the_release_alone(world):
    world.post(calendar_post("Topps® The Red Devils Manchester United 2026/27", "topps-the-red-devils-manchester-united", ("Release Date", "2027-01-19")), DEVILS)
    assert world.tell("2026-12-28T19:13")
    world.post(typed_post(DEVILS.content.replace("Tomorrow, 1pm", "Wednesday, 2pm"), at="2026-12-28T20:30"))
    assert [k[1:3] for k in world.kept()] == [("Pre-order", "2026-12-30T14:00"), ("", "2027-01-19")]
    assert world.tell("2026-12-29T08:00")[0][0].startswith("NEW TIME WED 30 DEC 14:00") and not world.tell("2026-12-29T12:45")
    assert world.tell("2026-12-30T13:45") and world.tell("2027-01-18T18:00")


def test_a_second_wave_before_the_release_leaves_the_release_alone(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Pre-Order Date", "2026-12-29"), ("Release Date", "2027-01-27")))
    assert world.tell("2026-12-28T18:00") and world.tell("2026-12-29T08:00")
    world.post(said("Tomorrow, 2pm", heading="Topps restock tomorrow", at="2027-01-05T12:00"))
    assert [k[:3] for k in world.kept()] == [("2026 Topps Composite Formula 1", "Pre-order", "2027-01-06T14:00"), ("2026 Topps Composite Formula 1", "", "2027-01-27")]
    assert world.tell("2027-01-05T18:00") and world.tell("2027-01-06T13:45") and world.tell("2027-01-26T18:00")


def test_a_kit_stays_silent_whatever_a_member_calls_it(world):
    world.post(calendar_post("2027 Topps Collector Kit", "topps-collector-kit", ("Release Date", "2027-01-19")), said("Tomorrow, 2pm", PAGE + "topps-collector-kit", "Topps kit tomorrow"))
    assert [(k[0], k[4]) for k in world.kept()] == [("2027 Topps Collector Kit", False)] * 2 and not world.tell("2026-12-28T18:00")


def test_two_without_an_hour_do_not_open_now(world):
    world.post(SAPPHIRE, calendar_post("2026 Topps Museum Collection", "topps-museum-collection", ("Release Date", "2027-01-06")))
    assert world.tell("2027-01-05T18:00")[0][1].count("Wed 6 Jan (hour not known): ") == 2
    assert world.tell("2027-01-06T08:00")[0][0] == "2 DROPS OPEN TODAY"


def test_a_second_line_about_the_date_does_not_cancel_the_first(world):
    world.post(said("Tomorrow, 2pm\nRelease date is tomorrow so be ready\nRelease date for the hobby case is TBC"))
    assert [k[2] for k in world.kept()] == ["2026-12-29T14:00"]


@pytest.mark.parametrize("title, slug, alerts", [
    ("2025/26 Merlin UEFA Club Competitions", "topps-merlin-uefa-club-competitions", [True]), ("2026 Finest Football", "topps-finest-football", [True]),
    ("Topps Collector's Tin 2027", "topps-tin", [False]), ("Topps Collectors’ Kit 2027", "topps-kit", [False]), ("Topps® NOW Lamine Yamal", "topps-now", [])])
def test_names_of_the_calendar(world, title, slug, alerts):
    world.post(calendar_post(title, slug, ("Release Date", "2027-01-07")))
    assert [k[4] for k in world.kept()] == alerts


def test_two_releases_in_one_calendar_post():
    text = "\n".join(f"[Embed {n}]\nAuthor: Topps UK Release Calendar\nTitle: 2027 Topps {name}\nURL: {PAGE}topps-{name.lower()}\nRelease Date: 2027-01-{day}"
                     for n, (name, day) in enumerate((("Tribute", "07"), ("Sterling", "14")), 1))
    now = uk("2026-12-28T11:00")
    assert [(e["title"], e["opens_at_uk"]) for e in tc.read_calendar(text, now, now)] == [("2027 Topps Tribute", "2027-01-07"), ("2027 Topps Sterling", "2027-01-14")]


def test_an_odd_first_line_takes_no_time():
    began, now = time.perf_counter(), uk("2026-12-28T11:00")
    for mark in ("-", "⭐", "£", "\u200b", " ("):
        words = f"Topps {mark * 7900}x\nRelease Date - Tomorrow, 2pm"
        tc.read_typed(words, f"Title: Topps {mark * 7900}x\nURL: {PAGE}topps-x", [PAGE + "topps-x"], now, now)
        tc.read_calendar(f"Author: Topps UK Release Calendar\nTitle: Topps {mark * 7900}x\nURL: {PAGE}topps-x\nRelease Date: 2027-01-07", now, now)
    assert time.perf_counter() - began < 1


def test_put_off_on_its_own_day(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2027-01-06")))
    assert world.tell("2027-01-05T18:00") and world.tell("2027-01-06T08:00")
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2027-01-13"), at="2027-01-06T10:00"))
    (title, body, _), = world.tell("2027-01-06T10:01")
    assert title.startswith("NEW TIME WED 13 JAN") and "it was Wed 6 Jan" in body
    world.post(SAPPHIRE.model_copy(update={"timestamp": uk("2027-01-06T10:05").isoformat(), "embeds": [SAPPHIRE.embeds[0].model_copy(
        update={"fields": [EmbedFieldPayload(name="Release Date", value="2027-01-13")]})]}))
    assert world.tell("2027-01-12T18:00")[0][0].startswith("2 DROPS")  # that evening's message names the one that was put off too
    assert not world.tell("2027-01-12T18:01") and not world.tell("2027-01-13T06:30") and len(world.tell("2027-01-13T08:00")) == 1


def test_a_second_release_the_day_after_is_told_that_evening(world):
    world.post(calendar_post("2026 Topps Composite Formula 1", "topps-composite-formula-1", ("Release Date", "2027-01-06")))
    world.tell("2027-01-05T18:00"), world.tell("2027-01-06T08:00")
    world.post(said("Today, 3pm", at="2027-01-06T11:50"))
    assert world.tell("2027-01-06T11:51") and world.tell("2027-01-06T14:45")
    world.post(said("Tomorrow, 2pm", at="2027-01-06T17:00"))
    assert world.tell("2027-01-06T18:00")[0][0].startswith("OPENS THU 7 JAN 14:00")


def test_a_change_learned_in_the_evening_does_not_ring_at_six(world):
    world.post(COMPOSITE)
    assert world.tell("2026-12-28T18:00")
    world.post(said("Tomorrow, 4pm", at="2026-12-28T19:30"))
    assert not world.tell("2026-12-28T19:31") and not world.tell("2026-12-29T07:59")
    assert world.tell("2026-12-29T08:00")[0][0].startswith("NEW TIME TUE 29 DEC 16:00")


def test_a_day_learned_on_its_afternoon_is_still_told(world):
    world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-04"), at="2027-01-04T12:30"))
    assert world.tell("2027-01-04T12:31")[0][0].startswith("OPENS TODAY") and not world.tell("2027-01-04T12:32")


def test_a_day_learned_on_its_evening_is_over(world):
    result, = world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-04"), at="2027-01-04T18:30"))
    assert not world.rows() and result["why"] == "no card release with a day ahead"


@pytest.mark.parametrize("post, later", [
    (KIT, "Thu 7 Jan"), (calendar_post("2027 Topps Collector Kit", "topps-collector-kit", ("Release Date", "TBC")), ""), (BOWMAN, None)])
def test_who_waits_for_what_gets_no_reminder_is_told_by_the_watchlist(world, monkeypatch, post, later):
    asked = []
    monkeypatch.setattr(world.app.state.watchlist, "check", lambda *a, later="", **k: asked.append(later) or [])
    world.post(post)
    assert asked == ([] if later is None else [later])


# ---- switches, pages, start ---------------------------------------------------------------------------------------
def test_it_can_be_switched_off(world):
    world.app.state.settings.drop_topps_enabled = False
    assert world.post(SAPPHIRE)[0].get("reason") != "release_calendar" and not world.rows()
    world.app.state.settings.drop_topps_enabled = True
    world.post(SAPPHIRE)
    world.app.state.settings.drop_topps_enabled = False
    assert not world.tell("2027-01-05T18:00") and not world.calendar.coming()


def test_a_channel_the_admin_skips_gives_no_reminder(world, monkeypatch):
    monkeypatch.setattr(world.app.state.channel_picker, "decide", lambda *a: (False, "skipped by admin"))
    world.post(SAPPHIRE, COMPOSITE)
    assert not world.rows()


def test_a_fault_never_stops_a_post(world, monkeypatch):
    monkeypatch.setattr(tc, "take", lambda *a: 1 / 0)
    assert world.post(SAPPHIRE)[0]["status"] in ("queued", "ignored") and not world.rows()


def test_the_message_opens_the_release_and_the_list_shows_it_under_raffles_only(world, client_of):
    world.post(SAPPHIRE, KIT)
    ids = {r.title: r.id for r in world.rows()}
    client = client_of(world)
    world.now = datetime.now(timezone.utc)
    with world.app.state.session_factory() as db:  # the page has the real clock
        for row in db.execute(select(Drop)).scalars():
            row.opens_at_uk = (world.now + timedelta(days=5)).astimezone(LONDON).date().isoformat()
        db.commit()
    page = client.get("/raffles").text
    assert "Sapphire Edition" in page and "Topps Collector Kit" in page and "no alert for this one" in page and "hour not known" in page
    assert "Sapphire Edition" not in client.get("/drops").text and "Sapphire Edition" not in client.get("/drops?kind=coming").text  # no cards on that list
    shown = client.get(f"/drops?show=d{ids['2026 Topps Chrome® Baseball Update Series Sapphire Edition']}").text
    assert "Sapphire Edition" in shown and "Trading cards" in shown and PAGE in shown and "Run not stated" not in shown


@pytest.fixture()
def client_of():
    from fastapi.testclient import TestClient

    return lambda world: TestClient(world.app)


def test_the_posts_kept_from_before_are_taken_in_once(world):
    from app.services.normalizer import flatten_payload

    with world.app.state.session_factory() as db:
        for n, payload in enumerate((KIT, UPDATE, SAPPHIRE, BOWMAN, calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-05")))):
            db.add(BlockedPost(day="2026-12-28", fingerprint=str(n), channel=SCRAPER, reason="not_priced_unclear_post", title=payload.embeds[0].title, text=flatten_payload(payload)[0],
                               last_at=uk("2026-12-28T11:00") + timedelta(minutes=n)))
        db.commit()
    world.now = uk("2026-12-29T13:00")
    assert tc.first_fill(world.app.state.session_factory, world.calendar) == 3
    assert [k[2] for k in world.kept()] == ["2027-01-05", "2027-01-06", "2027-01-07"]  # of two about one release, the newer
    world.post(calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", ("Pre-Order Date", "2027-01-08"), at="2026-12-30T09:00"))
    assert tc.first_fill(world.app.state.session_factory, world.calendar) == 0 and world.kept()[-1][2] == "2027-01-08"


def test_a_restart_does_not_bring_back_what_the_calendar_has_renamed_since(world):
    from app.services.normalizer import flatten_payload

    posts = [calendar_post("2026 Bowman's Best Baseball", "bowmans-best-baseball", dates, at=at) for dates, at in (
        (("Pre-Order Date", "2027-01-05"), "2026-12-28T11:00"), (("Release Date", "2027-01-05"), "2026-12-28T12:00"), (("Release Date", "2027-01-12"), "2026-12-28T13:00"))]
    world.post(*posts)
    with world.app.state.session_factory() as db:
        db.query(BlockedPost).delete()
        for n, payload in enumerate(posts):
            db.add(BlockedPost(day="2026-12-28", fingerprint=str(n), channel=SCRAPER, reason="release_calendar", title="x", text=flatten_payload(payload)[0], last_at=datetime.fromisoformat(payload.timestamp)))
        db.commit()
    assert tc.first_fill(world.app.state.session_factory, world.calendar) == 0
    assert [k[1:3] for k in world.kept()] == [("", "2027-01-12")]


def test_the_research_list_still_has_no_cards():
    with pytest.raises(_Unfit):
        read_entry({"title": "2027 Topps Chrome", "lane": CARDS, "opens": "2027-01-07", "shop": "Topps UK", "limited_words": "limited"}, uk("2026-12-28T11:00"))
