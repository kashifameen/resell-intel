"""What the third review of the resell lanes found (25 Dec 2026): a sentence about another size, sales that name the size the post leaves out, and what
was stored or posted before the size, storage or console of a field came to stand behind the title.

Shops, posts and prices here are made up. Titles are the kind that shops and sellers really write."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, MutedProduct, Raffle, SoldComp, User, WatchItem
from app.services import mutes
from app.services.normalizer import flatten_payload
from app.services.one_card import same_page_product
from app.services.page_price import PagePrices
from app.services.product_key import plain_title, product_key
from app.services.product_memory import _another_on_the_radar
from app.services.reprice import rekey_products
from app.services.said_elsewhere import full_title, split_told
from app.services.same_item import agreeing
from app.services.watchlist import Watchlist
from app.services.worker import get_or_create_runtime_settings
from test_drop_calendar import GAME, XMAS, World, _take
from test_hobby_boxes import launch  # noqa: F401  (a post goes in, the worker prices it on these sales, the alerts come out)
from test_matching_fixes import ARGOS, deals, post, sales, same
from test_one_card import _add, _card, _deal, _ids

CURRYS, NOTINO = "https://www.currys.co.uk/products/x-10290001.html", "https://www.notino.co.uk/creed/aventus/p-123/"
CREED = "Creed Aventus Eau de Parfum 100ml"


def field(name, value, title):
    return f"[Embed 1]\nTitle: {title}\nURL: {ARGOS}\nPrice: £20.00\n{name}: {value}"


def priced(app, launch, sold, payload):  # noqa: F811
    launch(sold, payload)
    return deals(app)


# ---- 1. and 2. a sentence about the other storage --------------------------------------------------------------------------------------
QUEST = sales((240, 6, "Meta Quest 3S 128GB VR Headset New Sealed"), (300, 6, "Meta Quest 3S 256GB VR Headset New Sealed"))
OTHER_SIZE = ["Lowest price yet. The 256GB version is £289.", "128GB £160, 256GB model £219", "Upgrade to the 256GB model for £60 more"]


@pytest.mark.parametrize("about", OTHER_SIZE)
def test_a_sentence_about_the_other_storage_says_nothing_of_this_one(app, launch, about):  # noqa: F811
    assert "256" not in full_title("Meta Quest 3S VR Headset", f"{about}\n{field('Shop', 'Argos', 'Meta Quest 3S VR Headset')}")
    assert all(worth < 260 for _, _, worth in _worth(app, launch, QUEST, post("Meta Quest 3S VR Headset", 199, about=about)))


@pytest.mark.parametrize("about", OTHER_SIZE)
def test_a_sentence_about_the_other_storage_does_not_contradict_the_title(app, launch, about):  # noqa: F811
    (title, tier, worth), = priced(app, launch, QUEST, post("Meta Quest 3S 128GB VR Headset", 160, about=about))
    assert title == "Meta Quest 3S 128GB VR Headset" and tier == "high" and worth < 260


def test_what_a_post_says_it_is_still_counts():
    name = "Meta Quest 3S VR Headset"
    assert full_title(name, f"This is the 128GB model.\n{field('Shop', 'Argos', name)}").endswith(" 128GB")
    assert full_title(f"{name} 256GB", f"It's only the 128GB version\n{field('Shop', 'Argos', name)}") == ""
    assert full_title(f"{name} 256GB", field("Storage", "128GB", name)) == ""


def _worth(app, launch, sold, payload):  # noqa: F811
    found = priced(app, launch, sold, payload)
    assert found
    return found


# ---- 3. the smallest storage, when it has 1TB ------------------------------------------------------------------------------------------
DISK = "SanDisk Extreme Portable SSD"


def test_a_disk_without_its_size_is_not_priced_as_the_bigger_one(app, launch):  # noqa: F811
    sold = sales((75, 4, f"{DISK} 1TB New Sealed"), (125, 6, f"{DISK} 2TB New Sealed"), (230, 4, f"{DISK} 4TB New Sealed"))
    assert agreeing(DISK, sold) == [] and priced(app, launch, sold, post(DISK, 65)) == []
    assert {round(c.price_gbp / 125) for c in agreeing(f"{DISK} 2TB", sold)} == {1}  # one that says so is priced as before


def test_sellers_who_leave_the_size_out_at_the_smallest_ones_price_still_count():
    sold = sales((75, 4, f"{DISK} 1TB New Sealed"), (74, 4, f"{DISK} New Sealed"), (125, 6, f"{DISK} 2TB New Sealed"))
    kept = agreeing(DISK, sold)
    assert len(kept) == 4 and all(c.price_gbp < 85 for c in kept)
    assert len(agreeing("Xbox Series X Console", sales((400, 5, "Microsoft Xbox Series X Console 1TB New"), (560, 5, "Microsoft Xbox Series X Console 2TB New")))) >= 5


# ---- 4. a tester ---------------------------------------------------------------------------------------------------------------------------
FULL = "Creed Aventus EDP 100ml New Sealed"


@pytest.mark.parametrize("about", ["£110 with code SAVE10 - tester", "Free delivery on this tester.", "Save £155 with this Aventus tester", "£110 with code SAVE10, tester"])
def test_with_and_free_a_few_words_before_do_not_make_a_tester_an_extra(app, launch, about):  # noqa: F811
    assert full_title(CREED, f"{about}\n{field('Shop', 'Notino', CREED)}", NOTINO).endswith(" Tester")
    assert priced(app, launch, sales((228, 6, FULL)), post(CREED, 110, NOTINO, about)) == []


@pytest.mark.parametrize("about", ["Includes a 1.7ml tester so you can try it first", "Comes with a free mini tester", "100ml bottle + free tester", "With free tester, while stocks last"])
def test_a_tester_that_comes_along_is_still_an_extra(app, launch, about):  # noqa: F811
    assert len(priced(app, launch, sales((228, 6, FULL)), post(CREED, 110, NOTINO, about))) == 1


# ---- 5. a download ---------------------------------------------------------------------------------------------------------------------
FIRE = "Fire Emblem Three Houses"


@pytest.mark.parametrize("title,beside", [
    *((f"{FIRE} (Nintendo Switch)", {name: "Digital"}) for name in ("Edition", "Version", "Variant", "Format", "Type")), (FIRE, {"Platform": "Nintendo Switch (Digital)"}),
    (FIRE, {"Platform": "Nintendo Switch", "Edition": "Digital"})])
def test_a_download_is_one_whatever_the_field_is_called(app, launch, title, beside):  # noqa: F811
    assert priced(app, launch, sales((75, 6, f"{FIRE} Nintendo Switch New Sealed")), post(title, 25, **beside)) == []


@pytest.mark.parametrize("beside", [{"Edition": "Digital Deluxe"}, {"Edition": "Standard"}, {}])
def test_a_boxed_game_keeps_its_price(app, launch, beside):  # noqa: F811
    found = priced(app, launch, sales((75, 6, f"{FIRE} Nintendo Switch New Sealed")), post(f"{FIRE} (Nintendo Switch)", 25, **beside))
    assert len(found) == (0 if "Deluxe" in str(beside) else 1)


# ---- 6. to 8. for him, for her, for both -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Tom Ford Oud Wood EDP 50ml", "Hypothetic Cedar EDP 50ml"])
def test_one_odd_sale_does_not_split_a_scent_for_both(app, launch, name):  # noqa: F811
    sold = sales((150, 9, f"{name} New Sealed"), (150, 2, f"{name} Mens New"), (100, 1, f"{name} for Women New"))
    assert {c.title for c in agreeing(name, sold)} == {f"{name} New Sealed"}
    assert len(priced(app, launch, sold, post(name, 85, NOTINO))) == 1


def test_two_sellers_on_each_side_still_show_two_scents():
    name = "Hypothetic Cedar EDP 50ml"
    assert agreeing(name, sales((150, 5, f"{name} New Sealed"), (150, 3, f"{name} Mens New"), (80, 3, f"{name} Womens New"))) == []


@pytest.mark.parametrize("name", ["Burberry Hero EDT 100ml", "Burberry Hero Parfum 50ml", "Bvlgari Man In Black EDP 100ml"])
def test_hero_is_not_her(app, launch, name):  # noqa: F811
    assert same(name, f"{name} Mens New Sealed") and same(name, f"{name} for Men New")
    assert len(priced(app, launch, sales((74, 4, f"{name} Mens New Sealed"), (74, 4, f"{name} for Men New")), post(name, 34, NOTINO))) == 1


@pytest.mark.parametrize("name", ["Burberry EDP 100ml", "Burberry for Her EDP 100ml", "Bvlgari EDP 100ml"])
def test_the_house_alone_still_has_one_for_each(name):
    assert not same(name, f"{name} Mens New Sealed")


@pytest.mark.parametrize("name,his,price,worth", [
    ("Carolina Herrera CH EDT 100ml", "Carolina Herrera CH Men EDT 100ml New", 35, 85), ("Prada Amber EDP 80ml", "Prada Amber Pour Homme EDP 80ml New", 45, 120),
    ("Roberto Cavalli EDP 75ml", "Roberto Cavalli Mens EDP 75ml New", 30, 80)])
def test_a_name_two_scents_share_is_not_priced_from_his(app, launch, name, his, price, worth):  # noqa: F811
    assert priced(app, launch, sales((worth, 6, his)), post(name, price, NOTINO)) == []


def test_a_name_in_no_list_is_not_priced_from_his_when_the_silent_sales_ask_less(app, launch):  # noqa: F811
    name = "Hypothetic Cedar EDP 100ml"
    assert agreeing(name, sales((120, 6, f"{name} Mens New"), (60, 1, f"{name} New"))) == []


# ---- 9. three silent sellers at the dearer kind's price ----------------------------------------------------------------------------------
@pytest.mark.parametrize("title,price,named,silent,worth", [
    ("Pop Mart The Monsters x Coca Cola Series Whole Set", 95, "Pop Mart Labubu Coca Cola Vinyl Face Plush Whole Set Sealed", "Labubu Coca Cola Whole Set Sealed New", 230),
    ("Throne of Glass Box Set by Sarah J. Maas", 48, "Throne of Glass Hardback Box Set Sarah J Maas New Sealed", "Throne of Glass Box Set Sarah J Maas New Sealed", 125)])
def test_silent_sales_at_the_named_kinds_price_do_not_settle_it(app, launch, title, price, named, silent, worth):  # noqa: F811
    sold = sales((worth, 7, named), (worth, 3, silent))
    assert agreeing(title, sold) == [] and priced(app, launch, sold, post(title, price)) == []
    assert len(agreeing(title, sales((worth, 2, named), (worth, 6, silent)))) >= 6  # most leave it out: there is one kind, or it says nothing
    assert {c.title for c in agreeing(title, sales((worth, 5, named), (worth / 2, 4, silent)))} == {silent}  # they agree on a price of their own


# ---- 10. one page, one card --------------------------------------------------------------------------------------------------------------
TOLD = [("Google Pixel 10 Pro", "Storage", "256GB"), ("Samsung 990 Pro SSD", "Capacity", "2TB"), ("Apple iPad Air 11 M3", "Storage", "128GB"),
        ("Taylor Swift The Life of a Showgirl", "Format", "Vinyl"), ("PlayStation 5 Slim Console", "Edition", "Digital"), ("Dior Sauvage Eau de Parfum 100ml", "Type", "Tester"),
        ("Creed Aventus Eau de Parfum 100ml", "Type", "Gift Set"), ("Pop Mart Skullpanda The Sound", "Type", "Figure"), ("Creed Aventus Eau de Parfum", "Size", "100ml"),
        ("Metroid Prime 4 Beyond", "Platform", "Nintendo Switch 2"), ("Metroid Prime 4 Beyond", "Platform", "Nintendo Switch"), ("Jellycat Bartholomew Bear", "Size", "Really Big"),
        ("Le Creuset Signature Cast Iron Round Casserole", "Size", "24cm"), ("Fourth Wing Rebecca Yarros Signed Special Edition", "Format", "Hardback"),
        ("Fourth Wing Rebecca Yarros Signed Special Edition", "Binding", "Paperback"), ("Resident Evil Requiem", "Platform", "PS5"), ("Resident Evil Requiem", "Platform", "Xbox Series X"),
        ("Resident Evil Requiem PS5", "Format", "Digital"), ("Dune Part Two Limited Edition Steelbook", "Format", "4K Ultra HD"), ("Taylor Swift The Life of a Showgirl", "Format", "Cassette")]


@pytest.mark.parametrize("title,name,value", TOLD)
def test_whatever_a_field_adds_to_the_title_can_be_taken_off_again(title, name, value):
    told = full_title(title, field(name, value, title))
    assert told not in ("", title) and split_told(told)[0] == split_told(title)[0] and split_told(told)[1] > split_told(title)[1]
    assert same_page_product(told, title) and same_page_product(title, told)


def test_two_that_say_different_things_stay_two():
    for one, other in (("Google Pixel 10 Pro 256GB", "Google Pixel 10 Pro 512GB"), ("Fourth Wing Hardback", "Fourth Wing Paperback"), ("Creed Aventus EDP 50ml", "Creed Aventus EDP 100ml Tester"),
                       ("Pop Mart Labubu Exciting Macaron Whole Set", "Pop Mart Labubu Exciting Macaron")):
        assert not same_page_product(one, other) and not same_page_product(other, one)


def test_a_phone_from_two_monitors_is_one_card_with_the_price_of_now(app):
    for deal_id, title, hours in (("one", "Google Pixel 10 Pro 256GB", 5), ("two", "Google Pixel 10 Pro", 3)):
        _add(app, _deal(deal_id, title=title, url=CURRYS, shop="Currys", category="retail_tech", net=150.0, sold=760.0, price=500.0, hours=hours))
    assert _ids(TestClient(app).get("/").text) == ["two"]
    assert PagePrices(app.state.session_factory).note(CURRYS, "Google Pixel 10 Pro 256GB", 625.0)
    assert "Now £625.00 on this page" in _card(TestClient(app).get("/").text, "two")


# ---- 11. and 12. watched and muted before the update -------------------------------------------------------------------------------------
PIXEL = "Google Pixel 10 Pro"


def _before(app, title, name, value, *, url=ARGOS, deal_id="old", price=500.0, sold=""):
    """A deal as the version before stored it: the post says the storage in a field, and the title does not have it. ``sold``: what its sales are called."""
    text, _ = flatten_payload(post(title, price, url, **{name: value}))
    deal = _deal(deal_id, title=title, url=url, shop="Argos", category="retail_tech", net=150.0, sold=760.0, price=price, hours=30)
    deal.raw_text = text
    deal.comps = [SoldComp(title=sold or f"{title} {value} New Sealed", price_gbp=760.0 + n) for n in range(5)]
    _add(app, deal)


def _watched(app, title, url=ARGOS, **more):
    with app.state.session_factory() as db:
        db.add(WatchItem(user_id=1, kind="product", term=title, note=title, product_key=product_key(title), source="auto", value_gbp=760.0, target_price_gbp=600.0, payout_gbp=650.0, last_hit_url=url,
                         last_hit_at=datetime.now(timezone.utc) - timedelta(days=5), last_hit_price_gbp=500.0, expires_at=datetime.now(timezone.utc) + timedelta(days=9), **more))
        db.commit()


def _hits(app, title, price, url=CURRYS, **beside):
    text, urls = flatten_payload(post(title, price, url, **beside))
    return [(h.title, h.profit_gbp) for h in Watchlist(app.state.session_factory, app.state.settings).check(text, urls, "uk-drops")]


def _settings(test_settings, tmp_path):
    return test_settings.model_copy(update={"version_file_path": str(tmp_path / "data" / "version.json")})


@pytest.mark.parametrize("title,name,value,told", [
    (PIXEL, "Storage", "256GB", f"{PIXEL} 256GB"), ("Hypothetic Cedar Eau de Toilette", "Size", "100ml", "Hypothetic Cedar Eau de Toilette 100ml"),
    ("Resident Evil Requiem Collector's Edition", "Platform", "PS5", "Resident Evil Requiem Collector's Edition PS5")])
def test_an_entry_from_before_the_update_still_finds_its_product(app, test_settings, tmp_path, title, name, value, told):
    _before(app, title, name, value)
    _watched(app, title)
    assert _hits(app, title, 490.0, **{name: value}) == []
    assert rekey_products(app.state.session_factory, _settings(test_settings, tmp_path))["watched"] == 1
    with app.state.session_factory() as db:
        entry = db.query(WatchItem).one()
        assert (entry.term, entry.note, entry.product_key) == (told, told, product_key(told))
    assert _hits(app, title, 490.0, **{name: value}) == [(told, 160.0)]
    assert rekey_products(app.state.session_factory, _settings(test_settings, tmp_path)) == {"watched": 0, "prices": 0, "muted": 0}


def test_an_entry_never_takes_the_size_of_another_post(app, test_settings, tmp_path):
    _before(app, PIXEL, "Storage", "256GB")
    _before(app, PIXEL, "Storage", "512GB", url=CURRYS, deal_id="big", price=700.0)
    _watched(app, PIXEL, url="https://www.very.co.uk/pixel/1.prd")  # whose post is gone: which of the two it was nobody knows
    assert rekey_products(app.state.session_factory, _settings(test_settings, tmp_path))["watched"] == 0
    with app.state.session_factory() as db:
        assert db.query(WatchItem).one().note == PIXEL
        db.query(WatchItem).one().last_hit_url = CURRYS
        db.commit()
    assert rekey_products(app.state.session_factory, _settings(test_settings, tmp_path))["watched"] == 1
    assert _hits(app, PIXEL, 490.0, ARGOS, Storage="256GB") == [] and len(_hits(app, PIXEL, 490.0, "https://www.johnlewis.com/p/1", Storage="512GB")) == 1


@pytest.mark.parametrize("title,name,value,sold", [
    (CREED, "Type", "Tester", FULL), ("PlayStation 5 Slim Console", "Edition", "Digital", "Sony PlayStation 5 Slim Console Disc Edition New"), (PIXEL, "Storage", "128GB", f"{PIXEL} 512GB New")])
def test_an_entry_priced_from_a_dearer_kind_promises_nothing(app, test_settings, tmp_path, title, name, value, sold):
    _before(app, title, name, value, sold=sold)
    _watched(app, title)
    assert rekey_products(app.state.session_factory, _settings(test_settings, tmp_path))["watched"] == 0
    assert _hits(app, title, 490.0, **{name: value}) == []


def test_what_was_muted_before_the_update_stays_muted(app):
    with app.state.session_factory() as db:
        db.add(MutedProduct(user_id=1, product_key=mutes.key_of(PIXEL), title=PIXEL, until=datetime.now(timezone.utc) + timedelta(days=12)))
        db.commit()
        assert mutes.is_muted(db, 1, PIXEL) and mutes.is_muted(db, 1, f"{PIXEL} 256GB") and not mutes.is_muted(db, 1, "Google Pixel 10 256GB")
    deal = _deal("new", title=f"{PIXEL} 256GB", url=ARGOS, shop="Argos", category="retail_tech", net=150.0, sold=760.0, price=500.0, hours=1)
    _add(app, deal)
    with app.state.session_factory() as db:
        assert mutes.users_who_muted(db, db.get(Deal, "new")) == {1}
        db.commit()
        assert mutes.unmute(db, 1, db.query(MutedProduct).one().id)
        db.commit()
        assert mutes.users_who_muted(db, db.get(Deal, "new")) == set() and not mutes.is_muted(db, 1, f"{PIXEL} 256GB")


def test_a_mute_of_one_size_leaves_the_others_alone(app):
    with app.state.session_factory() as db:
        db.add(MutedProduct(user_id=1, product_key=mutes.key_of(f"{PIXEL} 256GB"), title=f"{PIXEL} 256GB", until=datetime.now(timezone.utc) + timedelta(days=12)))
        db.commit()
        assert mutes.is_muted(db, 1, f"{PIXEL} 256GB") and not mutes.is_muted(db, 1, f"{PIXEL} 512GB") and not mutes.is_muted(db, 1, PIXEL)


# ---- 13. what other shops ask, when their posts had no such field ------------------------------------------------------------------------
METROID, PAN = "Metroid Prime 4 Beyond Limited Edition", "Le Creuset Signature Cast Iron Round Casserole Volcanic"


@pytest.mark.parametrize("title,name,value,ask,price,sold,estimated", [
    (METROID, "Platform", "Nintendo Switch 2", 130, 60, [], True),  # the console hardly changes what it costs
    (PAN, "Size", "24cm", 240, 100, sales((240, 1, f"{PAN} 24cm New")), True),  # one sale of this very size, which the estimate never goes above
    (PAN, "Size", "24cm", 240, 100, [], False), (PIXEL, "Storage", "256GB", 850, 500, [], False)])  # those shops may well mean another size
def test_shops_that_left_the_field_out_count_where_they_cannot_mislead(app, launch, title, name, value, ask, price, sold, estimated):  # noqa: F811
    for n, (shop, host) in enumerate((("Currys", "www.currys.co.uk"), ("Very", "www.very.co.uk"), ("Smyths Toys", "www.smythstoys.com"))):
        for ago in (6, 3):
            app.state.price_history.observe_shop(shop, [{"title": title, "price": ask + 3 * n, "was": None, "url": f"https://{host}/p/{n}"}], now=datetime.now(timezone.utc) - timedelta(days=ago))
    found = priced(app, launch, sold, post(title, price, **{name: value}))
    assert bool(found) is estimated and all(tier != "high" and worth <= ask for _, tier, worth in found)
    if found:
        with app.state.session_factory() as db:
            assert db.query(Deal).one().price_basis == "ask_estimate"


# ---- 14. the release radar and the kind only the shop names ----------------------------------------------------------------------------
@pytest.mark.parametrize("radar,title,known", [
    ("Iron Flame Special Edition", "Iron Flame Special Edition Hardback by Rebecca Yarros", True), ("Onyx Storm Deluxe Limited Edition", "Onyx Storm (Deluxe Limited Edition) - Rebecca Yarros Hardback", True),
    ("Pop Mart Labubu Pin for Love Series Blind Box", "Pop Mart Labubu Pin for Love Series Vinyl Plush Pendant Blind Box", True),
    ("Iron Flame Special Edition", "Iron Flame Special Edition Paperback by Rebecca Yarros", False),  # the cheaper kind is not worth what may be said of the other
    ("Pop Mart The Monsters x Coca Cola Series Whole Set", "Pop Mart The Monsters x Coca Cola Series Figures Whole Set", False),
    ("Throne of Glass Hardback Box Set", "Throne of Glass Box Set by Sarah J. Maas", False), ("Pop Mart The Monsters x Coca Cola Plush Whole Set", "Pop Mart The Monsters x Coca Cola Series Whole Set", False)])
def test_the_radars_product_is_known_again_when_the_shop_says_more(app, launch, radar, title, known):  # noqa: F811
    assert _another_on_the_radar(radar, title) is not known
    with app.state.session_factory() as db:
        db.add(Raffle(title=radar, status="open", source="radar", recommendation="enter", retail_price_gbp=50, est_resale_low_gbp=120, est_resale_high_gbp=140))
        db.commit()
    assert bool(priced(app, launch, [], post(title, 50, "https://www.smythstoys.com/uk/p/1"))) is known


# ---- 15. a drop put off and written anew -----------------------------------------------------------------------------------------------
@pytest.fixture()
def world(app, test_settings, tmp_path):
    with app.state.session_factory() as db:
        for user in db.query(User).all():
            get_or_create_runtime_settings(db, test_settings, user.id)
    return World(app, tmp_path)


FEW = {**GAME, "lane": "book", "kind": "book", "title": "The Lantern of the Few", "edition": "Signed Numbered Edition", "shop": "Goldsboro Books", "opens": "2026-12-31T10:00",
       "url": "https://goldsborobooks.com/products/the-lantern-of-the-few"}


@pytest.mark.parametrize("opens,day", [("2026-12-31T12:00", "THU 31 DEC 12:00"), ("2027-01-01T12:00", "FRI 1 JAN 12:00")])
def test_a_drop_put_off_and_reworded_on_its_page_has_a_new_time(world, opens, day):
    world.now = XMAS
    assert len(_take(world, FEW)) == 1 and len(world.tell()) == 1
    world.now += timedelta(days=1)
    row, = _take(world, {**FEW, "title": "The Lantern of the Few (Ada Inkwell)", "opens": opens})
    assert row.opens_at_uk == opens and world.tell()[0][0].startswith(f"NEW TIME {day}")
    assert not world.tell("2026-12-31T09:45")  # nobody is sent to the shop at the old hour


def test_two_pages_and_two_names_in_one_list_stay_two_drops(world):
    world.now = XMAS
    assert len(_take(world, FEW, {**FEW, "title": "The Lantern of the Many", "opens": "2026-12-31T12:00"})) == 2
    assert len(_take(world, {**FEW, "title": "The Lantern of the Few (Ada Inkwell)", "opens": "2026-12-31T12:00", "url": FEW["url"] + "-slipcase"})) == 3
