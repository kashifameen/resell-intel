"""Model numbers for everything but LEGO: searched for first, and a warning (never hiding the deal) when unproven."""

import asyncio
from types import SimpleNamespace as N

import pytest

from app.schemas import SoldCompItem
from app.services import ebay_uk
from app.services.fast_price import FastPrice
from app.services.model_check import caution, mentions, model_note, model_numbers
from app.services.notifier import build_deal_alert
from app.services.same_item import is_same_item, search_words
from app.models import Deal, SoldComp


@pytest.mark.parametrize("title,models,query", [
    ("Shark LU250UKT Rotator Pet LiftAway Corded Bagless Upright Vacuum Cleaner", ["lu250ukt"], "shark lu250ukt"),
    ("Philips Series 9000 Prestige Ultra Wet and Dry Electric Shaver - XP9407/37", ["xp9407"], "philips xp9407"),
    ("Philips I9000 Wet & Dry Electric Shaver XP9200/30", ["xp9200", "i9000"], "philips xp9200"),
    ("Sony WH-1000XM5 Wireless Headphones - Black", ["wh-1000xm5"], "sony wh 1000xm5"),
    ("Braun Series 9 PRO Plus Electric Shaver 9610S", ["9610s"], "braun 9610s"),
    ("WM6211 Ultra Slim TV Bracket One For All", ["wm6211"], "wm6211"),
    ("LEGO PlayStation 40899 Astro Bot", [], "lego 40899"),
])
def test_the_model_number_is_searched_for(title, models, query):
    assert model_numbers(title) == models and search_words(title) == query


@pytest.mark.parametrize("title", [
    "Anker Power Bank 10000mAh 22.5W", "Samsung 990 PRO 2TB 7450MB/s", "Argos Home Curtain 229x229cm", "Dior Sauvage 100ml",
    "Pokemon Mega Evolution 151 Booster Box", "Magic: The Gathering B0FRBFT2BK", "Shark VacMop 2-in-1", "Now 1990s Hits", "£1299 TV"])
def test_sizes_and_ids_are_not_models(title):
    assert model_numbers(title) == []


def test_spacing_does_not_matter_but_the_model_does():
    assert mentions("wh-1000xm5", "Sony WH1000XM5 new") and mentions("wh-1000xm5", "WH 1000XM5")
    assert not mentions("xp9407", "Philips XP94071") and not mentions("wh-1000xm5", "Sony WH-1000XM4")


def _sale(title, price=100.0, i=1):
    return SoldCompItem(marketplace="eBay UK", sold_date="1 Dec", condition="New", price_gbp=price, title=title, url=f"https://www.ebay.co.uk/itm/{i}")


def test_only_sales_of_that_model_count():
    title = "Philips Series 9000 Prestige Ultra Wet and Dry Electric Shaver - XP9407/37"
    assert is_same_item(title, _sale("Philips Shaver S9000 Prestige XP9407 New Sealed"))
    for other in ("Philips Shaver 9000 Prestige XP9201", "Shaver heads for Philips XP9407", "Philips XP9407 charging stand",
                  "Philips XP9407 shaver used", "Blades fits XP9407 XP9200 S9985 S7887"):
        assert not is_same_item(title, _sale(other)), other


def test_too_few_sales_of_the_model_falls_back_to_the_name(test_settings, monkeypatch):
    """Nothing that used to get a price may disappear."""
    asked = []

    async def lookup(query, **kw):
        asked.append(query)
        return ([] if query == "braun 15000c" else [_sale("Braun NEVO 15000C Foil Shaver Care System", 340 + i, i) for i in range(1, 6)]), True

    monkeypatch.setattr("app.services.fast_price.fetch_ebay_uk_sold_comps_checked", lookup)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", N(paid_plan=True, has_spare=lambda: True))
    text = "Title: Braun NEVO 15000C Electric Foil Shaver with Care System\nPrice: £200\nhttps://www.argos.co.uk/product/1"
    lead = N(unified_text=text, urls=["https://www.argos.co.uk/product/1"], image_urls=[], sold_query="", not_priced="", no_profit=False, searches=0, kind="deal", big_cut=False)
    runtime = N(platform_fee_pct=0, default_shipping_gbp=5, min_roi_pct=25, min_net_profit_gbp=15, default_cashback_pct=0,
                model_copy=lambda update=None: runtime)
    monkeypatch.setattr("app.services.fast_price.with_postage", lambda r, *a: r)
    monkeypatch.setattr("app.services.fast_price.FeeConfig", N(from_settings=lambda r: None))
    monkeypatch.setattr("app.services.fast_price.compute_payout_matrix", lambda *a, **k: None)
    monkeypatch.setattr("app.services.fast_price.LeadAnalysis", lambda *a: a)
    done = asyncio.run(FastPrice(test_settings.model_copy(update={"fast_price_enabled": True})).price(lead, runtime))
    assert asked[0] == "braun 15000c" and len(asked) == 2 and "nevo" in asked[1]
    assert done is not None and done[2].qualified


def _deal(title, post, sales, buy=50.0, sold=90.0, **kw):
    base = dict(id="d", title=title, brand="", sku="N/A", qualified=True, buy_price_gbp=buy, avg_sold_price_gbp=sold, net_profit_gbp=30,
                net_roi_pct=60, fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=5, raw_text=post, category="retail_tech", retailer="Argos",
                buy_url="https://www.argos.co.uk/product/1", stock_urgency="Restock", comps=[SoldComp(marketplace="eBay UK", price_gbp=sold, title=t, url="") for t in sales])
    return Deal(**{**base, **kw})


def test_a_proven_model_has_no_warning():
    assert caution(_deal("Philips Shaver XP9407/37", "Philips Shaver XP9407/37 £50", ["Philips XP9407 new"] * 3)) == (False, "")


def test_unproven_models_are_warned_about_but_still_alerted():
    guessed = _deal("Philips Shaver XP9407/37", "Philips Prestige Shaver £50", ["Philips XP9407 new"] * 3)
    other_sales = _deal("Philips Shaver XP9407/37", "Philips Shaver XP9407/37 £50", ["Philips shaver new"] * 3)
    for deal, words in ((guessed, "never says XP9407"), (other_sales, "only 0 of 3 sold listings")):
        strong, note = caution(deal)
        assert strong and words in note
        alert = build_deal_alert(deal, "https://deals.kashjelly.vip/reports/d")
        assert alert.headline.startswith("CHECK MODEL FIRST") and note in alert.lines and not alert.urgent
        assert deal.qualified  # shown and alerted as before


def test_softer_notes():
    assert "No model number" in model_note(_deal("Ring Doorbell Plus", "Ring Doorbell Plus £50", ["Ring Doorbell Plus"] * 3))
    assert model_note(_deal("Elden Ring PS5", "Elden Ring PS5", ["Elden Ring PS5"] * 3)) == ""
    assert model_note(_deal("Pokemon ETB", "Pokemon ETB", ["Pokemon ETB"], category="trading_cards")) == ""
    assert model_note(_deal("Pokemon TCG Elite Trainer Box", "x", ["Pokemon ETB"], category="other")) == ""
    assert "4.0x the price" in model_note(_deal("Pokemon ETB", "Pokemon ETB", ["Pokemon ETB"], category="trading_cards", sold=200))
    assert model_note(_deal("Ring Doorbell", "x", [], qualified=False)) == ""
    no_text = _deal("Philips Shaver XP9407", "", ["Philips XP9407 new"] * 3)  # an old deal without its post: no false alarm
    assert model_note(no_text) == ""


def test_the_card_and_report_show_the_warning(client, app):
    with app.state.session_factory() as db:
        db.add(_deal("Philips Shaver XP9407/37", "Philips Prestige Shaver £50", ["Philips XP9407 new"] * 3))
        db.commit()
    assert "data-model-note" in client.get("/reports/d").text and "never says XP9407" in client.get("/").text
