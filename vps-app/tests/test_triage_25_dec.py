"""Posts of 24 Dec 2026, read on the 25th, that a wrong rule had blocked, as they came in."""

import pytest

from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload
from app.services.normalizer import flatten_payload, is_clothing_post, is_footwear_post, why_excluded, without_web_codes
from app.services.product_key import plain_title
from app.services.same_item import is_multi, search_words


def post(title, url, *fields, author=""):
    return flatten_payload(IngestPayload(
        guild_name="g", channel_name="⚡┇pokemon-aio-scraper", channel_id="1", content="",
        embeds=[EmbedPayload(title=title, url=url, author_name=author, footer_text="House of Resell In-House",
                             fields=[EmbedFieldPayload(name=n, value=v) for n, v in fields])]))


@pytest.mark.parametrize("title, reads, searched", [
    ("Pokemon 30th Celebration &#8211; Elite Trainer Box", "Pokemon 30th Celebration – Elite Trainer Box", "30th celebration elite trainer box"),
    ("Pokemon Prismatic Evolutions &#8211; Super Premium Collection", "Pokemon Prismatic Evolutions – Super Premium Collection",
     "prismatic evolutions super premium collection"),
    ("Pokemon Chaos Rising Booster Box &#8211; 36 Pack", "Pokemon Chaos Rising Booster Box – 36 Pack", "chaos rising booster box"),
    ("Disney Lorcana Archazia&#8217;s Island Booster Box", "Disney Lorcana Archazia’s Island Booster Box", "lorcana archazia's island booster box"),
    ("Gundam Stardust Trails Booster Box &#8211; GD06", "Gundam Stardust Trails Booster Box – GD06", "gundam stardust trails booster box gd06"),
])
def test_a_shops_web_codes_do_not_reach_the_ebay_search(title, reads, searched):
    text, _ = post(title, "https://www.plusmarketing.co.uk/shop/pokemon/a-box/", ("Current Price", "£125.00"), ("Variants in stock", title))
    assert f"Title: {reads}\n" in text and "&#" not in text
    assert search_words(plain_title(reads)) == searched


def test_only_whole_web_codes_are_read():
    link = "https://shop.example/p?a=1&region=uk&copy=2&LH_Sold=1"
    assert without_web_codes(link) == link and without_web_codes("Marks & Spencer; AT&T;") == "Marks & Spencer; AT&T;"
    assert without_web_codes("Scarlet &#38; Violet &amp; more") == "Scarlet & Violet & more" and without_web_codes(None) == ""
    assert without_web_codes("Box&#10;Price: £1") == "Box Price: £1"  # a title cannot write a line of its own


def test_two_legends_is_the_name_of_one_box():
    assert not is_multi("One Piece Two Legends OP-08 Booster Box")
    assert is_multi("Two One Piece OP-08 Booster Boxes") and is_multi("One Piece OP-08 Booster Box x2")


def test_a_lego_set_of_dresses_is_not_clothing():
    text, urls = post("Maleficent's and Cruella De Vil's Dresses", "https://www.lego.com/en-gb/product/maleficents-and-cruella-de-vils-dresses-43262",
                      ("Current Price", "£29.99"), author="LEGO")
    assert "Title: LEGO Maleficent's" in text and not is_clothing_post(text, urls)
    for title, link in (("Minifigure Packable Tote", "minifigure-packable-tote-5008687"), ("Ninjago T-Shirt", "ninjago-t-shirt")):
        assert is_clothing_post(*post(title, f"https://www.lego.com/en-gb/product/{link}", ("Price", "£11.19"), author="LEGO")), title


def test_boots_the_chemist_sells_no_footwear():
    text, urls = post("Boots Aroma Edit Eau De Toilette Trio Collection", "https://www.boots.com/boots-aroma-edit-eau-de-toilette-trio-collection-10386802",
                      ("Current Price", "£8.00"), author="Boots")
    assert not is_footwear_post(text, urls) and not why_excluded(text, urls)
    deal = "https://www.hotukdeals.com/deals/{}"
    bottle = deal.format("boots-hot-water-bottle-cable-knit-cream-5073071")
    assert not why_excluded(f"[Embed 1]\nTitle: Boots Hot Water Bottle - Cable Knit Cream\nURL: {bottle}\nPrice: £2.00\nRetailer: Boots", [bottle])
    for name, slug, shop in (("Mens Leather Chelsea", "boots-mens-leather-chelsea-1", "Next"), ("Winter pair", "walking-boots-2", "Boots Kitchen Appliances")):
        assert why_excluded(f"[Embed 1]\nTitle: {name}\nURL: {deal.format(slug)}\nPrice: £20.00\nRetailer: {shop}", [deal.format(slug)]) == "looks like shoes", name
    assert why_excluded("[Embed 1]\nTitle: Adidas Samba trainers\nURL: https://www.boots.com/x\nRetailer: Boots", ["https://www.boots.com/x"])
