"""Decides whether a Discord post may use a paid eBay search, so they go where the wins are (user, 23 Dec).

One burst of designer clothes used 200 searches in minutes, and #70-90-discount had none of its 230 checks win.

* Dead ends: a product whose sales could not be used is not searched again for a week, from a proven channel
  for three days. Hyped products (new releases gain sales quickly) are tried again after a day. Posts that never get a second search (the lanes, the
  shops, a fixed cap) also keep what their one search found, for a week and for one another only (services/fast_price.py).
* Hourly caps per channel, over the last 60 minutes. A channel named in ``channel_search_caps`` is held strictly to its
  number, whatever it posts, and never gets a second search for one post.
  0 means no paid search at all.
* Reserve: most of each day's searches are kept for proven channels and hyped products.
* The clock: every channel but the proven ones gets its share of the day hour by hour (services/compsapi.py), so there are
  still searches in the evening. A proven channel never waits for the clock, nor does a new sealed hobby box.
* The day's last few searches are kept for new sealed hobby boxes: on 23 Dec the whole day's were gone by 10:30.
* New shops (services/shop_watch.py) and the weekly release check are the strictest: a few searches an hour each, a few
  more between them all, a small share of the day in total, never from the reserve and never a second search. A slice of
  the spare searches is set aside for them, so busy weak channels cannot use it all by breakfast. A shop that has
  produced winners is treated like any other proven channel.
* The resell lanes (services/lanes.py): from a channel that has not proven itself, a Jellycat, Pop Mart, Warhammer, book, record,
  fragrance, beauty tech, sneaker or streetwear post is held to its lane's few searches an hour and a day as well, one for each post, never from the
  reserve. Most of them sell for what the shop asks. A small slice of the spare searches waits for them too. Games are no such lane.
  Nor is a Dyson, ghd, Shark, Oral-B or Ninja at 25% or more under the old price its post gives (``lanes.reduced_machine``): that is
  branded clearance, and it goes by the rules for any other post. ``reduced`` says so below; the caller knows the prices.

Counts are kept on disk, so an update does not hand a capped channel a fresh hour.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path

from sqlalchemy import delete

from app.models import SearchMiss
from app.schemas import SoldCompItem
from app.services import ebay_uk
from app.services.card_box import is_release_box
from app.services.channel_picker import plain_channel_name
from app.services.lanes import ALL as LANES, BEAUTY_TECH, GAME, SNEAKERS, STREETWEAR, WORN, has_edge, held_lane
from app.services.prefilter import is_hype, opens_reserve
from app.services.shop_list import SHOP_KINDS, SHOPS, shop_bucket

logger = logging.getLogger("resell-intel.search-guard")

RULES = 2  # raise this when title matching improves: every remembered dead end is then tried again
CARD_RULES = 4  # the same for trading cards alone (4: a set's code no longer has to be in the sale's title, 26 Dec 2026)
_CARDS_RE = re.compile(r"\b(?:tcg|ccg|boosters?|trainer|yu|pokemon|lorcana|mtg|magic|yugioh|riftbound|digimon|gundam|topps|panini|s\d{4})\b")
WEEKLY_CHECK = "weekly-release-check"  # the channel name the weekly sweep searches under
DISCORD, HOTUKDEALS, REDDIT = "discord-*", "hotukdeals-*", "reddit-*"  # whole sources, for the counts on the Settings page
HOLDINGS = "holdings-check"  # held stock priced again out of what is left over (services/holdings.py)
LEGO_HUNT = "claude-lego-hunt"  # finds of the daily LEGO list (services/claude_backlog.py): nobody posted them
SECOND_LOOK_FLOOR = 0.2  # a proven channel's second search for one post leaves this part of the day for first ones
# The newest lanes, when LANE_SEARCH_CAPS does not name them: an .env written before 28 Dec 2026 would leave the whole of the lanes' day to them
NEW_LANES = {SNEAKERS: (3, 7), STREETWEAR: (3, 7)}
WORN_CUTS = (2, 5)  # of those, for what is only reduced: ordinary trainers at half price come all day, and a Travis Scott pair or a Palace drop must find one left
CUT = "cut"  # how such a search is marked
WORN_TOGETHER = (3, 10)  # shoes and clothes between them: fifty channels post them, and the older lanes keep the rest of their six an hour
OVER_CAP, RESERVED, DEAD_END = "search_cap_reached", "searches_kept_for_winners", "no_usable_sales_before"


def read_caps(text: str) -> dict[str, int]:
    caps = {}
    for part in (text or "").split(","):
        name, _, number = part.rpartition(":")
        if plain_channel_name(name) and number.strip().isdigit():
            caps[plain_channel_name(name)] = int(number)
    return caps


def read_lane_caps(text: str) -> dict[str, tuple[int, int]]:
    """"warhammer:3/6": three searches an hour and six a day. A lane that is not named only has the cap for all of them together."""
    return {name: (int(hour), int(day)) for name, hour, day in re.findall(r"([a-z_]+)\s*:\s*(\d+)\s*/\s*(\d+)", (text or "").lower())
            if name in LANES and name != GAME}


def bucket(channel: str) -> str:
    """The name a channel's searches are counted under: all of one shop's posts together."""
    name = plain_channel_name(channel)
    return shop_bucket(name) or name


def is_shop_channel(channel: str) -> bool:
    return bool(shop_bucket(plain_channel_name(channel)))


def is_strict(channel: str) -> bool:
    """Our own shop watchers and the weekly check, as against posts from people."""
    return is_shop_channel(channel) or plain_channel_name(channel) == WEEKLY_CHECK


class SearchGuard:
    def __init__(self, settings, session_factory, is_proven=lambda name: False, clock=time.time) -> None:
        self.settings, self.session_factory = settings, session_factory
        self.is_proven, self._clock = is_proven, clock
        self.caps = {"ps-direct-uk-online": 0, "ebay-tcg-new-listings": 2, **read_caps(settings.channel_search_caps)}
        self.daily_caps = {"ebay-tcg-new-listings": 6}
        self.lane_caps = {**NEW_LANES, **read_lane_caps(settings.lane_search_caps)}
        both = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", settings.lane_search_cap_all or "")
        self.lane_cap_all = (int(both[1]), int(both[2])) if both else (6, 24)
        self.path = Path(settings.version_file_path).with_name("search_guard.json")
        self.stats: Counter = Counter()
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
            self._data["recent"], self._data["today"], self._data["day"]
        except (OSError, ValueError, KeyError, TypeError):
            self._data = {"day": "", "today": {}, "recent": []}
        self._data.setdefault("spare", 0)  # today's searches out of the part that is not reserved
        self._data.setdefault("lanes", {})  # today's searches of each resell lane by channels that have not proven themselves
        self._data.setdefault("lanes_cuts", 0)  # ... of which for shoes and clothes that are only reduced
        self._data.setdefault("cuts", 0)  # today's searches made before a big price cut is told
        self._data.setdefault("lanes_shops", 0)  # ... of which by our own shop watchers, who have a slice of their own
        if ebay_uk.COMPSAPI is not None:  # the day's share is let out there
            ebay_uk.COMPSAPI.lanes_aside, ebay_uk.COMPSAPI.lanes_now = self.lanes_aside, self.lanes_now

    # ---- caps and reserve ------------------------------------------------------------------------------------
    def _proven(self, channel: str) -> bool:
        return not self._held(channel) if is_strict(channel) else self.is_proven(channel)

    def _favoured(self, channel: str, title: str, url: str = "") -> bool:
        if self._proven(channel):
            return True
        if is_strict(channel):
            return False
        if opens_reserve(title, url) or is_release_box(title):
            return True
        af = getattr(self, "active_flips", None)
        if af is not None and af.matches(title):
            return True
        fn = getattr(self, "flip_notes", None)
        return bool(fn is not None and fn.of(title, url))

    def never(self, channel: str) -> bool:
        """A channel whose posts get no paid search of any kind."""
        return self.caps.get(bucket(channel)) == 0

    def cap(self, channel: str, title: str = "", url: str = "") -> int:
        fixed = self.caps.get(bucket(channel))
        if fixed is not None:
            return fixed
        if self._held(channel):
            return self.settings.shop_search_cap
        return self.settings.search_cap_favoured if self._favoured(channel, title, url) else self.settings.search_cap_other

    def _roll(self) -> None:
        now = self._clock()
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if self._data["day"] != day:
            self._data.update(day=day, today={}, spare=0, lanes={}, lanes_shops=0, lanes_cuts=0, cuts=0)
        self._data["recent"] = [r for r in self._data["recent"] if now - r[0] < 3600]

    def last_hour(self, channel: str) -> int:
        self._roll()
        name = bucket(channel)
        return sum(1 for r in self._data["recent"] if r[1] == name)

    def today(self, channel: str) -> int:
        self._roll()
        return self._data["today"].get(bucket(channel), 0)

    def used_by(self, source: str) -> int:
        """Today's searches of a whole source: every Discord channel, every HotUKDeals product feed, or one named channel."""
        self._roll()
        if source not in (DISCORD, HOTUKDEALS, REDDIT):
            return self.today(source)

        def feed(name: str) -> str:
            return HOTUKDEALS if name.startswith("hotukdeals-") else REDDIT if name.startswith("reddit-") else \
                "" if is_strict(name) or name in (LEGO_HUNT, HOLDINGS) else DISCORD

        return sum(used for n, used in self._data["today"].items() if feed(n) == source and n != "hotukdeals-trending-deals")

    # ---- the resell lanes ------------------------------------------------------------------------------------
    def lane(self, channel: str, title: str, url: str = "", *, reduced: bool = False) -> str:
        """The lane whose few searches this post would use, or "": a proven channel's posts, new hobby boxes and reduced machines use none."""
        return "" if reduced or self._proven(channel) or is_release_box(title) else held_lane(title, url)

    def _only_reduced(self, lane: str, title: str, url: str = "") -> bool:
        """Shoes or clothes with nothing in their name to look for: only the price is good."""
        return lane in WORN and not has_edge(title, url)

    def _lane_full(self, lane: str, under_way: Counter | None = None, *, reduced: bool = False) -> bool:
        self._roll()
        if reduced and (sum(r[3:] == [CUT] for r in self._data["recent"]) >= WORN_CUTS[0] or self._data["lanes_cuts"] >= WORN_CUTS[1]):
            return True
        hour, sent = [r[2] for r in self._data["recent"] if len(r) > 2], under_way or Counter()
        of_its_own = self.lane_caps.get(lane, self.lane_cap_all)
        if lane in WORN and (sum(hour.count(w) + sent[w] for w in WORN) >= WORN_TOGETHER[0] or sum(self._data["lanes"].get(w, 0) + sent[w] for w in WORN) >= WORN_TOGETHER[1]):
            return True
        return hour.count(lane) + sent[lane] >= of_its_own[0] or self._data["lanes"].get(lane, 0) + sent[lane] >= of_its_own[1] \
            or len(hour) + sent.total() >= self.lane_cap_all[0] or sum(self._data["lanes"].values()) + sent.total() >= self.lane_cap_all[1]

    def lanes_of(self, payloads) -> Counter:
        """The lanes of these posts, for ``has_to_wait``."""
        lanes = Counter(self.lane(p.channel_name, p.embeds[0].title, p.embeds[0].url) for p in payloads)
        del lanes[""]
        return lanes

    def has_to_wait(self, channel: str, title: str, url: str = "", under_way: Counter | None = None) -> bool:
        """The lane of this product has had its searches for now, so whoever keeps a queue leaves it there and goes on with the next.
        ``under_way``: searches by lane that were asked for and are not counted yet."""
        lane = self.lane(channel, title, url)
        return bool(lane) and self._lane_full(lane, under_way, reduced=self._only_reduced(lane, title, url))

    def _lane_slice(self) -> tuple[int, int]:
        """(a day's searches kept for the lanes, how many of them are used). The shop watchers' own are paid from their slice."""
        self._roll()
        return int(self.settings.lane_search_set_aside * ebay_uk.COMPSAPI.day_total()), sum(self._data["lanes"].values()) - self._data["lanes_shops"]

    def lanes_aside(self) -> int:
        """Of the spare searches, how many are still kept for the lanes today."""
        kept, used = self._lane_slice()
        return max(0, kept - used)

    def lanes_now(self) -> int:
        """How much of that slice is let out by now and still theirs."""
        kept, used = self._lane_slice()
        return max(0, ceil(ebay_uk.COMPSAPI.released() * kept) - used)

    def lane_room(self, channel: str, title: str, url: str = "") -> bool:
        """A post of a lane, from a channel that is not proven, that could be searched for right now."""
        lane, comps = self.lane(channel, title, url), ebay_uk.COMPSAPI
        return bool(lane) and comps is not None and comps.paid_plan and not self._lane_full(lane) and comps.spare(for_lane=True) > 0

    # ---- new shops and the weekly check ----------------------------------------------------------------------
    def never_early(self, channel: str) -> bool:
        """The unproven shops live from a slice of their own: no search out of the few for big price cuts, so nothing is different for them."""
        return self._held(channel)

    def _held(self, channel: str) -> bool:
        name = bucket(channel)
        return is_strict(channel) and not (name != WEEKLY_CHECK and any(self.is_proven(f"{name}-{kind}") for kind in SHOP_KINDS))

    def held_today(self) -> int:
        """What the unproven shops and the weekly check have used. A proven shop's searches are not taken from the others."""
        self._roll()
        return sum(n for name, n in self._data["today"].items() if self._held(name))

    def set_aside(self) -> int:
        """Of the spare searches, how many are still kept for the shops today."""
        if not self.any_shop_on():
            return 0
        return max(0, int(self.settings.shop_search_set_aside * ebay_uk.COMPSAPI.day_total()) - self.held_today())

    def shops_now(self) -> int:
        """How much of the slice set aside for the shops is let out by now and still theirs. No other channel gets it."""
        if not self.any_shop_on():
            return 0
        comps = ebay_uk.COMPSAPI
        return max(0, ceil(comps.released() * int(self.settings.shop_search_set_aside * comps.day_total())) - self.held_today())

    def shops_first(self, wants: int) -> int:
        """Of the searches the shops and the weekly check share, how many wait for the weekly check, which wants ``wants``. When
        only a few are let out it gets about one in four, or the shops would never have a turn while it still has products."""
        weekly = self.today(WEEKLY_CHECK)
        return wants if self.room_together() > wants or weekly * 3 < self.held_today() - weekly else 0

    def room_for_feeds(self, channel: str, weekly_wants: int) -> int:
        """Searches for the affiliate feeds now. They never run out of finds, so the weekly check goes first, and they get a third
        of the day's share at most: the shops we read ourselves need theirs too."""
        day = max(1, int(self.settings.shop_search_day_share * ebay_uk.COMPSAPI.day_total()) // 3) if ebay_uk.COMPSAPI is not None else 0
        return max(0, min(self.room(channel), self.room_together() - self.shops_first(weekly_wants), day - self.today(channel)))

    def spare_used(self) -> int:
        """Today's searches by the weaker channels, the shops and the weekly check: none of them from the reserve."""
        self._roll()
        return self._data["spare"]

    def any_shop_on(self) -> bool:
        return any(getattr(self.settings, shop.setting, False) for shop in SHOPS) or self.settings.affiliate_feeds_enabled

    is_held, is_favoured, has_proven_itself = _held, _favoured, _proven

    def room_together(self) -> int:
        """How many searches all the unproven shops and the weekly check may use between them right now."""
        comps = ebay_uk.COMPSAPI
        if comps is None or not comps.paid_plan:
            return 0
        self._roll()
        hour = sum(1 for r in self._data["recent"] if self._held(r[1]))
        day = int(self.settings.shop_search_day_share * comps.day_total()) - self.held_today()
        return max(0, min(self.settings.shop_search_cap_all - hour, day, comps.spare(for_shops=True)))

    def room_for_extras(self) -> int:
        """Searches left for a last look at an unproven shop's winner: its day's share and what is not reserved, whatever the
        time. There are few winners, and this look is what shows a price that is too good to be true."""
        comps = ebay_uk.COMPSAPI
        day = int(self.settings.shop_search_day_share * comps.day_total()) - self.held_today()
        return max(0, min(day, ceil(comps.left_today() - self.settings.search_reserve_share * comps.day_total())))

    def room(self, channel: str) -> int:
        """How many searches this shop (or the weekly check) may use right now."""
        own = max(0, self.cap(channel) - self.last_hour(channel))
        if self._held(channel):
            return min(own, self.room_together())
        return own if ebay_uk.COMPSAPI is not None and ebay_uk.COMPSAPI.left_today() > 0 else 0

    def one_search_only(self, channel: str, title: str, url: str = "", *, reduced: bool = False) -> bool:
        """A post like this never gets a second search, however many are left."""
        return bool(bucket(channel) in self.caps or self._held(channel) or self.lane(channel, title, url, reduced=reduced))

    def cut_searches_left(self) -> int:
        """How many searches big price cuts may still have today (services/price_cuts.py)."""
        self._roll()
        return max(0, self.settings.price_cut_searches_per_day - self._data["cuts"])

    def spend_on_cut(self, channel: str, title: str, *, url: str = "", reduced: bool = False) -> bool:
        """The ordinary rules (``spend``) leave no search now for what is about to be told as a big price cut. It may have one of the few a day that
        are taken early from the weaker channels' part of the whole day: never from the reserve, nor from what the shops, the lanes, the hobby
        boxes and the proven channels have for themselves. The channel's cap an hour and the lanes' caps hold."""
        comps, own, lane = ebay_uk.COMPSAPI, self.settings, self.lane(channel, title, url, reduced=reduced)
        cut, total, kept = self._only_reduced(lane, title, url), comps.day_total(), self.set_aside() + self.lanes_aside()
        if self.cut_searches_left() <= 0 or self._held(channel) or self._over_daily_cap(channel) or self.last_hour(channel) >= self.cap(channel, title, url) or lane and self._lane_full(lane, reduced=cut) \
                or (1 - own.search_reserve_share) * total - kept - self.spare_used() < 1 \
                or comps.left_today() - own.search_keep_for_boxes - own.search_keep_for_proven * total - kept < 1:
            return False
        self._book(channel, lane, cut)
        self.note(channel, 1, big_cut=True)
        self.stats["big_cut_searches"] += 1
        return True

    def _over_daily_cap(self, channel: str) -> bool:
        self._roll()
        key = bucket(channel)
        cap = self.daily_caps.get(key)
        return cap is not None and int(self._data["today"].get(key, 0)) >= cap

    def spend(self, channel: str, title: str, *, second: bool = False, url: str = "", reduced: bool = False) -> str:
        """"" and the search is counted, or why this post may not have one. ``url``: the shop, which can say what lane it is."""
        why, comps, lane = "", ebay_uk.COMPSAPI, self.lane(channel, title, url, reduced=reduced)
        cut = self._only_reduced(lane, title, url)
        if self._over_daily_cap(channel) or self.last_hour(channel) >= self.cap(channel, title, url) or (second and self.one_search_only(channel, title, url, reduced=reduced)):
            why = OVER_CAP
        elif lane and self._lane_full(lane, reduced=cut):
            why = OVER_CAP
            self.stats["lane_cap_reached"] += 1
        elif self._held(channel):
            if self.room(channel) <= 0:
                why = OVER_CAP if comps.has_spare(for_shops=True) else RESERVED
        elif lane:
            why = "" if comps.spare(for_lane=True) > 0 else RESERVED
        elif not self._favoured(channel, title, url) and not comps.has_spare():
            why = RESERVED
        elif is_release_box(title):
            pass
        elif comps.left_today() <= self.settings.search_keep_for_boxes:
            why = RESERVED
        elif self._proven(channel):  # never waits for the clock
            why = RESERVED if second and comps.left_today() <= SECOND_LOOK_FLOOR * comps.day_total() else ""
        elif comps.on_pace() <= 0:
            why = RESERVED
        if why:
            self.stats[why if not second else "second_search_refused"] += 1
            return why
        self._book(channel, lane, cut)
        self.note(channel, 1, spare=not self._favoured(channel, title, url))
        return ""

    def _book(self, channel: str, lane: str, cut: bool) -> None:
        self._data["recent"].append([round(self._clock()), bucket(channel), *([lane] if lane else []), *([CUT] if cut else [])])
        self._data["lanes_cuts"] += int(cut)
        self._count_lane(channel, lane, 1)

    def refund(self, channel: str, title: str, *, url: str = "", reduced: bool = False, big_cut: bool = False) -> None:
        """That search got no answer, so it was not charged and does not count. ``big_cut``: ``spend_on_cut`` had given it."""
        lane = self.lane(channel, title, url, reduced=reduced)
        cut = self._only_reduced(lane, title, url)
        entry = [bucket(channel), *([lane] if lane else []), *([CUT] if cut else [])]
        for i in range(len(self._data["recent"]) - 1, -1, -1):
            if self._data["recent"][i][1:] == entry:
                del self._data["recent"][i]
                self._count_lane(channel, lane, -1)
                self._data["lanes_cuts"] = max(0, self._data["lanes_cuts"] - int(cut))
                self.note(channel, -1, spare=not self._favoured(channel, title, url), big_cut=big_cut)
                self.stats["given_back"] += 1
                return

    def _count_lane(self, channel: str, lane: str, searches: int) -> None:
        if lane:
            self._roll()
            self._data["lanes"][lane] = max(0, self._data["lanes"].get(lane, 0) + searches)
            self._data["lanes_shops"] = max(0, self._data["lanes_shops"] + (searches if self._held(channel) else 0))

    def note(self, channel: str, searches: int, *, spare: bool | None = None, title: str = "", url: str = "", big_cut: bool = False) -> None:
        """Count searches towards the channel's day. The last look at a winner (services/market_check.py) adds its own here,
        with its ``title``: a lane's winner uses its lane's searches of the day too. Not a machine: nearly every one that wins is a
        reduced one, and a sale day's would leave the Jellycats and records none. ``big_cut``: one of the few for those, out of the weaker channels' part."""
        self._roll()
        lane = self.lane(channel, title, url) if title else ""
        self._count_lane(channel, "" if lane == BEAUTY_TECH else lane, searches)
        name = bucket(channel)
        if big_cut:
            self._data["cuts"] = max(0, self._data["cuts"] + searches)
        if big_cut or (self._held(channel) if spare is None else spare):
            self._data["spare"] = max(0, self._data["spare"] + searches)
        self._data["today"][name] = max(0, self._data["today"].get(name, 0) + searches)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not record search counts: %s", exc)

    # ---- dead ends -------------------------------------------------------------------------------------------
    @staticmethod
    def _key(product: str) -> str:
        return hashlib.sha1(f"{CARD_RULES if _CARDS_RE.search(product) else RULES}|{product}".encode()).hexdigest()

    def is_dead_end(self, product: str, could_profit=lambda best: False) -> bool:
        """False again once the price has dropped so far that the best sale seen last time would now make a profit."""
        with self.session_factory() as db:
            row = db.get(SearchMiss, self._key(product))
            if row is None or row.until.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc) \
                    or (row.best_gbp is not None and could_profit(row.best_gbp)):
                return False
        self.stats[DEAD_END] += 1
        return True

    def few_sales(self, product: str) -> list[SoldCompItem] | None:
        """The clean sales of a dead end that had only too few of them. None for any other: its sales showed no profit, or disagreed."""
        with self.session_factory() as db:
            row = db.get(SearchMiss, self._key(product))
            return None if row is None or row.few_json is None else [SoldCompItem(**sale) for sale in json.loads(row.few_json)]

    def seen_sales(self, product: str) -> list[SoldCompItem]:
        """The clean sales of any dead end: at £20 they leave nothing, at £8 they may."""
        with self.session_factory() as db:
            row = db.get(SearchMiss, self._key(product))
            return [SoldCompItem(**sale) for sale in json.loads(row.seen_json or "[]")] if row is not None else []

    def all_lost(self, product: str, pays) -> bool:
        """Not even the best of its sales leaves a profit at this price. False when that is not known: the sales only disagreed."""
        with self.session_factory() as db:
            row = db.get(SearchMiss, self._key(product))
            return row is not None and row.best_is_dearest and row.best_gbp is not None and not pays(row.best_gbp)

    def remember_dead_end(self, product: str, channel: str, title: str, *, thorough: bool = True,
                          best: float | None = None, few: list[SoldCompItem] | None = None, seen: list[SoldCompItem] | None = None, dearest: bool = False) -> None:
        """``thorough``: every search was tried. If one was held back, the product gets another go tomorrow. So does a hyped
        one, whoever looked: a shop that saw it on release day must not close it to every other channel for a week.
        ``dearest``: ``best`` is the dearest sale there was, else the cheapest."""
        # An ordinary product from a proven channel: three days. (On 26 Dec nine of #frasers-discount's first twelve searches were repeats
        # of earlier days'; but a launch that no list knows yet gains sales within days, and those channels are where it is posted.)
        soon = not thorough or is_hype(title) or opens_reserve(title) or is_release_box(title)
        days = 1 if soon else 3 if self._proven(channel) else 7
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            db.execute(delete(SearchMiss).where(SearchMiss.until < now))
            db.merge(SearchMiss(key=self._key(product), title=title[:200], until=now + timedelta(days=days),
                                best_gbp=best, best_is_dearest=dearest, few_json=None if few is None else json.dumps([sale.model_dump() for sale in few]),
                                seen_json=json.dumps([sale.model_dump() for sale in seen]) if seen else None))
            db.commit()
        self.stats["dead_ends_noted"] += 1

    def status(self) -> dict:
        self._roll()
        top = sorted(self._data["today"].items(), key=lambda kv: -kv[1])
        paid = ebay_uk.COMPSAPI is not None and ebay_uk.COMPSAPI.paid_plan
        return {"today_by_channel": dict(top[:20]), "last_hour": dict(Counter(r[1] for r in self._data["recent"]).most_common(8)),
                "fixed_caps": self.caps, "since_start": dict(self.stats),
                "shops_today": self.held_today(), "shops_day_max": int(self.settings.shop_search_day_share * ebay_uk.COMPSAPI.day_total()) if paid else 0,
                "shops_hour_max": self.settings.shop_search_cap_all, "shop_hour_max": self.settings.shop_search_cap,
                "set_aside_for_shops": self.set_aside() if paid else 0,
                "lanes_today": {lane: n for lane, n in self._data["lanes"].items() if n},
                "lane_caps": {lane: f"{hour}/{day}" for lane, (hour, day) in self.lane_caps.items()},
                "lane_cap_all": f"{self.lane_cap_all[0]}/{self.lane_cap_all[1]}",
                "set_aside_for_lanes": self.lanes_aside() if paid else 0,
                "big_price_cuts": f"{self._data['cuts']}/{self.settings.price_cut_searches_per_day}",
                "weaker_channels_today": self.spare_used(), "weaker_channels_may_use_now": ebay_uk.COMPSAPI.spare() if paid else 0,
                "all_but_proven_may_use_now": ebay_uk.COMPSAPI.on_pace() if paid else 0}
