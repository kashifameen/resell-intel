"""What the fourth review of the resell lanes found (25 Dec 2026) in the searches and the drop calendar: branded clearance goes by the rules for any other
post, an old price may stand in the words of a post, HMV's "Pop Vinyl" is a figure, a signed CD sells, and two openings on one page are two drops.

Shops, channels, posts and prices here are made up. Titles are the kind that shops and sellers really write."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.models import User
from app.services.lanes import COPY, NEVER, NO_EDGE, PART, held_lane, reduced_machine, why_not_worth
from app.services.monitor_embed import MonitorPost
from app.services.prefilter import old_price, opens_reserve
from app.services.search_guard import OVER_CAP, RESERVED
from app.services.worker import get_or_create_runtime_settings
from test_drop_calendar import GAME, XMAS, World, _take
from test_lane_routing import BOOK, JELLYCAT, KETTLE, POPMART, PROVEN, SCENT, START, STYLER, WEAK, _sold, day, lead_of, shop  # noqa: F401

VACUUM = "Dyson V15 Detect Animal Cordless Vacuum"


# ---- 1. branded clearance ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,was,reduced", [
    (VACUUM, 329, 599, True), (VACUUM, 450, 600, True), (VACUUM, 460, 600, False), (VACUUM, 329, None, False), ("ghd Platinum+ Hair Straightener in Black", 119, 239, True),
    ("Oral-B iO9 Electric Toothbrush Black", 129, 499, True), ("Ninja CREAMi Ice Cream Maker NC300UK", 119, 199, True), (STYLER, 180, 270, True),
    ("Dyson V11 Filter", 15, 40, False), ("Shark FlexStyle Attachment Curl Brush", 25, 60, False), ("Oral-B iO Replacement Brush Heads 8 Pack", 25, 60, False),
    ("Dyson Airwrap Dupe 6 in 1 Hair Styler", 39, 120, False), (JELLYCAT, 20, 60, False), (SCENT, 30, 95, False), (KETTLE, 20, 60, False),
])
def test_a_reduced_machine_is_the_machine_itself_at_a_quarter_off(title, price, was, reduced):
    assert reduced_machine(title, price, was) is reduced


def test_a_reduced_machine_goes_by_the_rules_for_any_other_post(day):  # noqa: F811
    """Each channel has its own ten an hour and a second search, as a kettle has. Nothing of it is counted for the lanes."""
    assert [day.search(WEAK, STYLER, reduced=True) for _ in range(11)] == [""] * 10 + [OVER_CAP]
    day.clock.now += timedelta(hours=6)
    assert day.search("other", STYLER, reduced=True) == day.search("other", STYLER, second=True, reduced=True) == ""
    assert not day.guard.one_search_only(WEAK, STYLER, reduced=True) and day.guard.status()["lanes_today"] == {}
    day.guard.refund("other", STYLER, reduced=True)
    assert day.guard.last_hour("other") == 1
    # the caps the owner set for a channel stay, and so does the lane for a post without an old price
    assert day.search("restock-oos-monitor", STYLER, reduced=True) == OVER_CAP
    assert [day.search("70-90-discount", STYLER, reduced=True) for _ in range(3)] == ["", "", OVER_CAP]
    assert [day.search(f"c{i}", STYLER) for i in range(4)] == ["", "", "", OVER_CAP] and day.search("c5", STYLER, second=True) == OVER_CAP


def test_a_flood_of_reduced_machines_leaves_the_others_their_searches(day):  # noqa: F811
    """Fifteen weak channels post reduced machines the whole day: they get what any weak post gets, the lanes keep their slice, and proven
    channels get the 60% that is reserved."""
    took = 0
    for minute in range(0, 1440, 5):
        day.clock.now = START + timedelta(minutes=minute)
        took += sum(not day.search(f"weak-{(minute // 5 + i) % 15}", STYLER, reduced=True) for i in range(3))
    assert not opens_reserve(STYLER) and 30 <= took <= 54 and day.guard.spare_used() == took
    assert day.search("weak-1", STYLER, reduced=True) == RESERVED
    lane = [day.search(WEAK, title) for title in (JELLYCAT, POPMART, BOOK, SCENT)]
    assert lane == [""] * 4 and day.guard.status()["lanes_today"] == {"jellycat": 1, "popmart": 1, "book": 1, "fragrance": 1}
    assert [day.search(PROVEN, KETTLE) for _ in range(40)] == [""] * 40


def test_the_last_look_at_a_machine_leaves_the_lanes_their_day(day):  # noqa: F811
    """Three searches each: seventeen winners on Boxing Day would have used the lanes' 24 twice over."""
    for _ in range(17):
        day.guard.note(WEAK, 3, title=STYLER)
    assert day.guard._data["today"][WEAK] == 51 and day.search("other", JELLYCAT) == day.search("other", STYLER) == ""


# ---- 2. a machine needs no old price, and an old price may stand in the words ----------------------------------------------------------
@pytest.mark.parametrize("title,price,why", [
    (VACUUM, 329, ""), ("Dyson Airwrap i.d. Multi-Styler and Dryer", 279.99, ""), ("Dyson WashG1 Hard Floor Cleaner", 299.99, ""), ("Dyson V11 Filter", 15, PART),
    ("Dyson Airwrap Dupe 6 in 1 Hair Styler", 39, COPY), ("Jellycat Bartholomew Bear Large", 50, NO_EDGE), ("Pop Mart Labubu Exciting Macaron Blind Box", 17.5, NO_EDGE),
    ("Atomic Habits Hardcover", 12, NO_EDGE), ("Fleetwood Mac Rumours Vinyl LP", 20, NO_EDGE), ("Dior Sauvage Eau de Toilette 100ml", 70, NO_EDGE),
    ("Combat Patrol: Tyranids Warhammer 40k", 85, NO_EDGE),
])
def test_a_machine_without_an_old_price_is_worth_one_of_its_lanes_searches(title, price, why):
    assert why_not_worth(title, price, None) == why


def _told(title, price, message="", about="", field=""):
    text = f"{message}\n\n[Embed 1]\nTitle: {title}\nURL: https://www.argos.co.uk/product/1\nDescription: {about}\nPrice: £{price:.2f}\n{field}"
    return old_price(MonitorPost(title=title, price=price), text.strip())


@pytest.mark.parametrize("said", [
    {"message": "Dyson V15 for £329, usually £599"}, {"message": "Boxing Day: Dyson V15 was £599 now £329"}, {"about": "RRP £599. In stock now"}, {"about": "RRP: £599.00"},
    {"about": "Lowest price we have seen, down from £599"}, {"about": "£329 instead of £599 at Currys"}, {"about": "£329.00 with code, saving £270, normally £599"},
    {"about": "£329 + £4.99 delivery. Was £300, was £599"}, {"field": "Note: now £329 (was £599)"}, {"about": "45% off today, was £599"},
])
def test_the_words_of_a_post_give_its_old_price(said):
    assert _told(VACUUM, 329, **said) == 599


def test_the_title_gives_it_too_and_a_field_comes_first():
    assert _told(f"{VACUUM} (was £599)", 329) == 599
    assert old_price(MonitorPost(title=VACUUM, price=329, was_price=499), "usually £599") == 499
    assert old_price(MonitorPost(title=VACUUM, price=300, discount_pct=40), "usually £599") == pytest.approx(500)


@pytest.mark.parametrize("said", [
    {"message": "Dyson V15 £329 was £599"}, {"message": "Dyson V15 £329 was £599, V8 £179 was £349"}, {"message": "Was £599 now £329"}, {"message": "Everything reduced, usually £599"},
    {"about": "Also reduced: Dyson Airwrap, was £479"}, {"about": "Airwrap: was £479"}, {"about": "£199, and the Airwrap is usually £479"}, {"about": "The V15 is £329 instead of £599"},
    {"about": "Also the V15, 20% off, was £599"}, {"about": "RRP £190"}, {"about": "It was £199 last year"}, {"about": "save £599"},
    {"field": "\n[Embed 2]\nTitle: Dyson V15\nDescription: was £599\nPrice: £329"},
])
def test_never_the_old_price_of_another_product_in_the_post(said):
    assert _told("Dyson Supersonic Hair Dryer", 199, **said) is None


# ---- 3. "Pop Vinyl" is a Funko figure ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title", ["Monkey D Luffy Gear Five (1607) One Piece Pop Vinyl", "POP! Vinyl: Star Wars - Darth Vader Electronic 10 inch",
                                   "Spider-Punk (1231) Spider-Man Across The Spider-Verse Pop Vinyl", "Pop! Vinyl: Stitch with Record Player"])
def test_a_pop_vinyl_is_no_record(title):
    assert held_lane(title) == "" and why_not_worth(title, 14.99, None) == ""


@pytest.mark.parametrize("title", ["The Lanterns - Best of Pop Vinyl LP", "The Lanterns Pop Vinyl 12 inch", "The Lanterns Pop Vinyl Coloured", "The Lanterns K-Pop Vinyl",
                                   "The Lanterns Synth-Pop Vinyl", "The Lanterns - Britpop Vinyl", "The Lanterns Pop Vinyl Limited Pressing"])
def test_a_record_of_pop_music_is_one(title):
    assert held_lane(title) == "vinyl"


# ---- 4. signed CDs -----------------------------------------------------------------------------------------------------------------------
def test_a_signed_cd_may_sell_for_more():
    for title in ("The Lanterns - First Light (Signed CD)", "The Lanterns - First Light - Autographed CD", "The Lanterns - First Light - Hand-Signed CD"):
        assert why_not_worth(title, 14.99, None) == "", title
    for title in ("The Lanterns - First Light CD", "Unsigned Bands - First Light CD"):
        assert why_not_worth(title, 14.99, None) == NEVER, title


# ---- 5. two openings on one page -----------------------------------------------------------------------------------------------------------
@pytest.fixture()
def world(app, test_settings, tmp_path):
    with app.state.session_factory() as db:
        for user in db.query(User).all():
            get_or_create_runtime_settings(db, test_settings, user.id)
    return World(app, tmp_path)


EARLY, GENERAL = "2026-12-29T15:00", "2026-12-31T15:00"
KEEPER = {**GAME, "lane": "book", "kind": "book", "title": "The Lighthouse Keeper", "shop": "Goldsboro Books", "url": "https://goldsborobooks.com/products/the-lighthouse-keeper"}


def _opening(edition, opens, members=None, title=KEEPER["title"]):
    return {**KEEPER, "title": title, "edition": edition, "opens": opens} | ({} if members is None else {"members_only": members})


def _days(world, *lists):
    """What stands in the calendar and what was told after a list a day."""
    world.now, told, rows = XMAS, [], []
    for items in lists:
        rows = [(row.opens_at_uk, row.members_only) for row in _take(world, *items)]
        told += [title for title, _, _ in world.tell()]
        world.now += timedelta(days=1)
    return sorted(rows), told


@pytest.mark.parametrize("flags", [(True, False), (None, None)])
@pytest.mark.parametrize("general_first", [False, True])
def test_the_subscribers_opening_and_the_general_one_stay_two_drops(world, flags, general_first):
    one = [_opening("Signed Edition - subscriber pre-sale", EARLY, flags[0]), _opening("Signed Edition - general sale", GENERAL, flags[1])]
    other = [_opening("Exclusive Signed (subscribers)", EARLY, flags[0], "The Lighthouse Keeper (Ada Inkwell)"),
             _opening("Exclusive Signed (public sale)", GENERAL, flags[1], "The Lighthouse Keeper (Ada Inkwell)")]
    rows, told = _days(world, one, other[::-1] if general_first else other)
    assert rows == [(EARLY, bool(flags[0])), (GENERAL, bool(flags[1]))] and not any("NEW TIME" in title for title in told)


def test_the_same_words_for_both_openings_are_two_drops(world):
    both = [_opening("Signed Edition", EARLY, True), _opening("Signed Edition", GENERAL, False)]
    rows, told = _days(world, both, both)
    assert rows == [(EARLY, True), (GENERAL, False)] and len(told) == 1


def test_a_list_that_names_the_general_opening_later_does_not_move_the_early_one(world):
    rows, told = _days(world, [_opening("Signed Edition - subscriber pre-sale", EARLY, True)], [_opening("Signed Edition - general sale", GENERAL)])
    assert rows == [(EARLY, True), (GENERAL, False)] and len(told) == 2 and not any("NEW TIME" in title for title in told)


def test_one_opening_put_off_moves_its_own_row_and_leaves_the_other(world):
    rows, told = _days(world, [_opening("Signed Edition - early access", EARLY), _opening("Signed Edition - general sale", GENERAL)],
                       [_opening("Signed (early access)", "2026-12-30T12:00", title="The Lighthouse Keeper (Ada Inkwell)"),
                        _opening("Signed (general sale)", GENERAL, title="The Lighthouse Keeper (Ada Inkwell)")])
    assert rows == [("2026-12-30T12:00", False), (GENERAL, False)] and told[1:] == [title for title in told if title.startswith("NEW TIME WED 30 DEC 12:00")]


@pytest.mark.parametrize("members", [None, True])
def test_a_drop_put_off_and_reworded_is_still_one_with_a_new_time(world, members):
    rows, told = _days(world, [_opening("Signed Edition", EARLY, members)], [_opening("Exclusive Signed", GENERAL, members, "The Lighthouse Keeper (Ada Inkwell)")])
    assert rows == [(GENERAL, bool(members))] and told[1].startswith("NEW TIME THU 31 DEC 15:00")


def test_a_list_that_forgets_who_may_buy_makes_no_second_drop(world):
    rows, _ = _days(world, [_opening("Signed Edition", EARLY, True)], [_opening("Signed Edition", EARLY)], [_opening("Signed Edition", EARLY, True)])
    assert rows == [(EARLY, True)]


# ---- the whole way: the post, the worker and the searches that were paid for ------------------------------------------------------------
MACHINES = ["Dyson V8 Absolute Cordless Vacuum Cleaner", "Dyson V11 Total Clean Cordless Vacuum Cleaner", "Dyson V12 Detect Slim Absolute Cordless Vacuum Cleaner",
            "Dyson Supersonic Hair Dryer - Vinca Blue/Rose", "Dyson Airstrait Straightener - Nickel/Copper", "ghd Platinum+ Hair Straightener in Black",
            "ghd Helios Professional Hair Dryer in Black", "Shark Stratos Cordless Vacuum Cleaner IZ400UKT", STYLER, "Oral-B iO9 Electric Toothbrush Black",
            "Ninja CREAMi Ice Cream Maker NC300UK", "Dyson Ball Animal Multi-Floor Upright Vacuum Cleaner"]


def _send(shop, *leads):  # noqa: F811
    return [asyncio.run(shop.pool.process_lead(lead)) for lead in leads]


def test_machines_without_an_old_price_share_their_lanes_three_an_hour(shop):  # noqa: F811
    leads = [lead_of(title, 160.0, n=n, channel=f"weak-{n % 4}") for n, title in enumerate(MACHINES)]
    _send(shop, *leads)
    assert len(shop.asked) == 3 and shop.day.guard.status()["lanes_today"] == {"beauty_tech": 3} and [lead.not_priced for lead in leads][3:] == [OVER_CAP] * 9


def test_every_reduced_machine_of_a_sale_day_is_priced(shop):  # noqa: F811
    """Twelve in an hour from three channels: they stopped at three."""
    won = 0
    for n, title in enumerate(MACHINES):
        shop.sales = _sold(title, 298, 300, 302, 301)
        deal, = _send(shop, lead_of(title, 160.0, was=300.0, n=n, channel=f"weak-{n % 3}"))
        won += deal is not None and deal.qualified
        shop.day.clock.now += timedelta(minutes=5)
    assert won == len(shop.asked) == 12 and shop.day.guard.status()["lanes_today"] == {}


def test_a_reduced_machine_gets_its_second_search(shop):  # noqa: F811
    title = "Dyson Supersonic Nural Hair Dryer and Styler"  # ("dyson airwrap straight wavy" is short enough to need no second one)
    _send(shop, lead_of(title, 269.99, was=479.99), lead_of("Dyson Airwrap Origin Multi-Styler and Dryer Straight+Wavy", 269.99, n=1))
    assert len(shop.asked) == 3 and shop.day.guard.status()["lanes_today"] == {"beauty_tech": 1}


def test_the_old_price_in_words_opens_the_way_for_every_lane(shop):  # noqa: F811
    bear, styler = lead_of("Jellycat Bartholomew Bear Huge", 30.0), lead_of(STYLER, 160.0, n=1)
    bear.unified_text += "\nDescription: RRP £60. In stock now"
    styler.unified_text = f"{STYLER} for £160, usually £300\n\n{styler.unified_text}"
    _send(shop, bear, styler)
    assert len(shop.asked) >= 2 and shop.day.guard.status()["lanes_today"] == {"jellycat": 1}
