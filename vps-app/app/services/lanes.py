"""Which of the resell lanes a product belongs to: Jellycat, Pop Mart, Warhammer, books, vinyl, games, fragrance, beauty tech, sneakers, streetwear.

Asked in two places. ``edition_guard`` compares what sets two editions of one lane apart, and ``search_guard`` holds each lane to a few
paid searches. A title says it best. The shop and the channel only help where the title does not (a book is seldom called a book).
What is worn has a module of its own, streetwear.py: which one it is and whether it may sell for more. ``edition_guard`` knows nothing of it.
"""

from __future__ import annotations

import re
from functools import lru_cache

from app.services import streetwear
from app.services.shop_list import host_of

JELLYCAT, POPMART, WARHAMMER, BOOK, VINYL, GAME, FRAGRANCE, BEAUTY_TECH = _GOODS = (
    "jellycat", "popmart", "warhammer", "book", "vinyl", "game", "fragrance", "beauty_tech")
SNEAKERS, STREETWEAR = WORN = streetwear.SNEAKERS, streetwear.CLOTHES
ALL = (*_GOODS, *WORN)
NAMES = {JELLYCAT: "Jellycat", POPMART: "Pop Mart", WARHAMMER: "Warhammer", BOOK: "Books", VINYL: "Vinyl", GAME: "Games",
         FRAGRANCE: "Fragrance", BEAUTY_TECH: "Shark, Ninja, Dyson, Oral-B", SNEAKERS: "Sneakers", STREETWEAR: "Streetwear"}


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.IGNORECASE)


_TITLE = {
    JELLYCAT: _rx(r"jelly\s?cat"),
    POPMART: _rx(r"pop\s?mart|labubu|zimomo|skull\s?panda|hirono|cry\s?baby|dimoo|(?:mega\s+|space\s+){1,2}molly|hacipupu|pucky|"
                 r"twinkle\s+twinkle|peach\s+riot|(?:molly|the\s+monsters)(?=.*\b(?:blind|series|plush|pendants?|whole\s+set|400\s?%|1000\s?%))"),
    WARHAMMER: _rx(r"war\s?hammer|games\s+workshop|black\s+library|horus\s+heresy|age\s+of\s+sigmar|kill\s?team|combat\s+patrol|adeptus|"
                   r"astartes|battle\s?force|necromunda|blood\s+bowl|imperial\s+knights?|40k|40,000"),
    BOOK: _rx(r"hard\s?(?:back|cover)|paper\s?back|(?:sprayed|sten?cil+ed|painted|gilt)\s+edges?|folio\s+society|fairy\s?loot|illumicrate|"
              r"owl\s?crate|goldsboro|broken\s+binding|slip\s?cased?|1st/1st|book\s?plate|leather\s?bound|minalima|novel|"
              r"first\s+(?:edition|printing)"),
    VINYL: _rx(r"vinyl|(?:\d\s?x?\s?)?lp|\d\s?x?\s?lps|picture\s+disc|zoetrope"),
    GAME: _rx(r"ps\s?[1-5]|play\s?station(?:\s?\d)?|xbox|(?:nintendo\s+)?switch(?:\s?2)?|3ds|wii(?:\s?u)?"),
    FRAGRANCE: _rx(r"eau\s+de\s+(?:parfum|toilette|cologne)|ed[tpc]|parfum|perfume|cologne|after\s?shave|fragrance"),
    BEAUTY_TECH: _rx(r"dyson|shark|ninja|oral[\s-]?b|ghd"),
}
_TOY_VINYL_RE = _rx(r"vinyl\s+(?:plush|face|figures?|dolls?|toys?|pendants?)|funko|flooring|wallpaper|sticker")
# HMV sells Funko's figures as "Pop Vinyl", without the maker's name. "K-Pop Vinyl", "Pop Vinyl LP" and "Pop Vinyl 12 inch" are records
_POP_FIGURE_RE = re.compile(r"(?<![\w-])pop!?\s+vinyls?(?!\w)", re.IGNORECASE)
_RECORD_WORD_RE = _rx(r"(?:\d\s?x?\s?)?lps?|eps?|(?:7|12)(?:\s?-?\s?inch|\s?\"|\s?'')|colou?red|pressing|repress(?:ed)?|reissue|records?(?!\s+player)|albums?|singles?|soundtrack|"
                      r"gatefold|picture\s+disc|zoetrope|splatter|marbled?|(?:140|180)\s?g(?:ram)?|rsd")
# Things of another kind that carry a lane's word
_NOT_A_LANE_RE = _rx(r"lego|ninjago|pok[eé]mon|tcg|funko|topps|panini|playmobil|monopoly|jigsaw|puzzle|cricut|littlest\s+pet\s+shop|"
                     r"(?:barbie|monster\s+high|american\s+girl)(?=.*\bdolls?\b)")
_CARD_GAME_RE = _rx(r"magic\s*:?\s*the\s+gathering|mtg|lorcana|riftbound|star\s+wars\s*:?\s+unlimited|yu[\s-]?gi[\s-]?oh|card\s+game|commander\s+decks?|"
                    r"booster\s+(?:box(?:es)?|packs?|bundles?|displays?|cases?)")
_NO_CARDS_RE = _rx(r"hard\s?(?:back|cover)|paper\s?back|manga|graphic\s+novel|steel\s?book|ps\s?[1-5]|xbox|(?:nintendo\s+)?switch(?:\s?2)?")  # a book or a video game of one
_PLAYED_ON_RE = _rx(r"ps\s?[45]|play\s?station|xbox|(?:nintendo\s+)?switch(?:\s?2)?|video\s?games?")  # a console, or something for one (_CONSOLE_RE below: only which of them)
_GAME_TOO_RE = _rx(r"ps\s?[45]|play\s?station|xbox|nintendo|switch(?:\s?2)?|pc")
_APPLIANCE_RE = _rx(r"dyson|oral[\s-]?b|ghd|(?:shark|ninja)\b(?=.*\b(?:vacuum|hoover|hair|dryer|styler|flexstyle|speedstyle|cryoglow|mask|fan|"
                    r"mop|cordless|blender|creami|slushi|swirl|fryer|grill|coffee|luxe|pan|pot|cooker|processor|bbq|oven|chillpill|"
                    r"[a-z]{2}\d{3}\w*))")

_SHOPS = {"jellycat.com": JELLYCAT, "popmart.com": POPMART, "warhammer.com": WARHAMMER, "blacklibrary.com": WARHAMMER,
          "elementgames.co.uk": WARHAMMER, "waylandgames.co.uk": WARHAMMER, "waterstones.com": BOOK, "goldsborobooks.com": BOOK,
          "thebrokenbinding.co.uk": BOOK, "illumicrate.com": BOOK, "fairyloot.com": BOOK, "foliosociety.com": BOOK,
          "blood-records.co.uk": VINYL, "bad-world.co.uk": VINYL, "theperfumeshop.com": FRAGRANCE, "thefragranceshop.co.uk": FRAGRANCE}


# These sell cards, board games, toys and pens too. So a title from there that names no lane is held to the lane's few searches, but it needs no edge
_SELL_ALL_SORTS = ("elementgames.co.uk", "waylandgames.co.uk", "waterstones.com")


def other_goods(title: str) -> bool:
    """LEGO, cards, Funko, a doll: another kind of thing, whatever lane's word is in its name."""
    text = title or ""
    return bool(_NOT_A_LANE_RE.search(text) or _CARD_GAME_RE.search(text) and not _NO_CARDS_RE.search(text))


@lru_cache(8192)
def lanes(title: str) -> frozenset[str]:
    """The lanes a title names by itself. Usually none or one."""
    text = (title or "").replace("’", "'")
    worn = streetwear.kind_of(text)
    if other_goods(text):
        return frozenset({worn} if worn else ())  # "adidas x Pokémon Superstar", "Nike x LEGO Air Max"
    found = {lane for lane, words in _TITLE.items() if words.search(text)}
    if VINYL in found and (POPMART in found or _TOY_VINYL_RE.search(text) or (_POP_FIGURE_RE.search(text) and not _RECORD_WORD_RE.search(text))):
        found.discard(VINYL)
    if WARHAMMER in found and _GAME_TOO_RE.search(text):
        found.discard(WARHAMMER)  # a video game of it
    if GAME in found:
        found.discard(BOOK)
    if BEAUTY_TECH in found and not _APPLIANCE_RE.search(text):
        found.discard(BEAUTY_TECH)
    if JELLYCAT in found or POPMART in found:
        found &= {JELLYCAT, POPMART}
    return frozenset(found or ({worn} if worn else ()))


def is_worn(title: str) -> bool:
    """A shoe or a garment of a maker the app knows."""
    return bool(lanes(title) & set(WORN))


def lane_of(title: str, url: str = "") -> str:
    """The one lane a post belongs to, or "". The shop decides where the title names none."""
    named = lanes(title)
    for lane in ALL:
        if lane in named:
            return lane
    if other_goods(title):
        return ""
    host = host_of(url)
    return next((lane for shop, lane in _SHOPS.items() if host == shop or host.endswith("." + shop)), "")


# ---- worth a paid search? ----------------------------------------------------------------------------------------
# At a £30 bar an ordinary £25 Jellycat has to sell for £68 and a £14 blind box for £56: they never do. What does is retired, signed,
# numbered, a whole set, or well under its old price. So a post is asked for that first, which is free (services/fast_price.py).
# Dyson, ghd, Shark, Oral-B and Ninja are ordinary branded goods and are asked for no edge: one that says what it cost before is priced
# like any other post (``reduced_machine``), one that does not is held to its lane's few searches (owner, 25 Dec).
DIGITAL, NO_EDGE, PART, SAMPLE, COPY, NEVER, UNSAID = REASONS = (
    "digital_code", "lane_no_edge", "lane_accessory", "lane_sample", "lane_copy", "lane_never_sells", "lane_no_size_given")
CHEAPER_BY = {JELLYCAT: 30, POPMART: 30, WARHAMMER: 30, BOOK: 30, VINYL: 30, FRAGRANCE: 40, BEAUTY_TECH: 25}  # % under the old price
REFILLS_FROM = 20.0  # £; below that a pack of refills cannot make anything
CONSOLES_FROM = 100.0  # £; no console or headset is sold new for less, and hardly a download costs as much
NO_DOWNLOAD_FROM = 140.0  # £; none at all does, so said_elsewhere.py calls nothing a download from here on: "Xbox Series X Diablo IV Bundle" at the Microsoft Store
MACHINES_FROM, NO_PART_FROM = 60.0, 150.0  # £; no part costs more than the second; between the two the title has to say that it is the machine

_PLAYER_RE = _rx(r"turn\s?tables?|record\s+players?")  # "Audio-Technica AT-LP60 Vinyl Turntable" is a machine, not a record
_EDITION_RE = _rx(
    r"(?:limited|ltd|special|collector'?s?|exclusive)[\s-]+(?:\w+\s+)?ed(?:itio)?ns?|limited\s+(?:pressing|run|vinyl|(?:\d\s?x?\s?)?lps?|to\s+\d[\d,]*)|"
    r"(?:hand[\s-]?)?signed|autographed|numbered|"
    r"exclusives?(?!\s+(?:offers?|deals?|prices?|discounts?|codes?|access|drops?|restocks?|sales?|savings?))")
_COPY_NUMBER_RE = re.compile(r"(?<![\d/.])(?!20\d\d/20\d\d)\d{1,5}\s?/\s?[1-9]\d{2,4}(?![\d/])")  # "No. 123/500"
_FEW_MADE_RE, _BY_CHANCE_RE = _rx(r"limited|ltd|edition\s+of"), _rx(r"blind|series|secret|chase|chance|odds")  # for Pop Mart's numbers
_EDGES = {
    JELLYCAT: _rx(r"retired|retiring|event|diner|fish\s*(?:&|and|'?n'?)\s*chips|patisserie|pop[\s-]?up"),
    POPMART: _rx(r"retired|mega|(?:400|1000)\s?%|(?<!chance of )(?<!chance of a )(?<!chance of the )(?:secret|chase)(?!\s+(?:gallery|chance|odds))|"
                 r"(?:whole|full|complete)\s+(?:set|case|box)|sealed\s+(?:case|set|display|carton)|set\s+of\s+\d+|"
                 r"(?:case|box|display)\s+of\s+(?:[6-9]|1\d|2[0-4])|(?:[6-9]|1\d|2[0-4])\s*(?:pcs|pieces|(?:blind\s+)?boxes)|event"),
    WARHAMMER: _rx(r"battle\s?force|army\s+set|made\s+to\s+order|store\s+anniversary|commemorative|event"),
    BOOK: _rx(r"(?:sprayed|sten?cil+ed|painted|gilt|gilded|decorated|digitally\s+printed)\s+(?:page\s+)?edges?|slip\s?cased?|box(?:ed)?\s?set|"
              r"complete\s+set|fairy\s?loot|illumicrate|owl\s?crate|goldsboro|broken\s+binding|folio(?:\s+society)?|1st/1st|leather\s?bound"),
    VINYL: _rx(r"zoetrope|picture\s+disc|liquid[\s-]?filled|box(?:ed)?\s?set|rsd|record\s+store\s+day|dinked|assai|blood\s+records|bad\s+world|test\s+pressing"),
    FRAGRANCE: _rx(r"gift\s?-?\s?sets?|coffret"),
}

# It comes with the product: "Air Styler with 5 Attachments, Travel Case", and for a code or a sample only "LP + free download code"
_LISTED_RE = re.compile(r"(?:(?<!\w)(?:with|w/|incl?\w*|plus|and)|[+&,(|])\s*(?:[\w'.-]+\s+){0,3}$|(?<!\d)\d{1,4}\s*x?\s*(?:\w+\s+){0,2}$", re.IGNORECASE)
_COMES_WITH_RE = re.compile(r"(?:(?<!\w)(?:with|w/|incl?\w*|plus)|[+&])\s*[(\[]?(?:(?:an?|the|free|bonus|mp3|digital|full|\d{1,4}\s?x?)\s+){0,3}$", re.IGNORECASE)
_DIGITAL_RE = _rx(
    r"(?:steam|epic(?:\s+games)?|gog|ubisoft|uplay|battle\.?net|xbox(?:\s+(?:live|one|series\s+[xs/| ]+))?|psn|playstation|ps[45]|nintendo|switch(?:\s?2)?|e-?shop|"
    r"microsoft|windows|pc|mac|game|activation|licen[cs]e|product|cd|album|instant)\s+(?:(?:digital|download|activation|game|product|redeem)\s+)?"
    r"(?:keys?(?!\s*-?\s*cards?)|codes?|downloads?)|"
    r"digital\s+(?:downloads?|codes?|keys?|deluxe|copy|game)|download\s+(?:codes?|keys?)|e-?gift\s+(?:cards?|codes?)|windows\s+1\d\s+(?:\w+\s+){1,2}keys?|"
    r"(?:nintendo\s+e-?shop|playstation\s+store|xbox\s+store|steam\s+store)")
# A membership comes as a code as well: "Xbox Game Pass Essentials - 3 Months". Only where the title begins with it: "PlayStation Portal - 3 Months PlayStation Plus"
_MEMBERSHIP = r"(?:game\s?pass|switch\s+online|(?:ps|playstation)\s?plus)"
_MEMBERSHIP_RE = re.compile(rf"\W*(?:\d{{1,2}}[\s-]?(?:months?|days?|years?)\s+(?:of\s+)?)?(?:(?:microsoft|sony|xbox|nintendo)\s+){{0,2}}{_MEMBERSHIP}(?!\w)", re.IGNORECASE)
_VPN_RE = re.compile(r"\W*(?:\d{1,2}[\s-]?(?:months?|years?)\s+(?:of\s+)?)?(?:proton|nord|express|surfshark|cyber\s?ghost|pure|hotspot\s+shield|private\s+internet\s+access|ip\s?vanish|mullvad)\s?-?\s?vpn\b(?!.*\b(?:routers?|aircove|wi-?fi|mesh)\b)", re.IGNORECASE)
_A_STAY_RE = re.compile(  # "4 Night Rockley Park Stay | Poole"; not "12 Nights of Christmas ...", "5 Nights at Freddy's", "3 Night Lights"
    r"^\W*\d{1,2}\s?-?\s?nights?\s+(?!(?:of|to|at|in|before|until|lights?|trial|cream)\b)(?:[\w'’&,.-]+\s+){0,6}?(?:stay|break|getaway)\b(?![\w-])"
    r"(?!.*\b(?:calendar|vinyl|lp|puzzle|game|ps[45]|switch|xbox|funko|lego|playset|plush|book|dvd|blu-?ray)\b)", re.IGNORECASE)
_PLAYS_WITH_RE = _rx(r"portal|(?:ps\s?)?vr\s?2?|dualsense|dualshock|joy-?\s?cons?|(?:game)?pads?|wallet|holder|case")
_FOR_HOW_LONG_RE = _rx(r"\d{1,3}[\s-]?(?:months?|days?|years?)|(?:membership|subscription)s?(?!\s+(?:needed|required))")


def _only_a_membership(text: str) -> bool:
    """Nothing to hold comes with it, not even in words this list lacks: "Xbox Game Pass Ultimate 3 Months + Backbone One"."""
    m = _MEMBERSHIP_RE.match(text)
    return bool(m and _FOR_HOW_LONG_RE.search(text) and not _JOINED_RE.search(re.sub(r"(?i)[+&]\s*expansion\s+pack\b", " ", text[m.end():]))
                and not any(rx.search(text) for rx in (_PLAYS_WITH_RE, _BOXED_RE, _HARDWARE_RE, _CONSOLE_RE)))


# A console sold with a game to download, a record with an MP3 code: the box is what is sold
_BOXED_RE = _rx(r"consoles?|controllers?|headsets?|vinyl|(?:\d\s?x?\s?)?lps?|blu-?ray|hard\s?(?:back|cover)")
# Mostly a box too, but not when the title ends in "Digital Download" (as said_elsewhere.py writes behind a download shop's): "PS5 Hazelight Bundle"
_TOLD_A_DOWNLOAD_RE = re.compile(r"(?<!\bwith)(?<!\band)(?<!\bplus)(?<!\bfree)(?<!\bbonus)(?<![+&])\s+digital\s+download$", re.IGNORECASE)
_BOXED_AS_A_RULE_RE = _rx(r"(?:switch(?:\s?2)?|ps\s?5|xbox)(?!\w).*(?<!\w)bundle|steelbook|collector'?s\s+edition")
# In such a bundle the game's name often stands between the two: "Switch 2 + Mario Kart World (Digital Download)"
_CONSOLE_RE = _rx(r"switch\s?(?:2|oled|lite)|(?:ps|play\s?station)\s?5|xbox\s+series\s+[xs]|(?:meta|oculus)\s+quest|steam\s+deck|rog\s+(?:xbox\s+)?ally|legion\s+go")
_HARDWARE_RE = _rx(r"(?:rtx|gtx|rx)\s?\d{3,4}\w*|ryzen|core\s+(?:i\d|ultra)|ssd|micro\s?sd|racing\s+wheel|keyboard|laptop|headphones|ear\s?buds|airpods|beats\s+(?:studio|solo|fit)|"
                   r"smart\s?watch|garmin|funko|plush|lego\b(?=.*\b\d{5}\b).*?\d{5}")
_JOINED_RE = re.compile(r"(?<!\w)(?:with|w/|incl?\w*|plus|and)(?!\w)|[+&]", re.IGNORECASE)
_E_BOOK_RE = _rx(r"e-?books?|audio\s?books?|kindle\s+edition|mp3")
_PAPERBACK_RE = _rx(r"paper\s?backs?|mass\s+market|mmpb")
_CD_RE = re.compile(r"\s[-–]\s.*(?<!\w)(?:\d\s?x?\s?)?cds?\W*$|(?<!\w)(?:audio\s+cds?|cd\s+(?:album|single|digipak))(?!\w)|[(\[]\s*(?:\d\s?x?\s?)?cds?\s*[)\]]", re.IGNORECASE)
_SIGNED_RE = _rx(r"(?:hand[\s-]?)?signed|autographed")
_RECORD_RE = _rx(r"vinyl|(?:\d\s?x?\s?)?lps?|box\s?set|dvd|players?|boom\s?box|radio|stereo|hi-?fi|system")
_JELLYCAT_NEVER_RE = _rx(r"(?:board\s?)?books?|soothers?|comforters?|blankies?")
_TOY_EXTRA_RE = _rx(
    r"outfits?|clothes|clothing|(?:protective|display|clear|acrylic|carry(?:ing)?|travel|storage|earphone|airpods?|phone)\s+(?:cases?|covers?|pouch|stands?)|"
    r"dust\s?-?\s?(?:covers?|bags?)|empty\s+box|(?:box|card)\s+only|for\s+(?:\w+\s+){0,2}labubus?")
_COPY_RE = _rx(r"la\s?fu\s?fu|replicas?|fakes?|knock-?\s?offs?|dupes?|look-?\s?alikes?|inspired\s+(?:by|labubu|fragrance|perfume)|smells?\s+like|unbranded|"
               r"labubu[\s-]+(?:style|type|like)")
_AIRWRAP_DUPE_RE = _rx(r"(?:dyson(?:'s)?\s+)?(?:airwrap|supersonic|airstrait|corrale)\s+(?:dupe|look-?\s?alike|alternative)")  # what people call a genuine Shark
_OWN_REPLICA_RE = re.compile(r"\breplicas?\b(?!\s+of\b)(?=.*\bmargiela\b)|(?<=\bmargiela )replica\b(?!\s+of\b)", re.IGNORECASE)  # the name of Margiela's own perfumes
_SAMPLE_RE = _rx(r"testers?|decants?|decanted|samples?|vials?|miniatures?")
_BODY_SPRAY_RE = _rx(r"body\s+(?:sprays?|mists?)|hair\s+mists?")
_FITS_RE = _rx(r"compatible\s+with|(?:replacement|spare)\s+(?:parts?|heads?|filters?|stylus|batter(?:y|ies)|brush\w*|blades?|jugs?|cups?|lids?)|spares|"
               r"(?:for|fits?)\s+(?:the\s+|your\s+|use\s+with\s+)?(?:dyson|shark|ninja|oral[\s-]?b|ghd|jelly\s?cat)")
_PART_RE = _rx(
    r"(?:tooth\s?brush\s+|brush\s+|cleaner\s+|refill\s+|roller\s+)?heads?|(?:hepa\s+)?filters?|attachments?|accessor(?:y|ies)|nozzles?|(?:soft\s+)?rollers?|tool\s+(?:kits?|sets?)|"
    r"batter(?:y|ies)|chargers?|docks?|stands?(?!\s+(?:mixer|fan))|(?:carry|carrying|storage|travel)\s+(?:cases?|bags?|pouch)|barrels?|pints?|tubs?|lids?|wand|hose")
_MACHINE_RE = _rx(r"tooth\s?brush(?:es)?(?!\s+heads?)|io\s?(?:series\s?)?\d+|vacuum(?:\s+cleaner)?|hoover|purifier|fan|hair\s?dryer|supersonic|airwrap|airstrait|corrale|"
                  r"styler|flexstyle|speedstyle|straighteners?|curler|cryoglow|mask|blender|creami\s+\w+|slushi|(?:ice\s+cream|coffee|drinks?|soup)\s+maker|"
                  r"fryer|grill|cooker|oven|processor|mop|steam\s+cleaner|v\d{1,2}s?|gen\s?5\w*|cookware|(?:pan|pot|knife)\s+(?:set|block)|"
                  r"oral[\s-]?b\b.*\bhandles?")
_MODEL_RE = _rx(r"[a-z]{2}\d{3,4}\w*")  # "IW3611UKT", "NC300UK"
_FOR_RE, _COMES_ALONG_RE = _rx(r"for|fits?|compatible|spares?"), _rx(r"gift\s+set|included")
_REFILL_RE = _rx(r"refills?")


def held_lane(title: str, url: str = "") -> str:
    """The lane whose own few paid searches this post would use, or "". Games are searched for like anything else."""
    lane = lane_of(title, url)
    return "" if lane == GAME or (lane == VINYL and _PLAYER_RE.search(title or "")) else lane


def _only_the_shop_says(title: str, url: str) -> bool:
    """Is the lane no more than a guess, from a shop that sells all sorts? (What Waterstones keeps under "/book/" is a book.)"""
    host = host_of(url)
    return not lanes(title) and "/book/" not in url and any(host == shop or host.endswith("." + shop) for shop in _SELL_ALL_SORTS)


def has_edge(title: str, url: str = "") -> bool:
    """The title itself says why it could sell for more than the shop asks: signed, numbered, retired, a whole set, sprayed edges."""
    text, lane = (title or "").replace("’", "'"), held_lane(title, url)
    if not lane or lane == BEAUTY_TECH:
        return False
    if lane in WORN:
        return bool(streetwear.edge(title))
    if lane == FRAGRANCE:
        return bool(_EDGES[lane].search(text))
    if _EDITION_RE.search(text) or (_COPY_NUMBER_RE.search(text) and (
            lane != POPMART or (_FEW_MADE_RE.search(text) and not _BY_CHANCE_RE.search(text)))):  # a blind box's "1/144" is the chance of the secret
        return True
    return any(_EDGES[each].search(text) for each in {lane, *lanes(title)} if each in _EDGES)


def _only_a_part(text: str, words: re.Pattern) -> bool:
    """"Oral-B iO Brush Heads 8 pack", "Dyson V11 Filter". Not "Shark FlexStyle Air Styler with 5 Attachments"."""
    part = words.search(text)
    if part is None:
        return False
    machine = None
    for machine in _MACHINE_RE.finditer(text[:part.start()]):
        pass
    return machine is None or not _LISTED_RE.search(text[machine.end():part.start()])


def _whole_machine(text: str, price: float | None) -> bool:
    """The machine itself, though its name holds a part: "Dyson V15 Detect Submarine Wet Roller Head Cordless Vacuum". Asked only at a
    price such a machine has, so that heads, filters and tubs with the machine's name on them stay out."""
    part = _PART_RE.search(text)
    if part is None or not price or price < MACHINES_FROM or price >= NO_PART_FROM:
        return bool(price and price >= NO_PART_FROM)
    before, after = _MACHINE_RE.search(text[:part.start()]), _MACHINE_RE.search(text, part.end())
    if after and (before or _MODEL_RE.search(text)) and not _FOR_RE.search(text[part.end():after.start()]):
        return True
    return bool(before and _COMES_ALONG_RE.search(text[part.end():]))


def _in_a_box(before: str, price: float | None) -> bool:
    """What stands before the words about a download is a console, a graphics card or a LEGO set, so the download only comes with it."""
    console = _CONSOLE_RE.search(before)
    if console and price and price >= CONSOLES_FROM:
        return True
    goods = _HARDWARE_RE.search(before) or (None if price else console)
    return bool(goods and _JOINED_RE.search(before[goods.end():]))


def never_worth(title: str, price: float | None = None, url: str = "") -> str:
    """Why nobody makes money on this one, whatever it costs and whoever posted it, or ""."""
    text, lane = (title or "").replace("’", "'"), held_lane(title, url)
    only_a_download = 0 < (price or 0) < NO_DOWNLOAD_FROM and _TOLD_A_DOWNLOAD_RE.search(text) and not _HARDWARE_RE.search(text)
    if (code := _DIGITAL_RE.search(text)) and lane != BEAUTY_TECH and not _BOXED_RE.search(text) and (only_a_download or not _BOXED_AS_A_RULE_RE.search(text)) \
            and (only_a_download or not _COMES_WITH_RE.search(text[:code.start()]) and not _in_a_box(text[:code.start()], price)):
        return DIGITAL
    if (price or 0) < NO_DOWNLOAD_FROM and _only_a_membership(text):
        return DIGITAL
    if _CD_RE.search(text) and not _RECORD_RE.search(text) and not _SIGNED_RE.search(text):
        return NEVER
    if _A_STAY_RE.search(text) or _VPN_RE.match(text) and _FOR_HOW_LONG_RE.search(text):  # nothing to post
        return NEVER
    if not lane:
        return ""
    if lane in WORN:
        return {"copy": COPY, "part": PART}.get(streetwear.not_the_thing(title), "")
    if lane in (BOOK, WARHAMMER) and (_E_BOOK_RE.search(text) or (_PAPERBACK_RE.search(text) and not has_edge(title, url))):
        return NEVER
    if lane == JELLYCAT and _JELLYCAT_NEVER_RE.search(text):
        return NEVER
    named = _AIRWRAP_DUPE_RE.sub(" ", text) if re.match(r"\W*shark\b", text, re.IGNORECASE) else _OWN_REPLICA_RE.sub(" ", text)
    if lane in (POPMART, FRAGRANCE, JELLYCAT, BEAUTY_TECH) and _COPY_RE.search(named):
        return COPY
    if lane == BEAUTY_TECH:
        refill = _REFILL_RE.search(text) and price and price < REFILLS_FROM
        return PART if refill or _only_a_part(text, _FITS_RE) or (
            _only_a_part(text, _PART_RE) and not _whole_machine(text, price)) else ""
    if _FITS_RE.search(text) or (lane == POPMART and _TOY_EXTRA_RE.search(text)):
        return PART
    if lane == FRAGRANCE and not has_edge(title, url):
        sample = _SAMPLE_RE.search(text)
        if _BODY_SPRAY_RE.search(text) or (sample and not _COMES_WITH_RE.search(text[:sample.start()])):
            return SAMPLE
    return ""


def _well_under(lane: str, price: float | None, was_price: float | None) -> bool:
    return bool(price and was_price and price <= was_price * (1 - CHEAPER_BY[lane] / 100) + 0.005)


def reduced_machine(title: str, price: float | None, was_price: float | None, url: str = "") -> bool:
    """A Dyson, ghd, Shark, Oral-B or Ninja itself, no part or copy of one, at 25% or more under the old price the post gives. It is
    ordinary branded clearance: its searches go by the rules for any other post and not by the lane's (services/search_guard.py)."""
    return held_lane(title, url) == BEAUTY_TECH and _well_under(BEAUTY_TECH, price, was_price) and not never_worth(title, price, url)


def why_not_worth(title: str, price: float | None, was_price: float | None, url: str = "") -> str:
    """Why a post is not worth a paid search, or "". Free: it only reads the title and the two prices."""
    lane = held_lane(title, url)
    why = never_worth(title, price, url)
    if lane in WORN and not why:
        return "" if streetwear.edge(title, price, was_price) else NO_EDGE  # how far below the old price it has to be depends on the maker
    if why or not lane or lane == BEAUTY_TECH or has_edge(title, url):
        return why
    return "" if _well_under(lane, price, was_price) or _only_the_shop_says(title, url) else NO_EDGE
