"""Is something the user bought the product of this deal? Asked of an order e-mail's item and of a line of the ledger.

A yes copies the deal's value and set number onto the purchase, so a name that is only alike must be a no: "Millennium Falcon
Building Set" is a £135 LEGO set, and the 75192 of the same name sells for £690.
"""

from __future__ import annotations

import re

from app.schemas import SoldCompItem
from app.services.card_box import is_card_product
from app.services.lego import is_accessory, is_lego_set, number_in, number_in_post
from app.services.product_key import _GENERIC, comparable, not_comparable, product_key
from app.services.same_item import _tokens, adds_something, is_same_item, norm, same_count

# What one shop puts into a name and the next one leaves out, once everything else of it is the same
_ALSO_SAID_RE = re.compile(r"\b(?:console|bundle|digital(?=\s+air\s+fryer)|(?:825\s?gb|2\s?tb)(?=.*\S))\b", re.IGNORECASE)


def _same_words(title: str) -> str:
    return " ".join(title.lower().split())


def _lego(title: str, sku: str, theirs: str, url: str, their_sku: str) -> bool:
    """By set number and nothing else. The purchase has to say it itself."""
    number = number_in(title, f"lego {sku}" if sku else "")
    other = number_in_post(f"Title: {theirs}", [url] if url else []) or number_in(f"lego {their_sku}" if their_sku else "")
    return bool(number) and number == other and is_accessory(f"LEGO {title}") == is_accessory(theirs) and not not_comparable(title)


def _is_one(title: str, other: str) -> bool:
    either_way = [is_same_item(a, SoldCompItem(title=b, price_gbp=1)) for a, b in ((title, other), (other, title))]
    return all(either_way) if is_card_product(title) or is_card_product(other) else any(either_way)  # a card box's set must be in both


def is_of(title: str, deal, sku: str = "") -> bool:
    """Proven by the names: the same model or set number, the same product key, or each word accounted for."""
    theirs, url = getattr(deal, "title", "") or "", getattr(deal, "buy_url", "") or ""
    if not title or not theirs:
        return False
    if is_lego_set(title) or is_lego_set(theirs):
        return _lego(title, sku, theirs, url, getattr(deal, "sku", "") or "")
    if _same_words(title) == _same_words(theirs):
        return True
    mine, key = product_key(title), product_key(theirs, url)
    if mine and mine == key:
        return mine.startswith("model:") and same_count(title, theirs) or comparable(title, theirs)
    if mine.startswith("model:") and key.startswith("model:"):
        return False
    return _is_one(title, theirs) or _is_one(*(_ALSO_SAID_RE.sub(" ", t) for t in (title, theirs)))


def still_of(title: str, deal, sku: str = "") -> bool:
    """For a line that is linked to the deal already: the user may have given it a shorter name ("Ninja Creami")."""
    if is_of(title, deal, sku):
        return True
    theirs = getattr(deal, "title", "") or ""
    if is_lego_set(title) or is_lego_set(theirs):
        return False
    words, whole = _tokens(norm(title)), _tokens(norm(theirs))
    return len(words) >= 2 and words <= whole and bool(words - _GENERIC) and not adds_something(title, theirs) and not not_comparable(title)
