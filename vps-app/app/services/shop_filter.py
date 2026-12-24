"""Free checks on a shop's own listing before it may use a paid eBay search.

``why_skip`` drops what can never be a flip here: single and graded cards, used, damaged or display stock, accessories,
cases and bundles, bulky things, and anything too cheap, too dear or too vaguely named to price.
``score`` then says whether there is a reason to look: a real discount, a restock or new release of sealed cards, a limited
or older LEGO set, a signed or limited record. The best scores get the few searches a new shop is allowed.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.services.card_box import is_release_box
from app.services.lanes import BOOK, has_edge, held_lane, never_worth, why_not_worth
from app.services.lego import _NOT_THE_SET_RE, names_lego_set, number_in_post
from app.services.normalizer import is_second_hand, is_single_card
from app.services.prefilter import is_bulky, is_hype
from app.services.product_key import not_comparable, plain_title
from app.services.same_item import is_multi, names_product
from app.services.shop_list import GAMES, TCG, TOYS, VINYL

MIN_PRICE_GBP, MAX_PRICE_GBP = 10.0, 500.0
MAX_VINYL_GBP = 80.0
ABOVE_MARKET = 1.15  # dearer than other shops by this much: the shop is already charging resale prices
OLDER_SET_DAYS = 450  # LEGO is usually on sale for 18 months to 2 years, so an older one may be about to go
NEW_RELEASE_DAYS = 120

_SKIP_TYPES = re.compile(r"\b(?:event|ticket|single|singles|gift\s*card|digital|sleeves?|playmats?|binders?|deck\s*box(?:es)?|"
                         r"t-?shirts?|clothing|hoodies?|books?|posters?|cd)\b", re.IGNORECASE)
_BOOK_RE = re.compile(r"\bbooks?\b", re.IGNORECASE)
_GRADED_RE = re.compile(r"\b(?:psa|bgs|cgc|ace|sgc|tag)\s*(?:grade\s*)?(?:10|[1-9](?:\.5)?)\b|\bgraded\b|\bslab(?:bed)?\b", re.IGNORECASE)
_WORN_RE = re.compile(r"\b(?:b[\s-]?grade|damaged?|dented|ex[\s-]?display|bumped|creased|opened|open(?:ed)?\s+box|no\s+box|unboxed|imperfect|"
                      r"pre[\s-]?owned|refurbished|slight(?:ly)?\s+\w+\s+(?:box|sleeve))\b", re.IGNORECASE)
_ACCESSORY_RE = re.compile(
    r"\b(?:binder|portfolio|playmat|sleeves?|deck\s*protectors?|top\s*loaders?|deck\s*box|storage|acrylic|display\s+case|keyring|"
    r"key\s*chain|alarm\s+clock|watch|torch|back\s*pack|jigsaw|puzzle|colou?ring|sticker\s+book|book|floor\s+mat|lunch\s*box|"
    r"stationery|pen|pencil|mug|t-?shirt|hoodie|cap|socks|slipmat|tote|poster|print\s+only|cassette|cd|gift\s*card|card\s+case|"
    r"light\s+kit|lighting\s+kit|dice|counters?|tokens?)\b", re.IGNORECASE)
# LEGO's own merchandise. The general list would throw out real sets ("Book Nook 10351", "Tallneck Watch Tower")
_LEGO_GOODS_RE = re.compile(
    r"\b(?:key\s*(?:ring|chain|light)s?|alarm\s+clock|torch|back\s*pack|jigsaw|puzzle|colou?ring|(?:sticker|activity|story)\s+book|"
    r"floor\s+mat|lunch\s*box|stationery|pens?|pencils?|mug|t-?shirt|hoodie|socks|poster|gift\s*card|storage\s+(?:box|brick|head|drawer|case)|"
    r"wrist\s*watch|night\s*light|drinking\s+bottle)\b", re.IGNORECASE)
_SEALED_RE = re.compile(r"\b(?:elite\s+trainer(?:\s+box)?|etb|booster\s+(?:box|bundle|display)|(?:ultra|super|special)[\s-]+premium|"
                        r"premium\s+collection|collection(?:\s+box)?|upc|tin|illumineer'?s\s+trove|gift\s+set|mega\s+box|hobby\s+box|"
                        r"blaster(?:\s+box)?|value\s+box|double\s+pack|poster\s+box|binder\s+collection)\b", re.IGNORECASE)
_BEST_SEALED_RE = re.compile(r"\b(?:elite\s+trainer|etb|booster\s+(?:box|bundle)|(?:ultra|super|special)[\s-]+premium|upc|trove)\b", re.IGNORECASE)
_LIMITED_RE = re.compile(r"\b(?:limited|exclusive|collector'?s?\s+edition|steelbook|numbered|signed|autographed|anniversary|"
                         r"day\s+one\s+edition|deluxe\s+edition|special\s+edition|gwp|gift\s+with\s+purchase)\b", re.IGNORECASE)
_SIGNED_RE = re.compile(r"\b(?:signed|autographed|numbered|dinked|rsd|record\s+store\s+day|obi)\b", re.IGNORECASE)
_BIG_NAMES_RE = re.compile(r"\b(?:pok[eé]mon|one\s+piece|lorcana)\b", re.IGNORECASE)
_IMPORT_RE = re.compile(r"\b(?:japanese|korean|chinese|half\s+booster)\b", re.IGNORECASE)  # these shops price imports at resale already
_COLLECTORS_RE = re.compile(r"\b(?:collector'?s?\s+edition|limited\s+edition|steelbook|exclusive)\b", re.IGNORECASE)
_GAME_DISC_RE = re.compile(r"\((?:ps\s?[345]|playstation[^)]*|(?:nintendo\s+)?switch(?:\s+2)?|xbox[^)]*|pc)\)", re.IGNORECASE)


def _days_old(product: dict) -> int | None:
    try:
        when = datetime.fromisoformat(str(product.get("published") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - (when if when.tzinfo else when.replace(tzinfo=timezone.utc))).days


def why_skip(product: dict, kind: str) -> str:
    """The reason this listing can never use a search, or "" when it may."""
    title, price = product["title"], product.get("price") or 0
    lego, card_box = names_lego_set(title), is_release_box(title)
    url, sort = product.get("url") or "", product.get("type") or ""
    book = held_lane(title, url) == BOOK and has_edge(title, url)  # signed, numbered, sprayed edges: not any book
    if _SKIP_TYPES.search(_BOOK_RE.sub(" ", sort) if book else sort) and not lego:
        return "not a product we flip"
    if is_single_card(title) or _GRADED_RE.search(title):
        return "single or graded card"
    if is_second_hand(title) or _WORN_RE.search(title):
        return "used or damaged"
    if price < MIN_PRICE_GBP:
        return "under £10"
    if price > (MAX_VINYL_GBP if kind == VINYL else MAX_PRICE_GBP):
        return "too dear to risk"
    if not card_box and (not_comparable(title) or is_multi(plain_title(title))):
        return "case, bundle or mystery lot"
    if (_LEGO_GOODS_RE.search(title) or _NOT_THE_SET_RE.search(title)) if lego else \
            (_ACCESSORY_RE.search(_BOOK_RE.sub(" ", title) if book else title) and not _SEALED_RE.search(title)):
        return "accessory"
    if never_worth(title, price, url):  # a digital code, a tester, brush heads, a Jellycat soother
        return "nobody pays more for it"
    if is_bulky(title):
        return "bulky"
    if lego and not number_in_post(f"Title: {title}", [product.get("url") or ""]):
        return "LEGO without a set number"
    if not names_product(title):
        return "name too short to price"
    if kind == TCG and not card_box and not _SEALED_RE.search(title):
        return "not a sealed box"
    return ""


def score(product: dict, kind: str, event: str, *, usual: float | None = None, off_pct: float = 0.0) -> int:
    """How much this listing deserves a search, 0 for not at all.

    ``event`` is what just happened ("new", "restock", "price-drop" or "" for nothing), ``usual`` the other shops' average
    price when known and ``off_pct`` the drop the price history found, if any."""
    title, price = product["title"], product["price"]
    was = product.get("was") or 0
    discount = max(off_pct, (1 - price / usual) * 100 if usual else 0, (1 - price / was) * 100 if was > price else 0)
    if usual and price > usual * ABOVE_MARKET:
        return 0
    before = max(was, usual or 0, price / (1 - off_pct / 100) if 0 < off_pct < 100 else 0)
    if not product.get("pressing") and why_not_worth(title, price, before, product.get("url") or ""):
        return 0  # an ordinary Jellycat, book or record back in stock at its usual price
    lego, points = names_lego_set(title), 0
    limited = bool(_LIMITED_RE.search(title))
    if off_pct >= 30:
        points = 60 + int(off_pct)
    elif event == "restock":
        points = 55
    elif event == "new":
        points = 45
    elif event == "price-drop":
        points = 40 + int(discount)
    elif lego and discount >= 30:
        points = 30 + int(discount)  # a standing clearance price on a set, looked at once
    if not points:
        return 0
    if kind == VINYL:
        rare = _SIGNED_RE.search(title) or "numbered" in (product.get("pressing") or "")
        return points - 20 + (10 if rare else 0) if (limited or rare or product.get("pressing") or off_pct >= 30) else 0
    card_box = is_release_box(title)
    if kind == TCG or card_box or (_SEALED_RE.search(title) and not lego):
        known = card_box or bool(_BIG_NAMES_RE.search(title))
        return points + (10 if known else -10) + (20 if card_box or (known and _BEST_SEALED_RE.search(title)) else 0) \
            - (30 if _IMPORT_RE.search(title) else 0)
    age = _days_old(product)
    if lego:
        older = event == "restock" and age is not None and age >= OLDER_SET_DAYS
        return points + (10 if limited or older else 0) if discount >= 20 or limited or older else 0
    if discount >= 20 or limited or (event == "restock" and is_hype(title) and not _GAME_DISC_RE.search(title)):
        return points + (10 if limited else 0)
    return 0


def weekly_target(product: dict, kind: str) -> str:
    """The group this in-stock listing belongs to for the weekly check, or "": older or limited LEGO, or a new sealed release."""
    title, age = product["title"], _days_old(product)
    if kind == VINYL or product["price"] > 300:
        return ""
    if names_lego_set(title):
        return "lego" if product["price"] >= 25 and (_LIMITED_RE.search(title) or (age is not None and age >= OLDER_SET_DAYS)) else ""
    if _BEST_SEALED_RE.search(title) and _BIG_NAMES_RE.search(title) and not _IMPORT_RE.search(title):
        return "cards" if age is None or age <= NEW_RELEASE_DAYS else ""
    return "collectibles" if kind in (TOYS, GAMES) and _COLLECTORS_RE.search(title) and is_hype(title) else ""
