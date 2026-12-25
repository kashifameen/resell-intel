"""One spelling for the names that shops and eBay sellers write in different ways, used only to compare two titles.

"NBA Hoops" and "Basketball", "UCL" and "Champions League", "A9+" and "A9 Plus", "Twighlight" and "Twilight" are the same thing;
"A9" and "A9+" are not. Nothing here changes what eBay is searched for (services/same_item.py ``search_words``).
Measured on the 600-title benchmark: tests/fixtures/title_pairs.json.
"""

from __future__ import annotations

import re
from functools import lru_cache

_NUMBER_WORDS = {"five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "ii": 2, "iii": 3, "iv": 4, "vi": 6, "vii": 7, "viii": 8}
_NUMBER_WORDS_RE = re.compile(rf"\b(?:{'|'.join(_NUMBER_WORDS)})\b")

_RULES = tuple((re.compile(rx), ours) for rx, ours in (
    # leagues and competitions
    (r"\bnba\s+basketball\b|\bbasketball\s+nba\b|\bnba\b", "basketball"), (r"\bmlb\s+baseball\b|\bbaseball\s+mlb\b|\bmlb\b", "baseball"),
    (r"\bnhl\s+(?:ice\s+)?hockey\b|\bhockey\s+nhl\b|\bnhl\b", "hockey"), (r"\bmajor\s+league\s+soccer\b", "mls"),
    (r"\buwcl\b", "uefa women's champions league"), (r"\bucl\b", "uefa champions league"), (r"\bepl\b", "premier league"),
    (r"\bworld\s+cup\s+'?([23]\d)\b", r"world cup 20\1"),
    # card boxes
    (r"\b(?:first|1st)\s+off\s+the\s+line\b", "fotl"), (r"\bseries\s+one\b", "series 1"), (r"\bseries\s+two\b", "series 2"),
    (r"\bdisney\s?100\b", "disney 100"), (r"\bfull\s+box\b(?=\W*(?:of\s+)?\d+\s*(?:x\s*)?pack)", "booster box"), (r"\bpackets?\b", "packs"),
    # card games
    (r"\bswsh\b", "sword shield"), (r"\b(?:japan(?:ese)?|jpn?|jdm)\b", "japanese"), (r"\bk[\s-]?pop\b", "kpop"),
    (r"\b(\d{4})\s?(?:mhz|mt/s|mts)\b", r"\1"),
    (r"\b30th\s+(?:anniversary\s+celebrations?|celebrations?\s+anniversary)\b", "30th celebration"),
    (r"\banniversary\s+edition\b", "anniversary"), (r"\b(sapphire|logofractor)\s+edition\b", r"\1"), (r"\bfestival\b", "fest"),
    (r"\bud\b(?=.*\b(?:box|series|pack|hockey|tin|fleer|spx?)\b)", "upper deck"), (r"\bprecons?\b(?:\s+decks?\b)?", "deck"),
    (r"(?<=yugioh)(.*?)\b1st\s+ed(?:ition|n)?\b", r"\1 "), (r"(?<=yu-gi-oh)(.*?)\b1st\s+ed(?:ition|n)?\b", r"\1 "),
    # records and Panini stickers
    (r"\bdouble\s+(?:vinyl\s+)?lps?\b|\bdouble\s+vinyl\b", "2lp"), (r"\btriple\s+(?:vinyl\s+)?lps?\b|\btriple\s+vinyl\b", "3lp"),
    (r"\b([2-9])\s?x?\s?lps?\b", r"\1lp vinyl"), (r"\b1\s?x?\s?lp\b", "lp"),
    (r"[\[(]?\b(?:vinyl\s+(?:lp|record|album)|lp\s+vinyl|vinyl|lp)\b[\])]?(?:\s+(?:lp|record|album|vinyl)\b)*", " vinyl "), (r"\bremastered\b", "remaster"),
    (r"\bsticker\s+collection\b(?=.*\bbox\b)", "sticker"), (r"\bstickers\b(?=.*\bbox\b)", "sticker"), (r"\bfull\s+(?=(?:sticker\s+)?box\b)", " "),
    # games
    (r"\bfantastic\s+4\b", "fantastic four"),
    (r"\b(?:gta|grand\s+theft\s+auto)\s+v\b", "gta 5"), (r"\bffvii\b", "final fantasy 7"), (r"\bbrothers\b", "bros"),
    # electronics
    (r"\b(?:nvidia\s+|amd\s+)?(?:geforce\s+|radeon\s+)?(rtx|rx)\s*(\d{4})(?:\s*(ti\s+super|xtx|xt|ti|super|gre))?\b", r"\1\2\3"),  # "RTX 5070 Ti" is one word: never its little sister
    (r"\b(?:graphics?|video)\s+card\b|\bgpu\b", " "), (r"\b(8|12|16|24)g\b(?=.*\b(?:ventus|oc|gddr\d|rtx|rx))|(?<=rtx)\s+(8|12|16|24)g\b", r"\1\2gb"),
    (r"\b(\d+(?:\.\d+)?)[\s-]*(?:litres?|liters?|ltrs?)\b", r"\1l"), (r"\btilt[\s-]+head\b", " "), (r"\bsds[\s-]*(?:\+|plus\b)", "sdsplus"),
    (r"\b(?:true|truly)\s+wireless\b|\btws\b", "wireless"), (r"\balpha\s+(\d{1,4})\b(?=.*\b(?:camera|sony|mirrorless)\b)|(?<=sony )alpha\s+(\d{1,4})\b", r"a\1\2"),
    (r"\bgeneration\b", "gen"), (r"\b(?:solid\s+state\s+(?:drive|disk))\b", "ssd"), (r"\blumens?\b", "lm"), (r"\b(\d+)\s+lm\b", r"\1lm"),
    (r"\b(?:twin|double)[\s-]+pack\b", "2 pack"), (r"\btriple[\s-]+pack\b", "3 pack"), (r"\b(b22|b15|e27|e14|gu10)\s+(?:bayonet|screw)(?:\s+cap)?\b", r"\1"),
    (r"\busb[\s-]*(?:c\b|a\b)?\s*\d(?:\.\d)?(?:\s*gen\s*\d(?:x\d)?)?\b", " usb "), (r"\b(?:bose\s+)qc\b", "bose quietcomfort"),
    (r"\b(\d\dmm\b.*?\b(?:aluminium|aluminum|titanium|steel))\s+case\b", r"\1"),  # a watch's own case
    (r"\b(?:in|with|inc|including)\s+(?:a\s+|its\s+)?(?:carry(?:ing)?|storage)\s+case\b(?=.*)", " carrycase "),
    (r"\bwi-fi\b", "wifi"), (r"\b(pro|platinum|fe|buds|now|deck|[a-z]\d{1,2}|iphone\s?\d{1,2})\+(?!\w)|\b(deck)\s\+(?!\s*\w)", r"\1\2 plus"), (r"\bgo\s?pro\s+hero\s?(\d+)", r"gopro hero \1"), (r"\bgo\s+pro\b", "gopro"),
    (r"\b(buds|fold|flip|watch|pixel|mini|pro)(\d{1,2})\b", r"\1 \2"), (r"\bcam\b", "camera"), (r"\bvideo\s+(?=doorbells?\b)", " "), (r"^\W*100\s?(?:%|percent\b)", "100percent"), (r"\bvac\b|\bvacuum\s+cleaner\b", "vacuum"),
    (r"\bhero\s+(?:\d+k?\s+)?sensor\b|\bworld[\s-]+class\b|\b(?:pc|windows)\s*(?:[/,&+]|and\b)?\s*mac\b", " "),
    (r"\blightspeed\b(?=.*\bsuperlight\b)|(?<=superlight)(.*?)\blightspeed\b", r"\1"),  # every one of these mice is
    # makers and names that sellers leave out or run together
    (r"\bgames\s+workshop\b|\bdays\s+of\s+wonder\b", " "),
    (r"\bjoy-?\s?cons?\b(?=.*\bconsole\b)|(?<=console)(.*?)\bjoy-?\s?cons?\b", r"\1"), (r"\bplay\s?sta\w{2,6}\b", "playstation"),
    (r"(?<!apple )\b(macbook|ipad|iphone|airpods?|airtags?)(?=\b|\d)", r"apple \1"), (r"\bfuji\b(?:\s+film\b(?!\s+camera))?", "fujifilm"), (r"\binstant\s+film\s+camera\b", "instant camera"),
    (r"\b(ipad|macbook|iphone)\b([^+]{0,40}?)\bair\b", r"\1\2 airmodel"),  # "air" alone is a word for fryers and beds: here it is the dearer one
    (r"\bsamsung\s+(?=(?:tab|s\d{2}|a\d{2}|z\s?(?:fold|flip)|watch|buds)\b)", "samsung galaxy "), (r"\b(s\d{1,2})(fe)\b", r"\1 \2"), (r"\bwith\s+s[\s-]?pen\b", " "),
    (r"\bwi-?fi\s+only\b", "wifi"), (r"\bgddr\d\w?\b", " "), (r"(\d{1,3}),(\d{3})(?=\s?mah\b)", r"\1\2"), (r"\bportable\s+charger\b", "power bank"),
    (r"\b(?:3|three)[\s-]?pin\b(?:\s+(?:uk\s+)?plug\b)?", " "), (r"\blxt\b(?=.*\b18v\b)|(?<=18v)\s+lxt\b", " "), (r"\bover[\s-]ear\b", " "),
    (r"\bno\s+batter(?:y|ies)\b(?:\s*(?:/|or|&|and|,)\s*(?:no\s+)?chargers?\b)?", " "),
    (r"\bmicro\s?sd(?:\s?[xh]c)?\b(?:\s+sd[xh]c\b)?", "microsd"), (r"(?<=microsd)(.*?)\s(?:\+|with|inc(?:l|luding)?\.?)\s*(?:sd\s+)?adapt[eo]r\b", r"\1"),
    (r"(?<=microsd)(.*)$", lambda m: re.sub(r"\b(?:a[12]|v[369]0|u[13]|c10|class\s10|uhs-?i{1,2})\b", " ", m[1])),
    (r"\bgray\b", "grey"), (r"\b(?!four|your)([a-z]{2,})our(s|ed|ing|ites?)?\b", r"\1or\2"), (r"\baluminum\b", "aluminium"), (r"\b(?:body|unit|tool|bare)\s+only\b|\bbare\s+(?:unit|tool)\b|\bnaked\s+unit\b", "bareunit"),
    (r"\bde'?\s?longhi\b", "delonghi"), (r"\bco[\s-]?anda\s?2\s?x?\b", "coanda2x"), (r"\bio\s+(?:series\s+)?(\d{1,2})\b(?=.*\btoothbrush\b)|(?<=oral-b )io\s(\d{1,2})\b|(?<=oral b )io\s(\d{1,2})\b", r"io\1\2\3"), (r"\bskull\s+candy\b", "skullcandy"),
    (r"\bsim[\s-]*free\b|\bunlocked\b", " "), (r"\b(20\d\d)\s+release\b", r"\1"),
    (r"\b(wh|wf|srs)-?\s?((?:1000)?x[mb]\d{1,3}|ch?\d{3}n?|[a-z]{0,3}\d{2,4})[a-z]?(?:\.ce7)?\b", r"\1\2"),  # Sony's "WH1000XM6B.CE7": the black one
    # how many
    (r"(?<![\w.])1\s?x\b(?!-)|(?<!\w)x\s?1\b(?![.\d])", " "), (r"\b(\d{1,3})\s*x?\s*-?\s*(?:pack|pk)\b", r"\1 pack"), (r"\b(?:pack|set)\s+of\s+(\d{1,3})\b", r"\1 pack"),
    (r"\b\d\s*-?in-?\s*\d\b", " "), (r"\b(?:7|10|12)\s*(?:\"|”|''|inch)(?=.*\b(?:vinyl|lp)\b)|(?<=vinyl)\s+(?:7|10|12)\s*(?:\"|”|'')", " "),
    # often misspelt
    (r"\bpeice\b", "piece"), (r"\bpok[eé]man\b", "pokemon"), (r"\bpan+i?ni?n?i\b", "panini"), (r"\bamerican\s+football\b", "football"), (r"\bevolving\s+sk(?:ys|yes|y)\b", "evolving skies"), (r"\btopps\s+update\s+series\b", "topps update"), (r"\buniverses\s+beyond\b|\bhigh\s+class\s+pack\b", " "), (r"\bata[xc]k?s?\b(?=.*\b(?:cards?|packs?|tins?|box|20\d\d|\d\d/\d\d|s\d{4})\b)", "attax"),
    (r"\badrenaline\s+xl\b", "adrenalyn xl"), (r"\bmario\s+cart\b", "mario kart"), (r"\bcamo(?:flage|uflage|flauge)\b", "camo"),
))


_MAGIC_RE = re.compile(r"\b(?:magic|mtg)\b", re.IGNORECASE)
# Magic's four Final Fantasy decks: half the sellers give the name, the others the number, and each deck has its own price
_FF_DECKS = {"vi": "revival trance", "6": "revival trance", "vii": "limit break", "7": "limit break", "x": "counter blitz", "10": "counter blitz",
             "xiv": "scions spellcraft", "14": "scions spellcraft"}
_FF_DECK_RE = re.compile(r"\brevival\s+trance\b|\blimit\s+break\b|\bcounter\s+blitz\b|\bscions\b", re.IGNORECASE)
_FF_NUMBER_RE = re.compile(r"\b(?:ff\s?|final\s+fantasy\s+)(vii?|xiv|x|6|7|10|14)\b", re.IGNORECASE)
_WATCH_OR_TABLET_RE = re.compile(r"\b(?:ipads?|tab(?:let)?s?|watch(?:es)?\d{0,2})\b")


def deck_by_name(title: str) -> str:
    """"Final Fantasy VI Commander Deck" by the deck's own name, and the number left out where the name is there already."""
    if not _MAGIC_RE.search(title) or "commander" not in title.lower():
        return title
    number = _FF_NUMBER_RE.search(title)
    name = "" if number is None or _FF_DECK_RE.search(title) else f" {_FF_DECKS[number[1].lower()]}"
    return _FF_NUMBER_RE.sub("Final Fantasy", title) + name


@lru_cache(8192)
def one_spelling(text: str) -> str:
    """A title in lower case with one spelling for what sellers write in several ways."""
    text = deck_by_name(text).lower()
    if _WATCH_OR_TABLET_RE.search(text):  # one with a SIM costs more than the Wi-Fi one, whichever word says so
        if re.search(r"\bwatch\s+ultra\b", text):  # every one of these has it
            text = re.sub(r"\b(?:gps\s*[+&/]\s*)?(?:esim|lte|cellular|[45]g)(?:[\s/+&]+(?:esim|lte|cellular|[45]g))*\b", " ", text)
        text = re.sub(r"\b(?:esim|lte|cellular|[45]g)(?:[\s/+&]+(?:esim|lte|cellular|[45]g))*\b", "cellular", text)
    else:  # every new phone has an eSIM
        text = re.sub(r"\besim\b", " ", text)
    for words, ours in _RULES:
        text = words.sub(ours, text)
    return _NUMBER_WORDS_RE.sub(lambda m: str(_NUMBER_WORDS[m[0]]), text)


# What a seller may add to a name without it being another product: how it is sold, what kind of thing it is, who makes it.
# Any other extra word in a sale's title ("T7 Shield", "Rumours Live", "Echo Dot with Clock") means another version.
NOISE = frozenset("""
    confirmed presale hand print oop shrink wrap wrapped cellophane despatch buyer protection fee incl included includes including ebay warranty
    guarantee guaranteed receipt tag xmas christmas birthday present offer deal bargain price rrp cheap sale available now ready ship ships great
    britain british eu pal version disc disk physical copy item product perfect excellent quality ideal amazing uksealed unwanted unused surplus
    just arrived out last one few left available fully still latest release released official licensed genuine brandnew vgc nwt gift idea
    over ear in on headphone earphone earbud bud speaker smartphone phone mobile handset tablet laptop notebook computer handheld portable
    camera action security reader ereader drone quadcopter vlogging gimbal axis axi hd uhd fhd hdr dolby atmos hi res resolution audio stereo sound
    mic microphone built touch touchscreen screen lcd amoled inch mm cm litre liter ltr ml watt volt lm hz khz mah fps hr hour min minute second li ion lithium
    brushless cordless corded bagless upright stick vertical drawer wet dry serie combi hammer drill driver impact machine coffee espresso pod
    maker kettle blender mixer cooker pressure multi fryer air smartwatch watch fitness tracker gps bluetooth nfc wifi type plug main all color
    stainless steel aluminium metal resin rubber leather silicone programmable button motion responsive traditional tilt anc active true truly tws
    vacuum cleaner hoover straightener styler dryer hairdryer shaver razor toothbrush trimmer iron toaster grill oven bulb light lamp smart
    alexa google assistant siri graphic video gpu ssd usb nvme external internal hard drive storage memory processor unlocked dual sim android
    doll plush soft toy vinyl collectable collectible family party fun kid children adult player strategy board card game videogame gaming
    console legend virtual pet co op couple educational puzzle jigsaw figure play building brick car vehicle model diecast
    album record lp studio debut press pressing repress reissue gram heavyweight audiophile band remaster
    waterproof rugged retro alarm chronograph quiet click dpi automatic jug
    sony samsung apple microsoft nintendo playstation xbox lg panasonic philips phillips bosch dyson shark ninja amazon google huawei xiaomi honor
    asus acer dell hp lenovo msi razer logitech corsair steelseries bose jbl sennheiser beats anker garmin fitbit gopro dji canon nikon fujifilm
    makita dewalt milwaukee ryobi stanley delonghi sage breville tefal kenwood kitchenaid smeg nespresso krups lavazza braun oral remington ghd
    mattel hasbro funko bandai namco sega capcom konami ubisoft activision atlus bethesda rockstar warner bros square enix ea sport disney marvel
    nvidia amd high performance professional sensor dial paper opened used top wallet
    men women lady ladie boy girl unisex size awaits die cast fast great new
    pcie nand spatial immersive auracast dustproof lightweight esports ergonomic multisport cooperative teddy nrfb
    ravensburger asmodee spin master vtech playmobil sylvanian tomy topp panini valve steam deck
    """.split())
# ... but these change what it is, short as they are: "RX 9070" and "RX 9070 XT"
SUFFIXES = frozenset({"xt", "ti", "fe", "se", "gt", "xl", "xs", "gre", "sc", "zx", "evo"})


def _distance(a: str, b: str, most: int) -> int:
    """Letters added, dropped, changed or swapped between two words, or ``most`` + 1 when it is more than that."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    before, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y)))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                row[j] = min(row[j], older[j - 2] + 1)
        if min(row) > most:
            return most + 1
    return row[-1]


def misspelt(word: str, others: set[str] | frozenset[str]) -> str:
    """The word in ``others`` that is this one with a typing mistake: long words only ("Latias" and "Latios" are two Pokémon)."""
    if len(word) < 7 or not word.isalpha():
        return ""
    for other in others:
        if other.isalpha() and len(other) >= 7 and other[0] == word[0] and _distance(word, other, 2) <= (2 if max(len(word), len(other)) >= 9 else 1):
            return other
    return ""


def one_letter_off(word: str, other: str) -> bool:
    """One letter added, dropped, changed or swapped, and not the first. Too weak for products: only for the names of people and brands
    (edition_guard ``_name_misspelt``)."""
    return min(len(word), len(other)) > 3 and word[0] == other[0] and word.isalpha() and other.isalpha() and _distance(word, other, 1) == 1


# ---- what a private seller says about the parcel, the home and the reason for selling --------------------------------------------------
# None of it is about which thing it is. Whole phrases, because their words are names elsewhere ("Never Enough", "Home", "Day One", "Real")
_NO_SET = r"(?!\s*-?\s*(?:sets?|box|edition|pack|bundle|tin|bag|card))"  # a "gift set" is a thing, a "gift" only why it is sold
_AFTER_POSTED = (r"(?:\s+(?:out|the|same|next|within|in|via|by|with|well|very|securely|safely|carefully|boxed(?!\s*-?\s*set)|box(?!\s*-?\s*set)|mailers?|fast|quick(?:ly)?|today|"
                 r"tomorrow|daily|tracked|recorded|signed\s+for|royal|mail|evri|courier|dpd|an?|\d{1,2}\s?(?:hrs?|hours?|days?)?|day(?!\s+(?:one|1)\b)|class|1st|2nd|"
                 r"first|free|from|uk|worldwide|working|bubble|wrap(?:ped)?|cardboard|sturdy|strong)\b)*")
_POST = r"(?:post(?:age|ing)?|p\s?(?:&|\+|and|n)\s?p|delivery|dispatch|despatch|shipping)"
CHATTER = (
    # the home it comes from
    r"\b(?:from\s+(?:a\s+|my\s+)?)?(?:clean[\s,]+)?(?:smoke|pet|animal|cat|dog)(?:\s*(?:&|and|/|,|\+)\s*(?:smoke|pet|animal|cat|dog))?[\s-]*free\b"
    r"(?!\s*(?:p\b|p&|p\+|post|deliver|dispatch|ship|uk\b|1st|tracked|gift|bag|with|&|\+))(?:\s+(?:home|house(?:hold)?))?",
    r"\bnon[\s-]?smok(?:ing|er'?s?)(?:\s+(?:home|house(?:hold)?))?\b", r"\bno\s+(?:pets|smokers|offers|swaps?|returns|time\s?wasters)\b", r"\b(?:now|soon)\s+(?:to\s+be\s+)?an?\s+(?:(?:major|new|big|hit)\s+)*(?:film|movie|motion\s+picture|(?:tv|netflix|hbo|bbc)\s+(?:series|show|drama))\b",
    # nobody has touched it
    r"\b(?:never|not|un)\s*-?\s*(?:been\s+)?(?:opened|used|read|worn|played(?:\s+with)?|displayed|built|touched|tried|sprayed|swatched|scanned|handled|"
    r"removed(?:\s+from\s+(?:the\s+|its\s+)?(?:box|packaging))?)\b",
    r"\bstill\s+(?:factory\s+)?(?:sealed|wrapped|boxed|unopened)\b",
    r"\b(?:(?:brand\s+)?new\s+|still\s+)?in\s+(?:(?:its|the|original|factory|full)\s+)*(?:shrink|cello(?:phane)?|plastic|wrapp(?:er|ing)|packaging|packet|"
    r"polybag)(?:\s?-?\s?wrap(?:ped|ping|per)?)?\b",
    r"\b(?:(?:with|w/)\s+)?(?:original\s+)?(?:cello(?:phane)?|seals?|wrap(?:per|ping)?|packaging|tags?)\s+(?:still\s+)?(?:intact|unbroken|on)\b",
    r"\b(?:foil|heat)\s+sealed\b", r"\bnew\s+tags?\s+on\b",
    r"\b(?:vgc|exc|mint|excellent|perfect|new|pristine|immaculate)\s+cond(?:ition)?\b\.?", r"\bbn\s?&\s?s\b",
    # how it is sent
    rf"\b(?:dispatched|despatched|posted)\b{_AFTER_POSTED}",
    rf"\b(?:posts|posting|shipped|ships|sent|sends)\s+(?:out\s+)?(?:same|next|within|today|tomorrow|fast|quick(?:ly)?|daily|free|boxed|tracked|securely|safely|carefully|royal|"
    rf"recorded|1st|2nd|(?:via|by|with)\s+(?:royal|evri|courier|dpd|tracked|1st|2nd|signed)|from\s+(?:the\s+)?uk|in\s+(?:a\s+)?(?:box|mailer|sturdy|strong|bubble))\b{_AFTER_POSTED}",
    rf"\b(?:(?:can|will|happy\s+to|able\s+to)\s+)(?:combined?|post|ship|send|deliver)\b(?:\s+(?:{_POST}|boxed|tracked|same\s+day|next\s+day|today|abroad|"
    r"worldwide|multiple))*",
    rf"\b(?:(?:free|fast|quick|prompt|speedy|same\s+day|next\s+day|tracked|uk|1st\s+class|2nd\s+class|first\s+class|second\s+class|combined?|cheap|economy|"
    rf"insured|recorded|special|boxed|secure)\s*(?:&|and|\+|,)?\s*){{1,4}}{_POST}\b(?!\s*-?\s*(?:malone|punk|war|human|modern|office))",
    rf"(?:\b(?:inc(?:l(?:udes|uding)?)?|plus|and|with|w/)|[+&])\s*(?:uk\s+|free\s+)*{_POST}\b(?!\s*-?\s*(?:malone|punk|war|human|modern|office))", rf"\b{_POST}\s+(?:inc(?:l(?:uded)?)?|combined|extra|daily|discounts?)\b",
    r"\b(?:royal\s+mail|evri|parcelforce|rm(?=\s+(?:tracked|signed|special|24|48|1st|2nd)))(?:\s+(?:tracked|signed(?:\s+for)?|special|1st|2nd|first|second|"
    rf"class|next|day|24|48|large|small|letter|parcel|{_POST})\b)*", r"\btracked\s?(?:&\s*signed|and\s+signed|24|48)?(?:\s+(?:24|48))?\b",
    r"\b(?:1st|2nd)\s+class(?:\s+(?:stamp|mail|signed(?:\s+for)?))?\b",
    r"\b(?:collect(?:ion)?|pick\s?up)\s+(?:only|or\s+(?:post(?:age)?|delivery)|welcome|possible|preferred|available)\b", r"\b(?:local|cash\s+on)\s+(?:pick\s?up|collection)\b",
    # how many are left, and what it cost
    r"\b\d{1,2}\s+(?:avail(?:able)?|left|for\s+sale|remaining)\b", r"\b(?:more|multiple|several|others?|qty)\s+available\b", r"(?<!part )(?<!vol )(?<!vol\.)(?<!vol\. )(?<!volume )(?<!book )(?<!disc )(?<!season )(?<!issue )(?<!box )(?<!no )(?<!no\. )(?<!#)\b(?:1|one)\s+(?:only|left|available)\b",
    r"\b(?:paid|cost|worth|was|rrp|retail(?:s|ed|ing)?(?:\s+(?:at|for))?|sells?\s+(?:at|for))\s+(?:over\s+)?£\s?\d[\d.,]*",
    r"\b(?:below|under|less\s+than|cheaper\s+than|half)\s+(?:rrp|retail)\b", r"\bsave\s+(?:up\s+to\s+|over\s+)?(?:£\s?\d[\d.,]*|\d{1,2}\s?%|\d/\d)",
    r"\b(?:quick|priced\s+to)\s+(?:sale|sell)\b", r"\b(?:o\.?n\.?o|ovno|obo)\b\.?",
    r"\b(?:sensible\s+|best\s+|open\s+to\s+|make\s+(?:me\s+)?(?:an?\s+)?)offers?\b(?:\s+(?:welcome|considered|accepted|invited))?|"
    r"\boffers\s+(?:welcome|considered|accepted|invited)\b", r"\bbuy\s+it\s+now\b",
    # why it is sold
    r"\b(?:i\s+)?(?:accidentally\s+)?(?:bought|purchased|ordered|received)\b(?:\s+(?:2|two|twice|it|this|these|by|from|in|as|for|direct(?:ly)?|new|at|an?|the|mistake|accident|error|"
    r"store|shop|online|duplicate|(?:gifts?|presents?)\b" + _NO_SET + r"|xmas|christmas|birthday|but|already|had|have|one|extra|too|many|so|selling|last|year|month|week|my)\b)*",
    r"\bso\s+selling\b(?:\s+(?:it|one|on|this))?|\bselling\s+(?:as|due|for|on|it|one)\b(?:\s+(?:i|have|had|two|2|a|friend|bought|twice|duplicate))*",
    r"\bby\s+(?:mistake|accident)\b|\bin\s+error\b",
    r"\b(?:unwanted|duplicate|surplus|unneeded)(?:\s+(?:xmas|christmas|birthday|bday|easter))?(?:\s+(?:(?:gifts?|presents?|pressies?|prezzies?)\b" + _NO_SET + r"|item|purchase))?\b",
    r"\b(?:would\s+|will\s+)?makes?\s+(?:an?\s+)?(?:(?:lovely|great|perfect|ideal|nice|super|fab(?:ulous)?|xmas|christmas|birthday)\s+)*(?:gifts?|presents?|pressies?)\b"
    + _NO_SET,
    r"\b(?:(?:lovely|great|perfect|ideal|nice|kid'?s|children'?s|teens?|easter|bday|secret\s+santa|valentines?|wedding|anniversary|xmas|christmas|birthday)\s+){1,3}(?:gifts?|presents?|"
    r"pressies?|prezzies?)\b" + _NO_SET + r"(?:\s+ideas?)?", r"\bstocking\s+fillers?\b",
    r"\b(?:in\s+time|perfect|great|ideal|ready)\s+for\s+(?:xmas|christmas)\b",
    # who sells it, and that it is real
    r"\b(?:trusted|uk|top|reliable|honest|private|verified)\s+seller\b", r"\buk\s+(?:based|only|stock)\b",
    r"\b(?:please\s+)?(?:see|read|check|view)\s+(?:my\s+|the\s+|all\s+|full\s+)?(?:photos?|pics?|pictures?|images?|other\s+(?:items|listings))\b", r"\bl@@k\b",
    r"\b(?:not|no|non|isn'?t)\s+(?:an?\s+)?(?:fakes?|replicas?|cop(?:y|ies)|la\s?-?fu\s?-?fus?)\b",
    r"\bbatch\s+codes?\b(?:\s+(?:checkable|checked|match(?:es|ing)|intact|verified|visible|present))*",  # (not "Batch 22R11": an old one is dearer)
    r"\b(?:qr|scratch|security|verification|authentic(?:ity|ation)?)\s+(?:(?:&|and)\s+)?(?:scratch\s+|qr\s+)?(?:codes?|labels?|stickers?|seals?)\b"
    r"(?:\s+(?:intact|unscratched|verified|checked|included|scannable|checkable|unused))*",
    r"\b(?:(?:with|w/|inc(?:l(?:udes|uding)?)?)\s+)?(?:gift\s+|original\s+|shop\s+)?receipt\b(?:\s+(?:included|available|inc))?",
    # (not "Ice Age 3")
    r"\bages?\s*:?\s*\d{1,2}\s?\+|\bages\s+\d{1,2}\b|\b(?:pegi|rated|cert(?:ificate)?)\s*:?\s*\d{1,2}\s?\+?", r"(?<![\w+.])(?:12|15|16|18)\+(?!\s*\d)",
    r"\b(?:spare|extra)\s+copy\b|\bno\s+longer\s+(?:needed|wanted|required)\b|\bsurplus\s+to\s+requirements\b|\b(?:i\s+)?(?:have|got|had)\s+(?:2|two)\b(?:\s+(?:copies|of\s+(?:these|them)))?|"
    r"\bgrab\s+a\s+bargain\b|\bmust\s+go\b|\bmoving\s+(?:house|home)(?:\s+sale)?\b|\bcheapest\s+on\s+ebay\b",
    r"\bno\s+(?:marks?|damage|creases?|dents?|scratches|flaws|faults|inscriptions?|writing)\b|\bas\s+(?:pictured|shown|described|per\s+(?:photos?|pics?|pictures?))\b|"
    r"\b(?:actual|stock)\s+(?:photos?|pics?|pictures?)\b",
    r"\bfrom\s+(?:my\s+|a\s+)?(?:(?:own|private|personal)\s+)*collection\b|\bto\s+add\s+to\s+(?:your|any|the)\s+collection\b",
    r"\b(?:perfect|great|ideal|lovely)\s+for\s+(?:(?:any|an?|the|all|your)\s+)?(?:(?!labubu|lego)[a-z]+\s+(?=fans?\b|lovers?\b|collectors?\b))?(?:fans?|lovers?|collectors?|kids|children|readers?|gamers?|display)\b",
    r"\b(?:purchased|bought|brought)\s+(?:new\s+)?(?:from|at|in)\s+(?:john\s+lewis|boots|superdrug|the\s+perfume\s+shop|argos|currys|amazon|smyths|the\s+shop|store)\b",
    r"\b(?:direct|straight)\s+from\s+(?:the\s+)?(?:uk\s+)?(?:shop|store|retailer|supplier|factory|publisher|pop\s?mart)\b|\bfrom\s+(?:an?\s+)?uk\s+(?:shop|store|retailer|stockist)\b",
    r"\bsold\s+out\s+(?:everywhere|online|in\s+(?:stores?|shops?|the\s+uk))\b", r"\bhard\s+to\s+(?:find|get)\b", r"\b(?:ready\s+(?:to|for)|for)\s+(?:immediate\s+)?(?:post(?:ing)?|dispatch|shipping|"
    r"send(?:ing)?|ship)\b",
)
_CHATTER_RE = re.compile("|".join(CHATTER), re.IGNORECASE)


@lru_cache(8192)
def without_chatter(title: str) -> str:
    """A sale's title without what its seller says about the parcel, the home and the reason for selling."""
    return " ".join(_CHATTER_RE.sub(" ", title or "").split())


# First names. In a book's title one of these and the word after it are somebody: who wrote it, drew it or reads it. Names that are words
# too ("Rose", "Mark", "Will", "Grace") are left out, so such a writer has to be known by the whole name (edition_guard ``_WRITERS``)
FIRST_NAMES = frozenset("""
    aaron abraham adam adrian alan alastair albert alec alejandro alex alexander alexandre alfred alistair allan allen alvin anders andre andreas
    andrew andrzej andy angus anthony anton antonio archie arthur arturo barry ben benedict benjamin bernard bertrand bob bobby brad bradley brandon
    brendan brent brett brian bruce bruno bryan bryce caleb cameron carl carlos cedric chad charles chris christian christopher clive colin colson
    connor conor corey craig curtis cyril damian damien dan daniel danny darren dave david declan denis dennis derek derrick desmond dmitri dmitry
    dominic donald douglas duncan dustin dylan eddie edgar edmund eduardo edward edwin eiichiro elijah elliott elliot emmanuel emile enrique eric erik
    ernest ernesto ethan eugene evan ewan fabio felix fernando francis francisco frank franklin fred frederick fredrik fyodor gabriel gareth gary gavin
    geoff geoffrey george gerald gerard gilbert giles glenn gordon graeme graham greg gregory guillermo gustav hajime hans harlan harold haruki harvey
    hector henning henrik henry herbert herman hideo hiromu horatio howard hubert hugh humphrey ian igor isaac ivan jacob jaime jake james jamie jared
    jason javier jeff jeffrey jeremy jerome jerry jesse jim jimmy joe joel johann john johnny jon jonas jonathan jordan jorge jose joseph josh joshua juan
    jules julian julio junji justin karl kazuo keith ken kenneth kentaro kenny kevin kieran kohei koushun kurt kyle larry laurence lawrence leon leonard
    lewis liam lionel lloyd louis lucas luis luke malcolm manuel marc marcel marco marcus marko markus martin marvin masashi mathew matt matthew maurice
    maxim melvin michael michel miguel mike mikhail mitch mohsin nathan nathaniel neal neil nelson nicholas nick nigel nikolai noah noel norman oliver
    omar orson osamu owen pablo patrick paul pedro percival pete peter phil philip phillip pierre piers quentin ralph ramon randall randy raphael raymond
    reginald rene ricardo richard rick rob robert roberto rockwell rodney roger roland ron ronald rory ross roy rudolf rupert russell ryan salman sam samuel
    saul scott sean sebastian sergei seth shane shaun shawn shigeru sidney simon spencer stan stanley stefan stephen steve steven stewart stuart sven takehiko
    tatsuki ted terence terry thaddeus theo theodore thomas tim timothy tobias toby todd tom tommy tony travis trent trevor tristan tyler umberto victor
    vince vincent vladimir walter warren wayne wes wesley wilhelm willem william winston wolfgang yoshihiro yukio yuval zach zachary zack
    abby abigail adrienne agatha agnes aisling akwaeke alexandra alexis alice alicia alison allison alyssa amal amanda amelia amie amina amy anastasia
    andrea angela angie anita ann anna annabel anne annette annie antonia arundhati ashley astrid audrey axie ayana ayobami barbara beatrice becky bernardine
    beth betsy betty beverly bianca bonnie brenda brianna bridget brigid bryony caitlin callie camilla camille candice carissa carla carly carol carole
    caroline carolyn carrie carys cassandra catherine cathy cecelia cecily celia charlotte chelsea cheryl chimamanda chloe christina christine cindy claire
    clara clare claudia colleen connie corinne courtney cressida cynthia dana daniela danielle daphne debbie deborah deirdre delia denise diana diane donna
    dorothy edith eileen elaine eleanor elena elif elisa elise elizabeth ella ellen ellie elly eloise elsie emilia emily emma erica erika erin esther ethel
    evelyn evie felicity fiona frances francesca freida freya gabrielle gail gemma genevieve georgette georgina geraldine germaine gertrude gillian gina
    gloria greta gretchen gwen gwendolyn hailey hannah hanya harriet heather heidi helen helena helene hilary hillary imogen ines ingrid irene isabel isabella
    isabelle jacqueline jane janet janice jasmine jean jeanette jenna jennifer jenny jessica jessie jill joan joanna joanne jodi jodie jojo josephine josie
    judith judy julia julie juliet karen karin kate katherine kathleen kathryn kathy katie katy kayla kaylie keira kelly kerri kerry kiera kirsten kirsty
    kristen kristin kristina lacey laini lana lara laura lauren laurie leah leigh leila lena leslie libba libby linda lisa liz liza lois lorraine louisa louise
    lucinda lucy lydia lynda lynn lynne maddie madeleine madeline maggie malorie mandy marcia margaret margo maria marian marianne marie marilyn marina marion
    marissa marjane marjorie marlene martha martina mary matilda maud maureen maxine meg megan melanie melinda melissa meredith mia michaela michelle mildred
    miranda miriam moira mollie molly mona monica muriel nadia nadine nalini nancy naomi natalia natalie natasha nell nellie nicola nicole nina nnedi nora
    octavia odette olga olivia pamela patricia paula pauline penelope penny petra philippa phoebe phyllis pippa polly priscilla priya rachel raynor rebecca
    regina renee rhiannon rita roberta robyn romy rosalind rosamund rosemary rosie roxane roxanne ruth saara sabaa sabrina sadie sally samantha sandra sara
    sarah sasha selina serena shannon sharon sheila shelby shelley sherry shirley silvia simone sofia sonia sophia sophie stacey stacia stacy stephanie sue suki
    susan susanna susannah susie suzanne suzy sybil sylvia tabitha talia tamara tammy tamsyn tania tara tasha tess tessa thalia thea theresa tina toni tracey
    tracy tricia trudi valerie vanessa vera veronica vicky virginia vivian viviane wendy whitney winifred xiran yaa yasmin yvonne zadie zara zoe zora
    """.split())
