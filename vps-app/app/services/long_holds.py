"""Long-term holds (/holds): sealed LEGO that is about to go, why it is worth keeping for years, and why not.

The user, 26 Dec: "Make a section called long term holds and then in your report for each item explain why it's worth holding long terms".

A set that LEGO is about to stop making often sells for less today than it costs, so the feed hides it. It can still be worth keeping. Each
one gets a report of its own: a verdict, the reasons for it, the reasons against it, and the sums.

Rules, because somebody puts money on what stands here:

* Every reason is a fact about this very set (its price, its size, its year, its theme, its figures), and says where it comes from.
* What a fact is worth comes from studies that were read and checked (``SOURCES``). What collectors believe and nobody has shown is called that.
* What other sets did is never put as what this one will do. The worst recent year stands beside the good ones.
* A set that has too far to climb is called that, with the price at which it would be a good hold.
* "Price now" is a price somebody asks now: not one that a newer post, LEGO's own list or a sold-out page has ended.

No search is paid for and no AI is asked: today's eBay price is one the app already has (services/max_bid.py ``PriceBook``), the facts are the
open catalogue's (services/lego_facts.py), and that a set is going is LEGO's own word (services/retiring_lego.py).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import cached_property, lru_cache
from statistics import median
from typing import Any, Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Deal, WatchItem
from app.services import mutes, one_card, page_answer, page_price
from app.services.code_price import price_without_code
from app.services.dead_links import LEFT
from app.services.lego_facts import SET_URL, LegoFacts, SetFacts, words_in
from app.services.link_checker import UNVERIFIED_MAX_AGE
from app.services.max_bid import KnownPrice
from app.services.postage import with_postage
from app.services.price_history import shop_id
from app.services.product_key import product_key
from app.services.retiring_lego import RetiringLego, RetiringSet
from app.services.user_state import not_dismissed, visible_to
from app.services.whole_set import is_whole, without_the_rest

OFFER_DAYS = 14  # a price older than that has probably gone
WAITING_DAYS = 120  # so long a set without a price now stays on the page after it was last named as retiring (as on the watchlist)
LEGO_READ_DAYS = 8  # LEGO's page is read once a week
UNDER_RRP = 0.85  # where no eBay price is known, the safe price is one that pays for itself at 15% under its retail price
ODD = page_price.MISREAD  # so many times under its retail price is a mistake, a deposit or a part of the set; so many times over it a mistake

_THE_LIST = "lego's own list"

GOOD, FAIR, SLOW, NO, UNKNOWN = "good", "fair", "slow", "no", "unknown"
LEVELS = {GOOD: "Good hold", FAIR: "Fair hold", SLOW: "Slow hold", NO: "Not at this price", UNKNOWN: "No eBay price yet"}
_NUMBERS_RE = re.compile(r"\d{4,6}")
_SOLD_OUT = "It has sold out there since."
_NO_PAGE_RE = re.compile(r"\bHTTP 4|not found|dead by hand|redirected|listing ended")
# "Use code TOYS20 at checkout for 20% off", "£5 off with code TOYS5"
_CODE_OFF_RE = re.compile(r"(?:(\d{1,2})\s?%|£(\d{1,3}(?:\.\d\d)?)\s+off)[^.\n]{0,40}\b(?:code|voucher|coupon)|\b(?:code|voucher|coupon)\b[^.\n]{0,60}?(?:\b(\d{1,2})\s?%|£(\d{1,3}(?:\.\d\d)?)\s+off)", re.IGNORECASE)
SAME_POST = timedelta(minutes=10)  # the watchlist reads a post as it comes in, and the deal made of it is stored within minutes

@dataclass(frozen=True)
class Source:
    name: str
    url: str
    what: str  # what it looked at, and how far it can be trusted


# Each was read, and each figure below checked against it, on 26 Dec 2026
SOURCES = {
    "after": Source("Brickfact: LEGO prices after retirement", "https://brickfact.com/blog/research/lego-eol-price-study",
                    "Sets that went in 2011 to 2024, up to September 2026. Estimated sealed prices from the month they went, before fees and postage. The firm sells a LEGO price app"),
    "paid": Source("Brickfact: LEGO investment study", "https://brickfact.com/blog/research/lego-investment-study",
                   "What 12,931 of its users say they paid and got, up to September 2026"),
    "2026": Source("Brickfact: sets retiring at the end of 2026", "https://brickfact.com/blog/research/lego-sets-retiring-end-of-2026",
                   "157 sets at ten UK shops, 7 to 10 December 2026"),
    "theme": Source("Brickfact: LEGO theme performance", "https://brickfact.com/en-gb/blog/research/lego-theme-performance",
                    "Estimated sealed prices from August 2021 to August 2026"),
    "hse": Source("Dobrynskaya and Kishilova: LEGO, the toy of smart investors", "https://wp.hse.ru/data/2020/09/16/1583081489/80FE2020.pdf",
                  "University study of 2,322 sets, 1987 to 2015, in US prices"),
    "vse": Source("Pauk: returns on LEGO sets and what sets their price", "https://insis.vse.cz/zp/95517",
                  "Student thesis in Czech, 19,897 sales of 915 sets, new and used, 2024 to 2026"),
    "remake": Source("FireStar Toys: LEGO investment", "https://blog.firestartoys.com/?p=6579", "One shop's account of one set"),
    "catalogue": Source("Rebrickable, the open LEGO catalogue", "https://rebrickable.com/downloads/", "Year, pieces, theme and minifigures of each set"),
}
# The middle set's change in value after it went, in per cent: by the year it went, two years on ...
TWO_YEARS = {2020: 24.7, 2021: 18.5, 2022: 3.9, 2023: 23.9}
# ... and of all that went in 2011 to 2024, by years since
ALL_YEARS = {1: 22.3, 2: 41.0, 3: 55.5, 5: 96.9}
WORST_YEAR = min(TWO_YEARS, key=TWO_YEARS.get)
WORST = TWO_YEARS[WORST_YEAR]
USUAL = round((sorted(TWO_YEARS.values())[1] + sorted(TWO_YEARS.values())[2]) / 2, 1)  # the middle of those four years
BEST_LATELY = max(TWO_YEARS.values())
IN_TWO, IN_THREE = ALL_YEARS[2], ALL_YEARS[3]
LIMITS = tuple(float(round(rise)) for rise in (WORST, USUAL, IN_TWO))  # good, fair, slow: whole numbers, so that a verdict never says "it has to rise 21%, and it rose 21%, so no"
USUAL_OFF = 17.5  # how far under retail the best UK price of a retiring set was in early December 2026
ENOUGH_TO_COMPARE = 20  # from so many sets on LEGO's own list its own prices say what is usual this week
# theme -> (what its middle set rose, what all sets rose, in how many years, and lately: when, its middle set, all sets)
THEMES = {"ninjago": (102.7, 28.9, "five", ("the last year", 10.0, 1.7)), "super heroes marvel": (43.3, 28.9, "five", ("the last three years", 6.2, 11.4)),
          "star wars": (42.3, 28.9, "five", ("the last year", 1.4, 1.7)), "city": (26.9, 28.9, "five", None), "technic": (14.6, 28.9, "five", None), "creator": (10.4, 28.9, "five", None),
          "friends": (5.1, 28.9, "five", None), "brickheadz": (1.4, 11.4, "three", ("the last year", -2.9, 1.7))}
_NAMES = {"super heroes marvel": "Marvel", "super heroes dc": "DC", "lego ideas and cuusoo": "Ideas", "lego art": "Art", "brickheadz": "BrickHeadz", "dreamzzz": "DREAMZzz", "sonic the hedgehog": "Sonic"}
SMALL = 340  # pieces: sets below that did best
DEAR = 100.0  # sets from about that price on rose less


@dataclass(frozen=True)
class Offer:
    price: float
    shop: str
    url: str
    seen: datetime
    deal_id: str = ""
    code: bool = False  # the price needs a code or voucher, by the post's own words


@dataclass(frozen=True)
class Reason:
    text: str
    source: str = ""  # one of SOURCES; "" = a plain fact of the app's own
    link: tuple[str, str] | None = None  # (words, address) where the fact itself can be looked up


@dataclass(frozen=True)
class Outcome:
    when: str
    sells_for: float
    profit: float
    rise: float | None = None


@dataclass
class Hold:
    set: RetiringSet
    facts: SetFacts | None
    now: datetime
    offer: Offer | None = None  # the cheapest price now
    others: list[Offer] = field(default_factory=list)
    known: KnownPrice | None = None  # what it sells for on eBay today
    fee: float = 0.0  # share of the sale that goes in fees
    postage: float = 0.0
    bar_roi: float = 0.0  # the user's own minimum
    bar_profit: float = 0.0
    usual_off: float = 0.0  # what LEGO itself takes off the middle one of the sets on its list this week; 0 = not known
    at_lego: float | None = None  # what LEGO itself asks for it now
    post_at: Callable[[float], float] | None = None  # the postage of one bought at this price: LEGO sends a dear set in a bigger box
    odd: list[Offer] = field(default_factory=list)  # prices too low to be this set's
    was: Offer | None = None  # the deal the user came from, when its price is over ...
    over: str = ""  # ... and why

    # ---- the sums ----
    @property
    def number(self) -> str:
        return self.set.number

    @property
    def title(self) -> str:
        return self.set.title

    def profit_at(self, sells_for: float, price: float | None = None) -> float:
        price = price if price is not None else self.offer.price if self.offer else 0.0
        return round(sells_for - round(sells_for * self.fee, 2) - self.postage - price, 2)

    def sale_for(self, wanted: float, price: float | None = None) -> float:
        """The sale price that leaves this much after fees and postage."""
        price = price if price is not None else self.offer.price if self.offer else 0.0
        return math.ceil((price + self.postage + wanted) / (1 - self.fee) * 100 - 1e-6) / 100

    @property
    def off(self) -> float:
        """How far under its UK retail price the price now is, in per cent."""
        return round((1 - self.offer.price / self.set.rrp) * 100, 1) if self.offer else 0.0

    def _usual(self) -> tuple[float, str, str]:
        """How far under retail such sets are sold anyway: (per cent, in words, source)."""
        if self.usual_off:
            return self.usual_off, f"LEGO itself takes {self.usual_off:.0f}% off the middle one of the sets on its list this week.", ""
        return USUAL_OFF, f"In early December the best UK price of a set that goes this winter was typically {USUAL_OFF:.0f}% under retail.", "2026"

    @property
    def even_at(self) -> float | None:
        return self.sale_for(0.0) if self.offer else None

    @property
    def climb(self) -> float | None:
        """How far today's eBay price has to rise until it pays for itself, in per cent. Below nothing: it makes money today."""
        return (self.even_at / self.known.market - 1) * 100 if self.offer and self.known else None

    @property
    def rise(self) -> int:
        """The same for a sentence: never "0%" while something is missing, and never a limit that it is over."""
        if self.climb is None or self.climb <= 0:
            return 0
        return next((int(limit) + 1 for limit in LIMITS if limit + 1e-6 < self.climb < limit + 0.5), max(round(self.climb), 1))

    @property
    def today(self) -> float | None:
        return self.profit_at(self.known.market) if self.offer and self.known else None

    @property
    def target(self) -> float | None:
        """What it must sell for to leave the user's own minimum profit and return."""
        return self.sale_for(max(self.bar_profit, self.offer.price * self.bar_roi / 100)) if self.offer else None

    @property
    def enough_today(self) -> bool:
        """eBay's price today leaves the user's own minimum already."""
        return bool(self.offer and self.known and self.known.market >= self.target)

    @cached_property
    def replaced(self) -> list[list[Any]]:
        """Sets of the same name and about the same size that came out after this one: a small one for children takes no buyer away from
        the big one for collectors. A name of one word ("Venom") can be a mask, a figure or a car, and one with a word of its own is
        another thing: "Mini Disney Ariel's Castle" is not the "Mini Disney Castle"."""
        f = self.facts
        return [s for s in f.like if s[2] > f.year and 0.5 <= s[3] / max(f.pieces, 1) <= 2 and len(words_in(s[1])) > 1 and words_in(s[1]) <= words_in(f.name)] if f else []

    @property
    def looks_wrong(self) -> bool:
        """The price is too low to be this set's."""
        return self.offer is not None and self.offer.price * ODD < self.set.rrp

    # ---- the verdict ----
    def _level(self, even_at: float, replaced: bool | None = None) -> str:
        if self.known is None or not even_at:
            return UNKNOWN if even_at <= self.set.rrp else NO
        climb = (even_at / self.known.market - 1) * 100
        limits = (0.0, *LIMITS[:2]) if (self.replaced if replaced is None else replaced) else LIMITS  # a newer one of the same thing: count on less
        return next((level for limit, level in zip(limits, (GOOD, FAIR, SLOW)) if climb <= limit + 1e-6), NO)

    @property
    def level(self) -> str:
        return "" if self.offer is None else UNKNOWN if self.looks_wrong else self._level(self.even_at)

    @property
    def label(self) -> str:
        return "Check this price" if self.looks_wrong else LEVELS.get(self.level, "Waiting for a price")

    @property
    def worth_it(self) -> bool:
        return self.level == GOOD

    @cached_property
    def pay_at_most(self) -> float:
        """The highest price at which it is a good hold. Without an eBay price: at which it pays for itself 15% under its retail price."""
        def fits(pence: int) -> bool:
            price = pence / 100
            even_at = math.ceil((price + (self.post_at(price) if self.post_at else self.postage)) / (1 - self.fee) * 100 - 1e-6) / 100
            return even_at <= UNDER_RRP * self.set.rrp if self.known is None else self._level(even_at) == GOOD

        low, high = 0, math.ceil(100 * (self.known.market * (1 + LIMITS[0] / 100) if self.known else self.set.rrp)) + 1
        while high - low > 1:  # the postage goes up with the price, so there is one price where it stops
            middle = (low + high) // 2
            low, high = (middle, high) if fits(middle) else (low, middle)
        return low / 100

    def _cheap_enough(self) -> str:
        """What it would have to cost."""
        if not self.pay_at_most:
            return " No price makes it a good hold: on eBay it brings less than the postage and fees."
        if self.known:
            return f" At {_gbp(self.pay_at_most)} or less it would be a good hold."
        return (f" There is no eBay price for it yet, so what to pay is a guess: at {_gbp(self.pay_at_most)} it pays for itself if it sells for {(1 - UNDER_RRP) * 100:.0f}% under its retail price. "
                "Sets that are often sold off bring less than that, so look at eBay's sold listings first.")

    @property
    def verdict(self) -> str:
        """The verdict in a sentence or two: what has to happen, and how likely the years behind us make it."""
        if self.offer is None:
            return "The app knows no shop that has it now." + self._cheap_enough()
        if self.looks_wrong:
            return f"This price is less than a quarter of its {_gbp(self.set.rrp)} retail price. It may be a mistake or only a part of the set, so look closely before you buy."
        cheaper = "" if self.offer.price <= self.pay_at_most else self._cheap_enough()
        if self.known is None:
            share = f"{(1 - self.even_at / self.set.rrp) * 100:.0f}% under its retail price" if self.even_at < 0.995 * self.set.rrp else "its full retail price" if self.level == UNKNOWN else "more than its retail price"
            return f"At {_gbp(self.offer.price)} it pays for itself once it sells for {_gbp(self.even_at)}, which is {share}." + (
                cheaper or " The app has no eBay price for it yet, so look at eBay's sold listings first.")
        if self.climb <= 0:
            return f"It pays for itself already: sold today it makes {_gbp(max(self.today, 0.0))}. Keeping it is for a bigger profit."
        need = f"eBay's price has to rise {self.rise}% before it pays for itself."
        if self.rise <= LIMITS[0]:
            said = f"Even in {WORST_YEAR}, the worst of the last years, the middle set rose that much in two years, though about half rose less."
        elif self.rise <= LIMITS[1]:
            said = f"The middle set of the last years rose about {USUAL:.0f}% in the two years after it went. So two usual years give you your money back and little more."
        elif self.rise <= LIMITS[2]:
            said = (f"The middle set of 2011 to 2024 rose that much in two years ({IN_TWO:.0f}%), but the middle set of the last years did not ({USUAL:.0f}%). Think of three years or more, and only with "
                    "money and room you will not need.")
        else:
            said = f"That is more than you can count on: the middle set of the last years rose about {USUAL:.0f}% in two years."
        newer = ""
        if self.replaced:
            newer = " LEGO has brought out a newer one of the same thing, so count on less" + (": this is one step lower." if self.level != self._level(self.even_at, False) else ".")
        return f"{need} {said}{newer}{cheaper}"

    # ---- the sums as a table ----
    def outcomes(self) -> list[Outcome]:
        if self.offer is None or self.known is None or self.looks_wrong:
            return []
        rows = [("Sold today", None), (f"In two years, if it does as the middle set that went in {WORST_YEAR}, the worst of the last years", WORST),
                ("In two years, if it does as the middle set of the last years", USUAL), ("In three years, if it does as the middle set of 2011 to 2024", IN_THREE)]
        out = []
        for when, rise in rows:
            price = round(self.known.market * (1 + (rise or 0.0) / 100), 2)
            out.append(Outcome(when, price, self.profit_at(price), rise))
        return out

    # ---- the reasons ----
    def _going(self) -> str:
        s, day = self.set, f"{self.set.seen.day} {self.set.seen:%B}"
        if not s.by_lego:
            return f"It is said to retire soon (named on {day}). It was not on LEGO's own list of last chances when the app last read it, so check it."
        if s.gone:
            return f"LEGO has probably stopped making it: its list of last chances named it until {day}, and does so no more."
        since = "" if self.now - s.seen <= timedelta(days=LEGO_READ_DAYS) else " The app could not read the list since."
        return f"LEGO is about to stop making it: it was on LEGO's own list of last chances on {day}.{since}"

    def why(self) -> list[Reason]:
        f, s, out = self.facts, self.set, []
        out.append(Reason(f"{self._going()} When the shops have sold out, no new ones come. The middle set that went in 2011 to 2024 was worth {ALL_YEARS[2]:.0f}% more two years later. The last years were "
                          f"weaker: {WORST:.0f}% to {BEST_LATELY:.0f}%.", "after"))
        usual, words, source = self._usual()
        priced = self.offer is not None and not self.looks_wrong  # a price that is a mistake is no reason
        if priced and self.off > usual + 2 and not self.dearer_than_ebay:
            good = "The price is good" if self.known and self.level == GOOD else "It is cheap against its retail price"
            out.append(Reason(f"{good}: {_gbp(self.offer.price)} is {self.off:.0f}% under {_gbp(s.rrp)}. {words}", source))
        if priced and self.off >= 40 and self.level != NO:
            out.append(Reason("A low price has made the biggest difference: buyers who usually paid at least 40% under retail made 14% a year, those who paid less than 20% under it 4%. No two themes were that "
                              "far apart. But a set that is often sold so cheaply is worth less too, so go by its eBay price, not by its retail price.", "paid"))
        if priced and self.even_at < 0.95 * s.rrp and self.level != NO:
            out.append(Reason(f"It does not have to become rare to pay for itself. It has to sell for {_gbp(self.even_at)}, and that is {(1 - self.even_at / s.rrp) * 100:.0f}% under what LEGO asked for it."))
        if self.known and (self.known.sold_30d or 0) >= 8:
            out.append(Reason(f"People are buying it: {self.known.sold_30d} sold on eBay in 30 days, so you can sell when you want to."))
        if f:
            page = (f"{f.name} at Rebrickable", SET_URL.format(number=f.number))
            if 0 < f.pieces < SMALL:
                out.append(Reason(f"It is a small set: about {f.pieces} pieces. Sets of fewer than {SMALL} rose most up to 2015, though on a cheap set that is little money.", "hse", page))
            if f.year >= s.seen.year and f.series != "Star Wars" and s.rrp < DEAR:  # for those two the study found little or nothing
                out.append(Reason(f"It was not on sale for long: it came out in {f.year}. Sets that were on sale for longer tended to rise less.", "vse", page))
            if (rose := THEMES.get(f.series.lower())) and rose[0] > rose[1]:
                out.append(Reason(f"{self.series} did better than most themes: {self._rose(rose)}", "theme"))
            if figures := self._figures():
                out.append(Reason(figures, "", page))
        return out

    @property
    def dearer_than_ebay(self) -> bool:
        return bool(self.offer and self.known and self.offer.price > self.known.market)

    @property
    def series(self) -> str:
        return _NAMES.get(self.facts.series.lower(), self.facts.series) if self.facts else ""

    @staticmethod
    def _rose(rose: tuple[float, float, str, tuple[str, float, float] | None]) -> str:
        theirs, all_sets, years, lately = rose
        last = "" if lately is None else f" {'But in' if lately[1] < lately[2] < all_sets < theirs else 'In'} {lately[0]} it {'rose' if lately[1] > 0 else 'fell'} {abs(lately[1]):.0f}%, and all sets rose {lately[2]:.0f}%."
        return f"its middle set rose {theirs:.0f}% in {years} years, against {all_sets:.0f}% for all sets.{last}"

    def _figures(self) -> str:
        """Only characters that are in no other set at all. A version of its own is nothing special: nine in ten sets with figures have one."""
        if not (alone := self.facts.alone):
            return ""
        return (f"As far as the catalogue shows, {_list(alone[:4])}{' and others' if len(alone) > 4 else ''} {'are' if len(alone) > 1 else 'is'} in no other LEGO set. Collectors look for such figures, but no study has shown what "
                "that adds to a sealed set, and LEGO can use them again.")

    def against(self) -> list[Reason]:
        f, s, out = self.facts, self.set, []
        if self.today is not None and self.today < 0:
            less = ", which is less than this price" if self.dearer_than_ebay else ""
            out.append(Reason(f"If you had to sell it today you would lose {_gbp(-self.today)}: it goes for about {_gbp(self.known.market)} on eBay{less}."))
        usual, words, source = self._usual()
        if self.offer and self.off <= usual + 2:
            out.append(Reason(f"The price is nothing special: {_gbp(self.offer.price)} is {_under(self.off)} its {_gbp(s.rrp)} retail price. {words}", source))
        if self.offer and self.at_lego and self.at_lego <= 0.9 * s.rrp and self.at_lego <= 1.02 * self.offer.price:
            out.append(Reason(f"LEGO itself is selling it off at {_gbp(self.at_lego)}, so anybody can get one at that price just now. Many of them may be kept to be sold later."))
        if f:
            page = (f"{f.name} at Rebrickable", SET_URL.format(number=f.number))
            if self.replaced:
                out.append(Reason(f"LEGO has brought out a newer one already: {_sets(self.replaced)}. A new version can take the buyers away. When the Taj Mahal came back in 2017, one shop saw the old one fall to "
                                  "about half.", "remake", page))
            elif f.like:
                again = "LEGO makes this subject again and again" if len(f.like) > 1 else "LEGO has made this subject more than once"
                out.append(Reason(f"{again}: {_sets(f.like)}. A new version can take the buyers away.", "", page))
            if f.year <= s.seen.year - 3 and f.series != "Star Wars" and s.rrp < DEAR:
                out.append(Reason(f"It was on sale for years: it came out in {f.year}. Sets that were on sale for longer tended to rise less.", "vse", page))
            if (rose := THEMES.get(f.series.lower())) and rose[0] < rose[1] - 5:
                out.append(Reason(f"{self.series} is a weak theme for this: {self._rose(rose)}", "theme"))
        if s.rrp >= DEAR:
            out.append(Reason("It is a dear set, so more of your money waits. Sets of about £90 and more brought a middle return of 20%, all sets together 45%.", "vse"))
        if self.known and self.offer:
            third = self.outcomes()[-1].profit if self.outcomes() else 0.0
            if 0 < third < max(10.0, self.bar_profit):
                out.append(Reason(f"It is little money for the wait: even after three good years about {_gbp(third)} for each one."))
            if self.known.sales and self.known.sales < 5:
                out.append(Reason(f"The eBay price rests on only {self.known.sales} sale{'' if self.known.sales == 1 else 's'}. Look at the sold listings before you buy."))
        out.append(Reason("Nobody can promise it. After 13% for fees and postage one sale in four made a loss, and only 12 in 100 collectors did better than a world share fund.", "paid"))
        return out

    @property
    def sell_from(self) -> int:
        """The first year in which to think of selling: two years after it goes, or three for one that has far to climb."""
        return self.set.seen.year + (3 if self.level in (SLOW, NO) else 2)

    def sources(self) -> list[Source]:
        used = [r.source for r in (*self.why(), *self.against()) if r.source]
        if self.known and self.offer:
            used.append("after")
        if self.facts:
            used.append("catalogue")
        return [SOURCES[key] for key in SOURCES if key in used]

    def in_short(self) -> str:
        """One line for an alert."""
        if self.offer is None:
            return "A long-term hold"
        if self.looks_wrong:
            return f"Check this price first: it is less than a quarter of the {_gbp(self.set.rrp)} retail price"
        if self.known is None:
            return f"No eBay price yet: it pays for itself once it sells for {_gbp(self.even_at)}"
        return f"{self.label}: " + ("it pays for itself already" if self.climb <= 0 else f"eBay's price has to rise {self.rise}% before it pays for itself")


def _gbp(v: float) -> str:
    return f"{'−' if v < 0 else ''}£{abs(v):,.2f}"


def _under(off: float) -> str:
    return "at" if abs(off) < 1 else f"{off:.0f}% under" if off > 0 else f"{-off:.0f}% over"


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _sets(rows: list[list[Any]]) -> str:
    return _list([f"{number} {name} ({year}, {pieces:,} pieces)" for number, name, year, pieces in rows[:3]])


@lru_cache(maxsize=one_card.REMEMBER)
def number_of(title: str, url: str = "") -> str:
    """The set number a title stands for, or "" when it is no LEGO set or names several."""
    key = product_key(without_the_rest(title), url)
    return key[5:] if key.startswith("lego:") else ""


@dataclass(frozen=True)
class _Word:
    """Something the app heard about one page: what it asks for the set, or that the set has gone there. ``post.when`` is when that was
    true, ``said`` when the offer was posted first. For every page the last word counts."""
    post: one_card.Post
    said: datetime
    passed: bool = False  # the user has done with it
    unsure: bool = False  # true on the day it was posted, but nobody could check that page since: no price to show
    gone: str = ""  # what became of it, for the user
    no_price: bool = False  # it is there, and nothing was said of its price
    code: bool = False  # the price is one with a code or voucher ...
    shelf: tuple[float, float] = (0.0, 0.0)  # ... and what the page itself then asks lies between these two: that is no new price

    def later(self, when: datetime | None, price: float | None = None, gone: str = "", **more) -> "_Word":
        """The next word on the same page. Never as early as the post itself."""
        when = max(when or self.post.when, self.post.when + timedelta(microseconds=1))
        if price is not None and not self.explains(price):
            more.update(code=False, shelf=(0.0, 0.0))
            asked = price
        else:
            asked = self.post.price
        return replace(self, **{**dict(post=replace(self.post, when=when, price=asked, dead=bool(gone)), gone=gone, unsure=False), **more})

    def explains(self, dearer: float) -> bool:
        return self.post.price < dearer and self.shelf[0] <= dearer <= self.shelf[1]


def _with_its_code(word: _Word, *said: str) -> _Word:
    """The price may be one with a code, by the words of the post. How much that takes off says up to what price of the page it holds; where it
    is not said, 30%."""
    post = word.post
    said = said or (post.title, post.text)
    if any(one_card.needs_code(text) for text in said):
        full = [post.price / (1 - int(pct) / 100) if pct else post.price + float(off) for m in _CODE_OFF_RE.finditer("\n".join(said))
                for pct, off in [(m[1] or m[3], m[2] or m[4])] if not pct or int(pct) < 80]
        return replace(word, code=True, shelf=(post.price, 1.03 * max(full, default=post.price / 0.7)))
    shelf = price_without_code(post.price)
    return replace(word, shelf=(shelf[0] - 0.02, shelf[0] + 0.02)) if shelf else word


@dataclass
class _Prices:
    """What is asked for one set."""
    offers: list[Offer] = field(default_factory=list)  # each shop once, the cheapest first
    odd: list[Offer] = field(default_factory=list)
    of_deal: dict[str, Offer] = field(default_factory=dict)  # every open price that came from a deal, dismissed ones too
    over: dict[str, str] = field(default_factory=dict)  # why the price of a deal is over
    at_lego: float | None = None


def _when(text: Any) -> datetime | None:
    try:
        return one_card.aware(datetime.fromisoformat(str(text)))
    except ValueError:
        return None


def _passes_on(post: one_card.Post) -> bool:
    """Only a post about the offer: all it says of the shop's page is the shop's name."""
    page = one_card.page_of(post.url)
    return page is None or page.passes_on


def _shop(post: one_card.Post) -> str:
    return "" if (shop := shop_id(post.shop)) in one_card._NO_SHOP else shop


def _same_post(hit: one_card.Post, post: one_card.Post, stored: datetime) -> bool:
    """The watchlist's hit and this deal came from one and the same post."""
    if abs(hit.price - post.price) > 0.01 or not post.when - SAME_POST <= hit.when <= stored + SAME_POST or _shop(hit) and _shop(post) and _shop(hit) != _shop(post):
        return False
    page = one_card.page_of(hit.url)
    return bool(page and page.is_same(one_card.page_of(post.url))) or _passes_on(hit) or _passes_on(post) or bool(_shop(hit)) and _shop(hit) == _shop(post)


def _read_there(word: _Word, read: tuple[float, datetime, str], **more) -> _Word:
    """What a later post of the page or the shop's own list said (services/page_price.py)."""
    price, when, title = read
    out = word.later(when, price, **more)
    if abs(price - word.post.price) <= 0.01:
        out = replace(out, code=word.code, shelf=word.shelf)  # the same offer once more
    return out if out.code else _with_its_code(out, title)


def _same_page(later: one_card.Post, post: one_card.Post) -> bool:
    """``later`` speaks of the page that ``post`` is about. A post without the shop's own link stands for the page of the shop it names, but
    that such a post has gone says nothing about the shop. LEGO has one page for a set."""
    page = one_card.page_of(later.url)
    if later.url and later.url == post.url or later.id and later.id == post.id or page and page.is_same(one_card.page_of(post.url)):
        return True
    if later.dead and _passes_on(later) and later.id != _THE_LIST:
        return False
    if _is_lego(later) and _is_lego(post):
        return True
    return bool(_shop(later)) and _shop(later) == _shop(post) and (_passes_on(later) or _passes_on(post))


def _both_true(one: _Word, other: _Word) -> bool:
    """One is the price with a code, and the other what the page itself asks."""
    cheap, dear = sorted((one, other), key=lambda w: w.post.price)
    return not one.post.dead and not other.post.dead and not dear.code and cheap.explains(dear.post.price)


def _last_word(later: list[_Word]) -> _Word | None:
    """What counts of the later words on a page, the newest first. That it is in stock takes back an earlier "sold out", and leaves the price
    as it was."""
    back = False
    for w in later:
        if w.no_price:
            back = True
        elif not (back and w.post.dead):
            return w
    return None


def _surely_now(words: list[_Word]) -> _Word | None:
    """The newest word that vouches for today's price. Where nobody could check the newest one, an earlier one that said the same will do."""
    last = _last_word(words)
    if last is None or last.post.dead:
        return None
    for w in words[words.index(last):]:
        if w.no_price:
            continue
        if w.post.dead or abs(w.post.price - last.post.price) > 0.01:
            return None
        if not w.unsure:
            return w
    return None


def _as_posted(d: Deal) -> one_card.Post:
    """The deal at the shop it was posted for, before it was moved."""
    post, before = one_card.as_post(d), json.loads(d.before_move_json or "{}")
    if left := before.get(LEFT):
        return replace(post, url=str(left[0].get("url") or ""), shop=str(left[0].get("shop") or ""), price=float(left[0].get("price") or 0))
    return replace(post, url="", shop="", price=float(before.get("buy_price_gbp") or 0)) if before else post


def _is_lego(post: one_card.Post) -> bool:
    page = one_card.page_of(post.url)
    return shop_id(post.shop) == "lego" or bool(page) and (page.host == "lego.com" or page.host.endswith(".lego.com"))


class LongHolds:
    def __init__(self, settings, retiring: RetiringLego, facts: LegoFacts, book, now=lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.retiring, self.facts, self.book, self._now = settings, retiring, facts, book, now

    def ready(self, user_id: int) -> None:
        """Have the sold prices read. Ask it before a database session is opened: the first time after a start it takes seconds, and those who
        wait for it with a session in hand can use them all up."""
        self.book.prices(user_id)

    # ---- what it costs now ----
    def _prices(self, db: Session, user_id: int, sets: dict[str, RetiringSet], own: Deal | None = None) -> dict[str, _Prices]:
        """Every price of the last days that is still open. ``own``: a deal the user scanned, for the report that is about it."""
        since, seen = self._now() - timedelta(days=OFFER_DAYS), {number: [] for number in sets}
        named = db.execute(select(Deal.id, Deal.title, Deal.buy_url).where(Deal.owner_user_id.is_(None), Deal.ingested_at >= since, visible_to(user_id),
                                                                         or_(Deal.title.icontains("lego"), Deal.buy_url.icontains("lego")))).all()
        ours = {i: number for i, title, url in named if any(n in sets for n in _NUMBERS_RE.findall(f"{title} {url}")) and (number := number_of(title, url or "")) in sets}
        deals = list(db.execute(select(Deal).where(Deal.id.in_(list(ours)))).scalars()) if ours else []
        passed = set(ours) - set(db.execute(select(Deal.id).where(Deal.id.in_(list(ours)), not_dismissed(user_id))).scalars()) if ours else set()
        if own is not None:
            deals.append(own)
            ours[own.id] = next(iter(sets))
        page_price.attach(db, deals)
        first: dict[str, list[tuple[one_card.Post, datetime]]] = {number: [] for number in sets}  # each deal as it was posted, and when it was stored
        for d in deals:
            seen[ours[d.id]] += self._words_of(d, d.id in passed)
            post = _as_posted(d)
            first[ours[d.id]].append((post, max(post.when, one_card.aware(d.ingested_at) or post.when)))
        hits = db.execute(select(WatchItem).where(WatchItem.user_id == user_id, WatchItem.product_key.in_([f"lego:{n}" for n in sets]), WatchItem.last_hit_at >= since,
                                                  WatchItem.last_hit_price_gbp > 0, WatchItem.last_hit_url != "")).scalars().all()
        noted = page_price.rows_of(db, {w.last_hit_url for w in hits})
        for w in hits:
            s = sets[w.product_key[5:]]
            hit = replace(self._post(s), title=w.last_hit_title or s.title, url=w.last_hit_url, shop=w.last_hit_shop or "", price=w.last_hit_price_gbp, when=one_card.aware(w.last_hit_at))
            if not any(_same_post(hit, post, stored) for post, stored in first[s.number]):  # else the deal says the same, and knows what became of it
                seen[s.number].append(word := _with_its_code(_Word(hit, hit.when)))
                if read := page_price.since(noted.get(w.last_hit_url), hit.title, hit.price, hit.when):
                    seen[s.number].append(_read_there(word, read))
        for s in sets.values():
            if s.by_lego and s.price and s.url:
                read, none_left = s.gone or s.seen, bool(s.gone) or not s.in_stock
                seen[s.number].append(_Word(replace(self._post(s), id=_THE_LIST, url=s.url, shop="LEGO", price=s.price, when=read, dead=none_left), read, gone="LEGO has none left." if none_left else ""))
        return {number: self._still_open(sets[number], words) for number, words in seen.items()}

    def _words_of(self, d: Deal, passed: bool) -> list[_Word]:
        """What is known through one deal: what was posted, what its page has said since, and the pages it was moved away from."""
        out, before, post = [], json.loads(d.before_move_json or "{}"), replace(one_card.as_post(d), dead=False, dearer_now=False)
        for left in before.get(LEFT, []):
            there = _Word(replace(post, id="", url=str(left.get("url") or ""), shop=str(left.get("shop") or ""), price=float(left.get("price") or 0)), post.when, passed)
            there = there if out else _with_its_code(there)  # a code is the first shop's
            out += [there, *self._answers(there, left.get("answer") or {})]
        here, answer = _Word(post, post.when, passed), page_answer.read(d)
        here = here if before else _with_its_code(here)
        # Most big shops let no program look: after two days the app stops showing such a price
        nobody_knows = (d.link_status or "") in one_card.DEAD_STATUSES and d.link_status_detail in (page_answer.NOT_CHECKED, page_answer.NOT_CONFIRMED)
        out += [replace(here, unsure=nobody_knows and (bool(answer.get("gone")) or not self._just_read(answer.get("seen_at")))), *self._answers(here, answer, nobody_knows)]
        if read := getattr(d, "page_read", None):
            out.append(_read_there(here, read, unsure=nobody_knows and not self._just_read(read[1])))
        return out

    def _just_read(self, when: Any) -> bool:
        when = when if isinstance(when, datetime) else _when(when)
        return when is not None and self._now() - when <= UNVERIFIED_MAX_AGE

    def _answers(self, word: _Word, answer: dict[str, Any], nobody_knows: bool = False) -> list[_Word]:
        """What the page has said since (services/page_answer.py): its price, and whether it was there."""
        out, gone = [], str(answer.get("gone") or "")
        if answer.get("price"):
            out.append(word.later(_when(answer.get("price_at")), float(answer["price"]), unsure=nobody_knows and not self._just_read(answer.get("price_at"))))
        if gone:
            out.append(word.later(_when(answer.get("seen_at")), gone="That page is gone." if _NO_PAGE_RE.search(gone) else _SOLD_OUT))
        elif answer.get("seen_at") and answer["seen_at"] != answer.get("price_at"):
            out.append(word.later(_when(answer["seen_at"]), no_price=True))
        return out

    def _still_open(self, s: RetiringSet, words: list[_Word]) -> _Prices:
        out, this = _Prices(), self._post(s)
        words = sorted((w for w in words if self._is_the_set(s, this, w.post)), key=lambda w: w.post.when, reverse=True)
        sound = [w for w in words if w.post.dead or s.rrp / ODD <= w.post.price <= s.rrp * ODD]  # a slip of the pen says nothing about a true price
        done_with = max((w.said for w in words if w.passed), default=None)  # dismissing a set covers what was posted of it before
        at_lego = _surely_now([w for w in sound if _is_lego(w.post) and not (w.post.dead and _passes_on(w.post))])  # wherever it was read
        if at_lego and self._now() - at_lego.post.when <= timedelta(days=LEGO_READ_DAYS):
            out.at_lego = at_lego.post.price
        def too_old(w: _Word, when: datetime) -> bool:
            return w.post.id == _THE_LIST and self._now() - when > timedelta(days=LEGO_READ_DAYS)

        by_shop: dict[str, Offer] = {}
        stands: set[int] = set()  # the words that are still true
        ended: dict[str, _Word] = {}  # deal -> what ended its price
        for w in sorted(words, key=lambda w: (w.post.price, _passes_on(w.post), -w.post.when.timestamp())):
            p, when, deal_id = w.post, w.post.when, w.post.id if w.post.id != _THE_LIST else ""
            the_post = bool(deal_id) and when == w.said  # the deal as it was posted, not what was read on its page later
            if p.dead or w.no_price or p.price <= 0:
                continue
            last = _last_word([q for q in sound if q.post.when > when and _same_page(q.post, p) and not _both_true(q, w)])
            if last and (last.post.dead or abs(last.post.price - p.price) > 0.01):
                if the_post:
                    ended[deal_id] = last
                continue
            if w.unsure and (last is None or last.unsure or too_old(last, last.post.when)):
                if the_post:
                    out.over[deal_id] = "The app cannot check that page, so look for yourself whether it still costs that."
                continue
            when = last.post.when if last and not last.unsure else when  # it was seen there again at the same price
            if too_old(w, when):
                continue
            stands.add(id(w))
            offer = Offer(p.price, p.shop if _shop(p) else "a shop", p.url, when, deal_id, w.code)
            if the_post:
                out.of_deal[deal_id] = offer
            if p.id != _THE_LIST and done_with is not None and not any(q.said > done_with and q.post.id != _THE_LIST and (q is w or _same_page(p, q.post)) for q in words):
                continue  # and nobody has posted that page since
            if p.price * ODD < s.rrp:
                out.odd.append(offer)
            else:
                by_shop.setdefault(_shop(p) or p.url, offer)
        for deal_id, last in ended.items():
            out.over[deal_id] = last.gone if last.post.dead else f"It {'is' if id(last) in stands else 'was'} {_gbp(last.post.price)} there {'now' if id(last) in stands else 'later'}{' with a code' if last.code else ''}."
        out.offers = list(by_shop.values())
        return out

    @staticmethod
    def _post(s: RetiringSet) -> one_card.Post:
        return one_card.Post(id="", title=s.title, url="", shop="", channel="", price=s.rrp, when=s.seen, qualified=False, category="", dead=False, mine=False, bundle=False)

    def _is_the_set(self, s: RetiringSet, this: one_card.Post, post: one_card.Post) -> bool:
        """The whole set and nothing but it."""
        title, facts = without_the_rest(post.title), self.facts.of(s.number)
        return not post.bundle and one_card.same_product(this, replace(post, title=title, mine=False)) and is_whole(title, s.title, s.number, post.price, s.rrp, tuple(facts.who) if facts else ())

    def _hold(self, user_id: int, runtime, s: RetiringSet, offers: list[Offer], usual_off: float | None = None, **more) -> Hold:
        def sized(price: float):
            return with_postage(runtime, s.title, price)

        def post_at(price: float) -> float:
            return round(max(sized(price).default_shipping_gbp, 0.0), 2)

        price = offers[0].price if offers else 0.7 * s.rrp
        mine = sized(price)
        return Hold(s, self.facts.of(s.number), self._now(), offers[0] if offers else None, offers[1:], self.book.price_of(user_id, s.title), min(max(mine.platform_fee_pct, 0.0), 90.0) / 100, post_at(price),
                    max(mine.min_roi_pct, 0.0), max(mine.min_net_profit_gbp, 0.0), self._usual_off() if usual_off is None else usual_off, post_at=post_at, **more)

    def _lego_asks(self, s: RetiringSet) -> float | None:
        return s.price if s.by_lego and s.price and s.in_stock and not s.gone and self._now() - s.seen <= timedelta(days=LEGO_READ_DAYS) else None

    def _usual_off(self) -> float:
        off = [1 - price / s.rrp for s in self.retiring.known().values() if (price := self._lego_asks(s))]
        return round(median(off) * 100, 1) if len(off) >= ENOUGH_TO_COMPARE else 0.0

    # ---- what the pages ask for ----
    def listed(self, db: Session, user_id: int, runtime) -> list[Hold]:
        """Every set for the page: those worth buying now first, then the dearer ones, then those that wait for a price."""
        if not self.settings.retiring_lego_enabled:
            return []
        since, sets = self._now() - timedelta(days=WAITING_DAYS), self.retiring.known()
        watched = {w.product_key[5:]: w for w in db.execute(select(WatchItem).where(WatchItem.user_id == user_id, WatchItem.product_key.startswith("lego:"))).scalars()}
        muted = {row.product_key for row in mutes.current(db, user_id)}
        sets = {n: s for n, s in sets.items() if not (n in watched and watched[n].dismissed) and f"lego:{n}" not in muted}
        prices, usual = self._prices(db, user_id, sets), self._usual_off()
        out = [self._hold(user_id, runtime, s, prices[number].offers, usual, at_lego=prices[number].at_lego, odd=prices[number].odd) for number, s in sets.items()
               if prices[number].offers or s.seen >= since]
        order = {GOOD: 0, UNKNOWN: 1, FAIR: 2, SLOW: 3, NO: 4, "": 5}
        return sorted(out, key=lambda h: (order[h.level], h.climb if h.climb is not None else -h.off, -h.set.rrp))

    def report(self, db: Session, user_id: int, runtime, number: str, deal: Deal | None = None) -> Hold | None:
        """One set's report. ``deal``: at the price of this deal where that still stands, not at the cheapest one."""
        s = self.retiring.known().get(number)
        if s is None:
            return None
        post = self._as_the_set(s, deal) if deal is not None else None
        own = deal if post is not None and deal.owner_user_id is not None and self._now() - post.when <= timedelta(days=OFFER_DAYS) else None
        prices, more = self._prices(db, user_id, {number: s}, own)[number], {}
        offers = prices.offers
        if post is not None:
            mine = Offer(post.price, post.shop if _shop(post) else "a shop", post.url, post.when, post.id)
            if (still := prices.of_deal.get(deal.id)) is not None:
                offers = [still] + [o for o in offers if not (abs(o.price - still.price) < 0.01 and (o.url == still.url or shop_id(o.shop) == shop_id(still.shop)))]
            else:
                more = {"was": mine, "over": prices.over.get(deal.id) or f"That was on {post.when.day} {post.when:%B}, so it has probably gone."}
        return self._hold(user_id, runtime, s, offers, at_lego=prices.at_lego, odd=prices.odd, **more)

    def _as_the_set(self, s: RetiringSet, deal: Deal) -> one_card.Post | None:
        post = replace(one_card.as_post(deal), mine=False)
        return post if post.price > 0 and number_of(post.title, post.url) == s.number and self._is_the_set(s, self._post(s), post) else None

    def for_deal(self, session_factory, user_id: int, runtime, deal: Deal) -> Hold | None:
        """The same report from the side of a deal; None when it is no set that retires. Call it with no database session open."""
        s = self._which(deal.title or "", deal.buy_url or "")
        if s is None or self._as_the_set(s, deal) is None:
            return None
        self.ready(user_id)
        with session_factory() as db:
            return self.report(db, user_id, runtime, s.number, deal)

    def _which(self, title: str, url: str) -> RetiringSet | None:
        return self.retiring.known().get(number_of(title, url)) if self.settings.retiring_lego_enabled else None

    def at_price(self, user_id: int, runtime, title: str, url: str, price: float | None, shop: str = "") -> Hold | None:
        """The same set at a price that is taken as it stands: one just posted, or one the user has paid."""
        s = self._which(title, url)
        if s is None or not price or not self._is_the_set(s, self._post(s), replace(self._post(s), title=title, url=url, price=price)):
            return None
        return self._hold(user_id, runtime, s, [Offer(price, shop, url, self._now())], at_lego=self._lego_asks(s))

    def not_wanted(self, user_id: int, runtime, title: str, url: str, price: float | None) -> str:
        """Why no phone rings for it: "part", it is not all of the set, or "dear", not worth keeping at this price. Then it stays on the page."""
        if self._which(title, url) is None or not price:
            return ""
        hold = self.at_price(user_id, runtime, title, url, price)
        return "part" if hold is None else "dear" if hold.level == NO else ""
