"""Read the structured embeds that deal monitors post (Amazon price drops, restock monitors, AIO scrapers).

Monitors put the real product page in the embed's "URL:" field and the price in "Price:"/"Current Price:". Reading
those directly gives the right Buy Now link and price, where the AI sometimes picked an "eBay Solds" helper link or an
eBay listing and quoted the retail price against it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qs

from app.services.safe_web import host_of, public_name, split_url
from app.services.shop_list import is_known_name, known_shop

# Never a place to buy: resale marketplaces, Discord, link shorteners/monitor redirects, add-to-cart/checkout links.
_NOT_A_SHOP = ("ebay.", "vinted.", "depop.", "discord", "bit.ly", "tinyurl.", "neptun-monitors", "stockx.", "cdn.",
               "twitter.com", "instagram.", "tiktok.", "youtube.", "keepa.", "camelcamelcamel", "pricespy")
_IS_X_RE = re.compile(r"(?:^|\.)(?:x|fix\w*x|dropbox|netflix)\.com$")  # X itself, a copy of it (fixupx.com, fixvx.com), or no shop at all. Screwfix, Xbox and TK Maxx end in x too
_URL_RE = re.compile(r"https?://[^\s)\]>|\"']+", re.IGNORECASE)
_EMBED_URL_RE = re.compile(r"^\s*URL:\s*(https?://\S+)", re.IGNORECASE | re.MULTILINE)
_TITLE_RE = re.compile(r"^[^\S\n]*Title:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_PRICE_RE = re.compile(r"^\s*(?:Current\s+Price|Price|Now|Sale\s+Price|Our\s+Price)\s*:\s*"
                       r"(?:(?:about|approx\.?|around|only|just)\s+)?(?=£|GBP|[\d,.]+\s*GBP\b)(?:£|GBP)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
                       re.IGNORECASE | re.MULTILINE)
_WAS_RE = re.compile(r"^\s*(?:Old\s+Price|Was|RRP|Previous\s+Price)\s*:\s*£\s*(\d[\d,]*(?:\.\d{1,2})?)|~~\s*£\s*(\d[\d,]*(?:\.\d{1,2})?)\s*~~",
                     re.IGNORECASE | re.MULTILINE)
_DISCOUNT_RE = re.compile(r"(?:Discount\s*:\s*(\d{1,2}(?:\.\d+)?)\s*%|\((\d{1,2})%\s*off\))", re.IGNORECASE)
_STOCK_RE = re.compile(r"^\s*Stock\s*:\s*(\d+)", re.IGNORECASE | re.MULTILINE)
_ASIN_RE = re.compile(r"^\s*ASIN\s*:\s*([A-Z0-9]{10})\b", re.MULTILINE)
_SELLER_RE = re.compile(r"^\s*Seller\s*:\s*([^\n]+)", re.IGNORECASE | re.MULTILINE)
_AMAZON_DP_RE = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})", re.IGNORECASE)
_CART_RE = re.compile(r"/cart/|/checkout|/gp/aws/cart|addtobasket|add-to-cart|/basket(?!ball)", re.IGNORECASE)
_RETAILER_LINE_RE = re.compile(r"^\s*Retailer\s*:\s*([^\n]+)", re.IGNORECASE | re.MULTILINE)
_SOLD_POST_RE = re.compile(r"\bSOLD\s*!", re.IGNORECASE)


@dataclass
class MonitorPost:
    title: str = ""
    product_url: str = ""
    retailer: str = ""
    price: float | None = None
    was_price: float | None = None
    discount_pct: float | None = None
    stock: int | None = None
    asin: str = ""
    seller: str = ""
    ebay_query: str = ""

    def summary(self) -> str:
        """"£17.80 (was £46.86, 62% off · stock 3 · seller FBA)"."""
        if self.price is None:
            return ""
        bits = []
        if self.was_price:
            bits.append(f"was £{self.was_price:.2f}")
        if self.discount_pct:
            bits.append(f"{self.discount_pct:.0f}% off")
        extra = [f"stock {self.stock}"] if self.stock is not None else []
        if self.seller:
            extra.append(f"seller {self.seller}")
        tail = ", ".join(bits)
        if extra:
            tail = f"{tail} · {' · '.join(extra)}" if tail else " · ".join(extra)
        return f"£{self.price:.2f}" + (f" ({tail})" if tail else "")


def _num(value: str | None) -> float | None:
    try:
        return float((value or "").replace(",", "")) if value else None
    except ValueError:
        return None


def is_shop_url(url: str) -> bool:
    """A page you can buy from: not eBay/Vinted/Discord/shorteners/monitor redirects and not a cart/checkout link."""
    low = (url or "").lower()
    if not low.startswith(("https://", "http://")):
        return False
    host = host_of(low)
    if not public_name(host) or any(n in host for n in _NOT_A_SHOP) or _IS_X_RE.search(host.rstrip(".")):  # nor this server's own network
        return False
    return not _CART_RE.search(low)


def canonical_shop_url(url: str) -> str:
    """Amazon product links reduced to amazon.co.uk/dp/<ASIN> (no affiliate tag); others unchanged."""
    if "amazon." in host_of(url):
        m = _AMAZON_DP_RE.search(url)
        if m:
            return f"https://www.amazon.co.uk/dp/{m.group(1).upper()}"
    return url.rstrip(".,")


_EBAY_ITEM_RE = re.compile(r"^https?://(?:www\.|m\.)?ebay\.(?:co\.uk|com)/itm/(?:[^/?#]+/)?\d{8,15}(?:[/?#]|$)", re.IGNORECASE)


def is_ebay_item_url(url: str) -> bool:
    """True only for direct eBay item listings (/itm/<id>), never /sch/ search or sold-comps helper links."""
    return bool(_EBAY_ITEM_RE.match((url or "").strip()))


def first_ebay_item_url(text: str, urls: list[str] | None = None) -> str:
    """Return the embed's direct eBay /itm/ listing URL if present, else the first direct eBay item URL."""
    for m in _EMBED_URL_RE.finditer(text or ""):
        u = m.group(1).rstrip(".,)>]")
        if is_ebay_item_url(u):
            return u
    for u in list(urls or []) + _URL_RE.findall(text or ""):
        u = (u or "").rstrip(".,)>]")
        if is_ebay_item_url(u):
            return u
    return ""


def retailer_name(url: str) -> str:
    """The shop's name when its address is one the app knows, else the address itself, so a stranger can't borrow a name."""
    from app.services.local_marketplace import is_fb_marketplace_url

    if is_fb_marketplace_url(url):
        return "FB Marketplace"
    if is_ebay_item_url(url):
        return "eBay UK" if "ebay.co.uk" in (url or "").lower() else "eBay"
    return known_shop(url) or host_of(url).removeprefix("www.")


def honest_retailer(claimed: str, url: str) -> str:
    """The shop name an AI or a post gave, unless it is a well-known name that the link does not belong to."""
    host = host_of(url)
    if not host or "(via " in (claimed or ""):
        return claimed or ""
    known = known_shop(url)
    if known or not (claimed or "").strip():
        return known or host.removeprefix("www.")
    return host.removeprefix("www.") if is_known_name(claimed) else claimed


def first_shop_url(text: str, urls: list[str] | None = None) -> str:
    """The embed's URL: field if it is a shop page, else the first shop link in the post."""
    for m in _EMBED_URL_RE.finditer(text or ""):
        if is_shop_url(m.group(1)):
            return canonical_shop_url(m.group(1))
    for u in list(urls or []) + _URL_RE.findall(text or ""):
        if is_shop_url(u):
            return canonical_shop_url(u)
    return ""


# The other ways posts write it: "**Price:** £12", "💷 Price (inc VAT): £12", "Description: Price: 12 GBP", value on the next line
_LABEL = r"^(?:\s*Description\s*:)?[^\w\n£]*(?:Current|Now|Sale|Our|New|Deal|Retail|Buy|Item|Clearance|Reduced)?\s*(?:Price|Now|Cost)\b" \
         r"(?:\s*\([^)\n]*\))?[\s*_`:|=\-]*"
_NUM = r"(\d[\d,]*(?:\.\d{1,2})?)(?![\d.])"
_LOOSE_PRICE_RE = re.compile(_LABEL + rf"(?=£|GBP|[\d,.]+\s*(?:GBP|£))(?:£|GBP)?\s*{_NUM}", re.IGNORECASE | re.MULTILINE)
_BARE_PRICE_RE = re.compile(_LABEL + r"(\d[\d,]*\.\d{2})(?![\d.])(?!\s*(?:[$€¥%]|[a-z]{3}\b))", re.IGNORECASE | re.MULTILINE)
_CHANGE_RE = re.compile(_LABEL + rf"(?:£|GBP)\s*{_NUM}[\s*_`]*(?:→|➜|➡️?|⇒|->|=>|>|to)[\s*_`]*(?:£|GBP)\s*{_NUM}", re.IGNORECASE | re.MULTILINE)
_POUNDS_LAST_RE = re.compile(_LABEL + rf"{_NUM}\s*-{{1,2}}>\s*{_NUM}\s*GBP\b", re.IGNORECASE | re.MULTILINE)  # "Price: 130.0 --> 71.5 GBP"
_STRUCK_RE = re.compile(r"~~[^~\n]*~~")
_UK_URL_RE = re.compile(r"https?://(?:[^/\s]+\.uk(?=[/:?\s]|$)|uk\.|[^\s]*/en-gb\b)", re.IGNORECASE)


def read_price(text: str, shop_url: str = "") -> tuple[float | None, float | None]:
    """(price now, price before the change) from the post's labelled price. Pounds only; a bare number needs a UK shop."""
    m = _CHANGE_RE.search(text) or _POUNDS_LAST_RE.search(text)  # "Price: £20 -> £12"
    if m:
        return _num(m.group(2)), _num(m.group(1))
    m = _PRICE_RE.search(text)
    if not m:
        plain = _STRUCK_RE.sub(" ", text)
        m = _LOOSE_PRICE_RE.search(plain) or (_BARE_PRICE_RE.search(plain) if _UK_URL_RE.match(shop_url or "") else None)
    return (_num(m.group(1)) if m else None), None


IN_HOUSE = "House of Resell In-House"  # its posts give the maker on the "Author:" line; other monitors put a shop or a bot there
_AUTHOR_RE = re.compile(r"^Author: *(\S.*)$", re.MULTILINE)
_NO_BRAND_RE = re.compile(r"(?:un-?branded|no\s+brand|own\s+brand|generic|unknown|none|null|n/?a|other|various|-+)", re.IGNORECASE)
_SHOP_AUTHOR_RE = re.compile(r"\||://|\b[\w-]+\.(?:co|com|uk|net|org|shop|store|eu|io)\b", re.IGNORECASE)  # "The Card Vault | https://…"
_SHOPS_NOT_BRANDS = {"amazon", "amazon uk", "argos", "asda", "boots", "currys", "debenhams", "ebay", "flannels", "frasers", "game", "harrods",
                     "house of fraser", "john lewis", "selfridges", "smyths", "smyths toys", "sports direct", "tesco", "very"}


def fold(text: str) -> str:
    """No accents, and initials as one word, the way sellers type them: "Drôle" -> "Drole", "A.P.C." -> "APC", "NN.07" -> "NN07"."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text or "") if not unicodedata.combining(c))
    plain = re.sub(r"\b(?:[a-z]\.)+[a-z]\b\.?|\b(?:[a-z]\.){2,}", lambda m: m.group(0).replace(".", "") + " ", plain, flags=re.IGNORECASE)
    return re.sub(r"\b(nn)\.(?=07\b)", r"\1", plain, flags=re.IGNORECASE)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(text).lower().replace("'", "").replace("’", ""))


def brand_words(brand: str) -> str:
    return " ".join(_words(brand))


def brand_of(author: str) -> str:
    """The maker named on an in-house post's "Author:" line, or "" when that is a shop, or nothing useful."""
    name = " ".join((author or "").split())
    if not name or len(_words(name)) not in range(1, 6) or _NO_BRAND_RE.fullmatch(name) or _SHOP_AUTHOR_RE.search(name) \
            or " ".join(_words(name)) in _SHOPS_NOT_BRANDS:
        return ""
    return name[:60]


# Products nobody lists with their maker's name: "Mario Kart World Switch 2" is Nintendo's without saying so. Only a maker's own
# lines, so another firm's "PS5 Docking Station" still needs its maker
_MAGIC, _GUNDAM = r"magic\s*:?\s*the\s+gathering|mtg", r"one\s+piece\s+(?:card|op)|gundam"
_OWN_LINES = {brand: re.compile(rf"\b(?:{lines})\b", re.IGNORECASE) for brand, lines in {
    "nintendo": r"switch\s*(?:2|oled|lite|console)|pok[eé]mon|mario|zelda", "sony": r"play\s?station|ps\s?[45]|dualsense", "microsoft": "xbox",
    "games workshop": "warhammer", "wizards of the coast": _MAGIC, "hasbro": _MAGIC, "the pokemon company": r"pok[eé]mon", "bandai": _GUNDAM,
    "konami": r"yu-?gi-?oh", "mattel": r"hot\s+wheels|barbie", "valve": r"steam\s+deck", "meta": "quest", "ravensburger": "lorcana",
    "pop mart": "labubu", **dict.fromkeys(("comme des garcons", "comme des garcons play", "comme des garçons", "comme des garçons play"), "cdg")}.items()}
_SEALED_CARDS_RE = re.compile(r"\b(?:etb|elite\s+trainer|booster\s+(?:box|bundle|pack|display))\b", re.IGNORECASE)


def names_brand(title: str, brand: str) -> bool:
    """The title says who makes it, however it is spelled ("Off-White" for "Off White", "North Face" for "The North Face",
    "Jack & Jones" for "Jack And Jones"), or names a product everybody knows is theirs."""
    have, want = _words(title), _words(brand)
    short = [w for w in want if w not in {"the", "and"}]
    joined = {"".join(have[i:j]) for i in range(len(have)) for j in range(i + 1, min(i + 5, len(have)) + 1)}
    if any(set(w) <= set(have) or "".join(w) in joined for w in ([want, short] if len(short) > 1 else [want])):
        return True
    lines = _OWN_LINES.get(" ".join(want))
    return bool((lines and lines.search(title or "")) or _SEALED_CARDS_RE.search(title or ""))


def branded_title(title: str, author: str) -> str:
    """"Men's Polo Short Sleeve Polo Shirt" by Aquascutum -> "Aquascutum Men's Polo ...": any maker's shirt fits the first."""
    brand = brand_of(author)
    return f"{brand} {title}" if brand and title and not names_brand(title, brand) else title


def without_brand(title: str, brand: str) -> str:
    """The product's own name: "Aquascutum Men's Polo Shirt" -> "Men's Polo Shirt". The title unchanged if it starts otherwise."""
    words = _words(brand)
    want = {"".join(words), "".join(w for w in words if w not in {"the", "and"})} - {""}
    for m in re.finditer(r"\s+|$", title or "") if want else ():
        start = "".join(w for w in _words(title[:m.start()]))
        if start in want:
            return title[m.end():].strip() or title
        if len(start) > len("".join(words)):
            break
    return title


_COMMON = {"on", "off", "in", "the", "a", "an", "and", "of", "for", "with", "by", "to", "or", "new", "home", "white", "black", "original", "company",
           "co", "brand", "official", "standard", "classic", "basic", "basics", "essentials", "studio", "studios", "london", "game", "set", "series"}


def sold_as(sale_title: str, brand: str) -> bool:
    """A sale by this maker. A name made of everyday words ("On", "Off White", "White Company") must open the sale's title:
    "wool scarf off white Burberry" is a colour."""
    if not names_brand(sale_title, brand):
        return False
    plain = _words(brand)
    if all(w in _COMMON or len(w) == 1 for w in plain):
        have = [w for w in _words(sale_title) if w not in {"new", "bnwt", "bnib", "genuine", "authentic", "the", "mens", "womens"}]
        return "".join(have).startswith("".join(w for w in plain if w not in {"the"}))
    return True


def post_brand(text: str) -> str:
    """The maker on the "Author:" line of a stored House of Resell post."""
    m = _AUTHOR_RE.search(text or "") if IN_HOUSE in (text or "") else None
    return brand_of(m.group(1)) if m else ""


# Names that say who makes the product. Narrower than prefilter.is_hype, which also takes "Limited Edition" and "Exclusive"
_KNOWN_PRODUCT_RE = re.compile(
    r"\b(?:lego|pok[eé]mon|elite\s+trainer|booster\s+(?:box|bundle|pack|display)|one\s+piece\s+(?:card|op)|lorcana|riftbound|magic\s*:?\s*the\s+gathering|"
    r"mtg|yu-?gi-?oh|topps|upper\s+deck|donruss|panini(?!\s+(?:press|grill|maker|toaster|sandwich))|labubu|jellycat|funko|hot\s+wheels|squishmallows?|"
    r"warhammer|steam\s+deck|meta\s+quest|nintendo\s+switch|(?:play\s?station|ps\s?5|xbox|switch\s+2)\b.*\bconsole)\b", re.IGNORECASE)


def is_unbranded(text: str) -> bool:
    """A House of Resell discount post without its brand line ("Pet Gate"): any maker's version would match its name."""
    if IN_HOUSE not in (text or "") or "Title:" not in text:
        return False
    m = _TITLE_RE.search(text)
    if m and _KNOWN_PRODUCT_RE.search(m.group(1)):
        return False  # "Pokemon TCG: Perfect Order Elite Trainer Box" says who makes it
    m = _AUTHOR_RE.search(text)
    return m is None or bool(_NO_BRAND_RE.fullmatch(m.group(1).strip()))


def read_monitor_post(text: str, urls: list[str] | None = None) -> MonitorPost | None:
    """The structured fields of a monitor embed, or None when the post isn't one (no Title:/URL: embed)."""
    text = text or ""
    if "Title:" not in text and "URL:" not in text:
        return None
    post = MonitorPost()
    m = _TITLE_RE.search(text)
    post.title = m.group(1).strip()[:300] if m else ""
    if not _SOLD_POST_RE.search(post.title):  # a "… SOLD!" tracker post has nothing to buy
        post.product_url = first_shop_url(text, urls)
        post.retailer = retailer_name(post.product_url) if post.product_url else ""
        named = _RETAILER_LINE_RE.search(text or "")  # deal-site posts name the shop; the link is the deal page
        if named and post.retailer == "HotUKDeals":
            post.retailer = f"{named.group(1).strip()[:60]} (via HotUKDeals)"
    post.price, before = read_price(text, post.product_url)
    m = _WAS_RE.search(text)
    post.was_price = _num((m.group(1) or m.group(2))) if m else before
    m = _DISCOUNT_RE.search(text)
    post.discount_pct = _num(m.group(1) or m.group(2)) if m else None
    if post.discount_pct is None and post.price and post.was_price and post.was_price > post.price:
        post.discount_pct = round((1 - post.price / post.was_price) * 100, 1)
    m = _STOCK_RE.search(text)
    post.stock = int(m.group(1)) if m else None
    m = _ASIN_RE.search(text)
    post.asin = m.group(1) if m else ""
    m = _SELLER_RE.search(text)
    post.seller = m.group(1).strip()[:40] if m else ""
    for u in _URL_RE.findall(text):
        if "ebay." in u.lower() and "/sch/" in u.lower():
            q = parse_qs(split_url(u).query).get("_nkw", [""])[0].strip()
            if q:
                post.ebay_query = q[:120]
                break
    return post
