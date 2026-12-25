"""Which edition a title names (services/edition_guard.py), and that no caller takes the price of one for another."""

from __future__ import annotations

import asyncio
import time
import types
from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.models import BacklogLead, Deal
from app.schemas import NormalizedLead, SoldCompItem
from app.services import edition_guard, fast_price
from app.services.alert_tier import alert_tier
from app.services.edition_guard import key_words, leaves_out, other_edition, priced_from_another, read, same_name, undecided
from app.services.max_bid import same_product
from app.services.one_card import as_post, group
from app.services.price_history import comparable
from app.services.product_key import product_key
from app.services.product_memory import Name
from app.services.purchase_match import is_of
from app.services.same_item import adds_something, agreeing, is_multi, other_version, search_words
from app.services.worker import build_deal_from_analysis
from test_stranger_input import took
from app.services.seller_words import one_letter_off, without_chatter
from title_benchmark import matches

OTHER = [  # one title says something that the other does not: each pair is two prices
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Hardback SIGNED"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Hardback signed bookplate"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Fairyloot Edition"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Paperback"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Hardback Stencilled Edges"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros large print"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros uncorrected proof"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Iron Flame Onyx Storm Rebecca Yarros box set"),
    ("Babel - R.F. Kuang Illumicrate Edition", "Babel R.F. Kuang Goldsboro Edition"),
    ("The Hobbit Folio Society", "The Hobbit JRR Tolkien Hardback"), ("Malice John Gwynne Broken Binding signed", "Malice John Gwynne Broken Binding"),
    ("Pop Mart Labubu Big Into Energy Blind Box", "Pop Mart Labubu Big Into Energy Whole Set of 6"),
    ("Pop Mart Labubu Big Into Energy Blind Box", "Pop Mart Labubu Big Into Energy Hope confirmed"),
    ("Pop Mart Labubu Big Into Energy Blind Box", "Pop Mart Labubu Big Into Energy secret"),
    ("Pop Mart Labubu Big Into Energy Blind Box", "Lafufu Labubu Big Into Energy Blind Box"),
    ("Pop Mart Labubu Big Into Energy Whole Set", "Labubu Big Into Energy set of 3"),
    ("MEGA SPACE MOLLY 400% Panda", "Pop Mart Mega Space Molly 1000% Panda"), ("Labubu Fall in Wild Vinyl Plush Doll", "Labubu Fall in Wild Vinyl Plush Doll Pendant"),
    ("Labubu Angel in Clouds Vinyl Plush", "Clothes for Labubu Angel in Clouds Vinyl Plush"),
    ("Jellycat Bartholomew Bear Medium", "Jellycat Bartholomew Bear Bag Charm"), ("Jellycat Bashful Beige Bunny Medium", "Jellycat Bashful Beige Bunny Huge"),
    ("Jellycat Bashful Beige Bunny Medium", "Jellycat Bashful Beige Bunny 18cm"), ("Jellycat Amuseable Pretzel", "Jellycat Amuseable Pretzel 67cm"),
    ("Jellycat Bashful Bunny Cream Medium", "Jellycat Bashful Bunny Soother Cream"),
    ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing CD"), ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing Red Vinyl LP"),
    ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing LP signed insert"), ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing cassette"),
    ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing Vinyl LP 45/500"), ("Wolf Alice - The Clearing (Vinyl LP)", "Wolf Alice The Clearing Zoetrope Vinyl"),
    ("Oasis Definitely Maybe 2LP", "Oasis Definitely Maybe 4LP"), ("Arctic Monkeys AM Vinyl LP", "Arctic Monkeys AM Vinyl LP test pressing"),
    ("Elden Ring Nightreign (PS5)", "Elden Ring Nightreign Collector's Edition PS5"), ("Elden Ring Nightreign (PS5)", "Elden Ring Nightreign SteelBook only no game"),
    ("Elden Ring Nightreign (PS5)", "Elden Ring Nightreign Xbox Series X"), ("Celeste PS4", "Celeste PS4 Limited Run"),
    ("Metaphor ReFantazio (PS5)", "Metaphor ReFantazio PS5 US import NTSC"), ("Astro Bot PS5", "Astro Bot PS5 DualSense controller"),
    ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 60ml"), ("Dior Sauvage EDT 100ml", "Dior Sauvage EDP 100ml"), ("Dior Sauvage EDT 100ml", "Dior Sauvage Elixir 100ml"),
    ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml tester"), ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml gift set"),
    ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 10ml decant"), ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml unboxed"),
    ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml refill"), ("Dior Sauvage EDT 100ml", "Dior Sauvage EDT 100ml empty bottle"),
    ("Boss The Scent EDP 100ml", "Boss The Scent For Her EDP 100ml"),
    ("Shark FlexStyle HD440UK", "Shark FlexStyle HD440UK Gift Set"), ("Shark FlexStyle HD440UK", "Shark FlexStyle HD430UK"),
    ("Dyson Airwrap Origin", "Dyson Airwrap Complete Long"), ("Dyson Supersonic Hair Dryer", "Dyson Supersonic Hair Dryer EU plug"),
    ("Dyson Supersonic Hair Dryer", "Dyson Supersonic Hair Dryer refurbished"),
    ("ASUS ROG Xbox Ally", "ASUS ROG Xbox Ally X"), ("ASUS ROG Xbox Ally", "ASUS ROG Xbox Ally X Handheld New Sealed"), ("ASUS ROG Ally", "ASUS ROG Ally X Handheld"),
    ("Combat Patrol: Orks", "Combat Patrol Orks new on sprue"), ("Angron The Red Angel (Hardback) Black Library", "Angron The Red Angel limited edition Black Library"),
    # these name no lane, and say it all the same
    ("Paco Rabanne 1 Million 100ml", "Paco Rabanne 1 Million 50ml"), ("Baccarat Rouge 540 70ml", "Baccarat Rouge 540 70ml tester"),
    ("Charlotte Tilbury Magic Cream 50ml", "Charlotte Tilbury Magic Cream 15ml"),
]
THE_SAME = [  # said another way, or chatter
    ("Dior Sauvage Eau de Parfum 100ml", "Dior Sauvage EDP 100ml 3.4oz"), ("Dior Sauvage Eau de Toilette 100ml", "Christian Dior Sauvage EDT 100 ml Spray"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Hardcover"), ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros HB limited stock"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros Hardback great gift idea"),
    ("Warhammer 40,000: Kill Team Typhon", "Warhammer 40K Kill Team Typhon"), ("Warhammer 40 000 Kill Team Typhon", "Warhammer 40k Kill Team Typhon Boxed Set"),
    ("Jellycat Bashful Beige Bunny Little", "Jellycat Bashful Beige Bunny Small"), ("Jellycat Bashful Beige Bunny Original", "Jellycat Bashful Beige Bunny Medium 31cm"),
    ("THE MONSTERS Big Into Energy Series Vinyl Plush Pendant Blind Box", "Pop Mart Labubu Big Into Energy Blind Box"),
    ("Labubu Big Into Energy Blind Box RRP £25", "Pop Mart Labubu Big Into Energy Blind Box genuine"),
    ("THE MONSTERS Have a Seat Vinyl Plush Whole Set", "Pop Mart Labubu Have a Seat Vinyl Plush Whole Set 6 pcs"), ("THE MONSTERS Have a Seat Vinyl Plush Whole Set", "Pop Mart Labubu Have a Seat Vinyl Plush Whole Set of 6 boxes"),
    ("ASUS ROG Xbox Ally", "ASUS ROG Xbox Ally Handheld New Sealed"), ("ASUS ROG Xbox Ally X", "ASUS ROG Xbox Ally X Handheld New Sealed"),  # a console, not a game for the Xbox
    ("Astro Bot (PS5)", "Astro Bot PlayStation 5 CIB"), ("Clair Obscur Expedition 33 Collector's Edition PS5", "Clair Obscur Expedition 33 Collectors Edition PlayStation 5"),
    ("The Fires of December Signed Exclusive Edition Waterstones", "The Fires of December Signed Edition Waterstones"),
    ("The End and the Death: Volume II (Hardback)", "The End and the Death Volume 2 Hardback Siege of Terra Dan Abnett"),
]


@pytest.mark.parametrize("title,other", OTHER)
def test_another_edition_has_another_price(title, other):
    assert other_edition(title, other) and other_edition(other, title)
    assert other_version(title, other) and not matches(title, other) and not matches(other, title)


@pytest.mark.parametrize("title,other", THE_SAME)
def test_the_same_edition_in_other_words(title, other):
    assert not other_edition(title, other) and not other_edition(other, title)
    assert matches(title, other)


@pytest.mark.parametrize("title,not_said", [  # names that look like facts
    ("Jellycat Little Pig", "size:"), ("Jellycat Big Spottie", "size:"), ("The Limited by Jane Doe (Hardback)", "numbered"),
    ("Stevie Wonder - Signed, Sealed & Delivered (Vinyl LP)", "signed:"), ("Two Twisted Crowns - Rachel Gillig (Hardback)", "several"),
    ("The Three-Body Problem - Cixin Liu (Paperback)", "several"), ("The Complete Works of William Shakespeare (Hardback)", "several"),
    ("Fourth Wing Hardback - limited stock", "tier:limited"), ("Warhammer Gundam model kit 1/144", "numbered"),
    ("Pop Mart Hirono Blind Box 1/144 chance of a secret", "numbered")])
def test_a_name_is_no_fact(title, not_said):
    assert not [f for f in read(title, edition_guard.lanes_of(title)).said if f.startswith(not_said)]


@pytest.mark.parametrize("post,sale,same", [  # in a lane every word of the name is explained, or it is another product
    ("Lattafa Khamrah EDP 100ml", "Lattafa Khamrah Qahwa EDP 100ml New", False), ("Lattafa Khamrah EDP 100ml", "Lattafa Khamrah Eau de Parfum 100ml New Sealed UK", True),
    ("Jellycat Ricky Rain Frog", "Jellycat Ricky Rain Frog Scuba BNWT", False), ("Jellycat Ricky Rain Frog", "Jellycat Ricky Rain Frog soft toy BNWT", True),
    ("Pokemon Scarlet (Nintendo Switch)", "Pokemon Violet Nintendo Switch New", False), ("Final Fantasy XVI (PS5)", "Final Fantasy 16 PS5 New Sealed", True),
    ("Final Fantasy XVI (PS5)", "Final Fantasy VII Rebirth PS5 New Sealed", False), ("Kill Team: Typhon", "Warhammer 40k Kill Team Hivestorm New", False),
    ("Tempest - Victoria Aveyard (Hardback)", "Tempest Hardback New", False), ("Onyx Storm (The Empyrean Book 3) - Rebecca Yarros HB", "Onyx Storm Rebecca Yarros Hardback New", True),
    ("Solo Leveling Vol 1", "Solo Leveling Vol 2 New", False)])
def test_every_word_of_the_name_counts(post, sale, same):
    assert matches(post, sale) is same and (same_name(post, sale) or not same)


@pytest.mark.parametrize("post,sold,missing", [
    ("Creed Aventus Eau de Parfum", ["Creed Aventus EDP New"], "size"), ("Creed Aventus 100ml", ["Creed Aventus 100ml New"], "strength"),
    ("Creed Aventus Eau de Parfum 100ml", ["Creed Aventus EDP 100ml New"], ""), ("Dior Sauvage Elixir 60ml", ["Dior Sauvage Elixir 60ml"], ""),
    ("Jo Malone Lime Basil & Mandarin Cologne 100ml", ["Jo Malone Lime Basil & Mandarin 100ml"], ""), ("Dior Sauvage Shower Gel 250ml", ["Dior Sauvage Shower Gel 250ml"], ""),
    ("Pop Mart MEGA SPACE MOLLY Hatsune Miku", ["Mega Space Molly Hatsune Miku New"], "scale"), ("MEGA SPACE MOLLY 400% Hatsune Miku", ["Mega Space Molly Hatsune Miku 400% New"], ""),
    ("Jellycat Bashful Beige Bunny", ["Jellycat Bashful Beige Bunny BNWT", "Jellycat Bashful Beige Bunny Medium BNWT"], "size"),
    ("Jellycat Amuseable Croissant", ["Jellycat Croissant Small", "Jellycat Croissant Large", "Jellycat Croissant"], "size"),
    ("Jellycat Ricky Rain Frog", ["Jellycat Ricky Rain Frog", "Jellycat Bashful Bunny Large", "Jellycat Bashful Bunny Small"], ""),  # a search finds others too
    ("Ninja CREAMi Ice Cream Maker", ["Ninja Creami Ice Cream Maker NC300UK", "Ninja Creami Ice Cream Maker NC501UK"], "model"),
    ("Fourth Wing by Rebecca Yarros", ["Fourth Wing Rebecca Yarros Paperback", "Fourth Wing Rebecca Yarros Hardback"], "binding"),
    ("Fourth Wing by Rebecca Yarros (Hardback)", ["Fourth Wing Rebecca Yarros Paperback", "Fourth Wing Rebecca Yarros Hardback"], ""),
    ("Sony WH-1000XM5 Headphones", ["Sony WH-1000XM5 New", "Sony WH-1000XM4 New"], "")])
def test_what_the_post_does_not_say_is_not_guessed(post, sold, missing):
    assert undecided(post, sold) == missing
    sales = [SoldCompItem(title=t, price_gbp=50 + n, condition="Brand New") for n, t in enumerate(sold * 3)]
    if missing:
        assert agreeing(post, sales) == []  # however many there are


def test_a_perfume_must_say_how_much_and_how_strong():
    assert leaves_out("Versace Eros Eau de Toilette") == "size" and leaves_out("Versace Eros 100ml") == "strength" and not leaves_out("Versace Eros EDT 100ml")
    assert not leaves_out("Perfume Advent Calendar 2026")  # it has its own name and no size


@pytest.mark.parametrize("title,words", [
    ("Dior Sauvage Eau de Parfum (100ml)", "dior sauvage 100ml"), ("Prada Paradoxe Eau de Parfum Gift Set (50ml + 10ml)", "prada paradoxe 50ml gift set"),
    ("Tempest by Victoria Aveyard: Signed Edition (Waterstones)", "tempest aveyard signed waterstones"), ("Onyx Storm by Rebecca Yarros (Hardback)", "onyx storm"),
    ("A Court of Thorns and Roses - Sarah J. Maas (FairyLoot, with signed bookplate)", "court thorns roses signed fairyloot"),
    ("Pop Mart Labubu Big Into Energy (Whole Set of 6)", "labubu big into energy set"), ("MEGA SPACE MOLLY 400% Hatsune Miku", "space molly hatsune miku 400%"),
    ("Warhammer 40,000: Kill Team - Typhon", "kill team typhon"), ("Jellycat Bashful Beige Bunny (Medium)", "jellycat bashful beige bunny medium"),
    ("Jellycat Amuseables Croissant Bag Charm", "jellycat croissant charm")])
def test_what_is_searched_for(title, words):
    """The first 60 sales of "Onyx Storm" are all of the ordinary one: what makes this one dear has to be asked for."""
    assert search_words(title) == words


def test_the_search_of_other_products_is_as_before():
    assert search_words("Sony WH-1000XM5 Wireless Headphones, Black") == "sony wh 1000xm5"
    assert search_words("Resident Evil Requiem (SteelBook Edition) PS5").split()[-1] == "steelbook"
    assert "red" in search_words("Wolf Alice - The Clearing (hmv Exclusive Red Vinyl LP)").split()


# ---- one thing or several ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title,several", [
    ("Two Twisted Crowns - Rachel Gillig (Hardback)", False), ("The Three-Body Problem - Cixin Liu (Paperback)", False), ("Pop Mart Labubu Whole Set of 6", False),
    ("Jo Malone Cologne Collection 5 x 9ml", False), ("Oasis Definitely Maybe 2 x LP Vinyl", False), ("3 x Labubu Big Into Energy Blind Box", True),
    ("Two Copies of Fourth Wing Hardback Rebecca Yarros", True), ("2 x Dior Sauvage EDT 100ml", True), ("Three pack of Sony earphones", True)])
def test_a_number_in_a_name_is_not_several(title, several):
    assert is_multi(title) is several


# ---- the callers ------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title,other", OTHER)
def test_two_editions_never_share_a_key(title, other):
    """Mutes, the watchlist and the shops' prices compare the keys only (mutes.py, watchlist.py, auto_watch.py)."""
    assert not product_key(title) or product_key(title) != product_key(other)
    assert not comparable(title, other)


@pytest.mark.parametrize("both,one", [
    ("God of War + God of War Ragnarok", "God of War Ragnarok"), ("God of War Ragnarok + God of War (PS4)", "God of War Ragnarok (PS4)"),
    ("Red Dead Redemption & Red Dead Redemption 2 (PS4)", "Red Dead Redemption 2 (PS4)")])
def test_two_games_in_one_listing_have_a_key_of_their_own(both, one):
    assert "" != product_key(both) != product_key(one) != "" and not comparable(both, one)


def test_one_product_that_says_a_word_twice_keeps_its_key():
    assert "twoinone" not in product_key("Topps UEFA Champions League & UEFA Europa League 2025/26 Hobby Box") != ""


def test_a_wrong_letter_counts_only_in_names_of_people_and_brands():
    assert one_letter_off("dean", "deane") and one_letter_off("robbin", "robin") and one_letter_off("herrera", "herrara")
    assert not one_letter_off("dean", "bean") and not one_letter_off("yarros", "yaros1") and not one_letter_off("maas", "marsh")
    for post, sale in (("Pop Mart Dimoo Forest Night Series Blind Box", "Pop Mart Dimoo Forest Light Series Blind Box"), ("Burberry Her Petals Eau de Parfum 50ml", "Burberry Her Petal's EDP Petalz 50ml"),
                       ("Olivia Dean - Messy (Vinyl LP)", "Olivia Dean Messi Vinyl LP New"), ("Sylvia Plath - Ariel (Paperback)", "Sylvia Plath Arial paperback new")):
        assert not matches(post, sale), sale


def test_the_key_of_a_long_title_still_names_the_edition():
    long = "The Extraordinarily Adventurous Chronicle Of Seventeen Perambulating Lighthouse Keepers And Remarkable Granddaughters Hardback"
    plain, signed = product_key(long), product_key(f"{long} Signed FairyLoot")
    assert plain and signed and plain != signed and len(signed) <= 120
    assert key_words("Sony WH-1000XM5 Wireless Headphones") == "" and product_key("Shark FlexStyle HD440UK") == "model:hd440"


def test_a_colour_in_a_records_name_is_not_its_pressing():
    assert product_key("Amy Winehouse Back To Black LP Vinyl") == product_key("Amy Winehouse - Back To Black (Vinyl LP)") != ""
    assert product_key("AC/DC Back In Black Red Vinyl LP") != product_key("AC/DC Back In Black Vinyl LP")


def test_the_other_places_where_two_titles_are_one_product():
    book, signed = "Onyx Storm Rebecca Yarros Hardback", "Onyx Storm Rebecca Yarros Signed Hardback"
    assert adds_something(book, signed) and adds_something(signed, book)  # research.py after the AI's choice, product_memory's radar
    assert not Name.of(book, "").is_same(Name.of(signed, "")) and Name.of(book, "").is_same(Name.of("Onyx Storm - Rebecca Yarros (Hardback)", ""))
    assert is_of(book, types.SimpleNamespace(title="Onyx Storm by Rebecca Yarros Hardback", buy_url="", sku=""))
    assert not is_of(book, types.SimpleNamespace(title=signed, buy_url="", sku=""))


def test_two_editions_are_two_cards_in_the_feed():
    def post(n, title):
        return as_post(Deal(id=str(n), title=title, buy_url=f"https://shop{n}.example/p/{n}", buy_price_gbp=20.0, retailer=f"Shop {n}", raw_text="", channel_name="books", qualified=True,
                            ingested_at=datetime(2026, 12, 20, 12, n, tzinfo=timezone.utc)))

    assert len(group([post(1, "Onyx Storm Rebecca Yarros Hardback"), post(2, "Onyx Storm by Rebecca Yarros Hardback")])) == 1
    cards = group([post(1, "Onyx Storm Rebecca Yarros Hardback"), post(2, "Onyx Storm Rebecca Yarros Signed Hardback")])
    assert len(cards) == 2


def test_a_price_made_from_another_edition_is_not_used_again():
    """Prices are kept for 14 days: those from before this guard may come from the box set."""
    post = "Labubu Big Into Energy Blind Box"
    assert priced_from_another(post, ["Labubu Big Into Energy Blind Box New", "Labubu Big Into Energy Whole Set of 6"])
    assert not priced_from_another(post, ["Labubu Big Into Energy Blind Box New", "Pop Mart Labubu Big Into Energy Blind Box"]) and not priced_from_another(post, [])
    assert priced_from_another("Creed Aventus Eau de Parfum", ["Creed Aventus Eau de Parfum"])


# ---- Claude's valuations ----------------------------------------------------------------------------------------------------------------

def _valued(app, post: str, sold: list[str], title: str = ""):
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    row = BacklogLead(dedup_hash="h", guild_name="G", channel_name="c", channel_id="1", raw_text=f"Title: {post}\nNow £20.00 at Waterstones", buy_url="https://www.waterstones.com/book/1",
                      image_url="", search_query=post, buy_price_gbp=20.0, status="pending")
    comps = [{"price_gbp": 90 + i, "title": t, "url": f"https://www.ebay.co.uk/itm/12345678{i:04d}", "sold_date": "10 Dec"} for i, t in enumerate(sold)]
    with app.state.session_factory() as db:
        runtime = snapshot_settings(get_or_create_runtime_settings(db, app.state.settings))
    return app.state.claude_backlog._analysis(row, {"title": title or post, "avg_sold_price_gbp": 90, "comps": comps}, runtime)


def test_claude_values_the_edition_that_was_posted(app, caplog):
    post, plain, signed = "Onyx Storm Rebecca Yarros Hardback", "Onyx Storm Rebecca Yarros Hardback New", "Onyx Storm Rebecca Yarros SIGNED Hardback"
    kept = _valued(app, post, [plain, f"{plain} Sealed", signed])
    assert kept and [c.title for c in kept.research.comps] == [plain, f"{plain} Sealed"]
    caplog.set_level("INFO", logger="resell-intel.backlog")
    assert _valued(app, post, [signed, f"{signed} New", plain]) is None and "another edition" in caplog.text  # one is no proof
    assert _valued(app, post, [plain, f"{plain} Sealed"], title=signed) is None  # it valued the signed one
    assert _valued(app, "Creed Aventus Eau de Parfum", ["Creed Aventus Eau de Parfum New", "Creed Aventus Eau de Parfum Sealed"]) is None  # how much of it?


# ---- from the post to the alert -----------------------------------------------------------------------------------------------------------

RUNTIME = types.SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_net_profit_gbp=10.0, min_roi_pct=20.0, packaging_gbp=0.0, default_cashback_pct=0.0,
                                size_based_postage=True)


def alert_for(monkeypatch, post: str, price: float, sales: list[tuple[float, str]]):
    """(the alert's level, the value) of a post whose search finds these sales; ("", 0) when it gets no price."""
    comps = [SoldCompItem(marketplace="eBay UK", sold_date=f"{23 - n} Dec 2026", condition="Brand New", price_gbp=p, title=t, url=f"https://www.ebay.co.uk/itm/12345678{n:04d}")
             for n, (p, t) in enumerate(sales)]

    async def found(query, **kwargs):
        return comps, True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", found)
    url = "https://www.argos.co.uk/products/x-12345"
    text = f"[Embed 1]\nTitle: {post}\nURL: {url}\nPrice: £{price:.2f}\nWas: £{price * 2:.2f}"
    lead = NormalizedLead(guild_name="G", channel_name="c", channel_id="1", timestamp="", unified_text=text, urls=[url], dedup_hash="h", item_fingerprint="f")
    analysis = asyncio.run(fast_price.FastPrice(Settings(_env_file=None, fast_price_enabled=True)).price(lead, RUNTIME))
    if analysis is None:
        return "", 0
    deal = build_deal_from_analysis(analysis, lead_meta={"raw_text": text, "channel_name": "c"})
    return alert_tier(deal).name, deal.avg_sold_price_gbp


LANES = [  # post, its price, what it sells for, a right title, wrong titles, what those sell for
    ("Fourth Wing by Rebecca Yarros (Hardback)", 9, 16, "Fourth Wing Rebecca Yarros Hardback New",
     ["Fourth Wing Rebecca Yarros Hardback Signed New", "Fourth Wing Rebecca Yarros Fairyloot Hardback", "Fourth Wing Rebecca Yarros Hardback 1st/1st sprayed edges"], 95),
    ("Warhammer 40,000: Combat Patrol: Orks", 60, 75, "Warhammer 40k Combat Patrol Orks New Sealed",
     ["Warhammer 40k Orks Christmas Battleforce New Sealed", "Warhammer 40k Orks Army Set New", "Warhammer 40k Combat Patrol Orks x2 New"], 190),
    ("Pop Mart Labubu Big Into Energy Blind Box", 22, 28, "Labubu Big Into Energy Blind Box Sealed Pop Mart",
     ["Pop Mart Labubu Big Into Energy Whole Set of 6 Sealed", "Labubu Big Into Energy Blind Box Full Case", "Labubu Big Into Energy Secret Id Pop Mart"], 170),
    ("Jellycat Bashful Beige Bunny Medium", 20, 26, "Jellycat Bashful Beige Bunny Medium BNWT",
     ["Jellycat Bashful Beige Bunny Really Big BNWT", "Jellycat Bashful Beige Bunny Huge 51cm BNWT", "Jellycat Bashful Beige Bunny Large"], 110),
    ("Wolf Alice - The Clearing (Vinyl LP)", 18, 24, "Wolf Alice The Clearing Vinyl LP New Sealed",
     ["Wolf Alice The Clearing Signed Vinyl LP New", "Wolf Alice The Clearing Zoetrope Vinyl LP", "Wolf Alice The Clearing Vinyl LP 45/500"], 90),
    ("Elden Ring Nightreign (PS5)", 20, 28, "Elden Ring Nightreign PS5 New Sealed",
     ["Elden Ring Nightreign Collector's Edition PS5 New Sealed", "Elden Ring Nightreign Collectors Edition PS5", "Elden Ring Nightreign Seekers Edition PS5"], 150),
    ("Dior Sauvage Eau de Toilette 60ml", 40, 52, "Dior Sauvage EDT 60ml New Sealed",
     ["Dior Sauvage EDT 200ml New Sealed", "Dior Sauvage Elixir 60ml New Sealed", "Dior Sauvage Eau de Toilette Gift Set 60ml New"], 125),
    ("Dyson Airwrap Origin", 200, 235, "Dyson Airwrap Origin New Sealed", ["Dyson Airwrap Complete Long New", "Dyson Airwrap i.d. New Sealed", "Dyson Airwrap Complete New Sealed"], 390),
]


@pytest.mark.parametrize("post,price,worth,right,wrong,dear", LANES, ids=[case[0] for case in LANES])
def test_no_alert_from_the_sales_of_another_edition(monkeypatch, post, price, worth, right, wrong, dear):
    spread = [1, 1.04, 0.97, 1.02, 0.95, 1.05]
    of_another = [(round(dear * s, 2), wrong[n % 3]) for n, s in enumerate(spread)]
    assert alert_for(monkeypatch, post, price, of_another) == ("", 0)  # all of them wrong: no price at all
    tier, value = alert_for(monkeypatch, post, price, [*((round(worth * s, 2), right) for s in spread[:3]), *of_another])
    assert tier != "high" and 0.9 * worth <= value <= 1.1 * worth  # the three right ones decide
    # and the guard does not simply silence the lane: the same sales make an alert when the thing really is that cheap
    assert alert_for(monkeypatch, post, round(dear / 2.4, 2), [(round(dear * s, 2), right) for s in spread])[0] == "high"


def test_a_post_that_does_not_say_which_one_gets_no_price(monkeypatch):
    for post, sold in (("Creed Aventus Eau de Parfum", "Creed Aventus Eau de Parfum New"), ("Pop Mart Mega Space Molly Hatsune Miku", "Mega Space Molly Hatsune Miku New")):
        assert alert_for(monkeypatch, post, 50, [(200 + n, sold) for n in range(6)]) == ("", 0)


# ---- what a seller adds or leaves out ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("post,sale", [
    # why it is sold, where it was bought, how it is sent
    ("Katabasis by R.F. Kuang (Hardback)", "RF Kuang KATABASIS hbk new, bought two by mistake, smoke & pet free home"),
    ("Penhaligon's Halfeti Eau de Parfum 100ml", "Penhaligons HALFETI edp 100ml new and sealed from Harrods"),
    ("Jellycat Amuseables Sports Tennis Ball", "Jellycat Amuseable Sports Tennis Ball BNWT ready to post perfect for tennis fans"),
    # names joined, split and shortened
    ("SKULLPANDA The Ink Plum Blossom Figurine", "Skull Panda Ink Plum Blossom popmart figure bnib"), ("EA Sports FC 26 (Nintendo Switch 2)", "EA FC26 switch 2 bnib football game"),
    ("Jellycat Fuddlewuddle Lion - Medium", "Jellycat fuddle wuddle lion medium bnwt 23cm soft cuddly toy"), ("Oral-B iO6 Electric Toothbrush - Black Lava", "Oral B iO 6 black lava toothbrush braun new sealed"),
    ("Resident Evil Requiem (PS5)", "RE9 Resident Evil Requiem PS5 survival horror game new & sealed"),
    # who made, wrote, printed or drew it
    ("Dior Sauvage Elixir 60ml", "Christian Dior Sauvage ELIXIR 60ml new sealed box"), ("Butter by Asako Yuzuki (Paperback)", "Asako Yuzuki Butter paperback 4th Estate New unread gift"),
    ("Sunrise on the Reaping (Hardback) - Hunger Games", "Suzanne Collins Sunrise On The Reaping h/b Hunger Games Scholastic new"),
    ("Harry Potter and the Goblet of Fire - Illustrated Edition (Jim Kay)", "JK Rowling Harry Potter & the Goblet Of Fire illustrated edition hardback Bloomsbury new"),
    # the series, the army, the fans' name, the year it came out
    ("Dungeon Crawler Carl by Matt Dinniman (Hardback)", "Matt Dinniman - Dungeon Crawler Carl Book 1 hb Michael Joseph new unread"),
    ("Necron Battleforce: Hypercrypt Legion", "40k Necrons Hypercrypt Legion battleforce christmas box new & sealed"), ("Age of Sigmar: Skaventide", "Warhammer AoS Skaventide launch box Stormcast v Skaven new sealed"),
    ("THE MONSTERS - Exciting Macaron Vinyl Face Blind Box", "Labubu V1 Exciting Macaron pop mart blind box, 100% genuine, scratch code intact"),
    ("Wet Leg - Moisturizer (Vinyl LP)", "Wet Leg MOISTURIZER vinyl LP Domino 2025 new & sealed"),
    # what the thing plainly is, and the kind of book it is
    ("Butter - Asako Yuzuki (Paperback)", "Asako Yuzuki Butter paperbck crime thriller bnew"), ("Dungeon Crawler Carl by Matt Dinniman (Hardback)", "Dungeon Crawler Carl Matt Dinniman hardbck litrpg progression fantasy"),
    ("The Assassin's Blade - Sarah J. Maas (Paperback)", "Assassins Blade Sarah J Maas Throne of Glass prequel paperback new"),
    ("Citadel Base: Leadbelcher (12ml)", "Citadel base leadbelcher 12ml pot of paint games workshop new"), ("Tyranids: Norn Emissary", "Nids Norn Emissary tyranid monster 40k new sealed"),
    ("Jellycat Bashful Bunny - Medium", "Jellycat bashful bunny rabbit medium new swing tags"), ("Amuseables Horatio Pistachio", "Jellycat Horatio Pistachio nut amuseable new tagged"),
    ("DIMOO Shapes in Nature Series Figures Blind Box", "Dimoo shapes in nature popmart blind box sealed foil bag unopened"),
    ("Paramore - Paramore (Vinyl LP)", "Paramore self-titled album vinyl LP new sealed"), ("Fontaines D.C. - Romance (1LP)", "Fontaines DC Romance single LP 12 inch new"),
    ("Donkey Kong Country Returns HD (Switch)", "DK Country Returns HD nintendo switch new sealed"), ("Yves Saint Laurent L'Homme Eau de Toilette 100ml", "YSL l homme edt 100ml new sealed"),
    ("BaByliss 9000 Cordless Straightener", "babyliss 9000 cordless hair straightners new boxed"), ("Philips Lumea IPL 9000", "Philips Lumea 9000 IPL hair remover new boxed"),
    ("Omnilux Contour Face LED Mask", "Omnilux Contour LED face mask red light therapy new"), ("NuFACE Trinity+ Starter Kit", "nuface trinity plus starter kit new sealed"),
    ("Dyson Airstrait Straightener", "Dyson Airstrait Hair Straightener and Dryer new"), ("Fourth Wing by Rebecca Yarros (Hardback)", "Fourth Wing Rebecca Yarros hardback The Empyrean & unread new"),
    ("Jellycat Fuddlewuddle Puppy Medium", "Jellycat Fuddlewuddle Puppy 23cm new"), ("HUGO BOSS Boss Bottled Eau de Toilette 100ml", "Hugo Boss Bottled EDT 100ml"),
    # a person's or a brand's name with one wrong letter
    ("The Let Them Theory - Mel Robbins (Hardback)", "Let Them Theory by Mel Robins hard back self help book brand new"), ("Olivia Dean - The Art of Loving (Vinyl LP)", "Olivia Deane art of loving LP new"),
    ("Phoebe Bridgers - Punisher (Vinyl LP)", "Phoebe Bridges Punisher vinyl LP new"), ("Clair Obscur: Expedition 33 (PS5)", "Expedition 33 ps5 clair obscure new sealed"),
    ("Chanel Coco Mademoiselle Eau de Parfum 100ml", "Channel Coco Mademoiselle edp 100ml new sealed"),
    # what is in the box
    ("Silent Hill f - Collector's Edition (PS5)", "Silent Hill F Collectors Edition PS5 + figure, art book & steelbook new sealed"),
    ("Ninja Woodfire Pro XL Electric BBQ Grill & Smoker OG850UK", "Ninja OG850UK woodfire pro xl bbq brand new boxed collect only")])
def test_a_sellers_own_words_are_no_other_product(post, sale):
    assert matches(post, sale)


@pytest.mark.parametrize("post,sale", [  # the same kind of words, where they do name another product
    ("Babel by R.F. Kuang (Paperback)", "Babel Gaston Dorren Paperback New Unread"), ("Babel by R.F. Kuang (Paperback)", "Babel RF Kuang paperback new read description"),
    ("Eisenhorn: The Omnibus (Paperback)", "Ravenor The Omnibus Dan Abnett Paperback New"), ("Harry Potter and the Chamber of Secrets (Hardback)", "Harry Potter Chamber of Secrets Jim Kay Hardback New Sealed"),
    ("Harry Potter and the Goblet of Fire - Illustrated Edition (Jim Kay)", "Harry Potter Goblet of Fire Minalima Edition Hardback New"),
    ("Age of Sigmar: Skaventide", "Skaventide Stormcast Eternals models only new AoS"), ("Warhammer 40,000: Leviathan", "Leviathan Tyranids half army Warhammer 40k new on sprues"),
    ("Jellycat Bartholomew Bear - Medium", "Jellycat Bartholomew Bear Medium BNWT from Harrods"),
    ("Combat Patrol: Astra Militarum", "Combat Patrol Astra Militarum Krieg Warhammer 40k New"), ("Combat Patrol: Chaos Space Marines", "Combat Patrol Night Lords Chaos Space Marines New Sealed"),
    ("Necrons: Monolith - Warhammer 40,000", "Warhammer 40k Necron Monolith Epic Scale New"),
    ("THE MONSTERS - Exciting Macaron Vinyl Face Blind Box", "Labubu V2 Have A Seat Blind Box Sealed Pop Mart"), ("SKULLPANDA Winter Symphony Blind Box", "Skullpanda Winter Symphony Mini Beans Blind Box New"),
    ("Beetlejuice (Original Soundtrack) Vinyl - Danny Elfman", "Beetlejuice Beetlejuice Soundtrack Vinyl Danny Elfman New Sealed"),
    ("Björk - Debut (Vinyl LP)", "Bjork Post Vinyl LP New Sealed"), ("Portishead - Dummy (Vinyl LP)", "Portishead Dummy Numbered 30th Vinyl LP New trip hop"),
    ("Silent Hill f - Collector's Edition (PS5)", "Silent Hill F Collectors Edition statue & art book no game PS5"),
    ("The Legend of Zelda: Tears of the Kingdom Collector's Edition (Switch)", "Zelda Tears of the Kingdom Collectors Edition Switch + Breath of the Wild New"),
    ("Super Mario Party Jamboree - Nintendo Switch 2 Edition", "Super Mario Party Jamboree Nintendo Switch New Sealed"),
    ("Minishoot' Adventures Special Edition (Nintendo Switch 2) - Super Rare Games", "Minishoot' Adventures Nintendo Switch 2 Super Rare Games standard sealed"),
    ("Escentric Molecules Molecule 01 100ml", "Escentric Molecules Escentric 01 EDT 100ml New Boxed"), ("Chanel No 5 Eau de Parfum 100ml", "Chanel No 5 L'Eau EDT 100ml New Sealed"),
    ("Shark PowerDetect Cordless Vacuum", "Shark PowerDetect Clean & Empty Cordless Vacuum New Sealed"), ("ghd Gold Hair Straightener", "ghd Max Styler Hair Straightener New Sealed"),
    ("The Hunger Games - Suzanne Collins (Hardback)", "Suzanne Collins Hunger Games prequel hardback new"), ("Throne of Glass - Sarah J. Maas (Hardback)", "Throne of Glass prequel Sarah J Maas hardback new"),
    ("Alchemised - SenLinYu (Hardback)", "SenLinYu Alchemised Dark Fantasy Art hardback new"), ("The Let Them Theory - Mel Robbins (Hardback)", "Let Them Theory Mel Robbins self help journal new"),
    ("Citadel Base: Leadbelcher (12ml)", "Citadel Base Paint Set Leadbelcher 12ml new"), ("Space Marines: Assault Intercessors", "Space Marines Assault Intercessors paint set new sealed"),
    ("Death Korps of Krieg", "Death Korps of Krieg infantry new"), ("Solar Auxilia - Legions Imperialis", "Legions Imperialis Solar Auxilia Infantry new"), ("Orks: Ghazghkull Thraka", "Ork Warboss Ghazghkull 40k new"),
    ("HIRONO Shelter Series Figures Blind Box", "Hirono Shelter Series blind box foil bag only"), ("THE MONSTERS - Have a Seat Vinyl Plush Blind Box", "Labubu sanrio have a seat blind box popmart"),
    ("Jellycat Bashful Dragon Medium", "jellycat bashful dragon medium no swing tag"), ("Jellycat Bashful Dragon Medium", "jellycat bashful dragon medium swing tag missing"),
    ("Jellycat Amuseables Tulip", "Jellycat Amuseables Tulip flower pot new"), ("Jellycat Fancy Carp", "Jellycat Fancy Fish new"), ("Jellycat Amuseables Sourdough", "Jellycat Amuseables Bread Loaf new"),
    ("The Cure - Disintegration (Vinyl LP)", "The Cure self titled vinyl LP new"), ("Weezer - Weezer (Blue Album) Vinyl", "Weezer self titled green album vinyl new"),
    ("The Cure - Close To Me (LP)", 'The Cure Close To Me 12" single LP new'), ("The Cure - Songs of a Lost World (2LP)", "The Cure Songs of a Lost World single LP vinyl new"),
    ("Olivia Dean - The Art of Loving (Vinyl LP)", "Olivia Deane Messy vinyl LP new"), ("Charli xcx - Brat (Vinyl)", "Charlie Puth Brat vinyl new"), ("Pink Floyd - Animals (Vinyl LP)", "Pinks Floyd Animals pink vinyl LP new"),
    ("Creed Aventus Eau de Parfum 100ml", "Creed Aventus Cologne edp 100ml new"), ("Carolina Herrera Good Girl Eau de Parfum 80ml", "Carolina Herrara Very Good Girl edp 80ml new"),
    ("BaByliss 9000 Cordless Straightener", "BaByliss 9000 cordless hair curler new"), ("Philips Lumea IPL 9000", "Philips Lumea 9000 IPL replacement attachment hair removal new"),
    ("NuFACE Trinity+ Starter Kit", "NuFACE Trinity Starter Kit New"), ("Therabody Theragun Mini", "Theragun Mini 2nd Gen Therabody New Sealed"), ("Foreo Luna Mini", "Foreo Luna Mini EU plug new"), ("Braun Silk-expert Pro 5 IPL", "braun silk expert pro5 gen 2 ipl hair removal boxed new"),
    ("Jellycat Odell Octopus - Medium", "Odell the octopus by Jellycat 23cm purple soft toy new w/ tags"), ("HUGO BOSS Boss Bottled Eau de Toilette 100ml", "Hugo Boss Bottled Night EDT 100ml"),
    ("God of War + God of War Ragnarok", "God of War Ragnarok"),
    # a second thing of the lane sold with it
    ("BaByliss 9000 Cordless Straightener", "BaByliss 9000 cordless straightener and hair dryer set new"), ("BaByliss 9000 Cordless Straightener", "BaByliss 9000 cordless hair straightener and dryer new"),
    ("Philips Lumea IPL 9000", "Philips Lumea 9000 IPL hair remover and trimmer new"), ("Ninja CREAMi NC300UK", "Ninja Creami NC300UK and Ninja Creami Deluxe NC501UK new"),
    ("Shark CryoGlow LED Face Mask FW312UK", "Shark CryoGlow LED mask FW312UK new & Oral-B iO5 toothbrush"), ("Amuseables Croissant", "Jellycat amuseables croissant and cake new"),
    ("Sunrise on the Reaping - Suzanne Collins (Hardback)", "Sunrise on the Reaping & Hunger Games Suzanne Collins hardback new"),
    ("Sunrise on the Reaping - Suzanne Collins (Hardback)", "The Hunger Games and Sunrise on the Reaping Suzanne Collins hardback new"),
    ("Sunrise on the Reaping & The Hunger Games - Suzanne Collins (Hardback)", "Sunrise on the Reaping Suzanne Collins hardback new"),
    ("Hello Beautiful - Ann Napolitano (Hardback)", "Hello Beautiful Ann Napolitano hardback new + Legends & Lattes by Travis Baldree"),
    ("Ghost of Yotei - Collector's Edition - PS5", "Ghost of Yotei PS5 Collectors Ed. w/ mask + stand new & Resident Evil Requiem Steelbook Edition"),
    ("Warhammer The Old World: Grand Cathay Army Set", "Warhammer Old World Grand Cathay Army Box New + The Emperor's Children Army Set"),
    ("Dyson V8 Cordless Vacuum Cleaner", "Dyson V8 Absolute Cordless Vacuum Cleaner New Sealed"), ("Shark Stratos Cordless Vacuum Cleaner", "Shark Stratos Corded Upright Vacuum Cleaner New Boxed")])
def test_the_word_that_matters_is_not_taken_for_chatter(post, sale):
    assert not matches(post, sale) and not matches(sale, post)


@pytest.mark.parametrize("post,sale,words", [
    ("The Housemaid (Freida McFadden) Paperback", "The Housemaid Freida McFadden paperback new", "Workbook Calendar Prequel Proof Signed Illustrated"),
    ("Burberry Her Eau de Parfum 50ml", "Burberry Her EDP 50ml New & Sealed", "Intense Elixir Rose Petals Tester Refill Mini"),
    ("Jellycat Bashful Kitten - Medium", "Jellycat Bashful Kitten Medium BNWT", "Luxe Blossom Pink Christmas Pyjamas Baby"),
    ("Hirono Shelter Series Figures Blind Box", "Pop Mart Hirono Shelter Blind Box Sealed", "Secret Confirmed Lamp Mega Halloween"),
    ("The Cure - Songs of a Lost World (Vinyl LP)", "The Cure Songs Of A Lost World Vinyl LP New", "Live Remixes Marble Instrumental Signed Deluxe"),
    ("Kill Team: Hivestorm", "Kill Team Hivestorm Warhammer 40k New Sealed", "Terrain Heads Upgrade Rules Tokens Aquilons"),
    ("Ghost of Yōtei (PS5)", "Ghost of Yotei PS5 New Sealed", "Legends Deluxe Soundtrack Steelbook Expansion")])
def test_one_word_that_makes_it_another_product_is_enough(post, sale, words):
    assert matches(post, sale)
    first, rest = sale.split(" New")[0].split(" Sealed")[0], sale.split()[-1]
    for word in words.split():
        assert not matches(post, f"{first} {word} {rest}"), word


@pytest.mark.parametrize("title,left", [
    ("Heaven Sent new, unwanted xmas present, posted same day", "Heaven Sent new"), ("Sauvage Gift Set unwanted gift", "Sauvage Gift Set"), ("Ice Age 3 PS3", "Ice Age 3 PS3"),
    ("Aventus Batch 22R11", "Aventus Batch 22R11"), ("Disc 1 only", "Disc 1 only"), ("Box only no game", "Box only no game"), ("new read description", "new read description")])
def test_chatter_never_takes_a_part_of_the_name(title, left):
    assert " ".join(without_chatter(title).replace(",", " ").split()) == left


# ---- strangers' input and speed -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bit", [
    "signed ", "1/", "limited to ", "by a. ", "by rebecca ", "box set of 6 ", "(book ", "100ml ", "pour homme ", "black & ", "red vinyl ", "2 x ", "with map & ", "including a ",
    "for labubu ", "eau de ", "warhammer 40,000 ", "jellycat little ", "dyson hd07uk ", "pop mart whole set ", " ", "-", "((", "é", "A.B.", "waterstones vol 1-", "9999999999 ",
    "collector with ", "collector vinyl ", "collectors ed ps5 with a + b & ", "from harrods ", "purchased from ", "beetlejuice ", "illustrated by ", "r f k ", "'s a ", "book 1 ", "with box and card & ",
    "& the hunger games ", "blood and ash & ", "ed & edition ", "and a dryer ", "nc300uk + ", "+ space marines ", "croissant and cake ", "foil bag sealed ", "swing tag ", "- mel robins ", "self titled ", "single lp ", "citadel base paint ", "led mask light therapy ", "straightners hair ", "trinity+ ", "gen 2 ",
    "+ god of war ", "hunger games prequel ", "dark fantasy ", "l homme ", "ipl hair removal ", "x - x ", "dk ",
    "skaven v ", "30 k ", "clean and empty ", "co anda ", "oral b io ", "kids racing ", "read ", "\t"])
def test_a_strangers_title_cannot_hold_it_up(bit):
    for start in ("", "Jellycat ", "Pop Mart Labubu ", "Warhammer ", "Waterstones ", "Vinyl LP ", "Dior Sauvage EDP 100ml ", "PS5 ", "Dyson "):
        text = start + bit * 20_000
        assert took(other_edition, text, f"{start}New") < 2 and took(search_words, text[:4000]) < 2 and took(product_key, text[:4000]) < 2
        assert took(is_multi, text[:4000]) < 2 and took(undecided, text, [f"{start}New", text]) < 2
        assert took(same_name, f"{start}New", text) < 2 and took(same_name, text, f"{start}New") < 2 and took(without_chatter, text[:4000]) < 2


def test_empty_titles_are_no_edition():
    assert not other_edition("", "") and key_words("") == "" and undecided("", []) == "" and search_words("") == ""


def test_reading_thousands_of_titles_is_quick():
    """One card per product compares every new deal with the others: facts are read once per title (HANDOFF: 5,000 deals in about half a second)."""
    titles = [f"{name} {n}" for n in range(500) for name in ("Fourth Wing Rebecca Yarros Hardback", "Dior Sauvage EDP 100ml", "Sony Headphones Model")]
    started = time.process_time()
    for title in titles:
        read(title, edition_guard.lanes_of(title))
    first = time.process_time() - started
    started = time.process_time()
    for title in titles:
        read(title, edition_guard.lanes_of(title))
    assert first < 6 and time.process_time() - started < 0.2, first


def test_a_price_stored_from_another_edition_is_not_used_again(app):
    """Before the guard the standard game was priced from its Collector's Edition: that price must not live on for 14 days."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.models import Deal, SoldComp
    from app.schemas import NormalizedLead
    from app.services.product_memory import ProductMemory

    title, url = "Resident Evil Requiem (PS5)", "https://www.argos.co.uk/p/1"

    def stored(deal_id, sold):
        with app.state.session_factory() as db:
            db.query(SoldComp).delete()
            db.query(Deal).delete()
            db.add(Deal(id=deal_id, guild_name="G", channel_name="online-flips", channel_id="1", raw_text=text, title=title, retailer="Argos", buy_url=url,
                        buy_price_gbp=49.99, avg_sold_price_gbp=140, fee_amount_gbp=18, net_profit_gbp=60, net_roi_pct=120, qualified=True, price_basis="ebay_sold",
                        ingested_at=datetime.now(timezone.utc),
                        comps=[SoldComp(title=t, price_gbp=140, url=f"https://www.ebay.co.uk/itm/1234567890{i}") for i, t in enumerate(sold)]))
            db.commit()

    text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nCurrent Price: £49.99"
    lead = NormalizedLead(guild_name="G", channel_name="online-flips", channel_id="1", unified_text=text, urls=[url], item_fingerprint="a", dedup_hash="a", timestamp="")
    runtime = SimpleNamespace(platform_fee_pct=13.0, default_shipping_gbp=4.5, min_roi_pct=30.0, min_net_profit_gbp=30.0, default_cashback_pct=0.0)
    memory = ProductMemory(app.state.session_factory)
    stored("right", ["Resident Evil Requiem PS5 New Sealed", "Resident Evil Requiem PlayStation 5"])
    assert memory.knows(text) and memory.handle(lead, runtime) is not None
    stored("wrong", ["Resident Evil Requiem PS5 New Sealed", "Resident Evil Requiem Collector's Edition PS5 New"])
    assert memory.handle(lead, runtime) is None and memory.stats["priced_from_another_edition"] == 1


def test_the_rog_ally_and_the_ally_x_are_never_priced_together():
    """Both were priced from one list of sales, so an Ally for £430 looked like a bargain beside the Ally X for £740."""
    sold = [SoldCompItem(title=f"ASUS ROG Xbox {name} New", price_gbp=price, condition="Brand New")
            for name, price in (("Ally Handheld", 430), ("Ally", 420), ("Ally 512GB", 440), ("Ally X", 740), ("Ally X Handheld", 735), ("Ally X", 750))]
    assert {c.price_gbp for c in agreeing("ASUS ROG Xbox Ally", sold)} == {430, 420, 440}
    assert {c.price_gbp for c in agreeing("ASUS ROG Xbox Ally X", sold)} == {740, 735, 750}
    assert product_key("ASUS ROG Xbox Ally") != product_key("ASUS ROG Xbox Ally X")


@pytest.mark.parametrize("post,sale,same", [
    ("Pop Mart Skullpanda Winter Symphony Plush Whole Set (6 pcs)", "Pop Mart Skullpanda Winter Symphony Whole Set 6 Figures New", False),  # "6 figures" says how many and what
    ("Pop Mart Skullpanda Winter Symphony Plush Whole Set (6 pcs)", "Pop Mart Skullpanda Winter Symphony 6 Figures Whole Set New", False),
    ("Pop Mart Skullpanda Winter Symphony Plush Whole Set (6 pcs)", "Skullpanda Winter Symphony Full Set of 6 Figures Sealed Pop Mart", False),
    ("Pop Mart Skullpanda Winter Symphony Figure Whole Set", "Pop Mart Skullpanda Winter Symphony Whole Set 6 Figures New", True),
    ("ASUS ROG Ally X", "ASUS ROG Ally X-Box Brand New Sealed", False), ("ASUS ROG Ally X", "ASUS ROG Ally x Xbox New Sealed", False), ("ASUS ROG Ally X", "ASUS ROG Ally-X New Sealed", True),
    ("Shark Stratos Cordless Stick Vacuum Cleaner", "Shark Stratos Upright Vacuum Cleaner Brand New", False), ("Shark Stratos Upright Vacuum Cleaner", "Shark Stratos Upright Vacuum New", True),
    ("Shark Stratos Cordless Stick Vacuum Cleaner", "Shark Stratos Cordless Vacuum Cleaner New", True), ("Ninja Woodfire Electric BBQ Grill & Smoker", "Ninja Woodfire Electric Oven New", False),
    ("DualSense Edge Wireless Controller 30th Anniversary Limited Edition", "DualSense Wireless Controller 30th Anniversary Limited Edition New", False),  # £300 and £120: a long title may not lose that word
    ("DualSense Edge Wireless Controller 30th Anniversary Limited Edition", "DualSense Edge Wireless Controller 30th Anniversary Limited Edition New", True),
    ("Nintendo Switch 2", "Nintendo Switch 2 Brand New Sealed", True), ("Sony PlayStation 5", "Sony PlayStation 5 Brand New Sealed", True), ("Nintendo Switch 2", "Nintendo Switch 2 Game Brand New Sealed", False),
    ("Nintendo Switch 2", "Nintendo Switch 2 Mario Kart World New", False), ("Nintendo Switch 2", "Nintendo Switch Brand New", False), ("Sony PlayStation 5", "Sony PlayStation 5 Pro New", False)])
def test_two_machines_two_forms_and_a_bare_console(post, sale, same):
    """Found when the auction hunter and these rules first ran together."""
    assert matches(post, sale) == same


def _prices(*sales):
    return [SoldCompItem(title=title, price_gbp=price, condition="Brand New") for title, price in sales]


def test_boxed_is_no_xbox():
    """"Ally X-Box" is the Xbox one, and "Ally X Boxed" the dear one in its box."""
    sales = _prices(("ASUS ROG Ally X Boxed Brand New Sealed", 745), ("ASUS ROG Ally X Boxed New", 750), ("ASUS ROG Ally X - Boxed & Sealed New", 740), ("ASUS ROG Ally Brand New Sealed", 435), ("ASUS ROG Ally X Box Sealed", 700))
    assert [s.price_gbp for s in agreeing("ASUS ROG Ally", sales)] == [435]
    assert [s.price_gbp for s in agreeing("ASUS ROG Ally X", sales)] == [745, 750, 740]


@pytest.mark.parametrize("name", ["Pop Mart Labubu Big Into Energy Whole Set", "Pop Mart Labubu Exciting Macaron Whole Set", "Pop Mart Crybaby Crying Again Whole Set"])
@pytest.mark.parametrize("figures", ["Whole Set 6 Figures New Sealed", "Whole Set of 6 Figures New"])
def test_a_seller_who_counts_figures_does_not_take_the_price_away(name, figures):
    plain = name.removesuffix(" Whole Set")
    sales = _prices(*((f"{name} New Sealed", 148 + i) for i in range(4)), (f"{plain} {figures}", 150), (f"{plain} Plush Whole Set New Sealed", 150))
    kept = agreeing(name, sales)
    assert len(kept) >= 5 and any("Figures" in s.title for s in kept)
    assert not any("Figures" in s.title for s in agreeing(f"{plain} Plush Whole Set", sales)), "figures are no plush"


@pytest.mark.parametrize("ours, theirs", [
    ("Pop Mart Hirono Shelter Series Figure Blind Box", "Pop Mart Hirono Shelter Series Blind Box Figure New Sealed"),
    ("HIRONO Shelter Series Figures Blind Box", "Hirono Shelter blindbox figure pop mart brand new foil not opened"),
    ("LABUBU × Coca-Cola Series Figures Blind Box", "Pop Mart The Monsters Labubu Coca Cola blind box figure new sealed")])
def test_a_blind_box_figure_is_a_figure(ours, theirs):
    assert same_product(ours, theirs, "Brand New")
    assert not same_product(ours, theirs.replace("figure", "").replace("Figure", ""), "Brand New"), "and one that does not say so may be a pendant"
