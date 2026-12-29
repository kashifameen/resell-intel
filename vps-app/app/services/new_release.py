"""New releases posted before eBay UK has enough sales to price them: hobby boxes, and limited editions of the resell lanes.

The usual check needs two or three sales, and on the morning of a release there may be none. By then other UK card shops have
had the box on their lists for weeks, so their prices say whether this one is cheap. When it would still make the profit the
user asks for at the *cheapest* of at least two other shops' prices, they are told at once, and told that it is a guess. Free:
no eBay search and no AI.

A limited edition (a Collector's Edition at HMV or Nintendo, a Black Library special edition, a whole Pop Mart set, a numbered record,
a signed book) is sold in one shop only, so there is nothing to compare it with, and it is gone before its first sale on eBay. For
those the user gets one plain notice: the price, the link and "No sales yet, value unknown". It names no profit and is never HIGH
PRIORITY. Six products a day at most, two of them kept for collector's editions, each once, and only from shops the app knows: a
stranger's "whole set, 50% off" is no release.

Every one of them is put on /drops first (services/drop_items.py), and its alert opens it there. A record is told only when it is numbered,
capped or signed, or by an artist on the user's A-List; the others are only listed (services/scarcity.py).

Shoes and clothes that may sell for more than they cost (services/streetwear.py) are gone before their first sale too: Palace and Oakley's
33 pieces of 26 Dec 2026 sold out in seven minutes. Every such garment that a shop has and eBay cannot price yet goes on /drops, and of the shoes
the hyped ones (streetwear.is_hyped, many orders, or sales that would pay). The user is told
of a collaboration, or of what the checkout logs are full of: once per collection, not once per hoodie, and a few a day at most. A drop
that is still to come (services/drop_day.py) is told as that, and the day it opens it is told again whatever else that day had.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Deal, User
from app.services import drop_items, streetwear
from app.schemas import NormalizedLead, SoldCompItem
from app.services.alert_tier import HIGH
from app.services.card_box import is_release_box
from app.services.checkout import cart_link_in, voucher_codes
from app.services.drop_day import EARLY, still_to_come
from app.services.edition_guard import _HARDWARE_RE
from app.services.fast_price import read_plain_post
from app.services.lanes import BOOK, GAME, JELLYCAT, POPMART, VINYL, WARHAMMER, is_worn, lane_of, never_worth
from app.services.link_checker import unwrap_affiliate
from app.services.monitor_embed import MonitorPost, read_monitor_post
from app.services.mutes import is_muted, key_of
from app.services.postage import with_postage
from app.services.product_key import plain_title, product_key
from app.services.research import calculate_uk_roi
from app.services.said_elsewhere import full_title
from app.services.same_item import is_same_item
from app.services.scarcity import CAPPED, VAULT, artist_in, artist_list, on_list
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED
from app.services.shop_list import is_known_name, known_shop, sold_by_known_shop
from app.services.stock_words import announced
from app.services.vinyl_drops import edition_line, edition_of, facts_of, today_uk, wait_line
from app.services.watchlist import WatchHit

logger = logging.getLogger("resell-intel.new-release")

MIN_SHOPS = 2
REPEAT_HOURS = 24
# Why a post got no price, when that says nothing against the product
UNCLEAR = "not_priced_unclear_post"  # "Splatoon amiibo 3-Pack Special Edition" reads as three things: no search, but still a release
NO_ANSWER = {"not_priced_few_matches", "not_priced_no_ebay", DEAD_END, OVER_CAP, RESERVED, UNCLEAR}

LIMITED_A_DAY = 6  # products, for everybody together
KEPT_FOR_COLLECTORS = 2  # of those six: they are the ones that pay, and come at any hour of the day
# Collections of shoes and clothes a day, beside those six. Each kind of news has its own places, so that leftovers and announcements
# do not take those of a drop that is there now
WORN_A_DAY = {"LIMITED DROP": 3, "COMING DROP": 2, "COLLABORATION REDUCED": 1, "SELLING FAST": 1}
MAYBE_WORTH = 15.0  # what the cheapest of the sales must leave, when they do not say of which season or release they are
WORN_AGAIN_DAYS = 3  # the same names with a piece that was not there before
WORN_QUIET_DAYS = 14  # the same names with what was there already
REMEMBERED_DAYS = 60  # a pre-order is posted again and again until it is out
LONDON = ZoneInfo("Europe/London")
# What the title itself must say. "Exclusive" alone is not enough: Waterstones calls every other hardback that
_LIMITED_RE = re.compile(
    r"(?<![\w-])(?<!not )(?:(?:limited|ltd|special|collector'?s?)\s+(?:[\w-]+\s+){0,2}?ed(?:itio)?ns?|limited\s+(?:pressing|run|box\s?set|(?:[\w-]+\s+){0,2}(?:vinyl|lp)|to\s+\d[\d,]*)|"
    r"collector'?s?\s+(?:box|set|case|bundle|pack)|steel\s?book|(?:hand[\s-]?|individually\s+)?(?:signed|numbered)|autographed|"
    r"(?:sprayed|sten?cil+ed|painted|gilded)\s+(?:page\s+)?edges?)(?!\w)", re.IGNORECASE)
_WHOLE_SET_RE = re.compile(r"\b(?:whole|full|complete)\s+(?:set|case|box)\b|\bsealed\s+(?:case|set|display)\b|\b(?:case|set|box)\s+of\s+(?:[6-9]|1\d|2[0-4])\b", re.IGNORECASE)
_AHEAD_RE = re.compile(  # not out yet, or out today
    r"\bpre-?\s?(?:orders?|sale)\b|\bcoming\s+soon\b|\bnew\s+(?:series|release|launch|drop)\b|\brelease(?:s|d)?\s*(?:date|day|on|today|:)|\blaunch(?:es|ed|ing)?\b"
    r"|\bdrop(?:s|ped|ping)?\s+(?:today|now|at|on|live)\b|\bjust\s+(?:dropped|released|landed|announced)\b|\b(?:out|now)\s+(?:now|live|available)\b|\bgoes?\s+live\b", re.IGNORECASE)
_PRE_ORDER_RE = re.compile(r"\bpre-?\s?(?:orders?|sale)\b", re.IGNORECASE)
# What a post says of the shop's stock is no edition: "Stock: 120 available", "Stock (UK) - 120 copies", "Only 20 copies in stock", "Qty: 45". Each
# statement is looked at for itself, so that "Limited to 500 copies. In stock now" keeps its first half
_STATEMENT_RE = re.compile(r"\n|(?<!\bltd)(?<!\bapprox)(?<!\bno)[.!?;](?=\s)|(?<!stock)(?<!qty)(?<!quantity)\s[|•·]\s", re.IGNORECASE)
_STOCK_RE = re.compile(r"\b(?:stock|qty|quantity|inventory|sizes?|units\s+left|left)\b|(?<![\d,])\d[\d,]*\s+(?:copies\s+)?remaining\b|\bremaining\b\W*\d|\b(?:available|availability)\s*[:=–-]\s*\d[\d,]*(?![\d,]|\s*(?:[/.-]\s*\d|hours?|days?|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)))(?:(?!\s*(?:copies|units))|(?<=\D\d)|(?<=\D\d\d))|\btotal\s*[:=]|^\W*(?:description:\W*)?\d[\d,]*\s+(?:units\s+)?in\s+total\W*$|(?<![\d,])\d{1,2}\s+(?:copies\s+)?available\b(?!\s+worldwide)|\ballocation\b", re.IGNORECASE)
_RUN_SAID_RE = re.compile(  # ... unless it states the run itself
    r"\b(?:limited|ltd|restricted|capped)\s+(?:to|at)\b[\s:*]*(?:[a-z]+\s+){0,3}\d{2}|\b(?:edition|press(?:ing)?|run)\s+(?:size\s*)?(?:of|:)\s*(?:[a-z]+\s+){0,3}\d{2}|\d\s?(?:copies|units|made)?\s*(?:were\s+|have\s+been\s+)?(?:pressed|made|produced|worldwide)\b"
    r"|\b(?:quantity|number|copies|units)\s+(?:pressed|made|produced)\b|\btotal\s+press(?:ing|ed)\b|\bnumbered\b|/\s?\d{2}|\bcopies\s+in\s+total\b(?!\s+stock)", re.IGNORECASE)
_A_DATE_RE = re.compile(r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b|\b20\d\d\b|\b\d{1,2}([/.-])\d{1,2}\1\d\d\b", re.IGNORECASE)
_HOW_MANY_RE = re.compile(r"(?<![\d,])\d[\d,]*\s*(?:copies|copy|units?|pcs|pieces)\b", re.IGNORECASE)
_HALF_RE = re.compile(r",\s|\s[-–—]\s")
_RUN_ALONE_RE = re.compile(r"\b(?:only|just|strictly|limited|ltd|edition|press(?:ing|ed)?|one\s+of|1\s+of)\b.*\d{3}|\d{3}\s+copies\s+only\b|\bvault\b|\bmade\s+to\s+order\b", re.IGNORECASE)


def _but_for_stock(said: str) -> str:
    """One statement of a post, or what is left of it."""
    if not _STOCK_RE.search(said) or _RUN_SAID_RE.search(said):
        return said
    if _A_DATE_RE.search(said):
        return _HOW_MANY_RE.sub("", said)  # "Expected in stock 30 June": the date counts, how many there are does not
    halves = _HALF_RE.split(said)  # "500 copies only, low stock": the first half. "Stock (UK) - 120 copies": neither
    return ", ".join(half for before, half in zip(["", *halves], halves) if _RUN_ALONE_RE.search(half) and not _STOCK_RE.search(half) and not _STOCK_RE.search(before))


def without_stock(text: str) -> str:
    """The post without its statements about the shop's stock."""
    return ". ".join(left for said in _STATEMENT_RE.split(text) if said and (left := _but_for_stock(said)).strip())


_PLAIN_EDITION_RE = re.compile(r"\bpaper\s?back\b|\bmmpb\b|\bcassettes?\b", re.IGNORECASE)
_FILM_RE = re.compile(r"\b(?:ultra\s+hd|uhd|blu-?\s?ray|steel\s?book)\b", re.IGNORECASE)  # ("4K" alone is a drone, a camera or a television)
_COLLECTORS_RE = re.compile(r"\bcollector'?s?\s+(?:[\w-]+\s+){0,2}?ed(?:itio)?ns?\b", re.IGNORECASE)
_OWN_PAD_RE = re.compile(r"\b(?:dualsense|joy\s?-?\s?cons?|consoles?)\b", re.IGNORECASE)  # the console maker's own: there are few of a limited one
_SIGNED_RE = re.compile(r"(?<!un)(?<!not )\b(?:hand[\s-]?)?(?:signed|autographed)\b", re.IGNORECASE)
_GAME_RE = re.compile(r"\b(?:ps\s?[45]|play\s?station|xbox|nintendo|switch(?:\s?2)?)\b", re.IGNORECASE)  # lanes.py leaves Pokémon's own games out
_ANYTHING_SHOPS = {"HMV", "GAME"}  # bags, bottles and lamps with a film on them: there the title or the link has to say that it is a game
_GAMES_SHOPS = {"Nintendo", "GAME", "HMV", "ShopTo", "The Game Collection", "PlayStation Direct", "Xbox", "Super Rare Games"}  # their titles often leave the console out
# Cards have a rule of their own, and these are ordinary goods with an edition's name on them
_OTHER_GOODS_RE = re.compile(
    r"\b(?:tcg|trading\s+cards?|booster|elite\s+trainer|topps|panini|lego|funko|monopoly|jigsaw|puzzle|t-?shirts?|hoodies?|mugs?|posters?|key\s?rings?|gift\s?cards?|"
    r"(?:download|digital)\s+(?:codes?|keys?|copy|version|edition(?!\s+console))|(?:carry(?:ing)?|travel|protective|phone)\s+cases?|skins?|grips?|chargers?|cables?|mouse\s?mats?|guide\s?books?|strategy\s+guide|official\s+guide)\b", re.IGNORECASE)


# More goods with an edition's name on them, that stand in every shop all year (found by the review of 25 Dec 2026)
_ALL_YEAR_RE = re.compile(
    r"\b(?:loungefly|powera|pdp|hori|turtle\s+beach|razer|logitech|hyperx|steelseries|8bitdo|seagate|sandisk|secretlab|moleskine|paperblanks|leuchtturm|crosley|"
    r"(?:back|ruck)\s?-?\s?packs?|(?:gift|tote|hand|shoulder|cross-?\s?body|messenger|lunch|toiletry|wash)\s?bags?|wallets?|purses?|(?:water|drinks?|metal|glass)\s+bottles?|flasks?|tumblers?|"
    r"wrist\s?watch(?:es)?|smart\s?watch(?:es)?|(?<!the )note\s?(?:books?|pads?)|planners?|diar(?:y|ies)\s+20\d\d|20\d\d\s+(?:[\w-]+\s+){0,2}diar(?:y|ies)|calendars?\s+20\d\d|20\d\d\s+calendars?|"
    r"book\s?-?\s?(?:ends?|marks?)|fountain\s+pens?|(?:record|vinyl)\s+(?:records?\s+)?(?:players?|storage|racks?|stands?|cleaners?|cleaning|crates?|frames?|bags?)|turntables?|slip\s?-?\s?mats?|"
    r"paint(?:ing)?\s+(?:sets?|brush(?:es)?|handles?)|head\s?(?:sets?|phones?)|ear\s?(?:buds?|phones?)|(?:game|hard|external|portable|flash|usb)\s+drives?|keyboards?|(?:gaming|office)\s+(?:chairs?|desks?|mouse)|"
    r"(?:red|blue|brown|linear|tactile|clicky)\s+switch(?:es)?(?!\s+(?:2|oled|lite|console))|(?:light|dimmer|wall)\s+switch(?:es)?|"
    r"(?:smart|4k|uhd|hd|hdr|led|oled|qled)\s+(?:smart\s+)?tvs?|televisions?|monitors?|projectors?|webcams?|drones?|shirts?|(?<!dust )jackets?|socks|pyjamas)\b", re.IGNORECASE)
_WITH_RE = re.compile(r"\s(?:with|incl?\.?|includ(?:es|ing)|plus|\+)\s", re.IGNORECASE)  # "Signed Edition with bookmark" is a book
_SHOP_GOODS_RE = re.compile(  # and at a shop for games, where nothing says that this is one
    r"(?<!& )(?<!and )\bwatch(?:es)?\b(?!\s+dogs)|\b(?:bags?|bottles?|lamps?|lights?|clocks?|cushions?|blankets?|throws?|hats?|caps?|beanies?|figures?|figurines?|statues?|replicas?|ornaments?|jewellery|"
    r"necklaces?|glass(?:es)?|plush|soft\s+toys?|cards?|book)\b", re.IGNORECASE)


def _is_a_game(title: str, post: MonitorPost, in_lane: bool) -> bool:
    collectors = bool(_COLLECTORS_RE.search(title))  # (it may have a pad in the box)
    if not collectors and _HARDWARE_RE.search(title.lower()) and not (_OWN_PAD_RE.search(title) and "limited" in title.lower()):
        return False
    if in_lane or _GAME_RE.search(title):
        return True
    if post.retailer not in _GAMES_SHOPS or _SHOP_GOODS_RE.search(title):
        return False
    return post.retailer not in _ANYTHING_SHOPS or collectors or "/games/" in post.product_url


def is_limited_release(post: MonitorPost, text: str, *, checked: bool) -> bool:
    """A limited, collector's, special, numbered or signed edition, by its own title, in one of the lanes, a game or a steelbook.

    ``checked``: eBay was asked and has too few sales. When it was not, the post itself must say that this is a pre-order or just out.
    A lower price than before is a sale of something older, not a release."""
    title, url = post.title.replace("’", "'"), post.product_url
    ahead = bool(_AHEAD_RE.search(text))
    if not ahead and (not checked or post.discount_pct or (post.was_price or 0) > post.price):
        return False
    if "amazon." in url and post.seller and "amazon" not in post.seller.lower():
        return False  # somebody else's price at Amazon's address
    if _PLAIN_EDITION_RE.search(title) or _OTHER_GOODS_RE.search(title) or _ALL_YEAR_RE.search(_WITH_RE.split(title)[0]) or never_worth(title, post.price, url):
        return False
    lane = lane_of(title, url)
    if lane == POPMART:
        return bool(_WHOLE_SET_RE.search(title) or _LIMITED_RE.search(title))
    ours = lane in (JELLYCAT, WARHAMMER, BOOK, VINYL) or (not lane or lane == GAME) and (_FILM_RE.search(title) or _is_a_game(title, post, lane == GAME))
    return bool(ours and _LIMITED_RE.search(title))


def is_announced_edition(post: MonitorPost | None, text: str) -> bool:
    """A limited edition that is still to come out ("Coming soon"): worth a notice although nobody can buy it yet."""
    return post is not None and announced(text) and is_limited_release(post, text, checked=True)


def value_unknown(lead: NormalizedLead) -> str:
    """Why there is no value to name, or "" when something is known against it."""
    if lead.too_few_sales:
        sales = len(lead.few_sales)
        return "No sales yet, value unknown" if not sales else f"Only {sales} eBay UK sale{'' if sales == 1 else 's'} so far, too few to go by: value unknown"
    return "" if lead.not_priced == DEAD_END else "eBay UK not checked, value unknown"


def _checkout(lead: NormalizedLead, post: MonitorPost) -> dict[str, Any]:
    """The basket link and the voucher codes of the post: what is gone in minutes should not cost a second look for them."""
    return {"cart_url": cart_link_in(lead.unified_text, unwrap_affiliate(post.product_url)), "codes": tuple(voucher_codes(lead.unified_text))}


def _one_opening(at: str, told: str) -> bool:
    """Pieces that open within minutes of each other are told once. Another shop hours later is another chance."""
    if len(at) < 16 or len(told) < 16:
        return at[:10] == told[:10]
    return abs(datetime.fromisoformat(at) - datetime.fromisoformat(told)) <= timedelta(minutes=45)


def _opens_now(promise: dict | None, number: int, now: str, told_at: float) -> str | None:
    """The announced day and hour that a post of now opens: the very piece that was announced, or any piece of the same names once it is time.
    None when nothing was announced or the opening was told. Whatever else of these names was told in between takes nothing away."""
    if promise is None:
        return None
    pieces, opened = promise.get("pieces", {}), promise.get("opened", [])
    for piece, at in pieces.items():
        if not any(_one_opening(at, told) for told in opened) and (piece == str(number) or at and at <= now or not at and promise["at"] > told_at):
            return at
    return None


class NewReleaseAlert:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], history: Any,
                 notify: Callable[[WatchHit], Awaitable[Any]]) -> None:
        self.settings, self.session_factory, self.history, self.notify = settings, session_factory, history, notify
        self._told: dict[str, tuple[float, float]] = {}  # product -> when, at what price
        self.path = Path(settings.version_file_path).with_name("limited_notices.json") if settings.version_file_path else None
        self._limited: dict[str, dict[str, Any]] = self._load()  # product -> its title, when it was told and on which day

    async def consider(self, lead: NormalizedLead) -> str:
        """What the other shops ask, when somebody was told; "" otherwise. Never raises."""
        try:
            return await self._consider(lead)
        except Exception as exc:
            logger.warning("Could not compare a new release with the other shops: %s", exc)
            return ""

    async def _consider(self, lead: NormalizedLead) -> str:
        post = read_monitor_post(lead.unified_text, list(lead.urls or []))
        if post is not None and is_release_box(post.title):
            return await self._box(lead, post) if post.price and post.product_url and lead.not_priced != UNCLEAR else ""
        if post is None or not (post.price and post.title):
            post = read_plain_post(lead.unified_text, list(lead.urls or []))  # typed by a person
        if post is None or not (post.price and post.title and post.product_url):
            return ""
        return await (self._worn(lead, post) if is_worn(post.title) else self._limited_edition(lead, post))

    async def _tell(self, hit: WatchHit) -> bool:
        try:
            return await self.notify(hit) is not False
        except Exception as exc:  # one person's settings must not cost the others the message
            logger.warning("A notice of a new release failed for user %s: %s", hit.user_id, exc)
            return False

    async def _box(self, lead: NormalizedLead, post: MonitorPost) -> str:
        title = plain_title(post.title)
        product = product_key(title)
        when, told = self._told.get(product, (0.0, 0.0))
        if not product or (time.time() - when < REPEAT_HOURS * 3600 and post.price >= told * 0.98):
            return ""
        whole = plain_title(full_title(post.title, lead.unified_text, post.product_url))  # with what stands below it
        asks = sorted(a["price"] for a in self.history.asks(whole, post.retailer or "")) if whole else []  # shops the app knows: a stranger's page proves nothing
        if len(asks) < MIN_SHOPS:
            return ""
        found = f"{len(asks)} other UK shops ask £{asks[0]:.0f} to £{asks[-1]:.0f}"
        sent = False
        if not (who := self._who(title, post.price, asks[0])):
            return ""
        number = self._list(lead, post, drop_items.UNSOLD, "cards", title, f"No sales yet. {found}")
        for user_id, profit in who:
            told = await self._tell(WatchHit(
                item_id=0, user_id=user_id, term=title, target_price_gbp=None, title=f"{found}. At £{asks[0]:.0f} it makes about £{profit:.0f}",
                price_gbp=post.price, was_price_gbp=None, url=post.product_url, shop=post.retailer or "", channel_name=lead.channel_name,
                source="unsold", page=drop_items.page_of([number]), **_checkout(lead, post)))
            if told:
                drop_items.told(self.session_factory, [number], user_id)
            sent = told or sent
        if sent:
            self._told[product] = (time.time(), post.price)
        return found if sent else ""

    def _list(self, lead: NormalizedLead, post: MonitorPost, source: str, lane: str, title: str, note: str, facts: dict[str, Any] | None = None) -> int:
        """Put it on /drops and return its number there, 0 when it could not be stored."""
        facts = facts or {}
        found = drop_items.put(self.session_factory, [{
            "source": source, "lane": lane, "title": title, "artist": artist_in(title), "shop": post.retailer or "", "url": post.product_url,
            "cart_url": _checkout(lead, post)["cart_url"], "image": next(iter(lead.image_urls or []), ""), "price_gbp": post.price, "note": note,
            "edition": edition_of(facts), "run_size": facts.get("copies"), "numbered": facts.get("numbered", False), "said": edition_line(facts) if facts.get("copies") or facts.get("numbered") else "",
            "pre_order": facts.get("pre_order", False), "out_on": facts.get("out_on", ""), "out_at": facts.get("out_at", ""),
            **({"hour_said": facts["hour_said"]} if facts.get("hour_said") is not None else {})}])
        number = found.get(post.product_url, 0)
        drop_items.note_alerted(self.session_factory, number, post.product_url, title)  # a watchlist hit goes out before the post gets here
        return number

    def _who(self, title: str, price: float, value: float) -> list[tuple[int, float]]:
        from app.services.research import calculate_uk_roi
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        out = []
        with self.session_factory() as db:
            for user in db.execute(select(User).order_by(User.id.asc())).scalars().all():
                rt = with_postage(snapshot_settings(get_or_create_runtime_settings(db, self.settings, user.id)), title, price)
                roi = calculate_uk_roi(
                    buy_price_gbp=price, avg_sold_price_gbp=value, fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp,
                    min_roi_pct=rt.min_roi_pct, min_net_profit_gbp=rt.min_net_profit_gbp, cashback_pct=rt.default_cashback_pct or 0.0)
                if roi.qualified and rt.notify_high_roi:
                    out.append((user.id, roi.net_profit_gbp))
        return out

    # ---- limited editions ------------------------------------------------------------------------------------
    async def _limited_edition(self, lead: NormalizedLead, post: MonitorPost) -> str:
        said = value_unknown(lead)
        if not said or not is_known_name(post.retailer.split(" (via ")[0]) or not is_limited_release(post, lead.unified_text, checked=lead.too_few_sales):
            return ""
        title, today = plain_title(post.title), datetime.now(LONDON).date().isoformat()
        early = announced(lead.unified_text)
        key = key_of(title, post.product_url) + ("|soon" if early else "")
        lane = lane_of(title, post.product_url) or ("film" if _FILM_RE.search(title) and not _GAME_RE.search(title) else GAME)
        facts = facts_of(title, without_stock(lead.unified_text), sort="pre-order" if _PRE_ORDER_RE.search(lead.unified_text) else "")
        number = self._list(lead, post, drop_items.LIMITED, lane, title, said, facts)
        capped_record = lane == VINYL and edition_of(facts) == CAPPED  # "alert immediately": outside the day's six, and it takes no place among them
        same = lambda v: is_same_item(title, SoldCompItem(price_gbp=1.0, title=v["title"]))  # noqa: E731
        announced_at = 0.0 if early else max((v["at"] for k, v in self._limited.items() if v.get("soon") and (k == key + "|soon" or same(v))), default=0.0)
        who = self._who_wants(title, post.product_url, number, since=announced_at, any_record=lane != VINYL or capped_record or bool(_SIGNED_RE.search(title)) and edition_of(facts) != VAULT)
        if not who:
            return ""
        self._limited = {k: v for k, v in self._limited.items() if time.time() - v["at"] < REMEMBERED_DAYS * 86400}
        told = [v["title"] for v in self._limited.values() if v["day"] == today and not v.get("capped") and not v.get("worn")]
        others = sum(not _COLLECTORS_RE.search(t.replace("’", "'")) for t in told)
        full = len(told) >= LIMITED_A_DAY or not _COLLECTORS_RE.search(title.replace("’", "'")) and others >= LIMITED_A_DAY - KEPT_FOR_COLLECTORS
        before = self._limited.values() if early else [v for v in self._limited.values() if not v.get("soon")]  # "Coming soon" keeps nothing quiet once it is there
        if full and not capped_record or key in self._limited or any(map(same, before)):
            return ""
        self._limited[key] = {"title": title, "at": time.time(), "day": today, "capped": capped_record, "soon": early}  # before the first await: the next worker may have the same post
        sent = False
        try:
            known = [line for line in (edition_line(facts) if edition_of(facts) == CAPPED else "", wait_line(facts["out_on"], today_uk())) if line]
            for user_id in who:
                told = await self._tell(WatchHit(
                    item_id=0, user_id=user_id, term=title, target_price_gbp=None, title=title, price_gbp=post.price, was_price_gbp=None, url=post.product_url,
                    shop=post.retailer, channel_name=lead.channel_name, source="limited", note="\n".join([said, *known]), page=drop_items.page_of([number]), **_checkout(lead, post)))
                if told:
                    drop_items.told(self.session_factory, [number], user_id)
                sent = told or sent
        finally:
            if not sent:
                self._limited.pop(key, None)  # nobody heard of it, so it does not count
            self._save()
        return said if sent else ""

    # ---- shoes and clothes -----------------------------------------------------------------------------------
    async def _worn(self, lead: NormalizedLead, post: MonitorPost) -> str:
        """A shoe or garment that may sell for more than it costs, before eBay can say so."""
        said, title = value_unknown(lead), plain_title(streetwear.without_size(post.title))
        why = streetwear.edge(title)  # (by its name: a price cut is no drop)
        if not said or not why or not sold_by_known_shop(post.product_url, post.retailer, post.seller) \
                or (lead.too_few_sales and lead.few_sales and max(s.price_gbp for s in lead.few_sales) <= post.price):
            return ""
        said = said.replace("No sales yet", "No matching eBay UK sales found")
        sold = sorted(s.price_gbp for s in lead.unsettled)
        if sold:
            said = f"Sold for £{sold[0]:.0f} to £{sold[-1]:.0f} on eBay UK, {streetwear.why_unsettled(title, lead.unsettled)}: value unknown"
        few = sorted(s.price_gbp for s in lead.few_sales) if lead.too_few_sales and not sold else []
        maybe = bool(sold) and self._makes(None, title, post.price, sold[0]) >= MAYBE_WORTH  # even the cheapest would pay
        orders = streetwear.bought(title)
        ordered = f"{orders} orders in the group's checkout logs since yesterday" if orders >= streetwear.MANY_BUY else ""
        coming = still_to_come(post.title, lead.unified_text, known=drop_items.opens_at(self.session_factory, post.product_url))
        opens = "" if coming is None else f"The shop says: {coming.words}" if coming.words != "Coming soon" else "Coming soon"
        reduced = f"Reduced from £{post.was_price:.2f} ({(1 - post.price / post.was_price) * 100:.0f}% off)" if post.was_price and post.price < post.was_price * 0.95 else ""
        two_pay = len(few) > 1 and self._makes(None, title, post.price, few[0]) >= MAYBE_WORTH
        value = self._sold_for(title)
        left = self._makes(None, title, post.price, value) if value else 0.0
        once = value and left >= MAYBE_WORTH and not sold and not few  # what eBay showed just now goes first
        lost = f"Sold for about £{value:.0f} on eBay UK when it was checked last, which leaves nothing at this price" if value and left <= 0 and not maybe and not two_pay else ""
        if few and len(few) > 1:
            said = f"Sold for £{few[0]:.0f} to £{few[-1]:.0f} on eBay UK, only {len(few)} sales so far: value unknown"
        elif once:
            said = f"Sold for about £{value:.0f} on eBay UK when it was checked last"
        quiet = streetwear.is_ordinary_shoe(title) and not (ordered or maybe or two_pay or once)  # not every drop: the user wants the hyped ones. Listed all the same, off the page
        number = self._list(lead, post, drop_items.LIMITED, lane_of(title, post.product_url), title, ". ".join(line for line in (opens, reduced, lost or said, f"{why[:1].upper()}{why[1:]}") if line)[:300],
                            {"out_on": coming.day, "out_at": coming.at[11:], "hour_said": coming.hour_said, "pre_order": True} if coming is not None and coming.day else None)
        collection, today, together = streetwear.collection(title), datetime.now(LONDON).date().isoformat(), streetwear.is_collaboration(title)
        if quiet or not (together or ordered or maybe) or not collection:
            return ""
        promise = self._limited.get(f"worn|{collection}|soon")
        if coming is not None and promise is not None and number:  # told of already with another piece, and this one's day counts too
            promise.setdefault("pieces", {})[str(number)] = coming.at
            self._save()
        tag = "COMING DROP" if coming is not None else "COLLABORATION REDUCED" if together and reduced else "LIMITED DROP" if together or maybe else "SELLING FAST"
        self._limited = {k: v for k, v in self._limited.items() if time.time() - v["at"] < REMEMBERED_DAYS * 86400}
        key = f"worn|{collection}" + {"COMING DROP": "|soon", "COLLABORATION REDUCED": "|less"}.get(tag, "")  # neither keeps the drop itself quiet
        before, soon = self._limited.get(key), promise["at"] if promise else 0.0
        opened = _opens_now(promise, number, f"{datetime.now(LONDON) + EARLY:%Y-%m-%dT%H:%M}", before["at"] if before else 0.0) if tag == "LIMITED DROP" else None
        opening = opened is not None  # the day they were told of
        days = (time.time() - before["at"]) / 86400 if before else WORN_QUIET_DAYS
        told_today = sum(v.get("tag") == tag and v["day"] == today for v in self._limited.values())
        if not opening and (days < WORN_AGAIN_DAYS or days < WORN_QUIET_DAYS and not drop_items.is_new(self.session_factory, number) or told_today >= WORN_A_DAY[tag]):
            return ""
        if not (who := self._who_wants(title, post.product_url, number, any_record=True, since=soon if coming is None else 0.0)):
            return ""
        if value and not (maybe or two_pay) and not (who := self._not_at_a_loss(who, title, post.price, value)):
            return ""
        self._limited[key] = {"title": title, "at": time.time(), "day": today, "capped": False, "soon": coming is not None, "worn": True, "tag": tag}  # before the first await
        if coming is not None:
            self._limited[key]["pieces"] = {**(before or {}).get("pieces", {}), str(number): coming.at}
        if opening:
            promise.setdefault("opened", []).append(opened)
        sent = False
        try:
            for user_id in who:
                told = await self._tell(WatchHit(
                    item_id=0, user_id=user_id, term=title, target_price_gbp=None, title=title, price_gbp=post.price, was_price_gbp=None, url=post.product_url,
                    shop=post.retailer or known_shop(post.product_url), channel_name=lead.channel_name, source="limited", tag=tag,
                    note="\n".join(line for line in (said, opens, reduced, ordered, "Its other pieces are on the Limited Drops page as they come in" if tag == "LIMITED DROP" else "") if line),
                    page=drop_items.page_of([number]), **_checkout(lead, post)))
                if told:
                    drop_items.told(self.session_factory, [number], user_id)
                sent = told or sent
        finally:
            if not sent:
                self._limited.pop(key, None)
                if before:
                    self._limited[key] = before
                if opening:
                    promise["opened"].remove(opened)
            self._save()
        return said if sent else ""

    def _sold_for(self, title: str) -> float:
        """What the app itself found this one to sell for, however long ago, or 0."""
        if not (product := product_key(title)):
            return 0.0
        with self.session_factory() as db:
            before = db.execute(select(Deal.title, Deal.avg_sold_price_gbp).where(Deal.category == "clothes", Deal.avg_sold_price_gbp > 0).order_by(Deal.ingested_at.desc()).limit(400)).all()
        return next((value for name, value in before if product_key(name) == product), 0.0)

    def _makes(self, user_id: int | None, title: str, price: float, value: float) -> float:
        """What is left of that price after this user's own fees and the parcel's postage."""
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        with self.session_factory() as db:
            rt = with_postage(snapshot_settings(get_or_create_runtime_settings(db, self.settings, *(() if user_id is None else (user_id,)))), title, price)
        return calculate_uk_roi(buy_price_gbp=price, avg_sold_price_gbp=value, fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp, min_roi_pct=0.0, min_net_profit_gbp=0.0).net_profit_gbp

    def _not_at_a_loss(self, who: list[int], title: str, price: float, value: float) -> list[int]:
        return [user_id for user_id in who if self._makes(user_id, title, price, value) > 0]

    def _who_wants(self, title: str, url: str, number: int, *, any_record: bool, since: float = 0.0) -> list[int]:
        """Everybody who takes more than the HIGH PRIORITY alerts, has not muted this product and was not told about it yet. Without
        ``any_record`` (a record whose run nobody gives) only those who have its artist on their A-List. ``since``: when it was announced
        ("Coming soon"). Whoever heard only that has not heard that it is there."""
        from app.services.worker import get_or_create_runtime_settings

        out, told = [], drop_items.told_users(self.session_factory, number)
        if since:
            told &= drop_items.alerted_since(self.session_factory, url, since)
        with self.session_factory() as db:
            for user in db.execute(select(User).order_by(User.id.asc())).scalars().all():
                rt = get_or_create_runtime_settings(db, self.settings, user.id)
                if user.id in told or not any_record and not on_list(artist_list(rt.vinyl_artists), artist_in(title), title):
                    continue
                if rt.notify_high_roi and (rt.notify_min_tier or "") != HIGH and not is_muted(db, user.id, title, url):
                    out.append(user.id)
        return out

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8")) if self.path is not None else {}
            return {str(k): {"title": str(v["title"]), "at": float(v["at"]), "day": str(v["day"]), "capped": bool(v.get("capped")), "soon": bool(v.get("soon")), "worn": bool(v.get("worn")), "tag": str(v.get("tag") or ""),
                             "pieces": {str(n): str(at) for n, at in (v.get("pieces") or {}).items()}, "opened": [str(at) for at in v.get("opened") or []]} for k, v in kept.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._limited), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save which limited editions were told: %s", exc)
