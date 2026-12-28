"""A post that says there is nothing to buy tells nothing, costs nothing and hides nothing: the next one that says "in stock" is the news.
Until 27 Dec "Status: Sold Out" was priced and told as a deal, and the real restock three hours later was a repeat."""

import asyncio
import contextlib
import random
import re
import time
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select

from app.main import create_app
from app.models import SeenLead, WatchItem
from app.routers.ingest import handle_payload
from app.schemas import EmbedFieldPayload
from app.services import fast_price, stock_words
from app.services.normalizer import flatten_payload
from app.services.raffles import draw_is_over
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


@pytest.fixture(autouse=True)
def just_after_christmas(monkeypatch):
    """"4 January" is next week, whenever these tests run."""
    monkeypatch.setattr(stock_words, "date", type("Day", (date,), {"today": classmethod(lambda cls: date(2026, 12, 27))}))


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


def editions(feed, monkeypatch):
    """The notices of limited editions that go out."""
    told = []

    async def notify(hit):
        told.append(hit.title)
        return True

    monkeypatch.setattr(feed.pool.new_release, "notify", notify)
    return told


@pytest.mark.parametrize("name, price, told", [("Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", "£59.99", True), (BOX, "£79.99", False)])
def test_an_announced_edition_is_a_notice_of_its_own(feed, spent, monkeypatch, name, price, told):  # noqa: F811
    heard = editions(feed, monkeypatch)
    feed(post(name, "https://hmv.com/store/film/dune-2", about="Coming soon", channel="hmv-monitor", Price=price), sold=())
    assert feed.answer["reason"] == ("announced" if told else "sold_out") and bool(heard) == told and not spent  # and without a search


# ---- what the independent review of 27 Dec found: every one of these was thrown away, under an offer that could be bought

BASKET = "[ATC](https://www.smythstoys.com/basket/add/246813)"
REVIEWED = [said(about=line) for line in (
    "This won't be in stock for long!", "It's not in stock very often", "Not in stock at Amazon", "Out of stock since Black Friday, just restocked", "Sold out for weeks, finally restocked", "Out of stock for months, now back",
    "Sold out - now restocked", "Sold out and back again", "Sold out, limited stock back", "Not available", "Update coming soon", "Unavailable online, found at my local Smyths", "Says out of stock until you add your postcode",
    "Showing sold out on the website, works in the app", "Pre-orders are now closed. Out today", "Our pre-orders are now closed. On general release from today", "EDIT: sold out\nEDIT 2: 20 more left",
    "EDIT: sold out\nEDIT 2: loads back at 11:40", "EDIT: sold out\nEDIT 2: still there", "EDIT: sold out\nEDIT 2: not sold out after all", "EDIT: sold out\nEDIT 2: No longer sold out", "EDIT: sold out\nEDIT 2: it's back!",
    "EDIT: sold out\nEDIT 2: Argos has it for £82", "EDIT: sold out\nBack in stock now")] + [said(name, value) for name, value in (
        ("Sizes", f"S: OOS | M: OOS | L: {BASKET}"), ("UK 7", f"OOS\nUK 8: OOS\nUK 9: {BASKET}"), ("128GB", "Sold out\n256GB: Sold out\n512GB: £79.99"), ("Sizes", "S - sold out, M - sold out, L, XL"), ("UK 6", "OOS\nUK 7: OOS\nUK 8: Restocked"),
        ("Update", "Sold out\nStatus: In stock\nStock: 12"), ("Size", "O/S"), ("Retail Price", "Not available"), ("Label", "Coming soon"), ("Sold Out", "❌"), ("Sold out", "N"), ("Amazon", "[sold out](https://www.amazon.co.uk/dp/B0F2J7QK9M)"),
        ("Online", "❌\nIn stock at: 14 stores"), ("Stock", "0 (online), 14 (in store)"), ("Website", "Sold out\nApp: Live"), ("Online", "❌\nStores: Leeds 5, Hull 2"), ("Stock", "No, only in store"),
        ("Stock", "0\nAvailability: Available to back order"), ("Status", f"Sold Out\nPre-order: {BASKET}"))] + [
    said(about="Digital is sold out", title="PS5 Slim Console Disc / Digital"), said(about="ETB sold out", title="Pokemon Prismatic Evolutions ETB & Booster Bundle"), said(title="Carhartt Watch Beanie O/S"),
    said(title="Nothing Left To Lose (Vinyl)"), said(title="Status Quo - Sold Out (Vinyl LP)"), said(title="It's All Gone (Hardback)"), said(title=f"{BOX} - sold out online")]


@pytest.mark.parametrize("payload", REVIEWED, ids=lambda p: " ".join([p.embeds[0].title[-14:], p.embeds[0].description, *(f"{f.name}: {f.value}" for f in p.embeds[0].fields if f.name != "Price")])[:70])
def test_what_the_review_found_can_be_bought(payload):
    assert not none_left(words_of(payload))


@pytest.mark.parametrize("text, gone", [
    (f"{BOX} £79.99\nAmazon https://www.amazon.co.uk/dp/B0F2J7QK9M - sold out\nArgos {ARGOS}", False), (f"{BOX} £79.99 at Argos, ETB sold out {ARGOS}", False), (f"{BOX} £79.99 in Argos stores, sold out online {ARGOS}", False),
    (f"PS5 Slim £389 at Argos, Pro is sold out {ARGOS}", False), (f"Sony XM5 Black £199, Silver sold out {ARGOS}", False), (f"Won't be in stock long\n{BOX} £79.99\n{ARGOS}", False),
    (f"{BOX} sold out £79.99 {ARGOS}", True), (f"{BOX} £79.99 sold out {ARGOS}", True), (f"Restocked at 9, sold out now\n{BOX} £79.99\n{ARGOS}", True)])
def test_somebody_typed_it(text, gone):
    assert says_none_left(text) == gone


@pytest.mark.parametrize("name, value", [
    ("Status", "O/S"), ("Sold Out", "✅"), ("Status", "Sold Out\nPre-order: Closed"), ("Stock", "0\nRelease Date: 14 March 2019"), ("Stock", "0 (last seen 3 January)"), ("Stock", "0 (next delivery: 250 units, due 11 January)"),
    ("Status", "Sold Out\nLast restocked: 3 days ago"), ("Stores", "Leeds 🔴 none\nAll other stores 🔴 none\nOnline: 🔴 none"), ("Website", "Sold out")])
def test_and_these_are_still_gone(name, value):
    assert none_left(words_of(said(name, value))) and not says_on_sale(words_of(said(name, value)))


def test_a_day_of_release_to_come_is_a_pre_order():
    for day, gone in {"14 March 2027": False, "14 March 2026": True, "14 March": False, "2027-01-04": False, "2026-11-03": True, "04/01/2027": False, "03/11/2026": True, "3 November": True, "26 December": True}.items():
        assert says_none_left(words_of(said("Stock", f"0\nRelease Date: {day}"))) == gone, day
    assert not none_left(words_of(said("Status", "Coming soon\nDrop time: Friday 10am")))


@pytest.mark.parametrize("payload, there", [
    (said(about="In stock - over 100 left"), True), (said(about="In stock over at John Lewis"), True), (said("In stock at", "14 stores"), True), (said("Last chance", "in stock now"), True), (said(about="In stock - yesterday's price"), True),
    (said(about="Edit 17:30 - went back for more and the shelf has been cleared"), False), (said(about="Edit 17:30 - it went back in stock"), True), (said("In stock at", "09:02"), False), (said("Last seen in stock", "2 days ago"), False), (said(about="In stock yesterday"), False), (said(about="Add to basket disabled"), False)])
def test_in_stock_beside_other_words(payload, there):
    assert says_on_sale(words_of(payload)) == there


@pytest.mark.parametrize("fields", [{"Status": "Coming soon"}, {"Status": "Coming soon", "Stock": "0"}, {"Stock": "0", "Status": "Coming soon"}])
def test_an_announced_edition_does_not_hide_the_day_it_is_there(feed, monkeypatch, fields):  # noqa: F811
    told = editions(feed, monkeypatch)
    edition = "Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", "https://hmv.com/store/film/dune-2"
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", **fields), sold=())
    assert len(told) == 1
    feed(post(*edition, channel="other-monitor", Price="£59.99", **fields), sold=())
    assert len(told) == 1 and feed.answer["reason"] == "duplicate_24h"
    feed.later(3)
    for _ in range(2):
        feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="In stock", Stock="12"), sold=())
        assert len(told) == 2  # and once


def test_who_had_the_restock_on_the_watch_list_hears_it_once(feed, monkeypatch):  # noqa: F811
    """The announcement does not count, an alert since then does."""
    from app.models import SentAlert

    told, url = editions(feed, monkeypatch), "https://hmv.com/store/film/dune-2"
    edition = "Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", url
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="Coming soon"), sold=())
    with feed.sessions() as db:
        db.add(SentAlert(user_id=1, shelf="watchlist", title="WATCHLIST HIT", body="", links_json="[]", items_json="[]", product_title=edition[0], product_url=url, reached=True, sent_at=datetime.now(timezone.utc)))
        db.commit()
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="In stock"), sold=())
    assert len(told) == 1


@pytest.mark.parametrize("over", ["Raffle now closed", "The ballot has ended", "Register your interest to be told when it is back"])
def test_a_draw_that_is_over_is_no_offer(feed, spent, watched, over):  # noqa: F811
    watched.entry()
    gone = post(BOX, ARGOS, about=over, channel="uk-restocks", Price="£79.99", Status="Sold Out")
    assert not feed(gone, sold=BOX_WINS) and feed.answer["reason"] == "sold_out" and not spent and not watched(gone)
    assert kinds(feed(stock(), sold=BOX_WINS)) == ["deal"]


def test_our_own_shop_watchers_are_not_asked(feed):  # noqa: F811
    """They know what a shop has: words in a listing ("Sold out" in the name of a tour) are not about its stock."""
    from app.services.shop_list import SHOP_GUILD, SHOPS, shop_channel

    listing = post(BOX, ARGOS, about="Sold out", channel=shop_channel(SHOPS[0].name, "restock"), Price="£79.99")
    assert says_none_left(words_of(listing))
    feed(listing.model_copy(update={"guild_name": SHOP_GUILD}), sold=BOX_WINS)
    assert feed.answer.get("reason") != "sold_out"


# ---- and what the second reader found, after the first list was mended

TITLES = [f"{BOX} £45 @ Smyths (Argos OOS)", f"{BOX} £45 @ Smyths (Argos.co.uk sold out)", f"{BOX} £45 @ Smyths - Argos out of stock", f"{BOX} £45 @ Smyths | Argos & Currys sold out", "Nintendo Switch OLED £259 (white sold out)", "Adidas Samba £45 (UK 9 sold out)",
          "Barbour jacket £89, size M sold out", "PS5 Pro £599 @ Smyths (bundle sold out)", f"{BOX} £45 (delivery out of stock, C&C ok)", f"{BOX} £45 instore (online OOS)", f"{BOX} £45 instore (website out of stock)", f"{BOX} no longer out of stock",
          f"{BOX} £45 hasn't sold out", f"{BOX} £45 isn't sold out", f"{BOX} - about to be sold out", f"{BOX} £45 was sold out for weeks", f"{BOX} £45, first batch sold out, more added", f"{BOX} £45 @ Amazon.de (UK sold out)", f"{BOX} £45 Used (new sold out)",
          f"Sold out in UK, ships from Amazon.de: {BOX}"]
TYPED = [f"{BOX} £79.99 {line}" for line in (
    f"no longer sold out {ARGOS}", f"still hasn't sold out {ARGOS}", f"{ARGOS} thought these sold out", f"at Smyths, Leeds has 6 left, Hull sold out {SMYTHS}", f"in Argos Leeds, 3 left. York sold out {ARGOS}", f"instore at Smyths. No stock online {SMYTHS}",
    f"in Smyths Leeds. No stock online {SMYTHS}", f"and Booster Bundle £24.99 {ARGOS}\nEdit: Booster Bundle sold out", f"C&C only, delivery OOS {ARGOS}", f"{ARGOS} surely about to be sold out")] + [
    f"I can't believe this hasn't sold out {ARGOS} £45", f"No longer out of stock {ARGOS}", f"Be quick, gonna be sold out {ARGOS}", f"Is it OOS already? {ARGOS} £45", f"US sold out, UK live {ARGOS}", f"Digital sold out, disc live {ARGOS}", f"shows OOS, add it anyway {ARGOS}",
    "Tesco Leeds 6 left, Tesco Hull sold out. LEGO castle £30", f"Nike hoodie £20 sizes S M L XL {ARGOS}\nEdit: XL sold out", f"Adidas Samba £45 UK 7, 8, 9 {ARGOS}\nUK 7 sold out", f"Prismatic ETB, bundle and tin all live {ARGOS}\nTin sold out"]
FIELDS = [("Online", f"❌\n{name}: ✅") for name in ("Instore", "Reserve & Collect", "Click+Collect", "Collect in store", "Local stores", "Store pickup", "Same Day Collection", "Fast Track Collection", "Nearby stores")] + [
    ("Online", f"❌\n{rest}") for rest in ("Store availability: 34 stores", "Stores available: 34", "Local stock: 34 stores", "Click & Collect stores: 34", "Location: Tesco Extra Slough", "Found at: Tesco Extra Slough", "Note: In store only")] + [
    ("Online Status", "Out of stock\nIn-Store Status: Available"), ("Online stock", "0\nIn-store stock: 34"), ("Status", "Out of stock\nInstore: ✅"), ("Status", "OOS online\nStores: Leeds, York"), ("Status", "Restocked\nOut of stock since: 12 Dec 2026"),
    ("Type", "RESTOCK\nWent OOS: 2 hours ago"), ("Availability", "In stock from 3 sellers\nAmazon: Currently unavailable"), ("Smyths", "OOS\nBuy Box: £49.99 (FBA)"), ("Is sold out", "false"), ("Item sold out?", "No"), ("Currently sold out", "No")]
LINES = [("No stock online.", "Tefal pan £10 instore @ Smyths"), ("Found in Tesco Extra. Out of stock online.", BOX), ("L sold out", "Nike Hoodie (S, M, L, XL)"), ("Tin sold out.", "Pokemon ETB, Booster Bundle, Tin from £20"), ("LEGO City 60401 sold out", "LEGO City 60400 £12, LEGO City 60401 £15")]


@pytest.mark.parametrize("text", [words_of(said(title=t)) for t in TITLES] + TYPED + [words_of(said(*f)) for f in FIELDS] + [words_of(said(about=line, title=title)) for line, title in LINES],
                         ids=[*TITLES, *(t[:60] for t in TYPED), *(f"{n}: {v}" for n, v in FIELDS), *(line for line, _ in LINES)])
def test_what_the_second_reader_found_can_be_bought(text):
    assert not none_left(text)


@pytest.mark.parametrize("text", [words_of(said("Status", s)) for s in ("Expired", "Ended", "Gone", "Not yet available", "Awaiting stock", "Notify me", "Email when in stock")] + [
    words_of(said(*f)) for f in (("Availability", "Discontinued"), ("Stock level", "Out"), ("Availability", "Out of stock online and in store"), ("Sizes", "No sizes available"), ("Sizes", "UK 6: 0\nUK 7: 0\nUK 8: 0"), ("Online", "0\nIn store: 0"), ("Online", "Out of stock\nShops: Out of stock in all shops"))] + [
    words_of(said(about=line)) for line in ("Sorry, we're out of stock.", "This item is out of stock online and in all stores.", "We have sold out of this item.", "All stock has now gone.", "Went out of stock at 14:32", "Product has gone out of stock after 12 minutes",
                                            "edit: gone", "Update: gone", "EDIT: Expired", "Not in stock yet", "all sold out lads")] + [
    words_of(said(title=f"[EXPIRED] {BOX}")), f"{BOX} £79.99 {ARGOS} sold out", f"{BOX} £79.99 {ARGOS} OOS", f"all sold out lads\n{BOX} £79.99 {ARGOS}", f"Expired {ARGOS}"])
def test_and_what_the_second_reader_missed_is_gone(text):
    assert none_left(text)


@pytest.mark.parametrize("text", [
    words_of(said("ATC", "\n[UK 5](https://www.smythstoys.com/basket/add/5)\n[UK 6](https://www.smythstoys.com/basket/add/6)\nUK 7 - OOS\nUK 8 - OOS")), words_of(said("Inventory", "0\nInventory policy: continue selling when out of stock")),
    words_of(said("Stock", "0\nCheckout: open, ships 9 Feb")), words_of(said(title='"Out of Stock" Slogan Tee - Washed Black')), words_of(said(about="10:00 live\n10:03 sold out\n10:41 live again, whole boxes only")),
    words_of(said("Just sold out", "M\nStill available: S, L, XL")), words_of(said("Status", "Sold out\nStill available: S, L, XL")), f"{BOX} £79.99 {ARGOS}\nedit: gone\nedit: back!", f"{BOX} £79.99 {ARGOS}\nedit: gone, but Smyths has it"])
def test_what_the_third_exam_found_can_be_bought(text):
    assert not none_left(text)


@pytest.mark.parametrize("text", [words_of(said(*f)) for f in (
    ("Copies left", "0"), ("Units left", "0"), ("In stock", "0 of 3"), ("Online", "❌\nIn store: ❌ (all branches)"), ("Status", "Sold Out Online\nStores: no stores hold stock"), ("Product state", "Discontinued, no longer available to buy"),
    ("Buy box", "Currently unavailable. We don't know when or if this item will be back in stock."), ("Button text", '"Add to cart" → "Sold out"'), ("Stock status", "Awaiting stock, cannot be ordered at present"), ("Availability", "This product is no longer sold online or in store"))] + [
    f"{BOX} was £85, now completely sold out in all sizes {ARGOS}", f"{BOX} £79.99 {ARGOS}\nedit: gone\nedit: back!\nedit: and gone again", words_of(said(about="Live at £79.99!\nEDIT: aaand it's gone. Can't be added at any price."))])
def test_and_what_it_found_gone(text):
    assert none_left(text) and not says_on_sale(text)


def test_nothing_in_stock_is_not_in_stock():
    assert not says_on_sale(words_of(said("Availability", "0 in stock for delivery, 0 in stock for collection"))) and says_on_sale(words_of(said("Availability", "10 in stock")))


@pytest.mark.parametrize("line, over", [
    ("Raffle now closed", True), ("The ballot has ended", True), ("Entries closed", True), ("Winners have been drawn", True), ("Register your interest to be told when it is back in stock", True),
    ("Enter the ballot. Winners announced Friday 2 January", False), ("Enter the raffle by 5pm. Winners picked at random.", False), ("Raffle open. Winner drawn at 8pm live.", False), ("Enter the ballot. Winners notified by email", False), ("Raffle entry: over 18s only", False),
    ("Enter the ballot, entries over 5000 so far", False), ("Previous ballot now closed. New ballot open until 5pm, enter now", False), ("Register your interest by 5pm and you'll be told by email if you've won", False), ("Register your interest to be notified if you are selected", False)])
def test_whether_a_draw_is_over(line, over):
    assert draw_is_over(line) == over


@pytest.mark.parametrize("fields", [{"Stock": "0"}, {"Status": "Coming soon"}, {"Status": "Out of stock"}])
@pytest.mark.parametrize("line", ["Enter the ballot. Winners announced Friday 2 January", "Enter the raffle by 5pm. Winners picked at random."])
def test_an_open_draw_without_stock_is_told(feed, line, fields):  # noqa: F811
    assert kinds(feed(ballot(about=line, **fields), sold=LEGO_NEARLY)) == ["raffle"]


def test_a_restart_does_not_forget_that_it_was_only_announced(feed, monkeypatch, tmp_path):  # noqa: F811
    told, release = editions(feed, monkeypatch), feed.pool.new_release
    monkeypatch.setattr(release, "path", tmp_path / "limited_notices.json")
    edition = "Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", "https://hmv.com/store/film/dune-2"
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="Coming soon"), sold=())
    release._limited = release._load()
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="In stock"), sold=())
    assert len(told) == 2


def test_an_announced_edition_costs_one_search_and_only_when_it_is_there(feed, spent, monkeypatch):  # noqa: F811
    editions(feed, monkeypatch)
    edition = "Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", "https://hmv.com/store/film/dune-2"
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="Coming soon"), sold=())
    assert not spent
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="In stock"), sold=())
    feed(post(*edition, channel="hmv-monitor", Price="£59.99", Status="In stock"), sold=())
    assert len(spent) == 1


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
    ("Expected back in stock 4 January", "Expected back in stock 4 January"), ("Restocking tomorrow at 9am", "Restocking tomorrow at 9am"), ("Next delivery due 4 January", "Next delivery due 4 January"), ("Going live again at 10am tomorrow", "Going live again at 10am tomorrow"),
    ("Went live at 9am", ""), ("Released 12 March 2025", ""), ("Release date: 12 March 2025", ""), ("Free returns within 30 days", ""), ("Restock detected at 14:32", ""), ("Delivery expected in 3 days", ""), ("Sold out Friday, not coming back", ""),
    ("Next drop Friday 10am", "Next drop Friday 10am"), ("ETA: 5 January", "ETA: 5 January"), ("More stock on 5 January", "More stock on 5 January"), ("Expected back 5 January", "Expected back 5 January"),
    ("Customer service available 9am to 5pm", ""), ("Support available 24/7", ""), ("Collection available within 2 hours", ""), ("Trade in available from 1 January", ""), ("Black version releases 5 January", ""), ("Film release 5 January", ""),
    ("Price drop Friday 10am", ""), ("Back in stock 26 December", ""), ("Restock date: 2026-12-26", ""), ("Release date: 3 November", ""), ("Release date: 03/11/2026", ""), ("Date first available: 12 December", ""),
    ("Sold out", ""), ("Back in stock soon", ""), ("Sold out in 10 minutes on Friday", ""), ("Coming soon for £12.50", "")])
def test_when_it_comes_back(line, when):
    assert comes_back(words_of(said(about=line))) == when


@pytest.mark.parametrize("name, value", [("Back in stock", "Friday 10am"), ("Restock date", "4 January"), ("Expected", "4 January 10am")])
def test_a_field_that_says_when(name, value):
    assert comes_back(words_of(said(name, value))) == f"{name}: {value}"


def reading_time(text):
    """Processor time, not the clock: a busy machine must not make a test fail."""
    started = time.process_time()
    says_on_sale(text), none_left(text), comes_back(text)
    return time.process_time() - started


def assert_read_quickly(text):
    """No long post holds the app up, and twice the text takes about twice the time (a runaway pattern takes four times)."""
    whole = half = float("inf")
    for _ in range(5):  # the best of a few, only where the first look is in doubt
        whole, half = min(whole, reading_time(text)), min(half, reading_time(text[:len(text) // 2]))
        if whole < 0.1 or whole < 3 and whole < 3 * half:
            return
    raise AssertionError(f"{text[:30]!r}: {whole:.2f} s, half of it {half:.2f} s")


def test_long_posts_are_read_quickly():
    for text in ("sold out " * 6000, "sold out\n" * 6000, "sold out, " * 5000, "Status: " * 7000, "Status: sold out → " * 3000, "→" * 50000, "Stock:" + " " * 50000 + "x", "~~a" * 15000, "<:a:" * 12000, "£1 sold out " * 4000,
                 "£1 sold out £2\n" * 3000, "back in stock Friday " * 2500, "£" + "1," * 25000, "[Embed 2]\nTitle: a\nsold out\n" * 1500, "Title: " + "sold out a " * 4000, "sold out at " + "https://a.co/ " * 4000,
                 "_*" * 25000 + "Status: OOS", "coming soon " * 4000, "Status: " + "❌" * 23900 + "x", "Status: " + "→" * 23900 + "x", "Status: " + " \t" * 11900 + "x",
                 "Stock by size: " + "S: 0 | " * 3000, "UK 7: ❌\n" * 2500, "EDIT 2: sold out\n" * 1400, "changed from a to b " * 1200):
        assert_read_quickly(text[:24000])  # the most that a post comes in with


def test_a_runaway_pattern_would_be_noticed(monkeypatch):
    """With a pattern that takes eight times the time for twice the text. One that takes four times lay so near the limit of three that a busy machine let it through."""
    slow = re.compile(r"[a-z ]+[a-z ]+x")  # tried again from every letter, at every length
    monkeypatch.setitem(globals(), "none_left", lambda text: slow.search(text))
    with pytest.raises(AssertionError, match="half of it"):
        assert_read_quickly("sold out " * 110)


@pytest.mark.parametrize("seconds, noticed", [(lambda n: 0.2 * (n / 9000) ** 2, True), (lambda n: 0.2 * n / 9000, False), (lambda n: 0.05 * (n / 9000) ** 2, False), (lambda n: 4 * n / 9000, True)])
def test_what_counts_as_a_runaway(monkeypatch, seconds, noticed):
    """The rule itself, with times that no machine changes: four times the time for twice the text is noticed, twice is not, unless it takes seconds."""
    monkeypatch.setitem(globals(), "reading_time", lambda text: seconds(len(text)))
    with pytest.raises(AssertionError, match="half of it") if noticed else contextlib.nullcontext():
        assert_read_quickly("sold out " * 1000)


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


def test_what_is_not_there_yet_has_no_basket_link(watched):
    watched.entry()
    hit, = watched(stock(VAULT, Status="Restock", Links=CART))
    assert hit.cart_url  # the link is one that is used
    hit, = watched(stock(VAULT, Status="Sold Out", Note="Back in stock Friday 10am", Links=CART))
    assert hit.later and not hit.cart_url


def test_what_is_not_there_yet_is_no_hit_on_the_page(feed, watched):  # noqa: F811
    """/watchlist offers the latest hit with a Buy button."""
    watched.entry()
    assert len(watched(stock(Status="Sold Out", Note="Back in stock Friday 10am"))) == 1
    with feed.sessions() as db:
        row, = db.execute(select(WatchItem)).scalars()
        assert not row.hits and not row.last_hit_url


def test_what_is_not_there_yet_is_told_every_third_day_at_most(feed, watched, monkeypatch):  # noqa: F811
    from app.services import watchlist

    watched.entry()
    soon, now = stock(Status="Sold Out", Note="Back in stock Friday 10am"), time.time()
    heard = []
    for hours in (0, 13, 26, 60, 73):
        monkeypatch.setattr(watchlist.time, "time", lambda: now + hours * 3600)
        heard.append(len(watched(soon)))
    assert heard == [1, 0, 0, 0, 1]


def test_what_is_not_there_yet_is_not_noted_as_told(feed, monkeypatch):  # noqa: F811
    from app.services import drop_items
    from app.services.watchlist import WatchHit

    noted, links = [], []

    async def send(*a, **k):
        links.append([name for name, url in k["links"] if url == ARGOS])
        return True

    monkeypatch.setattr("app.main.send_user_alert", send)
    monkeypatch.setattr(drop_items, "told_page", lambda sessions, about, user_id: noted.append(about))
    hit = WatchHit(1, 1, "prismatic", None, BOX, 79.99, None, ARGOS, "Argos", "uk-restocks", later="Back in stock Friday 10am")
    assert asyncio.run(feed.app.state.watchlist.notify(hit)) and not noted
    assert asyncio.run(feed.app.state.watchlist.notify(replace(hit, later=""))) and len(noted) == 1
    assert links == [["Open shop page"], ["Buy"]]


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
