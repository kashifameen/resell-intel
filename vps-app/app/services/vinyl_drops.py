"""Numbered and limited pressings from two UK record labels' own shops, told the hour they turn up.

Bad World and Blood Records press their own editions of new albums (liquid-filled, zoetrope, hand-numbered), sell them once and
do not press them again. On 24 Dec 2026 only 4 of the 111 records on Bad World's list were still to be had. So the useful thing
is to be told at once, not to be told a price: a record nobody has yet has no eBay sales, and asking for them would only use up
a search. The alert says exactly that and promises no profit. A record that comes back after weeks does get its price looked up,
in the ordinary queue and within the ordinary limits.

What each shop allows (robots.txt, 24 Dec 2026):

* Bad World: everything we need. Its public product list is read once an hour like any other shop's.
* Blood Records: not its product lists, nor "/products/<name>.js", but its sitemap and its product pages. So the sitemap is read
  once an hour and then only the pages of records that are new on it, a handful at most.

Open editions are left out: a record counts only when its own page says it is numbered, limited or pressed for this label alone.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import User
from app.services.checkout import cart_url
from app.services.watchlist import WatchHit

logger = logging.getLogger("resell-intel.vinyl-drops")

AT_ONCE = 3  # more records than this from one read: one message for all of them
_RECORD_RE = re.compile(r"\b(?:vinyl|\d?x?lps?|picture\s+disc|pressed|pressing|splatter|swirl|liquid|(?:7|10|12)\s?(?:\"|”|''|-?inch))", re.IGNORECASE)
# What it is, at the end of its name or its type: "Bicep Tour T-Shirt", "Slug (Cassette)". Not "Magical Mystery Tour" or "LP + Signed Poster"
_NOT_A_RECORD_RE = re.compile(r"\b(?:t-?shirt|tee|hoodie|tote(?:\s+bag)?|slipmat|cassette|cd|poster|gift\s*card|tickets?|mystery\s+(?:box|record|bundle|vinyl|lp))s?\b", re.IGNORECASE)
_WITH_IT_RE = re.compile(r"(?:\+|&|\bwith\b|\bincl\w*|\bplus\b).*$", re.IGNORECASE)
_WORN_RE = re.compile(r"\b(?:b[\s-]?grade|ex[\s-]?display|pre[\s-]?owned|second[\s-]?hand|used|test\s+press(?:ing)?s?\s+\(used\)|(?:dented|bumped|creased|damaged)\s+(?:sleeve|corner|copy|copies|box|stock)|\((?:damaged|dented|bumped|creased)\))\b", re.IGNORECASE)
_YEAR = r"(?:19[5-9]\d|20(?:0[1-9]|[1-3]\d))\b(?!\s+(?:numbered\s+|hand-?numbered\s+)?(?:copies|units))"  # "one of 2024's best", "a pressing of 1994's classic"
_NUMBER = r"(\d{1,2},\d{3}|\d{2,5})\b(?!\s*(?:%|min|hour|day|track|song|year|gram|g\b|rpm|per\b|each\b|a\s+(?:person|customer)))"
_COPIES_RE = re.compile(rf"\b(?:limited\s+to|limited:|(?:edition|pressing|run|one)\s+of(?!\s+(?:just\s+|only\s+)?{_YEAR}))\s+(?:just\s+|only\s+)?{_NUMBER}"
                        r"|\b(?:just|only)\s+(\d{1,2},\d{3}|\d{2,5})\s+(?:copies|units|made|pressed|worldwide|available)\b"
                        r"|\b(\d{1,2},\d{3}|\d{2,5})\s+(?:numbered\s+|hand-?numbered\s+)?(?:copies|units)\s+(?:only|worldwide|made|pressed)\b", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"\b(?:hand[\s-]?|individually\s+|foil[\s-]?)?numbered\b|\bstamped\s+with\s+its\s+(?:own\s+)?number\b", re.IGNORECASE)
_LIMITED_RE = re.compile(r"\blimited[\s-]+(?:\w+[\s-]+){0,2}(?:edition|press(?:ing)?|run|vinyl|lp|copies|quantit)", re.IGNORECASE)
# "exclusive 'Atlantic Red' liquid-filled LP" and "pressed to flower filled LP with pull-out booklet via Bad World", but not "vinyl LP with an
# exclusive interview", "recorded exclusively at Abbey Road" or "black vinyl LP. Shipped by Bad World"
_EXTRAS = r"(?:interview|poster|postcard|show|access|content|print|photo|booklet|bonus|tracks?|demo|artwork|offer|pre\s?sale|merch|footage|live|video|recorded|at|available|shipp\w+|sold|order\w*|delivered|in\s+stock|standard)\b"
_FEW_WORDS = rf"(?:(?!{_EXTRAS})[^\s.;!?]+\s+){{0,7}}?"
_ON = r"(?:\s+(?!(?:available|shipp\w+|sold|order\w*|delivered|out\s+now)\b)[^\s.;!?]+){0,9}?,?\s+"
_PRESSED = r"(?:press(?:ing|ed)|reissued|edition|variant|vinyl|colou?r(?:way)?|splatter|zoetrope|liquid|lp2?|disc|sleeve)\b"
_NOT_SO_RE = re.compile(r"\b(?:not|no|non|isn'?t|aren'?t|without|un|after|since|once|previous(?:ly)?|sold[\s-]out)\b(?:[\s-]+\w+){0,3}[\s-]*$", re.IGNORECASE)
_JSON_LD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ROW_RE = re.compile(r"</?(?:p|li|ul|ol|div|h\d|tr|td|table|br)\b[^>]*>", re.IGNORECASE)  # each ends what was said before it


def _says(pattern: re.Pattern, text: str) -> re.Match | None:
    """The first match that the words before it do not deny: "this edition is not numbered", "after the limited edition sold out"."""
    m = pattern.search(text)
    for _ in range(20):
        if m is None or not _NOT_SO_RE.search(re.split(r"[.!?;:•|]|\s[-–—]\s", text[max(0, m.start() - 60):m.start()])[-1]):
            return m
        m = pattern.search(text, m.start() + 1)
    return None


def is_new_record(title: str, kind: str = "") -> bool:
    """A new record by its name, whatever else its album is called ("Talking Book", "Damaged"). Its price does not matter: this is an
    announcement and uses no search."""
    name = _WITH_IT_RE.sub("", title)
    return not (_NOT_A_RECORD_RE.search(name) and not _RECORD_RE.search(name)) and not _WORN_RE.search(title) \
        and not re.search(r"\b(?:event|ticket|gift\s*card|digital|clothing|t-?shirt|hoodie|book|poster|cd|cassette)s?\b", re.sub(r"(?i)vinyl.*", "", kind), re.IGNORECASE)


def limited_pressing(title: str, about: str, label: str) -> str:
    """"numbered, limited to 500 copies" in the shop's own words, or "" for an open edition or something that is no record."""
    text = " ".join(html.unescape(_TAG_RE.sub(" ", _ROW_RE.sub(" . ", about[:60_000]))).split())[:20_000]
    if not is_new_record(title) or not _RECORD_RE.search(f"{title} {text}"):
        return ""
    copies, both = _says(_COPIES_RE, text), f"{title}. {text}"
    said = [w for w in ("numbered" if _says(_NUMBERED_RE, both) else "", f"limited to {next(g for g in copies.groups() if g)} copies" if copies else "") if w]
    if said:
        return ", ".join(said)
    if _says(_LIMITED_RE, both):
        return "limited edition"
    plain = re.sub(r"[-\s]+", " ", re.sub(r"['‘’\"“”]", "", re.sub(r"\s[-–—]\s", ". ", text)))
    name = re.escape(label.replace("-", " "))
    alone = re.compile(rf"\bexclusiv(?:e|ely)\s+{_FEW_WORDS}{_PRESSED}|\b{_PRESSED}{_ON}(?:via|exclusive(?:ly)?\s+(?:to|for|at|from|via|on))\s+{name}\b"
                       rf"|(?:^|[.!;:•|]\s{{0,3}})exclusive(?:ly)?\s+(?:to|for|at|from|via|on)\s+{name}\b"
                       rf"|\b{_PRESSED}\s+(?:only\s+)?(?:for|from|by)\s+{name}\b|\b{name}(?:s)?\s+(?:exclusive|{_FEW_WORDS}{_PRESSED})", re.IGNORECASE)
    return f"pressed only for {label}" if _says(alone, plain) else ""


def pressing_title(title: str, label: str) -> str:
    """The label's name belongs in the title: it is what eBay sellers write, and what keeps the ordinary edition's prices out."""
    return title if label.lower() in title.lower() else f"{title} - {label} Vinyl"


def record_page(url: str, page: str, label: str) -> dict[str, Any] | None:
    """One record from its own page (the schema.org data in it), as the shop watcher keeps products. None when it is no record."""
    for block in _JSON_LD_RE.findall(page or ""):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("@type") != "Product" or not data.get("name"):
            continue
        offers = data.get("offers")
        offers = [o for o in (offers if isinstance(offers, list) else [offers]) if isinstance(o, dict) and o.get("priceCurrency") == "GBP"]
        priced = []
        for offer in offers:
            try:
                price = float(offer.get("price"))
            except (TypeError, ValueError):
                continue
            if 0 < price < 10_000:
                priced.append((price, str(offer.get("availability") or "").rsplit("/", 1)[-1] in ("InStock", "PreOrder", "LimitedAvailability"),
                               str(offer.get("url") or "")))
        if not priced:
            return None
        price, available, offer_url = min([p for p in priced if p[1]] or priced)
        variant = re.search(r"[?&]variant=(\d+)", offer_url) if len(priced) == 1 else None
        image = data.get("image")
        title = " ".join(html.unescape(str(data["name"])).replace("’", "'").split())
        return {"id": url.rstrip("/").rsplit("/", 1)[-1], "title": pressing_title(title, label)[:250], "url": url, "price": price, "was": None,
                "available": available, "cart": cart_url(url, variant[1] if variant else ""), "mixed": len({p[0] for p in priced}) > 1,
                "image": str((image[0] if isinstance(image, list) and image else image) or ""), "type": str(data.get("category") or ""), "published": "",
                "pressing": limited_pressing(title, str(data.get("description") or ""), label)}
    return None


class VinylDrops:
    """Tells every user who takes alerts about new limited pressings. No eBay search and no AI."""

    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], notify: Callable[[WatchHit], Awaitable[Any]]) -> None:
        self.settings, self.session_factory, self.notify = settings, session_factory, notify

    async def __call__(self, shop: str, base_url: str, channel: str, products: list[dict[str, Any]]) -> set[str]:
        """The pages of the records that somebody was told about. Never raises."""
        told: set[str] = set()
        try:
            hits = [{"term": p["title"], "title": p["pressing"], "price_gbp": p["price"], "url": p["url"], "cart_url": p.get("cart", "")} for p in products]
            if len(hits) > AT_ONCE:
                names = "\n".join(f"{p['title'].removesuffix(' - ' + shop + ' Vinyl')}: £{p['price']:.2f}" for p in products[:8])
                more = f"\nand {len(products) - 8} more" if len(products) > 8 else ""
                hits = [{"term": f"{len(products)} records at {shop}", "title": names + more, "price_gbp": None, "url": base_url, "cart_url": ""}]
            pages = [{p["url"]} for p in products] if len(hits) == len(products) else [{p["url"] for p in products}]
            for user_id in self._who():
                for hit, about in zip(hits, pages):
                    if await self.notify(WatchHit(item_id=0, user_id=user_id, target_price_gbp=None, was_price_gbp=None, shop=shop, channel_name=channel,
                                                      source="drop", **hit)) is not False:
                        told |= about
        except Exception as exc:
            logger.warning("Could not tell about new records at %s: %s", shop, exc)
        return told

    def _who(self) -> list[int]:
        from app.services.worker import get_or_create_runtime_settings

        with self.session_factory() as db:
            return [user.id for user in db.execute(select(User).order_by(User.id.asc())).scalars().all()
                    if get_or_create_runtime_settings(db, self.settings, user.id).notify_high_roi]
