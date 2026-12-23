"""Postage by parcel size: small items aren't charged a parcel rate, big boxes aren't under-charged."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models import Deal
from app.services.postage import parcel_size, postage_for, with_postage
from app.services.prefilter import no_margin_at_rrp
from app.services.reprice import reprice_postage

RUNTIME = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=25.0, min_net_profit_gbp=15.0)


@pytest.mark.parametrize("title,price,size", [
    ("Pokemon TCG Prismatic Evolutions Booster Pack", 5.99, "large_letter"),
    ("LEGO Minifigures Series 27 Blind Bag 71048", 3.99, "large_letter"),
    ("Pokemon TCG Prismatic Evolutions Booster Bundle", 32.0, "small"),
    ("Pokemon TCG Prismatic Evolutions Elite Trainer Box", 44.99, "small"),
    ("One Piece OP-09 Booster Box", 90.0, "small"),
    ("Pokemon TCG 30th Celebration Ultra Premium Collection", 169.99, "medium"),
    ("Nintendo Switch 2 Console Mario Kart Bundle", 429.99, "medium"),
    ("Nintendo Switch 2 Pro Controller", 74.99, "small"),
    ("LEGO Icons 10311 Orchid", 39.99, "small"),
    ("LEGO Technic 42171 Mercedes F1", 189.99, "large"),
    ("LEGO Harry Potter Hogwarts Express 76423", 79.99, "medium"),
    ("LEGO Star Wars UCS Millennium Falcon 75192", 734.99, "large"),
    ("Apple AirPods Pro 2", 179.0, "small"),
    ("Funko Pop! Stitch 1460", 12.0, "small"),
    # seen wrong on the live feed
    ("WWE 2K26 (Nintendo Switch 2)", 59.99, "large_letter"),
    ("NBA 2K27 Xbox Series X Game", 49.99, "large_letter"),
    ("Mafia: The Old Country - PS5 (physical)", 39.99, "large_letter"),
    ("Nex Playground Console (UK, 5 starter games)", 249.0, "medium"),
    ("Nintendo Switch 2 Console", 395.99, "medium"),
])

def test_parcel_size_from_the_title(title, price, size):
    assert parcel_size(title, price) == size


@pytest.mark.parametrize("title,price", [
    ("LEGO Pokémon 72154 Iconic Trainer Moments Poké Ball", 34.99),
    ("Pokémon TCG: Greninja ex League Battle Deck", 24.99),
    ("Pokemon TCG 30th Celebration ex Tin - Sylveon ex", 22.99),
    ("Pokemon TCG: Mega Evolution - Pitch Black Triple Pack (3 boosters)", 14.99),
])
def test_pokemon_boxes_tins_and_decks_are_parcels_not_letters(title, price):
    assert parcel_size(title, price, "trading_cards") == "small"


def test_a_single_sealed_booster_in_the_card_category_is_a_letter():
    assert parcel_size("Pokemon TCG Prismatic Evolutions Booster Pack", 5.99, "trading_cards") == "large_letter"


def test_postage_never_moves_the_wrong_way_from_your_own_rate():
    assert postage_for("large_letter", 4.5) == 1.85 and postage_for("large_letter", 1.20) == 1.20
    assert postage_for("small", 3.39) == 3.39
    assert postage_for("medium", 4.5) == 6.50 and postage_for("medium", 8.0) == 8.0
    assert postage_for("large", 4.5) == 9.99


def test_sized_settings_change_only_postage():
    sized = with_postage(RUNTIME, "Pokemon TCG Booster Pack", 5.99)
    assert sized.default_shipping_gbp == 1.85 and sized.platform_fee_pct == 13.0 and sized.min_net_profit_gbp == 15.0
    assert with_postage(sized, "LEGO Icons Orchid", 39.99).default_shipping_gbp == 4.5  # re-sizing starts from yours
    off = SimpleNamespace(**vars(RUNTIME), size_based_postage=False)
    assert with_postage(off, "Pokemon Booster Pack", 5.99) is off


def test_cheap_postage_can_rescue_a_small_flip_at_the_free_filter():
    # £20 item with a £45 old price on a restock feed: £45 - 13% - £4.50 - £20 = £14.65 (under the £15 bar)
    # posted as a large letter it is £45 - 13% - £1.85 - £20 = £17.30, so it is worth checking
    post = "[Embed 1]\nTitle: Pokemon TCG Sleeved Booster\nURL: https://www.shop.co.uk/p/1\nPrice: £20.00\nOld Price: £45.00"
    assert not no_margin_at_rrp(post, [], RUNTIME, "restock-oos-monitor")


def test_open_deals_are_repriced_once_with_sized_postage(app, test_settings):
    def deal(i, title, buy, sold):
        return Deal(id=i, guild_name="G", channel_name="c", channel_id="1", raw_text="x", title=title, retailer="Shop",
                    buy_url="https://www.shop.co.uk/p/1", buy_price_gbp=buy, avg_sold_price_gbp=sold, fee_pct_used=13.0,
                    fee_amount_gbp=round(sold * 0.13, 2), shipping_gbp=4.5,
                    net_profit_gbp=round(sold * 0.87 - 4.5 - buy, 2), net_roi_pct=0, qualified=False)
    with app.state.session_factory() as db:
        db.add_all([deal("pack", "Pokemon TCG Prismatic Evolutions Booster Pack", 6.0, 27.0),
                    deal("etb", "Pokemon TCG Prismatic Evolutions Elite Trainer Box", 45.0, 110.0)])
        db.commit()
    counts = reprice_postage(app.state.session_factory, test_settings)
    assert counts["changed"] == 1  # the ETB already used the small-parcel rate
    with app.state.session_factory() as db:
        pack = db.get(Deal, "pack")
        assert pack.shipping_gbp == 1.85 and pack.net_profit_gbp == pytest.approx(27 * 0.87 - 1.85 - 6.0, abs=0.02)
        assert db.get(Deal, "etb").shipping_gbp == 4.5


def test_card_shows_the_parcel_used(app, client):
    from conftest import login

    with app.state.session_factory() as db:
        db.add(Deal(id="ultra", guild_name="G", channel_name="c", channel_id="1", raw_text="x",
                    title="Pokemon TCG 30th Celebration Ultra Premium Collection", retailer="Argos",
                    buy_url="https://www.argos.co.uk/p/1", buy_price_gbp=169.99, avg_sold_price_gbp=335.0,
                    fee_amount_gbp=43.55, shipping_gbp=6.5, net_profit_gbp=115.0, net_roi_pct=67, qualified=True))
        db.commit()
    html = login(client).get("/").text
    assert 'data-parcel="medium"' in html and "Medium parcel" in html and "£6.50" in html
