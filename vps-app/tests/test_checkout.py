"""24 Dec 2026, phase 2 of the v2 upgrades: one tap to a Shopify checkout, and the voucher code one tap away."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.models import Deal
from app.services import link_checker, notifier
from app.services.checkout import cart_link, cart_link_in, clear_variant, voucher_codes
from app.services.deal_feeds import parse_feed, to_payload
from app.services.normalizer import normalize_ingest_payload
from app.services.shop_watch import ShopifyProducts, parse_shopify_products
from app.services.watchlist import WatchHit, Watchlist, hit_alert

SHOP = "https://thecardvault.co.uk/products/prismatic-evolutions-booster-bundle"
ID = 51449454788706


def variant(n=ID, price="24.95", available=True, title="Default Title", **more):
    return {"id": n, "title": title, "price": price, "available": available, **more}


def money(value):
    return float(value)


# ---- which basket link ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("variants, picked", [
    ([variant()], str(ID)),
    ([variant(available=False)], str(ID)),  # the only version there is
    ([variant(title="English"), variant(40000000000002, available=False, title="German")], str(ID)),  # the only one left, and the title says it
    ([variant(title="German"), variant(40000000000002, available=False, title="English")], ""),  # the one left is not the one meant
    ([variant(title="Box"), variant(40000000000002, available=False, title="Bundle")], ""),  # the title does not say which
    ([variant(title="Pokemon"), variant(40000000000002, available=False, title="Pokemon English")], ""),  # and it fits the other one better
    ([variant(), variant(40000000000002, available=False)], ""),
    ([variant(), variant(40000000000002)], ""),  # the buyer has to choose
    ([variant(price="4.99"), variant(40000000000002, "119.99", False)], ""),  # what is left is the pack, the title says the box
    ([variant(available=False), variant(40000000000002, available=False)], ""),
    ([variant("abc")], ""), ([variant(None)], ""), ([], ""), (["x"], ""),
])
def test_only_a_version_that_is_beyond_doubt_goes_in_the_basket(variants, picked):
    assert clear_variant(variants, money, "Pokemon Booster Bundle (English)") == picked


@pytest.mark.parametrize("text, url, link", [
    ("", f"{SHOP}?variant={ID}", f"https://thecardvault.co.uk/cart/{ID}:1"),
    ("", f"https://www.shop.co.uk/en-gb/collections/new/products/a?utm_source=x&variant={ID}", f"https://www.shop.co.uk/cart/{ID}:1"),
    (f"[ATC1](https://thecardvault.co.uk/cart/{ID}:1) [ATC2](https://www.thecardvault.co.uk/cart/{ID}:2)", SHOP, f"https://thecardvault.co.uk/cart/{ID}:1"),
    (f"[ATC](https://thecardvault.co.uk/cart/add?quantity=1&id={ID})", SHOP, f"https://thecardvault.co.uk/cart/{ID}:1"),
    (f"https://thecardvault.co.uk/cart/{ID}:1 https://thecardvault.co.uk/cart/40000000000002:1", SHOP, ""),  # two versions
    (f"https://other-shop.co.uk/cart/{ID}:1", SHOP, ""),  # another shop's basket
    (f"https://thecardvault.co.uk/cart/{ID}:1", "https://thecardvault.co.uk/pages/sale", ""),  # not a product page
    (f"https://thecardvault.co.uk/cart/{ID}:1,40000000000002:1", SHOP, ""),  # a basket of several things
    ("", SHOP, ""), ("", "https://www.argos.co.uk/product/1234567", ""), ("", f"https://www.argos.co.uk/product/1?variant={ID}", ""),
    ("", f"{SHOP}?variant=1:1/../../x", ""), ("", f"{SHOP}?variant={ID}&variant=2", ""), ("", f"https://10.0.0.1/products/x?variant={ID}", ""), ("", "", ""),
])
def test_where_a_basket_link_comes_from(text, url, link):
    assert cart_link_in(text, url) == link


def test_the_shops_own_product_data_names_the_version(monkeypatch):
    shop = {"available": True, "price": 2495, "variants": [variant(price=2495)]}
    assert _learnt(link_checker.classify_product_json(shop, 24.95)) == f"https://thecardvault.co.uk/cart/{ID}:1"
    two = {**shop, "variants": [variant(price=2495), variant(40000000000002, 2495)]}
    assert _learnt(link_checker.classify_product_json(two, 24.95)) == ""
    assert link_checker.classify_product_json({**shop, "price": 10 ** 400, "variants": [variant(price=10 ** 400)]}, 24.95).status == "live"
    assert link_checker.classify_product_json({"available": True, "price": 2495}, 24.95).status == "live"  # no list of versions at all


def deal(**over):
    base = dict(id="d1", title="Pokemon Prismatic Evolutions Booster Bundle", retailer="The Card Vault", buy_url=SHOP, raw_text="", buy_price_gbp=24.95, avg_sold_price_gbp=55.0,
                net_profit_gbp=20.0, net_roi_pct=80.0, fee_amount_gbp=7.15, shipping_gbp=3.0, fee_pct_used=13.0, qualified=True, category="tcg", channel_name="tcg", link_status="live", cashback_gbp=0.0)
    return Deal(**{**base, **over})


def test_a_deal_keeps_the_basket_link_of_the_shop_it_is_at():
    found = deal(cart_url=f"https://thecardvault.co.uk/cart/{ID}:1", also_at_json=json.dumps([{"retailer": "Other", "url": "https://other.co.uk/products/a", "price_gbp": 26}]))
    assert cart_link(found) == f"https://thecardvault.co.uk/cart/{ID}:1"
    found.link_status = "sold"
    assert cart_link(found) == ""  # sold out: no basket either
    found.link_status, found.buy_url = "live", "https://other.co.uk/products/a"
    assert cart_link(found) == ""
    found.buy_url = f"https://www.awin1.com/cread.php?ued=https%3A%2F%2Fthecardvault.co.uk%2Fproducts%2Fa"
    assert cart_link(found) == f"https://thecardvault.co.uk/cart/{ID}:1"  # an affiliate link to the same shop


def _learnt(result, **over):
    """The basket link of a deal after the shop's data was read."""
    found = deal(ingested_at=datetime.now(timezone.utc), **over)
    link_checker.apply_check(found, link_checker.for_deal(found, result), datetime.now(timezone.utc))
    return cart_link(found)


def _shop_says(*versions):
    return link_checker.LinkCheck("live", "in stock at £24.95", versions=versions)


def test_a_live_check_learns_the_link_and_a_later_one_takes_it_back():
    found, now = deal(ingested_at=datetime.now(timezone.utc)), datetime.now(timezone.utc)
    link_checker.apply_check(found, _shop_says(variant()), now)
    assert cart_link(found) == f"https://thecardvault.co.uk/cart/{ID}:1"
    link_checker.apply_check(found, link_checker.LinkCheck("live", "page reachable"), now)
    assert cart_link(found)  # the page alone says nothing about it
    link_checker.apply_check(found, _shop_says(variant(), variant(40000000000002)), now)
    assert cart_link(found) == ""  # the shop has several versions now


OTHER = 40000000000002


def test_the_checkout_never_holds_another_version_than_the_post_means():
    """Found in review: the German box was put in the basket of a deal about the English one, as it was the only one left."""
    english, german = variant(title="English", available=False), variant(OTHER, title="German")
    assert _learnt(_shop_says(english, german), title="Pokemon Prismatic Evolutions ETB (English)") == ""
    for post in ({"raw_text": f"[ATC](https://thecardvault.co.uk/cart/{ID}:1)"}, {"buy_url": f"{SHOP}?variant={ID}"}):
        found = deal(ingested_at=datetime.now(timezone.utc), **post)
        result = link_checker.for_deal(found, _shop_says(english, german))
        assert (result.status, result.certain) == ("sold", True)  # this deal is over, whatever else the page sells
        assert link_checker.for_deal(found, _shop_says(variant(), german)).status == "live"
        assert _learnt(_shop_says(variant(), german), **post) == f"https://thecardvault.co.uk/cart/{ID}:1"
        assert _learnt(_shop_says(german), **post) == ""  # the shop does not know that number any more
    two_ways = f"https://thecardvault.co.uk/cart/{ID}:1 https://thecardvault.co.uk/cart/{OTHER}:1"
    assert _learnt(_shop_says(variant(), variant(OTHER)), raw_text=two_ways) == ""


def test_no_alert_for_a_version_that_is_sold_out(app, test_settings, monkeypatch):
    from app.services import alert_speed

    test_settings.alert_stock_check_enabled = True
    found = deal(buy_url=f"{SHOP}?variant={ID}", ingested_at=datetime.now(timezone.utc))

    async def answer(*a, **k):
        return _shop_says(variant(available=False), variant(OTHER))

    monkeypatch.setattr(alert_speed, "classify_buy_link", answer)
    assert asyncio.run(alert_speed.still_buyable(found, test_settings, app.state.session_factory)) is False


# ---- our own shop watchers -------------------------------------------------------------------------------------------------------
def product(variants, title="Pokemon Prismatic Evolutions Booster Bundle"):
    return {"products": [{"id": 1, "handle": "prismatic-evolutions-booster-bundle", "title": title, "variants": variants, "published_at": "2026-12-24T09:00:00Z"}]}


def test_a_watched_shop_sends_the_basket_link_along():
    shop = ShopifyProducts("The Card Vault", "https://thecardvault.co.uk", "shop_watch_cardvault")
    row = parse_shopify_products(product([variant()]), shop.base_url)[0]
    lead, why = normalize_ingest_payload(shop.payload("new", row, "New on the shop"))
    assert why is None and lead.urls[0] == SHOP and lead.canonical_url == SHOP  # still known by its product page
    assert cart_link_in(lead.unified_text, SHOP) == f"https://thecardvault.co.uk/cart/{ID}:1"
    # one page sells the box and the case of it: the app reads the title as the box, and that is what goes in the basket
    boxes = [variant(title="Booster Box", price="110.00"), variant(40000000000002, "640.00", title="Case (6 Boxes)")]
    row = parse_shopify_products(product(boxes, "2026 Topps Chrome Marvel Studios Hobby Box"), shop.base_url)[0]
    assert row["cart"] == f"https://thecardvault.co.uk/cart/{ID}:1" and row["price"] == 110.0
    row = parse_shopify_products(product([variant(title="Pikachu"), variant(40000000000002, title="Eevee")]), shop.base_url)[0]
    assert row["cart"] == "" and "Cart" not in normalize_ingest_payload(shop.payload("new", row))[0].unified_text


# ---- voucher codes -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, codes", [
    ("LEGO Star Wars 75375 £59.99 used code SAVE10 at checkout", ["SAVE10"]),
    ("Voucher code: `EXTRA20`", ["EXTRA20"]), ("Use code **EXTRA20** at checkout", ["EXTRA20"]), ("Discount Code:\nLEGO20", ["LEGO20"]),
    ("Price: £20\nCode: BFCM15\nStock: 4", ["BFCM15"]), ("enter TENOFF at checkout", ["TENOFF"]), ("promo code save15 works", ["save15"]),
    ("Sony WH-1000XM5 with code SONY25 £199", ["SONY25"]), ("use code DEC-20.", ["DEC-20"]), ("Coupon: XMAS25", ["XMAS25"]), ("Voucher code: 12345678", ["12345678"]),
    ("Voucher code: AAA10 or voucher code: BBB20", ["AAA10", "BBB20"]), ("code: save10\nuse code SAVE10", ["save10"]),
    # none of these is a voucher
    ("Meta Quest 3S 128GB with Batman Code", []), ("£149 w/code\nURL: https://a.co.uk", []), ("Status: No Code Needed", []), ("Product code: 123456", []),
    ("Product Code: FZ1234", []), ("Set code: ME03", []), ("Model code: SM-X520", []), ("Code: 75313", []), ("Code: B0CXYZ1234", []), ("with code 128GB", []),
    ("Discount Code:\nURL: https://x.co.uk", []), ("with code Student & Graduate Beans", []), ("£70.93 With Code Via App", []), ("invite code ABCD12", []),
    ("referral code ABCD12", []), ("Download code: AAAA-BBBB", []), ("with code https://x.com/SAVE10", []), ("apply voucher at checkout", []), ("", []),
    ("Voucher code: SAVE10.example.com", []), ("use code <b>x</b>", []),
])
def test_a_code_is_only_what_the_post_calls_a_code(text, codes):
    assert voucher_codes(text) == codes


@pytest.mark.parametrize("text, codes", [
    # found in review: real codes that were missed
    ("use code 10OFF at checkout", "10OFF"), ("Voucher code: 20OFF", "20OFF"), ("£59.99 (code SAVE10)", "SAVE10"), ("£34.99 code: SAVE10", "SAVE10"), ("£34.99 | Code: SAVE10", "SAVE10"),
    ("CODE SAVE10", "SAVE10"), ("Code SAVE10 for 10% off", "SAVE10"), ("The code is SAVE10", "SAVE10"), ("Description: Code: SAVE10", "SAVE10"), ("Use this code: SAVE10", "SAVE10"),
    ("use my code KASH10", "KASH10"), ("Apply voucher SAVE10 at checkout", "SAVE10"), ("use discount code at checkout: SAVE10", "SAVE10"), ("Use code SAVE10: now £34.99", "SAVE10"),
    ("Discount code SAVE10: 10% off", "SAVE10"), ("Use code SAVE10/SAVE20", "SAVE10 SAVE20"), ("code ABC10 or XYZ20", "ABC10 XYZ20"), ("Use code ➡️ SAVE10", "SAVE10"),
    ("Discount code: ✨SAVE10✨", "SAVE10"), ("Voucher Code\nSAVE10", "SAVE10"), ("with code\n```\nSAVE10\n```", "SAVE10"), ('use code "welcome" at checkout', "welcome"),
    ("Use codes SAVE10 and EXTRA5", "SAVE10 EXTRA5"), ("Use code SAVE10 + EXTRA5", "SAVE10 EXTRA5"), ("Codes: SAVE10, SAVE20", "SAVE10 SAVE20"), ("**Code**\nSAVE10", "SAVE10"),
    ("USE CODE TENOFF AT CHECKOUT", "TENOFF"), ("Use code EXTRA for £5 off", ""), ("USE CODE 'EXTRA' AT CHECKOUT", "EXTRA"), ("Code required: SAVE10", "SAVE10"), ("use SAVE10 at the checkout", "SAVE10"),
    # and words, amounts, games and product numbers that were shown as codes
    ("VOUCHER CODE AVAILABLE", ""), ("DISCOUNT CODE INCLUDED", ""), ("USE CODE SENT TO YOUR EMAIL", ""), ("USE CODE WHILE IT LASTS! TOY20", ""), ("DISCOUNT CODE WILL STACK", ""), ("DISCOUNT CODE GOES HERE", ""),
    ("PROMO: SAVE £10", ""), ("COUPON: CLIP £5 VOUCHER", ""), ("VOUCHER: TICK BOX", ""), ("Voucher: TESCO £5", ""), ("Use KLARNA at checkout", ""), ("Use NECTAR at checkout", ""), ("Promo: 3for2", ""),
    ("use 3for2 at checkout", ""), ("add 2pk at checkout", ""), ("with code 10pm tonight", ""), ("use code 24hrs only", ""), ("Black Friday voucher codes 2026", ""), ("Sale code: 75313", ""),
    ("Code: HT8914", ""), ("Code: WH1000XM5", ""), ("PS5 Slim with code FC26", ""), ("Use code SAVE£10", ""), ("Use code SAVE10 expired", ""), ("Code: SV08", ""), ("without code TOY20X", ""),
    ("https://www.hotukdeals.com/deals/lego-orchid-with-voucher-code-at-argos-4612345", ""), ("https://shop.com/?promocode=ABC123", ""),
    ("https://www.hotukdeals.com/deals/lego-with-discount-code-4612345\nUse code: BRICK15", "BRICK15"), ("Use code \u017fAVE10 at checkout", ""), ("Use code \u212aASH10 at checkout", ""),
])
def test_codes_as_posts_write_them(text, codes):
    assert voucher_codes(text) == codes.split()


def test_a_deal_that_moved_to_another_shop_leaves_the_code_behind():
    from app.services.checkout import codes_of

    found = deal(raw_text="Argos £20 use code TOY20")
    assert codes_of(found) == ["TOY20"]
    found.before_move_json = '{"buy_price_gbp": 20}'
    assert codes_of(found) == []


def test_reading_codes_never_takes_long():
    start = time.perf_counter()
    for text in ("use " * 6000, "code: " * 4000, "code \n" * 4000, "voucher code SAVE10, " * 1000, "use code SAVE10" + ",SAVE10" * 3000, "🎟️" * 8000 + "code", "code" + "➡️" * 8000, "https://" * 3000, "code" + " " * 20000 + "x", "use" + " " * 20000, "voucher code " + "*" * 20000, "A" * 24000 + " at checkout code",
                 "https://a.co/cart/add?" + "a=1&" * 6000):
        voucher_codes(text), cart_link_in(text, SHOP)
    assert time.perf_counter() - start < 2


def test_a_code_far_down_a_hotukdeals_description_is_kept():
    xml = ("<rss><channel><item><title>LEGO Icons Orchid £34.99</title><link>https://www.hotukdeals.com/deals/a-1</link><guid>g</guid>"
           f"<description>{'Lovely set. ' * 80} Use code BRICK15 at checkout.</description></item></channel></rss>")
    row = parse_feed(xml)[0]
    text = normalize_ingest_payload(to_payload(row, "lego"))[0].unified_text
    assert "BRICK15" not in row["description"] and voucher_codes(text) == ["BRICK15"]


# ---- alerts --------------------------------------------------------------------------------------------------------------------------------
class Phone:
    """An ntfy, Telegram and Discord that answer as told."""

    def __init__(self, *statuses):
        self.statuses, self.sent = list(statuses), []

    async def post(self, url, **kwargs):
        self.sent.append((url, kwargs))
        return httpx.Response(self.statuses.pop(0) if self.statuses else 200, request=httpx.Request("POST", url))


def send(settings, phone, found):
    return asyncio.run(notifier._send_ntfy(phone, found, f"https://deals.kashjelly.vip/reports/{found.id}", settings, topic="t"))


def test_the_push_opens_the_checkout_and_copies_the_code(test_settings):
    found = deal(raw_text=f"Title: x\nUse code SAVE10\nhttps://thecardvault.co.uk/cart/{ID}:1", stock_urgency="Restock")
    cart, phone = f"https://thecardvault.co.uk/cart/{ID}:1", Phone()
    assert send(test_settings, phone, found)
    headers, body = phone.sent[0][1]["headers"], phone.sent[0][1]["content"].decode()
    assert headers["Actions"] == f"view, Checkout, {cart}; copy, Copy SAVE10, SAVE10; view, Buy, {SHOP}"
    assert headers["Click"].endswith(f"/reports/{found.id}")  # its report; the checkout is the first button
    assert body.splitlines()[1] == "🎟️ Voucher code: SAVE10"
    calm = Phone()
    send(test_settings, calm, deal())
    assert calm.sent[0][1]["headers"]["Actions"].startswith(f"view, Buy, {SHOP}; view, eBay sold, ")  # nothing to add: as it was


def test_an_old_ntfy_server_that_does_not_know_the_copy_button_still_gets_the_alert(test_settings):
    phone = Phone(400, 200)
    assert send(test_settings, phone, deal(raw_text="Use code SAVE10"))
    assert len(phone.sent) == 2 and "copy, " not in phone.sent[1][1]["headers"]["Actions"] and "view, Buy, " in phone.sent[1][1]["headers"]["Actions"]
    assert b"SAVE10" in phone.sent[1][1]["content"]
    plain = Phone(400)
    assert not send(test_settings, plain, deal()) and len(plain.sent) == 1  # refused for another reason: once is enough


def test_telegram_and_discord_carry_both_too(test_settings):
    found, phone = deal(raw_text="Use code SAVE10", cart_url=f"https://thecardvault.co.uk/cart/{ID}:1"), Phone()
    test_settings.discord_webhook_url = "https://discord.com/api/webhooks/1/abc"
    asyncio.run(notifier._send_telegram(phone, found, "https://deals.kashjelly.vip/reports/d1", test_settings))
    asyncio.run(notifier._send_discord(phone, found, "https://deals.kashjelly.vip/reports/d1", test_settings))
    telegram, discord = phone.sent[0][1]["json"]["text"], phone.sent[1][1]["json"]["embeds"][0]["description"]
    assert "Voucher code: <code>SAVE10</code>" in telegram and f'/cart/{ID}:1">Checkout</a>' in telegram
    assert "Voucher code: SAVE10" in discord and f"[Checkout](https://thecardvault.co.uk/cart/{ID}:1)" in discord


def test_a_watchlist_hit_carries_both(app):
    from app.models import User, WatchItem

    with app.state.session_factory() as db:
        user = db.query(User).first()
        db.add(WatchItem(user_id=user.id, kind="keyword", term="prismatic evolutions", active=True))
        db.commit()
    text = f"Title: Pokemon Prismatic Evolutions Booster Bundle\nURL: {SHOP}\nPrice: £24.95\nUse code SAVE10\nhttps://thecardvault.co.uk/cart/{ID}:1"
    hit = Watchlist(app.state.session_factory).check(text, [SHOP], "tcg")[0]
    assert hit.cart_url == f"https://thecardvault.co.uk/cart/{ID}:1" and hit.codes == ("SAVE10",)
    assert "🎟️ Voucher code: SAVE10" in hit_alert(hit)[1].splitlines()
    assert "Voucher" not in hit_alert(WatchHit(1, 1, "x", None, "x", 1.0, None, SHOP, "s", "c"))[1]


# ---- pages ----------------------------------------------------------------------------------------------------------------------------------
def test_the_card_and_the_report_have_the_buttons(app):
    with app.state.session_factory() as db:
        db.add(deal(id="both", raw_text='Use code SAVE10 <script>', cart_url=f"https://thecardvault.co.uk/cart/{ID}:1"))
        db.add(deal(id="none", title="Pokemon 151 Ultra Premium Collection", buy_url="https://www.smythstoys.com/uk/p/1", retailer="Smyths"))
        db.commit()
    web = TestClient(app)
    card = next(part for part in web.get("/").text.split("<article")[1:] if 'data-deal="both"' in part)
    plain = next(part for part in web.get("/").text.split("<article")[1:] if 'data-deal="none"' in part)
    for page in (card, web.get("/reports/both").text):
        assert f'href="https://thecardvault.co.uk/cart/{ID}:1"' in page and f'href="{SHOP}"' in page  # both links
        assert 'data-copy-text="SAVE10"' in page and "data-voucher" in page
    assert "/cart/" not in plain and "data-voucher" not in plain and "Checkout" not in plain


@pytest.mark.parametrize("text,codes", [
    ("Code: `AFFTOYS`", ["AFFTOYS"]), ("Code: **AFFTOYS**", ["AFFTOYS"]), ("Code: AFFTOYS", ["AFFTOYS"]), ("Use code SUMMER 20% off", ["SUMMER"]), ("Voucher SAVE10", ["SAVE10"]),
    ("voucher Pixel10 Pro", []), ("Promo: Switch2 console bundle", []), ("Code: DISPLAYED ON PAGE", []), ("Use code SUMMER 20 at checkout", []),
])
def test_codes_found_in_the_second_review(text, codes):
    assert voucher_codes(text) == codes
