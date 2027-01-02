"""Shoes and clothes: what a title names, and whether a sale is of the very same thing.

The owner asked for them on 28 Dec 2026 ("don't drop anything from now on, populate all sections if they have good resell value"). Until
then they were left out everywhere. They need rules of their own, because their titles work differently from everybody else's:

* The colour is the product. "Dunk Low Panda" and "Dunk Low Grey Fog" cost the same in the shop and not on eBay.
* A style code ("IO6261-001") says all of it at once, and half the sellers write it. Two different codes are two different shoes.
* One word makes another product: "x Travis Scott", "GS" (the same shoe for children, at half the price), "Low" and "High", "Protro".
* The size says nothing about which product it is. (It does move the price: the card says so.)

Whether one is worth a search at all is asked in ``edge``; what is asked of every lane is in services/lanes.py.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from functools import lru_cache
from statistics import median
from typing import Callable, Iterable, NamedTuple

from app.services.safe_web import host_of, split_url
from app.services.seller_words import one_letter_off

SNEAKERS, CLOTHES = "sneakers", "streetwear"


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<![\w]){'(?:' + words + ')'}(?![\w])", re.IGNORECASE)


# ---- makers ------------------------------------------------------------------------------------------------------
# How sellers and shops write them. The first name is ours.
_MAKERS: dict[str, str] = {
    # shoes
    "jordan": r"(?:nike\s+)?air\s+jordans?|jordans?(?:\s+brand)?|aj\s?\d{1,2}|jumpman", "nike": r"nike(?:\s?lab|\s?craft|\s+sportswear)?|nsw|swoosh", "nocta": r"nocta",
    "yeezy": r"yeez(?:y|ys|i)", "adidas": r"adidas(?:\s+originals)?|addidas|adiddas|three\s+stripes", "new balance": r"new\s?balances?|nb", "asics": r"asics?(?:\s+sportstyle)?|onitsuka(?:\s+tiger)?",
    "salomon": r"salomons?", "puma": r"puma", "reebok": r"reebok", "vans": r"vans(?:\s+vault)?", "converse": r"converse", "ugg": r"uggs?", "crocs": r"crocs",
    "birkenstock": r"birkenstocks?|birks?", "dr martens": r"(?:dr|doc|docs)\.?\s?martens?|dms", "timberland": r"timberlands?|timbs", "saucony": r"saucony", "hoka": r"hokas?(?:\s+one\s+one)?",
    "on": r"on\s+running|on\s+cloud\w*|on(?=\s+cloud)", "mizuno": r"mizuno", "diadora": r"diadora", "clarks": r"clarks(?:\s+originals)?", "under armour": r"under\s?armou?r|ua(?=\s+curry)",
    "golden goose": r"golden\s+goose|ggdb", "alexander mcqueen": r"(?:alexander\s+)?mc\s?queen", "common projects": r"common\s+projects", "autry": r"autry", "veja": r"veja",
    "maison mihara": r"(?:maison\s+)?mihara(?:\s+yasuhiro)?|mmy", "vibram": r"vibram", "moon boot": r"moon\s?boots?", "hunter": r"hunter(?=.*\bboots?\b)", "merrell": r"merrell?", "keen": r"keen(?=\s)", "li ning": r"li[\s-]ning",
    # drops
    "supreme": r"(?<!gg\s)supreme(?:\s+new\s+york|\s+nyc)?(?!\s+(?:canvas|soft|comfort|quality|cotton|stretch|cushion|support|edition|leader|sherpa)\b)", "palace": r"(?<!crystal\s)palace(?:\s+skateboards)?(?!\s+(?:theatre|hotel|of|museum|f\.?c\.?)\b)", "corteiz": r"corteiz|cortiez|corteis|crtz(?:\s?rtw)?", "trapstar": r"trap\s?star", "stussy": r"stussy|stussey",
    "bape": r"(?:a\s+)?bathing\s+ape|bape|baby\s+milo", "off white": r"off[\s-]?white(?=\s+(?:x\s|virgil|c/o|arrows?|nike|air\s|jordan))|(?<=\sx\s)off[\s-]?white|(?<=^)off[\s-]white(?=\s)", "fear of god": r"fear\s+of\s+god(?:\s+(?:essentials|athletics))?|fog\s+essentials|(?<=\s)essentials(?=\s+(?:hood|tee|t-?shirt|sweat|short|crew|jacket))",
    "travis scott": r"travis\s+scott|cactus\s+jack|ts(?=\s+(?:jordan|fragment|dunk))", "denim tears": r"denim\s+tears", "sp5der": r"sp5der(?:\s+worldwide)?|spider\s+(?:worldwide|hoodie|og|web)", "chrome hearts": r"chrome\s+hearts?", "gallery dept": r"gallery\s+dep(?:t|artment)\.?",
    "hellstar": r"hell\s?star", "broken planet": r"broken\s+planet(?:\s+market)?|bpm", "cole buxton": r"cole\s+buxton", "kith": r"kith", "aime leon dore": r"aim[eé]\s+leon\s+dore|ald", "represent": r"represent(?:\s+clo(?:thing)?)?(?!\w)",
    "patta": r"patta", "awake": r"awake(?:\s+ny)?", "noah": r"noah(?=\s)", "human made": r"human\s+made", "undercover": r"undercover", "neighborhood": r"neighbou?rhood", "wtaps": r"wtaps", "needles": r"needles", "kapital": r"kapital",
    "brain dead": r"brain\s+dead", "cpfm": r"cactus\s+plant(?:\s+flea\s+market)?|cpfm", "jjjjound": r"jjj+ound", "concepts": r"concepts|cncpts", "atmos": r"(?<!dolby\s)atmos", "bodega": r"bodega", "union": r"union(?:\s+la|\s+los\s+angeles)(?=\s|$)|union(?=\s+(?:x|black\s+toe|storm|guava|tent|off\s+noir|desert|kc|passport)\b)|(?<=\sx\s)union|(?<=[1-4]\s)union", "a ma maniere": r"a\s+ma\s+mani[eé]re",
    "fragment": r"fragment(?:\s+design)?", "sacai": r"sacai", "ambush": r"ambush", "comme des garcons": r"(?:comme\s+des\s+gar[cç]ons|cdg)(?:\s+play)?", "salehe bembury": r"salehe\s+bembury", "joe freshgoods": r"joe\s+fresh\s?goods", "action bronson": r"action\s+bronson",
    "bad bunny": r"bad\s+bunny", "wales bonner": r"wales\s+bonner", "sporty and rich": r"sporty\s*(?:&|and)\s*rich", "pharrell": r"pharrell(?:\s+williams)?|humanrace", "kaws": r"kaws", "skims": r"skims", "martine rose": r"martine\s+rose", "jacquemus": r"jacquemus", "skepta": r"skepta|sk\s?air",
    "drake": r"drake", "eminem": r"eminem", "billie eilish": r"billie\s+eilish", "kiko kostadinov": r"kiko(?:\s+kostadinov)?", "cecilie bahnsen": r"cecilie\s+bahnsen", "hal studios": r"hal\s+studios?", "above the clouds": r"above\s+the\s+clouds", "loewe": r"loewe", "levis": r"levi'?s",
    "a few good kids": r"a\s+few\s+good\s+kids|afgk", "lil yachty": r"lil\s+yachty(?:\s+concrete\s+boys)?|concrete\s+boys", "tekken": r"tekken", "one piece": r"one\s+piece", "pokemon": r"pok[eé]mon", "marvel": r"marvel", "star wars": r"star\s+wars", "lord of the rings": r"lord\s+of\s+the\s+rings", "bmw": r"bmw(?:\s+m)?", "hanes": r"hanes",
    "virgil abloh": r"virgil\s+abloh(?:\s+archive)?|v\.?a\.?a\.?", "caitlin clark": r"caitlin\s+clark", "well off forever": r"well\s+off\s+forever", "size": r"size\?", "ovo": r"ovo|october'?s\s+very\s+own", "swarovski": r"swarovski", "beams": r"beams", "rockstar": r"rockstar(?:\s+games)?|gta(?:\s+(?:6|vi))?", "central cee": r"central\s+cee",
    "wasted youth": r"wasted\s+youth", "verdy": r"verdy(?:\s+holidays?)?", "martine rose": r"martine\s+rose", "solefly": r"sole\s?fly", "lorenzog": r"lorenz\s?og", "ducks of a feather": r"ducks\s+of\s+a\s+feather", "free the youth": r"free\s+the\s+youth",
    "nigel sylvester": r"nigel(?:\s+sylvester)?", "costco": r"costco(?:\s+kirkland)?|kirkland(?:\s+signature)?", "jarritos": r"jarritos", "powerpuff girls": r"(?:the\s+)?power\s?puff\s+girls", "oasis": r"oasis", "young thug": r"young\s+thug", "liam gallagher": r"liam\s+gallagher", "satoshi nakamoto": r"satoshi(?:\s+nakamoto)?",
    "syna world": r"syna(?:\s*world)?", "minus two": r"minus\s+two(?:\s+cargo)?", "unknown": r"unknown\s+(?:london|uk)", "drama call": r"drama\s*call", "always do what you should do": r"always\s+do\s+what\s+you\s+should\s+do", "carsicko": r"carsicko", "eric emanuel": r"eric\s+emanuel", "bbc": r"billionaire\s+boys\s+club", "rhude": r"rhude", "amiri": r"amiri",
    "madhappy": r"madhappy", "market": r"chinatown\s+market", "pleasures": r"pleasures(?=\s)", "huf": r"huf", "thrasher": r"thrasher", "dime": r"dime(?:\s+mtl)?(?=\s)", "polar": r"polar\s+skate(?:\s+co)?", "wtw": r"where\s+the\s+wood",
    # coats, jackets, shirts
    "stone island": r"stone\s+island|stoney", "cp company": r"c\.?\s?p\.?\s+company", "arcteryx": r"arc'?\s?tery?x|arcterxy", "the north face": r"(?:the\s+)?north\s*face|tnf", "moncler": r"moncler", "canada goose": r"canada\s+goose", "patagonia": r"patagonia",
    "barbour": r"barbour(?:\s+international)?", "carhartt": r"carhartt?(?:\s+wip)?", "ralph lauren": r"(?:polo\s+)?ralph\s+lauren|rrl|polo\s+rl", "lacoste": r"lacoste", "columbia": r"columbia(?=\s)", "napapijri": r"napapijri", "belstaff": r"belstaff", "parajumpers": r"parajumpers|pjs", "mackage": r"mackage",
    "moose knuckles": r"moose\s+knuckles", "berghaus": r"berghaus", "rains": r"rains", "and wander": r"and\s+wander", "snow peak": r"snow\s+peak", "gramicci": r"gramicci", "dickies": r"dickies", "ma strum": r"ma\.?\s?strum", "nanga": r"nanga", "66north": r"66\s?(?:°|degrees)?\s?north",
    # sport and glasses
    "umbro": r"umbro", "oakley": r"oakley", "kappa": r"kappa", "castore": r"castore", "gymshark": r"gymshark", "lululemon": r"lulu\s?lemon", "champion": r"champion(?=\s)", "fila": r"fila", "ellesse": r"ellesse", "new era": r"new\s+era|59\s?fifty|9\s?forty", "mitchell ness": r"mitchell\s*(?:&|and|n)\s*ness", "ray ban": r"ray[\s-]?bans?",
    "gentle monster": r"gentle\s+monster", "winmau": r"winmau", "pas normal": r"pas\s+normal(?:\s+studios)?", "rapha": r"rapha",
    # houses
    "gucci": r"gucci", "prada": r"prada", "louis vuitton": r"louis\s+vuitton|lv(?=\s)", "dior": r"dior", "burberry": r"burberry", "balenciaga": r"balenciaga", "balmain": r"balmain", "givenchy": r"givenchy", "versace": r"versace", "fendi": r"fendi", "saint laurent": r"(?:yves\s+)?saint\s+laurent|ysl", "bottega": r"bottega(?:\s+veneta)?",
    "margiela": r"(?:maison\s+|mm6\s+)?margiela|mm6", "rick owens": r"rick\s+owens|drkshdw", "acne": r"acne\s+studios?", "ami": r"ami\s+paris", "kenzo": r"kenzo", "vivienne westwood": r"vivienne\s+westwood", "dsquared": r"dsquared\s?2?|dsq2", "palm angels": r"palm\s+angels", "casablanca": r"casablanca(?=\s)", "lanvin": r"lanvin", "our legacy": r"our\s+legacy",
    "coach": r"coach(?=\s)", "miu miu": r"miu\s+miu", "hermes": r"hermes", "zegna": r"zegna", "loro piana": r"loro\s+piana", "brunello cucinelli": r"(?:brunello\s+)?cucinelli", "dolce gabbana": r"dolce\s*(?:&|and)?\s*gabbana|d&g", "valentino": r"valentino(?:\s+garavani)?", "thom browne": r"thom\s+browne", "christian louboutin": r"(?:christian\s+)?louboutins?", "jimmy choo": r"jimmy\s+choo",
}
_MAKER_RES = {name: _rx(words) for name, words in _MAKERS.items()}
_SHOE_MAKERS = frozenset({"jordan", "nike", "yeezy", "adidas", "new balance", "asics", "salomon", "puma", "reebok", "vans", "converse", "ugg", "crocs", "birkenstock", "dr martens", "timberland", "saucony", "hoka", "on",
                          "mizuno", "diadora", "clarks", "under armour", "golden goose", "alexander mcqueen", "common projects", "autry", "maison mihara", "vibram", "moon boot", "hunter", "merrell", "keen", "li ning", "nocta", "veja"})
_ONLY_SHOES = frozenset({"autry", "veja", "merrell", "maison mihara", "common projects", "golden goose", "hoka", "saucony", "birkenstock", "crocs", "ugg"})  # "Autry Medalist Low": nobody has to say that it is a shoe
# Said by one seller and left out by the next: the second says it already
_INCLUDED = {"jordan": {"nike"}, "yeezy": {"adidas"}, "nocta": {"nike", "drake"}, "syna world": {"central cee"}, "sp5der": {"young thug"}, "virgil abloh": {"off white"}, "travis scott": {"rockstar"}}

# ---- models of shoes ---------------------------------------------------------------------------------------------
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12, "xiii": 13, "xiv": 14, "xv": 15, "xvi": 16, "xvii": 17, "xviii": 18, "xix": 19, "xx": 20, "xxi": 21, "xxii": 22, "xxiii": 23}
_NUMBER = r"(\d{1,2}|x{0,2}(?:ix|iv|v?i{1,3}|v)|xx|x(?=\s+(?:10|retro|og|low|high|elite|gs|mens?|uk|size|steel|powder|chicago|seattle|cement)\b))"  # "Jordan x Travis Scott" is no Jordan 10
# (how it is written, what it is called here, who makes it). Taken out of the title in this order
_MODELS: list[tuple[re.Pattern, str, str]] = [(_rx(words), name, maker) for words, name, maker in (
    (rf"hydro\s+{_NUMBER}(?=.*\b(?:slides?|space|jordan|retro)\b)", "hydro{}", "jordan"),
    (rf"(?:nike\s+)?(?:air\s+)?jordans?\s+(?:retro\s+)?#?{_NUMBER}(?!\s?%)", "jordan{}", "jordan"), (r"aj\s?-?(\d{1,2})", "jordan{}", "jordan"), (r"j(\d{1,2})(?=\s+(?:retro|low|mid|high|og))", "jordan{}", "jordan"),
    (r"(?:air\s+)?jordan\s+air\s+ship", "airship", "jordan"), (r"(?:jordan\s+)?jumpman\s+jack", "jumpmanjack", "jordan"), (r"hot\s+step(?:\s+(\d))?(?=\s|$)", "hotstep{}", "nike"),
    (r"(?:nike\s+)?air\s+force\s+(?:1|one)s?(?:'?s)?", "airforce1", "nike"), (r"af\s?-?\s?1s?", "airforce1", "nike"),
    (r"(?:nike\s+)?(?:air\s*max\s+(?:plus|tn)|tns?)\s+(3|iii|vii|7|drift|utility)(?=\s)", "airmaxplus{}", "nike"), (r"(?:nike\s+)?air\s*max\s+(?:plus|tn)(?:\s+tn)?", "airmaxplus", "nike"), (r"(?:nike\s+)?(?:air\s*max\s+)?tn(?:s|\s+air)?", "airmaxplus", "nike"),
    (r"(?:nike\s+)?air\s*max\s+(dn8?|\d{1,4})", "airmax{}", "nike"), (r"am\s?(1|90|95|97|98|720|270)", "airmax{}", "nike"),
    (rf"kobe\s+{_NUMBER}", "kobe{}", "nike"), (rf"(?:lebron|lbj)\s+{_NUMBER}", "lebron{}", "nike"), (rf"kd\s?{_NUMBER}", "kd{}", "nike"), (r"(ja|gt\s+cut|book|sabrina|giannis\s+freak)\s+(\d)", "nike{}{}", "nike"),
    (r"(?:nike\s+)?mind\s+(\d{3})", "mind{}", "nike"), (r"(?:nike\s+)?shox\s+(r4|tl|nz|ride\s?2?|tw|r419|z)", "shox{}", "nike"), (r"zoom\s+vomero\s+(\d+)", "vomero{}", "nike"), (r"vomero\s+(\d+|plus|premium)", "vomero{}", "nike"),
    (r"(?:air\s+)?foamposites?(?:\s+(one|pro))?", "foamposite{}", "nike"), (r"(?:nike\s+)?dunks?", "dunk", "nike"), (r"(?:nike\s+)?blazers?(?:\s+mid)?(?=\s+(?:77|low|mid|sb|jumbo))", "blazer", "nike"), (r"p-?\s?6000", "p6000", "nike"), (r"v2k(?:\s+run)?", "v2k", "nike"),
    (r"(?:air\s+)?(?:more\s+)?uptempo(?:\s+'?96)?", "uptempo", "nike"), (r"vapor\s?max", "vapormax", "nike"), (r"(?:killshot)(?:\s+2)?", "killshot", "nike"), (r"cortez", "cortez", "nike"), (r"(?:total\s+90|t90)(?:\s+(?:iii|3))?(?:\s+t90)?", "total90", "nike"), (r"(?:air\s+)?rift", "rift", "nike"),
    (r"(?:nike\s+)?acg\s+(?:air\s+)?(mowabb|goadome|terra|watercat|moc)", "acg{}", "nike"), (r"(?:nike\s+)?moon\s+shoe", "moonshoe", "nike"), (r"(?:nike\s?craft\s+)?mars\s+yard(?:\s+(?:overshoe|\d(?:\.\d)?))?", "marsyard", "nike"), (r"(vapor|alpha)\s*fly(?:\s+(?:next)?\s*%?\s*(\d))?", "{}fly{}", "nike"), (r"air\s+presto", "presto", "nike"), (r"cryo\s?shot(?:\s+zoom)?(?:\s+m9)?", "cryoshot", "nike"), (r"air\s*max\s+dolce", "airmaxdolce", "nike"), (r"air\s+trainer(?:\s+(1|sc|3|huarache))?", "airtrainer{}", "nike"), (r"air\s+(?:zoom\s+)?flight(?=\s)", "airflight", "nike"), (r"air\s+huarache", "huarache", "nike"),
    (r"air\s+dt\s+(?:proto|max)(?:\s+'?\d\d)?", "airdt", "nike"), (r"air\s+(?:zoom\s+)?spiridon", "spiridon", "nike"), (r"air\s+footscape(?:\s+woven)?", "footscape", "nike"), (r"mercurial\s+(superfly|vapor)?(?:\s*(\d+|[ivx]+)(?=\s))?", "mercurial{}{}", "nike"),
    (r"(?:adidas\s+)?yeezy\s+(?:boost\s+)?(350|380|450|500|700|750|slide|qntm)s?\s*(v\d|mnvn)?", "yeezy{}{}", "yeezy"), (r"(?:adidas\s+)?yeezy\s+(?:(?:wo)?men'?s\s+)?(?:basketball\s+)?quantum", "yeezyqntm", "yeezy"), (r"(?:adidas\s+)?(?:yeezy\s+)?foam\s+(?:runner|rnnr|rnr)s?", "yeezyfoamrunner", "yeezy"),
    (r"samba\s+(?:classic|adv|team)", "sambaother", "adidas"), (r"samba(?:s|e|\s+og)?", "samba", "adidas"), (r"gazelles?(?:\s+(indoor|bold))?", "gazelle{}", "adidas"), (r"campus\s+80s?", "campus80s", "adidas"), (r"campus(?:\s+00s?)?", "campus", "adidas"), (r"(?:handball\s+)?spezials?", "spezial", "adidas"), (r"superstars?", "superstar", "adidas"), (r"stan\s+smiths?", "stansmith", "adidas"),
    (r"forum(?=\s+(?:low|mid|hi|84|exhibit|buckle|bunny))", "forum", "adidas"), (r"sl\s?-?72(?:\s+(?:og|(rs)))?", "sl72{}", "adidas"), (r"taekwondo(?:\s+mei)?(?:\s+ballerinas?)?", "taekwondo", "adidas"), (r"(?:adidas\s+)?ae\s?-?1", "ae1", "adidas"), (r"ultra\s*boost", "ultraboost", "adidas"), (r"nmd(?:[\s_]+(r1|s1|hu|human\s+race))?", "nmd{}", "adidas"), (r"zx\s?(\d{3,5})", "zx{}", "adidas"),
    (r"response\s+cl", "responsecl", "adidas"), (r"(?:adistar\s+)?jellyfish", "jellyfish", "adidas"), (r"adistar(?:\s+(cushion|control|hrmy)\s*\d?)?", "adistar{}", "adidas"), (r"adizero\s+(?:adios\s+)?(?:pro\s+)?(?:(evo)\s+)?(sl|\d)", "adizero{}{}", "adidas"), (r"tokyo(?=\s+(?:shoes|trainers|sneakers|w))", "tokyo", "adidas"), (r"jabbar", "jabbar", "adidas"), (r"predators?", "predator", "adidas"),
    (r"(?:new\s+balance\s+|nb\s*|m|u|w|bb|ml|mr|wl|ms|mt|ct)?\s*(990|991|992|993|997|998|1500)(?:\s*-?\s*v\s*(\d))?(?![\w.])", "nb{}v{}", "new balance"), (r"(?:new\s+balance\s+|nb\s*|m|u|w|bb|ml|mr|wl|ms|mt|ct)?\s*(2002r?|1906[rladn]?|1000|1300|1400|1600|1700|9060|860v?2?|530|550|574|327|740|725|650r?|480|2010|204l|1890|610|1080|580|5740|471|475)(?=\s|$)", "nb{}", "new balance"),
    (r"gel[\s-]?kayano\s*(\d+)?", "kayano{}", "asics"), (r"gel[\s-]?(1130|2160|1090|nyc|lyte\s+iii|lyte\s+v|cumulus\s+\d+|nimbus\s+\d+|quantum\s+\d+|venture\s+\d+|terrain|sonoma)", "gel{}", "asics"), (r"gt[\s-]?2160", "gt2160", "asics"), (r"mexico\s+66(?:\s+(sd|sabot|paraty))?", "mexico66{}", "asics"),
    (r"xt[\s-]?(6|4|quest|whisper|pathway|slate|wings)(?:\s+(?:og|(2)))?", "xt{}{}", "salomon"), (r"cross\s+low(?=.*\bsalomon)|(?<=salomon\s)cross\s+low", "crosslow", "salomon"), (r"acs\s+pro", "acspro", "salomon"), (r"speed\s*cross\s*([3-6])?", "speedcross{}", "salomon"), (r"rx\s+(?:slide|moc)", "rxslide", "salomon"),
    (r"speed\s?cats?(?:\s+og)?", "speedcat", "puma"), (r"rs-?x3?", "rsx", "puma"), (r"suedes?(?=\s+(?:classic|xl|crush))", "suede", "puma"), (r"palermo(?=.*\b(?:puma|trainers?|sneakers?|shoes?)\b)", "palermo", "puma"), (r"club\s+c(?:\s+85)?", "clubc", "reebok"), (r"(?:insta)?pump\s+fury", "pumpfury", "reebok"), (r"(?:puma\s+)?mb\.?\s?0?(\d)", "mb{}", "puma"), (r"old\s+skool(?:\s+(36))?", "oldskool{}", "vans"), (r"era(?:\s+95)?(?=\s)", "era", "vans"), (r"authentic(?:\s+(?:44|lx|dx|pro|reissue))?", "authentic", "vans"), (r"sk8-?\s?hi", "sk8hi", "vans"), (r"knu\s+skool", "knuskool", "vans"), (r"(?:classic\s+)?slip-?\s?on(?=.*)", "slipon", ""),
    (r"chuck\s+(?:taylor\s+)?(?:all\s*star\s+)?(?:hi\s+|high\s+)?(?:70s?|1970s?)", "chuck70", "converse"), (r"chuck\s+taylor(?:\s+all\s*star)?|all\s*star(?:s)?(?=\s+(?:hi|high|low|ox|lift|lugged))", "chucktaylor", "converse"), (r"run\s+star\s+(hike|motion|trainer)", "runstar{}", "converse"),
    (r"(?:classic\s+)?ultra\s+mini(?:\s+ii)?", "uggultramini", "ugg"), (r"(?:classic\s+)?mini\s+(?:ii|boots?)", "uggmini", "ugg"), (r"classic\s+(short|tall)(?!\s+sleeve)(?:\s+(?:ii|2))?", "uggclassic{}", "ugg"), (r"classic\s+mini(?:\s+(?:ii|2))?", "uggmini", "ugg"), (r"tasmans?", "uggtasman", "ugg"), (r"(?<![\d.])(?:6|six)[\s-]*(?:inch|in|\")(?!\s*-?\s*1\b)", "timb6inch", "timberland"), (r"tazz", "uggtazz", "ugg"), (r"disquettes?", "uggdisquette", "ugg"), (r"lowmel", "ugglowmel", "ugg"), (r"neumel", "uggneumel", "ugg"), (r"goldenstar", "ugggoldenstar", "ugg"),
    (r"bostons?(?=\s+(?:suede|clog|soft|shearling|big|taupe|mocha|mink|braided|eva)|.*\b(?:birkenstock|clog))|(?<=birkenstock\s)bostons?", "boston", "birkenstock"), (r"triple\s*-?\s*s(?=\s|$)", "triples", "balenciaga"), (r"replicas?(?=.*\b(?:sneakers?|trainers?|gat|shoes?)\b)", "margielagat", "margiela"), (r"oversized\s+(?:sole\s+)?(?:sneakers?|trainers?)", "mcqueenoversized", "alexander mcqueen"), (r"arizonas?", "arizona", "birkenstock"),
    (r"1460", "docs1460", "dr martens"), (r"1461", "docs1461", "dr martens"), (r"2976", "docs2976", "dr martens"), (r"jadon", "docsjadon", "dr martens"), (r"7735", "docs7735", "dr martens"),
    (r"wallabees?", "wallabee", "clarks"), (r"cloud\s?(tilt|monster|nova|surfer|boom|runner|\d|x)(?:\s+(\d)(?=\s))?", "cloud{}{}", "on"), (r"(clifton|bondi|speedgoat|mafate|kaha|hopara)(?:\s+(?:speed|l))?\s*(\d+)?", "hoka{}{}", "hoka"), (r"wave\s+(rider|prophecy|mujin|inspire|sky)\s*(\d+)?", "wave{}{}", "mizuno"), (r"hydro\s+moc", "hydromoc", "merrell"), (r"(?<=keen\s)(jasper|uneek|newport|zionic|targhee)", "keen{}", "keen"), (r"ballerinas?", "ballerina", "adidas"),
    (r"bape\s*sta", "bapesta", "bape"), (r"ramones(?=.*\b(?:rick\s+owens|drkshdw|low|high))", "ramones", "rick owens"), (r"peterson(?=.*\b(?:og|sole|low|high))", "peterson", "maison mihara"), (r"pro\s*grid\s+(omni|triumph)(?:\s+(\d+))?", "progrid{}{}", "saucony"), (r"jazz(?=\s+(?:original|low|81))", "jazz", "saucony"),
    (r"pollex", "pollex", "crocs"), (r"echo\s+(clog|slide|boot|storm|rmx|surge)", "crocsecho{}", "crocs"), (r"mega\s+crush", "crocsmegacrush", "crocs"),
)]
_HEIGHT_RE = _rx(r"(low|lows|mid|mids|high|highs|hi)(?:\s*-?\s*top)?")
# One of these on one side only: another shoe
_SHOE_VERSIONS = {name: _rx(words) for name, words in {
    "sb": r"sb", "golf": r"golf|g(?=\s+(?:nrg|golf))", "protro": r"protro", "football": r"cleats?|fg|ag(?:\s?-?\s?pro)?|mg|(?:firm|artificial|multi|mixed)\s?-?\s?ground|football\s+boots?", "soft ground": r"sg(?:\s?-?\s?pro)?|soft\s?-?\s?ground", "turf": r"tf|turf", "court": r"ic", "slide": r"slides?|sliders?", "mule": r"mules?", "clog": r"clogs?(?<!bistro clogs)",
    "goretex": r"gore-?\s?tex|gtx", "winter": r"winteri[sz]ed|shearling|sherpa|fur|faux\s+fur", "platform": r"platforms?|bold|lift|jumbo", "flyknit": r"fly\s?knit", "flyease": r"fly\s?ease|ez-?slide", "utility": r"utility", "elite": r"elite", "trail": r"trail", "hike": r"hike(?:r|rs)?", "lugged": r"lugged",
    "woven": r"woven", "satin": r"satin", "sandal": r"sandals?", "boot": r"boots?", "zip": r"zip", "88": r"'?88", "77": r"'?77", "indoor": r"indoor", "00s": r"00s?", "80s": r"80s", "element": r"element", "craft": r"craft(?:ed)?", "golfcleat": r"spikes?", "loafer": r"loafers?", "sneakerboot": r"sneaker\s?boots?"}.items()}

# ---- clothes -----------------------------------------------------------------------------------------------------
_KINDS: list[tuple[str, re.Pattern]] = [(name, _rx(words)) for name, words in (
    ("deck", r"(?:skate\s?board\s+)?decks?"), ("glasses", r"sun\s?glasses|goggles?(?!\s+(?:\w+\s+){0,3}(?:jackets?|hood(?:ie|y|ed)|coats?|over\s?shirts?|knits?|jumpers?|sweat\w*|parkas?|gilets?|vests?|beanies?|fleeces?|bombers?))|shades|glasses|visor"), ("helmet", r"helmets?"), ("board", r"snow\s?boards?(?!\s+(?:jackets?|pants?|trousers|bibs?|goggles?))|surf\s?boards?"), ("socks", r"socks?"), ("gloves", r"gloves?|mitts?|mittens?"), ("scarf", r"scar(?:f|ves)|snoods?"), ("balaclava", r"balaclavas?|ski\s?masks?"),
    ("beanie", r"(?:watch\s+(?:hats?\s+)?)?beanies?(?:\s+hats?)?|toques?|skull\s?caps?(?:\s+beanies?)?|watch\s+(?:hats?|caps?)|bobble\s+hats?"), ("cap", r"(?:camp\s+)?caps?|snap\s?backs?|truckers?(?:\s+hat)?|bucket\s+hats?|59\s?fifty|5[\s-]?panel|6[\s-]?panel(?:\s+(?:caps?|hats?))?"), ("hat", r"hats?"), ("bag", r"back\s?packs?|(?:shoulder|messenger|cross\s?-?body|waist|side|duff(?:el|le)|tote|bum|sling)\s*bags?|(?:waist|fanny|bum)\s?packs?(?:\s+(?:bum\s*)?bags?)?|bags?|totes?|duff(?:el|le)s?|holdalls?|rucksacks?|pouch(?:es)?|satchels?"),
    ("wallet", r"wallets?|card\s?holders?|purses?"), ("belt", r"belts?"), ("boxers", r"boxers?|briefs|underwear|trunks"), ("swim", r"swim\s?(?:shorts|suits?|wear)|bikinis?"), ("trackpants", r"track\s?suit\s+(?:bottoms?|pants?|joggers?)"), ("tracksuit", r"(?:hood(?:ie|ed|y)\s+)?track\s?suits?|(?:full\s+)?sets?(?=\s+(?:tracksuit|hoodie))"),
    ("trackpants", r"track\s*pants?|track(?:suit)?\s+bottoms?|warm\s?-?up\s+pants?"), ("trackjacket", r"track\s*(?:jackets?|tops?)|warm\s?-?up\s+(?:jackets?|tops?)"), ("snowpants", r"(?:snow(?:\s?board)?|ski)\s*(?:pants?|trousers|bibs?)"), ("jeans", r"(?:flared?|carpenter|baggy|straight(?:\s+leg)?|wide\s+leg|selvedge|skinny|slim)\s+denim(?!\s+(?:jackets?|shirts?|overshirts?|shorts|tears))|jeans?|denim\s+(?:pants?|trousers)"), ("shorts", r"shorts|short(?!\s*(?:-|\s)\s*(?:sleeved?|down|puffer|puffa|padded|jackets?|coats?|parkas?|fit|length|boots?|zip|hood))"),
    ("gilet", r"gilets?|vests?|body\s?warmers?"), ("trousers", r"trousers?|pants?|joggers?|jogging\s+bottoms|sweat\s?pants?|cargos?|chinos?|leggings?|bottoms"), ("ziphood", r"(?:full\s+)?zip(?:ped|per)?\s*(?:-|\s)?\s*(?:up\s+|thru\s+|through\s+)?hood(?:ie|y|ed|ies)?(?:\s+sweatshirt)?|hood(?:ie|y|ed)\s+(?:full\s+)?zip(?:\s?-?up)?|zip\s?-?up"),
    ("hoodie", r"hood(?:ie|y|ies)(?:\s*sweat\s?(?:shirt|er)s?)?|hooded(?:\s+(?:sweat\s?(?:shirt|er)s?|jumper|top))|hood|hooded(?!\s+(?:\w+\s+){0,2}(?:jackets?|coats?|fleeces?|puffers?|puffas?|parkas?|gilets?|vests?|down|tracksuits?))"), ("puffer", r"puffers?|puffas?|down\s+(?:jackets?|coats?)|nuptse(?:\s+(?:jackets?|puffers?))?|baltoro(?:\s+(?:jackets?|puffers?))?|padded\s+(?:jackets?|coats?)"), ("fleece", r"fleeces?(?:\s+(?:jackets?|pull\s?overs?|half\s+zips?))?|denali|retro-?x|sherpa(?=\s+jacket)"),
    ("shell", r"(?:hard|soft)?\s?shells?(?:\s+(?:jackets?|coats?))?|rain\s?(?:jackets?|coats?)|anoraks?|wind\s?(?:breakers?|runners?|cheaters?)|cagoules?|(?:snow(?:\s?board)?|ski)\s+jackets?"), ("overshirt", r"over\s?shirts?|shackets?|shirt\s+jackets?"),
    ("bomber", r"bombers?|ma-?1|varsity\s+jackets?|letterman|baseball\s+jackets?"), ("coat", r"coats?|parkas?|trench"), ("jacket", r"jackets?|jkt|blouson|harrington|blazers?"), ("longsleeve", r"long\s?-?sleeved?(?:\s+(?:t-?\s?shirts?|tees?|tops?))?|l/s(?:\s+(?:t-?\s?shirts?|tees?|tops?))?|ls(?:\s+tees?)?"),
    ("tee", r"t-?\s?shirts?|tees?|t\s+shirts?"), ("jersey", r"(?:football\s+)?(?:football|home|away|third|fourth|3rd|4th|match|goalkeeper|soccer|basketball|hockey|baseball)\s+(?:football\s+)?(?:shirts?|jerseys?|kits?)|jerseys?"), ("polo", r"polos?(?:\s+shirts?)?|rugby(?:\s+(?:shirts?|tops?))?"), ("crew", r"crew\s?-?necks?(?:\s+(?:sweat\s?shirts?|jumpers?|sweaters?))?|sweat\s?shirts?|crews?"),
    ("knit", r"jumpers?|sweaters?|knits?|knit\s?wear|cardigans?|pull\s?overs?|(?:half|quarter|1/4|1/2)\s?-?\s?zips?"), ("shirt", r"shirts?|blouses?"), ("top", r"(?<!set[\s-])(?<!lap\s)(?<!table\s)(?<!work\s)tops?(?!\s+(?:box|loader|up|trumps?|gun|of|quality|secret|class|rated|coat))|bras?|bodysuits?|tanks?"), ("dress", r"dress(?:es)?|skirts?|skorts?"), ("scrubs", r"onesies?|jumpsuits?|pyjamas?|robes?|dungarees?|overalls?"),
    ("smock", r"smocks?"),  # (after "smock dress" and "smock top". No jacket: the two of one line are two garments)
)]
_LOW_ONLY_RE = re.compile(r"nb|airmax|samba|gazelle|spezial|campus|xt|gel|ugg|yeezy(?:350|380|450|700|slide|foam)|total90|p6000|v2k|vomero|cortez")
_PLAIN_HEIGHTS = {"airforce1": "low", "jordan11": "high"}  # nobody writes it for the usual one, but everybody for the other
_LINE_RE = re.compile(r"\b(?:nuptse|baltoro|denali|retro-?x|home|away|third|fourth|3rd|4th|goalkeeper)\b", re.IGNORECASE)
_LOOSE = {"hat": {"cap", "beanie"}, "jacket": {"puffer", "fleece", "shell", "bomber", "trackjacket", "coat", "overshirt"}, "coat": {"puffer", "shell", "jacket"}, "top": {"tee", "longsleeve", "trackjacket", "jersey", "crew", "knit"},
          "shirt": {"jersey", "tee", "polo", "overshirt", "longsleeve"}, "knit": {"crew", "fleece", "hoodie"}, "trousers": {"trackpants", "snowpants", "jeans"}, "crew": {"knit"}, "bag": set()}
_WHOLE_WORDS = frozenset({"jacket", "coat", "top", "shirt", "hat", "knit"})  # says less than "snow jacket" does
_GEAR = frozenset({"glasses", "helmet", "board", "deck", "bag", "wallet", "belt", "gloves"})
_BAG_TYPES = {name: re.compile(words, re.IGNORECASE) for name, words in (("backpack", r"back\s?pack|rucksack"), ("waist", r"waist|bum|fanny"), ("shoulder", r"shoulder"), ("crossbody", r"cross\s?-?body"),
              ("messenger", r"messenger"), ("duffle", r"duff(?:el|le)|holdall"), ("tote", r"tote"), ("sling", r"sling"), ("side", r"side"), ("pouch", r"pouch"))}
_WEEKLY_LABELS = frozenset({"supreme", "palace"})
_BRANDED_ACCESSORY = {"glasses", "helmet", "board", "deck", "socks", "gloves", "scarf", "balaclava", "beanie", "cap", "bag", "wallet", "belt"}

_BOOT_MAKERS = frozenset({"nike", "adidas", "puma", "new balance", "mizuno", "asics", "under armour", "diadora"})
_PITCH_RE = _rx(r"fg|sg|mg|fg\s?/\s?ag|(?:firm|soft|artificial|multi|mixed)\s?-?\s?ground")  # (no lone "AG": the Megaride AG is an ordinary shoe)
_SHOE_WORD_RE = _rx(r"sneakers?|(?<!elite\s)trainers?(?!\s+(?:box(?:es)?|toolkit|gallery|kit|collection|ball))|shoes?|boots?|footwear|slides?|sliders?|sandals?|mules?|clogs?|loafers?|slippers?|cleats?|kicks")
_NOT_WORN_RE = _rx(r"figures?|figurines?|plush(?:ies)?|dolls?|toys?|funko|puzzles?|jigsaws?|posters?|art\s+prints?|prints?(?=\s+(?:framed|a\d))|books?|magazine|key\s?(?:rings?|chains?)|jibbitz|(?<!lucky\s)charms?|(?:shoe\s?)?laces(?:\s+only)?|insoles?|(?:shoe\s+)?cleaner|cleaning\s+kit|crep\s+protect|jason\s+markk|"
                   r"polish|protector\s+spray|eau\s+de\s+\w+|ed[tpc]|\d+\s?ml|fragrance|perfume|cologne|after\s?shave|deodorant|vinyl|lp|cd|dvd|blu-?ray|steel\s?book|ps[45]|xbox|nintendo|switch|cards?|booster|tcg|panini|topps|pok[eé]mon\s+(?:center|centre)\s+plush|stickers?|mugs?|bottles?|tumblers?|cushions?|blankets?|bedding|duvet|rugs?|"
                   r"towels?|candles?|lighters?|ashtrays?|skate\s?board\s+(?:trucks?|wheels?)|phone\s+cases?|airpods?\s+case|watch(?:es)?(?!\s+(?:hat|cap|beanie))|earrings?|necklaces?|bracelets?|size\s+tags?|swing\s+tags?|shoe\s*box(?:es)?\s+only|box\s+only|empty\s+box|(?:shoe|sneaker)\s+(?:trees?|rack|storage)|"
                   r"(?:upper|commander|starter|champion|battle|structure|theme|trial|structure|precon\w*)\s+decks?|hobby\s+box|mtg|magic:?\s+the\s+gathering|riftbound|(?<!\bx\s)yu-?gi-?oh(?!\s*!?\s*(?:x|×)\s+(?:nike|adidas|jordan|vans|converse|asics|puma|crocs|air\s*max|dunk|air\s+force)\b)|lorcana|psa\s?\d+|black\s+series|hasbro|cosplay|role\s?play|ssd|nvme|monitors?|\d+\s?hz|\d\s?tb|straighteners?|"
                   r"hair\s?(?:dryers?|removal|care)|ipl|original\s+iron|hydro\s+flask|cross\s*-?trainers?|elliptical|smart\s+glasses|ray-?ban\s+meta|(?:glasses|spectacles?)\s+case|nose\s+pads?|numbered\s+edition|"
                   r"footballs?(?!\s+(?:(?:home|away|third|fourth|3rd|4th|training|match|goalkeeper)\s+)?(?:shirts?|jerseys?|boots?|kits?|cleats?|tops?))|dart\s?boards?|darts?(?!\s+(?:shirts?|jerseys?))|hot\s+wheels|gift\s+cards?|e-?gift|raffle\s+tickets?")
_LEGO_RE = _rx(r"lego")
_LEGO_SET_RE = re.compile(r"(?<![\d£.])\d{4,6}(?![\d.])|\b(?:building|sets?|pieces|pcs|bricks|minifig\w*)\b", re.IGNORECASE)
_WORN_WITH_LEGO_RE = _rx(r"(?:adidas|nike|levi'?s|crocs|converse)\s*(?:x|×|&)?\s*lego|lego\s*(?:x|×|&)\s*(?:adidas|nike|levi'?s|crocs|converse)")

# ---- who it is for -----------------------------------------------------------------------------------------------
_AGES = {
    "gs": _rx(r"gs|bgs|ggs|grade[\s-]+school|big\s+kids?'?|older\s+kids?'?|juniors?|jr|jnr|youths?|(?:uk\s?|us\s?|size\s?)?\d(?:\.5)?\s?y(?:outh)?|\d{1,2}\s?-\s?\d{1,2}\s?(?:years?|yrs?)|(?:age|aged)\s+\d{1,2}(?:\s?-\s?\d{1,2})?"),
    "ps": _rx(r"ps|bps|gps|pre-?\s?school|little\s+kids?'?|younger\s+kids?'?|(?:uk\s?|us\s?|size\s?)?1?\d(?:\.5)?\s?[ck](?:\s?-\s?\d+[cky])?"),
    "td": _rx(r"td|inf|binf|ginf|toddlers?'?|infants?'?|bab(?:y|ies)|cribs?|bt|i(?=\s*\))|(?:\d{1,2}\s?-\s?)?\d{1,2}\s?(?:months?|mths?|m)(?=\s+old|\s*$)"),
    "kids": _rx(r"kids?'?s?|child(?:ren)?'?s?|boys?'?|girls?'?"),
    "women": _rx(r"wom[ea]n'?s?|wmns?|wms|ladies|w'?s|w(?=\s*\)|\s*$)|girls\s+fit"), "men": _rx(r"men'?s?|mens|male|m'?s")}
_YOUNG = frozenset({"gs", "ps", "td", "kids"})
_NO_AGE_RE = re.compile(r"(?:(?<=\s)|(?<=^))(['\"])[^'\"]{3,40}\1(?=\s|$|\))|\bbaby\s+(?:blue|pink|yellow|green|purple|teal|milo)\b|\b(?:lover|big|bad|city|fly|cow|home|play|beastie)\s*boys?\b|\b(?:power\s?puff|bad|city|spice|cow)\s*girls?\b|\bgirl\s+dad\b")
_ADIDAS_YOUNG_RE = re.compile(r"(?<![\w'.-])(?:cf\s+|el\s+)?([jci])(?=\s|$)(?!\s+(?:balvin|hope|cole)\b)")

# ---- style codes -------------------------------------------------------------------------------------------------
_CODE_RES = [
    re.compile(r"(?<![A-Z0-9])([A-Z]{2}\d{4})[\s\-_.]?(\d{3})(?![0-9A-Z])"),  # Nike, Jordan: IO6261-001
    re.compile(r"(?<![A-Z0-9/])(\d{6})[\-_ ](\d{3})(?![0-9])"),  # older ones: 555088-134
    re.compile(r"(?<![A-Z0-9])(1\d{3}[ABC]\d{3})[\s\-_.]?(\d{3})(?![0-9])"),  # ASICS: 1201A789-100
    re.compile(r"(?<![A-Z0-9])(VN0?[0-9A-Z]{6,10})()(?![0-9A-Z])"), re.compile(r"(?<![A-Z0-9])(NF0A[0-9A-Z]{4})([0-9A-Z]{3})?(?![0-9A-Z])"),
    re.compile(r"(?<![A-Z0-9])(LD?\d{7,8})()(?![0-9A-Z])"),  # Salomon
    re.compile(r"(?<![A-Z0-9])([MWUPGB]{1,2}\d{3,4}[A-Z]{1,3}\d{0,2}[A-Z]?)()(?![0-9A-Z])"),  # New Balance: M990GL6, U9060ECA, BB550WTG
    re.compile(r"(?<![A-Z0-9])(P\d{2}[A-Z]{2,3}\d{3})()(?![0-9A-Z])"),  # Palace
    re.compile(r"(?<![A-Z0-9/])(\d{6})[\-_](\d{2}|[A-Z0-9]{3})(?![0-9A-Z])"),  # Puma, Crocs
    re.compile(r"(?<![A-Z0-9/])([34]\d{5})\s?(\d{2})(?![0-9A-Z])"),  # Puma without its dash
    re.compile(r"(?<![A-Z0-9])(1[3-7]\d{4}C)()(?![0-9A-Z])"),  # Converse: 150205C
    re.compile(r"(?<![A-Z0-9])([A-Z]{2}\d{4}|[A-Z]\d{5})()(?![0-9A-Z\-])"),  # adidas: IE3438, B75806; and Nike's without its colour
    re.compile(r"(?<![A-Z0-9])(I\d{6})()(?![0-9A-Z])"),  # Carhartt WIP
]
_NO_CODE_RE = re.compile(r"^(?:SS|FW|AW|SP|FA|SU|HO|UK|EU|US|XL|XS)\d+$")

# ---- the rest ----------------------------------------------------------------------------------------------------
_SEASON_RE = re.compile(r"(?<!\w)(ss|fw|aw|sp|fa|su|ho|spring|summer|autumn|fall|winter|holiday)[\s'/]*(?:20)?(1\d|2\d)(?!\w)", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<![\w-])(20[012]\d)(?:\s?/\s?(?:20)?\d\d)?(?![\w-])")
_KIT_SEASON_RE = re.compile(r"(?<!\w)(?:20)?(\d\d)\s?[/-]\s?(?:20)?(\d\d)(?!\w)")
_SIZES = [_rx(words) for words in (
    r"(?:uk|us|eu|eur|usa?)\s*:?\s*(?:size\s*)?(?:m|w|mens?|womens?|wmns)?\s*\d{1,2}(?:[.,]\d{1,2}|\s?1/2|½)?(?:\s?[/-]\s?\d{1,2}(?:[.,]5)?)?[cyk]?",
    r"\d{1,2}(?:[.,]5)?\s*(?:uk|us|eu|eur)", r"(?:sizes|size|sz)\s*:?\s*(?:uk|us|eu)?\s*(?:\d{1,2}(?:[.,]\d|\s?1/2|½)?(?:\s?[/-]\s?\d{1,2}(?:[.,]5)?)?[cyk]?|x{0,4}[sml]|[2-5]\s?xl|small|medium|large|(?:x|extra|xx)\s*-?\s*(?:small|large)|o/?s|one\s+size)",
    r"(?:x{1,4}|[2-5]\s?x)[sl]", r"(?:x|xx|extra)\s*-?\s*(?:small|large)", r"(?:s|m|l)\s?/\s?(?:m|l|xl)", r"one\s+size(?:\s+fits\s+all)?|osfa|o/s", r"w\s?\d\d\s*(?:x|/)?\s*l\s?\d\d|\d\d\s?\"?\s?waist|w\d\d", r"(?:small|medium|large)(?!\s+(?:logo|box))",
    r"\d\s?(?:/|-)\s?\d\s*/\d")]
_LAST_SIZE_RE = re.compile(r"(?:\s+-\s+|\s*[(\[|,/]\s*|\s+)(?:\d{1,2}(?:[.,]5|\s?1/2|½)?|[sml]|x{1,3}[sl])\s*[)\]]*\s*$", re.IGNORECASE)
_MIDDLE_SIZE_RE = re.compile(r"(?<![\w.'])(?:[sml])(?=\s|$)|(?<![\w.'])\d{1,2}[.,]5(?=\s|$)", re.IGNORECASE)

_COLOUR_OF = {word: name for name, words in {
    "black": "black noir", "white": "white", "grey": "grey gray charcoal anthracite graphite", "red": "red crimson scarlet", "blue": "blue royal cobalt", "navy": "navy obsidian midnight", "green": "green", "olive": "olive khaki", "yellow": "yellow maize", "orange": "orange", "purple": "purple violet",
    "pink": "pink", "brown": "brown chocolate mocha chestnut espresso", "beige": "beige sand tan stone oatmeal ecru", "cream": "cream sail ivory bone", "silver": "silver", "gold": "gold", "burgundy": "burgundy maroon bordeaux", "teal": "teal turquoise aqua", "camo": "camo camouflage", "multi": "multi multicolor multicolour multicoloured",
}.items() for word in words.split()}
# "Triple Black" says "black", "University Red" says "red": the shade goes with the colour, one seller names it and the next does not
_SHADES = frozenset("triple all fire university varsity gym team game sport true dark light pale deep bright wolf cool smoke metallic summit phantom pure core cloud footwear ftwr vintage soft medium heather marl lt dk washed off jet midnight pearl vast photon neutral light dusty faded solid tm".split())

_BENIGN = frozenset("""new brand bnwt bnib bnwob bnwot nwt nib ds deadstock genuine authentic original 100 percent real legit unworn sealed boxed box boxes with without and the in on for of a an by from at to x og retro se sp qs nrg lx prm premium prem ltd limited edition ed le rare
exclusive release released drop dropped collab collaboration collection season colourway colorway colour color cw size sizes uk us eu eur receipt proof purchase order confirmation confirmed fast free delivery postage tracked dispatch shipping next day ship quick sale bargain cheap look wow hot trending style code sku ref item
sneaker sneakers trainer trainers shoe shoes footwear kicks unisex adult adults mens men's man men lifestyle casual basketball skate skateboard skateboarding skateboards running walking sports sport sportswear apparel clothing clothes wear streetwear fashion designer luxury outerwear garment
tag tags tagged bag inc incl including included extra laces dust uk's instock available restock rtw now online shop store official item uk/eu pair 1 07 lv8 essential essentials version latest 2025 2026 2027 aw ss fw og's hand in quality condition mint perfect immaculate never tried only once
tn's lab nikelab bnwb nyc wgm rtw miusa zoom xx was co company studios studio logo made usa britain england italy portugal crossover ft feat featuring vs double boxed both pre preorder pre-order invoice xmas christmas gift present him her dad son""".split())
# What it is made of or how it is cut. One title may leave it out, but where each has one that the other lacks they are two garments
_CUTS = frozenset("""straight skinny tapered wide baggy flared bootcut reversible oversized oversize relaxed regular slim loose boxy cropped heavyweight lightweight cotton nylon polyester leather suede mesh canvas wool cashmere knit knitted woven embroidered printed ripstop corduroy cord denim velour terry loopback quilted
striped stripe check checked waterproof insulated satin fleece shell sherpa shearling jacquard goretex windstopper polartec down puffer""".split())
# A cloth that only the sale names is another piece: the reversible jacket and the velour one of the same drop
_CLOTHS = frozenset("velour leather suede denim corduroy cord canvas nylon mesh wool cashmere satin jacquard ripstop sherpa shearling goretex".split())
# What a shop says about it and a seller may leave out, or the other way round
_DESCRIBES = _CUTS | frozenset("""ready performance-ready fit print graphic classic heritage stretch padded technical packable hooded hoodie hood hoody sweatshirt pullover full half quarter zip zipped zipper front back chest pocket pockets sleeve short long lined brushed material fabric panelled soft
jacket coat top tops shirt tee sneaker low-top high-top lace lace-up up ankle comfort cushioned foam sole toe hat cap beanie bag pant trouser jogger bottom cargo jersey brief boxer pack 2l 3l dri dry crew neck neckline funnel
performance training gym outdoor hiking winter summer everyday sweat adjustable curved peak brim fitted snapback ski snow skiing snowboard snowboarding tour live 25 26 pro pregame game signature basketball gum outsole bluetooth wireless rucksack detachable medium med l/s logo dyed strapback heel moulded gat dearborn reimagined polished nubuck big bubble handball licensed hem closed relax""".split())
_USED_RE = _rx(r"used|pre-?\s?(?:owned|loved|worn)|second\s?hand|worn(?!\s+(?:look|effect|in\s+look))|vnds|vgc|euc|guc|(?:very\s+)?good\s+(?:used\s+)?cond\w*|(?:great|excellent|fair|decent|used)\s+cond\w*|\d{1,2}(?:\.\d)?\s?/\s?10|tried\s+on|wore\s+(?:once|twice)|try\s+on\s+only|refurb\w*|restored|reglued|cleaned|sole\s*swap|"
                r"b-?\s?grades?|seconds|defect\w*|faulty|damaged?|stain\w*|flaws?|marks?|scuff\w*|creas\w*|beaters?|no\s+(?:box|lid)|without\s+(?:the\s+)?(?:box|lid)|missing\s+(?:box|lid)|replacement\s+box|wrong\s+box|damaged\s+box|box\s+damage")
_COPY_RE = _rx(r"(?<!margiela\s)replicas?|reps?|fakes?|ua\s+(?:quality|batch|pair)|1:1|inspired(?:\s+by)?|(?:style|type)\s+(?:hoodie|tee|trainers)|bootleg|custom(?:s|ised|ized|\s+made)?|hand\s?-?painted|unbranded|dupe|lookalike|parody|unofficial|fan\s?made|aftermarket")
_LOT_RE = _rx(r"bundle|job\s?lot|joblot|wholesale|\d+\s?(?:x|×)\s?(?=[a-z])|x\s?[2-9]\d?(?!\w)|pairs\s+of|(?:2|3|4|two|three)\s+(?:pairs?|pack)|\d+\s?-?\s?pack|pack\s+of\s+\d+|lot\s+of|set\s+of\s+\d+|choose\s+(?:your\s+)?(?:size|colou?r)|various|multi\s*listing|all\s+sizes")
_PART_RE = _rx(r"box\s+only|empty\s+box|laces\s+only|insoles?|tags?\s+only|(?:shoe|jacket|dust)\s+bag\s+only|keyring|key\s?chain|hood\s+only|badge\s+only|patch(?:\s+only)?|replacement\s+(?:badge|laces|button|zip)|soles?\s+only|display|read(?:\s+desc\w*)|left\s+(?:shoe|foot)|right\s+(?:shoe|foot)|single\s+shoe|odd\s+(?:sizes?|shoes?)|mismatch\w*|steam|digital|nft")


_ALWAYS_OPEN = frozenset({"yeezyslide", "yeezyslides", "yeezyfoamrunner", "uggtasman", "uggtazz", "uggdisquette", "boston", "arizona", "crocsechoclog", "crocsechoslide", "crocsechostorm", "crocsechormx", "crocsechosurge", "crocsmegacrush", "pollex", "rxslide"})


class Worn(NamedTuple):
    """One title, taken apart."""
    makers: frozenset[str]
    models: frozenset[str]
    heights: frozenset[str]
    versions: frozenset[str]
    kind: str  # of clothes; "" for shoes, or when it does not say
    ages: frozenset[str]
    codes: tuple[tuple[str, str], ...]  # (style, colour): the colour may be missing
    season: str
    colours: tuple[str, ...]  # in the title's order
    names: tuple[str, ...]  # whatever is left: the colourway's name, the print, the player
    shoes: bool


_LEADING_DISCOUNT_RE = re.compile(r"^\s*(?:save\s+|up\s+to\s+)?\d{1,2}(?:\.\d+)?\s*%(?:\s+off)?\s*[|:\-–/]*\s*", re.IGNORECASE)


def _plain(title: str) -> str:
    text = _LEADING_DISCOUNT_RE.sub("", (title or "")[:300])
    text = unicodedata.normalize("NFKD", text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("×", " x ").replace("™", " "))  # (NFKD makes "TM" of that sign)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\w)'(?=\w{3})", " ", re.sub(r"[®©`]", " ", text))  # "Protro'Coals'"
    return " ".join(text.split())


def _codes(text: str) -> tuple[list[tuple[str, str]], str]:
    """The style codes of a title, and the title without them."""
    found: list[tuple[str, str]] = []
    upper = text.upper()
    for rx in _CODE_RES:
        for m in rx.finditer(upper):
            style, colour = m[1], m[2] or ""
            if _NO_CODE_RE.match(style) or not any(c.isdigit() for c in style):
                continue
            if rx is _CODE_RES[6] and not re.search(r"[A-Z]{1,3}\d{0,2}[A-Z]?$", style[2:]):
                continue
            found.append((style, colour))
            upper = upper[:m.start()] + " " * (m.end() - m.start()) + upper[m.end():]
    return found, "".join(c if u != " " or c == " " else " " for c, u in zip(text, upper))


def _roman(number: str) -> str:
    return str(_ROMAN[number]) if number in _ROMAN else number


def _take(rx: re.Pattern, text: str) -> tuple[re.Match | None, str]:
    m = rx.search(text)
    return m, text if m is None else f"{text[:m.start()]} {text[m.end():]}"


_NUMBERS = "two three four five six seven eight nine".split()
_CHATTER_RE = re.compile(r"\(\s*was\b[^)]*\)|\bwas\s+£\s?\d[\d.,]*|\s@\s*[\w .&'-]+$|\bw/\s?(?:bag|box|receipt|dust\s?bag)\b|\b(?:with|plus|inc\w*|and)\s+(?:spare|extra|both|original)?\s*laces\b|\brules\s+the\s+world\b|\bstock\s?x\b(?:\s+(?:verified|authentic\w*))?|\b(?:verified|authenticated)\b|\brrp\W*(?:£\s?)?\d[\d.,]*|£\s?\d[\d.,]*|^\W*(?:restock|live|drop|new)\s*:|\bin\s+(?:stock|hand|bag|box|packag\w+|plastic|shrink\s?wrap|the\s+box)\b|\bshrink\s?wrap(?:ped)?\b|\bw/\s?tags?\b|\b\d{1,2}(?:\.\d+)?\s?(?:\"|x|in(?:ch(?:es)?)?)\s?(?:x\s?)?\d{2}(?:\.\d+)?\b|"
                         r"\b(?:fast\s+ship|free\s+post|genuine\s+new|expedited?\s?ship\w*|light\s+up|with\s+(?:receipt|bracelet|proof|bag|dust\s*bag|box|tags?)|100\s?%|(?:never|not|un)[\s-]*(?:been\s+)?(?:worn|used)|(?<=\d\s)\d\s?/\s?3|detachable\s+hood(?:ed)?|(?:wmns|womens)\s+girls)\b", re.IGNORECASE)


_OUTER_RE = _rx(r"jackets?|coats?|puffers?|puffas?|parkas?|gilets?|vests?|anoraks?|down")
_SPELLINGS = [(_rx(words), f" {one} ") for words, one in (
    (r"jordan\s+air(?=\s+\d{1,2}\b)", "air jordan"), (r"stone[\s-]+wash(?:ed)?", "stonewashed"), (r"wax", "waxed"), (r"p\*nk", "pnk"), (r"fourth", "4th"), (r"third", "3rd"), (r"man(?:chester)?\s+(?:utd|united)(?:\s+f\.?c\.?)?|mufc", "manchester united"),
    (r"man(?:chester)?\s+city(?:\s+f\.?c\.?)?|mcfc", "manchester city"), (r"f\.?c\.?(?=\s+(?:barcelona|bayern|porto|inter))|(?<=\w\s)f\.?c\.?(?=\s+(?:home|away|3rd|4th|third|fourth|shirt|kit|jersey))", " "), (r"spzl", "spezial"), (r"rain\s+cloud", "raincloud"), (r"fold\s+over", "foldover"),
    (r"(?:comme\s+des\s+gar[cç]ons|cdg)\s+play(?=.*\bhigh[\s-]+tops?\b)(?!.*\b(?:chuck|all\s+star|nike|dunk|air\s+force|vans|new\s+balance|salomon|socks?)\b)", "comme des garcons play converse chuck 70"),  # its only high top
    (r"blk", "black"), (r"wht", "white"), (r"gry", "grey"), (r"brn", "brown"), (r"nvy", "navy"), (r"travis\s+scot", "travis scott"), (r"jaritos", "jarritos"), (r"doc\s+mart[ie]ns?", "dr martens"), (r"slip\s+on(?=.*\bmule)", " "), (r"\d+\s*-?\s*eye(?:let)?s?(?=\s)", " "), (r"for\s+all\s+time", " "), (r"kill\s+bill", " "), (r"\d{7}\s?-\s?[a-z]{3,4}(?=\s)", " "), (r"tech\s+fleece\s+windrunner", "tech fleece"), (r"fleece(?=\s+(?:crew|sweat\s?shirt))", " "),
    (r"\d{2,3}(?:\s?-\s?\d{2,3})?\s?cm|(?:chest\s+)?(?<!club\s)c\s?\d{2}(?:\s?/\s?\d{2,3})?|v00\d\d|m[a-z]{2}\d{4}[a-z]{2}\d\d", " "))]


_ADDRESS_RE = re.compile(r"https?://\S+|\b[\w-]+\.(?:com|co\.uk)\b\S*", re.IGNORECASE)  # "boots.com" sells no boots by its name


# Models that nothing else is called; every other name needs its maker, a word for shoes or a size beside it
_UNMISTAKABLE_RE = re.compile(r"jordan|airforce1|airmax|yeezy|foamposite|hydro|nb|spezial|stansmith|oldskool|sk8hi|knuskool|chuck|shox|vomero|gel|kayano|moonshoe|speedcross|uggtasman|uggtazz|uggultramini|wallabee|total90|cryoshot|airdt|ultraboost")
_SHOE_SIGN_RE = re.compile(rf"{_SHOE_WORD_RE.pattern}|\b(?:og|protro|qs|sb|gs)\b|\b(?:uk|eu)\s?\d{{1,2}}(?:\.5)?\b|\bdunks?\s+(?:low|high|mid)\b|\bair\s+rift\b|\bbape\s*sta\b|\badistar\b", re.IGNORECASE)
# What else carries such a name, or a maker's among many: electronics, bottles, cards, lamps in the shape of a shoe
_GADGET_RE = _rx(r"head\s?(?:sets?|phones?)|ear\s?buds?|laptops?|mac\s?book\w*|ipads?|kindle|tablets?|galaxy\s+(?:tab|s\d+|watch|book)|quadro|geforce|graphics\s+card|soundbar|speakers?|tv|oled|qled|set[\s-]top|top\s+box|sleeping\s+bags?|tents?|"
                 r"(?:night\s+|desk\s+|lava\s+|table\s+)?lamps?|night\s?lights?|wall\s+art|ornaments?|baubles?|clocks?|whisk(?:y|ey)|single\s+malt|\d+\s?cl|squishmallows?|vintage\s+collection|marvel\s+legends|elite\s+trainer|etbs?|paradox\s+rift|manga|"
                 r"cricket(?=.*\b(?:bats?|balls?|helmets?|pads?|sets?|gloves|bags?|stumps|kit)\b)|base\s?ball\s+bats?|rackets?|racquets?|golf\s+(?:clubs?(?!\s+(?:x|×|&)\s)|balls?|bags?|stand|cart|sets?)|(?:workout|weight|gym)\s+bench(?:es)?|benches|championship\s+(?:title\s+)?belts?|title\s+belts?|calendars?|make-?\s?up|skin\s?care|"
                 r"(?:eye\s?shadow|make-?\s?up|lip|face)\s+palettes?|eye\s?shadow|beauty(?!\s+and\s+the\s+beast)(?=.*\b(?:gift|set|box|bag)\b)|percolator|coffee\s+(?:makers?|machines?|beans|pods)|cocoa\s+(?:set|powder|tin)|camping\s+(?:stoves?|tents?|chairs?|tables?)|stoves?|hobby\s+horse|"
                 r"dog\s+(?:coats?|jumpers?|jackets?|beds?|leads?|bowls?)|for\s+dogs|dress(?:ing)?[\s-]?up|(?:signature|match|game|official|tennis|rugby|soccer)\s+balls?(?!\s+(?:shirts?|jerseys?|shorts?|shoes?|boots?|tees?|hood\w*))|"
                 r"dewalt|makita|milwaukee|power\s+tools?|tool\s+bags?|combi\s+(?:drill|kit)|tanning|4k|ultra\s+hd|box\s?set\s+volumes?|cookie\s+jar|money\s?box|planters?|ice\s+cube|air\s+fryer|bikes?|scooters?|treadmill|"
                 r"(?:\d{1,2}p|all\s+court)\s+basket\s?balls?|basket\s?balls?\s+size\s+[567]|shin\s?(?:guards?|pads?)|pillows?(?!\s+(?:walkers?|slides?|boots?|slippers?))|comforters?|hydration\s+packs?")
# "NB MR530SG": the number stands in the code. (The 990's version does not: "M990GL6")
_NB_CODE_RE = re.compile(r"(?<![A-Za-z0-9])(M|MR|U|W|WR|BB|ML|WL|MS|WS|MT|CT|GR|GS|PS)(530|550|574|2002R?|1906R?|9060|1000|327|740|610|650R?)[A-Z]{1,3}\d{0,2}(?![A-Za-z0-9])")
_ONLY_OF = frozenset({"triples", "margielagat", "mcqueenoversized", "arizona", "ramones", "peterson", "ballerina"})  # plain words without their maker


@lru_cache(8192)
def read(title: str) -> Worn:
    """Take one title apart. What every seller words differently is gone afterwards: sizes, "BNIB", "with receipt"."""
    text = _plain(_ADDRESS_RE.sub(" ", title or ""))
    if (m := _NB_CODE_RE.search(text)) and not re.search(rf"(?<!\w){m[2]}(?!\w)", text, re.IGNORECASE):
        text = f"{text[:m.start()]}New Balance {m[2]} {text[m.start():]}"
    codes, text = _codes(text)
    text = _NB_CODE_RE.sub(" ", text).lower()
    season = ""
    if m := _SEASON_RE.search(text):
        season = f"{'ss' if m[1][:2] in ('ss', 'sp', 'su') else 'fw'}{m[2]}"
        text = f"{text[:m.start()]} {text[m.end():]}"
    elif (m := _KIT_SEASON_RE.search(text)) and int(m[2]) == (int(m[1]) + 1) % 100:
        season = f"kit{m[1]}"
        text = f"{text[:m.start()]} {text[m.end():]}"
    elif m := _YEAR_RE.search(text):
        season = m[1][2:]
        text = f"{text[:m.start()]} {text[m.end():]}"
    text = _CHATTER_RE.sub(" ", text)
    for rx, one in _SPELLINGS:
        text = rx.sub(one, text)
    if _OUTER_RE.search(text):
        text = re.sub(r"\bhood(?:ed)?\b", " ", text)  # "Puffer Jacket Hooded" is no hoodie
    if re.search(r"\bhood(?:ie|y)\b.*\b(?:full\s+zip|zip\s?-?(?:up|thr\w+))\b", text) and not re.search(r"\b(?:half|quarter)\s+zip", text):
        text = re.sub(r"\bhood(?:ie|y)\b", "zip hoodie", re.sub(r"\b(?:full\s+zip|zip\s?-?(?:up|thr\w+))\b", " ", text), count=1)
    text = re.sub(r"(?<=jordan\s)iii\s+(?=3\b)|\b(?:iv|v|vi|xi)\s+(?=(?:4|5|6|11)\b)|(?<=\b[456]\s)(?:iv|v|vi)\b|(?<=\b11\s)xi\b", " ", text)  # "Jordan IV 4"
    text = re.sub(r"\bpanda\b", "white black", re.sub(r"\bdunk\s+sb\b", "sb dunk", text))
    text = re.sub(r"\b(two|three|four|five|six|seven|eight|nine)\b", lambda m: str(_NUMBERS.index(m[1]) + 2), text)
    makers, models, versions = set(), set(), set()
    for rx, name, maker in _MODELS:
        m, rest = _take(rx, text)
        if m is None or (maker == "new balance" and not re.search(r"new\s?balance|\bnb\b|\b(?:m|u|w|bb)\d{3}", text) and not _SHOE_WORD_RE.search(text) and not ("v{}" in name and m[2])) or (
                name in ("era", "authentic") and not re.search(r"\bvans\b", text)) or (name.startswith("docs") and not _MAKER_RES["dr martens"].search(text)) or (name == "airmaxplus" and "tn" in m[0] and not re.search(r"nike|air\s*max", text)):
            continue
        if name == "timb6inch" and not re.search(r"timb|\bboots?\b", text):
            continue
        if name in _ONLY_OF and not _MAKER_RES[maker].search(text) and not (name == "arizona" and re.search(r"\b(?:sandals?|eva|big\s+buckle|birko)", text)):
            continue
        groups = [re.sub(r"\s+", "", _roman(g or "")) for g in m.groups()]
        models.add((name.format(*groups) if groups else name).replace("nb650r", "nb650"))
        if maker:
            makers.add(maker)
        text = rest
    for name, rx in _MAKER_RES.items():
        while (m := rx.search(text)) is not None:
            makers.add(name)
            text = f"{text[:m.start()]} {text[m.end():]}"
    if len(models) > 1:
        models.discard("slipon")  # how one gets into it, not which one it is
    if "arcteryx" in makers:
        text = re.sub(r"\bgore-?\s?tex\b|\bgtx\b", " ", text)  # said by one and not by the next
    if "off white" in makers and models:
        makers.add("virgil abloh")  # one label under two names, on shoes
    if re.search(r"\b(?:box\s+logo|bogo)\b", text) and not makers & {"corteiz", "stussy", "kith", "palace", "bape", "adidas", "nike"}:
        makers.add("supreme")  # its shop never writes its own name
    for name in list(makers):
        makers -= _INCLUDED.get(name, set())
    ages = set()
    text = _NO_AGE_RE.sub(lambda m: re.sub(r"\b(bab(?:y|ies)|boys?|girls?|kids?|infants?|juniors?)\b", r"_\1_", m[0]), text)
    if "adidas" in makers and (m := _ADIDAS_YOUNG_RE.search(text)):
        ages.add({"j": "gs", "c": "ps", "i": "td"}[m[1]])
        text = f"{text[:m.start()]} {text[m.end():]}"
    for name, rx in _AGES.items():
        while (m := rx.search(text)) is not None:
            ages.add(name)
            text = f"{text[:m.start()]} {text[m.end():]}"
    if ages & {"gs", "ps", "td"}:
        ages.discard("kids")
    if ages & _YOUNG:
        ages -= {"women", "men"}
    kind = ""
    for name, rx in _KINDS:
        m, rest = _take(rx, text)
        if m is not None:
            kind, text = name, rest
            said_so = [m[0]]
            while (more := rx.search(text)) is not None:  # "Puffer Jacket", "Vest Body Warmer"
                said_so.append(more[0])
                text = f"{text[:more.start()]} {text[more.end():]}"
            if kind == "bag":
                text += " " + " ".join(name for name, a_type in _BAG_TYPES.items() if a_type.search(" ".join(said_so)))  # a waist bag is no backpack
            text += " " + " ".join(dict.fromkeys(_LINE_RE.findall(" ".join(said_so))))  # "Nuptse" says that it is a puffer, and which one
            break
    for rx in _SIZES:
        text = rx.sub(" ", text)
    text = _LAST_SIZE_RE.sub(" ", " ".join(text.split()).strip(" -–—|,/([") + " ")
    text = _MIDDLE_SIZE_RE.sub(" ", text)
    pitch = not kind and bool(makers & _BOOT_MAKERS) and bool(_PITCH_RE.search(text))  # "Puma Ultra 6 Pro FG/AG UK 9": sellers of football boots seldom say that they are
    shoes = bool(models) or pitch or (bool(makers & _SHOE_MAKERS) or not kind) and bool(_SHOE_WORD_RE.search(text)) or not kind and bool(makers & _ONLY_SHOES)
    if not shoes and not kind and makers & _SHOE_MAKERS and _together(makers) and not _THINGS_RE.search(text):
        shoes = True  # "Travis Scott x Jordan Jumpman Jack TR": two such labels and no garment named
    if shoes and kind in ("boxers", "knit", "shell", "fleece", "top", "jersey", "crew", "gilet"):
        kind = ""  # "Air Max 95 Premium Fleece", "Dunk Low Jersey Mesh": what the shoe is made of
    if kind:
        shoes = False
    heights = {{"lows": "low", "mids": "mid", "highs": "high", "hi": "high"}.get(h, h) for h in _HEIGHT_RE.findall(text)} if shoes else set()
    if shoes:
        text = _HEIGHT_RE.sub(" ", text)
        for name, rx in _SHOE_VERSIONS.items():
            if rx.search(text):
                versions.add(name)
                text = rx.sub(" ", text)
        if versions & {"soft ground", "turf", "court"}:
            versions.add("football")
        if "football" in versions:
            versions.discard("boot")  # "MG Boots", "FG Football Boots"
            if re.search(r"\bpro\b", text):
                versions.add("pro")  # an "F50" without a word for its class is not the Pro
        if models & _ALWAYS_OPEN or any(m.startswith("mind") for m in models):
            versions -= {"slide", "mule", "clog", "sandal"}  # what it is anyway: one seller says "slides", the next "mules"
        if any(m.startswith(("ugg", "timb")) for m in models):
            versions.discard("boot")
        if models and all(_LOW_ONLY_RE.match(m) for m in models):
            heights.discard("low")  # "650R Leather Low-Top Trainers": there is no high one
        if not heights:
            heights |= {height for model, height in _PLAIN_HEIGHTS.items() if model in models}
    text = re.sub(r"\bbox\s+logo\b|\bbogo\b", " boxlogo ", re.sub(r"\bgore-?\s?tex\b|\bgtx\b", " goretex ", re.sub(r"\btri-?\s?ferg\b", " triferg ", text)))
    colours: list[str] = []
    names: list[str] = []
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)
    for i, word in enumerate(words):
        if (colour := _COLOUR_OF.get(word)) is not None:
            if colour not in colours and not (colour in ("green", "blue", "red") and i and words[i - 1] in _COLOUR_OF and _COLOUR_OF[words[i - 1]] in ("olive", "navy", "teal", "burgundy", "blue")):
                colours.append(colour)
        elif word in _SHADES and any(0 <= j < len(words) and words[j] in _COLOUR_OF for j in ((i + 1, i - 1) if word in ("heather", "marl", "metallic") else (i + 1,))) \
                or word == "clear" and len(colours) >= 2 and words[i - 1] in _COLOUR_OF and (i + 1 == len(words) or words[i + 1] in _BENIGN):  # "Blue-White-Clear UK 8"
            continue
        elif (kind == "puffer" and word in ("550", "600", "700", "800", "900")) or (word in ("tn", "tns") and "airmaxplus" in models) or (word == "air" and shoes) or (word == "spezial" and "spezial" in models) or (shoes and models and re.fullmatch(r"\d{5,}|3[6-9]|4[0-8]", word)):
            continue
        elif word not in _BENIGN and (len(word) > 1 or word.isdigit()):
            stem = word.removesuffix("'s").removesuffix("'")
            stem = stem[:-1] if len(stem) > 4 and stem.endswith("s") and not stem.endswith(("ss", "vas")) else stem
            if stem not in names:
                names.append(stem)
    names = [n for n in names if not any(n != short and len(short) == 4 and short not in _DESCRIBES and n.startswith(short) for short in names)]  # "Diag Skate Diagonal": one word said twice
    return Worn(frozenset(makers), frozenset(models), frozenset(heights), frozenset(versions), kind, frozenset(ages), tuple(codes), season, tuple(colours), tuple(names), shoes)


@lru_cache(8192)
def kind_of(title: str) -> str:
    """"sneakers", "streetwear" or "" when the title is of neither. Only what a known maker's name is on: an unknown maker's dress
    has no price on eBay that a title could find."""
    text = _CHATTER_RE.sub(" ", _plain(_ADDRESS_RE.sub(" ", title or "")))
    if _NOT_WORN_RE.search(text) or _GADGET_RE.search(text) or (_LEGO_RE.search(text) and (not _WORN_WITH_LEGO_RE.search(text) or _LEGO_SET_RE.search(text) or not (_SHOE_WORD_RE.search(text) or read(title).kind))):
        return ""
    said = read(title)
    if said.shoes and not said.models & _ONLY_OF and not any(_UNMISTAKABLE_RE.match(m) for m in said.models) and not _SHOE_SIGN_RE.search(text) and not any(_MAKER_RES[m].search(text) for m in said.makers & _SHOE_MAKERS):
        return ""  # "Slam Dunk", "Two Point Campus", "Oculus Rift", "HyperX Cloud 3": a word that is also a shoe's name is none by itself
    makers = said.makers - _LICENCES  # "Star Wars Stormtrooper Socks" are merchandise
    if said.shoes and (makers or said.models):
        return SNEAKERS
    if said.kind in _GEAR and not _together(said.makers) and not (said.makers and said.makers <= _WEEKLY_LABELS):
        return ""  # a bag, a helmet, a skateboard: told apart and priced like any other product, unless two labels made it. (Supreme's come back every season)
    if said.kind and makers:
        return CLOTHES
    if said.codes and said.makers & _SHOE_MAKERS and not said.kind and any(colour for _, colour in said.codes):
        return SNEAKERS
    return ""


def about_clothes(words: str) -> bool:
    """Does what somebody typed name shoes, clothes or a maker of them? ("Kobe 6", "Palace hoodie", "any Nike trainers")"""
    said = read(words)
    return bool(said.shoes or said.kind or said.makers - _LEAGUES or _SHOE_WORD_RE.search(words or ""))


# ---- the same one? -----------------------------------------------------------------------------------------------
def _codes_agree(ours: Worn, theirs: Worn) -> bool | None:
    """True: the same style in the same colour. False: another one. None: one of them does not say, or not the colour."""
    if not ours.codes or not theirs.codes:
        return None
    styles = {style for style, _ in ours.codes} & {style for style, _ in theirs.codes}
    full, others = ({style + colour for style, colour in each.codes if colour} for each in (ours, theirs))
    if full & others:
        return True
    if not styles:
        like = [{re.sub(r"[A-Z]", "A", re.sub(r"\d", "0", style)).replace("AA0000", "000000") for style, colour in each.codes} for each in (ours, theirs)]  # Nike's of today and of ten years ago
        return False if like[0] & like[1] else None  # a maker's code and a shop's number are no two styles
    coloured = [any(colour for style, colour in each.codes if style in styles) for each in (ours, theirs)]
    if all(coloured):
        return False
    return None if any(coloured) else True  # adidas and New Balance put the colour into the style itself


def own_words(said: Worn) -> list[str]:
    """The words that only this shoe or garment has: "coals", "winmau"."""
    return [w for w in said.names if w not in _DESCRIBES]


def _same_people(ours: Worn, theirs: Worn) -> bool:
    mine, yours = ours.ages & _YOUNG, theirs.ages & _YOUNG
    if bool(mine) != bool(yours):
        return False
    if mine and not mine & yours and not ({"kids"} in (mine, yours) and "td" not in mine | yours):
        return False
    women, theirs_too = "women" in ours.ages, "women" in theirs.ages
    if women and "men" in theirs.ages and not theirs_too or theirs_too and "men" in ours.ages and not women:
        return False
    return women == theirs_too or ours.shoes and women  # women's clothes, and shoes the shop does not call women's, are their own product


_HOODED_COATS = frozenset({"arcteryx", "canada goose", "patagonia"})


def _same_kind(ours: Worn, theirs: Worn) -> bool:
    if ours.shoes != theirs.shoes:
        return False
    if ours.makers & _HOODED_COATS and {ours.kind, theirs.kind} <= {"hoodie", "ziphood", "jacket", "puffer", "shell"} and "hoodie" in (ours.kind, theirs.kind):
        return True  # "Atom Hoody" is the jacket with a hood; its name has to be in both anyway
    return ours.kind == theirs.kind or theirs.kind in _LOOSE.get(ours.kind, ()) or ours.kind in _LOOSE.get(theirs.kind, ())


def _missing(ours: tuple[str, ...], theirs: tuple[str, ...]) -> list[str]:
    run = "".join(theirs)
    return [w for w in ours if w not in theirs and not (len(w) >= 5 and (w in run or any(one_letter_off(w, other) for other in theirs)))]


def _same_colours(ours: Worn, theirs: Worn, named: bool) -> bool:
    """Colours as the two titles name them. ``named``: the colourway's or the print's own name is in both, and says it better."""
    mine, yours = ours.colours, theirs.colours
    if not mine and not yours:
        return True
    if not mine:
        return named or not ours.shoes  # a shop often leaves the colour of clothes to the picture
    if not yours:
        return named or not ours.shoes and len(ours.makers) > 1
    together = len(ours.makers) > 1  # two labels made it: few of it exist, and sellers mix up the order
    if set(mine) == set(yours):
        return mine[0] == yours[0] or named and (ours.shoes or together) or together and "camo" in mine or len(mine) > 2  # white with black is not black with white
    fewer, more = sorted((set(mine), set(yours)), key=len)
    if not ours.shoes and named:
        return fewer <= more and (together or mine[0] == yours[0])
    return fewer <= more and (named or mine[0] == yours[0] and (len(fewer) >= min(2, len(more)) or together))


def _old(season: str, today: date) -> bool:
    year = re.search(r"\d\d$", season)
    return bool(year) and int(year[0]) < today.year % 100 - 1


def sold_as_new(title: str, condition: str = "", post: str = "") -> bool:
    """A new, genuine pair by itself: not worn, no copy, no lot, not the box alone."""
    text = _plain(title)
    said = re.sub(r"\b(?:never|not|un)\s*-?(?:been\s+)?(?:used|worn|tried\s+on)\b|\bno\s+(?:marks?|flaws?|defects?|creas\w+|stains?)\b|\bfree\s+from\s+\w+\b", " ", text, flags=re.IGNORECASE)
    said, asked = re.sub(r"\b\d{1,2}(?:\.\d+)?\s?\"?\s?x\s?\d{2}(?:\.\d+)?\b", " ", said), _plain(post).lower()
    if re.match(r"\W*(?:[2-9]|[1-9]\d)\s?x\s+[a-z]", text, re.IGNORECASE):
        return False  # "2x Nike Air Force 1 x Stussy": with the same style code nothing else says that it is a lot
    if any(m[0].lower() not in asked for rx in (_USED_RE, _COPY_RE, _PART_RE) for m in rx.finditer(said)) or (_LOT_RE.search(said) and not _LOT_RE.search(asked)):
        return False  # "Stained Black" and "Display Case" are what the shop calls it
    return not re.search(r"used|pre-?owned|worn|defect|imperfect|without\s+box|refurb|opened|parts|good|excellent|fair", condition or "", re.IGNORECASE)


_SOLD_AS_A_PART_RE = _rx(r"(?:box|laces|bag|tags?|soles?|hood)\s+only|empty\s+box|insoles?|shoe\s?laces|laces|key\s?(?:rings?|chains?)|shoe\s+(?:trees?|bags?|horns?|cleaner|care)|cleaning\s+kit|jibbitz|(?<!lucky\s)charms?|for\s+(?:air\s+)?(?:jordans?|yeezys?)")
_SOLD_AS_A_COPY_RE = _rx(r"(?<!margiela\s)replicas?|fakes?|1:1|ua\s+(?:quality|batch|pair)|inspired\s+by|bootleg|look-?\s?alikes?|dupes?")


_SALE_RE = re.compile(r"£\s?\d|\+\s*more\b|\b(?:\d+\+?|many|all)\s+items?\b|\bup\s+to\s+\d+\s?%|\b\d+\s?%\s+off\b|\b(?:sale|deals?|clearance)\s+-|\b(?:winter|summer|boxing\s+day|black\s+friday)\s+(?:sale|deals?)\b", re.IGNORECASE)  # one post, many pairs


def not_the_thing(title: str) -> str:
    """"copy", "part" or "": what a shop's own post says that it sells instead of the shoe or the garment."""
    text = _plain(title)
    return "copy" if _SOLD_AS_A_COPY_RE.search(text) else "part" if _SOLD_AS_A_PART_RE.search(text) else ""


# A label's own shop never says whose hoodie it is
_OWN_SHOPS = {"palaceskateboards.com": "Palace", "supreme.com": "Supreme", "supremenewyork.com": "Supreme", "corteiz.com": "Corteiz", "crtz.xyz": "Corteiz", "stussy.com": "Stussy",
              "stussy.co.uk": "Stussy", "sp5der.com": "Sp5der", "kingspider.co": "Sp5der", "chromehearts.com": "Chrome Hearts", "denimtears.com": "Denim Tears", "bape.com": "Bape",
              "stoneisland.com": "Stone Island", "arcteryx.com": "Arc'teryx", "aimeleondore.com": "Aime Leon Dore", "nocta.com": "Nocta"}
_CODE_FIELD_RE = re.compile(r"^\W*(?:sku|style(?:\s*(?:code|id|no\.?|number))?|pid|product\s*(?:code|id)|model(?:\s*(?:no\.?|number))?|article(?:\s*(?:no\.?|number))?|mpn)\W*$", re.IGNORECASE)
_A_CODE_RE = re.compile(r"[A-Z]{2}\d{4}[-\s]?\d{3}|\d{6}-\d{3}|1\d{3}[ABC]\d{3}[-.]?\d{3}|[A-Z]{2}\d{4}|[A-Z]\d{5}|[MWUPGB]{1,2}\d{3,4}[A-Z]{2,3}\d{0,2}|VN0?[0-9A-Z]{7,10}|LD?\d{7,8}|NF0A[0-9A-Z]{4,7}", re.IGNORECASE)
_LINK_CODE_RE = re.compile(r"(?<![a-z0-9])([a-z]{2}\d{4}-\d{3}|\d{6}-\d{3}|1\d{3}[abc]\d{3}-\d{3})(?![a-z0-9])", re.IGNORECASE)


def titled(title: str, url: str = "", fields: Iterable[tuple[str, str]] = ()) -> str:
    """The title with what the post says elsewhere: the label whose own shop this is, and the style code. Anything else comes back as it was."""
    host, said = host_of(url), title or ""
    label = next((name for shop, name in _OWN_SHOPS.items() if host == shop or host.endswith("." + shop)), "") if said else ""
    if label and not read(said).makers & {label.lower().replace("arc'teryx", "arcteryx")}:
        named = f"{label} {said}"
        said = named if kind_of(named) else said
    if not kind_of(said) or read(said).codes:
        return said
    code = next((m[0] for name, value in fields if _CODE_FIELD_RE.match(name or "") and (m := _A_CODE_RE.fullmatch((value or "").strip(" `*_")))), "") \
        or next((m[1] for m in _LINK_CODE_RE.finditer(split_url(url).path)), "")
    return f"{said} {code.upper()}" if code and read(f"{said} {code}").codes else said


_RARE_RE = re.compile(r"\b(?:rare|vintage|archive|grail|very\s+old|old\s+season)\b", re.IGNORECASE)


def _same_season(ours: str, theirs: str, today: date) -> bool:
    if not theirs:
        return True
    if not ours:
        return not _old(theirs, today)  # this year's box logo is not that of 2019
    if ours[:2] in ("ss", "fw") and theirs[:2] in ("ss", "fw"):
        return ours == theirs
    return ours[-2:] == theirs[-2:]


_OFF_WHITE_RE = re.compile(r"\boff[\s-]?white\b", re.IGNORECASE)


@lru_cache(16384)
def why_not(title: str, sale: str, condition: str = "", today: date | None = None) -> str:
    """Why a sale is not one of exactly this shoe or garment, in this colour and for these people, or "". Whatever is in doubt is a no."""
    if not sold_as_new(sale, condition, title):
        return "worn, a copy, a lot or a part"
    if not kind_of(sale) and not read(sale).codes:
        return "neither shoes nor clothes"
    ours, theirs = read(title), read(sale)
    if not _same_people(ours, theirs):
        return "for other people"
    codes = _codes_agree(ours, theirs)
    if codes is not None:
        return "" if codes else "another style code"
    if not _same_season(ours.season, theirs.season, today or date.today()):
        return "another season"
    if not _same_kind(ours, theirs):
        return f"another garment: {ours.kind}/{theirs.kind}"
    named = any(w not in _DESCRIBES for w in ours.names)
    if theirs.kind in _WHOLE_WORDS and ours.kind != theirs.kind and not named:
        return f"does not say which garment: {ours.kind}/{theirs.kind}"
    if ours.versions - {"protro"} != theirs.versions - {"protro"} or ("protro" in ours.versions ^ theirs.versions and not named):
        return f"another version: {', '.join(sorted(ours.versions ^ theirs.versions))}"
    if ours.models != theirs.models or (ours.heights and theirs.heights and ours.heights != theirs.heights):
        return f"another model: {', '.join(sorted(ours.models | ours.heights))}/{', '.join(sorted(theirs.models | theirs.heights))}"
    if ours.makers != theirs.makers:
        return f"another maker: {', '.join(sorted(ours.makers ^ theirs.makers))}"  # "x Travis Scott" on one of them only
    if bool(_OFF_WHITE_RE.search(title)) != bool(_OFF_WHITE_RE.search(sale)) and (ours.shoes or "off white" in ours.makers | theirs.makers):
        return "Off-White, the label or the colour, on one of them only"  # "Air Jordan 1 High Off White Chicago": £580, not £160
    gone, extra = _missing(ours.names, theirs.names), _missing(theirs.names, ours.names)
    lost, added = [w for w in gone if w not in _DESCRIBES], [w for w in extra if w not in _DESCRIBES]
    if lost or added and not (colour_unsaid(title) and all(m.startswith("yeezy") for m in ours.models)):  # every colour of a Yeezy has a name: "Barium"
        return f"other words: -{' '.join(lost)} +{' '.join(added)}"
    if not ours.shoes and (_CLOTHS & {*extra} or _CUTS & {*gone} and _CUTS & {*extra}):
        return f"another cut: -{' '.join(gone)} +{' '.join(extra)}"
    if ours.heights != theirs.heights and not (named and (len(ours.makers) > 1 or not ours.heights & {"low", "mid"})):  # a cheap Low is not to be priced from the High
        return "the height is not said"
    if colour_unsaid(title):
        return ""  # any plain colour of it; "Panda" or "x Travis Scott" was turned away above
    if not _same_colours(ours, theirs, named):
        return f"another colour: {'/'.join(ours.colours)}, {'/'.join(theirs.colours)}"
    if not _RARE_RE.search(title) and _RARE_RE.search(sale):
        return "an old or rare one"
    return "" if names_one(title) or plain_piece(title) else "the post does not say which one"


def same(title: str, sale: str, condition: str = "", today: date | None = None) -> bool:
    return not why_not(title, sale, condition, today)


@lru_cache(8192)
def names_one(title: str) -> bool:
    """Does the title say which one it is? "Nike Dunk Low" and "Palace Hoodie" do not."""
    said = read(title)
    if any(colour for _, colour in said.codes) or said.codes and said.makers & {"adidas", "new balance", "salomon"}:
        return True
    own = [w for w in said.names if w not in _DESCRIBES]
    if said.shoes:
        return bool(said.models or len(own) >= (1 if "football" in said.versions and said.versions & {"pro", "elite"} else 2)) and bool(own or said.colours or len(said.makers) > 1)
    return bool(said.kind and said.makers) and bool(own or said.kind in _GEAR and said.makers <= _WEEKLY_LABELS or len(said.makers) > 1 or said.kind == "scarf" and re.search(r"\bcheck\b", title, re.IGNORECASE))


@lru_cache(8192)
def colour_unsaid(title: str) -> bool:
    """A known shoe whose colour the shop leaves out ("New Balance Men's 650R Leather Low-Top Trainers", as House of Fraser writes them).

    It is worth what the cheaper half of its plain colours sold for: see ``same_item.agreeing``. No drop is told of it and no order counted."""
    said = read(title)
    return bool(said.shoes and said.models and len(said.makers) == 1) and not names_one(title)


def plain_piece(title: str) -> bool:
    """"Stone Island Crewneck Sweatshirt Navy": maker, kind and colour, and which of the maker's many it does not say. Worth what the cheaper
    half of the same words sold for. Not where one piece of the label costs five times the next one."""
    said = read(title)
    return bool(not said.shoes and said.kind and said.colours and len(said.makers) == 1 and not said.makers & (_HOT_LABELS | _LEAGUES) and not said.codes) and not names_one(title)


def loosely(title: str) -> bool:
    """The post leaves out which one it is, and there is a careful price all the same."""
    return colour_unsaid(title) or plain_piece(title)


_EU_SIZES = {38: 5, 38.5: 5.5, 39: 6, 40: 6, 40.5: 6.5, 41: 7, 42: 7.5, 42.5: 8, 43: 8.5, 44: 9, 44.5: 9.5, 45: 10, 45.5: 10.5, 46: 11, 47: 12, 47.5: 12, 48: 12.5, 48.5: 13, 49: 14}
# "UK 9 / US 10 / EU 44" and "9 UK 10 US 44 EU": one row of numbers and labels, written the one way round or the other
_ROW_RE = re.compile(r"(?P<of>(?<![a-z])(?:uk|us|eur?)(?![a-z])(?!\s*(?:seller|stock|based|fast|free|post\w*|dispatch|shipping|exclusive)\b))|(?P<n>(?:(?<![\w.])|(?<=uk)|(?<=us)|(?<=eu)|(?<=eur))\d{1,2}(?:\.5)?(?![\d.])(?!\s*y\b))|"
                     r"(?P<gap>[\s/,|()\[\]:=~-]+|\b(?:size|sz|men'?s?|m|w|wom[ae]n'?s?|wmns)\b)|(?P<end>\w+|.)", re.IGNORECASE)
_SIZE_RE = re.compile(r"\b(?:size|sz)\W{0,2}(\d{1,2}(?:\.5)?)(?![\d.])", re.IGNORECASE)
_A_MODEL_RE = re.compile(r"\b(?:jordan|aj|kobe|le\s?bron|max|kd|ja|book|sabrina|force|freak|vomero|pegasus|kayano|nimbus|cloud|xt)[\s-]*$", re.IGNORECASE)
_LADIES_RE = re.compile(r"\bwom[ae]n|\bwmns\b|\bw\s?(?=\d)|(?<=\d)\s?w\b", re.IGNORECASE)
_HALF_RE, _PARTS_RE = re.compile(r"(?<![\d./])(\d{1,2})\s?(?:1/2|½)(?![\d/])"), re.compile(r"(?<=\d)\s?(?:[12]/3|[⅓⅔])(?![\d/])")  # "UK 8 1/2", "EU 42 2/3"
_MEN_AND_WOMEN_RE = re.compile(r"\bm(?:en'?s?)?\W{0,2}(\d{1,2}(?:\.5)?)\W{0,3}w(?:om[ae]n'?s?|mns)?\W{0,2}\d|\bw(?:om[ae]n'?s?|mns)?\W{0,2}\d{1,2}(?:\.5)?\W{0,3}m(?:en'?s?)?\W{0,2}(\d{1,2}(?:\.5)?)", re.IGNORECASE)
_USUAL_NUMBERS = {"uk": (0, 16), "us": (0, 18), "eu": (16, 52)}


@lru_cache(8192)
def _rows_of(title: str) -> dict[str, tuple[float, ...]]:
    """{"uk": (9.0,), "eu": (44.0,)} as the seller writes them. In "Jordan 4 UK 9" the 4 is no size, in "9 UK 10 US" the 10 is no British one."""
    found: dict[str, list[float]] = {}
    row: list[tuple[str, str, int, bool]] = []
    title, joined = _PARTS_RE.sub("", _HALF_RE.sub(r"\1.5", title)), False

    def read_row() -> None:
        while row and row[0][0] == "n" and row[0][1].isdigit() and _A_MODEL_RE.search(title[:row[0][2]]):
            row.pop(0)  # "Air Max 1 9 UK", "Kobe 6 UK"
        behind = bool(row) and row[0][0] == "n" and row[-1][0] == "of"  # the label stands behind its number
        for at, (what, word, *_) in enumerate(row):
            if what != "of":
                continue
            if behind:
                numbers = [row[at - 1][1]] if at and row[at - 1][0] == "n" else []
            else:
                numbers = []
                for kind, number, _, joined in row[at + 1:]:
                    if kind != "n" or numbers and not joined:
                        break  # "UK 9 / 43 1/3": only the first is a British one. "UK 7-11" is both
                    numbers.append(number)
            of = word.lower()[:2]
            least, most = _USUAL_NUMBERS[of]
            found.setdefault(of, []).extend(n for n in map(float, numbers) if least < n < most)
        row.clear()

    for m in _ROW_RE.finditer(title):
        if m["end"]:
            read_row()
        elif not m["gap"]:
            row.append(("of" if m["of"] else "n", m[0], m.start(), joined))
        joined = m[0] == "-"
    read_row()
    return {of: tuple(sizes) for of, sizes in found.items() if sizes}


def _sizes_of(title: str) -> list[float]:
    """The British sizes a seller names, whichever way they are written: "UK 9", "9UK", "Size 9", "US 10", "EU 44"."""
    rows, continental = _rows_of(title), lambda size: float(_EU_SIZES.get(size, 3 if size < 38 else 14))
    if "uk" in rows:
        return list(rows["uk"])
    if not rows and (sizes := [float(m[1]) for m in _SIZE_RE.finditer(title)]):
        return [continental(size) if size >= 34 else size for size in sizes]
    if "us" in rows and (both := _MEN_AND_WOMEN_RE.search(title)):
        size = float(both[1] or both[2])  # on Nike's box: "US M 9.5 / W 11"
        return [size - (1 if size >= 7 else 0.5)]
    if "us" in rows:
        return [size - 2.5 if _LADIES_RE.search(title) else size - (1 if size >= 7 else 0.5) for size in rows["us"]]
    return [continental(size) for size in rows.get("eu", ())]


def _childs(said: Worn, title: str) -> bool:
    """A pair that no grown man wears, sold without "GS" in its title."""
    return not {"women", *_YOUNG} & said.ages and bool(sizes := _sizes_of(title)) and max(sizes) < 5.5


# These come back every season under the same name
_EVERY_SEASON = frozenset({"boxlogo", "triferg", "logo", "box", "small", "classic", "arc", "tri", "ferg", "basic", "p", "script", "motion"})


def _newer(code: str, than: str) -> bool:
    """Nike counts its style codes up: 840606 (2015), CU1110 (2020), DZ5485 (2022), FV5029 (2025)."""
    ours, theirs = (re.match(r"[A-Z]*", c)[0] for c in (code, than))
    return ours > theirs


_EVERY_BAG = frozenset("waist shoulder duffle duffel tote backpack sling utility neck messenger camera side cross body crossbody field organizer pouch travel day leather cordura woven mesh skateboard skate deck board helmet sunglasses gloves belt wallet big large mini new".split())


def every_season(title: str) -> bool:
    """A piece that Supreme or Palace bring out again every season under the same name: a box logo hoodie of 2016 is worth another price, and so is
    a waist bag of 2018."""
    said = read(title)
    return bool(not said.shoes and said.makers and said.makers <= _WEEKLY_LABELS) and not {w for w in own_words(said) if not (said.kind in _GEAR and w.isdigit())} - (_EVERY_SEASON | _EVERY_BAG if said.kind in _GEAR else _EVERY_SEASON)


def _by_age(season: str) -> tuple[int, int]:
    """To put seasons in order: autumn comes after the summer of its year."""
    year = re.search(r"\d\d$", season)
    return int(year[0]) if year else 0, {"ss": 1, "fw": 2}.get(season[:2], 0)


def _in_the_shops(season: str, today: date) -> bool:
    """Is it the season that is sold now, or a later one? In January the winter of the year before."""
    year, half = _by_age(season)
    now = (today.year % 100 - (today.month == 1), 1 if 2 <= today.month <= 7 else 2)
    return year > now[0] or year == now[0] and half in (0, now[1], 2)


def _code_of(title: str) -> str:
    return next((style + colour for style, colour in read(title).codes if colour), "")


# Style numbers that Nike goes on giving new colours to: DM7866 is Travis Scott's Jordan 1 Low since 2022, CT8012 the Jordan 11 since 2019
_STYLES_IN_USE = frozenset("DM7866 DZ4137 DZ5485 BQ6817 DN3707 CT8012 CT8013 CT8529 CT8532 CZ0790 DD0587 DJ5982 DH6927 DD1391 DD1503 CW1590 CW2288 DV0788 DM0029 553558 553560 554724 554725 414571 487471 305381 AQ9129 AR0715 AH7860 CZ0775 CK9246 BQ4422 CU9307 DX2454 AV2187 DC0774 BQ6472".split())
_REISSUED = frozenset({"jordan1", "jordan2", "jordan3", "jordan4", "jordan5", "jordan6", "jordan7", "jordan8", "jordan9", "jordan10", "jordan11", "jordan12", "jordan13", "jordan14", "kobe4", "kobe5", "kobe6", "kobe8", "airmax95"})  # (whose old colours come back)
_WHEN_RE = re.compile(rf"{_SEASON_RE.pattern}|{_YEAR_RE.pattern}", re.IGNORECASE)


def _old_code(code: str) -> bool:
    """One of Nike's from before 2023, as far as a style number tells."""
    return re.fullmatch(r"\d{9}|[A-E][A-Z]\d{7}", code) is not None and code[:6] not in _STYLES_IN_USE


def _bare(title: str) -> str:
    """The title without its style code, its year and what it says of the condition."""
    for style, colour in read(title).codes:
        title = re.sub(rf"\b{re.escape(style)}(?:[-\s.]?{re.escape(colour)})?\b", " ", title, flags=re.IGNORECASE)
    return " ".join(_USED_RE.sub(" ", _WHEN_RE.sub(" ", title)).split())


def of_an_older_release(title: str, value: float, asked: float, counted: list, found: list, today: date | None = None) -> bool:
    """Do these sales belong to an earlier release of the same colour? "Air Jordan 4 Black Cat" of 2020 sells for £600; on the day it comes out
    again nobody has sold the new one yet, and the shop's post names no year. The same goes for what two labels make together every few winters.
    ``asked``: the shop's full price, ``counted``: the sales the value is from, ``found``: all that eBay gave, old, worn or not.

    It takes a sign of it: a sale of the same colour that names an earlier year or another style code. A high price alone is none."""
    said, today = read(title), today or date.today()
    together = _together(said.makers)
    if not said.shoes and not together:
        return False
    ours = {style + colour for style, colour in said.codes if colour}
    codes = {code for c in counted if (code := _code_of(c.title))}
    if ours & codes or any((season := read(c.title).season) and not _old(season, today) for c in counted):
        return False  # they name this very release
    again = said.shoes and not together and bool(said.models & _REISSUED)
    if said.shoes and (again or together or any(m.startswith(("dunk", "foamposite")) for m in said.models)) and not ours and codes and value >= asked and all(code.isdigit() and _old_code(code) for code in codes):
        return True  # 840606-192 is the White Cement of 2016, also where it sells for little more than the shop's old price
    if value < asked * 1.1:
        return False  # not even the shop's full price: nobody pays that little for one of years ago
    dear = value >= asked * 1.6
    if not dear and not again and not together:
        return False
    if again and not codes and value >= asked * 2 and _GOOD_NAMES.search(title):
        return True  # these come back every few years, a new pair does not sell for twice its price, and no sale says which one it is
    if dear and again and not ours and codes and all(_old_code(code) for code in codes):
        return True
    bare, young = _bare(title), bool(codes) and not any(map(_old_code, codes))
    for c in found:
        code, season = _code_of(c.title), read(c.title).season
        # ("2023" beside a style number of 2023 or later is the same shoe, in the shops again. Where it does not cost much more than in the
        # shop only a plain year or an old number is a sign)
        dated = season and _old(season, today) and not (said.shoes and _by_age(season)[0] >= 23 and (young or not dear))
        old = said.shoes and code and _old_code(code)
        # (one that went for twice as much says that these are *not* of its year)
        sign = dated or (old or said.shoes and code and dear if ours else again and old and not codes - {code}) and code not in ours
        if sign and value * 0.5 <= c.price_gbp <= value * 1.7 and not (said.shoes and _childs(said, c.title)) and same(bare, _bare(c.title), "", today):
            return True
    return False


def why_unsettled(title: str, sales: list) -> str:
    """Why sales enough do not say what this one is worth, for the notice."""
    if every_season(title):
        return "but the sales do not say which season they are of"
    codes = {code for c in sales if (code := _code_of(c.title))}
    if len(codes) > 1 or min(c.price_gbp for c in sales) * 1.67 >= max(c.price_gbp for c in sales):
        return "but those may be of another release" if read(title).shoes else "but those may be of an earlier season"
    return "too far apart to go by"


def considered(title: str, sales: list, today: date | None = None) -> list:
    """Which of the matching sales say what this one is worth, where the post leaves something open: ``sales`` have a title and a price_gbp.

    * a colour that came out more than once: the cheapest of the releases, never a mixture. The listings without a code may be of the dearer
      one, so they count only as far as they cost about the same;
    * Supreme's and Palace's yearly pieces: only sales that name this season, because the others may be ten years old;
    * shoes whose small and large sizes sell far above the usual ones: the usual ones (of a women's shoe the usual ones are the small);
    * a colour or a design that the post does not name: the cheaper half."""
    said, kept = read(title), list(sales)
    middle = lambda some: median(c.price_gbp for c in some)  # noqa: E731
    if said.shoes and not colour_unsaid(title):
        releases: dict[str, list] = {}
        ours, day = {style + colour for style, colour in said.codes if colour}, today or date.today()
        for c in kept:
            if code := _code_of(c.title):
                releases.setdefault(code, []).append(c)
        # "2026" instead of a style number. One alone beside a new number is the same release and says nothing more; two and two may be two releases
        if (dated := [c for c in kept if not _code_of(c.title) and (season := read(c.title).season) and not _old(season, day)]) and (min(len(dated), sum(len(some) for code, some in releases.items() if not _old_code(code))) > 1 or all(map(_old_code, releases))):
            releases["this year"] = dated
        most = max(releases.values(), key=len, default=[])
        usual = next((code for code, some in releases.items() if some is most), "")
        for code, some in list(releases.items()):
            # children's pairs, and the sellers did not say so; or one pair alone under a code older than the others'. A newer code is a new
            # release, and so may be what costs much less than half of the rest
            ids = {id(c) for c in some}
            rest = [c for c in kept if id(c) not in ids]
            childs = code not in ours and all(_childs(said, c.title) for c in some) and sum(not _childs(said, c.title) for c in rest) >= 2 and middle(some) >= middle(rest) * 0.4
            if childs or len(some) == 1 and len(most) >= 3 and "this year" not in (code, usual) and not _newer(code, usual):
                kept = rest
                del releases[code]
        if releases:
            cheapest = middle(min(releases.values(), key=middle))
            dearer = {id(c) for some in releases.values() if middle(some) > cheapest * 1.15 for c in some}
            coded = {id(c) for some in releases.values() for c in some}
            others = [c for c in kept if id(c) not in coded]
            # (a single pair with a code that went a little cheaper says nothing against the rest)
            if len(coded) > 1 or others and middle(others) > cheapest * (1.3 if "this year" in releases else 1.36 if said.models & _REISSUED and not any(map(_old_code, releases)) else 1.6):
                kept = [c for c in kept if id(c) not in dearer and (id(c) in coded or c.price_gbp <= cheapest * 1.3)]
    if every_season(title):
        seasons = {_by_age(season): season for c in kept if (season := read(c.title).season)}  # (an old one was no match at all)
        today = today or date.today()
        newest = said.season or (seasons[max(seasons)] if seasons and _in_the_shops(seasons[max(seasons)], today) else "")  # last winter's says nothing of the one in the shop now
        kept = [c for c in kept if newest and (season := read(c.title).season) and _same_season(newest, season, today)]
    if said.shoes:
        least, most = (3, 7) if "women" in said.ages or "men" not in said.ages and any(m.startswith("ugg") for m in said.models) else (7, 11.5)
        usual, others = ([c for c in kept if (sizes := _sizes_of(c.title)) and all(least <= n < most for n in sizes) == want] for want in (True, False))
        small = all(max(_sizes_of(c.title) or [most]) < least for c in others)  # then it is a women's or a children's shoe
        if len(usual) >= max(2, (len(usual) + len(others)) / 3 if small else 2) and len(others) >= 2 and middle(others) > middle(usual) * 1.25:
            kept = [c for c in kept if c not in others and c.price_gbp <= middle(usual) * 1.25]
    if loosely(title) and kept:
        half = sorted(c.price_gbp for c in kept)[: (len(kept) + 1) // 2]
        kept = [c for c in kept if c.price_gbp <= half[-1]]
    return kept


# What sellers write for a model, where it is not the name with a space before its number ("jordan4" is "jordan 4")
_SEARCHED = {"airforce1": "air force 1", "airmaxplus": "air max plus", "chuck70": "chuck 70", "chucktaylor": "all star", "sl72": "sl 72", "p6000": "p-6000", "stansmith": "stan smith", "oldskool": "old skool", "knuskool": "knu skool", "sk8hi": "sk8-hi",
             "moonshoe": "moon shoe", "total90": "total 90", "airdt": "air dt", "ultraboost": "ultraboost", "yeezyfoamrunner": "yeezy foam runner", "gt2160": "gt-2160", "mexico66": "mexico 66", "slipon": "slip-on", "speedcat": "speedcat", "responsecl": "response cl",
             "crocsecho": "crocs echo", "crocsmegacrush": "mega crush", "rxslide": "rx slide", "acspro": "acs pro", "speedcross": "speedcross", "runstar": "run star", "uggultramini": "ultra mini", "ae1": "ae 1", "v2k": "v2k", "nb740": "740", "timb6inch": "6 inch", "uggclassicshort": "classic short", "uggclassictall": "classic tall", "rsx": "rs-x", "clubc": "club c", "pumpfury": "pump fury", "triples": "triple s", "airship": "air ship", "jumpmanjack": "jumpman jack", "hotstep": "hot step", "hotstep2": "hot step 2"}


def _model_words(model: str) -> list[str]:
    if model in _SEARCHED:
        return _SEARCHED[model].split()
    if m := re.fullmatch(r"nb(\d+)v(\d?)", model):
        return [f"{m[1]}v{m[2]}" if m[2] else m[1]]
    if m := re.match(r"(?:nb|docs|ugg)(.+)", model):
        return [m[1]]
    if m := re.fullmatch(r"yeezy(\d+|slides?|qntm)(v\d|mnvn)?", model):
        return ["yeezy", m[1]]
    if m := re.fullmatch(r"(hoka|cloud|wave|mercurial|progrid|adistar|gazelle|runstar|foamposite|airtrainer|mexico66|oldskool|sl72|crocsecho|nmd|nike)(?=[a-z\d])([a-z]*)(\d*)", model):
        before = {"hoka": "", "nike": "", "mexico66": "mexico 66", "oldskool": "old skool", "sl72": "sl 72", "crocsecho": "crocs echo", "airtrainer": "air trainer", "runstar": "run star", "cloud": "", "progrid": "progrid"}.get(m[1], m[1])
        joined = f"cloud{m[2]}" if m[1] == "cloud" else {"gtcut": "gt cut", "giannisfreak": "giannis freak", "humanrace": "human race"}.get(m[2], m[2])
        return f"{before} {joined}{'' if m[1] == 'nmd' else ' '}{m[3]}".split()
    if m := re.fullmatch(r"(shox|gel|xt)([a-z]+?)(iii|v|\d*)", model):
        return [w for w in ((m[1], m[2] + m[3]) if len(m[2]) == 1 else m.groups()) if w]  # "shox r4", "gel lyte iii", "xt whisper"
    if m := re.fullmatch(r"adizero(evo)?(sl|\d)", model):  # the £450 "Adios Pro Evo 3" is not the £220 "Adios Pro 3"
        return ["adizero", *([m[1]] if m[1] else []), m[2]]
    if m := re.fullmatch(r"airmax(\w+)", model):
        return ["air", "max", m[1]]
    return [w for w in re.split(r"(?<=[a-z])(?=\d)", model) if w]


# What stands for a kind in a listing's title. Where sellers have several words for one ("tee", "t-shirt"), none is asked for
_KIND_WORDS = {"tee": "", "ziphood": "zip", "longsleeve": "long sleeve", "trackjacket": "track jacket", "trackpants": "track", "snowpants": "snow", "glasses": "", "crew": "", "knit": "", "shell": "jacket", "coat": "", "trousers": "", "hoodie": "", "puffer": "", "top": "", "scrubs": "", "swim": "", "dress": ""}


def _told_apart(number: str, title: str) -> bool:
    """Is this the 6 of "Puma Ultra 6 Pro"? Not the one of "Sizes 6 to 12", "3 Pairs", "3/4 sleeve" or "VL Court 3.0"."""
    return number.isdigit() and re.search(rf"(?<!\bsize)(?<!\bsizes)(?<!\bof)(?<!\buk)(?<!\beu)(?<=[a-z])\s{number}\s+(?!to\b|x\b|pairs?\b|packs?\b|pcs\b|pieces?\b|colou?rs?\b|years?\b|for\b)[a-z]", title, re.IGNORECASE) is not None


def search_words(title: str, limit: int = 7, by_name: bool = False) -> str:
    """What to look for on eBay, where every word has to be in the listing's title. A name of its own ("Coals", "Travis Scott") finds the most,
    since only about half the sellers write the style code; that code comes first where the title has no such name. ``by_name``: the other of the two."""
    said = read(title)
    own = [w for w in said.names if (w not in _DESCRIBES or w == "neck" and said.kind == "bag") and w not in _CUTS and (len(w) > 1 or _told_apart(w, title))]
    if by_name and not said.codes:
        own = own[:2]  # the wider of the two: every seller writes the first words of a name
    if said.codes and by_name == bool(said.models and own or len(said.makers - _SHOE_MAKERS) > (not said.shoes)):
        style, colour = next(((s, c) for s, c in said.codes if c), said.codes[0])
        return " ".join(w for w in (style.lower(), colour.lower()) if w)
    spelt = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", _plain(title).lower())
    named = said.makers if "virgil abloh" not in said.makers or "virgil" in spelt else said.makers - {"virgil abloh"} | {"off white"}  # one label under two names
    makers = [w for m in sorted(named, key=lambda m: (m in _SHOE_MAKERS, m not in _HOT_LABELS, m)) if not (said.models and m in _SHOE_MAKERS and (own or said.colours or len(said.makers) > 1) and m != "ugg") for w in m.split()]
    words = [*makers, *(w for model in sorted(said.models) for w in _model_words(model)), *(["sb"] if "sb" in said.versions else []), *(["protro"] if "protro" in said.versions else []), *(h for h in sorted(said.heights) if h in spelt or not any(_PLAIN_HEIGHTS.get(m) == h for m in said.models)),
             *(["box", "logo"] if "boxlogo" in own else []), *(["tri", "ferg"] if "triferg" in own else []),
             *(next((s for s in spelt if s == w or s.rstrip("s") == w or w in _BAG_TYPES and _BAG_TYPES[w].fullmatch(s)), w) for w in own if w not in ("boxlogo", "triferg"))]
    if said.models & _RETROS and (named := _GOOD_NAMES.search(_plain(title).lower())):  # "White Cement" is not the black one
        words = [*(w for w in words if w not in named[0]), *(w for w in re.findall(r"[a-z0-9]+", named[0]) if w not in ("n", "and"))]  # Lost & Found
    if not own or said.kind == "bag" and not set(own) - set(_BAG_TYPES):
        words += [next((s for s in spelt if _COLOUR_OF.get(s) == c), c) for c in said.colours[:2]]
    kind = "shirt" if said.kind == "jersey" and "jersey" not in spelt else "goggles" if said.kind == "glasses" and "goggles" in spelt else said.kind
    words += _KIND_WORDS.get(kind, kind).split() if kind and not (kind == "bag" and {"backpack", "duffle", "tote", "pouch"} & {*own}) else []
    return " ".join([*dict.fromkeys(words)][:limit])


def key(title: str) -> str:
    """One name for the product however the title is written, or "" when it does not say which one it is."""
    if not kind_of(title) or not names_one(title):
        return ""
    said = read(title)
    young = "".join(sorted(said.ages & _YOUNG))
    if style := next((s + c for s, c in said.codes if c), ""):
        return f"wear:{style.lower()}"
    return "wear:" + " ".join(sorted({*said.makers, *said.models, *said.heights, *said.versions, *([said.kind] if said.kind else []), *([young] if young else []),
                                     *(w for w in said.names if w not in _DESCRIBES)})) + (" " + "/".join(said.colours) if said.colours else "")


# ---- worth a search? ---------------------------------------------------------------------------------------------
# From StockX, GOAT and eBay UK figures of July to December 2026, read on 27 Dec. Of 3,538 releases 59.5% last sold below the shop's
# price, so an ordinary shoe or garment gets no search: only a name whose goods usually sell above it, or a price far enough below.
_ARTISTS = frozenset({"travis scott", "virgil abloh", "off white", "corteiz", "palace", "supreme", "patta", "jjjjound", "joe freshgoods", "aime leon dore", "fragment", "union", "concepts", "sacai", "nigel sylvester", "a few good kids", "tekken", "one piece", "costco", "jarritos",
                      "powerpuff girls", "wales bonner", "caitlin clark", "drake", "nocta", "bape", "stussy", "denim tears", "awake", "kith", "cactus plant flea market", "satoshi nakamoto", "undefeated", "clot", "ambush", "slam jam", "salehe bembury", "action bronson", "cecilie bahnsen", "kiko kostadinov",
                      "bad bunny", "pharrell", "stone island", "marvel", "star wars", "pokemon", "rockstar", "well off forever", "lil yachty", "tiffany", "wasted youth", "free the youth", "verdy", "martine rose", "solefly", "lorenzog", "ducks of a feather", "doernbecher", "social status", "a ma maniere", "bodega", "atmos", "parra", "born x raised", "feature", "syna world"})
# Models that have sold above the shop's price in many colours. Not in all: the Kobe 6 "Coals", the most ordered shoe of Christmas 2026, went for
# less than Nike asked three days later. So this opens a search and says "people look for", never that it pays
_HOT_MODELS = frozenset({"kobe4", "kobe5", "kobe6", "kobe8", "mind002", "cryoshot", "shoxr419", "jellyfish"})
_LOOKED_FOR, _SCARCE_COLOUR, _SB_DUNK = "a model many people look for", "a scarce colour of its model", "a named SB Dunk"
_VANS_PREMIUM, _OLD_COLOUR = "Vans' premium line", "one of the old colours"
# Scarce colours of a model whose common ones are mostly to be had: Nike Mind 001 Blackened Blue (about £208), Speed Red (£157) and Team Red (£168; these two undated)
_HOT_CODES = frozenset({("HQ4307", "400"), ("HQ4307", "101"), ("HQ4307", "601")})
# These have done so in some old colours: black, cement, bred. Not always: the Jordan 4 Bred and the Jordan 11 Space Jam of 2026 went for no more than they cost.
# The names are what a title can say of that
_RETROS = frozenset({"jordan1", "jordan3", "jordan4", "jordan5", "jordan11"})
_LOST_FOUND = r"lost\s*(?:&|and|\+|['‘’`]?\s?n\s?['‘’`]?)?\s*found"
_GOOD_NAMES = re.compile(r"\b(?:black[\s-]+cat|white[\s-]+cement|black[\s-]+cement|bred|wolf\s+grey|space\s+jam|concord|gamma\s+blue|" + _LOST_FOUND + r"|chicago|shattered\s+backboard|metallic|military\s+(?:black|blue)|fire\s+red|cool\s+grey|royal|shadow|infrared|legend\s+blue|cherry|jubilee|gratitude|playoffs?|bin\s+23)\b", re.IGNORECASE)
# Clothes: a name whose own goods sell above it, and names that do only with a partner
_HOT_LABELS = frozenset({"palace", "supreme", "sp5der", "corteiz", "chrome hearts", "denim tears"})
_WITH_A_PARTNER = frozenset({"the north face", "stussy", "bape", "kith", "aime leon dore", "carhartt", "nike", "jordan", "adidas", "stone island", "patta", "cactus plant flea market", "arcteryx", "new balance", "nocta", "syna world", "represent", "fear of god", "oakley", "umbro", "levis", "champion",
                             "undercover", "human made", "needles", "awake", "comme des garcons", "converse", "vans", "salomon", "asics", "timberland", "new era", "moncler", "burberry", "our legacy", "broken planet", "trapstar"})
# Whose shoes are gone within minutes. (Everybody else on the lists above gets a price check and nothing more)
_QUEUED_FOR = frozenset({"travis scott", "virgil abloh", "off white", "jjjjound", "nigel sylvester", "aime leon dore", "fragment", "union", "sacai", "cpfm", "a ma maniere", "bape", "kith", "nocta", "lil yachty"})
# The user, 29 Dec 2026: "only be showing hyped sneaker drops not every drop". So /drops and the notices take a shoe by its name only when that kind sold
# above the shop's price in the figures of the second half of 2026: Kobe 4 to 6 (nearly every colour), named SB Dunks and Vans' premium line (7 or 8 in 10), these
# names, and the old Jordan colours below. Not the Mind 002, the CryoShot, Sp5der's boots, SoleFly, CLOT or a partner nobody knows: no such figures
_HYPED_NAMES = _QUEUED_FOR | (_HOT_LABELS - {"sp5der"}) | {"free the youth"}
_HYPED_WITH: dict[str, frozenset[str]] = {
    "tekken": frozenset({"nike"}),
    "one piece": frozenset({"nike"}),
    "patta": frozenset({"nike"}),
    "satoshi nakamoto": frozenset({"nike", "vans"}),
    "cecilie bahnsen": frozenset({"asics"}),
}  # and not on a pair of Crocs
_HYPED_MODELS = frozenset({"kobe4", "kobe5", "kobe6"})
_HYPED_COLOURS = re.compile(rf"\b(?:black[\s-]+cat|white[\s-]+cement|wolf[\s-]+grey|gamma[\s-]+blue|concord|{_LOST_FOUND}|chicago|shattered\s+backboard|black[\s-]+metallic|bin\s+23)\b", re.IGNORECASE)  # (the Space Jam and the Bred of 2026 left nothing)
_ITS_PRICE_RE = re.compile(r"[-–(]?\s*£\s?\d[\d,]*(?:\.\d\d)?\s*\)?")
_ADULTS_TOO_RE = re.compile(r"\b(?:men'?s|adults?'?)\b(?=.*\b(?:gs|ps|td|kids?'?)\b)|\b(?:gs|ps|td|kids?'?)\b(?=.*\b(?:men'?s|adults?'?)\b)", re.IGNORECASE)
_THE_COLOUR_RE = re.compile(r"off white\s+(?!(?:x|&|and|/)\s|virgil|c/o)(?!.*\s(?:x|&|/)\s)", re.IGNORECASE)  # "Off White New Balance 530": the label writes a hyphen, or an "x"
_A_GARMENT_RE = re.compile(r"\b(?:jerseys?|t-?shirts?|shirts?|tees?|hoodies?|hoody|jackets?|sweatshirts?|crewnecks?|tracksuits?|(?:track|sweat)?\s?pants|joggers|shorts)\b", re.IGNORECASE)  # "Stussy x Nike Total 90 Jersey"
_SHOP_BEHIND_RE = re.compile(r"\s\|\s*(?:jd(?:\s+sports)?|size\?|offspring|office|schuh|flatspot|route\s+one|skatehut|footasylum|foot\s*locker|end\.?|sns|bstn|slam\s+city(?:\s+skates)?|costco)(?:\s+uk)?\s*$", re.IGNORECASE)
_LEAGUES = frozenset({"marvel", "star wars", "pokemon", "new era", "mitchell ness", "market", "size", "bmw", "hanes"})  # a licence or a cap maker is no partner by itself
_LICENCES = _LEAGUES | {"one piece", "tekken", "lord of the rings", "powerpuff girls", "costco", "jarritos"}  # "One Piece Starter Deck Ace": no garment without a maker
# What Supreme and Palace sell near the shop's price: fees eat it, unless a partner's name is on it
_BASICS = frozenset({"socks", "boxers", "tee", "longsleeve", "belt", "wallet", "gloves", "scarf"})
# What a cut price is measured against. A half-price Samba or Ultraboost is worth half price; a half-price Arc'teryx shell is not
_KEEPS = {
    0.40: frozenset({"supreme", "palace", "corteiz", "bape", "denim tears", "aime leon dore", "arcteryx", "stone island", "moncler", "canada goose", "chrome hearts", "patagonia", "moose knuckles", "mackage"}),
    0.50: frozenset({"cp company", "the north face", "carhartt", "barbour", "ugg", "birkenstock", "nocta", "kith", "stussy", "gucci", "prada", "louis vuitton", "dior", "burberry", "balenciaga", "givenchy", "versace", "saint laurent", "bottega", "margiela", "rick owens", "acne", "ami", "vivienne westwood",
                     "palm angels", "casablanca", "golden goose", "alexander mcqueen", "our legacy", "belstaff", "parajumpers", "gentle monster", "oakley", "ralph lauren", "lululemon", "maison mihara", "miu miu", "fendi", "hermes", "loro piana", "valentino", "christian louboutin", "jimmy choo"}),
    0.65: frozenset({"nike", "jordan", "new balance", "asics", "salomon", "adidas", "yeezy", "represent", "trapstar", "fear of god", "syna world", "dr martens", "timberland", "on", "hoka", "clarks", "vans", "converse"}),
}
# Whose shoes keep little, and are worth a look all the same when they are nearly given away: "Puma Ultra 6 Pro football boots £12, was £130"
_NEARLY_FREE, _KEEPS_LITTLE = 0.85, frozenset({"puma", "reebok", "mizuno", "saucony", "under armour"})
# Their winter coats keep the most of all: a North Face Nuptse at £170 instead of £315 sells for £265
_WARM = frozenset({"puffer", "fleece", "jacket", "coat", "shell"})
_WARM_NAMES = _KEEPS[0.40] | {"the north face", "carhartt", "barbour", "cp company", "parajumpers", "belstaff"}
# Shoes whose colours keep a price near the shop's: a third off is already a profit
_KEEPS_MODELS = _RETROS | _HOT_MODELS | {"hydro11", "jordan2", "jordan6", "jordan7", "jordan8", "jordan9", "jordan10", "jordan12", "jordan13", "jordan14", "jordan17", "nb990v3", "nb990v4", "nb991v1", "nb991v2", "nb992v", "nb993v", "foamposite", "foampositeone", "foampositepro", "jellyfish", "mind001", "uggtasman", "uggtazz", "uggultramini"}
_WORN_ALL_YEAR = frozenset({"airmaxplus", "airmaxplus3", "airmaxplusdrift", "airmax95", "airmaxdn", "airmaxdn8"})  # asked for in Britain in any colour
_TECH_FLEECE_RE = re.compile(r"\btech\s+fleece\b", re.IGNORECASE)
_PLAIN_WORTH = frozenset({"hoodie", "ziphood", "jersey", "puffer", "bomber", "tracksuit", "trackjacket"})
CUT_SAVES = 25.0
ORDINARY_CLOTHES = 0.75  # Nike's and adidas's own T-shirts, tights and match shirts make a third of the shop's old price
MANY_BUY = 12  # orders in the checkout logs within two days: more than a shop's usual day for one shoe


bought: Callable[[str], int] = lambda title: 0  # orders of this shoe or garment in two days: services/demand.py puts itself here

_PARTNER_RE = re.compile(r"^\W*(?P<first>[^|:(]{3,40}?)\s+x\s+(?:nike(?:\s?craft|\s+sb)?|air\s+jordan|jordan|adidas|new\s+balance|asics|vans|otw|converse|salomon|puma|reebok|saucony|crocs|timberland|birkenstock|clarks|ugg|hoka|mizuno|diadora)\b"
                         r"|\b(?:nike(?:\s?craft|\s+sb)?|jordan|adidas(?:\s+originals)?|new\s+balance|asics|vans|converse|salomon|puma|saucony|crocs|timberland|clarks|ugg|hoka|mizuno)\s+x\s+(?P<second>[a-z][\w.&' ]{2,30}?)(?=\s+(?:air|sb|dunk|gel|old|chuck|era|xt|classic|samba|gazelle|superstar|campus|spezial|sl|moon|mars|shox|foamposite|cortez|blazer|vomero|zoom|p-?6000|sk8|knu|slip|authentic|suede|speedcat|club|ultra|tasman|\d)|\s*[-|'(,]|$)", re.IGNORECASE)
_NO_PARTNER = re.compile(r"\b(?:\d+|retro|og|restock|live|new|play|nfl|nba|mlb|f\.?c\.?|psg|paris\s+saint|lego|disney|arsenal|liverpool|chelsea|manchester|man\s+u\w*|juventus|real\s+madrid|barcelona|celtic|inter|ajax|bayern)\b", re.IGNORECASE)  # (their shoes are left over at half price)
_X_SPLIT_RE = re.compile(r"\s+x\s+", re.IGNORECASE)


def _strip_partner_tail(name: str) -> str:
    """Trim trailing colour/shade/benign words from a partner named after the shoe ("Stranger Things Phantom" -> "Stranger Things")."""
    words = name.split()
    while len(words) > 1 and (
        (w := words[-1].lower()) in _COLOUR_OF or w in _SHADES or w in _BENIGN or w in _DESCRIBES
    ):
        words.pop()
    return " ".join(words)


def _unknown_partner(title: str, said: Worn) -> str:
    """"LorenzOG x Nike Air Max 95", "Undefeated x Air Max 95", "Nike Dunk Low x Stranger Things": a partner on no list is a partner all the same."""
    if "football" in said.versions:
        return ""  # "adidas X Crazyfast FG", "Nike Tiempo Legend X Elite FG": X is the boot's line/number
    plain = _plain(title)
    m = _PARTNER_RE.search(plain)
    name = (m["first"] or m["second"] or "").strip(" -'\"") if m else ""
    if not name and said.shoes and _X_SPLIT_RE.search(plain):
        left, right = _X_SPLIT_RE.split(plain, 1)
        left_r, right_r = read(left), read(right)
        left_is_shoe = bool(left_r.makers & _SHOE_MAKERS or left_r.models)
        right_is_shoe = bool(right_r.makers & _SHOE_MAKERS or right_r.models)
        if right_is_shoe and not left_is_shoe:
            cand = re.split(r"[|:(]", left)[-1].strip(" -'\"")
            if 3 <= len(cand) <= 40:
                name = cand
        elif left_is_shoe and not right_is_shoe:
            cand = re.split(r"[-|'(,]", right)[0].strip(" -'\"")
            cand = _strip_partner_tail(cand)
            if 3 <= len(cand) <= 40:
                name = cand
    return "" if not name or name.lower() in {"kobe", "kobe bryant"} or _NO_PARTNER.search(name) or all(w in _BENIGN or w in _DESCRIBES or w in _COLOUR_OF or w in _SHADES for w in name.lower().split()) or read(name).makers & (_SHOE_MAKERS | _LEAGUES) else name


_WRITTEN = {"bape": "BAPE", "jjjjound": "JJJJound", "asics": "ASICS", "ugg": "UGG", "kaws": "KAWS", "nocta": "NOCTA", "bmw": "BMW", "crtz": "Corteiz", "sp5der": "Sp5der", "cp company": "CP Company", "kith": "Kith", "ami": "AMI", "cdg": "CDG",
            "lorenzog": "LorenzOG", "a few good kids": "A Few Good Kids", "mschf": "MSCHF"}


def _named(makers) -> str:
    """"Palace and Oakley": the label people queue for first."""
    names = [_WRITTEN.get(m, m.title() if m.islower() else m) for m in sorted(makers, key=lambda m: (m in _SHOE_MAKERS, m not in _HOT_LABELS, m))]
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def _labels(title: str, said: Worn) -> frozenset[str]:
    return said.makers - {"virgil abloh"} if _THE_COLOUR_RE.match(_plain(title)) else said.makers


def is_collaboration(title: str) -> bool:
    """A drop that two names made together, one of them a label people queue for: "Palace x Oakley", "Travis Scott x Jordan"."""
    said = read(title)
    if said.ages & _YOUNG:
        return False
    if said.shoes or not said.kind:
        return bool(_labels(title, said) & (_HOT_LABELS | _QUEUED_FOR)) and not (said.shoes and said.makers & _HOT_LABELS == {"sp5der"})
    return bool(said.makers & (_HOT_LABELS | _QUEUED_FOR)) and len(said.makers - _LEAGUES) >= 2


def is_hyped(title: str) -> bool:
    """A shoe people queue for, by its name alone. All others are shown only when many order them or eBay says that they pay."""
    title = _ITS_PRICE_RE.sub(" ", _plain(title))
    if _ADULTS_TOO_RE.search(title):  # "(men's, GS, PS and TD)": one draw for all sizes
        for young in _YOUNG:
            title = _AGES[young].sub(" ", title)
    said = read(title)
    if said.ages & _YOUNG or not edge(title, buyers=0):
        return False
    why = _by_itself(title)
    return bool(_labels(title, said) & _HYPED_NAMES or said.models & _HYPED_MODELS) or any(name in said.makers and bool(makers & said.makers) for name, makers in _HYPED_WITH.items()) or why in (_SCARCE_COLOUR, _SB_DUNK, _VANS_PREMIUM) or why == _OLD_COLOUR and bool(_HYPED_COLOURS.search(title))


def is_ordinary_shoe(title: str) -> bool:
    return kind_of(title) == SNEAKERS and not _A_GARMENT_RE.search(title) and not is_hyped(title)


_SIZE_BEHIND_RE = re.compile(r"\s*[-/|,(]\s*(?:(?:size|sz)\s*)?(?:uk|us|eu)?\s*(?:\d{1,2}(?:\.5)?|x{0,3}[sl]|m|small|medium|large)\s*\)?\s*$", re.IGNORECASE)


def without_size(title: str) -> str:
    """"Travis Scott x Air Jordan 1 Low - UK 6": a post for each size is one shoe. And a name said twice is said once: SNKRS writes
    "Shox R4 x Corteiz | Nike Shox R4 x Corteiz | Men's Shoes"."""
    parts = [p.strip() for p in (title or "").split(" | ")]
    parts = [p for i, p in enumerate(parts) if not any(j != i and f" {p.lower()} " in f" {other.lower()} " and (p.lower() != other.lower() or j < i) for j, other in enumerate(parts))]
    said = " | ".join(parts)
    return _SIZE_BEHIND_RE.sub("", said).strip() or (title or "")


def described(title: str) -> str:
    """What a title says in this module's own words, and nothing else of it: a checkout log may have a member's name in the middle."""
    said = read(title)
    style = next((f"{s}-{c}" for s, c in said.codes if c), "")  # (without its colour, "JD1995" may as well be a member and "M14 5TQ" an address)
    words = " ".join(w for w in (_named(said.makers).replace(" and ", " x ") if said.makers else "", *(w.upper() if len(w) < 3 else w.title() for m in sorted(said.models) for w in _model_words(m)), *(h.title() for h in sorted(said.heights)),
                                said.kind.title(), "/".join(c.title() for c in said.colours), style) if w)
    return re.sub(r"\b(\w+)( \1\b)+", r"\1", words)  # "Jordan Jordan 4"


def collection(title: str) -> str:
    """What one drop is called however many pieces it has: the names that made it, and for shoes the model."""
    said = read(title)
    return " ".join([*sorted(said.makers), *(sorted(said.models) if said.shoes and not said.makers - _SHOE_MAKERS else [])])


# What two labels also make together, and which is neither a shoe nor a garment
_THINGS_RE = _rx(r"balls?|footballs?|basketballs?|bikes?|bicycles?|umbrellas?|wristbands?|headbands?|sweatbands?|tapes?|keyboards?|speakers?|chairs?|stools?|clocks?|skis?|sleds?|racquets?|rackets?|gloves?|shin\s?(?:pads?|guards?)|tents?|yoga\s+mats?|dumb\s?bells?|sets?|packs?|bundles?|collections?|drops?|capsules?|range|lineup|look\s?books?|week|apparel|clothing")


def _together(makers: Iterable[str]) -> bool:
    """Two names on one thing that people queue for."""
    makers = set(makers)
    partners = makers & (_HOT_LABELS | _WITH_A_PARTNER | _ARTISTS) - _LEAGUES - ({"nike", "jordan"} if {"nike", "jordan"} <= makers else set())
    return len(partners) >= 2 or bool(makers & (_HOT_LABELS | {"kith", "bape", "nocta"})) and len(makers - {"hanes", "new era"}) >= 2


def _by_itself(title: str) -> str:
    """The same for a shoe, whoever made it with its maker: its model, its line or its colour."""
    title = _SHOP_BEHIND_RE.sub("", title)
    said = read(title)
    if said.models & _HOT_MODELS and "football" not in said.versions:
        return _LOOKED_FOR
    if _HOT_CODES.intersection(said.codes):
        return _SCARCE_COLOUR
    if "dunk" in said.models and "sb" in said.versions and (said.makers - _SHOE_MAKERS - _LEAGUES or any(w not in _DESCRIBES for w in said.names)):
        return _SB_DUNK
    if any(m.startswith("oldskool") for m in said.models) and re.search(r"\b(?:lx|premium|otw)\b.*\b36\b|\b36\b.*\b(?:lx|premium|otw)\b", title, re.IGNORECASE):
        return _VANS_PREMIUM
    if said.models & _RETROS and "low" not in said.heights and "mid" not in said.heights and _GOOD_NAMES.search(title) and not re.search(r"\bhydro\b", title, re.IGNORECASE):  # (the slides of that number)
        return _OLD_COLOUR
    return ""


def is_half_price_retro_jordan(title: str, price: float | None = None, was: float | None = None) -> bool:
    """Adult Retro Jordans at under half their usual UK shop price (e.g. Jordan 3 Retro OG at £68.40)."""
    if not title or not price or price <= 0 or not_the_thing(title) or _SALE_RE.search(title):
        return False
    if kind_of(title) != SNEAKERS or re.search(r"\bhydro\b", title, re.IGNORECASE):
        return False
    said = read(title)
    if said.ages & _YOUNG:
        return False
    is_retro = bool(said.models & _RETROS) or (
        bool(re.search(r"\bretro\b", title, re.IGNORECASE)) and any(m.startswith("jordan") for m in said.models)
    )
    if not is_retro:
        return False
    if was and was > 0:
        return price < was * 0.5 + 0.005
    # Usual UK retail for adult Retro Jordans is ~£175-£200 (low/mid ~£120-£135).
    cap = 60.0 if ("low" in said.heights or "mid" in said.heights) else 95.0
    return price <= cap


def edge(title: str, price: float | None = None, was: float | None = None, buyers: int | None = None) -> str:
    """Why this shoe or garment may sell for more than it costs, or "" when it is an ordinary one. It decides whether to look, never what it is worth.

    ``buyers``: how many orders the checkout logs of the last two days have for it (``bought``). It is free and early, but no sign of a profit:
    of the shoes ordered most from 22 to 28 Dec 2026 nearly all lost money after fees. It opens a search, nothing more."""
    kind = kind_of(title)
    if not kind or not_the_thing(title) or _SALE_RE.search(title):
        return ""
    said, buyers = read(title), bought(title) if buyers is None else buyers
    if buyers >= MANY_BUY:
        return f"{buyers} orders in two days"
    young = bool(said.ages & _YOUNG)
    if price and was and was - price >= CUT_SAVES:
        cut = 1 - price / was
        if any(cut >= (least if least < 0.6 or kind == SNEAKERS else ORDINARY_CLOTHES) and said.makers & makers for least, makers in _KEEPS.items() if not (young and least > 0.6)) or (not young and (cut >= 0.33 and said.models & _KEEPS_MODELS or cut >= 0.35 and said.kind in _WARM and said.makers & _WARM_NAMES or cut >= 0.40 and said.models & _WORN_ALL_YEAR or cut >= 0.5 and _TECH_FLEECE_RE.search(title))):
            return f"{round(cut * 100)}% off a name that keeps its price"
        if kind == SNEAKERS and not young and cut >= _NEARLY_FREE and said.makers & _KEEPS_LITTLE:
            return f"{round(cut * 100)}% off the shop's old price"
    if kind == SNEAKERS and not young and is_half_price_retro_jordan(title, price, was):
        return "adult Retro Jordan under half usual shop price"
    if young and not said.models & {"kobe6", "kobe5", "kobe4"}:
        return ""  # children's pairs sell a third lower
    if kind == SNEAKERS:
        if partner := next(iter(sorted((said.makers & _ARTISTS) - (_LEAGUES - {"marvel", "star wars", "pokemon"}))), ""):
            return f"made with {_named([partner])}"
        if partner := next(iter(sorted(said.makers - _SHOE_MAKERS - _LEAGUES)), "") if re.search(r"\sx\s", _plain(title), re.IGNORECASE) else "":
            return f"made with {_named([partner])}"
        if not ("adidas" in said.makers and "football" in said.versions) and (partner := _unknown_partner(title, said)):  # "adidas X Crazyfast FG" is a boot of theirs
            return f"made with {_named([partner])}"
        return _by_itself(title)
    if _together(said.makers):
        return f"made by {_named(said.makers)}"
    if said.makers & _WEEKLY_LABELS and not ("boxlogo" in said.names or said.kind in _PLAIN_WORTH or said.kind in _GEAR):
        return ""  # its joggers, caps and plain coats sell below the shop's price
    if said.makers & _HOT_LABELS and (said.kind not in _BASICS or said.kind in _GEAR or "boxlogo" in said.names):
        return f"{_named(said.makers & _HOT_LABELS)} often sells above the shop's price"
    return ""
