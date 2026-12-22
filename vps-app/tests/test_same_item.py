"""Matching eBay sales to a post. The fixture is 109 real eBay UK titles, labelled by hand: no false hit is allowed."""

import json
from collections import defaultdict
from pathlib import Path

import pytest

from app.schemas import SoldCompItem
from app.services.same_item import adds_something, agreeing, is_same_item, kind_conflict

ROWS = json.loads((Path(__file__).parent / "fixtures" / "ebay_titles.json").read_text(encoding="utf-8"))


def _comp(title, price=10.0, condition="Brand New"):
    return SoldCompItem(marketplace="eBay UK", sold_date="x", condition=condition, price_gbp=price, title=title,
                        url="https://www.ebay.co.uk/itm/1")


def test_no_false_hits_on_real_listings():
    wrong = [t for product, t, price, cond, same in ROWS if is_same_item(product, _comp(t, price, cond)) and not same]
    assert wrong == []


def test_most_genuine_listings_are_still_found():
    good = [(p, t, price, cond) for p, t, price, cond, same in ROWS if same]
    found = sum(is_same_item(p, _comp(t, price, cond)) for p, t, price, cond in good)
    assert found / len(good) >= 0.95


def test_odd_prices_are_left_out():
    by = defaultdict(list)
    for product, t, price, cond, _ in ROWS:
        by[product].append(_comp(t, price, cond))
    prices = [c.price_gbp for c in agreeing("Pokemon 151 Booster Bundle Sealed", by["Pokemon 151 Booster Bundle Sealed"])]
    assert min(prices) > 50 and len(prices) >= 9  # the £16, £26 and £37 "bundles" are gone


# Harder ones, made up after the rules were written
@pytest.mark.parametrize("post,ebay", [
    ("Nintendo Switch Pro Controller", "Nintendo Switch 2 Pro Controller New"),
    ("Apple iPhone 16 128GB", "Apple iPhone 16 Pro 128GB New Sealed"),
    ("Apple iPhone 16 128GB", "Apple iPhone 16 256GB New Sealed"),
    ("Samsung Galaxy Buds 3", "Case for Samsung Galaxy Buds 3"),
    ("Samsung Galaxy Buds 3", "Samsung Galaxy Buds 3 Pro"),
    ("Pokemon Surging Sparks Booster Box", "Pokemon Surging Sparks Booster Box Japanese"),
    ("Pokemon Surging Sparks Booster Box", "Pokemon Surging Sparks Booster Pack"),
    ("Pokemon Surging Sparks Booster Box", "3 x Pokemon Surging Sparks Booster Box"),
    ("Pokemon Destined Rivals Elite Trainer Box", "Pokemon Destined Rivals Elite Trainer Box Acrylic Case"),
    ("Pokemon Destined Rivals Elite Trainer Box", "Pokemon Destined Rivals ETB Sleeves"),
    ("LEGO Marvel 76178 Daily Bugle", "LED Light Kit for LEGO 76178 Daily Bugle"),
    ("LEGO Marvel 76178 Daily Bugle", "LEGO Spider-Man Minifigure from 76178 Daily Bugle"),
    ("LEGO Marvel 76178 Daily Bugle", "LEGO 76178 Daily Bugle Instructions Only"),
    ("Disney Lorcana Azurite Sea Illumineer's Trove", "Disney Lorcana Shimmering Skies Illumineer's Trove"),
    ("Sony WH-1000XM5 Headphones", "Sony WH-1000XM4 Headphones"),
    ("Dyson Airwrap Complete Long", "Dyson Airwrap Complete Long Storage Case"),
])
def test_lookalikes_are_refused(post, ebay):
    assert not is_same_item(post, _comp(ebay))


@pytest.mark.parametrize("post,ebay", [
    ("Pokemon TCG: Scarlet & Violet - Destined Rivals Elite Trainer Box", "Pokemon Destined Rivals ETB New Sealed Fast Post"),
    ("LEGO Marvel Super Heroes 76178 Daily Bugle Set 18+ 3772 Pieces", "LEGO 76178 Daily Bugle BNIB Free Postage"),
    ("Disney Lorcana Azurite Sea Illumineer's Trove", "Lorcana Azurite Sea Illumineers Trove Disney Sealed"),
    ("Sony WH-1000XM5 Headphones", "Sony WH-1000XM5 Wireless Headphones Black New"),
])
def test_genuine_sales_are_kept(post, ebay):
    assert is_same_item(post, _comp(ebay))


def test_a_hidden_variant_with_its_own_price_is_left_out():
    comps = [_comp("Nintendo Switch 2 Pro Controller", p) for p in (70, 72, 74)] + \
            [_comp("Nintendo Switch 2 Pro Controller Zelda", p) for p in (105, 108)]
    assert [c.price_gbp for c in agreeing("Nintendo Switch 2 Pro Controller", comps)] == [70, 72, 74]


def test_remembered_products_need_the_same_kind():
    etb = "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert kind_conflict(etb, "Pokémon Center Prismatic Evolutions Elite Trainer Box")
    assert not kind_conflict(etb, "Pokemon Prismatic Evolutions Elite Trainer Box (standard, sealed)")
    assert adds_something(etb, etb + " Case of 10") and not adds_something(etb + " Case of 10", etb + " Case of 10")


@pytest.mark.parametrize("category,kept", [("clothes", 2), ("toys", 1)])
def test_title_rules_overrule_the_ai_except_on_clothes(test_settings, category, kept):
    import asyncio
    from types import SimpleNamespace

    from app.schemas import ExtractedLead
    from app.services.research import MarketResearchEngine

    models = SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text='{"matches": [0, 1]}'))
    engine = MarketResearchEngine(test_settings, genai_client=SimpleNamespace(models=models))
    comps = [_comp("Acme Trail Jacket"), _comp("Acme Trail Jacket Shell")]
    got, _ = asyncio.run(engine.filter_comps_to_listing(ExtractedLead(title="Acme Trail Jacket", category=category), comps, None))
    assert len(got) == kept


@pytest.mark.parametrize("post,ebay,same", [
    ("LEGO Botanicals Wreath, Festive Home Decor Set 10340", "LEGO Icons 10340 Wreath New Sealed", True),
    ("Bose Ultra Open Wireless Bluetooth Earbuds - White", "Bose Ultra Open Earbuds White New Sealed", True),
    ("SAROS PS5 Game", "Saros PlayStation 5 New Sealed", True),
    ("SAROS PS5 Game", "Saros PS4", False),
    ("Razer BlackShark V2 X Wired Gaming Headset", "Razer BlackShark V2 Headset", False),
    ("Razer BlackShark V2 X Wired Gaming Headset", "Razer BlackShark V2 X Headset New", True),
])
def test_shop_padding_is_not_required(post, ebay, same):
    assert is_same_item(post, _comp(ebay)) is same


def test_a_post_with_several_products_is_split():
    from app.routers.ingest import split_products
    from app.schemas import EmbedPayload, IngestPayload

    a, b = EmbedPayload(title="Taxi Chaos 2 PS5", url="https://x/1"), EmbedPayload(title="Shinobi PS5", url="https://x/2")
    assert [p.embeds[0].title for p in split_products(IngestPayload(embeds=[a, b]))] == [a.title, b.title]
    assert len(split_products(IngestPayload(embeds=[a, EmbedPayload(description="more")]))) == 1
    assert len(split_products(IngestPayload(embeds=[a, a]))) == 1


@pytest.mark.parametrize("post,ebay,same", [  # real eBay titles, 22 Dec
    ("Ghost of Yotei PS5 Game", "Ghost of Yotei PS5 - BRAND NEW AND SEALED - FREE SHIPPING - FAST DISPATCH", True),
    ("Ghost of Yotei PS5 Game", "Sony PlayStation 5 PS5 Slim 1TB Disc Console Ghost of Yotei Gold fast ship", False),
    ("Ghost of Yotei PS5 Game", "Sony Ghost of Yotei black ps5 dualsense wireless controller brand new and boxed", False),
    ("Yakuza Kiwami 3 & Dark Ties PS5 Game", "YAKUZA KIWAMI 3 & DARK TIES STEELBOOK ONLY NEW FOIL XBOX PC PS5", False),
    ("SAROS PS5 Game", "10 x SAROS PS5 Brand New Sealed Full English Version Region Free UK", False),
    ("SAROS PS5 Game", "Saros (PS5) - completed save / platinum", False),
    ("Hot Wheels City Ultimate T-Rex Garage with 2 Toy Cars & Storage for 50+",
     "Hot Wheels City Ultimate T-Rex Garage Playset with 2 Die-Cast Cars - Fun Awaits!", True),
    ("Razer BlackShark V2 X PS, Xbox, Switch & PC Wired Gaming Headset - Black", "Razer BlackShark V2 X Gaming Headset New", True),
    ("Wahl Self Clip 360 Hair Clipper 3027079X", "Wahl Self Clip 360 Hair Clipper Brand New", True),
])
def test_real_posts_of_22_dec(post, ebay, same):
    assert is_same_item(post, _comp(ebay)) is same


def test_core_keeps_short_names_whole():
    from app.services.same_item import core, search_words

    assert core("Nintendo Switch 2 Pro Controller") == "Nintendo Switch 2 Pro Controller"
    assert search_words("Razer BlackShark V2 X PS, Xbox, Switch & PC Wired Gaming Headset - Black") == "razer blackshark v2 x headset"


def test_playset_is_not_a_variant():
    name = "Hot Wheels City Ultimate T-Rex Garage"
    comps = [_comp(name + " Playset", p) for p in (98, 104, 109)] + [_comp(name, 92), _comp(name, 60)]
    assert len(agreeing(name + " with 2 Toy Cars", comps)) >= 4


GTA = "DualSense® Wireless Controller - Grand Theft Auto VI Black Limited Edition - For PS5, PC, Mac & Mobile"


@pytest.mark.parametrize("ebay,same", [
    ("Sony PS5 DualSense Wireless Controller GTA VI Black Limited Edition New", True),
    ("PS5 DualSense Controller Grand Theft Auto 6 Limited Edition White", False),
    ("PS5 DualSense Controller Black New", False),
])
def test_playstation_direct_titles(ebay, same):
    from app.services.same_item import search_words

    assert is_same_item(GTA, _comp(ebay)) is same
    assert search_words(GTA) == "dualsense controller gta vi"


@pytest.mark.parametrize("line,price", [
    ("Price: 519.99 GBP", 519.99), ("Price: 1,519.99 GBP", 1519.99), ("Price: £80.50", 80.5), ("Price: GBP 80", 80),
    ("Price: 79.99 EUR", None), ("Price: $80", None), ("Price: 80", None),
])
def test_prices_written_as_gbp_are_read(line, price):
    from app.services.monitor_embed import read_monitor_post

    assert read_monitor_post(f"[Embed 1]\nTitle: PlayStation®5 Pro\n{line}").price == price
