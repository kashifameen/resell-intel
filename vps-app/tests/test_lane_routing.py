"""The resell lanes: a signed book or a retired Jellycat gets priced, ordinary ones do not cost searches (24 Dec).

Channel and shop names here are made up. Titles are the kind the shops and monitors really post.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.models import BlockedPost
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import ebay_uk, fast_price
from app.services.channel_picker import ChannelPicker, is_hidden, score_channel
from app.services.claude_backlog import is_backlog_junk, lead_priority
from app.services.compsapi import CompsApi
from app.services.deal_feeds import DealFeeds
from app.services.lanes import DIGITAL, NEVER, NO_EDGE, REASONS, UNSAID, has_edge, held_lane, why_not_worth
from app.services.normalizer import (
    is_clothing_post, is_excluded_category, is_footwear_post, is_second_hand, is_single_card, normalize_ingest_payload,
)
from app.services.prefilter import is_bulky, no_margin_at_rrp, opens_reserve
from app.services.raffles import is_raffle_post
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED, SearchGuard, read_lane_caps
from app.services.shop_filter import score, why_skip
from app.services.shop_list import GAMES, SHOPS, TOYS, VINYL, shop_channel

START = datetime(2026, 12, 24, tzinfo=timezone.utc)
WEAK, OTHER, PROVEN = "toy-restocks", "daily-drops", "proven-1"
JELLYCAT, POPMART = "Jellycat Retired Bashful Lilac Bunny Medium", "Pop Mart Skullpanda Winter Symphony Whole Set of 12"
WARHAMMER, BOOK = "Warhammer 40k Space Marines Battleforce Box", "The Bone Season Signed Limited Edition Hardback Sprayed Edges"
RECORD, SCENT = "Gorillaz Demon Days Zoetrope Vinyl LP", "Jo Malone Wood Sage & Sea Salt Cologne Gift Set"
STYLER, KETTLE, BOX = "Shark FlexStyle 5-in-1 Air Styler HD440UK", "Brabantia Cordless Kettle Matt Black", "2026 Topps Chrome Marvel Studios Hobby Box"
EACH = [JELLYCAT, POPMART, WARHAMMER, BOOK, RECORD, SCENT, STYLER]


@pytest.fixture()
def day(app, monkeypatch, tmp_path):
    """A paid account with 136 searches a day, its guard, and a clock both follow."""
    clock = SimpleNamespace(now=START + timedelta(hours=12))
    settings = app.state.settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "d" / "v.txt")})
    api = CompsApi(settings, now=lambda: clock.now)
    api._save({**api._load(), "paid": True, "quota": 136 * 29, "used": 0})
    api._save(api._load())
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)

    def new_guard():
        guard = SearchGuard(settings, app.state.session_factory, lambda name: "proven" in name, lambda: clock.now.timestamp())
        api.set_aside, api.spare_used, api.shops_now = guard.set_aside, guard.spare_used, guard.shops_now
        return guard

    def used(n=1):
        data = api._load()
        data["used"], data["today"] = data["used"] + n, data["today"] + n
        api._save(data)

    day = SimpleNamespace(clock=clock, api=api, settings=settings, used=used, new_guard=new_guard, guard=new_guard())

    def search(channel, title, **kw):
        why = day.guard.spend(channel, title, **kw)
        if not why:
            used()
        return why

    def spare_part_is_gone():
        """Evening: weak channels took all 54 spare searches, the lanes' and the shops' own among them."""
        clock.now = START + timedelta(hours=20)
        day.guard._roll()
        day.guard._data.update(lanes={"game": 8}, spare=54)
        used(54)

    day.search, day.spare_part_is_gone = search, spare_part_is_gone
    return day


# ------------------------------------------------------------------------------------------------ 1. the caps
def test_the_example_titles_are_in_their_lanes():
    assert [held_lane(t) for t in EACH] == ["jellycat", "popmart", "warhammer", "book", "vinyl", "fragrance", "beauty_tech"]
    assert not any(held_lane(t) for t in (KETTLE, BOX, "Nintendo Switch 2 Mario Kart World", "Audio-Technica AT-LP60 Vinyl Turntable"))
    shops = {shop.name: held_lane("The Amazons - 21st Century Fiction", shop.base_url) for shop in SHOPS if shop.name in ("Bad World", "Blood Records")}
    assert shops == {"Bad World": "vinyl", "Blood Records": "vinyl"}  # the shop says what a title leaves out


def test_lane_caps_are_read_from_the_setting(app):
    assert read_lane_caps(app.state.settings.lane_search_caps) == {
        "warhammer": (3, 6), "jellycat": (3, 5), "popmart": (3, 5), "beauty_tech": (3, 8), "book": (2, 4), "vinyl": (2, 3), "fragrance": (2, 4), "sneakers": (3, 7), "streetwear": (3, 7)}
    assert read_lane_caps("game:9/9, nonsense:1/1, vinyl:x, book: 1 / 2") == {"book": (1, 2)}  # games stay as they were


def test_a_lane_has_its_own_few_searches_an_hour_and_a_day(day):
    assert [day.search(f"channel-{i}", JELLYCAT) for i in range(5)] == [""] * 3 + [OVER_CAP] * 2  # from however many channels
    assert day.search("channel-1", BOOK) == ""  # another lane has its own
    day.clock.now += timedelta(minutes=61)
    assert [day.search(WEAK, JELLYCAT) for _ in range(4)] == ["", "", OVER_CAP, OVER_CAP]  # five a day
    day.clock.now += timedelta(hours=2)
    assert day.search(WEAK, JELLYCAT) == OVER_CAP and day.guard.stats["lane_cap_reached"] == 5
    day.clock.now = START + timedelta(days=1, hours=12)
    assert day.search(WEAK, JELLYCAT) == ""


def test_all_lanes_together_get_six_an_hour_and_24_a_day(day):
    assert [day.search(f"c{i}", t) for i, t in enumerate(EACH)] == [""] * 6 + [OVER_CAP]
    done = 6
    day.settings.lane_search_caps = ""
    for hour in range(13, 24):
        day.clock.now = START + timedelta(hours=hour, minutes=5)
        done += [day.search(f"c{hour}-{i}", t) for i, t in enumerate(EACH * 2)].count("")
    assert done == 24 and sum(day.guard.status()["lanes_today"].values()) == 24


def test_a_lane_never_raises_the_cap_of_its_channel(day):
    assert [day.search("restock-oos-monitor", t) for t in EACH] == [OVER_CAP] * 7
    assert [day.search("70-90-discount", t) for t in (JELLYCAT, BOOK, RECORD)] == ["", "", OVER_CAP]


def test_the_counts_survive_a_restart_and_a_refund_gives_them_back(day):
    assert [day.search(WEAK, BOOK) for _ in range(2)] == ["", ""]
    day.guard = day.new_guard()
    assert day.search(WEAK, BOOK) == OVER_CAP and day.guard.status()["lanes_today"] == {"book": 2}
    day.guard.refund(WEAK, BOOK)
    assert day.guard.status()["lanes_today"] == {"book": 1} and day.search(WEAK, BOOK) == ""


def test_a_refund_takes_back_the_right_kind_of_search(day):
    day.search(WEAK, BOOK), day.search(WEAK, KETTLE)
    day.guard.refund(WEAK, BOOK)
    assert day.guard.status()["lanes_today"] == {} and day.guard.last_hour(WEAK) == 1
    day.guard.refund(WEAK, KETTLE)
    assert day.guard.last_hour(WEAK) == 0


def test_counts_written_by_the_version_before_are_still_read(day):
    data = json.loads(day.guard.path.read_text()) if day.guard.path.exists() else {}
    now = round(day.clock.now.timestamp())
    day.guard.path.parent.mkdir(parents=True, exist_ok=True)
    day.guard.path.write_text(json.dumps({**{k: v for k, v in data.items() if not k.startswith("lanes")}, "day": "2026-12-24", "today": {WEAK: 2},
                                          "spare": 2, "recent": [[now, WEAK], [now, WEAK]]}))
    day.guard = day.new_guard()
    assert day.guard.last_hour(WEAK) == 2 and day.search(WEAK, JELLYCAT) == "" and day.guard.status()["lanes_today"] == {"jellycat": 1}


def test_a_lane_post_gets_one_search_and_no_second(day):
    assert day.search(WEAK, JELLYCAT) == "" and day.search(WEAK, JELLYCAT, second=True) == OVER_CAP
    assert day.search(WEAK, KETTLE) == "" and day.search(WEAK, KETTLE, second=True) == ""  # anything else as before
    assert day.search(PROVEN, JELLYCAT) == "" and day.search(PROVEN, JELLYCAT, second=True) == ""


def test_a_proven_channel_is_not_held_by_the_lanes(day):
    assert [day.search(PROVEN, WARHAMMER) for _ in range(12)] == [""] * 12
    assert day.guard.status()["lanes_today"] == {}


def test_the_shop_says_which_lane_it_is(day):
    title, shop = "Reptile Ronnie Large", "https://www.jellycat.com/reptile-ronnie/"
    assert held_lane(title) == "" and held_lane(title, shop) == "jellycat"
    assert [day.search(WEAK, title, url=shop) for _ in range(4)].count("") == 3


# ------------------------------------------------------------------------------------- the reserve and the slice
@pytest.mark.parametrize("title", [*EACH, "Labubu The Monsters Big Into Energy Blind Box", "Ceramic Mug Limited Edition", "Exclusive Scented Candle",
                                   "Collector’s Edition Chess Set", "Collector's Tin of Toffees", "Limited Edition Numbered Print by a Local Artist"])
def test_these_do_not_open_the_reserve(day, title):
    assert not opens_reserve(title)
    day.spare_part_is_gone()
    assert day.search(WEAK, title) == RESERVED
    assert day.search(PROVEN, title) == ""


@pytest.mark.parametrize("title", ["Pokemon Prismatic Evolutions Elite Trainer Box", "Nintendo Switch 2 Mario Kart World Limited Edition", BOX])
def test_what_wins_still_opens_it(day, title):
    day.spare_part_is_gone()
    assert day.search(WEAK, title) == ""


def test_the_lanes_keep_a_small_slice_when_weak_channels_were_busy(day):
    day.clock.now = START + timedelta(hours=23)
    done = 0
    while not day.search(f"weak-{done}", KETTLE):
        done += 1
    # 54 spare searches: 13 kept for the shops, 8 for the lanes
    assert day.guard.lanes_aside() == 8 and done <= 54 - 13 - 8 + 1
    got = [day.search(WEAK, t) for t in EACH]
    assert got.count("") == 6 and day.guard.lanes_aside() == 2
    assert day.guard.spare_used() <= 54  # never out of the reserve


@pytest.mark.parametrize("hour,let_out", [(18, 0), (20, 0), (22, 3)])
def test_the_slices_are_not_taken_out_of_what_is_kept_for_proven_channels(day, hour, let_out):
    """18 of 136 left: 8 are for new boxes, and until 20:00 a tenth of the day for proven channels alone. It shrinks to nothing by midnight."""
    day.clock.now = START + timedelta(hours=hour)
    day.guard._roll()
    day.used(136 - 18)
    day.guard._data["spare"] = 20
    jadlam = shop_channel("Jadlam", "restock")
    got = [day.search(f"weak-{i}", t) for i, t in enumerate(EACH)] + [day.search(jadlam, KETTLE) for _ in range(5)]
    assert got.count("") == let_out and [day.search(PROVEN, KETTLE) for _ in range(10 - let_out)] == [""] * (10 - let_out)


def test_the_slice_is_let_out_over_the_day(day):
    day.clock.now = START + timedelta(minutes=10)
    assert day.guard.lanes_now() <= 2 and day.guard.lanes_aside() == 8
    day.clock.now = START + timedelta(hours=23, minutes=50)
    assert day.guard.lanes_now() == 8


def test_health_shows_the_lanes(app, day):
    day.search(WEAK, BOOK)
    shown = day.guard.status()
    assert shown["lanes_today"] == {"book": 1} and shown["lane_caps"]["warhammer"] == "3/6" and shown["lane_cap_all"] == "6/24"
    assert "lanes_today" in app.state.search_guard.status()
    wired = app.state.search_guard  # the account the app made asks this guard for the slice
    assert app.state.comps_api.lanes_aside == wired.lanes_aside and app.state.comps_api.lanes_now == wired.lanes_now


# --------------------------------------------------------------------------------- the whole way, searches counted
@pytest.fixture()
def shop(app, day, monkeypatch):
    """The real worker with a paid account; ``shop.asked`` is every search that was made."""
    shop = SimpleNamespace(asked=[], sales=[], pool=app.state.worker_pool, app=app, day=day)
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled = False, True
    shop.pool.settings = shop.pool.fast_price.settings = app.state.claude_backlog.settings = app.state.settings
    shop.pool.fast_price.guard = app.state.search_guard = day.guard
    app.state.comps_api = day.api

    async def fetch(query, **_):
        shop.asked.append(query)
        day.used()
        return list(shop.sales), True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    return shop


def lead_of(title, price=45.0, was=None, channel=WEAK, n=0, url=""):
    url = url or f"https://www.zavvi.com/p/{n}/"
    text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nCurrent Price: £{price}" + (f"\nOld Price: £{was}" if was else "")
    return NormalizedLead(guild_name="G", channel_name=channel, channel_id="1", unified_text=text, urls=[url], item_fingerprint=f"k{n}",
                          dedup_hash=f"{n}{title}{price}"[:64], timestamp="")


NAMES = ("Amaryllis Bobcat Clementine Dragon Eleanor Foxglove Gustav Hyacinth Ivor Juniper Kelpie Lavender Marigold Narwhal Odette Peony "
         "Quokka Rosemary Sorrel Thistle Ursula Violet Wisteria Xavier Yarrow").split()


def test_a_burst_of_50_lane_posts_costs_six_searches(shop):
    titles = [t for n in NAMES for t in (f"Jellycat Retired {n} Bunny Large", f"The {n} Chronicles Signed Limited Edition Hardback")]
    titles[2::10] = [f"Warhammer 40k {n} Strike Battleforce Box" for n in NAMES[:len(titles[2::10])]]
    titles[4::10] = [f"The {n} Band Songs Numbered Limited Edition Vinyl LP" for n in NAMES[:len(titles[4::10])]]
    assert len(titles) == 50 and all(held_lane(t) and has_edge(t) for t in titles)
    for i, title in enumerate(titles):
        asyncio.run(shop.pool.process_lead(lead_of(title, n=i, channel=f"channel-{i % 9}")))
    assert len(shop.asked) == 6 == sum(shop.day.guard.status()["lanes_today"].values())
    assert shop.day.guard.last_hour("channel-0") <= 6


def test_a_burst_of_ordinary_lane_goods_costs_nothing(shop, app):
    for i, name in enumerate(NAMES):
        asyncio.run(shop.pool.process_lead(lead_of(f"Jellycat {name} Bunny Medium", 25.0, n=i)))
        asyncio.run(shop.pool.process_lead(lead_of(f"The {name} Chronicles Hardcover", 16.99, n=100 + i)))
    assert shop.asked == [] and shop.pool.fast_price.stats[NO_EDGE] == 50
    with app.state.session_factory() as db:
        assert {b.reason for b in db.query(BlockedPost)} == {NO_EDGE}


def test_a_real_win_is_priced(shop):
    shop.sales = [SoldCompItem(marketplace="eBay UK", price_gbp=p, title="Jellycat Retired Bashful Lilac Bunny Medium BNWT",
                               url=f"https://www.ebay.co.uk/itm/12345678901{i}", date_sold="2026-12-20") for i, p in enumerate((92, 95, 98, 96))]
    deal = asyncio.run(shop.pool.process_lead(lead_of(JELLYCAT, 26.0)))
    assert deal is not None and deal.qualified and 90 < deal.avg_sold_price_gbp < 100 and len(shop.asked) == 1


def test_a_big_cut_is_worth_a_search_without_an_edge(shop):
    asyncio.run(shop.pool.process_lead(lead_of("Jellycat Bartholomew Bear Huge", 30.0, was=60.0)))
    asyncio.run(shop.pool.process_lead(lead_of("Jellycat Bartholomew Bear Large", 50.0, was=60.0, n=1)))
    assert len(shop.asked) == 1


def test_a_perfume_without_its_size_is_not_searched_for(shop, app):
    """Sauvage is sold in 30, 60, 100 and 200ml, so its sales could not say what this one is worth."""
    asyncio.run(shop.pool.process_lead(lead_of("Dior Sauvage Eau de Toilette Aftershave", 40.0, was=95.0)))
    assert shop.asked == []
    with app.state.session_factory() as db:
        assert [b.reason for b in db.query(BlockedPost)] == [UNSAID]
    asyncio.run(shop.pool.process_lead(lead_of("Dior Sauvage Eau de Toilette Aftershave 100ml", 40.0, was=95.0, n=1)))
    assert len(shop.asked) == 1


def test_a_lane_product_without_sales_is_searched_for_once_a_week(shop):
    """It never gets the second search, so that one search is all there is to know: reposts must not pay for it day after day."""
    for n in range(4):
        lead = lead_of(STYLER, 180.0, n=n, channel=f"weak-{n}")
        asyncio.run(shop.pool.process_lead(lead))
        shop.day.clock.now += timedelta(hours=7)
    assert len(shop.asked) == 1 and lead.not_priced == DEAD_END and lead.too_few_sales
    asyncio.run(shop.pool.process_lead(lead_of(STYLER, 180.0, n=9, channel=PROVEN)))
    assert len(shop.asked) == 3  # a proven channel may ask twice, so half an answer does not close it
    asyncio.run(shop.pool.process_lead(lead_of(STYLER, 180.0, n=10, channel=PROVEN)))
    assert len(shop.asked) == 3


def test_so_is_what_a_channel_with_a_fixed_cap_posts(shop):
    for n in range(3):
        asyncio.run(shop.pool.process_lead(lead_of("Sony WH-1000XM5 Wireless Headphones Midnight Blue", 160.0, n=n, channel="70-90-discount")))
    assert len(shop.asked) == 1


def _sold(title, *prices):
    return [SoldCompItem(marketplace="eBay UK", price_gbp=p, title=f"{title} New Sealed", url=f"https://www.ebay.co.uk/itm/12345678902{i}",
                         date_sold="2026-12-20") for i, p in enumerate(prices)]


def test_a_proven_channel_needs_no_old_price(shop):
    """It has shown that what it posts sells for more, and it has its own forty an hour. A code or a tester stays out."""
    patrol = "Warhammer 40,000 Combat Patrol: Blood Angels"
    shop.sales = _sold(patrol, 148, 150, 152, 151)
    assert why_not_worth(patrol, 95.0, None) == NO_EDGE
    assert asyncio.run(shop.pool.process_lead(lead_of(patrol, 95.0))) is None and shop.asked == []
    deal = asyncio.run(shop.pool.process_lead(lead_of(patrol, 95.0, n=1, channel=PROVEN)))
    assert deal is not None and deal.qualified and len(shop.asked) == 1


@pytest.mark.parametrize("other", ["smyths-toy-deals", "proven-toy-deals"])
def test_a_post_without_its_old_price_does_not_close_the_offer_to_other_channels(shop, other):
    from app.routers.ingest import handle_payload

    queued, link, patrol = [], "https://www.zavvi.com/p/4242/", "Warhammer 40,000 Combat Patrol: Blood Angels"
    shop.pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    shop.sales = _sold(patrol, 148, 150, 152, 151)
    asyncio.run(handle_payload(shop.app, _post(patrol, 95, url=link)))
    lead = queued.pop()
    assert asyncio.run(shop.pool.process_lead(lead)) is None and lead.not_priced == NO_EDGE and shop.asked == []
    assert asyncio.run(handle_payload(shop.app, _post(patrol, 95, url=link)))["reason"] == "duplicate_24h"  # its own repost still is one
    assert asyncio.run(handle_payload(shop.app, _post(patrol, 95, was=150, url=link, channel=other)))["status"] == "queued"
    assert asyncio.run(shop.pool.process_lead(queued.pop())).qualified


def test_the_last_look_at_a_winner_counts_for_its_lane_too(day):
    day.guard.note(WEAK, 3, title=BOOK)
    assert day.guard.status()["lanes_today"] == {"book": 3} and day.guard._data["today"][WEAK] == 3
    day.guard.note(PROVEN, 3, title=BOOK), day.guard.note(WEAK, 2, title=KETTLE), day.guard.note(WEAK, 1)
    assert day.guard.status()["lanes_today"] == {"book": 3} and day.guard._data["today"][WEAK] == 6


def test_a_digital_code_is_never_searched_for(shop, app):
    asyncio.run(shop.pool.process_lead(lead_of("Elden Ring Nightreign Steam Key PC", 22.0, was=40.0, channel=PROVEN)))
    assert shop.asked == []
    with app.state.session_factory() as db:
        assert [b.reason for b in db.query(BlockedPost)] == [DIGITAL]


def test_a_console_with_a_game_to_download_is(shop):
    asyncio.run(shop.pool.process_lead(lead_of("Nintendo Switch 2 + Mario Kart World (Digital Download)", 379.99, was=429.99, channel=PROVEN)))
    assert shop.asked[0] == "nintendo switch 2 mario kart world"


def _post(title, price, was=None, channel="argos-toy-deals", url="https://www.zavvi.com/p/123456/", description=""):
    fields = [EmbedFieldPayload(name="Price", value=f"£{price}")] + ([EmbedFieldPayload(name="Old Price", value=f"£{was}")] if was else [])
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="77", message_id=str(abs(hash(title)))[:12], content="",
                         embeds=[EmbedPayload(title=title, url=url, description=description, fields=fields)], timestamp="")


def test_lane_goods_are_let_in_when_the_other_weak_channels_used_their_part(shop):
    """No search left for a weak channel's kettle, but the lanes have theirs: the gift set goes to be priced now, not to the hourly check."""
    from app.routers.ingest import handle_payload

    shop.day.clock.now = START + timedelta(hours=12)
    while not shop.day.search("weak-1", KETTLE) or not shop.day.search("weak-2", KETTLE) or not shop.day.search("weak-3", KETTLE):
        pass
    for i in range(4, 12):
        while not shop.day.search(f"weak-{i}", KETTLE):
            pass
    assert not shop.day.api.has_spare() and shop.day.api.has_spare(for_lane=True)
    queued = []
    shop.pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    asyncio.run(handle_payload(shop.app, _post(SCENT, 60, was=95)))
    assert len(queued) == 1
    asyncio.run(handle_payload(shop.app, _post(STYLER, 270, was=300, url="https://www.zavvi.com/p/222/")))  # 10% off: nothing in it
    assert len(queued) == 1


# --------------------------------------------------------------------------------------------- 2. worth a search?
@pytest.mark.parametrize("title,price,was", [
    *[(t, 40, None) for t in EACH if t != STYLER], (STYLER, 180, 270), (STYLER, 240, 270), (STYLER, 180, None),
    ("Jellycat Amuseable Fish & Chips Event Exclusive", 35, None), ("Jellycat Bartholomew Bear Large", 30, 50),
    ("Pop Mart MEGA Space Molly 400%", 170, None), ("Pop Mart Hirono Little Mischief Secret Figure", 60, None),
    ("Pop Mart The Monsters Sealed Case of 6", 90, None),
    ("Horus Heresy Limited Edition Signed Black Library Hardback", 55, None), ("Stormcast Eternals Army Set Age of Sigmar", 130, None),
    ("Fourth Wing Special Edition Sprayed Edges Hardback", 25, None), ("The Lord of the Rings Folio Society Slipcased", 150, None),
    ("Harry Potter Paperback Box Set", 40, None), ("Oasis Definitely Maybe Vinyl LP No. 123/500", 40, None),
    ("Paco Rabanne 1 Million Eau de Toilette 100ml", 40, 80), ("Dyson Airwrap Origin Hair Styler", 280, 400),
    ("Taylor Swift Vinyl LP with free download code", 30, 50),
    ("The Amazons - 21st Century Fiction - Blood Records Vinyl", 30, None), ("Bob Vylan - Humble as the Sun - Bad World Vinyl", 30, None),  # the label's name says it is their pressing
    (KETTLE, 10, None), ("PlayStation 5 Slim Digital Edition Console", 300, None), ("Nintendo Switch 2 Console + Mario Kart World Digital Download", 400, None),
])
def test_worth_a_search(title, price, was):
    assert why_not_worth(title, price, was) == ""


@pytest.mark.parametrize("title,price,was,why", [
    ("Jellycat Bashful Beige Bunny Medium", 25, None, NO_EDGE), ("Jellycat Bartholomew Bear Large", 40, 50, NO_EDGE),
    ("Pop Mart Labubu Exciting Macaron Blind Box", 17.5, None, NO_EDGE), ("Combat Patrol: Tyranids Warhammer 40k", 85, 100, NO_EDGE),
    ("Atomic Habits Hardcover", 12, 16.99, NO_EDGE), ("Fleetwood Mac Rumours Vinyl LP", 20, 25, NO_EDGE),
    ("Dior Sauvage Eau de Toilette 100ml", 70, 90, NO_EDGE),
    ("Labubu Outfit Clothes for 17cm Doll", 9, 30, "lane_accessory"), ("Protective Case for Labubu Clear", 9, 30, "lane_accessory"),
    ("Lafufu Labubu Style Plush Keychain", 9, 30, "lane_copy"), ("Oral-B iO Replacement Brush Heads 8 Pack", 25, 60, "lane_accessory"),
    ("Dyson V11 Filter", 15, 40, "lane_accessory"), ("Filter Compatible with Dyson V11 Vacuum", 9, 30, "lane_accessory"),
    ("Shark FlexStyle Attachment Curl Brush", 25, 60, "lane_accessory"),
    ("Tom Ford Oud Wood Eau de Parfum Tester 50ml", 90, 200, "lane_sample"), ("Creed Aventus Eau de Parfum 10ml Decant", 25, 60, "lane_sample"),
    ("Sol de Janeiro Cheirosa 62 Perfume Body Mist", 20, 40, "lane_sample"),
    ("The Housemaid Paperback", 4, 9.99, NEVER), ("Jellycat If I Were a Bunny Board Book", 8, 20, NEVER), ("Jellycat Bashful Bunny Soother", 12, 30, NEVER),
    ("Coldplay - Moon Music CD", 8, 20, NEVER),
    ("EA Sports FC 26 Xbox Digital Code", 30, 70, DIGITAL), ("Hogwarts Legacy Steam Key", 12, 50, DIGITAL), ("Cyberpunk 2077 PC Download", 20, 50, DIGITAL),
])
def test_not_worth_a_search(title, price, was, why):
    assert why_not_worth(title, price, was) == why and why in REASONS


# ---------------------------------------------------------------------------------------------- 3. wrong filters
def excluded(title, url="https://www.zavvi.com/p/1/"):
    text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £40"
    return is_footwear_post(text, [url]) or is_clothing_post(text, [url]) or is_excluded_category(text, [url])


@pytest.mark.parametrize("title,url", [
    ("Oral-B iO6 Electric Toothbrush", "https://www.boots.com/oral-b-io6-10312345"), ("Oral-B iO6 Electric Toothbrush £89 at Boots", "https://www.zavvi.com/p/1/"),
    ("Soap and Glory Star Gift", "https://www.boots.com/soap-and-glory-star-gift-exclusive-to-boots-1034"), ("Vitamin C 180 Tablets", "https://www.boots.com/boots-vitamin-c-1039"),
    ("No7 Advent Calendar at Boots UK", "https://www.hotukdeals.com/deals/no7-advent-calendar-at-boots-4567890"),
    ("Jellycat Bashful Bunny Little Boots", "https://www.zavvi.com/p/1/"), ("Jellycat Puss in Boots Cat", "https://www.zavvi.com/p/1/"),
    ("Jellycat Amuseable Sports Sneaker", "https://www.zavvi.com/p/1/"), ("Jellycat Bartholomew Bear Jumper", "https://www.zavvi.com/p/1/"),
    ("Jellycat Bear in Scarf Medium", "https://www.zavvi.com/p/1/"), ("Pop Mart Hirono Sneaker Figure", "https://www.zavvi.com/p/1/"),
])
def test_the_chemist_and_toys_are_not_shoes_or_clothes(title, url):
    assert not excluded(title, url)


@pytest.mark.parametrize("title", ["Nike Dunk Low Sneakers Panda", "Adidas Samba Trainers", "Hunter Original Tall Wellington Boots", "Chelsea Boots Brown Leather",
                                   "Timberland Boots", "Puma Football Boots", "Adidas Predator Football Boots"])
def test_real_footwear_stays_out(title):
    for url in ("https://www.zavvi.com/p/1/", "https://www.boots.com/p/1", "https://www.hotukdeals.com/deals/at-boots-1"):
        text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £40\nSizes: UK 7, UK 8, UK 9"
        assert is_footwear_post(text, [url]) or is_excluded_category(text, [url])


@pytest.mark.parametrize("url", ["https://www.boots.com/products/lotto-solista-adult-boots-1", "https://www.zavvi.com/lotto-solista-football-boots",
                                 "https://www.hotukdeals.com/deals/lotto-solista-football-boots-at-boots-1"])
def test_a_link_can_still_say_that_it_is_a_shoe(url):
    assert is_footwear_post("[Embed 1]\nTitle: Lotto Solista", [url])


@pytest.mark.parametrize("title", ["Ralph Lauren Cable Knit Jumper Navy", "Stone Island Hoodie", "Barbour Bedale Wax Jacket"])
def test_real_clothes_are_still_clothes(title):
    assert is_clothing_post(f"[Embed 1]\nTitle: {title}\nPrice: £40\nSizes: S, M, L", [])


def test_tickets_and_worn_goods_stay_out():
    for title in ("Oasis Live 25 Tickets Wembley", "Taylor Swift Concert Tickets Presale"):
        assert is_excluded_category(f"[Embed 1]\nTitle: {title}\nURL: https://www.ticketmaster.co.uk/1\nPrice: £140", ["https://www.ticketmaster.co.uk/1"])
    for title in ("Used Dyson V11 Vacuum", "Jellycat Bunny Second Hand", "Vinyl LP Pre-Owned VG+", "The Beatles LP used condition"):
        assert is_second_hand(title), title
    assert not is_second_hand("The Used - In Love and Death Vinyl LP")


@pytest.mark.parametrize("title", ["Oasis Definitely Maybe Vinyl LP Numbered 123/500", "Fourth Wing Signed Hardback 45/250", "Banksy Style Art Print 12/150 Signed",
                                   "Pop Mart Skullpanda Secret 1/144", "The Smiths - The Singles Vinyl LP"])
def test_numbered_things_are_not_single_cards(title):
    assert not is_single_card(title)


@pytest.mark.parametrize("title", ["Pokemon Charizard ex 199/165 Special Illustration Rare", "Pikachu 025/165 Reverse Holo", "Panini Prizm Bellingham Silver 12/99",
                                   "Topps Chrome Refractor Auto 25/50 Card", "Pokemon Singles Umbreon VMAX 215/203"])
def test_single_cards_stay_out(title):
    assert is_single_card(title)


def test_furniture_words_in_a_name():
    for title in ("The Lion, the Witch and the Wardrobe Folio Society Hardback", "Jellycat Amuseable Christmas Tree", "The Cabinet of Curiosities Signed Hardback",
                  "Jacob's Ladder Limited Edition Vinyl LP"):
        assert not is_bulky(title), title
    for title in ("Ninja Foodi Dual Zone Air Fryer AF400UK", "Ninja Woodfire Outdoor BBQ Grill OG701UK", "Oak 3 Door Wardrobe", "7ft Artificial Christmas Tree",
                  "Vinyl Record Storage Cabinet", "Extension Ladder 3 Section"):
        assert is_bulky(title), title


def test_the_hourly_check_judges_the_title(day):
    blurb = "Title: Shark CryoGlow LED Face Mask\nDescription: use with your favourite serum, shampoo and book of the month"
    assert not is_backlog_junk(blurb)
    for title in ("Signed Special Edition Hardback Novel", "Collector’s Edition Hardback Book", "The Hobbit Folio Society Book", "Iron Flame Sprayed Edges Hardback",
                  "Harry Potter Paperback Box Set", "Paco Rabanne 1 Million Eau de Toilette Gift Set"):
        assert not is_backlog_junk(f"Title: {title}"), title
    for title in ("The Housemaid Paperback", "Steam Key Elden Ring", "Oral-B Replacement Brush Heads", "Head & Shoulders Shampoo 500ml"):
        assert is_backlog_junk(f"Title: {title}"), title
    plain = lead_priority("x", "Title: Brabantia Kettle", 30)
    for title in ("Labubu Blind Box", "Black Library Hardback", "The Bone Season Signed Limited Edition Hardback"):
        assert lead_priority("x", f"Title: {title}", 30) > plain, title
    assert lead_priority("x", "Title: Wood Sage Scented Candle", 30) == plain < lead_priority("x", "Title: Sage Barista Express Coffee Machine", 30)


@pytest.mark.parametrize("title,refused", [
    ("Pop Mart Skullpanda Whole Set of 12", False), ("Jellycat Retired Bartholomew Bear", False), ("White Stripes Numbered Limited Edition Vinyl LP", False),
    ("Jellycat Bashful Beige Bunny Medium", True), ("Atomic Habits Hardcover Book", True),
])
def test_no_old_price_does_not_sink_goods_with_an_edge(app, title, refused):
    runtime = SimpleNamespace(min_net_profit_gbp=30.0, min_roi_pct=25.0, platform_fee_pct=0.0, default_shipping_gbp=4.0, default_cashback_pct=0.0)
    text, url = f"[Embed 1]\nTitle: {title}\nURL: https://www.zavvi.com/p/1/\nPrice: £60", "https://www.zavvi.com/p/1/"
    assert no_margin_at_rrp(text, [url], runtime, "toy-restock-monitor") is refused


# ----------------------------------------------------------------------------------------------- 4. raffle words
SHOP_LINK = "https://www.zavvi.com/p/123456/"


@pytest.mark.parametrize("words", ["No raffle, first come first served", "No ballot this time.", "First come first served", "Enter via the app for early access",
                                   "Footer: Raffles & drops"])
def test_an_ordinary_drop_is_no_draw(words):
    assert not is_raffle_post(f"[Embed 1]\nTitle: {POPMART}\nURL: {SHOP_LINK}\nPrice: £150\n{words}", [SHOP_LINK], "uk-drops")


@pytest.mark.parametrize("words", ["Raffle now open, enter by 6pm", "Ballot closes Friday", "Enter the draw for a chance to buy"])
def test_a_real_draw_still_is(words):
    assert is_raffle_post(f"[Embed 1]\nTitle: {POPMART}\nURL: {SHOP_LINK}\nPrice: £150\n{words}", [SHOP_LINK], "uk-raffles")


def test_a_draw_with_a_price_and_a_link_keeps_its_priced_twin(shop):
    from app.routers.ingest import handle_payload

    queued = []
    shop.pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    post = _post(BOOK, 60, was=95, channel="uk-raffles", description="Raffle now open, enter by 6pm")
    assert asyncio.run(handle_payload(shop.app, post))["reason"] == "raffle"
    assert queued[0].twin is not None and "Bone Season" in queued[0].twin.unified_text


@pytest.mark.parametrize("title,price", [("The North Face 1996 Nuptse Jacket Black Large", 180), ("Barbour Ashby Wax Jacket Olive", 190)])
def test_raffle_words_open_no_search_that_an_ordinary_post_would_not_get(shop, title, price):
    from app.routers.ingest import handle_payload

    queued = []
    shop.pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    assert asyncio.run(handle_payload(shop.app, _post(title, price, url="https://www.zavvi.com/p/31/")))["reason"] == "clothes_in_weak_channel"
    raffle = _post(title, price, url="https://www.zavvi.com/p/32/", description="Raffle open now, enter by 6pm")
    assert asyncio.run(handle_payload(shop.app, raffle))["reason"] == "raffle"
    assert queued[0].twin is None  # the raffle scanner still gets it


def test_nor_when_the_spare_searches_are_gone(shop):
    from app.routers.ingest import handle_payload

    queued, shop.app.state.settings.backlog_min_priority = [], 3
    shop.pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    raffle = [_post(title, 49, url=f"https://www.zavvi.com/p/{n}/", description="Raffle open now, enter by 6pm")
              for n, title in enumerate(("Casio Vintage Watch A168WE", KETTLE))]
    asyncio.run(handle_payload(shop.app, raffle[0]))
    shop.day.spare_part_is_gone()
    asyncio.run(handle_payload(shop.app, raffle[1]))
    assert [lead.twin is None for lead in queued] == [False, True]


@pytest.mark.parametrize("a_raffle", [True, False])
def test_a_draw_that_ebay_cannot_price_is_the_raffle_scanners(shop, a_raffle):
    from app.routers.ingest import handle_payload

    pool, queued, left, seen = shop.pool, [], [], []
    pool.enqueue_nowait = lambda lead: queued.append(lead) or True
    post = _post(BOOK, 60, was=95, channel="uk-raffles", description="Raffle now open, enter by 6pm")
    assert asyncio.run(handle_payload(shop.app, post))["reason"] == "raffle"

    async def no_sales(lead, *_):
        lead.not_priced = "not_priced_few_sales"

    async def scan(lead):
        seen.append(lead)
        return SimpleNamespace(title="x", recommendation="", notified_at=datetime.now(timezone.utc)) if a_raffle else None

    pool.fast_price.price, pool.raffle_scanner = no_sales, SimpleNamespace(process=scan)
    pool.backlog = SimpleNamespace(offer=lambda lead, **_: left.append(lead.kind) or True)
    asyncio.run(pool._raffle(queued[0]))
    assert len(seen) == 1 and left == ([] if a_raffle else ["deal"])  # no raffle after all: an ordinary offer for the hourly check


# --------------------------------------------------------------------------------------------------- 5. channels
@pytest.mark.parametrize("name,category,watch", [
    ("pop-mart", "", True), ("labubu-uk", "", True), ("music-vinyl", "", True), ("vinyl-records", "MUSIC", True), ("signed-books", "", True),
    ("waterstones", "", True), ("fragrance", "", True), ("perfume", "", True), ("games-workshop", "", True), ("black-library", "", True),
    ("goldsboro", "", True), ("illumicrate", "", True), ("shark-ninja", "", True), ("artist-merch-scraper", "CHAT", True),
    ("music", "", False), ("perfume", "CHAT", False), ("vinyl-singles", "", False), ("vinted-monitor", "", False), ("ticket-scraper", "", False),
    ("sneaker-scraper", "GENERAL", True), ("artist-merch-scraper", "SNEAKERS", True), ("weekend-sales", "GENERAL CHAT", False),
    ("used-books", "", False), ("vinted-books", "", False), ("monitor-suggestions", "", False),
    ("vinyl", "MUSIC", True), ("vinyl-drops", "", True), ("40k", "WARHAMMER", True), ("books", "RESTOCKS", True), ("uk-books", "", True), ("rsd", "MUSIC", True), ("shark-vacuums", "HOME", True),
    ("world-records", "COMMUNITY", False), ("personal-records", "FITNESS", False), ("sold-records", "MEMBERS", False), ("shark-tank", "COMMUNITY", False), ("40k-members", "COMMUNITY", False),
    ("40k", "GOALS", False), ("vinyl-wrap-cars", "CARS", False), ("accounting-books", "UK TAX", False), ("books", "HOBBIES", False),
    ("argos-monitor", "GENERAL CHAT", True), ("stock-status-monitor", "RESTOCKS", True), ("monitor-status", "GENERAL", False), ("monitor-requests", "MONITORS", False), ("monitor-setup", "CHAT", False),
    ("scraper-requests", "GENERAL CHAT", False), ("baby-monitors", "PARENTING CHAT", False), ("gaming-monitors", "TECH TALK", False), ("heart-rate-monitors", "GENERAL", False),
])
def test_lane_channels_are_watched(name, category, watch):
    assert score_channel(name, category)[0] is watch


def test_hidden_and_deleted_channels_are_counted_apart(app, client):
    picker = ChannelPicker(app.state.session_factory)
    shown = [{"id": "1", "name": "popmart-drops", "category": "FLIPS"}, {"id": "2", "name": "___hidden___", "category": "FLIPS"},
             {"id": "3", "name": "chill", "category": "COMMUNITY"}]
    picker.store_catalogue("G", shown + [{"id": "4", "name": "lego-deals", "category": "FLIPS"}])
    with app.state.session_factory() as db:
        from app.models import DiscordChannel
        db.get(DiscordChannel, "4").last_seen = datetime.now(timezone.utc) - timedelta(days=9)  # deleted from the server since
        db.commit()
    picker.store_catalogue("G", shown)
    summary = picker.summary()
    assert (summary["channels_known"], summary["watching"], summary["skipped"], summary["hidden"], summary["gone"]) == (4, 1, 1, 1, 1)
    assert is_hidden("___hidden___") and not is_hidden("hidden-gems")
    app.state.channel_picker.refresh()
    rows = {r["name"]: r for r in client.get("/api/channels").json()["channels"]}
    assert rows["popmart-drops"]["last_seen"].startswith(str(datetime.now(timezone.utc).date())) and rows["___hidden___"]["hidden"]
    assert rows["lego-deals"]["last_seen"] < rows["popmart-drops"]["last_seen"] and not rows["lego-deals"]["watch"]


# --------------------------------------------------------------------------------------------------- 6. free feeds
def test_the_new_tags_are_read(app):
    tags = DealFeeds(app.state.settings, None).tags
    assert {"shark", "ninja", "oral-b", "perfume", "warhammer", "vinyl", "lego", "dyson"} <= set(tags)


def test_a_tag_that_does_not_exist_is_left_alone_for_a_day(app, monkeypatch):
    asked, there = [], set()

    async def answer(request):
        tag = str(request.url).rsplit("/", 1)[-1]
        asked.append(tag)
        return httpx.Response(200 if tag == "lego" or tag in there else 503 if tag == "ninja" else 404, text="<rss><channel/></rss>")

    settings = app.state.settings.model_copy(update={"deal_feed_tags": "lego,ninja,no-such-tag", "deal_feed_trending": False})
    feeds = DealFeeds(settings, None, httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    asyncio.run(feeds.poll())
    asyncio.run(feeds.poll())
    assert asked == ["lego", "ninja", "no-such-tag", "lego", "ninja"]  # a shop that is busy is asked again, a missing tag is not
    assert list(feeds.status()["tags_not_found"]) == ["no-such-tag"]
    feeds._not_found["no-such-tag"] -= timedelta(hours=25)
    there.add("no-such-tag")
    asyncio.run(feeds.poll())
    assert asked[-1] == "no-such-tag" and feeds.status()["tags_not_found"] == {}


# --------------------------------------------------------------------------------------------------- shops we watch
def test_a_shops_ordinary_lane_goods_wait_for_no_search():
    def product(title, price=40.0, kind="", **kw):
        return {"title": title, "price": price, "type": kind, "url": "https://www.shop.example/p/1", **kw}

    assert why_skip(product("The Bone Season Signed Limited Edition Hardback Book", kind="Books"), GAMES) == ""
    assert why_skip(product("Atomic Habits Hardcover Book", kind="Books"), GAMES) != ""
    assert why_skip(product("Elden Ring Steam Key PC"), GAMES) != ""
    assert score(product("Jellycat Bashful Beige Bunny Medium"), TOYS, "restock") == 0
    assert score(product("Jellycat Retired Bashful Lilac Bunny Limited Edition"), TOYS, "restock") > 0
    assert score(product("Pokemon Prismatic Evolutions Elite Trainer Box"), TOYS, "restock") > 0
    assert score(product("Gorillaz Demon Days Limited Edition Vinyl LP"), VINYL, "new") > 0


def test_our_own_shops_lane_posts_are_held_too(day):
    channel = shop_channel("Jadlam", "restock")
    assert day.search(channel, WARHAMMER) == "" and day.guard.status()["lanes_today"] == {"warhammer": 1}
    assert day.guard.lanes_aside() == 8  # paid from the shops' slice
    assert day.search(channel, WARHAMMER, second=True) == OVER_CAP


def test_a_footwear_post_never_gets_in(app):
    lead, why = normalize_ingest_payload(_post("Nike Dunk Low Panda Trainers UK 9", 60, was=110))
    assert lead is None and why
