"""24 Dec 2026: limited editions that have no eBay sales yet are told about once, plainly, and the posts that bring them are not lost.

All posts are invented, in the words and layout of the monitors. No test asks eBay, a shop or the AI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import User
from app.routers.ingest import handle_payload
from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, SoldCompItem
from app.services import new_release
from app.services.monitor_embed import read_monitor_post
from app.services.new_release import LIMITED_A_DAY, NewReleaseAlert, is_limited_release
from app.services.normalizer import normalize_ingest_payload
from app.services.prefilter import no_margin_at_rrp
from app.services.raffles import invite_lead, raffle_lead
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED
from app.services.shop_list import _KNOWN, is_known_name, known_shop
from app.services.watchlist import hit_alert
from test_hobby_boxes import launch, sale  # noqa: F401  (the fixture that lets the worker have a post)

AMAZON, NINTENDO, HMV = "https://www.amazon.co.uk/dp/B0F2J7QK9M", "https://store.nintendo.co.uk/en/", "https://hmv.com/store/"
POP, WARHAMMER, BOOKS = "https://www.popmart.com/gb/products/5321/x", "https://www.warhammer.com/en-GB/shop/x", "https://www.waterstones.com/book/x/9781250420000"


def post(title, url, price="", about="", channel="uk-pre-orders", n=1, **fields):
    fields = {**({"Price": price} if price else {}), **fields}
    return IngestPayload(guild_name="G", channel_name=channel, channel_id="9", message_id=str(n), timestamp="", embeds=[EmbedPayload(
        title=title, url=url, description=about, image_url="", fields=[EmbedFieldPayload(name=k, value=v) for k, v in fields.items()])])


# ---- the way in: Amazon UK's invitations, Nintendo's own shop, HMV -----------------------------------------------------------------
INVITED = [
    post("Pokémon TCG: Mega Evolution – Ascended Heroes Elite Trainer Box", AMAZON, "£54.99", "Request an invitation", "amazon-uk"),
    post("Nintendo Switch 2 + Pokémon Legends: Z-A Bundle", AMAZON, "£429.99", "Available by invitation", "amazon-invites"),
    post("PlayStation 5 Pro Limited Edition Console", AMAZON, "£749.00", Type="Invite Only", channel="amazon-uk"),
    post("LEGO Star Wars UCS Death Star 75419", AMAZON, "£899.99", "Invitation required: request yours on the page", "amazon-uk"),
    IngestPayload(guild_name="G", channel_name="amazon-invites", channel_id="9", message_id="1", timestamp="",
                  content="Amazon UK have opened invites for the ASUS ROG Xbox Ally X handheld £799.00 https://www.amazon.co.uk/dp/B0FL9QXYZ1"),
]
FOR_SALE = [
    # Nintendo Store UK: its titles often leave "Nintendo" out
    post("Metroid Prime 4: Beyond Collector's Edition", NINTENDO + "metroid-prime-4-collectors-000000001", "£89.99", "Pre-order now live", "nintendo-uk"),
    post("The Legend of Zelda: Tears of the Kingdom Steelbook Edition", NINTENDO + "zelda-steelbook-000000002", "£64.99", "Pre-orders open", "nintendo-uk", Status="Pre-order"),
    post("Xenoblade Chronicles X Limited Edition", NINTENDO + "xenoblade-000000003", "£79.99", "Pre-order. Releases 20 March 2027. Limit 1 per customer", "nintendo-uk"),
    post("Kirby Air Riders amiibo Special Edition", NINTENDO + "kirby-amiibo-000000004", "£44.99", "Pre-order", "restocks-uk"),
    post("Donkey Kong Bananza Collector’s Edition (Nintendo Switch 2)", NINTENDO + "dk-000000005", "£99.99", "In stock", "restocks-uk"),
    # HMV
    post("Clair Obscur: Expedition 33 - Collector's Edition (PS5)", HMV + "games/clair-obscur", "£139.99", "Pre-order now", "hmv-monitor"),
    post("Grand Theft Auto VI Collector's Edition", HMV + "games/gta-vi", "£249.99", "Pre-orders live", "hmv-monitor"),
    post("Dune: Part Two (hmv Exclusive) Collector's Edition 4K Ultra HD Steelbook", HMV + "film/dune-2", "£59.99", "Coming soon", "hmv-monitor"),
    post("The Lord of the Rings Trilogy Limited Edition Steelbook 4K Ultra HD Blu-ray", HMV + "film/lotr", "£119.99", "Released 14 February 2027", "restocks-uk"),
    post("Radiohead - OK Computer (hmv Exclusive) Limited Edition Numbered Vinyl", HMV + "music/ok-computer", "£44.99", "Pre-order", "hmv-monitor"),
]


@pytest.mark.parametrize("payload", INVITED, ids=lambda p: (p.content or p.embeds[0].title)[:30])
def test_an_amazon_invitation_goes_to_the_raffles(app, monkeypatch, payload):
    lead = raffle_lead(payload) or invite_lead(payload)
    assert lead is not None and lead.kind == "raffle" and lead.by_invitation
    queued = []
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    assert asyncio.run(handle_payload(app, payload)) == {"status": "queued", "reason": "raffle"} and len(queued) == 1


@pytest.mark.parametrize("payload", FOR_SALE, ids=lambda p: p.embeds[0].title[:30])
def test_a_collectors_edition_reaches_the_price_check(app, launch, monkeypatch, payload):  # noqa: F811
    """No invitation, no raffle, and no "cannot make £30 at its shop price": what it sells for has nothing to do with that."""
    assert raffle_lead(payload) is None and invite_lead(payload) is None
    lead, why = normalize_ingest_payload(payload)
    runtime = SimpleNamespace(platform_fee_pct=12.8, default_shipping_gbp=5.0, min_net_profit_gbp=30.0, min_roi_pct=15.0)
    assert why is None and not no_margin_at_rrp(lead.unified_text, list(lead.urls), runtime, payload.channel_name)
    told = heard(app, monkeypatch)
    launch([], payload)
    hit, = told
    if payload.embeds[0].description == "Coming soon":  # nobody can buy it yet: the notice goes out, and the search is kept for the day it is there
        assert launch.answer == {"status": "ignored", "reason": "announced"} and not launch.queries
        assert hit.note.split("\n")[0] == "eBay UK not checked, value unknown"
    else:
        assert launch.answer["status"] == "queued"
        assert launch.queries and hit.note.split("\n")[0] == "No sales yet, value unknown"  # eBay was asked and has nothing
    assert all(line in hit_alert(hit)[1] for line in hit.note.split("\n")) and hit.url == payload.embeds[0].url


# ---- the notice --------------------------------------------------------------------------------------------------------------------
def heard(app, monkeypatch, answer=True):
    told, release = [], app.state.worker_pool.new_release

    async def notify(hit):
        told.append(hit)
        return answer

    monkeypatch.setattr(release, "notify", notify)
    return told


def test_the_notice_says_what_is_known_and_no_more(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    alerts, raffles, _ = launch([], FOR_SALE[0])
    hit, = told
    title, body = hit_alert(hit)
    assert title == "LIMITED EDITION: Metroid Prime 4: Beyond Collector's Edition - £89.99 at Nintendo"
    assert body.splitlines() == ["Metroid Prime 4: Beyond Collector's Edition", "No sales yet, value unknown. A limited edition by its title: check what other sellers ask for it before you buy",
                                 "£89.99", "Seen in #nintendo-uk"]
    assert hit.profit_gbp is None and "profit" not in body.lower() and "HIGH" not in title + body and "%" not in body
    assert alerts == [] and raffles == [] and len(launch.queries) <= 2  # the search it gets like any other post, and no more
    assert app.state.worker_pool.stats["new_release_told"] == 1
    # said again by another channel, with other words around it, and by another shop
    launch([], FOR_SALE[0].model_copy(update={"channel_name": "uk-pre-orders", "message_id": "2"}))
    launch([], post("Metroid Prime 4: Beyond Collector's Edition", "https://www.game.co.uk/en/metroid-prime-4-2954321", "£89.99", "Pre-order", n=3))
    assert len(told) == 1


NEW = [
    ("Pop Mart Labubu Big into Energy Series Whole Set", POP, "£132.00", "New series, launches today"),
    ("Hirono Living Wild Fight for Joy Series Figures Full Set (12 boxes)", POP, "£144.00", "Pre-order"),
    ("The Horus Heresy: Ashes of the Imperium Limited Edition", "https://www.blacklibrary.com/x", "£60.00", "Pre-order"),
    ("Eisenhorn: The Omnibus Special Edition (Hardback)", WARHAMMER, "£50.00", "Goes live 10am Saturday"),
    ("Onyx Storm (Signed Edition with Sprayed Edges) Hardback", BOOKS, "£25.00", "Pre-order"),
    ("Fourth Wing Hardback with Stencilled Edges", "https://www.goldsborobooks.com/products/x", "£30.00", "Pre-order"),
    ("A Court of Thorns and Roses Signed Numbered Limited Edition", "https://www.goldsborobooks.com/products/y", "£45.00", ""),
    ("The Hobbit Limited Edition (Folio Society)", "https://www.foliosociety.com/uk/x", "£495.00", "Just announced"),
    ("Sleep Token - Even in Arcadia (Numbered Limited Edition 2LP Vinyl)", "https://www.roughtrade.com/en-gb/product/x", "£39.99", "Pre-order"),
    ("Death Stranding 2: On the Beach Collector's Edition PS5", "https://www.game.co.uk/x", "£229.99", "Pre-order"),
    ("Pokémon Legends: Z-A Steelbook Edition Nintendo Switch 2", "https://www.shopto.net/en/x", "£59.99", "Pre-order"),
    ("Cairn Collector's Edition", "https://www.shopto.net/en/y", "£84.99", "Pre-order"),
    ("Jellycat Amuseables Limited Edition Snow Globe", "https://www.jellycat.com/x", "£45.00", "Released today"),
]


@pytest.mark.parametrize("title,url,price,about", NEW, ids=[t[0][:30] for t in NEW])
def test_what_is_told(app, launch, monkeypatch, title, url, price, about):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post(title, url, price, about))
    assert [h.price_gbp for h in told] == [float(price[1:])] and told[0].source == "limited"
    assert launch.queries and told[0].note.split("\n")[0] == "No sales yet, value unknown"


@pytest.mark.parametrize("title,url,price,about", [
    ("The Seven Husbands of Evelyn Hugo Special Edition (Paperback)", BOOKS, "£19.99", "Pre-order"),
    ("Onyx Storm (Hardback)", BOOKS, "£25.00", "Pre-order"), ("Onyx Storm: Waterstones Exclusive Hardback", BOOKS, "£25.00", "Pre-order"),
    ("Radiohead - OK Computer 2LP Vinyl", HMV + "x", "£29.99", "Pre-order"), ("Taylor Swift - The Life of a Showgirl Limited Edition Cassette", HMV + "x", "£14.99", "Pre-order"),
    ("Taylor Swift - The Life of a Showgirl (Limited Edition CD)", HMV + "x", "£14.99", "Pre-order"), ("Demon Slayer Limited Edition T-Shirt", HMV + "x", "£24.99", "Pre-order"),
    ("Mario Kart World (Nintendo Switch 2)", NINTENDO + "mk", "£66.99", "Pre-order"), ("Grand Theft Auto VI Standard Edition PS5", "https://www.game.co.uk/x", "£69.99", "Pre-order"),
    ("Labubu Big into Energy Series Single Box", POP, "£17.50", "New series"), ("Combat Patrol: Blood Angels Warhammer 40,000", WARHAMMER, "£95.00", "Pre-order"),
    # ordinary goods with the words on them
    ("Dyson Airwrap Limited Edition Ceramic Pink", "https://www.dyson.co.uk/x", "£449.99", "New launch"), ("Dior Sauvage Elixir Limited Edition 60ml", "https://www.boots.com/x", "£120.00", "New release"),
    ("Yankee Candle Limited Edition Gift Set", "https://www.boots.com/x", "£35.00", "New release"), ("Xbox Limited Edition Carrying Case", "https://www.game.co.uk/x", "£24.99", "New release"),
    ("Cyberpunk 2077 Collector's Edition Strategy Guide PS5", "https://www.game.co.uk/x", "£34.99", "New release"), ("Metal Gear Solid Delta Collector's Edition PS5 Download Code", "https://www.game.co.uk/x", "£69.99", "Pre-order"),
    ("Fallout Limited Edition Monopoly", "https://www.game.co.uk/x", "£39.99", "Pre-order"),
    # shops the app does not know, and somebody else's price at Amazon
    ("Pop Mart Labubu Big into Energy Series Whole Set", "https://www.popmart-uk-outlet.shop/x", "£49.00", "New series, launches today")])
def test_what_is_not(app, launch, monkeypatch, title, url, price, about):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], post(title, url, price, about))
    assert told == []


def _post(title, url=BOOKS, price=30.0, text="", was=None, seller=""):
    post = read_monitor_post(f"Title: {title}\nPrice: £{price:.2f}\nURL: {url}\n{text}", [url])
    post.was_price, post.seller = was, seller
    return post


def test_a_reduced_price_is_no_release():
    signed = "Fourth Wing Signed Edition Hardback"
    assert is_limited_release(_post(signed), "", checked=True)
    assert not is_limited_release(_post(signed, was=60.0), "", checked=True) and is_limited_release(_post(signed, was=60.0), "Pre-order", checked=True)
    assert not is_limited_release(_post(signed), "", checked=False)  # nobody asked eBay, and nothing says that it is new
    assert is_limited_release(_post(signed), "Release date: 9 January 2027", checked=False)
    assert not is_limited_release(_post("Fourth Wing Unsigned Hardback"), "Pre-order", checked=True) and not is_limited_release(_post("Fourth Wing Hardback (not signed)"), "Pre-order", checked=True)


def test_a_marketplace_seller_is_no_release():
    title = "Metroid Prime 4 Collector's Edition Nintendo Switch 2"
    assert is_limited_release(_post(title, AMAZON, seller="Amazon.co.uk"), "Pre-order", checked=True) and is_limited_release(_post(title, AMAZON), "Pre-order", checked=True)
    assert not is_limited_release(_post(title, AMAZON, seller="FlipKing Ltd"), "Pre-order", checked=True)


@pytest.mark.parametrize("reason,sales,said", [
    ("not_priced_few_matches", 0, "No sales yet, value unknown"), ("not_priced_few_matches", 1, "Only 1 eBay UK sale so far, too few to go by: value unknown"),
    (DEAD_END, 2, "Only 2 eBay UK sales so far, too few to go by: value unknown"),  # asked last week, and still remembered
    (OVER_CAP, None, "eBay UK not checked, value unknown"), (RESERVED, None, "eBay UK not checked, value unknown"), ("not_priced_no_ebay", None, "eBay UK not checked, value unknown"),
    (DEAD_END, None, ""), ("no_profit_at_best_sale", None, ""), ("lane_no_edge", None, "")])  # known to make nothing
def test_the_reason_is_told_as_it_is(app, launch, monkeypatch, reason, sales, said):  # noqa: F811
    told, pool = heard(app, monkeypatch), app.state.worker_pool

    async def refused(lead, runtime, speed=None):
        lead.not_priced, lead.retried = reason, True
        lead.lookup_failed, lead.no_profit = reason == "not_priced_no_ebay", reason.startswith("no_profit")
        if sales is not None:
            lead.too_few_sales, lead.few_sales = True, [SoldCompItem(price_gbp=200.0, title="x")] * sales

    monkeypatch.setattr(pool.fast_price, "price", refused)
    launch([], FOR_SALE[0])
    assert [h.note for h in told] == ([said] if said else [])


def test_sales_that_show_a_loss_and_sales_that_show_a_profit(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    name = "Metroid Prime 4: Beyond Collector's Edition"
    launch([sale(60, name, n=1)], FOR_SALE[0])
    assert told == []  # one sale at £60 of a thing that costs £89.99
    alerts, _, _ = launch([sale(p, f"{name} Nintendo Switch 2", n=n) for n, p in enumerate((180, 184, 186, 190))],
                          post(f"{name} Nintendo Switch 2", NINTENDO + "metroid-9", "£89.99", "Pre-order", n=5))
    assert len(alerts) == 1 and told == []  # a price: the ordinary alert says all of it


def test_six_a_day_one_for_each_product_also_after_a_restart(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    names = ["Hades II", "Silksong", "Pragmata", "Saros", "Phantom Blade Zero", "Resident Evil Requiem", "Ghost of Yotei", "Marathon"]
    for n, name in enumerate(names):
        launch([], post(f"{name} Collector's Edition PS5", f"https://www.game.co.uk/en/{n}", "£149.99", "Pre-order", n=n))
    assert LIMITED_A_DAY == 6 and [h.term.split(" Coll")[0] for h in told] == names[:6]
    old, pool = app.state.worker_pool.new_release, app.state.worker_pool
    again = pool.new_release = NewReleaseAlert(app.state.settings, app.state.session_factory, app.state.price_history, old.notify)
    launch([], post("Marathon Collector's Edition PS5", "https://www.game.co.uk/en/99", "£149.99", "Pre-order", n=20))
    assert len(told) == 6
    # the next day there is room again, but not for what was told already
    for row in again._limited.values():
        row["day"] = "2026-12-23"
    launch([], post("Saros Collector's Edition PS5", "https://www.shopto.net/en/saros", "£149.99", "Pre-order", n=21))
    assert len(told) == 6
    launch([], post("Marathon Collector's Edition PS5", "https://www.shopto.net/en/marathon", "£144.99", "Pre-order", n=22))
    assert len(told) == 7 and told[-1].shop == "ShopTo"


def test_a_post_that_cannot_be_searched_for(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    amiibo = "Splatoon Raiders amiibo 3-Pack Special Edition"
    launch([], post(amiibo, NINTENDO + "splatoon-000000004", "£44.99", "In stock"))
    assert told == [] and launch.queries == []  # nothing says that it is new
    launch([], post(amiibo, NINTENDO + "splatoon-000000005", "£45.99", "Pre-order", n=2))
    assert [h.note for h in told] == ["eBay UK not checked, value unknown"] and launch.queries == []


def test_a_post_typed_by_a_person(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    launch([], IngestPayload(guild_name="G", channel_name="uk-pre-orders", channel_id="9", message_id="1", timestamp="",
                             content="Death Stranding 2 Collector's Edition PS5 pre-order just went live £229.99\nhttps://www.game.co.uk/en/death-stranding-2-2954000"))
    assert [(h.price_gbp, h.shop) for h in told] == [(229.99, "GAME")]


def test_strangers_do_not_make_a_hobby_boxs_price_either(app, launch, monkeypatch):  # noqa: F811
    """The older notice needs two other shops: a page at an address nobody knows is none."""
    from test_hobby_boxes import HOBBY

    told, history, pool = heard(app, monkeypatch), app.state.price_history, app.state.worker_pool

    async def unanswered(lead, runtime, speed=None):
        lead.not_priced = "not_priced_no_ebay"

    monkeypatch.setattr(pool.fast_price, "price", unanswered)
    for n, shop in enumerate(("cards-4-less.example", "topps-outlet.example")):
        history.observe(f"https://{shop}/box", HOBBY, shop, 450.0 + n)
    launch([], post(HOBBY, "https://shop.example/p/1", "£315.00"))
    assert told == []
    for n, url in enumerate(("https://www.jakesbreaks.co.uk/box", "https://www.sportscardsdirect.co.uk/box")):
        history.observe(url, HOBBY, known_shop(url), 420.0 + n)
    launch([], post(HOBBY, "https://shop.example/p/2", "£314.00", n=2))
    assert len(told) == 1 and told[0].source == "unsold" and "£420 to £421" in told[0].title


def test_two_editions_of_one_book_are_two(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    for n, (title, url) in enumerate((("Onyx Storm Signed Edition Hardback", BOOKS), ("Onyx Storm Signed Numbered Edition Hardback", "https://www.goldsborobooks.com/products/x"))):
        launch([], post(title, url, "£30.00", "Pre-order", n=n))
    assert len(told) == 2


@pytest.mark.parametrize("change,hears", [({}, True), ({"notify_high_roi": False}, False), ({"notify_min_tier": "high"}, False)])
def test_the_users_own_alert_settings(app, launch, monkeypatch, change, hears):  # noqa: F811
    from app.services.worker import get_or_create_runtime_settings

    told = heard(app, monkeypatch)
    with app.state.session_factory() as db:
        for name, value in change.items():
            setattr(get_or_create_runtime_settings(db, app.state.settings, 1), name, value)
        db.commit()
    launch([], FOR_SALE[0])
    assert bool(told) is hears
    if not hears:  # and it was not used up: another user, or the same one after changing the setting, still hears of it
        assert app.state.worker_pool.new_release._limited == {}


def test_a_muted_product_stays_quiet(app, launch, monkeypatch):  # noqa: F811
    from app.services.mutes import mute
    from tests.test_review_fixes import _deal

    told = heard(app, monkeypatch)
    _deal(app, title="Metroid Prime 4: Beyond Collector's Edition", buy=89.99, price=150.0)
    with app.state.session_factory() as db:
        from app.models import Deal

        mute(db, 1, db.query(Deal).one())
        db.commit()
    launch([], FOR_SALE[0])
    assert told == []


def test_a_notice_that_reached_nobody_does_not_count(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch, answer=False)
    launch([], FOR_SALE[0])
    assert len(told) == 1 and app.state.worker_pool.new_release._limited == {} and app.state.worker_pool.stats["new_release_told"] == 0


def test_what_was_told_is_kept_on_disk(app, test_settings):
    release = app.state.worker_pool.new_release
    release._limited["a"] = {"title": "Hades II Collector's Edition PS5", "at": 1.0, "day": "2026-12-24"}
    release._save()
    assert json.loads(release.path.read_text())["a"]["day"] == "2026-12-24" and release.path == Path(app.state.settings.version_file_path).with_name("limited_notices.json")
    release.path.write_text("[1, 2]")
    assert release._load() == {}


def test_it_is_sent_as_an_ordinary_alert_not_as_an_urgent_one(app, launch, monkeypatch):  # noqa: F811
    """The real sender in main.py: a watchlist hit is a red card and the loudest ntfy priority, this is neither."""
    import app.main as main

    sent = []

    async def send(settings, sessions, **k):
        sent.append(k)
        return True

    monkeypatch.setattr(main, "send_user_alert", send)
    launch([], FOR_SALE[0])
    alert, = sent
    assert alert["kind"] == "limited" and dict(alert["links"])["Buy"] == FOR_SALE[0].embeds[0].url and alert["click_url"].endswith("/drops?show=i1#drop-i1") and "No sales yet, value unknown" in alert["body"]


def test_no_other_service_is_asked():
    source = Path(new_release.__file__).read_text(encoding="utf-8")
    assert not any(word in source for word in ("fetch_ebay", "genai", "httpx", "COMPSAPI", ".spend("))


# ---- the shops ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url,name", [
    ("https://www.popmart.com/gb/products/1", "Pop Mart"), ("https://www.shopto.net/en/x", "ShopTo"), ("https://www.blacklibrary.com/x", "Warhammer"), ("https://www.games-workshop.com/en-GB/x", "Warhammer"),
    ("https://www.goldsborobooks.com/x", "Goldsboro Books"), ("https://thebrokenbinding.co.uk/x", "The Broken Binding"), ("https://illumicrate.com/x", "Illumicrate"), ("https://www.fairyloot.com/x", "FairyLoot"),
    ("https://www.foliosociety.com/uk/x", "The Folio Society"), ("https://www.roughtrade.com/en-gb/x", "Rough Trade"), ("https://www.banquetrecords.com/x", "Banquet Records"),
    ("https://ninjakitchen.co.uk/x", "SharkNinja"), ("https://www.sharkclean.co.uk/x", "SharkNinja"), ("https://sharkninja.co.uk/x", "SharkNinja"), ("https://www.thefragranceshop.co.uk/x", "The Fragrance Shop"),
    ("https://elementgames.co.uk/x", "Element Games"), ("https://www.waylandgames.co.uk/x", "Wayland Games"),
    # look-alikes are shown by their address, and prove nothing
    ("https://popmart.com.deals.example/x", ""), ("https://mypopmart.com/x", ""), ("https://popmart-uk.shop/x", ""), ("https://www.brokenbinding.com/x", ""), ("https://warhammer.com-sale.net/x", ""),
    ("https://shopto.com/x", ""), ("https://roughtrade.co/x", ""), ("https://illumicrate.store/x", "")])
def test_known_by_their_exact_address(url, name):
    assert known_shop(url) == name


def test_two_addresses_of_one_company_are_one_shop(app):
    """A price needs two *other* shops. Games Workshop's three addresses must not be three."""
    history, title = app.state.price_history, "Warhammer 40,000 Leviathan Box"
    for n, url in enumerate(("https://www.warhammer.com/a", "https://www.games-workshop.com/a", "https://www.blacklibrary.com/a")):
        history.observe(url, title, known_shop(url), 150.0 + n, None)
    assert [a["shop"] for a in history.asks(title, "Element Games")] == ["Warhammer"] and not history.asks(title, "Warhammer")
    history.observe("https://popmart-uk.shop/a", title, "popmart-uk.shop", 90.0, None)  # a stranger is no proof
    assert [a["shop"] for a in history.asks(title, "Element Games")] == ["Warhammer"]


def test_no_marketplace_and_no_name_by_mistake():
    assert not {"ebay", "etsy", "vinted", "depop", "discogs", "abebooks", "onbuy", "stockx", "facebook", "gumtree", "cardmarket"} & {part for host in _KNOWN for part in host.split(".")}
    assert is_known_name("Pop Mart UK") and is_known_name("The Broken Binding") and not is_known_name("Pop Marts Outlet")


def test_everybody_hears_of_it_once(app, launch, monkeypatch):  # noqa: F811
    told = heard(app, monkeypatch)
    with app.state.session_factory() as db:
        db.add(User(email="second@example.com", password_hash="x"))
        db.commit()
    launch([], FOR_SALE[0])
    assert sorted(h.user_id for h in told)[0] == 1 and len(told) == 2 and len(app.state.worker_pool.new_release._limited) == 1


def test_one_persons_failing_alert_does_not_cost_the_others_theirs(app, launch, monkeypatch):  # noqa: F811
    told, release = heard(app, monkeypatch), app.state.worker_pool.new_release
    with app.state.session_factory() as db:
        db.add_all([User(email=f"{n}@example.com", password_hash="x") for n in ("second", "third")])
        db.commit()
    real, asked = release.notify, []

    async def flaky(hit):
        asked.append(hit.user_id)
        if len(asked) == 2:
            raise RuntimeError("database is locked")
        return await real(hit)

    monkeypatch.setattr(release, "notify", flaky)
    launch([], FOR_SALE[0])
    assert len(asked) == 3 and [h.user_id for h in told] == [asked[0], asked[2]]
    assert len(json.loads(release.path.read_text())) == 1  # and it is known after a restart that it was told
