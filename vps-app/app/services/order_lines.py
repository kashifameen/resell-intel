"""What the reader makes of an order e-mail, checked with arithmetic before it reaches the ledger.

Shops write the same order in many ways. Shopify shops (Topps UK, most card shops) print "Hobby Box × 2 £629.98", where the
price is for both; Amazon prints "Quantity: 2" and the price of one; Argos, Smyths and John Lewis print either. Read wrongly, two
boxes at £315 become two at £630, or one. The totals at the foot of the e-mail settle it: only one reading adds up to the subtotal.

They also say what was really paid: a voucher taken off the order, and delivery added to it, belong to what each unit cost. They
are only shared out when goods - discount + delivery comes to the order's total to the penny, so a gift card or points, which are
a way of paying and no discount, never make a purchase look cheaper than it was.
"""

from __future__ import annotations

import html as html_lib
import itertools
import math
import re
from dataclasses import dataclass, replace
from typing import Any

MAX_UNITS = 500
_NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+")
# "2 x LEGO 75367", "LEGO 75367 × 2", "LEGO 75367 (Qty: 2)"
_COUNT_FIRST_RE = re.compile(r"^\s*(\d{1,2})\s*[x×]\s+(?=\D)", re.IGNORECASE)
_COUNT_LAST_RE = re.compile(r"\s+(?:[x×]\s*(\d{1,2})|\(?\s*(?:qty|quantity)\s*[:.]?\s*(\d{1,2})\s*\)?)\s*$", re.IGNORECASE)
_COUNT_BESIDE_RE = re.compile(r"\b(?:qty|quantity)\s?[:.]?\s?(\d{1,2})\b(?![.,]\d)|(?:^|\s)[x×]\s?(\d{1,2})(?=$|\s?£|\s£)", re.IGNORECASE)
_TABLE_ROW_RE = re.compile(r"(?:^|\s)(\d{1,2})\s£\s?([\d,]+\.\d\d)\s£\s?([\d,]+\.\d\d)(?!\d)")
_SUBTOTAL_RE = re.compile(r"\b(?:sub[\s-]?total|items?\s+(?:sub\s?total|total)|goods\s+total|total\s+(?:for\s+)?items)\b[^£\d\n]{0,40}£\s?([\d,]+\.\d\d)\b", re.IGNORECASE)
_ORDER_LABEL_RE = re.compile(r"\border\s*(?:number|no\.?|ref(?:erence)?\.?|id|#)?\s*(?:is|:|#|\s)\s*#?\s*([A-Z]{0,6}[\d-][A-Z\d-]{3,30})\b", re.IGNORECASE)
_AMAZON_ORDER_RE = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
_INVISIBLE_RE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u206a-\u206f\ufeff\uffa0]")
_ADDRESS_RE = re.compile(r"[<(\[]?\bhttps?://[^\s<>)\]]{20,}[>)\]]?")
_BREAK_RE = re.compile(r"<\s{0,9}(?:br|/p|/tr|/div|/li|/h[1-6]|/table|hr)\b[^<>]{0,2000}>", re.IGNORECASE)
_CELL_RE = re.compile(r"<\s{0,9}/t[dh]\b[^<>]{0,2000}>", re.IGNORECASE)
_COMMENT_RE = re.compile(r"<!--[^<>]{0,2000}-->")
_TAG_RE = re.compile(r"<[^<>]+>")
_PRICE_RE = re.compile(r"£\s?\d|\bGBP\s?\d|\d\s?GBP\b", re.IGNORECASE)


def mail_text(raw: str) -> str:
    """An HTML mail without its tags, one row of a table on each line: what stands next to what is the only thing that says which
    quantity and price belong to which product."""
    text = _CELL_RE.sub(" ", _BREAK_RE.sub("\n", _COMMENT_RE.sub(" ", raw)))
    return _full_lines(html_lib.unescape(_TAG_RE.sub(" ", text)))


def _full_lines(text: str) -> str:
    lines = (" ".join(line.split()) for line in text.replace("\r", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


def tidy(text: str) -> str:
    """Without the invisible letters that fill a mail's preview, long tracking addresses and empty lines. They used up most of what
    the reader looks at, so a third or fourth product could fall outside it."""
    return _full_lines(_ADDRESS_RE.sub(" ", _INVISIBLE_RE.sub("", text or "")))


def says_a_price(text: str) -> bool:
    return bool(_PRICE_RE.search(text or ""))


def money(value: Any) -> float:
    """19.99 from 19.99, "£19.99", "1,299.00", "GBP 19.99 each". 0 when there is none."""
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return round(float(value), 4) if math.isfinite(value) and 0 < value < 1_000_000 else 0.0
    m = _NUMBER_RE.search(str(value))
    amount = float(m[0].replace(",", "")) if m and "-" not in str(value)[:m.start()] else 0.0
    return amount if amount < 1_000_000 else 0.0


def units(value: Any) -> int:
    """2 from 2, 2.0, "2", "2.0", "x2" and "Qty: 2". 1 when there is none. An endless number is no answer: the e-mail is read again."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("the quantity is not a number")
    amount = money(value)
    return int(amount) if 1 <= amount <= MAX_UNITS else 1


def off(value: Any) -> float:
    """What was taken off, which shops print as 5.00, -5.00 or "-£5.00"."""
    return money(abs(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value or "").replace("-", "").replace("−", ""))


@dataclass(frozen=True)
class Line:
    title: str
    quantity: int
    unit: float
    sku: str = ""
    order_number: str = ""
    at: int = 0  # its place in the e-mail
    printed: int = 0  # the number of units the e-mail prints beside it, 0 when it prints none


def _named_count(title: str) -> tuple[str, int, bool]:
    """("LEGO 75367", 2, True) from "2 x LEGO 75367", and (title, 0, False) when the name holds no count. The last one says whether it
    is sure to be the number of units: "Booster Packs x36" may be what is in the box."""
    m = _COUNT_FIRST_RE.match(title)
    if m and int(m[1]) > 1 and len(title) - m.end() >= 4:
        return title[m.end():].strip(), int(m[1]), True
    m = _COUNT_LAST_RE.search(title)
    if m and int(m[1] or m[2]) > 1 and m.start() >= 4:
        return title[:m.start()].strip(), int(m[1] or m[2]), bool(m[2])
    return title, 0, False


def _readings(line: Line) -> list[Line]:
    """The ways a line may have been meant, the plainest first."""
    out = [line]
    if line.quantity > 1:
        out.append(replace(line, unit=line.unit / line.quantity))  # the price was for all of them
    if line.quantity == 1:  # the number of units was overlooked
        out += [replace(line, quantity=count) for count in dict.fromkeys((line.printed, _named_count(line.title)[1])) if count > 1]
    return out


def _adds_up(lines: tuple[Line, ...], goods: float) -> bool:
    return abs(sum(line.quantity * line.unit for line in lines) - goods) < 0.02


def _tidy_name(line: Line) -> Line:
    name, count, _ = _named_count(line.title)
    return replace(line, title=name) if count == line.quantity > 1 else line


def settle(lines: list[Line], *, goods: float = 0.0, discount: float = 0.0, delivery: float = 0.0, total: float = 0.0) -> list[Line]:
    """The lines as they must have been meant, with what each unit really cost. Without totals that agree they stay as they were read."""
    goods = goods or (round(total - delivery + discount, 2) if total else 0.0)
    best = tuple(lines)
    if goods and lines and not _adds_up(best, goods):
        choices = [_readings(line) for line in lines]
        whole_lines = tuple(replace(line, unit=line.unit / line.quantity) for line in lines)  # a shop writes all its lines the same way
        best = next((way for way in itertools.chain([whole_lines], itertools.islice(itertools.product(*choices), 4096)) if _adds_up(way, goods)), best)
    elif goods:  # "2 x LEGO 75367" read as one item at the price of two
        best = tuple(replace(line, quantity=count, unit=line.unit / count) if line.quantity == 1 and count > 1 else line
                     for line in best for _, named, sure in [_named_count(line.title)] for count in [line.printed or (named if sure else 0)])
    best = tuple(map(_tidy_name, best))
    paid = goods - discount + delivery
    if goods and total and (discount or delivery) and _adds_up(best, goods) and abs(paid - total) < 0.02 and discount < goods * 0.9 and delivery < goods:
        best = tuple(replace(line, unit=line.unit * paid / goods) for line in best)
    return [replace(line, unit=round(line.unit, 2)) for line in best]


def beside(text: str, lines: list[Line]) -> list[Line]:
    """The lines with the number of units the e-mail prints with each: "Qty: 2" under the name, "× 2" after it, "2 x" before it, or a
    row of a table where 2, £399.99 and £799.98 agree."""
    rows = [(row, set(_words(row))) for row in text.split("\n")]
    places = []
    for line in lines:
        words = set(_words(line.title))
        need = max(1, math.ceil(len(words) * 0.7))
        places.append(next((n for n, (_, have) in enumerate(rows) if words and len(words & have) >= need), None))
    out = []
    for line, at in zip(lines, places):
        if at is None:
            out.append(line)
            continue
        end = min([p for p in places if p is not None and p > at] + [at + 5])  # up to the next product
        named = {int(m[1] or m[2]) for m in _COUNT_BESIDE_RE.finditer(line.title)}  # "Booster Packs x36" is the product's own name
        found = [int(m[1]) for m in [_COUNT_FIRST_RE.match(rows[at][0])] if m]
        for row, _ in rows[at:end]:
            found += [n for m in _COUNT_BESIDE_RE.finditer(row) if (n := int(m[1] or m[2])) not in named]
            found += [int(m[1]) for m in _TABLE_ROW_RE.finditer(row) if abs(int(m[1]) * money(m[2]) - money(m[3])) < 0.02]
        out.append(replace(line, printed=found[0] if found else 0))
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def subtotal_in(text: str) -> float:
    """The goods' total as the e-mail prints it, for when the reader left it out."""
    m = _SUBTOTAL_RE.search(text or "")
    return money(m[1]) if m else 0.0


def _bare(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def holds(text: str, number: str) -> bool:
    return bool(_bare(number)) and _bare(number) in _bare(text)


def order_number(said: str, text: str) -> str:
    """The order number the reader gave, when the e-mail really has it. Otherwise the one the e-mail prints beside "Order", if there is
    just one: copies of an order are found by its number, so it has to be the right one."""
    said = " ".join((said or "").split()).lstrip("#").strip()[:120]
    if holds(text, said):
        return said
    printed = {m[1].strip("-") for m in _ORDER_LABEL_RE.finditer(text) if any(c.isdigit() for c in m[1])} | set(_AMAZON_ORDER_RE.findall(text))
    amazon = set(_AMAZON_ORDER_RE.findall(text))
    printed = amazon or {p for p in printed if len(_bare(p)) >= 4}
    return printed.pop() if len(printed) == 1 else said
