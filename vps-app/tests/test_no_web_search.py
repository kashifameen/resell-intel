"""29 Dec: Google's web searches are off (the user: "Yes", to keeping the AI for reading photos, order e-mails and draw posts only).
What a thing sells for comes from eBay's sales alone, and where there are none the app says so."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.main import create_app
from app.models import Deal, Raffle, SearchMiss
from app.services.ai_budget import AIBudget, AIBudgetExceeded
from app.services import ebay_uk
from app.services.product_key import plain_title
from app.services.research import ListingImage, MarketResearchEngine
from app.services.same_item import search_words
from app.services.search_guard import SearchGuard
from app.services.worker import reanalyze_deal
from test_draws_told_once import BOX_LOSES, BOX_WINS, LEGO, LEGO_WINS, SMYTHS, ballot, feeding, invite, kinds, sales, stock
from tests.conftest import login


@pytest.fixture()
def feed(app, test_settings, monkeypatch):
    feed = feeding(app, test_settings, monkeypatch)
    app.state.settings.ai_web_search_enabled = False
    return feed


def cards(feed):
    with feed.sessions() as db:
        return db.execute(select(Raffle)).scalars().all()


class Model:
    """Google's side: it notes whether a call may search the web."""

    def __init__(self, *answers):
        self.answers, self.searched, self.models = list(answers), [], self

    def generate_content(self, *, model, contents, config):
        self.searched.append(bool(config.tools))
        return SimpleNamespace(text=json.dumps(self.answers.pop(0)))


SHELF = {"is_product_lead": True, "category": "tcg", "title": "Pokemon Scarlet & Violet Booster Box", "brand": "Pokemon", "sku": "",
         "buy_price_gbp": 100.0, "retailer": "", "search_query": "pokemon scarlet violet booster box"}


def ebay_sells(monkeypatch, find):
    """The paid search, behind the app's own lookup and memory. ``find``: a search -> its sales, or None when there is no answer. Returns what was asked."""
    asked = []

    async def sold_comps(query):
        asked.append(query)
        return find(query)

    ebay_uk._SOLD_CACHE.clear()
    monkeypatch.setattr(ebay_uk, "APIFY", None)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(enabled=True, paid_plan=True, left_today=lambda: 50, sold_comps=sold_comps))
    return asked


def scan(settings, monkeypatch, find, *answers):
    """(the app, a signed-in browser, the answer to one photo, the searches it took); nothing of it asked Google to search."""
    async def counts(*a, **k):
        return None, None

    monkeypatch.setattr("app.services.research.fetch_ebay_uk_listing_counts", counts)
    settings.ai_web_search_enabled = False
    model = Model(*answers)
    app = create_app(custom_settings=settings, custom_research_engine=MarketResearchEngine(settings, genai_client=model))
    asked, web = ebay_sells(monkeypatch, find), login(TestClient(app))
    answer = web.post("/api/scan", files={"image": ("shelf.jpg", b"\xff\xd8\xff fake", "image/jpeg")}, follow_redirects=False)
    assert not any(model.searched)
    return app, web, answer, asked


def test_off_unless_someone_switches_it_on(monkeypatch):
    monkeypatch.delenv("AI_WEB_SEARCH_ENABLED", raising=False)
    assert Settings(_env_file=None).ai_web_search_enabled is False


@pytest.mark.parametrize("budget", [True, False])
def test_no_call_can_search(test_settings, budget):
    test_settings.ai_web_search_enabled = False
    model = Model({"a": 1}, {"a": 1})
    engine = MarketResearchEngine(test_settings, genai_client=model, budget=AIBudget(test_settings) if budget else None)
    assert engine.can_search() is False
    with pytest.raises(AIBudgetExceeded):
        asyncio.run(engine._generate_grounded(model="m", prompt="p", use_search=True))
    asyncio.run(engine._generate_grounded(model="m", prompt="p", use_search=False))
    assert model.searched == [False]


def test_an_invitation_without_sales_is_told_once_and_asks_nobody(feed, client):
    (kind, title, body), = feed(invite())
    assert kind == "raffle" and "Invite-only" in title and "profit unknown, asking is free" in title and feed.ai.asked == 0
    assert feed.wait() == [] and [c.valuation_state for c in cards(feed)] == ["unpriced"]
    page = client.get("/raffles").text
    assert 'data-state="unpriced"' in page and "Profit unknown" in page and "AI budget" not in page and "pre-order and asking prices" not in page


def test_real_sales_price_it_as_before(feed):
    assert kinds(feed(invite(), sold=BOX_WINS)) == ["deal"] and cards(feed)[0].valuation_state == "valued"


def test_a_shop_draw_without_sales_waits_on_the_page(feed, client):
    """No alert, as before when no estimate came: a review found ticket competitions and closed ballots among those that would have been told."""
    assert feed(ballot()) == [] and feed.ai.asked == 0
    page = client.get("/raffles").text
    assert "Profit unknown: it could not be priced from eBay UK sales. Check what it sells for before you enter." in page
    feed.later(1)
    assert kinds(feed(ballot(url=SMYTHS, channel="uk-raffles", about="Ballot open. Enter here before 11:58pm"), sold=LEGO_WINS)) == ["deal"]


@pytest.fixture()
def memory(feed, monkeypatch):
    """The paid plan with its memory of products whose sales settled nothing, or showed no profit. ``memory(hours)``: that much later, the sales forgotten."""
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(has_spare=lambda **_: True, left_today=lambda: 300, day_total=lambda: 400, on_pace=lambda **_: 50,
                                                             paid_plan=True, spare=lambda **_: 9))
    guard = SearchGuard(feed.settings, feed.sessions)
    monkeypatch.setattr(guard, "spend", lambda *a, **k: "")
    feed.pool.fast_price.guard = guard

    def later(hours):
        feed.later(hours)
        ebay_uk._SOLD_CACHE.clear()

    return later


OTHER = "https://www.amazon.co.uk/dp/B0F2BZZZZ9"  # another listing of the same box
BOX = "Pokemon TCG: Prismatic Evolutions Super Premium Collection"


def test_an_invitation_ebay_said_no_to_is_not_unknown_the_next_day(feed, memory):
    """A product whose sales showed no profit is not searched for again for days. That memory has its sales, so it is still a no."""
    assert feed(invite(), sold=BOX_LOSES[:1]) == []
    memory(25)
    assert feed(invite(channel="amazon-invites"), found=False) == []
    assert feed.pool.fast_price.stats["no_usable_sales_before"] == 1  # it did come out of that memory
    assert [c.recommendation for c in cards(feed)] == ["skip", "skip"]


def test_what_was_only_unsettled_stays_unknown_when_it_is_remembered(feed, memory):
    """Three at £80 and two at £167: the first look says "unknown", since the dear ones may be right. The memory keeps the three, which is no "no"."""
    climbing = sales(BOX, 80, 81, 82, 165, 170)
    assert kinds(feed(invite(), sold=climbing)) == ["raffle"]
    memory(25)
    (_, title, _), = feed(invite(url=OTHER, channel="amazon-invites"), found=False)
    assert "profit unknown" in title and feed.pool.fast_price.stats["no_usable_sales_before"] == 1


def test_only_the_pounds_count_for_what_is_free_to_ask(feed, memory):
    """£73 on a £299.99 set is under the 25% a purchase must make, and was called "too little profit"."""
    bugle = "LEGO Marvel Daily Bugle 76178"
    (_, title, _), = feed(invite(title=bugle, price="£299.99", url=OTHER), sold=sales(f"{bugle} New Sealed", 440))
    assert "profit unknown" in title and cards(feed)[0].recommendation != "skip"


def test_a_no_on_another_day_corrects_the_card_too(feed, memory):
    assert kinds(feed(invite(), sold=[])) == ["raffle"]
    memory(24 * 7 - 1)  # (told once a week; for eBay's sales alone it is let through once a day)
    with feed.sessions() as db:
        db.query(SearchMiss).delete()
        db.commit()
    assert feed(invite(channel="amazon-invites"), sold=BOX_LOSES) == []
    assert {c.recommendation for c in cards(feed)} == {"skip"}


def test_the_words_promise_no_estimate(feed):
    (_, title, body), = feed(invite(price=""))
    assert "profit unknown" in title and "hype" not in body.lower() and " yet" not in body
    (_, title, body), = feed(invite(url="https://www.amazon.co.uk/dp/B0F2BZZZZ9", title="Pokemon TCG: Destined Rivals Elite Trainer Box", channel="amazon-invites"))
    assert "could not be looked up: check before you buy" in body


def test_sales_that_come_later_correct_the_card(feed, client):
    assert kinds(feed(invite(), found=False, then=BOX_WINS)) == ["raffle", "deal"]
    assert cards(feed)[0].valuation_state == "valued"


def test_sales_that_say_no_correct_the_card_too(feed, client):
    assert kinds(feed(invite(), found=False, then=BOX_LOSES)) == ["raffle"]
    card, = cards(feed)
    assert (card.valuation_state, card.recommendation) == ("unpriced", "skip")
    page = client.get("/raffles").text
    assert "Skip: What it sells for in the UK leaves too little profit" in page and "Profit unknown: eBay" not in page
    feed.later(25)
    assert kinds(feed(invite(price="£29.99", channel="amazon-invites"), sold=BOX_LOSES)) == ["deal"]  # a lower price is still news


def test_cards_that_waited_for_an_estimate_say_so(feed):
    with feed.sessions() as db:
        for n, state in enumerate(("pending", "retry", "retry2", "failed", "valued")):
            db.add(Raffle(dedup_hash=str(n), title=state, valuation_state=state, status="open", channel_name="x"))
        db.commit()
    assert feed.wait() == []
    assert {c.title: c.valuation_state for c in cards(feed)} == {"pending": "unpriced", "retry": "unpriced", "retry2": "unpriced", "failed": "failed", "valued": "valued"}


NONE_FOUND, NOT_ASKED = "but no recent eBay UK sales were found", "but its eBay UK sales could not be looked up this time"


@pytest.mark.parametrize("sold, price", [(0, 100.0), (None, 100.0), (1, 100.0), (4, 100.0), (4, 8.0)])  # None: no answer, or no searches left today
def test_a_scan_is_priced_from_sales_or_says_what_it_saw(test_settings, monkeypatch, sold, price):
    found = None if sold is None else sales("Pokemon Scarlet & Violet Booster Box", 150, 152, 155, 158)[:sold]
    app, web, answer, asked = scan(test_settings, monkeypatch, lambda _q: found, {**SHELF, "buy_price_gbp": price}, {"matches": [0, 1, 2, 3]})
    with app.state.session_factory() as db:
        deals = db.execute(select(Deal)).scalars().all()
    page = web.get(answer.headers["location"]).text
    assert len(asked) == 1
    if sold:
        assert answer.headers["location"].startswith("/reports/") and 150 <= deals[0].avg_sold_price_gbp <= 158
        assert "searched Google" not in page and "AI estimate" not in page and "AI-estimated" not in page and ("Only 1 real sale" in page) == (sold == 1)
    else:
        assert not deals and f"That looks like Pokemon Scarlet &amp; Violet Booster Box, {NONE_FOUND if sold == 0 else NOT_ASKED}" in page


@pytest.mark.parametrize("sold", [0, 1])
def test_a_lego_set_with_one_sale_claims_no_google_search(test_settings, monkeypatch, sold):
    """(Its set number is checked afterwards, and that wrote the words anew.)"""
    name = "LEGO Marvel Daily Bugle 76342"
    shelf = {**SHELF, "category": "lego", "title": name, "brand": "LEGO", "sku": "76342", "search_query": name}
    _, web, answer, asked = scan(test_settings, monkeypatch, lambda _q: sales(f"{name} New Sealed", 150)[:sold], shelf, {"matches": [0]})
    page = web.get(answer.headers["location"]).text
    assert asked == ["lego 76342"] and "searched Google" not in page and "AI estimate" not in page
    assert ("Only 1 real sale" if sold else NONE_FOUND) in page


def things(n):
    names = ["Pokemon 151 Elite Trainer Box", "Pokemon Surging Sparks Booster Box", "Pokemon Lost Origin Booster Box", "Pokemon Evolving Skies Booster Box",
             "Pokemon Silver Tempest Booster Box", "Pokemon Paldea Evolved Booster Box"][:n]
    return {**SHELF, "title": f"Lot of {n}", "items": [{"name": name, "quantity": 1, "search_query": name.lower()} for name in names]}


@pytest.mark.parametrize("n, found, says", [(2, 0, NONE_FOUND), (2, 1, NONE_FOUND), (2, None, NOT_ASKED), (2, 2, ""), (5, 5, ""), (6, 6, "but there are more than 5 things in the photo")])
def test_several_things_in_one_photo(test_settings, monkeypatch, n, found, says):
    """All of them priced, or none: one counted as £0 would make a loss of the lot. More than get a search are not begun with."""
    lot = things(n)
    names = [i["name"] for i in lot["items"]]
    _, web, answer, asked = scan(test_settings, monkeypatch, lambda q: None if found is None else next(sales(name, 150, 152, 155) for name in names if name.lower() == q)
                                 if q in [name.lower() for name in names[:found]] else [], lot, *[{"matches": [0, 1, 2]}] * n)
    assert len(asked) == (0 if n > 5 else n)
    if says:
        assert f"That looks like Lot of {n}, {says}" in web.get(answer.headers["location"]).text
    else:
        assert answer.headers["location"].startswith("/reports/") and "Real sales" in web.get(answer.headers["location"]).text


def test_a_lot_with_one_sale_each_is_no_ai_estimate(test_settings, monkeypatch):
    lot = things(2)
    _, web, answer, _ = scan(test_settings, monkeypatch, lambda q: sales(next(i["name"] for i in lot["items"] if i["search_query"] == q), 150), lot, *[{"matches": [0]}] * 2)
    page = web.get(answer.headers["location"]).text
    assert "Few real sales" in page and "2 from only 1 eBay UK sale each" in page and "AI-estimated" not in page and "Partly AI estimate" not in page


def test_a_new_try_without_sales_leaves_the_deal_as_it_was(app, test_settings, monkeypatch):
    ebay_sells(monkeypatch, lambda _q: [])
    test_settings.ai_web_search_enabled = False
    engine = MarketResearchEngine(test_settings, genai_client=Model(things(2), SHELF))
    with app.state.session_factory() as db:
        db.add(Deal(id="lot", title="Two boxes", buy_price_gbp=120, avg_sold_price_gbp=250, net_profit_gbp=80, fee_amount_gbp=30, net_roi_pct=66, qualified=True, raw_text="Two boxes £120", channel_name="x"))
        db.commit()
    for says in ("Several things sold together are not looked up", "No recent eBay UK sales were found"):  # read as several things, then as one
        done, words = asyncio.run(reanalyze_deal(engine, app.state.session_factory, test_settings, "lot"))
        assert not done and words.startswith(says) and words.endswith("so nothing was changed.")
    with app.state.session_factory() as db:
        assert (db.get(Deal, "lot").avg_sold_price_gbp, db.get(Deal, "lot").net_profit_gbp) == (250, 80)


def test_settings_and_health_say_it_is_off(test_settings):
    test_settings.ai_web_search_enabled = False
    app = create_app(custom_settings=test_settings)
    web = login(TestClient(app))
    page = web.get("/settings").text
    assert 'data-web-search="off"' in page and "Searches are only used" not in page
    app.state.ai_budget.can_call = lambda search=False: not search  # searches made earlier in the day had used their share
    status = web.get("/health").json()["ai_budget"]
    assert status["web_search"] is False and status["searches_paused"] is False


def test_the_built_in_radar_needs_both_switches(app, test_settings):
    radar = app.state.release_radar
    radar.settings = test_settings.model_copy(update={"radar_enabled": True, "ai_web_search_enabled": False})
    assert radar.on is False and radar.status()["mode"] == "import"
    radar.settings = test_settings.model_copy(update={"radar_enabled": True})
    assert radar.on is True


# ---- what an independent review found in the mends ---------------------------------------------------------------------------------------
def test_what_a_ballot_could_not_settle_stands_in_no_purchases_way(feed, memory):
    """£73 on £299.99: nothing against a ballot, too little for a purchase. Its memory is there for every post, and £249.99 makes £123."""
    one, four = sales(f"{LEGO} New Sealed", 440), sales(f"{LEGO} New Sealed", 440, 441, 443, 440)
    feed(ballot(), sold=one)
    memory(2)
    assert kinds(feed(stock(SMYTHS, LEGO, "£249.99"), sold=four)) == ["deal"]


def test_three_at_the_very_same_low_price_are_no_no_either(feed, memory):
    assert kinds(feed(invite(), sold=sales(BOX, 80, 80, 80, 165, 170))) == ["raffle"]
    memory(25)
    (_, title, _), = feed(invite(url=OTHER, channel="amazon-invites"), found=False)
    assert "profit unknown" in title and not {c.recommendation for c in cards(feed)} & {"skip"}


@pytest.mark.parametrize("basis", ["ask_estimate", "ai_found", "mixed"])
def test_a_price_that_rests_on_no_real_sales_is_no_no_to_an_invitation(feed, memory, basis):
    feed(stock(SMYTHS, LEGO, "£299.99"), sold=sales(f"{LEGO} New Sealed", 440, 441, 443, 440))
    with feed.sessions() as db:
        db.query(Deal).update({"price_basis": basis})
        db.commit()
    memory(1)
    (_, title, _), = feed(invite(title=LEGO, price="£299.99", url=OTHER), found=False)
    assert "profit unknown" in title


def test_the_no_to_one_product_is_none_to_another_behind_the_same_link(feed, memory):
    shelf = "https://www.smythstoys.com/uk/en-gb/toys/pokemon-tcg/c/SM060121"
    assert kinds(feed(invite(title="Pokemon TCG: Destined Rivals Elite Trainer Box", price="£49.99", url=shelf), sold=[])) == ["raffle"]
    memory(25)
    feed(invite(title="Pokemon TCG: Paldean Fates Elite Trainer Box", price="£49.99", url=shelf), sold=sales("Pokemon TCG: Paldean Fates Elite Trainer Box", 50, 51, 52, 53))
    assert next(c for c in cards(feed) if "Destined" in c.title).recommendation != "skip"


def test_a_no_of_the_second_look_corrects_the_told_card_too(feed, memory):
    assert kinds(feed(invite(), sold=[])) == ["raffle"]
    memory(25)
    with feed.sessions() as db:
        db.query(SearchMiss).delete()
        db.commit()
    assert feed(invite(channel="amazon-invites"), found=False, then=BOX_LOSES) == []
    assert "skip" in {c.recommendation for c in cards(feed)}


@pytest.mark.parametrize("title, says", [("LEGO Marvel Daily Bugle", "a LEGO set needs its number"), ("Light kit for LEGO Daily Bugle 76178", "things made for a LEGO set are not priced here")])
def test_lego_that_has_no_price_is_not_called_worth_nothing(test_settings, monkeypatch, title, says):
    """It was: £0.00, "an AI estimate", and a loss of the whole price. No search is spent on it."""
    shelf = {**SHELF, "category": "lego", "title": title, "brand": "LEGO", "sku": "N/A", "search_query": title}
    app, web, answer, asked = scan(test_settings, monkeypatch, lambda _q: sales(title, 440, 441, 442), shelf, {"matches": [0, 1, 2]})
    assert asked == [] and f"That looks like {title}, but {says}" in web.get(answer.headers["location"]).text


def test_one_lego_set_without_its_number_in_a_lot(test_settings, monkeypatch):
    lot = things(2)
    lot["items"][0] = {"name": "LEGO Marvel Daily Bugle", "quantity": 1, "search_query": "lego daily bugle"}
    _, web, answer, asked = scan(test_settings, monkeypatch, lambda _q: [], lot)
    assert asked == [] and "a LEGO set needs its number, and none could be read (LEGO Marvel Daily Bugle)" in web.get(answer.headers["location"]).text


def test_a_new_try_under_ten_pounds_says_why_it_cannot_work(app, test_settings, monkeypatch):
    asked = ebay_sells(monkeypatch, lambda _q: [])
    test_settings.ai_web_search_enabled = False
    with app.state.session_factory() as db:
        db.add(Deal(id="mug", title="YETI Rambler 35oz Straw Mug", raw_text="Title: YETI Rambler 35oz Straw Mug\nPrice: £8", buy_price_gbp=8, avg_sold_price_gbp=25, net_profit_gbp=9,
                    net_roi_pct=100, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4, qualified=False, buy_url=SMYTHS))
        db.commit()
    engine = MarketResearchEngine(test_settings, genai_client=Model({**SHELF, "title": "YETI Rambler 35oz Straw Mug", "brand": "YETI", "buy_price_gbp": 8.0}))
    done, words = asyncio.run(reanalyze_deal(engine, app.state.session_factory, test_settings, "mug"))
    assert not done and asked == [] and words == "What costs under £10 is not looked up on eBay here, so nothing was changed."


SWITCH = "Nintendo Switch 2 Console"


@pytest.mark.parametrize("reworded", ["Nintendo Switch 2", f"{SWITCH} - INVITE ONLY"])
def test_one_amazon_page_is_one_product_however_a_monitor_words_it(feed, memory, reworded):
    assert kinds(feed(invite(title=SWITCH, price="£395.99"), sold=[])) == ["raffle"]
    memory(25)
    with feed.sessions() as db:
        db.query(SearchMiss).delete()
        db.commit()
    assert feed(invite(title=reworded, price="£395.99", channel="amazon-invites"), sold=sales(reworded.partition(" - ")[0], 380, 381, 382, 383)) == []
    assert {c.recommendation for c in cards(feed)} == {"skip"}


@pytest.mark.parametrize("title, searched", [
    ("[PRE-ORDER] Pokémon TCG: Mega Evolution Flowing Fists Booster - INVITE ONLY", "flowing fists booster"),
    ("PREORDER Pokémon TCG Mega Evolution Flowing Fists Elite Trainer Box INVITE ONLY", "flowing fists elite trainer box"),
    ("[PRE-ORDER] Pokémon TCG: Wonderful Waters Mini Tins Set of All 5 Artworks - INVITE ONLY", "wonderful waters mini tins all 5"),
    ("Nintendo Switch 2 Console (Invitation only)", "nintendo switch 2 console"), ("Invite Only The Weeknd Vinyl LP", "invite only weeknd vinyl lp")])
def test_how_it_is_sold_is_no_part_of_its_name(title, searched):
    """28 Dec, three of four such posts of #pokemon-aio-scraper: "flowing fists elite trainer box invite" was looked up, and nobody sells that."""
    name = plain_title(title)
    assert search_words(name) == searched
    assert "only" not in name.lower() or title.startswith("Invite")


def test_a_light_kits_new_try_leaves_the_deal_alone(app, test_settings, monkeypatch):
    """The AI left "Light Kit" out of the title, so set 76178 was searched for and the deal overwritten with £0.00."""
    asked = ebay_sells(monkeypatch, lambda _q: sales(LEGO, 440, 441, 442))
    test_settings.ai_web_search_enabled = False
    with app.state.session_factory() as db:
        db.add(Deal(id="kit", title="Light Kit for LEGO Marvel Daily Bugle 76178", raw_text="Title: Light Kit for LEGO Marvel Daily Bugle 76178\nPrice: £40", buy_price_gbp=40, avg_sold_price_gbp=60,
                    net_profit_gbp=8, net_roi_pct=20, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4, qualified=False, buy_url=SMYTHS))
        db.commit()
    engine = MarketResearchEngine(test_settings, genai_client=Model({**SHELF, "category": "lego", "title": LEGO, "brand": "LEGO", "buy_price_gbp": 40.0}))
    done, words = asyncio.run(reanalyze_deal(engine, app.state.session_factory, test_settings, "kit"))
    assert not done and asked == [] and "things made for a LEGO set are not priced here" in words.replace("Things", "things")


@pytest.mark.parametrize("post", ["LEGO Orient Express £250 will look great in a display cabinet https://www.smythstoys.com/x", "Title: LEGO Ideas Orient Express\nPrice: £250\nDescription: Batteries for the LEGO set are not included"])
def test_a_set_whose_number_is_only_on_its_photo_is_priced_whatever_else_the_post_says(app, test_settings, monkeypatch, post):
    done, words, asked = again_from_its_photo(app, test_settings, monkeypatch, post)
    assert done and "£441.00" in words and asked == ["lego 21344"]


@pytest.mark.parametrize("post", ["Title: Light Kit for LEGO Ideas Orient Express\nPrice: £40", "Title: Display Case for LEGO Ideas Orient Express\nPrice: £40", "**Title:** Light Kit for LEGO Ideas Orient Express\nPrice: £40",
                                  "LEGO Orient Express light kit £40 https://www.example.com/p/1", "Display case for LEGO Orient Express £40"])
def test_but_not_what_its_own_title_calls_a_thing_made_for_the_set(app, test_settings, monkeypatch, post):
    done, words, asked = again_from_its_photo(app, test_settings, monkeypatch, post)
    assert not done and asked == []


def again_from_its_photo(app, test_settings, monkeypatch, post):
    """"Re-run research" on a deal whose photo alone shows the set's number: (done, what the user is told, the searches)."""
    title = "LEGO Ideas Orient Express 21344"
    asked = ebay_sells(monkeypatch, lambda _q: sales(title, 440, 441, 442))

    async def photos(*a, **k):
        return [ListingImage(url="https://example.com/1.jpg", data=b"x", mime_type="image/jpeg")]

    async def read(**_k):
        return json.dumps({**SHELF, "category": "lego", "title": title, "brand": "LEGO", "sku": "21344", "buy_price_gbp": 250.0, "search_query": "lego orient express 21344"})

    async def counts(*a, **k):
        return None, None

    monkeypatch.setattr("app.services.research.fetch_listing_images", photos)
    monkeypatch.setattr("app.services.research.fetch_ebay_uk_listing_counts", counts)
    test_settings.ai_web_search_enabled, test_settings.vision_enabled = False, True
    with app.state.session_factory() as db:
        db.add(Deal(id="photo", title="LEGO Orient Express", raw_text=post, image_url="https://example.com/1.jpg", buy_price_gbp=250, avg_sold_price_gbp=400, net_profit_gbp=80, net_roi_pct=20, fee_pct_used=0,
                    fee_amount_gbp=0, shipping_gbp=4, qualified=True, buy_url=SMYTHS))
        db.commit()
    engine = MarketResearchEngine(test_settings, genai_client=Model())
    monkeypatch.setattr(engine, "_generate_with_images", read)
    done, words = asyncio.run(reanalyze_deal(engine, app.state.session_factory, test_settings, "photo"))
    return done, words, asked
