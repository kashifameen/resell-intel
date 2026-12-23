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
from urllib.parse import urlsplit

TCG, TOYS, GAMES, VINYL = "tcg", "toys", "games", "vinyl"
SHOP_GUILD = "Shop watchers"  # the "server" their posts come from
SHOP_KINDS = ("new", "restock", "price-drop", "clearance")  # what a shop's posts can be, as in "shop-jadlam-restock"


@dataclass(frozen=True)
class Shop:
    name: str
    base_url: str
    setting: str  # the switch on the Settings page (an attribute of Settings)
    kind: str
    lists: tuple[tuple[str, int], ...]  # (collection, pages of 250 to read); "" is the shop's newest products
    sells: str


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
    Shop("Recordstore", "https://recordstore.co.uk", "shop_watch_recordstore", VINYL, (("signed-pre-orders", 1), ("exclusive", 1)),
         "Signed and exclusive vinyl"),
    Shop("Assai Records", "https://assai.co.uk", "shop_watch_assai", VINYL, (("assai-exclusives", 1),), "Signed and exclusive vinyl"),
    Shop("Crash Records", "https://www.crashrecords.co.uk", "shop_watch_crashrecords", VINYL, (("dinked-exclusive-editions", 1),),
         "Limited Dinked vinyl"),
)


def shop_channel(shop: str, kind: str) -> str:
    """The channel name a shop's posts come in under, "shop-the-card-vault-restock"."""
    return f"shop-{re.sub(r'[^a-z0-9]+', '-', shop.lower()).strip('-')}-{kind}"


_BUCKETS = {shop_channel(s.name, "new").removesuffix("-new") for s in SHOPS}
_KIND_RE = re.compile(rf"-(?:{'|'.join(SHOP_KINDS)})$")


def shop_bucket(channel: str) -> str:
    """"shop-jadlam" for all of Jadlam's posts; "" for any other channel, such as Discord's own #shop-disney-online."""
    name = _KIND_RE.sub("", channel or "")
    return name if name in _BUCKETS else ""


_NAMES = {(urlsplit(s.base_url).hostname or "").removeprefix("www."): s.name for s in SHOPS}


def shop_name(url: str) -> str:
    """"Jadlam" for a jadlamracingmodels.com link, so a shop has one name whoever posts it. "" for a shop not read here."""
    return _NAMES.get((urlsplit(url or "").hostname or "").lower().removeprefix("www."), "")
