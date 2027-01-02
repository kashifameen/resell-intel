"""Raffle scanner: UK raffles / ballots / draws for new releases, valued WITHOUT sold prices.

A raffle is usually the first time a product is released, so no sales exist yet: we never look up sold prices.
Valuation, cheapest first:
  1. the extraction model reads title, retailer, retail price, close time, entry link and release date;
  2. free demand hint: eBay UK *active* listing count and asking prices (pre-orders / "in hand"), labelled as asks;
  3. one Google-Search-grounded research-model call per raffle: hype and expected resale for a NEW release
     (pre-order/StockX-style asks, sell-out speed, allocation, how comparable past releases resold).
Est. profit uses the LOW end of the resale range. A highly hyped release that breaks even there is judged on the middle.

A post that names a hyped product, its price and the shop's page (a launch draw for a £315 hobby box, say) is first priced
from eBay sales like any other post, because such boxes sell on eBay the same day; the guess above is only for when eBay has
none. Until 23 Dec it was not, and the 2026 Topps Chrome Marvel Studios hobby box went by without an alert.

Raffles whose research is paused by the AI budget are listed as
"valued later" and picked up when allowance is released.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import AppSettings, Raffle, User
from app.schemas import IngestPayload, NormalizedLead
from app.services import streetwear
from app.services.ai_budget import AIBudgetExceeded
from app.services.blocked_log import tidy
from app.services.ebay_uk import fetch_ebay_uk_active_asks
from app.services.link_checker import unwrap_affiliate
from app.services.fast_price import NO_PROFIT_AT_BEST
from app.services.monitor_embed import read_monitor_post
from app.services.mutes import is_muted
from app.services.normalizer import (
    PRICE_REGEX,
    URL_REGEX,
    _hash,
    collect_image_urls,
    content_fingerprint,
    flatten_payload,
    is_excluded_category,
    normalize_ingest_payload,
)
from app.services.prefilter import is_hyped_offer
from app.services.price_basis import AI_ESTIMATE, ASK_ESTIMATE
from app.services.product_key import plain_title, product_key
from app.services.product_memory import KNOWN_LOSER, REPEAT_DRAW, REPEAT_HOURS, post_title
from app.services.shop_list import known_shop
from app.services.safe_web import host_of, split_url

logger = logging.getLogger("resell-intel.raffles")
LONDON = ZoneInfo("Europe/London")

RAFFLE_RE = re.compile(
    r"\b(?:raffles?|ballots?|prize\s+draws?|draws?\s+(?:open|live|closes?|ends?)|entries\s+(?:close|open|end)\w*"
    r"|enter\s+(?:now|here|via(?!\s+(?:top\s?cashback|quidco|rakuten))|the\s+draw)|in-?store\s+raffle|online\s+raffle|launch\s+draw)\b",
    re.IGNORECASE,
)
# "No raffle, first come first served", "Raffle: no": the shop says that there is none. The "no" has to be about the raffle itself: "Do not miss
# the raffle", "Now or never: raffle" and "Not FCFS: raffle" are raffles. "Raffles & drops" with nothing after it is what a group calls itself
_NO_RAFFLE_RE = re.compile(r"\b(?:no(?:\s+(?:longer|more))?|not|never|without|isn'?t|won'?t|instead\s+of|rather\s+than|scrapped|cancelled|(?<!not\s)(?<!n't\s)(?<!\bdont\s)(?<!\bcant\s)(?:skip|avoid))\s+"
                           r"(?:\w+\s+n?or\s+)?(?:(?:going\s+to\s+)?be\s+|need\s+to\s+(?:enter\s+)?)?(?:(?:a|an|any|the|this)\s+)?$", re.IGNORECASE)
_RAFFLE_NO_RE = re.compile(r"^\s*(?::|-|=)?\s*(?:no|none|n/a|false)\W*$|^(?:\s*(?:&|and|\+|/|,)\s*(?:drops|releases|restocks|deals|monitors|alerts))+\W*$", re.IGNORECASE)
_ENTER_RE = re.compile(r"enter\s+(?:now|here|via)", re.IGNORECASE)
_RAFFLE_CHANNEL_RE = re.compile(r"raffle|ballot|draws?\b|launch", re.IGNORECASE)
_TO_WIN_RE = re.compile(r"\b(?:entr(?:y|ies|ants?)|to\s+win|winners?|chance\s+to|draws?|clos(?:es?|ing)(?!\s+(?:to|down))|at\s+random|random\s+selection"
                        r"|wins?|competitions?|prizes?|giveaways?)\b", re.IGNORECASE)
# Amazon UK and Nintendo let people ask for the chance to buy their most wanted things. Asking is free, as in a launch draw
INVITE_RE = re.compile(
    r"\b(?:request(?:ing)?|sign\s+up)(?:\s+for)?(?:\s+(?:an?|your))?\s+(?:invites?|invitations?)\b|\brequest\s+to\s+be\s+invited\b|\bby\s+invit(?:e|ation)\b"
    r"|\binvit(?:e|ation)s?[\s-]+only\b(?!\s+(?:cook|group|server|discord|communit|club|member|chat|access))"
    r"|\b(?:opened|open|live)\s+invit(?:e|ation)s?\b|\binvit(?:e|ation)s?[^\w\n]{1,6}(?:are\s+|is\s+)?(?:now\s+)?(?:open|live|opened|available|requests?|required|needed|drops?)\b"
    r"|\binvitation\s+to\s+(?:buy|purchase)\b|\bregister\s+(?:your\s+|my\s+)?interest\b|\bamazon(?:\s+uk)?\s+invit(?:e|ation)s?\b",
    re.IGNORECASE,
)
# "No longer invite only", "invitation requests are now closed", and invitations to other things than a purchase
_BEFORE_NO_RE = re.compile(r"\b(?:no\s+longer|not|no|without|previously|discord|servers?|party|birthday|wedding|private|tickets?)\b(?:\W+\w+){0,2}\W*$|\b(?:was|were)\W*$", re.IGNORECASE)
_AFTER_NO_RE = re.compile(r"^(?:\W+\w+){0,3}?\W+(?:closed|ended|expired|over|discord|servers?|friends|tickets?|events?|groups?|communit\w+)\b|^\s+to\s+(?:our|my|join|prime(?!\s+members))\b",
                          re.IGNORECASE)
_NO_PRODUCT_RE = re.compile(r"\b(?:tickets?|championships?|tournaments?|nintendo\s+direct|event)\b|\b(?:party|birthday|wedding|christening)\b.*\binvit|\bpack\s+of\b.*\binvit"
                            r"|\binvit(?:e|ation)s?\s+(?:cards?|packs?|with\s+envelopes)\b", re.IGNORECASE)
_FOREIGN_AMAZON_RE = re.compile(r"https?://(?:[\w-]+\.)*amazon\.(?!co\.uk\b)", re.IGNORECASE)
_NOT_THE_POST_RE = re.compile(r"^(?:Footer|Author):", re.IGNORECASE)  # the group's own name: "ResellPro UK | Invite Only"
PRODUCT_SIGNAL_RE = re.compile(r"\b(?:release|releases|launch|drop|retail|rrp|edition|limited|exclusive|collab)\b", re.IGNORECASE)
COMMUNITY_GIVEAWAY_RE = re.compile(r"\b(?:giveaway|react\s+to\s+enter|server\s+boost|invite\s+\d+)\b", re.IGNORECASE)


_AMAZON_SHORT_RE = re.compile(r"https?://(?:amzn\.(?:to|eu)|a\.co)/", re.IGNORECASE)


def _says_raffle(text: str, channel: str = "") -> bool:
    """Raffle words about this product: not the group's own name, not "no ballot this time", and "Enter via the app" beside a price only
    next to a word of winning, a closing time or in a raffle channel. When in doubt it is a raffle: its priced twin is checked on eBay all the same
    (routers/ingest.py), and a draw taken for an ordinary deal is told as "buy now", or thrown away when it names no price."""
    text = re.sub(r"\bno\.\s*(?=\d)", "no ", text.replace("’", "'"), flags=re.IGNORECASE)  # "Raffle No. 3 is open" is one sentence
    only_enter = bool(PRICE_REGEX.search(text)) and not _TO_WIN_RE.search(text) and not _RAFFLE_CHANNEL_RE.search(channel) and parse_closes_at(text) is None
    for line in text.splitlines():
        if _NOT_THE_POST_RE.match(line.strip()):
            continue
        for part in re.split(r"(?<=[.!?;])\s+|\s[|•]\s", line):
            for m in RAFFLE_RE.finditer(part):
                if only_enter and _ENTER_RE.fullmatch(m[0]):
                    continue
                before = re.split(r"\s[-–—]\s|,\s", part[max(0, m.start() - 80):m.start()])[-1]
                if not _NO_RAFFLE_RE.search(before) and not _RAFFLE_NO_RE.search(part[m.end():]):
                    return True
    return False


def is_raffle_post(text: str, urls: list[str], channel: str = "") -> bool:
    """A shop raffle/ballot for a product: raffle wording plus a product signal; not a Discord community giveaway."""
    if not text or not _says_raffle(text, channel):
        return False
    if COMMUNITY_GIVEAWAY_RE.search(text) and not urls:
        return False
    return bool(urls or PRICE_REGEX.search(text) or PRODUCT_SIGNAL_RE.search(text))


# ---------------------------------------------------------------------------------------------- close time
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_CLOSE_RE = re.compile(
    r"\b(?:clos(?:es|ing)|ends?|ending|deadline|entries\s+close|until|till)\b(?:\s+(?:at|on|by))?\s*(?P<rest>[^\n]{0,60})",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?\b", re.IGNORECASE)
_DATE_NUM_RE = re.compile(r"\b(?P<d>\d{1,2})[/.](?P<mo>\d{1,2})(?:[/.](?P<y>\d{2,4}))?\b")
_DATE_TXT_RE = re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon>[a-z]{3})[a-z]*\b", re.IGNORECASE)


# The monitors' own way: "Raffle End: <t:1798563600>"
_CLOSE_STAMP_RE = re.compile(r"\b(?:ends?|clos(?:es?|ing))\b[^\n<\w]{0,12}<t:(\d{9,11})(?::[a-z])?>", re.IGNORECASE)


def _closing_stamp(text: str | None) -> datetime | None:
    stamp = _CLOSE_STAMP_RE.search(text or "")
    return datetime.fromtimestamp(int(stamp[1]), timezone.utc) if stamp else None


def parse_closes_at(text: str, now: datetime | None = None) -> datetime | None:
    """Close time from phrases like "closes 18:00", "ends tomorrow 9am", "entries close 15/12 23:59",
    "closing Friday 10am", "closes 14 Dec 6pm". UK local time, returned in UTC. None if not stated."""
    now = (now or datetime.now(timezone.utc)).astimezone(LONDON)
    if stamp := _closing_stamp(text):
        return stamp
    m = _CLOSE_RE.search(text or "")
    if not m:
        return None
    rest = m.group("rest").lower()
    day = None
    dm = _DATE_NUM_RE.search(rest)
    dt = _DATE_TXT_RE.search(rest)
    try:
        if dm:
            year = int(dm.group("y")) if dm.group("y") else now.year
            year = year + 2000 if year < 100 else year
            day = datetime(year, int(dm.group("mo")), int(dm.group("d")), tzinfo=LONDON)
            rest = rest.replace(dm.group(0), " ")
        elif dt and dt.group("mon")[:3] in _MONTHS:
            day = datetime(now.year, _MONTHS[dt.group("mon")[:3]], int(dt.group("d")), tzinfo=LONDON)
            rest = rest.replace(dt.group(0), " ")
    except ValueError:
        day = None
    if day is None:
        if "tomorrow" in rest:
            day = now + timedelta(days=1)
        elif "tonight" in rest or "today" in rest:
            day = now
        else:
            for i, name in enumerate(_WEEKDAYS):
                if name in rest or re.search(rf"\b{name[:3]}\b", rest):
                    day = now + timedelta(days=(i - now.weekday()) % 7)
                    break
    tm = None
    for cand in _TIME_RE.finditer(rest):
        if cand.group("m") or cand.group("ap"):
            tm = cand
            break
    if tm is None and day is None:
        return None
    hour, minute = (23, 59) if tm is None else (int(tm.group("h")), int(tm.group("m") or 0))
    if tm is not None and tm.group("ap"):
        ap = tm.group("ap").lower()
        hour = hour % 12 + (12 if ap == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    base = day or now
    when = datetime(base.year, base.month, base.day, hour, minute, tzinfo=LONDON)
    if day is None and when < now:  # "closes 9am" said after 9am means tomorrow
        when += timedelta(days=1)
    if day is not None and dm is None and dt is not None and when < now - timedelta(days=1):
        when = when.replace(year=when.year + 1)  # "closes 3 Jan" seen in December
    return when.astimezone(timezone.utc)


# ---------------------------------------------------------------------------------------------- ingest side
_OUT_RE = re.compile(r"\bPre-order: (?:sent out for its release on (\d{1,2} [A-Z][a-z]{2} \d{4})|its release date is not given)")


def preorder_out(text: str) -> str:
    """"30 Dec 2026" when the draw is a pre-order whose release date is known (services/topps_launches.py says so), else ""."""
    found = _OUT_RE.search(text or "")
    return (found[1] or "") if found else ""


def preorder_note(text: str) -> str:
    """What to add to an alert for a draw that is a pre-order, else ""."""
    if not _OUT_RE.search(text or ""):
        return ""
    out = preorder_out(text)
    return ". A pre-order: " + (f"it is sent out for its release on {out}" if out else "it comes later, on a date the page does not give")


def raffle_lead(payload: IngestPayload) -> NormalizedLead | None:
    """A NormalizedLead(kind="raffle") when the post is a shop raffle (not shoes/tickets), else None."""
    text, urls = flatten_payload(payload)
    if not is_raffle_post(text, urls, payload.channel_name) or is_excluded_category(text, urls):
        return None
    lead = _as_draw(payload, text, urls)
    lead.by_invitation = is_invite_text(text)
    return lead


def is_invite_text(text: str) -> bool:
    """An invitation to buy, in words that do not say it is over and are about nothing else."""
    for line in (text or "").splitlines():
        if _NOT_THE_POST_RE.match(line.strip()):
            continue
        for part in re.split(r"(?<=[.!?;])\s+|\s[|•]\s", line):
            for m in INVITE_RE.finditer(part):  # only the words around it: a post can be one long line
                before, after = re.split(r"\s[-–—]\s", part[max(0, m.start() - 80):m.start()])[-1], re.split(r"\s[-–—]\s", part[m.end():m.end() + 80])[0]
                if not _BEFORE_NO_RE.search(before) and not _AFTER_NO_RE.search(after):
                    return True
    return False


_OVER_RE = re.compile(
    r"\b(?:raffles?|ballots?|draws?|lottery|entries|entry|registrations?|sign[\s-]?ups?|invit(?:e|ation)s?(?: requests?)?)\b(?:\s+(?:is|are|has|have|now|been|already|for\s+this))*[\s:–—-]+(?:closed|ended|over(?!\s*\d|\s+\w)|finished|expired)\b"
    r"|\bwinners?\s+(?:have|has)\s+(?:now\s+|already\s+|all\s+)?been\s+(?:drawn|announced|notified|picked|contacted|chosen|selected)\b"
    r"|\bregister\s+(?:your\s+|my\s+)?interest\b[^.!?\n]{0,60}\b(?:back|restock\w*|in\s+stock|returns?|available\s+again)\b", re.IGNORECASE)
_STILL_OPEN_RE = re.compile(
    r"\b(?:enter|sign\s?up|register|apply)\s+(?:now|here|by|before|until|today|below|via)\b|\b(?:open|opens|opening|closes|closing|ends|ending)\s+(?:now|until|till|at|on|in|today|tomorrow|tonight|soon|\w+day|\d)|\bnow\s+open\b|\bnew\s+(?:ballot|raffle|draw)\b"
    r"|\bwinners?\s+(?:will|to)\s+be\b|\bif\s+you(?:'ve|\s+have|\s+are|'re)\s+(?:won|selected|chosen|successful)\b", re.IGNORECASE)


def draw_is_over(text: str) -> bool:
    """"Raffle now closed", or "register your interest to hear when it is back": nothing to enter. (Only asked when the post also has nothing to buy.)"""
    return bool(_OVER_RE.search(text or "")) and not _STILL_OPEN_RE.search((text or "").replace("’", "'"))


INVITE_REPEAT_DAYS = 7  # as long as an entry without a closing time stays on the Raffles page
_PRODUCT_PARAMS = {"id", "pid", "productid", "product_id", "product", "sku", "item", "itemid", "code", "p"}  # not "utm_source", "ref" or "tag": those change daily
_ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?![A-Z0-9])", re.IGNORECASE)
_AMAZON_PAGE_RE = re.compile(r"amazon\.[a-z.]+/[A-Z0-9]{10}")  # what _shop_page makes of such an address


def _shop_page(url: str) -> str:
    """The shop's page, however its address is written: Amazon has several for one product, and an affiliate link hides the page."""
    parts = split_url(unwrap_affiliate(url or ""))
    host = (parts.hostname or "").lower().removeprefix("www.")
    asin = _ASIN_RE.search(parts.path) if host.startswith("amazon.") else None
    if asin:
        return f"{host}/{asin[1].upper()}"
    which = "" if re.search(r"\d", parts.path) else "&".join(sorted(  # "/product.page?id=111": the path alone is no product
        part[:80] for part in parts.query[:2000].lower().split("&") if part.partition("=")[0] in _PRODUCT_PARAMS))
    return f"{host}{parts.path.rstrip('/')}{which and '?'}{which}".lower()


_ABOUT_INVITES_RE = re.compile(  # "Amazon invites are live for the", "- invites open", "Request an invite here", "This item is available by invitation"
    r"(?:\b(?:request|sign|up|register|for|an?|your|by|amazon|uk|nintendo|this|item|is|available)\s+){0,6}\binvit(?:e|ation)s?\b"
    r"(?:\s+(?:only|requests?|are|is|now|open(?:ed)?|live|available|required|needed|drops?|for|the|here))*", re.IGNORECASE)


def _told_name(text: str) -> str:
    """What a post is about: its title or, typed by hand, its first line of words that is not about the invitation itself."""
    if title := post_title(text):
        return title
    lines = (" ".join(_ABOUT_INVITES_RE.sub(" ", PRICE_REGEX.sub(" ", URL_REGEX.sub(" ", line))).split()).strip(" -–—:|*#<>()!") for line in (text or "")[:2000].splitlines())
    return next((line for line in lines if len(re.findall(r"[a-zA-Z]{3,}", line)) >= 2), "")[:300]


def _same_product(page: str, text: str, told: Raffle) -> bool:
    """A post and a card of one page: about one product when the address names it, else ("/raffles", a shop's page of a brand) when their titles do."""
    return bool(re.search(r"\d", page)) and "/stores/" not in page or _same_name(text, told)


def _same_name(text: str, told: Raffle) -> bool:
    ours, theirs, called = (product_key(t) or plain_title(t) for t in (_told_name(text) or text[:300], _told_name(told.raw_text or "") or (told.raw_text or "")[:300], told.title or ""))
    return ours in (theirs, called)


def _told_of(db: Session, url: str, text: str, price: float | None) -> list[Raffle]:
    """The invitations to this product that were told in the last week and cost no more than it does now. The closing time says nothing:
    "order until 11:58pm" is read as one, and comes every day."""
    page = _shop_page(url)
    if "/" not in page.strip("/"):
        return []
    since = datetime.now(timezone.utc) - timedelta(days=INVITE_REPEAT_DAYS)
    rows = db.execute(select(Raffle).where(Raffle.notified_at >= since, Raffle.source != "radar")).scalars()
    return [r for r in rows if _shop_page(r.entry_url) == page and is_invite_text(r.raw_text) and _same_product(page, text, r)
            and not (price and r.retail_price_gbp and price < r.retail_price_gbp - 0.01)]


def invitation_told(db: Session, lead: NormalizedLead, price: float | None) -> bool:
    """The user was told of this very invitation in the last week, and it costs no less now. You can only ask once, so a monitor
    that posts it every day has no news. The same product simply on sale is another matter, and never comes here.

    Told as "profit unknown", it is let through once a day for eBay's sales alone (``repeat_price``): a known profit is news."""
    told = _told_of(db, lead.canonical_url or "", lead.unified_text, price) if lead.by_invitation else []
    if told and price and all(r.est_profit_gbp is None for r in told):
        lead.repeat_price = price
        lead.extra_hashes = [*lead.extra_hashes, hashlib.sha256(f"invitation:{_shop_page(lead.canonical_url or '')}".encode()).hexdigest()]
        return False
    return bool(told)


def invite_lead(payload: IngestPayload) -> NormalizedLead | None:
    """The same for a hyped product a known shop sells by invitation. Brand-new retail only, like any other post, but a missing
    price is no reason to drop it: these posts often leave it out."""
    from app.services.recent_products import is_staff_channel

    text, urls = flatten_payload(payload)
    shop_link = next((to for u in urls if not _FOREIGN_AMAZON_RE.match(to := unwrap_affiliate(u)) and (known_shop(to) or _AMAZON_SHORT_RE.match(to))), "")
    title = post_title(text) or text[:300]
    staff = is_staff_channel(payload.channel_name)
    if not shop_link or not is_invite_text(text) or (not staff and not is_hyped_offer(title, shop_link, text)) or COMMUNITY_GIVEAWAY_RE.search(text) \
            or _NO_PRODUCT_RE.search(title):
        return None
    lead, why = normalize_ingest_payload(payload)
    if (lead is None and why != "no_price") or is_excluded_category(text, urls):
        return None
    out = _as_draw(payload, text, [shop_link, *(u for u in urls if u != shop_link)])
    out.by_invitation = True
    return out


def _as_draw(payload: IngestPayload, text: str, urls: list[str]) -> NormalizedLead:
    fingerprint = content_fingerprint(text)
    key = f"raffle:{urls[0] if urls else fingerprint[:200]}"
    return NormalizedLead(
        guild_name=payload.guild_name, channel_name=payload.channel_name, channel_id=payload.channel_id,
        timestamp=payload.timestamp or datetime.now(timezone.utc).isoformat(), unified_text=text, urls=urls,
        canonical_url=urls[0] if urls else None, dedup_hash=_hash(key), item_fingerprint=key[:255],
        image_urls=collect_image_urls(payload),
        extra_hashes=[_hash(f"raffle:{fingerprint}")] if urls and len(fingerprint) >= 12 else [],
        kind="raffle",
    )


def _num(value: Any) -> float | None:
    try:
        v = float(str(value).replace("£", "").replace(",", "").strip())
        return round(v, 2) if v > 0 else None
    except (TypeError, ValueError):
        return None


def _median(values: list[float]) -> float | None:
    vals = sorted(v for v in values if v > 0)
    if not vals:
        return None
    mid = len(vals) // 2
    return round(vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2, 2)


# The AI must say WHY, in three labelled reasons the page and alerts can show as they are.
REASONS_SCHEMA = (
    '["Demand: who wants it and how fast it sold out / pre-orders went", '
    '"Price: the asking/pre-order prices or comparable releases behind the resale range", '
    '"Risk: what could make it resell for less (big print run, reprint, weak buzz)"]'
)
def expected_profit(raffle: Raffle) -> float | None:
    """What to judge a release by: its low estimate or, for a highly hyped one that makes no loss there, the middle of the
    range. A radar pick stays on the low one: weeks before release it is a guess either way."""
    low, high = raffle.est_profit_gbp, raffle.est_profit_high_gbp
    if low is None or high is None or low < 0 or raffle.hype != "high" or (raffle.source or "") == "radar":
        return low
    return round((low + high) / 2, 2)


def free_to_ask(raffle: Raffle) -> bool:
    """An invitation to buy something highly hyped whose price nobody gave, or whose estimate did not come. There is no profit to show, but
    asking costs nothing and is over soon, so it is told all the same."""
    from app.services.recent_products import is_staff_channel

    if raffle.est_profit_gbp is not None or raffle.recommendation == "skip" or (raffle.source or "") == "radar" or not is_invite_text(raffle.raw_text):
        return False
    if streetwear.is_ordinary_shoe(raffle.title or "") and streetwear.bought(raffle.title) < streetwear.MANY_BUY:
        return False  # 29 Dec 2026: of shoes the hyped ones only
    if is_staff_channel(raffle.channel_name or ""):
        return True
    return raffle.hype == "high" if raffle.valuation_state == "valued" else is_hyped_offer(raffle.title or "", raffle.entry_url or "", raffle.raw_text or "")


def profit_range(raffle: Raffle) -> str:
    low, high = raffle.est_profit_gbp or 0, raffle.est_profit_high_gbp
    return f"£{low:.0f} to £{high:.0f}" if high is not None and high >= low + 5 and (raffle.source or "") != "radar" else f"£{low:.0f}"


SALES_SAY_NO = (KNOWN_LOSER, NO_PROFIT_AT_BEST)
SHOPS_ASK = "set under what other UK shops ask"
UNPRICED = "unpriced"  # no price from eBay's sales, and the AI makes no web searches (AI_WEB_SEARCH_ENABLED): the profit is unknown
TRIED_AGAIN = ("retry", "retry2")  # an estimate that failed (a timeout, an unreadable answer) is asked for twice more, 15 minutes apart
RECOMMENDATIONS = {"enter": "Enter", "maybe": "Maybe", "skip": "Skip", "restock": "Watch for restock"}

# Sold out now, everywhere. "Pre-orders sold out in minutes" is what made it hyped, and one shop without stock is one shop.
_SOLD_OUT_NOW_RE = re.compile(
    r"(?<!not )(?<!not a )(?<!n't )(?:\brestock\s+watch\b|\bnot\s+something\s+to\s+buy\s+(?:today|now)\b"
    r"|\b(?:sold\s+out|out\s+of\s+stock)\s+(?:everywhere|(?:at|in|across)\s+(?:every|all)\s+(?:the\s+)?(?:uk\s+)?(?:shops?|retailers?|stores?))\b)", re.IGNORECASE)


def sold_out_now(data: dict[str, Any]) -> bool:
    """The research says no UK shop has it: in its own field, or else in its reasons."""
    said = str(data.get("availability") or "").strip().lower()
    if said.startswith(("sold out", "out of stock")):
        return True
    if said.startswith(("in stock", "open", "not on sale")):
        return False
    reasons = data.get("reasons")
    return bool(_SOLD_OUT_NOW_RE.search(" \n ".join(map(str, [*(reasons if isinstance(reasons, list) else [reasons or ""]), data.get("note") or "", data.get("why") or ""]))))


def _to_restock(raffle: Raffle, money: str) -> str:
    """The verdict of a release nobody can buy today. It stays in the list: a restock is the chance to get it."""
    raffle.recommendation = "restock"
    return "Sold out at UK shops for now. " + money.replace("Profit if won", "Profit if you catch a restock", 1)


def apply_verdict(raffle: Raffle, data: dict[str, Any], bar: float) -> None:
    """Enter / Maybe / Skip, decided from the numbers (not the AI's mood), with the reasons that back it."""
    profit = raffle.est_profit_gbp
    if profit is None:
        rec, money = "maybe", "Profit unknown: no retail price or resale estimate found."
        if free_to_ask(raffle):
            money += " Asking for an invitation is free."
    elif profit >= bar and raffle.hype != "low":
        rec, money = "enter", f"Profit if won: about £{profit:.0f} after fees and postage, above your £{bar:.0f} bar."
    elif profit > 0:
        rec, money = "maybe", f"Profit if won: about £{profit:.0f} after fees and postage, under your £{bar:.0f} bar."
    else:
        rec, money = "skip", f"Likely loss: about £{profit:.0f} after fees and postage at the low resale estimate."
    if rec == "enter" and raffle.hype == "low":
        rec = "maybe"
    middle = expected_profit(raffle)
    if rec == "maybe" and profit is not None and middle is not None and middle > profit and middle >= bar:
        rec = "enter"
        money = f"Profit if won: about {profit_range(raffle)} after fees and postage. High hype, and no loss even at the low end."
    reasons = data.get("reasons")
    if isinstance(reasons, str):
        reasons = [reasons]
    lines = [money] + [str(r).strip()[:300] for r in (reasons or []) if str(r).strip()][:3]
    if len(lines) == 1 and str(data.get("note") or data.get("why") or "").strip():
        lines.append(str(data.get("note") or data.get("why")).strip()[:300])
    raffle.recommendation = rec
    if rec != "skip" and raffle.source == "radar" and sold_out_now(data):
        lines[0] = _to_restock(raffle, money)
    raffle.verdict_note = "\n".join(lines)[:1200]


class RaffleScanner:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], engine: Any, notify=None) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.engine = engine  # MarketResearchEngine: budgeted _call_model / _generate_grounded
        self.notify = notify  # async (raffle) -> None
        self._preorder_lock = asyncio.Lock()
        self.stats: dict[str, int] = {}
        self._task: asyncio.Task | None = None

    def _bump(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    def _not_valued(self, raffle: Raffle, *, budget: bool = False) -> None:
        """No estimate this time. A try that was held back by the AI ceiling is not counted."""
        tries = [*TRIED_AGAIN, "failed"]
        state = raffle.valuation_state or ""
        if budget:
            raffle.valuation_state = state if state in TRIED_AGAIN else "pending"
        else:
            raffle.valuation_state = tries[tries.index(state) + 1] if state in TRIED_AGAIN else tries[0]
        self._bump("valuation_deferred_budget" if budget else "valuation_failed")

    # -- extraction (cheap model) ---------------------------------------------------------------------------
    async def extract(self, lead: NormalizedLead) -> dict[str, Any]:
        prompt = f"""You read UK Discord posts about RAFFLES / BALLOTS / DRAWS and INVITATION-ONLY SALES for new product releases.
Return ONLY a raw JSON object:
{{"is_raffle": true, "title": "exact product name incl. colourway/edition", "retailer": "shop running the raffle",
 "retail_price_gbp": 120.0, "entry_url": "raffle entry link if present else empty",
 "closes": "close time exactly as written, else empty", "release_date": "release date as written, else empty",
 "search_query": "short query to find this exact product on eBay UK"}}
A sale by invitation counts as a raffle ("is_raffle": true): at Amazon UK, Nintendo and others you request an invitation to buy.
Set "is_raffle": false if it is neither a shop raffle nor a shop's sale by invitation for a purchasable product (e.g. a Discord giveaway,
an invitation to a server, or chat). "retail_price_gbp": null when the post gives no price.

Post:
{lead.unified_text[:3000]}"""
        response = await self.engine._call_model(model=self.settings.gemini_extraction_model, contents=prompt)
        from app.services.research import extract_json_object

        return extract_json_object(getattr(response, "text", None) or "")

    # -- valuation (one grounded call; NO sold prices) ------------------------------------------------------
    async def value(self, raffle: Raffle, query: str) -> None:
        if not self.settings.ai_web_search_enabled:
            raffle.valuation_state = UNPRICED
            self._bump("no_sales_to_price_it")
            return
        if not self.engine.can_search():
            self._not_valued(raffle, budget=True)
            return
        asks_line = (
            f"eBay UK currently has {raffle.ask_count} Buy-It-Now listings; median ASKING price £{raffle.ask_median_gbp:.2f} "
            "(asking prices for pre-orders/in-hand listings, not sales)."
            if raffle.ask_median_gbp else "No eBay UK asking prices found yet."
        )
        unpriced = not raffle.retail_price_gbp
        price_line = "not given: find the UK retail price (RRP) of this exact item" if unpriced else f"£{raffle.retail_price_gbp:.2f}"
        prompt = f"""You value UK RAFFLE wins for a reseller. This is a NEW RELEASE: it has not been sold before,
so there are NO sold prices. Do NOT look for or quote sold prices. Use Google Search for:
- pre-order / StockX-style / eBay UK asking prices for this exact item,
- hype: social buzz, how fast it sold out elsewhere, allocation/stock size,
- how this brand's comparable previous releases resold after launch.
Be conservative.

Item: {raffle.title}
Retailer: {raffle.retailer} | Retail price: {price_line} | Release: {raffle.release_date or 'unknown'}
{asks_line}

Return ONLY a raw JSON object:
{{"est_resale_low_gbp": 140.0, "est_resale_high_gbp": 190.0, "hype": "high|medium|low",{' "uk_retail_price_gbp": null,' if unpriced else ''}
 "reasons": {REASONS_SCHEMA}}}{' Give "uk_retail_price_gbp" only if a UK shop or the maker states it, else null.' if unpriced else ''}"""
        try:
            text, sources = await self.engine._generate_grounded(
                model=self.settings.gemini_research_model, prompt=prompt, use_search=True
            )
        except AIBudgetExceeded:
            self._not_valued(raffle, budget=True)
            return
        except Exception as exc:
            logger.info("Raffle valuation failed for %r: %s", raffle.title, exc)
            self._not_valued(raffle)
            return
        from app.services.research import extract_json_object

        try:
            data = extract_json_object(text)
        except ValueError:
            self._not_valued(raffle)
            return
        if unpriced and (found := _num(data.get("uk_retail_price_gbp"))):
            raffle.retail_price_gbp = found
            reasons = data.get("reasons")
            data["reasons"] = [f"The post gave no price: £{found:.2f} is the UK retail price found online.", *(reasons if isinstance(reasons, list) else [reasons or ""])]
        low, high = _num(data.get("est_resale_low_gbp")), _num(data.get("est_resale_high_gbp"))
        if low and high and high < low:
            low, high = high, low
        raffle.est_resale_low_gbp, raffle.est_resale_high_gbp = low, high or low
        hype = str(data.get("hype") or "").lower().strip()
        raffle.hype = hype if hype in ("high", "medium", "low") else ""
        raffle.sources_json = json.dumps(sources[:8])
        raffle.est_profit_gbp, raffle.est_profit_high_gbp = self.profit(raffle), self.profit(raffle, high=True)
        raffle.valuation_state = "valued"
        apply_verdict(raffle, data, self.profit_bar())
        self._bump("valued")

    def profit_bar(self) -> float:
        """The shared feed's profit bar (£30 by default): what a raffle must clear to be an "Enter"."""
        with self.session_factory() as db:
            from app.services.worker import get_or_create_runtime_settings

            rt = get_or_create_runtime_settings(db, self.settings)
            return float(rt.min_net_profit_gbp if rt.min_net_profit_gbp is not None else 30.0)

    def profit(self, raffle: Raffle, *, high: bool = False) -> float | None:
        """Profit if won, from the LOW resale estimate (or the high one), after eBay-style fees and postage."""
        resale = raffle.est_resale_high_gbp if high else raffle.est_resale_low_gbp
        if not resale or not raffle.retail_price_gbp:
            return None
        with self.session_factory() as db:
            from app.services.worker import get_or_create_runtime_settings

            rt = get_or_create_runtime_settings(db, self.settings)
            from app.services.postage import with_postage

            fee, ship = rt.platform_fee_pct, with_postage(rt, raffle.title, raffle.retail_price_gbp).default_shipping_gbp
        return round(resale - resale * fee / 100 - ship - raffle.retail_price_gbp, 2)

    # -- pipeline -------------------------------------------------------------------------------------------
    @staticmethod
    def _from_sales(deal: Any) -> dict[str, Any]:
        """What eBay's sales say of a draw, for its card."""
        real = (deal.price_basis or "") not in (ASK_ESTIMATE, AI_ESTIMATE)  # else what other shops ask, or a guess, decided it
        sold = sorted(c.price_gbp for c in deal.comps) if real else []
        return dict(
            retail_price_gbp=deal.buy_price_gbp, est_resale_low_gbp=deal.avg_sold_price_gbp, est_resale_high_gbp=deal.avg_sold_price_gbp,
            est_profit_gbp=deal.net_profit_gbp, est_profit_high_gbp=deal.net_profit_gbp, valuation_state="valued", hype="high" if deal.qualified else "",
            sources_json=json.dumps([{"title": "eBay sold", "url": c.url} for c in deal.comps[:3]] if real else []),
            recommendation="enter" if deal.qualified else "maybe" if deal.net_profit_gbp > 0 else "skip",
            verdict_note=f"Profit if won: about £{deal.net_profit_gbp:.0f} after fees and postage.\n" + (
                f"Price: {len(sold)} recent eBay UK sale{'s' if len(sold) > 1 else ''} at £{sold[0]:.0f} to £{sold[-1]:.0f}." if sold else
                f"Price: {SHOPS_ASK}; {len(deal.comps)} recent eBay UK sale{'s' if len(deal.comps) > 1 else ''} at £{min(c.price_gbp for c in deal.comps):.0f} to "
                f"£{max(c.price_gbp for c in deal.comps):.0f}." if deal.price_basis == ASK_ESTIMATE and deal.comps else
                f"Price: {(deal.price_basis_note or 'an estimate, no recent eBay UK sales').strip()[:280]}"))

    def priced(self, lead: NormalizedLead, deal: Any) -> Raffle:
        """A draw whose product was priced from real eBay sales a moment ago: nothing to guess, and no AI."""
        raffle = Raffle(
            dedup_hash=lead.dedup_hash, title=deal.title[:300], retailer=(deal.retailer or "")[:160], entry_url=(deal.buy_url or "")[:2000],
            image_url=(lead.image_urls[0] if lead.image_urls else "")[:2000], channel_name=lead.channel_name[:160],
            raw_text=lead.unified_text[:4000], closes_at=parse_closes_at(lead.unified_text), release_date=preorder_out(lead.unified_text),
            notified_at=deal.notified_at, closing_alert_at=deal.notified_at, **self._from_sales(deal))
        with self.session_factory() as db:
            db.add(raffle)
            db.commit()
            db.refresh(raffle)
            db.expunge(raffle)
        self._bump("priced_from_sales")
        return raffle

    @staticmethod
    def _guess_no_more(raffle: Raffle) -> None:
        """eBay's sales have answered, so an estimate that failed is not asked for again. (One that had to wait for its AI allowance still is.)"""
        if raffle.valuation_state in TRIED_AGAIN:
            raffle.valuation_state = "failed"

    @staticmethod
    def _sells_for_too_little(raffle: Raffle) -> None:
        raffle.recommendation, raffle.verdict_note = "skip", "What it sells for in the UK leaves too little profit at this price."

    def said_no_since(self, lead: NormalizedLead) -> None:
        """Told as "profit unknown" some day this week, and now eBay's sales say no: its card must not go on saying that nobody knows."""
        listing = _AMAZON_PAGE_RE.fullmatch(_shop_page(lead.canonical_url or ""))  # one product, however a monitor words it; other shops' pages may hold several
        with self.session_factory() as db:
            for raffle in _told_of(db, lead.canonical_url or "", lead.unified_text, None):
                if raffle.valuation_state == UNPRICED and (listing or _same_name(lead.unified_text, raffle)) and abs((raffle.retail_price_gbp or lead.repeat_price) - lead.repeat_price) < 0.011:
                    self._sells_for_too_little(raffle)
            db.commit()

    @staticmethod
    def _cards_of(db: Session, lead: NormalizedLead) -> list[Raffle]:
        """The cards made from this very post."""
        since = datetime.now(timezone.utc) - timedelta(days=1)
        return list(db.execute(select(Raffle).where(Raffle.created_at >= since, Raffle.source != "radar", Raffle.status == "open",
                                                    Raffle.raw_text == lead.unified_text[:4000])).scalars())

    def told_with_profit(self, lead: NormalizedLead) -> bool:
        """Another monitor's post of this invitation got its eBay sales, and was told with them, while this one waited for its second lookup."""
        with self.session_factory() as db:
            return is_invite_text(lead.unified_text) and any(
                r.est_profit_gbp is not None and r.raw_text != lead.unified_text[:4000]  # (this post's own card only holds a guess so far)
                for r in _told_of(db, lead.canonical_url or "", lead.unified_text, lead.shown_price or None))

    async def priced_later(self, lead: NormalizedLead, deal: Any) -> None:
        """The first eBay lookup of a draw had failed, and now it has answered: the card made from this very post says so."""
        if deal is None and lead.not_priced not in (REPEAT_DRAW, *SALES_SAY_NO):
            return
        with self.session_factory() as db:
            cards = self._cards_of(db, lead)
            for raffle in cards:
                unknown = raffle.est_profit_gbp is None
                if deal is None and lead.not_priced == REPEAT_DRAW and unknown and raffle.notified_at is None:
                    raffle.status = "closed"  # another monitor's post of a draw that has its card
                elif deal is not None and (deal.notified_at or unknown and (raffle.notified_at is None or self.worth_entering(deal))):
                    # (one told as "profit unknown" stays as it was told when it is a loss: a lower price is news then)
                    for name, value in self._from_sales(deal).items():
                        setattr(raffle, name, value)
                    # the deal alert went out: tomorrow's repeat is no news. Else this is what "profit unknown" was waiting for
                    raffle.notified_at = raffle.notified_at or deal.notified_at if deal.notified_at else None
                    raffle.closing_alert_at = raffle.closing_alert_at or deal.notified_at
                elif raffle.valuation_state == UNPRICED and (lead.not_priced in SALES_SAY_NO if deal is None else deal.net_profit_gbp < self.profit_bar()):
                    self._sells_for_too_little(raffle)  # told as "profit unknown" too, so its card must not go on saying that
                self._guess_no_more(raffle)
            db.commit()
            for raffle in cards:
                db.refresh(raffle)
                db.expunge(raffle)
        if deal is not None and (deal.notified_at or self.worth_entering(deal)):
            for raffle in cards or [self.priced(lead, deal)]:  # (no card: a repeat that was let through for eBay's sales alone)
                await self.tell_priced(raffle, deal)

    def worth_entering(self, deal: Any) -> bool:
        """Profit enough, but under the ROI bar of a purchase: entering ties up no money. A deal over both bars had its own alert, or a reason
        for none (muted, just told by the watchlist, sold out)."""
        return not deal.qualified and deal.net_profit_gbp > 0 and deal.net_profit_gbp >= self.profit_bar()

    async def tell_priced(self, raffle: Raffle, deal: Any) -> None:
        if self.worth_entering(deal) and not self._told_lately(raffle):
            await self._maybe_notify(raffle)

    def _told_lately(self, raffle: Raffle) -> bool:
        """The same draw by another address of the shop's page. (Two listings by invitation are two chances.)"""
        if is_invite_text(raffle.raw_text):
            return False
        key, shop = product_key(raffle.title) or plain_title(raffle.title), host_of(unwrap_affiliate(raffle.entry_url or ""))
        with self.session_factory() as db:
            return any(r.id != raffle.id and host_of(unwrap_affiliate(r.entry_url or "")) == shop and (product_key(r.title) or plain_title(r.title)) == key
                       and r.est_profit_gbp is not None and (r.retail_price_gbp or 0) <= (raffle.retail_price_gbp or 0) + 0.01
                       for r in db.execute(select(Raffle).where(Raffle.source != "radar", Raffle.notified_at >= datetime.now(timezone.utc) - timedelta(hours=REPEAT_HOURS))).scalars())

    async def process(self, lead: NormalizedLead) -> Raffle | None:
        post = read_monitor_post(lead.twin.unified_text, lead.twin.urls) if lead.twin is not None else None
        if post is not None and post.title and post.price:  # the post says it all: no AI needed to read it
            data = {"title": plain_title(post.title), "retailer": post.retailer, "retail_price_gbp": post.price, "entry_url": post.product_url,
                    "release_date": preorder_out(lead.unified_text)}
        else:
            try:
                data = await self.extract(lead)
            except Exception as exc:
                if not lead.by_invitation:
                    raise
                logger.info("An invitation could not be read by the AI: %s", exc)  # what it is for stands in the post
                data = {"title": _told_name(lead.unified_text) or " ".join(URL_REGEX.sub(" ", lead.unified_text).split())[:200]}
        if not data.get("is_raffle", True) or not str(data.get("title") or "").strip():
            self._bump("not_a_raffle")
            return None
        entry = str(data.get("entry_url") or "").strip()
        if entry and not URL_REGEX.fullmatch(entry):
            entry = ""
        raffle = Raffle(
            dedup_hash=lead.dedup_hash,
            title=str(data.get("title")).strip()[:300],
            retailer=str(data.get("retailer") or "").strip()[:160],
            entry_url=(entry or (lead.urls[0] if lead.urls else ""))[:2000],
            image_url=(lead.image_urls[0] if lead.image_urls else "")[:2000],
            channel_name=lead.channel_name[:160],
            raw_text=lead.unified_text[:4000],
            closes_at=parse_closes_at(str(data.get("closes") or "")) or parse_closes_at(lead.unified_text),
            release_date=str(data.get("release_date") or "").strip()[:40],
            retail_price_gbp=_num(data.get("retail_price_gbp")),
        )
        query = str(data.get("search_query") or raffle.title).strip()
        try:  # free demand hint: ASKING prices only, never sold
            count, asks = await fetch_ebay_uk_active_asks(query)
            raffle.ask_count, raffle.ask_median_gbp = count, _median(asks)
        except Exception as exc:
            logger.debug("eBay asks lookup failed for %r: %s", query, exc)
        await self.value(raffle, query)
        if raffle.est_profit_gbp is None and lead.twin is not None and lead.twin.not_priced in SALES_SAY_NO:  # not unknown: eBay's sales have answered
            self._sells_for_too_little(raffle)
            self._guess_no_more(raffle)
        with self.session_factory() as db:
            db.add(raffle)
            db.commit()
            db.refresh(raffle)
            db.expunge(raffle)
        self._bump("stored")
        await self._maybe_notify(raffle)
        return raffle

    async def price_known(self, lead: NormalizedLead) -> None:
        """A repeat of an invitation told as "profit unknown", without sales on eBay. When its card lacked only the price, this post has it."""
        with self.session_factory() as db:
            cards = [r for r in _told_of(db, lead.canonical_url or "", lead.unified_text, lead.repeat_price) if not r.retail_price_gbp]
            for raffle in cards:
                raffle.retail_price_gbp = lead.repeat_price
                if not raffle.est_resale_low_gbp:
                    continue  # its estimate is still to come (revalue_pending): it has the price then
                raffle.est_profit_gbp, raffle.est_profit_high_gbp = self.profit(raffle), self.profit(raffle, high=True)
                apply_verdict(raffle, {"reasons": (raffle.verdict_note or "").split("\n")[1:]}, self.profit_bar())
                if raffle.recommendation == "enter":
                    raffle.notified_at, raffle.status, raffle.closes_at = None, "open", parse_closes_at(lead.unified_text)  # ("order until 11:58pm" had closed it)
            db.commit()
            for raffle in cards:
                db.refresh(raffle)
                db.expunge(raffle)
        for raffle in cards:
            await self._maybe_notify(raffle)

    async def revalue_pending(self) -> int:
        """Value raffles that were deferred for budget, once search allowance is released, and those whose estimate failed."""
        done = 0
        now = datetime.now(timezone.utc)
        if not self.settings.ai_web_search_enabled:  # nothing is coming for those that waited for an estimate, so their cards say so
            with self.session_factory() as db:
                db.execute(update(Raffle).where(Raffle.status == "open", Raffle.valuation_state.in_(("pending", *TRIED_AGAIN))).values(valuation_state=UNPRICED))
                db.commit()
            return 0
        with self.session_factory() as db:
            rows = db.execute(
                select(Raffle).where(Raffle.status == "open", Raffle.valuation_state.in_(("pending", *TRIED_AGAIN))).limit(5)
            ).scalars().all()
            before = {raffle.id: raffle.valuation_state for raffle in rows}
            for raffle in rows:
                if not self.engine.can_search():
                    break
                if raffle.closes_at and _aware(raffle.closes_at) < now:
                    continue
                unknown = raffle.notified_at is not None and raffle.est_profit_gbp is None
                await self.value(raffle, raffle.title)
                done += raffle.valuation_state == "valued"
                if unknown and raffle.recommendation == "enter":
                    raffle.notified_at = None  # told as "profit unknown" a few minutes ago: this is what it was waiting for
            with self.session_factory() as fresh:  # eBay's sales may have come in while the AI was thinking: they stand
                since = dict(fresh.execute(select(Raffle.id, Raffle.valuation_state).where(Raffle.id.in_(before))).all())
            for raffle in rows:
                if since.get(raffle.id) != before[raffle.id]:
                    db.expunge(raffle)
            rows = [raffle for raffle in rows if raffle in db]
            db.commit()
            for raffle in rows:
                db.refresh(raffle)
                db.expunge(raffle)
        for raffle in rows:
            await self._maybe_notify(raffle)
        return done

    def close_finished(self) -> int:
        now = datetime.now(timezone.utc)
        stale = now - timedelta(days=7)
        n = 0
        with self.session_factory() as db:
            for raffle in db.execute(select(Raffle).where(Raffle.status == "open")).scalars():
                raffle.closes_at = raffle.closes_at or _closing_stamp(raffle.raw_text)  # stored before 30 Dec 2026, when nothing read it
                if (raffle.closes_at and _aware(raffle.closes_at) < now) or (_aware(raffle.created_at) < stale and not preorder_ahead(raffle, now)):
                    raffle.status = "closed"
                    n += 1
            db.commit()
        return n

    async def _maybe_notify(self, raffle: Raffle) -> None:
        if self.notify is None or raffle.notified_at or raffle.status != "open" or not ((expected_profit(raffle) or 0) > 0 or free_to_ask(raffle)):
            return
        if (raffle.source or "") != "radar" and is_invite_text(raffle.raw_text):  # another monitor's post of it was told since this one came in
            with self.session_factory() as db:
                if any(r.id != raffle.id and (raffle.est_profit_gbp is None or r.est_profit_gbp is not None)
                       for r in _told_of(db, raffle.entry_url or "", raffle.raw_text or "", raffle.retail_price_gbp)):
                    self._bump("invitation_told")
                    if row := db.get(Raffle, raffle.id):
                        row.closing_alert_at = datetime.now(timezone.utc)  # nor "closes soon": the other card says it
                        db.commit()
                    return
        try:
            sent = await self.notify(raffle)
        except Exception as exc:
            logger.warning("Raffle alert failed: %s", exc)
            return
        if sent:
            raffle.notified_at = datetime.now(timezone.utc)
            with self.session_factory() as db:
                row = db.get(Raffle, raffle.id)
                if row is not None:
                    row.notified_at = raffle.notified_at
                    db.commit()

    async def remind_closing(self, within_hours: float = 24.0) -> int:
        """One "closes soon" push for each worthwhile raffle in its last day (entering is the only way to win)."""
        if self.notify is None:
            return 0
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            rows = [r for r in db.execute(
                select(Raffle).where(Raffle.status == "open", Raffle.closes_at.is_not(None),
                                     Raffle.closing_alert_at.is_(None), Raffle.recommendation.notin_(("skip", "restock")))
            ).scalars() if now < _aware(r.closes_at) <= now + timedelta(hours=within_hours)
                and ((expected_profit(r) or 0) > 0 or free_to_ask(r) or r.recommendation == "enter")
                and not (r.notified_at and now - _aware(r.notified_at) < timedelta(hours=1))]
            for raffle in rows:
                db.expunge(raffle)
        sent_n = 0
        for raffle in rows:
            try:
                sent = await self.notify(raffle, kind="closing")
            except Exception as exc:
                logger.warning("Raffle closing alert failed: %s", exc)
                continue
            if sent:
                sent_n += 1
                with self.session_factory() as db:
                    row = db.get(Raffle, raffle.id)
                    if row is not None:
                        row.closing_alert_at = now
                        db.commit()
        self.stats["closing_alerts"] = self.stats.get("closing_alerts", 0) + sent_n
        return sent_n

    async def remind_preorders(self) -> int:
        """One push when UK pre-orders are open, or open today, for a radar product worth buying (they sell out before release)."""
        if self.notify is None:
            return 0
        async with self._preorder_lock:  # an import and the 15-minute round may both get here
            return await self._remind_preorders()

    async def _remind_preorders(self) -> int:
        bar, now = self.profit_bar(), datetime.now(timezone.utc)
        with self.session_factory() as db:
            rows = [r for r in db.execute(
                select(Raffle).where(Raffle.status == "open", Raffle.source == "radar", Raffle.preorder_state != "",
                                     Raffle.recommendation != "skip")
            ).scalars() if not (r.recommendation == "restock" and r.preorder_state == "open")
                    and (r.est_profit_gbp or 0) >= bar and preorder_due(r.preorder_state, now, r.preorder_alert_at)]
            for raffle in rows:
                db.expunge(raffle)
        sent_n = 0
        for raffle in rows:
            try:
                sent = await self.notify(raffle, kind="preorder")
            except Exception as exc:
                logger.warning("Pre-order alert failed: %s", exc)
                continue
            if sent:
                sent_n += 1
                with self.session_factory() as db:
                    row = db.get(Raffle, raffle.id)
                    if row is not None:
                        row.preorder_alert_at = datetime.now(timezone.utc)
                        db.commit()
        self.stats["preorder_alerts"] = self.stats.get("preorder_alerts", 0) + sent_n
        return sent_n

    def recheck_sold_out(self) -> int:
        """Releases stored before "Watch for restock" existed: their own reasons say it."""
        with self.session_factory() as db:
            rows = [r for r in db.execute(select(Raffle).where(Raffle.status == "open", Raffle.source == "radar", Raffle.recommendation.in_(("enter", "maybe"))))
                    .scalars() if r.verdict_note and sold_out_now({"reasons": r.verdict_note.split("\n")[1:]})]
            for row in rows:
                money, *why = row.verdict_note.split("\n")
                row.verdict_note = "\n".join([_to_restock(row, money), *why])[:1200]
            db.commit()
        return len(rows)

    async def _loop(self) -> None:
        try:
            self.recheck_sold_out()
        except Exception as exc:
            logger.warning("Could not look for sold-out releases: %s", exc)
        while True:
            await self.maintain()
            await asyncio.sleep(900)

    async def maintain(self) -> None:
        for step in (self.close_finished, self.revalue_pending, self.remind_closing, self.remind_preorders):
            try:  # one that fails must not keep the others from running
                if asyncio.iscoroutine(done := step()):
                    await done
            except Exception as exc:
                logger.warning("Raffle maintenance failed in %s: %s", step.__name__, exc)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="raffle-maintenance")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def recent(self, days: int = 14, limit: int = 100) -> list[dict[str, Any]]:
        """What was sent to the Raffles page lately, which words sent it there, and whether anyone was told."""
        since = datetime.now(timezone.utc) - timedelta(days=days)
        with self.session_factory() as db:
            rows = db.execute(select(Raffle).where(Raffle.created_at >= since, Raffle.source != "radar")
                              .order_by(Raffle.created_at.desc()).limit(limit)).scalars().all()
        out = []
        for r in rows:
            found = RAFFLE_RE.search(r.raw_text or "")
            out.append({
                "title": r.title, "channel": r.channel_name, "at": _aware(r.created_at).isoformat(timespec="seconds"),
                "words": " ".join(r.raw_text[max(0, found.start() - 40):found.end() + 40].split()) if found else "",
                "retail": r.retail_price_gbp, "resale": [r.est_resale_low_gbp, r.est_resale_high_gbp], "profit": [r.est_profit_gbp, r.est_profit_high_gbp],
                "hype": r.hype, "verdict": r.recommendation, "valued": r.valuation_state, "asks": [r.ask_count, r.ask_median_gbp],
                "alerted_at": _aware(r.notified_at).isoformat(timespec="seconds") if r.notified_at else None,
                "status": r.status, "url": r.entry_url, "text": tidy(r.raw_text)[:1500]})
        return out

    def status(self) -> dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        with self.session_factory() as db:
            open_n = len(db.execute(select(Raffle.id).where(Raffle.status == "open")).all())
            new_24h = len(db.execute(select(Raffle.id).where(Raffle.created_at >= since)).all())
        return {"open": open_n, "new_24h": new_24h, **self.stats}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def preorder_label(state: str) -> str:
    """"20 Jan" or "20 Jan 16:00" for a pre-order date the radar gave, "" for anything else."""
    try:
        when = datetime.fromisoformat(state)
    except ValueError:
        return ""
    return f"{when:%-d %b %H:%M}" if "T" in state else f"{when:%-d %b}"


def preorder_due(state: str, now: datetime, told: datetime | None = None) -> bool:
    """Time to say so: pre-orders are open, or open within the hour, or at an unknown time today (from 08:00). ``told`` is when
    the user was last told: once is enough, unless the day has moved to a later one since."""
    if state == "open":
        return told is None
    try:
        opens = datetime.fromisoformat(state).replace(tzinfo=LONDON)
    except ValueError:
        return False
    say_from = opens - timedelta(hours=1) if "T" in state else opens.replace(hour=8)
    if not say_from <= now or now.astimezone(LONDON).date() > opens.date():
        return False
    return told is None or (_aware(told) < say_from and _aware(told).astimezone(LONDON).date() < opens.date())


def preorder_ahead(raffle: Raffle, now: datetime) -> bool:
    """A radar product whose pre-orders have yet to open, or open today."""
    state = raffle.preorder_state or ""
    return raffle.source == "radar" and state[:2] == "20" and state[:10] >= now.astimezone(LONDON).date().isoformat()


def raffle_alert_text(raffle: Raffle, kind: str = "") -> tuple[str, str]:
    if kind == "preorder":
        when = "open" if raffle.preorder_state == "open" else f"today{raffle.preorder_state[10:].replace('T', ' at ')}"
        return (f"🛒 Pre-order {when}{_rec_label(raffle, buy=True)}: {raffle.title[:70]}, ~£{raffle.est_profit_gbp or 0:.0f} profit",
                f"{raffle.retailer or 'UK retailers'} at about £{raffle.retail_price_gbp or 0:.2f}, out {raffle.release_date}. "
                f"Est. resale £{raffle.est_resale_low_gbp or 0:.0f}–£{raffle.est_resale_high_gbp or 0:.0f} "
                f"({raffle.hype or 'unknown'} hype).{_why(raffle)} Estimate only: not released yet.")
    if kind == "closing":
        _, body = raffle_alert_text(raffle)
        when = _aware(raffle.closes_at).astimezone(LONDON).strftime("%a %H:%M") if raffle.closes_at else "soon"
        return (f"⏰ Closes {when}{_rec_label(raffle)}: {raffle.title[:70]}, ~{profit_range(raffle)} profit",
                "Last chance to enter. " + body)
    if (raffle.source or "") == "radar":
        title = f"🔭 Upcoming{_rec_label(raffle, buy=True)}: {raffle.title[:70]} ({raffle.release_date}), ~£{raffle.est_profit_gbp:.0f} profit"
        body = (
            f"RRP £{raffle.retail_price_gbp or 0:.2f}, est. resale £{raffle.est_resale_low_gbp or 0:.0f}–"
            f"£{raffle.est_resale_high_gbp or 0:.0f} ({raffle.hype or 'unknown'} hype). "
            f"{raffle.retailer or 'Check UK retailers'}.{_why(raffle)} Estimate only: not released yet."
        )
        return title, body
    invite = is_invite_text(raffle.raw_text)
    closes = ""
    if raffle.closes_at:
        closes = " — closes " + _aware(raffle.closes_at).astimezone(LONDON).strftime("%a %H:%M")
    title = f"🎟️ {'Invite-only' if invite else 'Raffle'}{_rec_label(raffle)}: {raffle.title[:70]}{closes}, " + (
        "profit unknown, asking is free" if free_to_ask(raffle) else f"~{profit_range(raffle)} profit")
    if invite and not raffle.retail_price_gbp:
        resale = f" Est. resale £{raffle.est_resale_low_gbp:.0f}–£{raffle.est_resale_high_gbp or raffle.est_resale_low_gbp:.0f}." if raffle.est_resale_low_gbp else ""
        hype = "" if raffle.valuation_state == UNPRICED else f" {(raffle.hype or 'unknown').capitalize()} hype."
        return title, (f"{raffle.retailer or 'UK retailer'}: ask for an invitation on its page. It is free, and you pay only if you are chosen. "
                       f"No price was given: look at it first.{resale}{hype}{_why(raffle)}")
    if invite and not raffle.est_resale_low_gbp:
        return title, (f"{raffle.retailer or 'UK retailer'}: ask for an invitation on its page. It is free, and you pay only if you are chosen. "
                       f"Retail £{raffle.retail_price_gbp:.2f}. What it resells for could not be looked up{'' if raffle.valuation_state == UNPRICED else ' yet'}: check before you buy.")
    body = (f"{raffle.retailer or 'UK retailer'}: ask for an invitation on its page. It is free, and you pay only if you are chosen. Retail "
            if invite else f"{raffle.retailer or 'UK retailer'} raffle, retail ") + f"£{raffle.retail_price_gbp or 0:.2f}. "
    if '"eBay sold"' in (raffle.sources_json or ""):  # priced from real sales (_from_sales): no guess
        return title, body + f"Sells for about £{raffle.est_resale_low_gbp or 0:.0f} on eBay UK.{_why(raffle)}"
    if SHOPS_ASK in (raffle.verdict_note or ""):  # few sales, and shops that ask less (_from_sales)
        return title, body + f"Est. resale about £{raffle.est_resale_low_gbp or 0:.0f}.{_why(raffle)}"
    return title, (body + f"New release, est. resale £{raffle.est_resale_low_gbp or 0:.0f}–£{raffle.est_resale_high_gbp or 0:.0f} "
                   f"({raffle.hype or 'unknown'} hype).{_why(raffle)} Estimate only: no sales exist yet.")


def _rec_label(raffle: Raffle, *, buy: bool = False) -> str:
    label = RECOMMENDATIONS.get(raffle.recommendation or "")
    if label == "Enter" and buy:
        label = "Buy"
    return f" — {label}" if label else ""


def _why(raffle: Raffle) -> str:
    """The reasons after the money line, for the push body."""
    reasons = [r for r in (raffle.verdict_note or "").split("\n")[1:] if r.strip()]
    return (" Why: " + " ".join(reasons[:2])) if reasons else ""


def users_to_alert(db: Session, settings: Settings, raffle: Raffle) -> list[tuple[User, AppSettings]]:
    from app.services.worker import get_or_create_runtime_settings, snapshot_settings

    out = []
    for user in db.execute(select(User)).scalars():
        rt = snapshot_settings(get_or_create_runtime_settings(db, settings, user.id))
        if ((expected_profit(raffle) or 0) >= (rt.min_net_profit_gbp or 0) or free_to_ask(raffle)) and not is_muted(db, user.id, raffle.title or "", raffle.entry_url or ""):
            out.append((user, rt))
    return out
