"""Is something the user bought the product of this deal? Asked of an order e-mail's item and of a line of the ledger.

A yes copies the deal's value and set number onto the purchase, so a name that is only alike must be a no: "Millennium Falcon
Building Set" is a £135 LEGO set, and the 75192 of the same name sells for £690.
"""

from __future__ import annotations

import re

from app.schemas import SoldCompItem
from app.services.lego import is_accessory, is_lego_set, number_in, number_in_post
from app.services.product_key import _GENERIC, _LONE_LETTER_RE, comparable, not_comparable, product_key
from app.services.same_item import _anc, _stem, _tokens, _unknown, adds_something, core, is_same_item, norm, other_version

_CONSOLE = r"(?:(?:sony\s+|microsoft\s+|nintendo\s+)?(?:playstation\s?5|ps\s?5|xbox\s+series\s+[xs]|switch\s?2|switch))"
_CONSOLE_SAYS = r"(?:console|slim|pro|digital|disc|edition|oled|lite|825\s?gb|[12]\s?tb|512\s?gb|256\s?gb|black|white|carbon|[-–,()\s])"
_JUST_A_CONSOLE_RE = re.compile(rf"\s*{_CONSOLE}\b{_CONSOLE_SAYS}{{0,40}}", re.IGNORECASE)
# "Switch 2 + Mario Kart World", "Switch 2 Console Mario Kart World Bundle". Without either word it is the game: "Switch 2 Mario Kart World"
_WITH_A_GAME_RE = re.compile(rf"\s*{_CONSOLE}\b{_CONSOLE_SAYS}{{0,40}}(?:(?:\+|&|\band\b|\bwith\b).{{3,120}}|\bbundle\b.{{0,120}}|[^+&]{{3,120}}\bbundle)\W*", re.IGNORECASE)
_PS5_SIZE_RE = re.compile(r"\b(?:825\s?gb|[12]\s?tb)\b", re.IGNORECASE)
# What kind of thing it is, which a short name leaves out: "Ninja Creami" for "Ninja CREAMi Ice Cream Maker"
_WHAT_IT_IS = {"ice", "cream", "hair", "tooth", "door", "bell", "doorbell", "robot", "floor", "carpet", "stand", "multi", "styler", "zone", "dual", "digital",
               "pressure", "washer", "running", "bean", "cup", "room", "fan", "glass"}
_ANOTHER_ONE = {"active", "touch", "pet", "kid", "gift"}  # sellers' everyday words, and versions: "Garmin Lily 2 Active", "Sage Oracle Touch"
_ONLY_A_KIND_RE = re.compile(r"\bvirtual\s+pet\b|\bkid'?s?'?\s+(?=audio\s+player\b)", re.IGNORECASE)  # "Tamagotchi Uni Virtual Pet"
# What one name may say and the other not: what kind of thing it is, who makes it, how it is bought. Nothing that can also be a version
# ("Oracle Touch", "Ally X Xbox", "Impact Driver", "Hand Mixer", "My Passport SSD", "46mm Stainless Steel")
_PLAIN_WORDS = {_stem(w) for w in """
    cordless wireless bluetooth electric rechargeable portable vacuum cleaner hoover coffee espresso machine maker kettle toaster blender fryer board game videogame video
    smartwatch watch fitness tracker headphone earphone earbud bud speaker smartphone phone mobile handset tablet ereader reader console handheld gaming shaver razor
    toothbrush trimmer hairdryer dryer straightener multi styler drone doorbell security bulb puzzle jigsaw doll plush soft toy playset vinyl record album lp building brick
    gps waterproof external hard hdd drive storage by
    noise cancelling canceling cancellation true truly tws brushless bareunit black genuine original official licensed uk unwanted unused the for
    sony samsung apple microsoft nintendo playstation lg panasonic philips phillips bosch dyson shark ninja amazon google huawei xiaomi honor
    asus acer dell hp lenovo msi razer logitech corsair steelseries bose jbl sennheiser beats anker garmin fitbit gopro dji canon nikon fujifilm
    makita dewalt milwaukee ryobi stanley delonghi sage breville tefal kenwood kitchenaid smeg nespresso krups lavazza braun remington ghd
    mattel hasbro funko bandai namco sega capcom konami ubisoft activision atlus bethesda rockstar warner bros ravensburger asmodee vtech playmobil tomy
    nvidia amd valve steam topp panini""".split()}
_A_DRIVE = {"nvme", "ssd"}  # said or not, it is the same drive, but for those that are sold with a disk in them too
_A_DISK_RE = re.compile(r"\b(?:passport|elements|expansion|backup|game\s+drive|one\s+touch|hdd|hard)\b", re.IGNORECASE)
_COMES_WITH_RE = re.compile(r"\b(?:with|for|plus|and)\b|[+&]", re.IGNORECASE)
_A_CAMERA_RE = re.compile(r"\b(?:gopro|insta360|osmo|eos|instax|lumix)\b", re.IGNORECASE)
_A_CONSOLE_RE = re.compile(r"\b(?:switch|ps\s?[45]|playstation|xbox|steam\s+deck)\b", re.IGNORECASE)  # "Nintendo Switch 2 Camera" is a thing to go with it
_M2_RE = re.compile(r"\bm\.2\b", re.IGNORECASE)


def _same_words(title: str) -> str:
    return " ".join(title.lower().split())


def _lego(title: str, sku: str, theirs: str, url: str, their_sku: str) -> bool:
    """By set number and nothing else. The purchase has to say it itself."""
    number = number_in(title, f"lego {sku}" if sku else "")
    other = number_in_post(f"Title: {theirs}", [url] if url else []) or number_in(f"lego {their_sku}" if their_sku else "")
    return bool(number) and number == other and is_accessory(f"LEGO {title}") == is_accessory(theirs) and not not_comparable(title)


def _is_one(title: str, other: str) -> bool:
    """Asked both ways round. One way only, "Watch GPS" would take the price of "Watch GPS + Cellular"."""
    return all(is_same_item(a, SoldCompItem(title=b, price_gbp=1)) for a, b in ((title, other), (other, title)))


def _only_described(title: str, other: str) -> bool:
    """The same name, and one of the two adds what kind of thing it is or who makes it: "Dyson V15 Detect Absolute Cordless Vacuum
    Cleaner". Any other word, or "with", "for" and "+", may be another product."""
    title, other = _M2_RE.sub(" ", title), _M2_RE.sub(" ", other)
    if len({" ".join(_COMES_WITH_RE.findall(t.lower())) for t in (title, other)}) > 1 or other_version(title, other):
        return False
    mine, theirs = _tokens(norm(title)), _tokens(norm(other))
    more = (mine ^ theirs) - ({"camera", "mirrorless", "action", "vlogging"} if _A_CAMERA_RE.search(title) else set()) - (set() if _A_DISK_RE.search(f"{title} {other}") else _A_DRIVE)
    return (mine <= theirs or theirs <= mine) and more <= _PLAIN_WORDS and not any(len(w) < 2 for w in more) \
        and any(is_same_item(a, SoldCompItem(title=b, price_gbp=1)) for a, b in ((title, other), (other, title)))


def _said_alike(title: str, other: str) -> tuple[str, str]:
    """The two names without what one shop says and the next one leaves out, where that changes nothing."""
    both = (title, other)
    if all(_JUST_A_CONSOLE_RE.fullmatch(t) for t in both):
        both = tuple(re.sub(r"\bconsole\b", " ", t, flags=re.IGNORECASE) for t in both)
        if sum(bool(_PS5_SIZE_RE.search(t)) for t in both) == 1:  # each PlayStation 5 comes in one size; two sizes are two products
            both = tuple(_PS5_SIZE_RE.sub(" ", t) if re.search(r"\b(?:ps|playstation)\s?5\b", t, re.IGNORECASE) else t for t in both)
    elif all(_WITH_A_GAME_RE.fullmatch(t) for t in both):
        both = tuple(re.sub(r"\bconsole\b|\bbundle\b|[+&]|\b(?:and|with)\b", " ", t, flags=re.IGNORECASE) for t in both)
    return tuple(re.sub(r"\bdigital(?=\s+air\s+fryer\b)", " ", t, flags=re.IGNORECASE) for t in both)


def is_of(title: str, deal, sku: str = "") -> bool:
    """Proven by the names: the same model or set number, the same product key, or each word accounted for."""
    theirs, url = getattr(deal, "title", "") or "", getattr(deal, "buy_url", "") or ""
    if not title or not theirs:
        return False
    if is_lego_set(title) or is_lego_set(theirs):
        return _lego(title, sku, theirs, url, getattr(deal, "sku", "") or "")
    if _same_words(title) == _same_words(theirs):
        return True
    if bool(_WITH_A_GAME_RE.fullmatch(title)) != bool(_WITH_A_GAME_RE.fullmatch(theirs)):
        return False  # the console with a game, and the game
    mine, key = product_key(title), product_key(theirs, url)
    if mine.startswith("model:") and key.startswith("model:"):  # the number alone is also on the spare parts and the bundle
        one, other = _said_alike(title, theirs)
        return mine == key and (_is_one(one, other) or comparable(one, other) and is_same_item(one, SoldCompItem(title=other, price_gbp=1)) or _only_described(title, theirs))
    if mine and mine == key:
        return comparable(title, theirs)
    return _is_one(title, theirs) or _is_one(*_said_alike(title, theirs)) or _only_described(title, theirs)


def still_of(title: str, deal, sku: str = "") -> bool:
    """For a line that is linked to the deal already: the user may have given it a shorter name ("Ninja Creami"). What the deal says
    more must be what kind of thing it is, its size or colour, never another version of it ("Ninja Creami Deluxe")."""
    if is_of(title, deal, sku):
        return True
    theirs = getattr(deal, "title", "") or ""
    if is_lego_set(title) or is_lego_set(theirs) or bool(_WITH_A_GAME_RE.fullmatch(title)) != bool(_WITH_A_GAME_RE.fullmatch(theirs)):
        return False
    a, b = norm(title), norm(theirs)
    words = _tokens(a)
    if len(words) < 2 or not words <= _tokens(b) or not words - _GENERIC or adds_something(title, theirs) or not_comparable(title) \
            or other_version(title, theirs) or (_tokens(norm(_ONLY_A_KIND_RE.sub(" ", theirs))) - words) & (_ANOTHER_ONE | ({"camera"} if _A_CONSOLE_RE.search(title) else set())):
        return False
    letters, their_letters = ({w.lower() for w in _LONE_LETTER_RE.findall(re.sub(r"\b(?:usb|type)[\s-]?c\b", " ", t, flags=re.IGNORECASE))} for t in (title, theirs))
    return letters == their_letters and {_anc(a), _anc(b)} != {"yes", "no"} and not _unknown(norm(core(title)), a, b) - _WHAT_IT_IS
