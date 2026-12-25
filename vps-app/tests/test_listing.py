"""The eBay listing helper: titles of at most 80 characters, three prices with profit, delivery band, and who may open it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.models import Deal, LedgerEntry, SoldComp
from app.services import simple_delivery
from app.services import listing
from app.services.listing import TITLE_MAX, ebay_title, ending, fit_title, maker_of, number_of, prepare, product_name, tiers_for
from app.services.payouts import FeeConfig
from app.services.valuation import judge_deal
from app.services.worker import get_or_create_runtime_settings
from tests.conftest import login, register_user

REAL_TITLES = sorted({p["post"] for p in json.loads((Path(__file__).parent / "fixtures/title_pairs.json").read_text())["pairs"]}
                     if isinstance(json.loads((Path(__file__).parent / "fixtures/title_pairs.json").read_text()), dict)
                     else {p["post"] for p in json.loads((Path(__file__).parent / "fixtures/title_pairs.json").read_text())})


def _title(raw, brand="", sku="", url=""):
    name = product_name(raw)
    return ebay_title(raw, maker_of(brand, "", name), number_of(raw, sku, url))


def test_every_real_shop_title_fits_ebay_and_says_it_is_new():
    assert len(REAL_TITLES) > 600
    for raw in REAL_TITLES:
        title = _title(raw)
        assert 3 <= len(title) <= TITLE_MAX == 80, (len(title), title, raw)
        assert title == " ".join(title.split()) and "£" not in title and "%" not in re.sub(r"\b(?:[124]00|1000)%", "", title), title
        assert not re.search(r"[-,|(/&]$|^[-,|)]", title), title
        want = ending(raw)
        if want and len(product_name(raw)) + len(want) + 1 <= 60:
            assert title.endswith(want), title


@pytest.mark.parametrize("raw, sku, want", [
    ("LEGO Marvel Daily Bugle", "76178", "LEGO Marvel Daily Bugle 76178 Brand New Sealed"),
    ("SAVE 30%! LEGO Icons Optimus Prime 10302 - now £119.99 at Smyths", "", "LEGO Icons Optimus Prime 10302 Brand New Sealed"),
    ("Pokemon TCG: Prismatic Evolutions Elite Trainer Box", "N/A", "Pokemon TCG Prismatic Evolutions Elite Trainer Box Brand New Sealed"),
])
def test_titles_carry_the_maker_the_product_the_number_and_the_condition(raw, sku, want):
    got = _title(raw, sku="" if sku == "N/A" else sku)
    assert re.sub(r"[:]", "", got) == want


def test_over_long_titles_keep_the_maker_the_kind_and_the_number():
    raw = ("LEGO Star Wars Millennium Falcon Ultimate Collector Series Building Kit for Adults, Collectible Display Model, Gift Idea "
           "for Fans of the Films 75192")
    title = _title(raw)
    assert len(title) <= 80 and title.startswith("LEGO Star Wars Millennium Falcon") and "75192" in title


def test_used_goods_are_never_called_new():
    assert ending("Sony WH-1000XM5 headphones (Refurbished)") == ""
    assert "New" not in _title("Sony WH-1000XM5 headphones (Refurbished)")
    assert ending("Barbie Signature Holiday Doll in Red Dress") == "Brand New"  # a doll in a dress is not clothes "with tags"


@pytest.mark.parametrize("raw, words", [
    ("Bose QuietComfort 45 Headphones - Reconditioned", "reconditioned"), ("Apple iPhone 14 128GB Midnight Unlocked (Renewed)", "renewed"),
    ("Apple AirPods Pro 2 - Like New", "like new"), ("iPhone 15 128GB Grade B Unlocked", "grade b"), ("Samsung Galaxy Buds3 B-Grade", "b-grade"),
    ("Sony WH-1000XM5 Headphones Unboxed", "unboxed"), ("Oral-B iO9 no box", "no box"), ("LEGO Star Wars Millennium Falcon 75192 (box damaged)", "box damaged"),
    ("Sony PlayStation 5 Pro 2TB - Open Box", "open box"), ("Dyson Airwrap ex-display", "ex-display"), ("LEGO 75192 - not sealed", "not sealed"),
])
def test_what_the_shop_did_not_sell_as_new_is_never_listed_as_new_or_sealed(app, client, raw, words):
    assert listing.not_new(raw) == words and ending(raw) == ""
    with app.state.session_factory() as db:
        db.add(_deal(title=raw))
        db.commit()
        kit = prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=db.get(Deal, "lst-1"))
    said = f"{kit.title}\n{kit.description}".lower().replace(words, "").replace("not sealed", "")
    assert "new" not in said and "sealed" not in said and "never opened" not in said
    assert any(words in w and "did not sell this as plain new stock" in w and "expect less" in w for w in kit.warnings) and dict(kit.specifics).get("Condition") is None


def test_a_tidied_title_does_not_hide_what_the_post_said_about_its_condition(app, client):
    with app.state.session_factory() as db:
        deal = _deal(title="Bose QuietComfort 45 Headphones")
        deal.raw_text = "[Embed 1]\nTitle: Bose QuietComfort 45 Headphones - Reconditioned\nPrice: £99"
        db.add(deal)
        entry = LedgerEntry(user_id=1, deal_id="lst-1", title="Bose Headphones", quantity_bought=1, actual_buy_gbp=99)
        db.add(entry)
        db.commit()
        kit = prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=deal, entry=entry)
    assert kit.condition == "" and "new" not in kit.title.lower() and any("reconditioned" in w for w in kit.warnings)


@pytest.mark.parametrize("raw, want", [
    ("Mulberry Small Continental French Purse Black", "Brand New"), ("Ray-Ban Wayfarer Sunglasses", "Brand New"), ("Nintendo Switch 2 Pro Controller", "Brand New"),
    ("Bandai Master Grade Gundam Barbatos", "Brand New"), ("Lightailing LED Light Kit for LEGO Rivendell 10316 (Set Not Included)", "Brand New"),
    ("Pokemon TCG 9 Pocket Binder", "Brand New"), ("Nintendo Switch 2 Console 256GB", "Brand New"), ("Dyson Airwrap (sealed)", "Brand New Sealed"),
    ("LEGO Icons Optimus Prime 10302", "Brand New Sealed"), ("Mario Kart World (Nintendo Switch 2)", "Brand New Sealed"), ("Pokemon Prismatic Evolutions ETB", "Brand New Sealed"),
    ("2024 Topps Chrome Formula 1 Hobby Box", "Brand New Sealed"), ("Oasis Definitely Maybe 2LP Vinyl", "Brand New Sealed"), ("Nike Tech Fleece Hoodie", "Brand New With Tags"),
])
def test_only_what_is_sold_sealed_is_called_factory_sealed(raw, want):
    assert ending(raw) == want
    assert ("factory sealed" in listing.describe(raw, "", "", want, False)) == ("Sealed" in want)


# ---- what an 80-character title may lose ---------------------------------------------------------------------------------
@pytest.mark.parametrize("raw, words", [
    ("Teenage Mutant Ninja Turtles: Shredder's Revenge (Nintendo Switch)", "Nintendo Switch"),
    ("Switch 2 Pro Controller (Resident Evil Requiem Edition) instore C&C only", "Resident Evil Requiem Edition"),
    ("Bose QuietComfort Ultra Wireless Noise Cancelling Headphones (2nd Gen), Black", "2nd Gen Black"),
    ("Pokemon Card Game VSTAR Universe s12a High Class Pack Booster Box (Japanese)", "High Class Pack Booster Box Japanese"),
    ("LEGO Star Wars Ultimate Collector Series Millennium Falcon 75192", "Millennium Falcon 75192"),
    ("The Chemist by A.A. Dhand - Goldsboro Books Exclusive, Signed & Numbered Limited Edition of 1,500", "A.A Dhand"),  # initials are no small words
    ("Hogwarts Legacy Deluxe Edition Collectors Steelbook Case (PlayStation 5)", "PlayStation 5"),
    ("Sony Wireless Noise Cancelling Over-Ear Headphones with Alexa Voice Control and Quick Charge WH-1000XM5 (2nd Gen) Size M UK Version", "2nd Gen Size M"),
])
def test_a_shorter_title_keeps_what_decides_which_one_it_is(raw, words):
    title = _title(raw)
    assert words in re.sub(r"[()]", "", title) and len(title) <= 80 and "C&C" not in title and "New" in title


def test_no_real_title_loses_a_word_that_counts_without_saying_so(app, client):
    plain = lambda text: [w.strip("()'\".:,!").lower() for w in re.sub(r"magic:? the gathering|\bmtg\b", "magic", re.sub(r"(?:trading )?card game", "tcg", text, flags=re.IGNORECASE), flags=re.IGNORECASE).split()]  # noqa: E731
    lost_any = 0
    for raw in REAL_TITLES:
        name = product_name(raw)
        title, left_out = fit_title(raw, ending(raw), maker_of("", "", name), number_of(raw, "", ""))
        little = " ".join(m.group(0) for p in (listing._FILLER_RE, listing._PIECES_RE, listing._SMALL_RE, listing._LINK_RE) for m in p.finditer(name))
        lost = set(plain(name)) - set(plain(title)) - {""}
        lost_any += bool(lost)
        assert lost <= set(plain(" ".join(left_out))) | set(plain(little)) | {"&"}, (raw, title, lost, left_out)
    # 42 of the first 685, 50 of 2,098 since the book, record and perfume titles came in: 126 before the ending gave way first. What is only
    # the number of packs in the box may go
    assert lost_any <= 0.025 * len(REAL_TITLES)

    long = "Air Fryer Silicone Trivet Compatible for Ninja Crispi, Non-Slip Hot Pads, Heat-Resistant Mats for Air Fryer (Creamy White)"
    with app.state.session_factory() as db:
        db.add_all([_deal(title=long), _deal("lst-2")])
        db.commit()
        kits = [prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=db.get(Deal, i)) for i in ("lst-1", "lst-2")]
    assert any("Left out of the title: " in w and "Heat-Resistant" in w for w in kits[0].warnings) and not kits[1].warnings


# ---- prices and profit -------------------------------------------------------------------------------------------------
def _deal(deal_id="lst-1", title="LEGO Marvel Daily Bugle 76178", buy=250.0, prices=(360, 370, 380, 385, 390, 395, 400, 410), **kw):
    d = Deal(id=deal_id, title=title, retailer="John Lewis", category="lego_toys", buy_price_gbp=buy, buy_url="https://www.johnlewis.com/p1", raw_text="x",
             avg_sold_price_gbp=sorted(prices)[len(prices) // 2], fee_amount_gbp=0, shipping_gbp=9.99, net_profit_gbp=60, net_roi_pct=24, qualified=True, **kw)
    d.comps = [SoldComp(marketplace="eBay UK", sold_date=f"2026-12-{10 + i:02d}", condition="Brand New", price_gbp=p, title=title,
                        url=f"https://www.ebay.co.uk/itm/{1000 + i}") for i, p in enumerate(prices)]
    judge_deal(d)
    return d


def test_the_three_prices_are_the_stored_percentiles_with_the_profit_of_each(app, client):
    with app.state.session_factory() as db:
        db.add(_deal())
        db.commit()
        d = db.get(Deal, "lst-1")
        rt = get_or_create_runtime_settings(db, app.state.settings, 1)
        kit = prepare(rt, deal=d)
        assert [t.name for t in kit.tiers] == ["Fast Flip", "Market", "Max Margin"]
        assert [t.price for t in kit.tiers] == [round(x, 2) for x in (d.value_low_gbp, d.value_market_gbp, d.value_high_gbp)]
        assert kit.tiers[0].price < kit.tiers[1].price < kit.tiers[2].price
        for t in kit.tiers:
            assert t.private_net == pytest.approx(t.price - 250 - kit.postage, abs=0.011)  # private sellers pay eBay nothing
            assert t.business_net < t.private_net and t.private_roi == pytest.approx(t.private_net / 250 * 100, abs=0.06)
        assert kit.title == "LEGO Marvel Daily Bugle 76178 Brand New Sealed" and ("LEGO Set Number", "76178") in kit.specifics
        assert "£" not in kit.description and "76178" in kit.description and "sealed" in kit.description.lower()


def test_one_known_price_gives_one_tier_and_none_gives_a_warning():
    cfg = FeeConfig()
    assert [t.name for t in tiers_for(50, 50, 50, 30, cfg)] == ["Market"]
    assert tiers_for(10, 20, 30, 0, cfg)[0].private_roi is None


@pytest.mark.parametrize("basis, note", [("ai_estimate", "an AI estimate, not real sales"), ("mixed", "only 1 sale could be checked")])
def test_an_ai_guess_keeps_its_own_price_and_its_low_confidence(app, client, basis, note):
    with app.state.session_factory() as db:
        deal = _deal(title="Dyson Airwrap Complete Long", prices=(365, 366, 368, 370, 370, 372, 374, 375))
        for comp in deal.comps:
            comp.url = ""
        deal.price_basis, deal.avg_sold_price_gbp, deal.value_low_gbp, deal.value_market_gbp, deal.value_high_gbp = basis, 330, None, None, None
        deal.price_confidence, deal.confidence_score, deal.confidence_note = "low", 10, note
        db.add(deal)
        db.commit()
        kit = prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=deal)
    assert [t.price for t in kit.tiers] == [330] and kit.confidence_level == "low" and kit.why == note
    assert any(note in w and "Low confidence" in w for w in kit.warnings)


def test_a_bundle_is_priced_as_its_whole_total_not_as_one_of_its_items(app, client):
    with app.state.session_factory() as db:
        deal = _deal(title="3 item bundle", buy=100, prices=(40, 40, 41, 42), price_basis="verified")
        deal.avg_sold_price_gbp, deal.bundle_items_json = 200, json.dumps([{"title": f"Item {n}", "sold_gbp": 66} for n in range(3)])
        deal.value_low_gbp = deal.value_market_gbp = deal.value_high_gbp = None
        deal.price_confidence, deal.confidence_note = "medium", "a bundle, priced item by item"
        db.add(deal)
        db.commit()
        assert deal.bundle_items
        kit = prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=deal)
    assert [t.price for t in kit.tiers] == [200] and kit.tiers[0].hint == "its items sold one by one" and kit.why == "a bundle, priced item by item"
    assert any("total of the items sold one by one" in w for w in kit.warnings)


def test_real_sales_without_a_stored_range_still_give_three_prices(app, client):
    with app.state.session_factory() as db:
        deal = _deal(price_basis="verified")
        deal.value_low_gbp = deal.value_market_gbp = deal.value_high_gbp = None
        db.add(deal)
        db.commit()
        assert len(prepare(get_or_create_runtime_settings(db, app.state.settings, 1), deal=deal).tiers) == 3


def test_cashback_already_logged_lowers_the_cost(app, client):
    with app.state.session_factory() as db:
        db.add(_deal())
        entry = LedgerEntry(user_id=1, deal_id="lst-1", title="LEGO Marvel Daily Bugle 76178", quantity_bought=2, actual_buy_gbp=250, cashback_earned_gbp=20)
        db.add(entry)
        db.commit()
        rt = get_or_create_runtime_settings(db, app.state.settings, 1)
        kit = prepare(rt, deal=db.get(Deal, "lst-1"), entry=entry)
        assert kit.cost == 240 and kit.tiers[0].private_net == pytest.approx(kit.tiers[0].price - 240 - kit.postage, abs=0.011)


# ---- delivery ----------------------------------------------------------------------------------------------------------
def test_delivery_prices_follow_the_item_price_and_stop_at_750():
    band = simple_delivery.BY_KEY["small_1"]
    assert (band.price(75), band.price(75.01), band.price(150), band.price(750), band.price(751)) == (2.94, 3.38, 3.93, 6.84, None)
    for b in simple_delivery.BANDS:
        assert len(b.prices) == len(simple_delivery.PRICE_BANDS) and list(b.prices) == sorted(b.prices)
    assert simple_delivery.refused("Dyson Airwrap", 760) and not simple_delivery.refused("Dyson Airwrap", 400)
    assert simple_delivery.refused("Apple iPhone 17 128GB", 500) and not simple_delivery.refused("iPhone 17 128GB", 250)


@pytest.mark.parametrize("title, price, keys", [
    ("Pokemon TCG Surging Sparks Booster Pack", 4, ("large_letter",)),
    ("Pokemon TCG Prismatic Evolutions Elite Trainer Box", 90, ("small_1", "small_2")),
    ("LEGO Star Wars Millennium Falcon 75192", 700, ("parcel_10", "parcel_20")),
])
def test_the_band_follows_what_it_is(title, price, keys):
    assert simple_delivery.band_for(title, price).key in keys


# ---- the pages ---------------------------------------------------------------------------------------------------------
def test_the_listing_opens_in_the_window_or_as_a_page_with_copy_buttons(app, client):
    with app.state.session_factory() as db:
        db.add(_deal())
        db.commit()
    full = client.get("/listing/deal/lst-1")
    part = client.get("/listing/deal/lst-1", headers={"HX-Request": "true"})
    assert full.status_code == part.status_code == 200 and "<html" in full.text and "<html" not in part.text
    assert part.text.count("data-copy-from=") == 2 and part.text.count("data-kit-tier=") == 3 and "no-store" in part.headers["cache-control"]
    assert 'maxlength="80"' in part.text and "LEGO Marvel Daily Bugle 76178 Brand New Sealed</textarea>" in part.text
    assert "Private seller" in part.text and "Business seller" in part.text and "https://www.ebay.co.uk/sl/sell" in part.text
    assert part.text.count("if the seal is broken or it never had one") == 2  # beside the title and beside the description
    # the button is where it is needed
    assert "/listing/deal/lst-1" in client.get("/reports/lst-1").text and "/listing/deal/lst-1" in client.get("/").text


def test_a_hostile_title_cannot_put_markup_in_the_page(app, client):
    with app.state.session_factory() as db:
        db.add(_deal(title='LEGO 76178 </textarea><script>alert(1)</script> "onfocus=x'))
        db.commit()
    page = client.get("/listing/deal/lst-1", headers={"HX-Request": "true"}).text
    assert "<script>alert" not in page and page.count("</textarea>") == 2


def test_guests_sign_in_first_and_nobody_sees_someone_elses_stock(app, client, anon_client):
    with app.state.session_factory() as db:
        db.add_all([_deal(), _deal("lst-2", owner_user_id=1), LedgerEntry(user_id=1, title="LEGO 76178", quantity_bought=1, actual_buy_gbp=10)])
        db.commit()
    assert anon_client.get("/listing/deal/lst-1", follow_redirects=False).status_code in (302, 303)
    assert anon_client.get("/listing/deal/lst-1", headers={"HX-Request": "true"}).headers["hx-redirect"].startswith("/login")
    assert client.get("/listing/ledger/1").status_code == 200 and client.get("/listing/deal/lst-2").status_code == 200
    other = register_user(app, "other@example.com")
    assert other.get("/listing/ledger/1").status_code == 404 and other.get("/listing/deal/lst-2").status_code == 404
    assert other.get("/listing/deal/lst-1").status_code == 200 and other.get("/listing/deal/nope").status_code == 404
    guest_feed = anon_client.get("/").text
    assert "/listing/deal/" not in guest_feed


def test_static_files_carry_a_version_and_are_kept(client):
    page = client.get("/holdings").text
    address = re.search(r'/static/app\.js\?v=[0-9a-f]{10}', page).group(0)
    reply = client.get(address)
    assert reply.status_code == 200 and "immutable" in reply.headers["cache-control"] and "javascript" in reply.headers["content-type"]
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert client.get("/static/../main.py").status_code == 404 and client.get("/static/%2e%2e/main.py").status_code == 404
