"""The user, 29 Dec 2026: "We need to only be showing hyped sneaker drops not every drop". The titles are those of the live page that morning."""

from datetime import datetime, timedelta, timezone

import pytest

from app.models import DropItem, Raffle, SeenLead
from app.services import drop_items, streetwear
from app.services.drop_board import everything, is_ordinary_draw, named
from app.services.raffles import free_to_ask
from test_hobby_boxes import launch, sale  # noqa: F401
from test_streetwear import heard, later, post

ORDINARY = ["Vans x Julian Klincewicz Old Skool", "adidas x SP5DER F50 Formotion", "PUMA x ROSÉ Speedcat VTG Women's", "adidas Originals x Drama Call Superstar II Women's", "Salomon x Footpatrol XT-4 OG",
            "AIR JORDAN 11 RETRO 'Space Jam' MULTI-COLOR/VARSITY ROYAL-WHITE-BLA CT8012-900", "Nike Mind 002 Women's Pre-Game Shoes HQ4310-002", "MIND 002 FK QS SANDDRIFT/FOSSIL ROSE-PLUM ECLIPSE IR2176-101",
            "Nike Kobe 6 Older Kids (GS)", "Air Jordan 5 Retro Trainers Solefly Black Aurora Green Anthracite Muslin", "x Solefly AIR JORDAN 5 RETRO OG BLACK/AURORA GREEN-ANTHRACITE-MUSLI IU0734-001",
            "adidas adidas x CLOT Superstar Mule", "Air Jordan 4 Retro 'Bred'", "Nike Dunk Low Retro Panda", "Nike SB Dunk Low Pro Men's Trainers | JD Sports", "Off White New Balance 530 Trainers",
            "UGG Tasman Slippers Costco", "UGG Women's Classic Short Boots | Costco UK", "Travis Scott x Air Jordan 1 Low OG 'Tropical Pink' (GS)",
            "Off White Nike Air Max 90", "Nike SB Dunk Low Pro - Size?", "Crocs x One Piece Classic Clog", "Vans x One Piece Old Skool", "Nike Caitlin Clark 1", "Clarks Originals Wallabee x Patta"]
HYPED = ["Kobe 6 Protro Basketball Shoes IQ3902-002", "Air Jordan 4 'Bin 23' Wild, Wild West", "X LIL YACHTY AIR FORCE 1 MID TM SCARLET/DEEP ROYAL BLUE-WHITE-CLEAR IW9834-600",
         'Free The Youth x Air Jordan 3 "From Ghana With Love"', "Nike Shox R419 x Corteiz Men's Shoes IQ9951-002", "Travis Scott x Air Jordan 1 Low OG 'Shy Pink'", "JJJJound x New Balance 993",
         "Nike SB Dunk Low Pro 'Orange Lobster'", "Nike Mind 001 Men's Pre-Game Mules HQ4307-400", "Air Jordan 4 Retro 'Black Cat'", "Vans Premium Old Skool 36 Pearlized Cocoa Brown",
         # what an independent review found hidden on the same day
         "Concepts x Nike SB Dunk Low 'Orange Lobster'", "Nike SB Dunk Low Pro x Jarritos", "Undefeated x Nike SB Dunk Low", "Costco x Nike SB Dunk Low Kirkland", "Vans Premium Old Skool 36 x Atmos", "Cactus Plant Flea Market x Nike Dunk Low",
         "CPFM x Nike Air Max 95", "Travis Scott x Air Jordan 1 Low OG 'Tropical Pink' (men's, GS, PS and TD)", "Air Jordan 4 'Black Cat' (adult and kids' sizes)", "Travis Scott x Air Jordan 1 Low OG 'Tropical Pink' £130",
         "Nike Kobe 4 Protro Girl Dad", "Air Jordan 1 High OG Lost ‘N’ Found", "Air Jordan 4 Retro OG White-Cement", "Off-White x Nike Air Force 1", "OFF WHITE x Nike Dunk Low", "OFF WHITE™ × NIKE DUNK LOW", "Off White & Nike Air Force 1 Low", "Patta x Nike Air Max 1", "Nike Kobe 6 Protro Reverse Grinch (Sizes 7-11)"]
SIZE = "https://www.size.co.uk/product/x/1/"


@pytest.mark.parametrize("title", ORDINARY)
def test_a_shoe_nobody_queues_for_is_not_hyped(title):
    assert streetwear.is_ordinary_shoe(title) and not streetwear.is_hyped(title)


@pytest.mark.parametrize("title", HYPED)
def test_one_whose_kind_has_sold_above_the_shops_price_is(title):
    assert streetwear.is_hyped(title) and not streetwear.is_ordinary_shoe(title)


@pytest.mark.parametrize("title", ["Corteiz LITEWORK COMPRESSION TOP [OLIVE]", "Palace Tri-Ferg Hood Black", "Taylor Swift Signed Vinyl", "LEGO x Nike Dunk Trickshot 43021 Building Set", "Stussy x Nike Total 90 Jersey"])
def test_what_is_no_shoe_is_none_of_this(title):
    assert not streetwear.is_ordinary_shoe(title)


def shown(app):
    with app.state.session_factory() as db:
        return [card.title for cards in everything(db, 1, []) for card in cards]


@pytest.mark.parametrize("title, there", [("adidas x SP5DER F50 Formotion", False), ("Vans x Julian Klincewicz Old Skool", False), ("Lil Yachty x Nike Air Force 1 Mid 'Scarlet'", True)])
def test_a_new_drop_is_listed_and_told_only_when_it_is_hyped(app, launch, monkeypatch, title, there):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post(title, SIZE, "£130.00"))
    assert [h.tag for h in told] == ["LIMITED DROP"] * there and len(shown(app)) == there
    with app.state.session_factory() as db:
        assert db.query(DropItem).count() == 1  # kept, for its day, its price and an alert's link


def test_an_ordinary_one_is_shown_when_many_order_it(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    monkeypatch.setattr(streetwear, "bought", lambda title: 40)
    launch([], post("adidas Originals x Drama Call Superstar II", SIZE, "£50.00"))
    assert [h.tag for h in told] == ["SELLING FAST"] and len(shown(app)) == 1


def test_and_a_deal_is_still_made_of_it_when_its_sales_pay(app, launch, monkeypatch):  # noqa: F811
    heard(app, monkeypatch)
    alerts = launch([sale(p, "adidas x SP5DER F50 Formotion UK 9 New", n) for n, p in enumerate((290, 295, 300), 1)], post("adidas x SP5DER F50 Formotion", SIZE, "£170.00"))[0]
    assert len(alerts) == 1


def test_the_page_leaves_out_what_was_listed_before_but_an_alerts_link_still_opens_it(app):
    unknown = "eBay UK not checked, value unknown. Made with somebody"
    rows = [(title, unknown) for title in ORDINARY[:12]] + [(HYPED[0], unknown), ("Salomon x Footpatrol XT-6", "Sold for £180 to £220 on eBay UK, of different years: value unknown. Made with Footpatrol"),
            ("Puma x Rosé Speedcat Red", "Sold for about £40 on eBay UK when it was checked last, which leaves nothing at this price. Made with Rosé"), ("Nike Dunk Low Panda", "eBay UK not checked, value unknown. 27 orders in two days"),
            ("Corteiz SPLIT BEANIE [BLACK]", "eBay UK not checked, value unknown. Corteiz often sells above the shop's price")]
    numbers = drop_items.put(app.state.session_factory, [{"source": "limited", "lane": "streetwear" if "BEANIE" in title else "sneakers", "title": title, "url": f"https://www.size.co.uk/product/{n}", "shop": "Size?", "price_gbp": 100.0, "note": note}
                                                          for n, (title, note) in enumerate(rows)])
    assert sorted(shown(app)) == sorted([HYPED[0], "Salomon x Footpatrol XT-6", "Corteiz SPLIT BEANIE [BLACK]"])  # (the orders are counted now, not when it was written)
    with app.state.session_factory() as db:
        assert [c.title for c in named(db, f"i{numbers['https://www.size.co.uk/product/1']}", 1, [])] == [ORDINARY[1]]  # what a phone was told of on 28 Dec


def test_the_same_goes_for_a_shops_draw(client, app):
    soon = datetime.now(timezone.utc) + timedelta(days=1)
    draw = dict(retailer="Size?", entry_url=SIZE, closes_at=soon, recommendation="maybe", valuation_state="unpriced")
    with app.state.session_factory() as db:
        db.add_all([Raffle(id="dull", title="adidas x CLOT Superstar Mule", **draw), Raffle(id="hot", title="Travis Scott x Air Jordan 1 Low OG 'Shy Pink'", **draw), Raffle(id="box", title="Pokemon 30th Celebration Ultra Premium Collection", **draw),
                    Raffle(id="pays", title="Air Jordan 5 Retro x SoleFly", est_profit_gbp=40.0, **draw), Raffle(id="told", title="Puma x Rosé Speedcat", told_to=",1,", notified_at=soon, **draw)])
        db.commit()
    page = client.get("/raffles").text
    assert "CLOT" not in page and all(name in page for name in ("Shy Pink", "Ultra Premium", "SoleFly", "Speedcat")) and "CLOT" in client.get("/raffles?show=dull").text
    assert "adidas x CLOT Superstar Mule" not in shown(app) and "Air Jordan 5 Retro x SoleFly" in shown(app)


# ---- what the review of the same day found ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["Stussy x Nike Air Force 1 Low 'Fossil'", "Nike Mind 002 HQ4310-002"])
def test_the_day_of_an_ordinary_one_is_still_known_so_it_is_no_deal_before_it_opens(app, launch, monkeypatch, title):  # noqa: F811
    """Its page is up with sizes two hours early. Told then, the real opening came as a repeat and nobody heard of it."""
    told = heard(app, monkeypatch)
    opens = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())
    sales = [sale(p, f"{title} UK 9 New", n) for n, p in enumerate((290, 295, 300), 1)]
    launch(sales, post(title, SIZE, "£170.00", "uk-early-info", n=1, Launch=f"<t:{opens}:F>"))
    assert launch(sales, post(title, SIZE, "£170.00", "monitor-2", n=2, Type="New Product", Sizes="UK 6 / UK 7 / UK 8"))[0] == [] and launch.queries == [] and shown(app) == [] and told == []
    later(app, hours=3)
    assert len(launch(sales, post(title, SIZE, "£170.00", "monitor-3", n=3, Status="In Stock"))[0]) == 1


@pytest.mark.parametrize("prices, there", [((155, 260), 1), ((120, 260), 0), ((260,), 0)])
def test_two_sales_that_would_both_pay_show_an_ordinary_one_without_a_notice(app, launch, monkeypatch, prices, there):  # noqa: F811
    told, title = heard(app, monkeypatch), "Salomon x Footpatrol XT-4 OG"
    launch([sale(p, f"{title} UK 9 New", n) for n, p in enumerate(prices, 1)], post(title, SIZE, "£110.00"))
    assert len(shown(app)) == there and told == []


def test_an_invitation_to_an_ordinary_one_is_not_told(monkeypatch):
    def asked(title):
        return free_to_ask(Raffle(title=title, entry_url="https://www.amazon.co.uk/dp/B0ABCDEF12", raw_text=f"Title: {title}\nInvite Only", valuation_state="unpriced", recommendation="maybe", source="discord"))

    assert not asked("adidas x CLOT Superstar Mule") and asked("Pokemon 30th Celebration Elite Trainer Box") and asked("Travis Scott x Air Jordan 1 Low OG 'Shy Pink'")
    monkeypatch.setattr(streetwear, "bought", lambda title: 40)
    assert asked("adidas x CLOT Superstar Mule")


def test_a_draw_at_a_loss_goes_too_and_one_that_many_order_stays(monkeypatch):
    draw = Raffle(title="Air Jordan 4 Retro 'Bred'", est_profit_gbp=-34.0)
    assert is_ordinary_draw(draw)
    monkeypatch.setattr(streetwear, "bought", lambda title: 40)
    assert not is_ordinary_draw(draw)


def test_the_places_of_the_day_are_for_the_names_people_queue_for(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    for n, title in enumerate(("Crocs x One Piece Classic Clog", "Vans x One Piece Old Skool", "Nike Caitlin Clark 1", "Patta x Nike Air Max 1", "Travis Scott x Air Jordan 1 Low OG 'Shy Pink'", "Palace x Oakley Fleece Black")):
        launch([], post(title, f"https://www.size.co.uk/product/x/{n}/", "£130.00", n=n + 1))
    assert len(told) == 2 and len(shown(app)) == 3


def test_a_price_that_no_longer_pays_takes_it_off_the_page_again(app, launch, monkeypatch):  # noqa: F811
    heard(app, monkeypatch)
    title = "Salomon x Footpatrol XT-4 OG"
    sales = [sale(p, f"{title} UK 9 New", n) for n, p in enumerate((155, 260), 1)]
    launch(sales, post(title, SIZE, "£110.00", n=1))
    assert shown(app) == [title]
    with app.state.session_factory() as db:
        db.query(SeenLead).delete()  # two days on, the same post is news again
        db.commit()
    later(app, days=2)
    launch(sales, post(title, SIZE, "£140.00", n=2))
    assert shown(app) == []


def test_orders_that_come_after_its_post_put_it_on_the_page(app, launch, monkeypatch):  # noqa: F811
    heard(app, monkeypatch)
    launch([], post("adidas Originals x Drama Call Superstar II", SIZE, "£50.00"))
    assert shown(app) == []
    monkeypatch.setattr(streetwear, "bought", lambda title: 20)
    assert len(shown(app)) == 1


@pytest.mark.parametrize("price, note, there", [
    (189.99, "Sold for about £215 on eBay UK when it was checked last, which leaves nothing at this price", False), (100.0, "Sold for £117 to £180 on eBay UK, only 2 sales so far: value unknown", False),
    (110.0, "Sold for £155 to £260 on eBay UK, only 2 sales so far: value unknown", True), (110.0, "eBay UK not checked, value unknown", False)])
def test_what_a_sale_leaves_is_counted_after_the_fees(price, note, there):
    row = DropItem(source="limited", title="Salomon x Footpatrol XT-4 OG", price_gbp=price, note=note)
    assert drop_items.is_ordinary_shoe(row) is not there


def test_what_ebay_showed_just_now_goes_before_what_was_found_a_month_ago(app, launch, monkeypatch):  # noqa: F811
    told, title = heard(app, monkeypatch), "Travis Scott x Air Jordan 1 Low OG 'Shy Pink'"
    monkeypatch.setattr(app.state.worker_pool.new_release, "_sold_for", lambda title: 250.0)
    launch([sale(p, f"{title} UK 9 New", n) for n, p in enumerate((60, 260), 1)], post(title, SIZE, "£110.00"))
    with app.state.session_factory() as db:
        note = db.query(DropItem).one().note
    assert "£60 to £260" in note and "checked last" not in note and len(told) == 1


@pytest.mark.parametrize("title", ["Travis Scott x Air Jordan 1 Low OG 'Shy Pink'", "Palace x Oakley Fleece Black"])
def test_nor_does_a_low_price_of_months_ago_silence_what_pays_today(app, launch, monkeypatch, title):  # noqa: F811
    told = heard(app, monkeypatch)
    monkeypatch.setattr(app.state.worker_pool.new_release, "_sold_for", lambda title: 100.0)
    launch([sale(p, f"{title} UK 9 New" if "Jordan" in title else f"{title} Size L New", n) for n, p in enumerate((190, 260), 1)], post(title, SIZE, "£110.00"))
    assert len(told) == 1
