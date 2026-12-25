"""Four free fixes to where the paid eBay searches go and what they are used for (user, 23 Dec, evening).

1. A LEGO accessory is never valued as the set. 2. The maker's name is part of a House of Fraser search. 3. No paid searches
for restock-oos-monitor, nor for old posts at a restart. 4. The day's searches last the day, and proven channels never wait.
"""

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models import BacklogLead, BlockedPost, Deal, SeenLead, SoldComp, WatchItem
from app.schemas import BundleItem, EmbedFieldPayload, EmbedPayload, IngestPayload, NormalizedLead, SoldCompItem
from app.services import ebay_uk, fast_price, lego
from app.services.card_box import is_release_box
from app.services.compsapi import CompsApi
from app.services.market_check import MarketCheck
from app.services.monitor_embed import brand_of, branded_title, is_unbranded, names_brand, post_brand
from app.services.normalizer import flatten_payload, is_clothing_post, is_footwear_post
from app.services.product_key import product_key
from app.services.product_memory import post_title
from app.services.reprice import recheck_brandless, recheck_brandless_once
from app.services.search_guard import OVER_CAP, RESERVED, WEEKLY_CHECK, SearchGuard
from app.services.shop_list import SHOPS, shop_channel
from test_lego_number import _analysis, _comp

KIT = "Kyglaring LED Light Kit for Lego Icons Ghostbusters Ecto-1 Building Set, Creator Expert Lighting Accessories - Designed for Lego 10274"
KIT_URL = "https://www.amazon.co.uk/dp/B08R5TB4XQ"
CAR = [_comp(p, "LEGO Icons Ghostbusters ECTO-1 10274 New Sealed") for p in (199, 202, 205)]
KITS = [_comp(p, "Kyglaring LED light kit for LEGO 10274 Ghostbusters ECTO-1") for p in (60, 62, 61)]
OOS = "⚡┇restock-oos-monitor"


# ------------------------------------------------------------------------------- 1. an accessory is not the set
@pytest.mark.parametrize("title", [
    KIT, "Shining Blocks LED Lighting Kit for Lego Creator 10274 Ghostbusters ECTO-1", "LEGO 10274 ECTO-1 Light Kit", "Light Kit For Lego 10316",
    "Bricklight (SET NOT INCLUDED) Led Light kit for LEGO 10274", "Large Display Case for Lego 41164 10274 42125 75956 75337,22x12x10in Clear Acrylic",
    "BRIKSMAX Led Lighting Kit for Bugatti Chiron - Compatible with Lego 42083 Building Blocks Model - Not Include The Lego Set",
    "Lego 75192 Millennium Falcon Acrylic Display Case", "LEGO 75192 UCS Millennium Falcon Vertical Display Stand", "Lego Titanic 10294 Sticker Sheet",
    "Wall Mount Bracket for LEGO 75192", "Vertical Stand compatible Lego Millennium Falcon 75192", "Dust Cover for the LEGO Titanic 10294",
    "LEGO Harry Potter & Hogwarts 76419 Display Case", "LocoLee RC LED Light for LEGO 42143 Ferrari Daytona SP3 (Lights Only, Not Include Building Set)",
    "Light My Bricks 1.0 LED Light Kit LEGO 10316 Rivendell Twisted Wire Version", "Williams Racing FW14B Livery Sticker Set for LEGO 10353",
    # found by the review: these were still valued as the set
    "Light My Bricks: LEGO 10274 Ghostbusters ECTO-1 Lights", "LEGO 10274 Ghostbusters ECTO-1 Stickers", "Stand for Ghostbusters ECTO-1 LEGO 10274",
    "Game of Bricks LEGO 10294 Titanic Lights", "BriksMax Lighting LEGO Concorde 10318", "LEGO 75313 AT-AT LED Upgrade Kit", "LEGO 75313 AT-AT Lightkit",
    "Toybricks Replacement Sticker LEGO 42143", "Power Functions Motor Upgrade Kit LEGO 42083 Bugatti Chiron RC", "LEGO 76178 Daily Bugle Replacement Parts",
    "Eiffel Tower 10307 LEGO Compatible 10001 Pieces", "Custom Building Blocks Eiffel Tower Alternative to LEGO 10307", "LED Light Kit for Legos Titanic 10294",
    "Motor and Remote Upgrade for Bugatti Chiron LEGO 42083", "Turntable for Eiffel Tower LEGO 10307", "LEGO 42154 Ford GT Metal Display Rack",
    # and by the second review
    "LEGO 76419 Hogwarts Castle - LED Light Kit USB Powered", "LEGO 10497 Galaxy Explorer - LED Light Kit with Remote Control",
    "LEGO 10274 ECTO-1, Light Kit Remote Control Version", "LEGO 10294 Titanic - Dust Cover Clear Plastic 140cm", "LEGO 10497 Galaxy Explorer - Showcase Clear Large",
    "LEGO Technic 42115 Lamborghini Sian - Wall Mount Steel Bracket", "LEGO 10497 Galaxy Explorer | Display Case Clear Large 40cm",
    "LEGO 10497 Galaxy Explorer | Light Kit with remote", "LEGO Clone Building Blocks 10307 Eiffel Tower",
])
def test_things_made_for_a_set(title):
    assert lego.is_accessory(title) and product_key(title) == ""


@pytest.mark.parametrize("title", [
    "LEGO Jurassic World Dinosaur Fossils: T. rex Skull 76964 Model Kit with Display Stand and Nameplate, Gift for LEGO Fans",
    "LEGO 21348 Ideas Dungeons & Dragons: Red Dragon's Tale Set, Build and Display Model for Adults",
    "LEGO Star Wars TIE Interceptor 75382 Model Kit, Collectible Display Stand and Pilot Minifigure",
    "LEGO Super Mario 71407 Cat Peach Suit Expansion Set, Compatible with LEGO Mario Starter Course (Starter set not included)",
    "Building Set for LEGO Star Wars Fans: LEGO 75375 Millennium Falcon", "LEGO Friends 42620 Family Houses with Light Brick",
    "LEGO Technic Batmobile Tumbler - Remote Control - Working Steering & Lights 42239", "LEGO City 60423 Downtown Streetcar (batteries not included)",
    "LEGO Speed Champions 76934 Ferrari F40 with 2 Sticker Sheets, 318 Pieces", "LEGO F1 Display Truck with Audi F1 Race Car 60493",
    "LEGO Friends Ice Cream & Balloon Stand Toy 42692", "LEGO Ninjago Ninja Character Display 15th Anniversary 71866",
    "LEGO Pokémon Iconic Trainer Moments Poké Ball 72154 Set for Adults, Display Model Kit, Pikachu & Eevee Figures, 2386 pieces",
    "LEGO City Stunt Show Arena 60295 with 2 Monster Trucks & Display Case", "Expansion Set for LEGO Super Mario: LEGO 71409 Big Spike's Cloudtop Challenge",
    "LEGO Minifigures Series 27 71048 Display Box of 36", "LEGO DOTS 41803 Bag Tags Mega Pack, Sticker Set", "LEGO City 60205 Tracks 20 Piece Expansion (train set not included)",
    "LEGO Speed Champions 77251 McLaren F1 with F1 Decals", "LEGO Star Wars 75192 Millennium Falcon + FREE LED Light Kit", "LEGO Technic 8293 Power Functions Motor Set",
    "LEGO Ideas 21335 Motorised Lighthouse Set, LED Light and Rotating Lens", "LEGO Classic Bricks and Lights 11009 Building Set",
    "LEGO Star Wars Invisible Hand 75377 - Display Stand - Fan Gift", "LEGO Technic Mercedes-AMG F1 W14 42171 Set, Pull-Back Motor, Livery Stickers",
    "LEGO Art 31208 Hokusai The Great Wave Wall Art, 3D Wall Hanging Set", "Govee LED Strip Light Kit 10m", "Pokemon Acrylic Display Case",
    # refused until the second review
    "LEGO Clone Commander Cody Helmet 75350", "LEGO® Clone Trooper™ Troop Carrier 75447", "LEGO Clone Captain Rex Helmet 75349",
    "LEGO 31205 ART Jim Lee Batman Collection Wall Decor Poster with Joker or Harley Quinn", "LEGO Star Wars Tantive IV 75376 (Display Stand & Nameplate)",
    "LEGO Star Wars Invisible Hand 75377 | Collectible Starship Model | Display Stand | Gift for Adults",
    "LEGO Icons Star Trek U.S.S. Enterprise 10356 on Angled Stand with 9 Minifigures",
])
def test_real_sets_and_other_goods_are_left_alone(title):
    assert not lego.is_accessory(title)


def kit_payload(title=KIT, price="£67.85"):
    return {"guild_name": "G", "channel_name": "50-percent-off-deals", "channel_id": "7", "timestamp": "2026-12-23T12:00:00Z",
            "embeds": [{"title": title, "url": KIT_URL, "fields": [{"name": "Current Price", "value": price}, {"name": "Was", "value": "~~£140.00~~"}]}]}


def test_a_light_kit_is_turned_away_before_anything_is_spent_on_it(app, client, monkeypatch):
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: pytest.fail("must not be priced"))
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: True)
    reply = client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=kit_payload()).json()
    assert (reply["status"], reply["reason"]) == ("ignored", "lego_accessory")
    with app.state.session_factory() as db:
        assert db.query(BlockedPost).one().reason == "lego_accessory"  # the daily check can see it


def lead_of(title, url=KIT_URL, price=67.85, channel="x", footer=""):
    text = f"[Embed 1]\nTitle: {title}\nURL: {url}\nCurrent Price: £{price}" + footer
    return NormalizedLead(guild_name="G", channel_name=channel, channel_id="1", unified_text=text, urls=[url], item_fingerprint="k",
                          dedup_hash=f"{title}{price}"[:64], timestamp="")


@pytest.fixture()
def lane(app, monkeypatch):
    """The fast lane with a paid account; ``lane.asked`` is every search it made."""
    lane = SimpleNamespace(asked=[], sales=CAR, pool=app.state.worker_pool)
    app.state.settings.deal_ai_enabled, app.state.settings.fast_price_enabled = False, True
    lane.pool.settings = lane.pool.fast_price.settings = app.state.claude_backlog.settings = app.state.settings

    async def fetch(query, **_):
        lane.asked.append(query)
        return list(lane.sales), True

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", fetch)
    monkeypatch.setattr(ebay_uk, "COMPSAPI", SimpleNamespace(
        has_spare=lambda **_: True, spare=lambda **_: 50, left_today=lambda: 100, on_pace=lambda: 50, day_total=lambda: 136, paid_plan=True))
    return lane


def test_the_fast_lane_values_the_set_but_not_its_light_kit(lane):
    assert asyncio.run(lane.pool.process_lead(lead_of(KIT))) is None and lane.asked == []
    deal = asyncio.run(lane.pool.process_lead(lead_of("LEGO Icons Ghostbusters ECTO-1 10274", price=120)))
    assert lane.asked == ["lego 10274"] and deal.avg_sold_price_gbp > 190


@pytest.mark.parametrize("text", [
    "£219.99 for LEGO Technic Ferrari Daytona SP3 42143 at Amazon\nhttps://www.amazon.co.uk/dp/B09QFVGQ5R",
    "Great price for LEGO Marvel Daily Bugle 76178, £199.99", "40% off for LEGO Art 31208 Great Wave, now £51",
    "LEGO Star Wars Millennium Falcon 75375 £45.99 at Amazon\nDisplay stand included",
    "LEGO 10294 Titanic £450, will need a display case for this one!",
    "Title: LEGO Star Wars Millennium Falcon 75375\n£40.00 at Smyths. Comps are sealed sets only; light kits and display cases left out.",
])
def test_a_typed_post_about_a_real_set_is_kept(text):
    assert not lego.post_is_accessory(text)


@pytest.mark.parametrize("text", [
    "Light kit for LEGO 10274 £55", "£20 vase for LEGO Botanical flowers 10280", "Bargain! Compatible with LEGO 10294 Titanic, 9090 pieces £60",
    "Title: LEGO Ghostbusters ECTO-1 Deal\nDescription: LED light kit for LEGO 10274 Ghostbusters ECTO-1",
    "Title: LEGO Ghostbusters ECTO-1 10274\nDescription: remote control lights. LEGO set is not included",
])
def test_an_accessory_is_seen_in_typed_posts_and_descriptions_too(text):
    assert lego.post_is_accessory(text)


def test_a_title_that_might_be_an_accessorys_is_not_alerted_at_the_sets_price(lane):
    """No list of words is complete. "LEGO 10274 ... Stand" at a third of what the set sells for waits for the hourly check."""
    stand, shop = "LEGO 10274 Ghostbusters ECTO-1 Stand", "https://www.argos.co.uk/product/1"
    lead = lead_of(stand, price=70)
    assert asyncio.run(lane.pool.process_lead(lead)) is None
    assert lead.not_priced == "lego_maybe_accessory" and not lead.no_profit
    assert asyncio.run(lane.pool.process_lead(lead_of(stand, price=120))) is not None  # at a normal price for the set it is the set
    assert asyncio.run(lane.pool.process_lead(lead_of("LEGO 10274 Ghostbusters ECTO-1 with Stand", price=71))) is not None
    assert not lego.may_be_accessory(stand, shop)  # Argos sells sets, not other firms' stands
    assert lego.may_be_accessory("LEGO 42172 McLaren P1 Chrome Wheel Set") and lego.may_be_accessory("LEGO 10318 Concorde Ceiling Hanging Kit")
    assert not lego.may_be_accessory("LEGO Star Wars Clone Shock Trooper Mech 75448")


def test_a_doubtful_title_does_not_borrow_the_sets_saved_price(app):
    title = "LEGO Icons Ghostbusters ECTO-1 10274"
    stored(app, "set", title, f"Title: {title}", [(202, title)] * 3, brand="LEGO")
    memory = app.state.worker_pool.product_memory
    assert memory.knows(f"Title: {title}") and not memory.knows(f"Title: {title} Stand")
    falcon = "LEGO Star Wars Millennium Falcon 75375"
    stored(app, "frame", f"{falcon} Frame", f"Title: {falcon} Frame", [(25, "frame")] * 3, brand="LEGO", avg_sold_price_gbp=25)
    assert not memory.knows(f"Title: {falcon}")  # nor does the set take the price Claude found for its frame


def test_a_light_kit_is_never_valued_as_the_set_whoever_values_it():
    post = f"Title: {KIT}\nURL: {KIT_URL}"
    wrong, rt = _analysis("LEGO Ghostbusters ECTO-1 10274", "10274", CAR, 202, buy=67.85)  # the valuer dropped "light kit" from the name
    assert wrong.roi.qualified
    wrong = lego.enforce(wrong, rt, post, [KIT_URL])
    assert not wrong.roi.qualified and wrong.roi.disqualification_reason == lego.ACCESSORY and wrong.research.comps == []
    photo, rt = _analysis("LED Light Kit for LEGO 10274", "10274", CAR + KITS, 202, buy=20)
    photo = lego.enforce(photo, rt)
    assert not photo.roi.qualified and photo.research.avg_sold_price_gbp == 0  # nor on whatever other accessories sold for
    item = BundleItem(name="Light Kit for LEGO 10274", brand="LEGO", est_price_gbp=202, comps=list(CAR))
    lego.check_bundle_item(item)
    assert item.est_price_gbp == 0
    assert lego.set_query("led light kit for lego 10274") == ("led light kit for lego 10274", "")


def test_a_light_kit_is_no_sighting_of_a_set_on_the_watchlist(app):
    with app.state.session_factory() as db:
        for term in ("10274", "lego light kit"):
            db.add(WatchItem(user_id=1, kind="sku" if term.isdigit() else "keyword", term=term, target_price_gbp=150))
        db.commit()
    app.state.watchlist.invalidate()

    def hits(title):
        return [h.term for h in app.state.watchlist.check(f"Title: {title}\nURL: {KIT_URL}\nPrice: £67.85", [KIT_URL])]

    assert hits(KIT) == ["lego light kit"] and hits("LEGO Ghostbusters ECTO-1 10274") == ["10274"]


def stored(app, deal_id, title, raw, sales=(), **kw):
    row = dict(id=deal_id, title=title, raw_text=raw, qualified=True, buy_price_gbp=55, avg_sold_price_gbp=202, net_profit_gbp=116, net_roi_pct=200,
               fee_pct_used=0, fee_amount_gbp=0, shipping_gbp=4, price_basis="verified", status="new")
    with app.state.session_factory() as db:
        deal = Deal(**{**row, **kw})
        deal.comps = [SoldComp(marketplace="eBay UK", price_gbp=p, title=t, url=f"https://www.ebay.co.uk/itm/12345678901{i}") for i, (p, t) in enumerate(sales)]
        db.add(deal)
        db.commit()


def test_a_stored_light_kit_priced_as_the_set_is_corrected(app):
    car = "LEGO Icons Ghostbusters ECTO-1 10274"
    stored(app, "kit", KIT, f"Title: {KIT}", [(202, "LEGO ECTO-1 10274")] * 3, brand="LEGO")
    stored(app, "car", car, f"Title: {car}", [(202, "LEGO ECTO-1 10274")] * 3, brand="LEGO")
    assert lego.recheck_stored(app.state.session_factory) == {"checked": 2, "unproven": 1}
    with app.state.session_factory() as db:
        assert not db.get(Deal, "kit").qualified and db.get(Deal, "car").qualified
        assert db.get(Deal, "kit").disqualification_reason == lego.ACCESSORY


# ------------------------------------------------------------------------------------ 2. the maker in the search
POLO, POLO_URL = "Men's Polo Short Sleeve Polo Shirt", "https://www.houseoffraser.co.uk/brand/aquascutum/polo-short-sleeve-polo-shirt-542345"


def frasers(title=POLO, author="Aquascutum", url=POLO_URL, price="£20.00", footer="House of Resell In-House"):
    return IngestPayload(guild_name="HOR", channel_name="🏷️┇frasers-discount", channel_id="5", timestamp="2026-12-23T12:00:00Z", embeds=[EmbedPayload(
        author_name=author, title=title, url=url, footer_text=footer, fields=[EmbedFieldPayload(name="Current Price", value=price)])])


def test_the_maker_joins_the_title_of_an_in_house_post():
    text, _ = flatten_payload(frasers())
    assert post_title(text) == f"Aquascutum {POLO}" and post_brand(text) == "Aquascutum"
    assert post_title(flatten_payload(frasers("Off-White Diag T-Shirt", "Off White"))[0]) == "Off-White Diag T-Shirt"
    # elsewhere the author is the shop or the monitor itself
    for author in ("Amazon Deals", "Magic Madhouse UK V2", "https://www.johnlewis.com"):
        assert post_title(flatten_payload(frasers(author=author, footer="Neptun Monitors"))[0]) == POLO


@pytest.mark.parametrize("author,brand", [
    ("Fear Of God Essentials", "Fear Of God Essentials"), ("NN.07", "NN.07"), ("A.EMERY", "A.EMERY"), ("AC/DC", "AC/DC"), ("Drôle de Monsieur", "Drôle de Monsieur"),
    ("The Card Vault | https://thecardvault.co.uk/", ""), ("booghe.co.uk", ""), ("House of Fraser", ""), ("Unbranded", ""), ("N/A", ""), ("", ""),
    ("Dungeons & Dragons: Honor Among Thieves And More", ""),
])
def test_which_authors_are_makers(author, brand):
    assert brand_of(author) == brand


def test_when_a_title_already_names_the_maker():
    assert all(names_brand(*x) for x in (("Offwhite Tee", "Off-White"), ("Pokemon ETB", "Pokémon"), ("Mens Levis 501", "Levi's"), ("LEGO Friends 42675", "LEGO")))
    assert not any(names_brand(*x) for x in (("Embossed Summer Bag", "Boss"), ("Elegant Gown", "Gant"), ("Drawstring Bag", "Ring"), ("Summer Trousers", "MM")))
    assert branded_title("Wool Trousers", "MM") == "MM Wool Trousers"
    in_house = "[Embed 1]\nAuthor: {}\nTitle: Pet Gate\nFooter: House of Resell In-House"
    assert is_unbranded(in_house.format("Unbranded")) and not is_unbranded(in_house.format("Habitat"))


def test_the_search_and_the_sales_must_name_the_maker(lane):
    lane.sales = [_comp(p, "Ralph Lauren Mens Polo Short Sleeve Polo Shirt Navy L") for p in (60, 62, 64)]
    text, urls = flatten_payload(frasers())
    lead = NormalizedLead(guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls, item_fingerprint="f",
                          dedup_hash="f", timestamp="")
    assert asyncio.run(lane.pool.process_lead(lead)) is None  # another maker's sales prove nothing
    assert lane.asked and all(q.startswith("aquascutum ") for q in lane.asked)
    lane.sales = [_comp(p, "Aquascutum Mens Polo Short Sleeve Polo Shirt Navy L BNWT") for p in (60, 62, 64)]
    lane.pool.fast_price.guard = None
    deal = asyncio.run(lane.pool.process_lead(lead.model_copy(update={"dedup_hash": "g", "not_priced": "", "no_profit": False})))
    assert deal.title == f"Aquascutum {POLO}" and deal.qualified


@pytest.mark.parametrize("maker,title,theirs,others,start", [
    ("On", "Performance Long Sleeve Running Top", "On Performance Long Sleeve Running Top Mens L", "Nike Performance Long Sleeve Running Top BNWT", "on performance"),
    ("A.P.C.", "Cotton Logo Sweatshirt", "APC Cotton Logo Sweatshirt M", "Carhartt WIP Cotton Logo Sweatshirt", "apc cotton"),
    ("Drôle de Monsieur", "Cotton Slogan Baseball Cap", "Drole de Monsieur Cotton Slogan Baseball Cap Black", "Cotton Slogan Baseball Cap", "drole de monsieur"),
    ("NN.07", "Clive Waffle Knit Sweatshirt", "NN07 Clive Waffle Knit Sweatshirt Navy", "Clive Waffle Knit Sweatshirt Navy", "nn07 clive"),
])
def test_makers_with_everyday_or_odd_names_count_too(lane, maker, title, theirs, others, start):
    text, urls = flatten_payload(frasers(title, maker))
    lane.pool.fast_price.guard = None  # it would remember the first answer

    def check(sales):
        lane.sales, lane.asked[:] = [_comp(p, sales) for p in (60, 62, 64)], []
        return asyncio.run(lane.pool.process_lead(NormalizedLead(
            guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls, item_fingerprint="f", dedup_hash=sales[:60], timestamp="")))

    assert check(others) is None and all(q.startswith(start) for q in lane.asked)
    assert check(theirs).qualified


@pytest.mark.parametrize("maker,title,sale", [
    ("Nintendo", "Mario Kart World Switch 2 Game", "Mario Kart World Nintendo Switch 2 Game Sealed"), ("Nintendo", "Pokemon Legends Z-A Switch 2", "Pokemon Legends Z-A Switch 2 New Sealed"),
    ("Games Workshop", "Warhammer 40k Space Marines Battleforce", "Warhammer 40k Space Marines Battleforce New"),  # an ordinary box at full price is not searched for
    ("Wizards of the Coast", "Magic The Gathering Final Fantasy Play Booster Box", "Magic The Gathering Final Fantasy Play Booster Box Sealed"),
    ("The North Face", "Men's Denali Fleece Jacket", "North Face Mens Denali Fleece Jacket Black L BNWT"),
    ("Jack And Jones", "Slim Glenn Stretch Jeans", "Jack & Jones Mens Slim Glenn Stretch Jeans"),
])
def test_makers_nobody_writes_out_in_full(lane, maker, title, sale):
    """The second review: Nintendo's name was glued onto titles no seller writes it in, so good posts found no sales."""
    text, urls = flatten_payload(frasers(title, maker))
    lane.sales, lane.pool.fast_price.guard = [_comp(p, sale) for p in (60, 62, 64)], None
    deal = asyncio.run(lane.pool.process_lead(NormalizedLead(guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls,
                                                             item_fingerprint="f", dedup_hash="n", timestamp="")))
    assert deal.qualified and len(lane.asked) == 1 and "the" not in lane.asked[0].split()[:1]


def test_another_firms_product_for_a_console_still_needs_its_maker():
    assert branded_title("PS5 Twin Docking Station", "Venom") == "Venom PS5 Twin Docking Station"
    assert branded_title("PlayStation VR2 PC Adaptor", "Sony") == "PlayStation VR2 PC Adaptor"
    assert not names_brand("Double Row Pearl Bracelet Swarovski", "The Row") and names_brand("TheNorthFace Mens Denali", "The North Face")


def test_the_second_search_is_never_only_the_makers_name(lane):
    text, urls = flatten_payload(frasers("Leather Madison Tote Bag Large", "Kate Spade New York"))
    lane.sales, lane.pool.fast_price.guard = [], None
    asyncio.run(lane.pool.process_lead(NormalizedLead(guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls,
                                                      item_fingerprint="f", dedup_hash="n", timestamp="")))
    assert lane.asked[1] == "kate spade new york leather madison"


def test_the_makers_words_do_not_make_up_for_a_name_that_says_nothing(lane):
    text, urls = flatten_payload(frasers("Ribbed Scarf", "Paul & Shark", price="£25.00"))
    lead = NormalizedLead(guild_name="HOR", channel_name="frasers-discount", channel_id="5", unified_text=text, urls=urls, item_fingerprint="f", dedup_hash="f", timestamp="")
    assert asyncio.run(lane.pool.process_lead(lead)) is None and lane.asked == [] and lead.not_priced == "not_priced_unclear_post"


def test_the_makers_name_does_not_make_it_clothes_or_shoes():
    def text(title, maker):
        return flatten_payload(frasers(title, maker))[0]

    assert not is_clothing_post(text("Leather Card Wallet", "Polo Ralph Lauren"), []) and is_clothing_post(text("Slim Fit Polo Shirt", "Polo Ralph Lauren"), [])
    assert not is_footwear_post(text("Classic Backpack", "Vans"), []) and is_footwear_post(text("Old Skool Trainers", "Vans"), [])
    assert not is_footwear_post(text("Classic Logo Hoodie", "Vans"), []) and not is_footwear_post(text("Superstar Track Top", "adidas Originals"), [])
    assert is_footwear_post(text("All Star High Top", "Converse"), [])


def test_an_in_house_post_that_names_a_known_product_needs_no_author_line():
    post = "[Embed 1]\nTitle: {}\nURL: https://www.waitrose.com/1\nPrice: £49.99\nFooter: House of Resell In-House"
    assert not is_unbranded(post.format("Pokemon TCG: Perfect Order Elite Trainer Box")) and is_unbranded(post.format("Pet Gate"))
    for title in ("Limited Edition Quilted Puffer Jacket Mens", "Exclusive Oak Pet Gate", "Tummy Control One Piece Swimsuit", "Dimmable LED Light Switch 2 Gang",
                  "Panini Press Sandwich Toaster", "Racing Wheel and Pedals for Xbox"):
        assert is_unbranded(post.format(title)), title
    assert not is_unbranded(post.format("Xbox Series X 1TB Console"))


def test_memory_tells_a_makers_products_and_other_makers_apart(app):
    def post(maker, title):
        return flatten_payload(frasers(title, maker))[0]

    keystone, puffer = "Gold-Plated Jade, Malachite and Pavé Crystal Keystone Bracelet", "Womens 2 Zip Bubble Hooded Long Sleeve Short Puffer Jacket"
    stored(app, "k", f"Eddie Borgo {keystone}", post("Eddie Borgo", keystone), [(310, "x")] * 3, avg_sold_price_gbp=310)
    stored(app, "m", f"Moncler {puffer}", f"Title: Moncler {puffer}", [(400, "x")] * 3, avg_sold_price_gbp=400)
    memory = app.state.worker_pool.product_memory
    assert memory.knows(post("Eddie Borgo", keystone)) and not memory.knows(post("Eddie Borgo", keystone.replace("Keystone", "Lenox")))
    assert memory.knows(post("Moncler", puffer)) and not memory.knows(post("SoulCal", puffer))


def test_deals_priced_on_any_makers_sales_are_corrected_and_never_reused(app):
    jacket, in_house = "Men's Long Sleeve Medium Puffer Jacket", "\nURL: https://www.houseoffraser.co.uk/x\nPrice: £30\nFooter: House of Resell In-House"
    raw, quick = f"[Embed 1]\nAuthor: Cape Heights\nTitle: {jacket}{in_house}", dict(model_used="eBay UK sold listings (fast check, no AI)")
    stored(app, "any", jacket, raw, [(80, "Mens North Face puffer jacket"), (82, "Mens long sleeve puffer Cape Heights"), (84, "Puffer jacket")], avg_sold_price_gbp=82, **quick)
    stored(app, "own", "Women's Boston Puffer Jacket", raw.replace(jacket, "Women's Boston Puffer Jacket"),
           [(p, "Cape Heights Womens Boston Puffer Jacket") for p in (80, 82)], avg_sold_price_gbp=81, **quick)
    stored(app, "claude", f"Cape Heights {jacket} M", raw, [(80, "x")], avg_sold_price_gbp=82)
    stored(app, "read", "Mens Medium Puffer", raw, [(80, "Puffer")], avg_sold_price_gbp=82, model_used="Claude (hourly check)")  # its own wording
    pans = "Tefal Ingenio L3989502 Pan Set"  # the model number says what it is
    stored(app, "pans", pans, raw.replace("Cape Heights", "Groupe SEB").replace(jacket, pans), [(80, pans)] * 3, avg_sold_price_gbp=82, **quick)
    stored(app, "bought", jacket, raw, [(80, "Puffer")], avg_sold_price_gbp=82, status="bought", **quick)
    memory, new_post = app.state.worker_pool.product_memory, raw.replace(f"Title: {jacket}", f"Title: Cape Heights {jacket}")
    with app.state.session_factory() as db:
        db.get(Deal, "claude").status = "passed"
        db.commit()
    assert not memory.knows(new_post) and not memory.knows(raw)
    assert recheck_brandless(app.state.session_factory) == {"checked": 2, "unproven": 1}
    assert recheck_brandless(app.state.session_factory) == {"checked": 0, "unproven": 0}
    with app.state.session_factory() as db:
        assert not db.get(Deal, "any").qualified and "Only 1 of the 3 sold listings" in db.get(Deal, "any").disqualification_reason
        assert db.get(Deal, "own").qualified and db.get(Deal, "own").title == "Cape Heights Women's Boston Puffer Jacket"
        assert db.get(Deal, "read").qualified and db.get(Deal, "bought").qualified
        assert db.get(Deal, "pans").qualified
        db.get(Deal, "claude").status = "new"
        db.commit()
    assert memory.knows(new_post)  # the one that did name the maker is still good


# ------------------------------------------------------------------------ 3. nothing paid for restock-oos-monitor
def test_the_channel_that_never_wins_gets_no_paid_search_of_any_kind(app, lane, monkeypatch):
    guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: True)
    lane.pool.fast_price.guard = guard
    lead = lead_of("Sony WH-1000XM5 Wireless Headphones Black Limited Edition", price=150, channel=OOS)
    assert asyncio.run(lane.pool.process_lead(lead)) is None and lane.asked == [] and lead.not_priced == OVER_CAP
    with app.state.session_factory() as db:
        assert db.query(BacklogLead).count() == 1  # the free hourly check still looks at it
    check = MarketCheck(ebay_uk.COMPSAPI, app.state.settings, app.state.session_factory)
    check.guard = guard
    deal = Deal(qualified=True, channel_name=OOS, title="Sony WH-1000XM5", avg_sold_price_gbp=200)
    assert not check._due(deal)
    deal.channel_name = "pokemon-aio-scraper"
    monkeypatch.setattr(ebay_uk.COMPSAPI, "paused", False, raising=False)
    assert check._due(deal)


def test_not_even_when_the_paid_plan_lapses(app, lane):
    ebay_uk.COMPSAPI.paid_plan = False
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: True)
    assert asyncio.run(lane.pool.process_lead(lead_of("Sony Wireless Headphones Black Limited Edition", price=150, channel=OOS))) is None and lane.asked == []


def test_the_correction_runs_once(app):
    assert recheck_brandless_once(app.state.session_factory, app.state.settings) == {"checked": 0, "unproven": 0}
    raw = "[Embed 1]\nAuthor: Boss\nTitle: Puffer Jacket Medium\nFooter: House of Resell In-House"
    stored(app, "later", "Puffer Jacket Medium", raw, [(80, "x")], model_used="eBay UK sold listings")
    assert recheck_brandless_once(app.state.session_factory, app.state.settings)["checked"] == 0
    with app.state.session_factory() as db:
        assert db.get(Deal, "later").qualified


def test_its_known_winners_still_alert(app, lane):
    app.state.worker_pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)
    title = "Pokemon Prismatic Evolutions Elite Trainer Box"
    stored(app, "won", title, f"Title: {title}", [(120, title)] * 3, avg_sold_price_gbp=120, guild_name="G", channel_name="pokemon", buy_url="https://a.co.uk/1")
    deal = asyncio.run(lane.pool.process_lead(lead_of(title, "https://www.argos.co.uk/product/1", 50, OOS)))
    assert deal is not None and deal.qualified and lane.asked == []


# ---------------------------------------------------------------------------------------- 4. searches last the day
@pytest.fixture()
def day(app, monkeypatch, tmp_path):
    """A paid account with 136 searches a day, its guard, and a clock both follow."""
    clock = SimpleNamespace(now=datetime(2026, 12, 24, tzinfo=timezone.utc))
    settings = app.state.settings.model_copy(update={"compsapi_key": "k", "version_file_path": str(tmp_path / "d" / "v.txt")})
    api = CompsApi(settings, now=lambda: clock.now)
    api._save({**api._load(), "paid": True, "quota": 136 * 29, "used": 0})
    api._save(api._load())
    monkeypatch.setattr(ebay_uk, "COMPSAPI", api)
    guard = SearchGuard(settings, app.state.session_factory, lambda name: "proven" in name, lambda: clock.now.timestamp())
    api.set_aside, api.spare_used, api.shops_now = guard.set_aside, guard.spare_used, guard.shops_now

    def search(channel, title, **kw):
        why = guard.spend(channel, title, **kw)
        if not why:
            data = api._load()
            data["used"], data["today"] = data["used"] + 1, data["today"] + 1
            api._save(data)
        return why

    return SimpleNamespace(clock=clock, api=api, guard=guard, search=search)


PLAIN, HYPED, BOX = "Brabantia Cordless Kettle Matt Black", "Nintendo Switch 2 Mario Kart World", "2026 Topps Chrome Marvel Studios Hobby Box"


def test_a_busy_day_still_has_searches_in_the_evening(day):
    assert day.api.day_total() == 136
    done, refused = Counter(), Counter()
    for minute in range(0, 24 * 60, 5):
        day.clock.now = datetime(2026, 12, 24, tzinfo=timezone.utc) + timedelta(minutes=minute)
        hour = day.clock.now.hour
        for i in range(2):  # far more posts than searches, from many channels
            for channel, title in ((f"weak-{minute % 50}-{i}", PLAIN), (f"hype-{minute % 50}-{i}", HYPED)):
                (refused if day.search(channel, title) else done)[(channel[:4], hour)] += 1
        if minute % 60 == 30:
            assert day.search("proven-1", PLAIN) == ""  # one an hour, all day: never kept waiting
    weak, hyped = ([done[(kind, h)] for h in range(24)] for kind in ("weak", "hype"))
    assert sum(weak) >= 20 and sum(hyped) >= 45
    # it used to be over by 11:00
    assert sum(hyped[12:]) >= 25 and sum(hyped[16:22]) >= 10 and all(sum(hyped[h:h + 3]) for h in range(0, 24, 3)) and sum(weak[12:])
    assert day.api.left_today() >= day.guard.settings.search_keep_for_boxes


def test_proven_channels_do_not_wait_for_the_clock(day):
    assert [day.search("proven-1", PLAIN) for _ in range(30)] == [""] * 30  # a burst just after midnight
    assert day.api.on_pace() == 0 and not day.api.has_spare()
    assert day.search("weak", PLAIN) == RESERVED and day.search("weak", HYPED) == RESERVED
    assert is_release_box(BOX) and day.search("weak", BOX) == ""  # nor does a new hobby box, whoever posts it
    assert day.search("weak", "2025-26 O-Pee-Chee Hockey Hobby Box") == ""  # whatever the maker
    assert day.search("proven-1", PLAIN) == "" and day.search("proven-1", PLAIN, second=True) == ""  # a second look doesn't wait either
    day.clock.now += timedelta(hours=9)  # the clock has caught up
    assert day.search("weak", HYPED) == "" and day.search("weak", PLAIN) == ""
    while day.api.left_today() > 0.2 * 136:
        assert day.search(f"proven-{day.api.left_today()}", PLAIN) == ""
    assert day.search("proven-1", PLAIN, second=True) == RESERVED and day.search("proven-2", PLAIN) == ""  # late on, first looks come first


def test_the_others_never_use_the_last_of_the_day(day):
    day.clock.now = day.clock.now.replace(hour=20)
    channels = iter(f"hype-{i}" for i in range(1000))
    while not day.search(next(channels), HYPED):
        pass
    kept = day.api.left_today()
    assert kept >= 21 and day.search("weak", PLAIN) == RESERVED
    assert [day.search(f"proven-{i}", PLAIN) for i in range(kept - 8)] == [""] * (kept - 8)
    assert day.search("proven-1", PLAIN) == RESERVED and day.search("weak", BOX) == ""


def test_what_proven_channels_did_not_need_is_not_wasted_at_midnight(day):
    for minute in range(20 * 60, 24 * 60, 2):
        day.clock.now = datetime(2026, 12, 24, tzinfo=timezone.utc) + timedelta(minutes=minute)
        day.search(f"hype-{minute % 97}", HYPED)
    assert day.api.left_today() <= 8 + day.guard.shops_now() + day.guard.lanes_now() + 1  # only the box, shop and resell-lane searches are left


def test_the_shops_keep_their_slice_on_a_busy_day(day):
    shop, taken, weekly = shop_channel(SHOPS[0].name, "new"), 0, 0
    for minute in range(0, 24 * 60, 4):
        day.clock.now = datetime(2026, 12, 24, tzinfo=timezone.utc) + timedelta(minutes=minute)
        for i in range(2):
            day.search(f"weak-{minute % 48}-{i}", PLAIN), day.search(f"hype-{minute % 48}-{i}", HYPED)
        if minute % 60 == 56:
            while not day.search(WEEKLY_CHECK, PLAIN):
                weekly += 1
        elif day.guard.room_together() - day.guard.shops_first(3) > 0:
            taken += not day.search(shop, PLAIN)
    assert taken >= 8 and weekly >= 2 and taken + weekly >= 12


def test_a_search_that_got_no_answer_is_given_back(app, lane, monkeypatch):
    guard = lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)

    async def down(query, **_):
        return [], False

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", down)
    asyncio.run(lane.pool.fast_price.price(lead_of("Brabantia Cordless Kettle Matt Black", price=60, channel="weak"), None))
    assert guard.today("weak") == 0 and guard.spare_used() == 0 and guard.last_hour("weak") == 0


def test_a_slow_answer_is_not_given_back(app, lane, monkeypatch):
    """The search was sent, and may well be charged: a slow hour must not get past the hourly caps."""
    guard = lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)

    async def slow(query, **_):
        await asyncio.sleep(0.02)
        return [], False

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", slow)
    monkeypatch.setattr(ebay_uk, "QUICK_SECONDS", 0.01)
    for i in range(5):
        asyncio.run(lane.pool.fast_price.price(lead_of(f"Brabantia Cordless Kettle Matt Black {i}", price=60, channel="70-90-discount"), None))
    assert guard.last_hour("70-90-discount") == 2 and guard.stats["given_back"] == 0


def test_a_second_search_that_failed_is_no_dead_end(app, lane, monkeypatch):
    guard = lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)

    async def second_fails(query, **_):
        lane.asked.append(query)
        return [], len(lane.asked) == 1

    monkeypatch.setattr(fast_price, "fetch_ebay_uk_sold_comps_checked", second_fails)
    asyncio.run(lane.pool.fast_price.price(lead_of("Loungefly Disney Stitch Luau Tropical Backpack Purse", price=90, channel="weak"), None))
    assert len(lane.asked) == 2 and guard.stats["dead_ends_noted"] == 0


def test_the_new_months_searches_are_noticed(app, lane):
    """On 22 January the few left over are spread over a month, which looks like none at all."""
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: True)
    left, asked = [0], []

    async def refresh():
        asked.append(1)
        left[0] = 160

    ebay_uk.COMPSAPI.left_today, ebay_uk.COMPSAPI.refresh_quota = lambda: left[0], refresh
    assert asyncio.run(lane.pool.process_lead(lead_of("LEGO Icons Ghostbusters ECTO-1 10274", price=120, channel="proven"))).qualified
    asyncio.run(lane.pool.process_lead(lead_of("Brabantia Cordless Kettle Matt Black", price=60, channel="proven")))
    assert asked == [1]


def post_to(client, app, channel, title="Philips OneBlade Pro 360 QP6551/15 Face and Body Trimmer"):
    post = {**kit_payload(title, "£90.00"), "channel_name": channel}
    post["embeds"][0]["url"] = "https://www.argos.co.uk/product/9"
    return client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=post).json()


@pytest.fixture()
def inbox(app, monkeypatch):
    """What reaches the worker, from any channel."""
    queued = []
    app.state.settings.deal_ai_enabled = False
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: True)
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: queued.append(lead) or True)
    return queued


def test_a_channel_without_searches_does_not_block_the_others(app, client, lane, inbox):
    """The second review: restock-oos-monitor posts first, and the same offer in a proven channel was dropped as a repeat."""
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name)
    assert post_to(client, app, OOS)["status"] == "queued"
    assert post_to(client, app, OOS)["reason"] == "duplicate_24h"  # its own repost is one
    assert post_to(client, app, "proven-deals")["status"] == "queued"  # in the same second, before the first was looked at
    assert post_to(client, app, "other")["reason"] == "duplicate_24h"
    lane.sales = [_comp(p, "Philips OneBlade Pro 360 QP6551/15 Face Body Trimmer") for p in (200, 202, 204)]
    assert [asyncio.run(lane.pool.process_lead(lead)) is not None for lead in inbox] == [False, True] and len(lane.asked) == 1


def test_a_post_refused_by_the_clock_does_not_block_a_proven_channel(app, client, lane, inbox, monkeypatch):
    ebay_uk.COMPSAPI.on_pace, ebay_uk.COMPSAPI.has_spare = lambda: 0, lambda **_: False
    app.state.settings.backlog_min_priority = 3
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name)
    title = "LEGO Icons Ghostbusters ECTO-1 10274"
    monkeypatch.setattr(app.state, "comps_api", None)  # so that it reaches the worker
    post_to(client, app, "weak", title)
    assert asyncio.run(lane.pool.process_lead(inbox[0])) is None and inbox[0].not_priced == RESERVED
    assert post_to(client, app, "weak", title)["reason"] == "duplicate_24h" and post_to(client, app, "proven-deals", title)["status"] == "queued"
    assert asyncio.run(lane.pool.process_lead(inbox[1])).qualified
    with app.state.session_factory() as db:  # the hourly check must not alert about it a second time
        assert [(row.status, row.note) for row in db.query(BacklogLead)] == [("skipped", "priced since")]


def test_a_post_that_only_got_the_free_check_does_not_block_a_proven_channel(app, client, inbox, monkeypatch):
    monkeypatch.setattr(app.state, "comps_api", SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90, on_pace=lambda: 0))
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: True)
    app.state.settings.backlog_min_priority = 9
    assert post_to(client, app, "weak")["reason"] == "searches_kept_for_better_posts" and post_to(client, app, "weak")["reason"] == "duplicate_24h"
    monkeypatch.setattr(app.state.channel_picker, "is_proven", lambda name: "proven" in name)
    assert post_to(client, app, "proven-deals")["status"] == "queued"


def test_a_waiting_hyped_post_does_not_block_a_proven_channel_either(app, client, lane, inbox, monkeypatch):
    """The last check: in a burst the weak channel's post was still in the queue when the proven one came."""
    monkeypatch.setattr(app.state, "comps_api", SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90, on_pace=lambda: 0))
    monkeypatch.setattr(app.state.channel_picker, "is_proven", lambda name: "proven" in name)
    ebay_uk.COMPSAPI.on_pace, ebay_uk.COMPSAPI.has_spare = lambda: 0, lambda **_: False
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name)
    title = "LEGO Icons Ghostbusters ECTO-1 10274"
    assert [post_to(client, app, c, title)["status"] for c in ("weak", "proven-deals")] == ["queued", "queued"]
    assert [asyncio.run(lane.pool.process_lead(lead)) is not None for lead in inbox] == [False, True] and len(lane.asked) == 1
    assert post_to(client, app, "third", title)["reason"] == "duplicate_24h"  # the refusal took back its own claim, not the proven one's


def test_a_channels_repost_with_another_link_is_still_a_repeat(app, client, lane, inbox):
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)
    post = {**kit_payload("LEGO Icons Ghostbusters ECTO-1 10274", "£100.00"), "channel_name": OOS}
    answers = []
    for i in range(3):
        post["embeds"][0]["url"] = f"https://www.argos.co.uk/product/918273{i}"
        answers.append(client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=post).json()["status"])
    assert answers == ["queued", "ignored", "ignored"]


def test_an_offer_answered_from_memory_is_settled_everywhere(app, client, lane, inbox):
    """No second alert from the hourly check, and none when another channel posts it hours later."""
    app.state.settings.backlog_min_priority = 3
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: "proven" in name)
    title = "LEGO Icons Ghostbusters ECTO-1 10274"
    post_to(client, app, OOS, title)
    assert asyncio.run(lane.pool.process_lead(inbox[0])) is None
    stored(app, "known", title, f"Title: {title}", [(202, title)] * 3, brand="LEGO", price_basis="verified", buy_url="https://www.currys.co.uk/1", buy_price_gbp=120)
    post_to(client, app, "proven-deals", title)
    assert asyncio.run(lane.pool.process_lead(inbox[1])) is not None and lane.asked == []
    with app.state.session_factory() as db:
        assert [(row.status, row.note) for row in db.query(BacklogLead)] == [("skipped", "priced since")]
    # one that restock-oos-monitor itself got an answer for from memory is a repeat for the others too
    with app.state.session_factory() as db:
        db.query(SeenLead).delete(), db.commit()
    post_to(client, app, OOS, title)
    with app.state.session_factory() as db:
        lane.pool._settle(db, inbox[2]), db.commit()
    assert post_to(client, app, "proven-deals", title)["reason"] == "duplicate_24h"


def test_the_hourly_check_is_not_asked_twice_about_one_offer(app, lane):
    backlog, lead = app.state.claude_backlog, lead_of("LEGO Icons Ghostbusters ECTO-1 10274", price=100)
    ask = lambda price: backlog.offer(lead, buy_price=price, query="lego 10274", est_profit=50)  # noqa: E731
    assert ask(100) and not ask(100)
    with app.state.session_factory() as db:
        row = db.query(BacklogLead).one()
        row.status, row.resolved_at = "skipped", datetime.now(timezone.utc)
        db.commit()
    assert not ask(100) and ask(80)  # cheaper: news


def test_a_free_check_that_ends_late_gives_way(app, client, lane, inbox, monkeypatch):
    monkeypatch.setattr(app.state, "comps_api", SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90, on_pace=lambda: 0))
    monkeypatch.setattr(app.state.channel_picker, "is_proven", lambda name: "proven" in name)
    screened = []
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: screened.append(lead) or True)
    app.state.settings.backlog_min_priority = 9
    post_to(client, app, "weak")
    assert not app.state.claude_backlog.taken(screened[0])
    post_to(client, app, "proven-deals")
    assert app.state.claude_backlog.taken(screened[0])


def test_restock_oos_still_uses_sold_prices_already_paid_for(app, lane, monkeypatch):
    guard = lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)
    monkeypatch.setattr(ebay_uk, "is_cached", lambda query: query == "lego 10274")
    assert asyncio.run(lane.pool.process_lead(lead_of("LEGO Ghostbusters ECTO-1 10274", price=100, channel=OOS))).qualified
    assert guard.today(OOS) == 0


def test_a_second_look_that_had_to_wait_is_not_remembered_as_a_dead_end(app, lane):
    guard = lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory, lambda name: True)
    ebay_uk.COMPSAPI.left_today, lane.sales = lambda: 20, []  # under a fifth of the day left: first looks only
    post = "Loungefly Disney Stitch Luau Tropical Backpack Purse"
    assert asyncio.run(lane.pool.process_lead(lead_of(post, price=90, channel="proven"))) is None and len(lane.asked) == 1
    ebay_uk.COMPSAPI.left_today, lane.sales = lambda: 100, [_comp(p, "Loungefly Disney Stitch Luau Tropical Backpack Purse") for p in (180, 182, 184)]
    assert asyncio.run(lane.pool.process_lead(lead_of(post, price=89, channel="proven"))).qualified
    assert guard.stats["dead_ends_noted"] == 0


def test_what_the_weaker_channels_used_is_remembered_and_starts_again_each_day(day, app):
    assert day.search("weak", PLAIN) == "" and day.search("weak", HYPED) == "" and day.guard.spare_used() == 1
    again = SearchGuard(day.guard.settings, app.state.session_factory, clock=lambda: day.clock.now.timestamp())
    assert again.spare_used() == 1 and again.status()["weaker_channels_today"] == 1
    day.clock.now += timedelta(days=1)
    assert again.spare_used() == 0


def test_a_hyped_post_ahead_of_the_clock_is_never_lost(app, client, monkeypatch):
    """The review: it went to the free eBay check, which the server is locked out of, and vanished."""
    seen, account = [], SimpleNamespace(paid_plan=True, has_spare=lambda: False, left_today=lambda: 90)
    app.state.settings.deal_ai_enabled = False
    monkeypatch.setattr(app.state, "comps_api", account)
    monkeypatch.setattr(app.state.channel_picker, "should_watch", lambda *a: False)
    monkeypatch.setattr(app.state.channel_picker, "free_watch_only", lambda *a: True)
    monkeypatch.setattr(app.state.free_screener, "submit", lambda lead: seen.append("free") or True)
    monkeypatch.setattr(app.state.worker_pool, "enqueue_nowait", lambda lead: seen.append("queued") or True)
    for i, (title, pace) in enumerate(((HYPED, 0), (HYPED, 5), (BOX, 0))):
        account.on_pace = lambda pace=pace: pace
        post = {**kit_payload(title, f"£{50 + i}.00"), "channel_name": "new-shop"}
        post["embeds"][0]["url"] = f"https://www.argos.co.uk/product/{i}"
        client.post("/api/ingest", headers={"X-API-Key": app.state.settings.ingest_secret}, json=post)
    assert seen == ["queued"] * 3


@pytest.mark.parametrize("title", ["Pokemon Prismatic Evolutions Elite Trainer Box", "One Piece TCG Heroines Precious Set", "2026 Topps Chrome Formula 1 Value Box"])
def test_a_hyped_post_refused_by_the_clock_is_written_down_and_waits_for_claude(app, lane, title):
    ebay_uk.COMPSAPI.on_pace, ebay_uk.COMPSAPI.has_spare = lambda: 0, lambda **_: False
    app.state.settings.backlog_min_priority = 3
    lane.pool.fast_price.guard = SearchGuard(app.state.settings, app.state.session_factory)
    lead = lead_of(title, "https://www.argos.co.uk/product/1", 50, "new-shop")
    assert asyncio.run(lane.pool.process_lead(lead)) is None and lane.asked == [] and lead.not_priced == RESERVED
    with app.state.session_factory() as db:
        assert db.query(BlockedPost).one().reason == RESERVED and db.query(BacklogLead).one().status == "pending"


def test_the_settings_page_says_so(app, client, monkeypatch):
    from conftest import login

    login(client)
    monkeypatch.setattr(app.state.comps_api, "status", lambda: {
        "enabled": True, "left": 4000, "left_today": 100, "day_total": 136, "renews_text": "22 January", "last_error": None})
    app.state.search_guard.note(OOS, 3)
    page = client.get("/settings").text
    assert "hour by hour" in page and "no paid searches any more" in page
    health = client.get("/health").json()["search_guard"]
    assert health["fixed_caps"] == {"70-90-discount": 2, "restock-oos-monitor": 0} and "all_but_proven_may_use_now" in health
