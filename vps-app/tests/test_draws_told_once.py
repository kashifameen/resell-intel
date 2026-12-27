"""Raffles, launch draws and invitations through the whole app: one message for one draw, the real eBay price where it is known, and
nothing at all for a product the user muted. Every case here went wrong in a version of this branch, or does on the version before it."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Deal, Raffle, SeenLead, User
from app.routers.ingest import handle_payload
from app.schemas import IngestPayload
from app.services import alert_speed, fast_price, worker
from app.services.fast_price import FastPrice
from app.services.link_checker import LinkCheck
from app.services.mutes import mute
from app.services.price_basis import ASK_ESTIMATE
from app.services.raffles import RaffleScanner, is_raffle_post, raffle_alert_text, users_to_alert
from app.services.stock_words import says_none_left, says_on_sale
from test_hobby_boxes import sale
from test_invites import BOX, post

AMAZON, ARGOS, SMYTHS = "https://www.amazon.co.uk/dp/B0F2BDXW4J", "https://www.argos.co.uk/product/1234567", "https://www.smythstoys.com/uk/en-gb/p/246813"
JOHN_LEWIS = "https://www.johnlewis.com/lego-daily-bugle/p5512345"
AWIN = "https://www.awin1.com/cread.php?awinmid=1&awinaffid=77&ued="
LEGO = "LEGO Marvel Daily Bugle 76178"


def sales(name, *prices):
    return [sale(p, f"{name} New Sealed UK", n) for n, p in enumerate(prices, 1)]


BOX_WINS, BOX_LOSES = sales(BOX, 165, 170, 172, 168), sales(BOX, 80, 81, 83, 82)
LEGO_WINS, LEGO_NEARLY = sales(LEGO, 518, 520, 521, 525), sales(LEGO, 438, 440, 441, 445)  # £143 at 48%; £73, but under the ROI bar of a purchase
GUESS = {"est_resale_low_gbp": 150, "est_resale_high_gbp": 190, "hype": "high", "reasons": ["Demand: high"]}


class Estimator:
    def __init__(self):
        self.asked, self.answer, self.read, self.second_waits_for = 0, None, 0, None

    def can_search(self):
        return True

    async def _call_model(self, **k):
        self.read += 1
        raise TimeoutError

    async def _generate_grounded(self, **k):
        self.asked += 1
        if self.asked == 2 and self.second_waits_for:
            await asyncio.wait_for(self.second_waits_for.wait(), 30)
        if self.answer is None:
            raise TimeoutError
        return json.dumps(self.answer), []


@pytest.fixture()
def feed(app, test_settings, monkeypatch):
    return feeding(app, test_settings, monkeypatch)


def feeding(app, test_settings, monkeypatch):
    """Posts go in, the messages that would reach the phone come out: ("deal", the card) or ("raffle", title, text)."""
    test_settings.default_min_net_profit_gbp = 30.0
    pool, sessions, cfg = app.state.worker_pool, app.state.session_factory, app.state.settings
    cfg.deal_ai_enabled = False
    told, queue, ai, ebay = [], [], Estimator(), {"answer": ([], True)}

    async def deal_message(deal, *a, **k):
        told.append(("deal", deal))
        return {"fcm": True}

    async def raffle_message(raffle, kind="", **k):
        with sessions() as db:
            someone = users_to_alert(db, cfg, raffle)
        if someone:
            told.append(("raffle", *raffle_alert_text(raffle, kind=kind)))
        return bool(someone)

    async def lookup(query, **k):
        return ebay["answer"]

    async def asks(query, **k):
        return 5, [150.0]

    monkeypatch.setattr(worker, "send_deal_notifications", deal_message)
    monkeypatch.setattr("app.services.raffles.fetch_ebay_uk_active_asks", asks)
    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", lookup)
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(pool, "enqueue_nowait", lambda lead: queue.append(lead) or True)
    pool.fast_price = FastPrice(cfg.model_copy(update={"fast_price_enabled": True}))
    pool.raffle_scanner = RaffleScanner(cfg, sessions, ai, notify=raffle_message)

    async def work(once=False, only=""):
        for _ in range(len(queue) if once else 1000):
            lead = next((lead for lead in queue if only in lead.unified_text), None)
            if lead is None:
                break
            queue.remove(lead)
            await (pool._raffle(lead) if lead.kind == "raffle" else pool._draw_again(lead) if lead.kind == "draw" else pool.process_lead(lead))

    def run(*posts, sold=(), found=True, then=None):
        """Posts of one moment. `then`: what eBay answers to the second lookup."""
        async def go():
            for p in posts:
                run.answer = await handle_payload(app, p)
            await work()
            if then is not None:
                ebay["answer"] = then, True
                await asyncio.sleep(0.05)
                await work()
        ebay["answer"], before = (list(sold), found), len(told)
        asyncio.run(go())
        return told[before:]

    def later(hours):
        with sessions() as db:
            for row in db.execute(select(SeenLead)).scalars():
                row.created_at -= timedelta(hours=hours)
                if hours >= 24:
                    db.delete(row)
            for row in [*db.execute(select(Raffle)).scalars(), *db.execute(select(Deal)).scalars()]:
                for name in ("created_at", "ingested_at", "posted_at", "notified_at", "closes_at"):
                    if getattr(row, name, None):
                        setattr(row, name, getattr(row, name) - timedelta(hours=hours))
            db.commit()

    def quarter_of_an_hour():
        before = len(told)
        asyncio.run(pool.raffle_scanner.maintain())
        return told[before:]

    def press_mute():
        with sessions() as db:
            mute(db, db.execute(select(User)).scalars().first().id, db.execute(select(Deal)).scalars().first())
            db.commit()

    run.work, run.ebay, run.pool, run.app, run.told = work, ebay, pool, app, told
    run.later, run.wait, run.mute, run.ai, run.sessions, run.settings = later, quarter_of_an_hour, press_mute, ai, sessions, cfg
    return run


def ballot(url=JOHN_LEWIS, title=LEGO, price="£299.99", about="Enter the ballot", channel="raffles", **fields):
    return post(title, url, about=about, channel=channel, Price=price, **fields)


def invite(url=AMAZON, price="£79.99", title=BOX, channel="pokemon-aio-scraper", **fields):
    return post(title, url, channel=channel, Price=price, Type="Restock", **{"Status": "Invite Only", **fields})


def stock(url=ARGOS, title=BOX, price="£79.99", channel="uk-restocks", **fields):
    return post(title, url, channel=channel, Price=price, **{"Status": "In Stock", **fields})


def kinds(told):
    return [t[0] for t in told]


# ---- what the user switched off stays off


@pytest.mark.parametrize("first, sold, then", [
    (stock(title=LEGO, price="£299.99"), LEGO_WINS, ballot()), (stock(), BOX_WINS, invite()), (stock(title=LEGO, price="£249.99"), LEGO_NEARLY, ballot())])
def test_a_muted_product_is_quiet_as_a_draw_and_as_an_invitation_too(feed, first, sold, then):
    assert kinds(feed(first, sold=sold)) == ["deal"]
    feed.mute()
    feed.later(72)
    assert not feed(then, sold=sold) and not feed.wait()


def test_a_deal_held_back_is_not_told_as_a_raffle_instead(feed, monkeypatch):
    """The shop's page says it is gone, so the deal alert is not sent. The raffle message must not go round that."""
    async def gone(url, client, price, **k):
        return LinkCheck("sold", "page says out of stock")

    monkeypatch.setattr(alert_speed, "classify_buy_link", gone)
    feed.settings.alert_stock_check_enabled = True
    old = ballot()
    old.timestamp = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    assert not feed(old, sold=LEGO_WINS)


# ---- eBay's sales go before a guess


@pytest.mark.parametrize("first, second, words", [
    (stock(title=LEGO, price="£299.99"), ballot(), "£73"), (stock(url=SMYTHS, title=LEGO, price="£299.99"), invite(title=LEGO, price="£299.99"), "£73")])
def test_a_draw_after_stock_that_was_too_dear_to_buy(feed, first, second, words):
    """£73 of real profit, but too little on the money for a purchase. Entering ties up none: told, with the sales, and no AI is asked."""
    assert not feed(first, sold=LEGO_NEARLY)
    (kind, title, text), = feed(second, sold=LEGO_NEARLY)
    assert kind == "raffle" and words in title and "Sells for about £440 on eBay UK." in text and "no sales exist" not in text and feed.ai.asked == 0
    with feed.sessions() as db:
        assert len(db.execute(select(Deal)).scalars().all()) == 1  # no second price in the memory: it would never run out


def test_a_known_loss_is_never_told_later_by_a_guess(feed):
    assert not feed(stock(), sold=BOX_LOSES)
    feed.ai.answer = GUESS
    assert not feed(invite(), sold=BOX_LOSES)
    for _ in range(3):
        assert not feed.wait()
    assert feed.ai.asked == 0


def test_a_loss_found_by_the_second_lookup_is_the_end_of_it(feed):
    told = feed(ballot(), found=False, then=sales(LEGO, 300, 302, 303, 305))
    feed.ai.answer = GUESS | {"est_resale_low_gbp": 480, "est_resale_high_gbp": 520}
    assert not told and not feed.wait()


def test_a_profit_found_by_the_second_lookup_is_told(feed):
    (kind, title, _), = feed(ballot(), found=False, then=LEGO_NEARLY)
    assert kind == "raffle" and "£73" in title and not feed.wait()


def test_a_price_from_what_shops_ask_is_not_called_sales(feed):
    feed(stock(title=LEGO, price="£249.99"), sold=LEGO_NEARLY)
    with feed.sessions() as db:
        db.execute(select(Deal)).scalar_one().price_basis = ASK_ESTIMATE
        db.commit()
    feed(ballot(), sold=[])
    with feed.sessions() as db:
        card = db.execute(select(Raffle)).scalar_one()
        assert "eBay sold" not in (card.sources_json or "") and card.notified_at is None


def test_ebay_is_asked_again_after_a_guess_was_told(feed):
    """The guess is out, half a minute later eBay answers: the real price is news. The guess had ended the second lookup."""
    feed.ai.answer = GUESS
    told = feed(invite(), found=False, then=BOX_WINS)
    assert kinds(told) == ["raffle", "deal"] and "Estimate only" in told[0][2] and told[1][1].net_profit_gbp > 50


def test_two_monitors_and_a_guess_are_one_real_price(feed):
    feed.ai.answer = GUESS
    again = invite(url="https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J", channel="uk-restocks", Monitor="b")
    assert kinds(feed(invite(), again, found=False, then=BOX_WINS)) == ["raffle", "deal"]


@pytest.mark.parametrize("answer, told", [(sales(LEGO, 300, 302, 303, 305), []), (LEGO_WINS, ["deal"])])
def test_the_estimate_of_the_quarter_hour_does_not_replace_sales_that_came_meanwhile(feed, answer, told):
    """Two cards wait for an estimate. While the AI thinks about the second one, eBay answers for the first one: its sales stand."""
    other = ballot(url=SMYTHS, title="LEGO Star Wars Millennium Falcon 75192", channel="uk-raffles")

    async def go():
        feed.ebay["answer"] = [], False
        for p in (ballot(), other):
            await handle_payload(feed.app, p)
        await feed.work(once=True)  # both lookups fail, both estimates too
        ebay_has_answered = asyncio.Event()
        feed.ai.asked, feed.ai.second_waits_for, feed.ai.answer = 0, ebay_has_answered, GUESS | {"est_resale_low_gbp": 400, "est_resale_high_gbp": 420}
        feed.ebay["answer"] = answer, True
        round_ = asyncio.create_task(feed.pool.raffle_scanner.maintain())
        while feed.ai.asked < 2 and not round_.done():
            await asyncio.sleep(0.01)
        await feed.work(only="Bugle")
        ebay_has_answered.set()
        await round_
        assert feed.ai.asked == 2

    asyncio.run(go())
    assert [t[0] for t in feed.told if "Falcon" not in str(t[1])] == told
    with feed.sessions() as db:
        card = db.execute(select(Raffle).where(Raffle.title.contains("Bugle"))).scalar_one()
        assert "eBay sold" in card.sources_json and card.est_resale_low_gbp != 400


@pytest.mark.parametrize("then, told", [(BOX_LOSES, []), (BOX_WINS, ["deal"]), ([], ["raffle"])])
def test_a_repeat_with_its_price_waits_for_ebay(feed, then, told):
    """Told without a price yesterday, today with one, and eBay is away for a moment: no guess before it has answered."""
    feed.ai.answer = GUESS
    (kind, title, _), = feed(invite(price=""))
    assert kind == "raffle"
    feed.later(25)
    assert kinds(feed(invite(), found=False, then=then)) == told


def test_a_muted_invitation_costs_nothing(feed):
    assert kinds(feed(stock(), sold=BOX_WINS)) == ["deal"]
    feed.mute()
    feed.ai.read = 0
    for _ in range(3):
        feed.later(25)
        assert not feed(invite(price=""))
    assert not feed.ai.asked and not feed.ai.read
    with feed.sessions() as db:
        assert not db.execute(select(Raffle)).scalars().all()


def test_the_missing_price_comes_after_the_card_closed(feed):
    feed.ai.answer = GUESS
    assert len(feed(invite(price="", Info="Order until 11:58pm"))) == 1
    feed.later(25)
    feed.wait()
    with feed.sessions() as db:
        assert db.execute(select(Raffle)).scalar_one().status == "closed"
    (kind, title, _), = feed(invite())
    assert kind == "raffle" and "profit unknown" not in title and feed.ai.asked == 1
    feed.later(25)
    assert not feed(invite(channel="amazon-invites")) and feed.ai.asked == 1


def test_few_sales_and_what_shops_ask_in_plain_words(feed):
    feed.pool.fast_price.asks = feed.pool.ask_estimator
    for url, shop in ((SMYTHS, "Smyths"), (ARGOS, "Argos"), ("https://www.very.co.uk/lego/1600.prd", "Very")):
        feed.app.state.price_history.observe(url, LEGO, shop, 485.0)
    (kind, title, text), = feed(ballot(), sold=sales(LEGO, 510, 515))
    assert kind == "raffle" and "what other UK shops ask; 2 recent eBay UK sales at £510 to £515." in text and "no sales exist" not in text


# ---- one message for one draw


OTHER_ADDRESS = "https://www.johnlewis.com/lego-76178-daily-bugle/p5512345"


@pytest.mark.parametrize("sold", [LEGO_WINS, LEGO_NEARLY])
@pytest.mark.parametrize("url", [OTHER_ADDRESS, AWIN + "https%3A%2F%2Fwww.johnlewis.com%2Flego-76178-daily-bugle%2Fp5512345", JOHN_LEWIS + "?utm_source=b"])
def test_two_monitors_of_one_draw_are_one_message(feed, sold, url):
    assert len(feed(ballot(), sold=sold)) == 1
    assert not feed(ballot(url=url, title="LEGO 76178 Marvel Daily Bugle", about="Ballot open now, enter via the page", channel="uk-raffles"), sold=sold)


def test_two_monitors_while_ebay_is_away(feed):
    again = invite(url="https://www.amazon.co.uk/Pokemon-Box/dp/B0F2BDXW4J", channel="uk-restocks", Monitor="b")
    told = feed(invite(), again, found=False, then=BOX_WINS)
    assert kinds(told) == ["raffle", "deal"] and "profit unknown" in told[0][1]  # the real price is news, once


def test_two_shops_and_two_listings_are_two_chances(feed):
    assert len(feed(ballot(), sold=LEGO_WINS)) == 1
    feed.later(1)
    assert len(feed(ballot(url=SMYTHS, about="Ballot open. Enter here before 11:58pm", channel="uk-raffles"), sold=LEGO_WINS)) == 1
    assert len(feed(invite(), sold=BOX_WINS)) == 1
    feed.later(1)
    assert len(feed(invite(url="https://www.amazon.co.uk/dp/B0F2BZZZZ9", channel="amazon-invites", Monitor="b"), sold=BOX_WINS)) == 1


def test_two_listings_by_invitation_under_the_bar_of_a_purchase(feed):
    for n, url in enumerate((AMAZON, "https://www.amazon.co.uk/dp/B0F2BZZZZ9")):
        assert kinds(feed(invite(url=url, title=LEGO, price="£299.99", channel=f"amazon-invites-{n}", Monitor=str(n)), sold=LEGO_NEARLY)) == ["raffle"]
        feed.later(1)


def test_an_unknown_profit_that_turns_out_a_loss_leaves_one_card(feed):
    (kind, title, _), = feed(invite())
    assert "profit unknown" in title
    feed.later(25)
    assert not feed(stock(), sold=BOX_LOSES)
    for _ in range(2):
        feed.later(25)
        assert not feed(invite(channel="amazon-invites"), sold=BOX_LOSES)
    with feed.sessions() as db:
        assert len(db.execute(select(Raffle)).scalars().all()) == 1


def test_a_cheaper_draw_is_news(feed):
    assert len(feed(ballot(), sold=LEGO_WINS)) == 1
    feed.later(1)
    assert len(feed(ballot(url=OTHER_ADDRESS, price="£279.99"), sold=LEGO_WINS)) == 1


# ---- a draw, then stock


@pytest.mark.parametrize("url", ["https://www.smythstoys.com/uk/en-gb/toys/p/246813", AWIN + "https%3A%2F%2Fwww.smythstoys.com%2Fuk%2Fen-gb%2Ftoys%2Fp%2F246813"])
def test_a_bare_restock_at_the_shop_of_the_draw_is_the_same_draw(feed, url):
    assert len(feed(ballot(url=SMYTHS, title=BOX, price="£79.99"), sold=BOX_WINS)) == 1
    feed.later(1)
    assert not feed(stock(url, Status="Restock"), sold=BOX_WINS)


def test_in_stock_at_the_shop_of_the_draw_is_news_once(feed):
    assert len(feed(ballot(url=SMYTHS, title=BOX, price="£79.99"), sold=BOX_WINS)) == 1
    feed.later(1)
    (kind, deal), = feed(stock(SMYTHS), sold=BOX_WINS)
    assert kind == "deal" and not deal.price_signal.startswith("🎟️")
    feed.later(1)
    assert not feed(stock("https://www.smythstoys.com/uk/en-gb/games/p/246813", channel="tcg-restock-monitor"), sold=BOX_WINS)


def test_a_bare_restock_of_the_draw_page_after_another_shop_had_stock(feed):
    assert len(feed(ballot(url=SMYTHS, title=BOX, price="£79.99"), sold=BOX_WINS)) == 1
    feed.later(1)
    assert len(feed(stock(), sold=BOX_WINS)) == 1
    feed.later(1)
    assert not feed(stock("https://www.smythstoys.com/uk/en-gb/toys/p/246813", Status="Restock"), sold=BOX_WINS)


def test_the_same_stock_after_a_draw_at_another_shop(feed):
    assert len(feed(stock(), sold=BOX_WINS)) == 1
    feed.later(1)
    assert len(feed(ballot(url=SMYTHS, title=BOX, price="£79.99"), sold=BOX_WINS)) == 1
    feed.later(1)
    assert not feed(stock("https://www.argos.co.uk/product/7654321", price="£84.99", channel="tcg-restock-monitor"), sold=BOX_WINS)
    assert len(feed(stock("https://www.argos.co.uk/product/7654322", price="£69.99", channel="tcg-restock-monitor"), sold=BOX_WINS)) == 1


@pytest.mark.parametrize("price, told", [("£69.99", 1), ("£79.99", 0), ("£84.99", 0)])
@pytest.mark.parametrize("form", ["embed", "typed"])
def test_a_bare_restock_of_the_draw_page_at_a_lower_price(feed, price, told, form):
    assert len(feed(invite(), sold=BOX_WINS)) == 1
    feed.later(20)
    again = post(BOX, AMAZON, channel="uk-restocks", Price=price, Status="Restock")
    if form == "typed":
        again.embeds, again.content = [], f"Restock: {BOX} {price}\n{AMAZON}"
    now = feed(again, sold=BOX_WINS)
    assert len(now) == told and (told or feed.answer["reason"] == "duplicate_24h")


def test_ordinary_stock_by_an_affiliate_link_is_told_once(feed):
    assert len(feed(stock(), sold=BOX_WINS)) == 1
    feed.later(2)
    assert not feed(stock(AWIN + "https%3A%2F%2Fwww.argos.co.uk%2Fproduct%2F1234567", channel="tcg-restock-monitor"), sold=BOX_WINS)


def test_a_dear_draw_does_not_hide_the_stock_told_before(feed):
    assert len(feed(stock(title=LEGO, price="£249.99"), sold=LEGO_NEARLY)) == 1
    feed.later(7)
    assert kinds(feed(ballot(), sold=LEGO_NEARLY)) == ["raffle"]
    feed.later(1)
    assert not feed(stock(title=LEGO, price="£249.99", channel="lego-monitor"), sold=LEGO_NEARLY)


def test_a_page_that_was_a_ballot_and_now_sells_cheaper(feed):
    assert len(feed(ballot(price="£429.99"), sold=LEGO_NEARLY)) == 0
    (kind, deal), = feed(stock(JOHN_LEWIS, LEGO, "£249.99"), sold=LEGO_NEARLY)
    assert kind == "deal" and deal.buy_price_gbp == 249.99


def test_a_queue_is_no_draw(feed):
    """"The queue is live, enter now" is stock that anybody can buy: the same offer again is a repeat."""
    line = "Queue is live, enter now"
    assert len(feed(post(BOX, SMYTHS, about=line, channel="uk-restocks", Price="£79.99"), sold=BOX_WINS)) == 1
    feed.later(1)
    assert not feed(post(BOX, "https://www.smythstoys.com/uk/en-gb/toys/p/246813", about=line, channel="tcg-restock-monitor", Price="£79.99"), sold=BOX_WINS)


# ---- words


@pytest.mark.parametrize("line", ["Enter here, ends 8pm", "ENTER NOW, closes 8pm tonight", "Win a chance to buy, enter here", "Random draw, enter via link", "Enter via https://www.shop.co.uk/draw"])
def test_words_of_a_draw(line):
    assert is_raffle_post(f"Title: {BOX}\n{line}\nPrice: £79.99", [SMYTHS], "uk-restocks")


@pytest.mark.parametrize("line", ["Enter via TopCashback for an extra 5%, offer closes Sunday", "Enter here. Close to its lowest price", "Enter code SAVE10 at checkout", "Down to win shoppers back"])
def test_words_of_an_offer(line):
    assert not is_raffle_post(f"Title: {BOX}\n{line}\nPrice: £79.99", [SMYTHS], "uk-restocks")


ONE_LEFT = '"English" [442]: [ATC1](https://thecardvault.co.uk/cart/1:1)\n"Japanese" [443]: OOS'
BASKET = "https://www.amazon.co.uk/gp/aws/cart/add.html?ASIN.1=B0F2BDXW4J&Quantity.1=1"


@pytest.mark.parametrize("text", [
    "In stock, no limit per customer", "In stock now: Marvel Super Heroes at Amazon!", "Back in stock: Mario Kart World at Argos", "In Stock: Yes", "No longer by invitation, in stock",
    "In stock, next day delivery", "In stock. Next day delivery", "In stock, free next day delivery", "In stock. Friday delivery if you order today", "In stock within 5 miles of you", "Add to basket now",
    "Button: Add to Basket", "Stock: 12", "**Stock:** 3", "Stock Level: 4", "Available now", "On general sale now", "Status: Out of Stock → In Stock", "Previously sold out, now available again",
    "Sold out online, in stock at your local store", ONE_LEFT])
def test_in_stock(text):
    assert says_on_sale(text) and not says_none_left(text)


@pytest.mark.parametrize("text", [
    f"Links: [Add to Basket]({BASKET})", "[Add To Cart x1](https://a.co/x)", f"Add to Basket: [1]({BASKET}) [2]({BASKET})", f"**Add to Cart:** {BASKET}", "Expected in stock 4 March", "In stock from 14 January",
    "Stock: 10 January", "Stock: Low", "Not available now", "On general sale tomorrow", "Footer: UK In Stock Monitor", "Type: Restock"])
def test_not_said_to_be_in_stock(text):
    assert not says_on_sale(text)


@pytest.mark.parametrize("text", [
    "Stock: OOS", "Stock: 0", "**Stock Level:** 0", "Status: Currently unavailable", "Status: Not available", "Status: OutOfStock", "It isn't in stock", "No longer in stock", "No stock", "Went OOS", "In Stock: No",
    "Sold out", "This item is sold out", "Sold out online", "Temporarily out of stock online", "Coming soon to Argos", "Unavailable - sold out", f"Title: {BOX} (Sold Out)", "Back in stock soon", "Back in stock tomorrow",
    "Back in stock Friday 10am", "In stock next week", "In stock within 7 days", "Status: In Stock → Out of Stock", '"Default Title" [442]: OOS'])
def test_none_left(text):
    assert says_none_left(text) and not says_on_sale(text)


@pytest.mark.parametrize("text", [
    "Sold out everywhere else", "Sold out at Smyths and Argos, still here", "Sold out in minutes last time, now live", "Out of stock at Argos, live at Currys", "Not sold out yet", "Restock",
    "New stock coming soon in stores, order online now", "Home delivery not available, click and collect only", "No stock limit"])
def test_said_of_others_or_of_another_time(text):
    assert not says_none_left(text)


def test_long_posts_of_these_words_are_read_quickly():
    started = time.perf_counter()
    for text in ("not " * 20000, "in stock " * 8000, "not" + " " * 60000, "stock: " * 9000, "stock:" + "*" * 60000, "\n*" * 30000, "sold out at " * 5000, "sold out at " + "x" * 60000, "sold out in " + "a " * 30000,
                 '"a" [' * 12000, "in stock within " + "1" * 60000, ":" + " " * 60000, "add to basket " * 4000, "in stock" + " " * 60000):
        says_on_sale(text), says_none_left(text)
    assert time.perf_counter() - started < 3


# ---- the words above, after a draw


VAULT, CURRYS = "https://thecardvault.co.uk/products/prismatic-evolutions-super-premium-collection", "https://www.currys.co.uk/products/x-10271234.html"
SONY = "Sony WH-1000XM6 Wireless Noise Cancelling Headphones Black"
SONY_WINS = sales(SONY, 398, 402, 405, 400)


def typed_ballot(url=SMYTHS):
    return IngestPayload(guild_name="G", channel_name="uk-raffles", channel_id="uk-raffles", message_id="1", timestamp="", content=f"{BOX} £79.99\nBallot open now\n{url}")


def options(url, **rows):
    return post(BOX, url, channel="pokemon-aio-scraper", Status="Restock", Price="£79.99", SKU="spc", **{f'"{name}" [{4420496998423 + n}]': value for n, (name, value) in enumerate(rows.items())})


CART = "[ATC1](https://thecardvault.co.uk/cart/44204969984238:1)"


@pytest.mark.parametrize("then, told", [
    (options(VAULT, English=CART, Japanese="OOS"), 1), (options(VAULT, English="OOS", Japanese="OOS"), 0), (stock(Status="Restock", Note="Sold out everywhere else"), 1),
    (stock(Status="Not available"), 0), (stock(Status="In stock next week"), 0), (stock(Status="Restock", Stock="0"), 0), (stock(Status="Restock", Stock="12"), 1)])
def test_another_shop_after_a_ballot(feed, then, told):
    assert len(feed(typed_ballot(), sold=BOX_WINS)) == 1
    feed.later(2)
    assert len(feed(then, sold=BOX_WINS)) == told


@pytest.mark.parametrize("then, told", [
    (stock(SMYTHS, Status="Available now"), 1), (stock(SMYTHS, Status="Restock", Stock="12"), 1), (stock(SMYTHS, Status="In stock, next day delivery"), 1), (stock(SMYTHS, Status="Restock"), 0),
    (stock(SMYTHS, Status="Restock", **{"Add to Basket": f"[1]({BASKET}) [2]({BASKET})"}), 0), (stock(SMYTHS, Status="Back in stock tomorrow"), 0)])
def test_the_page_of_a_ballot_later(feed, then, told):
    assert len(feed(typed_ballot(), sold=BOX_WINS)) == 1
    feed.later(8)
    assert len(feed(then, sold=BOX_WINS)) == told


@pytest.mark.parametrize("url, told", [(CURRYS, 1), ("https://bit.ly/xyz123", 0), (SMYTHS.replace("/p/", "/toys/p/"), 0)])
def test_the_same_words_at_another_shop_are_no_repeat_of_the_ballot(feed, url, told):
    """One monitor's posts look alike: only the link says that this one is of another shop. A short link does not say it."""
    assert len(feed(post(SONY, SMYTHS, channel="uk-raffles", Price="£239.99", Status="Raffle open"), sold=SONY_WINS)) == 1
    feed.later(2)
    assert len(feed(post(SONY, url, channel="uk-raffles", Price="£239.99", Status="Available"), sold=SONY_WINS)) == told
