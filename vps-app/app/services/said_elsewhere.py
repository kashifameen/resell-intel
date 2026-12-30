"""What a post says about its product outside the title: "Size: 50ml", "Format: Paperback", "Tester, plain white box", "/paperback/" in the link.

In the resell lanes that one word is the price, and the sold prices are looked for with the title alone (services/edition_guard.py). So it is
put behind the title. Where it contradicts the title ("100ml", and "Size: 50ml") nobody knows what is sold, and no price is right.
What the word would only repeat stays out of it: every sale would have to say it too ("Platform: PS5" of a headset, "Size: 40cm" of a toy that
comes in one size).
"""

from __future__ import annotations

import re
from typing import Iterable

from app.services import card_games
from app.services.card_box import is_card_product, kind_of_box, not_a_box
from app.services.edition_guard import _COLOURS, _CONSOLES, _HARDWARE_RE, _PLATFORMS, _plain, _size, _sizes_ml, lanes_of, read
from app.services.lanes import BOOK, FRAGRANCE, GAME, JELLYCAT, NO_DOWNLOAD_FROM, POPMART, VINYL, is_worn, other_goods
from app.services.monitor_embed import _TITLE_RE, first_shop_url, read_monitor_post
from app.services.same_item import MEMORY_GB, has_one_storage, storages


def _rx(words: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?:{words})(?!\w)")


# "**Size**: 50ml", and what stands on the lines below it when a monitor lists several
_FIELD_RE = re.compile(r"^[^\w\n]*(?:(?:product|available|in[\s-]?stock|selected)\s+)?(size|variant|variation|option|type|format|binding|style|edition|version|platform|console|"
                       r"volume|capacity|storage)(?:s|\(s\))?(?!\w)[*_ ]*:[*_ ]*(.+(?:\n(?![^\n:]{1,40}:|\[embed).+)*)", re.IGNORECASE | re.MULTILINE)
_EMBED_RE = re.compile(r"^\[Embed \d+\]$", re.MULTILINE)
_LABELLED_RE = re.compile(r"^[^\n:]{1,40}:(?!//)")  # "Price: £12"
_SPOKEN_RE = re.compile(r"^[^\w\n]*(?:description|footer|condition|notes?|details?|info|about)[*_ ]*:", re.IGNORECASE)  # its value is said in words
_BINDINGS = (("Hardback", _rx(r"hard\s?-?\s?(?:back|cover)")), ("Paperback", _rx(r"paper\s?-?\s?back|mass\s+market")))
_FORMATS = (("CD", _rx(r"cds?|compact\s+discs?")), ("Vinyl LP", _rx(r"vinyl|(?:\d\s?x?\s?)?lps?")), ("Cassette", _rx(r"cassettes?")), ("Blu-ray", _rx(r"blu\s?-?\s?ray")),
            ("4K", _rx(r"4k(?:\s+(?:ultra\s*hd|uhd))?|uhd|ultra\s+hd")), ("DVD", _rx(r"dvds?")))
_FORMS = (("Figure", _rx(r"figures?|figurines?")), ("Plush", _rx(r"plush|vinyl\s+face|pendants?|key\s?chains?")))
_HOW_MANY = (("Single Box", _rx(r"single(?:\s+(?:blind\s+)?box)?|(?:1|one)\s+(?:blind\s+)?box|random")), ("Whole Set", _rx(
    r"(?:whole|full|complete)\s+set|set\s+of\s+\d+|(?:whole|full|sealed)\s+(?:case|box|display)")))
_JELLY_SIZES = tuple((name.title(), _rx(words)) for name, words in (("really big", r"really\s+big"), ("huge", "huge"), ("large", "large"), ("medium", "medium"), ("small", "small"), ("tiny", "tiny")))
_TESTER_RE = _rx(r"testers?(?!\s+(?:\w+\s+)?included|\s+(?:vials?|samples?|cards?|strips?))|unboxed|(?:no|without(?:\s+an?|\s+the)?)\s+(?:cap|lid|(?:outer\s+|retail\s+)?box)|plain\s+(?:white\s+)?box")
_WHITE_BOX_RE = _rx(r"white\s+box")  # in a sentence that may be Creed's own box
_REFILL_RE, _GIFT_SET_RE = _rx(r"refills?"), _rx(r"gift\s?-?\s?sets?|coffret")
_NO_DISC_RE = _rx(r"code\s+in\s+(?:an?\s+|the\s+)?box|no\s+(?:physical\s+)?(?:game\s+)?(?:disc|cartridge)|download\s+code\s+only")
_CODE_RE, _KEY_CARD_RE = _rx(r"(?:download|digital)\s+(?:deluxe|code|download|edition|copy|version)|download"), _rx(r"game\s?-?\s?key\s?-?\s?cards?")
_PACK_RE, _BOX_RE = re.compile(r"^\W*(?:single\s+|1\s?x?\s+)?(?:[a-z]+\s+){0,2}packs?\W*$"), _rx(r"box(?:es)?|cases?|display")
_CM_RE = re.compile(r"^\W*(\d{1,3}(?:\.\d)?)\s?cm\W*$")
_HEIGHTS_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d)?)\s?(?:(cms?\b)|(?:\"|”|in(?:ch(?:es)?)?\b))")
_COOKWARE_RE = _rx(r"casseroles?|cocottes?|(?:sauce|frying|fry|saute|grill)?\s?pans?|(?:stock|cooking)?\s?pots?|dutch\s+oven|woks?|skillets?|roasters?|tagines?|dish(?:es)?|griddles?|mirrors?|rugs?|clocks?")
_ANOTHER_ONE_RE = re.compile(r"\b(?:also|other|available\s+(?:in|as)|both|or)\b")  # "Also available in paperback" is not this one
# "This is the 128GB model". A size that a sentence only mentions is as a rule the other one: "The 256GB version is £289"
_THIS_STORAGE_RE = re.compile(r"(?<!\w)(?:this|it)(?:\s+is|'s)\s+(?:only\s+)?(?:for\s+)?(?:the|an?)\s+(\d{1,4}\s?(?:gb|tb))(?=\s+(?:model|version|variant|one|edition)\b)")
# What a "Platform" is only what it fits: beside _HARDWARE_RE, whose words are safe in the name of a game
_GEAR_RE = _rx(r"elite\s+series|joystick|rechargeable|rog\s+(?:xbox\s+)?ally|wireless|wired|bluetooth|steel\s?series|razer|turtle\s+beach|logitech|thrustmaster|hyper\s?x|corsair|seagate|sandisk|samsung|lexar|heat\s?sink|expansion\s+cards?|western\s+digital|wd(?:_black)?|crucial|kingston|nacon|scuf|"
               r"8bitdo|power\s?a|hori|astro\s+a\d0|sennheiser|jbl|pulse\s+(?:elite|explore|3d)|racing\s+(?:seat|cockpit|pedals?)|pedals?|remote\s+player|disc\s+drive|console\s+covers?|"
               r"(?:ps|play\s?station)\s?5\s+(?:slim|pro|disc|digital|\+)|series\s+[xs]\s+(?:1tb|2tb|512gb|digital|console)|[a-z]{1,3}\d{3,}\w*")
_DENIED_RE = re.compile(r"\b(?:not?|never|isn'?t|aren'?t|nor|than|instead\s+of)\s+(?:(?:an?|the|any|just|as|from|with|of|sold|this|is|it's)\s+){0,3}$")
# "Includes a free 1.7ml tester": the tester is the extra. Nothing else may stand between, as in "with code SAVE10 - tester" or "free delivery on this tester",
# and nothing it belongs to behind it ("comes with tester packaging")
_EXTRA_TESTER_RE = re.compile(r"(?:(?<!\w)(?:incl(?:ud\w+)?|with|plus|free|bonus)|(?:[+&]|(?<!\w)and)(?=(?:\s+an?)?\s+(?:free|sample|mini|\d)))(?:\s+(?:an?|its|free|bonus|small|mini|sample|\d(?:\.\d)?\s?ml))*\s+testers?"
                              r"(?=\W*$|\s*[^\w\s]|\s+(?:so|to|for|and|as|too|worth)\b)|(?<![\w.])\d(?:\.\d)?\s?ml\s+testers?(?!\w)")
# Shops that sell nothing but downloads, as deal sites write them. (The My Nintendo Store and direct.playstation.com sell boxes)
_DOWNLOAD_SHOPS = r"(?:sony\s+)?(?:play\s?station|ps)\s+(?:network|(?:network\s+)?store|psn)|psn(?:\s+store)?|(?:nintendo\s+)?(?:switch\s+(?:2\s+)?)?e-?shop|(?:microsoft\s+|xbox\s+){1,2}store|cd\s?keys|loaded|eneba|kinguin|g2a|gamivo|" \
                  r"driffle|k4g|gamesplanet|gmg|ms\s+store|epic\s+games(?:\s+store)?|gog(?:\.com)?|battle\.net|ubisoft\s+(?:store|connect)|instant[\s-]?gaming|(?:humble|fanatical|green\s?man\s?gaming|steam)(?:\s+(?:store|bundle))?"
_SHOP_FIELD_RE = re.compile(r"^[^\w\n]*(?:retailer|shop|store|merchant|(?:web)?site|seller|sold\s+by)[*_ ]*:[^\w\n]*([^\n]+)$", re.IGNORECASE | re.MULTILINE)
_DOWNLOAD_SHOP_RE = re.compile(rf"(?:www\.|the\s+)?(?:official\s+)?(?:(?:{_DOWNLOAD_SHOPS}|store\.playstation)(?!\w)|(?:xbox|microsoft)(?:\.com)?(?:\s+(?:live|marketplace|games\s+store|uk))?$)", re.IGNORECASE)
_AT_A_DOWNLOAD_SHOP_RE = re.compile(rf"(?:@|\b(?:at|from|via|on))\s*(?:the\s+)?(?:{_DOWNLOAD_SHOPS})\W*$", re.IGNORECASE)
_DOWNLOAD_LINK_RE = re.compile(r"^https?://(?:(?:[\w-]+\.)*(?:store\.playstation|cdkeys|loaded|eneba|kinguin|g2a|gamivo|instant-gaming|humblebundle|fanatical|greenmangaming|steampowered)\.com/|"
                               r"(?:www\.)?nintendo\.com/.*/games/|(?:www\.)?(?:xbox|microsoft)\.com/.*/(?:games/)?store/)", re.IGNORECASE)
_BOX_LINK_RE = re.compile(r"^https?://(?:[\w-]+\.)*(?:direct\.playstation\.com|store\.nintendo\.co\.uk|(?:amazon|argos|game|currys|smythstoys|thegamecollection|johnlewis|very)\.(?:co\.uk|com|net))/", re.IGNORECASE)
# What the post says in words. "This is a digital code" and "digital code only" settle it. "Digital download from Loaded", "eShop download code emailed" do when nothing in the post is a disc,
# and not when they name another offer's price ("Digital version on PSN is £69.99"), nor for what comes with a box or could be bought instead
_A_DOWNLOAD = r"(?:(?:nintendo\s+)?(?:switch\s+(?:2\s+)?)?e-?shop|psn|digital)\s+(?:(?:download\s+)?codes?|copy|version|download|game|edition)\b"
_THIS_IS_DIGITAL_RE = re.compile(rf"(?<!\bif )\b(?:it|this)(?:\s+is|'s)\s+(?:only\s+)?(?:an?\s+|the\s+)?{_A_DOWNLOAD}")
_ONLY_DIGITAL_RE = re.compile(r"\bdigital\s+(?:codes?|copy|versions?|downloads?|games?)\s+only\b|^\W*(?:an?\s+)?(?:digital|download)\s+only\b")
_DIGITAL_RE = re.compile(rf"^\W*(?:[\d.]+\s+)?(?:an?\s+)?(?:digital|download)\s+(?:codes?|copy|version|download)\b(?:\W*$|\s*[,.(]|\W+not\b|\s+(?:e-?mailed|sent|delivered)\b|\s+for\s+£|(?<=code)\s+from\b|"
                         rf"\s+(?:from|via|at|on)\s+(?:the\s+)?(?:{_DOWNLOAD_SHOPS}))|\be-?shop\s+(?:download\s+)?code\b|^\W*(?:[\d.]+\s+)?(?:nintendo\s+)?(?:switch\s+(?:2\s+)?)?e-?shop\s+download\b")
_NOT_ONLY_RE = re.compile(r"\b(?:also|or|incl\w*|with|plus|free|bonus|dlc|upgrades?|soundtrack|artbook|art\s+book|season\s+pass|extras?|cheaper|dearer|more)\b")
_A_DISC_RE = re.compile(r"\b(?:physical(?!\s+(?:copies|versions|editions|games)\b)|cartridge|game\s?card|disc(?!\s+(?:and|or|drives?|edition|consoles?|ps5)\b|\s*[&/]))\b"
                        r"(?!.*\b(?:sold\s+out|out\s+of\s+stock|unavailable|more|dearer|gone|elsewhere)\b)")
_NO_DISC_AT_ALL_RE = re.compile(r"\b(?:not?|nothing|never|nor|without|rather|instead|than|if)\b|n't\b")
_CLAUSE_RE = re.compile(r"\s-\s|[,;:(]|\b(?:but|while|whereas|though)\b")
_PRICE_RE = re.compile(r"(\b(?:was|rrp|rrp\s+of|save|saving|worth|from|usually|normally|than)\s+)?£\s?(\d+(?:\.\d\d)?)(\s+(?:off|less|cheaper|saving|under|below|rrp)\b)?")
# An ordinary shop's code, in its own words: "Key lands in your inbox", "redeem it on the eShop". Only where nothing in the post speaks of a box, and not the code for an extra or a discount
_SENT_RE = re.compile(
    r"\b(?:(?:steam|gog|psn|xbox\s+live|e-?shop|digital)\s+(?:one|version|edition|copy|licen[cs]e)|(?:steam|gog|psn|play\s?station|xbox(?:\s+live)?|microsoft|nintendo|e-?shop|digital|download|redeem|activation)\s+"
    r"(?:(?:download|redeem|redemption|store)\s+)?(?:keys?(?!\s*-?\s*cards?)|codes?|vouchers?|pins?|tokens?)|e-(?:keys?|codes?|vouchers?|delivery)|"
    r"(?:keys?|codes?|vouchers?|pin|copy|sent|deliver(?:y|ed)|arrives?|comes?)\b.{0,50}\b(?:e-?mail(?:ed|s)?|inbox|electronically)|e-?mail(?:s|ed)?\b.{0,40}\b(?:keys?|codes?|vouchers?|pin)|"
    r"(?:codes?|keys?)\s+for\s+the\s+(?:xbox|microsoft|play\s?station|ps)\s+store|activates?\s+(?:on|in|via)\s+steam|steam\s+activation|"
    r"(?:codes?|keys?|downloads?)\b.{0,25}\b(?:on|from|in|into)\s+(?:the\s+)?(?:e-?shop|psn|steam|(?:ps|play\s?station|microsoft|xbox)\s+store)|(?:codes?|keys?)\b.{0,20}\b(?:not?|rather\s+than)\s+an?\s+(?:disc|cart(?:ridge)?|case|box)|"
    r"(?:codes?|keys?)\b.{0,30}\bgames\s+(?:and|&)\s+software\s+library|"
    r"redeem(?:ed|s)?\b.{0,40}\b(?:e-?shop|psn|(?:ps|play\s?station|microsoft|xbox)\s+store|steam|console|account|switch))\b")
_AN_EXTRA_RE = re.compile(r"\b(?:bonus|dlc|expansions?|pass|upgrades?|soundtrack|costumes?|skins?|points?|xp|outfits?|suits?|armou?r|add-?ons?|in-game|items?|inside|insert|slip|leaflet|tucked|also|as\s+well|free|incl\w*|with\s+an?|"
                          r"off|newsletter|sign\s?-?\s?up|discount|at\s+(?:the\s+)?(?:checkout|basket)|in\s+(?:the\s+)?basket|promo\w*|students?|cheaper|dearer)\b|%")
_A_BOX_RE = re.compile(r"\b(?:discs?(?![\s-]*(?:less|free|drives?)\b)|cart(?:ridge)?s?|(?:game|key)[\s-]?cards?|boxed|(?:its|the|a)\s+(?:proper\s+)?box|sealed|steel\s?book|(?<!in )(?<!any )cases?|blu-?ray|dvds?|physical|"
                       r"royal\s+mail|evri|dpd|postage|posted|post|dispatch\w*|shipped|parcel|click\s*(?:&|and|n)\s*collect|collect(?:ion)?|in\s?-?stores?|shelf)\b")
_NOT_HERE_RE = re.compile(r"\b(?:not?|nothing|nobody|none|nowt|never|nor|without|rather|instead|than|if|(?:is|do|does|ca|wo|are)nt)\b|n't\b")
_ONLY_IN_A_BOX_RE = re.compile(r"\bcollector'?s\s+edition\b|\bsteel\s?book\b")  # a "digital code" in the text of one is an extra. (A download shop's own is a download)
_CONSOLE_NAMES = {"ps5": "PS5", "ps4": "PS4", "switch 2": "Switch 2", "switch": "Nintendo Switch", "xbox": "Xbox"}
CONSOLES = frozenset(_CONSOLE_NAMES.values())
DOWNLOAD = "Digital Download"  # nobody can sell it on, and lanes.never_worth says so for nothing
# All that ``full_title`` puts behind a title, but for "Whole Set" and "Single Box": one page sells both of those
_FACTS = r"(\d+(?:\.\d+)?(?:ml|cm|GB|TB)|" + "|".join(sorted(map(re.escape, [
    *(name for name, _ in (*_BINDINGS, *_FORMATS, *_FORMS, *_JELLY_SIZES)), *_CONSOLE_NAMES.values(), "Bookplate", "Tester", "Refill", "Gift Set", "Digital Edition",
    "Game-Key Card", "Code in Box", DOWNLOAD]), key=len, reverse=True)) + ")"
_TOLD_RE, _A_FACT_RE = re.compile(rf"(?<!\s)\s+(?:Nintendo (?=Switch 2$))?{_FACTS}$"), re.compile(rf"(?<!\w)(?:{_FACTS}|disc)(?!\w)", re.IGNORECASE)


def split_told(title: str) -> tuple[str, frozenset[str]]:
    """("Google Pixel 10 Pro", {"256GB"}): the title without what ``full_title`` may have put behind it. For whoever compares it with that of
    a post that did not say so."""
    told = set()
    while found := _TOLD_RE.search(title):
        title = title[:found.start()]
        told.add(found[1])
    return title, frozenset(told)


def names_a_fact(title: str) -> bool:
    """Does a title name anything of the kind itself, wherever it stands? Then what another title says of it may be the other one."""
    return bool(_A_FACT_RE.search(title))


def _in_link(title: str, url: str) -> str:
    """The part of the link that names the product, as words; not a section of the shop ("/jellycat-small-gifts/p12345")."""
    path = re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url or "")).lower()
    words = set(re.findall(r"[a-z]{4,}", _plain(title))) - {"jellycat", "mart", "warhammer", "parfum"}
    parts = (re.sub(r"[-_+.]|%20", " ", part) for part in reversed(path.split("/")) if part)
    return next((part for part in parts if len(words & set(part.split())) >= min(2, len(words)) > 0), "")


def _says(rx: re.Pattern, text: str) -> bool:
    """Is it said, and not denied? "Full retail box, not a tester"."""
    return any(not _DENIED_RE.search(text[:m.start()]) for m in rx.finditer(text))


def _told(facts: Iterable[tuple[str, re.Pattern]], *sources: str) -> set[str]:
    """What the first of these places that says anything says."""
    facts = tuple(facts)
    return next((found for text in sources if (found := {name for name, rx in facts if _says(rx, text)})), set())


def _this_embed(title: str, text: str) -> str:
    """The embed with the title and the message above it, not what a second product's embed says."""
    parts = _EMBED_RE.split(text or "")
    named = [part for part in parts[1:] if _TITLE_RE.search(part)]
    if not named:
        return (text or "")[:4000]
    return (f"{parts[0].strip()[:1000]}\n\n{named[0]}" if len(named) == 1 else named[0])[:4000]


def _sentences(text: str) -> list[str]:
    """What the post says in words, wherever it stands: every paragraph of the description, the message above it, the footer."""
    lines = (_SPOKEN_RE.sub("", line) if _SPOKEN_RE.match(line) else "" if _LABELLED_RE.match(line) else line for line in text.split("\n"))
    return [said for line in lines for part in re.split(r"(?<=[.!?;])\s+", re.sub(r"https?://\S+", " ", line)) if (said := _plain(part))]


def _sold_as_a_download(title: str, text: str, url: str, sentences: list[str]) -> bool:
    """A game from a shop that has only downloads, by its name or its link, or that the post itself calls nothing else."""
    post = read_monitor_post(text, [])
    price = post.price if post else None
    # the name at the front counts, whatever stands around it: "`CDKeys` ✅", "Loaded (formerly CDKeys)", but not "GAME (Xbox)"
    shops = [] if _BOX_LINK_RE.match(url or "") else [re.sub(r"\W+$", "", re.split(r"[(|]|\bvia\b", re.sub(r"^\W+", "", re.sub(r"[®™\s\u200b]+", " ", field)))[0]) for field in _SHOP_FIELD_RE.findall(text)]
    if not (any(map(_DOWNLOAD_SHOP_RE.match, shops)) or _DOWNLOAD_LINK_RE.match(url or "") or _AT_A_DOWNLOAD_SHOP_RE.search(title)
            or not _ONLY_IN_A_BOX_RE.search(_plain(title)) and _called_a_download(sentences, price)):
        return False
    return not (price and price >= NO_DOWNLOAD_FROM)


def _called_a_download(sentences: list[str], price: float | None) -> bool:
    sentences = [re.sub(r"\b(\d+)\s+quid\b", r"£\1", said) for said in sentences]

    def clause(said: str, at: int, to: int) -> tuple[int, int]:
        cuts = [m.span() for m in _CLAUSE_RE.finditer(said)]
        return max((b for _, b in cuts if b <= at), default=0), min((a for a, _ in cuts if a >= to), default=len(said))

    def of_this_post(said: str, at: int, to: int, disc: bool = False) -> bool:
        """Not when that part of the sentence gives a price and the post's own is nowhere in the sentence (for a disc: not in that part): "Digital copy on PSN is £69.99"."""
        begin, end = clause(said, at, to)
        asked = [{float(n) for before, n, behind in _PRICE_RE.findall(part) if not before and not behind} for part in (said, said[begin:end])]
        return not price or price in asked[1 if disc else 0] or not asked[1]

    def a_box(rx: re.Pattern, none: re.Pattern) -> bool:
        return any(not none.search(said[:m.start()]) and of_this_post(said, *m.span(), disc=True) for said in sentences for m in rx.finditer(said))

    only = [said for said in sentences if not _NOT_ONLY_RE.search(said)]
    if any(_says(_THIS_IS_DIGITAL_RE, said[:m.end()]) and not _NOT_ONLY_RE.search(said, *clause(said, *m.span())) for said in sentences for m in _THIS_IS_DIGITAL_RE.finditer(said)) \
            or any(_says(_ONLY_DIGITAL_RE, said[:m.end()]) and of_this_post(said, *m.span()) for said in only for m in _ONLY_DIGITAL_RE.finditer(said)):
        return True
    if not a_box(_A_DISC_RE, _NO_DISC_AT_ALL_RE) and any(not _DENIED_RE.search(said[:m.start()]) and of_this_post(said, *m.span()) for said in only for m in _DIGITAL_RE.finditer(said)):
        return True
    return any(not _NOT_HERE_RE.search(said[clause(said, *m.span())[0]:m.start()]) and of_this_post(said, *m.span()) for said in sentences if not _AN_EXTRA_RE.search(said) for m in _SENT_RE.finditer(said)) \
        and not a_box(_A_BOX_RE, _NOT_HERE_RE)


def _gear(own: str) -> bool:
    """A console or something for it, no game: its "Platform" is only what it fits, and a "Digital" one has no disc drive."""
    return bool(_HARDWARE_RE.search(own) or _GEAR_RE.search(own)) or not set(re.findall(r"[a-z0-9]+", own)) - _CONSOLES - _COLOURS - {"edition", "standard", "new", "the"}


# Topps' own shop and its draws leave the kind of box out: "2026 Topps Star Wars Masterwork", £455, is what everybody else sells as "... Hobby Box"
_TOPPS_SHOP_RE = re.compile(r"^https?://(?:(?:[\w-]+\.)*topps\.com/(?!(?:[\w-]+/)*pages/)|fanatics\w*\.runfair\.com/)", re.IGNORECASE)  # (/pages/ tells of a release still to come)
_NO_BOX_RE = _rx(r"sets?|packs?|tins?|binders?|albums?|kits?|(?<!museum )collections?|season\s+review|cards?|now|prints?|posters?|art|autograph\w*|signed|relics?|sheets?|figures?|plaques?|frames?|cases?|bundles?|advent|calendars?|club(?! competitions)|membership|subscription|tickets?|vouchers?")
HOBBY_BOX, HOBBY_BOX_FROM = " - Hobby Box", 100.0  # £; Topps UK's cheaper ones are value, mega and hanger boxes, and say so


def _a_hobby_box(title: str, text: str, url: str) -> bool:
    if not (is_card_product(title) and _TOPPS_SHOP_RE.match(url or "")) or kind_of_box(f"{title} {' '.join(value for _, value in _FIELD_RE.findall(text))}") \
            or not_a_box(title) or _NO_BOX_RE.search(_plain(title).replace("stadium club", " ")):
        return False
    post = read_monitor_post(text, [])
    return bool(post and post.price and post.price >= HOBBY_BOX_FROM)


def full_title(title: str, text: str, url: str = "") -> str:
    """The title with what the post says elsewhere behind it, or "" when the post contradicts itself."""
    title = title or ""
    if not title or is_worn(title):
        return title  # (streetwear.titled() put the style code behind it when the post came in)
    url = url or first_shop_url(text)
    text = _this_embed(title, text)
    if _a_hobby_box(title, text, url):
        return title + HOBBY_BOX
    raw = [(label.lower(), value) for label, value in _FIELD_RE.findall(text)]
    fields = [(label, _plain(value)) for label, value in raw]
    picked = re.findall(r"[?&](?:variant|size|option)=([^&#]*[a-z][^&#]*)", url, re.IGNORECASE)  # "?variant=50ml"; a shop's own number says nothing
    said = " | ".join([value for label, value in fields if label not in ("platform", "console")] + [_plain(re.sub(r"[-_+]|%20", " ", one)) for one in picked])
    link, which, own = _in_link(title, url), lanes_of(title), _plain(title)
    more: list[str] = []

    def agrees(told: set[str], mine: set[str]) -> bool:
        """False when the two differ. One value that the title leaves out is added to it; several are the shop's whole choice."""
        if len(told) == 1 and not mine:
            more.extend(told)
        return not (len(told) == 1 and mine and not told & mine)

    if (is_card_product(title) or card_games.is_card_game(title)) and _BOX_RE.search(own) and "pack" not in own:
        picked = [_plain(one) for label, value in raw if label in ("size", "variant", "variation", "option") for one in re.split(r"[|,;/\n]", value) if one.strip()]
        if len(picked) == 1 and _PACK_RE.search(picked[0]):
            return ""  # "Hobby Box", and "Variant: Hobby Pack". ("Type: Booster Packs" is where the shop keeps it)
    sentences, gear = _sentences(text), _gear(own)
    about = " | ".join(sentences)
    only_a_code = not gear and not re.search(r"\b(?:code|download|digital)\b", own) and (
        _says(_NO_DISC_RE, f"{said} | {about} | {link}") or _says(_CODE_RE, " | ".join([said, *(value for _, value in fields)]))
        or "bundle" not in own and any(_only_digital(value) for _, value in fields))
    download = not gear and not re.search(r"\b(?:code|download|digital|physical)\b", own) and _sold_as_a_download(title, text, url, sentences)
    if other_goods(title):
        game = _platforms(" ".join([own, *(value for label, value in fields if label in ("platform", "console"))])) and not is_card_product(title)
        return f"{title} {DOWNLOAD if download else 'Code in Box'}" if game and (download or only_a_code) else title  # "Pokemon Violet (Nintendo Switch)"
    if not agrees(_told(_BINDINGS, said, "paperback" if "/paperback/" in url.lower() else "hardback" if "/hardback/" in url.lower() else link,
                        " | ".join(s for s in sentences if not _ANOTHER_ONE_RE.search(s)) if BOOK in which else ""), _told(_BINDINGS, own)):
        return ""
    if BOOK in which and re.search(r"\bsigned\b", own) and "bookplate" not in own and re.search(r"\bbook\s?plate", f"{said} {about}"):
        more.append("Bookplate")
    if FRAGRANCE in which:
        sizes = {f[3:] for f in read(title, which).said if f.startswith("ml:")}
        told = next((found for place in (said, link) if (found := {str(n) for n in _sizes_ml(place)})), set())
        if len(told) == 1 and sizes and not told & sizes:
            return ""
        if len(told) == 1 and not sizes:
            more.append(f"{told.pop()}ml")
        for name, rx, places in (("Tester", _TESTER_RE, _EXTRA_TESTER_RE.sub(" ", f"{said} | {about} | {link}")), ("Tester", _WHITE_BOX_RE, f"{said} | {link}"), ("Refill", _REFILL_RE, f"{said} | {link}"),
                                 ("Gift Set", _GIFT_SET_RE, f"{said} | {link}")):
            if _says(rx, places) and not rx.search(own):
                more.append(name)
    if not which & {GAME, BOOK, POPMART, FRAGRANCE, JELLYCAT}:
        told, mine = _told(_FORMATS, " | ".join(value for label, value in fields if label == "format" or VINYL in which), link if VINYL in which else ""), _told(_FORMATS, own)
        if told == {"4K"} and "Blu-ray" in mine or told == {"Blu-ray"} and "4K" in mine:  # a 4K disc is a Blu-ray too
            more.extend(told - {"Blu-ray"} - mine)
        elif not agrees(told, mine):
            return ""
    if not gear and not which & {BOOK, VINYL, JELLYCAT, POPMART, FRAGRANCE}:
        platforms, mine = {name for label, value in fields if label in ("platform", "console") for name in _platforms(value)}, _platforms(own)
        if not (platforms == {"Nintendo Switch"} and "Switch 2" in mine) and not agrees(platforms, mine):  # ("Switch 2 Edition" of a Switch game)
            return ""
    if GAME in which and gear:
        # a PS5 without a disc drive costs less, and an Xbox Series S never has one
        if re.search(r"(?:ps|play\s?station)\s?5\b", own) and not re.search(r"\b(?:digital|disc|portal|controller|headset|earbuds|dualsense|drive|covers?)\b", own) \
                and any(re.fullmatch(r"\W*(?:all\s?-?\s?)?digital(?:\s+(?:edition|version|console))?\W*", value) for label, value in fields if label not in ("platform", "console")):
            more.append("Digital Edition")
    elif GAME in which or not gear and (GAME in lanes_of(" ".join([title, *more])) or download and re.search(r"\bpc\b", own)):  # (the console may stand in a field only)
        if _says(_KEY_CARD_RE, f"{said} | {about} | {link}") and not _KEY_CARD_RE.search(own):
            more.append("Game-Key Card")
        elif download or only_a_code:
            more.append(DOWNLOAD if download else "Code in Box")
    if POPMART in which:
        e = read(title, which)
        if not agrees(_told(_HOW_MANY, said), {"Whole Set"} & {f.title() for f in e.said} | ({"Single Box"} if "one box" in e.said else set())):
            return ""
        if not e.said & {"one box", "whole set"} and not {"Single Box", "Whole Set"} & set(more) and re.search(r"\bblind\s+box\b", said):
            more.append("Blind Box")
        if not agrees(_told(_FORMS, said, link), {f.title() for f in e.of("form")}):
            return ""
    if JELLYCAT in which and not agrees(_told(_JELLY_SIZES, said, link), {_size(read(title, which)).title()} - {""}):
        return ""
    if (not which or which == {GAME} and gear) and ((mine := storages(own)) or not has_one_storage(own)):
        told = storages(" ".join(value for label, value in fields if label not in ("platform", "console"))) or storages(" ".join(_THIS_STORAGE_RE.findall(about)))
        if told and mine and (max(told) > MEMORY_GB) != (max(mine) > MEMORY_GB):  # one of the two is its memory
            told, mine = (told, set()) if max(told) > MEMORY_GB else (set(), mine)
        if not agrees(*({f"{n // 1000}TB" if n >= 1000 else f"{n}GB" for n in named} for named in (told, mine))):
            return ""  # the 128GB phone has not the price of the 256GB one
    if not which and (cm := told_height(title, text)) and _COOKWARE_RE.search(own):
        more.append(f"{cm:g}cm")  # a casserole of 18cm or 28cm
    return " ".join([title, *dict.fromkeys(more)])


def told_title(text: str) -> str:
    """``full_title`` of a whole post. "" when it has no title, or contradicts it."""
    found = _TITLE_RE.search(text or "")
    return full_title(found.group(1).strip(), text) if found else ""


def contradicts_itself(text: str) -> bool:
    """"Whole Set" in the title, and "Variant: Single Box" below it: whatever its sales are of, no price is the post's."""
    return bool(_TITLE_RE.search(text or "")) and not told_title(text)


def told_height(title: str, text: str) -> float:
    """"Size: 40cm" of a post whose title gives no size: 40.0, else 0. Most sellers leave it out, so it is not asked of a sale (``other_height``)."""
    if _HEIGHTS_RE.search(_plain(title)):
        return 0.0
    cm = {float(m[1]) for label, value in _FIELD_RE.findall(_this_embed(title, text)) if label.lower() == "size" and (m := _CM_RE.search(_plain(value)))}
    return cm.pop() if len(cm) == 1 else 0.0


_MM_RE = re.compile(r"(?<![\d.-])(\d{2})\s?mm\b", re.IGNORECASE)


def in_mm(title: str) -> frozenset[str]:
    """The sizes in millimetres that a title names: {"51"}."""
    return frozenset(_MM_RE.findall(title or ""))


def told_mm(title: str, text: str) -> frozenset[str]:
    """"Size: 51mm" of a post whose title gives none, as shops with a size picker write a watch. Nothing when it lists several."""
    said = frozenset().union(*(in_mm(value) for _, value in _FIELD_RE.findall(_this_embed(title, text)))) if text and not in_mm(title) else frozenset()
    return said if len(said) == 1 else frozenset()


def other_height(cm: float, title: str) -> bool:
    """Does this title name a size, and not the one the post gave? Within an inch it is the same."""
    named = [float(n) * (1 if metric else 2.54) for n, metric in _HEIGHTS_RE.findall(_plain(title))]
    return bool(cm and named) and all(abs(n - cm) > 2.6 for n in named)


def _only_digital(text: str) -> bool:
    """"Digital", "Nintendo Switch (Digital)": a download, whatever the field is called. Not "Physical / Digital"."""
    for _, rx in _PLATFORMS:
        text = rx.sub(" ", text)
    return bool(re.fullmatch(r"\W*(?:digital|(?:psn|e-?shop|steam)\W+(?:digital|(?:download\s+)?(?:codes?|keys?)|download))\W*", text))


def _platforms(text: str) -> set[str]:
    """The consoles a text names, as a title writes them."""
    found = set()
    for name, rx in _PLATFORMS:
        if name in _CONSOLE_NAMES and rx.search(text):
            text = rx.sub(" ", text)
            found.add(_CONSOLE_NAMES[name])
    return found
