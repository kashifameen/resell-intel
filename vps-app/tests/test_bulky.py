"""Small, easily posted items only: furniture, big appliances, large TVs, garden and gym kit are left out."""
from __future__ import annotations

import pytest

from app.models import Deal
from app.services.claude_backlog import is_backlog_junk
from app.services.prefilter import is_bulky
from app.services.reprice import sweep_feed


@pytest.mark.parametrize("title", [
    "Habitat Dria 1 Drawer Office Desk - White",
    "Argos Home 10ft Snowy Flocked Artificial Christmas Tree",
    "Samsung 55 inch QLED 4K Smart TV",
    "Gourmia 8.5L Digital Air Fryer with Ceramic Coating - Black",
    "Mac Allister 18V Cordless 32cm Push Lawnmower",
    "Silentnight Double Mattress",
    "Rattan 4 Seater Garden Furniture Set",
    "Hotpoint Washing Machine 9kg",
    "X Rocker Gaming Chair",
    "Carrera Mountain Bike",
])
def test_big_things_are_bulky(title):
    assert is_bulky(title)


@pytest.mark.parametrize("title", [
    "Pokemon TCG Prismatic Evolutions Elite Trainer Box",
    "LEGO Icons 10293 Santa's Visit Christmas Tree",
    "LEGO Technic Mountain Bike",
    "Apple AirPods Pro 2",
    "Nintendo Switch 2 Console",
    "Dyson Airwrap Complete",
    "Razer Desk Mat XXL",
    "Steam Deck OLED 512GB",
    "Sony WH-1000XM5 Headphones",
    "Funko Pop! The Office Michael Scott at Desk",
    "Christmas Tree Decorations 24 Pack",
])
def test_small_things_are_not(title):
    assert not is_bulky(title)


def test_valuer_skips_bulky():
    assert is_backlog_junk("Habitat Office Desk - White £103")


def test_sweep_hides_bulky_deals_already_on_the_feed(app):
    def deal(i, title):
        return Deal(id=i, guild_name="G", channel_name="50-70-discount", channel_id="1", raw_text="x", title=title,
                    retailer="Argos", buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=50, avg_sold_price_gbp=110,
                    fee_amount_gbp=14, net_profit_gbp=40, net_roi_pct=80, qualified=True)
    with app.state.session_factory() as db:
        db.add_all([deal("b1", "Habitat Dria 1 Drawer Office Desk - White"), deal("b2", "Pokemon Elite Trainer Box")])
        db.commit()
    counts = sweep_feed(app.state.session_factory)
    assert counts["bulky"] == 1
    with app.state.session_factory() as db:
        assert db.get(Deal, "b1").status == "passed" and db.get(Deal, "b2").status == "new"
