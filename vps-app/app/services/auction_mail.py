"""Reads eBay's saved-search e-mails, forwarded or read from a linked mailbox, into the auctions list (services/auctions.py).

The user saves a search on eBay (Brand New, Auction, UK Only) and eBay e-mails them what is newly listed. That is the whole input:
no eBay page is opened and no link in the e-mail is followed. The item's number is read out of its link, and the link we show is made
from that number.

What such an e-mail holds has changed over the years. The newest real one we have seen (eBay.com, October 2026) gives a title cut
short with "…", a price and the item's number, and nothing about bids, postage, seller or end. So everything but the number and the
title may be missing, a missing thing stays "not said" (never 0), and each is read where an e-mail does have it.

Anyone may write to a forwarding address, so the text is data: at most ``MOST`` listings, plain text only.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Auction, ProcessedEmail

logger = logging.getLogger("resell-intel.auctions")

UK = ZoneInfo("Europe/London")
MOST = 60  # listings out of one e-mail
MOST_KEPT = 500  # auctions waiting for one user; eBay's own e-mails never get near it
LONGEST_MAIL = 600_000  # letters

_EBAY_RE = re.compile(r"@(?:[\w-]+\.)*ebay\.(?:com|co\.uk|ie)\b", re.IGNORECASE)
_FORWARDED_RE = re.compile(r"(?:^|\n)[\s>*]*(?:from|de|von)\s*:\s*\**[^\n]{0,80}@(?:[\w-]+\.)*ebay\.(?:com|co\.uk|ie)\b", re.IGNORECASE)
_ITEM_RE = re.compile(r"\bebay\.[a-z]{2,3}(?:\.[a-z]{2})?/(?:ulk/)?itm/(?:[^/?#\s\"'<>]{1,200}/)?(\d{9,15})(?!\d)", re.IGNORECASE)
_SEARCH_RE = re.compile(r"https?://[^\s\"'<>]*\bebay\.[a-z.]{2,6}/sch/[^\s\"'<>]*_nkw=[^\s\"'<>]*", re.IGNORECASE)
_SUBJECT_RE = re.compile(r"^(?P<search>.+?)\s*:\s*(?:only\s+)?(?P<n>\d{1,4})\+?\s+(?:new\b\s*)?(?:match(?:es)?|items?|listings?|results?|new)\b|^\s*(?P<m>\d{1,4})\+?\s+new\b[^:]{0,20}:\s*(?P<other>.+)$", re.IGNORECASE)
_ALERT_WORDS_RE = re.compile(r"\bsaved\s+search|\bsaved_?searches\b|email_savedsearch|[?&;]_svsrch=1|\bnew\s+(?:search\s+)?(?:matches|results|listings)\b|\bmatch(?:es)?\s+your\s+search", re.IGNORECASE)
_OTHER_MAIL_RE = re.compile(r"\border\b.{0,20}\b(?:confirmed|confirmation|update|details|number)|\b(?:your|payment|purchase)\s+(?:receipt|invoice)|\boutbid\b|\byou(?:'ve|\s+have)?\s+won\b|\bdispatched\b|\bdelivered\b|\brefund\b|"
                            r"\bwatch(?:ed|ing)\s+item|\bverification\b|\bsecurity\s+code|\bpayment\s+(?:received|due)", re.IGNORECASE)
_SEE_ALSO_RE = re.compile(r"^(?:you\s+(?:might|may)\s+(?:also\s+)?(?:like|be\s+interested)|similar\s+(?:items|listings|to)|more\s+(?:items\s+)?(?:like|to\s+(?:love|explore))|recommended\b|recommendations\b|related\s+(?:items|searches)|sponsored\b|"
                          r"inspired\s+by|based\s+on\s+your|people\s+(?:also|who)|items?\s+(?:you\s+(?:might|may)|related)|popular\s+(?:right\s+now|items|in)|trending\b|also\s+(?:consider|like)|recently\s+viewed|congrats,?\s+you)", re.IGNORECASE)
_NOT_A_TITLE_RE = re.compile(
    r"^(?:view|see|show|shop|bid|place|buy|watch|open|get|go\s+to|find|learn)\b.{0,24}$|^(?:image|picture|photo)(?:\s+of)?$|^new\s+listing$|^£|^gbp|^\$|^us\s*\$|^€|^(?:free\s+)?(?:postage|delivery|p\s*&\s*p)\b|^\+\s*£|^\d+\s+bids?\b|^time\s+left|^end(?:s|ing)\b|"
    r"^\W*\d*\W*$|^https?:|^brand\s+new\W*$|^new\W*$|^auction\W*$|^or\s+best\s+offer|^from\b.{0,20}$|^item\s+(?:number|listed)\b|^(?:seller|condition|sold\s+by)\b", re.IGNORECASE)
_INVISIBLE_RE = re.compile(r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff]")
_CUT_RE = re.compile(r"\s*(?:…|\.{3})\s*$")

_MONEY = r"(?:£|gbp\s*)\s*(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,6}(?:\.\d{1,2})?)"
_MONEY_RE = re.compile(_MONEY, re.IGNORECASE)
_RANGE_RE = re.compile(r"[£$€]\s*\d[\d,.]{0,10}\s*(?:to|-|–)\s*[£$€]\s*\d", re.IGNORECASE)
_POST_WORD = r"(?:postage|post(?:\s*(?:&|and)\s*pack(?:ag)?ing)?|p\s*&\s*p|delivery|shipping)"
_FREE_POST_RE = re.compile(rf"\bfree\s+(?:uk\s+)?(?:standard\s+|economy\s+|2nd\s+class\s+|1st\s+class\s+)?{_POST_WORD}\b|\b{_POST_WORD}\s*:?\s*free\b", re.IGNORECASE)
_POST_RE = re.compile(rf"(?:\+\s*)?{_MONEY}\s*(?:for\s+|uk\s+)?{_POST_WORD}\b|\b{_POST_WORD}\s*(?:cost)?\s*:?\s*(?:\+\s*)?{_MONEY}", re.IGNORECASE)
_BIDS_RE = re.compile(r"\b(\d{1,3})\s+bids?\b", re.IGNORECASE)
_NO_BIDS_RE = re.compile(r"\bno\s+bids\b|\b(?:be\s+the\s+)?first\s+to\s+bid\b", re.IGNORECASE)
_AUCTION_RE = re.compile(r"\bauctions?\b|\bbids?\b|\bstarting\s+(?:bid|price)\b", re.IGNORECASE)
_BUY_NOW_RE = re.compile(r"\bbuy\s+it\s+now\b|\bbest\s+offer\b|\bfixed\s+price\b", re.IGNORECASE)
_CONDITION_RE = re.compile(r"\b(brand\s+new|new\s*\(other\)|new\s+other|new\s+(?:without|with)\s+(?:tags|box|defects)|opened\s*(?:-|–)\s*never\s+used|open\s+box|pre-?owned|used|(?:seller\s+|certified\s+)?refurbished|for\s+parts)\b", re.IGNORECASE)
_SELLER_RE = re.compile(r"\b(?:seller|sold\s+by)\s*:?\s*([\w.*-]{2,60})", re.IGNORECASE)
_SCORE_RE = re.compile(r"\((\d{1,3}(?:,\d{3})+|\d{1,7})\)|\bfeedback\s*(?:score)?\s*:?\s*(\d{1,3}(?:,\d{3})+|\d{1,7})\b(?!\s*(?:\.\d+)?\s*%)", re.IGNORECASE)
_PCT_RE = re.compile(r"\b(\d{1,3}(?:\.\d+)?)\s*%\s*(?:positive|feedback)|\bpositive\s*(?:feedback)?\s*:?\s*(\d{1,3}(?:\.\d+)?)\s*%", re.IGNORECASE)

_LEFT_PART = r"(?:(\d{1,2})\s*d(?:ays?)?\b\s*,?\s*)?(?:(\d{1,3})\s*h(?:(?:ou)?rs?)?\b\s*,?\s*)?(?:(\d{1,3})\s*m(?:in(?:ute)?s?)?\b)?"
_LEFT_RE = re.compile(rf"\b(?:time\s+left|ends?\s+in|ending\s+in|remaining)\s*:?\s*{_LEFT_PART}|(?<![\w.]){_LEFT_PART}\s+(?:left|remaining)\b", re.IGNORECASE)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_DAYS = {d: i for i, d in enumerate(("mon", "tue", "wed", "thu", "fri", "sat", "sun"))}
_M = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_CLOCK = r"[\s,]*(?:at\s+)?(\d{1,2})[:.](\d{2})(?::\d{2})?\s*([ap]\.?m\b)?"
_ENDS_RE = re.compile(
    rf"\bend(?:s|ing|ed)?\b(?:\s+(?:on|time|date))?\s*:?\s*(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*[\s,]+)?"
    rf"(?:(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\s-]+(?P<m>{_M})(?:[\s,-]+(?P<y>20\d\d|\d\d(?![:.\d])))?|(?P<m2>{_M})\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<y2>20\d\d))?){_CLOCK}", re.IGNORECASE)
_ENDS_DAY_RE = re.compile(rf"(?:\bend(?:s|ing)?\b\s*:?\s*|\()(?P<w>today|tonight|tomorrow|(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*){_CLOCK}", re.IGNORECASE)


@dataclass
class Listing:
    number: str
    title: str = ""
    title_cut: bool = False
    price_gbp: float | None = None
    postage_gbp: float | None = None
    bids: int | None = None
    ends_at: datetime | None = None
    seller: str = ""
    seller_score: int | None = None
    seller_pct: float | None = None
    condition: str = ""
    kind: str = ""  # auction / fixed / "" when the e-mail does not say


@dataclass
class Alert:
    search: str = ""  # what was searched for
    said: int = 0  # how many matches the e-mail speaks of; it may show fewer
    listings: list[Listing] = field(default_factory=list)


# ---- is it one? --------------------------------------------------------------------------------------------------------
def _plain(text: str) -> str:
    return " ".join(_INVISIBLE_RE.sub("", (text or "").replace("\xa0", " ")).split())


def _own_subject(subject: str) -> str:
    return re.sub(r"^(?:\s*(?:fwd?|fw|re|wg|tr)\s*:\s*)+", "", _plain(subject), flags=re.IGNORECASE)


def is_alert(sender: str, subject: str, body: str) -> bool:
    """An eBay saved-search e-mail, straight from eBay or forwarded by hand. Never an order, a receipt or an "outbid" notice."""
    body = (body or "")[:LONGEST_MAIL]
    if not (_EBAY_RE.search(sender or "") or _FORWARDED_RE.search(_tagless(body[:60_000]))):
        return False
    subject = _own_subject(subject)
    if not _ALERT_WORDS_RE.search(body) and not _ALERT_WORDS_RE.search(subject):
        return bool(_SUBJECT_RE.match(subject) and _ITEM_RE.search(body) and not _OTHER_MAIL_RE.search(subject))
    # every eBay e-mail may have a link to "Saved searches" at its foot
    return bool(_SUBJECT_RE.match(subject)) or not _OTHER_MAIL_RE.search(subject) and ("_svsrch=1" in body or "email_savedsearch" in body or bool(_ALERT_WORDS_RE.search(subject)))


def _tagless(text: str) -> str:
    return re.sub(r"<[^<>]{0,2000}>", "\n", text.replace("&lt;", "‹").replace("&gt;", "›")) if "<" in text and re.search(r"</\w", text) else text


# ---- reading it --------------------------------------------------------------------------------------------------------
def item_number(url: str) -> str:
    """The item a link leads to, also when a mail program wrapped the link in one of its own. Nothing is opened."""
    url = (url or "").strip()[:4000]
    for _ in range(4):
        m = _ITEM_RE.search(url)
        if m:
            return m.group(1)
        once_more = unquote(url)
        if once_more == url:
            return ""
        url = once_more
    return ""


_BLOCKS = {"p", "div", "td", "th", "tr", "table", "li", "ul", "ol", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "center", "blockquote", "section", "article"}


class _Reader(HTMLParser):
    """The e-mail as a list of (what, text, item) in the order they are seen: what is "words", "alt" or "link"."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.seen: list[tuple[str, str, str]] = []
        self._item, self._words, self._skip = "", [], 0

    def _flush(self) -> None:
        words = _plain("".join(self._words))
        self._words = []
        if words:
            self.seen.append(("words", words, self._item))

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self._skip += 1
        if tag in _BLOCKS or tag == "a":
            self._flush()
        if tag == "a":
            href = next((v for k, v in attrs if k == "href" and v), "")
            self._item = item_number(href)
            self.seen.append(("link", href, self._item))
        elif tag == "img" and self._item:
            alt = _plain(next((v for k, v in attrs if k == "alt" and v), ""))
            if alt:
                self.seen.append(("alt", alt, self._item))

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self._skip = max(0, self._skip - 1)
        if tag in _BLOCKS or tag == "a":
            self._flush()
        if tag == "a":
            self._item = ""

    def handle_data(self, data):
        if not self._skip:
            self._words.append(data)

    def close(self):
        super().close()
        self._flush()


_URL_RE = re.compile(r"[<\[(]?\s*(https?://[^\s<>\"'\])]+)\s*[>\])]?")


def _read_text(text: str) -> list[tuple[str, str, str]]:
    """The same for an e-mail without HTML, where a link stands after its words: "Lego 75192 New<https://www.ebay.co.uk/itm/…>"."""
    seen: list[tuple[str, str, str]] = []
    before = ""
    for line in text.splitlines():
        at, words = 0, ""
        for m in _URL_RE.finditer(line):
            words = _plain(line[at:m.start()]).strip("[]*|>• ") or before
            number = item_number(m.group(1))
            seen.append(("link", m.group(1), number))
            if number and words:
                seen.append(("words", words, number))
            elif words and words != before:
                seen.append(("words", words, ""))
            at, before = m.end(), ""
        rest = _plain(line[at:]).strip("|>• ")
        if rest:
            seen.append(("words", rest, ""))
            before = rest
    return seen


def read_alert(subject: str, body: str, received: datetime | None = None, by_hand: bool = False) -> Alert:
    """``body``: the HTML when there is one, or the text with its links still in it. ``by_hand``: forwarded by the user, so "2h left" was
    said some time before ``received`` and is not used."""
    body = (body or "")[:LONGEST_MAIL]
    if re.search(r"<(?:html|body|table|div|a|p)\b[^>]*>", body[:20_000], re.IGNORECASE):
        reader = _Reader()
        reader.feed(body)
        reader.close()
        seen = reader.seen
    else:
        seen = _read_text(body)

    alert = Alert()
    m = _SUBJECT_RE.match(_own_subject(subject))
    if m:
        alert.search, alert.said = _plain(m.group("search") or m.group("other") or "")[:200], int(m.group("n") or m.group("m") or 0)
    filters: dict[str, list[str]] = {}
    words: dict[str, list[str]] = {}
    titles: dict[str, list[str]] = {}
    current = ""
    for what, text, item in seen:
        if what == "link":
            if not filters and _SEARCH_RE.search(text):
                filters = parse_qs(urlsplit(text).query)
            if item:
                current = item
                if item not in words and len(words) >= MOST:
                    break
                words.setdefault(item, [])
            continue
        if what == "words" and _SEE_ALSO_RE.match(text) and words:
            break  # eBay's suggestions follow, which nobody searched for
        if item and not _NOT_A_TITLE_RE.search(text):
            titles.setdefault(item, []).append(re.sub(r"^(?:image|picture|photo)\s+of\s+", "", text, flags=re.IGNORECASE))
        if what == "words" and current:
            words[current].append(text)
    if filters.get("_nkw"):
        alert.search = _plain(filters["_nkw"][0])[:200]

    base = (received or datetime.now(timezone.utc)).astimezone(UK)
    for number, said in words.items():
        found = titles.get(number, [])
        if not found:  # its title is not part of the link: the first words after it that could be one
            found = [t for t in said if len(t) >= 12 and not _NOT_A_TITLE_RE.search(t)][:1]
        if not found:
            continue
        title = max(found, key=lambda t: (len(_CUT_RE.sub("", t)), not _CUT_RE.search(t)))
        rest = " | ".join(t for t in said if t not in found)[:1500]
        one = _facts(rest, base, by_hand)
        one.number, one.title_cut, one.title = number, bool(_CUT_RE.search(title)), _CUT_RE.sub("", title)[:300]
        if not one.kind and "1" in filters.get("LH_Auction", ()):
            one.kind = "auction"
        if not one.condition and filters.get("LH_ItemCondition") in (["1000"], ["3"]):
            one.condition = "Brand New"
        alert.listings.append(one)
    if alert.said and len(alert.listings) > alert.said:
        alert.listings = alert.listings[:alert.said]
    return alert


def _number(text: str) -> float:
    return float(text.replace(",", ""))


def _facts(text: str, base: datetime, by_hand: bool) -> Listing:
    one = Listing(number="")
    if _FREE_POST_RE.search(text):
        one.postage_gbp = 0.0
    else:
        m = _POST_RE.search(text)
        if m:
            one.postage_gbp = _number(m.group(1) or m.group(2))
    without_post = _POST_RE.sub(" ", text)
    m = _MONEY_RE.search(without_post)
    if m:
        one.price_gbp = _number(m.group(1))
    m = _BIDS_RE.search(text)
    one.bids = int(m.group(1)) if m else 0 if _NO_BIDS_RE.search(text) else None
    if one.bids is not None:
        one.kind = "auction"
    elif _RANGE_RE.search(without_post):
        one.kind = "fixed"  # a choice of sizes or colours: never an auction
    elif _BUY_NOW_RE.search(text):
        one.kind = "auction" if _AUCTION_RE.search(text) else "fixed"
    elif _AUCTION_RE.search(text):
        one.kind = "auction"
    m = _CONDITION_RE.search(text)
    if m:
        one.condition = " ".join(m.group(1).split()).capitalize()
    m = _SELLER_RE.search(text)
    if m:
        one.seller = m.group(1)[:80]
        m = _SCORE_RE.search(text, m.end())
        if m:
            one.seller_score = int(_number(m.group(1) or m.group(2)))
    m = _PCT_RE.search(text)
    if m:
        pct = float(m.group(1) or m.group(2))
        one.seller_pct = pct if pct <= 100 else None
    one.ends_at = end_time(text, base, by_hand)
    return one


def _clock(day: datetime, hour: str, minute: str, half: str | None) -> datetime | None:
    h, m = int(hour), int(minute)
    if half:
        h = h % 12 + (12 if half.lower().startswith("p") else 0)
    if h > 23 or m > 59:
        return None
    return day.replace(hour=h, minute=m, second=0, microsecond=0, fold=0)


def end_time(text: str, base: datetime, by_hand: bool = False) -> datetime | None:
    """When it ends, in UTC, from what the e-mail says in UK time. ``base``: when the e-mail was sent."""
    base = base.astimezone(UK)
    ends = None
    m = _ENDS_RE.search(text)
    if m:
        day, month, year = int(m["d"] or m["d2"]), _MONTHS[(m["m"] or m["m2"])[:3].lower()], m["y"] or m["y2"]
        hour, minute, half = m.groups()[-3:]
        for y in ([int(year) % 100 + 2000] if year else [base.year, base.year + 1]):
            try:
                ends = _clock(base.replace(year=y, month=month, day=day), hour, minute, half)
            except ValueError:
                ends = None
            if ends is not None and (year or ends > base - timedelta(days=40)):
                break
    elif not by_hand:
        m = _ENDS_DAY_RE.search(text)
        if m:
            word, (hour, minute, half) = m["w"].lower(), m.groups()[-3:]
            ahead = 0 if word in ("today", "tonight") else 1 if word == "tomorrow" else (_DAYS[word[:3]] - base.weekday()) % 7
            ends = _clock(base + timedelta(days=ahead), hour, minute, half)
            if ends is not None and ends < base and word not in ("today", "tonight", "tomorrow"):
                ends += timedelta(days=7)
        else:
            for m in _LEFT_RE.finditer(text):
                left = [int(x or 0) for x in (m.groups()[:3] if any(m.groups()[:3]) else m.groups()[3:])]
                if any(left):
                    ends = base.astimezone(timezone.utc) + timedelta(days=left[0], hours=left[1], minutes=left[2])
                    break
    if ends is None:
        return None
    ends = ends.astimezone(timezone.utc)
    return ends if ends < base + timedelta(days=40) else None


# ---- keeping it --------------------------------------------------------------------------------------------------------
def store(db: Session, user_id: int, listings: list[Listing], *, source: str, search: str, seen_at: datetime) -> int:
    """New auctions are added, known ones brought up to date with what is said now; a thing not said this time stays as it was.
    Returns how many are new. ``db`` is not committed."""
    new, room = 0, MOST_KEPT - len(db.scalars(select(Auction.id).where(Auction.user_id == user_id)).all())
    known = {a.item_number: a for a in db.scalars(select(Auction).where(Auction.user_id == user_id, Auction.item_number.in_([x.number for x in listings])))}
    for one in listings:
        row = known.get(one.number)
        if row is None:
            if room <= 0:
                break
            row = known[one.number] = Auction(user_id=user_id, item_number=one.number, first_seen_at=seen_at, seen_at=seen_at, title="", kind="")
            db.add(row)
            new, room = new + 1, room - 1
        elif row.seen_at is not None and seen_at < (row.seen_at if row.seen_at.tzinfo else row.seen_at.replace(tzinfo=timezone.utc)):
            continue  # an older e-mail read late
        if one.title and (not row.title or row.title_cut or not one.title_cut) and (one.title != row.title or one.title_cut != row.title_cut):
            row.title, row.title_cut, row.checked_at = one.title, one.title_cut, None  # which product it is has to be asked again
        for name in ("price_gbp", "postage_gbp", "bids", "ends_at", "seller", "seller_score", "seller_pct", "condition", "kind"):
            value = getattr(one, name)
            if value not in (None, ""):
                if name in ("condition", "kind") and value != getattr(row, name):
                    row.checked_at = None
                setattr(row, name, value)
        if search and not row.searched_for:
            row.searched_for = search[:200]
        row.source, row.seen_at = source, seen_at
    return new


def take(session_factory: sessionmaker[Session], user_id: int, *, sender: str, subject: str, body: str, message_id: str, received: datetime | None = None) -> int | None:
    """Keep the listings of a saved-search e-mail; how many were new. None when it is no such e-mail, and belongs to the order reader."""
    if not is_alert(sender, subject, body):
        return None
    now = datetime.now(timezone.utc)
    sent = received.replace(tzinfo=timezone.utc) if received is not None and received.tzinfo is None else received
    sent = min(sent, now) if sent is not None and sent > now - timedelta(days=30) else now
    try:
        alert = read_alert(subject, body, sent, by_hand=not _EBAY_RE.search(sender or ""))
    except Exception:  # anyone can write to a forwarding address: one odd e-mail must not be sent again and again
        logger.exception("A saved-search e-mail of user %s could not be read", user_id)
        alert = Alert()
    with session_factory() as db:
        new = store(db, user_id, [replace(x, seller=_plain(x.seller)) for x in alert.listings], source="email", search=alert.search, seen_at=sent)
        db.add(ProcessedEmail(user_id=user_id, internet_message_id=message_id, is_purchase=False, subject=_plain(subject)[:300]))
        db.commit()
    return new
