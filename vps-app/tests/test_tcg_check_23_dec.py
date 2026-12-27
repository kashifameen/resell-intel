"""The TCG channel check of 23 December, evening. Every case is a real post, or a title sellers use for the same thing."""

import hashlib
from types import SimpleNamespace

import pytest

from app.models import PricePoint, User, WatchItem
from app.schemas import IngestPayload
from app.services.card_games import form, is_card_game
from app.services.fast_price import plain_title, search_words
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import flatten_payload, normalize_ingest_payload
from app.services.price_history import PriceHistory
from app.services.product_key import product_key
from app.services.product_memory import title_tokens
from app.services.reprice import rekey_products
from app.services.same_item import is_same_item
from app.services.search_guard import SearchGuard
from app.services.stock_words import is_sold_out
from app.services.watchlist import Watchlist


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
    # found by the check: "Collection" is part of the set's name, the pack came out of a box, and the puzzle is another maker's
    ("Yu-Gi-Oh! Rarity Collection II Booster Pack", "Yugioh Rarity Collection II Sealed Box 24 Booster Packs"),
    ("One Piece Card Game EB-01 Memorial Collection Booster Pack", "One Piece EB01 Memorial Collection Extra Booster Sealed Box 24 Packs"),
    ("Pokemon TCG Surging Sparks Booster Box", "Pokemon Surging Sparks Booster Pack Fresh From Booster Box"),
    ("Ravensburger Pokemon 1000 Piece Jigsaw Puzzle", "Buffalo Games Pokemon 1000 Piece Jigsaw Puzzle New"),
    # and by the second one: a Gift Bundle is dearer, and a post that does not say what it sells is no booster box
    ("Magic: The Gathering Final Fantasy Bundle", "MTG Final Fantasy Gift Bundle Sealed"),
    ("Yu-Gi-Oh! 25th Anniversary Rarity Collection II", "Yugioh 25th Anniversary Rarity Collection II Booster Box"),
    ("One Piece Card Game Anime 25th Collection EB-02", "One Piece Card Game Anime 25th Collection EB-02 Booster Box"),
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
    ("Magic: Final Fantasy Collector Booster Box", "Magic: The Gathering - Final Fantasy Collector Booster Box Sealed"),
    ("Magic: The Gathering Final Fantasy Collector Booster Box", "Magic Final Fantasy Collector Booster Box New Sealed"),
    ("Yu-Gi-Oh! Rarity Collection II Booster Box", "Yugioh Rarity Collection II Sealed Box 24 Booster Packs"),
    ("Pokemon TCG Surging Sparks Booster Pack", "Pokemon Surging Sparks Booster Pack Fresh From Booster Box"),
    ("Pokemon TCG Prismatic Evolutions Booster Pack", "Pokemon Prismatic Evolutions Booster Pack Sealed from ETB"),
    ("Disney Lorcana Azurite Sea Gift Set 4 Booster Packs", "Disney Lorcana Azurite Sea Gift Set Box 4 Booster Packs"),
    ("Pokemon Perfect Order Build & Battle Box", "Pokemon Perfect Order Build Battle Box 4 Booster Packs"),
    ("Magic: Final Fantasy Bundle", "Magic The Gathering Final Fantasy Bundle Sealed"), ("Magic: Final Fantasy Bundle", "MTG Final Fantasy Bundle New"),
    ("Magic: Avatar The Last Airbender Scene Box", "Magic The Gathering Avatar The Last Airbender Scene Box"),
    ("Magic: Foundations Beginner Box", "Magic: The Gathering Foundations Beginner Box"),
    ("Magic: Final Fantasy Starter Kit", "Magic: The Gathering Final Fantasy Starter Kit"),
    ("Magic: The Gathering Final Fantasy Gift Bundle", "MTG Final Fantasy Gift Bundle Sealed"),
    ("Bandai One Piece OP-13 Double Pack Set", "One Piece Card Game OP-13 Double Pack Set Sealed"),
    ("Magic Mixies Magic Cauldron Bundle", "Magic Mixies Magic Cauldron Bundle New"),
    ("Bandai Gundam Exia", "Bandai Gundam Exia Model Kit 1/100"), ("Bandai Pokemon Eevee Tamagotchi", "Bandai Pokemon Eevee Tamagotchi New"),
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
    ("Pokemon Mega Evolution Delta Reign Booster Bundle", "delta reign booster bundle"),  # half the sellers leave the era out
    ("ME Delta Reign Booster Bundle", "delta reign booster bundle"), ("SWSH Astral Radiance Booster Box", "astral radiance booster box"),
    ("Pokemon Mega Evolution Booster Box", "mega evolution booster box"),  # here it is the set's own name
    # what is left would be a PlayStation bundle or somebody else's tin: the game's name stays
    ("Magic: The Gathering Final Fantasy Bundle", "magic final fantasy bundle"), ("Yu-Gi-Oh! 2025 Mega Tin", "yu gi oh 2025 mega tin"),
    ("Yu-Gi-Oh! 25th Anniversary Tin", "yu gi oh 25th anniversary tin"), ("Ravensburger Pokemon 1000 Piece Jigsaw Puzzle", "ravensburger 1000 piece jigsaw puzzle"),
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
    ("https://example.co.uk/products/f", "$30.00 USD", None), ("https://thistletavern.com/products/d", "$30.0", None), ("https://example.com/shop.co.uk/e", "$30.0", None)])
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
    assert not is_sold_out('"Small" [1]: OOS\n"12" Figure" [2]: [ATC1](http://x)')
    assert not is_sold_out("Title: Something\nStatus: In-Stock") and not is_sold_out("")


def test_a_sold_out_post_does_not_hide_the_restock(app, client, monkeypatch):
    """The page is added in the morning and goes on sale at noon: the noon post used to be a repeat."""
    seen, watched = [], []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: seen.append(lead) or True)
    monkeypatch.setattr(app.state.watchlist, "check", lambda *args, **more: watched.append(args) or [])
    send = lambda option: client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret},  # noqa: E731
                                      json=card_vault(option=option).model_dump(mode="json")).json()
    assert send("OOS").get("reason") == "sold_out" and not seen and not watched
    assert send("[ATC1](http://x.co.uk/cart/1:1)")["status"] == "queued" and len(seen) == 1 and len(watched) == 1
    assert "Price: £24.95" in seen[0].unified_text and normalize_ingest_payload(card_vault())[0] is not None


# -- what was stored under a product's old name -----------------------------------------------------------------
def test_the_watchlist_and_price_history_move_to_the_new_names(app, client, test_settings, tmp_path):
    session_factory = app.state.session_factory
    settings = test_settings.model_copy(update={"version_file_path": str(tmp_path / "data" / "version.json")})
    trek, night = "Magic: The Gathering - Star Trek Collector Booster Box", "Yu-Gi-Oh! Phantom Nightmare Booster Box"
    with session_factory() as db:
        user = db.query(User).first() or User(email="a@example.com", password_hash="x")
        db.add(user)
        db.flush()
        item = lambda title, key, **more: WatchItem(user_id=user.id, kind="product", term=title, note=title, product_key=key, source="auto", **more)  # noqa: E731
        db.add_all([item(trek, "name:booster box collector gathering magic star trek", target_price_gbp=300),
                    item(night, "name:booster box gi nightmare oh phantom yu", dismissed=True),
                    WatchItem(user_id=user.id, kind="sku", term="LEGO 76178", note="LEGO 76178 Daily Bugle", product_key="lego:76178", source="auto"),
                    WatchItem(user_id=user.id, kind="keyword", term="phantom nightmare", note="mine"),
                    PricePoint(key="a", title=trek, price_gbp=250, product_key="name:booster box collector gathering magic star trek"),
                    PricePoint(key="b", title="Mystery box", price_gbp=5, product_key="")])
        db.commit()
    assert rekey_products(session_factory, settings) == {"watched": 2, "prices": 1, "muted": 0}
    history = PriceHistory(session_factory)
    assert history.fill_in_keys() == 1 and history.fill_in_keys() == 0
    with session_factory() as db:
        rows = db.query(WatchItem).order_by(WatchItem.id).all()
        assert [r.product_key for r in rows] == [product_key(trek), product_key(night), "lego:76178", ""] and rows[1].dismissed
        assert [p.product_key for p in db.query(PricePoint).order_by(PricePoint.key)] == [product_key(trek), ""]
    hits = Watchlist(session_factory).check(f"Title: {trek}\nURL: https://shop.co.uk/products/trek\nPrice: £250", ["https://shop.co.uk/products/trek"])
    assert len(hits) == 1
    assert rekey_products(session_factory, settings) == {"watched": 0, "prices": 0, "muted": 0}  # at the next start there is nothing to do


def test_card_dead_ends_are_tried_again_with_the_better_search():
    before = lambda rules, product: hashlib.sha1(f"{rules}|{product}".encode()).hexdigest()  # noqa: E731
    for title, was in (("One Piece OP-18 Booster Box", 2), ("Yu-Gi-Oh! 2025 Mega Tin", 2), ("Topps Match Attax 2025/26 Mega Tin", 2),
                       ("Ninja Air Fryer AF100UK", 1), ("Steam Deck OLED 512GB", 1)):  # 24 Dec: matching improved for everything
        product = " ".join(sorted(title_tokens(title)))
        assert SearchGuard._key(product) not in (before(1, product), before(was, product)), title
