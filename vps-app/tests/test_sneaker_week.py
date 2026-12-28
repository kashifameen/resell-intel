"""What the week of sneaker orders showed (22 to 28 Dec 2026): the most ordered shoes were mostly not worth more than they cost."""

import pytest

from app.models import DropItem
from app.services import drop_items, streetwear


@pytest.mark.parametrize("title", [
    "Nike Air Force 1 Low Protro Kobe Bryant IV4920-001", "Nike Kobe Air Force 1 Low Protro 'Coals'", "Jordan Hydro XI Space Jam Men's Slides FN2452-001",
    "Nike Mind 001 Men's Pre-Game Mules HQ4307-001", "Nike Mind 001 Women's Pre-Game Mules HQ4309-610", "Nike Mind 001 Men's Pre-Game Mules HQ4307-401",
    "AIR JORDAN 11 HYDRO SLIDES 'SPACE JAM'", "Jordan 11 Retro Hydro Slides Bred", "Kobe Bryant x Nike Air Force 1 Low Protro 'Coals'", "Nike x Kobe Bryant Air Force 1 Low Protro 'Coals'"])
def test_a_shoe_that_sells_for_no_more_than_it_costs_is_an_ordinary_one(title):
    assert streetwear.edge(title, buyers=0) == ""


@pytest.mark.parametrize("title", ["Air Jordan Retro 11 Hydro Slides Space Jam", "Jordan 11 Space Jam Hydro Slides", "AJ11 Hydro Slides Space Jam", "Air Jordan 11 Retro - Hydro Slides Bred"])
def test_the_slide_is_never_looked_at_as_the_shoe_of_that_number(title):
    assert streetwear.edge(title, buyers=0) == "" and streetwear.edge("Air Jordan 11 Retro 'Space Jam' CT8012-900", buyers=0) == "one of the old colours"
    assert streetwear.why_not("Jordan 11 Hydro Slides Space Jam", "Jordan 11 Space Jam Hydro Slides UK 9 New") == ""


@pytest.mark.parametrize("title, partner", [("Nike x Undefeated Kobe 1 Protro", "Undefeated"), ("Nike x PJ Tucker Kobe 1 Protro", "PJ Tucker"), ("Undefeated x Nike Kobe 1 Protro", "Undefeated")])
def test_a_partner_beside_kobe_counts(title, partner):
    assert partner in streetwear.edge(title, buyers=0)


def test_slides_a_third_off_are_looked_at_as_before():
    assert streetwear.edge("Jordan Hydro 11 Retro Slides Black", 30, 55, 0) == "45% off a name that keeps its price"


def test_orders_still_open_a_search_for_it_and_say_only_what_they_are():
    assert streetwear.edge("Jordan Hydro XI Space Jam Men's Slides", buyers=57) == "57 orders in two days"


@pytest.mark.parametrize("title", ["Nike Mind 001 Men's Pre-Game Mules HQ4307-400", "Nike Mind 001 'Blackened Blue' HQ4307-400 UK 9", "Nike Mind 001 Speed Red HQ4307-101"])
def test_the_scarce_colours_of_a_common_model_are_looked_at(title):
    assert streetwear.edge(title, buyers=0) == "a scarce colour of its model"


def test_nobody_is_told_that_a_model_pays_whatever_its_colour():
    assert streetwear.edge("Nike Kobe 6 Protro 'Coals' IO6261-001", buyers=0) == "a model many people look for"


def test_cards_that_said_so_are_mended_or_leave_the_page(app):
    claim = "eBay UK not checked, value unknown. A model that sells above the shop's price"
    names = {"mules": "Nike Mind 001 Women's Pre-Game Mules HQ4309-610", "told": "Jordan Hydro XI Space Jam Slides", "kobe": "Nike Kobe 6 Protro 'Reverse Grinch'",
             "blue": "Nike Mind 001 Men's Pre-Game Mules HQ4307-400", "palace": "Palace Tri-Ferg Hood Black"}
    said = {"palace": "eBay UK not checked, value unknown. Palace often sells above the shop's price"}
    numbers = drop_items.put(app.state.session_factory, [
        {"source": "limited", "lane": "streetwear" if n == "palace" else "sneakers", "title": title, "url": f"https://www.nike.com/gb/t/{n}", "shop": "Nike", "price_gbp": 79.99, "note": said.get(n, claim)}
        for n, title in names.items()])
    drop_items.told(app.state.session_factory, [numbers["https://www.nike.com/gb/t/told"]], 1)
    drop_items.tidy(app.state.session_factory)
    with app.state.session_factory() as db:
        left = {row.title: row.note for row in db.query(DropItem)}
    start = "eBay UK not checked, value unknown. "
    assert left == {names["told"]: start + "Little or nothing is left after fees", names["kobe"]: start + "A model many people look for", names["blue"]: start + "A scarce colour of its model",
                    names["palace"]: said["palace"]}

