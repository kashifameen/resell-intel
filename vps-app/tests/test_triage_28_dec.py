"""Posts blocked on 27 and 28 Dec 2026, read on the 28th, that a wrong rule stopped or searched badly, as they came in."""

from datetime import datetime

import pytest

from app.schemas import EmbedFieldPayload, EmbedPayload, IngestPayload, SoldCompItem
from app.services import streetwear
from app.services.drop_day import LONDON, still_to_come
from app.services.monitor_embed import read_monitor_post
from app.services.normalizer import flatten_payload, is_second_hand, is_single_card, normalize_ingest_payload, why_excluded
from app.services.same_item import agreeing, search_words


def deal(title, shop, page="deals/x-5075075", said=""):
    text = f"[Embed 1]\nTitle: {title}\nURL: https://www.hotukdeals.com/{page}\nDescription: {said}\nPrice: £29.00\nRetailer: {shop}"
    return text, [f"https://www.hotukdeals.com/{page}"]


def frasers(title, maker, price, was):
    text = f"[Embed 1]\nAuthor: {maker}\nTitle: {title}\nURL: https://www.houseoffraser.co.uk/brand/x-1\nCurrent Price: £{price:.2f}\nWas: ~~£{was:.2f}~~\nStock: 8 (42) - 13"
    return text, ["https://www.houseoffraser.co.uk/brand/x-1"]


# ---- what is no goods at all took five paid searches in one day -----------------------------------------------------

@pytest.mark.parametrize("title, shop, page", [
    ("£20 Bonus Cashback on £100+ Spend at Argos", "Quidco", "deals/ps20-bonus-on-ps100-spend-at-argos-5075075"),
    ("Return Flights from London Gatwick (LGW) to Bangkok (BKK) from £362 (March Dates) Checked Bag & Hand Luggage Incl.", "Skyscanner", "deals/x-5075051"),
    ("European Sleeper Train Sale: Brussels-Prague, Paris-Berlin, Brussels-Milan - Shared Bed £26pp", "European Sleeper", "deals/x-5074657"),
    ("easyJet Big Orange Sale - Up to 20% Off Flights e.g. London Luton to Geneva £16.49 One Way", "easyJet", "deals/x-5075271"),
    ("Easter Holidays | 7 Night Family No Fly Northern Europe Cruise (2A & 1C) | Inside Cabin", "Seascanner", "deals/x-1"),
    ("1 x Cineworld 4DX Ticket via Three+ Rewards for £1", "Cineworld", "deals/x-2"),
    ("Double Cash for Trash - Get £10 Off Your Next Purchase of £50 Or More When You Recycle Old Tech In Store", "Currys", "vouchers/double-cash-for-trash-5075551"),
])
def test_a_flight_a_cashback_offer_and_a_voucher_are_no_goods(title, shop, page):
    assert why_excluded(*deal(title, shop, page), "hotukdeals-trending-deals")


@pytest.mark.parametrize("title, shop", [
    ("LEGO Icons 10318 Concorde", "Argos"), ("LEGO City 60337 Express Passenger Train", "Smyths Toys"), ("Samsung Galaxy Buds3 Pro - £20 cashback", "Currys"),
    ("easyJet A320neo 1:200 model", "Amazon"), ("British Airways: the book", "Waterstones"),
])
def test_the_same_words_in_a_products_name_are_not(title, shop):
    assert not why_excluded(*deal(title, shop), "hotukdeals-trending-deals")


# ---- new things taken for used ones and for single cards ------------------------------------------------------------

def test_a_member_who_used_the_old_price_to_compare_sells_nothing_used():
    text, urls = deal("Funko Pop! One Piece Vinyl Figure 5-Pack - Luffy, Zoro, Nami, Usopp and Sanji", "The Entertainer", said="£29 - The Entertainer has this Funko Pop! One Piece 5-pack for £29, "
                      "against a £60 was price on the same product page. I have used that was price as the benchmark, rather than claiming a next-best price elsewhere.")
    assert not is_second_hand(text, urls)


@pytest.mark.parametrize("said", ["I have used this twice", "I've used it once, price £20", "We used this console for a week. Good price", "I have used this for a month, price £50", "I have used this for a month price £50", "used, open to offers on price"])
def test_who_says_that_they_used_it_sells_a_used_one(said):
    assert is_second_hand(f"Title: Nintendo Switch 2\nDescription: {said}")


@pytest.mark.parametrize("title, said", [
    ("Goodnight Universe (Nintendo Switch 2) Key Card Game", "Game key Card Description From the creators of Before Your Eyes. 'Goodnight Universe' is a single-player narrative"),
    ("Virtua Fighter 5 R.E.V.O. World Stage: 30th Anniversary Edition - Nintendo Switch 2 - Game Key Card", 'Brand-new single-player mode, "World Stage"'),
    ("Pokemon Pokopia - Nintendo Switch 2 - Game-Key Card", "A single player adventure"),
])
def test_a_boxed_game_on_a_key_card_is_no_trading_card(title, said):
    assert not is_single_card(deal(title, "Amazon", said=said)[0])


@pytest.mark.parametrize("title", ["Pokemon single card Pikachu full art", "Pokemon TCG singles", "One Piece Card Game OP01-001 single", "Pokemon Charizard ex 199/165 key card"])
def test_a_single_card_is_still_one(title):
    assert is_single_card(f"Title: {title}")


# ---- shoes and clothes whose names were not understood --------------------------------------------------------------

@pytest.mark.parametrize("title, price, was, why", [
    ("Jordan Air 4 Retro 'Black Cat'", 190, None, "one of the old colours"),  # size? turns the name round
    ("Jordan Air 1 Retro High OG 'Chicago'", 160, None, "one of the old colours"),
    ('VIRGINIA Adistar Jellyfish By Pharrell Williams "Triple White"', 250, None, "made with Pharrell"),  # SNS leaves out who made it
    ("Vans Lx Old Skool 36 Trainers Pearlized Racing Red", 115, None, "Vans' premium line"),
    ("Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots", 12, 130, "91% off the shop's old price"),
    ("Puma King Ultimate.1 Firm Ground Football Boots Womens", 20, 200, "90% off the shop's old price"),
    ("Nike Mind 001 Men's Pre-Game Mules", 45, 80, "44% off a name that keeps its price"),
])
def test_shoes_worth_a_look(title, price, was, why):
    assert streetwear.edge(title, price, was, buyers=0) == why


@pytest.mark.parametrize("title, price, was", [
    ("Jordan Air 4 Retro 'Pink Thunder' Women's", 190, None),
    ("Nike Mind 001 Men's Pre-Game Mules", 79.99, None),  # about what they sell for, and always to be had (28 Dec)
    ("Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots", 40, 130), ("Puma Kids Ultra 6 Football Boots Junior", 6, 60), ("Puma Essentials Logo Hoodie Mens", 8, 55),
    ("adidas adidas SPZL Eccleshill Smock", 190, None),
])
def test_shoes_and_clothes_that_are_not(title, price, was):
    assert streetwear.edge(title, price, was, buyers=0) == ""


def test_boots_at_a_tenth_of_the_price_come_past_the_door():
    assert not why_excluded(*frasers("Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots", "Puma", 12, 130), "frasers-discount")
    assert why_excluded(*frasers("Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots", "Puma", 60, 130), "frasers-discount")
    assert why_excluded(*frasers("adidas VL Court 3.0 Shoes Junior", "adidas", 18, 194), "frasers-discount")
    ours = "Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots"
    assert streetwear.same(ours, "Puma Ultra 6 Pro FG/AG Football Boots UK 8 New") and not streetwear.same(ours, "Puma Ultra 5 Pro FG/AG Football Boots UK 8 New")


def test_a_smock_is_a_garment_whatever_line_it_is_of():
    assert streetwear.kind_of("adidas adidas SPZL Eccleshill Smock") == streetwear.CLOTHES and streetwear.kind_of("adidas SPZL Hartness Trainers") == streetwear.SNEAKERS


# ---- what the post is about -----------------------------------------------------------------------------------------

def test_the_help_text_of_the_stock_checker_is_not_the_product():
    argos = EmbedPayload(title="Xbox Series X 1TB Console | CR0 | SKU: 9539345", url="https://www.argos.co.uk/product/9539345", description="Purley Way Argos (Inside Sainsbury's) / 2+")
    helped, none = EmbedPayload(title="⭐Buying Process ⭐", description="If your store is showing stock ..."), EmbedPayload(title="No Stock Found", description="• **PlayStation 5 Pro **")
    text, urls = flatten_payload(IngestPayload(channel_name="argos-instore-stock-checker", embeds=[helped, argos, none]))
    assert read_monitor_post(text, urls).title.startswith("Xbox Series X 1TB Console") and "PlayStation" not in text
    text, _ = flatten_payload(IngestPayload(channel_name="argos-instore-stock-checker", embeds=[helped, none]))
    assert "PlayStation 5 Pro" in text  # nothing else in it: as before


def test_the_colour_on_a_line_of_its_own_belongs_to_the_name():
    post = EmbedPayload(title="Vans Lx Old Skool 36 Trainers\nPearlized Racing Red", url="https://l.neptun-monitors.com/HSwfUS", author_name="https://www.offspring.co.uk",
                        fields=[EmbedFieldPayload(name="Price", value="£115.00")])
    lead, why = normalize_ingest_payload(IngestPayload(channel_name="offspring", embeds=[post]))
    assert lead is not None and "Title: Vans Lx Old Skool 36 Trainers Pearlized Racing Red\n" in lead.unified_text, why
    amazon = EmbedPayload(title="Nintendo Switch 2 Carrying Case\nSold by Amazon", url="https://www.amazon.co.uk/dp/B0ABCDEFGH")
    assert "Title: Nintendo Switch 2 Carrying Case\nSold by Amazon" in flatten_payload(IngestPayload(embeds=[amazon]))[0]


# ---- what is looked for on eBay -------------------------------------------------------------------------------------

@pytest.mark.parametrize("title, words", [
    ("Ted Baker Women's Closed Hem Fleece Joggers", "ted baker closed hem fleece joggers"),  # was cut off before "joggers"
    ("Diesel Men's T-Tendy-Microdiv Short Sleeve Polo Shirt", "diesel t tendy microdiv short sleeve"),
    ("Ted Baker Women's Joggers", "ted baker women's joggers"),  # room enough
    ("Castore Women's Aston Villa Licensed Rain Anorak Jacket", "castore aston villa rain jacket"),
    ("Puma Men's Ultra 6 Pro Mg Firm Ground Football Boots", "puma ultra 6"), ("Barbour Albert Penny Slippers in Shadow Tartan, Sizes 7 to 12", "barbour albert penny slippers shadow tartan"),
    ("adidas SPZL Eccleshill Smock", "spezial eccleshill smock"),
    ("Longines Spirit Zulu Time 39mm Men's Watch L3.802.4.63.2", "longines spirit zulu time 39mm men's"),  # no garment: as before
    ("Shark Freestyle Max Cordless Upright Vacuum - Discount Code XMAS - With 5 Years Warranty", "shark freestyle max upright vacuum"),
])
def test_the_word_that_names_it_is_not_cut_off(title, words):
    assert search_words(title) == words


def test_what_a_boxed_game_is_stored_on_is_no_part_of_its_name():
    assert "key" not in search_words("Survival Kids - Switch 2 [Nintendo Switch 2 - Key Card]").split()
    assert search_words("Daemon X Machina: Titanic Scion - Switch 2 - Full Key Card, Amazon EU") == search_words("Daemon X Machina: Titanic Scion - Switch 2, Amazon EU")


def test_nobody_writes_how_much_a_limited_console_stores():
    words = search_words("PlayStation®5 Digital Edition Console 825 GB - Marvel’s Wolverine Battle Yellow Limited Edition Bundle").split()
    assert words == ["ps5", "digital", "console", "marvel's", "wolverine"]


# ---- what the independent review of these fixes found ---------------------------------------------------------------

@pytest.mark.parametrize("said", ["I have used this once price is £50", "I have used this for a month price negotiable", "I used this for a month price reduced to £150", "I have used this twice price includes postage",
                                  "I have used this once RRP was £200", "I've used this twice hence low price", "I have used this and the price reflects it", "I have used this bag price now £40"])
def test_who_names_a_price_behind_it_still_sells_a_used_one(said):
    assert is_second_hand(f"Title: Nintendo Switch 2 Console\nDescription: {said}")


@pytest.mark.parametrize("line", ["Sold Out", "OUT OF STOCK", "Stock: 0", "Qty: 0", "No stock", "None left", "All gone", "Sold out online", "Price: £99.99", "£99.99", " Sold by Amazon", "Colour: Black"])
def test_a_second_line_that_is_no_part_of_the_name_stays_on_its_own(line):
    for name in ("LEGO Icons 10318 Concorde", "Fontaines D.C. - Romance (Limited Vinyl LP)"):
        text, _ = flatten_payload(IngestPayload(embeds=[EmbedPayload(title=f"{name}\n{line}", url="https://www.argos.co.uk/product/9539345")]))
        assert f"Title: {name}\n" in text


def test_a_link_to_a_shops_codes_does_not_refuse_the_product():
    codes = "https://www.hotukdeals.com/vouchers/argos.co.uk"
    lego = EmbedPayload(title="LEGO Icons 10318 Concorde", url="https://www.argos.co.uk/product/9539345", description=f"Use the code from {codes}", fields=[EmbedFieldPayload(name="Price", value="£119.99")])
    assert normalize_ingest_payload(IngestPayload(channel_name="lego", embeds=[lego]))[0] is not None
    shop = f"https://www.argos.co.uk/product/9539345\nhttps://www.hotukdeals.com/deals/x-1\n{codes}".split("\n")
    assert not why_excluded("Title: LEGO Icons 10318 Concorde", shop) and why_excluded(f"Title: Double Cash for Trash\nURL: {codes}", [codes, shop[0]])


def test_only_the_stock_checkers_own_help_is_left_out():
    dyson, more = EmbedPayload(title="Dyson V15 Detect", url="https://www.dyson.co.uk/v15"), EmbedPayload(title="Buying Process", description="All units are refurbished by us and come with a 1 year warranty.")
    assert is_second_hand(*flatten_payload(IngestPayload(embeds=[dyson, more])))


@pytest.mark.parametrize("title, single", [
    ("Topps Chrome 2026 single player card Lamine Yamal", True), ("Panini Prizm single player card Haaland silver", True), ("Topps Merlin Heritage single player insert Saka", True), ("Pokemon single player promo card", True),
    ("Slay the Spire 2 single-player card game - Nintendo Switch 2", False)])
def test_a_footballers_card_is_one_and_a_game_for_one_is_none(title, single):
    assert is_single_card(f"Title: {title}\nPrice: £15.00", ["https://www.zatu.co.uk/x"]) is single


def test_what_a_cinema_sells_to_keep_is_no_ticket():
    assert not why_excluded(*deal("Wicked: For Good Collectible Popcorn Bucket (Glinda Bubble) - in cinemas", "Cineworld"), "hotukdeals-trending-deals")


@pytest.mark.parametrize("ours, sale", [
    ("Stone Island Ghost Piece Smock Black", "Stone Island Ghost Piece Jacket Black L New"), ("CP Company Metropolis Smock Navy", "CP Company Metropolis Jacket Navy BNWT L"), ("Supreme Crinkle Smock Black", "Supreme Crinkle Puffer Jacket Black L New"),
    ("Stone Island Marina Smock Navy", "Stone Island Marina Parka Navy L New"), ("Vivienne Westwood Double Breasted Blazer Navy", "Vivienne Westwood Blazer Navy New"), ("Gucci Horsebit Coat Camel", "Gucci Horsebit Double Breasted Coat Camel New")])
def test_another_cut_is_another_garment(ours, sale):
    assert not streetwear.same(ours, sale) and not streetwear.same(sale, ours) and streetwear.key(ours) != streetwear.key(sale)


def test_a_smock_is_priced_from_smocks_and_a_smock_dress_is_a_dress():
    assert streetwear.same("adidas SPZL Eccleshill Smock", "adidas Spezial Eccleshill Smock L BNWT")
    assert [streetwear.read(t).kind for t in ("Barbour Marine Smock Midi Dress", "Barbour International Smock Top Womens", "Barbour Smock Blouse", "Carhartt WIP Smock Shirt")] == ["dress", "top", "shirt", "shirt"]


@pytest.mark.parametrize("title, sale", [
    ("Lenovo Legion 5i (Discount code LENOVO10) RTX 5050 16 inch laptop", "Lenovo Legion 5i RTX 5070 16 inch laptop New"), ("Bose QuietComfort Ultra - Discount code BOSE - Earbuds", "Bose QuietComfort Ultra Headphones New"),
    ("Meta Quest 3 - Discount Code META - Elite Strap", "Meta Quest 3 New Sealed"), ("Yale Linus Smart Lock Key Card", "Yale Linus Smart Lock Brand New")])
def test_what_stands_behind_a_code_is_still_part_of_the_name(title, sale):
    sales = [SoldCompItem(title=f"{sale}{more}", price_gbp=price) for more, price in (("", 400.0), (" UK", 410.0))]
    assert not agreeing(title, sales)


@pytest.mark.parametrize("title, words", [
    ("PS5 - Resident Evil Village & Resident Evil 7 Complete Bundle", "ps5 resident evil village 7 complete"), ("The Last of Us Part I & The Last of Us Part II Remastered PS5", "last us part i ii remastered"),
    ("Seagate FireCuda 530 1TB Internal SSD PS5 Heatsink", "seagate firecuda 530 1tb internal ssd"), ("Goodnight Universe (Nintendo Switch 2) Key Card Game", "goodnight universe"),
    ("Lenovo Legion 5i (Discount code LENOVO10) RTX 5050 16 inch laptop", "lenovo legion 5i rtx 5050 16")])
def test_a_search_keeps_the_words_it_had(title, words):
    assert search_words(title) == words


@pytest.mark.parametrize("title", ["Under Armour GGS Curry 11 Basketball Shoes", "Under Armour BGS Surge 4 Running Shoes", "Puma MB.03 Inf Basketball Shoes"])
def test_a_makers_own_mark_for_childrens_pairs(title):
    assert streetwear.edge(title, 10, 95, buyers=0) == ""


# ---- and what the second look at those mends found -----------------------------------------------------------------

@pytest.mark.parametrize("line", ["Low stock", "Restocked", "Only 2 left", "Restock Alert", "SKU 9539345", "Price drop", "Price £54.99", "Argos", "New Product", "30 Dec 08:00"])
def test_only_a_colour_is_joined_to_the_name(line):
    for name in ("Nike Air Jordan 4 Retro 'Black Cat'", "Pokemon TCG Prismatic Evolutions Elite Trainer Box"):
        text, _ = flatten_payload(IngestPayload(embeds=[EmbedPayload(title=f"{name}\n{line}", url="https://www.size.co.uk/product/x/1/")]))
        assert f"Title: {name}\n{line}\n" in text


def test_maker_model_and_colour_on_three_lines_are_one_name():
    text, _ = flatten_payload(IngestPayload(embeds=[EmbedPayload(title="ASICS\nGel-kayano 14 Trainers\n\nCream Black Silver", url="https://www.office.co.uk/view/1")]))
    assert "Title: ASICS Gel-kayano 14 Trainers Cream Black Silver\n" in text


@pytest.mark.parametrize("line, at", [("30 Dec 08:00", "2026-12-30T08:00"), ("Release Date 30 December 2026", "2026-12-30T08:00"), ("Available Friday 2nd January", "2027-01-02T08:00")])
def test_a_day_on_the_second_line_is_still_the_day_it_comes_out(line, at):
    name = "Nike Air Jordan 4 Retro 'Black Cat'"
    text, _ = flatten_payload(IngestPayload(embeds=[EmbedPayload(title=f"{name}\n{line}", url="https://www.size.co.uk/product/x/1/", fields=[EmbedFieldPayload(name="Price", value="£190.00")])]))
    assert still_to_come(name, text, datetime(2026, 12, 28, 9, 0, tzinfo=LONDON)).at == at


def test_a_code_above_the_product_does_not_refuse_it():
    codes = "https://www.hotukdeals.com/vouchers/argos.co.uk"
    lego = EmbedPayload(title="LEGO Icons 10318 Concorde", url="https://www.argos.co.uk/product/9539345", fields=[EmbedFieldPayload(name="Price", value="£119.99")])
    assert normalize_ingest_payload(IngestPayload(channel_name="lego", content=f"20% off LEGO with this code {codes}", embeds=[lego]))[0] is not None
    assert not why_excluded(f"LEGO Icons 10318 Concorde £119.99 with code from {codes} https://www.argos.co.uk/product/9539345", [codes, "https://www.argos.co.uk/product/9539345"])


@pytest.mark.parametrize("title, ticket", [
    ("Super Mario Galaxy Movie Luma Popcorn Holder", False), ("Avengers Doomsday Collectibles - Doctor Doom Mask Bucket", False), ("Toy Story 5 Collector's Cup & Topper", False), ("Wicked For Good Light Up Tumbler", False),
    ("Toy Story 5 Collector’s Cup", False), ("Shrek 5 Popcorn Swamp Mug", False), ("Wicked: For Good Elphaba popcorn bucket (Unlimited members 25% off)", False), ("Yoshi Popcorn Bucket - no ticket needed", False), ("World Cup Final 2026 live at Odeon - tickets from £10", True), ("2 Cineworld tickets and a popcorn bucket", True),
    ("Cineworld Unlimited - 3 months half price", True), ("Odeon Kids - all films £2.50 per person", True), ("5 x 2D Odeon tickets", True)])
def test_a_cinemas_goods_and_its_tickets(title, ticket):
    assert bool(why_excluded(*deal(title, "Odeon"), "hotukdeals-trending-deals")) is ticket


@pytest.mark.parametrize("title, sale", [
    ("Lenovo Legion 5i - Discount code LENOVO10 RTX 5050 16 inch laptop", "Lenovo Legion 5i RTX 5070 16 inch laptop New"), ("Bose QuietComfort Ultra - Discount code BOSE20 Earbuds", "Bose QuietComfort Ultra Headphones New"),
    ("Nintendo Switch 2 - Discount Code SWITCH20 Pro Controller", "Nintendo Switch 2 Console Brand New Sealed"), ("Garmin Forerunner 970 - Discount Code RUN10 Strap Only", "Garmin Forerunner 970 New Sealed")])
def test_a_code_without_a_dash_behind_it_takes_no_words_along(title, sale):
    assert not agreeing(title, [SoldCompItem(title=f"{sale}{more}", price_gbp=price) for more, price in (("", 400.0), (" UK", 410.0), (" 2026", 405.0))])


@pytest.mark.parametrize("said", ["Discount Code DYSON20 at checkout", "Discount code applied at checkout"])
def test_a_code_itself_is_no_part_of_the_name(said):
    assert search_words(f"Dyson V15 Detect - {said}") == search_words("Dyson V15 Detect")


@pytest.mark.parametrize("line", ["Live at midnight", "Ends midnight", "Royal Mail Tracked", "Gold members early access"])
def test_only_the_two_shops_that_write_so_have_lines_joined(line):
    name = "Nike Air Jordan 4 Retro 'Bred' Trainers"
    text, _ = flatten_payload(IngestPayload(embeds=[EmbedPayload(title=f"{name}\n{line}", url="https://www.size.co.uk/product/x/1/")]))
    assert f"Title: {name}\n{line}\n" in text


def test_a_goods_word_lets_no_cashback_offer_in():
    assert why_excluded(*deal("£10 cashback on Funko figures", "Quidco"), "hotukdeals-trending-deals")
