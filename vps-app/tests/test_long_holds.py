"""The user, 26 Dec: "Make a section called long term holds and then in your report for each item explain why it's worth holding long terms"."""

import asyncio
import copy
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Deal, WatchItem
from app.services import long_holds
from app.services.lego_facts import SetFacts
from app.services.long_holds import FAIR, GOOD, NO, SLOW, UNKNOWN, SOURCES, USUAL, WORST
from app.services.retiring_lego import RetiringLego
from app.services.watchlist import WatchHit
from conftest import login, register_user
from test_past_alerts import ALOY, HOME, NOW, POST, SHOP, checked, me, page_of, phone, posted, watch  # noqa: F401

VENATOR = "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser"
FACTS = {"77037": SetFacts("77037", "Aloy & Varl vs. Shell-Walker & Sawtooth", 2025, 768, "Horizon Adventures", "Horizon Adventures", 2, ["Varl"], []),
         "75367": SetFacts("75367", "Venator-Class Republic Attack Cruiser", 2023, 5381, "Ultimate Collector Series", "Star Wars", 2, [], [["75441", "Venator-Class Attack Cruiser", 2026, 643]])}


@pytest.fixture()
def shelf(app):
    """The app, with two sets that LEGO is about to stop making."""
    app.state.settings.retiring_lego_enabled = True
    app.state.settings.long_term_holds_enabled = True
    app.state.lego_facts._sets = copy.deepcopy(FACTS)
    going(app, "77037", ALOY, 39.99)
    going(app, "75367", VENATOR, 559.99)
    return app


def going(app, number, title, rrp, by_lego=True, days_ago=0, **more):
    seen = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    app.state.retiring_lego._remember([{"number": number, "title": title, "rrp": rrp, **more}], by_lego, seen)


def hold_of(app, number="77037", **more):
    from app.services.worker import get_or_create_runtime_settings

    with app.state.session_factory() as db:
        return app.state.long_holds.report(db, me(app), get_or_create_runtime_settings(db, app.state.settings, me(app)), number, **more)


def priced(app, number="77037", *, buys=23.99, sells=25.77, deal_id="aloy", **more):
    title = ALOY if number == "77037" else VENATOR
    checked(app, deal_id, title=title, buy_price_gbp=buys, avg_sold_price_gbp=sells, value_market_gbp=sells, value_low_gbp=sells * 0.93, **more)
    app.state.auction_hunter.book.forget()


def words(reasons):
    return " ".join(r.text for r in reasons)


# ---- the sums and the verdict ----
def test_the_set_of_the_users_alert(shelf):
    priced(shelf)
    h = hold_of(shelf)
    assert (h.offer.price, h.known.market, h.today, h.off) == (23.99, 25.77, -6.07, 40.0)
    assert h.profit_at(h.even_at) >= 0 > h.profit_at(h.even_at - 0.02), "the price at which it has just paid for itself"
    assert h.level == SLOW and "has to rise 27%" in h.verdict and "Think of three years or more" in h.verdict
    why, against = words(h.why()), words(h.against())
    assert "on LEGO's own list of last chances" in why and "£23.99 is 40% under £39.99" in why and "As far as the catalogue shows, Varl is in no other LEGO set." in why and "no study has shown" in why
    assert "you would lose £6.07" in against and "Nobody can promise it" in against and "little money for the wait" in against


@pytest.mark.parametrize("market, level", [(40.0, GOOD), (31.6, GOOD), (30.0, FAIR), (27.1, FAIR), (26.5, SLOW), (23.4, SLOW), (22.0, NO)])
def test_the_verdict_is_how_far_the_price_has_to_climb(shelf, market, level):
    priced(shelf, sells=market)
    h = hold_of(shelf)
    assert h.level == level, h.climb
    assert (h.offer.price <= h.pay_at_most) == h.worth_it, "'pay at most' and the verdict say the same"
    assert h.verdict and "None" not in h.verdict + words(h.why()) + words(h.against())


def test_a_newer_set_of_the_same_size_lowers_the_verdict_and_a_small_one_does_not(shelf):
    priced(shelf, "75367", buys=400.0, sells=470.0)
    h = hold_of(shelf, "75367")
    assert h.level == GOOD and h.replaced == [] and "has made this subject more than once: 75441" in words(h.against())
    shelf.state.lego_facts._sets["75367"].like = [["75500", "Venator-Class Attack Cruiser", 2026, 5000]]
    h = hold_of(shelf, "75367")
    assert h.level == FAIR and "one step lower" in h.verdict and "brought out a newer one already: 75500" in words(h.against()) and h.offer.price > h.pay_at_most
    shelf.state.lego_facts._sets["75367"].like = [["75500", "Venator", 2026, 5000]]
    assert hold_of(shelf, "75367").level == GOOD, "a name of one word can be a mask, a figure or a car"


def test_without_an_ebay_price_nothing_is_made_up(shelf):
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=23.99, last_hit_url=SHOP, last_hit_shop="LEGO", last_hit_at=NOW, hits=1)
    h = hold_of(shelf)
    assert h.offer.price == 23.99 and h.known is None and h.level == UNKNOWN and h.today is None and h.climb is None and h.outcomes() == []
    assert "no eBay price for it yet" in h.verdict and "look at eBay's sold listings first" in h.verdict and h.offer.price <= h.pay_at_most
    going(shelf, "77037", ALOY, 39.99, price=39.99, url=SHOP + "/full", in_stock=True)
    h = hold_of(shelf)
    assert h.offer.price == 39.99 and h.level == NO and "more than its retail price" in h.verdict


def test_what_other_sets_did_is_never_put_as_a_promise(shelf):
    priced(shelf)
    rows = hold_of(shelf).outcomes()
    assert [r.rise for r in rows] == [None, WORST, USUAL, long_holds.IN_THREE] and rows[0].profit == -6.07 and rows[1].profit < 0, "the bad year stands beside the good ones"


def test_every_reason_with_a_source_names_one_that_was_read(shelf):
    priced(shelf)
    priced(shelf, "75367", buys=400.0, sells=480.0, deal_id="venator")
    for number in ("77037", "75367"):
        h = hold_of(shelf, number)
        used = {r.source for r in h.why() + h.against() if r.source}
        assert used <= set(SOURCES) and {SOURCES[s] for s in used} <= set(h.sources())


# ---- which price ----
def test_every_shop_once_and_the_cheapest_first(shelf):
    priced(shelf, retailer="Argos", buy_url="https://www.argos.co.uk/product/1", buys=27.0)
    priced(shelf, retailer="Argos", buy_url="https://www.argos.co.uk/product/2", buys=28.0, deal_id="b")
    priced(shelf, retailer="Zavvi", buy_url="https://www.zavvi.com/p/1", buys=24.0, deal_id="c")
    h = hold_of(shelf)
    assert [(o.shop, o.price) for o in (h.offer, *h.others)] == [("Zavvi", 24.0), ("Argos", 27.0)]


@pytest.mark.parametrize("more", [dict(link_status="sold"), dict(ingested_at=NOW - timedelta(days=20)), dict(title="LEGO 77037 Aloy & Varl display case"), dict(title="LEGO bundle 77037 and 76989 Tallneck"),
                                  dict(title="LEGO 77038 Something else")], ids=["sold out", "too old", "an accessory", "two sets", "another set"])
def test_what_is_no_offer_for_this_set(shelf, more):
    checked(shelf, "x", **more)
    assert hold_of(shelf).offer is None


def test_legos_own_sale_is_named_and_makes_the_price_less_special(shelf):
    for n in range(25):
        going(shelf, str(60300 + n), f"LEGO City {60300 + n} Fire Truck {n}", 50.0, price=30.0, url=f"https://www.lego.com/en-gb/product/{n}", in_stock=True)
    going(shelf, "77037", ALOY, 39.99, price=23.99, url=SHOP, in_stock=True)
    priced(shelf, buys=29.99, retailer="Argos")
    h = hold_of(shelf)
    assert h.offer.shop == "LEGO" and h.offer.price == 23.99
    assert "nothing special" in words(h.against()) and "LEGO itself takes 40% off" in words(h.against()) and "LEGO itself is selling it off at £23.99" in words(h.against())
    assert "The price is good" not in words(h.why())


def test_a_set_that_left_the_list_is_not_said_to_be_on_it(shelf):
    state = shelf.state.retiring_lego.state
    going(shelf, "77037", ALOY, 39.99, days_ago=20, price=23.99, url=SHOP, in_stock=True)
    state.update(read_at=(NOW - timedelta(days=20)).isoformat(), listed=["77037"])
    h = hold_of(shelf)
    assert "could not read the list since" in words(h.why()) and "does so no more" not in words(h.why()) and h.offer is None and h.at_lego is None, "a price of 20 days ago"
    state.update(read_at=NOW.isoformat(), listed=["75367"])
    h = hold_of(shelf)
    assert "has probably stopped making it" in words(h.why()) and "does so no more" in words(h.why()) and h.offer is None
    shelf.state.retiring_lego.state["known"].clear()
    going(shelf, "77037", ALOY, 39.99, by_lego=False)
    assert "not on LEGO's own list of last chances" in words(hold_of(shelf).why())


def lego_lists(app, price, *, days_ago=0, in_stock=True):
    going(app, "77037", ALOY, 39.99, days_ago=days_ago, price=price, url=SHOP, in_stock=in_stock)


@pytest.mark.parametrize("listed, now", [(dict(price=29.99), 29.99), (dict(price=23.99, in_stock=False), None), (dict(price=22.0), 22.0)], ids=["dearer again", "sold out", "cheaper still"])
@pytest.mark.parametrize("url", [SHOP, "https://www.hotukdeals.com/deals/aloy-4800000"])
def test_legos_own_list_is_the_newest_word_on_its_price(shelf, listed, now, url):
    """The user's own case: the alert said £23.99, and LEGO asked more, or had none, the next day."""
    checked(shelf, retailer="LEGO (via HotUKDeals)", buy_url=url, ingested_at=NOW - timedelta(days=2))
    assert hold_of(shelf).offer.price == 23.99
    lego_lists(shelf, **listed)
    h = hold_of(shelf)
    assert (h.offer and h.offer.price) == now and h.at_lego == now and 23.99 not in [o.price for o in h.others]


def test_a_page_that_was_found_gone_ends_legos_list_too_and_a_later_list_does_not_care(shelf):
    lego_lists(shelf, 23.99, days_ago=2)
    checked(shelf, buy_url=SHOP, ingested_at=NOW - timedelta(days=3), link_status="sold", link_checked_at=NOW - timedelta(days=1))
    h = hold_of(shelf)
    assert h.offer is None and h.at_lego is None, "posted before the list was read, and found sold out after"
    lego_lists(shelf, 23.99)
    assert hold_of(shelf).offer.price == 23.99, "it is there again"


def test_a_later_post_ends_the_price_as_on_the_feed(shelf):
    page = "https://www.argos.co.uk/product/77037"
    checked(shelf, retailer="Argos", buy_url=page, buy_price_gbp=20.0, ingested_at=NOW - timedelta(days=3))
    checked(shelf, "b", retailer="Argos", buy_url=page, buy_price_gbp=26.0, ingested_at=NOW - timedelta(days=1))
    assert [o.price for o in (hold_of(shelf).offer, *hold_of(shelf).others)] == [26.0]
    checked(shelf, "c", retailer="Argos (via HotUKDeals)", buy_url="https://www.hotukdeals.com/deals/x-1", buy_price_gbp=30.0, ingested_at=NOW)
    assert hold_of(shelf).offer.price == 30.0, "a post about the shop's price ends it as well"


def test_a_watchlist_hit_counts_in_its_turn(shelf):
    page = "https://www.argos.co.uk/product/77037"
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=21.0, last_hit_url=page, last_hit_shop="Argos", last_hit_at=NOW - timedelta(days=2), hits=1)
    checked(shelf, retailer="Argos", buy_url=page, buy_price_gbp=30.0, ingested_at=NOW - timedelta(days=1))
    assert [o.price for o in (hold_of(shelf).offer, *hold_of(shelf).others)] == [30.0]
    with shelf.state.session_factory() as db:
        row = db.query(WatchItem).one()
        row.last_hit_at, row.last_hit_price_gbp = NOW, 22.0
        db.commit()
    assert hold_of(shelf).offer.price == 22.0, "seen again after it was dear"


def test_dismissing_a_deal_takes_the_older_ones_along_but_not_legos_own_price(shelf):
    from app.models import UserDealState

    checked(shelf, retailer="Argos", buy_url="https://www.argos.co.uk/product/77037", buy_price_gbp=20.0, ingested_at=NOW - timedelta(days=3))
    checked(shelf, "b", retailer="Zavvi", buy_url="https://www.zavvi.com/p/1", buy_price_gbp=21.0, ingested_at=NOW - timedelta(days=2))
    checked(shelf, "c", retailer="Very", buy_url="https://www.very.co.uk/1.prd", buy_price_gbp=26.0, ingested_at=NOW - timedelta(days=1))
    with shelf.state.session_factory() as db:
        db.add(UserDealState(user_id=me(shelf), deal_id="b", status="passed"))
        db.commit()
    assert [o.price for o in (hold_of(shelf).offer, *hold_of(shelf).others)] == [26.0]
    lego_lists(shelf, 24.0, days_ago=4)
    assert hold_of(shelf).offer.price == 24.0


@pytest.mark.parametrize("title", ["LEGO 77037 Aloy minifigure", "LEGO Horizon 77037 Sawtooth only no figures", "LEGO 77037 Aloy & Varl bag 1 only", "LEGO 77037 Aloy & Varl box only", "LEGO 77037 Aloy & Varl without minifigures"])
def test_a_part_of_the_set_is_not_the_set(client, shelf, title):
    checked(shelf, title=title, buy_price_gbp=15.0)
    assert hold_of(shelf).offer is None and "As a long-term hold" not in page_of(client, "/reports/aloy")
    assert not long_holds.number_of(title) or shelf.state.long_holds.not_wanted(me(shelf), None, title, "", 15.0), "and no phone rings for it"


@pytest.mark.parametrize("title", ["LEGO 77037 Aloy & Varl vs. Shell-Walker with 2 minifigures", "LEGO 77037 Horizon Adventures Aloy minifigure building set", "LEGO 77037 Aloy & Varl only £23.99", "LEGO Horizon 77037 Aloy & Varl (768 pieces)"])
def test_the_whole_set_by_another_name_is(shelf, title):
    checked(shelf, title=title)
    assert hold_of(shelf).offer.price == 23.99


def test_a_price_that_cannot_be_right_decides_nothing(client, shelf):
    priced(shelf, sells=33.0)
    checked(shelf, "slip", retailer="Argos", buy_url="https://www.argos.co.uk/product/77037", buy_price_gbp=3.99)
    h = hold_of(shelf)
    assert h.offer.price == 23.99 and [o.price for o in h.odd] == [3.99] and h.others == []
    page = page_of(client, "/holds/77037")
    assert "Not counted: £3.99 at Argos" in page
    page = page_of(client, "/reports/slip")
    assert "Check this price" in page and "less than a quarter of its £39.99 retail price" in page and "Good hold" not in page


# ---- the words ----
def test_the_good_years_are_not_told_as_if_every_set_rose(client, shelf):
    priced(shelf, sells=32.0)
    h = hold_of(shelf)
    assert h.level == GOOD and h.climb > 0 and "the middle set rose that much in two years, though about half rose less" in h.verdict
    assert "About half rose less" in page_of(client, "/holds") and "Even the sets that went in" not in page_of(client, "/holds")


@pytest.mark.parametrize("number, buys, sells", [("77037", 23.99, 25.77), ("77037", 23.99, 60.0), ("75367", 400.0, 480.0), ("75367", 170.0, 185.0), ("75367", 200.0, 222.0)])
def test_pay_at_most_leaves_a_profit_in_two_usual_years_and_is_never_over_todays_price(shelf, number, buys, sells):
    priced(shelf, number, buys=buys, sells=sells)
    h = hold_of(shelf, number)
    price = h.pay_at_most
    postage = h.post_at(price)
    after = sells * (1 + USUAL / 100)
    assert 0 < price <= sells and after * (1 - h.fee) - postage - price > 0.1 * sells
    priced(shelf, number, buys=price, sells=sells, deal_id="cheaper", retailer="Zavvi", buy_url="https://www.zavvi.com/p/1", ingested_at=NOW + timedelta(seconds=1))
    offer = [o for o in (hold_of(shelf, number).offer, *hold_of(shelf, number).others) if o.price == price]
    assert offer, "it counts as an offer"
    assert replace(h, offer=offer[0], postage=postage).level == GOOD, "at that price the verdict is the best one, postage in a bigger box included"


def test_cheap_against_retail_and_still_dearer_than_on_ebay_is_not_called_good(shelf):
    priced(shelf, sells=18.0)
    h = hold_of(shelf)
    why, against = words(h.why()), words(h.against())
    assert h.level == NO and "The price is good" not in why and "does not have to become rare" not in why and "biggest difference" not in why
    assert "it goes for about £18.00 on eBay, which is less than this price" in against


def test_one_that_pays_already_and_one_that_all_but_does(client, shelf):
    priced(shelf, sells=60.0)
    h = hold_of(shelf)
    assert h.today > 0 and h.verdict.startswith("It pays for itself already") and h.enough_today and h.in_short() == "Good hold: it pays for itself already"
    page = page_of(client, "/holds/77037")
    assert "It already sells for more than your own minimum needs" in page and "Sell when eBay" not in page and "has to rise" not in page
    form = page_of(client, "/log/aloy")
    assert 'name="target_sell_gbp" value="60.00"' in form and "one to keep" not in form, "no lower target than it sells for today"
    even = h.even_at
    priced(shelf, sells=round(even - 0.05, 2), deal_id="near")
    h = hold_of(shelf)
    assert 0 < h.climb < 1 and "has to rise 1%" in h.verdict and "0%" not in h.in_short()


def test_marvels_weaker_last_years_are_told(shelf):
    shelf.state.lego_facts._sets["77037"].series = "Super Heroes Marvel"
    assert "Marvel did better than most themes: its middle set rose 43% in five years, against 29% for all sets. But in the last three years it rose 6%, and all sets rose 11%." in words(hold_of(shelf).why())


def test_how_long_it_was_on_sale_is_left_out_where_no_study_found_that_it_matters(shelf):
    facts = shelf.state.lego_facts._sets["77037"]
    facts.year = NOW.year
    assert "was not on sale for long" in words(hold_of(shelf).why())
    facts.year = NOW.year - 1
    assert "was not on sale for long" not in words(hold_of(shelf).why()), "nearly two years is not short"
    facts.year = NOW.year - 4
    assert "was on sale for years" in words(hold_of(shelf).against())
    going(shelf, "77037", ALOY, 129.99)
    facts.year = NOW.year
    assert "on sale for" not in words(hold_of(shelf).why()) + words(hold_of(shelf).against()), "not shown for dear sets"


def test_a_slow_one_is_planned_for_longer(shelf):
    priced(shelf)
    h = hold_of(shelf)
    assert h.level == SLOW and h.sell_from == NOW.year + 3
    priced(shelf, sells=33.0, deal_id="b")
    assert hold_of(shelf).sell_from == NOW.year + 2


# ---- the pages ----
def test_the_section_and_a_report_for_each(client, shelf):
    priced(shelf, sells=33.0)
    page = page_of(client, "/holds")
    assert "Long-term holds" in page and re.search(r'data-group="buy".*?data-hold-card="77037"', page, re.S) and re.search(r'data-group="waiting".*?/holds/75367', page, re.S)
    report = page_of(client, "/holds/77037")
    assert "Why it is worth holding" in report and "What speaks against it" in report and "What it could make" in report and "If you hold it" in report
    assert "Varl is in no other LEGO set" in report and 'href="https://rebrickable.com/sets/77037-1/"' in report and "https://rebrickable.com/downloads/" in report, "the catalogue wants to be named"
    assert client.get("/holds/99999").status_code == 404


def test_it_can_be_reached_from_everywhere(client, shelf):
    priced(shelf)
    watch(shelf)
    assert page_of(client, "/").count('href="/holds"') >= 3  # the menu, the sheet on a phone, the tab
    assert 'href="/holds/77037"' in page_of(client, "/watchlist")
    report = page_of(client, "/reports/aloy")
    assert "As a long-term hold" in report and "Slow hold" in report and "/holds/77037?deal=aloy" in report
    assert "£23.99" in page_of(client, "/holds/77037?deal=aloy")


def test_a_deal_that_is_no_retiring_set_says_nothing_of_it(client, shelf):
    checked(shelf, "etb", title="Pokemon 151 Elite Trainer Box", buy_price_gbp=12.34)
    checked(shelf, "case", title="LEGO 77037 Aloy & Varl display case")
    assert "As a long-term hold" not in page_of(client, "/reports/etb") + page_of(client, "/reports/case")
    checked(shelf, "other", title=ALOY, buy_price_gbp=99.0)
    page = page_of(client, "/holds/77037?deal=etb")
    assert "£99.00" in page and "£12.34" not in page, "another product's price is not this one's"


@pytest.mark.parametrize("more, says", [(dict(link_status="sold"), "It has sold out there since"), (dict(ingested_at=NOW - timedelta(days=20)), "so it has probably gone"),
                                        (dict(link_status="expired", link_status_detail="price is now £39.99"), "It is £39.99 there now")], ids=["sold out", "old", "dearer"])
def test_a_deal_whose_price_is_over_is_not_shown_as_the_price_now(client, shelf, more, says):
    priced(shelf, **more)
    checked(shelf, "other", retailer="Argos", buy_url="https://www.argos.co.uk/product/77037", buy_price_gbp=29.0)
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "The deal you came from was £23.99" in page and says in page and "cheapest price now" in page and "£29.00" in page
    card = re.sub(r"\s+", " ", page_of(client, "/reports/aloy").split("data-as-hold")[1].split("</p>")[0])
    assert "This deal was £23.99 at Lego" in card and says in card and "At £29.00, the cheapest the app knows now" in card
    with shelf.state.session_factory() as db:
        db.delete(db.get(Deal, "other"))
        db.commit()
    page = page_of(client, "/holds/77037?deal=aloy")
    if "£39.99" in says:
        assert "£39.99" in page and "Waiting for a price" not in page, "that is a price too"
    else:
        assert "Waiting for a price" in page and ">Buy " not in page and "Price now" in page


def test_a_deal_whose_page_asks_less_now_leads_to_that_price(client, shelf):
    from app.models import PagePrice
    from app.services import one_card

    priced(shelf, retailer="Argos", buy_url="https://www.argos.co.uk/product/77037", ingested_at=NOW - timedelta(days=2))
    with shelf.state.session_factory() as db:
        db.add(PagePrice(key=one_card.page_of("https://www.argos.co.uk/product/77037").id, title=ALOY, price_gbp=19.99, seen_at=NOW))
        db.commit()
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "The deal you came from was £23.99" in page and "It is £19.99 there now" in page


def test_a_number_that_is_none_gets_a_page_to_read(client, shelf):
    reply = client.get("/holds/nonsense")
    assert reply.status_code == 404 and "There is no report on that set" in reply.text and 'href="/holds"' in reply.text


def test_each_kind_has_its_own_place(client, shelf):
    for market, group in ((33.0, "buy"), (29.0, "fair"), (25.77, "slow"), (18.0, "dear")):
        with shelf.state.session_factory() as db:
            db.query(Deal).delete()
            db.commit()
        priced(shelf, sells=market)
        assert re.search(rf'data-group="{group}"(?:(?!data-group).)*data-hold-card="77037"', page_of(client, "/holds"), re.S), group


def test_the_purchase_form_does_not_aim_at_a_loss(client, shelf):
    priced(shelf)
    form = page_of(client, "/log/aloy")
    h = hold_of(shelf)
    assert f'name="target_sell_gbp" value="{h.target:.2f}"' in form and "one to keep" in form and h.profit_at(h.target) >= h.bar_profit


def test_guests_and_other_users(anon_client, client, shelf):
    priced(shelf)
    for address in ("/holds", "/holds/77037"):
        assert anon_client.get(address, follow_redirects=False).status_code == 303
    assert "As a long-term hold" not in page_of(anon_client, "/reports/aloy")
    checked(shelf, "mine", owner_user_id=me(shelf), buy_price_gbp=12.34, buy_url="https://www.argos.co.uk/product/5")
    other = register_user(shelf, "second@example.com")
    assert "£12.34" not in page_of(other, "/holds") + page_of(other, "/holds/77037?deal=mine"), "somebody else's own scan"


def test_what_the_user_took_off_or_muted_is_gone_from_it(client, shelf):
    priced(shelf)
    watch(shelf, dismissed=True)
    assert 'data-hold-card="77037"' not in page_of(client, "/holds")


def test_switched_off_and_empty(client, app):
    app.state.settings.long_term_holds_enabled = True
    app.state.settings.retiring_lego_enabled = True
    app.state.retiring_lego.state["known"] = {}
    assert "Nothing to hold yet" in page_of(client, "/holds")
    app.state.settings.retiring_lego_enabled = False
    assert "This list is switched off" in page_of(client, "/holds")


# ---- the alerts ----
def test_an_alert_says_what_it_is_and_links_to_the_reasons(client, shelf, phone):  # noqa: F811
    priced(shelf)
    watch(shelf)
    posted(shelf)
    (alert,) = phone.got
    lines = alert["body"].split("\n")
    assert alert["Title"].startswith("LONG-TERM HOLD: LEGO 77037") and lines[1] == "Slow hold: eBay's price has to rise 27% before it pays for itself" and "a loss of £6.07" in lines[2]
    page = page_of(client, "/alerts/sent")
    assert f'href="{HOME}/holds/77037"' in page and "Why hold it" in page and page.count("Why hold it</a>") == 1


def test_one_that_is_too_dear_to_hold_rings_no_phone_and_stays_on_the_page(client, shelf, phone):  # noqa: F811
    priced(shelf, sells=18.0)
    watch(shelf)
    posted(shelf)
    assert phone.got == [] and "Not at this price" in page_of(client, "/holds")
    hit = WatchHit(1, me(shelf), "LEGO 77037", 28.0, ALOY, 23.99, None, SHOP, "LEGO", "x", "retiring", rrp_gbp=39.99)
    asyncio.run(shelf.state.worker_pool.watchlist.send_all([hit] * 8, "LEGO"))
    assert phone.got == [], "nor one message about many of them"


def test_one_that_was_too_dear_rings_on_the_day_it_is_a_good_hold(shelf, phone):  # noqa: F811
    priced(shelf, sells=18.0)
    watch(shelf)
    posted(shelf)
    posted(shelf)
    assert phone.got == []
    with shelf.state.session_factory() as db:
        row = db.query(WatchItem).one()
        assert row.hits == 0 and row.last_hit_price_gbp == 23.99, "not counted as an alert, but where it was seen is kept"
        db.query(Deal).delete()
        db.commit()
    shelf.state.worker_pool.watchlist.invalidate()  # read from the database again, as after five minutes
    priced(shelf, sells=33.0, retailer="Argos", buy_url="https://www.argos.co.uk/product/1", buys=30.0, deal_id="learned")
    posted(shelf)
    posted(shelf)
    assert len(phone.got) == 1 and "Good hold" in phone.got[0]["body"]


def test_the_same_for_a_post_from_discord(shelf, phone):  # noqa: F811
    watchlist = shelf.state.worker_pool.watchlist
    priced(shelf, sells=18.0)
    watch(shelf)
    (hit,) = watchlist.check(POST, [SHOP], "x")
    assert asyncio.run(watchlist.send(hit)) is False and phone.got == []
    assert watchlist.check(POST, [SHOP], "x"), "not taken for one that was told"


def test_legos_own_list_rings_later_too(shelf, phone, tmp_path):  # noqa: F811
    priced(shelf, sells=18.0, retailer="Argos", buys=30.0)
    watch(shelf)
    reader = shelf.state.retiring_lego
    sets = [{"number": "77037", "title": ALOY, "rrp": 39.99, "price": 23.99, "url": SHOP, "in_stock": True}]
    asyncio.run(reader._on_offer_now(sets))
    assert phone.got == [] and reader.state["told"] == {}
    shelf.state.long_holds.book.forget()
    with shelf.state.session_factory() as db:
        db.query(Deal).update({"value_market_gbp": 33.0})
        db.commit()
    asyncio.run(reader._on_offer_now(sets))
    asyncio.run(reader._on_offer_now(sets))
    assert len(phone.got) == 1 and reader.state["told"] == {f"{me(shelf)}:77037": 23.99}


def test_a_question_that_fails_costs_no_alert(shelf, phone):  # noqa: F811
    def broken(hit):
        raise RuntimeError("the database is busy")

    priced(shelf)
    watch(shelf)
    shelf.state.worker_pool.watchlist.muted = shelf.state.worker_pool.watchlist.not_wanted = broken
    posted(shelf)
    assert len(phone.got) == 1


def test_what_the_user_typed_in_still_rings(shelf, phone):  # noqa: F811
    priced(shelf, sells=18.0)
    watch(shelf, source="")
    posted(shelf)
    assert len(phone.got) == 1


def test_an_older_alert_gets_its_reasons_too(client, shelf):
    from app.services import sent_alerts

    sent_alerts.keep(shelf.state.session_factory, me(shelf), "watchlist", "RETIRING LEGO WATCHLIST HIT: LEGO 77037 - £23.99", "x", [("Buy", SHOP)], sent_alerts.About(title=ALOY, url=SHOP, price=23.99, shelf="retiring"))
    page = page_of(client, "/alerts/sent?shelf=retiring")
    assert 'href="/holds/77037"' in page and "Long-term holds" in page


# ---- the sets themselves ----
def test_the_first_start_takes_the_sets_from_the_watchlist_and_reads_legos_prices_soon(app):
    watch(app, last_win_at=NOW - timedelta(days=2))
    reader = RetiringLego(app.state.settings, None, None)
    reader.state.update(known={}, listed=["77037"], next="2099-01-01T00:00:00+00:00", read_at="x")
    assert reader.remember_watched(app.state.session_factory) == 1 and reader.state["next"] == ""
    known = reader.known()["77037"]
    assert (known.title, known.rrp, known.by_lego, known.price) == (ALOY, 39.99, True, None)
    reader.state["next"] = "2099"
    assert reader.remember_watched(app.state.session_factory) == 0 and reader.state["next"] == "2099", "once only"


def test_a_research_list_does_not_overwrite_what_lego_said(shelf):
    going(shelf, "77037", ALOY, 45.0, by_lego=False)
    known = shelf.state.retiring_lego.known()["77037"]
    assert known.rrp == 39.99 and known.by_lego


def test_a_set_with_a_number_in_its_name_is_one_set(app):
    app.state.retiring_lego._remember([{"number": "76303", "title": "LEGO DC 76303 Batman vs. Two-Face", "rrp": 54.99}], True)
    assert "76303" in app.state.retiring_lego.known()


def test_a_saved_file_with_nonsense_in_it_costs_no_page(client, shelf):
    state = shelf.state.retiring_lego.state
    state.update(read_at="x", known={**state["known"], "1": {"title": "x"}, "2": "y"})
    assert set(shelf.state.retiring_lego.known()) == {"77037", "75367"}


def test_the_sold_prices_are_read_before_a_page_takes_a_database_session(client, shelf, monkeypatch):
    """Reading them takes seconds after a start. Fifteen people waiting with a session in hand would stop the whole app."""
    asked, holds, book = [], shelf.state.long_holds, shelf.state.auction_hunter.book
    real, factory = book.prices, shelf.state.session_factory
    open_now = []

    class Counting:
        def __call__(self):
            session = factory()
            close = session.close
            open_now.append(session)
            session.close = lambda: (session in open_now and open_now.remove(session), close())[1]
            return session

    priced(shelf)
    monkeypatch.setattr(shelf.state, "session_factory", Counting())
    monkeypatch.setattr(book, "prices", lambda user_id: (asked.append(len(open_now)), real(user_id))[1])
    for address in ("/holds", "/holds/77037", "/reports/aloy"):
        page_of(client, address)
    assert holds.book is book and len(asked) >= 3 and set(asked) == {0}


# ---- which price is the price now ----
ARGOS, POST_OF_IT = "https://www.argos.co.uk/product/77037", "https://www.hotukdeals.com/deals/aloy-48{:05}"


def ago(hours):
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def at_argos(app, deal_id, price, hours, url=ARGOS, **more):
    checked(app, deal_id, **{**dict(retailer="Argos", buy_url=url, buy_price_gbp=price, ingested_at=ago(hours)), **more})


def change(app, deal_id, **more):
    with app.state.session_factory() as db:
        for name, value in more.items():
            setattr(db.get(Deal, deal_id), name, value)
        db.commit()


@pytest.mark.parametrize("detail", ["could not be checked for 2 days", "older than 5 days, price not confirmed"])
def test_a_page_that_nobody_could_check_says_nothing_of_the_others(client, shelf, detail):
    at_argos(shelf, "old", 22.0, 150, link_status="expired", link_status_detail=detail, link_checked_at=ago(1), link_unknown_streak=9)
    at_argos(shelf, "new", 24.0, 30)
    h = hold_of(shelf)
    assert (h.offer.price, h.offer.shop) == (24.0, "Argos"), "the shop only lets no program look"
    change(shelf, "new", ingested_at=ago(24 * 20))
    page = page_of(client, "/holds/77037?deal=old")
    assert "The app cannot check that page, so look for yourself" in page and "sold out there since" not in page


def test_that_a_dead_page_was_looked_at_again_is_no_news(shelf):
    at_argos(shelf, "gone", 22.0, 100, link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_dead_since=ago(90), link_checked_at=ago(1), link_unknown_streak=4)
    at_argos(shelf, "back", 23.0, 20)
    assert hold_of(shelf).offer.price == 23.0, "it was in stock again after the last real answer"
    change(shelf, "gone", link_unknown_streak=0)
    assert hold_of(shelf).offer is None, "a real answer an hour ago"


@pytest.mark.parametrize("more, says", [(dict(link_status="expired", link_status_detail="HTTP 404", link_dead_strikes=2), "That page is gone."), (dict(link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2), "It has sold out there since."),
                                        (dict(link_status="expired", link_status_detail="reported dead by hand", link_dead_strikes=2), "That page is gone.")])
def test_it_only_says_sold_out_where_a_shop_said_so(client, shelf, more, says):
    at_argos(shelf, "aloy", 22.0, 5, **more)
    assert says in page_of(client, "/holds/77037?deal=aloy")


def dismiss(app, deal_id):
    from app.models import UserDealState

    with app.state.session_factory() as db:
        db.add(UserDealState(user_id=me(app), deal_id=deal_id, status="passed"))
        db.commit()


def test_a_dismissed_deal_does_not_come_back_by_another_door(client, shelf):
    at_argos(shelf, "aloy", 22.0, 5)
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=22.0, last_hit_url=ARGOS, last_hit_shop="Argos", last_hit_at=ago(4.99), hits=1)
    assert hold_of(shelf).offer.price == 22.0
    dismiss(shelf, "aloy")
    assert hold_of(shelf).offer is None, "the watchlist's note of the same post"
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "£22.00" in page and "sold out there since" not in page and "The deal you came from was" not in page, "its own report still has its price, for it is on sale"
    at_argos(shelf, "later", 21.0, 2, url="https://www.argos.co.uk/product/77037b")
    assert hold_of(shelf).offer.price == 21.0, "a new post is a new question"


def test_an_accessory_that_was_dismissed_takes_no_set_with_it(shelf):
    at_argos(shelf, "aloy", 22.0, 5)
    checked(shelf, "part", title="LEGO 77037 Sawtooth only, no figures", retailer="Argos", buy_url="https://www.argos.co.uk/product/9", buy_price_gbp=8.0, ingested_at=ago(1))
    dismiss(shelf, "part")
    assert hold_of(shelf).offer.price == 22.0


@pytest.mark.parametrize("later", [27.0, 19.0], ids=["dearer", "cheaper"])
def test_a_page_has_one_price_and_the_newest_counts(client, shelf, later):
    at_argos(shelf, "aloy", 22.0, 50)
    at_argos(shelf, "newer", later, 2)
    assert hold_of(shelf).offer.price == later
    assert f"It is £{later:.2f} there now" in page_of(client, "/holds/77037?deal=aloy")


@pytest.mark.parametrize("price", [2.2, 220.0], ids=["a slip of the pen", "another"])
def test_a_price_nobody_can_believe_ends_no_other(shelf, price):
    at_argos(shelf, "aloy", 22.0, 50)
    at_argos(shelf, "slip", price, 2)
    assert hold_of(shelf).offer.price == 22.0


def test_a_deal_that_was_moved_to_another_shop_leaves_a_sold_out_page(client, shelf):
    import json

    from app.services import dead_links
    from app.services.worker import get_or_create_runtime_settings

    smyths = "https://www.smythstoys.com/uk/en-gb/p/77037"
    at_argos(shelf, "aloy", 22.0, 50, also_at_json=json.dumps([{"retailer": "Smyths", "url": smyths, "price_gbp": 25.0}]))
    at_argos(shelf, "same", 21.5, 60, url=ARGOS + "?colour=blue")
    assert hold_of(shelf).offer.price == 22.0
    with shelf.state.session_factory() as db:
        assert dead_links.switch_to_other_shop(db.get(Deal, "aloy"), get_or_create_runtime_settings(db, shelf.state.settings, me(shelf)))
        db.commit()
    h = hold_of(shelf)
    assert (h.offer.price, h.offer.shop) == (25.0, "Smyths") and h.others == [], "Argos has sold out, whichever deal said that it had it"
    assert "It has sold out there since." in page_of(client, "/holds/77037?deal=same")


def test_a_post_about_a_shop_ends_with_the_shops_page(shelf):
    at_argos(shelf, "post", 21.0, 30, url=POST_OF_IT.format(1), retailer="Argos (via HotUKDeals)")
    assert hold_of(shelf).offer.price == 21.0
    at_argos(shelf, "page", 22.0, 20, link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_dead_since=ago(2), link_checked_at=ago(2))
    assert hold_of(shelf).offer is None
    checked(shelf, "nobody", retailer="Unknown Retailer", buy_url=POST_OF_IT.format(2), buy_price_gbp=24.0, ingested_at=ago(1))
    checked(shelf, "nobody2", retailer="Unknown Retailer", buy_url=POST_OF_IT.format(3), buy_price_gbp=23.0, ingested_at=ago(9))
    h = hold_of(shelf)
    assert [o.price for o in (h.offer, *h.others)] == [23.0, 24.0] and h.offer.shop == "a shop", "two unknown shops are not one"


def test_the_price_before_a_code_is_no_new_price(shelf):
    at_argos(shelf, "aloy", 20.0, 50, raw_text="Use code TOYS20 at checkout for 20% off")
    at_argos(shelf, "shelf", 25.0, 2)
    assert hold_of(shelf).offer.price == 20.0
    change(shelf, "aloy", raw_text="In stock now")
    assert hold_of(shelf).offer.price == 25.0


def test_a_price_on_legos_list_that_ran_out(client, shelf):
    going(shelf, "77037", ALOY, 39.99, price=23.99, url=SHOP, in_stock=False)
    checked(shelf, "aloy", buy_url=SHOP, ingested_at=ago(9))
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "LEGO has none left." in page and "Waiting for a price" in page


# ---- the verdict says what the numbers say ----
@pytest.mark.parametrize("buys, sells", [(b / 100, s / 100) for b in range(1500, 3600, 97) for s in range(1900, 5200, 131)])
def test_the_number_shown_and_the_group_agree(shelf, buys, sells):
    priced(shelf, buys=buys, sells=sells)
    h = hold_of(shelf)
    good, fair, slow = long_holds.LIMITS
    assert h.level == (GOOD if h.rise <= good else FAIR if h.rise <= fair else SLOW if h.rise <= slow else NO)
    assert (buys <= h.pay_at_most) == (h.level == GOOD), "'pay at most' is where a good hold begins"


def test_no_price_makes_a_good_hold_of_what_brings_less_than_its_postage(client, shelf):
    priced(shelf, buys=12.0, sells=3.0)
    h = hold_of(shelf)
    page = re.sub(r"\s+", " ", page_of(client, "/holds/77037"))
    assert h.pay_at_most == 0 and h.level == NO and "No price makes it a good hold" in h.verdict and ">–</dd>" in page and "£0.00 or less" not in page


def test_pay_at_most_goes_over_what_ebay_pays_today_as_far_as_the_verdict_does(shelf):
    priced(shelf, "75367", buys=400.0, sells=470.0)
    h = hold_of(shelf, "75367")
    assert h.level == GOOD and h.sale_for(0.0, h.pay_at_most) > h.known.market, "a good hold may still have 4% to go"


def test_no_price_on_ebay_means_no_word_of_safe(client, shelf):
    going(shelf, "77037", ALOY, 39.99, price=39.99, url=SHOP, in_stock=True)
    h = hold_of(shelf)
    page = page_of(client, "/holds/77037") + page_of(client, "/holds")
    assert h.known is None and h.level == NO and "safe" not in h.verdict and "what to pay is a guess" in h.verdict and "a guess, no eBay price" in page and "safe enough" not in page


def test_a_price_that_must_be_a_mistake_is_no_reason_to_buy(shelf):
    from app.services.long_holds import Offer

    priced(shelf, sells=60.0)
    h = hold_of(shelf)
    assert "£23.99 is 40% under £39.99" in words(h.why())
    wrong = replace(h, offer=Offer(6.0, "Argos", ARGOS, NOW))
    assert wrong.looks_wrong and "£6.00" not in words(wrong.why())


def test_nothing_is_a_step_lower_that_was_there_already(shelf):
    shelf.state.lego_facts._sets["75367"].like = [["75500", "Venator-Class Attack Cruiser", 2026, 5000]]
    priced(shelf, "75367", buys=555.0, sells=250.0)
    h = hold_of(shelf, "75367")
    assert h.level == NO and "one step lower" not in h.verdict
    for other in ("Venator-Class Ariel's Castle", "New Venator-Class Attack Cruiser"):
        shelf.state.lego_facts._sets["75367"].like = [["75500", other, 2026, 5000]]
        assert hold_of(shelf, "75367").replaced == [], "a word of its own makes it another thing"


def test_a_minimum_profit_of_nothing_is_not_called_a_profit(client, shelf):
    from app.services.worker import get_or_create_runtime_settings

    priced(shelf)
    assert "That leaves your own minimum profit" in page_of(client, "/holds/77037")
    with shelf.state.session_factory() as db:
        rs = get_or_create_runtime_settings(db, shelf.state.settings, me(shelf))
        rs.min_net_profit_gbp = rs.min_roi_pct = 0.0
        db.commit()
    page = page_of(client, "/holds/77037")
    assert "That only brings your money back" in page and "That leaves your own minimum profit" not in page


# ---- the alerts, once more ----
def second_admin(app):
    from app.models import User

    with app.state.session_factory() as db:
        first = db.query(User).first()
        two = User(email="two@example.com", password_hash=first.password_hash, is_admin=True)
        db.add(two)
        db.commit()
        return two.id


OFFER = [{"number": "77037", "title": ALOY, "rrp": 39.99, "price": 23.99, "url": SHOP, "in_stock": True}]


def test_legos_list_remembers_for_each_user_who_was_told(shelf):
    other, rang, dear = second_admin(shelf), [], set()
    watchlist, reader = shelf.state.worker_pool.watchlist, shelf.state.retiring_lego

    async def notify(hit):
        rang.append(hit.user_id)
        return True

    watch(shelf)
    watch(shelf, user_id=other)
    dear.add(other)
    watchlist.notify, watchlist.not_wanted = notify, lambda hit: hit.user_id in dear
    asyncio.run(reader._on_offer_now(OFFER))
    asyncio.run(reader._on_offer_now(OFFER))
    assert rang == [me(shelf)], "it is too dear for the other one, who pays more for postage"
    dear.clear()
    for _ in range(3):
        asyncio.run(reader._on_offer_now(OFFER))
    assert rang == [me(shelf), other], "told once, when it is worth it for them too"


def test_who_was_told_before_the_change_is_not_told_again(shelf, phone):  # noqa: F811
    priced(shelf, sells=33.0, retailer="Argos", buys=30.0)
    watch(shelf)
    reader = shelf.state.retiring_lego
    reader.state["told"] = {"77037": 23.99}
    asyncio.run(reader._on_offer_now(OFFER))
    assert phone.got == []
    asyncio.run(reader._on_offer_now([{**OFFER[0], "in_stock": False}]))
    assert reader.state["told"] == {}
    asyncio.run(reader._on_offer_now(OFFER))
    assert len(phone.got) == 1, "back again is news again"


def test_many_refused_at_once_leave_the_file_whole(shelf):
    import json
    import threading

    watchlist, rang = shelf.state.worker_pool.watchlist, []
    watch(shelf)
    watchlist.not_wanted = lambda hit: "smyths" in hit.url

    async def notify(hit):
        rang.append(hit.url)
        return True

    watchlist.notify = notify

    def hit(shop):
        url = f"https://www.{shop}/p/77037"
        return watchlist.check(POST.replace(SHOP, url), [url], "x")

    async def go(n):
        await asyncio.gather(*(watchlist.send(h) for k in range(8) for h in hit(f"smyths{n}x{k}.co.uk")))

    (first,) = hit("argos.co.uk")
    asyncio.run(watchlist.send(first))
    broken, stop = [], threading.Event()

    def reading():
        while not stop.is_set():
            try:
                json.loads(watchlist.path.read_text())
            except ValueError as exc:
                broken.append(exc)

    reader = threading.Thread(target=reading)
    reader.start()
    for n in range(25):
        asyncio.run(go(n))
    stop.set()
    reader.join()
    kept = json.loads(watchlist.path.read_text())
    assert broken == [] and rang == ["https://www.argos.co.uk/p/77037"]
    assert len(kept) == 1 and "argos" in kept[0][1], "the one that rang is remembered, none of those that did not"


def test_a_refusal_puts_back_what_was_known_before(shelf, phone):  # noqa: F811
    watchlist, dear = shelf.state.worker_pool.watchlist, []
    watchlist.not_wanted = lambda hit: bool(dear)
    watch(shelf)
    posted(shelf)
    assert len(phone.got) == 1
    dear.append(1)
    posted(shelf, POST.replace("£23.99", "£20.00"))  # cheaper, and yet too dear now
    dear.clear()
    posted(shelf)
    assert len(phone.got) == 1, "the first alert still counts"


def test_a_list_that_was_just_changed_costs_no_memory(shelf, phone):  # noqa: F811
    from app.services.watchlist import Watchlist

    watchlist = shelf.state.worker_pool.watchlist
    watch(shelf)
    posted(shelf)
    watchlist.invalidate()
    watchlist._save_recent()
    again = Watchlist(shelf.state.session_factory, notify=watchlist.notify, path=watchlist.path)
    assert again.check(POST, [SHOP], "x") == [] and len(phone.got) == 1


@pytest.mark.parametrize("hits, url", [(0, ARGOS), (1, SHOP)], ids=["nobody was told", "told"])
def test_an_entry_that_has_since_sold_for_real_starts_anew(shelf, hits, url):
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=23.99, last_hit_url=SHOP, last_hit_shop="LEGO", last_hit_at=NOW, hits=hits)
    with shelf.state.session_factory() as db:
        shelf.state.auto_watch._put(db, ALOY, 45.0, 30, source="radar", url=ARGOS, price=21.0, shop="Argos")
        db.commit()
        row = db.query(WatchItem).one()
        assert (row.source, row.last_hit_url) == ("radar", url)


def test_the_watchlist_says_what_an_offer_was(client, shelf):
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=23.99, last_hit_url=SHOP, last_hit_shop="LEGO", last_hit_at=NOW)
    assert "Seen, but not worth holding at that price" in page_of(client, "/watchlist")
    with shelf.state.session_factory() as db:
        db.query(WatchItem).update({"hits": 1})
        db.commit()
    page = page_of(client, "/watchlist")
    assert "Seen, but not worth" not in page and "Latest hit" in page


def test_an_alert_does_not_put_words_into_legos_mouth(shelf, phone):  # noqa: F811
    watch(shelf)
    posted(shelf)
    assert "A set named as retiring: one to hold until it has sold out, not a quick flip" in phone.got[0]["body"] and "LEGO says" not in phone.got[0]["body"]


def test_a_sale_that_comes_out_even_is_no_loss_of_nothing(shelf, monkeypatch):
    from types import SimpleNamespace

    from app.services import research, sent_alerts
    from app.services.worker import get_or_create_runtime_settings

    priced(shelf)
    with shelf.state.session_factory() as db:
        rs = get_or_create_runtime_settings(db, shelf.state.settings, me(shelf))
        for profit, says in ((-0.004, "just your money back if you sold it today"), (-0.02, "a loss of £0.02"), (0.02, "£0.02 profit")):
            monkeypatch.setattr(research, "calculate_uk_roi", lambda **kw: SimpleNamespace(net_profit_gbp=profit))
            assert says in sent_alerts.worth_today(shelf.state.long_holds.book, rs, me(shelf), ALOY, 23.99)


# ---- the last word on each page (third review) ----
TOYTOWN, SMYTHS = "https://toytown.example/products/lego-77037", "https://www.smythstoys.com/uk/en-gb/p/77037"


def at_toytown(app, deal_id, price, hours, **more):
    checked(app, deal_id, **{**dict(retailer="Toytown", buy_url=TOYTOWN, buy_price_gbp=price, ingested_at=ago(hours)), **more})


def test_a_page_nobody_can_check_still_ends_what_was_posted_before_it(client, shelf):
    checked(shelf, "early", retailer="LEGO (via HotUKDeals)", buy_url=POST_OF_IT.format(7), buy_price_gbp=23.99, ingested_at=ago(120))
    checked(shelf, "later", retailer="LEGO", buy_url=SHOP, buy_price_gbp=31.99, ingested_at=ago(60))
    assert hold_of(shelf).offer.price == 31.99
    change(shelf, "later", link_status="expired", link_status_detail="could not be checked for 2 days", link_dead_since=ago(12), link_checked_at=ago(1), link_unknown_streak=3)
    h = hold_of(shelf)
    assert h.offer is None and h.at_lego is None, "£23.99 was over before the page could not be checked"
    assert "It was £31.99 there later." in page_of(client, "/holds/77037?deal=early")


def test_a_deal_that_moved_because_its_page_asks_more(client, shelf):
    import json

    from app.services import link_checker
    from app.services.dead_links import switch_to_other_shop
    from app.services.worker import get_or_create_runtime_settings

    at_toytown(shelf, "aloy", 22.0, 50, also_at_json=json.dumps([{"retailer": "Smyths", "url": SMYTHS, "price_gbp": 29.99}]))
    checked(shelf, "post", retailer="Toytown (via HotUKDeals)", buy_url=POST_OF_IT.format(8), buy_price_gbp=22.0, ingested_at=ago(60))
    with shelf.state.session_factory() as db:
        runtime = get_or_create_runtime_settings(db, shelf.state.settings, me(shelf))
        link_checker.apply_check(db.get(Deal, "aloy"), link_checker.LinkCheck("expired", "price is now £25.00", certain=True), ago(1), fallback=lambda d: switch_to_other_shop(d, runtime))
        db.commit()
        assert db.get(Deal, "aloy").retailer == "Smyths"
    h = hold_of(shelf)
    assert (h.offer.price, h.offer.shop) == (25.0, "Toytown") and [o.shop for o in h.others] == ["Smyths"]
    page = page_of(client, "/holds/77037?deal=post")
    assert "It is £25.00 there now." in page and "sold out there since" not in page


def test_a_shop_that_is_back_at_the_old_price(client, shelf):
    at_argos(shelf, "aloy", 23.99, 24 * 9)
    at_argos(shelf, "dear", 35.0, 24 * 5)
    at_argos(shelf, "again", 23.99, 2)
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "The deal you came from was" not in page and hold_of(shelf).offer.price == 23.99
    assert "It is £23.99 there now." in page_of(client, "/holds/77037?deal=dear")


@pytest.mark.parametrize("posted_at, detail, now", [(33.99, "in stock at £23.00", 23.0), (21.0, "in stock at £23.50", 23.5), (22.0, "in stock at £2.00", 22.0), (22.0, "in stock", 22.0), (22.0, "page reachable", 22.0)])
def test_the_price_the_link_check_read_counts(shelf, posted_at, detail, now):
    at_toytown(shelf, "aloy", posted_at, 50, link_status="live", link_status_detail=detail, link_checked_at=ago(1))
    assert hold_of(shelf).offer.price == now


def test_a_page_that_is_in_stock_again(shelf):
    import json

    left = [{"url": TOYTOWN, "shop": "Toytown", "price": 22.0, "answer": {"gone": "Out of stock", "seen_at": ago(72).isoformat()}}]
    checked(shelf, "aloy", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=31.0, ingested_at=ago(144), before_move_json=json.dumps({"left": left}))
    at_toytown(shelf, "b", 22.0, 120, link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_dead_since=ago(72), link_checked_at=ago(72))
    assert hold_of(shelf).offer.price == 31.0
    change(shelf, "b", link_status="live", link_status_detail="in stock at £22.00", link_dead_strikes=0, link_dead_since=None, link_checked_at=ago(1))
    assert hold_of(shelf).offer.price == 22.0


def test_in_stock_is_no_word_on_the_price(client, shelf):
    at_argos(shelf, "aloy", 22.0, 100, link_status="live", link_status_detail="in stock", link_checked_at=ago(1))
    at_argos(shelf, "dearer", 29.99, 50, link_status="live", link_status_detail="in stock", link_checked_at=ago(1))
    assert hold_of(shelf).offer.price == 29.99 and "It is £29.99 there now." in page_of(client, "/holds/77037?deal=aloy")
    at_argos(shelf, "gone", 29.99, 20, link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_checked_at=ago(10))
    assert hold_of(shelf).offer.price == 29.99, "sold out ten hours ago, and there again an hour ago"
    change(shelf, "aloy", link_checked_at=ago(11))
    change(shelf, "dearer", link_checked_at=ago(11))
    assert hold_of(shelf).offer is None


def test_two_shops_at_the_same_price_are_two_offers(shelf):
    at_argos(shelf, "aloy", 23.99, 30)
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=23.99, last_hit_url=POST_OF_IT.format(9), last_hit_shop="Amazon", last_hit_at=ago(29.95), hits=1)
    h = hold_of(shelf)
    assert {h.offer.shop, *(o.shop for o in h.others)} == {"Argos", "Amazon"}


def test_a_page_seen_again_at_its_old_price(shelf):
    from app.models import PagePrice
    from app.services import one_card

    at_argos(shelf, "aloy", 23.99, 144)
    at_argos(shelf, "between", 31.99, 72, url=POST_OF_IT.format(5), retailer="Argos (via HotUKDeals)")
    assert hold_of(shelf).offer.price == 31.99
    with shelf.state.session_factory() as db:
        db.add(PagePrice(key=one_card.page_of(ARGOS).id, title=ALOY, price_gbp=23.99, seen_at=ago(2)))
        db.commit()
    h = hold_of(shelf)
    assert h.offer.price == 23.99 and datetime.now(timezone.utc) - h.offer.seen < timedelta(hours=3), "and it is as new as that"


def test_a_post_without_a_link_stands_for_its_shop(shelf):
    checked(shelf, "nolink", retailer="Smyths", buy_url="", buy_price_gbp=20.0, ingested_at=ago(100))
    assert hold_of(shelf).offer.price == 20.0
    checked(shelf, "page", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=32.0, ingested_at=ago(3))
    assert hold_of(shelf).offer.price == 32.0
    change(shelf, "page", link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_checked_at=ago(1))
    assert hold_of(shelf).offer is None


@pytest.mark.parametrize("read, price", [(7, 22.99), (9, None)])
def test_a_post_nobody_can_check_leans_on_legos_list_while_that_is_fresh(shelf, read, price):
    going(shelf, "77037", ALOY, 39.99, days_ago=read, price=22.99, url=SHOP, in_stock=True)
    checked(shelf, "aloy", retailer="LEGO", buy_url=SHOP, buy_price_gbp=22.99, ingested_at=ago(24 * 11), link_status="expired", link_status_detail="could not be checked for 2 days",
            link_dead_since=ago(24 * 8), link_checked_at=ago(1), link_unknown_streak=9)
    h = hold_of(shelf)
    assert (h.offer.price if h.offer else None) == price and h.at_lego == price


def test_a_code_and_what_the_page_itself_asks(client, shelf):
    import json

    at_toytown(shelf, "aloy", 20.0, 50, raw_text="Use code TOYS20 at checkout for 20% off", link_status="expired", link_status_detail="price is now £25.00", link_dead_strikes=2, link_checked_at=ago(1))
    assert hold_of(shelf).offer.price == 20.0
    change(shelf, "aloy", buy_url=SMYTHS, retailer="Smyths", buy_price_gbp=25.0, link_status="unchecked", link_status_detail="moved from Toytown", link_dead_strikes=0, link_checked_at=None,
           before_move_json=json.dumps({"left": [{"url": TOYTOWN, "shop": "Toytown", "price": 20.0, "answer": {"gone": "Out of stock", "seen_at": ago(5).isoformat()}}]}))
    checked(shelf, "dearer", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=32.0, ingested_at=ago(2))
    assert hold_of(shelf).offer.price == 32.0, "the code was the first shop's"


def test_an_offer_that_was_dismissed_does_not_come_back_by_being_asked_about_again(shelf):
    watchlist = shelf.state.worker_pool.watchlist
    watchlist.not_wanted = lambda hit: True
    watch(shelf)
    posted(shelf)
    first = ago(20).replace(tzinfo=None)
    with shelf.state.session_factory() as db:
        db.query(WatchItem).update({"last_hit_at": first})
        db.commit()
    watchlist.invalidate()
    for _ in range(3):
        posted(shelf)
    watchlist.invalidate()
    posted(shelf)
    with shelf.state.session_factory() as db:
        assert db.query(WatchItem).one().last_hit_at.replace(tzinfo=None) == first
    posted(shelf, POST.replace("£23.99", "£22.00"))
    with shelf.state.session_factory() as db:
        assert db.query(WatchItem).one().last_hit_at.replace(tzinfo=None) > first, "a new price is news"


# ---- what a page said last, whatever the checks after it brought (fourth review) ----
ASKS = "price is now £{:.2f}"


def checks(app, deal_id, *steps, move=False):
    """The link checker's own way: (status, detail, hours ago), one after the other."""
    from app.services import link_checker
    from app.services.dead_links import switch_to_other_shop
    from app.services.worker import get_or_create_runtime_settings

    with app.state.session_factory() as db:
        runtime = get_or_create_runtime_settings(db, app.state.settings, me(app))
        for status, detail, hours in steps:
            result = link_checker.LinkCheck(status, detail, certain=status in ("sold", "expired"))
            link_checker.apply_check(db.get(Deal, deal_id), result, ago(hours), fallback=(lambda d: switch_to_other_shop(d, runtime)) if move else None)
            db.commit()


def noted(app, url, price, hours, title=ALOY):
    from app.models import PagePrice
    from app.services import one_card

    with app.state.session_factory() as db:
        db.merge(PagePrice(key=one_card.page_of(url).id, title=title, price_gbp=price, seen_at=ago(hours)))
        db.commit()


BUSY = ("unknown", "HTTP 429")


@pytest.mark.parametrize("said, now", [(("live", "in stock at £23.00"), 23.0), (("live", "in stock at £33.50"), 33.5), (("expired", ASKS.format(39.99)), 39.99), (("sold", "sold out"), None),
                                       (("sold", "eBay: listing ended"), None), (("live", "in stock"), 30.0), (("live", "page reachable"), 30.0)])
def test_a_check_without_an_answer_takes_nothing_back(shelf, said, now):
    at_toytown(shelf, "aloy", 30.0, 47)
    checks(shelf, "aloy", (*said, 5))
    first = hold_of(shelf).offer
    checks(shelf, "aloy", (*BUSY, 3), (*BUSY, 1))
    h = hold_of(shelf)
    assert (h.offer.price if h.offer else None) == (first.price if first else None) == now
    assert not first or abs(first.seen - h.offer.seen) < timedelta(seconds=5), "nor does it make the price any newer"


def test_what_the_page_said_after_it_was_found_dead_has_its_own_time(shelf):
    at_toytown(shelf, "aloy", 20.0, 100)
    checks(shelf, "aloy", ("expired", ASKS.format(25.0), 90))
    checked(shelf, "post", retailer="Toytown (via HotUKDeals)", buy_url=POST_OF_IT.format(8), buy_price_gbp=22.0, ingested_at=ago(40))
    assert hold_of(shelf).offer.price == 22.0
    checks(shelf, "aloy", ("expired", ASKS.format(30.0), 30), (*BUSY, 5))
    assert hold_of(shelf).offer.price == 30.0, "read after the post, and not when the page was first found dearer"
    checks(shelf, "aloy", ("sold", "sold out", 4), (*BUSY, 2))
    assert hold_of(shelf).offer is None


def test_a_first_doubt_hides_no_newer_post(shelf):
    from app.services import link_checker

    at_argos(shelf, "aloy", 22.0, 60)
    with shelf.state.session_factory() as db:
        link_checker.apply_check(db.get(Deal, "aloy"), link_checker.LinkCheck("sold", "out of stock"), ago(47))
        db.commit()
    checks(shelf, "aloy", (*BUSY, 40), (*BUSY, 20))
    at_argos(shelf, "b", 21.0, 2)
    checks(shelf, "aloy", (*BUSY, 1))
    assert hold_of(shelf).offer.price == 21.0


@pytest.mark.parametrize("fields, now", [
    (dict(link_status="sold", link_status_detail="sold out", link_dead_since=ago(50), link_checked_at=ago(1), link_unknown_streak=2), 22.0),
    (dict(link_status="sold", link_status_detail="sold out", link_dead_since=ago(50), link_checked_at=ago(1)), None),
    (dict(link_status="live", link_status_detail="in stock at £24.00", link_checked_at=ago(1)), 24.0), (dict(link_status="live", link_status_detail="HTTP 429", link_checked_at=ago(1), link_unknown_streak=1), 22.0)])
def test_a_deal_checked_before_the_app_kept_the_answers(shelf, fields, now):
    at_toytown(shelf, "aloy", 20.0, 60, **fields)
    checked(shelf, "post", retailer="Toytown (via HotUKDeals)", buy_url=POST_OF_IT.format(8), buy_price_gbp=22.0, ingested_at=ago(30))
    for _ in range(2):
        h = hold_of(shelf)
        assert (h.offer.price if h.offer else None) == now
        checks(shelf, "aloy", (*BUSY, 0.5))  # and what was known is kept from here on


@pytest.mark.parametrize("back, now", [("in stock at £23.00", 23.0), ("in stock", 30.0), ("page reachable", 30.0)])
def test_a_page_that_had_none_and_has_it_again(shelf, back, now):
    from app.services import page_answer

    at_toytown(shelf, "aloy", 30.0, 47)
    checks(shelf, "aloy", ("sold", "sold out", 8), (*BUSY, 7))
    assert hold_of(shelf).offer is None
    checks(shelf, "aloy", ("live", back, 5), (*BUSY, 1))
    assert hold_of(shelf).offer.price == now
    with shelf.state.session_factory() as db:
        assert not page_answer.read(db.get(Deal, "aloy")).get("gone")


def test_one_page_under_two_shop_names_is_one_offer(client, shelf):
    at_toytown(shelf, "aloy", 22.0, 50)
    at_toytown(shelf, "again", 22.0, 20, retailer="The Toy Shop")
    assert "Also at" not in page_of(client, "/holds/77037?deal=aloy")
    at_argos(shelf, "other", 24.0, 10)
    assert "Also at" in page_of(client, "/holds/77037?deal=aloy")


def test_a_first_doubt_takes_nothing_off(shelf):
    from app.services import link_checker

    at_argos(shelf, "aloy", 22.0, 30)
    for hours, there in ((9, True), (5, False)):
        with shelf.state.session_factory() as db:
            link_checker.apply_check(db.get(Deal, "aloy"), link_checker.LinkCheck("sold", "out of stock"), ago(hours))
            db.commit()
        assert bool(hold_of(shelf).offer) is there, "as on the feed: only the second time in a row counts"


def test_a_deal_that_was_reported_moves_on_from_a_page_that_had_it(client, shelf):
    import json

    at_toytown(shelf, "aloy", 22.0, 47, also_at_json=json.dumps([{"retailer": "Smyths", "url": SMYTHS, "price_gbp": 29.99}]))
    checks(shelf, "aloy", ("live", "in stock at £22.00", 5))
    login(client)
    assert client.post("/deals/aloy/out-of-stock").status_code == 200
    h = hold_of(shelf)
    assert (h.offer.shop, h.offer.price, h.others) == ("Smyths", 29.99, [])


def test_the_answers_are_of_the_page_the_deal_has_now(shelf):
    from app.services import page_answer

    at_toytown(shelf, "aloy", 22.0, 50)
    checks(shelf, "aloy", ("sold", "sold out", 5))
    change(shelf, "aloy", buy_url=SMYTHS, retailer="Smyths", link_status="unchecked", link_status_detail="", link_checked_at=None)
    assert hold_of(shelf).offer.price == 22.0
    with shelf.state.session_factory() as db:
        db.get(Deal, "aloy").page_answer_json = "{not json"
        assert page_answer.read(db.get(Deal, "aloy")) == {}


def test_the_users_own_deal_hears_what_its_page_says(client, shelf):
    at_argos(shelf, "mine", 22.0, 10, owner_user_id=me(shelf))
    assert "The deal you came from was" not in page_of(client, "/holds/77037?deal=mine") and hold_of(shelf).offer is None, "a scan is no offer for the list"
    at_argos(shelf, "later", 30.0, 2)
    page = page_of(client, "/holds/77037?deal=mine")
    assert "The deal you came from was £22.00 at Argos. It is £30.00 there now." in page
    change(shelf, "later", link_status="sold", link_status_detail="Out of stock", link_dead_strikes=2, link_checked_at=ago(1))
    assert "It has sold out there since." in page_of(client, "/holds/77037?deal=mine")


@pytest.mark.parametrize("answer, says", [(("live", "in stock at £17.00"), "It is £17.00 there now."), (("expired", ASKS.format(39.99)), "It is £39.99 there now."), (("sold", "sold out"), "It has sold out there since.")])
def test_the_users_own_deal_has_a_link_check_too(client, shelf, answer, says):
    at_toytown(shelf, "mine", 22.0, 10, owner_user_id=me(shelf))
    checks(shelf, "mine", (*answer, 1))
    assert says in page_of(client, "/holds/77037?deal=mine")


def test_the_users_own_deal_and_a_price_the_app_noted(client, shelf):
    at_argos(shelf, "mine", 22.0, 10, owner_user_id=me(shelf))
    noted(shelf, ARGOS, 26.5, 1)
    assert "It is £26.50 there now." in page_of(client, "/holds/77037?deal=mine")
    from app.services import page_price

    with shelf.state.session_factory() as db:
        page_price.attach(db, [deal := db.get(Deal, "mine")])
        assert not hasattr(deal, "page_now"), "the card of a scan stays as it was"


@pytest.mark.parametrize("words, page_asks, now", [
    ("Use code TOYS20 at checkout for 20% off", 25.0, 20.0), ("Use code TOYS20 at checkout for 20% off", 39.99, 39.99), ("20% off with code TOYS20", 25.5, 20.0), ("20% off with code TOYS20", 26.5, 26.5),
    ("£5 off with code TOYS5", 25.0, 20.0), ("£5 off with code TOYS5", 27.0, 27.0), ("Use code TOYS at checkout", 28.0, 20.0), ("Use code TOYS at checkout", 33.0, 33.0), ("", 25.0, 25.0)])
def test_a_code_is_good_for_as_much_as_it_takes_off(client, shelf, words, page_asks, now):
    at_toytown(shelf, "aloy", 20.0, 50, raw_text=words)
    checks(shelf, "aloy", ("expired", ASKS.format(page_asks), 1))
    h = hold_of(shelf)
    assert h.offer.price == now and h.offer.code is (now == 20.0)
    assert ("with a code" in page_of(client, "/holds")) is ("with a code" in page_of(client, "/holds/77037")) is (now == 20.0)


def test_the_price_with_the_code_and_the_one_on_the_page_are_both_true(client, shelf):
    at_toytown(shelf, "page", 25.0, 50)
    checks(shelf, "page", ("live", "in stock at £25.00", 1.01))
    at_toytown(shelf, "code", 20.0, 10, raw_text="Use code TOYS20 at checkout for 20% off")
    checks(shelf, "code", ("expired", ASKS.format(25.0), 1))
    assert hold_of(shelf).offer.price == 20.0
    page = page_of(client, "/holds/77037?deal=page")
    assert "The deal you came from was" not in page and "Also at" in page and "£20.00" in page


@pytest.mark.parametrize("before", ['{"left": [{"url": "https://toytown.example/products/lego-77037", "shop": "Toytown", "price": 20.0, "answer": {"gone": "sold out", "seen_at": "2026-12-20T10:00:00+00:00"}}]}',
                                    '{"buy_price_gbp": 20.0}'], ids=["now", "moved before the app kept the pages"])
@pytest.mark.parametrize("how", ["posted", "noted"])
def test_a_code_does_not_move_with_the_deal(shelf, before, how):
    checked(shelf, "aloy", title=ALOY + " with code TOYS20", raw_text="Use code TOYS20 for 20% off", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=25.0, ingested_at=ago(50), before_move_json=before)
    if how == "posted":
        checked(shelf, "dearer", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=30.0, ingested_at=ago(2))
    else:
        noted(shelf, SMYTHS, 30.0, 2)
        from app.services import page_price

        with shelf.state.session_factory() as db:
            page_price.attach(db, [deal := db.get(Deal, "aloy")])
            assert deal.page_now["price"] == 30.0, "its card on the feed says so too"
    h = hold_of(shelf)
    assert h.offer.price == 30.0 and not h.offer.code


def test_a_code_does_not_help_the_second_shop_either(shelf):
    import json

    left = [{"url": TOYTOWN, "shop": "Toytown", "price": 20.0, "answer": {"gone": "sold out", "seen_at": ago(40).isoformat()}},
            {"url": SMYTHS, "shop": "Smyths", "price": 25.0, "answer": {"price": 30.0, "price_at": ago(20).isoformat(), "gone": "", "seen_at": ago(20).isoformat()}}]
    at_argos(shelf, "aloy", 27.0, 50, raw_text="Use code TOYS20 for 20% off", before_move_json=json.dumps({"left": left}))
    h = hold_of(shelf)
    assert [(o.shop, o.price) for o in (h.offer, *h.others)] == [("Argos", 27.0), ("Smyths", 30.0)]


def test_the_newest_code_counts(shelf):
    at_toytown(shelf, "aloy", 20.0, 50, raw_text="Use code TOYS20 for 20% off")
    at_toytown(shelf, "newer", 24.0, 10, raw_text="Use code TOYS5 at checkout")
    h = hold_of(shelf)
    assert (h.offer.price, h.others) == (24.0, [])


def test_a_price_seen_again_to_the_penny(shelf):
    at_argos(shelf, "aloy", 23.99, 100)
    at_argos(shelf, "dearer", 24.39, 50)
    noted(shelf, ARGOS, 24.39, 2)
    h = hold_of(shelf)
    assert h.offer.price == 24.39 and datetime.now(timezone.utc) - h.offer.seen < timedelta(hours=3), "£24.39 was seen again, not £23.99"


@pytest.mark.parametrize("read", ["by the link check", "noted"])
def test_a_page_that_was_posted_again_after_the_dismissal_is_back(shelf, read):
    at_argos(shelf, "old", 22.0, 50)
    dismiss(shelf, "old")
    assert hold_of(shelf).offer is None
    noted(shelf, ARGOS, 19.5, 40)
    assert hold_of(shelf).offer is None, "a new price on a page nobody posted again does not bring it back"
    at_argos(shelf, "new", 21.0, 5, url=POST_OF_IT.format(8), retailer="Argos (via HotUKDeals)")
    assert hold_of(shelf).offer.price == 21.0
    if read == "noted":
        noted(shelf, ARGOS, 19.5, 1)
    else:
        checks(shelf, "old", ("live", "in stock at £19.50", 1))
    assert hold_of(shelf).offer.price == 19.5, "its newest price was read through the deal that was dismissed"


@pytest.mark.parametrize("url", ["https://www.smythstoys.com/", ""], ids=["the shop's front page", "no link"])
def test_a_deal_without_a_page_that_was_reported(client, shelf, url):
    checked(shelf, "aloy", retailer="Smyths", buy_url=url, buy_price_gbp=20.0, ingested_at=ago(5))
    assert hold_of(shelf).offer.price == 20.0
    login(client)
    assert client.post("/deals/aloy/out-of-stock").status_code == 200
    assert hold_of(shelf).offer is None and "It has sold out there since." in page_of(client, "/holds/77037?deal=aloy")


def test_two_posts_with_the_shops_front_page(client, shelf):
    for n, deal in enumerate(("a", "b")):
        checked(shelf, deal, retailer="Smyths", buy_url="https://www.smythstoys.com/", buy_price_gbp=20.0, ingested_at=ago(9 - n))
    login(client)
    client.post("/deals/b/out-of-stock")
    assert hold_of(shelf).offer is None


def test_one_that_was_taken_off_another_way(shelf):
    from app.services import dead_links

    at_toytown(shelf, "aloy", 22.0, 47)
    checks(shelf, "aloy", ("live", "in stock at £22.00", 5))
    with shelf.state.session_factory() as db:
        dead_links.mark_gone(db.get(Deal, "aloy"), "Out of stock")
        db.commit()
    assert hold_of(shelf).offer is None


def test_the_report_of_a_deal_names_the_cheaper_ones_too(client, shelf):
    at_argos(shelf, "aloy", 22.0, 10)
    at_argos(shelf, "blue", 26.0, 5, url="https://www.argos.co.uk/product/99")
    page = page_of(client, "/holds/77037?deal=blue")
    also = page[page.index("data-others"):page.index('id="sources"')]
    assert "£22.00" in also and "£26.00" not in also


def test_the_same_price_at_the_same_shop_is_no_other_offer(client, shelf):
    at_argos(shelf, "page", 22.0, 5)
    at_argos(shelf, "post", 22.0, 5, url=POST_OF_IT.format(3), retailer="Argos (via HotUKDeals)")
    for deal in ("page", "post"):
        page = page_of(client, f"/holds/77037?deal={deal}")
        assert "data-others" not in page and "The deal you came from was" not in page


@pytest.mark.parametrize("detail, says", [("redirected to homepage", "That page is gone."), ("redirected to search results", "That page is gone."), ("eBay: listing ended", "That page is gone."),
                                          ("HTTP 410", "That page is gone."), ("this version is sold out", "It has sold out there since."), ("Amazon: currently unavailable", "It has sold out there since.")])
def test_what_became_of_the_page(client, shelf, detail, says):
    at_toytown(shelf, "aloy", 22.0, 10)
    checks(shelf, "aloy", ("expired", detail, 1))
    assert says in page_of(client, "/holds/77037?deal=aloy")


def test_now_is_said_of_a_price_that_still_stands(client, shelf):
    at_argos(shelf, "aloy", 22.0, 30)
    checked(shelf, "post", retailer="Argos (via HotUKDeals)", buy_url=POST_OF_IT.format(1), buy_price_gbp=21.0, ingested_at=ago(5))
    assert "It is £21.00 there now." in page_of(client, "/holds/77037?deal=aloy")
    checks(shelf, "post", ("expired", "HTTP 404", 1))
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "It was £21.00 there later." in page and "there now" not in page


def test_a_hit_of_a_deal_that_moved_before_the_app_kept_the_pages(shelf):
    checked(shelf, "aloy", retailer="Smyths", buy_url=SMYTHS, buy_price_gbp=25.0, ingested_at=ago(50), before_move_json='{"buy_price_gbp": 22.0}')
    watch(shelf, last_hit_title=ALOY, last_hit_price_gbp=22.0, last_hit_url=TOYTOWN, last_hit_shop="Toytown", last_hit_at=ago(49.95), hits=1)
    h = hold_of(shelf)
    assert (h.offer.price, h.others) == (25.0, []), "the first shop had none, or the deal would not have moved"


def test_a_page_that_moved_keeps_its_answer(shelf):
    import json

    at_toytown(shelf, "aloy", 22.0, 50, also_at_json=json.dumps([{"retailer": "Smyths", "url": SMYTHS, "price_gbp": 29.99}]))
    checks(shelf, "aloy", ("expired", ASKS.format(24.99), 30), move=True)
    with shelf.state.session_factory() as db:
        deal = db.get(Deal, "aloy")
        assert deal.retailer == "Smyths" and deal.page_answer_json == "{}"
    checks(shelf, "aloy", ("live", "in stock at £28.00", 2), (*BUSY, 1))
    h = hold_of(shelf)
    assert [(o.shop, o.price) for o in (h.offer, *h.others)] == [("Toytown", 24.99), ("Smyths", 28.0)]


def test_a_price_read_two_days_before_nobody_could_check_is_too_old(shelf):
    at_toytown(shelf, "aloy", 22.0, 150)
    checks(shelf, "aloy", ("live", "in stock at £21.00", 100), (*BUSY, 60), (*BUSY, 40))
    with shelf.state.session_factory() as db:
        assert db.get(Deal, "aloy").link_status_detail == "could not be checked for 2 days"
    assert hold_of(shelf).offer is None
    checks(shelf, "aloy", ("live", "in stock at £21.00", 30), (*BUSY, 20), (*BUSY, 10))
    assert hold_of(shelf).offer.price == 21.0, "read thirty hours ago"


def test_one_in_stock_yesterday_that_nobody_could_check_since(shelf):
    at_toytown(shelf, "aloy", 22.0, 150)
    checks(shelf, "aloy", ("live", "in stock", 30), (*BUSY, 20), (*BUSY, 10))
    assert hold_of(shelf).offer.price == 22.0
    checks(shelf, "aloy", ("live", "in stock", 60), (*BUSY, 20), (*BUSY, 10))
    assert hold_of(shelf).offer is None


@pytest.mark.parametrize("hours, there", [(60, False), (12, True)])
def test_a_price_noted_of_a_page_nobody_can_check(shelf, hours, there):
    at_toytown(shelf, "aloy", 22.0, 150)
    checks(shelf, "aloy", (*BUSY, 140), (*BUSY, 20), (*BUSY, 10))
    assert hold_of(shelf).offer is None
    noted(shelf, TOYTOWN, 21.0, hours)
    o = hold_of(shelf).offer
    assert (o and o.price) == (21.0 if there else None)


def test_in_stock_says_nothing_of_the_price(shelf):
    at_toytown(shelf, "aloy", 22.0, 50)
    at_toytown(shelf, "newer", 27.0, 20)
    checks(shelf, "aloy", ("live", "in stock", 5))
    assert hold_of(shelf).offer.price == 27.0


def test_what_the_page_asks_now_is_with_a_code(client, shelf):
    at_toytown(shelf, "aloy", 25.0, 50)
    noted(shelf, TOYTOWN, 15.0, 5, title=ALOY + " with code TOYS15")
    assert "It is £15.00 there now with a code." in page_of(client, "/holds/77037?deal=aloy")


def test_a_post_that_is_gone_says_nothing_of_the_shop(shelf):
    at_argos(shelf, "page", 22.0, 30)
    checked(shelf, "post", retailer="Argos (via HotUKDeals)", buy_url=POST_OF_IT.format(1), buy_price_gbp=22.0, ingested_at=ago(5), link_status="expired", link_status_detail="HTTP 404",
            link_dead_strikes=2, link_checked_at=ago(1))
    assert hold_of(shelf).offer.price == 22.0


# ---- which offer stands on the watchlist entry (fourth review) ----
def entry(app):
    with app.state.session_factory() as db:
        row = db.query(WatchItem).one()
        return row.hits, row.last_hit_price_gbp, row.last_hit_url, row.last_hit_at


OTHER = "https://www.argos.co.uk/product/501"


@pytest.mark.parametrize("post, takes_its_place", [
    (POST.replace(SHOP, OTHER).replace("£23.99", "£27.50"), False), (POST.replace(SHOP, OTHER).replace("£23.99", "£22.50"), True)], ids=["dearer elsewhere", "cheaper elsewhere"])
def test_an_offer_that_was_kept_back_does_not_hide_a_better_one(shelf, phone, post, takes_its_place):  # noqa: F811
    watchlist = shelf.state.worker_pool.watchlist
    watch(shelf)
    posted(shelf)
    assert entry(shelf)[:3] == (1, 23.99, SHOP)
    watchlist.not_wanted = lambda hit: "dear"
    posted(shelf, post, OTHER)
    hits, price, *_ = entry(shelf)
    assert len(phone.got) == 1 and hits == 1 and (price != 23.99) is takes_its_place
    with shelf.state.session_factory() as db:
        db.query(WatchItem).update({"last_hit_at": ago(24 * 20), "last_hit_price_gbp": 23.99, "last_hit_url": SHOP})
        db.commit()
    watchlist.invalidate()
    posted(shelf, post, OTHER)
    assert entry(shelf)[1] != 23.99, "one of twenty days ago has probably gone"


def test_the_page_of_an_alert_goes_up_and_down(shelf, phone):  # noqa: F811
    watch(shelf)
    posted(shelf)
    before = entry(shelf)
    for hours, asks, now in ((-1, 27.5, 27.5), (-2, 38.0, 38.0), (-3, 23.5, 23.5), (-4, 23.99, 23.99), (-5, 90.0, 90.0), (-6, 120.0, 23.99)):
        noted(shelf, SHOP, asks, hours)
        assert hold_of(shelf).offer.price == now, "what its page asks now, and over four times as much is a slip"
    noted(shelf, SHOP, 27.5, -7, title="LEGO 75367 Venator")
    assert hold_of(shelf).offer.price == 23.99 and entry(shelf) == before and len(phone.got) == 1


def test_the_shops_lists_note_prices_in_the_same_place(app):
    assert app.state.merchant_feeds.page_prices is app.state.page_prices


def test_a_page_that_is_posted_again_dearer(client, shelf, phone):  # noqa: F811
    """In by the front door, as the forwarder sends it."""
    def comes_in(price):
        shelf.state.page_prices._looked = float("-inf")
        answer = client.post("/api/ingest", headers={"X-API-Key": shelf.state.settings.ingest_secret}, json={
            "channel_id": "77", "channel_name": "lego-restocks", "timestamp": datetime.now(timezone.utc).isoformat(), "content": "",
            "embeds": [{"title": ALOY, "url": TOYTOWN, "fields": [{"name": "Price", "value": f"£{price:.2f}"}, {"name": "Retailer", "value": "Toytown"}]}]})
        assert answer.status_code in (200, 202)

    watch(shelf)
    comes_in(22.0)
    for _ in range(100):  # the watchlist is asked after the answer
        if (before := entry(shelf))[0]:
            break
        time.sleep(0.05)
    assert before[:3] == (1, 22.0, TOYTOWN) and hold_of(shelf).offer.price == 22.0
    for price in (27.0, 35.0, 21.8, 22.0):
        comes_in(price)
        assert hold_of(shelf).offer.price == price and entry(shelf) == before


def test_a_dismissed_set_stays_away_when_its_page_gets_dearer(shelf, phone):  # noqa: F811
    watch(shelf)
    posted(shelf)
    at = entry(shelf)[3]
    checked(shelf, "aloy", retailer="LEGO", buy_url=SHOP, buy_price_gbp=23.99, ingested_at=at)
    dismiss(shelf, "aloy")
    assert hold_of(shelf).offer is None
    noted(shelf, SHOP, 27.0, -1)
    assert hold_of(shelf).offer is None
    shelf.state.worker_pool.watchlist.not_wanted = lambda hit: "dear"
    shelf.state.worker_pool.watchlist._recent.clear()
    posted(shelf, POST.replace("£23.99", "£27.00"))
    assert hold_of(shelf).offer is None and entry(shelf)[3] == at


@pytest.mark.parametrize("asks, now, code", [(25.0, 20.0, True), (35.0, 35.0, False), (19.0, 19.0, False)])
def test_an_alert_with_a_code_and_what_its_page_asks(client, shelf, phone, asks, now, code):  # noqa: F811
    watch(shelf)
    posted(shelf, f"[Embed 1]\nTitle: {ALOY} (£20 with code TOYS20)\nURL: {TOYTOWN}\nPrice: £20.00\nRetailer: Toytown", TOYTOWN)
    assert hold_of(shelf).offer.code and "with a code" in page_of(client, "/holds")
    noted(shelf, TOYTOWN, asks, -1)
    o = hold_of(shelf).offer
    assert (o.price, o.code) == (now, code)


def test_the_same_price_once_more_still_needs_the_code(shelf):
    at_toytown(shelf, "aloy", 20.0, 50, raw_text="Use code TOYS20 for 20% off")
    noted(shelf, TOYTOWN, 20.0, 5)
    o = hold_of(shelf).offer
    assert o.price == 20.0 and o.code and ago(6) < o.seen


def test_a_second_alert_takes_the_place_of_the_first(shelf, phone):  # noqa: F811
    watch(shelf)
    posted(shelf, f"[Embed 1]\nTitle: {ALOY}\nURL: {TOYTOWN}\nPrice: £20.00\nRetailer: Toytown", TOYTOWN)
    shelf.state.worker_pool.watchlist._recent.clear()
    posted(shelf)
    assert len(phone.got) == 2 and entry(shelf)[:3] == (2, 23.99, SHOP)


def test_only_pages_of_deals_and_of_sets_to_hold_are_noted(shelf, phone):  # noqa: F811
    pages = shelf.state.page_prices

    def noted_now():
        pages._looked = float("-inf")
        return pages.note(SHOP, ALOY, 27.0)

    assert not noted_now()
    watch(shelf)
    posted(shelf)
    assert noted_now()
    with shelf.state.session_factory() as db:
        db.query(WatchItem).update({"source": "manual"})
        db.commit()
    assert not noted_now()
    pages.session_factory = lambda: pytest.fail("a shop's list has thousands of products: no look into the database for each")
    assert not pages.note(TOYTOWN, ALOY, 27.0)


def test_a_price_with_a_code_that_was_posted_later(client, shelf):
    at_toytown(shelf, "aloy", 25.0, 50)
    noted(shelf, TOYTOWN, 20.0, 5, title=ALOY + " with code TOYS20")
    page = page_of(client, "/holds/77037?deal=aloy")
    assert "with a code" in page and "£20.00" in page
    checks(shelf, "aloy", ("live", "in stock at £25.00", 1))
    h = hold_of(shelf)
    assert (h.offer.price, h.offer.code) == (20.0, True), "the page asks what it asked, and the code takes £5 off"


def test_a_part_of_the_set_never_stands_on_the_entry(shelf, phone):  # noqa: F811
    watch(shelf)
    posted(shelf)
    before = entry(shelf)
    posted(shelf, f"[Embed 1]\nTitle: LEGO 77037 Aloy Minifigure\nURL: {OTHER}\nPrice: £4.00\nRetailer: Argos", OTHER)
    assert entry(shelf) == before and len(phone.got) == 1 and hold_of(shelf).offer.price == 23.99


def test_an_entry_of_the_users_own_is_written_at_once(shelf):
    watch(shelf, source="")
    shelf.state.worker_pool.watchlist.check(POST, [SHOP], "x")
    assert entry(shelf)[:2] == (1, 23.99)


def test_one_that_was_kept_back_twice_on_two_pages_stays_dismissed(shelf, phone):  # noqa: F811
    watchlist = shelf.state.worker_pool.watchlist
    watch(shelf)
    watchlist.not_wanted = lambda hit: "dear"
    posts = [(POST, SHOP), (POST.replace(SHOP, OTHER).replace("£23.99", "£24.50"), OTHER)]
    for post, url in posts:
        posted(shelf, post, url)
    first = ago(20).replace(tzinfo=None)
    with shelf.state.session_factory() as db:
        db.query(WatchItem).update({"last_hit_at": first})
        db.commit()
    for _ in range(3):
        watchlist.invalidate()
        for post, url in posts:
            posted(shelf, post, url)
    assert entry(shelf)[3].replace(tzinfo=None) == first, "neither page is news"
