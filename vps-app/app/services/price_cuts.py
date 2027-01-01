"""What pays under the profit bar when one can buy several: a well-known make at a fraction of its old price, or a steady seller.

The user, 27 Dec, about a YETI straw mug for £8 at Selfridges (it was £42): "going forward I want to be notified of great deals like this
in the app". The app had read that post and dropped it: the day's spare eBay searches were being kept for posts more likely to pay.
A cut this deep says enough by itself. So where a post gets no search, this looks at it for free: no eBay search and no AI.

Since 29 Dec eBay is asked before such a cut is told (``worth_a_look``; config.price_cut_searches_per_day): the worker prices it as any other
post, and where the ordinary rules leave it no search it gets one of a few a day (search_guard.spend_on_cut): also under £10 and before the clock
has let one out, but within its channel's own cap an hour and never out of the reserve. A profit over the bar is an ordinary deal alert, a loss is not told. The guess below is for when no search may be had.

It has to be all of these: a shop the app knows, the old price given by the post, 70% off or more, a make that people look for by name
on eBay (services/makes.py; an old price alone proves nothing: "was £69.99" stood on ten screws), and still worth the trouble when it sells for only 60% of
the old price, for the lowest price another UK shop asks, or for what its eBay sales made (the least of one or two,
else what at least half of them made). That is a guess, and the
alert says so. It is never HIGH PRIORITY.

The same day, about the £9 the mug makes: "a 9 profit I could just buy loads only reason why I have a threshold because the trading cards
are generally only 1 per person hence why not worth buying for low profit". So the user's own bar (£15) holds for cards and for whatever a
post limits to one each. Anything else may make less, from £8 and 50% on: a deep cut as above, or any product whose eBay price is sure
and that sells steadily.
Six products a day at most, three of them of the second kind, each once a week unless it gets much cheaper."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median_low
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import SentAlert, User
from app.schemas import NormalizedLead, SoldCompItem
from app.services.alert_speed import age_text, page_says_gone, parse_posted
from app.services.alert_tier import HIGH
from app.services.card_box import is_card_product
from app.services.card_games import is_card_game
from app.services.checkout import cart_link_in, voucher_codes
from app.services.lanes import never_worth
from app.services.fast_price import MAX_MARKUP, read_plain_post
from app.services.lego import may_be_accessory
from app.services.link_checker import unwrap_affiliate
from app.services.makes import is_wanted, no_goods
from app.services.monitor_embed import MonitorPost, post_brand, read_monitor_post
from app.services.mutes import is_muted
from app.services.normalizer import is_clothing_post
from app.services.postage import with_postage
from app.services.prefilter import is_bulky
from app.services.product_key import plain_title
from app.services.said_elsewhere import full_title
from app.services.sales_speed import Known
from app.services.same_item import is_same_item
from app.services.shop_list import is_known_name, known_shop
from app.services.watchlist import WatchHit, _page

logger = logging.getLogger("resell-intel.price-cuts")
LONDON = ZoneInfo("Europe/London")

SELLS_FOR = 0.6  # of its old price, new and sealed: a YETI mug of £38 sold for £25 to £27 on eBay UK
MIN_PROFIT = 8.0  # £, after the user's fees and postage
MIN_ROI = 50.0  # %
REMEMBERED_DAYS = 7
MOST_OFF = 20  # was over 20 times the price: a lost decimal point (£42.00 as £4200), not a price anybody asked
CHEAPER = 0.85  # at this part of the price it was told at, it is news again
_WHO = r"(?:customer|person|household|account|order|address|transaction|basket|card|member|visit|shopper|buyer|family)"
_ONE_EACH_RE = re.compile(
    # "1 per customer", "1x per order", "one-per-customer", "1/customer", "a single unit per household", "one item a customer"
    rf"(?<![\d.,£])\b(?:1|one|single)(?:\s?x)?[\s-]+(?:\w+\s+){{0,2}}?(?:per|each)[\s-]+{_WHO}\b|(?<![\d.,£])\b(?:1|one)\s?/\s?{_WHO}\b|(?<![\d.,£])\b(?:1|one)\s+(?:\w+\s+)?(?:a|each)\s+(?:customer|person|household)\b|"
    # "Limit: 1", "Max Qty: 1", "Maximum order quantity: 1", "Limit per customer: **1**", "limited to one"; not "max 1.2L", "limited one-day sale" or "Limited One Piece figure"
    r"\b(?:limit(?:ed\s+to)?|max(?:imum)?)\b(?:[^\S\n]+(?:order|cart|basket|purchase|qty|quantity|amount|units?|items?|per|customer|person|household|transaction|is|of|to|a|buy)\b){0,4}[^\S\n:=*_x–-]*[:=–-]?[^\S\n*_x]*x?[*_]*(?:1|one|single)\b"
    r"(?!(?:[.,:/]|\s?[–-]\s?)[\d]|[^\S\n-]*(?:\d|tb|gb|kg|ml|cl|l|m|cm|mm|w|litres?|metres?|days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?|time|off|st|piece\s+(?!per|each)|colou?r|size|of\s+\d+)\b)|"
    r"(?<![\d.,£])\b1\s?pp\b|\b(?:only|just|no\s+more\s+than|buy|order)\s+(?:buy\s+|order\s+|purchase\s+|get\s+)?(?:1|one)\s+each\b|(?<!contains )(?<!includes )(?<!including )(?<!with )\bone\s+each\b(?!\s+of\b)|\bonly\s+(?:buy|order|purchase|get)\s+(?:1|one)\b(?!\s*[.,]?\d)|\bno\s+more\s+than\s+(?:1|one)\b", re.IGNORECASE)
# Cards by the words of their boxes: card_box.py and card_games.py know the big makes and games only, and sealed cards are what the £15 is for
_CARDS_RE = re.compile(
    r"\btrading\s+cards?\b|\b(?:tcg|ccg|mtg)\b|\bcard\s+game\b|\b(?:slam|turbo|match)\s+attax\b|\b(?:topps|panini|merlin\s+(?:chrome|heritage|premier|uefa|football|cards?|stickers?)|futera|kayou|donruss|bowman|upper\s+deck|cardfight|battlecast)\b|\bgarbage\s+pail\b|\bwacky\s+pack\w*|"
    r"\buniverses\s+beyond\b|\bbooster\s+(?:box|packs?|bundle|display|case|blister|tin|set|deck)\b|\b(?:play|draft|set|collector|sleeved|blister)\s+boosters?\b|\bseries\s+\d+\s+blaster\b|\bblaster\s+box\b|\b(?:hobby|mega|value)\s+box\b|\bleaf\s+\w+\s+(?:football|basketball|baseball|soccer)\b|"
    r"\b(?:binder|poster|sticker|figure|ex|v|vmax|vstar)\s+collection\b|\bpremium\s+collection\b(?!\s+\w*\s*(?:gift|set|candle|perfume|mug|pan))|\b(?:battle|theme|structure|starter|commander|league|precon\w*)\s+decks?\b|\belite\s+trainer\b|\bbuild\s*(?:&|and)\s*battle\b|\bsticker\s+(?:album|packs?|box)\b", re.IGNORECASE)
_CARD_CHANNEL_RE = re.compile(r"tcg|pok[eé]mon|topps|panini|lorcana|yu-?gi|one-?piece|(?:trading|sports?)-?card|\bmtg\b", re.IGNORECASE)


def one_each(title: str, text: str, channel: str = "") -> bool:
    """Trading cards, which shops hand out one to a person, and whatever the post itself limits to one."""
    return is_card_product(title) or is_card_game(title) or bool(_CARDS_RE.search(title) or _CARD_CHANNEL_RE.search(channel) or _ONE_EACH_RE.search(text))


_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s?-?(oz|ml|cl|l|cm|mm|m|kg|g|gb|tb|w|v|inch|in|pcs|pieces?)\b")
_NUMBER_RE = re.compile(r"^[a-z]{0,3}\d{1,3}[a-z]?$")  # "Go 3", "iO5", "E27", "Series 7"
_KINDS = ({"small", "mini", "medium", "large", "huge", "xl"}, {"toilette", "edt", "parfum", "edp", "cologne", "elixir"}, {"lipstick", "liner", "gloss", "mascara"}, {"tumbler", "mug", "bottle", "bowl", "jug"})
_ONE_WORD = {"edt": "toilette", "edp": "parfum"}
_SMALL_WORDS = {"the", "and", "with", "for", "in", "of", "at", "a", "new", "uk", "was", "now", "free", "off", "by", "set"}


def _alike(title: str, other: str) -> float:
    """How much of the shorter title stands in the other one; 0 when their sizes or model numbers say that they are two products."""
    parts = []
    for text in (title.lower(), other.lower()):
        sizes: dict[str, set[str]] = {}
        for number, unit in _UNIT_RE.findall(text):
            sizes.setdefault(unit, set()).add(number)
        words = set(re.findall(r"[a-z0-9.]+", _UNIT_RE.sub(r"\1\2", text))) - _SMALL_WORDS
        codes = {w for w in words if len(w) >= 4 and any(c.isdigit() for c in w) and not _UNIT_RE.fullmatch(w)}
        parts.append((sizes, words, codes))
    (sizes, words, codes), (sizes_, words_, codes_) = parts
    numbers, numbers_ = ({w for w in some if _NUMBER_RE.match(w)} for some in (words, words_))
    if any(not sizes[u] & sizes_[u] for u in sizes.keys() & sizes_.keys()) or codes and codes_ and not codes & codes_ or len(words & words_) < 2 or numbers - numbers_ and numbers_ - numbers:
        return 0.0  # (one shared word is only the make)
    for kinds in _KINDS:  # "Sakura Gift Set Small" and "Large", "Sauvage Eau de Toilette" and "Eau de Parfum"
        one, two = ({_ONE_WORD.get(w, w) for w in some & kinds} for some in (words, words_))
        if one and two and not one & two:
            return 0.0
    return len(words & words_) / min(len(words), len(words_))


def _is_half_price_retro(post: MonitorPost) -> bool:
    from app.services.streetwear import is_half_price_retro_jordan

    return is_half_price_retro_jordan(post.title or "", post.price, post.was_price)


def _is_amazon_self_cut(post: MonitorPost, text: str, urls: list[str]) -> bool:
    """Well-known make sold by Amazon itself at 60%+ off gets one of the existing daily price-cut searches."""
    if not (post.product_url and "amazon." in post.product_url.lower() and post.seller and "amazon" in post.seller.lower()):
        return False
    return is_great_cut(post, text, urls, 60.0)


def _can_be_sold_on(post: MonitorPost, text: str, urls: list[str]) -> bool:
    """New, small, no clothes (except half-price adult Retro Jordans), and at a shop the app knows."""
    if not (post.title and post.product_url and post.price):
        return False
    if "amazon." in post.product_url and post.seller and "amazon" not in post.seller.lower():
        return False  # somebody else's price at Amazon's address, and their own idea of an old one
    if " (via " in (post.retailer or "") and not is_known_name(post.retailer.split(" (via ")[0]):
        return False  # the link is the deal site's own page, so it says nothing about the shop
    if may_be_accessory(post.title, post.product_url):
        return False  # "LEGO 10497 Galaxy Explorer Stand": what the set sells for says nothing about it
    if _is_half_price_retro(post):
        return bool(known_shop(post.product_url) and not is_bulky(post.title))
    return bool(known_shop(post.product_url) and not no_goods(post.title) and not is_bulky(post.title) and not is_clothing_post(text, urls)
                and not never_worth(post.title, post.price, post.product_url))


_SEVERAL_SIZES_RE = re.compile(r"^\s*(?:available\s+)?(?:sizes|variants|options|colou?rs)\s*:[^\n]*\w\s*[,/|][^\n]*\w", re.IGNORECASE | re.MULTILINE)  # the smallest one's price against the biggest one's old price


def _made_up(post: MonitorPost) -> bool:
    """Argos posts often name an old price nobody asked: the price, or what it was before its 10% off, plus £75 or £23. A £4.50 peeler "was £80"
    (63 of the 122 deep cuts at Argos that were read on 23, 24 and 26 Dec)."""
    return "argos." in post.product_url and any(abs(post.was_price - before - more) < 0.03 for before in (post.price, post.price / 0.9) for more in (75, 23))


def is_great_cut(post: MonitorPost, text: str, urls: list[str], least_off: float) -> bool:
    """The post itself says that a make people look for costs a fraction of what this shop asked before."""
    return bool(post.price and post.was_price and post.was_price <= post.price * MOST_OFF and post.price <= post.was_price * (1 - least_off / 100) + 0.005
                and not _made_up(post) and not _SEVERAL_SIZES_RE.search(text) and is_wanted(post.title or "", post_brand(text)) and _can_be_sold_on(post, text, urls))


class PriceCuts:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], history: Any, notify: Callable[[WatchHit], Awaitable[Any]]) -> None:
        self.settings, self.session_factory, self.history, self.notify = settings, session_factory, history, notify
        self.path = Path(settings.version_file_path).with_name("price_cuts.json") if settings.version_file_path else None
        self._told: list[dict[str, Any]] = self._load()  # title, price, when and on which day

    async def consider(self, lead: NormalizedLead, known: Known | None = None) -> str:
        """What the user was told, or "". ``known``: its price on eBay, where there is one. Never raises."""
        try:
            return await self._consider(lead, known)
        except Exception as exc:
            logger.warning("Could not look at a price cut: %s", exc)
            return ""

    def worth_a_look(self, lead: NormalizedLead) -> bool:
        """A big price cut that would be told now with a guess of what it sells for: eBay is asked first (the user, 29 Dec 2026, about a coffee
        grinder: "Why did this not go via eBay to check price", and "yes, check big price cuts on eBay first"). Never raises."""
        try:
            if self.settings.price_cut_searches_per_day <= 0 or (found := self._new(lead, None, for_search=True)) is None or not found[2]:
                return False
            post, title, _ = found
            return bool(self._who(title, post, min(self._guesses(title, post)), one=one_each(f"{post.title} {title}", lead.unified_text, lead.channel_name)))
        except Exception as exc:
            logger.warning("Could not tell whether a price cut is worth a search: %s", exc)
            return False

    def _guesses(self, title: str, post: MonitorPost) -> list[float]:
        """What it may sell for when eBay was not asked: a part of its old price, or what another shop asks for it."""
        asks = [a["price"] for a in self.history.asks(title, post.retailer or "") if a.get("shop") != "HotUKDeals"] if self.history is not None else []
        usual = post.was_price or (200.0 if _is_half_price_retro(post) else 0.0)
        return [usual * SELLS_FOR, *asks]

    def _new(self, lead: NormalizedLead, known: Known | None, *, for_search: bool = False) -> tuple[MonitorPost, str, bool] | None:
        """The offer, its name and whether it is a big cut, when it is one to tell of and was not told yet."""
        most, text, urls = self.settings.price_cut_alerts_per_day, lead.unified_text, list(lead.urls or [])
        post = read_monitor_post(text, urls) or read_plain_post(text, urls) if most > 0 else None  # or typed by a person
        if post is None:
            return None
        retro = _is_half_price_retro(post)
        cut = is_great_cut(post, text, urls, self.settings.price_cut_min_off_pct)
        if not cut and for_search:
            cut = _is_amazon_self_cut(post, text, urls) or (retro and _can_be_sold_on(post, text, urls))
        if not cut and not (known is not None and known.sells and _can_be_sold_on(post, text, urls)):
            return None
        title = plain_title(full_title(post.title, text, post.product_url))
        if not title or (no_goods(title) and not retro):
            return None  # the post contradicts itself ("100ml", then "Size: 30ml"), or its fields say "Strap only"
        today, now = datetime.now(LONDON).date().isoformat(), time.time()
        self._told = [t for t in self._told if now - t["at"] < REMEMBERED_DAYS * 86400]
        of_today = [t for t in self._told if t["day"] == today]
        if len(of_today) >= most or not cut and sum(not t["cut"] for t in of_today) >= most // 2:  # half the places are kept for the big cuts
            return None
        if any(post.price > t["price"] * CHEAPER and self._same(title, t["title"], post.price, t["price"], post.product_url, t["url"]) for t in self._told):
            return None
        return post, title, cut

    async def _consider(self, lead: NormalizedLead, known: Known | None) -> str:
        if (found := self._new(lead, known)) is None:
            return ""
        (post, title, cut), text = found, lead.unified_text
        today, now = datetime.now(LONDON).date().isoformat(), time.time()
        sales = sorted(s.price_gbp for s in lead.seen_sales or lead.few_sales if s.price_gbp > 0)
        if known is None and lead.too_few_sales and not sales and not cut:
            return ""  # eBay was asked and nobody has sold one (70%+ off known makes still alert marked "eBay could not settle the price")
        if known is not None:  # no guess is needed
            count = known.in_30_days
            value, basis = known.sold_for, "its last checked price" if known.real else "an estimate"
            checked = "Not a price the app saw people pay on eBay UK: look at what it sells for before you buy several" if not known.real else \
                "" if count is None else f"{count} sold on eBay UK in the last 30 days"
        else:
            guess, *asks = self._guesses(title, post)
            made = [] if not sales else [min(sales) if len(sales) < 3 else median_low(sales)]  # of ten sales at £14 to £41, six made £16 or less
            value = min([guess, *asks, *made])
            basis = ("what the cheapest of its few eBay sales made" if len(sales) < 3 else f"what at least half of its {len(sales)} eBay sales made") if value in made else \
                "the lowest price another UK shop asks" if value in asks else f"{SELLS_FOR * 100:.0f}% of its old price"
            checked = (f"Only {len(sales)} eBay UK sale{'' if len(sales) == 1 else 's'} found" if 0 < len(sales) < 3 else f"{len(sales)} eBay UK sales seen, £{sales[0]:.0f} to £{sales[-1]:.0f}" if sales
                       else "eBay could not settle the price" if (lead.searched or lead.too_few_sales) else "Not checked on eBay") + ": look at what it sells for before you buy several"
        doubtful = known is None and value > post.price * MAX_MARKUP  # a £34 speaker that "was £260" never was: the maker asks £55 for it
        doubt = "Its old price looks too high to be true, so no profit is named here" if not sales or median_low(sales) <= post.price * MAX_MARKUP else \
            f"It seems to sell for over {MAX_MARKUP:.0f} times this price: make sure it is the same thing. No profit is named here"
        one = one_each(f"{post.title} {title}", text, lead.channel_name)
        posted = parse_posted(lead.timestamp)
        age = f"\nPosted {age_text(posted)}" if posted is not None and datetime.now(timezone.utc) - posted > timedelta(hours=1) else ""  # after a restart it may be from yesterday
        if not self._who(title, post, value, known=known is not None, one=one):
            return ""
        note = {"title": title, "price": post.price, "at": now, "day": today, "cut": cut, "url": post.product_url}
        self._told.append(note)  # before the first await: the same post may stand in two channels
        sent = False
        try:
            if await page_says_gone(post.product_url, text, post.price, posted, self.settings):
                logger.info("A price cut was sold out before it could be told: %s", title[:80])
                return ""
            for user_id, profit, over_bar in self._who(title, post, value, known=known is not None, one=one):  # again: another alert may have gone out meanwhile
                roi_pct = round((profit / post.price) * 100.0) if post.price > 0 else 0
                sent = await self._tell(WatchHit(
                    item_id=0, user_id=user_id, term=title, target_price_gbp=None, title=title, price_gbp=post.price, was_price_gbp=post.was_price, url=post.product_url,
                    shop=post.retailer or known_shop(post.product_url), channel_name=lead.channel_name, source="cut", tag="" if cut else "WORTH BUYING SEVERAL", profit_gbp=None if doubtful else profit,
                    note="\n".join(line for line in (
                        doubt if doubtful else f"If it sells for £{value:.0f}, {basis}, you make about £{profit:.0f} each after fees and postage ({roi_pct}% return)", checked,
                        "" if known is None or not known.real else "One to a person, most likely, and over your own profit bar" if one else
                        ("" if over_bar else "Under your profit bar, but ") + "the post names no limit of one each") if line) + age, cart_url=cart_link_in(text, unwrap_affiliate(post.product_url)),
                    codes=tuple(voucher_codes(text)))) or sent
        except asyncio.CancelledError:  # a restart while it was being sent: most likely it got through
            sent = True
            raise
        finally:
            if not sent:
                self._told.remove(note)  # nobody heard of it, so it does not count
            self._save()
        return (f"a big price cut: £{post.price:.2f}, was £{post.was_price:.2f}" if cut else f"worth buying several at £{post.price:.2f}") if sent else ""

    @staticmethod
    def _same(title: str, other: str, price: float, other_price: float, url: str = "", other_url: str = "") -> bool:
        """One product, by its title. Or by its shop page, or by the same price to the penny, when the titles only word it differently: one mug came as
        "35oz Stainless-Steel Straw Mug 994ml" from Discord, as "35oz Straw Mug" from Reddit and as "Rambler Mug 35oz" from HotUKDeals."""
        if title.lower() == other.lower() or is_same_item(title, SoldCompItem(price_gbp=1.0, title=other)):
            return True
        alike, page, page_ = _alike(title, other), _page(url), _page(other_url)
        if page and page == page_:
            return alike >= 0.3
        if page and page.split("/")[0] == page_.split("/")[0]:
            return alike == 1.0 and abs(price - other_price) < 0.011  # two pages of one shop, in a sale at one flat price: two scents, two colours
        return alike >= 0.75 and abs(price - other_price) < 0.011

    async def _tell(self, hit: WatchHit) -> bool:
        try:
            return await self.notify(hit) is not False
        except Exception as exc:  # one person's settings must not cost the others the message
            logger.warning("A price cut could not be told to user %s: %s", hit.user_id, exc)
            return False

    def _who(self, title: str, post: MonitorPost, value: float, *, known: bool = False, one: bool = False) -> list[tuple[int, float, bool]]:
        """(user, profit, whether that clears their own bar) for everybody it would pay for, who takes more than the HIGH PRIORITY alerts, has not muted it, and had no other alert for it at
        about this price or less. ``known``: it has a price, and no ordinary alert went out. When it clears the bar all the same, there was a reason for that.
        ``one``: nobody can buy more, so their own bar holds."""
        from app.services.research import calculate_uk_roi
        from app.services.worker import get_or_create_runtime_settings, snapshot_settings

        def makes(own, least: float, least_pct: float):
            rt = with_postage(snapshot_settings(own), title, post.price)
            return calculate_uk_roi(buy_price_gbp=post.price, avg_sold_price_gbp=value, fee_pct=rt.platform_fee_pct, shipping_gbp=rt.default_shipping_gbp,
                                    min_roi_pct=least_pct, min_net_profit_gbp=least, cashback_pct=0.0)

        out = []
        with self.session_factory() as db:
            shared = get_or_create_runtime_settings(db, self.settings)
            if known and makes(shared, shared.min_net_profit_gbp, shared.min_roi_pct).qualified:
                return []
            for user in db.execute(select(User).order_by(User.id.asc())).scalars().all():
                own = get_or_create_runtime_settings(db, self.settings, user.id)
                if not own.notify_high_roi or (own.notify_min_tier or "") == HIGH or is_muted(db, user.id, title, post.product_url):
                    continue
                roi = makes(own, max(MIN_PROFIT, own.min_net_profit_gbp) if one else MIN_PROFIT, MIN_ROI)
                if roi.qualified and not self._had_it(db, user.id, title, post.price, post.product_url):
                    out.append((user.id, roi.net_profit_gbp, makes(own, own.min_net_profit_gbp, own.min_roi_pct).qualified))
        return out

    def _had_it(self, db: Session, user_id: int, title: str, price: float, url: str) -> bool:
        """An ordinary alert or a watchlist hit named it this week at about this price or less: one shop's £12 mug, then another's at £20."""
        rows = db.execute(select(SentAlert).where(
            SentAlert.user_id == user_id, SentAlert.reached.is_(True), SentAlert.shelf.in_(("deal", "watchlist", "retiring", "release")),
            SentAlert.sent_at >= datetime.now(timezone.utc) - timedelta(days=REMEMBERED_DAYS))).scalars().all()
        told = [(row.product_title, row.price_gbp, row.product_url) for row in rows if row.product_title]
        for row in rows:  # one message about several products: "LEGO 76934 Ferrari F40: £8.00"
            told += [(found[1], float(found[2]), link) for words, link in row.items if (found := re.fullmatch(r"(.+): £(\d+(?:\.\d+)?)", words))]
        return any(asked is not None and asked < price / CHEAPER and self._same(title, plain_title(name), price, asked, url, link) for name, asked, link in told)

    def _load(self) -> list[dict[str, Any]]:
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8")) if self.path is not None else []
            return [{"title": str(t["title"]), "price": float(t["price"]), "at": float(t["at"]), "day": str(t["day"]), "cut": bool(t.get("cut", True)), "url": str(t.get("url", ""))} for t in kept]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._told), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save which price cuts were told: %s", exc)
