"""Prices as different channels write them, and the per-channel record of the ones we could not read."""
import pytest

from app.services.fast_price import read_plain_post
from app.services.monitor_embed import read_monitor_post
from app.services.worker import ChannelActivity

UK = "https://www.argos.co.uk/product/1"


@pytest.mark.parametrize("line,price,was", [
    ("**Price:** £12.50", 12.5, None),
    ("💷 Price (inc VAT): £12", 12, None),
    ("Description: Price: 12.99 GBP", 12.99, None),
    ("Price\n£12.99", 12.99, None),
    ("Price: ~~£20.00~~ £12.00", 12, 20),
    ("Price: £20.00 → £12.00", 12, 20),
    ("Retail Price: £1,049.99", 1049.99, None),
    ("Price: 44.99", 44.99, None),
    ("Price: £12.99\nWas: £20", 12.99, 20),
    ("Price: 44.99 EUR", None, None),
    ("Price: 44.99€", None, None),
    ("Price: $44.99", None, None),
    ("Old Price: £20", None, 20),
    ("Price drop: £5", None, None),
    ("Price: £12.99 to £19.99", 19.99, 12.99),  # a range: the dearer one, never the cheaper
])
def test_price_styles(line, price, was):
    post = read_monitor_post(f"[Embed 1]\nTitle: Some Lego Thing\nURL: {UK}\n{line}")
    assert (post.price, post.was_price) == (price, was)


def test_a_bare_number_needs_a_uk_shop():
    assert read_monitor_post("Title: A thing\nURL: https://www.shop.com/products/a\nPrice: 44.99").price is None


@pytest.mark.parametrize("text,price", [
    ("Lego Millennium Falcon Set 34.99 GBP", 34.99), ("Lego Millennium Falcon Set £35 plus £3.99 delivery", 35),
    ("Lego Millennium Falcon Set save £50", None), ("Lego Millennium Falcon Set £10 off", None),
    ("Lego Millennium Falcon Set £35 or £40", None),
])
def test_typed_posts(text, price):
    post = read_plain_post(f"{text} {UK}", [UK])
    assert (post.price if post else None) == price


def test_unread_prices_are_kept_per_channel():
    log = ChannelActivity()
    log.note_price("1", "a", f"[Embed 1]\nTitle: Thing\nURL: {UK}\nPrice: £5", [UK])
    for _ in range(2):
        log.note_price("1", "a", "[Embed 1]\nTitle: Thing\nKostet 5.99 https://x.example/1.99", [])
    log.note_price("1", "a", "[Embed 1]\nTitle: Thing", [])
    assert dict(log.counts["1"]) == {"price_read": 1, "price_missed": 2, "price_not_in_post": 1}
    assert log.missed_prices["1"] == [["Kostet 5.99 …"]]


@pytest.fixture
def no_ai(app, monkeypatch):
    from types import SimpleNamespace

    from app.services import ebay_uk

    app.state.settings.deal_ai_enabled = False
    app.state.settings.fast_price_enabled = True
    app.state.settings.backlog_min_priority = 3
    app.state.claude_backlog.settings = app.state.settings
    app.state.worker_pool.settings = app.state.worker_pool.fast_price.settings = app.state.settings
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(has_spare=lambda: True, left_today=lambda: 300, on_pace=lambda: 50, spare=lambda **k: 50, paid_plan=True))
    return app.state.worker_pool


def _lead(price=20):
    from app.schemas import NormalizedLead

    text = f"[Embed 1]\nTitle: Bose Ultra Open Wireless Earbuds Moonstone Blue\nURL: {UK}\nPrice: £{price}"
    return NormalizedLead(guild_name="G", channel_name="c", channel_id="1", timestamp="", unified_text=text, urls=[UK],
                          dedup_hash=f"h{price}", item_fingerprint="f")


def _sales(monkeypatch, answers):
    """Each search answers with the next (prices, reached eBay) pair; returns the searches made."""
    from app.schemas import SoldCompItem
    from app.services import fast_price

    asked = []

    async def fetch(query, **_):
        prices, ok = answers[min(len(asked), len(answers) - 1)]
        asked.append(query)
        return [SoldCompItem(price_gbp=p, title="Bose Ultra Open Earbuds Moonstone Blue New",
                             url=f"https://www.ebay.co.uk/itm/12345678901{i}") for i, p in enumerate(prices)], ok

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    return asked


def _waiting(app):
    from app.models import BacklogLead

    with app.state.session_factory() as db:
        return [(r.dedup_hash, r.status) for r in db.query(BacklogLead)]


def test_few_sales_get_a_second_shorter_search(app, no_ai, monkeypatch):
    import asyncio

    asked = _sales(monkeypatch, [([], True), ([60, 62, 64], True)])
    deal = asyncio.run(no_ai.process_lead(_lead()))
    assert deal is not None and deal.buy_price_gbp == 20
    assert asked == ["bose ultra open earbuds moonstone blue", "bose ultra open earbuds"]


def test_no_profit_at_the_best_sale_never_waits_for_the_hourly_check(app, no_ai, monkeypatch):
    import asyncio

    from app.models import SearchMiss

    _sales(monkeypatch, [([21], True)])
    assert asyncio.run(no_ai.process_lead(_lead())) is None and _waiting(app) == []
    with app.state.session_factory() as db:
        db.query(SearchMiss).delete()  # a week later
        db.commit()
    _sales(monkeypatch, [([90], True)])  # one good sale is not proof: this one is still worth a look
    assert asyncio.run(no_ai.process_lead(_lead(21))) is None and _waiting(app) == [("h21", "pending")]


def test_a_failed_lookup_is_retried_soon_then_left(app, no_ai, monkeypatch):
    import asyncio

    from app.services import worker

    monkeypatch.setattr(worker, "RETRY_SECONDS", 0)
    again = []
    monkeypatch.setattr(no_ai, "enqueue_nowait", again.append)
    _sales(monkeypatch, [([], False)])

    async def run():
        await no_ai.process_lead(_lead())
        await asyncio.sleep(0.01)
        assert len(again) == 1 and again[0].retried and _waiting(app) == []
        await no_ai.process_lead(again[0])
        await asyncio.sleep(0.01)

    asyncio.run(run())
    assert len(again) == 1 and _waiting(app) == [("h20", "pending")]


def test_a_start_clears_old_posts_but_spends_nothing_on_them(app, no_ai, monkeypatch):
    """Each update of 23 Dec priced the waiting posts again, with the searches the day's new posts needed."""
    from app.models import BacklogLead, Deal

    with app.state.session_factory() as db:
        lead = _lead(20)
        db.add(BacklogLead(dedup_hash=lead.dedup_hash, guild_name="G", channel_name="ps", raw_text=lead.unified_text, buy_url=UK, buy_price_gbp=20))
        for name, title in (("unclear", "Sony"), ("boots", "Puma Ultra 5 Carbon FG"), ("cheap", "Cat Tree")):
            db.add(BacklogLead(dedup_hash=name, guild_name="G", channel_name="ps", raw_text=f"[Embed 1]\nTitle: {title}", buy_url=UK, buy_price_gbp=30))
        db.commit()
    asked = _sales(monkeypatch, [([60, 62, 64], True)])
    no_ai.tidy_waiting()
    assert sorted(_waiting(app)) == [("boots", "skipped"), ("cheap", "skipped"), ("h20", "pending"), ("unclear", "pending")]
    assert not asked and not hasattr(no_ai, "recheck_waiting")
    with app.state.session_factory() as db:
        assert db.query(Deal).count() == 0


@pytest.mark.parametrize("title,path,shoe", [
    ("Puma Ultra 5 Carbon FG", "/products/x", True), ("adidas Originals Womens Gazelle Indoor", "/products/x", True),
    ("New Balance 1906R", "/products/x", True), ("Lotto Solista", "/products/lotto-solista-adult-boots-1", True),
    ("Nike France 2025 Womens Windrunner Jacket", "/products/x", False), ("LEGO Adidas Superstar 10282", "/x", False),
    ("Elite Trainer Box Prismatic Evolutions", "/pokemon-elite-trainer-box", False),
    ("PS5 DualSense Controller", "/ps5-controller", False), ("Hot Wheels Delivery Vans 5 Pack", "/toys", False),
])
def test_shoes_that_do_not_say_so(title, path, shoe):
    from app.services.normalizer import is_footwear_post

    assert is_footwear_post(f"[Embed 1]\nTitle: {title}", ["https://www.boots.com" + path]) is shoe


def test_clothes_from_a_weak_channel_cost_no_search(app, client, no_ai, monkeypatch):
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: False)
    monkeypatch.setattr(app.state.channel_picker, "free_watch_only", lambda *a: True)
    reply = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json={
        "guild_name": "G", "channel_name": "50-70-discount", "channel_id": "9", "timestamp": "2026-12-22T00:00:00Z",
        "content": "Sandro Paris Knitted Mini Dress £50 https://www.harrods.com/en-gb/p/1"})
    assert reply.json()["reason"] == "clothes_in_weak_channel"


def test_one_bad_entry_does_not_cost_the_batch():
    from app.services.release_radar import feed_payload

    body = """x\n```json\n{
 "valuations": [
  {
   "id": 1,
   "comps": [
    {"price_gbp": 5}
   ]
  },
  {
   "id": 2,
   "buy_url": "` https://x.example/", `
   "comps": [
    {"price_gbp": 6}
   ]
  },
  {
   "id": 3,
   "verdict": "skip"
  }
 ]
}\n```"""
    assert [v["id"] for v in feed_payload(body)["valuations"]] == [1, 3]


def test_a_result_for_a_post_pushed_out_of_the_queue_still_counts(app):
    import asyncio

    from app.models import BacklogLead

    with app.state.session_factory() as db:
        for i, (status, note) in enumerate((("expired", "backlog full"), ("skipped", "not worth the hourly check"), ("skipped", "no")), 1):
            db.add(BacklogLead(id=i, dedup_hash=str(i), raw_text="PS5", buy_url=UK, buy_price_gbp=300, status=status, note=note))
        db.commit()
    result = asyncio.run(app.state.claude_backlog.import_valuations(
        {"valuations": [{"id": i, "verdict": "skip", "notes": "n"} for i in (1, 2, 3)]}))
    assert result == {"deals": 0, "skipped": 2, "ignored": 1}


@pytest.mark.parametrize("title,was,proven,spare,outcome", [
    ("Nike France 2025 Dri-FIT Match Home Shirt", 120, False, True, "clothes_in_weak_channel"),
    ("Nike France 2025 Dri-FIT Match Home Shirt", 120, True, True, "queued"),
    ("Wahl Self Clip 360 Hair Clipper", 100, False, True, "queued"),
    ("Wahl Self Clip 360 Hair Clipper", 100, False, False, "searches_kept_for_better_posts"),
    ("Wahl Self Clip 360 Hair Clipper", 120, False, False, "queued"),  # 73% off a known make: eBay is asked before it is told (test_price_cut_check.py)
    ("LEGO Botanicals Wreath 10340", 120, False, False, "queued"),
])
def test_unproven_channels_cannot_use_up_the_searches(app, client, no_ai, monkeypatch, title, was, proven, spare, outcome):
    from types import SimpleNamespace

    picker = app.state.channel_picker
    monkeypatch.setattr(picker, "should_watch", lambda *a: True)
    monkeypatch.setattr(picker, "is_proven", lambda *a: proven)
    monkeypatch.setattr(app.state, "comps_api", SimpleNamespace(paid_plan=True, has_spare=lambda: spare, on_pace=lambda: 5 if spare else 0))
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: False)
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: True)
    reply = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json={
        "guild_name": "G", "channel_name": "70-90-discount", "channel_id": "9", "timestamp": "2026-12-22T00:00:00Z",
        "embeds": [{"title": title, "url": UK, "fields": [{"name": "Current Price", "value": "£32.00"},
                                                          {"name": "Was", "value": f"~~£{was}.00~~"}]}]}).json()
    assert outcome in (reply["status"], reply.get("reason"))


def test_home_page_shows_the_latest_deal_first_whatever_its_category(app, client):
    from datetime import datetime, timedelta, timezone

    from app.models import Deal

    now = datetime.now(timezone.utc)
    with app.state.session_factory() as db:
        for title, category, hours in (("Older Pokemon Box", "trading_cards", 90), ("Newest Lego Set", "lego_toys", 1), ("Middle Jacket", "clothes", 9)):
            db.add(Deal(title=title, category=category, qualified=True, buy_price_gbp=20, avg_sold_price_gbp=60, net_profit_gbp=30,
                        net_roi_pct=150, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4, ingested_at=now - timedelta(hours=hours)))
        db.commit()
    page = client.get("/").text
    assert page.index("Newest Lego Set") < page.index("Middle Jacket") < page.index("Older Pokemon Box")


QUICK_LINKS = "Sizes: One Size\nLinks: [StockX](https://stockx.com/search?s=x)\nFooter: Sneaker Monitors"


@pytest.mark.parametrize("title,channel,why", [
    ("PRIZM MARVEL VILLAINS -TRADING CARDS - (HOBBY BOX)", "panini-uk-scraper", ""),
    ("PRIZM MARVEL VILLAINS -TRADING CARDS - (HOBBY BOX)", "shopify-restocks-online", ""),
    ("Fusion World FB14", "⚡┇dragonball-aio-scraper", ""),
    ("Nike Dunk Low Panda", "shopify-restocks-online", "stockx.com link with 'Nike'"),
    ("Pokemon x Nike Dunks trainers", "shopify-restocks-online", ""),  # made with a partner: worth a look since 28 Dec
    ("Nike Dunks trainers cards", "shopify-restocks-online", "stockx.com link with 'Nike'"),
])
def test_card_products_are_never_taken_for_shoes(title, channel, why):
    from app.services.normalizer import why_excluded

    text = f"[Embed 1]\nTitle: {title}\nURL: {UK}\nPrice: £200\n{QUICK_LINKS}"
    assert why_excluded(text, [UK, "https://stockx.com/search?s=x"], channel) == why


def test_the_trigger_is_shown_for_a_left_out_post(app, client):
    client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json={
        "guild_name": "G", "channel_name": "argos-deals", "channel_id": "77", "timestamp": "2026-12-22T00:00:00Z",
        "embeds": [{"title": "Nike Dunk Low Panda", "url": UK, "fields": [{"name": "Links", "value": "https://stockx.com/x"}]}]})
    assert "stockx.com" in app.state.worker_pool.channels.last_left_out["77"]["why"]
