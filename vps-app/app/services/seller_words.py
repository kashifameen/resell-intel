"""One spelling for the names that shops and eBay sellers write in different ways, used only to compare two titles.

"NBA Hoops" and "Basketball", "UCL" and "Champions League", "A9+" and "A9 Plus", "Twighlight" and "Twilight" are the same thing;
"A9" and "A9+" are not. Nothing here changes what eBay is searched for (services/same_item.py ``search_words``).
Measured on the 600-title benchmark: tests/fixtures/title_pairs.json.
"""

from __future__ import annotations

import re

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
    (r"\b(buds|fold|flip|watch|pixel|mini)(\d{1,2})\b", r"\1 \2"), (r"\bcam\b", "camera"), (r"\bvideo\s+(?=doorbells?\b)", " "), (r"^\W*100\s?(?:%|percent\b)", "100percent"), (r"\bvac\b|\bvacuum\s+cleaner\b", "vacuum"),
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
    (r"\bde'?\s?longhi\b", "delonghi"), (r"\bskull\s+candy\b", "skullcandy"),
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
