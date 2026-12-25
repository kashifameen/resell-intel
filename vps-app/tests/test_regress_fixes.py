"""What the branch of the resell lanes took away from what worked before, found by reviewers (25 Dec).

Channel names, orders and prices here are made up. Titles are the kind the shops and monitors really post.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.models import MutedProduct, PricePoint, WatchItem
from app.routers.ingest import handle_payload
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.claude_backlog import is_backlog_junk
from app.services.lanes import COPY, DIGITAL, NO_EDGE, PART, has_edge, never_worth, why_not_worth
from app.services.auto_watch import _model_name
from app.services.mutes import is_muted, key_of, rename_keys
from app.services.deal_feeds import to_payload
from app.services.normalizer import is_excluded_category, is_second_hand
from app.services.price_history import PriceHistory
from app.services.product_key import product_key
from app.services.raffles import is_raffle_post
from app.services.reprice import rekey_products


def _said(text: str, channel: str = "uk-drops") -> IngestPayload:
    return IngestPayload(guild_name="G", channel_name=channel, channel_id=str(sum(map(ord, channel))), category_name="MONITORS",
                         message_id=str(sum(map(ord, text))), content=text, timestamp="2026-12-24T12:00:00+00:00")


def _post(title: str, url: str, price: float, was: float | None = None, channel: str = "uk-drops") -> IngestPayload:
    fields = [EmbedFieldPayload(name="Price", value=f"£{price:.2f}")] + ([EmbedFieldPayload(name="Old Price", value=f"£{was:.2f}")] if was else [])
    return IngestPayload(**_said(title, channel).model_dump(exclude={"content", "embeds"}), embeds=[EmbedPayload(title=title, url=url, fields=fields)])


@pytest.fixture()
def door(app, monkeypatch):
    """The real way in, with what it hands to the workers."""
    app.state.queued = []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: app.state.queued.append(lead) or True)
    return app


# --------------------------------------------------------------------------------------------------- 1. raffles
RAFFLES = [
    "Do not miss the raffle! Topps Chrome Marvel Hobby Box £315 https://uk.topps.com/products/marvel",
    "Not FCFS: raffle. Pokemon 151 UPC £119.99 https://www.pokemoncenter.com/en-gb/product/151",
    "Not long left: raffle closes 6pm for the Zelda Collectors Edition https://store.nintendo.co.uk/products/zelda",
    "Now or never: raffle for the Pokemon 30th Anniversary UPC https://www.smythstoys.com/products/30th",
    "Raffle / release: 30 January, Pokemon 30th Anniversary UPC https://www.smythstoys.com/products/30th2",
    "Raffle + drop at 5pm: Labubu Macaron https://www.popmart.com/gb/products/1",
    "Raffles, release 9am: Topps Chrome Sapphire Hobby Box https://uk.topps.com/products/sapphire",
    "Enter now for the Pokemon 151 UPC at Smyths https://www.smythstoys.com/products/151",
    "Enter via Snipes app: Pokemon x Snipes ETB £54.99. Winners selected at random https://www.snipes.com/products/3",
    "Raffle for the Pokemon 30th Anniversary UPC https://www.smythstoys.com/products/30th3",
]


@pytest.mark.parametrize("text", RAFFLES)
def test_a_draw_comes_in_as_a_draw(door, text):
    assert asyncio.run(handle_payload(door, _said(text)))["reason"] == "raffle" and door.state.queued[0].kind == "raffle"


@pytest.mark.parametrize("text", [
    "Never entered a raffle? Now's the time: PS5 Pro", "No app raffle for Mega Charizard UPC", "No fee ballot: Zelda CE", "Don't skip the raffle: Zelda CE",
    "Queue is over the raffle is live, Zelda CE", "Not FCFS (raffle): 151 UPC £119", "Enter now: Mario set £60. Random selection, results Monday",
])
def test_a_no_about_something_else_is_no_denial(text):
    assert is_raffle_post(f"{text} https://www.game.co.uk/x", ["https://www.game.co.uk/x"], "uk-drops")


@pytest.mark.parametrize("text", [
    "No raffle, straight to buy", "This isn't a raffle", "This isn’t a raffle", "Not a raffle", "Without a ballot this time", "This is not going to be a raffle",
    "No queue or raffle", "No need to enter the draw", "Now FCFS instead of a raffle", "Scrapped the raffle", "Raffle: no", "Raffles & drops", "Raffles / Drops / Restocks",
    "Enter via the app for early access",
])
def test_a_drop_without_a_draw_is_still_an_ordinary_one(text):
    assert not is_raffle_post(f"Pokemon 151 ETB £49.99 https://www.smythstoys.com/x\n{text}", ["https://www.smythstoys.com/x"], "uk-drops")


# ------------------------------------------------------------------------------- 2. a console with a game to download
@pytest.mark.parametrize("title,price", [
    ("Nintendo Switch 2 + Mario Kart World (Digital Download)", 379.99), ("Nintendo Switch 2 - Mario Kart World Edition (Game Download Code)", 379.99),
    ("Nintendo Switch Lite Turquoise + Animal Crossing New Horizons (Digital Download) + 3 Months NSO", 149.99),
    ("Sony PS5 Slim Disc Edition with Fortnite Cobalt Star Digital Code", 349.99), ("PS5 Pro 2TB + Ghost of Yotei Digital Download Code", 599.99),
    ("PlayStation 5 Digital Edition - Fortnite Flowering Chaos (Digital Game Voucher)", 299.99),
    ("Xbox Series S 512GB + EA Sports FC 26 Digital Download", 179.99), ("Meta Quest 3S 128GB with Batman Arkham Shadow Digital Code", 219.99),
    ("Steam Deck OLED 1TB + £50 Steam Digital Code", 449), ("NVIDIA RTX 5080 Founders Edition + Borderlands 4 Steam Key", 799),
    ("LEGO Super Mario 72037 Mario Kart with Mario Kart World Digital Code", 99), ("Pokemon GO Plus + (Digital Code)", 49),
    ("Beats Studio Pro + 3 month Apple Music Digital Code", 170), ("Logitech G29 Racing Wheel + Gran Turismo 7 Digital Code PS5", 180),
])
def test_a_console_sold_with_a_download_is_no_download(title, price):
    assert why_not_worth(title, price, price * 1.3) == "" and not is_backlog_junk(f"Title: {title}", price)


@pytest.mark.parametrize("title,price", [
    ("Hogwarts Legacy Steam Key PC", 22), ("Hogwarts Legacy + Dark Arts Pack Steam Key", 22), ("Game Pass 3 Month Digital Code", 30), ("Ratchet & Clank Rift Apart PS5 Digital Code", 40),
    ("Nintendo Switch 2 Mario Kart World Digital Code", 65), ("Nintendo Switch 2 - Mario Kart World + DLC (Digital Download)", 75), ("LEGO Star Wars The Skywalker Saga Steam Key", 10),
    ("Quake II RTX Steam Key", 5), ("Dragon Quest XI Steam Key", 20), ("Meta Quest 3 Batman Arkham Shadow Digital Code", 40), ("GeForce NOW 6 Months Digital Code", 45),
    ("Nintendo Switch Online + Expansion Pack 12 Month Digital Code", 40), ("Microsoft 365 Personal 1TB Cloud Digital Code", 60),
])
def test_a_download_stays_a_download(title, price):
    assert never_worth(title, price) == DIGITAL and is_backlog_junk(f"Title: {title}", price)


# ------------------------------------------------------------------------- 7. a whole machine with a part in its name
@pytest.mark.parametrize("title,price", [
    ("Dyson V15 Detect Submarine Wet Roller Head Cordless Vacuum", 449), ("Shark Detect Pro Auto-Empty Dock Cordless Vacuum IW3611UKT", 249), ("Shark Detect Pro Auto-Empty Dock Cordless Vacuum IW3611UKT", 145),
    ("ghd Helios Hair Dryer Travel Case Gift Set", 99), ("Dyson Corrale Straightener Dock and Stand included", 199), ("Dyson Corrale Straightener Dock and Stand included", 140),
    ("Ninja CREAMi 4 Tubs & Lids Ice Cream Maker NC300UK", 119), ("Oral-B Smart 7, Black Handle, 3 Heads, Travel Case, App Connected", 69.99), ("Dyson V8 £219 instant code", 219),
    ("Maison Margiela REPLICA Jazz Club Eau de Toilette 100ml", 62), ("Replica By the Fireplace by Maison Margiela EDT 100ml", 62),
])
def test_a_whole_machine_and_the_real_perfume_get_their_search(title, price):
    assert why_not_worth(title, price, price * 2) == ""


@pytest.mark.parametrize("title,price,why", [
    ("Dyson V11 Battery Cordless Vacuum Cleaner", 45, PART), ("Dyson Soft Roller Head V11 Cordless Vacuum Cleaner", 70, PART), ("Dyson V15 Roller Head for Dyson Cordless Vacuum", 80, PART),
    ("Ninja CREAMi Pints & Lids 2 Pack for NC300UK Ice Cream Maker", 65, PART), ("Dyson V8 Battery", 70, PART), ("Oral-B iO Refill Heads Ultimate Clean 12 Pack", 65, PART),
    ("Shark FlexStyle Diffuser Attachment HD440UK", 60, PART), ("Dyson Airwrap Attachments Set", 100, PART), ("Dyson V15 Detect Submarine Wet Roller Head", 85, PART),
    ("Creed Aventus Replica Perfume 100ml", 20, COPY), ("Perfume Replica of Maison Margiela Jazz Club", 20, COPY), ("Perfume inspired by Maison Margiela Replica Jazz Club", 20, COPY),
])
def test_parts_and_copies_stay_out(title, price, why):
    assert never_worth(title, price) == why


# --------------------------------------------------------------------------------------- 13. one of 199 made
def test_a_numbered_figure_is_scarce_and_the_chance_of_a_secret_is_not():
    assert has_edge("POP MART Hirono Shelter Figure Limited 1/199") and why_not_worth("POP MART Hirono Shelter Figure Limited 1/199", 165, None) == ""
    for title in ("Pop Mart Hirono Little Mischief Series 1/144", "Pop Mart Skullpanda Blind Box Limited Offer 1/144", "Pop Mart Labubu Limited Series 1/72", "Pop Mart Dimoo Figure 1/144"):
        assert why_not_worth(title, 17.5, None) == NO_EDGE, title


def test_a_numbered_figure_passes_the_door(door):
    asyncio.run(handle_payload(door, _post("POP MART Hirono Shelter Figure Limited 1/199", "https://www.popmart.com/gb/products/199", 165, channel="toy-restocks")))
    assert [lead.kind for lead in door.state.queued] == ["deal"]


# -------------------------------------------------------------------- 5. and 8. what is stored under a product's old name
def test_the_number_says_which_machine_it_is_but_not_whether_it_is_a_gift_set():
    one = {product_key(t) for t in ("Ninja Foodi Dual Zone Air Fryer AF300UK", "Ninja Air Fryer AF300UK 7.6L", "Ninja Foodi MAX Dual Zone Digital Air Fryer AF300UK")}
    assert one == {"model:af300"} and product_key("Ninja CREAMi Deluxe Ice Cream Maker NC501UK") == "model:nc501"
    keys = [product_key(f"Shark FlexStyle HD440UK{more}") for more in ("", " Gift Set", " Box Only")]
    assert len(set(keys)) == 3 and [_model_name(k.partition(":")[2]) for k in keys] == ["HD440"] * 3 and _model_name("sn850x 4tb") == "SN850X 4TB"


def test_mutes_prices_and_watched_models_get_the_new_names(app, test_settings, tmp_path):
    settings = test_settings.model_copy(update={"version_file_path": str(tmp_path / "data" / "version.json")})
    now, scent, game, fryer = datetime.now(timezone.utc), "Dior Sauvage Eau de Toilette 100ml", "Metroid Prime 4 Nintendo Switch 2", "Shark FlexStyle HD440UK Gift Set"
    with app.state.session_factory() as db:
        for title, key, days in ((scent, "name:dior sauvage toilette", 20), (game, "name:4 metroid nintendo prime switch", 9), (scent, key_of(scent), 3), ("LEGO Daily Bugle", "lego:76178", 5)):
            db.add(MutedProduct(user_id=1, product_key=key, title=title, until=now + timedelta(days=days)))
        db.add(WatchItem(user_id=1, kind="sku", term="HD440", note=fryer, product_key="model:hd440", source="auto"))
        db.add(PricePoint(key="a", title=fryer, price_gbp=250, product_key="model:hd440"))
        db.commit()
    assert rekey_products(app.state.session_factory, settings) == {"watched": 1, "prices": 1, "muted": 2}
    PriceHistory(app.state.session_factory).fill_in_keys()
    with app.state.session_factory() as db:
        assert is_muted(db, 1, scent) and is_muted(db, 1, game) and not is_muted(db, 1, scent.replace("100", "60"))
        rows = db.query(MutedProduct).order_by(MutedProduct.id).all()
        assert [r.product_key for r in rows] == [key_of(scent), key_of(game), "lego:76178"]  # of two for one bottle the longer one stays
        assert db.query(WatchItem).one().product_key == db.query(PricePoint).one().product_key == product_key(fryer) != "model:hd440"
    assert rekey_products(app.state.session_factory, settings) == {"watched": 0, "prices": 0, "muted": 0}


def test_two_mutes_may_swap_their_names(app):
    until = datetime.now(timezone.utc) + timedelta(days=9)
    one, two = "Dior Sauvage Eau de Toilette 100ml", "Dior Sauvage Eau de Toilette 60ml"
    with app.state.session_factory() as db:
        db.add_all([MutedProduct(user_id=1, product_key=key_of(two), title=one, until=until), MutedProduct(user_id=1, product_key=key_of(one), title=two, until=until)])
        db.commit()
        assert rename_keys(db) == 2 and {r.title: r.product_key for r in db.query(MutedProduct)} == {one: key_of(one), two: key_of(two)}


# ------------------------------------------------------------------------------------------- 9. and 14. shoes stay out
def _hukd(title: str, slug: str, merchant: str = "") -> IngestPayload:
    return to_payload({"guid": slug, "title": title, "link": f"https://www.hotukdeals.com/deals/{slug}", "merchant": merchant, "price": 70.0, "was_price": 190.0,
                       "description": "", "image": "", "published": None}, "x")


@pytest.mark.parametrize("title,slug,merchant", [
    ("Women's Joules Welly", "joules-boots-uk-1", ""), ("Women's UGG Classic Short II", "ugg-classic-short-ii-boots-uk-2", ""), ("Dr. Martens 1460 UK 8", "dr-martens-1460-boots-uk-8-7", "Amazon"),
    ("Lotto Solista", "lotto-solista-boots-uk-9-4567890", ""), ("Women's Lace Up Boots", "womens-lace-up-boots-online-4567890", "Boots"),
])
def test_boots_for_the_uk_are_not_the_chemist(door, title, slug, merchant):
    assert asyncio.run(handle_payload(door, _hukd(title, slug, merchant)))["reason"] == "excluded_category"


@pytest.mark.parametrize("title,slug,merchant", [
    ("No7 Ultimate Skincare Collection", "no7-ultimate-skincare-collection-boots-uk-4567890", "Boots"), ("Oral-B iO6 £70 at Boots", "oral-b-io6-boots-online-4567890", ""),
])
def test_the_chemist_is_not_a_pair_of_boots(door, title, slug, merchant):
    assert asyncio.run(handle_payload(door, _hukd(title, slug, merchant)))["status"] == "queued"


def _kept_out(title: str, url: str = "https://www.zavvi.com/p/1/") -> bool:
    return is_excluded_category(f"[Embed 1]\nTitle: {title}\nURL: {url}\nPrice: £70", [url])


@pytest.mark.parametrize("title", [
    "Dr. Martens 1460 Smooth Leather Lace Up Boots", "Timberland 6 Inch Premium Boot Wheat", "Crocs Classic Clog Pokemon Pikachu", "Adidas x LEGO Superstar Trainers", "Hunter Wellies",
    "Skechers Slip-ins", "Birkenstock Boston Clogs", "Sorel snow boots", "UGG Classic Mini II Boot Chestnut £99 at Boots", "Crocs x Hot Wheels Classic Clog", "Crocs Toy Story Classic Clog", "Caterpillar Colorado Boots", "UGG Tasman Chestnut", "Dr. Martens 1460 UK 8",
])
def test_shoe_makers_shoes_stay_out(title):
    assert _kept_out(title) and _kept_out(title, "https://www.boots.com/p/1")


def test_the_sites_of_shoe_makers_stay_out():
    for url in ("https://www.drmartens.com/uk/en_gb/x/p/1", "https://www.timberland.co.uk/x", "https://www.crocs.co.uk/p/1", "https://www.ugg.com/uk/x"):
        assert _kept_out("Pokemon Classic Pikachu", url) and _kept_out("Smooth Leather Cherry Red", url)
    assert not _kept_out("Pokemon Classic Pikachu", "https://www.zavvi.com/crocs.co.uk")


@pytest.mark.parametrize("title,url", [
    ("LEGO adidas Originals Superstar 10282", "https://www.lego.com/x"), ("LEGO Nike Dunk 43008", "https://www.lego.com/x"), ("Labubu x Vans Old Skool Vinyl Plush Doll", "https://www.popmart.com/gb/products/1"),
    ("Dora the Explorer Boots the Monkey Soft Toy", "https://www.smythstoys.com/dora-boots-soft-toy/1"), ("Jellycat Puss in Boots Cat", "https://www.zavvi.com/p/1/"),
    ("Adidas Ice Dive EDT 100ml Gift Set Boots", "https://www.boots.com/adidas-1"), ("Puma Backpack at Boots", "https://www.boots.com/puma-1"), ("Boots Pokemon Gift Set", "https://www.boots.com/x"),
    ("Hot Wheels Delivery Vans Boots the Chemist", "https://www.zavvi.com/p/1/"), ("Pokemon Elite Trainer Box", "https://www.zavvi.com/p/1/"), ("Reebok GX40 Cross Trainer", "https://www.argos.co.uk/p/1"),
    ("The Very Hungry Caterpillar Wooden Shoe Sorter", "https://www.zavvi.com/p/1/"), ("Star Wars Black Series Bounty Hunter Boots", "https://www.zavvi.com/p/1/"),
    ("CAT Caterpillar Mini Machines Toy Trucks Boots", "https://www.boots.com/cat-1"), ("Monster Hunter Wilds PS5 with Boots of Speed", "https://www.game.co.uk/x"), ("Adidas UCL Pro Ball Size 5", "https://www.zavvi.com/p/1/"),
])
def test_what_is_no_shoe_gets_through(title, url):
    assert not _kept_out(title, url)


# ------------------------------------------------------------------------------------------------- 15. the band The Used
def test_a_record_of_the_used_is_not_second_hand_by_its_link():
    band, text = "https://hmv.com/store/music/vinyl/the-used", "Title: {}\nURL: {}\nPrice: £30"
    for link in (band, "https://hmv.com/the-used-in-love-and-death-vinyl"):
        assert not is_second_hand(text.format("The Used - In Love and Death Vinyl LP", link), [link])
    assert is_second_hand(text.format("The Used - In Love and Death Vinyl LP, used", band), [band]) and is_second_hand(text.format("Gorillaz Demon Days Vinyl LP", band), [band])
    assert is_second_hand(text.format("The Used - In Love and Death Vinyl LP", "https://hmv.com/used/x"), ["https://hmv.com/used/x"])
