"""The TCG channel check of 23 December, evening. Every case is a real post, or a title sellers use for the same thing."""

from types import SimpleNamespace

import pytest

from app.schemas import IngestPayload
from app.services.card_games import form, is_card_game
from app.services.fast_price import plain_title, search_words
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import flatten_payload, normalize_ingest_payload
from app.services.prefilter import is_sold_out
from app.services.product_key import product_key
from app.services.same_item import is_same_item


def same(post, sale):
    return is_same_item(plain_title(post), SimpleNamespace(title=sale, condition="Brand New"))


PACK, BOX = "One Piece OP-18 Dominance of God Booster Pack", "One Piece OP-18 Dominance of God Booster Box"


@pytest.mark.parametrize("post,sale", [
    (PACK, BOX), (BOX, PACK), (PACK, f"{BOX} 24 Packs"), (BOX, "One Piece OP-18 Dominance of God Booster"),
    ("Pokemon Prismatic Evolutions: Booster Pack (10 Cards)", "Pokemon Prismatic Evolutions Booster Box"),
    ("Magic The Gathering Nauctis The Sunken Realm Collector Booster Pack", "MTG Nauctis The Sunken Realm Collector Booster Box"),
    ("Magic the Gathering Magic: The Gathering Reality Fracture Collector Booster", "MTG Reality Fracture Collector Booster Box Sealed"),
    ("Magic the Gathering Magic: The Gathering Reality Fracture Collector Booster", "MTG Reality Fracture Collector Booster Display"),
    ("MTG: Dominaria United - Collector Boosters (Pack or Box)", "Magic The Gathering Dominaria United Collector Booster Box Sealed"),
    ("Pokemon Destined Rivals Booster Pack", "Pokemon Destined Rivals Elite Trainer Box 9 Booster Packs"),
    ("Yu-Gi-Oh! Rarity Collection II Booster Pack", "Yugioh Rarity Collection II Booster Box"),
    ("One Piece TCG: Starter Deck (ST-34)", "One Piece Card Game Starter Deck ST-35 Sealed"),
])
def test_a_pack_is_never_priced_as_a_box(post, sale):
    assert not same(post, sale)


@pytest.mark.parametrize("post,sale", [
    (BOX, "One Piece Card Game OP18 The Dominance of God Booster Box Sealed"),
    (BOX, "One Piece OP 18 Dominance of God Booster Box"), (PACK, "One Piece OP18 Dominance of God Booster Pack New"),
    ("One Piece TCG: Starter Deck (ST-34)", "One Piece TCG ST34 Starter Deck"),
    ("One Piece Card Game: The Best Vol.2 (PRB-02) - Booster Box", "One Piece PRB02 Premium Booster Box The Best Vol. 2 Sealed"),
    ("Dragon Ball Super Fusion World 14 Booster Box FB14", "Dragon Ball Fusion World FB-14 Booster Box Sealed English"),
    ("Dragon Ball Super CG Masters  Booster Box  Ultra Bout 5 B32", "Dragon Ball Super Card Game Ultra-Bout 5 B32 Booster Box"),
    ("Yu-Gi-Oh! Phantom Nightmare Booster Box", "YuGiOh! Phantom Nightmare Booster Box 24 Packs"),
    ("Magic: The Gathering - Star Trek Collector Booster Box", "MTG Star Trek Collector Booster Display"),
    ("Magic: The Gathering - Star Trek Collector Booster Box", "Magic The Gathering Star Trek Collector Booster Factory Sealed Box 12 Packs"),
    ("Pokemon Prismatic Evolutions: Booster Pack (10 Cards)", "Pokemon Prismatic Evolutions Booster Pack New Sealed"),
    ("Pokemon TCG Scarlet Violet 151 UltraPremium Collection Box", "Pokemon Scarlet & Violet 151 Ultra Premium Collection Box Sealed"),
    ("Pokemon TCG Scarlet Violet 151 UltraPremium Collection Box", "Pokemon 151 UPC Ultra Premium Collection Box"),
    ("Pokemon TCG: Mega Forces Tin (1 Assorted Tin)", "Pokemon TCG Mega Forces Tin Sealed"),
    ("Ravensburger Disney Lorcana Trading Card Game Illumineer's Trove Hyperia City", "Lorcana Illumineer's Trove Hyperia City Sealed"),
])
def test_the_names_sellers_use(post, sale):
    assert same(post, sale)


@pytest.mark.parametrize("title,words", [
    ("One Piece TCG: Starter Deck (ST-34)", "one piece starter deck st 34"),
    ("Digimon Card Game Booster Box (BT-23)", "digimon booster box bt 23"),
    ("One Piece OP-13 Booster Box", "one piece op 13 booster box"),
    ("One Piece Card Game: The Best Vol.2 (PRB-02) - Booster Box", "one piece best vol 2 booster"),
    ("Magic The Gathering Nauctis The Sunken Realm Collector Booster Pack", "nauctis sunken realm collector booster pack"),
    ("MTG x Marvel: Super Heroes - Collector Booster Box", "marvel super heroes collector booster box"),
    ("Yu-Gi-Oh! Trading Card Game Maze of Muertos Booster Box (24 Packs)", "maze muertos booster box"),
    ("Dragon Ball Super CG Masters  Booster Box  Ultra Bout 5 B32", "dragon ball booster box ultra bout"),
    ("Topps Match Attax 2025/26 Mega Tin", "topps match attax 2025 26 mega tin"),  # was "s2526", which no seller writes
    ("Panini Prizm NBA 2025-26 Hobby Box", "panini prizm nba 2025 26 hobby box"),
    ("Pokemon Mega Evolution Delta Reign Booster Bundle", "mega evolution delta reign booster bundle"),
])
def test_search_words(title, words):
    assert search_words(plain_title(title)) == words


def test_other_goods_are_not_card_games():
    for title in ("No7 Laboratories Line Correcting Booster Serum 15ml", "LEGO Pokemon 72151 Eevee", "Graco Booster Basic Car Seat", "TP-Link WiFi Booster",
                  "NOCO Boost GB40 Jump Starter Booster Pack"):
        assert not is_card_game(title) and form(title) == "", title
    assert same("No7 Laboratories Line Correcting Booster Serum 15ml", "No7 Laboratories Line Correcting Booster Serum 15ml Boxed")


def test_product_keys_agree_however_the_shop_writes_it():
    assert product_key("One Piece OP-18 Dominance of God Booster Box") == product_key("One Piece TCG OP18 Dominance of God Booster Box (24x Packs)") != ""
    assert product_key("Magic: The Gathering Star Trek Collector Booster Box") == product_key("MTG Star Trek Collector Booster Box") != ""


# -- "$" in the posts of UK shops -------------------------------------------------------------------------------
def card_vault(url="https://thecardvault.co.uk/products/pokemon-tcg-scarlet-violet-151-booster-bundle", price="$24.95", option="[ATC1](http://x.co.uk/cart/1:1)"):
    fields = [("Status", "New Product"), ("Price", price), ("SKU", "pokemon-tcg-scarlet-violet-151-booster-bundle"), ('"Default Title" [44204969984238]', option)]
    return IngestPayload(channel_name="⚡┇pokemon-aio-scraper", channel_id="1", guild_name="House of Resell", embeds=[{
        "author_name": "thecardvault.co.uk", "title": "Pokemon TCG  Scarlet  Violet  151  Booster Bundle 6 Packs", "url": url,
        "fields": [{"name": n, "value": v} for n, v in fields]}])


@pytest.mark.parametrize("url,price,read", [
    ("https://thecardvault.co.uk/products/a", "$24.95", 24.95), ("https://overlordgames.co.uk/products/b", "$30.0", 30.0),
    ("https://shop.example.uk/products/c", "$1,249.00", 1249.0), ("https://thecardvault.co.uk/products/a", "£24.95", 24.95),
    ("https://thistletavern.com/products/d", "$30.0", None), ("https://example.com/shop.co.uk/e", "$30.0", None)])
def test_a_uk_shops_dollar_sign_means_pounds(url, price, read):
    text, urls = flatten_payload(card_vault(url, price))
    post = read_monitor_post(text, urls)
    assert (post.price if post else None) == read


# -- nothing to buy ---------------------------------------------------------------------------------------------
def test_a_listing_with_every_option_out_of_stock():
    text = lambda *options: flatten_payload(card_vault(option=options[0]))[0] if len(options) == 1 else "\n".join(  # noqa: E731
        f'"Size {i}" [{i}]: {o}' for i, o in enumerate(options))
    assert is_sold_out(text("OOS")) and is_sold_out(text("OOS", "OOS"))
    assert not is_sold_out(text("[ATC1](http://x.co.uk/cart/1:1)")) and not is_sold_out(text("OOS", "[ATC1](http://x)"))
    assert not is_sold_out("Title: Something\nStatus: In-Stock") and not is_sold_out("")


def test_a_sold_out_post_does_not_hide_the_restock(app, client, monkeypatch):
    """The page is added in the morning and goes on sale at noon: the noon post used to be a repeat."""
    seen, watched = [], []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: seen.append(lead) or True)
    monkeypatch.setattr(app.state.watchlist, "check", lambda *args: watched.append(args) or [])
    send = lambda option: client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret},  # noqa: E731
                                      json=card_vault(option=option).model_dump(mode="json")).json()
    assert send("OOS").get("reason") == "sold_out" and not seen and not watched
    assert send("[ATC1](http://x.co.uk/cart/1:1)")["status"] == "queued" and len(seen) == 1 and len(watched) == 1
    assert "Price: £24.95" in seen[0].unified_text and normalize_ingest_payload(card_vault())[0] is not None
