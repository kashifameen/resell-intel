"""Which edition of a thing a title names: signed or not, 100ml or 50ml, one blind box or the whole set, the LP or the CD.

In the resell lanes (``services/lanes.py``) the edition is the price. "Fourth Wing" is £15 and the FairyLoot one £90, and only one word
says so, a word that a rule made for headphones and hoovers takes for seller's talk. So a title is taken apart here into

* facts that somebody has to say: silence means the ordinary one, so a fact that only one of two titles gives makes them different;
* facts that two titles must not contradict each other about: "Hardback" and nothing agree, "Hardback" and "Paperback" do not;
* the words that are left: the name. In most lanes every word of it has to be explained (``same_name``).

Three facts must be given or nothing may be priced: how much perfume and how strong, which scale of a MEGA figure, which size of a
Jellycat that is sold in several (``undecided``). Wrongly "different" costs one data point, wrongly "the same" sets a wrong price.
Imports nothing that imports ``same_item``. Measured on tests/fixtures/title_pairs.json, sets "lanes-...".
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from statistics import median
from typing import Iterable, NamedTuple

from app.services.card_box import kind_of_box
from app.services.lanes import BEAUTY_TECH, BOOK, FRAGRANCE, GAME, JELLYCAT, POPMART, VINYL, WARHAMMER, WORN, lanes, other_goods
from app.services.seller_words import FIRST_NAMES, misspelt, one_letter_off, without_chatter

# Lanes where the name alone decides: every word of either title must be explained. Appliances, consoles and pads have model numbers and
# keep the rules of same_item.py (see ``by_name``)
BY_NAME = frozenset({JELLYCAT, POPMART, WARHAMMER, BOOK, FRAGRANCE, VINYL, GAME})
LONGEST = 300  # letters of a title that are read
REMEMBER = 16384


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{words})(?!\w)")


def _plain(title: str) -> str:
    """Lower case, no accents or trade marks, and one kind of quotation mark."""
    text = unicodedata.normalize("NFKD", re.sub(r"[®™©]", " ", (title or "")[:LONGEST]).replace("´", "'"))
    text = re.sub("[’`‘]", "'", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[“”″]|''", '"', text).replace("–", "-").replace("—", "-")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", " ".join(text.split()))  # "1,500 copies", "40,000"
    text = re.sub(r"\b[a-z](?:\.\s?[a-z])+\b\.?", lambda m: re.sub(r"[.\s]", "", m[0]) + " ", text)  # "R.F. Kuang", "Fontaines D.C."
    text = re.sub(r"(?<![\w'])(?:[a-z] ){2,3}(?=[a-z]{3})", lambda m: m[0].replace(" ", "") + " ", text)  # "J R R Tolkien"
    text = re.sub(r"(?<![\w.])(\d{1,2})x(?=\d{1,3}(?:\.\d)?\s?(?:ml|\"|in|lp|cd))", r"\1 x ", text)  # "3x10ml"
    text = re.sub(r"\bplus\s+(?=\d{1,2}\s?ml\b)", "+ ", re.sub(r"\bltd\b\.?", "limited", text))
    text = re.sub(r"\b(?:excl?|exclus)\b\.?(?!\s*(?:box|game|disc|p\b|p&p|post|vat|lid|cap|bottle|charger|cards?|slip|cond|deliver|tags?|attach))", "exclusive", text)
    return re.sub(r"\bbros\b\.?", "brothers", re.sub(r"\bw/\s*", " with ", re.sub(r"\bw/o\b", " without ", text)))


# ---- what a seller or a shop says around the name ------------------------------------------------------------------------------------
_TALK_RE = re.compile("|".join((
    r"£\s?\d[\d.]*", r"\brrp\b", r"\b(?:half|full|great|low|best|sale|retail)\s+price\b", r"\b\d{1,2}\s?%\s+off\b",
    r"\b(?:back\s+)?(?:in\s+)(?:stock|hand)\b", r"\bsold\s+out\b", r"\bout\s+of\s+(?:print|stock)\b", r"\bready\s+to\s+(?:ship|post|go)\b",
    r"\b(?:very\s+)?limited\s+(?:stock|availability|time|offers?|quantit\w+|numbers?|locations?)\b(?:\s+available\b)?",
    r"\bexclusive\s+(?:offers?|deals?|price|to\s+(?:us|members|you))\b", r"\bset\s+of\s+(?:1|one)\b", r"\bbrand\s+(?=new\b)",
    r"\bnew\s+in\s+(?:(?:the|its|a)\s+)?(?:sealed\s+)?(?:box|packet|packaging)\b", r"\b(?:new\s+)?in\s+(?:its\s+)?(?:shrink|cellophane)(?:\s?-?\s?wrap(?:ped|ping|per)?)?\b",
    r"\b(?:factory|shrink)\s?-?\s?(?:sealed|wrapped|wrap)\b", r"\bp\s?(?:&|\+|and|n)\s?p\b",
    r"\b(?:royal\s+mail|(?:free|fast|quick|same\s+day|next\s+day|tracked|uk|1st\s+class|first\s+class)\s+(?:post(?:age)?|delivery|dispatch|despatch|"
    r"shipping))\b",
    r"\btracked\s+(?:24|48)\b", r"\bsigned\s+for\b", r"\b100\s?%\s*(?=(?:genuine|authentic|original|real|new|official|legit|brand|sealed|uk)\b)",
    r"\bproof\s+of\s+(?:purchase|postage)\b", r"\bbatch\s+codes?\b", r"\b(?:qr|scratch)\s+(?:code\s+)?(?:verified|code)\b",
    r"\b(?:\d|one|two|max(?:imum)?\.?\s+\d)\s+per\s+(?:person|customer|household|order)\b", r"\b\d\s?(?:yr|year)s?\s+(?:warranty|guarantee)\b",
    r"\bpre\s?-?\s?(?:orders?|sale)\b(?!\s*(?:bonus|dlc|gift))(?:\s+confirmed)?", r"\((?:released?|releasing|out|due|ships?)\b[^()]{0,30}\)",
    r"\b(?:new\s+(?:&\s*|with\s+|and\s+)?|with\s+)(?:all\s+)?(?:original\s+)?tags?\b(?:\s+attached)?",
    r"\b(?:(?:great|perfect|ideal|lovely|nice|new|baby|christmas|xmas|birthday|genuine|shower|valentine'?s?|mother'?s|father'?s|day|unique)\s+){0,2}"
    r"(?:gifts?|presents?)\b(?!\s*-?\s*(?:set|box|edition|pack|bundle|tin|bag|card))(?:\s+ideas?|\s+for\s+(?:him|her|kids|mum|dad))?",
    r"\bsmoke\s+(?:and\s+pet\s+)?free\s+home\b", r"\b(?:trusted|uk)\s+seller\b", r"\bhard\s+to\s+find\b", r"\bsought\s+after\b",
    r"\bmust\s+(?:see|have)\b",
    r"\b(?:mint|excellent|perfect|new|pristine|immaculate)\s+condition\b", r"\bmint\s+(?:&|and|/|\+)\s+sealed\b",
    r"(?:(?<=\bnew )|(?<=\bsealed )|(?<=\bunopened )|(?<=\bunplayed ))mint\b(?=\W*(?:$|(?:brand|new|sealed|unopened|unplayed|unused|bnib|uk|free)\b))",
    r"\b(?:last|only)\s+(?:one|few|1)\s*(?:left|available)?\b",
    r"\bproduct\s+of\b", r"\bfree\s+uk\b", r"\b(?:ebay\s+)?buyer\s+protection(?:\s+fee)?\b", r"\bpegi\s*\d{0,2}\b",
    # and shops
    r"\b(?:free\s+)?(?:click\s*(?:&|and|\+|n)\s*collect|c\s?&\s?c)\b(?:\s+only)?", r"\bin\s?-?\s?store\b(?:\s+only)?",
    r"\bwith\s+(?:a\s+)?(?:voucher|code|coupon)\b(?:\s+[a-z0-9]{4,})?",
    r"\b(?:now|was|only|just)\s+(?:£\s?)?\d+\.\d\d\b", r"\b(?:back\s+)?(?:live|available)\s+(?:now|again)\b|\bre\s?-?stock(?:ed|s)?\b",
    r"\b(?:today|members|prime)\s+(?:only|exclusive)\b", r"(?<!new )\border\s+(?:now|today|here)\b",
    r"\b(?:at|from|via|on)\s+(?:amazon|argos|smyths(?:\s+toys)?|currys|john\s+lewis|very|tesco|asda|boots|superdrug|hmv|game|waterstones|"
    r"ebay)(?:\s+uk)?\s*$")))
# In a sale's title these say nothing about which thing it is; in the shop's title they may be part of the name ("The Perfect Couple")
_SALE_TALK = frozenset("""
    rare htf oop oos retired discontinued viral trending tiktok hype hyped wow look pristine perfect immaculate gorgeous beautiful stunning
    lovely cute kawaii amazing nice superb excellent great condition quality unwanted unused unread unplayed unopened factory shrink wrap
    wrapped cellophane cellophaned tag tags item product listing bargain clearance discount offer deal deals price reduced save cheap cheapest
    warranty guarantee guaranteed guaranteed receipt invoice cib still fully latest release released available ready quick fast postage post
    delivery dispatch despatch shipping ship ships shipped seller trusted bnip nwt nib nisb misb mib bnisb bnsib bnwb bnib bnwt xmas present
    collectable collectible boxed unboxing hand europe worldwide
    bn bns bnis bnisw nisw bnsw bnwts bnwtb nwts vgc cond intact everywhere today flawless unmarked untouched unsprayed ono freepost authenticated legit
    checkable dispatched posted reluctant boxe surplus duplicate spare inbox pressie prezzie bday bnew brandnew
    """.split())
# These are left out on both sides
_NEVER = frozenset("""
    the a an and of for with in to from on at by or is it's inc incl includes including feat ft new brand sealed genuine authentic official
    licensed uk gb british stock free edition ed preorder presale gift gifts
    """.split())
_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "xi": "11", "xii": "12", "xiii": "13", "xiv": "14",
    "xv": "15", "xvi": "16"}
_ORDINALS = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5", "sixth": "6", "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10"}
_NUMBER_WORDS = {"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "twelve": "12"}
_COLOURS = frozenset("""
    black white cream blue red green pink purple grey gray silver gold orange yellow beige navy brown teal coral violet lilac lavender turquoise
    peach bone cyan magenta amber mint ruby emerald sapphire indigo burgundy maroon bronze copper aqua crimson olive mustard lime ivory rose
    blush transparent clear opaque marble splatter swirl smoke galaxy glitter neon pastel crystal tricolour coloured
    """.split())
_LOOKS = frozenset({"transparent", "clear", "marble", "splatter", "swirl", "smoke", "galaxy", "glitter", "neon", "pastel", "crystal", "tricolour",
    "coloured"})

# ---- facts of every product ----------------------------------------------------------------------------------------------------------
_SIGNED = (
    ("printed", _rx(r"(?:pre-?printed|printed|digital(?:ly)?|facsimile|stamped)\s+sign(?:ed|ature)s?")),
    ("bookplate", _rx(r"(?:signed\s+)?book\s?plate(?:d|s)?(?:\s+signed)?|signed\s+(?:sticker|label)")),
    # ("Signed, Sealed, Delivered" is a record, and "Signed For" how the parcel is sent)
    ("hand", _rx(r"(?:hand\s?-?\s?)?signed(?!\s+for\b)(?!\W+sealed\W+(?:and\s+)?delivered)|autograph(?:ed|s)?|signature\s+copy")))
_IN_THE_BOX_OF_CARDS_RE = _rx(r"(?:guaranteed\s+|on\s?-?\s?card\s+)?autographs?|autographed\s+cards?|signed\s+cards?")  # "Hobby Box - 1 Autograph": every one of them has it
_COPIES = r"\d{2,5}(?:\s+copies)?"
_NUMBERED_RE = _rx(
    r"(?:individually\s+|hand\s?-?\s?)?numbered(?:\s+(?:edition|copy|print|run))?(?:\s*(?:/|of|out\s+of|to)?\s*\d{2,5}\b(?!\s?(?:ml|cm|g|lp)))?"
    rf"|(?:strictly\s+)?limited\s+(?:edition\s+)?(?:to|of)\s+(?:only\s+|just\s+)?{_COPIES}"
    r"|(?:no\.?|number|copy|#)\s?\d{1,5}\s?(?:/|of)\s?\d{2,5}|1\s+of\s+(?:only\s+)?\d{2,5}(?:\s+copies)?")
# "45/500", "101/2000": round runs only. "151/165" is a card, "1/144" a model's scale or the odds of the secret one, "2025/26" a season
_OF_A_RUN_RE = re.compile(r"(?<![\w./])(?!1/)(?:\d{1,4}\s?)?/\s?(\d{1,2}(?:00|50)|\d{1,2}000|999)(?![\w/])")
_LIMIT_RE = re.compile(r"(?:/|\bof|\bto|\bltd|\blimited)\s?(?:only\s+|just\s+)?(\d{3,5})\b|\b(\d{3,5})\s+(?:copies|made|worldwide|pressed|units|only)\b")
_GIFT_SET_RE = _rx(r"gift\s?-?\s?sets?|gift\s?-?\s?(?:box|pack|bundle)(?:\s+sets?)?|coffrets?|"
    r"(?:\d|two|three|four)\s?-?\s?(?:piece|pcs?)\s+(?:gift\s+)?sets?")
_ML_RE = re.compile(r"(?<![\w.])(\d{1,4}(?:\.\d{1,2})?)\s?mls?\b")
_OZ_RE = re.compile(r"(?<![\w.])(\d{1,2}(?:\.\d{1,2})?)\s?(?:us\s+)?(?:fl\.?\s?)?oz\b\.?")
_COUNT_ML_RE = re.compile(r"(?<![\w.])([2-9]|1\d)\s?x\s?(?=\d{1,3}(?:\.\d)?\s?ml\b)")
_SCALE_RE = re.compile(r"(?<!\d)(100|200|400|1000)\s?%")
_CM_RE = re.compile(r"(?<![\w.])(?:h\s?)?(\d{1,3})(?:\.\d)?\s?cms?\b")
_INCHES_RE = re.compile(r"(?<![\w.])(\d{1,2})(?:\.\d)?\s?(?:\"|in(?:ch(?:es)?)?\b)")
_HANDLED = (  # what it is instead of the thing itself, as sold
    ("tester", _rx(r"testers?|tst|demo\s+bottle")), ("sample", _rx(r"decant(?:s|ed)?|samples?|vials?")),
    ("refill", _rx(r"refills?|recharge")), ("fake", _rx(
        r"la\s?-?fu\s?-?fus?|replicas?|dupes?|knock\s?-?off|counterfeit|fakes?|look\s?-?alikes?|inspired\s+by|inspired|smells?\s+like|"
        r"alternative\s+to|not\s+(?:genuine\s+)?pop\s?mart|"
        r"3d\s+print(?:ed)?|recasts?|proxy|proxies|unbranded")))

# ---- facts of each lane --------------------------------------------------------------------------------------------------------------
# "slipcase only", "no game", "empty bottle": a part of it
_PART_RE = _rx(
    r"(?:no|without|excl(?:udes|uding|\.)?|minus)\s+(?:the\s+|any\s+)?(?:game|disc|cartridge|books?|box(?:es)?|lid|cap|figure|vinyl|record|slipcase|"
    r"dust\s?-?jacket|dj|tags?|code|dlc|attachments?|heads?|"
    r"charger|miniatures|models|cards?|bottle)|(?:game|books?|figure|vinyl|disc)\s+not\s+included|"
    r"(?:slip\s?case|steel\s?book|dust\s?-?\s?(?:jacket|cover|wrapper)|jacket|sleeve|case|box|cover|art\s?book|soundtrack|statue|figurine|figure|"
    r"code|dlc|card|cards|handle|body|unit|bottle|outfit|clothes|"
    r"rule\s?book|rules|models?|miniatures?|instructions|sprues?|insert|poster|amiibo|stand|tin|bag|content|contents|merch|goodies|print|lid|obi|"
    r"booklet|manual|base|book\s+(?:1|one))\s+only|"
    r"only\s+(?:the\s+)?(?:slip\s?case|box|case|sleeve|code|cover)|empty(?:\s+(?:box|bottle|case|tin|packaging))?|for\s+display\s+only|"
    r"spares?(?:\s+or\s+repairs?)?|incomplete")
_WORN_RE = _rx(r"pre\s?-?\s?loved|pre\s?-?\s?owned|washed|tags?\s+(?:missing|removed|cut|off|detached)|missing\s+tags?|nwot|bnwot|ex\s?-?\s?library|"
    r"(?:\d\d?\s?%|part|half|mostly)\s+(?:full|used|left|remaining)|"
               r"un\s?-?\s?boxed|damaged|refurb(?:ished)?|renewed|re\s?-?manufactured|grade\s?-?\s?[abc]|graded|swatched|opened|unsealed")
_ONE_EACH_RE = _rx(r"(?:1|one)\s?x|x\s?(?:1|one(?!\s+piece))|(?:1|one)\s?pcs?|single|individual")
_HOUSES = tuple((name, _rx(words)) for name, words in (  # the shop or press whose edition of a book it is
    ("fairyloot", r"fairy\s?loot"), ("illumicrate", r"illumicrate|illumi\s?crate|evernight|afterlight|starbright"), ("owlcrate", r"owl\s?crate"),
    ("goldsboro", r"goldsboro(?:\s+books)?|gsff"), ("broken binding", r"(?:the\s+)?broken\s+binding|tbb"),
    ("folio", r"(?:the\s+)?folio\s+soc(?:iety)?|folio\s+(?:edition|limited|press)"), ("waterstones", r"waterstones?"),
    ("litjoy", r"lit\s?joy(?:\s+crate)?"),
    ("bookish box", r"bookish\s+box"), ("forbidden planet", r"forbidden\s+planet"), ("the works", r"the\s+works\s+(?:exclusive|edition)"),
    ("supermarket", r"(?:tesco|asda|sainsbury'?s)(?:\s+exclusive)?"),
    ("whsmith", r"w\s?h\s?smiths?"), ("barnes", r"barnes\s*(?:&|and)\s*noble|b\s?&\s?n"), ("target", r"target\s+(?:exclusive|edition)"),
    ("subterranean", r"subterranean(?:\s+press)?|sub\s?press"), ("easton", r"easton\s+press"), ("suntup", r"suntup"),
    ("curious king", r"curious\s+king"), ("anderida", r"anderida"),
    ("lyra", r"lyra'?s\s+books"), ("grim oak", r"grim\s+oak(?:\s+press)?"), ("juniper", r"juniper\s+books"), ("dragonsteel", r"dragonsteel"),
    ("probably smut", r"probably\s+smut"), ("arcane society", r"arcane\s+society"),
    ("minalima", r"mina\s?lima"), ("indie", r"(?:indie|independent)s?\s+(?:book\s?shops?|book\s?stores?|exclusive|edition)")))
_BOOK_BOXES = {f"house:{n}" for n in ("fairyloot", "illumicrate", "owlcrate", "goldsboro", "broken binding", "litjoy", "bookish box", "subterranean",
    "curious king", "grim oak")}  # each has decorated edges
# (not Folio, Waterstones or Black Library: they make an ordinary and a limited edition of one book)
_ALWAYS_LIMITED = _BOOK_BOXES | {f"house:{n}" for n in ("limited run", "super rare", "iam8bit", "strictly", "special reserve", "first press",
    "red art", "pixn")}
_EDGES_RE = _rx(r"(?:digital(?:ly)?\s+|exclusive\s+|stunning\s+|beautiful\s+)?(?:spray(?:ed)?|sten?cil+ed|stencil|painted|printed|designed|decorated|"
    r"decorative|gilt|gilded|foiled|patterned|illustrated|coloured|black|red|gold|blue|purple|green|pink|silver)"
                r"(?:\s+(?:and|&|/)\s+(?:sprayed|stencil+ed|painted))?\s+(?:page\s+|fore\s?-?\s?)?edge[sd]?|"
                r"(?:sprayed|stenciled|stencilled)(?:\s+(?:page|pages))?|fore\s?-?\s?edge\s+(?:art|design|painting)|spredges?")
_TIERS = (  # said by the maker or the shop; "exclusive", "special" and "limited" mean less than the others
    ("deluxe", r"(?:super\s+|digital\s+)?(?:deluxe|dlx)(?:\s+ed(?:ition|n)?\b)?"), ("collector", r"collector'?s?'?(?:\s+ed(?:ition|n)?\b)?"),
    ("anniversary", r"(?:anniversary|anniv)(?:\s+ed(?:ition|n)?\b)?"), ("ultimate", r"ultimate\s+ed(?:ition|n)?"),
    ("premium", r"premium\s+ed(?:ition|n)?"),
    ("gold", r"gold\s+ed(?:ition|n)?"), ("definitive", r"definitive(?:\s+ed(?:ition)?)?"), ("goty", r"goty|game\s+of\s+the\s+year"),
    ("complete", r"complete\s+ed(?:ition|n)?"), ("launch", r"launch\s+ed(?:ition|n)?"),
    ("day one", r"day\s?-?\s?(?:one|1)(?:\s+ed(?:ition)?)?|\bd1\b"), ("steelbook", r"steel\s?book(?:\s+ed(?:ition|n)?)?"), ("expanded", r"expanded"),
    ("special", r"special\s+ed(?:ition|n)?|special|spec\.?\s+ed"),
    ("limited", r"(?:strictly\s+|very\s+)?(?:limited|ltd)(?:\s+(?:ed(?:ition|n)?|release|press(?:ing)?|run|version)\b)?(?!\s+run)"),
    ("exclusive", r"exclusives?|exclusively"))
_TIER_RES = {name: _rx(words) for name, words in _TIERS}
_FIRST_RE = _rx(r"(?:1st|first)\s?(?:/|&|and|\s)\s?(?:1st|first)(?:\s+(?:edition|print(?:ing)?|impression))?|1/1|"
    r"(?:first|1st)\s+(?:uk\s+|us\s+|true\s+)?(?:ed(?:ition|n)?|print(?:ing)?|impression)(?:\s*[/,&]?\s*(?:first|1st)\s+(?:print(?:ing)?|"
    r"impression))?")
_MORE_BOOKS_RE = _rx(
    r"(?:box(?:ed)?|complete|full|whole|hardback|hardcover|paperback|book|series|entire|collection)\s?-?\s?sets?|box\s?sets?|"
    r"sets?\s+of\s+(?:\d{1,2}|two|three|four|five|six|seven)(?:\s+books?)?|"
    r"books?\s+(?:1|one)\s*(?:-|to|&|and|,)\s*(?:\d{1,2}|two|three)(?:\s*(?:&|and|,)\s*\d)*|"
    r"(?:\d{1,2}|two|three|four|five|six|seven)\s?-?\s?(?:x\s+)?(?:books?|hardbacks?|paperbacks?|"
    r"volumes?)(?:\s+(?:set|bundle|collection|lot|box\s?set))?|"
    r"trilogy|duology|quartet|series\s+set|complete\s+(?:series|collection)|sets?|bundle|job\s?lot|joblot")
_VOLUME_RE = re.compile(r"(?<!\w)(vol(?:ume)?s?|parts?|books?|bk|issue|no|number|#|tier|the\s+\w+\s+book)(?:\.\s?|\s|(?<=#))\s?(?:#\s?)?(\d{1,2}|"
    r"[ivx]{1,4}|one|two|three|four|five|six|seven|eight|nine|ten)(?![\w/])")
_SERIES_BOOK_RE = re.compile(r"(?:[-:(,|]\s*(?:the\s+|a\s+)?|\b(?:hardback|paperback)\s+the\s+|\bthe\s+)((?:[a-z']+\s+){1,3}?)(?:book|#|"
    r"vol(?:ume)?)\.?\s*(\d{1,2})\s*(?:\)|$|\()")  # "... - The Empyrean Book 3"
_LETTERS_RE = re.compile(r"\(?(?<!\w)([a-m])\s?-\s?([m-z])(?!\w)\)?|"
    r"\(?(?<!\w)([n-z])\s?-\s?([n-z])(?!\w)\)?")  # Pop Mart's letter boxes, "A-M" and "N-Z"

_JELLY_FORMS = tuple((name, _rx(words)) for name, words in (
    ("charm", r"(?:hand\s?)?bag\s?-?\s?charms?|charms?"), ("key ring", r"key\s?-?\s?(?:rings?|chains?|fobs?)"),
    ("bag", r"(?:tote|hand|shoulder|cross\s?-?body|messenger|bum)\s?-?\s?bags?|bags?|back\s?packs?|pouch(?:es)?|purses?|totes?|crossbody"),
    ("baby", r"soothers?|comforters?|blankies?|blankets?|(?:ring\s+)?rattles?|musical\s+pulls?|activity\s+(?:toys?|spirals?)|booties|bibs?|muslins?|"
    r"jitters?|chimes?"), ("book", r"(?:board\s+)?books?|story\s?books?"),
    ("thing", r"ornaments?|decorations?|bunting|garlands?|card\s?holders?|pin\s+badges?|badges?|stickers?|note\s?books?|post\s?cards?|mugs?|lamps?|"
    r"doorstops?|mobiles?|wreaths?|magnets?|puppets?|slippers?|socks?|pyjamas?|cushions?|jewell?ery|necklaces?|bracelets?"),
    ("dressed", r"outfits?|costumes?|clothes|clothing"), ("personal", r"personali[sz]ed|embroidered|custom(?:ised)?"),
    ("more", r"bundles?|job\s?lots?|gift\s?sets?|sets?|duo|trio")))
_SIZED_RE = _rx(r"bashful|fuddlewuddles?|smudge|blossom|bartholomew|cordy\s+roy|amuseables?|edward|bunn(?:y|ies)|poppet|jack|viggo|snugglet|backpack|"
    r"odell|dexter|puffles?|bobbie|squishu|luxe|peanut")
_SIZES = (  # the maker's own words for one size: Little is Small, Original is Medium, Big is Huge
    ("giant", r"really\s+really\s+big|giant", 81, 200), ("really big", r"really\s+big|rly\s+big", 60, 80),
    ("huge", r"huge|big(?!\s+(?:spottie|ears?|hugs?|bear\s+little))", 44, 58), ("large", r"large", 33, 43),
    ("medium", r"medium|med|original", 22, 33),
    ("small", r"small|little(?=\W+(?:bashful|fuddlewuddle|smudge|bartholomew|amuseable|cordy|\d|$|\)))", 15, 21),
    ("tiny", r"tiny|mini(?:ature)?|baby(?=\s+bashful)", 6, 14))
_SIZE_RES = tuple((name, _rx(words)) for name, words, _, _ in _SIZES)
_LITTLE_RE = _rx(r"little")
_LITTLE_LAST_RE = re.compile(r"\blittle(?:\W+(?:bnwts?|bnib|brand|new|sealed|with|and|its|tags?|soft|cuddly|toy|plush|teddy|retired|rare|unwanted|unused|gift|present|uk|in|box|bag|official|genuine|authentic|jellycat|free|"
                             r"postage|p&p|condition))*\W*$")  # "Odell Octopus - Little", "... Little BNWT"

_WHOLE_RE = _rx(
    r"(?:whole|full|complete|entire)\s+(?:sealed\s+)?(?:sets?|case|box|display|tray|carton|collection)(?:\s+(?:of\s+)?(?:(?:[4-9]|1\d|2\d)\s?(?:pcs|pieces|boxes|figures)|\d{1,2}))?|"
    r"sets?\s+of\s+(?:all\s+)?\d{1,2}|(?:box|case|pack|display|carton)\s+of\s+(?:[4-9]|1\d|2\d)|"
    r"sealed\s+(?:case|set|carton|display|tray|box\s+of\s+\d+)|display(?:\s+box)?(?!\s+(?:case|stand))|carton|"
    r"(?:[4-9]|1\d|2\d)\s?-?\s?(?:x\s?)?(?:sealed\s+)?(?:blind\s+)?(?:box(?:es)?|packs?|pcs|pieces|figures?)(?:\s+set)?|"
    r"\d{1,2}\s?/\s?(?:set|case|box)|sets?|cases?(?!\s+(?:for|cover))")
# "6 figures" is a set of figures and none of plush pendants, but no more than that: sellers of the same set who leave it out sell the same.
# "Blind box figure" is said of either
_COUNTED_FIGURES_RE = re.compile(r"(?<!\w)(?:[4-9]|1\d|2\d)\s?-?\s?(?:x\s?)?figures?(?!\w)")
_BOX_FIGURE_RE = re.compile(r"\bblind\s?-?\s?box(?:es)?\s+figures?(?!\w)")
_SET_COUNT_RE = re.compile(r"(?<![\w%])([4-9]|1\d|2\d)(?=\s?-?\s?(?:x\b|box|blind|sealed|pack|pcs|pieces|fig))|\bof\s+(?:all\s+)?(\d{1,2})\b|"
    r"(?:set|case|box|display|carton)\s+(\d{1,2})\b(?!\s?%)")
_BLIND_RE = _rx(r"blind\s?-?\s?box(?:es)?(?:\s+figures?)?|mystery\s+box(?:es)?|blind\s+bags?|surprise\s+box|random\s+(?:box|figure|style|one)|blind|"
    r"random|assorted")
_SECRET_RE = _rx(r"(?:super\s+|big\s+|rare\s+)?secret(?!\s+(?:gallery|garden))(?:\s+(?:figure|chase|edition|version))?|"
    r"hidden(?:\s+(?:figure|edition|version))?|chase(?:r)?(?:\s+figure)?")
_KNOWN_RE = _rx(r"(?:id\s+)?confirmed(?:\s+figure)?|(?:specific|chosen|named|revealed|identified|checked)(?:\s+figure)?|"
    r"opened?(?:\s+to\s+(?:check|identify|confirm))?|(?:with\s+)?id\s+card|(?:box|bag)\s+(?:&|and|\+)\s+card|"
    r"(?:choose|pick|select)(?:\s+your(?:\s+own)?)?")
_TOY_FORMS = tuple((name, _rx(words)) for name, words in (
    ("bag", r"(?:mini\s+)?bags?(?!\s+charm)|pouch(?:es)?|purses?|totes?"),
    ("extra", r"clothes|clothing|outfits?|costumes?|dress(?:es)?|shoes|protectors?|protective|display\s+(?:case|stand)|stands?|"
    r"(?:ear\s?phone|air\s?pods?|phone)\s+(?:cases?|charms?|straps?)|"
     r"magnets?|cups?|mugs?|tumblers?|cards?(?!\s+holder)|badges?|pins?(?!\s+for)|stickers?|cables?|card\s?holders?|lamps?|night\s?lights?|cushions?|"
     r"pillows?|blankets?|key\s?caps?|perfumes?|candles?|jewell?ery|necklaces?|bracelets?|puzzles?|notebooks?")))
_SOFT_RE, _DOLL_RE = _rx(r"pendants?|key\s?-?\s?(?:chains?|rings?)|bag\s+charms?|charms?|hanging\s+cards?"), _rx(r"dolls?|vinyl\s+plush\s+toy")
_FIGURE_RE = _rx(r"(?:mini\s+)?(?:figures?|figurines?)")
_PLUSH_RE = _rx(r"(?:vinyl\s+)?(?:face\s+)?plush(?:ies?)?|vinyl\s+face")

_FORMATS = tuple((name, _rx(words)) for name, words in (
    ("cd", r"\d?\s?x?\s?cds?|compact\s+discs?|sacd"), ("cassette", r"cassettes?(?:\s+tapes?)?|tapes?|mc"),
    ("film", r"blu\s?-?\s?rays?|dvds?|4k(?:\s+uhd)?|vhs"), ("minidisc", r"mini\s?discs?"), ("8 track", r"8\s?-?\s?tracks?")))
_DISCS_RE = re.compile(r"(?<!\w)(?:([2-9]|1\d)\s?x?\s?(?:\d{2}\"\s?)?(?:lps?|vinyls?|records)|"
    r"(double|triple|quadruple)\s+(?:vinyl|lps?|album|disc)(?:\s+(?:vinyl|lps?|album))?|(?:1\s?x?\s?)?lps?)(?!\w)")
_WHERE_RECORDS = tuple((name, _rx(words)) for name, words in (
    ("rsd", r"rsd(?:\s+(?:exclusive|black\s+friday))?|record\s+store\s+day(?:\s+(?:exclusive|black\s+friday))?"),
    ("hmv", r"hmv(?:\s+(?:exclusive|edition))?"), ("indie", r"(?:indies?|independent)(?:\s+(?:record\s+)?(?:stores?|shops?|"
    r"retail(?:er)?s?))?(?:\s+(?:only|exclusive|edition|version|variant))+|indies"),
    ("blood records", r"blood\s+records?"), ("bad world", r"bad\s+world"), ("dinked", r"dinked(?:\s+edition)?(?:\s+(?:no\.?\s?|#)?\d{1,3})?"),
    ("assai", r"assai(?:\s+(?:obi|records))?"), ("rough trade", r"rough\s+trade(?:\s+exclusive)?"), ("banquet", r"banquet(?:\s+records)?"),
    ("amazon", r"amazon(?:\s+(?:exclusive|edition))"), ("spotify", r"spotify(?:\s+fans?\s+first)?(?:\s+(?:exclusive|edition))?"),
    ("target", r"target\s+(?:exclusive|edition)"), ("walmart", r"walmart(?:\s+exclusive)?"),
    ("urban", r"urban\s+outfitters(?:\s+exclusive)?|uo\s+exclusive"),
    ("vmp", r"vinyl\s+me,?\s+please|vmp"), ("newbury", r"newbury\s+comics(?:\s+exclusive)?"),
    ("store", r"(?:d2c|web\s?-?\s?store|artist\s+store|band\s+store|official\s+store|tour|fan\s?club|"
    r"w\.?a\.?s\.?t\.?e\.?)(?:\s+(?:only|exclusive|edition|version))"), ("fopp", r"fopp"), ("tesco", r"tesco|sainsbury'?s")))
_LOOK_FACTS = tuple((name, _rx(words)) for name, words in (
    ("picture disc", r"(?:shaped\s+)?picture\s+discs?|pic(?:ture)?\s?discs?|shaped\s+discs?"), ("zoetrope", r"zoetropes?"),
    ("liquid", r"(?:liquid|water|blood|oil|glitter|sand)\s?-?\s?filled"), ("lenticular", r"lenticular(?:\s+(?:sleeve|cover))?"),
    ("etched", r"etched"),
    ("glow", r"glow\s?-?\s?(?:in\s?-?\s?the\s?-?\s?dark)?|gitd"), ("test pressing", r"test\s+press(?:ing)?s?|white\s+label|acetate"),
    ("promo", r"promo(?:tional)?(?:\s+copy)?"), ("half speed", r"half\s?-?\s?speed(?:\s+master(?:ed)?)?"),
    ("audiophile", r"mofi|mfsl|mobile\s+fidelity(?:\s+sound\s+lab)?|uhqr|ultradisc|one\s?-?\s?step|analogue\s+productions|45\s?rpm"),
    ("mono", r"mono"), ("obi", r"(?:with\s+)?obi(?:\s+strip)?"),
    ("alt cover", r"(?:alt(?:ernat(?:e|ive))?|variant|special)\s+(?:cover|art(?:work)?|sleeve)"),
    ("first press", r"(?:1st|first|og|original(?:\s+(?:uk|us|\d{4}))?)\s+press(?:ing)?s?"),
    ("repress", r"re\s?-?\s?press(?:ing|ed)?"), ("reissue", r"(?:(?:19|20)\d\d\s+)?re\s?-?\s?issued?"),
    ("box set", r"(?:super\s+deluxe\s+|vinyl\s+|lp\s+|deluxe\s+)?box(?:ed)?\s?-?\s?sets?"),
    ("ep", r"e\.?p\.?"), ("extras", r"slip\s?mats?|t\s?-?shirts?|tote|posters?|frames?|bundle|postcards?|(?:art\s+)?print|cd\s+bundle")))
_RECORD_SIZE_RE = re.compile(r"(?<![\w.])(7|10|12)\s?(?:\"|-?\s?in(?:ch)?\b)")
_RECORD_TALK_RE = _rx(r"(?:180|140|200|220)\s?(?:g|gm|gram)s?|gram|heavy\s?-?\s?weight|gate\s?-?\s?fold(?:\s+sleeve)?|33(?:\s?1/3)?\s?rpm|"
    r"download(?:\s+code)?|hype\s+sticker|vinyl\s+(?:record|album|lp)|vinyls?|records?|albums?|stereo|lps?|audiophile|"
    r"original\s+motion\s+picture(?=\s+soundtrack)|music\s+from\s+the(?=.*\bsoundtrack)|ost(?=\s+soundtrack)")
_LABELS_RE = _rx(r"(?:domino|parlophone|columbia|rca|capitol|interscope|polydor|virgin|island|atlantic|epic|geffen|universal|warp|4ad|motown|elektra|"
    r"reprise|mercury|decca|fiction|creation|republic|sub\s+pop|matador|xl\s+recordings|rough\s+trade)(?:\s+(?:records|recordings|music))?")

_STRENGTHS = tuple((name, _rx(words)) for name, words in (
    ("extrait", r"extrait(?:\s+de\s+parfum)?|parfum\s+extrait"), ("edp", r"eau\s+de\s+(?:parfum|perfume)|e\.?\s?d\.?\s?p\.?"),
    ("edt", r"eau\s+de\s+toilette?|e\.?\s?d\.?\s?t\.?"),
    ("edc", r"eau\s+de\s+cologne|e\.?\s?d\.?\s?c\.?"), ("le parfum", r"le\s+parfum(?!s)"), ("parfum", r"parfum"),
    ("cologne", r"cologne(?!\s+collection)")))
_FLANKERS_RE = _rx(r"elixir|intense(?:ment|ly)?|absolu(?:te|e)?|extreme|prive|priv[eé]|essence|nuit|night|sport|flame|aqua|eau\s+fraiche|fraiche|"
    r"eau\s+forte|profumo|l'eau|nectar|noir|royal|le\s+parfum|scandal|exclusif|reserve|oud|legend(?:e|ary)?|victory|lucky|electric|privee")
_SCENT_FORMS = tuple((name, _rx(words)) for name, words in (
    ("body", r"(?:(?:perfumed|scented|moisturi[sz]ing)\s+)?(?:body|hand)\s+(?:sprays?|mists?|lotions?|creams?|wash|gels?|scrub|butter|oil|powder)|"
    r"(?:hair\s*(?:&|and)\s*body\s+)?shower\s+(?:gels?|cream)|deodorants?(?:\s+(?:sticks?|sprays?))?|deo|"
    r"after\s?-?\s?shave\s+(?:balms?|lotions?|splash|gels?)|balms?|lotions?|hair\s+(?:mist|perfume)|soaps?|bath\s+oil"),
    ("home", r"candles?|diffusers?|reeds?|room\s+sprays?|car\s+(?:freshener|scent|diffuser)|wax\s+melts?"),
    ("small", r"travel\s+(?:sprays?|size|set|refill)|purse\s+sprays?|roller\s?-?\s?balls?|atomi[sz]ers?|minis?|miniatures?|"
    r"mini\s+(?:sprays?|bottles?)|hand\s?bag\s+sprays?")))
_SCENT_TALK_RE = _rx(r"(?:natural\s+|refillable\s+)?(?:sprays?|vaporisateur|vapo)|perfumes?|fragrances?|after\s?-?\s?shaves?|(?<!the )scents?|"
    r"refillable|for\s+(?:men|him|women|her|unisex)|(?:wo)?mens?|(?:wo)?men's|ladies|unisex|gents")
_GENDERS = (("women", _rx(r"women'?s?|womens|her|femme|donna|ladies|lady|female|elle")), ("men", _rx(r"men'?s?|mens|him|homme|uomo|gents")))
# Lines made for both: where one title says the other sex, it is the other scent ("Boss The Scent" and "The Scent For Her")
_MENS_LINES_RE = _rx(r"the\s+scent|eros|aventus|dylan\s+blue|stronger\s+with\s+you|polo|bottled|the\s+most\s+wanted|eternity|obsession|escape|"
    r"cool\s+water|joop|brit|weekend|touch|the\s+one|guilty|"
                     r"code|born\s+in\s+roma|hugo|in2u|black\s+xs|ck\s+one|gucci|fierce|legend|explorer|allure|chance|terre|hawas|9\s?(?:pm|am)")
_WOMENS_LINES_RE = _rx(r"scandal|alien|angel|fantasy|eternity|obsession|euphoria|escape|cool\s+water|joop|brit|weekend|touch|the\s+one|light\s+blue|"
    r"guilty|code|born\s+in\s+roma|hugo|in2u|black\s+xs|burberry\s+her|allure|"
                       r"libre|my\s+way|si|good\s+girl|crystal|bright\s+crystal|l'eau")
# Other names that two scents share: "Jimmy Choo EDP" and "Jimmy Choo Mens EDP". Beside any other name the sex says nothing new, and many sellers
# add it ("Xerjoff Naxos Mens"). Where the sales of a name say both, at two prices, ``one_kind`` finds out. (A "Man" in the name is no such word:
# "Bvlgari Man In Black" is his, whoever adds "Mens")
_FOR_BOTH_RE = _rx(r"(?:jimmy\s+choo|coach|lacoste|burberry|versace|bvlgari|guess|michael\s+kors|moschino|mercedes\W?benz|bentley|ferragamo|police|dsquared2?|prada|gucci|trussardi|"
    r"paul\s+smith|ted\s+baker|hollister|narciso\s+rodriguez|bottega\s+veneta|elie\s+saab|escada|missoni|abercrombie|loewe|zadig\s*(?:&|and)\s*voltaire|karl\s+lagerfeld|vera\s+wang|calvin\s+klein|boss|"
    r"tommy(?:\s+hilfiger)?|diesel|dunhill|kenzo|issey\s+miyake|cartier|givenchy|azzaro|montblanc|roberto\s+cavalli)(?:\s+new\s+york)?(?=\s*(?:-\s*)?(?:(?:pour|for)\s+)?(?:(?:(?:wo)?men'?s?|him|her|ladies|gents|homme|femme|eau|ed[pt])(?!\w)|\d))|"
    r"212(?!\s+vip)|black\s+xs|fuel\s+for\s+life|desire|club\s+de\s+nuit(?!\s+intense)|l'eau\s+d'issey|romance|safari|first\s+instinct|authentic|contradiction|"
    r"(?:brit\s+)?rhythm|burberry\s+london|instinct|zen|devotion|happy|pleasures|be\s+delicious|seductive|potion|diamonds|unforgivable|beckham|fakhar(?!\s+(?:black|rose|gold))|"
    r"ch|prada\s+amber|l'instant(?!\s+magi)|givenchy\s+play|(?:calvin\s+klein|ck)\s+reveal|eclat\s+d'arpege|tom\s+ford\s+noir(?!\s+(?:extreme|de\s+noir|anthracite))|tiffany\s+(?:&|and)\s+love")
_FOR_WHOM_RE = re.compile(r"\bpour\s+(homme|femme)\b|\b(uomo|donna|homme|femme)\b|\bfor\s+(her|women|him|"
    r"men)\b(?=.*?(?:\bparfum|\btoilette|\bed[pt]\b|\d\s?ml))")
_HOUSE_NAMES = tuple((re.compile(rf"\b(?:{words})\b"), ours) for words, ours in (
    (r"christian\s+dior", "dior"), (r"(?:giorgio|emporio)\s+armani", "armani"), (r"jo\s+malone(?:\s+london)?", "jo malone"),
    (r"paco\s+rabanne", "rabanne"), (r"hugo\s+boss(?:\s+boss)?", "boss"),
    (r"thierry\s+mugler", "mugler"), (r"d\s?&\s?g|dolce\s*(?:&|and)\s*gabbana", "dolce gabbana"), (r"ck", "calvin klein"),
    (r"v\s?&\s?r|viktor\s*(?:&|and)\s*rolf", "viktor rolf"), (r"(?:1|one)\s+million", "1 million"),
    (r"n(?:o|umero|umber)?[.°]?\s?5", "no5"), (r"miu\s+miu", "miumiu"),
    (r"yves\s+saint\s+laurent(?:\s+ysl)?|ysl(?:\s+yves\s+saint\s+laurent)?", "ysl"),
    (r"jean\s+paul\s+gaultier(?:\s+jpg)?|jpg(?:\s+jean\s+paul\s+gaultier)?", "jpg"),
    (r"maison\s+francis\s+kurkdjian(?:\s+paris)?|mfk", "mfk"), (r"parfums\s+de\s+marly|pdm", "pdm"), (r"tf(?=\s)", "tom ford"),
    (r"by\s+kilian", "kilian"), (r"maison\s+(?:martin\s+)?margiela", "margiela"), (r"escentric\s+molecules?", "escentricmolecules"), (r"parfums\s+christian\s+dior|dior\s+parfums", "dior")))

_GAME_HOUSES = tuple((name, _rx(words)) for name, words in (
    ("limited run", r"limited\s+run(?:\s+games)?(?:\s*(?:games)?\s*#?\s?\d{1,3})?|lrg(?:\s*#?\s?\d{1,3})?"),
    ("super rare", r"super\s+rare(?:\s+games)?|srg(?:\s*#?\s?\d{1,3})?"), ("iam8bit", r"i\s?am\s?8\s?bit"),
    ("strictly", r"strictly\s+limited(?:\s+games)?"), ("fangamer", r"fangamer"),
    ("special reserve", r"special\s+reserve(?:\s+games)?"), ("signature", r"signature\s+edition(?:\s+games)?"),
    ("first press", r"first\s+press\s+games"), ("red art", r"red\s+art(?:\s+games)?"), ("pixn", r"pix\s?'?n\s+love"),
    ("play asia", r"play\s?-?\s?asia"),
    ("east asia", r"eastasiasoft|east\s+asia\s+soft"), ("8 4", r"video\s?games\s?plus|vgp(?:\s+exclusive)?"),
    ("retailer", r"(?:amazon|argos|smyths|currys|tesco|best\s?buy|game\s?stop|target|walmart|ps\s+direct|my\s+nintendo\s+store)\s+(?:exclusive|"
    r"edition)")))
_NO_CARTRIDGE = tuple((name, _rx(words)) for name, words in (
    ("key card", r"(?:game\s?-?\s?)?key\s?-?\s?cards?|gkc"),
    ("code", r"code\s+in\s+(?:a\s+)?box|ciab|(?:download|digital|dlc|bonus|redeem|psn|eshop)\s+(?:codes?|keys?|cop(?:y|ies)|cards?|downloads?)|"
    r"pre\s?-?\s?order\s+(?:bonus|dlc|gift)(?:\s+dlc)?|dlc|season\s+pass|expansion\s+pass|upgrade\s+pack|demo"),
    ("goods", r"(?:monolith|statue|figure|merch(?:andise)?)\s+(?:set|edition)|collector'?s?\s+(?:contents|goods|bonus)|"
    r"sound\s?track(?:\s+(?:cd|vinyl))?|ost|art\s?books?|strategy\s+guides?|official\s+guides?|guide\s?books?|amiibo|key\s?-?\s?(?:ring|chain)s?|"
    r"posters?|steering|lanyards?|pins?|t\s?-?shirts?")))
_REGION_RE = (("us", re.compile(r"(?<!\w)(?:US|USA|NTSC(?:[\s/-]?U(?:/C)?)?|American)(?:\s+(?:[Vv]ersion|[Ii]mport|[Ee]dition|[Cc]opy|"
    r"[Rr]egion))?(?!\w)|(?i:(?<!\w)us\s+(?:version|import|edition|copy|release))")),
              ("asia", re.compile(r"(?<!\w)(?:japan(?:ese)?|jpn?|jap|asian?|hong\s+kong|hk|korean?|chinese|"
              r"taiwan(?:ese)?)(?:\s+(?:version|import|edition|copy|region|release))?(?!\w)", re.IGNORECASE)),
              ("import", re.compile(r"(?<!\w)import(?:ed)?(?!\w)", re.IGNORECASE)),
              ("language", re.compile(r"(?<!\w)(?:german|french|spanish|italian|dutch|polish|arabic|russian|"
              r"portuguese)(?:\s+(?:version|edition|language|copy|cover|box))?(?!\w)", re.IGNORECASE)))
_PLATFORMS = tuple((name, _rx(words)) for name, words in (
    ("switch 2", r"(?:nintendo\s+)?switch\s?2|ns2|sw2"),
    ("switch", r"(?:nintendo\s+)?switch(?:\s+(?:oled|lite))?|nsw"), ("ps5", r"(?:sony\s+)?(?:play\s?station|ps)\s?5"),
    ("ps4", r"(?:sony\s+)?(?:play\s?station|ps)\s?4"),
    ("ps3", r"(?:play\s?station|ps)\s?3"), ("ps2", r"(?:play\s?station|ps)\s?2"), ("ps1", r"(?:play\s?station|ps)\s?(?:1|one)"),
    ("vita", r"(?:ps\s?|play\s?station\s+)?vita"), ("xbox", r"(?:microsoft\s+)?xbox(?:\s+(?:one|360|series\s+[xs](?:\s?[/|&]\s?s)?))?(?:\s*(?:/|&|"
    r"and)\s*(?:xbox\s+)?(?:one|series\s+[xs](?:\s?[/|&]\s?s)?))?(?:\s*[/|&]?\s*[xs]\b)?"),
    ("3ds", r"(?:nintendo\s+)?(?:new\s+)?3ds"), ("ds", r"(?:nintendo\s+)?ds"), ("wii u", r"(?:nintendo\s+)?wii\s?u"), ("wii", r"(?:nintendo\s+)?wii"),
    ("pc", r"pc")))
_HARDWARE_RE = _rx(  # (not "case", "light", "portal" or "quest": those are in games' names)
    r"rog\s+(?:xbox\s+)?ally|controllers?|headsets?|earbuds|dualsense|dualshock|joy\s?-?\s?cons?|consoles?|handheld|oled|switch\s+lite|\d+\s?(?:gb|tb)|game\s?pads?|"
    r"(?:thumb|touch)\s?pads?|chargers?|charging|docks?|docking|memory\s+cards?|ssd|hdd|"
    r"(?:playstation|ps)\s+portal|remote\s+play|media\s+remote|steering|racing\s+wheel|network|smart\s+(?:switch|plug|home)|"
    r"(?:light|dimmer|wall|power|foot|usb|hdmi|port|rocker|toggle)\s+switch(?:es)?|switch(?:es)?\s+(?:socket|plate)|kvm|poe|gigabit|"
    r"thrustmaster|fanatec|logitech\s+g\s?\d{2,3}|mouse|keyboards?|mechanical|speakers?|adapt[eo]rs?|cables?|hub|(?:meta|oculus)\s+quest|vr2|"
    r"(?:carry(?:ing)?|travel|storage|protective|hard)\s+case|case\s+for|grips?|screen\s+protectors?|skins?|arcade\s+stick")
_PAPERS = frozenset("map maps manual booklet insert inserts stickers poster promo card magic and with the".split())
_IN_THE_BOX_RE = re.compile(r"(?:\bw/|\bwith\b|\binc(?:l(?:udes|uding)?)?\b\.?)\s*((?![^|()]*\b(?:only|no|extra|bundle|controller|console)\b)[^|"
    r"()]{0,60}?\b(?:map|manual|statue|figurine|figure|art\s?book|sound\s?track|poster|booklet|insert|"
    r"promo\s+card)\b(?:\s*(?:&|and|,|\+)\s*(?:\w+\s+){0,2}?(?:game|map|manual|statue|figurine|figure|art\s?book|poster|booklet|stickers?|"
    r"insert)\b)*)")

_MACHINES_RE = _rx(  # words that split two machines of one name
    r"complete(?:\s+long)?|origin|nural|absolute|animal|deluxe|swirl|max|xl|professional|pro|diffuse|chronos|long|short|slim|twist|outsize|submarine|"
    r"fluffy|extra|total\s+clean|motorhead|advanced|platinum|(?<!rose )gold|unplugged|helios|glide|duet|"
    r"curve|flexfusion|ion\s?curl|next\s+gen|i\.?d\.?|co\s?-?anda|r(?=\s+hair)|limited|exclusive|scoop|slush\s?assist|double\s+stack|dual\s+zone|"
    r"speedi|woodfire|power\s?detect|pet|cross\s?action|sensitive|"
    r"smart(?!\s+(?:pressure|timer|scalp|desk))|genius|vitality|kids?|junior")
_PARTS_RE = _rx(r"diffusers?|filters?(?:\s+cages?)?|brush\s?heads?|toothbrush\s+heads?|replacement\s+heads?|heads|tubs?|pints?|lids?|handles?|"
    r"chargers?|barrels?|stands?|motor\s+bases?|base\s+unit|accessor(?:y|ies)|batter(?:y|ies)|docks?|wands?|hoses?|paddles?|blades?|liners?|baskets?|"
    r"travel\s+case|"
                r"concentrators?|combs?|nozzles?|serum|heat\s+mat|attachments?(?!\s+included)|adapt[eo]rs?|skins?|decals?|covers?|holders?|"
                r"wall\s+mounts?|cleaning\s+(?:kit|brush)")
# What lies in the box anyway. Said alone it is the part: "Dyson Supersonic Diffuser"
_IN_THE_BOX = (r"(?:its\s+|an?\s+)?(?:\d+\s+)?(?:styling\s+|interchangeable\s+)?(?:attachments?|accessories|heads|tubs|(?:storage|travel|presentation|carry|charging\s+travel)\s+case|"
    r"flyaway\s+(?:attachment|smoother)|smart\s+charger|(?:laser\s+)?(?:slim\s+)?fluffy(?:\s+(?:cleaner\s+)?heads?)?|auto-?\s?wrap\s+curlers|(?:paddle|oval|round)\s+brush|"
    r"(?:(?:curl[\s-]defining|smoothing|gentle\s+air|wide[\s-]tooth|detangling|display|magnetic|hepa|pet|animal|1|one)\s+){0,2}"
    r"(?:attachment|diffusers?|concentrators?|nozzles?|combs?|charger|stand|filter|tools?|(?:tooth)?brush\s*heads?))(?![\w-])")
_WITH_PARTS_RE = re.compile(rf"(?:\bwith\b|\binc(?:l(?:uding|udes|\.)?)?\b|\+|&|\bw/)\s*{_IN_THE_BOX}(?:\s*(?:,\s*and\b|,|\band\b|[&+])\s*{_IN_THE_BOX})*|"
    r"\b\d+\s+(?:styling\s+)?attachments\b")
_HEPA_RE = re.compile(r"(?<=,)\s*hepa\s+filter(?:ation|s)?\b")
_PLUG_RE = _rx(r"eu(?:ro(?:pean)?)?\s+(?:plug|version|2\s?pin)|2\s?-?\s?pin(?:\s+plug)?|110\s?v|120\s?v|us\s+(?:plug|version)")
_PAIR_RE = _rx(r"duo(?:\s+pack)?|twin(?:\s+pack)?|(?:2|two)\s?-?\s?(?:pack|handles?)|pack\s+of\s+(?:2|two)|bundles?|with\s+extra\s+\w+|"
    r"\d\s+extra\s+\w+")
_CODE_RE = re.compile(r"(?<!\w)([a-z]{2}\d{3}[a-z0-9]{0,6})(?!\w)")

# Whose pictures make it another book, with a price of its own, whether or not the seller says "illustrated"
_ILLUSTRATORS_RE = _rx(r"(jim\s+kay|mina\s?lima|chris\s+riddell|jemima\s+catlin|alan\s+lee|olivia\s+lomenech\s+gill)(?:'s)?")
# Names a seller adds to a title, or leaves out of it. A name is only taken as a whole: "Pierce Brown" is a writer, "brown" a colour
_WRITERS = tuple(w.split() for w in (
    "rebecca yarros|sarah maas|brandon sanderson|rf kuang|r kuang|joe abercrombie|james islington|pierce brown|jk rowling|jrr tolkien|"
    "stephen king|freida mcfadden|richard osman|victoria aveyard|holly black|leigh bardugo|cassandra clare|"
    "lauren roberts|rachel gillig|callie hart|carissa broadbent|jennifer armentrout|donna tartt|madeline miller|ve schwab|alix harrow|bonnie garmus|"
    "ml wang|john gwynne|robin hobb|george martin|patrick rothfuss|neil gaiman|"
    "terry pratchett|suzanne collins|hannah grace|colleen hoover|ali hazelwood|emily henry|taylor reid|matt haig|sally rooney|margaret atwood|"
    "philip pullman|christopher paolini|andrzej sapkowski|cixin liu|frank herbert|robert jordan|"
    "steven erikson|anthony ryan|jay kristoff|samantha shannon|tasha suri|shelley chan|chloe gong|stephanie garber|kerri maniscalco|scarlett clair|"
    "olivie blake|erin morgenstern|susanna clarke|kristin hannah|senlinyu|alex aster|"
    "adam silvera|alice oseman|tj klune|travis baldree|heather fawcett|ava reid|lucy foley|dan brown|lee child|ian rankin|robert galbraith|"
    "jeff kinney|david walliams|jim butcher|mark lawrence|"
    "dan abnett|aaron dembski-bowden|aaron dembski bowden|chris wraight|guy haley|john french|graham mcneill|david guymer|nick kyme|gav thorpe|"
    "rachel harrison|sandy mitchell|mike brooks|peter fehervari|josh reynolds|phil kelly|"
    "jude reid|noah van nguyen|darius hinks|justin hill|robert rath|danie ware|steve parker|marc collins|david annandale|james swallow|ben counter|"
    "william king").replace("-", " ").split("|"))
# Behind "by" may also stand who printed it: "Dune Hardback by Centipede Press"
_PRINTED_BY_RE = _rx(r"press|books|publish\w+|editions?|society|house|library|club|crate|company|store|shop|studios?|bindery|binding|kickstarter|exclusive")
# What follows a person's name where that is no writer but an edition: "Edward Gorey Cover"
_NO_SURNAMES = frozenset("""
    edition cover version variant art artwork illustrated illustrations translation bundle set series books collection special exclusive slipcase
    """.split())
# Series that a title names beside the book's own name. Where the post's name is the series itself, another volume has a name of its own
_SERIES_NAMES = """
thursday murder club|horus heresy|siege of terra|empyrean|lyrian sea|killmarth trials|sun eater|stormlight archive|roots of chaos|wheel of time|
kingkiller chronicle|gentleman bastard|gentleman bastards|first law|age of madness|red rising saga|red rising|hierarchy|mistborn|cosmere|farseer|
realm of the elderlings|malazan book of the fallen|malazan|throne of glass|court of thorns and roses|crescent city|shatter me|powerless trilogy|
once upon a broken heart|caraval|folk of the air|shadow and bone|grishaverse|six of crows|serpent and dove|blood and ash|flesh and fire|
crowns of nyaxia|empire of the vampire|nevernight|nevernight chronicle|dark rise|hunger games|harry potter|discworld|cormoran strike|jack reacher|
robert langdon|slow horses|slough house|rivers of london|dresden files|expanse|wayfarers|monk and robot|locked tomb|scholomance|poppy war|
green bone saga|burning kingdoms|dandelion dynasty|broken earth|inheritance cycle|percy jackson|heroes of olympus|artemis fowl|skulduggery pleasant|
his dark materials|book of dust|lord of the rings|song of ice and fire|witcher|dune chronicles|hyperion cantos|culture|murderbot diaries|
bequin|eisenhorn|ravenor|gaunts ghosts|dawn of fire|ciaphas cain|night lords|first claw|primarchs|dark imperium|gotrek and felix|
dungeon crawler carl|cradle|bridgerton|housemaid|housemaid series|windy city|off campus|dreamland billionaires|twisted series|knockemout|
emily wilde|legends and lattes|tide child|bone ships|bloodsworn saga|bloodsworn|faithful and the fallen|licanius|between two fires|
raven scholar|eternal path|dragonsteel|secret projects|ascendance of a bookworm|earthsea|ember in the ashes|zodiac academy|fae and alchemy|
drowning empire|assistant to the villain|plated prisoner|kingdom of the wicked|letters of enchantment|hidden legacy|fallen gods|winternight
""".replace("\n", "").split("|")
_AFTER_BY_RE = re.compile(r"(?<!illustrated )(?<!illustrations )(?<!signed )(?<!introduction )(?<!inspired )(?<!art )(?<!artwork )(?<!cover )(?<!edges )(?<!designed )"
    r"(?<!foreword )(?<!translated )(?<!published )\bby\s+((?:(?:[a-z]\.\s?|"
    r"[a-z]\s)*)(?:[a-z'-]{2,}\b)(?:\s+(?:[a-z]\.?\s)?[a-z'-]{2,}\b)?(?:(?<= le)\s+[a-z]+|(?<= de)\s+[a-z]+|(?<= van)\s+[a-z]+)?)")
_FACT_WORDS = frozenset("""
    hardback hardcover hb paperback pb signed special limited exclusive edition waterstones fairyloot illumicrate goldsboro folio sprayed deluxe
    collector's collectors numbered first 1st book novel brand new sealed the a and set trilogy box unread jellycat german french spanish
    italian dutch us usa american uk export international holiday tour graphic journal map companion coloring colouring foiled prequel print
    gift
    """.split())

_CONSOLES = frozenset(
    "nintendo switch 2 lite oled console playstation ps5 ps4 5 4 sony microsoft xbox series one x digital disc slim pro game bundle uk pal".split())
_BOTH_WAYS = {  # words of a lane that either title may leave out
    BOOK: frozenset("book novel fiction fantasy romantasy booktok thriller spicy ya uk hardback hardcover jacketed author copy version".split()),
    WARHAMMER: frozenset(
        "warhammer 40000 book novel hardback games workshop gw citadel miniature leagues tabletop wargame wargaming box board game english "
        "kit".split()),
    POPMART: frozenset(
        "series plush figure vinyl pendant face doll toy blind box boxe designer art plushie keychain keyring charm figurine popmart "
        "collection mystery bag hanging".split()),
    JELLYCAT: frozenset("soft toy plush plushie cuddly teddy stuffed amuseable plushy".split()),
    VINYL: frozenset("vinyl record album lp soundtrack film movie pressing press".split()),
    GAME: frozenset(
        "game videogame video physical standard nintendo sony microsoft playstation pal region english version console sega capcom ubisoft "
        "bandai namco konami atlus bethesda rockstar activision koei tecmo square enix marvel disney ea".split()),
    FRAGRANCE: frozenset("spray fragrance perfume aftershave natural bottle size".split()),
    BEAUTY_TECH: frozenset("electric cordless hair dryer styler machine maker".split()),
}
_MORE_SALE_TALK = {
    BOOK: frozenset(
        "complete bloomsbury penguin orbit gollancz macmillan harpercollins harper voyager hodder faber tor romance reading bookish booktube "
        "dj dustjacket mint orion picador virago puffin".split()),
    WARHAMMER: frozenset("40k aos sci fi scifi grimdark horus heresy nib".split()),
    POPMART: frozenset("kpop lisa scratch qr verified 1pc 1pcs unopen".split()),
    JELLYCAT: frozenset("london attached".split()), VINYL: frozenset("ltd nm sleeve stereo ost".split()),
    GAME: frozenset("case cartridge disc disk factory".split()), FRAGRANCE: frozenset("mens womens men women ladies unisex eau".split()),
    BEAUTY_TECH: frozenset(),
}


# How a post ends that only says where to buy it. ("Waterstones", "HMV" and "WHSmith" mean an edition: see ``_HOUSES``)
_SHOP_NAMES = (r"(?:the\s+range|harrods|selfridges|fenwicks?|liberty(?:\s+london)?|harvey\s+nichols|john\s+lewis|marks\s*(?:&|and)\s*spencers?|"
               r"m\s?&\s?s|next|tk\s?maxx|b\s?&\s?m|home\s+bargains|the\s+entertainer|smyths(?:\s+toys)?|argos|amazon|currys|boots|superdrug|look\s?fantastic|"
               r"space\s+nk|sephora|fortnum\s*(?:&|and)\s*mason|flannels|house\s+of\s+fraser|debenhams|very|tesco|asda|sainsbury'?s|morrisons|costco|aldi|"
               r"lidl|waitrose|the\s+perfume\s+shop|the\s+fragrance\s+shop|cult\s+beauty|all\s?beauty|notino|scan|box|ao|shop\s?to|the\s+game\s+collection|hit|coolshop)")
_AT_A_SHOP_RE = re.compile(rf"\s*(?:\(\s*(?:at\s+|from\s+)?{_SHOP_NAMES}(?:\.com|\.co\.uk|\s+uk)?\s*\)|(?:\s[-–—|@]|\bat|\bfrom)\s*{_SHOP_NAMES}(?:\.com|\.co\.uk|\s+uk)?)\s*$",
    re.IGNORECASE)


_BOOK_TOO_RE = re.compile(r"\bwaterstones\b|\b(?:hard|paper)(?:backs|covers)\b|\bbooks?\b.*\bbox(?:ed)?\s?set\b|\bbox(?:ed)?\s?set\b.*\bbooks?\b|"
    r"\bdust\s?(?:jacket|wrapper)|\bspredges\b|\bsprayed\b|"
                          r"\bcodex\b|\bbattletome\b|\baudio\s?book|\buncorrected\s+proof\b|\bmanga\b|"
                          r"^(?=.*\bbox(?:ed)?\s?set\b)(?=.*\bvol(?:ume)?s?\b)(?!.*\b(?:dvds?|blu-?ray|cds?|vinyl|\d*lps?)\b)", re.IGNORECASE)
_BLIND_TOO_RE = re.compile(r"\b(?:sonny\s+angels?|smiskis?)\b|^(?!.*\b(?:kayou|cards?|packs?|squishmallows?)\b).*\bblind\s+box(?:es)?\b",
    re.IGNORECASE)
_VINYL_TOO_RE = re.compile(r"(?<!\w)\d{1,2}\s?x?\s?lps?(?!\w)|\btest\s+pressing\b|\s-\s.*\b(?:\d\s?)?(?:cds?|cassettes?)\b", re.IGNORECASE)
_SCENT_TOO_RE = re.compile(r"^(?!.*\b(?:lipstick|creams?|serum|foundation|mascara|moisturi[sz]er|cleanser|shampoo|conditioner|primer|concealer|spf|"
    r"nail|watch|bag|handbag)\b)(?=.*\b(?:\d{2,3}\s?ml|extrait|elixir|gift\s?set)\b)(?=.*\b(?:dior|chanel|creed|versace|armani|gucci|ysl|"
    r"yves\s+saint|tom\s+ford|jo\s+malone|rabanne|gaultier|jpg|mugler|prada|valentino|hugo\s+boss|"
                           r"kurkdjian|mfk|marly|xerjoff|byredo|le\s+labo|diptyque|penhaligon'?s|lattafa|armaf|burberry|givenchy|hermes|lancome|"
                           r"azzaro|calvin\s+klein|carolina\s+herrera|viktor|dolce|paco|"
                           r"montblanc|issey|kilian|initio|amouage|mancera|montale|nishane|roja|replica|acqua\s+di\s+parma|sol\s+de\s+janeiro|"
                           r"marc\s+jacobs|narciso|chloe|boss)\b)", re.IGNORECASE)
_BRANDED_GAME_RE = re.compile(r"(?=.*\b(?:pok[eé]mon|lego)\b)(?=.*\b(?:ps\s?[1-5]|playstation|xbox|nintendo\s+(?:switch|3?ds)|"
    r"switch(?:\s?2)?)\b)(?!.*\b(?:tcg|cards?|pieces|amiibo|figures?|\d{5})\b)", re.IGNORECASE)


@lru_cache(REMEMBER)
def lanes_of(title: str) -> frozenset[str]:
    """The lanes a title names, and more signs that only matter here: a writer's name, "Waterstones", a perfume house with a size.

    Not in ``lanes``: that one also decides how many paid searches a post may use."""
    title = (title or "")[:LONGEST]
    found = set(lanes(title))
    if found & set(WORN):
        return frozenset()  # shoes and clothes have an editions module of their own: streetwear.py
    if VINYL in found:
        found.discard(FRAGRANCE)  # Taylor Swift's "Sweat and Vanilla Perfume" pressing
    if {GAME, VINYL} <= found and re.search(r"\bcollector.*(?:\bw/|\bwith\b|\binc|\+).*\bvinyl\b", title, re.IGNORECASE):
        found.discard(VINYL)  # the record in a collector's edition
    if re.search(r"\bsiege\s+of\s+terra\b", title, re.IGNORECASE):
        found.add(WARHAMMER)  # half the sellers of its novels name only the series
    if found - {WARHAMMER}:
        return frozenset(found)
    if _BRANDED_GAME_RE.search(title):
        found.add(GAME)
    elif other_goods(title):  # LEGO, cards, Funko: they have rules of their own
        return frozenset(found)
    elif _BOOK_TOO_RE.search(title) or _known_writers(_plain(title)) or _ILLUSTRATORS_RE.search(_plain(title)):
        found.add(BOOK)
    elif _BLIND_TOO_RE.search(title):
        found.add(POPMART)  # one box, the whole set or the one you can see: the same three prices
    elif _SCENT_TOO_RE.search(title):
        found.add(FRAGRANCE)
    elif _VINYL_TOO_RE.search(title):
        found.add(VINYL)
    elif re.search(r"\bcurrent\s?body\b", title, re.IGNORECASE):
        found.add(BEAUTY_TECH)
    return frozenset(found)


class Edition(NamedTuple):
    """What one title says about which edition it is."""
    said: frozenset[str]  # only one of the two says it: another edition
    one_of: tuple[tuple[str, frozenset[str]], ...]  # both say it, and nothing agrees: another edition
    words: tuple[str, ...]  # the name, in the order of the title
    writers: frozenset[str]
    spelt: tuple[str, ...] = ()  # the same words as the title spells them, to search with

    def of(self, kind: str) -> frozenset[str]:
        return next((values for name, values in self.one_of if name == kind), frozenset())


class _Reader:
    """Takes the facts out of a title one after the other: what one rule has read, the next one does not see."""

    def __init__(self, title: str) -> None:
        self.raw = (title or "")[:LONGEST]
        self.text = f" {_plain(title)} "
        self.said: set[str] = set()
        self.one_of: dict[str, set[str]] = {}

    def has(self, rx: re.Pattern) -> bool:
        return bool(rx.search(self.text))

    def cut(self, rx: re.Pattern, by: str = " ") -> bool:
        self.text, found = rx.subn(by, self.text)
        return bool(found)

    def take(self, fact: str, rx: re.Pattern) -> bool:
        if self.cut(rx):
            self.said.add(fact)
            return True
        return False

    def choose(self, kind: str, *values: str) -> None:
        self.one_of.setdefault(kind, set()).update(values)


def _sizes_ml(text: str) -> set[int]:
    """The sizes in millilitres. "100ml / 3.4oz" is one size said twice."""
    found = {round(float(n)) for n in _ML_RE.findall(text) if float(n)}
    for ounces in (float(n) * 29.57 for n in _OZ_RE.findall(text)):
        if ounces and not any(abs(ounces - n) <= max(3.0, n * 0.07) for n in found):
            found.add(min((5, 7, 10, 15, 20, 30, 35, 40, 50, 60, 75, 80, 90, 100, 125, 150, 200), key=lambda n: abs(n - ounces)) if ounces < 215
                else round(ounces))
    return found


_ALLY_X_RE = re.compile(r"\brog\s+(?:xbox\s+)?ally[\s-]?x(?!\w|[\s-]+(?:x[\s-]?)?box\b)")  # £740, and the ROG Ally £430: one letter, which no other rule compares

_ALLY_X_OR_XBOX_RE = re.compile(r"\brog\s+(?:xbox\s+)?ally[\s-]?x(?:\s+-?\s*|-\s+)box\b")  # "Ally X Box Sealed". ("Ally X-Box" is the Xbox one)


def _ordinary_facts(r: _Reader, which: frozenset[str]) -> None:
    """What can be compared on every product, as it costs nothing: many titles do not show their lane ("1 Million 100ml")."""
    for name, rx in _HANDLED:
        if name != "fake" or which:
            r.take(name, rx)
    if kind_of_box(r.raw) and r.has(_rx(r"box(?:es)?|cases?|delight")):
        r.cut(_IN_THE_BOX_OF_CARDS_RE)
    if r.has(_ALLY_X_RE):
        r.said.add("model:ally x")
    elif r.has(_ALLY_X_OR_XBOX_RE):
        r.said.add("model:ally x or xbox")  # not to be told apart, so neither of the two
    for name, rx in _SIGNED:
        if r.take(f"signed:{name}", rx):
            r.cut(_SIGNED[2][1])
            break
    limits = {a or b for a, b in _LIMIT_RE.findall(r.text)}
    if which & {BOOK, VINYL, WARHAMMER, JELLYCAT}:
        r.text = re.sub(r"(?<![\w./])1/(?=\d{2,4}(?:00|50)\b|\d00\b)", "1 of ", r.text)  # "1/500" is a kit's scale everywhere else
    if r.take("numbered", _NUMBERED_RE) | r.take("numbered", _OF_A_RUN_RE) and limits:
        r.choose("limit", *limits)
    r.cut(re.compile(r"\b\d{3,5}\s+(?:copies|made|worldwide|pressed|units|only)\b|(?<=\bltd\s)\d{3,5}\b|(?<=\blimited\s)\d{3,5}\b"))
    if FRAGRANCE not in which and (ounces := _OZ_RE.findall(r.text)):
        r.choose("ounces", *(f"{float(n):g}" for n in ounces))  # a Stanley's "40oz" is "1.18L" elsewhere: only another number differs
        r.cut(_OZ_RE)
    sizes = _sizes_ml(r.text)
    several = r.cut(_COUNT_ML_RE)
    r.said |= {f"ml:{n}" for n in sizes}
    if len(sizes) > 1 or several:
        r.said.add("gift set")  # "50ml + 10ml", "5 x 9ml"
    r.cut(_ML_RE), r.cut(_OZ_RE)
    if not other_goods(r.raw) and not (GAME in which and r.has(_HARDWARE_RE)):  # a LEGO set, a tin of cards or a console is itself, whoever calls it a gift set
        r.take("gift set", _GIFT_SET_RE)
    for n in _SCALE_RE.findall(r.text):
        if n != "100" or which & {POPMART}:
            r.said.add(f"scale:{n}")
    if r.said & {"scale:400", "scale:1000", "scale:200", "scale:100"}:
        r.cut(_SCALE_RE)


def _tiers(r: _Reader, *names: str) -> None:
    for name in names:
        if name == "anniversary":  # "30th Anniversary Edition": the number stays part of the name
            r.text = re.sub(r"(?<!\w)(\d{1,3})(?:st|nd|rd|th)\s+(?:anniversary|anniv)(?:\s+(?:ed(?:ition|n)?|celebration))?(?!\w)", r" \1 ", r.text)
        r.take(f"tier:{name}", _TIER_RES[name])


_SIGNED_EDITION_RE = re.compile(r"\bsigned\s+(?:exclusive\s+)?ed(?:itio)?n\b", re.IGNORECASE)
_AS_WATERSTONES_RE = re.compile(r":\s*(signed|exclusive|signed\s+exclusive)\s+edition\b[^()]{0,60}\((?:hardback|paperback)\)", re.IGNORECASE)


def _book(r: _Reader, which: frozenset[str]) -> None:
    r.text = re.sub(r"(?<!\w)(?:bks?\.?|book)(?=\s?\d)", " book ", re.sub(r"(?<!\w)illust?s?(?!\w)\.?", "illustrated ", r.text))
    r.text = _ONE_TO_FEW_RE.sub(lambda m: f" books 1-{max(re.findall(r'[0-9]+', m[0]), key=int)} ", r.text)  # "bks 1, 2 & 3"
    r.text = re.sub(r"(?<!\w)x\s?([2-9])(?=\s+(?:books?|hard|paper|novels?|volumes?)\b)", r" \1 ", r.text)  # "x3 books"
    r.text = re.sub(r"(?<!\w)(?:hard\s?(?:back|cover|bound|bc?k)s?|h/back|h/?bd?|hd?bc?ks?|hcvr|hc|cased)(?!\w)", " hardback ", r.text)
    r.text = re.sub(r"(?<!\w)(?:paper\s?-?(?:back|bc?k)|p/?b|pbk|soft\s?-?\s?(?:back|cover)|mass\s+market|mmpb)(?!\w)", " paperback ", r.text)
    if WARHAMMER in which and not re.search(r"\bhardback|\bpaperback|\b(?:special|limited|collector'?s?|signed)\b|\bnovel\b|\bbooks?\b",
        r.text) or re.search(r"\bbattle\s?force\b", r.text):
        # a box of miniatures: one thing, whatever each seller calls it
        r.cut(_rx(r"(?:launch\s+)?box(?:ed)?\s?-?\s?(?:sets?|game)|launch\s+box|set"))
    for name, rx in _HOUSES:
        r.take(f"house:{name}", rx)
    r.take("audio", _rx(r"audio\s?-?\s?books?|audio\s+cds?|mp3|kindle|e\s?-?books?|epub")), r.take("large print", _rx(r"large\s+(?:print|type)"))
    r.take("proof", _rx(r"(?:uncorrected\s+|bound\s+)?proof(?:\s+cop(?:y|ies))?|arc|advance(?:d)?\s+(?:reader'?s?\s+)?cop(?:y|ies)"))
    r.take("later printing", _rx(r"(?:2nd|3rd|[4-9]th|1\dth|second|third|later)\s+(?:print(?:ing)?|impression|reprint)|reprint"))
    r.take("first", _FIRST_RE)
    r.take("edges", _EDGES_RE)
    if _SIGNED_EDITION_RE.search(r.raw):
        r.choose("perhaps", "printed once")
    if as_waterstones := _AS_WATERSTONES_RE.search(r.raw):  # "The Divines: Exclusive Edition - Killmarth Trials Book 2 (Hardback)"
        r.choose("perhaps", "waterstones", *(["waterstones exclusive"] if as_waterstones[1].lower().endswith("exclusive") else []))
    # "Solo Leveling" is sold as both
    for told, rx in (("drawn", _rx(r"mangas?|comics?|graphic\s+novels?|manhwa")), ("written", _rx(r"light\s+novels?|novels?"))):
        if r.cut(rx):
            r.choose("told", told)
    r.take("slipcase", _rx(r"slip\s?-?\s?cased?|traycase|solander\s+box|clam\s?shell(?:\s+box)?"))
    r.take("leather", _rx(r"(?:faux\s+|real\s+|full\s+|quarter\s+)?leather(?:\s?-?(?:bound|effect|ette))?"))
    illustrator = re.search(r"(?<!\w)illustrat(?:ed|ions)\s+by\b", r.text)
    if r.take("illustrated", _rx(r"(?:interactive\s+(?:&\s+|and\s+)?|fully\s+)?illustrat(?:ed|"
        r"ions)(?:\s+ed(?:ition)?)?(?:\s+by)?")) and illustrator and "house:folio" in r.said:
        r.said.discard("illustrated")
    if re.search(r"\billustrated\s+by\s+the\s+author\b", _plain(r.raw)):
        r.choose("illustrator", "author"), r.cut(_rx(r"(?:by\s+)?the\s+author"))
    if by := _ILLUSTRATORS_RE.findall(r.text):
        r.choose("illustrator", *(name.replace(" ", "") for name in by))
        r.cut(_ILLUSTRATORS_RE)
        if "house:folio" not in r.said:
            r.said.add("illustrated")
    r.cut(_rx("interactive"))
    r.text = _VOLUME_THEN_KIND_RE.sub(r"\1 \2 , ", r.text)  # "Volume 2 Hardcover" is one book, "2 Hardcovers" are two
    counts = {_NUMBER_WORDS.get(n, n) for n in re.findall(r"(?<!\w)(?:sets?\s+of\s+)?(\d{1,2}|two|three|four|five|six|"
        r"seven)(?=\s?-?\s?(?:x\s+)?(?:books?|hardbacks?|paperbacks?|volumes?)\b)|(?<=\bset\sof\s)(\d)\b", r.text) for n in n if n}
    counts |= {n for n in re.findall(r"\bbooks?\s+(?:1|one)\s*(?:-|to)\s*(\d{1,2})\b", r.text)}
    paper = "paperback" in r.text
    r.text = re.sub(r"(?<!\w)(hardback|paperback)s(?!\w)", r"\1", r.text)
    if r.take("several books", _MORE_BOOKS_RE):
        r.cut(_rx(r"collection|books?")), r.choose("how many", *counts)
    if paper:
        r.said.add("paperback")
    elif re.search(r"\bhardback\b", r.text):
        r.choose("binding", "hardback")
    if (series := _SERIES_BOOK_RE.search(r.text)) and (names := {_stem(w.replace("'", "")) for w in series[1].split()} - _NEVER - _FACT_WORDS):
        r.choose("series", *names, series[2])
    r.cut(_rx("hardback|paperback"))
    r.text = re.sub(r"\b(gryffindor|slytherin|ravenclaw|hufflepuff)\s+(?:house\s+)?edition\b", r" \1 ", r.text)
    for word, number in _VOLUME_RE.findall(r.text):
        number = _ROMAN.get(number) or _NUMBER_WORDS.get(number) or {"i": "1", "v": "5", "x": "10", "one": "1"}.get(number, number)
        if number.isdigit():
            r.choose("volume", number)
            if word.startswith(("vol", "part", "issue", "tier")):
                r.said.add(f"volume:{number}")
    r.text = _VOLUME_RE.sub(lambda m: f" {_ROMAN.get(m[2]) or _NUMBER_WORDS.get(m[2])
        or {'i': '1', 'v': '5', 'x': '10', 'one': '1'}.get(m[2], m[2])} ", r.text)
    _tiers(r, "deluxe", "collector", "anniversary", "special", "limited", "exclusive")


_CHAPTERS_RE = _rx(r"blood\s+angels|dark\s+angels|space\s+wolves|black\s+templars|deathwatch|ultramarines|imperial\s+fists|iron\s+hands|"
    r"raven\s+guard|salamanders|white\s+scars|crimson\s+fists")
_ONE_TO_FEW_RE = re.compile(r"(?<!\w)(?:books?|vol(?:ume)?s?\.?)\s*1(?:\s*(?:,|&|\+|and|-|to)\s*(?:&\s*|and\s+)?[2-9]\b){1,8}")
_VOLUME_THEN_KIND_RE = re.compile(r"(#|\bvol(?:ume)?|\bbook|\bpart|\bno)\.?\s*(\d{1,2}|two|three|four|five|six|seven)\s+(?=hardback|paperback|book)")
_CITADEL_RE = _rx(r"citadel\s+(?:base|layer|shade|contrast|dry|technical|air)")
_RULES_NOW = {"10", "11", "4"}  # 40,000 and Age of Sigmar: a box "9th Edition" has other models in it than today's


def _warhammer(r: _Reader, which: frozenset[str]) -> None:
    if r.has(_rx(r"age\s+of\s+sigmar|aos")):
        r.choose("system", "sigmar")
    if r.has(_rx(r"(?:wh\s?)?40\s?k|40\s?000")):
        r.choose("system", "40k")
    if r.cut(_rx(r"(?:warhammer\s+|wh\s?)?30\s?(?:k|000)")):
        r.choose("system", "30k")
    r.cut(_rx(r"(?<=citadel )colou?r"))
    if r.has(_CITADEL_RE) and len([f for f in r.said if f.startswith("ml:")]) == 1 and not r.has(_rx(r"sets?|sprays?|primer|brush(?:es)?|paints|pots")):
        r.cut(_rx(r"(?:pot\s+of\s+)?paint|pot"))  # "Citadel Base: Leadbelcher (12ml)" is a pot of paint
    r.text = re.sub(r"\bnids?\b", "tyranids", r.text)
    if r.has(_rx(r"black\s+library|hard\s?(?:back|cover)|paper\s?back|hb|pb|novels?|omnibus|codex|battletome|rule\s?book|"
        r"audio\s?book")) or _known_writers(r.text):
        r.said.add("a book")
    if r.has(_rx(r"siege\s+of\s+terra|horus\s+heresy|primarchs")):  # "The Solar War (Siege of Terra Book 1)": half the sellers leave the number out
        number_in_it = re.compile(r"(?<!\w)(?:(?:(?<=terra )|(?<=heresy )|(?<=primarchs ))#?|(?:book|bk|no\.?|#)\s?#?)(\d{1,2})(?!\w)")
        if named := number_in_it.findall(r.text):
            r.choose("number in the series", *named), r.cut(number_in_it)
    r.cut(_rx(r"(?:warhammer\s+|wh\s?)?(?:40\s?k|40[\s.]?000)|warhammer(?:\s+age\s+of\s+sigmar)?|age\s+of\s+sigmar|aos|games\s+workshop|"
        r"black\s+library|(?:the\s+)?horus\s+heresy|(?:the\s+)?siege\s+of\s+terra"))
    if not r.has(_rx(r"legions\s+imperialis|adeptus\s+titanicus|aeronautica(?:\s+imperialis)?")):
        r.take("scale:epic", _rx(r"epic\s+scale"))  # the same tank an inch long, for another game
    r.cut(_rx(r"epic\s+scale|model\s+kits?|core(?=\s+(?:box|set)(?!\s+(?:only|rules)))"))
    if r.has(_rx(r"battle\s?force")):  # each autumn's boxes are the Christmas ones
        r.cut(_rx(r"\(?(?:christmas|xmas)(?:\s+20\d\d)?\)?"))
    r.text = re.sub(r"\bmark\s+(?=[ivx]+\b|\d)|\bmk(?=[ivx]+\b|\d)", " mk ", re.sub(r"\bbattle\s+force\b", " battleforce ", r.text))
    if r.has(_CHAPTERS_RE):  # they are Space Marines, whether a seller says so or not
        r.cut(_rx(r"(?<!chaos )space\s+marines"))
    for number in re.findall(r"(?<!\w)(\d{1,2})(?:st|nd|rd|th)\s+ed(?:ition|n)?\b", r.text):
        r.choose("rules", number)
        if number not in _RULES_NOW or r.has(_rx(r"codex|battletome|rule\s?book|datacards|index|starter\s+set")):
            r.said.add(f"rules:{number}")
    r.cut(re.compile(r"(?<!\w)\d{1,2}(?:st|nd|rd|th)\s+ed(?:ition|n)?\b"))
    r.take("part of it", _rx(r"(?:\w+\s+)?half|(?:new\s+)?on\s+sprues?|sprues?|nos|bits|bitz|split|\d+\s+(?:models?|miniatures?|minis)|transfers|"
        r"datacards|(?:core\s+)?rules?(?:\s?book)?|dice|tokens"))
    r.take("built", _rx(r"(?:pro\s+)?painted|assembled|built|undercoated|primed|based|stripped|converted"))


_SWING_TAG_RE = _rx(r"(?:with\s+)?(?:(?:paper|original|its)\s+)?(?:swing|hang)\s?-?\s?tags?|tagged")


def _jellycat(r: _Reader, which: frozenset[str]) -> None:
    r.text = re.sub(r"\bjelly\s+cat\b", "jellycat", re.sub(r"\bfuddle\s?-?\s?wuddle", "fuddlewuddle", r.text))
    r.text = re.sub(r"\bamuse?ables?\b", "amuseable", re.sub(r"\bbarth?ol[eo]mew\b", "bartholomew", r.text))
    r.cut(_rx(r"(?<=\s)(?:in\s+)?sizes?|approx(?:imately)?|cm\s+tall")), r.cut(_SWING_TAG_RE)
    for name, rx in _JELLY_FORMS:
        r.take(f"form:{name}", rx)
    r.said.discard("form:more") if r.said & {"gift set"} else None
    if "form:charm" in r.said:
        r.said.discard("form:key ring")
        r.cut(_rx(r"clips?(?:\s?-?\s?on)?"))
    sized = r.has(_SIZED_RE)
    sizes, heights = set(), {int(n) for n in _CM_RE.findall(r.text)}
    for name, rx in _SIZE_RES:
        if name in ("medium", "huge", "small") and not sized:  # "Little Pig", "Big Spottie": a name, unless the line is sold in sizes
            rx = {"medium": _rx(r"medium|med"), "huge": _rx(r"huge"), "small": _rx(r"small")}[name]
        if r.cut(rx):
            sizes.add(name)
    if sized and r.said.isdisjoint({"form:charm"}) and re.search(r"\blittle\b", r.text) and (heights & set(range(15, 23)) or not sizes
        and (re.search(r"\blittle\s+(?:bashful|odell|dexter)|bashful[^()]{0,40}\blittle\b", r.text) or _LITTLE_LAST_RE.search(r.text))):
        r.cut(_LITTLE_RE)
        sizes.add("small")
    r.said |= {f"size:{name}" for name in sizes if len(sizes) == 1 or not (name == "small" and "tiny" in sizes)}
    if heights:
        r.choose("height", *map(str, heights))
    if "form:bag" in r.said:
        r.cut(_rx(r"(?:with\s+)?(?:an?\s+)?(?:adjustable\s+|removable\s+)?straps?"))
    if sized and r.said.isdisjoint({"form:charm", "form:bag"}):
        r.said.add("sold in sizes")
    r.cut(_CM_RE), r.cut(_INCHES_RE)
    if re.search(r"\bbear\b", r.text) and not r.has(_rx(r"bashful|fuddlewuddle|cordy|poppet")):
        r.cut(_rx("brown"))  # any bear is, but for the lines sold in several colours


# What the figure lies in, inside its box. ("No box", "bag only" and "opened box" have been read before)
_FOIL_RE = _rx(r"(?:(?:sealed|unopened|original|inner|in)\s+){0,3}foil(?:\s?-?\s?(?:bag|pack|packet|wrapper))?(?:\s+(?:sealed|unopened|intact))?")


def _popmart(r: _Reader, which: frozenset[str]) -> None:
    r.text = re.sub(r"\bcry\s+baby\b", "crybaby", re.sub(r"\bskull\s+panda\b", "skullpanda", r.text))
    r.text = re.sub(r"\bpop\s+mart\b", "popmart", r.text)
    r.text = re.sub(r"\bblind\s?-?\s?bags?\b", " blind box ", re.sub(r"\b([an])\s+to\s+([mz])\b", r"\1-\2", r.text))
    r.text = re.sub(r"\bpendent(?=s?\b)", "pendant", r.text)
    r.cut(_SWING_TAG_RE), r.cut(_FOIL_RE)
    # "case fresh", "chance of a secret": one box as it came
    r.cut(_rx(r"case\s+fresh|(?:with\s+)?(?:a\s+)?(?:chance|possib\w+)\s+(?:at|of|for|to\s+(?:get|pull|win))?\s*(?:an?\s+|the\s+)?(?:secret|chase)(?:\s+figure)?"))
    if r.said & {"scale:400", "scale:1000", "scale:100", "scale:200"}:
        r.cut(_rx("mega|collection|large|big|huge|disney"))
    r.said.discard("gift set")
    r.text = re.sub(r"\bhanging\s+cards?\b", " pendant ", r.text)
    r.cut(_rx(r"(?:with|inc(?:l(?:udes|uding)?)?|\+)\s+(?:(?:its|the|original)\s+)?(?:box\s*(?:,|&|and|\+)?\s*(?:(?:id\s+)?cards?)|(?:id\s+)?cards?\s*(?:&|and|\+)\s*box)"))
    r.take("extra", _rx(r"(?:for|fits?)\s+(?:(?:\d+\s?cm|pop\s?mart|popmart|your|my|the)\s+){0,2}(?:labubus?|dolls?)"))
    for a, b, c, d in _LETTERS_RE.findall(r.text):
        r.said.add(f"letters:{a or c}-{b or d}")
    if r.cut(_LETTERS_RE):
        r.cut(_rx("letters?"))
    counts = {next(filter(None, m)) for m in _SET_COUNT_RE.findall(r.text)}
    r.take("extra", _TOY_FORMS[1][1]), r.take("bag", re.compile(r"(?<!\w)(?:mini\s+)?bags?(?!\s+charm)(?!\w)|"
        r"(?<!\w)(?:pouch(?:es)?|purses?|totes?)(?!\w)"))
    if r.take("secret", _SECRET_RE):
        r.cut(re.compile(r"\b1/\d{2,3}\b"))
    r.take("known one", _KNOWN_RE)
    one = r.cut(re.compile(r"\b(?:one|1|single)\s+(?:sealed\s+)?(?:blind\s+)?box\b|\bfrom\s+(?:an?\s+)?(?:\w+\s+)?(?:case|set|carton|box)\b"))
    one = one | r.cut(_ONE_EACH_RE) | r.cut(re.compile(r"\b(?:1|one)\s+(?=(?:sealed\s+)?(?:blind|figure|random|box))"))
    if _COUNTED_FIGURES_RE.search(r.text):
        r.choose("counted", "figure")
    elif _BOX_FIGURE_RE.search(r.text):
        r.choose("loosely", "figure")
    r.take("carton", _rx(r"(?:sealed\s+)?cartons?"))  # several whole sets
    if few := re.search(r"(?<!whole )(?<!full )(?<!complete )\b(?:set|lot|bundle|pack|box)\s+of\s+([23])\b|(?<!\w)([23])\s?x(?!\w)|"
        r"(?<!\w)x\s?([23])(?!\w)", r.text):
        r.said.add(f"only {few[1] or few[2] or few[3]}")  # three out of a set of six
    if r.take("whole set", _WHOLE_RE):
        r.choose("how many", *counts)
        r.cut(_BLIND_RE)
    elif r.cut(_BLIND_RE) or one:
        r.said.add("one box")
    if r.has(_FIGURE_RE):
        r.choose("form", "figure")
    if r.has(_PLUSH_RE):
        r.choose("form", "plush")
    if r.has(_SOFT_RE):
        r.choose("form", "plush"), r.choose("plush", "pendant")
    elif r.has(_DOLL_RE):  # ("Vinyl Plush Doll Pendant" is the pendant)
        r.choose("form", "plush"), r.choose("plush", "doll")
        r.said |= set() if r.said & {"one box", "whole set"} else {"doll"}
    r.cut(_SOFT_RE), r.cut(_PLUSH_RE), r.cut(_DOLL_RE), r.cut(_FIGURE_RE)
    heights = {int(n) for n in _CM_RE.findall(r.text)}
    if heights:
        r.choose("height", *map(str, heights))
        if max(heights) >= 30 and not r.said & {"scale:400", "scale:1000"}:
            r.said.add("large one")  # £150, and the pendant of the same name £20
    r.cut(_CM_RE)
    r.cut(_rx(r"(?:the\s+)?monsters|labubu"))  # one and the same


def _vinyl(r: _Reader, which: frozenset[str]) -> None:
    r.cut(_rx(r"(?:feat(?:uring)?|ft)\.?\s+[a-z]+\s+[a-z]+"))
    r.text = re.sub(r"\b(?:indies?|independent)\s+exc?\b\.?", "indie exclusive", r.text)
    if r.has(_rx(r"vinyls?|\d{0,2}\s?x?\s?lps?|(?:7|10|12)\s?-?(?:\"|inch|in)|picture\s+discs?|zoetrope|dinked|assai\s+obi|eco\s?-?\s?record")):
        r.said.add("vinyl")
    r.text = re.sub(r"\bstore\s+(?=exclusive\b)", " ", r.text)
    r.cut(_rx(r"bio(?=\s?-?\s?(?:vinyl|attributed))|eco\s?-?\s?(?:record|vinyl)|recycled(?=\s+(?:black\s+)?vinyl)"))
    r.text = re.sub(r"\bdouble\s+(?:lp\s+)?vinyl(?:\s+lps?)?\b", " 2lp ", re.sub(r"\btriple\s+(?:lp\s+)?vinyl(?:\s+lps?)?\b", " 3lp ", r.text))
    r.text = re.sub(r"\b(vol(?:ume)?|part|pt|no)\b\.?\s*(\d{1,2})\b(?=\s+(?:lps?|vinyl|records?)\b)", r"\1 \2 ,", r.text)  # "Vol 4 LP" is one record
    r.text = re.sub(r"\bcolou?r(?:ed)?\b", "coloured", re.sub(r"\btranslucent\b|\bsee\s?-?\s?through\b", "transparent", r.text))
    r.text = re.sub(r"\bmarbled\b", "marble", re.sub(r"\bsplattered\b", "splatter",
        re.sub(r"\bswirled\b", "swirl", re.sub(r"\btri\s?-?\s?colou?r(?:ed)?\b", "tricolour", r.text))))
    for name, rx in _WHERE_RECORDS:
        r.take(f"shop:{name}", rx)
    for name, rx in _LOOK_FACTS:
        r.take(name, rx)
    for name, rx in _FORMATS:
        r.take(name, rx)
    r.text = re.sub(r"\b(\d)\s?x\s?(7|10|12)(?=\s?(?:\"|-?\s?in(?:ch)?\b))", r" \1lp \2", r.text)  # 2x10"
    r.text = re.sub(r"(?<![\"'n]\s)(?<!inch\s)(?<!vinyl\s)(?<!record\s)\bsingle\s+(?=(?:vinyl\s+)?lp\b)", " ", r.text)  # one record, not a 12" single
    sizes = set(_RECORD_SIZE_RE.findall(r.text)) - {"12"}
    r.said |= {f"inches:{n}" for n in sizes}
    if "12" in _RECORD_SIZE_RE.findall(r.text) and re.search(r"\bsingle\b|\bmaxi\b", r.text):
        r.said.add("single")
    r.cut(_RECORD_SIZE_RE)
    discs = {int(m[0] or {"double": 2, "triple": 3, "quadruple": 4}.get(m[1], 1)) for m in _DISCS_RE.findall(r.text)}
    if discs:
        r.choose("discs", str(max(discs)))
        if max(discs) > 2:
            r.said.add(f"discs:{max(discs)}")
    # "Red Vinyl LP", "Pink & White Marble 2LP": the pressing's colour. In "Purple Rain Vinyl" the word next to the vinyl is no colour
    shades = "|".join(_COLOURS)
    r.cut(re.compile(r"(?<!& )(?<!and )(?<!/)(?<!/ )\b(?<!back to )(?<!back in )(?:standard\s+|classic\s+)?black\s+"
        rf"(?=(?:vinyl|\d?\s?x?\s?lps?|disc)\b)(?!\s*[&/]\s*(?:{shades}))"))
    for spot in re.finditer(rf"\b((?:(?:{shades})[\s/&,-]*(?:and\s+|with\s+|in\s+)?)+)[\s)]*(?:vinyl|\d?\s?x?\s?lps?|disc)\b", r.text):
        in_name = re.search(r"\bback (?:to|in) $", r.text[:spot.start()]) is not None  # "Back To Black LP", "Back In Black Red Vinyl"
        for shade in re.findall(rf"\b(?:{shades})\b", spot[1])[in_name:]:
            r.said.add(f"colour:{shade}")
    if called := re.search(r"\b([a-z]{4,})\s+coloured\b", r.text):
        r.choose("called", _stem(called[1]))  # "oyster coloured vinyl"
    if "coloured" in r.text and len({w for w in re.findall(r"[a-z]+", r.text)
        if w in _COLOURS} - {"coloured"}) or "colour:coloured" in r.said and len([f for f in r.said if f.startswith("colour:")]) > 1:
        r.said.discard("colour:coloured")
        r.text = re.sub(r"\bcoloured\b", " ", r.text)
    r.cut(_DISCS_RE)
    r.cut(_LABELS_RE)
    r.cut(re.compile(r"\b(?:19|20)\d\d\s?-\s?(?:19|20)?\d\d\b"))  # "Live Recordings 2003-2009"
    r.take("soundtrack score", _rx("score"))
    r.text = re.sub(r"\b(?:original\s+)?(?:motion\s+picture\s+)?(?:soundtrack|ost)(?:\s+from\s+the)?\b", " soundtrack ", r.text)
    r.cut(_RECORD_TALK_RE)
    _tiers(r, "deluxe", "collector", "expanded", "anniversary", "special", "limited", "exclusive")
    r.take("remaster", _rx(r"(?:\d{4}\s+)?re\s?-?master(?:ed)?(?:\s+\d{4})?"))


def _fragrance(r: _Reader, which: frozenset[str]) -> None:
    r.text = re.sub(r"\bl\s+(?=(?:homme|eau|interdit)\b)", "l'", r.text)
    for rx, ours in _HOUSE_NAMES:
        r.text = rx.sub(ours, r.text)
    r.text = re.sub(r"\bl'\s?(?=eau\s+de\s+(?:parfum|toilette)\b)", "", r.text)  # "La Vie Est Belle L'Eau de Parfum"
    if r.has(_rx("escentricmolecules")) and not r.has(_rx(r"eau\s+de|ed[ptc]|parfum")):
        r.text += " edt "  # all of theirs are
    r.cut(_rx(r"(?<=men's )cologne|(?<=mens )cologne|(?<=men )cologne|(?<=him )cologne|cologne(?=\s+for\s+(?:men|him))"))  # the kind of thing
    if r.has(_rx("jo malone")) and not r.has(_rx(r"cologne\s+intense")):
        r.cut(_rx("cologne"))  # all of hers are
    if named := _FOR_WHOM_RE.search(r.text):  # "Creed Aventus For Her EDP", not "EDP 100ml for her"
        whose = "women" if next(filter(None, named.groups())) in ("femme", "donna", "her", "women") else "men"
        if whose == "women" or not _MENS_LINES_RE.search(r.text) or _WOMENS_LINES_RE.search(r.text):
            r.said.add(f"name:{whose}")
        else:  # "Versace Pour Homme Dylan Blue": the only one there is
            r.cut(_rx(r"pour\s+homme|homme|uomo")), r.choose("for", "men")
    who = {name for name, rx in _GENDERS if r.has(rx)}
    if who == {"women"} and _MENS_LINES_RE.search(r.text) or who == {"men"} and _WOMENS_LINES_RE.search(r.text):
        r.said |= {f"for:{who.pop()}"}
    elif len(who) == 1 and r.has(_FOR_BOTH_RE):
        r.said |= {f"for:{who.pop()}"}
    for who, rx in _GENDERS:
        if r.has(rx):
            r.choose("for", who)
    in_set = "gift set" in r.said
    for name, rx in _SCENT_FORMS:
        if in_set and name != "home":
            found_in_it = {_stem(w.split()[-1]) for w in rx.findall(r.text) if isinstance(w, str) and w.split()}
            r.choose("in the set", *(found_in_it if name == "body" else ()))
            r.cut(rx)
        else:
            r.take(f"form:{name}", rx)
    flankers = {re.sub(r"\s+", " ", w).rstrip("e") for w in _FLANKERS_RE.findall(r.text)}
    r.said |= {f"flanker:{w}" for w in flankers}
    found = set()
    for name, rx in _STRENGTHS:
        if r.cut(rx, " leparfum " if name == "le parfum" else " "):
            found.add(name)
    found.discard("le parfum")
    if "cologne" in found:
        if found - {"cologne"}:
            r.said.add("name:cologne")  # "Creed Aventus Cologne EDP" is not Creed's "Aventus EDP"
        found = found - {"cologne"} or {"edc"}
    r.said |= {f"strength:{s}" for s in found}
    _tiers(r, "limited", "collector", "special", "exclusive", "deluxe")
    r.cut(_SCENT_TALK_RE)
    if in_set:
        r.cut(_rx(r"\d\s?-?\s?(?:piece|pcs?)|sets?"))
    else:
        r.take("gift set", _rx(r"sets?|duo|trio|bundle|twin\s+pack"))


_CONTENTS = frozenset("""
    statue figurine figure bust diorama replica mask helmet stand base map letter book artbook steelbook card postcard poster print lithograph soundtrack vinyl lp cd record coin medal medallion pin badge
    patch sticker decal keyring keychain charm necklace pendant ring notebook journal scarf flag banner lamp dice plush box case pouch bag game disc extra goody content prop sword dagger model compas
    """.split())
_NOT_THE_BOX_RE = _rx(r"only|no|not|missing|without|minus|bundle|controllers?|consoles?|codes?|keys?|choose|either|or|digital|dlc|unopened\s+box")


def _without_contents(text: str) -> str:
    """A collector's edition without the list of what is in it: "Collectors Ed. PS5 with life size mask + stand"."""
    tier = _TIER_RES["collector"].search(text)
    start = tier and re.compile(r"(?:(?<!\w)(?:with|w|inc(?:l(?:udes|uding)?)?)\b\.?|\+|&)").search(text, tier.end())
    if not start or _NOT_THE_BOX_RE.search(text, start.start()):
        return text
    before, listed = text[:start.start()], text[start.end():]
    platforms = [m[0] for _, rx in _PLATFORMS for m in rx.finditer(listed)][:1]
    for _, rx in _PLATFORMS:
        listed = rx.sub(" ", listed)
    pieces = [[_stem(w) for w in re.findall(r"[a-z0-9']+", piece) if w not in _NEVER and w not in _SALE_TALK] for piece in re.split(r"[+&,()]|\band\b|\bwith\b", listed)]
    pieces = [p for p in pieces if p]
    if not pieces or any(p[-1] not in _CONTENTS or len(p) > 5 for p in pieces):  # ("... + Breath of the Wild" is a second game)
        return text
    return f"{before} {' '.join(platforms)} "


def _game(r: _Reader, which: frozenset[str]) -> None:
    for name, rx in _REGION_RE:
        if rx.search(r.raw):
            r.said.add(f"region:{name}")
    r.text = re.sub(r"\bn\.?t\.?s\.?c\.?(?:[\s/-]?u(?:/c)?)?\b|\bus\s+(?:version|import|edition|copy|release)\b|\bjapan(?:ese)?\b|\bimport\b", " ",
        r.text)
    r.cut(re.compile(r"(?:\bincl(?:udes?|uding)?\b|\bwith\b|\+|&)\s+(?:a\s+)?free\s+[\w\s]{0,30}?upgrade\b"))
    r.text = re.sub(r"\bplay\s?sta[a-z]{2,6}(?=\d?\b)", "playstation", re.sub(r"\b([a-z])-([a-z])\b", r"\1\2", r.text))  # "Legends: Z-A" is "ZA"
    r.text = re.sub(r"\bswitch\s?2\s+edition\b", "switch 2", r.text)  # the Switch game with its upgrade: there is no other one for the Switch 2
    r.cut(_rx(r"(?:(?:\+|&|and|with)\s+)?(?:an?\s+)?lenticular(?:\s+art)?\s+cards?"))
    r.text = _without_contents(r.text)
    if contents := _IN_THE_BOX_RE.search(r.text):  # what a collector's edition comes with, or every copy: "w/ Map & Manual"
        if r.has(_TIER_RES["collector"]) or not set(re.findall(r"[a-z]{3,}", contents[1])) - _PAPERS - _NEVER - _SALE_TALK:
            r.text = f"{r.text[:contents.start()]} {r.text[contents.end():]}"
    hardware = r.has(_HARDWARE_RE)
    for name, rx in _NO_CARTRIDGE:
        r.take(name, rx) if not hardware else None
    if hardware:
        r.said.add("hardware")
        return
    for name, rx in _GAME_HOUSES:
        r.take(f"house:{name}", rx)
    r.cut(_rx(r"(?:standard|physical|disc|uk|pal)\s+(?:ed(?:ition|n)?|version|copy)"))
    for name, rx in _PLATFORMS:
        if r.cut(rx):
            r.said.add(f"for:{name}")
    if "for:xbox" in r.said:
        r.said.discard("for:pc")
    _tiers(r, "deluxe", "collector", "anniversary", "ultimate", "premium", "gold", "definitive", "goty", "complete", "launch", "day one", "steelbook",
        "special", "limited", "exclusive")
    r.text = re.sub(r"\bdk\b", "donkey kong", re.sub(r"\bea\s+sports\b", " ea ", r.text))
    r.text = re.sub(r"\bv\b", " 5 ", re.sub(r"\bx\b", " 10 ", re.sub(r"\bbros\b", "brothers", r.text)))
    r.text = re.sub(r"\bthe\s+legend\s+of\s+(?=zelda\b)|\blegend\s+of\s+(?=zelda\b)", " ", r.text)
    r.take("made again", _rx(r"re\s?-?master(?:ed)?|remake"))
    r.said |= {f"named:{m}" for m in re.findall(r"\b([a-z]{3,}(?:'?s)?)\s+edition\b", r.text)
        if m not in ("collectors", "the", "new", "sealed", "pal", "english", "standard", "physical", "this", "switch")}


_EMPTIES_ITSELF_RE = _rx(r"clean\s*(?:&|and)\s*empty|(?:auto|self)\s?-?\s?empty(?:ing)?")


def _beauty_tech(r: _Reader, which: frozenset[str]) -> None:
    r.text = re.sub(r"\bcurrent\s?body(?:\s+skin)?\b", "currentbody", r.text)
    if r.has(_rx("currentbody")) and (series := re.search(r"\bseries\s*(\d)\b", r.text)):
        r.said.add(f"mask series {series[1]}")
    if r.take("machine:selfempty", _rx("selfempty")):
        r.cut(_rx(r"(?:dock|base|station|system)"))
    if r.has(_rx("ghd")):
        r.cut(_rx(r"professional(?:\s+smart)?|smart(?=\s+styler)"))  # every one of theirs is called that
    r.text = re.sub(r"\bco\s?-?\s?anda\s?(?:2x\b|2\b|x2\b)", " coanda2x ", r.text)
    r.text = re.sub(r"\bio\s+series\s+(\d{1,2})\b", r" io\1 ", re.sub(r"\bio\s?(\d{1,2})\b", r" io\1 ", r.text))
    r.text = re.sub(r"\boral\s?-?\s?b\b", " oralb ", r.text)
    if codes := set(_CODE_RE.findall(r.text)):
        r.choose("code", *(re.sub(r"(?<=\d)(uk|eu|us)(?:[a-z]{0,4})$", "", c) for c in codes))
    r.text = re.sub(r"\bplatinum\s?(?:\+|plus\b)", " platinum ", r.text)
    r.take("plug", _PLUG_RE), r.take("pair", _PAIR_RE)
    r.cut(_WITH_PARTS_RE)
    if r.text.count(",") > 2:  # a shop's list of features, "..., LED Lights, HEPA Filter, Blue". The filter alone has no such name
        r.cut(_HEPA_RE)
    r.said |= {f"part:{w.rstrip('s')}" for w in _PARTS_RE.findall(r.text) if isinstance(w, str)}
    r.said |= {f"machine:{re.sub(r'[^a-z]', '', w)}" for w in _MACHINES_RE.findall(r.text)}


_LANE_FACTS = ((GAME, _game), (WARHAMMER, _warhammer), (BOOK, _book), (JELLYCAT, _jellycat), (POPMART, _popmart), (VINYL, _vinyl),
    (FRAGRANCE, _fragrance), (BEAUTY_TECH, _beauty_tech))


def _stem(word: str) -> str:
    if word in ("series", "species"):
        return word
    if word.endswith("oes"):
        return word[:-2]
    word = re.sub(r"(?<=[a-z]{2})our(?=s?$|ed$)", "or", word) if len(word) > 5 else word  # "Rumors"
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")) else word


# ---- what a title may say beside the name ----------------------------------------------------------------------------------------------
# Whole phrases that name no other product. They only explain what the other title leaves out: "Grunge" may be a record's own name
# Who prints a book. (Not "Vintage" or "Headline": those are words of names, and not
# "Everyman's Library" or "Clothbound": those are editions)
_IMPRINTS = (r"dark\s+horse(?:\s+(?:comics|books|manga))?|viz(?:\s+(?:media|manga|signature|llc))?|yen\s+press|kodansha(?:\s+comics)?|titan\s+(?:manga|books|comics)|"
    r"seven\s+seas\s+(?:entertainment|manga)|(?:4th|fourth)\s+estate|image\s+comics|dc\s+comics|marvel\s+comics|boom\s+studios|jonathan\s+cape|michael\s+joseph|hamish\s+hamilton|"
    r"chatto\s*(?:&|and)\s*windus|harvill\s+secker|fitzcarraldo(?:\s+editions)?|gollancz|hodderscape|bloomsbury(?:\s+publishing)?|harper\s?voyager|harper\s?collins|"
    r"(?:penguin\s+)?random\s+house|penguin\s+books|simon\s*(?:&|and)\s*schuster|hodder(?:\s*(?:&|and)\s*stoughton)?|pan\s?macmillan|macmillan|faber(?:\s*(?:&|and)\s*faber)?|john\s+murray|"
    r"canongate|weidenfeld(?:\s*(?:&|and)\s*nicolson)?|del\s+rey|jo\s+fletcher(?:\s+books)?|head\s+of\s+zeus|angry\s+robot|piatkus|electric\s+monkey|farshore|usborne|puffin\s+books|"
    r"scholastic|walker\s+books|hachette|little,\s+brown|little\s+brown\s+book\s+group|orion\s+books|orbit\s+books|doubleday|bantam(?:\s+press)?|transworld|tor\s+(?:books|uk|bramble)|"
    r"dc(?=\s+(?:hard\s?cover|hard\s?back|paper\s?back))|sci\s?-?\s?fi|science\s+fiction|serpent'?s\s+tail|profile\s+books|allen\s+lane|dorling\s+kindersley|thames\s*(?:&|and)\s*hudson|taschen|phaidon")
_LABELS_TOO = (r"darkroom|matador(?:\s+records)?|sub\s+pop|republic\s+records|big\s+machine(?:\s+records)?|transgressive|nonesuch|because\s+music|communion\s+records|legacy\s+recordings|dead\s+oceans|real\s+gone(?:\s+music)?|secretly\s+canadian|jagjaguwar|partisan(?:\s+records)?|ninja\s+tune|def\s+jam|top\s+dawg(?:\s+entertainment)?|tde|third\s+man(?:\s+records)?|"
    r"sacred\s+bones|nuclear\s+blast|roadrunner(?:\s+records)?|fueled\s+by\s+ramen|epitaph|fat\s+possum|captured\s+tracks|bella\s+union|city\s+slang|young\s+turks|saddest\s+factory|"
    r"dirty\s+hit|so\s+young\s+records|speedy\s+wunderground|heavenly\s+recordings|erased\s+tapes|stones\s+throw|blue\s+note|verve(?:\s+records)?|impulse!?\s+records|"
    r"sony\s+music|warner(?:\s+(?:records|music))?|bmg|mercury\s+kx|deutsche\s+grammophon|craft\s+recordings|mondo|waxwork(?:\s+records)?|data\s+discs|laced\s+records|iam8bit|music\s+on\s+vinyl|"
    r"demon\s+records|cherry\s+red(?:\s+records)?|light\s+in\s+the\s+attic|numero(?:\s+group)?")
_GENRES = (r"hip\s?-?\s?hop(?:\s+rap)?|trip\s?-?\s?hop|brit\s?-?\s?pop|post\s?-?\s?punk|shoe\s?gaze|grunge|synth\s?-?\s?pop|(?:indie|alt(?:ernative)?|prog(?:ressive)?|classic|psych|punk|hard|folk|soft|"
    r"pop)\s+rock|heavy\s+metal|nu\s?-?\s?metal|r\s?&\s?b|drum\s*(?:&|and|n)\s*bass|(?:debut|studio)\s+(?:album|lp|record)|rap\s+(?:album|lp)|rap(?=\s*$)|jazz\s+(?:lp|vinyl|album)|house\s+music")
_ASIDE_RES = {BOOK: _rx(_IMPRINTS + r"|(?:sunday|new\s+york)\s+times(?:\s+best\s?-?\s?sell(?:er|ing))?|(?:no\.?\s?1\s+|number\s+one\s+|international\s+)?best\s?-?\s?sell(?:er|ing)|booktok(?:\s+(?:sensation|"
                       r"favou?rite))?|book\s?club|(?:great|good|gripping|brilliant)\s+read|(?:the\s+)?(?:latest|new|brand\s+new)\s+(?:novel|book|thriller)|"
                       r"(?:dark|epic|high|urban|cosy|cozy|progression)\s+(?:fantasy|romance|romantasy)|lit\s?-?\s?rpg|young\s+adult|self\s?-?\s?help(?:\s+book)?|(?:psychological|crime)\s+thriller"),
              VINYL: _rx(f"{_LABELS_TOO}|{_GENRES}"),
              WARHAMMER: _rx(r"model\s+kits?|plastic(?:\s+(?:kit|models?|miniatures?))?|un\s?-?\s?(?:built|assembled|painted)|war\s?games?|table\s?top(?:\s+game)?|sci\s?-?\s?fi|monster"),
              GAME: _rx(r"j?rpgs?|fps|co\s?-?\s?op|(?:survival\s+)?horror(?:\s+game)|(?:action|adventure|racing|fighting|platform|puzzle|open\s+world|role\s+playing)(?:\s+adventure)?\s+game|metroidvania|"
                       r"platformer|rogue\s?-?\s?(?:like|lite)|souls\s?-?\s?like|(?:rare|cult)\s+(?:classic|game)|multi\s?-?\s?player|kids'?\s+(?:\w+\s+)?game|(?<=fc\d\d )football(?:\s+game)?|football\s+game|single\s?-?\s?player|family\s+game|reversible\s+(?:cover|sleeve)"),
              FRAGRANCE: _rx(r"niche|(?:private|the\s+private)\s+blend|designer(?:\s+(?:fragrance|scent|perfume))?|full\s+size|(?:sealed\s+|gift\s+|original\s+|retail\s+)?box(?!\s*sets?)|"
                            r"(?:with|w|\+|&|and|inc)\s+(?:gift\s+)?(?:ribbon|bag|box)(?:\s*(?:&|and|\+)\s*(?:gift\s+)?(?:ribbon|bag|box))?|gift\s?-?\s?wrapped|(?:new\s+)?signature\s+scent|"
                            r"(?:amber|floral|woody|vanilla|citrus|oriental)\s+(?:scent|notes?)"),
              JELLYCAT: _rx(r"baby\s+safe|nursery|(?:cuddly|stuffed)\s+(?:toy|animal)|animal(?=\s*(?:soft|plush|toy|$))|collectors?(?:\s+item)?"),
              POPMART: _rx(r"designer\s+(?:art\s+)?toys?|art\s+toys?|star\s+people(?=.*twinkle)|(?:official|flagship)\s+store|unscratched|collectors?(?:\s+item)?|kawaii|un\s?-?\s?scratched|hype\s+toy")}


def _stems(text: str) -> set[str]:
    return {_stem(re.sub(r"'s?$", "", w).replace("'", "")) for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)}


def _aside(title: str, which: frozenset[str]) -> set[str]:
    """The words of a title that stand in a phrase naming no other product, and nowhere else: a publisher, a label, a kind of music."""
    text, found = _plain(title), set()
    for lane in which & _ASIDE_RES.keys():
        phrases = " ".join(m[0] for m in _ASIDE_RES[lane].finditer(text))
        found |= _stems(phrases) - _stems(_ASIDE_RES[lane].sub(" ", text)) if phrases else set()  # (not "The Dark, a dark fantasy")
    return found


# Armies of Warhammer. Beside a box that has a name of its own the army says nothing new: "Spearhead City of Ash Skaven v Cities of Sigmar"
_ARMIES_RE = _rx(r"(?:chaos\s+)?space\s+marines?|adeptus\s+(?:astartes|custodes|mechanicus)|astra\s+militarum|imperial\s+(?:guard|knights?)|adepta\s+sororitas|sisters\s+of\s+battle|"
    r"grey\s+knights|chaos\s+(?:knights?|daemons)|world\s+eaters|death\s+guard|thousand\s+sons|emperor'?s\s+children|black\s+legion|iron\s+warriors|night\s+lords|word\s+bearers|alpha\s+legion|"
    r"(?:craftworlds?\s+)?(?:asuryani|aeldari|eldar)|drukhari|dark\s+eldar|harlequins|necrons?|orks?|tyranids?|t'?au(?:\s+empire)?|(?:leagues\s+of\s+)?votann|genestealer\s+cults?|"
    r"stormcast(?:\s+eternals)?|skaven|slaves\s+to\s+darkness|(?:blades\s+of\s+)?khorne|(?:maggotkin\s+of\s+)?nurgle|(?:disciples\s+of\s+)?tzeentch|(?:hedonites\s+of\s+)?slaanesh|nighthaunt|"
    r"ossiarch(?:\s+bonereapers)?|soulblight(?:\s+gravelords)?|flesh\s?-?\s?eater\s+courts|gloomspite(?:\s+gitz)?|orruk(?:\s+warclans)?|ogor(?:\s+mawtribes)?|sons\s+of\s+behemat|seraphon|"
    r"sylvaneth|lumineth(?:\s+realm\s?-?\s?lords)?|daughters\s+of\s+khaine|idoneth(?:\s+deepkin)?|kharadron(?:\s+overlords)?|fyreslayers|cities\s+of\s+sigmar|helsmiths(?:\s+of\s+hashut)?|"
    r"blood\s+angels|dark\s+angels|space\s+wolves|black\s+templars|deathwatch|ultramarines|imperial\s+fists|iron\s+hands|raven\s+guard|salamanders|white\s+scars|crimson\s+fists|chaos|imperium|xenos")
_BOXES_RE = _rx(r"battle\s?force|combat\s+patrol|kill\s+team|spear\s?head|army\s+(?:set|box)|boarding\s+patrol|vanguard|start\s+collecting|battle\s?box|starter\s+set|war\s?cry|underworlds|necromunda")
_ONE_ARMY = tuple(_rx(words) for words in (  # two names of one, and the army that a smaller one belongs to
    r"adepta\s+sororitas|sisters\s+of\s+battle", r"astra\s+militarum|imperial\s+guard|cadian?|catachan|krieg|imperium", r"drukhari|dark\s+eldar", r"aeldari|asuryani|craftworlds?|(?<!dark )eldar|xenos",
    r"adeptus\s+custodes|custodes|imperium", r"adeptus\s+mechanicus|ad\s?mech|imperium", r"t'?au(?:\s+empire)?|xenos", r"necrons?|xenos", r"orks?|xenos", r"tyranids?|xenos", r"(?:leagues\s+of\s+)?votann|xenos",
    r"night\s+lords|(?:chaos\s+)?space\s+marines?|chaos", r"iron\s+warriors|(?:chaos\s+)?space\s+marines?|chaos", r"word\s+bearers|(?:chaos\s+)?space\s+marines?|chaos",
    r"black\s+legion|(?:chaos\s+)?space\s+marines?|chaos", r"alpha\s+legion|(?:chaos\s+)?space\s+marines?|chaos", r"red\s+corsairs|(?:chaos\s+)?space\s+marines?|chaos",
    r"world\s+eaters|khorne|chaos(?:\s+space\s+marines)?", r"death\s+guard|nurgle|chaos(?:\s+space\s+marines)?", r"thousand\s+sons|tzeentch|chaos(?:\s+space\s+marines)?",
    r"emperor'?s\s+children|slaanesh|chaos(?:\s+space\s+marines)?", r"chaos\s+knights?|chaos", r"slaves\s+to\s+darkness|chaos", r"imperial\s+knights?|imperium",
    r"(?:blades\s+of\s+)?khorne|chaos", r"(?:maggotkin\s+of\s+)?nurgle|chaos", r"(?:disciples\s+of\s+)?tzeentch|chaos", r"(?:hedonites\s+of\s+)?slaanesh|chaos",
    r"stormcast(?:\s+eternals)?", r"grey\s+knights|imperium"))
_VEHICLES_RE = _rx(r"repulsor|land\s+raider|predator|gladiator|leman\s+russ|rogal\s+dorn|baneblade|hammerhead|rhino|razorback|vindicator|whirlwind|chimera|impulsor|lancer|fellblade|sicaran|spartan|kratos")


def _words_of(rx: re.Pattern, text: str) -> set[str]:
    return {_stem(re.sub(r"'s?$", "", w).replace("'", "")) for m in rx.finditer(text) for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", m[0])} - _NEVER


_ANY_ARMY = frozenset({"chao", "imperium", "xeno"})
_REGIMENTS = frozenset({"krieg", "catachan", "cadian", "cadia"})  # whose models are in the box: another box
_HALVES = tuple((frozenset({box}), halves) for box, halves in (
    ("skaventide", (({"stormcast"},), ({"skaven"},))), ("dominion", (({"stormcast"},), ({"orruk"},))), ("leviathan", (({"space", "marine"},), ({"tyranid"},))),
    ("indomitu", (({"space", "marine"},), ({"necron"},)))))
_UNITS = frozenset("""
    squad terminator veteran captain lord dreadnought knight warrior guard team force hero champion tactical assault heavy support bike intercessor marine box set starter
    commander character company task strike boarding army edition english expansion new unit tank
    """.split())


_AN_ARMY_RE = re.compile(rf"\b(?:army\s+(?:set|box)|old\s+world)\b|{_ARMIES_RE.pattern}")
_AND_AN_ARMY_RE = re.compile(rf"(?:[+&]|\b(?:and|plus)\b)\s*(?:the\s+)?(?:{_ARMIES_RE.pattern})")


def _armies(title: str, sale: str, want: set[str], more: set[str], shared: set[str]) -> tuple[set[str], set[str]]:
    """The words of an army's name that only one of two Warhammer titles gives, where the other words tell which box it is."""
    mine, theirs = _plain(title), _plain(sale)
    ours, others = _words_of(_ARMIES_RE, mine), _words_of(_ARMIES_RE, theirs)
    own = shared - ours - others - _words_of(_BOXES_RE, mine) - _UNITS  # "Armoured Blitzmob": what this box alone is called
    boxed = re.search(r"\bbox(?:ed)?\b(?!\s+only)", theirs)
    if _BOXES_RE.search(mine) and own and (not re.search(r"\b(?:kill\s+team|spear\s?head|starter|underworlds|war\s?cry)\b", mine)
            or len(_ARMIES_RE.findall(theirs)) > 1 or boxed):
        more = more - others  # (one army of a box for two may be sold on its own)
    if len(own) > 1 and others <= _ANY_ARMY:
        want = want - ours
    if len(own) > 1 and boxed and want == {"battleforce"}:
        want = set()
    if {"old", "world"} <= shared:
        more = more - {"fantasy"}  # "Warhammer Fantasy" is what it was called before
    if "tau" in shared:
        want, more = want - {"empire"}, more - {"empire"}
    for box, halves in _HALVES:
        if box <= shared and all(any(w <= set(_words_of(_ARMIES_RE, theirs)) for w in half) for half in halves):
            more = more - others - {"v", "vs", "versu"}  # both armies, so it is not one of them sold on its own
    if {"silent", "king"} <= shared:
        more = more - {"szarekh"}  # that is his name
    if not want and (own or _BOXES_RE.search(mine)):
        for one in _ONE_ARMY:  # "Combat Patrol: Night Lords" and "Night Lords Combat Patrol Chaos Space Marines"
            known = _words_of(one, mine) - _ANY_ARMY - {"space", "marine"}
            if known:
                more = more - (_words_of(one, theirs) - _REGIMENTS if _BOXES_RE.search(mine) and known <= shared else _ANY_ARMY if len(own) > 1 else set())
    return want, more - {"tank"} if _VEHICLES_RE.search(mine) and _VEHICLES_RE.search(theirs) else more


_TALK_WORDS = _SALE_TALK | frozenset(map(_stem, _SALE_TALK))
_MORE_TALK_WORDS = {lane: words | frozenset(map(_stem, words)) for lane, words in _MORE_SALE_TALK.items()}
_BOTH_WAYS_STEMS = {lane: words | frozenset(map(_stem, words)) for lane, words in _BOTH_WAYS.items()}
_SERIES = tuple(tuple(_stem(w) for w in name.split() if w not in _NEVER) for name in _SERIES_NAMES)


# A series is often called after its first book, so "Sunrise on the Reaping & The Hunger Games" is two books. ("Percy Jackson and the ..." is one)
_ANY_SERIES = "|".join(sorted((name.replace(" and ", r"\s+(?:and|&)\s+") for name in _SERIES_NAMES), key=len, reverse=True))
_AND_A_SERIES_RE = re.compile(rf"(?:[+&]|\b(?:and|plus)\b)\s*(?:the\s+)?(?:{_ANY_SERIES})(?!\w)")
_A_SERIES_AND_RE = re.compile(rf"\b(?!harry potter|percy jackson)(?:{_ANY_SERIES})\s*(?:[+&]|\b(?:and|plus)\b)\s*(?:the\s+)?([a-z0-9]+)")


def _book_and_series(title: str, other: str) -> bool:
    """One title joins a book and a series with an "and". (The word behind a series has to be one of the other title: "Empyrean & unread")"""
    text = _plain(title)
    if not re.search(r"[+&]|\b(?:and|plus)\b", text):
        return False
    return bool(_AND_A_SERIES_RE.search(text)) or any(re.search(rf"\b{m[1]}\b", _plain(other)) for m in _A_SERIES_AND_RE.finditer(text))


def _known_writers(text: str) -> set[str]:
    found: set[str] = set()
    joined = f" {' '.join(w for w in re.findall(r'[a-z]+', re.sub(r'(?<=[a-z])[.](?=[a-z][. ])', '', text)) if len(w) > 1)} "
    for name in _WRITERS:
        if f" {' '.join(name)} " in joined or f" {' '.join(reversed(name))} " in joined:
            found.update(name)
    return found


def _writers(text: str) -> set[str]:
    """The words of a writer's name: those everybody knows, or else the person who stands behind "by".

    Beside a known writer, and where it is no person's name, that is who printed or drew it: an edition with a price of its own."""
    known = _known_writers(text)
    if known:
        return known
    people = (m for m in _AFTER_BY_RE.findall(text) if not _PRINTED_BY_RE.search(m) and (m.split()[0] in FIRST_NAMES or len(m.split()[0]) < 4 and len(m.split()) > 1))
    return {w for m in people for w in re.findall(r"[a-z]{2,}", m) if w not in _FACT_WORDS}


@lru_cache(REMEMBER)
def read(title: str, which: frozenset[str] = frozenset()) -> Edition:
    """The facts and the name in a title, read as a product of these lanes."""
    r = _Reader(title)
    which = which | {BOOK} if WARHAMMER in which else which
    writers = _writers(r.text) if BOOK in which else set()
    if which:
        r.text = _EMPTIES_ITSELF_RE.sub(" selfempty ", r.text)  # (not "empty box")
        r.take("part", _PART_RE)
        r.text = f" {without_chatter(r.text)} "  # ("never opened" before "opened")
        r.take("worn", _WORN_RE)
    r.cut(_TALK_RE)
    _ordinary_facts(r, which)
    for lane, facts in _LANE_FACTS:
        if lane in which:
            facts(r, which)
    if not which and (heights := {int(n) for n in _CM_RE.findall(r.text)}):
        r.choose("height", *map(str, heights))
    letters = bool(which & {GAME, VINYL})  # "Silent Hill f", "Kid A", but not a writer's initials
    spelt = [w for w in re.findall(r"[a-z0-9]+(?:'[a-z]+)?", r.text) if w not in _NEVER
        and (len(w) > 1 or w.isdigit() or letters and w not in "nswx")]
    words = [(_ROMAN.get(w) or _NUMBER_WORDS.get(w) or _stem(re.sub(r"'s?$", "", w).replace("'", "")), w) for w in spelt]
    words = [(w, as_spelt) for w, as_spelt in words if w and w not in _NEVER]
    return Edition(frozenset(r.said), tuple(sorted((k, frozenset(v)) for k, v in r.one_of.items() if v)),
                   tuple(w for w, _ in words), frozenset(map(_stem, writers)), tuple(w for _, w in words))


def _some(facts: Iterable[str], *starts: str) -> bool:
    return any(f.startswith(starts) for f in facts)


def _says_nothing_new(fact: str, both: frozenset[str], mine: Edition, theirs: Edition, which: frozenset[str]) -> bool:
    """A fact only one of two titles gives, and what they agree on implies it."""
    perhaps = mine.of("perhaps") | theirs.of("perhaps")
    if fact == "house:waterstones" and "waterstones" in perhaps or fact in ("edges", "tier:exclusive") and "waterstones exclusive" in perhaps \
            and "house:waterstones" in mine.said | theirs.said:
        return True
    if fact == "tier:exclusive":
        return _some(both, "house:", "shop:", "edges", "signed:", "numbered", "tier:", "colour:", "picture", "zoetrope")
    if fact == "colour:coloured":
        named = theirs.words if fact in mine.said else mine.words
        return _some(both, "shop:dinked", "shop:blood") or bool((mine.of("called") | theirs.of("called")) & set(named))
    if fact == "numbered":
        return bool(both & {"shop:dinked", "shop:blood records"}) or bool(mine.of("limit") & theirs.of("limit"))
    if fact == "picture disc":
        return "zoetrope" in both
    if fact == "reissue":  # an old record in a shop today: every new copy of it is one
        return not {f for f in mine.said ^ theirs.said if f != fact} and both <= {"vinyl"}
    if fact == "tier:deluxe" and VINYL in which:
        return _some(both, "shop:") and len({f for f in both if f.startswith("colour:")}) > 1 and bool(mine.of("discs") & theirs.of("discs"))
    if fact == "tier:limited":
        return not which & {WARHAMMER, FRAGRANCE} and ("numbered" in both or bool(both & _ALWAYS_LIMITED)
            or _some(both, "colour:", "zoetrope", "picture", "liquid", "shop:"))
    if fact == "tier:special":
        return _some(both, "house:") and "tier:limited" not in both and GAME not in which  # (Super Rare Games sells both)
    if fact == "first":
        return _some(both, "house:", "numbered") and "house:waterstones" not in both or _some(both, "signed:") and ("house:waterstones" in both
            or "printed once" in perhaps)  # (a "Signed Edition" has one printing; a signed copy may be a later one)
    if fact == "edges":
        return bool(both & _BOOK_BOXES)
    if fact == "slipcase":
        return "house:folio" in both
    if fact == "illustrated":
        return bool(both & {"house:minalima", "house:folio"})
    if fact == "box set":
        return _some(both, "discs:") and "discs:3" not in both  # four records and more come in a box
    if fact == "shop:indie":
        return _some(both, "colour:", "zoetrope", "picture")
    if fact == "strength:parfum":
        return _some(both, "flanker:elixir", "strength:extrait", "flanker:absolu")
    if fact == "strength:edp":  # "Libre Intense" is an eau de parfum, whether the title says so or not
        return _some(both, "flanker:intens", "flanker:extrem", "flanker:exclusif") and not _some(mine.said ^ theirs.said, "strength:edt", "strength:parfum", "strength:extrait", "strength:edc")
    if fact.startswith("machine:") or fact.startswith("ml:") and FRAGRANCE not in which:  # ("Ninja Blast BC151UKNV 530ml")
        return bool(mine.of("code") & theirs.of("code"))  # its model number says which one it is
    if fact == "sold in sizes":
        return _some(both, "size:") or not (mine.of("height") or theirs.of("height"))
    return False


def _height_differs(a: Edition, b: Edition) -> bool:
    """Measured standing or sitting: a few centimetres are no other size. A size's name and a height must fit each other."""
    mine, theirs = ({int(n) for n in e.of("height")} for e in (a, b))
    if mine and theirs and min(abs(x - y) for x in mine for y in theirs) > 3:
        return True
    for one, sizes, heights in ((a, b.said, theirs), (b, a.said, mine)):
        for name, _, low, high in _SIZES:
            spare = 8 if f"size:{name}" in sizes else 0  # both call it Medium: each line has its own, and Smudge's is 34cm
            if name == "medium" and "fuddlewuddle" not in one.words:
                low = 26  # 23cm is the Medium of that line, and the Little one of Odell the octopus
            if f"size:{name}" in one.said and heights and not any(low - spare <= n <= high + spare for n in heights):
                return True
    return False


_EDITION_RE, _AND_RE = _rx(r"ed(?:itio)?n?"), re.compile(r"[+&]|\band\b")


def _and_an_edition(title: str) -> bool:
    """"Ghost of Yotei Collector's Ed & Resident Evil Requiem Steelbook Edition"."""
    text = _plain(title)
    first = _EDITION_RE.search(text)
    joint = _AND_RE.search(text, first.end()) if first else None
    return joint is not None and _EDITION_RE.search(text, joint.end()) is not None


@lru_cache(REMEMBER * 2)
def other_edition(title: str, other: str) -> bool:
    """One of the two is another edition, size, format or part of the thing. The same answer whichever way round it is asked."""
    if title == other:
        return False
    which = lanes_of(title) | lanes_of(other)
    a, b = read(title, which), read(other, which)
    odd = a.said ^ b.said
    if bool(_named_again(title)) != bool(_named_again(other)) and by_name(title, other) or two_in_one(title) != two_in_one(other):
        return True  # "God of War + God of War Ragnarok"
    if JELLYCAT in which:
        if _height_differs(a, b):
            return True
        # "Medium" on one side and its height on the other
        sizes = {f for f in odd if f.startswith("size:")}
        if sizes and (a.of("height") and b.of("height") or not _some(a.said, "size:") and a.of("height") or not _some(b.said, "size:")
            and b.of("height")) and not (_some(a.said, "size:") and _some(b.said, "size:")):
            odd = odd - sizes - {"sold in sizes"}
        elif "sold in sizes" in a.said | b.said and not _some(a.said | b.said, "size:") and bool(a.of("height")) != bool(b.of("height")):
            return True
        odd -= {"sold in sizes"}
    elif a.of("height") and b.of("height") and not a.of("height") & b.of("height"):
        return True
    # "Back To Black LP" and "Back to Black (Vinyl)": named as often in both, so it is part of the name
    odd = {f for f in odd if not (f.startswith("colour:") and a.words.count(f[7:]) == b.words.count(f[7:]) > 0)}
    if any(one.of("counted") and not one.of("form") and "plush" in two.of("form") for one, two in ((a, b), (b, a))):
        return True
    if GAME in which and _and_an_edition(title) != _and_an_edition(other):
        return True
    if GAME in which and "hardware" in a.said | b.said:
        if "hardware" in odd and (set(a.words) & set(b.words)) - _CONSOLES - _COLOURS and not (a if "hardware" in a.said else b).said & {"goods"}:
            return True  # "Astro Bot PS5" and the "Astro Bot DualSense Controller"
        odd = {f for f in odd if not f.startswith(("for:", "named:", "hardware"))}  # what a pad is for is no edition of it
    both = a.said & b.said
    if any(not _says_nothing_new(fact, both, a, b, which) for fact in odd):
        return True
    return any(name not in ("height", "series", "perhaps", "called") and values and theirs and not values & theirs for name, values in a.one_of if (theirs := b.of(name)))


def _joined(words: tuple[str, ...]) -> set[str]:
    """"strike force" is "strikeforce"."""
    return {"".join(words[i:i + n]) for n in (2, 3) for i in range(len(words) - n + 1)}


def _short_for(word: str, title: str) -> set[str]:
    """The words of a title that a short name stands for: "ACOTAR", "TOTK", "MFK". Three letters or more."""
    word = word.rstrip("0123456789")  # "RDR2"
    if not 3 <= len(word) <= 8 or not word.isalpha():
        return set()
    words = re.findall(r"[a-z0-9]+", _plain(title).replace("'", ""))
    start = "".join(w[0] for w in words).find(word)
    meant = words[start:start + len(word)] if start >= 0 else []
    return set() if word in meant else set(map(_stem, meant))  # (Burberry's "Her EDP Rose" is not what "Her" stands for)


@lru_cache(REMEMBER * 2)
def by_name(title: str, sale: str) -> bool:
    """Is this a lane where the name alone decides? A console or a pad has model numbers and colours, which same_item.py knows about."""
    which = lanes_of(title) | lanes_of(sale)
    if not which & BY_NAME:
        return False
    if GAME not in which:
        return True
    a, b = read(title, which), read(sale, which)
    if "hardware" in a.said | b.said:
        return False
    return which != {GAME} or bool({*a.words, *b.words} - (_CONSOLES - {"game", "bundle"}))  # "Nintendo Switch 2": the console itself, there is no name to compare


def _beside(words: tuple[str, ...], name: tuple[str, ...]) -> Iterable[tuple[int, int]]:
    """Where a name of several words stands in a title: (first word, one after the last)."""
    n = len(name)
    return ((i, i + n) for i in range(len(words) - n + 1) if words[i:i + n] == name)


def _people(e: Edition, unknown: set[str], elsewhere: set[str] = frozenset()) -> set[str]:
    """Words nobody could explain that are a person's name: a first name and the surname behind it ("Takehiko Inoue").

    Two first names in a row are a title ("Nick and Charlie"), and so is a name with an 's ("Emily Wilde's Map of the Otherlands")."""
    found: set[str] = set()
    for i, (word, spelt) in enumerate(zip(e.words, e.spelt)):
        if spelt not in FIRST_NAMES or word not in unknown or i + 1 >= len(e.words):
            continue
        last, as_spelt = e.words[i + 1], e.spelt[i + 1]
        if last in unknown | elsewhere and as_spelt.isalpha() and len(as_spelt) > 2 and as_spelt not in FIRST_NAMES | _FACT_WORDS | _NO_SURNAMES \
                and not (i + 2 < len(e.spelt) and e.spelt[i + 2] in _NO_SURNAMES):
            found |= {word, last}  # ("Christopher Ruocchio" in one title, "Ruocchio" in the other)
    return found


def _series_words(e: Edition, unknown: set[str]) -> set[str]:
    """A series everybody knows and the number behind it, where a title names it beside the book's own name: "Siege of Terra 1"."""
    found: set[str] = set()
    for name in _SERIES:
        if name[0] in e.words and unknown & set(name):
            for start, end in _beside(e.words, name):
                near = {w for w in (*e.words[end:end + 1], *e.words[max(0, start - 1):start]) if w.isdigit() and len(w) < 3}
                found |= set(name) | near
    return found


_NO_NAME = frozenset("omnibus trilogy collection complete book story novel series saga set volume".split())
# The year a thing came out, in a sale's title. Not of a thing that comes out every year, nor of a concert
_EVERY_YEAR_RE = _rx(r"annual|diary|calendar|year\s?book|almanack?|wisden|guinness|planner|(?:chapter\s+approved)|deck|store|world\s+cup|season(?!\s+edition)|advent|olympics?|fifa|fc|nba|wwe|nfl|nhl|madden|f1|"
    r"formula|moto\s?gp|football\s+manager|live|tour|concert|festival|unplugged|sessions?|wembley|glastonbury|demos?|bootleg|broadcast|booker|prize")
_YEARS_FROM = {BOOK: 2022, WARHAMMER: 2023, VINYL: 2015, GAME: 2022}
# What the fans call Pop Mart's first Labubu series, and what else they write beside a series
_NICKNAMES = (({"v1"}, {"exciting", "macaron"}), ({"v2"}, {"seat"}), ({"v3"}, {"energy"}), ({"mini", "v4"}, {"pin"}), ({"halloween"}, {"why", "seriou"}),
    ({"hello", "kitty", "friend"}, {"sanrio", "character"}), ({"sanrio"}, {"hello", "kitty"}))
# Names of one game: its fans' short name, and the part of its name that is left out beside a number
_GAME_NAMES = (({"re9"}, {"requiem"}), ({"re8"}, {"village"}), ({"re7"}, {"biohazard"}), ({"re4"}, {"resident", "evil", "4"}), ({"re2"}, {"resident", "evil", "2"}), ({"kcd2"}, {"kingdom", "deliverance", "2"}),
    ({"rdr2"}, {"redemption", "2"}), ({"ff7", "ffvii"}, {"final", "fantasy", "7"}), ({"ff16", "ffxvi"}, {"final", "fantasy", "16"}), ({"mgs3", "mgs"}, {"metal", "gear", "solid"}),
    ({"ds2"}, {"stranding", "2"}), ({"gta"}, {"grand", "theft"}), ({"bo7"}, {"ops", "7"}), ({"bo6"}, {"ops", "6"}), ({"smt"}, {"megami"}), ({"botw"}, {"wild"}), ({"totk"}, {"tear"}))
_SUBTITLES = (({"beach"}, {"death", "stranding", "2"}), ({"beyond"}, {"metroid", "prime", "4"}), ({"wild", "hunt"}, {"witcher", "3"}), ({"hunt"}, {"witcher", "3"}))
_ONE_COLOUR = {"bartholomew": {"brown"}, "odell": {"purple"}, "ricky": {"green"}, "fergu": {"green"}}
_LINES_IN_COLOURS_RE = _rx(r"bashful|fuddlewuddles?|cordy\s+roy|poppets?|luxe|blossom|smudge|snugglets?|bag|charm|dragon|bunn(?:y|ies)|rabbits?|unicorn")


_FIRST_BOOK_RE = _rx(r"(?:book|bk)\s*#?\s*(?:1|one)(?!\s*[-&+,/]\s*\d)")
_IN_A_SET = frozenset("travel pouch pen trio duo piece plus set handbag purse size mini".split())


# What a thing plainly is, where the shop has named it more exactly: a carp is a fish. (Not "pot", "flower" or "charm": Jellycat's "Tulip Pot"
# is not its "Tulip". Not "infantry", "squad" or "warboss" of Warhammer: those are names of boxes)
_PLAINLY = tuple((frozenset(names.split()), frozenset(kind.split())) for names, kind in (
    ("puppy spaniel dachshund labrador poodle pug corgi beagle dalmatian", "dog"), ("bunny", "rabbit"), ("kitten", "cat"), ("carp clownfish goldfish", "fish"), ("carp", "koi"),
    ("sourdough baguette brioche", "bread loaf"), ("pistachio hazelnut almond", "nut"), ("croissant canele eclair madeleine profiterole", "pastry cake french")))
_SELF_TITLED_RE = re.compile(r"^\W*(?:the\s+)?([^()|]{2,40}?)\s+-\s+(?:the\s+)?\1(?=\s*(?:$|[(\[|,-]|(?:\d\s?x?\s?)?(?:lp|vinyl)\b))")


def _prequel(e: Edition, shared: set[str]) -> bool:
    """"Sunrise on the Reaping, Hunger Games prequel": it stands beside the series, and the book is named by more than that."""
    return any("prequel" in e.words[max(0, start - 1):start] + e.words[end:end + 1] and len(shared - set(name) - _NO_NAME) > 1
               for name in _SERIES if name[0] in e.words for start, end in _beside(e.words, name))


def _explained(title: str, sale: str, which: frozenset[str], a: Edition, b: Edition, want: set[str], more: set[str], either: frozenset[str]) -> tuple[set[str], set[str]]:
    """What is left over on either side, without what is known to name no other product."""
    shared = set(a.words) & set(b.words) - either - a.writers - b.writers
    if shared - (mine := _aside(title, which)):
        want = want - (mine - {"self", "help"})  # (Lorrie Moore's "Self-Help" is a book's name)
    more = more - (_aside(sale, which) - set(a.words))
    if WARHAMMER in which:
        mine, theirs = _plain(title), _plain(sale)
        if bool(_AND_AN_ARMY_RE.search(mine)) != bool(_AND_AN_ARMY_RE.search(theirs)) and all(_AN_ARMY_RE.search(text) for text in (mine, theirs)):
            return want, more  # "Grand Cathay Army Set + Emperor's Children Army Set"
        want, more = _armies(title, sale, want, more, shared)
    if FRAGRANCE in which and "gift set" in a.said & b.said and len({f for f in a.said & b.said if f.startswith("ml:")}) > 1:
        want, more = want - _IN_A_SET, more - _IN_A_SET  # the sizes say which set it is
    if POPMART in which:
        want = want - ({"lil"} if {"peach", "riot"} <= shared else set()) - ({"museum"} if {"van", "gogh"} <= shared else set())
    if VINYL in which and "colored" in more and _says_nothing_new("colour:coloured", a.said & b.said, a, b, which):
        more = more - {"colored"}
    if want:
        for names, known in _SUBTITLES if GAME in which else ():
            want = want - names if known <= shared else want
    if GAME in which:
        more = more - ({"football"} if "fc" in a.words else set()) - set().union(*(names for names, known in _SUBTITLES if known <= shared))
    if BOOK in which and "1" in more and len(shared) > 1 and not set(a.words) & _NO_NAME and not _some(a.said | b.said, "box set") and _FIRST_BOOK_RE.search(_plain(sale)):
        more = more - {"1"}  # "Dungeon Crawler Carl", which the series is called after
    if want or not more:
        return want, more
    for names, known in (_NICKNAMES if POPMART in which else ()) + (_GAME_NAMES if GAME in which else ()):
        if known <= set(a.words) and not (names & {"hello", "kitty"} and not names <= more | set(b.words)):
            more = more - names
    if POPMART in which and "v1" in more and "macaron" in shared and "exciting" not in shared:
        return want, more
    if BOOK in which and "prequel" in more and _prequel(b, shared):
        more = more - {"prequel"}
    if VINYL in which and {"self", "titled"} <= more and _SELF_TITLED_RE.search(_plain(title)):
        more = more - {"self", "titled"}  # "DMA'S - DMA'S"
    if JELLYCAT in which:
        joined = _stems(" ".join(re.findall(r"(?:[+&]|\b(?:and|plus|with)\b)\s*((?:\w+ ?){1,3})", _plain(sale))))  # "Croissant and Cake" is two
        more = more.difference(*(kind - joined for names, kind in _PLAINLY if names & shared), {"jellycat"} if set(a.words) & {"amuseable", "fuddlewuddle"} else ())  # nobody else makes those
    if JELLYCAT in which and "vivaciou" in {w[:8] for w in shared}:
        more = more - {"vegetable"}
    if JELLYCAT in which and more == {"christma"} and any(re.fullmatch(r"20\d\d", w) for w in shared):
        more = set()  # "Silver Star (2026)" and "Christmas 2026"
    if VINYL in which and (len(shared) >= 4 or "soundtrack" in a.words):
        more = more - _people(b, more)  # who wrote the film's music
    if JELLYCAT in which and not _LINES_IN_COLOURS_RE.search(_plain(title).replace("bag charm", "")):
        more = more.difference(*(colours for name, colours in _ONE_COLOUR.items() if name in shared))  # Odell is purple, and there is no other
    since = min((y for lane, y in _YEARS_FROM.items() if lane in which), default=0)
    years = {w for w in more if since and re.fullmatch(r"20\d\d", w) and since <= int(w) <= 2030}
    if years and len(years) == 1 and not any(re.fullmatch(r"(?:19|20)\d\d", w) for w in a.words) and not (a.said | b.said) & {"shop:rsd", "first press"} \
            and not _EVERY_YEAR_RE.search(f" {_plain(title)} {_plain(sale)} "):
        more = more - years
    return want, more


# ---- a name with a wrong letter ---------------------------------------------------------------------------------------------------------
_SCENT_HOUSES = tuple(frozenset(map(_stem, name.split())) for name in """carolina herrera|jo malone|issey miyake|marc jacobs|jimmy choo|dolce gabbana|
viktor rolf|calvin klein|ariana grande|narciso rodriguez|estee lauder|ralph lauren|elie saab|chanel|creed|versace|armani|gucci|prada|valentino|rabanne|
gaultier|mugler|burberry|givenchy|hermes|lancome|azzaro|lattafa|armaf|byredo|xerjoff|diptyque|penhaligons|montblanc|kilian|initio|amouage|mancera|montale|
nishane|guerlain|cartier|bvlgari""".replace("\n", "").split("|"))
_WRITER_BEHIND_A_DASH_RE = re.compile(r"\s-\s+([a-z][a-z.' -]{4,40}?)\s*(?:[(|\[]|$)")
_ARTIST_RE, _FRANCHISE_RE = re.compile(r"^\W*([^()|:]{4,60}?)\s-\s"), re.compile(r"^\W*([a-z][a-z' ]{4,40}):\s*\w")


def _names(title: str, which: frozenset[str], a: Edition) -> list[frozenset[str]]:
    """The people and brands a shop's title names, each as its words: the writer, the artist before the dash, the house of a perfume, a game's
    series before the colon."""
    text = _plain(title)
    found = [_stems(m[1]) for lane, rx in ((BOOK, _WRITER_BEHIND_A_DASH_RE), (VINYL, _ARTIST_RE), (GAME, _FRANCHISE_RE)) if lane in which and (m := rx.search(text))]
    found = [frozenset(w for w in words if len(w) > 1) - _NEVER for words in (*found, a.writers)]
    return [n for n in found if 2 <= len(n) <= 4 and not n & (_FACT_WORDS | _NO_SURNAMES | _NO_NAME)] + ([n for n in _SCENT_HOUSES if n <= set(a.words)] if FRAGRANCE in which else [])


def _name_misspelt(title: str, which: frozenset[str], a: Edition, b: Edition, want: set[str], more: set[str]) -> tuple[set[str], set[str]]:
    """"Olivia Deane", "Mel Robins", "Clair Obscure": one wrong letter in a person's or a brand's name, the rest of which stands beside it.

    Only there: "Latias" and "Latios", "Daisy" and "Daisy's" are two products. And nothing else may be left over (``same_name``)."""
    unknown = [w for w in dict.fromkeys(b.words) if len(w) > 4 and w not in a.words and w not in _COLOURS] if want else []
    for name in _names(title, which, a) if unknown else ():
        for word in name & want - _COLOURS:
            near = [w for w in unknown if one_letter_off(word, w)]
            if len(near) == 1 and name - {word} <= set(b.words):
                at = b.words.index(near[0])
                if len(name) == 1 or name & {*b.words[max(0, at - 1):at], *b.words[at + 1:at + 2]}:
                    return want - {word}, more - {near[0]}
    return want, more


_TWICE_RE = re.compile(r"(?<![\w'-])([a-z]{4,20})\s\1(?![\w'-])")


_JOINED_RE = re.compile(r"(?:[+&/]|\b(?:and|plus|with)\b)\s*(?:the\s+)?(([a-z][a-z0-9'-]{2,})(?:\s+[a-z0-9'-]+)?)")
_SHADES = frozenset("light dark deep bright pale".split())  # "Light Purple/Light Green"
_SAID_TWICE = _TALK_WORDS | _FACT_WORDS | _CONSOLES | frozenset("game vinyl record free deluxe blind figure plush spray".split())


_PLUS_JOINS_RE = re.compile(r"\s\+\s*(?:the\s+)?(([a-z][a-z0-9'-]{2,})(?:\s+[a-z0-9'-]+)?)")


_NAMED_BEHIND_A_COMMA_RE = re.compile(r"^\W*(?:the\s+)?(?:(([a-z][a-z0-9'-]{2,})\s+[a-z0-9'-]+)\b[^,]*,\s*(?:the\s+)?\1|([a-z][a-z0-9'-]{2,}),\s*(?:the\s+)?\3)(?![\w'-])")


def _named_again(title: str, joined: re.Pattern = _JOINED_RE) -> set[str]:
    """What is named a second time behind a "+" or an "and": "God of War + God of War Ragnarok" are two games, not the second alone."""
    text = _plain(title)
    comma = _NAMED_BEHIND_A_COMMA_RE.search(text)  # "Hollow Knight, Hollow Knight Silksong": only the first words of the name count here
    first = {comma[2] or comma[3]} - _SAID_TWICE if comma else set()
    return first | {m[2] for m in joined.finditer(text) if m[2] not in _SAID_TWICE  # ("Red & Red Marble" is one record, "Red Dead Redemption & Red Dead Redemption 2" two games)
            and re.search(rf"(?<![\w'-]){re.escape(m[1] if m[2] in _COLOURS or m[2] in _SHADES and m[1].split()[-1] in _COLOURS else m[2])}(?![\w'-])", text[:m.start()])}


@lru_cache(REMEMBER)
def two_in_one(title: str) -> bool:
    """Two things in one listing that share a name. An "and" may stand in one product's name ("UEFA Champions League & UEFA Europa League"),
    but for games; a "+" never does."""
    return "+" in title and bool(_named_again(title, _PLUS_JOINS_RE)) or GAME in lanes_of(title) and bool(_named_again(title))


# What a shop writes behind the name and no seller does. Left out of the post's title only: a sale of the "pre-order bonus" is one of a code
_COMES_WITH = r"(?:\b(?:with|includes?|including|incl)\b\.?|[+&])\s*(?:an?\s+|the\s+)?(?:free\s+|exclusive\s+|printed\s+)*"
_BEHIND_THE_NAME = {
    GAME: rf"(?:[(\[]|\s[-–—|]|,)\s*(?:game\s?card|physical|cartridge|disc|boxed)\s*(?:[)\]]|(?=[-–—|,(]|$))|\bphysical\s+(?:disc|cartridge|game\s?card|copy)\b|\sboxed$|"
          rf"{_COMES_WITH}pre\s?-?\s?order\s+(?:bonus(?:es)?|dlc|gift)(?:\s+(?:dlc|content|pack))?\b",
    POPMART: r"\bcollect[ai]bles?\b",
    BOOK: r"[(\[]?\benglish(?:\s+(?:language|edition|version))?[)\]]?$",
    JELLYCAT: r"\bfor\s+(?:kids|children|babies|toddlers|all\s+ages)\b|\bfrom\s+birth\b",
    VINYL: rf"{_COMES_WITH}(?:lyrics?\s+(?:booklet|sheet|insert)|(?:mp3|digital)\s+download(?:\s+(?:code|card|voucher))?)\b|[(\[]\s*(?:mp3|digital)\s+download(?:\s+(?:code|card))?\s*[)\]]",
    BEAUTY_TECH: rf"(?<=toothbrush ){_COMES_WITH}\d+\s+(?:brush\s?)?heads\b|{_COMES_WITH}\d\s+tubs(?:\s*(?:&|and)\s*lids)?\b|\b\d\s+tubs(?:\s*(?:&|and)\s*lids)?\s+(?=ice\s+cream\s+maker)",
}
_BEHIND_THE_NAME_RES = {lane: re.compile(words, re.IGNORECASE) for lane, words in _BEHIND_THE_NAME.items()}
_IN_ANY_LANE_RE = re.compile(r"[-–—|(]\s*(?:new\s+release|limited\s+(?:to\s+)?\d\s+per\s+\w+)\s*\)?$", re.IGNORECASE)
_A_CONSOLE_RE = re.compile(r"\bdigital\s+edition\b|\bconsoles?\b|\bseries\s+[sx]\b.*\d\s?(?:gb|tb)|\bswitch\s+(?:lite|oled)\b|\bps5\s+(?:slim|pro)\b", re.IGNORECASE)
_ITS_GAME_RE = re.compile(r"[(\[]\s*(?:digital|download|full\s+game|game)\s+(?:game\s+|download\s+)?(?:voucher|download|code|copy)(?:\s+(?:code|voucher))?\s*[)\]]", re.IGNORECASE)


@lru_cache(REMEMBER)
def without_asides(title: str) -> str:
    """The post's title without the words behind its name that say nothing about what it sells for: "(Game Card)", "with Lyric Booklet"."""
    which = lanes_of(title)
    if GAME in which and (_A_CONSOLE_RE.search(title) or _HARDWARE_RE.search(_plain(title))):
        return " ".join(_ITS_GAME_RE.sub(" ", title).split()) if _A_CONSOLE_RE.search(title) else title  # (its "disc" is another console)
    if which:
        title = _IN_ANY_LANE_RE.sub(" ", title)
    for lane in which & _BEHIND_THE_NAME_RES.keys():
        title = _BEHIND_THE_NAME_RES[lane].sub(" ", title)
    return " ".join(title.split()).rstrip(" -–—|,") if which else title


_FROM_A_SHOP_RE = re.compile(rf"\s+(?:bought\s+|purchased\s+)?(?:from|at)\s+{_SHOP_NAMES}(?:\s+with\s+receipt)?\W*$", re.IGNORECASE)


def _doubled(title: str) -> set[str]:
    """Words said twice in a row. (Not "Weezer - Weezer", which is a record called after the band.)"""
    return set(_TWICE_RE.findall(_plain(title).replace("hugo boss boss ", "boss ")))  # the house and its line


_THE_RULES_RE, _BESIDE_THEM_RE = _rx(r"(?:core\s+)?rule\s?books?|core\s+rules"), _rx(r"datacards?|cards?|transfers?|dice|tokens?|sprues?|bits|app|half")


def _the_rules(title: str) -> bool:
    text = _plain(title)
    return bool(_THE_RULES_RE.search(text)) and not _BESIDE_THEM_RE.search(text)


def _left_over(title: str, sale: str) -> tuple[set[str], set[str]] | None:
    """(words of the shop's title that the sale lacks, words of the sale's that nothing explains), or None: they cannot be the same."""
    title, sale = _AT_A_SHOP_RE.sub("", " ".join(title[:LONGEST].split())), " ".join(sale[:LONGEST].split())
    which = lanes_of(title) | lanes_of(sale)
    if JELLYCAT not in which:  # (Harrods and Fortnum's have bears of their own)
        sale = _FROM_A_SHOP_RE.sub("", sale)
    a, b = read(title, which), read(sale, which)
    either = frozenset().union(*(_BOTH_WAYS_STEMS[lane] for lane in which)) if which else frozenset()
    if _doubled(title) != _doubled(sale) or _named_again(title) != _named_again(sale):
        return None  # "Beetlejuice Beetlejuice" is the second film
    talk = _TALK_WORDS | frozenset().union(*(_MORE_TALK_WORDS[lane] for lane in which)) if which else _TALK_WORDS
    mine, theirs = set(a.words), set(b.words)
    want, more = mine - either - theirs, theirs - either - talk - mine
    if WARHAMMER in which and not want | more and _the_rules(title) and _the_rules(sale):
        return want, more  # "Warhammer 40,000 Core Rulebook 10th Edition" has no name beside the game's: ``other_edition`` has looked at the rest
    if not mine & theirs - either and not (_joined(a.words) & theirs or _joined(b.words) & mine):
        return None
    want -= _joined(b.words)
    more -= _joined(a.words)
    for i in range(len(a.words)):  # "strike force" here, "strikeforce" there
        for n in (2, 3):
            if "".join(a.words[i:i + n]) in theirs:
                want -= set(a.words[i:i + n])
            if "".join(b.words[i:i + n]) in mine:
                more -= set(b.words[i:i + n])
    for word in b.words:
        if meant := _short_for(word, title):
            want, more = want - meant, more - {word}
        if word in more and (meant := _short_for(word, sale)):
            more = more - {word}
    for word in a.words:
        if meant := _short_for(word, sale):
            want, more = want - {word}, more - meant
    for word in want | more:  # "Third" and "3rd", "20th" and "20"
        number = _ORDINALS.get(word) or re.sub(r"(?<=\d)(?:st|nd|rd|th)$", "", word)
        for other in (more if word in want else want) if number != word else ():
            if number in (other, _ORDINALS.get(other), re.sub(r"(?<=\d)(?:st|nd|rd|th)$", "", other)):
                want, more = want - {word, other}, more - {word, other}
    if BOOK in which or WARHAMMER in which:
        if a.writers and b.writers and not a.writers & b.writers or _book_and_series(title, sale) != _book_and_series(sale, title):
            return None
        names = a.writers | b.writers
        title_words = mine - either - names
        more -= names
        if len(title_words) >= 2 or names & theirs:  # "Tempest": without its writer it could be any book of that name
            want -= names
        want -= a.of("series") | b.of("series")  # "... The Empyrean Book 3"
        more -= a.of("series") | b.of("series")
        box = WARHAMMER in which and _BOXES_RE.search(_plain(title)) or (a.said | b.said) & {"box set", "several books"}
        # ("Night Lords" are three novels, and an army; a "Percy Jackson" box is not the "Percy Jackson: Heroes of Olympus" one)
        ours, others = (set(), set()) if box else (_series_words(a, want), _series_words(b, more))
        if (title_words & theirs) - ours - others - _NO_NAME and not (ours and others and ours != others):  # ("Eisenhorn: The Omnibus" is not the "Ravenor Omnibus")
            want, more = want - ours, more - others
        if somebody := _people(b, more):
            known = title_words & theirs - _FACT_WORDS
            same_house = _some(a.said & b.said, "house:") or "waterstones exclusive" in a.of("perhaps") and "house:waterstones" in b.said
            if a.writers and not a.writers & theirs or not a.writers and len(known) < (1 if same_house else 2):
                return None  # another writer's book of that name
            if not a.writers and not b.writers or a.said & b.said & {"house:folio"}:  # (beside the writer it is who drew the pictures)
                more -= somebody
        if len(title_words & theirs) >= 2:
            want -= _people(a, want, theirs)
    if VINYL in which and (shades := Counter(w for w in b.words if w in _COLOURS) - Counter(w for w in a.words if w in _COLOURS)):
        if set(shades) != {"black"} or _some(a.said | b.said, "colour:") or len(mine & theirs - either) < 3:
            return None  # "Purple Rain Purple Vinyl"
        more -= {"black"}  # as every record is that says nothing else
    want, more = _name_misspelt(title, which, a, b, want, more)
    want = {w for w in want if not misspelt(w, theirs - mine)}
    more = {w for w in more if not misspelt(w, mine - theirs)}
    return _explained(title, sale, which, a, b, want, more, either) if want or more else (want, more)


@lru_cache(REMEMBER * 2)
def same_name(title: str, sale: str) -> bool:
    """Does the sale's title name the shop's product, word for word? For two titles that are no ``other_edition``.

    Nothing may be left over on either side but what is known to say nothing: a word nobody can explain ("Luxe", "Qahwa", "Scuba")
    is what tells two things of one maker apart."""
    return _left_over(title, sale) == (set(), set())


# ---- a post that leaves out what decides the price ------------------------------------------------------------------------------------
_ALWAYS_IN_SIZES_RE = _rx(r"bashful|fuddlewuddles?|smudge|blossom|bartholomew|cordy\s+roy")
_STRONG_FLANKERS = ("flanker:elixir", "flanker:absolu", "flanker:le parfum", "flanker:eau fort", "flanker:intens", "flanker:extrem", "flanker:profumo", "flanker:exclusif")  # sold in one strength
_NO_STRENGTH_RE = _rx(r"jo\s+malone|candles?|diffusers?|(?:body|hair|perfume)\s+(?:sprays?|mists?)")


_NO_TOY = frozenset({"form:charm", "form:bag", "form:book", "form:key ring"})  # a Jellycat that comes in one size


def _size(e: Edition) -> str:
    """The size a Jellycat's title gives, by name or by its height."""
    named = next((f[5:] for f in e.said if f.startswith("size:")), "")
    return named or next((name for name, _, low, high in _SIZES for n in e.of("height") if low <= int(n) <= high), "")


def marks(title: str) -> frozenset[str]:
    """What tells two machines, two sizes of one Jellycat, or figures from pendants apart although their names agree: "hd440", "size:small",
    "form:figure". Else nothing."""
    which = lanes_of(title)
    e = read(title, which)
    if JELLYCAT in which and not e.said & _NO_TOY and (size := _size(e)):
        return frozenset({f"size:{size}"})
    if POPMART in which:
        return frozenset(f"form:{form}" for form in e.of("form") or (("figure",) if e.of("counted") else ()))
    return frozenset(e.of("code")) if BEAUTY_TECH in which else frozenset()


@lru_cache(REMEMBER)
def leaves_out(title: str) -> str:
    """What this title itself should have said, whatever its sales say: a perfume's "size" or "strength", the "scale" of a MEGA figure."""
    which = lanes_of(title)
    text = _plain(title)
    said = read(title, which).said
    if FRAGRANCE in which and not _some(said, "form:home", "form:body") and "advent" not in text:
        if not _some(said, "ml:"):
            return "size"
        if not _some(said, "strength:", *_STRONG_FLANKERS) and not _NO_STRENGTH_RE.search(text):
            return "strength"
    if POPMART in which and re.search(r"\bmega\b", text) and not _some(said, "scale:", "extra"):
        return "scale"
    return ""


def undecided(title: str, sold_titles: Iterable[str]) -> str:
    """What the post does not say, where that is the price and its sales are of several kinds: "size", "strength", "scale", "model"... or "".

    "Creed Aventus Eau de Parfum" may be 50ml or 100ml: its sales prove nothing, however well they agree."""
    sold = [t for t in sold_titles if t]
    which = lanes_of(title).union(*map(lanes_of, sold))
    if not which or not sold:
        return ""
    if missing := leaves_out(title):
        return missing
    mine = read(title, which)
    name = set(mine.words).difference(*(_BOTH_WAYS[lane] for lane in which)) - mine.writers
    theirs = [e for t in sold if name <= set((e := read(t, which)).words) or same_name(title, t)]  # (a search also finds other things)
    fits = [read(t, which) for t in sold if same_name(title, t) and not other_edition(title, t)]
    if JELLYCAT in which and not _size(mine) and not mine.said & _NO_TOY:
        sizes = {_size(e) for e in theirs if not _some(e.said, "form:")} - {""}
        if len(sizes) > 1 or sizes and _ALWAYS_IN_SIZES_RE.search(_plain(title)):
            return "size"
    for kind, called in (("code", "model"), ("how many", "how many"), ("discs", "discs")):
        if not mine.of(kind) and len({v for e in theirs for v in e.of(kind)} - {"1"}) > 1:
            return called
    if POPMART in which:
        if "whole set" in mine.said and not mine.of("how many") and any(int(n) > 9 for e in fits for n in e.of("how many")):
            return "how many"  # "Whole Set" of six, from sales of "a case of 12"
        forms = {v for e in fits for v in e.of("form")}
        if not mine.of("form") and not (forms == {"figure"} and (mine.of("counted") or mine.of("loosely"))) and (len(forms) > 1 or fits and all(e.of("form") for e in fits)):
            return "form"  # one series comes as figures and as plush pendants
    if BOOK in which and WARHAMMER not in which and "paperback" not in mine.said and not mine.of("binding") \
            and not _some(mine.said, "house:", "tier:", "edges", "signed:", "leather", "slipcase") \
            and (len({"paperback" in e.said for e in theirs}) > 1 or fits and all(e.of("binding") for e in fits)):
        return "binding"
    return ""


_RULES_BOOK_RE = _rx(r"codex(?:es)?|battletomes?|(?:core\s+)?rule\s?books?|core\s+book|army\s+book|index")  # printed as hardbacks only: nobody says so


def binding_left_open(title: str, sale: str) -> bool:
    """A Black Library hardback, and somebody's copy that may be the paperback. In a deal the shop's price tells; an auction's bid does not."""
    which = lanes_of(title) | lanes_of(sale)
    if not {BOOK, WARHAMMER} <= which or _RULES_BOOK_RE.search(_plain(title)):
        return False
    a, b = read(title, which), read(sale, which)
    return bool(_kind(a, "binding")) and not _kind(b, "binding") and not _some(b.said, "house:", "tier:", "edges", "signed:", "leather", "slipcase")


_A_BOOK_RE, _MODELS_RE, _A_BOX_RE = _rx(r"books?"), _rx(r"miniatures?(?!\s+(?:games?|war))|minis|models"), _rx(r"box(?:ed)?(?:\s?-?\s?set)?|sets?")
_ONLY_MODELS_RE = _rx(r"combat\s+patrol|battle\s?force|spear\s?head|army\s+(?:set|box)|boarding\s+patrol|vanguard|start\s+collecting|battle\s?box")
# Boxes with a book, cards or terrain beside the models. The makers' own titles do not say "box"
_MIXED_BOX_RE = _rx(r"leviathan|skaventide|armageddon|indomitus|dominion|saturnine|age\s+of\s+darkness|cursed\s+city|hive\s?storm|hive\s+secundus|warhammer\s+quest|blood\s+bowl|kill\s+team|necromunda|underworlds|war\s?cry|starter\s+set")


def out_of_the_box(title: str, sale: str) -> bool:
    """"Warhammer 40k Leviathan Book", or its "Miniatures": out of the "Leviathan Box Set", which people split. Not the "Miniatures" of a Combat
    Patrol, which holds nothing else, nor the "Book" of what may be a book ("Arks of Omen: Angron")."""
    if WARHAMMER not in lanes_of(title) | lanes_of(sale):
        return False
    a, b = _plain(title), _plain(sale)
    mixed = bool(_A_BOX_RE.search(a) or _MIXED_BOX_RE.search(a)) and not _ONLY_MODELS_RE.search(a)
    if _A_BOOK_RE.search(b) and not _A_BOOK_RE.search(a) and "a book" not in read(title, lanes_of(title) | lanes_of(sale)).said:
        return mixed or bool(_ONLY_MODELS_RE.search(a))
    return bool(mixed and _MODELS_RE.search(b) and not _MODELS_RE.search(a) and not _A_BOX_RE.search(b))


def _kind(e: Edition, kind: str) -> str:
    """Hardback or paperback, figure or plush, how many: what a title says of this one kind, or ""."""
    if kind == "binding":
        return "paperback" if "paperback" in e.said else "hardback" if e.of("binding") else ""
    said = e.of(kind)
    if kind == "how many" and not said and ("letters:a-z" in e.said or sum(f.startswith("letters:") for f in e.said) > 1):
        return "28"  # "A-M & N-Z": both boxes
    return max(said, key=lambda v: int(v) if v.isdigit() else 0) if said and (kind == "how many" or len(said) == 1) else ""


_GOES_WITH = {"binding": ("paperback",), "form": ("doll",), "how many": ("letters:",), "for": ("for:", "name:")}


def _alike_but_for(kind: str, mine: Edition, theirs: Edition, which: frozenset[str]) -> bool:
    """The same edition, whatever the two say of this one kind."""
    name, both = set(mine.words).difference(*(_BOTH_WAYS[lane] for lane in which)) - mine.writers, mine.said & theirs.said
    return name <= set(theirs.words) and not any(not f.startswith(_GOES_WITH[kind]) and not _says_nothing_new(f, both, mine, theirs, which) for f in mine.said ^ theirs.said)


def _near(price: float, other: float) -> bool:
    return 0.8 <= price / other <= 1.25


def one_kind(title: str, kept: list, comps: Iterable) -> list:
    """The matching sales (``kept``, each with a title and a price) without those that only leave out what decides the price.

    "Throne of Glass Box Set": six sellers say that theirs is the hardback one, and one does not. That one does not tell what the post sells.
    What the post leaves out is only settled by three sales that leave it out too and agree; not by three at the price of the kind that most
    sellers name. And a sale that says nothing, at the price of those that say another kind than the post, is one of them."""
    which = lanes_of(title)
    mine = read(title, which)
    if FRAGRANCE in which and not mine.of("for"):  # "Mens" is only talk, unless there is one for women too and it costs something else
        theirs = [(v, c.price_gbp) for c in comps if (v := _kind(e := read(c.title, which), "for")) and _alike_but_for("for", mine, e, which)]
        men, women = ([price for v, price in theirs if v == who] for who in ("men", "women"))
        named = [c for c in kept if read(c.title, which).of("for")]
        silent = [c for c in kept if not any(c is n for n in named)]
        asked = [c.price_gbp for c in silent]
        if men and women and not _near(median(men), median(women)):
            if len(men) > 1 and len(women) > 1 or len(silent) < max(3, len(theirs)):
                return []
            kept = silent  # one seller's "for Women" among a dozen that say nothing: a scent for both, and what he took for it is his affair
        elif named and sum(not _near(price, usual := median(c.price_gbp for c in named)) for price in asked) * 2 >= len(asked) > 0:
            if len(asked) > 2 and not _near(median(asked), usual):
                # most say "Men" and the rest cost something else: "Carolina Herrera CH Men" is not "CH"
                if len(silent) <= len(named) and max(asked) > min(asked) * 1.25:
                    return []
                kept = silent
            elif len(asked) == 2 and max(asked) <= min(asked) * 1.15 and not _near(median(asked), usual) and len(named) < 8:
                return []  # two that agree on a price of their own may well be another scent, unless nearly all name this one
            else:  # one odd sale, or two that do not agree, prove no second scent
                kept = [c for c in kept if any(c is n for n in named) or _near(c.price_gbp, usual)]
    kinds = ["form", "how many"] if POPMART in which else []
    if BOOK in which and WARHAMMER not in which and not _some(mine.said, "house:", "tier:", "edges", "signed:", "leather", "slipcase"):
        kinds.append("binding")
    for kind in kinds if kept else ():
        own, others = _kind(mine, kind), {}
        for c in comps:
            theirs = read(c.title, which)
            if (said := _kind(theirs, kind)) and said != own and (kind != "how many" or int(said) > 9) and _alike_but_for(kind, mine, theirs, which):
                others.setdefault(said, []).append(c.price_gbp)
        silent = [c for c in kept if not _kind(read(c.title, which), kind)]
        if not others or not silent and own or kind == "form" and not own and len(others) < 2:
            continue  # (a Labubu is plush whether its seller says so or not, unless figures of it are on sale too)
        ours = [c.price_gbp for c in kept if own and _kind(read(c.title, which), kind) == own]
        if own or kind == "how many":
            theirs_too = [c for c in silent if any(_near(c.price_gbp, median(prices)) for prices in others.values()) and not (ours and _near(c.price_gbp, median(ours)))]
            kept = [c for c in kept if not any(c is x for x in theirs_too)]
        elif len(kept) - len(silent) > 1 or (len(kept) - len(silent)) * 3 >= len(kept):
            if len(silent) <= len(kept) - len(silent):  # most sellers name it. Those who do not, and ask as much, have the same one
                silent = [c for c in silent if not any(_near(c.price_gbp, median(prices)) for prices in others.values())]
            prices = [c.price_gbp for c in silent]
            if len(prices) < 3 or max(prices) > min(prices) * 1.6:
                return []
            kept = [c for c in kept if 0.75 <= c.price_gbp / median(prices) <= 1.33]
    return kept


def priced_from_another(title: str, sold_titles: Iterable[str]) -> bool:
    """Was a stored price made from sales of another edition? One such sale is enough: the price is then worked out anew."""
    sold = [t for t in sold_titles if t]
    return any(other_edition(title, t) for t in sold) or bool(undecided(title, sold))


def says_more(title: str, other: str, may: frozenset[str] = frozenset()) -> bool:
    """Does one of the two name a binding, a form or a number of boxes that the other leaves out? No proof that they differ, but the price
    of the one is not simply the other's: "Throne of Glass Hardback Box Set", and "Throne of Glass Box Set".

    ``may``: what ``title`` may name although ``other`` does not."""
    which = lanes_of(title) | lanes_of(other)
    a, b = read(title, which), read(other, which)
    return any(bool(a.of(kind)) != bool(b.of(kind)) and not (a.of(kind) and a.of(kind) <= may) for kind in ("binding", "form", "how many"))


def key_words(title: str) -> str:
    """The edition as a few words behind a product's key, so that two editions never share one. "" for the ordinary one."""
    e = read(title, lanes_of(title))
    facts = {f for f in e.said if f not in ("vinyl", "sold in sizes", "hardware")}
    facts |= {f"{kind}:{value}" for kind, values in e.one_of if kind not in ("series", "code", "perhaps", "called", "binding", "counted", "loosely") for value in values} - {"discs:1"}
    facts |= {"two in one"} if two_in_one(title) else set()  # or it would have the key of the second game alone
    words = " ".join(sorted(f.replace(" ", "") for f in facts))
    return words if len(words) <= 60 else f"edition:{hashlib.sha1(words.encode()).hexdigest()[:16]}"


# ---- one thing or several ------------------------------------------------------------------------------------------------------------
_WHOLE_SET_RE = re.compile(r"\b(?:(?:whole|full|complete|entire|sealed)\s+)+(?:set|case|box|display|"
    r"carton)\b(?:\W{0,3}(?:of\s+)?\d{1,2}\b(?:\s+(?:sealed\s+|blind\s+)*(?:boxes|box|pcs|pieces|packs))?)?|"
                           r"\b(?:set|case|box|display|carton)\s+of\s+(?:[4-9]|1\d|2[0-4])\b", re.IGNORECASE)
_IN_ONE_BOX_RE = re.compile(r"\b\d{1,2}\s?[x×]\s?(?=\d{1,3}(?:\.\d)?\s?ml\b|(?:7|10|12)\s?(?:\"|”|-?\s?inch)|lps?\b|vinyls?\b)", re.IGNORECASE)
_NUMBER_NAME_RE = re.compile(r"\b(?:two|three|four)\b(?!(?:[\s-]+[\w']+){0,3}?[\s-]+(?:packs?|box(?:es)?|books|copies|sets|tins|units|games|records|"
    r"albums|bottles|hardbacks|paperbacks|figures)\b)", re.IGNORECASE)


def one_thing(title: str) -> str:
    """The title without the numbers that count what is inside one product of a lane: "Whole Set of 6", "5 x 9ml", "2 x LP",
    and without those of a name ("Two Twisted Crowns", "The Three-Body Problem"). "3 x Labubu Blind Box" stays three."""
    which = lanes_of(title)
    if POPMART in which:
        title = _WHOLE_SET_RE.sub(" whole set ", title)
    if which & {BOOK, VINYL, GAME}:
        title = _NUMBER_NAME_RE.sub(" ", title)
    return _IN_ONE_BOX_RE.sub(" ", title) if which & {FRAGRANCE, VINYL} else title


# ---- the words worth searching for --------------------------------------------------------------------------------------------------
_WORTH_SEARCHING = (("signed:hand", "signed"), ("form:charm", "charm"), ("form:bag", "bag"), ("signed:bookplate", "signed"),
    ("house:fairyloot", "fairyloot"), ("house:illumicrate", "illumicrate"), ("house:owlcrate", "owlcrate"),
                    ("house:goldsboro", "goldsboro"), ("house:broken binding", "broken binding"), ("house:folio", "folio society"),
                    ("house:waterstones", "waterstones"), ("house:minalima", "minalima"),
                    ("house:limited run", "limited run"), ("house:super rare", "super rare"), ("house:iam8bit", "iam8bit"), ("gift set", "gift set"),
                    ("several books", "box set"), ("whole set", "set"),
                    ("tier:steelbook", "steelbook"), ("zoetrope", "zoetrope"), ("picture disc", "picture disc"), ("shop:hmv", "hmv"),
                    ("shop:rsd", "rsd"), ("tier:collector", "collector's"), ("tier:deluxe", "deluxe"),
                    ("tier:limited", "limited"), ("tier:special", "special"), ("numbered", "numbered"), ("edges", "sprayed"), ("secret", "secret"))


def search_facts(title: str, most: int = 2) -> list[str]:
    """What tells this edition apart in a search, where every word must be in the listing: the size, and one or two words more."""
    which = lanes_of(title)
    if not which:
        return []
    said = read(title, which).said
    found = [f"{n}ml" for n in sorted((int(f[3:]) for f in said if f.startswith("ml:")), reverse=True)[:1]]
    found += [f"{f[6:]}%" for f in sorted(said) if f.startswith("scale:")][:1]
    found += [f[5:] for f in sorted(said) if f.startswith("size:")][:1]
    if VINYL in which:
        found += [f[7:] for f in sorted(said) if f.startswith("colour:") and f[7:] not in _LOOKS][:1]
    named = [ours for fact, ours in _WORTH_SEARCHING if fact in said]
    if len(found) + len(named) > 1 and WARHAMMER not in which:
        named = [w for w in named if w not in ("special", "limited", "numbered", "sprayed")]  # "FairyLoot special edition": half the sellers say it
    return list(dict.fromkeys([*found, *named]))[:most]


_SEARCHED_AS = {"jpg": "gaultier", "mfk": "kurkdjian", "pdm": "marly", "miumiu": "miu miu", "popmart": "pop mart", "za": "z-a"}


def search_name(title: str, most: int = 5) -> list[str]:
    """The words that name a product of the lanes where sellers leave the rest out: no "Series", no "40,000", no "Eau de Parfum",
    and a writer only where the title alone is one word. [] in the other lanes (services/same_item.py searches for those)."""
    which = lanes_of(title)
    e = read(title, which)
    if not which & {JELLYCAT, POPMART, WARHAMMER, BOOK, FRAGRANCE} or which & {GAME, VINYL} or FRAGRANCE in which and _some(e.said, "form:"):
        return []  # ("Dior Sauvage Shower Gel": what it is has to be searched for)
    leave_out = _SALE_TALK.union(*(_BOTH_WAYS[lane] for lane in which)) - {"40000"} | e.of("series")
    words = [(w, spelt) for w, spelt in zip(e.words, e.spelt) if w not in leave_out]
    name = [spelt for w, spelt in words if w not in e.writers]
    if BOOK in which and len(name) > 2:
        name = [w for w in name if not w.isdigit() or w not in e.of("volume")]  # half the sellers write "III"
    if len(set(name)) < 2:
        name += [spelt for w, spelt in words if w in e.writers][-1:]
    if POPMART in which and re.search(r"\blabubu|\bthe\s+monsters\b", title, re.IGNORECASE):
        name = ["labubu", *(w for w in name if w != "labubu")]
    if len(name) < 2 and WARHAMMER in which:
        name = ["warhammer", *name]
    return [_SEARCHED_AS.get(w, w) for w in dict.fromkeys(name)][:most]
