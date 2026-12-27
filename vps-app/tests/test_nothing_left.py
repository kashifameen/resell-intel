"""A post that says there is nothing to buy tells nothing, costs nothing and hides nothing: the next one that says "in stock" is the news.
Until 27 Dec "Status: Sold Out" was priced and told as a deal, and the real restock three hours later was a repeat."""

import asyncio
import random
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.main import create_app
from app.models import SeenLead, WatchItem
from app.routers.ingest import handle_payload
from app.schemas import EmbedFieldPayload
from app.services import fast_price
from app.services.normalizer import flatten_payload
from app.services.stock_words import comes_back, none_left, says_none_left, says_on_sale
from app.services.watchlist import hit_alert
from test_draws_told_once import (ARGOS, BOX_LOSES, BOX_WINS, CART, CURRYS, JOHN_LEWIS, LEGO, LEGO_NEARLY, LEGO_WINS, SMYTHS, SONY, SONY_WINS, VAULT, ballot, feed, feeding, invite, kinds,  # noqa: F401
                                  options, stock)
from test_invites import BOX, post

# What monitors and people write under a product that is gone
GONE = [("Status", s) for s in ("Out of stock", "Out-of-Stock", "OutOfStock", "Sold Out", "**SOLD OUT**", "OOS", "Unavailable", "No longer available", "❌", "🔴 Out of stock", "In Stock → Sold Out", "~~In stock~~ Out of stock")] + [
    ("Stock", s) for s in ("0", "**0**", "0 units", "0 left", "None", "No", "❌", "🔴", "No stock", "12 → 0", "12 --> 0")] + [
    ("Stock Level", "0"), ("Stock Status", "Out of Stock"), ("Availability", "Out of stock"), ("Availability", "Not available"), ("Available", "No"), ("In stock", "False"), ("In Stock", "0"), ("Variants in stock", "NONE"),
    ("Online stock", "0"), ("Quantity available", "0"), ("Type", "Sold Out"), ("Sizes", "OOS"), ("Price ", "£49.99 (sold out)"),
    # as machines write it
    ("stock_status", "out_of_stock"), ("Status", "SOLD_OUT"), ("Event", "WENT_OOS"), ("in_stock", "false"), ("out_of_stock", "true"), ("quantity", "0"), ("purchasable", "no"), ("Availability", "https://schema.org/SoldOut"),
    ("Change", "In Stock ➡️ Out of Stock"), ("Stock", "Low stock ➜ Sold out"), ("Button", 'changed from "Add to basket" to "Sold out"'), ("Remaining", "0"), ("New status", "Out of stock"), ("Available sizes", "None"),
    # every size or shop
    ("Stock by size", "S: 0 | M: 0 | L: 0"), ("Sizes", "UK 6 - sold out\nUK 7 - sold out"), ("Stores", "Leeds 🔴 none\nBristol 🔴 none"), ("Stock", "50ml: Out of stock\n100ml: Out of stock"), ("Stock", "Croydon nil, Reading nil"),
    ("UK 7", "❌\nUK 8: ❌\nUK 9: ❌"), ("Status", "Sold Out (was: In Stock)"), ("Total available", "0"), ("Links", "Shop\n- Add to basket\n+ Sold out"), ("Home delivery", "❌\nClick & Collect: ❌")]
GONE_IN_WORDS = [
    "Sold out", "This item is now sold out.", "This product is currently out of stock.", "Sorry, sold out!", "Out of stock at the moment, sadly", "It's sold out", "Item is no longer available", "None left", "No stock left",
    "Gone OOS already", "EDIT: Now OOS", "Edit: sold out", "Sold out until further notice", "Out of stock, expected Friday", "Sold out at Smyths", "Out of stock on the Smyths website", f"{BOX} is sold out", "Coming soon",
    "Back in stock soon", "Will be back in stock tomorrow at 9am", "Great price. Sold out now",
    "Was £25 at Smyths, sold out now", "Our pre-order allocation of this edition has now sold out.", "Not available to order", "Now showing \"Out of stock\" for both colours", "Sold out about 10 mins ago", "They've run out",
    "EDIT: OOS\nEDIT 2: back in stock\nEDIT 3: sold out again", "Back in stock at last!\nEdit: and it's sold out again", "Update 14:20 - they've run out, none left", "EDIT (mod): Item is no longer in stock",
    "Sorry, we've sold out of this one!", "Every size out of stock as of 9.40", "Out of stock - email me when available", "Sorry, this edition has now sold out and will not be reprinted.", "This set has retired and is no longer available to buy.",
    "No longer available for pre-order.", "Temporarily out of stock. Add to cart disabled.", "Instock ended. Currently OOS.", "Stock depleted.", "Don't bother clicking, all sold out now", "Nothing left", "It's been removed from sale",
    "EDIT 11am: back in stock!\nEDIT 11:25am: and it's out of stock again"]
# The same words about another thing, another shop or another time: each under a deal that anybody can buy
STILL_THERE = [("Stock", s) for s in ("1+", "🟢", "✅", "Low", "Very low", "Limited", "0 - 3 Months - 4", "0-3 Months", "0.5 kg - 4", "0 → 12", "0 -> 12", "0 --> 5")] + [
    ("Status", s) for s in ("Out of stock → In stock", "Sold Out -> Available", "~~Out of stock~~ In stock", "🟢", "Live")] + [
    ("Availability", "In stock at **2** stores"), ("Availability", "Limited stock"), ("Type", "Stock Change (30-->33)"), ("Variants in stock", "1.5-2 Yrs"), ("Sold", "0"), ("Discount", "0%"), ("Confirmed Stock", "0"),
    ("Click & Collect", "Out of stock"), ("Home delivery", "Not available"), ("Trade-in", "Unavailable"), ("Argos", "sold out"), ("Links", "[Sold out?](https://x.co.uk)"), ("Footer", "Out of stock alerts"),
    ("sold_out", "false"), ("Stock by size", "S: 0 | M: 3 | L: 0"), ("Sizes", "UK 6 - sold out\nUK 7 - 2 left"), ("Online", "❌\nStores with stock: 9 of 187"), ("Online", "❌\nStores with stock: 3 (Leeds, York, Hull)"), ("Update", "RESTOCK: OOS ➡️ IS"), ("Home delivery", "❌\nClick & Collect: ✅"), ("Reviews", "0\nQuestions: 0")]
STILL_THERE_IN_WORDS = [
    # the first three are the ones found in real posts, reworded
    "Last week's offer, which quickly sold out, so don't wait", "It goes out of stock quite often", "It's usually either out of stock or no bargain",
    "Sold out everywhere, grab it here", "Sold out elsewhere", "Was out of stock for weeks", "Almost sold out", "Will be sold out in minutes", "Expect this to be sold out soon", "The first pressing sold out in hours",
    "The sold out UK tour comes to vinyl", "Black is sold out", "Size 9 sold out", "Some sizes sold out", "Sold out online but available in store", "Out of stock online, try your local store", "Out of stock at Argos and Currys",
    "Amazon is out of stock", "Everyone else is out of stock", "If out of stock, keep checking", "Once sold out, it will not be restocked", "Buy one before it's sold out", "Sold out? Check the other listing",
    "Temporarily out of stock. Order now and we'll deliver when available.", "Out of stock, available to back-order", "Pre-order now, coming soon", "Pre-order. Not in stock until 4 March", "Notify me when back in stock",
    "Delivery is unavailable to Northern Ireland", "Gift wrap not available", "More colours coming soon", "No stock photos, real pictures", "Back in stock after being sold out", "RRP £59.99, sold out at Argos, £80 on eBay",
    "EDIT: gone out of stock\nEDIT 2: they've added more, available again", "Edit: Pink sold out", "Sold out at noon. Edit: back in stock", "Argos, sold out now", "Plenty in store. Not available online.", "If this is ever sold out again, tell me"]


def said(name="", value="", *, about="", title=BOX, **fields):
    """A monitor's post at Smyths that says nothing else of its stock."""
    out = post(title, SMYTHS, about=about, channel="uk-restocks", Price="£79.99", **fields)
    if name:
        out.embeds[0].fields.append(EmbedFieldPayload(name=name, value=value))
    return out


def words_of(payload):
    return flatten_payload(payload)[0]


@pytest.mark.parametrize("name, value", GONE)
def test_a_field_that_says_it_is_gone(name, value):
    text = words_of(said(name, value))
    assert says_none_left(text) and not says_on_sale(text)


@pytest.mark.parametrize("line", GONE_IN_WORDS)
def test_a_sentence_that_says_it_is_gone(line):
    assert says_none_left(words_of(said(about=line)))


@pytest.mark.parametrize("name, value", STILL_THERE)
def test_a_field_that_does_not(name, value):
    assert not none_left(words_of(said(name, value)))


@pytest.mark.parametrize("line", STILL_THERE_IN_WORDS)
def test_a_sentence_about_something_else(line):
    assert not none_left(words_of(said(about=line)))


@pytest.mark.parametrize("title, gone", [
    (f"{BOX} (Sold Out)", True), (f"{BOX} - SOLD OUT", True), (f"[OOS] {BOX}", True), (f"SOLD OUT {BOX}", True), (f"{BOX} is now sold out", True), ("The Sold Out Tour Live Vinyl", False), ("Take That - Sold Out Tour (2LP)", False),
    (f"Previously sold out {BOX}", False), (f"Sold out everywhere! {BOX}", False), (f"{BOX} (sold out at Amazon)", False), (f"{BOX} - usually sold out", False), ("Unavailable (Vinyl LP)", False)])
def test_what_a_title_says(title, gone):
    assert says_none_left(words_of(said(title=title))) == gone


@pytest.mark.parametrize("name, price, told", [("Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", "£59.99", True), (BOX, "£79.99", False)])
def test_an_announced_edition_is_a_notice_of_its_own(feed, spent, name, price, told):  # noqa: F811
    feed(post(name, "https://hmv.com/store/film/dune-2", about="Coming soon", channel="hmv-monitor", Price=price), sold=())
    assert (feed.answer.get("reason") != "sold_out") == told == bool(spent)


def test_a_word_about_before_is_no_word_about_now():
    assert none_left(words_of(said("Old status", "In stock\nNew status: Out of stock"))) and none_left(words_of(said("In stock at", "09:02\nOut of stock at: 09:19\nCurrent: Out of stock")))
    assert none_left(words_of(said("Stock yesterday", "40\nStock today: 0"))) and not none_left(words_of(said("Previous status", "Out of stock")))
    assert says_on_sale(words_of(said("Availability", "https://schema.org/InStock")))
    for line in ("Was in stock for five minutes", "Had 30+ in stock yesterday", "None in stock"):
        assert not says_on_sale(words_of(said(about=line)))


def test_one_colour_of_several():
    assert not none_left(words_of(said(about="Black is sold out", title=SONY))) and none_left(words_of(said(about="Sony WH-1000XM6 Black is sold out", title=SONY)))


def test_a_post_of_several_things():
    first = words_of(said())
    assert not none_left(f"{first}\n[Embed 2]\nTitle: LEGO Titanic 10294\nStatus: Sold out")  # the post is priced by its first
    assert none_left(f"{first}\n[Embed 2]\nStatus: Sold out") and none_left(f"SOLD OUT @everyone\n{first}")
    assert not none_left(f"{BOX} £49.99 - sold out\nLEGO 75192 £499\n{SMYTHS}") and not none_left(f"{BOX} £49.99 {SMYTHS}\nBlack sold out, white £50")
    assert none_left(f"{BOX} £49.99 {SMYTHS}\nEdit: sold out now")


@pytest.mark.parametrize("line, when", [
    ("Back in stock Friday 10am", "Back in stock Friday 10am"), ("Sold out. Back in stock on 4 January at 10:00!", "Back in stock on 4 January at 10:00"), ("Out of stock, expected within 7 days", "Out of stock, expected within 7 days"),
    ("Sold out", ""), ("Back in stock soon", ""), ("Sold out in 10 minutes on Friday", ""), ("Coming soon for £12.50", "")])
def test_when_it_comes_back(line, when):
    assert comes_back(words_of(said(about=line))) == when


def test_long_posts_are_read_quickly():
    started = time.perf_counter()
    for text in ("sold out " * 6000, "sold out\n" * 6000, "sold out, " * 5000, "Status: " * 7000, "Status: sold out → " * 3000, "→" * 50000, "Stock:" + " " * 50000 + "x", "~~a" * 15000, "<:a:" * 12000, "£1 sold out " * 4000,
                 "£1 sold out £2\n" * 3000, "back in stock Friday " * 2500, "£" + "1," * 25000, "[Embed 2]\nTitle: a\nsold out\n" * 1500, "Title: " + "sold out a " * 4000, "sold out at " + "https://a.co/ " * 4000,
                 "_*" * 25000 + "Status: OOS", "coming soon " * 4000, "Status: " + "❌" * 23900 + "x", "Status: " + "→" * 23900 + "x", "Status: " + " \t" * 11900 + "x",
                 "Stock by size: " + "S: 0 | " * 3000, "UK 7: ❌\n" * 2500, "EDIT 2: sold out\n" * 1400, "changed from a to b " * 1200):
        text = text[:24000]  # the most that a post comes in with
        says_on_sale(text), none_left(text), comes_back(text)
    assert time.perf_counter() - started < 4


# ---- through the whole app


def count_lookups(feed, monkeypatch):  # noqa: F811
    """What eBay is asked from here on."""
    asked = []

    async def lookup(query, **k):
        asked.append(query)
        return feed.ebay["answer"]

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", lookup)
    return asked


@pytest.fixture()
def spent(feed, monkeypatch):  # noqa: F811
    return count_lookups(feed, monkeypatch)


@pytest.mark.parametrize("gone", [
    stock(Status="Out of stock"), stock(Status="Sold Out"), stock(Status="Restock", Stock="0"), stock(Status="Restock", **{"Stock Level": "0"}), stock(Status="❌"), stock(Status="Restock", Stock="🔴"), stock(Status="In Stock → Sold Out"),
    stock(Status="Restock", **{"Variants in stock": "NONE"}), stock(Status="Back in stock soon"), stock(Status="Back in stock Friday 10am"), stock(title=f"{BOX} (Sold Out)", Status="Restock"), options(ARGOS, English="OOS", Japanese="OOS"),
    post(BOX, ARGOS, about="Sorry, this item is out of stock", channel="uk-restocks", Price="£79.99")])
def test_it_tells_nothing_costs_nothing_and_hides_nothing(feed, spent, gone):  # noqa: F811
    assert not feed(gone, sold=BOX_WINS) and feed.answer == {"status": "ignored", "reason": "sold_out"}
    assert not spent and not feed.ai.asked and not feed.ai.read
    with feed.sessions() as db:
        assert not db.execute(select(SeenLead)).scalars().all()
    assert feed.pool.stats["ingest_sold_out"] == 1
    feed.later(3)
    assert kinds(feed(stock(channel="other-monitor"), sold=BOX_WINS)) == ["deal"]  # the same page, in stock
    feed.later(1)
    assert not feed(gone, sold=BOX_WINS)  # gone again
    feed.later(1)
    assert not feed(stock(channel="third-monitor"), sold=BOX_WINS) and feed.answer["reason"] == "duplicate_24h"  # and a repeat is still one


def test_the_daily_check_reads_which_words_it_were(feed):  # noqa: F811
    feed(stock(Status="Sold Out"), sold=BOX_WINS)
    row, = feed.pool.blocked.report(day=datetime.now(timezone.utc).strftime("%Y-%m-%d"), reason="sold_out")["posts"]
    assert row["why"] == 'it says "Sold Out"'


@pytest.mark.parametrize("there", [
    stock(Status="Restock"), stock(Status="Restock", Note="Sold out everywhere else"), stock(Status="Out of stock → In stock"), stock(Status="Restock", Stock="0 → 12"), stock(Status="Restock", **{"Click & Collect": "Out of stock"}),
    stock(Status="Pre-order", Stock="0"), stock(Status="Pre-order now, coming soon"), stock(Status="Expected in stock 4 March"), post(BOX, ARGOS, about="It goes out of stock quite often", channel="uk-restocks", Price="£79.99"),
    options(VAULT, English=CART, Japanese="OOS")])
def test_what_can_be_had_is_told_as_before(feed, there):  # noqa: F811
    assert kinds(feed(there, sold=BOX_WINS)) == ["deal"]


@pytest.mark.parametrize("draw, sold", [
    (ballot(Stock="0"), LEGO_WINS), (ballot(Status="Out of stock"), LEGO_WINS), (invite(Stock="0"), BOX_WINS), (invite(Availability="Currently unavailable"), BOX_WINS), (invite(Note="Sold Out"), BOX_WINS)])
def test_a_draw_or_an_invitation_has_no_stock_and_is_told(feed, draw, sold):  # noqa: F811
    assert len(feed(draw, sold=sold)) == 1


def test_an_invitation_to_something_that_is_not_hyped_is_no_sold_out_post(feed):  # noqa: F811
    feed(post(SONY, "https://www.amazon.co.uk/dp/B0F3PT1VBL", channel="uk-restocks", Price="£239.99", Status="Request an invitation", Availability="Currently unavailable"), sold=SONY_WINS)
    assert feed.answer.get("reason") != "sold_out"


def test_no_raffle_after_all_and_nothing_left(feed, monkeypatch):  # noqa: F811
    """The words of a raffle were about something else, and the page is sold out: neither the hourly check nor a price-cut message gets it."""
    left, cut = [], []

    async def not_one(lead, **k):
        return None

    async def price_cut(lead, known=None):
        if lead.kind == "deal":
            cut.append(lead)

    monkeypatch.setattr(feed.pool.raffle_scanner, "process", not_one)
    monkeypatch.setattr(feed.pool, "_leave_for_claude", lambda lead: left.append(lead) if lead.kind == "deal" else None)
    monkeypatch.setattr(feed.pool, "_tell_price_cut", price_cut)
    feed(ballot(Status="Sold Out"), sold=())
    assert not left and not cut
    feed(ballot(url=CURRYS, title=SONY, price="£239.99"), sold=())
    assert len(cut) == 1


# ---- the watch list


@pytest.fixture()
def watched(feed):  # noqa: F811
    """The alerts of the watch list for what comes in: [(kind of words, WatchHit)]."""
    watch, sent = feed.app.state.watchlist, []

    async def notify(hit):
        sent.append(hit)
        return True

    watch.notify = notify

    def entry(**more):
        with feed.sessions() as db:
            db.add(WatchItem(**{"user_id": 1, "kind": "keyword", "term": "prismatic evolutions super", "active": True, **more}))
            db.commit()
        watch.invalidate()

    def run(*posts):
        async def go():
            for p in posts:
                await handle_payload(feed.app, p)
            await asyncio.sleep(0.02)
        before = len(sent)
        asyncio.run(go())
        return sent[before:]

    run.entry = entry
    return run


@pytest.mark.parametrize("gone", [stock(Status="Sold Out"), stock(Status="Restock", Stock="0"), stock(Status="Back in stock soon"), options(ARGOS, English="OOS")])
def test_a_watched_product_that_is_gone_waits_for_the_restock(watched, gone):
    watched.entry()
    assert not watched(gone)
    assert [hit.later for hit in watched(stock())] == [""]  # the twelve hours in which a page is told once have not begun


def test_a_watched_product_that_comes_back_at_a_stated_time_is_told_so(watched):
    watched.entry()
    soon = stock(Status="Sold Out", Note="Back in stock Friday 10am")
    hit, = watched(soon)
    title, body = hit_alert(hit)
    assert title.startswith("NOT IN STOCK YET: prismatic evolutions super") and "Nobody can buy it yet. The post says: Back in stock Friday 10am" in body
    assert hit.quiet and not hit.cart_url and not watched(soon)  # once
    hit, = watched(stock())  # and the real one as loud as ever
    assert not hit.quiet and hit_alert(hit)[0].startswith("WATCHLIST HIT")
    assert not watched(soon, stock())


def test_the_apps_own_entries_only_hear_of_what_is_there(watched):
    watched.entry(source="radar")
    assert not watched(stock(Status="Sold Out", Note="Back in stock Friday 10am")) and len(watched(stock())) == 1


def test_a_target_price_counts_for_what_comes_back_too(watched):
    watched.entry(target_price_gbp=50.0)
    assert not watched(stock(Status="Back in stock Friday 10am")) and len(watched(stock(price="£45.00", Status="Back in stock Friday 10am"))) == 1


@pytest.mark.parametrize("draw", [invite(Availability="Currently unavailable"), ballot(title=BOX, Stock="0")])
def test_a_watched_product_by_draw_or_invitation(watched, draw):
    watched.entry()
    assert [hit.later for hit in watched(draw)] == [""]


# ---- many posts in any order


OFFERS = [(BOX, "£79.99", (ARGOS, SMYTHS, VAULT)), (LEGO, "£299.99", (JOHN_LEWIS, SMYTHS)), (SONY, "£239.99", (CURRYS, ARGOS))]
SOLD = {BOX: (BOX_WINS, BOX_LOSES), LEGO: (LEGO_WINS, LEGO_NEARLY), SONY: (SONY_WINS,)}
THERE = [{}, {}, {"Status": "Restock"}, {"Status": "Restock", "Stock": "12"}, {"Status": "Out of stock → In stock"}, {"Status": "Restock", "Note": "Sold out elsewhere"}, {"Status": "Pre-order", "Stock": "0"},
         {"Status": "Expected in stock 4 March"}]


def random_run(seed, posts=12):
    """[(hours since the post before, the post, what eBay says, whether it says that nothing is left)]"""
    dice, out = random.Random(seed), []
    say = {title: dice.choice(answers) for title, answers in SOLD.items()}
    for n in range(posts):
        title, price, shops = dice.choice(OFFERS[:dice.choice((1, 2, 3))])
        url, channel, kind = dice.choice(shops), dice.choice(("uk-restocks", "other-monitor", "tcg-restock-monitor")), dice.choices(("gone", "there", "draw", "invitation"), (5, 5, 1, 1))[0]
        if kind == "gone":
            fields = dict([dice.choice(GONE)]) if dice.random() < 0.6 else {}
            made = post(title, url, about="" if fields else dice.choice(GONE_IN_WORDS[:11]), channel=channel, **{"Price": price, **fields})
        elif kind == "there":
            made = stock(url, title, dice.choice((price, price, f"£{float(price[1:]) - 10:.2f}")), channel, **dice.choice(THERE))
        else:
            made = ballot(url, title, price, **dice.choice(({}, {"Stock": "0"}))) if kind == "draw" else invite(url, price, title, **dice.choice(({}, {"Availability": "Sold out"})))
        out.append((dice.choice((0, 0.1, 1, 3, 8, 26)), made, say[title], kind == "gone"))
    return out


def told_by(feed, run):  # noqa: F811
    """What each post of the run told: the kind, the product, its shop and its price."""
    return [[(m[0], m[1].title, m[1].buy_url, m[1].buy_price_gbp, m[1].net_profit_gbp) if m[0] == "deal" else m for m in (feed.later(hours), feed(made, sold=sold))[1]] for hours, made, sold, _ in run]


@pytest.mark.parametrize("seed", range(16))
def test_posts_of_what_is_gone_change_nothing_for_the_others(test_settings, tmp_path, monkeypatch, seed):
    """A run of posts tells and costs what it would without those that have nothing to sell."""
    def through_a_new_app(name, posts):
        (tmp_path / name).mkdir()
        cfg = test_settings.model_copy(update={"database_url": f"sqlite:///{tmp_path / name / 'x.db'}", "version_file_path": str(tmp_path / name / "version.json")})
        feed = feeding(create_app(custom_settings=cfg), cfg, monkeypatch)  # noqa: F811
        asked = count_lookups(feed, monkeypatch)
        return told_by(feed, posts), len(asked), feed.ai.asked

    run = random_run(seed)
    without, passed = [], 0
    for hours, made, sold, gone in run:
        passed += hours
        if not gone:
            without.append((passed, made, sold, gone))
            passed = 0
    told, *cost = through_a_new_app("all", run)
    assert any(gone for *_, gone in run) and not any(said for said, (*_, gone) in zip(told, run) if gone)
    assert ([said for said, (*_, gone) in zip(told, run) if not gone], *cost) == through_a_new_app("without", without)
