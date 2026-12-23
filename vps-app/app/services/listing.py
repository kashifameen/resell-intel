"""Everything needed to list an item on eBay UK, ready to copy: a title of at most 80 characters, a plain description, three
prices with the profit at each, and the parcel band.

It only says what is known. The title is the product's own name with the shop's words taken out, its maker and its model or
set number; no keywords are made up, and an item that is not sealed (clothes) or not new is not called sealed.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

from app.models import Deal, LedgerEntry
from app.services import simple_delivery
from app.services.lego import names_lego_set, number_in, number_in_post
from app.services.model_check import mentions, model_numbers
from app.services.monitor_embed import brand_words, names_brand, post_brand
from app.services.normalizer import _SIZED_CLOTHES_RE
from app.services.payouts import EBAY_BUSINESS, EBAY_PRIVATE, FeeConfig, net_profit_for_platform
from app.services.postage import LABELS, parcel_size, with_postage
from app.services.price_basis import ASK_ESTIMATE, ASK_LABEL
from app.services.worker import is_second_hand
from app.services.valuation import CONFIDENCE_LABELS, LOW, value_sales

TITLE_MAX = 80
SEALED, WITH_TAGS = "Brand New Sealed", "Brand New With Tags"

_EMOJI_RE = re.compile(r"[^\w\s!-~£€×·–—’‘“”&]", re.UNICODE)
_PROMO = (
    r"(?:only\s+|now\s+|was\s+|rrp\s*:?\s*)?£\s*\d[\d,.]*(?:\s+(?:with|w/)\s*(?:the\s+)?code\b(?:\s+[A-Z0-9]{4,})?)?",
    r"(?:with|w/|using)\s*(?:the\s+)?(?:discount\s+|voucher\s+|promo\s+)?code\b(?:\s+[A-Z0-9]{4,})?",
    r"\d+%\s+off", r"(?:save|up\s+to)\s+(?:over\s+)?\d+\s*%", r"\d+%\s+vat(?:\s+gvms)?", r"free\s+(?:uk\s+)?(?:delivery|postage|shipping|c\s*[&+]\s*c|click\s*(?:&|and)\s*collect|returns)",
    r"(?:one|\d+)\s+per\s+(?:person|customer|household|order)", r"max(?:imum)?\s+\d+\s+per\s+\w+",
    r"(?:back\s+)?in\s+stock(?:\s+now)?", r"out\s+of\s+stock", r"re-?stock(?:ed)?", r"pre-?\s?orders?(?:\s+now)?", r"online\s+only",
    r"(?:sold|dispatched|fulfilled)\s+by\s+[^-|()]+", r"stock\s+near\s+[^-|()]+", r"clearance", r"sale\s+price",
    r"(?:suitable\s+)?(?:for\s+)?ages?\s*\d+\s*(?:\+|plus|years?(?:\s+plus)?|yrs?|-\s*\d+)?\s*\+?", r"\d+\s*\+\s*years?", r"rrp",
    r"(?:with|w/)\s*voucher", r"voucher\s+off\s+[^-|()]+", r"discount\s+(?:applied\s+)?at\s+checkout\w*",
    r"pegi\s*\d+", r"price\s+(?:drop|error|glitch)", r"limited\s+stock", r"new\s+release", r"with\s+prime|prime\s+(?:only|exclusive)",
)
_PROMO_RE = re.compile(r"(?<!\w)(?:" + "|".join(_PROMO) + r")(?!\w)", re.IGNORECASE)
_CONDITION_RE = re.compile(r"\b(?:brand[\s-]+new(?:\s+(?:and|&|in|with)?\s*(?:sealed|boxed|box|tags?))?|new\s*(?:&|and|\+)?\s*(?:factory\s+)?sealed|"
                           r"factory\s+sealed|unopened|bnib|bnwt|bnip|nib|sealed(?:\s+new)?)\b|[\s-]+new\s*$", re.IGNORECASE)
_SHOPS_RE = re.compile(r"(?:\s+[-–—|@]\s*|\s+at\s+|\s+from\s+)(?:amazon(?:\.co\.uk|\s+uk)?|argos|smyths(?:\s+toys)?|john\s+lewis|currys|very|game|zavvi|"
                       r"tesco|asda|sainsbury'?s|hmv|entertainer|the\s+entertainer|selfridges|harrods|costco|ebay|boots|b&m|aldi|lidl|"
                       r"magic\s+madhouse|total\s+cards|chaos\s+cards|pok[eé]mon\s+cent(?:er|re)(?:\s+uk)?|hotukdeals)\s*$", re.IGNORECASE)
_KEEP_CAPS = {"LEGO", "OLED", "QLED", "HDMI", "UEFA", "FIFA", "NBA", "NFL", "WWE", "UFC", "TCG", "CCG", "ETB", "UPC", "UCS", "DVD", "USB", "SSD",
              "RAM", "GPU", "CPU", "LED", "LCD", "ANC", "DAB", "GPS", "NFC", "SIM", "PSVR", "NVME", "SDXC", "SDHC", "UHS", "HEPA", "RGB",
              "ASUS", "DJI", "JBL", "AKG", "LG", "MSI", "SEGA", "BTS", "EVA", "GTX", "RTX", "AMD", "XL", "XXL", "EX", "VMAX",
              "VSTAR", "GX", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "XV", "ABBA", "AC/DC", "INXS", "ELO"}
_NAMES = {"PLAYSTATION": "PlayStation", "DUALSENSE": "DualSense", "MACBOOK": "MacBook", "IPHONE": "iPhone", "IPAD": "iPad", "AIRPODS": "AirPods"}
# Words that help nobody find it, dropped first when the title is too long
_FILLER_RE = re.compile(r"\b(?:building\s+(?:set|kit|toy|blocks|bricks)(?:\s+for\s+(?:adults|kids|boys|girls))?|for\s+(?:adults|kids|boys|girls|him|her)|"
                        r"(?:perfect|great|ideal)\s+gift(?:\s+\w+)?|gift(?:s)?(?:\s+for\s+\w+)?|toy|playset|collectible|official|genuine|"
                        r"standard\s+edition|display\s+model|model\s+kit)\b", re.IGNORECASE)
_SMALL_RE = re.compile(r"\b(?:the|with|and|a|an|by|your)\b", re.IGNORECASE)
# The kind of thing it is, which often stands at the end: "... Destined Rivals Elite Trainer Box"
_KIND_WORD_RE = re.compile(r"elite|trainer|booster|hobby|blaster|jumbo|value|box|bundle|collection|tin|deck|blister|pack|chest|starter|console|"
                           r"controllers?|(?:super|ultra)-premium|premium|hanger|headphones|earbuds|vinyl|\d*lp|cd|steelbook|\d+[gt]b", re.IGNORECASE)
_SET_CODE_RE = re.compile(r"(?:[A-Z]{2,3}|[a-z]{2,3})-?\d{2}")  # OP-13, EB-05
_TOY_RE = re.compile(r"\b(?:barbie|dolls?|lego|funko|figures?|plush|pokemon|game|vinyl|playset)\b", re.IGNORECASE)
_CARDS_RE = re.compile(r"\b(?:pokemon|lorcana|one\s+piece|yu-?gi-?oh|digimon|magic:?\s+the\s+gathering)\b", re.IGNORECASE)
_SEALED_CARDS_RE = re.compile(r"\b(?:booster|elite\s+trainer|etb|starter\s+deck|theme\s+deck|premium\s+collection|blister|tin|illumineer'?s\s+trove)\b",
                              re.IGNORECASE)
_NO_BRAND = {"", "unknown", "n/a", "none", "unbranded", "generic", "various", "no brand"}
_ASIN_RE = re.compile(r"B0[A-Z0-9]{8}|\d{8,14}")


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*[,;/&+\s-]*\)|\[\s*\]", " ", text)
    text = re.sub(r"\s+[-–—|:;,/·+!£]+(?=\s|$)|^[\s\-–—|:;,/·+!£]+", " ", text)
    text = re.sub(r"\(\s*[,;-]\s*", "(", re.sub(r"[\s,;-]+\)", ")", text))
    return " ".join(re.sub(r"([,;:!.])(?=\s|$)", " ", text).split())


def _calm(word: str) -> str:
    """"VENGEANCE" is Vengeance; LEGO, OLED and model numbers stay as they are."""
    bare = word.strip("()'\"")
    if (len(bare) >= 4 and bare.isalpha() and bare.isupper() and bare not in _KEEP_CAPS) or bare in ("THE", "AND", "FOR", "WITH", "OF"):
        word = word.replace(bare, _NAMES.get(bare, bare.capitalize()))
    return word


def _parts(title: str) -> list[str]:
    """The product's name in the pieces the shop wrote it in, without what the shop added: prices, promotions, stock notes, shop
    names, condition and trade marks."""
    text = html.unescape(title or "")
    text = re.sub(r"[®™©]", "", text).replace("é", "e").replace("’", "'").replace("‘", "'").replace('""', '"')
    text = re.sub(r"\[([^\[\]]*)\]", r" \1 ", _EMOJI_RE.sub(" ", text))
    text = re.sub(r"\([^()]*\)", lambda m: m.group(0).replace(",", " "), text)
    text = re.sub(r"^\s*1\s*[x×]\s+", "", text, flags=re.IGNORECASE)
    for _ in range(3):
        before = text
        text = _SHOPS_RE.sub(" ", _CONDITION_RE.sub(" ", _PROMO_RE.sub(" ", text))).rstrip(" -–—|,+")
        if text == before:
            break
    parts, last = [], ""
    for piece in re.split(r"\s+[-–—|+]+\s+|,\s+|(?<=\))\s+[-–—]", text):
        words = []
        for word in _tidy(piece).split():
            word = _calm(word)
            if word.lower() != last:
                words.append(word)
            last = word.lower()
        if words:
            parts.append(" ".join(words))
    return parts


def product_name(title: str) -> str:
    """The product's own name, whole."""
    return " ".join(_parts(title))


def maker_of(brand: str, raw_text: str, name: str) -> str:
    """The maker's name when the title leaves it out."""
    for found in (brand, post_brand(raw_text or "")):
        found = " ".join((found or "").split())
        if found.lower() not in _NO_BRAND and len(found) <= 30 and not names_brand(name, found) and brand_words(found):
            return product_name(found)
    return ""


def number_of(title: str, sku: str, url: str) -> str:
    """The set number of a LEGO set, or the model number the shop gave, when there is one."""
    if names_lego_set(title):
        return number_in(title, f"lego {sku}") or number_in_post(f"Title: {title}", [url] if url else [])
    return next(iter(model_numbers(title) or ([] if _ASIN_RE.fullmatch(sku or "") else model_numbers(sku or ""))), "").upper()


def ending(title: str) -> str:
    """What to say about its condition. Nothing at all when the post itself said it is not new."""
    if is_second_hand(title):
        return ""
    return WITH_TAGS if _SIZED_CLOTHES_RE.search(title) and not _TOY_RE.search(product_name(title)) else SEALED


def _shorten(parts: list[str], room: int, keep: set[str]) -> str:
    """Drop what helps least until it fits: notes in brackets, the shop's last add-ons, filler, then words from the end that do
    not say which product it is."""
    def name() -> str:
        return " ".join(parts)

    def fits() -> bool:
        return len(name()) <= room

    def names_it(text: str) -> bool:
        return any(w.strip("()").lower() in keep for w in text.split())

    def cut(pattern: str | re.Pattern, spare_names: bool = False) -> None:
        for at in reversed(range(len(parts))):
            for m in reversed(list(re.finditer(pattern, parts[at], 0 if isinstance(pattern, re.Pattern) else re.IGNORECASE))):
                if fits():
                    return
                if not (spare_names and names_it(m.group(0))):
                    parts[at] = _tidy(parts[at][:m.start()] + " " + parts[at][m.end():])

    if fits():
        return name()
    parts = [re.sub(r"\btrading\s+card\s+game\b", "TCG", p, flags=re.IGNORECASE) for p in parts]
    cut(r"\s*\([^()]*\)", spare_names=True)
    if not fits():  # "One Piece TCG - Extra Booster - One Piece Heroines Edition": said once is enough
        said = {w.lower() for w in parts[0].split()}
        parts[1:] = [" ".join(w for w in p.split() if w.lower() not in said or _KIND_WORD_RE.fullmatch(w)) for p in parts[1:]]
        parts = [p for p in parts if p]
    cut(_FILLER_RE)
    cut(_SMALL_RE)
    words = name().split()
    for sure in (lambda w: w.lower().strip("()") in keep or _KIND_WORD_RE.fullmatch(w.strip("()")) or _SET_CODE_RE.fullmatch(w.strip("()")),
                 lambda w: w.lower().strip("()") in keep):
        at = len(words) - 1
        while at > 0 and len(" ".join(words)) > room:
            if not sure(words[at]):
                words.pop(at)
            at -= 1
    while len(words) > 1 and len(" ".join(words)) > room:
        words.pop()
    while len(words) > 1 and (_SMALL_RE.fullmatch(words[-1]) or words[-1].lower() in ("&", "of", "for", "on", "in", "to")):
        words.pop()
    return " ".join(words)[:room].strip(" -,&(")


def ebay_title(title: str, brand: str = "", number: str = "") -> str:
    """At most 80 characters: maker, product, model or set number, condition."""
    parts, end = _parts(title), ending(title)
    keep = {*brand_words(brand).split(), number.lower(), "lego"} - {""}
    if brand:
        parts.insert(0, brand)
    whole = " ".join(parts)
    if number and not (number in re.findall(r"\d+", whole) if number.isdigit() else mentions(number.lower(), whole)):
        parts.append(number)
    room = TITLE_MAX - (len(end) + 1 if end else 0)
    name = _shorten(parts, room, keep)
    if _CARDS_RE.search(name) and _SEALED_CARDS_RE.search(name) and not re.search(r"\b(?:tcg|card\s+game|trading\s+card)\b", name, re.IGNORECASE):
        longer = _CARDS_RE.sub(lambda m: f"{m.group(0)} TCG", name, count=1)  # what buyers type, and true of every sealed box
        name = longer if len(longer) <= room else name
    return f"{name} {end}".strip()


def describe(name: str, brand: str, number: str, condition: str, lego: bool) -> str:
    """Plain text with a line for each thing a buyer looks for, and nothing that is not known."""
    state = {SEALED: "Brand new and factory sealed. Never opened or used.",
             WITH_TAGS: "Brand new with tags. Never worn."}.get(condition, "Please see the photos and ask before you buy.")
    details = [f"Brand: {brand}"] if brand else []
    if number:
        details.append(f"{'LEGO set number' if lego else 'Model number'}: {number}")
    details.append(f"Condition: {'New' if condition else 'See above'}")
    parts = [name, "CONDITION\n" + state, f"WHAT YOU GET\n1 x {name}", "DETAILS\n" + "\n".join(details),
             "DELIVERY\nPacked well and sent with a tracked UK service.", "Any questions, please send me a message before you buy."]
    return "\n\n".join(parts)


@dataclass
class Tier:
    name: str
    hint: str
    price: float
    private_net: float
    private_roi: float | None
    business_net: float
    business_roi: float | None


@dataclass
class Listing:
    title: str
    description: str
    tiers: list[Tier]
    specifics: list[tuple[str, str]]
    cost: float
    postage: float  # what the profit counts for postage and packaging
    parcel: str
    band: simple_delivery.Band
    no_simple_delivery: str
    confidence: str = ""
    confidence_level: str = ""
    why: str = ""
    warnings: list[str] = field(default_factory=list)
    back: str = "/"

    @property
    def title_length(self) -> int:
        return len(self.title)


def tiers_for(low: float, market: float, high: float, cost: float, cfg: FeeConfig) -> list[Tier]:
    def one(name: str, hint: str, price: float) -> Tier:
        nets = [net_profit_for_platform(p, buy_gbp=cost, sell_gbp=price, cfg=cfg) for p in (EBAY_PRIVATE, EBAY_BUSINESS)]
        rois = [round(n / cost * 100, 1) if cost > 0 else None for n in nets]
        return Tier(name, hint, round(price, 2), nets[0], rois[0], nets[1], rois[1])

    if round(low, 2) == round(high, 2):
        return [one("Market", "the one price we have", market)]
    return [one("Fast Flip", "25th percentile, sells first", low), one("Market", "median of recent sales", market),
            one("Max Margin", "75th percentile, may take longer", high)]


def _prices(source: Any) -> tuple[float, float, float] | None:
    low, market, high = (getattr(source, f"value_{n}_gbp", None) for n in ("low", "market", "high"))
    return (low, market, high) if low and market and high else None


def prepare(runtime, deal: Deal | None = None, entry: LedgerEntry | None = None) -> Listing:
    """The listing for a deal, or for something in the ledger (with its deal, when that is still known)."""
    title = entry.title if entry is not None and entry.title else deal.title
    sku = (entry.sku if entry is not None else "") or (deal.sku if deal is not None else "")
    sku = "" if sku.upper() == "N/A" else sku
    url, raw = (deal.buy_url, deal.raw_text) if deal is not None else ("", "")
    category = deal.category if deal is not None else ""
    name = product_name(title)
    brand, number = maker_of(deal.brand if deal is not None else "", raw, name), number_of(title, sku, url)
    full, condition, lego = f"{brand} {name}".strip(), ending(title), names_lego_set(title)
    buy = entry.actual_buy_gbp if entry is not None else deal.buy_price_gbp
    cost = entry.unit_cost_gbp if entry is not None else round(deal.buy_price_gbp - (deal.cashback_gbp or 0.0), 2)

    warnings: list[str] = []
    level, why, prices = "", "", None
    if entry is not None and entry.value_gbp and _prices(entry):
        prices, level, why = _prices(entry), entry.value_confidence, entry.value_note
    elif deal is not None:
        prices, level, why = _prices(deal), deal.price_confidence, deal.confidence_note
        if prices is None and deal.comps:
            v = value_sales(deal.title, deal.comps)
            if v.price:
                prices, level, why = (v.low, v.market, v.high), v.confidence, v.why
        if prices is None and deal.avg_sold_price_gbp:
            prices, level = (deal.avg_sold_price_gbp,) * 3, level or LOW
        if deal.price_basis == ASK_ESTIMATE:
            warnings.append(f"{ASK_LABEL}: look at the live eBay listings before you set a price.")
    sized = with_postage(runtime, title, buy, category)
    cfg = FeeConfig.from_settings(sized)
    tiers = tiers_for(*prices, cost, cfg) if prices else []
    if not tiers:
        warnings.append("No sold prices are stored for this yet, so check eBay's sold listings before you set a price.")
    elif level == LOW:
        warnings.append(f"Low confidence in these prices{': ' + why if why else ''}. Check the sold listings first.")
    if not condition:
        warnings.append("The shop did not sell this as new, so the title does not say it is.")
    if lego and not number:
        warnings.append("The LEGO set number is missing. Add it to the title: buyers search by it.")
    price = tiers[len(tiers) // 2].price if tiers else buy
    known = brand or next(iter(brand_from_name(name)), "")
    specifics = [(k, v) for k, v in (("Brand", known), ("LEGO Set Number" if lego else "Model / MPN", number),
                                     ("Condition", "New" if condition else "")) if v]
    return Listing(
        title=ebay_title(title, brand, number), description=describe(full, known, number, condition, lego), tiers=tiers,
        specifics=specifics, cost=round(cost, 2), postage=round(cfg.postage_gbp + cfg.packaging_gbp, 2),
        parcel=LABELS[parcel_size(title, buy, category)], band=simple_delivery.band_for(title, buy, category),
        no_simple_delivery=simple_delivery.refused(title, price), confidence=CONFIDENCE_LABELS.get(level, ""), confidence_level=level,
        why=why, warnings=warnings, back=f"/reports/{deal.id}" if deal is not None else "/holdings")


_KNOWN_MAKERS = ("LEGO", "Pokemon", "Topps", "Panini", "Sony", "Nintendo", "Microsoft", "Apple", "Samsung", "Dyson", "Bose", "JBL", "Funko", "Ravensburger",
                 "Bandai", "Hasbro", "Mattel", "Philips", "Shark", "Ninja", "Garmin", "Fitbit", "Casio", "Seiko", "Citizen", "Sennheiser", "Logitech", "Razer",
                 "Corsair", "SanDisk", "Google", "Ring", "Tefal", "Bosch", "Makita", "DeWalt", "Oral-B", "Braun", "Remington", "GHD", "Canon", "Fujifilm",
                 "GoPro", "DJI", "Meta", "Kobo", "Kindle", "Playmobil", "Hot Wheels", "Barbie", "Nerf", "Jellycat", "Upper Deck")


def brand_from_name(name: str) -> list[str]:
    """The maker written in the product's own name."""
    return [m for m in _KNOWN_MAKERS if re.search(rf"\b{re.escape(m)}\b", name, re.IGNORECASE)][:1]
