"""What saves seconds at the checkout: a link that puts the product straight in a Shopify shop's basket, and the voucher code.

The basket link is ``https://<shop>/cart/<variant>:1``, which Shopify itself documents. It is made only when it is beyond doubt
which version of the product the deal is for; else there is only the normal link, which stays next to it anyway. It is for the
user's own tap: the app never opens one (shops ask robots to stay out of /cart/).

A voucher code is one the post itself gives and calls a code. Nothing is guessed: ``code_price.py`` warns when a price probably
needs a code that nobody named.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs

from app.services.safe_web import host_of, public_name, split_url

_VARIANT = r"\d{6,20}"
_PRODUCT_PATH_RE = re.compile(r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?/(?:collections/[^/]+/)?products/[^/]+/?$", re.IGNORECASE)
_CART_LINK_RE = re.compile(rf"https?://([\w.-]{{4,100}})/cart/(?:({_VARIANT}):\d{{1,3}}(?![\d,])|add\?(?:[\w%=.\[\]-]{{0,80}}&)?id=({_VARIANT})\b)", re.IGNORECASE)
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


def clear_variant(variants: Iterable[Any], money: Callable[[Any], float | None]) -> str:
    """The number of the one version there is to buy: the only one, or the only one in stock when all cost about the same.
    "" when the buyer has to choose, or when what is left may be the small pack of a product sold by the box."""
    rows = [v for v in variants if isinstance(v, dict)]
    pick = rows if len(rows) == 1 else [v for v in rows if v.get("available")]
    if len(pick) != 1 or not re.fullmatch(_VARIANT, str(pick[0].get("id") or "")):
        return ""
    if len(rows) > 1:
        prices = [money(v.get("price")) for v in rows]
        if None in prices or max(prices) > min(prices) * SAME_PRICE:
            return ""
    return str(pick[0]["id"])


def cart_link_in(text: str, url: str) -> str:
    """The basket link of a deal whose shop page is ``url``: from the link itself, else from the one the monitor posted for the
    same shop. Several different ones in a post are its options, and the right one is not ours to guess."""
    if variant := named_variant(url):
        return cart_url(url, variant)
    host = _host(url)
    if not host or not _PRODUCT_PATH_RE.match(split_url(url).path or ""):
        return ""
    found = {m[2] or m[3] for m in _CART_LINK_RE.finditer(text or "") if m[1].lower().removeprefix("www.") == host}
    return cart_url(url, found.pop()) if len(found) == 1 else ""


def cart_link(deal: Any) -> str:
    """The deal's basket link, or "". One learnt from the shop's own product data counts for that shop only: a deal that moved to
    another shop has none until that shop's page is read."""
    from app.services.link_checker import DEAD_STATUSES, unwrap_affiliate

    url = unwrap_affiliate(getattr(deal, "buy_url", "") or "")
    if not url or (getattr(deal, "link_status", "") or "") in DEAD_STATUSES:
        return ""
    known = getattr(deal, "cart_url", "") or ""
    if named_variant(url) or not known or _host(known) != _host(url):
        return cart_link_in(getattr(deal, "raw_text", "") or "", url)
    return known


# ---- voucher codes -----------------------------------------------------------------------------------------------------------
_GAP = r"[ \t*_`~\"'“”‘’(\[|=>–—-]{0,8}"
_SEP = rf"{_GAP}(?:is\b{_GAP})?(?::{_GAP}\n?{_GAP})?"
_TOKEN = r"([A-Za-z0-9][A-Za-z0-9_-]{2,23})(?![\w:]|\.\w|[-/]\w)"
_KIND = r"(?:voucher|discount|promo(?:tion(?:al)?)?|coupon|checkout|basket|offer|sale|money[ -]off)"
_CODE_RES = tuple((re.compile(pattern, re.IGNORECASE | re.MULTILINE), sure) for pattern, sure in (
    (rf"\b{_KIND}[ -]?codes?\b{_SEP}{_TOKEN}", True),
    (rf"\b(?:voucher|coupon|promo)\s?:{_GAP}{_TOKEN}", True),
    (rf"(?:\b(?:used?|using|with|apply|enter|add|quote)\s{{1,5}}(?:the\s{{1,5}})?|\bw/\s?)codes?\b{_SEP}{_TOKEN}", False),
    (rf"^[^\w\n£]{{0,8}}codes?\s?:{_GAP}\n?{_GAP}{_TOKEN}", False),
    (rf"\b(?:used?|using|with|apply|enter|add)\s{{1,5}}(?:the\s{{1,5}})?(?:code\s{{1,5}})?{_GAP}{_TOKEN}{_GAP}\s{{0,5}}at\s{{1,5}}(?:the\s{{1,5}})?(?:checkout|basket)\b", False),
))
_NOT_A_CODE = {"HERE", "NEEDED", "REQUIRED", "NOT", "NONE", "APPLIED", "APPLIES", "CHECKOUT", "BASKET", "ONLY", "FREE", "SALE", "EXPIRED", "THE", "FOR",
               "AND", "WITH", "FROM", "LINK", "BELOW", "ABOVE", "CODE", "CODES", "VOUCHER", "DISCOUNT", "PROMO", "COUPON", "GBP", "LEGO", "RRP", "PRICE", "PRIME",
               "STUDENT", "APP", "AUTO", "AUTOMATICALLY", "TBC", "TBA", "YES", "SEE", "ADD", "GET", "USE", "ALL", "OFF", "NOW", "NEW", "POKEMON", "UNIDAYS",
               "TITLE", "URL", "HTTP", "HTTPS", "RETAILER", "STOCK", "VIA", "ONLINE", "STORE", "CARD", "MEMBERS", "ACCOUNT", "EMAIL", "NEWSLETTER", "YOUR",
               "THIS", "THAT", "DELIVERY", "POSTAGE", "CLICK", "COLLECT", "BLUE", "LIGHT", "BNIB", "WORKS", "WORKING", "STACKS", "ENDS", "VALID", "UNTIL",
               "DESCRIPTION", "FOOTER", "EMBED", "AUTHOR", "PLUS", "EACH", "EXTRA", "INC", "WHEN", "WAS", "ANY"}


def _is_code(token: str, sure: bool, quoted: bool) -> bool:
    if token.upper() in _NOT_A_CODE or re.fullmatch(r"B0[A-Z0-9]{8}", token):  # an Amazon product number
        return False
    letters, digits = re.search(r"[A-Za-z]", token), re.search(r"\d", token)
    if not letters:
        return sure and len(token) >= 4  # "Code: 75313" is a set number
    if re.fullmatch(r"\d+(?:gb|tb|ml|pcs?|pack|off|x)", token, re.IGNORECASE):
        return False
    if token.upper() == token:
        return bool(digits) or len(token) >= 4
    return bool(digits) or (quoted and sure)


def voucher_codes(text: str) -> list[str]:
    """The voucher codes a post names, as it writes them, three at most. Set, model, invite and download codes are none."""
    text = (text or "")[:24_000]
    if "code" not in (low := text.lower()) and not re.search(r"voucher|coupon|promo|at (?:the )?(?:checkout|basket)", low):
        return []
    found: list[tuple[int, str]] = []
    for pattern, sure in _CODE_RES:
        for m in pattern.finditer(text):
            token = m[1].rstrip("_-")
            before, after = text[m.start(1) - 1:m.start(1)], text[m.start(1) + len(token):][:1]
            if len(token) >= 3 and _is_code(token, sure, before in "`\"'“‘*" and after in "`\"'”’*" and bool(after)):
                found.append((m.start(1), token))
    out: list[str] = []
    for _, token in sorted(found):
        if token.lower() not in {t.lower() for t in out}:
            out.append(token)
    return out[:3]


def codes_of(deal: Any) -> list[str]:
    """The voucher codes in the post a deal came from."""
    return voucher_codes(getattr(deal, "raw_text", "") or "")


CODES_LABEL = "🎟️ Voucher code"


def codes_line(codes: list[str]) -> str:
    """"Voucher code: SAVE10", for an alert."""
    return f"{CODES_LABEL}{'s' if len(codes) > 1 else ''}: {' or '.join(codes)}" if codes else ""
