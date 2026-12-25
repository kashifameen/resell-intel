"""Gift-card and cashback discounts: the shop they belong to, the two profits, and what may make a deal High Priority."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models import AppSettings, Deal, RetailerDiscount, SoldComp
from app.services import stacking
from app.services.alert_tier import HIGH, alert_tier
from app.services.notifier import build_deal_alert
from app.services.stacking import Rate, shop_key
from tests.conftest import register_user


def deal(**kw) -> Deal:
    base = dict(id="st-1", title="LEGO Marvel Daily Bugle 76178", category="lego_toys", source_platform="retail", retailer="Argos", brand="LEGO",
                buy_url="https://www.argos.co.uk/product/123", buy_price_gbp=100.0, avg_sold_price_gbp=140.0, fee_amount_gbp=0.0, shipping_gbp=4.5,
                net_profit_gbp=35.5, net_roi_pct=35.5, qualified=True, price_basis="verified", sold_30d_count=14, stock_urgency="In stock",
                best_exit_platform="eBay UK Private Seller", best_exit_net_gbp=35.5, best_exit_roi_pct=35.5)
    d = Deal(**{**base, **kw})
    today = datetime.now(timezone.utc).date().isoformat()
    d.comps = [SoldComp(marketplace="eBay UK", sold_date=today, condition="Brand New", price_gbp=p, title=d.title, url=f"https://www.ebay.co.uk/itm/{n}")
               for n, p in enumerate((138, 139, 140, 140, 141, 142), 100)]
    return d


def put(app, user_id=1, **kw):
    base = dict(shop="Argos", gift_pct=4.0, gift_via="JamDoughnut", cashback_pct=0.0, cashback_via="", checked_at=datetime.now(timezone.utc))
    row = {**base, **kw}
    with app.state.session_factory() as db:
        db.add(RetailerDiscount(user_id=user_id, shop_key=shop_key(row["shop"]), **row))
        db.commit()
    app.state.discounts.forget()


def setting(app, **kw):
    with app.state.session_factory() as db:
        row = db.query(AppSettings).filter_by(user_id=1).one()
        for k, v in kw.items():
            setattr(row, k, v)
        db.commit()
    app.state.discounts.forget()


@pytest.mark.parametrize("names", [
    ("Argos", "argos.co.uk", "https://www.argos.co.uk/product/1", "Argos UK", "ARGOS"),
    ("John Lewis", "John Lewis & Partners", "https://www.johnlewis.com/lego/p1"),
    ("Smyths Toys", "Smyths", "https://www.smythstoys.com/uk/en-gb/x", "smyths toys superstores".replace(" superstores", "")),
    ("Currys", "https://www.currys.co.uk/products/x", "Currys PC World"),
    ("Amazon UK", "Amazon", "https://www.amazon.co.uk/dp/B0"),
    ("Marks & Spencer", "https://www.marksandspencer.com/x"),
    # an address that runs the words together, or has another name on it
    ("The Perfume Shop", "theperfumeshop.com", "https://www.theperfumeshop.com/creed/p/1", "perfume shop"),
    ("The Fragrance Shop", "https://www.thefragranceshop.co.uk/x"),
    ("Games Workshop", "Warhammer", "warhammer.com", "https://www.warhammer.com/en-GB/shop/x", "https://www.games-workshop.com/x", "Games Workshop Ltd", "Black Library"),
    ("Pop Mart", "POP MART UK", "https://www.popmart.com/gb/products/1", "PopMart"),
    ("Shark", "Shark UK", "https://www.sharkclean.co.uk/p/1", "sharkclean.co.uk"), ("Ninja", "Ninja Kitchen", "https://ninjakitchen.co.uk/x"), ("SharkNinja", "https://www.sharkninja.co.uk/x"),
    ("My Nintendo Store", "Nintendo", "https://store.nintendo.co.uk/en/x"),
    ("The Entertainer", "https://www.thetoyshop.com/x"), ("Zatu", "Zatu Games", "zatu.com", "https://www.board-game.co.uk/x"), ("Disney Store", "https://www.disneystore.co.uk/x"),
    ("The Game Collection", "https://www.thegamecollection.net/x"), ("The Range", "https://www.therange.co.uk/x"), ("Goldsboro", "Goldsboro Books", "goldsborobooks.com"),
])
def test_one_shop_has_one_key(names):
    assert len({shop_key(n) for n in names}) == 1, [shop_key(n) for n in names]


def test_other_shops_do_not_share_a_key():
    keys = [shop_key(n) for n in ("Game", "The Game Collection", "Argos", "Total Cards", "Magic Madhouse", "Very", "Boots", "The Entertainer", "ShopTo", "eBay",
                                  "The Perfume Shop", "The Fragrance Shop", "Pop Mart", "Warhammer", "Element Games", "Wayland Games", "https://warhammer.com.cheap-boxes.shop/x",
                                  "perfume-click.co.uk")]
    assert len(set(keys)) == len(keys) and all(keys) and shop_key("") == "" and shop_key("  ") == ""


def test_both_together_are_taken_one_after_the_other():
    assert Rate("x", gift_pct=4, gift_via="JamDoughnut").pct == 4 and Rate("x", 4, "JamDoughnut", 5, "TopCashback").pct == 8.8
    assert Rate("x", 4, "JamDoughnut", 5, "").label == "JamDoughnut 4% + cashback 5%"


def test_raw_and_stacked_profit(app, client):
    assert app.state.discounts.stack(deal(), 1) is None  # nothing in the table: nothing to show
    put(app)
    s = app.state.discounts.stack(deal(), 1)
    assert (s.raw_net, s.net, s.saving, s.pct, s.label) == (35.5, 39.5, 4.0, 4.0, "JamDoughnut 4%")
    assert s.raw_roi == 35.5 and s.roi == pytest.approx(39.5 / 96 * 100, abs=0.05)
    assert app.state.discounts.stack(deal(retailer="Currys", buy_url="https://www.currys.co.uk/x"), 1) is None


def test_the_shop_in_the_link_wins_over_its_name(app, client):
    put(app)
    assert app.state.discounts.rate_for(deal(retailer="Currys"), 1).shop == "Argos"
    assert app.state.discounts.rate_for(deal(buy_url=""), 1).shop == "Argos"
    assert app.state.discounts.rate_for(deal(buy_url="https://t.co/x", retailer="Argos"), 1).shop == "Argos"


def test_cashback_already_in_the_profit_is_not_counted_twice(app, client):
    setting(app, default_cashback_pct=2.0)
    stored = deal(cashback_gbp=2.0, net_profit_gbp=37.5, best_exit_net_gbp=37.5)  # priced with the "every other shop" 2%
    s = app.state.discounts.stack(stored, 1)
    assert (s.raw_net, s.net, s.saving) == (35.5, 37.5, 2.0)
    put(app)  # the shop's own rate takes its place, it is not added to it
    s = app.state.discounts.stack(stored, 1)
    assert (s.raw_net, s.net) == (35.5, 39.5)
    setting(app, default_cashback_pct=0.0)
    s = app.state.discounts.stack(stored, 1)
    assert s.raw_net == 35.5


def tier_deal(net: float, **kw) -> Deal:
    return deal(net_profit_gbp=net, net_roi_pct=net, best_exit_net_gbp=net, best_exit_roi_pct=net, **kw)


def test_only_raw_profit_makes_a_deal_high_priority_unless_switched_on(app, client):
    """The bar is £30 and 40%."""
    app.state.discounts.forget()
    assert alert_tier(tier_deal(45)).name == HIGH and alert_tier(tier_deal(36)).name != HIGH
    put(app, gift_pct=10.0)
    assert alert_tier(tier_deal(36)).name != HIGH  # £46 on £90 stacked, £36 on £100 raw
    assert alert_tier(tier_deal(48, cashback_gbp=12.0)).name != HIGH  # nor does cashback already inside a stored profit
    setting(app, high_priority_on_stacked=True)
    assert alert_tier(tier_deal(36)).name == HIGH and alert_tier(tier_deal(48, cashback_gbp=12.0)).name == HIGH
    setting(app, high_priority_on_stacked=False)
    assert alert_tier(tier_deal(36)).name != HIGH


def test_a_private_deal_is_ranked_by_its_owners_settings(app, client):
    register_user(app, "bob@example.com")
    put(app, gift_pct=10.0)
    setting(app, high_priority_on_stacked=True)
    assert alert_tier(tier_deal(36, owner_user_id=2)).name != HIGH and alert_tier(tier_deal(36, owner_user_id=1)).name == HIGH


def test_a_broken_table_never_stops_an_alert(app, client, monkeypatch):
    monkeypatch.setattr("app.services.alert_tier._counted_discount", lambda d: 1 / 0)
    assert alert_tier(tier_deal(45)).name == HIGH


def test_the_alert_says_both_profits(app, client):
    plain = build_deal_alert(deal(), "https://x/r")
    assert "Est. profit £35.50" in "\n".join(plain.lines) and "Stacked" not in "\n".join(plain.lines)
    put(app)
    alert = build_deal_alert(deal(), "https://x/r", user_id=1)
    text = "\n".join(alert.lines)
    assert "Raw profit £35.50 (36% ROI) · Stacked profit £39.50 (41% ROI) with JamDoughnut 4%" in text  # side by side
    assert "+£36" in alert.headline or "+£35" in alert.headline  # the headline stays on the raw figure


def test_a_watchlist_alert_says_what_it_costs_with_the_shops_rate(app, client):
    from app.services.watchlist import WatchHit, hit_alert

    hit = lambda **kw: WatchHit(**{**dict(item_id=1, user_id=1, term="76178", target_price_gbp=None, title="LEGO Daily Bugle 76178", price_gbp=100.0, was_price_gbp=None,  # noqa: E731
                                          url="https://www.argos.co.uk/product/123", shop="Argos", channel_name="deals"), **kw})
    assert "With " not in hit_alert(hit())[1]
    put(app)
    assert "With JamDoughnut 4%: about £96.00" in hit_alert(hit())[1].splitlines()  # no profit is known, so none is said
    body = hit_alert(hit(source="auto", profit_gbp=30.0))[1]
    assert "About £30.00 profit" in body and "With JamDoughnut 4%: about £96.00, stacked profit £34.00" in body
    assert "With " not in hit_alert(hit(user_id=2))[1] and "With " not in hit_alert(hit(price_gbp=None))[1]
    assert "With " not in hit_alert(hit(url="https://www.currys.co.uk/x", shop="Currys"))[1]


def test_card_and_report_show_both(app, client):
    with app.state.session_factory() as db:
        db.add(deal())
        db.commit()
    page = client.get("/?view=all").text
    assert "£35.50" in page and "Raw profit" not in page and "data-stacked-net" not in page
    put(app)
    page = client.get("/?view=all").text
    raw, stacked = page.index("data-raw-net"), page.index("data-stacked-net")
    assert raw < stacked and "</dl>" not in page[raw:stacked]  # side by side, in one row of figures
    assert "Raw profit" in page and "Stacked</dt>" in page and "£39.50" in page and "Stacked (41.1% ROI) with JamDoughnut 4%" in page
    report = client.get("/reports/st-1").text
    assert "Raw Net Profit" in report and "Stacked Net Profit" in report and "£39.50" in report and "£35.50" in report
    assert "£4.00 cashback expected" in report
    assert "4.00 expected" in client.get("/log/st-1").text  # and so does the purchase form


def test_a_guest_and_another_user_see_no_ones_rates(app, client, anon_client):
    with app.state.session_factory() as db:
        db.add(deal())
        db.commit()
    put(app)
    assert "JamDoughnut" not in anon_client.get("/reports/st-1").text and "JamDoughnut" not in anon_client.get("/?view=all").text
    other = register_user(app, "bob@example.com")
    assert "JamDoughnut" not in other.get("/reports/st-1").text


def test_the_settings_table(app, client):
    page = client.get("/settings").text
    assert 'id="discounts"' in page and "Let stacked profit make a deal High Priority" in page
    save = lambda **kw: client.post("/settings/discounts", data=kw, follow_redirects=False)  # noqa: E731
    assert save(shop="Argos", gift_pct="4", gift_via="JamDoughnut").status_code == 303
    assert save(shop="argos.co.uk", gift_pct="5", gift_via="JamDoughnut").status_code == 303  # the same shop: changed, not added
    with app.state.session_factory() as db:
        row = db.query(RetailerDiscount).one()
        assert (row.gift_pct, row.shop_key, row.user_id) == (5.0, "argos", 1)
        row_id = row.id
    assert 'data-discount="argos"' in client.get("/settings").text
    for bad in ({"shop": "Argos"}, {"shop": " ", "gift_pct": "4"}, {"shop": "Argos", "gift_pct": "-1"}, {"shop": "Argos", "gift_pct": "nan"},
                {"shop": "Argos", "gift_pct": "99"}, {"shop": "Argos", "gift_pct": "x"}):
        assert save(**bad).status_code == 400, bad
    other = register_user(app, "bob@example.com")
    assert other.post(f"/settings/discounts/{row_id}/delete").status_code == 404
    assert client.post(f"/settings/discounts/{row_id}/delete", follow_redirects=False).status_code == 303
    assert app.state.discounts.stack(deal(), 1) is None


def test_a_rate_is_found_whichever_way_the_shop_is_written(app, client):
    put(app, shop="The Perfume Shop", gift_pct=6.0)
    put(app, shop="Games Workshop", gift_pct=5.0)
    rate = lambda url, shop: getattr(app.state.discounts.rate_for(deal(buy_url=url, retailer=shop), 1), "gift_pct", None)  # noqa: E731
    assert rate("https://www.theperfumeshop.com/creed/p/1", "theperfumeshop.com") == 6.0 and rate("https://awin1.com/x", "The Perfume Shop") == 6.0
    assert rate("https://www.warhammer.com/en-GB/shop/combat-patrol", "Warhammer") == 5.0
    assert rate("https://www.waylandgames.co.uk/combat-patrol", "Wayland Games") is None and rate("https://www.thefragranceshop.co.uk/x", "The Fragrance Shop") is None


def test_two_lines_of_one_shop_become_one(app, client):
    """Saved before 24 Dec, when the address and the name had two keys."""
    with app.state.session_factory() as db:
        for key, shop in (("perfume", "The Perfume Shop"), ("theperfumeshop", "theperfumeshop.com")):
            db.add(RetailerDiscount(user_id=1, shop_key=key, shop=shop, gift_pct=3.0))
        db.commit()
    assert client.post("/settings/discounts", data={"shop": "theperfumeshop.com", "gift_pct": "7"}, follow_redirects=False).status_code == 303
    with app.state.session_factory() as db:
        row = db.query(RetailerDiscount).one()
        assert (row.shop_key, row.gift_pct) == ("perfume", 7.0)


def _table(app):
    with app.state.session_factory() as db:
        return [(r.shop, r.gift_pct, r.gift_via, r.cashback_pct, r.cashback_via) for r in db.query(RetailerDiscount).order_by(RetailerDiscount.id)]


def _old_lines(app, *lines):
    """Saved before 24 Dec, each under a key of its own."""
    with app.state.session_factory() as db:
        for n, (key, shop, gift, gift_via, back, back_via) in enumerate(lines):
            db.add(RetailerDiscount(user_id=1, shop_key=key, shop=shop, gift_pct=gift, gift_via=gift_via, cashback_pct=back, cashback_via=back_via,
                                    checked_at=datetime.now(timezone.utc) - timedelta(days=9 - n)))
        db.commit()
    app.state.discounts.forget()


def test_shark_and_ninja_have_a_rate_each(app, client):
    _old_lines(app, ("shark", "Shark", 0, "", 6.0, "TopCashback"), ("ninja", "Ninja", 5.0, "EverUp", 0, ""))
    label = lambda url, shop: getattr(app.state.discounts.rate_for(deal(buy_url=url, retailer=shop), 1), "label", None)  # noqa: E731
    assert label("https://sharkclean.co.uk/p/1", "Shark") == "TopCashback 6%" and label("https://ninjakitchen.co.uk/p/1", "Ninja") == "EverUp 5%"
    assert client.post("/settings/discounts", data={"shop": "Ninja", "gift_pct": "4", "gift_via": "EverUp"}, follow_redirects=False).status_code == 303
    assert _table(app) == [("Shark", 0, "", 6.0, "TopCashback"), ("Ninja", 4.0, "EverUp", 0, "")] and "is the same shop as" not in client.get("/settings").text


def test_no_rate_goes_without_a_word(app, client):
    _old_lines(app, ("perfume", "The Perfume Shop", 8.0, "JamDoughnut", 0, ""), ("theperfumeshop", "theperfumeshop.com", 0, "", 4.0, "TopCashback"),
               ("gamesworkshop", "Games Workshop", 0, "", 3.0, "Quidco"), ("blacklibrary", "Black Library", 0, "", 2.0, "TopCashback"))
    rate = lambda url: app.state.discounts.rate_for(deal(buy_url=url, retailer=""), 1).label  # noqa: E731
    assert rate("https://www.theperfumeshop.com/p/1") == "JamDoughnut 8%" and rate("https://www.warhammer.com/en-GB/shop/x") == "TopCashback 2%"  # own name, then the newest
    client.post("/settings/discounts", data={"shop": "The Perfume Shop", "gift_pct": "8", "gift_via": "JamDoughnut"}, follow_redirects=False)
    assert _table(app)[0] == ("The Perfume Shop", 8.0, "JamDoughnut", 4.0, "TopCashback") and len(_table(app)) == 3
    assert "theperfumeshop.com (TopCashback 4%) is the same shop as The Perfume Shop, so both are on one line now." in client.get("/settings").text
    client.post("/settings/discounts", data={"shop": "The Perfume Shop", "gift_pct": "8", "gift_via": "JamDoughnut"}, follow_redirects=False)
    assert _table(app)[0] == ("The Perfume Shop", 8.0, "JamDoughnut", 0, "") and "is the same shop as" not in client.get("/settings").text  # one line: cleared means cleared
    client.post("/settings/discounts", data={"shop": "Games Workshop", "cashback_pct": "3", "cashback_via": "Quidco"}, follow_redirects=False)
    assert "Black Library (TopCashback 2%) is the same shop as Games Workshop, so its line made way for this one." in client.get("/settings").text and len(_table(app)) == 2


def test_suggested_rates_count_for_nothing_until_they_are_saved(app, client):
    import re

    page = client.get("/settings").text
    offered = re.findall(r'<form[^>]*data-example="(\w+)".*?</form>', page, re.DOTALL)
    assert offered == ["argos", "johnlewis", "currys"] and page.count("Example, check today&#39;s rate before you save") + page.count("Example, check today's rate before you save") == 3
    with app.state.session_factory() as db:
        assert db.query(RetailerDiscount).count() == 0
    assert app.state.discounts.stack(deal(), 1) is None and "Stacked" not in "\n".join(build_deal_alert(deal(), "https://x/r", user_id=1).lines)
    # one tap on Save sends what the row shows
    form = re.search(r'<form[^>]*data-example="argos".*?</form>', page, re.DOTALL)[0]
    sent = {name: value for name, value in re.findall(r'name="(\w+)"[^>]*?value="([^"]*)"', form)}
    assert sent == {"shop": "Argos", "gift_pct": "4", "gift_via": "JamDoughnut", "cashback_pct": "", "cashback_via": ""}
    assert client.post("/settings/discounts", data=sent, follow_redirects=False).status_code == 303
    page = client.get("/settings").text
    assert 'data-example="argos"' not in page and 'data-discount="argos"' in page and 'data-example="currys"' in page
    assert app.state.discounts.stack(deal(), 1).label == "JamDoughnut 4%"
    assert {(r.shop, r.pct) for r in stacking.EXAMPLES} == {("Argos", 4.0), ("John Lewis", 5.0), ("Currys", 3.0)}


def test_the_options_and_the_old_settings_form(app, client):
    assert client.post("/settings/discounts/options", data={"other_pct": "1.5", "high_priority_on_stacked": "1"}, follow_redirects=False).status_code == 303
    assert app.state.discounts.stack(deal(), 1).net == 37.0
    with app.state.session_factory() as db:
        row = db.query(AppSettings).filter_by(user_id=1).one()
        assert row.high_priority_on_stacked and row.default_cashback_pct == 1.5
    form = {"min_roi_pct": "25", "min_net_profit_gbp": "15", "platform_fee_pct": "13", "default_shipping_gbp": "4.5"}
    assert client.post("/settings", data=form).status_code == 200  # no longer has the field: it must not wipe the rate
    with app.state.session_factory() as db:
        assert db.query(AppSettings).filter_by(user_id=1).one().default_cashback_pct == 1.5
    assert client.post("/settings/discounts/options", data={"other_pct": "80"}).status_code == 400
    assert client.post("/settings/discounts/options", data={"other_pct": "0"}, follow_redirects=False).status_code == 303
    with app.state.session_factory() as db:
        assert not db.query(AppSettings).filter_by(user_id=1).one().high_priority_on_stacked


def test_signed_out_people_cannot_change_it(anon_client):
    for path in ("/settings/discounts", "/settings/discounts/options", "/settings/discounts/1/delete"):
        reply = anon_client.post(path, data={"shop": "Argos", "gift_pct": "4"}, follow_redirects=False)
        assert reply.status_code == 303 and "/login" in reply.headers["location"]


def test_an_old_rate_is_marked(app, client):
    now = datetime.now(timezone.utc)
    assert stacking.is_old(None) and stacking.is_old(now - timedelta(days=31)) and not stacking.is_old(now - timedelta(days=5))
    put(app, checked_at=now - timedelta(days=60))
    assert "Check it: last looked" in client.get("/settings").text
