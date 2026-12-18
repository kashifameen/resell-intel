"""A sold comparable is labelled by where its link really goes; the Vinted button opens Vinted."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.models import Deal, SoldComp
from app.services.links import marketplace_from_url, uk_deep_links
from app.services.research import _merge_comps


@pytest.mark.parametrize("url,label,expected", [
    ("https://www.ebay.co.uk/itm/123456", "Vinted UK", "eBay UK"),
    ("https://www.vinted.co.uk/items/987-lego", "eBay UK", "Vinted UK"),
    ("https://www.cardmarket.com/en/Pokemon/Products/x", "eBay UK", "Cardmarket"),
    ("", "Vinted UK", "Vinted UK"),
    (None, "", "eBay UK"),
    ("https://shop.example.com/p/1", "BrickLink", "BrickLink"),
])
def test_marketplace_from_url(url, label, expected):
    assert marketplace_from_url(url, label) == expected


def test_ai_comp_labelled_vinted_with_ebay_link_becomes_ebay():
    comps = _merge_comps([], [{"marketplace": "Vinted UK", "price_gbp": 40, "title": "LEGO 75375",
                               "url": "https://www.ebay.co.uk/itm/111"}])
    assert comps[0].marketplace == "eBay UK" and comps[0].url == "https://www.ebay.co.uk/itm/111"


def test_vinted_button_opens_vinted():
    link = uk_deep_links(SimpleNamespace(title="LEGO 75375 Millennium Falcon", sku="75375", retailer="Argos",
                                         search_query="LEGO 75375", avg_sold_price_gbp=80))["vinted"]
    assert link.startswith("https://www.vinted.co.uk/catalog?") and "ebay" not in link


def test_report_shows_the_real_marketplace(client: TestClient, app):
    with app.state.session_factory() as db:
        deal = Deal(id="mkt-1", guild_name="G", channel_name="online-flips", channel_id="1", raw_text="x",
                    title="LEGO 75375 Millennium Falcon", retailer="Argos", buy_url="https://www.argos.co.uk/p/1",
                    buy_price_gbp=40.0, avg_sold_price_gbp=80.0, fee_pct_used=13.0, fee_amount_gbp=10.4,
                    shipping_gbp=4.5, net_profit_gbp=25.1, net_roi_pct=62.7, qualified=True,
                    ingested_at=datetime.now(timezone.utc))
        deal.comps.append(SoldComp(marketplace="Vinted UK", sold_date="10 Dec", condition="New", price_gbp=80.0,
                                   title="LEGO 75375 sealed", url="https://www.ebay.co.uk/itm/222"))
        db.add(deal)
        db.commit()
    page = client.get("/reports/mkt-1").text
    row = page.split("https://www.ebay.co.uk/itm/222")[0][-3000:]
    assert "eBay UK" in row and "Vinted UK</span>" not in page.split("Sold Price")[0][-6000:]


# ---------------------------------------------------------------- eBay tracker posts are not deals

from app.schemas import IngestPayload  # noqa: E402
from app.services.normalizer import is_ebay_tracker_post, normalize_ingest_payload  # noqa: E402
from app.services.reprice import hide_ebay_tracker_once  # noqa: E402

TRACKER = ("[Embed 1]\nTitle: Pokémon 30th Booster Bundle SOLD!\n"
           "URL: https://www.ebay.co.uk/itm/377732786836\nRRP: £25.00")


def test_tracker_post_detected():
    assert is_ebay_tracker_post(TRACKER, ["https://www.ebay.co.uk/itm/377732786836"])
    assert is_ebay_tracker_post("LEGO 40899 Astro Bot £48.99", ["https://www.ebay.co.uk/itm/1"], "🤖┇lego-ebay-tracker")
    # a retailer post with an "eBay Solds" helper link is a real deal
    assert not is_ebay_tracker_post("LEGO 77078 £149 at John Lewis",
                                    ["https://www.johnlewis.com/p/1", "https://www.ebay.co.uk/sch/i.html?_nkw=77078"],
                                    "restock-oos-monitor")
    assert not is_ebay_tracker_post("Dyson V8 £149", ["https://www.argos.co.uk/p/2"], "50-70-discount")


def test_ingest_drops_tracker_posts():
    lead, reason = normalize_ingest_payload(IngestPayload(channel_name="tcg-investments-ebay-tracker", content=TRACKER))
    assert lead is None and reason == "ebay_tracker"


def test_open_tracker_deals_hidden_once(app, test_settings):
    def deal(i, url, channel, retailer="Argos"):
        return Deal(id=i, guild_name="G", channel_name=channel, channel_id="1", raw_text="x", title="item",
                    retailer=retailer, buy_url=url, buy_price_gbp=25, avg_sold_price_gbp=65, fee_amount_gbp=8,
                    net_profit_gbp=27, net_roi_pct=108, qualified=True)

    with app.state.session_factory() as db:
        db.add_all([deal("t1", "https://ebay.co.uk/itm/147734058309", "🤖┇tcg-investments-ebay-tracker",
                         "eBay tracker post (retail price quoted)"),
                    deal("r1", "https://www.argos.co.uk/p/1", "online-flips")])
        db.commit()
    assert hide_ebay_tracker_once(app.state.session_factory, test_settings)["hidden"] == 1
    with app.state.session_factory() as db:
        assert db.get(Deal, "t1").status == "passed" and db.get(Deal, "r1").status == "new"
