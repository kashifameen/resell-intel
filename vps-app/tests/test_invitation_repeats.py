"""The user, 25 Dec: "why is it repeatedly showing me the pokemon amazon link". A monitor posted the same Amazon invitation again and
again: after a day each one was a "winner back in stock", with no word that it is by invitation."""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Deal, Raffle, SeenLead
from app.routers.ingest import handle_payload
from app.schemas import NormalizedLead
from app.services import fast_price, worker
from app.services.market_check import MarketCheck
from app.services.raffles import is_raffle_post
from app.services.stock_words import says_none_left, says_on_sale
from test_hobby_boxes import launch, sale  # noqa: F401
from test_invites import BOX, post

PAGE = "https://www.amazon.co.uk/-/en/gp/product/B0F2BDXW4J/?tag=zephyrmonitorsuk-20"
SALES = [sale(p, f"{BOX} Sealed UK", n) for n, p in enumerate((165, 170, 172, 168), 1)]


def invite(price="£79.99", url=PAGE, status="Invite Only", title=BOX):
    return post(title, url, channel="pokemon-aio-scraper", Price=price, Type="Restock", ASIN="B0F2BDXW4J", Seller="Sold by Amazon", Status=status)


@pytest.fixture()
def later(app):
    def pass_days(days):
        back = timedelta(days=days)
        with app.state.session_factory() as db:
            for row in db.execute(select(SeenLead)).scalars():
                db.delete(row)  # the 24 hours are over
            for row in [*db.execute(select(Raffle)).scalars(), *db.execute(select(Deal)).scalars()]:
                for name in ("created_at", "ingested_at", "notified_at"):
                    if getattr(row, name, None):
                        setattr(row, name, getattr(row, name) - back)
            db.commit()
    return pass_days


def test_the_same_invitation_is_told_once_a_week(app, launch, later):  # noqa: F811
    alerts, _, _ = launch(SALES, invite())
    assert len(alerts) == 1
    for url in (PAGE, "https://www.amazon.co.uk/dp/B0F2BDXW4J", "https://www.amazon.co.uk/gp/product/b0f2bdxw4j?psc=1"):
        later(2)
        assert len(launch(SALES, invite(url=url))[0]) == 1 and launch.answer["reason"] == "invitation_told"
    with app.state.session_factory() as db:
        assert len(db.execute(select(Raffle)).scalars().all()) == 1  # and one card
    later(2)  # eight days
    assert len(launch(SALES, invite())[0]) == 2


def test_a_lower_price_or_plain_stock_is_news(app, launch, later):  # noqa: F811
    launch(SALES, invite())
    later(1.1)
    assert len(launch(SALES, invite("£69.99"))[0]) == 2
    later(1.1)
    alerts = launch(SALES, invite("£69.99", status="In Stock"))[0]  # anyone can buy it now
    assert len(alerts) == 3 and alerts[-1].stock_urgency == "Restock" and "invitation" not in alerts[-1].price_signal


def test_an_invitation_never_says_back_in_stock(launch, later):  # noqa: F811
    launch(SALES, invite(status="In Stock"))
    later(1.1)
    alert = launch(SALES, invite())[0][-1]  # priced from memory
    assert alert.model_used.startswith("Saved price") and "By invitation" in alert.price_signal and alert.stock_urgency != "Restock"


def test_another_product_or_one_nobody_was_told_of_still_comes(app, launch, later):  # noqa: F811
    launch(SALES, invite())
    with app.state.session_factory() as db:
        db.execute(select(Raffle)).scalar_one().notified_at = None
        db.commit()
    later(1.1)
    assert len(launch(SALES, invite())[0]) == 2
    launch(SALES, invite(url="https://www.amazon.co.uk/dp/B0DXYZ1234", title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    assert launch.answer["reason"] == "raffle"


AWIN = "https://www.awin1.com/cread.php?awinmid=1&ued="


def test_an_affiliate_link_is_the_page_it_leads_to(launch, later):  # noqa: F811
    launch(SALES, invite(url=AWIN + "https%3A%2F%2Fwww.argos.co.uk%2Fproduct%2F1234567"))
    later(1.1)
    for url in (AWIN + "https%3A%2F%2Fwww.argos.co.uk%2Fproduct%2F1234567", "https://www.argos.co.uk/product/1234567"):
        assert len(launch(SALES, invite(url=url))[0]) == 1 and launch.answer["reason"] == "invitation_told"
    other = AWIN + "https%3A%2F%2Fwww.smythstoys.com%2Fuk%2Fen-gb%2Fp%2F7654321"  # the same affiliate, another shop and product
    launch(SALES, invite(url=other, title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    assert launch.answer["reason"] == "raffle"


def test_an_address_that_names_the_product_behind_the_question_mark(launch, later):  # noqa: F811
    launch(SALES, invite(url="https://www.very.co.uk/product.page?id=111"))
    later(1.1)
    launch(SALES, invite(url="https://www.very.co.uk/product.page?id=222", title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    assert launch.answer["reason"] == "raffle"
    launch(SALES, invite(url="https://www.very.co.uk/product.page?id=111"))
    assert launch.answer["reason"] == "invitation_told"


@pytest.fixture()
def no_estimate(launch, monkeypatch):  # noqa: F811
    async def broken(**k):
        raise TimeoutError

    def estimates_fail(engine):
        monkeypatch.setattr(engine, "_generate_grounded", broken)
    return estimates_fail


def test_a_known_profit_is_news_after_an_unknown_one(app, launch, later, no_estimate):  # noqa: F811
    """eBay had no sales and the estimate failed: "profit unknown, asking is free". The next day's sales say £60, and that must be told."""
    no_estimate(app.state.worker_pool.raffle_scanner.engine)
    deals, raffles, _ = launch([], invite())
    assert not deals and len(raffles) == 1 and "profit unknown" in raffles[0]
    later(1.1)
    launch([], invite())
    assert not deals and len(raffles) == 1  # still unknown: no news
    later(1.1)
    launch(SALES, invite())
    assert len(deals) == 1 and len(raffles) == 1 and "By invitation" in deals[0].price_signal
    later(1.1)
    launch(SALES, invite())
    assert len(deals) == 1 and launch.answer["reason"] == "invitation_told"


def test_two_monitors_in_the_same_minute_are_one_message(app, launch, no_estimate, monkeypatch):  # noqa: F811
    from app.routers.ingest import handle_payload

    pool = app.state.worker_pool
    no_estimate(pool.raffle_scanner.engine)
    _, raffles, _ = launch([], invite(url="https://www.argos.co.uk/product/9999999", title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    waiting = []
    monkeypatch.setattr(pool, "enqueue_nowait", lambda lead: waiting.append(lead) or True)
    for url, channel in (("https://www.amazon.co.uk/dp/B0F2BDXW4J?tag=one", "pokemon-aio-scraper"), ("https://www.amazon.co.uk/gp/product/B0F2BDXW4J?tag=two", "uk-restocks")):
        asyncio.run(handle_payload(app, post(BOX, url, channel=channel, Price="£79.99", Status="Invite Only", Monitor=channel)))
    for lead in waiting:
        asyncio.run(pool._raffle(lead))
    assert len(waiting) == 2 and len(raffles) == 2  # the box at Argos, and this one once


def test_a_lower_price_typed_by_hand_is_news(launch, later):  # noqa: F811
    typed = "{} - {}\nRequest an invitation\nhttps://www.amazon.co.uk/dp/B0F2BDXW4J"
    for price, told in (("£79.99", 1), ("£79.99", 1), ("£49.99", 2)):
        payload = invite()
        payload.content, payload.embeds = typed.format(BOX, price), []
        assert len(launch(SALES, payload)[0]) == told, price
        later(1.1)


def test_told_by_the_second_ebay_lookup_counts_too(app, launch, later, monkeypatch):  # noqa: F811
    """The first lookup broke and the estimate saw no profit in it: the deal alert came half a minute later, and again the next day."""
    pool = app.state.worker_pool
    pool.raffle_scanner.engine.range = (60.0, 70.0)
    queued, answers = [], [([], False), (SALES, True)]

    async def lookup(query, **kw):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def go():
        from app.routers.ingest import handle_payload

        await handle_payload(app, invite())
        await pool._raffle(queued.pop())
        await asyncio.sleep(0.05)
        pool.queue, pool._running = asyncio.Queue(), True
        pool.queue.put_nowait(queued.pop())
        loop = asyncio.create_task(pool._worker_loop(1))
        await pool.queue.join()
        pool._running = False
        loop.cancel()

    launch([], invite(url="https://www.argos.co.uk/product/9999999", title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", lookup)
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    asyncio.run(go())
    with app.state.session_factory() as db:
        row = db.execute(select(Raffle).where(Raffle.entry_url.contains("B0F2BDXW4J"))).scalar_one()
        assert row.notified_at is not None
    later(1.1)
    assert len(launch(SALES, invite())[0]) == 1 and launch.answer["reason"] == "invitation_told"


@pytest.mark.parametrize("page", ["https://www.warhammer.com/en-GB/shop/horus-heresy-saturnine-battleforce", "https://store.nintendo.co.uk/en/nintendo-switch-console"])
def test_what_an_advert_adds_to_a_link_is_no_other_page(launch, later, page):  # noqa: F811
    for day, extra in enumerate(("?utm_source=x&utm_campaign=day0", "?utm_source=x&utm_campaign=day1", "?srsltid=Abc123", "?ref=home")):
        assert len(launch(SALES, invite(url=page + extra))[0]) == 1, extra
        later(1.1)


def test_a_perfume_called_by_invitation_is_an_ordinary_offer(launch, later):  # noqa: F811
    name = "Michael Buble By Invitation Eau de Parfum 100ml"
    launch([sale(p, f"{name} New Sealed", n) for n, p in enumerate((75, 78, 80, 82), 1)], invite("£24.99", url="https://www.boots.com/x-10312345", title=name, status="In Stock"))
    assert launch.answer.get("reason") not in ("raffle", "invitation_told")


def test_an_unknown_profit_costs_one_search_a_day_and_no_guess(app, launch, later, no_estimate):  # noqa: F811
    engine = app.state.worker_pool.raffle_scanner.engine
    no_estimate(engine)
    launch([], invite())
    asked = []

    async def ask(**k):
        asked.append(1)
        raise TimeoutError
    engine._generate_grounded = ask
    for _ in range(3):
        later(1.1)
        before = len(launch.queries)
        for url in (PAGE, "https://www.amazon.co.uk/dp/B0F2BDXW4J", "https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J/ref=x"):
            launch([], invite(url=url))
        assert len(launch.queries) - before <= 1 and not asked
    with app.state.session_factory() as db:
        assert len(db.execute(select(Raffle)).scalars().all()) == 1  # and one card


def test_the_deal_alert_marks_only_the_card_of_its_own_post(app, launch):  # noqa: F811
    """Two launch draws on one page: the alert of the second said nothing of the first, which still waits for its estimate."""
    deal = launch(SALES, invite())[0][-1]
    scanner = app.state.worker_pool.raffle_scanner
    with app.state.session_factory() as db:
        first = db.execute(select(Raffle)).scalar_one()
        first.notified_at = first.closing_alert_at = first.est_profit_gbp = None
        first.valuation_state, first.recommendation, url, text = "pending", "", first.entry_url, first.raw_text
        db.add(Raffle(dedup_hash="b", title="Another box", entry_url=url, raw_text="another post", status="open", source="", valuation_state="retry"))
        db.commit()
    for post_text in ("another post", "a repeat that has no card of its own"):
        asyncio.run(scanner.priced_later(NormalizedLead(guild_name="g", channel_name="c", channel_id="1", timestamp="", unified_text=post_text, dedup_hash=post_text, item_fingerprint=""), deal))
    with app.state.session_factory() as db:
        rows = {r.raw_text: r for r in db.execute(select(Raffle)).scalars()}
        assert rows[text].notified_at is None and rows[text].valuation_state == "pending" and len(rows) == 3
        for told in (rows["another post"], rows["a repeat that has no card of its own"]):
            assert told.notified_at and told.closing_alert_at and told.valuation_state == "valued" and told.recommendation == "enter" and told.est_profit_gbp > 0


def test_two_products_of_one_general_page_are_two_invitations(launch, later):  # noqa: F811
    page, other = "https://www.smythstoys.com/uk/en-gb/brand/pokemon", "Pokemon TCG: Ascended Heroes Elite Trainer Box"
    launch(SALES, invite(url=page))
    later(1.1)
    assert len(launch([sale(p, f"{other} Sealed UK", n) for n, p in enumerate((165, 170, 172, 168), 1)], invite(url=page, title=other))[0]) == 2
    later(1.1)
    launch(SALES, invite(url=page))
    assert launch.answer["reason"] == "invitation_told"


def test_open_to_everybody_later_the_same_day_is_news(launch):  # noqa: F811
    launch(SALES, invite())
    alerts = launch(SALES, invite(status="In Stock"))[0]
    assert len(alerts) == 2 and "invitation" not in alerts[-1].price_signal
    launch(SALES, invite(status="In Stock"))
    assert launch.answer["reason"] == "duplicate_24h"
    alerts = launch(SALES, invite("£84.99", status="In Stock", url="https://www.smythstoys.com/uk/en-gb/p/246813"))[0]
    assert len(alerts) == 2  # the second shop goes on the card, as ever


def test_stock_at_another_shop_is_news_when_only_an_invitation_was_told(launch):  # noqa: F811
    launch(SALES, invite())
    alerts = launch(SALES, invite("£84.99", status="In Stock", url="https://www.smythstoys.com/uk/en-gb/p/246813"))[0]
    assert len(alerts) == 2 and "smyths" in alerts[-1].buy_url and alerts[-1].stock_urgency != "Restock"


@pytest.mark.parametrize("line", ["Order until 11:58pm for next day delivery", "Offer ends tonight"])
def test_a_time_in_the_post_does_not_bring_it_back_every_day(launch, later, line):  # noqa: F811
    for day in range(4):
        assert len(launch(SALES, post(BOX, PAGE, channel="pokemon-aio-scraper", about=f"{line}, day {day}", Price="£79.99", Type="Restock", Status="Invite Only"))[0]) == 1
        later(1.1)


def test_the_price_was_all_that_was_missing(app, launch, later):  # noqa: F811
    """Told without a price, though what it resells for was known: the first post with a price says the profit, for no search or estimate more."""
    engine, asked = app.state.worker_pool.raffle_scanner.engine, []

    async def ground(**k):
        asked.append(1)
        return '{"est_resale_low_gbp": 150, "est_resale_high_gbp": 190, "hype": "high", "reasons": ["Demand: high"]}', []

    engine._generate_grounded = ground
    told = launch([], post(BOX, PAGE, channel="pokemon-aio-scraper", Type="Restock", Status="Invite Only"))[1]
    assert len(told) == 1 and "unknown" in told[0]
    before = len(asked)
    later(1.1)
    told = launch([], invite())[1]
    assert len(told) == 2 and "Enter" in told[1] and "unknown" not in told[1] and len(asked) == before
    with app.state.session_factory() as db:
        card = db.execute(select(Raffle)).scalar_one()
        assert card.retail_price_gbp == 79.99 and card.notified_at and "Demand: high" in card.verdict_note and "unknown" not in card.verdict_note
    later(1.1)
    assert len(launch([], invite())[1]) == 2 and launch.answer["reason"] == "invitation_told"


@pytest.mark.parametrize("url", [PAGE, "https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J"])
def test_another_monitor_that_does_not_say_by_invitation(launch, url):  # noqa: F811
    launch(SALES, invite())
    assert len(launch(SALES, post(BOX, url, channel="amazon-uk-restocks", Price="£79.99", Type="Restock"))[0]) == 1


@pytest.mark.parametrize("text", ["Status: In Stock", "in-stock", "Now available to everyone", "In Stock: Yes", "In stock from £79.99", "In stock in 2 stores", "Add to basket now",
                                  "No longer invite only - in stock for everyone now", "Sold out online, in stock at your local store"])
def test_says_on_sale(text):
    assert says_on_sale(text) and not says_none_left(text)


@pytest.mark.parametrize("text", ["Not in stock", "Type: Restock", "Back in stock soon", "Not currently in stock", "In Stock: No", "In stock: 0", "In Stock: ❌", "Notify me when back in stock",
                                  "Expected in stock 28 February", "In stock from 14 January", "Footer: UK In Stock Monitor", "https://x.co.uk/in-stock/box", "It isn’t in stock"])
def test_does_not_say_on_sale(text):
    assert not says_on_sale(text)


def test_hostile_text_is_read_quickly():
    started = time.perf_counter()
    for text in ("not " * 20_000, "in stock " * 8_000, "not" + " " * 60_000, "a" * 60_000, "in stock " + "x" * 60_000, "\n" * 60_000, "not in " * 9_000):
        says_on_sale(text), says_none_left(text)
    assert time.perf_counter() - started < 1.5


SMYTHS, ARGOS = "https://www.smythstoys.com/uk/en-gb/p/246813", "https://www.argos.co.uk/product/1234567"
LOSS = [sale(p, f"{BOX} Sealed UK", n) for n, p in enumerate((80, 81, 83, 82), 1)]


def stock(url, price="£79.99", status="In Stock"):
    return post(BOX, url, channel="uk-restocks", Price=price, Status=status)


@pytest.mark.parametrize("status", ["Back in stock soon", "In Stock: No", "Out of stock"])
def test_what_is_not_there_is_no_news_after_an_invitation(launch, status):  # noqa: F811
    launch(SALES, invite())
    for url in ("https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J", SMYTHS):
        assert len(launch(SALES, stock(url, status=status))[0]) == 1


def test_a_known_loss_is_not_called_unknown(app, launch, no_estimate):  # noqa: F811
    no_estimate(app.state.worker_pool.raffle_scanner.engine)
    launch(LOSS, stock(ARGOS))
    alerts, told, _ = launch(LOSS, invite())
    assert not alerts and not told


def test_an_invitation_after_stock_elsewhere_has_the_real_profit(launch):  # noqa: F811
    launch(SALES, stock(ARGOS))
    before = len(launch.queries)
    alerts, told, engine = launch(SALES, invite())
    assert len(alerts) == 2 and alerts[-1].price_signal.startswith("🎟️ By invitation") and not told and engine.asked == 0 and len(launch.queries) == before
    assert len(launch(SALES, stock(ARGOS + "?x=1"))[0]) == 2  # Argos again: a repeat of its own card, whatever came in between


def test_two_monitors_at_once_wait_for_each_other(app, launch, monkeypatch):  # noqa: F811
    alerts, told, _ = launch([], stock(ARGOS, price="£999.99"))  # only to have the lists
    pool, queued = app.state.worker_pool, []

    async def slow(query, **kw):
        await asyncio.sleep(0.05)
        return SALES, True

    async def both():
        await handle_payload(app, invite())
        await handle_payload(app, post(BOX, "https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J", channel="uk-restocks", about="Request an invitation", Price="£79.99"))
        await asyncio.gather(*(pool._raffle(lead) for lead in queued))

    monkeypatch.setattr(pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", slow)
    asyncio.run(both())
    assert len(queued) == 2 and len(alerts) + len(told) == 1


def test_the_page_opens_after_another_shop_had_it(launch, later):  # noqa: F811
    launch(SALES, invite())
    assert len(launch(SALES, stock(SMYTHS))[0]) == 2
    later(1.02)
    alerts = launch(SALES, invite(status="In Stock"))[0]
    assert len(alerts) == 3 and "amazon" in alerts[-1].buy_url


def test_the_week_begins_with_the_last_message(app, launch, later):  # noqa: F811
    launch(SALES, invite())
    with app.state.session_factory() as db:
        db.execute(select(Raffle)).scalar_one().created_at = datetime.now(timezone.utc) - timedelta(days=6.5)  # its profit came late
        db.commit()
    later(1.1)
    launch(SALES, invite())
    assert launch.answer["reason"] == "invitation_told"


def test_a_price_is_kept_for_an_estimate_that_is_still_to_come(app, launch, later, no_estimate):  # noqa: F811
    scanner = app.state.worker_pool.raffle_scanner
    no_estimate(scanner.engine)
    launch([], post(BOX, PAGE, channel="pokemon-aio-scraper", Type="Restock", Status="Invite Only"))
    later(1.1)
    launch([], invite())
    with app.state.session_factory() as db:
        assert db.execute(select(Raffle)).scalar_one().retail_price_gbp == 79.99


@pytest.mark.parametrize("words, channel", [("ENTER HERE, closes 8pm tonight", "uk-restocks"), ("Random draw, enter via link", "uk-restocks"), ("Draw: enter here", "uk-restocks"), ("Enter now", "topps-launches")])
def test_a_draw_beside_a_price_is_a_draw(words, channel):
    assert is_raffle_post(f"Title: 2026 Topps Chrome Hobby Box\n{words}\nPrice: £315", [ARGOS], channel)
    assert not is_raffle_post("Title: 2026 Topps Chrome Hobby Box\nEnter via the app for early access\nPrice: £315", [ARGOS], "uk-restocks")


def test_a_draw_with_a_proven_profit_is_told_though_a_purchase_would_not_be(launch):  # noqa: F811
    name = "LEGO Marvel Daily Bugle 76178"
    alerts, told, engine = launch([sale(p, f"{name} New Sealed", n) for n, p in enumerate((438, 440, 441, 445), 1)],
                                  post(name, "https://www.johnlewis.com/lego-daily-bugle/p5512345", about="Enter the ballot", channel="raffles", Price="£299.99"))
    assert not alerts and len(told) == 1 and "profit" in told[0] and engine.asked == 0


def test_a_radar_product_by_invitation_is_not_in_stock(app, launch):  # noqa: F811
    with app.state.session_factory() as db:
        db.add(Raffle(dedup_hash="radar-1", source="radar", title=BOX, retailer="Amazon UK", entry_url="https://www.amazon.co.uk/dp/B0F2BDXW4J",
                      retail_price_gbp=79.99, est_resale_low_gbp=160, est_resale_high_gbp=190, hype="high", valuation_state="valued", status="open",
                      recommendation="enter", raw_text="", verdict_note="x"))
        db.commit()
    alert, = launch([], invite())[0]
    assert alert.price_basis_note.startswith("On the release radar") and "By invitation" in alert.price_signal and alert.stock_urgency == "Check Stock"
    assert not MarketCheck._count_missing(alert)  # no paid count of a release that has no sales yet
