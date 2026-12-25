"""What saves seconds at the checkout: a link that puts the product straight in a Shopify shop's basket, and the voucher code.

The basket link is ``https://<shop>/cart/<variant>:1``, which Shopify itself documents. It is made only when it is beyond doubt
which version of the product the deal is for; else there is only the normal link, which stays next to it anyway. It is for the
user's own tap: the app never opens one (shops ask robots to stay out of /cart/).

A voucher code is one the post itself gives and calls a code. Nothing is guessed: ``code_price.py`` warns when a price probably
needs a code that nobody named.
"""

from __future__ import annotations

import itertools
import re
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs

from app.services.safe_web import host_of, public_name, split_url

_VARIANT = r"\d{8,20}"
_PRODUCT_PATH_RE = re.compile(r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?/(?:collections/[^/]+/)?products/[^/]+/?$", re.IGNORECASE)
_CART_LINK_RE = re.compile(rf"https?://([\w.-]{{4,100}})/cart/(?:({_VARIANT}):\d{{1,3}}(?![\d,])|add\?(?:[\w%=.\[\]-]{{0,80}}&)?id=({_VARIANT})\b)", re.IGNORECASE)
NO_BASKET = "-"  # in Deal.cart_url: the shop's own data was read, and no version is beyond doubt. "" means it was not read yet
SAME_PRICE = 1.2  # versions further apart than this are different things (a pack and a box of 24), not two of the same


def _host(url: str) -> str:
    return host_of(url).removeprefix("www.")


def cart_url(shop_url: str, variant: Any) -> str:
    """"https://shop.co.uk/cart/123456:1" for a page of that shop, "" when either part is not what it should be."""
    host, variant = host_of(shop_url), str(variant or "")
    return f"https://{host}/cart/{variant}:1" if public_name(host) and re.fullmatch(_VARIANT, variant) else ""


def named_variant(url: str) -> str:
    """The version a Shopify product link names itself (".../products/<name>?variant=<number>"), else ""."""
    parts = split_url(url)
    found = parse_qs(parts.query).get("variant", []) if _PRODUCT_PATH_RE.match(parts.path or "") else []
    return found[0] if len(found) == 1 and re.fullmatch(_VARIANT, found[0]) else ""


def _words(text: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def clear_variant(variants: Iterable[Any], money: Callable[[Any], float | None], title: str) -> str:
    """The number of the one version there is to buy: the only one the product has, or the only one in stock when ``title`` names it
    ("... (English)"). "" when the buyer has to choose, when only another version than the one meant may be left (the German box), or
    when what is left may be the small pack of a product sold by the box."""
    rows = [v for v in variants if isinstance(v, dict)]
    pick = rows if len(rows) == 1 else [v for v in rows if v.get("available")]
    if len(pick) != 1 or not re.fullmatch(_VARIANT, str(pick[0].get("id") or "")):
        return ""
    if len(rows) > 1:
        prices, said, name = [money(v.get("price")) for v in rows], _words(title), _words(pick[0].get("title"))
        if None in prices or max(prices) > min(prices) * SAME_PRICE or not name or not name <= said:
            return ""
        if any(name < _words(v.get("title")) <= said for v in rows):  # "Box" is left, and the title says "Box Case"
            return ""
    return str(pick[0]["id"])


def posted_variant(text: str, url: str) -> str:
    """The version the post means: the one its product link names, else the one in the basket link a monitor posted for the same shop.
    Several different ones in a post are its options, and the right one is not ours to guess."""
    if variant := named_variant(url):
        return variant
    host = _host(url)
    if not host or not _PRODUCT_PATH_RE.match(split_url(url).path or ""):
        return ""
    found = {m[2] or m[3] for m in _CART_LINK_RE.finditer(text or "") if m[1].lower().removeprefix("www.") == host}
    return found.pop() if len(found) == 1 else ""


def cart_link_in(text: str, url: str) -> str:
    """The basket link of a post whose shop page is ``url``, or ""."""
    return cart_url(url, posted_variant(text, url))


def learnt_link(deal: Any, url: str, versions: Iterable[Any], money: Callable[[Any], float | None]) -> str:
    """What to keep in ``Deal.cart_url`` once the shop's own list of versions is read. The version the post means goes first, and
    only while it is in stock: another one that happens to be left is not what the deal is about."""
    rows = [v for v in versions if isinstance(v, dict)]
    if posted := posted_variant(getattr(deal, "raw_text", "") or "", url):
        variant = posted if any(str(v.get("id")) == posted and v.get("available") for v in rows) else ""
    else:
        variant = clear_variant(rows, money, getattr(deal, "title", "") or "")
    return cart_url(url, variant) or NO_BASKET


def its_version_is_gone(deal: Any, url: str, versions: Iterable[Any]) -> bool:
    """The shop still sells the product, but not the version the post is about."""
    posted = posted_variant(getattr(deal, "raw_text", "") or "", url)
    return bool(posted) and any(isinstance(v, dict) and str(v.get("id")) == posted and v.get("available") is False for v in versions)


def cart_link(deal: Any) -> str:
    """The deal's basket link, or "". One learnt from the shop's own product data counts for that shop only: a deal that moved to
    another shop has none until that shop's page is read."""
    from app.services.link_checker import DEAD_STATUSES, unwrap_affiliate

    url = unwrap_affiliate(getattr(deal, "buy_url", "") or "")
    if not url or (getattr(deal, "link_status", "") or "") in DEAD_STATUSES:
        return ""
    known = getattr(deal, "cart_url", "") or ""
    if known == NO_BASKET:
        return ""
    return known if known and _host(known) == _host(url) else cart_link_in(getattr(deal, "raw_text", "") or "", url)


# ---- voucher codes -----------------------------------------------------------------------------------------------------------
_FLAGS = re.IGNORECASE | re.ASCII  # ASCII: a code goes into a header of the alert, and "\u017f" would pass for an s
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'`]+", re.IGNORECASE)
_WALL = "\x00"  # where a web address stood: no code is looked for across it, nor in it ("...-with-discount-code-4612345")
_G = rf"(?:[ \t]|[^\w\s£{_WALL}.!?;,/&%]){{0,10}}"  # quotes, bold, arrows, emoji
_TOKEN = r"([A-Za-z0-9][A-Za-z0-9_-]{2,23})"
_CUE_RE = re.compile(r"\bcodes?\b", _FLAGS)
_AFTER_RE = re.compile(rf"((?:{_G}\b(?:is|are|below|needed|required|(?:at|in)[ \t](?:the[ \t])?(?:checkout|basket))\b)?{_G}(?:\n{{1,2}}{_G}(?:\n{_G})?)?){_TOKEN}", _FLAGS)
_BEFORE_RE = re.compile(r"(?:([a-z]+)[ \t*_`-]{1,3})?([a-z]+|w/)[ \t*_`\"'(-]{0,3}$", _FLAGS)
_KINDS = {"voucher", "vouchers", "discount", "promo", "promotion", "promotional", "coupon", "checkout", "basket", "offer", "sale", "off", "saving", "savings"}
_USE = {"use", "used", "using", "with", "apply", "enter", "add", "quote", "w/", "w"}
_SMALL = {"the", "this", "my", "our", "your", "these", "following"}
_OTHER_CODES = set("""product set model invite invitation referral refer friend download game digital sku qr post zip area bar item style stock colour color batch
    serial access pin unlock activation dlc steam xbox psn nintendo live tcg card ean upc part order tracking gift no without language country dress source error
    catalogue cat article season ref reference security verification confirmation any""".split())
_AT_CHECKOUT_RE = re.compile(rf"\b(?:used?|using|with|apply|enter|add)[ \t]{{1,3}}(?:the[ \t]{{1,3}})?{_G}{_TOKEN}{_G}[ \t]{{0,3}}at[ \t]{{1,3}}(?:the[ \t]{{1,3}})?(?:checkout|basket)\b", _FLAGS)
_VOUCHER_RE = re.compile(rf"\b(?:voucher|coupon|promo|(?:use|apply|enter|with|add|using)[ \t]{{1,3}}(?:the[ \t]{{1,3}})?(?:voucher|coupon|promo|discount))\b{_G}{_TOKEN}", _FLAGS)
_NEXT_RE = re.compile(rf"[`\"'*_”’)]{{0,4}}[ \t]{{0,2}}(?:,|/|\+|&|\bor\b|\band\b)[ \t]{{0,2}}(?:codes?[ \t]{{1,2}})?[`\"'*_“‘(]{{0,4}}{_TOKEN}", _FLAGS)
_LIKE_A_CODE_RE = re.compile(r"[a-z][a-z_-]{2,}\d{1,3}[a-z]{0,8}|[a-z]{2,}-\d{1,2}|\d{1,2}-?off", _FLAGS)  # SAVE10, TOY20NOW, 10OFF. Not HT8914, WH1000XM5 or SV08
_AMOUNT_RE = re.compile(r"\d+(?:gb|tb|ml|cl|kg|g|l|w|v|mm|cm|in|pcs?|pk|packs?|x|pm|am|hrs?|hours?|mins?|days?|p|st|nd|rd|th)|\d+x\d+\w*|\d+for\d+", _FLAGS)
_GAME_RE = re.compile(r"(?:ea)?(?:fc|fifa|cod|f1|nba|wwe|madden|nhl|ufc)\d{1,2}|\w*2k\d\d", _FLAGS)  # "PS5 Slim with code FC26": the game is in the box
_AFTER_CODE_RE = re.compile(r"\W{0,3}(?:(?:has|is|now|already)[ \t]){0,2}expired", _FLAGS)
_NOT_A_CODE = set("""HERE NEEDED REQUIRED NOT NONE APPLIED APPLIES CHECKOUT BASKET ONLY FREE SALE EXPIRED THE FOR AND WITH FROM LINK BELOW ABOVE CODE CODES VOUCHER
    DISCOUNT PROMO COUPON GBP LEGO RRP PRICE PRIME STUDENT APP AUTO AUTOMATIC AUTOMATICALLY AUTOAPPLIED TBC TBA YES SEE ADD GET USE ALL OFF NOW NEW POKEMON UNIDAYS TITLE URL
    HTTP HTTPS RETAILER STOCK VIA ONLINE STORE INSTORE IN-STORE CARD MEMBERS ACCOUNT EMAIL NEWSLETTER YOUR THIS THAT DELIVERY POSTAGE CLICK COLLECT BLUE LIGHT BNIB
    DISPLAYED PRINTED REVEALED WORKS WORKING STACKS STACK ENDS VALID UNTIL DESCRIPTION FOOTER EMBED AUTHOR PLUS EACH EXTRA INC WHEN WAS ANY AVAILABLE INCLUDED SENT SHOWN GLITCH MUST WILL SHOULD
    WHILE DOES UNKNOWN NIL CLIP TICK APPLY SAVE POSTCODE GIFT THREE BOTH KLARNA PAYPAL CLEARPAY NECTAR AMEX APPLEPAY GOOGLEPAY VISA MASTERCARD NOT-NEEDED""".split())


def _quoted(text: str, start: int, token: str) -> bool:
    before, after = text[max(start - 1, 0):start], text[start + len(token):][:1]
    return bool(before and after) and before in "`\"'“‘*" and after in "`\"'”’*"


def _is_code(text: str, start: int, token: str, how: str, sep: str = "", loud: bool = False) -> bool:
    """``how`` sure the post is that this is a voucher: "sure" (voucher code), "told" (use code), "bare" (just "code"). ``loud``: the
    words around it are in capitals too, so capitals say nothing."""
    rest = text[start + len(token):][:40]
    digit, letter = any(c.isdigit() for c in token), any(c.isalpha() for c in token)
    if (text[max(start - 1, 0):start] + rest[:1]).strip().isalnum() or not token.isascii():  # part of a longer word: "\u017fAVE10"
        return False
    if token.upper() in _NOT_A_CODE - ({"EXTRA", "SAVE"} if _quoted(text, start, token) else set()) or re.fullmatch(r"B0[A-Z0-9]{8}", token) \
            or rest[:1] == "£" or re.match(r"[A-Za-z0-9_]|\.\w|-\w", rest) or (rest[:1] in tuple(":/") and not digit) or _AFTER_CODE_RE.match(rest) \
            or re.match(r" \d{1,3} (?:at|in) (?:the )?(?:checkout|basket)\b", rest, re.IGNORECASE):  # "SUMMER 20 at checkout": SUMMER20, or 20% with SUMMER?
        return False
    colon, below = ":" in sep, "\n" in sep
    if not letter:  # "Voucher code: 12345678". Five digits are a set number, four a year
        return how == "sure" and colon and len(token) >= 6
    if digit:
        if _AMOUNT_RE.fullmatch(token) or _GAME_RE.fullmatch(token):
            return False
        return bool(_LIKE_A_CODE_RE.fullmatch(token)) or (how != "bare" and (colon or not below))
    if _quoted(text, start, token):
        return how != "bare" or colon
    if token != token.upper() or len(token) < 4 or (below and not colon):
        return False
    return colon if loud or how == "bare" else True


def voucher_codes(text: str) -> list[str]:
    """The voucher codes a post names, as it writes them, three at most. Set, model, invite and download codes are none."""
    text = _URL_RE.sub(_WALL, (text or "")[:24_000])
    found: list[tuple[int, str]] = []

    def take(m: re.Match, group: int, **how) -> None:
        start, token = m.start(group), m[group].rstrip("_-")
        if len(token) < 3 or not _is_code(text, start, token, **how):
            return
        found.append((start, token))
        while (more := _NEXT_RE.match(text, start + len(token))) and len(found) < 50:  # "SAVE10 or SAVE20", "SAVE10 + EXTRA5"
            start, token = more.start(1), more[1].rstrip("_-")
            if not _LIKE_A_CODE_RE.fullmatch(token) or not _is_code(text, start, token, how="told"):
                return
            found.append((start, token))

    for cue in _CUE_RE.finditer(text):
        if len(found) >= 50:
            break
        before = _BEFORE_RE.search(text[max(0, cue.start() - 40):cue.start()])
        last, one_more = ((before[2] or "").lower(), (before[1] or "").lower()) if before else ("", "")
        if last in _OTHER_CODES:
            continue
        told = last in _USE or last in _SMALL and one_more in _USE
        if m := _AFTER_RE.match(text, cue.end()):
            line = text[text.rfind("\n", 0, cue.start()) + 1:m.start(2)]
            loud = cue[0].isupper() and not re.search(r"[a-z]", line) and not re.match(r"[`\"'*”’]{0,2}[ \t]{1,3}(?:AT[ \t](?:THE[ \t])?(?:CHECKOUT|BASKET)|FOR)\b", text[m.end(2):][:30])
            take(m, 2, how="sure" if last in _KINDS else "told" if told else "bare", sep=m[1], loud=loud)
    for m in itertools.islice(itertools.chain(_AT_CHECKOUT_RE.finditer(text), (m for m in _VOUCHER_RE.finditer(text) if m[1].isupper())), 50):  # not "voucher Pixel10 Pro"
        if _LIKE_A_CODE_RE.fullmatch(m[1].rstrip("_-")) or re.fullmatch(r"[A-Z]{3,}OFF", m[1]):
            take(m, 1, how="told")
    out: list[str] = []
    for _, token in sorted(found):
        if token.lower() not in {t.lower() for t in out}:
            out.append(token)
    return out[:3]


def codes_of(deal: Any) -> list[str]:
    """The voucher codes in the post a deal came from. None once the deal has moved to another shop: they are the first one's."""
    return voucher_codes(getattr(deal, "raw_text", "") or "") if (getattr(deal, "before_move_json", "") or "{}") == "{}" else []


CODES_LABEL = "🎟️ Voucher code"


def codes_line(codes: list[str]) -> str:
    """"Voucher code: SAVE10", for an alert. Two may be a choice or both be needed: the post says which."""
    return f"{CODES_LABEL}{'s' if len(codes) > 1 else ''}: {', '.join(codes)}" if codes else ""
