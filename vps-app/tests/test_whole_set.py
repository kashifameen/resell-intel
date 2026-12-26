"""Is it the whole LEGO set, or a figure, a bag or a box from it? Titles as shops and posts write them, tried in two reviews."""

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.services import one_card
from app.services.long_holds import LongHolds, number_of
from app.services.retiring_lego import RetiringSet
from app.services.whole_set import without_the_rest

SETS = {"75367": ("LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser", 559.99), "76419": ("LEGO Harry Potter 76419 Hogwarts Castle and Grounds", 144.99),
        "77037": ("LEGO Horizon Adventures 77037 Aloy & Varl vs. Shell-Walker & Sawtooth", 39.99), "10316": ("LEGO Icons 10316 The Lord of the Rings: Rivendell", 429.99),
        "76269": ("LEGO Marvel 76269 Avengers Tower", 429.99), "75355": ("LEGO Star Wars 75355 X-Wing Starfighter", 209.99), "76210": ("LEGO Marvel 76210 Hulkbuster", 474.99),
        "60367": ("LEGO City 60367 Passenger Airplane", 89.99), "76274": ("LEGO DC 76274 Batman with the Batmobile vs. Harley Quinn and Mr. Freeze", 54.99)}


WHO = {"75367": ["admiral", "captain", "rex", "yularen"], "75355": ["luke", "skywalker"], "77037": ["aloy", "varl"], "76274": ["batman", "freeze", "harley", "quinn"]}  # lego_facts.SetFacts.who


def takes(number, title, price):
    name, rrp = SETS[number]
    known = RetiringSet(number=number, title=name, rrp=rrp, seen=datetime.now(timezone.utc), by_lego=True)
    this = LongHolds._post(known)
    return number_of(title) == number and LongHolds._is_the_set(SimpleNamespace(facts=SimpleNamespace(of=lambda n: SimpleNamespace(who=WHO[n]) if n in WHO else None)), known, this, replace(this, id="x", title=title, price=price, mine=False))


@pytest.mark.parametrize("number, title, price", [
    ("77037", "LEGO Horizon Adventures Aloy & Varl vs. Shell-Walker & Sawtooth 77037", 23.99), ("77037", "LEGO 77037 Aloy & Varl vs Shell-Walker & Sawtooth Building Set with 2 Minifigures", 23.99),
    ("75355", "LEGO Star Wars 75355 X-Wing Starfighter inc. Luke Skywalker Minifigure", 139.99), ("75355", "LEGO Star Wars 75355 UCS X-Wing Starfighter and Luke Skywalker Minifigure", 139.99),
    ("75355", "LEGO Star Wars 75355 UCS X-Wing Starfighter w/ Luke Skywalker Minifigure", 139.99), ("75355", "LEGO Star Wars 75355 UCS X-Wing Starfighter featuring Luke Skywalker Minifigure", 139.99),
    ("75355", "LEGO Star Wars X-Wing Starfighter 75355, Luke Skywalker Minifigure & R2-D2", 139.99), ("75355", "LEGO Star Wars 75355 X-Wing Starfighter (1949 pieces, 1 minifigure)", 139.99),
    ("75355", "LEGO Star Wars 75355 X-Wing Starfighter 1949 Pieces Luke Skywalker Minifigure Lightsaber", 139.99), ("76210", "LEGO Marvel Hulkbuster 76210 MK44 - 1 minifigure", 284.99),
    ("75367", "LEGO 75367 Star Wars Venator-Class Republic Attack Cruiser Brand New in Box", 400.0), ("75367", "LEGO Star Wars Venator-Class Attack Cruiser 75367 + free 40693 gift", 420.0),
    ("76419", "LEGO Harry Potter 76419 Hogwarts Castle and Grounds 18+ Box", 99.0), ("76269", "LEGO Marvel 76269 Avengers Tower - online only", 330.0)])
def test_the_whole_set_however_it_is_put(number, title, price):
    assert takes(number, title, price)


@pytest.mark.parametrize("price_of", [lambda rrp: min(15.0, 0.38 * rrp), lambda rrp: min(45.0, 0.38 * rrp)], ids=["as a figure costs", "as a rare one costs"])
@pytest.mark.parametrize("number, title", [
    ("75367", "LEGO 75367 Captain Rex figure"), ("75367", "LEGO Star Wars Admiral Yularen Minifigure sw1246 75367"), ("75367", "LEGO 75367 Venator Captain Rex minifigure with stand"),
    ("75367", "LEGO Star Wars 75367 Captain Rex and Yularen Minifigures Set"), ("75367", "LEGO Star Wars 75367 Venator - minus Rex & Yularen"), ("77037", "LEGO 77037 Sawtooth only, no figures"),
    ("77037", "LEGO 77037 Aloy & Varl figs"), ("77037", "LEGO 77037 Aloy & Varl vs. Shell-Walker & Sawtooth minifigures not included"), ("10316", "LEGO 10316 Rivendell Elrond minifigure lor105"),
    ("10316", "LEGO Rivendell 10316 Section 2 of 3"), ("10316", "LEGO Rivendell 10316 part 2"), ("10316", "LEGO 10316 Rivendell bag no. 5"), ("76269", "LEGO 76269 Avengers Tower Kevin Feige Minifigure NEW"),
    ("76274", "LEGO DC 76274 Mr. Freeze Minifigure"), ("76274", "LEGO Batman 76274 Harley Quinn Minifigure incl. bat")])
def test_a_part_of_it_is_not_the_set(number, title, price_of):
    assert not takes(number, title, round(price_of(SETS[number][1]), 2))


@pytest.mark.parametrize("title", ["LEGO 77037 Sawtooth only, no figures", "LEGO Rivendell 10316 Section 2 of 3", "LEGO Star Wars 75367 Venator without minifigures", "LEGO 10316 Rivendell bag no. 5"])
def test_some_words_are_plain_at_any_price(title):
    number = next(n for n in SETS if n in title)
    assert not takes(number, title, round(SETS[number][1] * 0.55, 2))


@pytest.mark.parametrize("words", ["£20 Clubcard only", "- £20 (selected accounts only)", "£20 instore - Leicester only", "Leicester only", "Nectar only", "18+ only", "minus 10% with code", "minus student discount"])
def test_who_may_buy_it_and_where_is_no_part_of_it(words):
    assert takes("77037", f"LEGO Horizon Adventures 77037 Aloy & Varl vs. Shell-Walker & Sawtooth {words}", 20.0)


def test_a_figure_that_is_not_in_the_name_goes_by_its_price():
    assert not takes("75367", "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser Rex only", 40.0)


def test_a_word_the_app_does_not_know_in_brackets_is_a_place():
    name = "LEGO Horizon Adventures 77037 Aloy & Varl vs. Shell-Walker & Sawtooth"
    assert takes("77037", name + " (Harborough only)", 14.0) and not takes("77037", name + " Harborough only", 14.0)


def test_what_says_nothing_of_the_set_is_left_out():
    assert without_the_rest("LEGO 75367 Venator brand new in box") == without_the_rest("LEGO 75367 Venator sealed in box") == "LEGO 75367 Venator"
    assert "40693" not in without_the_rest("LEGO 75367 Venator + free 40693 gift with purchase")


VENATOR = "LEGO Star Wars 75367 Venator-Class Republic Attack Cruiser"


@pytest.mark.parametrize("words", ["without Rex", "missing Captain Rex", "(no Captain Rex)", "excluding the Admiral", "less Rex & Yularen", "minus Rex", "no Rex", "Yularen only", "- lacking Captain Rex"])
@pytest.mark.parametrize("price", [150.0, 300.0])
def test_a_set_without_one_of_its_figures(words, price):
    assert not takes("75367", f"{VENATOR} {words}", price)


@pytest.mark.parametrize("words", ["without Rex", "missing Captain Rex"])
def test_a_set_without_a_figure_at_most_of_its_price(words):
    assert not takes("75367", f"{VENATOR} {words}", 500.0)


@pytest.mark.parametrize("words", ["minus Wrex", "without Cody", "missing the captain's stand"])
def test_a_set_without_something_the_app_does_not_know(words):
    assert not takes("76269", f"LEGO Marvel 76269 Avengers Tower {words}", 200.0)


@pytest.mark.parametrize("words", ["minus extra 10% with code TOY10", "minus an extra 10% at checkout", "minus TopCashback", "minus delivery", "minus Quidco", "minus £5", "minus BLC discount", "minus postage",
                                   "without code", "without Prime", "no code needed", "less than half price", "no minimum spend", "- John Lewis only", "- Currys only", "- C&C only", "- 24 hours only", "- NHS only",
                                   "- B&M only", "- Hamleys only", "- Sainsbury's only", "- Sainsburys only", "- The Entertainer only", "- Boxing Day only", "- click & collect only", "(in store only)"])
@pytest.mark.parametrize("price", [15.5, 22.0])
def test_a_discount_or_a_shop_is_no_part(words, price):
    assert takes("77037", f"{SETS['77037'][0]} {words}", price)


SETS |= {"60509": ("LEGO City 60509 Harbor Freight Train with Crane & Truck", 99.99), "60420": ("LEGO City 60420 Yellow Construction Excavator", 49.99), "71456": ("LEGO DREAMZzz 71456 Mrs. Castillo's Turtle Van", 44.99),
         "21362": ("LEGO Ideas 21362 Mineral Collection", 54.99)}


@pytest.mark.parametrize("number, title, price, whole", [
    ("60509", "LEGO City 60509 Harbor Freight Train with Crane & Truck", 55.0, True), ("60509", "LEGO City 60509 Harbor Freight Train with Crane & Truck - Train Crew Minifigure", 26.0, False),
    ("60509", "LEGO City 60509 Harbor Freight Train with Crane & Truck - with 3 Minifigures", 55.0, True), ("60420", "LEGO City 60420 Construction Foreman Minifigure", 13.0, False),
    ("60420", "LEGO City 60420 Yellow Construction Excavator Building Set with 2 Minifigures", 26.0, True), ("76274", SETS["76274"][0] + " - Mr. Freeze Minifigure", 18.0, False),
    ("71456", "LEGO DREAMZzz 71456 Mrs. Castillo's Turtle Van - Sainsbury's only", 22.0, True), ("71456", "LEGO DREAMZzz 71456 Mrs. Castillo's Turtle Van - Castillo only", 22.0, False),
    ("21362", "LEGO Ideas 21362 Mineral Collection - free click & collection only", 30.0, True), ("21362", "LEGO Ideas 21362 Mineral Collection £30 @ Argos - collection only", 30.0, True)])
def test_a_word_in_the_sets_own_name(number, title, price, whole):
    assert takes(number, title, price) is whole
