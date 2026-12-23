"""LEGO is priced by set number only (23 Dec: the £104.99 "Daily Bugle" valued at £425 was another, smaller set)."""

import asyncio

import pytest

from app.models import Deal
from app.schemas import BundleItem, ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services import ebay_uk, lego
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi

# what the shop really posted: no set number anywhere (the ids in the link are not set numbers)
BUGLE_URL = "https://www.debenhams.com/product/lego-super-heroes-marvel-daily-bugle_p-344dee7b-3586-42c4-a905-e56854a4113d"
BUGLE = f"[Embed 1]\nTitle: Lego Super Heroes Marvel Daily Bugle\nURL: {BUGLE_URL}\nPrice: £104.99"


class Runtime:
    platform_fee_pct, default_shipping_gbp, min_roi_pct, min_net_profit_gbp, default_cashback_pct = 13.0, 4.5, 25.0, 15.0, 0.0


def _comp(price, title, n=[127629354526]):
    n[0] += 1
    return SoldCompItem(marketplace="eBay UK", sold_date="1 Dec 2026", condition="New", price_gbp=price, title=title,
                        url=f"https://www.ebay.co.uk/itm/{n[0]}")


BIG = [_comp(425, "New Lego Marvel Spider-Man Daily Bugle 76178 - Brand New and Sealed"), _comp(437.67, "LEGO Daily Bugle 76178 sealed. 3772pcs")]
SMALL = [_comp(70, "LEGO Marvel 76342 Daily Bugle new"), _comp(74, "Lego 76342 Spider-Man vs Mysterio 781 pieces"), _comp(72, "LEGO 76342 sealed")]


def _analysis(title, sku, comps, avg, buy=104.99, used_image=False):
    ext = ExtractedLead(is_product_lead=True, title=title, brand="LEGO", sku=sku, buy_price_gbp=buy, used_image=used_image)
    rt = Runtime()
    roi = calculate_uk_roi(buy_price_gbp=buy, avg_sold_price_gbp=avg, fee_pct=13, shipping_gbp=4.5, min_roi_pct=25, min_net_profit_gbp=15)
    from types import SimpleNamespace
    fees = FeeConfig.from_settings(SimpleNamespace(**{k: getattr(Runtime, k) for k in dir(Runtime) if k[0] != "_"}))
    return LeadAnalysis(ext, MarketResearchResult(avg_sold_price_gbp=avg, comps=list(comps)), roi,
                        compute_payout_matrix(buy, avg, fees), SaturationResult()), rt


@pytest.mark.parametrize("text,number", [
    (BUGLE, ""),
    ("Title: LEGO Marvel 76342 Daily Bugle", "76342"),
    ("Title: LEGO Daily Bugle 3772 Pieces 76178", "76178"),
    ("Title: LEGO Titanic £10294 deal", ""),
    ("Title: LEGO Calendar 2026", ""),
    ("Title: Lego Daily Bugle\nURL: https://www.argos.co.uk/product/lego-marvel-daily-bugle-76342", "76342"),
    ("Title: Lego Daily Bugle\neBay: https://www.ebay.co.uk/sch/i.html?_nkw=lego+76178", ""),
    ("Title: Lego Daily Bugle\nDescription: set number: 76342", "76342"),
    ("Title: Lego Daily Bugle\nPID: 160006", ""),
])
def test_only_a_number_the_shop_gives_counts(text, number):
    assert lego.number_in_post(text) == number


def test_a_sale_counts_only_with_exactly_this_number():
    assert lego.sale_is_of("76342", "LEGO 76342 Daily Bugle") and lego.sale_is_of("76342", "Lego 76342-1 781 pcs")
    for title in ("LEGO Daily Bugle", "LEGO 76178 Daily Bugle", "LEGO 76342 + 76178", "LED light kit for LEGO 76342",
                  "LEGO 76342 instructions", "LEGO 176342", "LEGO 76342 box only"):
        assert not lego.sale_is_of("76342", title), title


def test_the_ebay_search_is_the_set_number_and_other_sets_are_dropped(monkeypatch):
    asked = []

    async def direct(query, **kw):
        asked.append(query)
        return SMALL + BIG, True

    monkeypatch.setattr(ebay_uk, "_fetch_sold_direct", direct)
    comps, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO Marvel Super Heroes Daily Bugle 76342"))
    assert asked == ["lego 76342"] and ok and [c.price_gbp for c in comps] == [70, 74, 72]
    asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked("Sony WH-1000XM5"))
    assert asked[-1] == "Sony WH-1000XM5"


def test_the_bugle_mistake_cannot_happen_again():
    analysis, rt = _analysis("LEGO Marvel Super Heroes 76178 Daily Bugle", "N/A", BIG, 425)
    assert analysis.roi.qualified
    done = lego.enforce(analysis, rt, BUGLE, [BUGLE_URL])
    assert not done.roi.qualified and "set number" in done.roi.disqualification_reason and done.roi.avg_sold_price_gbp == 0


def test_the_shops_number_beats_the_guessed_one():
    analysis, rt = _analysis("LEGO 76178 Daily Bugle", "76178", BIG + SMALL, 425, buy=40)
    done = lego.enforce(analysis, rt, "Title: Lego Daily Bugle 76342")
    assert done.extracted.sku == "76342" and "76342" in done.extracted.title and done.extracted.search_query == "lego 76342"
    assert 70 <= done.roi.avg_sold_price_gbp <= 74


def test_photo_scans_need_a_number_read_off_the_box():
    analysis, rt = _analysis("LEGO Daily Bugle", "N/A", BIG, 425)
    assert not lego.enforce(analysis, rt).roi.qualified
    analysis, rt = _analysis("LEGO Daily Bugle", "76342", SMALL, 72, buy=30)
    assert lego.enforce(analysis, rt).roi.qualified


def test_bundles_and_other_products():
    item = BundleItem(name="LEGO Daily Bugle", brand="LEGO", est_price_gbp=425, comps=list(BIG))
    lego.check_bundle_item(item)
    assert item.est_price_gbp == 0
    assert not lego.is_lego_set("LEGO Harry Potter Collection PS5") and not lego.is_lego_set("Pokemon ETB")
    analysis, rt = _analysis("LEGO Star Wars Skywalker Saga PS5", "N/A", BIG, 425)
    assert lego.enforce(analysis, rt, "x").roi.qualified


def test_a_numberless_lego_post_is_not_priced_or_remembered_and_is_kept_for_triage(app):
    pool = app.state.worker_pool

    async def never(*a, **k):
        raise AssertionError("must not be priced")

    pool.fast_price.price = pool.research_engine.analyze_lead = never
    lead = NormalizedLead(guild_name="G", channel_name="restock-oos-monitor", channel_id="1", unified_text=BUGLE, urls=[BUGLE_URL],
                          item_fingerprint="b", dedup_hash="b", timestamp="")
    assert asyncio.run(pool.process_lead(lead)) is None
    with app.state.session_factory() as db:
        from app.models import BlockedPost
        assert db.query(BlockedPost).one().reason == "lego_no_set_number"


def test_stored_deals_with_a_guessed_number_are_corrected(app):
    base = dict(brand="LEGO", qualified=True, buy_price_gbp=104.99, avg_sold_price_gbp=425, net_profit_gbp=258, net_roi_pct=246,
                fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=6.5)
    with app.state.session_factory() as db:
        db.add(Deal(id="wrong", title="LEGO 76178 Daily Bugle", raw_text=BUGLE, buy_url=BUGLE_URL, **base))
        db.add(Deal(id="right", title="LEGO Wreath 10340", raw_text="Title: LEGO Wreath 10340", **base))
        db.commit()
    assert lego.recheck_stored(app.state.session_factory) == {"checked": 2, "unproven": 1}
    with app.state.session_factory() as db:
        assert not db.get(Deal, "wrong").qualified and db.get(Deal, "right").qualified
