"""The UK shops whose own public product list is read once an hour (services/shop_watch.py).

Every one of these answered a plain request with its full list, in pounds, with stock and prices, and does not
forbid it in robots.txt (tested 23 Dec 2026). Sealed, LEGO or limited-edition collections are read, not the whole shop.
A shop that refuses automated readers is not here and must not be worked around: see HANDOFF.md for the list.

Ultimate TCG, Sports Cards Direct, Sports Trading Cards UK, Mania Cards and Pcommando Cards answered 429 ("too many
requests") to the first request for a collection, so only their newest products are read, one small request an hour. That
shows every new listing and misses a restock of something older. If that is refused too, the growing pause applies as to any
other shop; there is no third way to try.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.safe_web import host_of

TCG, TOYS, GAMES, VINYL = "tcg", "toys", "games", "vinyl"
SHOP_GUILD = "Shop watchers"  # the "server" their posts come from
SECOND_GUILD = "Second server"  # what a deal of the second Discord server says instead of its name (services/second_server.py)
MERCHANT_FEEDS = "Merchant feeds"  # the retailers' own affiliate files, counted as one more shop (services/merchant_feeds.py)
SHOP_KINDS = ("new", "restock", "price-drop", "clearance")  # what a shop's posts can be, as in "shop-jadlam-restock"


@dataclass(frozen=True)
class Shop:
    name: str
    base_url: str
    setting: str  # the switch on the Settings page (an attribute of Settings)
    kind: str
    lists: tuple[tuple[str, int], ...]  # (collection, pages of 250 to read); "" is the shop's newest products
    sells: str
    label: str = ""  # a record label's own shop, whose pressings are sold nowhere else: collectors search for them by this name

    @property
    def pages_only(self) -> bool:
        """Its robots.txt rules out the product lists but not the sitemap and the product pages (services/vinyl_drops.py)."""
        return not self.lists


SHOPS: tuple[Shop, ...] = (
    Shop("Total Cards", "https://totalcards.net", "shop_watch_totalcards", TCG, (("", 1),), "Trading cards"),
    Shop("Titan Cards", "https://titancards.co.uk", "shop_watch_titancards", TCG,
         (("pokemon-sealed-products", 3), ("one-piece-card-game", 1)), "Sealed Pokémon and One Piece"),
    Shop("Double Sleeved", "https://www.doublesleeved.co.uk", "shop_watch_doublesleeved", TCG,
         (("pokemon-elite-trainer-box", 1), ("pokemon-booster-box", 1), ("pokemon-collection-boxes", 1)), "Sealed Pokémon"),
    Shop("The Card Vault", "https://www.thecardvault.co.uk", "shop_watch_cardvault", TCG,
         (("pokemon-tcg-sealed-products", 3), ("one-piece-trading-card-game-sealed-products", 1), ("disney-lorcana-tcg", 1)),
         "Sealed Pokémon, One Piece and Lorcana"),
    Shop("Ultimate TCG", "https://www.ultimatetcg.co.uk", "shop_watch_ultimatetcg", TCG, (("", 1),), "Booster boxes, Pokémon and One Piece"),
    # its robots.txt rules out every collection's list ("Disallow: /collections/*/*") but not the shop's newest products
    Shop("Gathering Games", "https://gatheringgames.co.uk", "shop_watch_gatheringgames", TCG, (("", 1),), "Pokémon, Topps and Lorcana"),
    Shop("Romulus Games", "https://www.romulusgames.com", "shop_watch_romulusgames", TCG,
         (("pkm-elite-trainer-boxes", 1), ("pokemon-booster-boxes", 1), ("one-piece-booster-boxes", 1), ("topps-all-products", 1)),
         "Pokémon, One Piece and Topps"),
    Shop("Collectors Edge", "https://www.collectorsedge.co.uk", "shop_watch_collectorsedge", TCG,
         (("sealed", 1), ("pokemon-tcg-collection-boxes", 1)), "Sealed trading cards"),
    Shop("Tokyo Toys", "https://www.tokyotoys.com", "shop_watch_tokyotoys", TCG,
         (("pokemon-tcg", 1), ("one-piece-tcg", 1)), "Pokémon and One Piece cards"),
    # Sports and film cards (tested 23 Dec 2026). uk.topps.com itself refuses automated readers
    Shop("Sports Cards Direct", "https://www.sportscardsdirect.co.uk", "shop_watch_sportscardsdirect", TCG, (("", 1),),
         "Topps, Panini and Upper Deck boxes"),
    Shop("Sports Trading Cards UK", "https://sportstradingcardsuk.com", "shop_watch_sportstradingcardsuk", TCG, (("", 1),),
         "Topps, Panini and Upper Deck boxes"),
    Shop("Jake's Breaks", "https://www.jakesbreaks.co.uk", "shop_watch_jakesbreaks", TCG, (("", 1),), "Topps and Panini boxes"),
    Shop("Mania Cards", "https://maniahobby.com", "shop_watch_maniacards", TCG, (("", 1),), "Topps and Panini boxes"),
    Shop("Pcommando Cards", "https://pcommandocards.co.uk", "shop_watch_pcommando", TCG, (("", 1),), "Topps and Panini boxes"),
    Shop("Kaboom Cards", "https://kaboomcards.co.uk", "shop_watch_kaboomcards", TCG, (("", 1),), "Topps and Panini boxes"),
    Shop("Complete Your Collection", "https://completeyourcollection.co.uk", "shop_watch_completeyourcollection", TCG, (("", 1),),
         "Topps and Panini boxes"),
    Shop("Toy Barnhaus", "https://www.toybarnhaus.co.uk", "shop_watch_toybarnhaus", TOYS, (("lego", 1), ("pokemon", 1)), "LEGO and Pokémon"),
    Shop("BargainMax", "https://www.bargainmax.co.uk", "shop_watch_bargainmax", TOYS, (("lego", 3), ("pokemon", 1)), "Discounted LEGO and Pokémon"),
    Shop("Jadlam", "https://www.jadlamracingmodels.com", "shop_watch_jadlam", TOYS, (("lego-all", 2), ("pokemon-tcg", 1)), "LEGO and Pokémon"),
    Shop("The Game Collection", "https://www.thegamecollection.net", "shop_watch_gamecollection", GAMES,
         (("clearance", 1), ("new-releases", 1), ("lego", 1), ("pokemon", 1)), "Video games, consoles and collector's editions"),
    Shop("Funstock", "https://funstock.co.uk", "shop_watch_funstock", GAMES, (("pre-order-1", 1),), "Retro games and handhelds"),
    Shop("Recordstore", "https://recordstore.co.uk", "shop_watch_recordstore", VINYL, (("signed-pre-orders", 1), ("exclusive", 4)),
         "Signed and exclusive vinyl"),
    Shop("Assai Records", "https://assai.co.uk", "shop_watch_assai", VINYL, (("assai-exclusives", 1),), "Signed and exclusive vinyl"),
    Shop("Crash Records", "https://www.crashrecords.co.uk", "shop_watch_crashrecords", VINYL, (("dinked-exclusive-editions", 1),),
         "Limited Dinked vinyl"),
    # Labels that press their own numbered or limited editions (robots.txt read 24 Dec 2026, services/vinyl_drops.py)
    Shop("Bad World", "https://bad-world.co.uk", "shop_watch_badworld", VINYL, (("", 1),), "Limited vinyl drops: told at once, no searches for new ones",
         label="Bad World"),
    Shop("Blood Records", "https://blood-records.co.uk", "shop_watch_bloodrecords", VINYL, (), "Numbered vinyl drops: told at once, no searches",
         label="Blood Records"),
)


def shop_channel(shop: str, kind: str) -> str:
    """The channel name a shop's posts come in under, "shop-the-card-vault-restock"."""
    return f"shop-{re.sub(r'[^a-z0-9]+', '-', shop.lower()).strip('-')}-{kind}"


_BUCKETS = {shop_channel(name, "new").removesuffix("-new") for name in (*(s.name for s in SHOPS), MERCHANT_FEEDS)}
_KIND_RE = re.compile(rf"-(?:{'|'.join(SHOP_KINDS)})$")


def shop_bucket(channel: str) -> str:
    """"shop-jadlam" for all of Jadlam's posts; "" for any other channel, such as Discord's own #shop-disney-online."""
    name = _KIND_RE.sub("", channel or "")
    return name if name in _BUCKETS else ""


_PAGES_ONLY = {host_of(s.base_url).removeprefix("www.") for s in SHOPS if s.pages_only}


def product_data_allowed(url: str) -> bool:
    """False where the shop's robots.txt asks robots to stay off "/products/<name>.js": only the page itself is read there."""
    return host_of(url).removeprefix("www.") not in _PAGES_ONLY


_NAMES = {host_of(s.base_url).removeprefix("www."): s.name for s in SHOPS}


def shop_name(url: str) -> str:
    """"Jadlam" for a jadlamracingmodels.com link, so a shop has one name whoever posts it. "" for a shop not read here."""
    return _NAMES.get(host_of(url).removeprefix("www."), "")


# Shops whose name the app may use, by their real web address. Any other shop is shown by its address: a name taken from the
# first part of an address would let "argos.deals-today.co.uk" call itself Argos in an alert with a Buy button.
_KNOWN = {
    "amazon.co.uk": "Amazon UK", "amazon.com": "Amazon", "amazon.de": "Amazon", "amazon.fr": "Amazon", "amazon.es": "Amazon",
    "amazon.it": "Amazon", "amazon.nl": "Amazon", "amazon.ie": "Amazon", "amazon.co.jp": "Amazon Japan", "argos.co.uk": "Argos",
    "johnlewis.com": "John Lewis", "currys.co.uk": "Currys", "smythstoys.com": "Smyths", "lego.com": "LEGO", "boots.com": "Boots",
    "very.co.uk": "Very", "littlewoods.com": "Littlewoods", "asda.com": "Asda", "tesco.com": "Tesco", "sainsburys.co.uk": "Sainsburys",
    "waitrose.com": "Waitrose", "morrisons.com": "Morrisons", "aldi.co.uk": "Aldi", "lidl.co.uk": "Lidl", "costco.co.uk": "Costco",
    "marksandspencer.com": "Marks & Spencer", "next.co.uk": "Next", "debenhams.com": "Debenhams", "selfridges.com": "Selfridges",
    "harrods.com": "Harrods", "houseoffraser.co.uk": "House of Fraser", "frasers.com": "Frasers", "flannels.com": "Flannels",
    "sportsdirect.com": "Sports Direct", "jdsports.co.uk": "JD Sports", "game.co.uk": "GAME", "playstation.com": "PlayStation Direct",
    "xbox.com": "Xbox", "microsoft.com": "Microsoft", "nintendo.com": "Nintendo", "nintendo.co.uk": "Nintendo", "apple.com": "Apple",
    "samsung.com": "Samsung", "dyson.co.uk": "Dyson", "ao.com": "AO", "diy.com": "B&Q", "screwfix.com": "Screwfix",
    "toolstation.com": "Toolstation", "halfords.com": "Halfords", "homebase.co.uk": "Homebase", "wickes.co.uk": "Wickes",
    "robertdyas.co.uk": "Robert Dyas", "dunelm.com": "Dunelm", "ikea.com": "IKEA", "therange.co.uk": "The Range", "wilko.com": "Wilko",
    "bmstores.co.uk": "B&M", "studio.co.uk": "Studio", "wayfair.co.uk": "Wayfair", "superdrug.com": "Superdrug",
    "lookfantastic.com": "Lookfantastic", "theperfumeshop.com": "The Perfume Shop", "hmv.com": "HMV", "waterstones.com": "Waterstones",
    "whsmith.co.uk": "WHSmith", "zavvi.com": "Zavvi", "topps.com": "Topps", "launchesuk.topps.com": "Topps UK", "panini.co.uk": "Panini",
    "paninistore.com": "Panini", "pokemoncenter.com": "Pokemon Center", "disneystore.co.uk": "Disney Store",
    "shopdisney.co.uk": "Disney Store", "thetoyshop.com": "The Entertainer", "hamleys.com": "Hamleys", "character.com": "Character",
    "forbiddenplanet.com": "Forbidden Planet", "magicmadhouse.co.uk": "Magic Madhouse", "chaoscards.co.uk": "Chaos Cards",
    "zatu.com": "Zatu Games", "board-game.co.uk": "Zatu Games", "overlordgames.co.uk": "Overlord Games",
    "hodgestradingcards.co.uk": "Hodges Trading Cards", "bournetoys.co.uk": "Bourne Toys", "jellycat.com": "Jellycat",
    "funko.com": "Funko", "warhammer.com": "Warhammer", "richersounds.com": "Richer Sounds", "ebuyer.com": "Ebuyer", "scan.co.uk": "Scan",
    "overclockers.co.uk": "Overclockers UK", "box.co.uk": "Box", "laptopsdirect.co.uk": "Laptops Direct", "cclonline.com": "CCL",
    "hughes.co.uk": "Hughes", "prodirectsport.com": "Pro:Direct", "nike.com": "Nike", "adidas.co.uk": "Adidas", "size.co.uk": "Size?",
    "endclothing.com": "END.", "hotukdeals.com": "HotUKDeals",
    # Sneakers and streetwear (28 Dec 2026): labels' own shops and shops that sell at the shop's price. No resellers (Kick Game, StockX, Laced)
    "palaceskateboards.com": "Palace", "supreme.com": "Supreme", "corteiz.com": "Corteiz", "crtz.xyz": "Corteiz", "doverstreetmarket.com": "Dover Street Market", "kith.com": "Kith",
    "offspring.co.uk": "Offspring", "footpatrol.com": "Footpatrol", "office.co.uk": "Office", "schuh.co.uk": "Schuh", "footlocker.co.uk": "Foot Locker", "footasylum.com": "Footasylum",
    "bstn.com": "BSTN", "sneakersnstuff.com": "Sneakersnstuff", "nakedcph.com": "Naked", "18montrose.com": "18 Montrose", "mrporter.com": "Mr Porter", "net-a-porter.com": "Net-a-Porter",
    "newbalance.co.uk": "New Balance", "asics.com": "Asics", "ugg.com": "UGG", "saucony.com": "Saucony", "stoneisland.com": "Stone Island", "stussy.co.uk": "Stussy", "stussy.com": "Stussy",
    "representclo.com": "Represent", "bape.com": "Bape", "thenorthface.co.uk": "The North Face", "arcteryx.com": "Arc'teryx", "slamcity.com": "Slam City Skates", "patta.nl": "Patta",
    "prodirectbasketball.com": "Pro:Direct", "prodirectrunning.com": "Pro:Direct", "prodirectfit.com": "Pro:Direct", "adidas.com": "Adidas", "converse.com": "Converse", "vans.co.uk": "Vans",
    "salomon.com": "Salomon", "birkenstock.com": "Birkenstock", "crocs.co.uk": "Crocs",
    # The resell lanes (24 Dec 2026). No marketplaces: there a stranger's price would pass for a shop's. One company has one name,
    # also where it has two addresses, because a price needs two *other* shops: Games Workshop's old addresses and Black Library's now
    # lead to warhammer.com, and Shark's and Ninja's to one shop. (brokenbinding.com is not The Broken Binding.)
    "popmart.com": "Pop Mart", "games-workshop.com": "Warhammer", "blacklibrary.com": "Warhammer", "elementgames.co.uk": "Element Games",
    "waylandgames.co.uk": "Wayland Games", "firestormgames.co.uk": "Firestorm Games", "goblingaming.co.uk": "Goblin Gaming",
    "goldsborobooks.com": "Goldsboro Books", "thebrokenbinding.co.uk": "The Broken Binding", "thebrokenbindingsub.com": "The Broken Binding",
    "illumicrate.com": "Illumicrate", "fairyloot.com": "FairyLoot", "foliosociety.com": "The Folio Society",
    "roughtrade.com": "Rough Trade", "banquetrecords.com": "Banquet Records", "normanrecords.com": "Norman Records",
    "shopto.net": "ShopTo", "superraregames.com": "Super Rare Games", "creations.mattel.com": "Mattel Creations", "thefragranceshop.co.uk": "The Fragrance Shop",
    "escentual.com": "Escentual", "sharkninja.co.uk": "SharkNinja", "sharkclean.co.uk": "SharkNinja", "ninjakitchen.co.uk": "SharkNinja",
    "oralb.co.uk": "Oral-B", "ghdhair.com": "ghd", **_NAMES,
}


def known_shop(url: str) -> str:
    """"Argos" for argos.co.uk and any address under it (direct.asda.com is Asda); "" for a shop the app does not know."""
    parts = host_of(url).split(".")
    return next((name for i in range(len(parts) - 1) if (name := _KNOWN.get(".".join(parts[i:])))), "")


def _plain(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", (name or "").lower().replace("é", "e").replace("'", ""))
    return "".join(w for w in words if w not in {"uk", "gb", "co", "com", "www", "the", "toys", "online", "store", "shop", "direct", "official", "ltd"})


_KNOWN_PLAIN = {_plain(name) for name in _KNOWN.values()} - {""}


def is_known_name(name: str) -> bool:
    """Whether a name reads as one of the shops above: "Argos UK", "argos.co.uk"."""
    return _plain(name) in _KNOWN_PLAIN


def sold_by_known_shop(url: str, retailer: str = "", seller: str = "") -> bool:
    """The price is that shop's own: not a stranger's at Amazon's address, and not whatever merchant a HotUKDeals post links to."""
    if not known_shop(url) or "amazon." in url and seller and "amazon" not in seller.lower():
        return False
    merchant, _, by_way_of = (retailer or "").partition(" (via ")
    return is_known_name(merchant) if by_way_of else "hotukdeals." not in host_of(url)


def only_an_address(shop: str) -> bool:
    """A shop the app does not know is shown by its address, "cards-4-less.co.uk", and never counts as proof of a price."""
    return bool(re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", shop or ""))
