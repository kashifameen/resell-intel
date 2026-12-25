"""What the reader makes of an order e-mail, checked with arithmetic before it reaches the ledger.

Shops write the same order in many ways. Shopify shops (Topps UK, most card shops) print "Hobby Box × 2 £629.98", where the
price is for both; Amazon prints "Quantity: 2" and the price of one; Argos, Smyths and John Lewis print either. Read wrongly, two
boxes at £315 become two at £630, or one. The totals at the foot of the e-mail settle it. **An answer that adds up to any of them is never changed**, with
one exception: "Hobby Box × 2 £629.98" that was read as one box, which adds up just as well.

They also say what was really paid: a voucher taken off the order, and delivery added to it, belong to what each unit cost. They
are only shared out when goods - discount + delivery comes to the order's total to the penny. A gift card or points are a way of
paying and no discount.
"""

from __future__ import annotations

import html as html_lib
import itertools
import math
import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Iterable

MAX_UNITS = 9_999  # as many as the form for a purchase takes
_NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+")
# "2 x LEGO 75367", "LEGO 75367 × 2", "LEGO 75367 (Qty: 2)"
_COUNT_FIRST_RE = re.compile(r"^\s*(\d{1,2})\s*[x×]\s+(?=\D)", re.IGNORECASE)
_COUNT_LAST_RE = re.compile(r"\s+(?:[x×]\s*(\d{1,2})|\(?\s*(?:qty|quantity)\s*[:.]?\s*(\d{1,2})\s*\)?)\s*$", re.IGNORECASE)
_QTY_RE = re.compile(r"\b(?:qty|quantity)\b\s?[:.]?\s?(\d{1,4})\b(?![.,]\d)(\s?£\s?[\d,]+\.\d\d)?", re.IGNORECASE)
_TIMES_RE = re.compile(r"(?<!\d)(?<!\d\s)((?<![a-z])x|×)\s?(\d{1,2})(?=\s?$|\s?£)(\s?£\s?[\d,]+\.\d\d)?", re.IGNORECASE)
_TABLE_ROW_RE = re.compile(r"(?:^|\s)(\d{1,2})\s£\s?([\d,]+\.\d\d)\s£\s?([\d,]+\.\d\d)(?!\d)")
_SUBTOTAL_RE = re.compile(r"\b(?:sub[\s-]?total|items?\s(?:sub\s?total|total)|goods\s+total|total\s+(?:for\s+)?items)\b([^£\d\n]{0,40})\n?\s?£\s?([\d,]+\.\d\d)\b", re.IGNORECASE)
_WITHOUT_TAX_RE = re.compile(r"\bex(?:cl\w*)?\b|\bnet\b|\b(?:before|without)\b", re.IGNORECASE)
_AT_RE = re.compile(r"(?<![\d.,£])(\d{1,2})\s?@\s?(£\s?[\d,]{1,7}\.\d\d)(?!\d)")  # a till's "2 @ £24.99"
_WAY_OF_PAYING_RE = re.compile(r"gift\s?-?card|\bpoints?\b|nectar|\bcredit\b(?!\s*(?:card|/|or\s+debit))|\bbalance\b(?!\s+(?:due|to\s+pay))|\be-?gift", re.IGNORECASE)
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


def says_a_price(text: str) -> int:
    """How many it says, ten at most."""
    return sum(1 for _ in itertools.islice(_PRICE_RE.finditer(text or ""), 10))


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
    """2 from 2, 2.0, "2", "2.0", "x2" and "Qty: 2". 1 when there is none. A senseless number is no answer: the e-mail is read again."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("the quantity is not a number")
    amount = money(value)
    if amount > MAX_UNITS:
        raise ValueError("nobody buys that many")
    return int(amount) if amount >= 1 else 1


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
    printed: int = 0  # the number of units the e-mail prints beside it, 0 when it prints none or is not clear about it
    priced: tuple[tuple[int, float, float], ...] = ()  # (units, price of one, price of all) where it prints a count and then a price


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


def _sum(lines: Iterable[Line]) -> float:
    return sum(line.quantity * line.unit for line in lines)


def _same(lines: Iterable[Line], total: float) -> bool:
    """To the penny, but for the pennies a price of one is rounded by: 6 for £100 is 16.67 each."""
    lines = tuple(lines)
    return abs(_sum(lines) - total) < 0.02 + 0.005 * min(sum(line.quantity for line in lines if line.quantity > 1), 20)


def _tidy_name(line: Line) -> Line:
    name, count, _ = _named_count(line.title)
    return replace(line, title=name) if count == line.quantity > 1 else line


@dataclass(frozen=True)
class Totals:
    """What the e-mail says the order came to, 0 for what it does not say."""

    goods: float = 0.0
    printed: tuple[float, ...] = ()  # every subtotal in the text
    discount: float = 0.0
    delivery: float = 0.0
    total: float = 0.0
    text: str = ""

    def __post_init__(self) -> None:
        if self.discount and is_way_of_paying(self.text, self.discount):  # read as a discount, but it is a gift card: the goods cost what they cost
            object.__setattr__(self, "total", round(self.total + self.discount, 2) if self.total else 0.0)
            object.__setattr__(self, "discount", 0.0)

    def likely(self) -> list[float]:
        """What the goods may come to. One of several printed subtotals is a part of them, so only their sum counts."""
        worked_out = round(self.total - self.delivery + self.discount, 2) if self.total else 0.0
        return [t for t in dict.fromkeys((self.printed[0] if len(self.printed) == 1 else 0.0, worked_out, self.goods)) if t > 0]

    def all(self) -> list[float]:
        """Any of them that the plain answer comes to proves it right."""
        gone = (self.discount, 0.0) if self.discount else (0.0,)
        return [t + g for t in {*self.likely(), *self.printed, round(sum(self.printed), 2), round(self.total - self.delivery, 2), self.total} if t > 0 for g in gone]


def settle(lines: list[Line], totals: Totals = Totals()) -> list[Line]:
    """The lines as they must have been meant. Without totals that say otherwise they stay as they were read."""
    best, likely = tuple(lines), totals.likely()
    one_order = len({line.order_number for line in lines}) <= 1
    if best and likely and one_order:
        if any(_same(best, t) for t in totals.all()):
            best = tuple(_whole_line(line, best, likely) for line in best)
        else:
            whole_lines = tuple(replace(line, unit=line.unit / line.quantity) for line in best)  # a shop writes all its lines the same way
            ways = [whole_lines, *itertools.islice(itertools.product(*map(_readings, best)), 4096)]
            best = next((way for t in likely for way in ways if _same(way, t)), best)
    return [replace(line, unit=round(line.unit, 4)) for line in map(_tidy_name, best)]


def _whole_line(line: Line, lines: tuple[Line, ...], likely: list[float]) -> Line:
    """"Hobby Box × 2 £629.98" read as one box at £629.98 is two at £314.99, and so is "Quantity: 2, £314.99" read as one at £629.98.
    Only when the e-mail itself prints that count and then a price that says so beside this very product, and two at £629.98 is not what
    the order comes to."""
    if line.quantity != 1:
        return line
    for count, one, whole in line.priced:
        if not one and abs(whole * count - line.unit) < 0.01:
            one, whole = whole, line.unit  # the price printed after the count is that of one
        if count > 1 and abs(whole - line.unit) < 0.01 and not any(abs(_sum(lines) + (count - 1) * line.unit - t) < 0.05 for t in likely):
            return replace(line, quantity=count, unit=one or whole / count)
    return line


def paid(lines: list[Line], totals: Totals) -> list[Line]:
    """What each unit really cost: with its share of the voucher and of the delivery, when the order adds up."""
    goods, off_it, on_it, total = _sum(lines), totals.discount, totals.delivery, totals.total
    if not lines or not total or not (off_it or on_it) or on_it >= goods or len({line.order_number for line in lines}) > 1:
        return lines
    for less in (0.0, off_it):  # the prices may have the voucher in them already
        if _same(lines, total - on_it + less) and less < goods * 0.9:
            factor = (goods - less + on_it) / goods
            return [replace(line, unit=round(line.unit * factor, 4)) for line in lines] if less or on_it else lines
    return lines


def beside(text: str, lines: list[Line]) -> list[Line]:
    """The lines with the count the e-mail prints with each: "Qty: 2" under the name, "× 2" after it, "2 x" before it, or a row of a
    table where 2, £399.99 and £799.98 agree. A product is looked for on the row that fits it best; products of one range have most
    of their words in common, so when two rows fit equally well, or any product is not found, nothing is said about any."""
    rows = text.split("\n")
    words = [set(_words(row)) for row in rows]
    places = []
    for line in lines:
        name = set(_words(line.title))
        fits = sorted(((len(name & have) / len(name), -n) for n, have in enumerate(words) if name & have), reverse=True) if name else []
        places.append(-fits[0][1] if fits and fits[0][0] >= 0.7 and (len(fits) == 1 or fits[1][0] < fits[0][0]) else None)
    if None in places or len(set(places)) < len(places):
        return lines
    first_too = not _QTY_RE.search(text)  # "3 x Booster Packs" is a product's name in a mail that says "Qty: 1" somewhere
    return [_with_count(line, first_too, rows[at:min([p for p in places if p > at] + [at + 6])]) for line, at in zip(lines, places)]


def _with_count(line: Line, first_too: bool, rows: list[str]) -> Line:
    text = "\n".join(rows)
    labelled = {int(m[1]) for m in _QTY_RE.finditer(text)}
    named = {int(n) for n in re.findall(r"(?:(?<![a-z])x|×)\s?(\d{1,2})\b", line.title, re.IGNORECASE)}  # "Booster Packs x36" is the product's own name
    times = [m for row in rows for m in _TIMES_RE.finditer(row) if int(m[2]) not in named and (m[1] == "×" or int(m[2]) <= 10)]
    first = _COUNT_FIRST_RE.match(rows[0]) if first_too else None
    table = [(int(m[1]), money(m[2]), money(m[3])) for m in _TABLE_ROW_RE.finditer(text) if abs(int(m[1]) * money(m[2]) - money(m[3])) < 0.02]
    table += [(int(m[1]), money(m[2]), round(int(m[1]) * money(m[2]), 2)) for m in _AT_RE.finditer(text)]
    counts = labelled or {n for n, _, _ in table} or {int(m[2]) for m in times} or ({int(first[1])} if first else set())
    if len(counts) != 1:
        return line
    count = next(iter(counts))  # not pop(): it may be the very set the labels are in
    priced = [t for t in table if t[0] == count]
    marks = [(int(m[1]), m) for m in _QTY_RE.finditer(text)] if labelled else [(int(m[2]), m) for m in times if m[1] == "×"]
    for n, m in marks:  # "Qty: 2 £359.98", or the price on the next row
        after = m[m.lastindex] if m.lastindex and "£" in m[m.lastindex] else next(iter(re.findall(r"^\s*(£\s?[\d,]+\.\d\d)(?:\s*(?:each|ea\.?))?\s*$", _next_row(text, m, rows), re.MULTILINE | re.IGNORECASE)), "")
        if after:
            priced.append((n, 0.0, money(after)))
    if first and not (labelled or table or times):  # "2 x LEGO 75367 £799.98"
        if prices := re.findall(r"£\s?[\d,]+\.\d\d", rows[0]) or re.findall(r"^\s*£\s?[\d,]+\.\d\d\s*$", "".join(rows[1:2])):
            priced.append((count, 0.0, money(prices[-1])))
    return replace(line, printed=count, priced=tuple(priced))


def _next_row(text: str, m: re.Match, rows: list[str]) -> str:
    """The row after the one a count ends: "Hobby Box × 2" and then "£629.98"."""
    if m.string is not text:  # found in one row
        at = next((n for n, row in enumerate(rows) if row is m.string), len(rows))
        return rows[at + 1] if at + 1 < len(rows) and not m.string[m.end():].strip() else ""
    rest = text[m.end():].split("\n")
    return rest[1] if len(rest) > 1 and not rest[0].strip() else ""


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def subtotals_in(text: str) -> tuple[float, ...]:
    """The goods' totals as the e-mail prints them, without those before VAT. Two orders in one e-mail have one each."""
    return tuple(money(m[2]) for m in itertools.islice(_SUBTOTAL_RE.finditer(text or ""), 50) if not _WITHOUT_TAX_RE.search(m[1]))


def is_way_of_paying(text: str, amount: float) -> bool:
    """The amount stands on a row about a gift card, points or credit."""
    said = re.compile(rf"(?<![\d.]){re.escape(f'{amount:.2f}')}(?!\d)")  # "10.00", but not in "210.00"
    return any(said.search(row.replace(",", "")) and _WAY_OF_PAYING_RE.search(row) for row in text.split("\n"))


_MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_HEADER_DATE_RE = re.compile(r"^[>\s*]{0,10}(?:date|sent)\s?:?\*?\s?:?\s?(.{6,60})$", re.IGNORECASE | re.MULTILINE)


def forwarded_date(text: str) -> date | None:
    """The day the shop's own e-mail came, from the header a mail program puts above a forwarded one ("Sent: 03 December 2026 10:15").
    Forwarded weeks later, the order would else be bought on that later day, which can be another tax year."""
    top = text[:3000]
    if not re.search(r"^[>\s*]{0,10}from\s?:?\*?\s?:", top, re.IGNORECASE | re.MULTILINE):
        return None
    return next((day for m in _HEADER_DATE_RE.finditer(top) if (day := _day_in(m[1]))), None)  # "Sent from my iPhone" may come first


def _day_in(said: str) -> date | None:
    try:
        if d := re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\.?,?\s+(\d{4})\b", said, re.IGNORECASE):
            return date(int(d[3]), _MONTHS[d[2].lower()], int(d[1]))
        if d := re.search(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", said, re.IGNORECASE):
            return date(int(d[3]), _MONTHS[d[1].lower()], int(d[2]))
        if d := re.search(r"\b(\d{4})-(\d\d)-(\d\d)\b", said):
            return date(int(d[1]), int(d[2]), int(d[3]))
        if d := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", said):
            return date(int(d[3]), int(d[2]), int(d[1]))
    except (KeyError, ValueError):
        return None
    return None


def bare(text: str) -> str:
    """An order number without its dashes and "#": "202-1234567-7654321" is 20212345677654321."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def holds(text: str, number: str) -> bool:
    """The e-mail has this order number. "N/A" is none, though "na" is in many a word."""
    return any(c.isdigit() for c in number) and len(bare(number)) >= 3 and bare(number) in bare(text)


def order_number(said: str, text: str) -> str:
    """The order number the reader gave, when the e-mail really has it. Otherwise the one the e-mail prints beside "Order", if there is
    just one: copies of an order are found by its number, so it has to be the right one."""
    said = " ".join((said or "").split()).lstrip("#").strip()[:120]
    if holds(text, said):
        return said
    amazon = set(_AMAZON_ORDER_RE.findall(text))
    labelled = {m[1].strip("-") for m in _ORDER_LABEL_RE.finditer(text)}
    printed = amazon or {n for n in labelled if any(c.isdigit() for c in n) and len(bare(n)) >= 4}
    return printed.pop() if len(printed) == 1 else said
