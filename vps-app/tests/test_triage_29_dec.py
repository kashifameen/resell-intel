"""Posts blocked on 28 Dec 2026, read on the 29th, that a wrong rule stopped or searched badly, as they came in."""

import pytest

from app.schemas import NormalizedLead, SoldCompItem
from app.services import streetwear
from app.services.deal_feeds import parse_feed
from app.services.monitor_embed import is_shop_url, names_brand, read_monitor_post
from app.services.new_release import is_limited_release
from app.services.normalizer import is_second_hand
from app.services.prefilter import is_bulky, old_price
from app.services.same_item import is_multi, is_same_item, search_words


def read(title, url="https://www.size.co.uk/product/x/1", *lines):
    text = "\n".join(["[Embed 1]", f"Title: {title}", f"URL: {url}", *lines])
    return read_monitor_post(text, [url]), text


def fits(title, sale):
    return is_same_item(title, SoldCompItem(title=sale, price_gbp=50.0, condition="Brand New"))


# ---- a sealed box taken for something used ---------------------------------------------------------------------------

BASKETBALL = """2026-27 Topps Chrome Basketball - PRE-ORDER
Release Date - Tomorrow, 3pm
https://uk.topps.com/pages/topps-chrome-basketball
Jumbo Box
Price:  Around £630
Resell: Around £1,000
Hobby Box
Price:  Around £330
Resell: Around £600
100% worth the punt as the boxes are loaded with rookies who are doing well and includes game-worn Gold Logoman patches from Cooper Flagg and Victor Wembanyama, including signed versions."""


def test_a_box_of_cards_with_game_worn_patches_is_new():
    assert not is_second_hand(BASKETBALL, ["https://uk.topps.com/pages/topps-chrome-basketball"])


@pytest.mark.parametrize("text", ["2024 Panini Select Hobby Box includes one game-worn jersey per box £120", "2024 Panini Select Hobby Box with one player-worn jersey card £120", "Hobby Box 2024 Panini Select game-used memorabilia £120",
                                  "Title: 2026 Topps Chrome Formula 1 Hobby Box\nPrice: £250\nFind race-used relics and autographs numbered to /25 or 1/1."])
def test_so_is_one_with_a_piece_of_a_jersey(text):
    assert not is_second_hand(text)


@pytest.mark.parametrize("text", [
    "Match-worn Arsenal shirt signed by Bukayo Saka £250", "Panini match worn shirts, hobby box style frame £90", "Topps Chrome Hobby Box - used £40",
    "Topps Chrome Cooper Flagg game-worn patch /25 £300", "Race-used Ferrari front wing endplate £500", "Topps Chrome Cooper Flagg game-worn patch, hit in a hobby box £300",
    "Topps Chrome Hobby Box Hit - Cooper Flagg Game-Worn Patch Auto £300", "Topps Chrome Cooper Flagg Match-Worn Relic Auto (Hobby Box Exclusive) £300",
    "Title: 2025 Panini Prizm Victor Wembanyama Patch Auto\nPrice: £250\nGame-worn patch.\nHobby Box pull, straight into a one touch.",
    "Title: 2025 Panini Prizm Victor Wembanyama Patch Auto\nPrice: £250\nGame-worn patch. Pulled from a Panini hobby box this week",
    "Title: 2025 Panini Prizm Victor Wembanyama Patch Auto /25\nPrice: £250\nGame-worn patch, Panini, like the ones in a hobby box"])
def test_what_somebody_wore_or_opened_stays_second_hand(text):
    assert is_second_hand(text)


# ---- prices ------------------------------------------------------------------------------------------------------------

def test_a_price_line_with_the_pounds_behind_and_a_long_arrow():
    ball, _ = read("FIFA World Cup 26 Trionda Pro Ball", "https://www.adidas.co.uk/football-accessories/JD8021.html", "Price: 130.0 --> 71.5 GBP", "Type: Restock")
    assert (ball.price, ball.was_price) == (71.5, 130.0)


@pytest.mark.parametrize("line", ["Status Change: INACTIVE --> ACTIVE", "Price: 130.0 --> 71.5 USD", "Sizes: 5 --> 7 GBP"])
def test_other_lines_with_an_arrow_name_no_price(line):
    assert read("FIFA World Cup 26 Trionda Pro Ball", "https://www.adidas.com/JD8021.html", line)[0].price is None


SHOES = "ASICS GEL-Quantum 360 VIII Trainers (Sizes 4.5-7.5)"


def test_down_to_this_price_from_that():
    post, text = read(SHOES, "https://www.hotukdeals.com/deals/x-5074945", "Description: £47 - ASICS Outlet A proper obscure outlet clearance find: the unisex ASICS GEL-Quantum 360 VIII in Black/Classic Red is down to £47 from £170 at ASICS Outlet",
                      "Price: £47.00", "Retailer: ASICS Outlet")
    assert old_price(post, text) == 170.0 and streetwear.edge(post.title, post.price, 170.0) == "72% off a name that keeps its price"


@pytest.mark.parametrize("said", ["another pair is down to £40 from £170", "reduced to £47 from £40", "great shop. The Metaspeed Sky Paris is also down to £47 from £170", "The ASICS GEL-Kayano 14 Trainers are also down to £47 from £170"])
def test_but_not_of_another_product_nor_upwards(said):
    post, text = read(SHOES, "https://www.hotukdeals.com/deals/x-5074945", f"Description: £47 - ASICS Outlet, {said}", "Price: £47.00")
    assert not old_price(post, text)


def feed(title, words):
    return parse_feed(f'<rss version="2.0"><channel><item><title>{title}</title><link>https://www.hotukdeals.com/deals/x-1</link><guid>x</guid><description>{words}</description></item></channel></rss>')[0]["price"]


@pytest.mark.parametrize("title, words, price", [
    ("LEGO - 30% off inc Sale sets e.g Star Wars Siege of Mandalore Battle Pack 75449 - £6.99 via Amazon Haul", "Amazon Extra 30% off LEGO sets. Free delivery with £15 spend.", 6.99),
    ("Sony headphones £40", "Free delivery on orders over £75", 40.0), ("Sony headphones £40", "Spend £70 and save", 40.0),
    ("Pokemon Booster Bundle", "Pre-order £49.99 at Smyths Toys, usual price elsewhere £89.99", 49.99), ("Dyson V8", "Now £220. Spend £300 or more and get 10% back", 220.0), ("Dyson V8", "£35 minimum spend £50", 35.0),
    ("Dyson V8 £249, spend £300 for a gift", "", 249.0), ("Sony headphones", "Now £35 with free delivery, was £70", 35.0), ("Sony headphones", "£35 - Amazon. Orders placed today arrive on Friday", 35.0)])
def test_what_has_to_be_spent_for_free_delivery_is_no_price(title, words, price):
    assert feed(title, words) == price


def test_the_hourly_check_gets_the_new_price_and_not_the_old_one(app, monkeypatch):
    pool, kept = app.state.worker_pool, []
    monkeypatch.setattr(pool.backlog, "offer", lambda lead, *, buy_price, query, est_profit: kept.append(buy_price) or True)
    _, text = read("Air Jordan 4 Retro Trainers", "https://www.offspring.co.uk/view/product/1", "Price: £189.99 → £115.00 (-39%)")
    pool._leave_for_claude(NormalizedLead(guild_name="G", channel_name="offspring", channel_id="1", timestamp="", unified_text=text, urls=["https://www.offspring.co.uk/view/product/1"], dedup_hash="x", item_fingerprint="x"))
    assert kept == [115.0]


# ---- names -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["Nike Air Force 1 x Stussy Low", "Air Jordan 4 x Nigel Sylvester", "Air Jordan 1 x Travis Scott Low", "Nike Air Max 95 x Corteiz", "Nike Air Force 1 x Street Souk", "New Balance 991 x Stone Island Grey",
                                   "Salomon XT-6 x Kith Black", "Nike Air Force 1 '07 x Stussy Black", "Nike Air Max 1 × Patta Night Maroon", "Nike Air Force 1 x LEGO 43026 - Free Delivery for Nike Members"])
def test_the_number_of_a_shoe_before_its_partner_is_no_count(title):
    assert not is_multi(title)


@pytest.mark.parametrize("title", ["2 x Nike Air Force 1", "Bundle 2 x Nike Dunk Low", "Jordan 4 x 2", "Yeezy 350 x 3 pairs", "Nike Crew Socks 3 x Pairs", "Pokemon Booster Pack 3 x Packs", "Nike Air Max 90 x2", "New Balance 990 2 x Pairs", "LEGO 10497 2 x Something", "Nike Air Max 95 x Corteiz 2 x Pairs"])
def test_a_count_stays_one(title):
    assert is_multi(title)


def test_a_sale_of_two_pairs_is_no_price_for_one_though_it_names_the_style_code():
    title = "Nike Air Force 1 x Stussy Black CZ9084-001"
    assert fits(title, "Nike Air Force 1 x Stussy Black CZ9084-001 UK 8") and not fits(title, "2x Nike Air Force 1 x Stussy Black CZ9084-001 UK 8 & 9") and not fits(title, "3 x Pairs Nike Air Force 1 Stussy Black CZ9084-001")


def test_wales_bonner_is_a_partner_without_an_x():
    assert streetwear.edge("ADIDAS ORIGINALS By Wales Bonner Gazelle Snake Low-Top Trainers", 109.0, 220.0, 0) == "made with Wales Bonner"


def test_the_high_top_of_comme_des_garcons_play_is_the_converse():
    title = "Comme des Garcons PLAY Small Heart High Top"
    assert streetwear.kind_of(title) == "sneakers"
    assert fits(title, "CDG Play x Converse Chuck 70 Hi Small Heart Black UK 5") and fits(title, "CDG Play Converse Red Heart High Top Trainers UK 5")
    assert not fits(title, "Comme des Garcons PLAY Small Heart T-Shirt") and not fits(title, "CDG Play x Converse Chuck 70 Low Small Heart Black UK 5")
    assert streetwear.kind_of("Comme des Garcons PLAY Small Heart Top") == "streetwear"
    assert "chuck" not in search_words("Comme des Garcons PLAY x Nike Dunk High Top Black") and "chuck" in search_words("Comme des Garcons PLAY Black High-Top Sneakers")


def test_a_boots_roman_number_goes_on_after_fourteen():
    title = "Nike Air Zoom Mercurial Vapor XVI Academy FG/MG"
    assert search_words(title) == "mercurial vapor 16 academy"
    assert fits(title, "Nike Mercurial Vapor 16 Academy FG/MG Football Boots UK 9") and not fits(title, "Nike Mercurial Vapor 15 Academy FG/MG Football Boots UK 9")
    assert fits("Nike LeBron XXIII Uncharted", "Nike LeBron 23 Uncharted UK 9") and fits("Air Jordan XX White Red", "Air Jordan 20 White Red UK 9") and not fits("Air Jordan XX White Red", "Air Jordan 10 White Red UK 9")


def test_waitroses_30th_collection_is_the_30th_celebration():
    title = "Pokemon TCG ex Box Greninja 30th Collection Cards"
    assert fits(title, "Pokemon 30th Celebration Greninja ex Box") and not fits(title, "Pokemon 30th Celebration Sylveon ex Box")


@pytest.mark.parametrize("title", ["Pokemon TCG 30th Collection Box", "Pokemon TCG 30th Collection Cards"])
@pytest.mark.parametrize("dearer", ["Pokemon 30th Celebration Elite Trainer Box", "Pokemon 30th Celebration Booster Box", "Pokemon 30th Celebration Sylveon ex Box"])
def test_but_a_box_that_says_no_more_is_not_priced_from_the_dearer_ones(title, dearer):
    assert not fits(title, dearer)


@pytest.mark.parametrize("title", ["Riftbound: League of Legends TCG - Legacy - Booster Box [MAX. 3 PER CUSTOMER]", "Riftbound: League of Legends TCG - Legacy - Booster Box (max 3 per customer)"])
def test_how_many_each_may_buy_is_not_searched_for(title):
    assert search_words(title) == "riftbound legacy booster box"


def test_a_digital_edition_console_is_no_download():
    def limited(title):
        return is_limited_release(*read(title, "https://www.playstation.com/en-gb/x", "Price: 569.99 GBP", "Type: Restock"), checked=True)

    assert limited("PlayStation®5 Digital Edition Console 825 GB - Marvel’s Wolverine Battle Yellow Limited Edition Bundle")
    assert not limited("PlayStation®5 Digital Edition Console 825 GB") and not limited("Marvel's Wolverine Digital Edition PS5 Limited Edition Bundle")


def test_a_dolls_suitcase_is_no_large_parcel():
    assert not is_bulky("Monster High Skulltimate Secrets Clawdeen Wolf Doll Set Destination: Cabin Slay-cation Unboxing Set with Suitcase and 19+ Surprises") and is_bulky("Samsonite Suitcase 75cm")


def test_a_basketball_shoes_page_is_no_basket():
    assert is_shop_url("https://www.houseoffraser.co.uk/brand/skechers/basketball-skx-resagrip-trainers-mens-111192") and is_shop_url("https://shop.example.co.uk/basketball/x")
    assert not is_shop_url("https://shop.example.co.uk/basket") and not is_shop_url("https://shop.example.co.uk/basket/add?id=1")


@pytest.mark.parametrize("sizes", ["(Sizes 4.5-7.5)", "(Size 4.5-7.5)", "(Sizes 7-11)"])
def test_the_sizes_a_shop_has_are_no_part_of_the_name(sizes):
    title = f"ASICS GEL-Quantum 360 VIII Trainers {sizes}"
    assert fits(title, "ASICS Gel-Quantum 360 VIII Trainers UK 7") and not any(char in search_words(title) for char in "459")


def test_cdg_is_comme_des_garcons_in_a_sales_title():
    assert names_brand("CDG Play x Converse Chuck 70 High Small Heart Black", "Comme des Garcons PLAY") and not names_brand("Converse Chuck 70 High Black", "Comme des Garcons PLAY")
