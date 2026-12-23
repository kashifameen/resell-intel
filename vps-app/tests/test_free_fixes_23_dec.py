"""Four free fixes to where the paid eBay searches go and what they are used for (user, 23 Dec, evening).

1. A LEGO accessory is never valued as the set. 2. The maker's name is part of a House of Fraser search. 3. No paid searches
for restock-oos-monitor, nor for old posts at a restart. 4. The day's searches last the day, and proven channels never wait.
"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import BacklogLead, BlockedPost, Deal, SoldComp, WatchItem
from app.schemas import BundleItem, EmbedFieldPayload, EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import ebay_uk, fast_price, lego
from app.services.card_box import is_release_box
from app.services.compsapi import CompsApi
from app.services.market_check import MarketCheck
from app.services.monitor_embed import brand_of, branded_title, is_unbranded, names_brand, post_brand
from app.services.normalizer import flatten_payload
from app.services.product_key import product_key
from app.services.product_memory import post_title
from app.services.reprice import recheck_brandless
from app.services.search_guard import OVER_CAP, RESERVED, SearchGuard
from test_lego_number import _analysis, _comp

KIT = "Kyglaring LED Light Kit for Lego Icons Ghostbusters Ecto-1 Building Set, Creator Expert Lighting Accessories - Designed for Lego 10274"
KIT_URL = "https://www.amazon.co.uk/dp/B08R5TB4XQ"
CAR = [_comp(p, "LEGO Icons Ghostbusters ECTO-1 10274 New Sealed") for p in (199, 202, 205)]
KITS = [_comp(p, "Kyglaring LED light kit for LEGO 10274 Ghostbusters ECTO-1") for p in (60, 62, 61)]
OOS = "⚡┇restock-oos-monitor"


# ------------------------------------------------------------------------------- 1. an accessory is not the set
@pytest.mark.parametrize("title", [
    KIT, "Shining Blocks LED Lighting Kit for Lego Creator 10274 Ghostbusters ECTO-1", "LEGO 10274 ECTO-1 Light Kit", "Light Kit For Lego 10316",
    "Bricklight (SET NOT INCLUDED) Led Light kit for LEGO 10274", "Large Display Case for Lego 41164 10274 42125 75956 75337,22x12x10in Clear Acrylic",
    "BRIKSMAX Led Lighting Kit for Bugatti Chiron - Compatible with Lego 42083 Building Blocks Model - Not Include The Lego Set",
    "Lego 75192 Millennium Falcon Acrylic Display Case", "LEGO 75192 UCS Millennium Falcon Vertical Display Stand", "Lego Titanic 10294 Sticker Sheet",
    "Wall Mount Bracket for LEGO 75192", "Vertical Stand compatible Lego Millennium Falcon 75192", "Dust Cover for the LEGO Titanic 10294",
    "LEGO Harry Potter & Hogwarts 76419 Display Case", "LocoLee RC LED Light for LEGO 42143 Ferrari Daytona SP3 (Lights Only, Not Include Building Set)",
    "Light My Bricks 1.0 LED Light Kit LEGO 10316 Rivendell Twisted Wire Version", "Williams Racing FW14B Livery Sticker Set for LEGO 10353",
])
def test_things_made_for_a_set(title):
    assert lego.is_accessory(title) and product_key(title) == ""


@pytest.mark.parametrize("title", [
    "LEGO Jurassic World Dinosaur Fossils: T. rex Skull 76964 Model Kit with Display Stand and Nameplate, Gift for LEGO Fans",
    "LEGO 21348 Ideas Dungeons & Dragons: Red Dragon's Tale Set, Build and Display Model for Adults",
    "LEGO Star Wars TIE Interceptor 75382 Model Kit, Collectible Display Stand and Pilot Minifigure",
    "LEGO Super Mario 71407 Cat Peach Suit Expansion Set, Compatible with LEGO Mario Starter Course (Starter set not included)",
    "Building Set for LEGO Star Wars Fans: LEGO 75375 Millennium Falcon", "LEGO Friends 42620 Family Houses with Light Brick",
    "LEGO Technic Batmobile Tumbler - Remote Control - Working Steering & Lights 42239", "LEGO City 60423 Downtown Streetcar (batteries not included)",
    "LEGO Speed Champions 76934 Ferrari F40 with 2 Sticker Sheets, 318 Pieces", "LEGO F1 Display Truck with Audi F1 Race Car 60493",
    "LEGO Friends Ice Cream & Balloon Stand Toy 42692", "LEGO Ninjago Ninja Character Display 15th Anniversary 71866",
    "LEGO Pokémon Iconic Trainer Moments Poké Ball 72154 Set for Adults, Display Model Kit, Pikachu & Eevee Figures, 2386 pieces",
    "LEGO Art 31208 Hokusai The Great Wave Wall Art, 3D Wall Hanging Set", "Govee LED Strip Light Kit 10m", "Pokemon Acrylic Display Case",
])
def test_real_sets_and_other_goods_are_left_alone(title):
    assert not lego.is_accessory(title)


def kit_payload(title=KIT, price="£67.85"):
    return {"guild_name": "G", "channel_name": "50-percent-off-deals", "channel_id": "7", "timestamp": "2026-12-23T12:00:00Z",
            "embeds": [{"title": title, "url": KIT_URL, "fields": [{"name": "Current Price", "value": price}, {"name": "Was", "value": "~~£140.00~~"}]}]}


def test_a_light_kit_is_turned_away_before_anything_is_spent_on_it(app, client, monkeypatch):
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: pytest.fail("must not be priced"))
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: True)
    reply = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=kit_payload()).json()
    assert (reply["status"], reply["reason"]) == ("ignored", "lego_accessory")
    with app.state.session_factory() as db:
        assert db.query(BlockedPost).one().reason == "lego_accessory"  # the daily check can see it


def lead_of(title, url=KIT_URL, price=67.85, channel="x", footer=""):
    text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nCurrent Price: £{price}" + footer
    return NormalizedLead(guild_name="G", channel_name=channel, channel_id="1", unified_text=text, urls=[url], item_fingerprint="k",
                          dedup_hash=f"{title}{price}"[:64], timestamp="")


@pytest.fixture()
def lane(app, monkeypatch):
    """The fast lane with a paid account; ``lane.asked`` is every search it made."""
    lane = SimpleNamespace(asked=[], sales=CAR, pool=app.state.worker_pool)
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled = False, True
    lane.pool.settings = lane.pool.fast_price.settings = app.state.claude_backlog.settings = app.state.settings

    async def fetch(query, **_):
        lane.asked.append(query)
        return list(lane.sales), True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(
        has_spare=lambda **_: True, spare=lambda **_: 50, left_today=lambda: 100, on_pace=lambda: 50, day_total=lambda: 136, paid_plan=True))
    return lane


def test_the_fast_lane_values_the_set_but_not_its_light_kit(lane):
    assert asyncio.run(lane.pool.process_lead(lead_of(KIT))) is None and lane.asked == []
    deal = asyncio.run(lane.pool.process_lead(lead_of("LEGO Icons Ghostbusters ECTO-1 10274", price=120)))
    assert lane.asked == ["lego 10274"] and deal.avg_sold_price_gbp > 190


def test_any_valuation_of_a_light_kit_uses_only_light_kit_sales():
    post = f"Title: {KIT}\nURL: {KIT_URL}"
    wrong, rt = _analysis("LEGO Ghostbusters ECTO-1 10274", "10274", CAR, 202, buy=67.85)  # the valuer dropped "light kit" from the name
    assert wrong.roi.qualified
    wrong = lego.enforce(wrong, rt, post, [KIT_URL])
    assert not wrong.roi.qualified and wrong.roi.disqualification_reason == lego.ACCESSORY and wrong.research.comps == []
    photo, rt = _analysis("LED Light Kit for LEGO 10274", "10274", CAR + KITS, 202, buy=20)
    photo = lego.enforce(photo, rt)
    assert photo.roi.qualified and 55 < photo.research.avg_sold_price_gbp < 65 and "of the set itself" in photo.research.price_basis_note
    item = BundleItem(name="Light Kit for LEGO 10274", brand="LEGO", est_price_gbp=202, comps=list(CAR))
    lego.check_bundle_item(item)
    assert item.est_price_gbp == 0
    assert lego.set_query("led light kit for lego 10274") == ("led light kit for lego 10274", "")


def test_a_light_kit_is_no_sighting_of_a_set_on_the_watchlist(app):
    with app.state.session_factory() as db:
        for term in ("10274", "lego light kit"):
            db.add(WatchItem(user_id=1, kind="sku" if term.isdigit() else "keyword", term=term, target_price_gbp=150))
        db.commit()
    app.state.watchlist.invalidate()

    def hits(title):
        return [h.term for h in app.state.watchlist.check(f"Title: {title}\nURL: {KIT_URL}\nPrice: £67.85", [KIT_URL])]

    assert hits(KIT) == ["lego light kit"] and hits("LEGO Ghostbusters ECTO-1 10274") == ["10274"]


def stored(app, deal_id, title, raw, sales=(), **kw):
    row = dict(id=deal_id, title=title, raw_text=raw, qualified=True, buy_price_gbp=55, avg_sold_price_gbp=202, net_profit_gbp=116, net_roi_pct=200,
               fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4, price_basis="verified", status="new")
    with app.state.session_factory() as db:
        deal = Deal(**{**row, **kw})
        deal.comps = [SoldComp(marketplace="eBay UK", price_gbp=p, title=t, url=f"https://www.ebay.co.uk/itm/12345678901{i}") for i, (p, t) in enumerate(sales)]
        db.add(deal)
        db.commit()


def test_a_stored_light_kit_priced_as_the_set_is_corrected(app):
    stored(app, "kit", KIT, f"Title: {KIT}", [(202, "LEGO ECTO-1 10274")] * 3, brand="LEGO")
    stored(app, "own", KIT, f"Title: {KIT}", [(62, "Light kit for LEGO 10274")] * 3, brand="LEGO", avg_sold_price_gbp=62)
    assert lego.recheck_stored(app.state.session_factory) == {"checked": 2, "unproven": 1}
    with app.state.session_factory() as db:
        assert not db.get(Deal, "kit").qualified and db.get(Deal, "own").qualified
        assert db.get(Deal, "kit").disqualification_reason == lego.ACCESSORY


# ------------------------------------------------------------------------------------ 2. the maker in the search
POLO, POLO_URL = "Men's Polo Short Sleeve Polo Shirt", "https://www.houseoffraser.co.uk/brand/aquascutum/polo-short-sleeve-polo-shirt-542345"


def frasers(title=POLO, author="Aquascutum", url=POLO_URL, price="£20.00", footer="House of Resell In-House"):
    return IngestPayload(guild_name="HOR", channel_name="🏷️┇frasers-discount", channel_id="5", timestamp="2026-12-23T12:00:00Z", embeds=[EmbedPayload(
        author_name=author, title=title, url=url, footer_text=footer, fields=[EmbedFieldPayload(name="Current Price", value=price)])])


def test_the_maker_joins_the_title_of_an_in_house_post():
    text, _ = flatten_payload(frasers())
    assert post_title(text) == f"Aquascutum {POLO}" and post_brand(text) == "Aquascutum"
    assert post_title(flatten_payload(frasers("Off-White Diag T-Shirt", "Off White"))[0]) == "Off-White Diag T-Shirt"
    # elsewhere the author is the shop or the monitor itself
    for author in ("Amazon Deals", "Magic Madhouse UK V2", "https://www.johnlewis.com"):
        assert post_title(flatten_payload(frasers(author=author, footer="Neptun Monitors"))[0]) == POLO


@pytest.mark.parametrize("author,brand", [
    ("Fear Of God Essentials", "Fear Of God Essentials"), ("NN.07", "NN.07"), ("A.EMERY", "A.EMERY"), ("AC/DC", "AC/DC"), ("Drôle de Monsieur", "Drôle de Monsieur"),
    ("The Card Vault | https://thecardvault.co.uk/", ""), ("booghe.co.uk", ""), ("House of Fraser", ""), ("Unbranded", ""), ("N/A", ""), ("", ""),
    ("Dungeons & Dragons: Honor Among Thieves And More", ""),
])
def test_which_authors_are_makers(author, brand):
    assert brand_of(author) == brand


def test_when_a_title_already_names_the_maker():
    assert all(names_brand(*x) for x in (("Offwhite Tee", "Off-White"), ("Pokemon ETB", "Pokémon"), ("Mens Levis 501", "Levi's"), ("LEGO Friends 42675", "LEGO")))
    assert not any(names_brand(*x) for x in (("Embossed Summer Bag", "Boss"), ("Elegant Gown", "Gant"), ("Drawstring Bag", "Ring"), ("Summer Trousers", "MM")))
    assert branded_title("Wool Trousers", "MM") == "MM Wool Trousers"
    in_house = "[Embed 1]\nAuthor: {}\nTitle: Pet Gate\nFooter: House of Resell In-House"
    assert is_unbranded(in_house.format("Unbranded")) and not is_unbranded(in_house.format("Habitat"))


def test_the_search_and_the_sales_must_name_the_maker(lane):
    lane.sales = [_comp(p, "Ralph Lauren Mens Polo Short Sleeve Polo Shirt Navy L") for p in (60, 62, 64)]
    text, urls = flatten_payload(frasers())
    lead = NormalizedLead(guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls, item_fingerprint="f",
                          dedup_hash="f", timestamp="")
    assert asyncio.run(lane.pool.process_lead(lead)) is None  # another maker's sales prove nothing
    assert lane.asked and all(q.startswith("aquascutum ") for q in lane.asked)
    lane.sales = [_comp(p, "Aquascutum Mens Polo Short Sleeve Polo Shirt Navy L BNWT") for p in (60, 62, 64)]
    lane.pool.fast_price.guard = None
    deal = asyncio.run(lane.pool.process_lead(lead.model_copy(update={"dedup_hash": "g", "not_priced": "", "no_profit": False})))
    assert deal.title == f"Aquascutum {POLO}" and deal.qualified


def test_deals_priced_on_any_makers_sales_are_corrected_and_never_reused(app):
    jacket, in_house = "Men's Long Sleeve Medium Puffer Jacket", "\nURL: https://www.houseoffraser.co.uk/x\nPrice: £30\nFooter: House of Resell In-House"
    raw = f"[Embed 1]\nAuthor: Cape Heights\nTitle: {jacket}{in_house}"
    stored(app, "any", jacket, raw, [(80, "Mens North Face puffer jacket"), (82, "Mens long sleeve puffer Cape Heights"), (84, "Puffer jacket")], avg_sold_price_gbp=82)
    stored(app, "own", "Women's Boston Puffer Jacket", raw.replace(jacket, "Women's Boston Puffer Jacket"),
           [(p, "Cape Heights Womens Boston Puffer Jacket") for p in (80, 82, 84)], avg_sold_price_gbp=82)
    stored(app, "claude", f"Cape Heights {jacket} M", raw, [(80, "x")], avg_sold_price_gbp=82)
    memory, new_post = app.state.worker_pool.product_memory, raw.replace(f"Title: {jacket}", f"Title: Cape Heights {jacket}")
    with app.state.session_factory() as db:
        db.get(Deal, "claude").status = "passed"
        db.commit()
    assert not memory.knows(new_post) and not memory.knows(raw)
    assert recheck_brandless(app.state.session_factory) == {"checked": 2, "unproven": 1}
    assert recheck_brandless(app.state.session_factory) == {"checked": 0, "unproven": 0}
    with app.state.session_factory() as db:
        assert not db.get(Deal, "any").qualified and "Only 1 of the 3 sold listings" in db.get(Deal, "any").disqualification_reason
        assert db.get(Deal, "own").qualified and db.get(Deal, "own").title == "Cape Heights Women's Boston Puffer Jacket"
        db.get(Deal, "claude").status = "new"
        db.commit()
    assert memory.knows(new_post)  # the one that did name the maker is still good


# ------------------------------------------------------------------------ 3. nothing paid for restock-oos-monitor
def test_the_channel_that_never_wins_gets_no_paid_search_of_any_kind(app, lane, monkeypatch):
    guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: True)
    lane.pool.fast_price.guard = guard
    lead = lead_of("Sony WH-1000XM5 Wireless Headphones Black Limited Edition", price=150, channel=OOS)
    assert asyncio.run(lane.pool.process_lead(lead)) is None and lane.asked == [] and lead.not_priced == OVER_CAP
    with app.state.session_factory() as db:
        assert db.query(BacklogLead).count() == 1  # the free hourly check still looks at it
    check = MarketCheck(ebay_uk.COMPSAPI, app.state.settings, app.state.session_factory)
    check.guard = guard
    deal = Deal(qualified=True, channel_name=OOS, title="Sony WH-1000XM5", avg_sold_price_gbp=200)
    assert not check._due(deal)
    deal.channel_name = "pokemon-aio-scraper"
    monkeypatch.setattr(ebay_uk.COMPSAPI, "paused", False, raising=False)
    assert check._due(deal)


def test_its_known_winners_still_alert(app, lane):
    app.state.worker_pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)
    title = "Pokemon Prismatic Evolutions Elite Trainer Box"
    stored(app, "won", title, f"Title: {title}", [(120, title)] * 3, avg_sold_price_gbp=120, guild_name="G", channel_name="pokemon", buy_url="https://a.co.uk/1")
    deal = asyncio.run(lane.pool.process_lead(lead_of(title, "https://www.argos.co.uk/product/1", 50, OOS)))
    assert deal is not None and deal.qualified and lane.asked == []


# ---------------------------------------------------------------------------------------- 4. searches last the day
@pytest.fixture()
def day(app, monkeypatch, tmp_path):
    """A paid account with 136 searches a day, its guard, and a clock both follow."""
    clock = SimpleNamespace(now=datetime(2026, 12, 24, tzinfo=timezone.utc))
    settings = app.state.settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "d" / "v.txt")})
    api = CompsApi(settings, now=lambda: clock.now)
    api._save({**api._load(), "paid": True, "quota": 136 * 29, "used": 0})
    api._save(api._load())
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)
    guard = SearchGuard(settings, app.state.session_factory, lambda name: "proven" in name, lambda: clock.now.timestamp())
    api.set_aside, api.spare_used = guard.set_aside, guard.spare_used

    def search(channel, title, **kw):
        why = guard.spend(channel, title, **kw)
        if not why:
            data = api._load()
            data["used"], data["today"] = data["used"] + 1, data["today"] + 1
            api._save(data)
        return why

    return SimpleNamespace(clock=clock, api=api, guard=guard, search=search)


PLAIN, HYPED, BOX = "Brabantia Cordless Kettle Matt Black", "Nintendo Switch 2 Mario Kart World", "2026 Topps Chrome Marvel Studios Hobby Box"


def test_a_busy_day_still_has_searches_in_the_evening(day):
    assert day.api.day_total() == 136
    done, refused = Counter(), Counter()
    for minute in range(0, 24 * 60, 5):
        day.clock.now = datetime(2026, 12, 24, tzinfo=timezone.utc) + timedelta(minutes=minute)
        hour = day.clock.now.hour
        for i in range(2):  # far more posts than searches, from many channels
            for channel, title in ((f"weak-{minute % 50}-{i}", PLAIN), (f"hype-{minute % 50}-{i}", HYPED)):
                (refused if day.search(channel, title) else done)[(channel[:4], hour)] += 1
        if minute % 60 == 30:
            assert day.search("proven-1", PLAIN) == ""  # one an hour, all day: never kept waiting
    weak, hyped = ([done[(kind, h)] for h in range(24)] for kind in ("weak", "hype"))
    assert 35 <= sum(weak) <= 42 and sum(hyped) > sum(weak)
    # it used to be over by 11:00
    assert sum(weak[8:]) >= 20 and sum(hyped[12:]) >= 18 and sum(weak[16:22]) and sum(hyped[16:22]) >= 10
    assert day.api.left_today() >= day.guard.settings.search_keep_for_boxes


def test_proven_channels_do_not_wait_for_the_clock(day):
    assert [day.search("proven-1", PLAIN) for _ in range(30)] == [""] * 30  # a burst just after midnight
    assert day.api.on_pace() == 0 and not day.api.has_spare()
    assert day.search("weak", PLAIN) == RESERVED and day.search("weak", HYPED) == RESERVED
    assert is_release_box(BOX) and day.search("weak", BOX) == ""  # nor does a new hobby box, whoever posts it
    assert day.search("proven-1", PLAIN) == "" and day.search("proven-1", PLAIN, second=True) == RESERVED
    day.clock.now += timedelta(hours=9)  # the clock has caught up
    assert day.search("weak", HYPED) == "" and day.search("weak", PLAIN) == "" and day.search("proven-1", PLAIN, second=True) == ""


def test_the_others_never_use_the_last_of_the_day(day):
    day.clock.now = day.clock.now.replace(hour=23, minute=50)
    channels = iter(f"hype-{i}" for i in range(1000))
    while not day.search(next(channels), HYPED):
        pass
    kept = day.api.left_today()
    assert kept in (21, 22) and day.search("weak", PLAIN) == RESERVED
    assert [day.search(f"proven-{i}", PLAIN) for i in range(kept - 8)] == [""] * (kept - 8)
    assert day.search("proven-1", PLAIN) == RESERVED and day.search("weak", BOX) == ""


def test_what_the_weaker_channels_used_is_remembered_and_starts_again_each_day(day, app):
    assert day.search("weak", PLAIN) == "" and day.search("weak", HYPED) == "" and day.guard.spare_used() == 1
    again = SearchGuard(day.guard.settings, app.state.session_factory, clock=lambda: day.clock.now.timestamp())
    assert again.spare_used() == 1 and again.status()["weaker_channels_today"] == 1
    day.clock.now += timedelta(days=1)
    assert again.spare_used() == 0


def test_a_hyped_post_ahead_of_the_clock_waits_for_the_free_check(app, client, monkeypatch):
    seen, account = [], SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90)
    app.state.settings.deal_ai_enabled = False
    monkeypatch.setattr(app.state, "comps_api", account)
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: False)
    monkeypatch.setattr(app.state.channel_picker, "free_watch_only", lambda *a: True)
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: seen.append("free") or True)
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: seen.append("queued") or True)
    for i, (title, pace) in enumerate(((HYPED, 0), (HYPED, 5), (BOX, 0))):
        account.on_pace = lambda pace=pace: pace
        post = {**kit_payload(title, f"£{50 + i}.00"), "channel_name": "new-shop"}
        post["embeds"][0]["url"] = f"https://www.argos.co.uk/product/{i}"
        client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=post)
    assert seen == ["free", "queued", "queued"]


def test_the_settings_page_says_so(app, client, monkeypatch):
    from conftest import login

    login(client)
    monkeypatch.setattr(app.state.comps_api, "status", lambda: {
        "enabled": True, "left": 4000, "left_today": 100, "day_total": 136, "renews_text": "22 January", "last_error": None})
    app.state.search_guard.note(OOS, 3)
    page = client.get("/settings").text
    assert "hour by hour" in page and "no paid searches any more" in page
    health = client.get("/health").json()["search_guard"]
    assert health["fixed_caps"] == {"70-90-discount": 2, "restock-oos-monitor": 0} and "all_but_proven_may_use_now" in health
