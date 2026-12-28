"""What the week of sneaker orders showed (22 to 28 Dec 2026): the most ordered shoes were mostly not worth more than they cost."""

import pytest

from app.models import DropItem
from app.services import drop_items, streetwear
from app.services.normalizer import is_single_card


@pytest.mark.parametrize("title", [
    "Nike Air Force 1 Low Protro Kobe Bryant IV4920-001", "Nike Kobe Air Force 1 Low Protro 'Coals'", "Jordan Hydro XI Space Jam Men's Slides FN2452-001",
    "Nike Mind 001 Men's Pre-Game Mules HQ4307-001", "Nike Mind 001 Women's Pre-Game Mules HQ4309-610", "Nike Mind 001 Men's Pre-Game Mules HQ4307-401",
    "AIR JORDAN 11 HYDRO SLIDES 'SPACE JAM'", "Jordan 11 Retro Hydro Slides Bred", "Kobe Bryant x Nike Air Force 1 Low Protro 'Coals'", "Nike x Kobe Bryant Air Force 1 Low Protro 'Coals'"])
def test_a_shoe_that_sells_for_no_more_than_it_costs_is_an_ordinary_one(title):
    assert streetwear.edge(title, buyers=0) == ""


def test_the_slide_is_never_the_shoe_of_that_number():
    assert streetwear.read("Jordan 11 Retro Hydro Slides Bred").models == streetwear.read("Jordan Hydro XI Retro Bred").models == {"hydro11"}
    assert streetwear.read("Air Jordan 11 Retro Bred").models == {"jordan11"}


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
    assert left == {names["told"]: start + "No sign that it leaves a profit after fees", names["kobe"]: start + "A model many people look for", names["blue"]: start + "A scarce colour of its model",
                    names["palace"]: said["palace"]}


BINDER = """[Embed 1]
Author: collectorsedge.co.uk
Title: One Piece Card Game Official 9Pocket Binder Vol1 with DON Cards
URL: https://collectorsedge.co.uk/products/one-piece-card-game-official-9-pocket-binder-vol-1-with-don-cards
Status: New Product
Price: £34.99
eBay Links: [Sold](https://www.ebay.co.uk/sch/i.html?_from=R40&_nkw=One+Piece+Card+Game+Official+9Pocket+Binder+Vol1+with+DON+Cards&_sacat=0)"""


def test_the_makers_own_pocket_binder_is_no_single_card():
    assert not is_single_card(BINDER)
    assert not is_single_card("Title: One Piece Card Game Official 9-Pocket Binder 2026\nCards not included")


@pytest.mark.parametrize("title", [
    "Pokemon 9 pocket binder full of cards", "Pokemon 9-Pocket Binder with 200 holos", "Pokemon 9 Pocket Binder + 360 Pokemon cards", "Pokemon 9 pocket binder filled with rares",
    "Pokemon 9 pocket binder, Charizard 4/102", "Full Pokemon 9 pocket binder", "300+ Pokemon cards in 9-pocket binder", "Pokemon 9 pocket binder with lots of cards", "Pokemon 9 pocket binder 151 master set",
    "Official 9 pocket binder full of Pokemon cards", "Official 9-Pocket Binder with 200 Pokemon holos", "Pokemon cards binder, 200 holos", "One Piece 9 pocket binder with secret rare Luffy"])
def test_somebodys_filled_binder_still_is(title):
    assert is_single_card(f"Title: {title}")
