"""Sealed hobby boxes. On 23 Dec 2026 the 2026 Topps Chrome Marvel Studios hobby box (£315, reselling at £400 to £415) was posted
as a launch draw, guessed at £11 profit and never compared with eBay."""

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.models import Deal, Raffle, SearchMiss, SoldComp, WatchItem
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, SoldCompItem
from app.services import ebay_uk, fast_price, worker
from app.services.alert_tier import HIGH, WATCH, alert_tier
from app.services.card_box import is_release_box, kind_of_box
from app.services.fast_price import FastPrice
from app.services.normalizer import flatten_payload
from app.services.postage import with_postage
from app.services.prefilter import is_hype
from app.services.product_key import plain_title, product_key
from app.services.raffles import RAFFLE_RE, RaffleScanner, preorder_note, raffle_alert_text
from app.services.release_radar import ReleaseRadar
from app.services.same_item import agreeing, is_multi, is_same_item, search_words
from app.services.sales_speed import speed_of
from app.services.search_guard import RESERVED, SearchGuard
from app.services.shop_filter import score, why_skip
from app.services.shop_list import SHOPS, TCG
from app.services.shop_watch import parse_shopify_products
from app.services.topps_launches import CHANNEL, ToppsLaunches, coming_boxes, open_launches, to_payload
from app.services.worker import get_or_create_runtime_settings, snapshot_settings
from conftest import login

HOBBY = "2026 Topps Chrome® Marvel Studios - Hobby Box"
VALUE = "2026 Topps Chrome® Marvel Studios - Value Box"
DELIGHT = "2026 Topps Chrome® Marvel Studios - Breaker's Delight"
PAGE = "https://launchesuk.topps.com/en-GB/launch/2026-topps-chromer-marvel-studios-hobby-box"


def sale(price, title="2026 Topps Chrome Marvel Studios Hobby Box Sealed", n=1, days_ago=0):
    day = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return SoldCompItem(marketplace="eBay UK", sold_date=f"{day:%d %b %Y}", condition="Brand New", price_gbp=price, title=title,
                        url=f"https://www.ebay.co.uk/itm/22345678{n:04d}")


# ------------------------------------------------------------------------------------------- one title, one product
@pytest.mark.parametrize("title", [
    HOBBY, "1 × " + HOBBY, "1 x 2026 Topps Chrome Marvel Studios Hobby Box", "Topps Chrome™ Marvel Studios 2026 - Hobby",
    "Pre Order - 2026 Topps Chrome Marvel Studios Hobby Box", "2026 Topps Marvel Studios Chrome Hobby Box",
    "Topps Chrome Marvel Studios 2026 - Hobby Pre-Order"])
def test_every_way_of_writing_the_hobby_box_is_one_product(title):
    clean = plain_title(title)
    assert not any(mark in clean for mark in "®™©×") and not is_multi(clean)
    assert product_key(clean) == product_key(plain_title(HOBBY)) != ""
    assert is_release_box(title) and is_hype(title) and kind_of_box(title) == "hobby"
    words = search_words(clean).split()
    assert {"topps", "chrome", "marvel", "studios", "2026", "hobby", "box"} == set(words)
    assert is_same_item(clean, sale(400)) and not is_same_item(clean, sale(45, "2026 Topps Chrome Marvel Studios Value Box"))


def test_the_kinds_of_box_never_meet():
    kinds = {HOBBY: "Hobby Box", VALUE: "Value Box", DELIGHT: "Breakers Delight Box", HOBBY.replace("Hobby", "Jumbo"): "Jumbo Box",
             HOBBY.replace("Hobby Box", "Sealed Case"): "Sealed Case"}
    for title in kinds:
        for other, words in kinds.items():
            assert is_same_item(plain_title(title), sale(100, f"Topps Chrome Marvel Studios 2026 {words} New")) is (title == other), (title, words)
    keys = [product_key(plain_title(t)) for t in (HOBBY, VALUE, DELIGHT)]
    assert len(set(keys)) == 3 and all(keys)
    assert product_key("2026 Topps Chrome Marvel Studios Blaster Box") == product_key(VALUE)  # sellers' name for the value box
    assert not is_release_box(VALUE) and is_release_box(DELIGHT)


@pytest.mark.parametrize("other", [
    "2025 Topps Chrome Marvel Studios Hobby Box", "2026 Topps Chrome Marvel Hobby Box", "2026 Topps Marvel Studios Hobby Box",
    "2026 Topps Chrome Marvel Studios Sapphire Hobby Box", "2026 Topps Chrome Marvel Studios Hobby Box Break Spot", "2x 2026 Topps Chrome Marvel "
    "Studios Hobby Box", "2026 Topps Chrome Marvel Studios Hobby Pack", "2026 Topps Chrome Marvel Studios Box", "2026 Topps Chrome Marvel Studios "
    "Hobby Box EMPTY", "2026 Topps Chrome Marvel Studios Iron Man Refractor #12 Hobby"])
def test_near_misses_are_not_the_hobby_box(other):
    assert not is_same_item(plain_title(HOBBY), sale(400, other))


def test_seasons_and_short_names_are_read_the_same_way():
    a, b = "2025/26 Topps Chrome UEFA Club Competitions Hobby Box", "Topps Chrome UCC 25/26 - Hobby Box"
    assert product_key(a) == product_key(b) and is_release_box(a) and is_release_box(b)
    assert is_same_item(a, sale(200, b)) and not is_same_item(a, sale(200, "2024/25 Topps Chrome UCC Hobby Box"))
    assert search_words(b).endswith("2025 26 hobby box")  # eBay does not know our own word for a season
    year_missing = "Topps Chrome Formula 1 Hobby Box"
    sales = [sale(300, "2026 Topps Chrome F1 Hobby Box", 1), sale(310, "2026 Topps Chrome F1 Hobby Box", 2), sale(150, "2024 Topps Chrome F1 Hobby Box", 3)]
    assert agreeing(year_missing, sales) == [] and len(agreeing(year_missing, sales[:2])) == 2


@pytest.mark.parametrize("title,expected", [
    ("Panini Prizm FIFA World Cup 2026 Soccer Mega Hobby Box", False), ("PRIZM MARVEL VILLAINS -TRADING CARDS - (HOBBY BOX)", True), ("2025-26 Upper Deck Series 1 Hockey Hobby Box", True),
    ("2026 Topps Chrome Football Jumbo Box Sealed Case (8 Boxes)", True), ("Toploaders Sealed Case", False),
    ("Hobby Craft Storage Box", False), ("2026 Topps Chrome Marvel Studios Hobby Box Spot #4", False)])
def test_what_counts_as_a_release_box(title, expected):
    assert is_release_box(title) is expected


@pytest.mark.parametrize("title,other", [  # pairs from the shops' own lists on 23 Dec, at very different prices
    ("Panini Prizm FIFA World Cup 2026 Soccer Mega Hobby Box", "2026 Panini Prizm FIFA World Cup Soccer Hobby Box"),
    ("Topps Chrome Black NBA 25/26 Hobby Box", "2025-26 Topps Chrome NBA Hobby Box"),
    ("2025 Panini Prizm Football Hobby International Box", "2025 Panini Prizm Football Hobby Box"),
    ("2026 Panini Donruss Baseball Fat Pack", "2026 Panini Donruss Baseball Fat Pack Box")])
def test_lines_that_only_look_alike_are_kept_apart(title, other):
    assert product_key(title) != product_key(other) or not product_key(title)
    assert not is_same_item(title, sale(100, other)) and not is_same_item(other, sale(100, title))


def test_a_line_called_select_or_black_has_a_key_and_a_search_ebay_understands():
    assert product_key("2026 Panini Select WNBA Basketball Hobby Box") == product_key("Panini Select WNBA Basketball 2026 - Hobby")  != ""
    assert search_words("Topps Chrome Black NBA 25/26 Hobby Box") == "topps chrome black nba 2025 26 hobby box"
    assert search_words("2026 Panini Select WNBA Basketball Hobby Box") == "2026 panini select wnba basketball hobby box"


# ------------------------------------------------------------------------------------------- money and priority
def runtime(app, **changes):
    with app.state.session_factory() as db:
        row = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
    for key, value in changes.items():
        setattr(row, key, value)
    return row


def test_a_hobby_box_has_its_own_minimum_roi_and_nothing_else_does(app):
    base = runtime(app, min_roi_pct=25.0, min_roi_box_pct=8.0)
    assert with_postage(base, HOBBY, 315).min_roi_pct == 8.0
    assert with_postage(base, VALUE, 35).min_roi_pct == with_postage(base, "LEGO 10316 Rivendell", 300).min_roi_pct == 25.0
    base.size_based_postage = False
    assert with_postage(base, HOBBY, 315).min_roi_pct == 8.0
    base.min_roi_pct = 5.0
    assert with_postage(base, HOBBY, 315).min_roi_pct == 5.0  # never stricter than the user's own


def test_the_setting_is_on_the_page(app, client):
    login(client)
    assert 'name="min_roi_box_pct"' in client.get("/settings").text


def test_the_guard_treats_hobby_boxes_like_pokemon_and_keeps_the_last_searches_for_them(app, monkeypatch):
    account = SimpleNamespace(paid_plan=True, left=60, day_total=lambda: 136, has_spare=lambda **k: False, spare=lambda **k: 0,
                              on_pace=lambda: 9)
    account.left_today = lambda: account.left
    monkeypatch.setattr(ebay_uk, "COMPSAPI", account)
    guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: name == "proven")
    assert guard.spend("weak", "Brabantia Kettle Matt Black") == RESERVED
    assert guard.spend("weak", HOBBY) == ""  # into the reserve
    account.left = app.state.settings.search_keep_for_boxes
    assert guard.spend("proven", "Brabantia Kettle Matt Black") == RESERVED
    assert guard.spend("weak", HOBBY) == ""
    guard.remember_dead_end("hobby", "weak", HOBBY)
    with app.state.session_factory() as db:
        until = db.execute(select(SearchMiss.until)).scalar_one().replace(tzinfo=timezone.utc)
    assert until < datetime.now(timezone.utc) + timedelta(days=1, minutes=1)


def boxed_deal(title=HOBBY, days=(0, 0), net=37.0, roi=11.8):
    today = datetime.now(timezone.utc)
    comps = [SoldComp(sold_date=f"{today - timedelta(days=d):%d %b %Y}", price_gbp=400, title=title, url="https://www.ebay.co.uk/itm/1") for d in days]
    return Deal(id="b1", title=title, qualified=True, net_profit_gbp=net, net_roi_pct=roi, buy_price_gbp=315.0, avg_sold_price_gbp=410.0,
                sold_30d_count=len(days), comps=comps, stock_urgency="", ingested_at=today)


def test_a_box_that_only_just_came_out_is_high_priority_once_three_sales_agree():
    two = alert_tier(boxed_deal())  # since 24 Dec: two sales are never enough to be sure, whatever it is
    assert two.name == WATCH and "low price confidence: only 2 sold prices found" in two.why
    tier = alert_tier(boxed_deal(days=(0, 0, 1)))
    assert tier.name == HIGH and "just released" in tier.reasons
    assert speed_of(boxed_deal())["rating"] == "new"
    assert alert_tier(boxed_deal(days=(1, 60))).name == WATCH  # it has been out for two months: that is slow
    assert alert_tier(boxed_deal(days=[0] * 12)).name == HIGH and "just released" not in str(alert_tier(boxed_deal(days=[9] * 12)).reasons)
    assert alert_tier(boxed_deal(title=VALUE, days=(0, 0, 1))).name == WATCH
    assert alert_tier(boxed_deal(title="LEGO 10316 Rivendell", days=(0, 0, 1))).name == WATCH


# ------------------------------------------------------------------------------------------- the launch draw
def launch_post(title=HOBBY, price=315.0, url=PAGE):
    closes = datetime.now(timezone.utc) + timedelta(minutes=50)
    return to_payload({"slug": url.rsplit("/", 1)[-1], "title": title, "price": price, "start": closes - timedelta(hours=1), "end": closes,
                       "limit": 4, "image": ""})


class Guess:
    """Gemini: may be asked what a release is worth, never to read a post that says everything."""

    def __init__(self, low=380.0, high=440.0):
        self.range, self.asked = (low, high), 0

    def can_search(self):
        return True

    async def _call_model(self, **k):
        raise AssertionError("the post says it all")

    async def _generate_grounded(self, **k):
        self.asked += 1
        return json.dumps({"est_resale_low_gbp": self.range[0], "est_resale_high_gbp": self.range[1], "hype": "high", "reasons": ["Demand: sold out."]}), []


@pytest.fixture()
def launch(app, monkeypatch):
    """Send the launch post in and let the worker have it: run(sales) -> (deal alerts, raffle alerts, guesses made)."""
    pool, alerts, raffle_alerts, engine = app.state.worker_pool, [], [], Guess()

    async def send(deal, *a, **k):
        alerts.append(deal)
        return {"fcm": True}

    async def notify(raffle, **k):
        raffle_alerts.append(raffle_alert_text(raffle)[0])
        return True

    async def asks(query, **k):
        return 5, [400.0, 415.0, 430.0]

    monkeypatch.setattr(worker, "send_deal_notifications", send)
    monkeypatch.setattr("app.services.raffles.fetch_ebay_uk_active_asks", asks)
    pool.fast_price = FastPrice(app.state.settings.model_copy(update={"fast_price_enabled": True}))
    app.state.settings.deal_ai_enabled = False
    pool.raffle_scanner = RaffleScanner(app.state.settings, app.state.session_factory, engine, notify=notify)

    def run(sales, payload=None):
        async def lookup(query, **kw):
            run.queries.append(query)
            return sales, True

        monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", lookup)
        queued = []
        monkeypatch.setattr(pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
        from app.routers.ingest import handle_payload

        run.answer = asyncio.run(handle_payload(app, payload or launch_post()))
        for lead in queued:
            asyncio.run(pool._raffle(lead) if lead.kind == "raffle" else pool.process_lead(lead))
        return alerts, raffle_alerts, engine

    run.queries = []
    return run


def test_the_missed_box_is_priced_on_ebay_and_alerted_once(app, launch):
    """£315 from the shop, eBay sales at £400 to £415: the example that was missed."""
    alerts, raffle_alerts, engine = launch([sale(400, n=1), sale(410, n=2), sale(415, n=3), sale(45, VALUE, 4), sale(36, VALUE, 5)])
    assert launch.answer["reason"] == "raffle" and launch.queries == ["2026 topps chrome marvel studios hobby box"]
    deal, = alerts
    assert raffle_alerts == [] and engine.asked == 0  # one alert, and no AI
    assert deal.qualified and 400 <= deal.avg_sold_price_gbp <= 415 and 25 <= deal.net_profit_gbp <= 45
    assert "Launch draw" in deal.price_signal and "before" in deal.price_signal and deal.buy_url == PAGE
    assert alert_tier(deal).name == HIGH and "just released" in alert_tier(deal).reasons
    with app.state.session_factory() as db:
        raffle = db.execute(select(Raffle)).scalar_one()
        assert raffle.notified_at and raffle.recommendation == "enter" and raffle.retail_price_gbp == 315 and raffle.closes_at
        assert raffle.est_profit_gbp == deal.net_profit_gbp and "eBay UK sales" in raffle.verdict_note
    launch([sale(410)])
    assert launch.answer["reason"] == "duplicate_24h" and len(alerts) == 1


def test_without_sales_a_hyped_box_is_judged_on_the_middle_of_the_guess(app, launch):
    alerts, raffle_alerts, engine = launch([])
    assert alerts == [] and engine.asked == 1
    title, = raffle_alerts
    assert "Enter" in title and "£11 to £63" in title  # both ends are shown: £380 leaves £11, £440 leaves £63


def test_a_guess_that_can_lose_money_still_does_not_alert(app, launch):
    app.state.worker_pool.raffle_scanner.engine = Guess(320.0, 480.0)
    assert launch([])[:2] == ([], [])
    rows = app.state.worker_pool.blocked.report(f"{datetime.now(timezone.utc):%Y-%m-%d}", "", "", 50, 0)
    assert HOBBY.split("®")[0] in json.dumps(rows, ensure_ascii=False)  # and it is in the log for the daily check


def test_the_same_box_from_an_ordinary_shop_post_goes_the_ordinary_way(launch):
    post = IngestPayload(guild_name="G", channel_name="online-flips", channel_id="9", message_id="1", timestamp="", embeds=[EmbedPayload(
        title="1 × " + HOBBY, url="https://shop.example/p/box", description="FCFS", image_url="", fields=[EmbedFieldPayload(name="Price", value="£315.00")])])
    alerts, raffle_alerts, _ = launch([sale(400, n=1), sale(410, n=2)], post)
    assert launch.answer.get("reason") != "raffle" and raffle_alerts == [] and len(alerts) == 1
    assert "×" not in alerts[0].title and not alerts[0].price_signal


def test_a_release_with_no_sales_yet_is_compared_with_the_other_shops(app, launch, monkeypatch):
    """The morning of the release, an ordinary post, nothing sold on eBay: two card shops ask £400 to £425 for the same box."""
    told = []

    async def notify(hit):
        told.append(hit)
        return True

    pool, history = app.state.worker_pool, app.state.price_history
    pool.new_release.notify = notify
    listing = lambda shop, price, title=HOBBY: history.observe_shop(  # noqa: E731
        shop, [{"title": title, "price": price, "url": f"https://{shop[:4].strip().lower()}.example/{price}", "was": None}])

    def post(n, price=315.0):
        return IngestPayload(guild_name="G", channel_name="online-flips", channel_id="9", message_id=str(n), timestamp="", embeds=[EmbedPayload(
            title=HOBBY, url=f"https://shop.example/p/{n}", description="", image_url="", fields=[EmbedFieldPayload(name="Price", value=f"£{price:.2f}")])])

    listing("Pcommando Cards", 399.99, "Pre Order - 2026 Topps Chrome Marvel Studios Hobby Box")
    listing("Jake's Breaks", 45.0, VALUE)
    launch([], post(1, 320.0))
    assert told == []  # one other shop proves nothing, and the value box is not a price for this
    listing("Sports Cards Direct", 424.99, "Topps Chrome® 2026 Marvel Studios Hobby Box")
    assert launch([], post(2, 390.0))[0] == [] and told == []  # no profit at the cheapest of them

    # eBay was asked and has no sales: a card on the feed and an alert, both labelled as what they are
    alerts, _, _ = launch([], post(3, 316.0))
    deal, = alerts
    assert deal.price_basis == "ask_estimate" and deal.price_confidence == "low" and deal.avg_sold_price_gbp == 399.99
    assert "Retail Ask Estimate (Low eBay Comps)" in deal.price_basis_note and "Pcommando Cards £400" in deal.price_basis_note
    assert alert_tier(deal).name == WATCH and told == []
    assert len(launch([], post(5, 316.0))[0]) == 1  # the same shop and price again: no second alert

    # eBay could not be asked: told once, without a card
    async def unanswered(lead, runtime, speed=None):
        lead.not_priced = "not_priced_no_ebay"

    with app.state.session_factory() as db:
        for row in db.execute(select(Deal)).scalars():
            db.delete(row)
        db.commit()
    monkeypatch.setattr(pool.fast_price, "price", unanswered)
    launch([], post(6))
    hit, = told
    from app.services.watchlist import hit_alert

    title, body = hit_alert(hit)
    assert title.startswith("NEW RELEASE, NO EBAY SALES YET") and "£315.00" in title
    assert "2 other UK shops ask £400 to £425" in body and "about £28" in body and "not sales" in body
    launch([], post(7, 314.0))
    assert len(told) == 1  # the same box from another channel
    launch([], launch_post())
    assert len(told) == 1  # a draw has its own alert


def test_first_come_first_served_is_not_a_draw():
    assert not RAFFLE_RE.search("Restock, FCFS") and RAFFLE_RE.search("Launch draw: opens 10:00")


# ------------------------------------------------------------------------------------------- Topps' own launch list
def listed(**changes):
    row = {"product": HOBBY, "price": 315, "currency": "GBP", "country": "GB", "start": "2026-12-23T10:00:00.000Z", "end": "2026-12-23T11:00:00.000Z",
           "slug": PAGE.rsplit("/", 1)[-1], "isPublished": True, "inventory": [{"maxProductQuantityPerEntry": 4}]}
    return {**row, **changes}


def launch_list(*rows):
    return {"result": {"pageContext": {"draws": list(rows)}}}


def test_the_launch_list_gives_the_boxes_that_can_still_be_had():
    now = datetime(2026, 12, 23, 9, 45, tzinfo=timezone.utc)
    box, = open_launches(launch_list(
        listed(), listed(end="2026-12-22T11:00:00Z"), listed(product="Test Sally UK Hobby Box Topps"), listed(currency="USD"), listed(country="US"),
        listed(isPublished=False), listed(price=None), listed(slug="../../evil"), listed(product="Topps Poster"), "junk"), now)
    assert (box["title"], box["price"], box["limit"]) == (HOBBY, 315.0, 4)
    embed = to_payload(box).embeds[0]
    assert embed.url == PAGE and embed.fields[1].value == "opens 23 Dec 10:00, closes 23 Dec 11:00"
    assert open_launches({"other": 1}, now) == open_launches([], now) == []


def test_the_reader_is_polite_and_passes_each_box_on_once(test_settings):
    asked, handed, answers = [], [], []
    soon = datetime.now(timezone.utc) + timedelta(hours=1)
    body = launch_list(listed(end=soon.isoformat()))

    async def respond(request):
        asked.append(request)
        return answers.pop(0)

    async def handle(payload):
        handed.append(payload)
        return {"status": "queued", "reason": "raffle"}

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            reader = ToppsLaunches(test_settings, handle, client)
            answers.extend([httpx.Response(200, json=body, headers={"etag": '"a"'}), httpx.Response(304), httpx.Response(200, json=body), httpx.Response(429)])
            return [await reader.poll() for _ in range(6)], reader

    counts, reader = asyncio.run(go())
    assert counts == [1, 0, 0, 0, 0, 0] and len(asked) == 4  # refused: not asked again for hours
    assert asked[1].headers["if-none-match"] == '"a"' and "Mozilla" not in asked[0].headers["user-agent"]
    assert {str(r.url) for r in asked} == {"https://launchesuk.topps.com/page-data/launch/page-data.json"}
    assert handed[0].channel_name == CHANNEL and reader.status()["paused_until"]


def test_its_channel_is_watched_and_has_a_switch(app, client):
    assert app.state.channel_picker.decide("1", CHANNEL, "TOPPS")[0]
    login(client)
    assert "Topps UK launches" in client.get("/settings").text and client.get("/health").json()["topps_launches"]["enabled"]


# ------------------------------------------------------------------------------------------- radar to watchlist
def release(title, days=10, rrp=150.0, **kw):
    return {"title": title, "release_date": (date.today() + timedelta(days=days)).isoformat(), "rrp_gbp": rrp, "est_resale_low_gbp": 200,
            "est_resale_high_gbp": 260, "hype": "high", "category": "Topps", **kw}


F1 = "2026 Topps Composite Formula 1® - Hobby Box"


def test_coming_hobby_boxes_are_watched_at_their_retail_price(app):
    app.state.settings.auto_watch_enabled = True
    radar = app.state.release_radar
    items = [release(F1), release("2026 Topps Star Wars Masterwork - Hobby Box", rrp=None), release("2027 Topps Chrome WWE - Hobby Box", days=300),
             release("LEGO Icons Something New 10400")]
    out = asyncio.run(radar.import_items({"releases": items, "sources": [{"title": "s", "url": "https://example.com"}]}))
    assert out["releases"] >= 1
    asyncio.run(radar.import_items({"releases": items[:1]}))  # every day's list has it again
    with app.state.session_factory() as db:
        row, = db.execute(select(WatchItem).where(WatchItem.source == "release")).scalars().all()
        assert row.target_price_gbp == 157.5 and row.term == F1.replace("® ", " ")
        assert (row.expires_at.date() - date.today()).days in range(38, 43)
    watch, check = app.state.watchlist, lambda title, price, n: app.state.watchlist.check(  # noqa: E731
        f"[Embed 1]\nTitle: {title}\nURL: https://new.example/{n}\nPrice: £{price:.2f}", [f"https://new.example/{n}"], "deals")
    assert check("Topps Composite F1 2026 Hobby Box", 239.99, 1) == [] and check("2026 Topps Composite Formula 1 Value Box", 35, 2) == []
    hit, = check("Topps Composite F1 2026 Hobby Box - Pre-Order", 150, 3)
    from app.services.watchlist import hit_alert

    title, body = hit_alert(hit)[:2]
    assert title.startswith("NEW RELEASE WATCHLIST HIT") and "retail price" in body and watch is not None


def test_a_loss_at_the_cautious_guess_alone_does_not_keep_a_box_off_the_watchlist(app):
    app.state.settings.auto_watch_enabled = True
    asyncio.run(app.state.release_radar.import_items({"sources": [{"title": "s", "url": "https://example.com"}], "releases": [
        release("Topps True Football Bundesliga 2025/26 - Hobby Box", rrp=340, est_resale_low_gbp=380, est_resale_high_gbp=450),
        release("2026 Topps Star Wars Masterwork - Hobby Box", rrp=450, est_resale_low_gbp=400, est_resale_high_gbp=480)]}))
    with app.state.session_factory() as db:
        row, = db.execute(select(WatchItem).where(WatchItem.source == "release")).scalars().all()
        assert "Bundesliga" in row.term


FOR_RELEASE = "<p><b>PRE-ORDER DETAILS:</b></p><p>Orders taken during pre-order window will begin shipping ahead of release date, {}.</p>"


def test_a_pre_order_on_topps_own_list_puts_the_box_on_the_watchlist_until_it_is_out(app):
    """The six ways its pages wrote it in 2026, and the box names as they stand there."""
    app.state.settings.auto_watch_enabled = True
    now = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    rows = [listed(product=name, price=price, start="2026-12-02T16:00:00Z", end="2026-12-02T17:00:00Z", extraDescription=text) for name, price, text in (
        ("2026 Topps Star Wars Masterwork - Hobby Box- Pre-Order", 450, "PRE-ORDER DETAILS: Orders placed during the pre-order period are due to start being "
         "dispatched ahead of the product release date, 30 December 2026, with the aim of delivering them by that date."),
        ("2026 Bowman Draft Baseball - Jumbo Box - Pre Order", 495, FOR_RELEASE.format("13 January, 2027")),
        ("2026 Topps Chrome® Update Series Baseball - Hobby Box", 220, FOR_RELEASE.format("January 9, 2027")),
        ("2026 Topps Composite Formula 1® - Hobby Box", 150, FOR_RELEASE.format("17 December 2026")),  # that day has passed: the radar knows the new one
        ("2026 Topps Midnight Football - Value Box", 45, FOR_RELEASE.format("13 January 2027")),
        ("2026 Topps Royalty WWE - Hobby Box", 805, "A new release date for a box that is not a pre-order: 30 December 2026"))]
    boxes = coming_boxes(launch_list(*rows), now)
    assert [(b["title"], str(b["out"])) for b in boxes] == [
        ("2026 Topps Star Wars Masterwork - Hobby Box", "2026-12-30"), ("2026 Bowman Draft Baseball - Jumbo Box", "2027-01-13"),
        ("2026 Topps Chrome® Update Series Baseball - Hobby Box", "2027-01-09")]
    assert open_launches(launch_list(*rows), now) == []  # their draws are long closed: nobody is told to enter

    auto = app.state.auto_watch
    asyncio.run(app.state.release_radar.import_items({"sources": [{"title": "s", "url": "https://example.com"}], "releases": [
        release("2026 Topps Star Wars Masterwork - Hobby Box", days=20, rrp=440, est_resale_low_gbp=620, est_resale_high_gbp=775),
        release("2026 Bowman Draft Baseball - Jumbo Box", rrp=495)]}))
    auto.add_preordered(boxes), auto.add_preordered(boxes)
    with app.state.session_factory() as db:
        kept = {w.term: (w.target_price_gbp, w.last_win_at.date()) for w in db.execute(select(WatchItem)).scalars()}
    assert kept == {"2026 Topps Star Wars Masterwork - Hobby Box": (462.0, date.today() + timedelta(days=20)),  # the radar's word stands
                    "2026 Topps Chrome Update Series Baseball - Hobby Box": (231.0, date(2027, 1, 9))}  # Bowman loses money at any estimate


def test_the_reader_hands_pre_orders_to_the_watchlist(app, test_settings):
    given, out = [], date.today() + timedelta(days=25)
    body = launch_list(listed(end="2026-12-02T17:00:00Z", extraDescription=FOR_RELEASE.format(f"{out:%-d %B %Y}")))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))) as client:
            reader = ToppsLaunches(test_settings, None, client)
            reader.auto_watch = SimpleNamespace(add_preordered=lambda boxes: given.extend(boxes) or len(boxes))
            return await reader.poll(), reader.status()

    passed, status = asyncio.run(go())
    assert passed == 0 and [b["out"] for b in given] == [out] and status["put_on_the_watchlist"] == 1
    assert app.state.topps_launches.auto_watch is app.state.auto_watch


def test_a_new_pre_order_goes_in_before_its_watch_entry_and_an_unchanged_list_tries_again(test_settings):
    order, out, now = [], date.today() + timedelta(days=25), datetime.now(timezone.utc)
    body = launch_list(listed(start=(now - timedelta(minutes=5)).isoformat(), end=(now + timedelta(minutes=50)).isoformat(),
                              extraDescription=FOR_RELEASE.format(f"{out:%-d %B %Y}")))

    async def handle(payload):
        order.append("draw")
        return {"status": "queued"}

    def answer(request):
        return httpx.Response(304) if request.headers.get("if-none-match") else httpx.Response(200, json=body, headers={"etag": "x"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            reader = ToppsLaunches(test_settings, handle, client)
            reader.auto_watch = SimpleNamespace(add_preordered=lambda boxes: order.append("watch") or 0)
            await reader.poll()
            await reader.poll()

    asyncio.run(go())
    assert order == ["draw", "watch", "watch"]


def test_a_box_the_radar_prices_at_a_loss_leaves_the_watchlist(app):
    app.state.settings.auto_watch_enabled = True
    auto, title = app.state.auto_watch, "2026 Bowman Draft Baseball - Jumbo Box"
    topps = [{"title": title, "price": 495.0, "out": date.today() + timedelta(days=20)}]

    def watched():
        with app.state.session_factory() as db:
            return [w.note for w in db.execute(select(WatchItem).where(WatchItem.source == "release", WatchItem.dismissed.is_(False))).scalars()]

    assert auto.add_preordered(topps) >= 1 and watched()
    loss = release(title, days=20, rrp=495, est_resale_low_gbp=200, est_resale_high_gbp=260)
    asyncio.run(app.state.release_radar.import_items({"releases": [loss], "sources": []}))
    assert not watched()
    with app.state.session_factory() as db:  # the radar stops listing it: what it said still counts until the box is out
        db.execute(select(Raffle)).scalar_one().status = "closed"
        db.commit()
    assert auto.add_preordered(topps) == 0 and not watched()


def test_a_kept_entry_that_is_then_removed_stays_away(app, client):
    app.state.settings.auto_watch_enabled = True
    login(client)
    topps = [{"title": "2026 Topps Star Wars Masterwork - Hobby Box", "price": 450.0, "out": date.today() + timedelta(days=20)}]
    app.state.auto_watch.add_preordered(topps)
    with app.state.session_factory() as db:
        item = db.execute(select(WatchItem.id)).scalars().first()
    client.post(f"/watchlist/{item}/keep")
    client.post(f"/watchlist/{item}/delete")
    assert app.state.auto_watch.add_preordered(topps) == 0
    with app.state.session_factory() as db:
        row = db.get(WatchItem, item)
        assert row.dismissed and row.expires_at.date() > date.today() + timedelta(days=40)
    assert "Masterwork" not in client.get("/watchlist").text


def test_the_user_can_ask_for_a_box_that_has_been_out_for_months(app):
    """2026 Topps Star Wars Chrome Galaxy: on the radar's list at the user's word, and told apart from its neighbours."""
    app.state.settings.auto_watch_enabled = True
    asyncio.run(app.state.release_radar.import_items({"releases": [release("2026 Topps Star Wars Chrome Galaxy - Hobby Box", days=1, rrp=235,
                                                                           est_resale_low_gbp=280, est_resale_high_gbp=340)], "sources": []}))
    watch = app.state.watchlist

    def hits(title, price):
        return watch.check(f"{title}\nPrice: £{price}\nhttps://www.cards.example/products/{title.lower().replace(' ', '-')}",
                           [f"https://www.cards.example/products/{title.lower().replace(' ', '-')}"], "restocks")

    assert not hits("2026 Topps Chrome Star Wars Hobby Box", 200) and not hits("2026 Topps Star Wars Chrome Galaxy Value Box", 30)
    assert not hits("2026 Topps Star Wars Chrome Galaxy Hobby Box", 299.99)
    assert hits("2026 Topps Star Wars Chrome Galaxy Hobby Box", 235)


def test_a_pre_order_draw_says_when_the_box_is_sent(app, launch):
    payload = launch_post()
    out = date.today() + timedelta(days=25)
    closes = datetime.now(timezone.utc) + timedelta(minutes=50)
    payload = to_payload({"slug": "a-b-c", "title": HOBBY, "price": 315.0, "start": closes - timedelta(hours=1), "end": closes, "out": out, "limit": 4, "image": ""})
    alerts, _, _ = launch([sale(400, n=1), sale(410, n=2), sale(415, n=3)], payload)
    deal, = alerts
    assert "Launch draw" in deal.price_signal and deal.price_signal.endswith(f"sent out for its release on {out:%-d %b %Y}")
    unknown = to_payload({"slug": "a-b-c-pre-order", "title": HOBBY, "price": 315.0, "start": closes, "end": closes, "out": None, "preorder": True,
                          "limit": 4, "image": ""})
    assert "a date the page does not give" in preorder_note(flatten_payload(unknown)[0]) and not preorder_note(flatten_payload(launch_post())[0])
    with app.state.session_factory() as db:
        raffle = db.execute(select(Raffle)).scalar_one()
        assert raffle.release_date == f"{out:%-d %b %Y}" and abs((raffle.closes_at.replace(tzinfo=timezone.utc) - closes).total_seconds()) < 61


def test_the_page_says_when_it_comes_out(app, client):
    app.state.settings.auto_watch_enabled = True
    asyncio.run(app.state.release_radar.import_items({"releases": [release(F1)], "sources": [{"title": "s", "url": "https://example.com"}]}))
    login(client)
    page = client.get("/watchlist").text
    assert "Auto · new release" in page and "at its UK retail price" in page


# ------------------------------------------------------------------------------------------- the card shops
def test_a_page_with_a_box_and_a_case_means_the_box():
    def product(title, *variants):
        return {"id": 1, "handle": "h", "title": title, "variants": [{"title": t, "price": p, "available": a} for t, p, a in variants]}

    page = {"products": [product("Topps Chrome Marvel Studios 2026 - Hobby", ("Box", "549.99", False), ("Case (8 Boxes)", "4399.92", True))]}
    read, = parse_shopify_products(page, "https://s.example")
    assert not read["available"] and read["price"] == 549.99 and not read["mixed"]
    case, = parse_shopify_products({"products": [product("Topps Vault Marvel 2026 - Sealed Hobby CASE (5 Boxes)", ("Case", "900.00", True))]}, "https://s.example")
    assert case["available"] and case["price"] == 900


def test_a_shops_hobby_boxes_compete_with_sealed_pokemon():
    def listing(title, price=315.0):
        return {"title": title, "price": price, "url": "https://s.example/p", "type": "", "published": ""}

    for title in (HOBBY, DELIGHT, "2026 Topps Chrome Football - Jumbo Box"):
        assert why_skip(listing(title), TCG) == ""
        assert score(listing(title), TCG, "restock") == score(listing("Pokemon Prismatic Evolutions Elite Trainer Box"), TCG, "restock")
    assert why_skip(listing("2026 Topps Chrome Marvel Iron Man Refractor PSA 10"), TCG)
    assert score(listing(VALUE), TCG, "restock") < score(listing(HOBBY), TCG, "restock")


def test_a_shop_whose_robots_txt_rules_out_collections_is_only_asked_for_its_newest_products():
    """Gathering Games: "Disallow: /collections/*/*". Its collection lists were read for a morning before that was noticed.
    The others refused every collection from the first request on: one small read of the newest products, or nothing."""
    newest_only = {s.name for s in SHOPS if s.lists == (("", 1),)}
    assert newest_only >= {"Gathering Games", "Pcommando Cards", "Mania Cards", "Sports Trading Cards UK", "Ultimate TCG", "Sports Cards Direct"}
