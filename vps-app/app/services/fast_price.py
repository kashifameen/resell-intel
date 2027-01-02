"""Fast lane: post price against eBay sold prices, no AI (user, 21 Dec: "check against eBay sold prices and that's it,
speed is the priority").

Monitor posts already carry the title, price and shop link. When at least three clean eBay sales match that title by
plain rules, the profit is worked out and alerted at once. Anything doubtful returns None and takes the AI route,
which then reuses the same eBay results instead of paying for a second lookup.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections import Counter
from statistics import quantiles

from app.schemas import ExtractedLead, MarketResearchResult, NormalizedLead, SoldCompItem
from app.services import ebay_uk
from app.services.ebay_uk import fetch_ebay_uk_sold_comps_checked
from app.services.card_box import kind_of_box
from app.services.edition_guard import leaves_out
from app.services.lego import may_be_accessory, names_lego_set, names_two_sets, number_in_post, post_is_accessory
from app.services.lanes import NO_EDGE, UNSAID, is_worn, reduced_machine, why_not_worth
from app.services.model_check import model_numbers
from app.services.monitor_embed import (MonitorPost, brand_words, first_shop_url, is_unbranded, names_brand, post_brand, read_monitor_post,
                                        retailer_name, sold_as, without_brand)
from app.services.payouts import FeeConfig, compute_payout_matrix
from app.services.postage import with_postage
from app.services.prefilter import is_hype, old_price, told_was
from app.services.price_basis import ASK_ESTIMATE, ASK_LABEL, VERIFIED, WIDE_SPREAD, classify_single, is_verified_url
from app.services.product_key import plain_title, product_key
from app.services.said_elsewhere import HOBBY_BOX, full_title, other_height, told_height
from app.services.same_item import (agreeing, is_multi, is_same_item, names_product, of_one_storage, of_several_kinds, same_count, same_items, search_words,
                                    title_tokens, unexplained)  # noqa: F401
from app.services.research import LeadAnalysis, SaturationResult, calculate_uk_roi
from app.services.sales_speed import LABELS as SPEED_LABELS
from app.services.sales_speed import count_text, rating, sold_in_30_days
from app.services.search_guard import DEAD_END, OVER_CAP, RESERVED
from app.services.shop_list import sold_by_known_shop
from app.services.streetwear import considered, of_an_older_release
from app.services.valuation import judge, put_on, value_sales

logger = logging.getLogger("resell-intel.fast-price")

MIN_MATCHES = 3
AGREE_SHARE = 0.7
_EXTRAS_RE = re.compile(r"https?://\S+|<[^>]*>|£\s*\d[\d,.]*|^\s*(?:title|product|item|name)\s*:", re.IGNORECASE)
_NOT_A_TITLE_RE = re.compile(r"\s*(?:\[|(?:author|footer|status|stock|brand|seller|retailer|fulfil?lment|e?bay links|links|type)\s*:)", re.IGNORECASE)
# Any price in pounds, but not "save £50", "£3.99 delivery" or "£10 off"
_POUNDS_RE = re.compile(r"(?<!save )(?<!saves )(?<!saves you )(?<!save up to )(?<!saving )(?<!reduced by )(?<!cheaper by )(?<!spend )"
                        r"(?<!orders over )(?<!delivery )(?<!postage )(?:£\s*(\d[\d,]{0,12}(?:\.\d{1,2})?)|\b(\d[\d,]{0,12}(?:\.\d{1,2})?)\s*GBP\b)"
                        r"(?![\d.,]*\d)(?!\s*(?:off|delivery|postage|shipping|cashback|p&p|discount|savings?|saved|cheaper|less|voucher|credit|"
                        r"(?:a|per|each|/)\s*(?:month|mo|week)|/\s*(?:mth|m|wk)|monthly|pm|pcm|p/m)\b)", re.IGNORECASE)
DOUBT_MARKUP = 2.0  # a LEGO title that might be an accessory's, worth over 2x as the set: let the hourly check read it
NO_PROFIT_AT_BEST = "no_profit_at_best_sale"
MAX_MARKUP = 4.0  # selling for over 4x the buy price is more often a wrong match than a miracle: let the AI look


def _too_spread(prices: list[float]) -> bool:
    """Prices disagree too much to trust. With plenty of sales the middle half decides, so one odd sale can't veto."""
    if len(prices) >= 8:
        q1, _, q3 = quantiles(prices, n=4)
        return q3 > q1 * 1.6
    return max(prices) > min(prices) * WIDE_SPREAD


_RETAIL_PRICE_RE = re.compile(
    r"(?:^|[\n|•·,])\s*(?:\*+)?(?:retail(?:\s+price)?|shop\s+price|buy(?:\s+price)?|price|cost|rrp)(?:\*+)?\s*[:=\-]?\s*(?:approx\.?|about|around|~)?\s*£\s*(\d[\d,]*(?:\.\d{1,2})?)",
    re.IGNORECASE,
)


def read_plain_post(text: str, urls: list[str]) -> MonitorPost | None:
    """A post typed by a person: its title line, its shop link and its price.

    Accepts a single £ price, shoes/clothes with a 'was' price, or a staff flip write-up
    that explicitly labels its Retail/Price alongside a Resell estimate.
    """
    found = {float((a or b).replace(",", "")) for a, b in _POUNDS_RE.findall(text or "")}
    shop = first_shop_url(text, urls)
    lines = (_EXTRAS_RE.sub(" ", line).strip(" -:|*#>") for line in (text or "").splitlines() if not _NOT_A_TITLE_RE.match(line))
    title = next((" ".join(line.split()) for line in lines if len(re.findall(r"[a-zA-Z]{3,}", line)) >= 2), "")
    if len(found) == 2 and shop and is_worn(title):  # shoes and clothes: the old price is what makes them worth a look
        was, title = told_was(next((line for line in (text or "").splitlines() if told_was(line)[0]), ""))
        title = " ".join(_EXTRAS_RE.sub(" ", title).split()).strip(" -:|*#>()")
        if was == max(found) and is_worn(title) and 3 <= len(title_tokens(title)) <= 16:
            return MonitorPost(title=title[:300], product_url=shop, retailer=retailer_name(shop), price=min(found), was_price=was)
    if len(found) > 1 and shop and 3 <= len(title_tokens(title)) <= 16:
        if rm := _RETAIL_PRICE_RE.search(text or ""):
            retail_price = float(rm.group(1).replace(",", ""))
            if retail_price > 0:
                return MonitorPost(title=title[:300], product_url=shop, retailer=retailer_name(shop), price=retail_price)
    if len(found) != 1 or not shop or not 3 <= len(title_tokens(title)) <= 16:
        return None
    return MonitorPost(title=title[:300], product_url=shop, retailer=retailer_name(shop), price=found.pop())


def _usual_price(signal: str) -> float:
    """"📉 35% under its usual £25.00 (3 earlier prices)" (services/price_history.py): what it cost before, when the post does not say."""
    found = re.search(r"\d% (?:under|off)\D{0,20}£(\d+\.\d\d)", signal or "")
    return float(found[1]) if found else 0.0


_AVG_MARKET_RE = re.compile(
    r"(?:avg\.?|average)\s+market\s+price[\s:*_~]*£?\s*(\d[\d,]*(?:\.\d{1,2})?)",
    re.IGNORECASE,
)
_DELIVERY_COST_RE = re.compile(
    r"(?:delivery(?:\s+cost)?|postage|shipping)[\s:*_~]*(?:£\s*(\d[\d,]*(?:\.\d{1,2})?)|free\b)",
    re.IGNORECASE,
)


def _ebay_avg_market_and_delivery(text: str) -> tuple[float | None, float]:
    """Extract (avg_market_price_gbp, delivery_cost_gbp) from an eBay listing post, or (None, 0.0)."""
    m = _AVG_MARKET_RE.search(text or "")
    if not m:
        return None, 0.0
    try:
        avg_mkt = float(m.group(1).replace(",", ""))
    except ValueError:
        return None, 0.0
    if avg_mkt <= 0:
        return None, 0.0
    delivery = 0.0
    if dm := _DELIVERY_COST_RE.search(text or ""):
        if dm.group(1):
            try:
                delivery = float(dm.group(1).replace(",", ""))
            except ValueError:
                delivery = 0.0
    return avg_mkt, delivery


class FastPrice:
    def __init__(self, settings) -> None:
        self.settings = settings
        self.guard = None  # SearchGuard: who may use a paid search (set in main.py)
        self.asks = None  # AskEstimator: what the other shops ask, when there are only two sales (set in main.py)
        self.trainer_cache = None  # TrainerValueCache: one stored value per shoe (set in main.py)
        self.stats: Counter = Counter()

    @staticmethod
    def _could_profit(post: MonitorPost, best: float, runtime, *, entering: bool = False) -> bool:
        """``entering``: a draw or an invitation ties up no money, so only the pounds count there (raffles.py, worth_entering)."""
        runtime = with_postage(runtime, post.title, post.price)
        return calculate_uk_roi(
            buy_price_gbp=post.price, avg_sold_price_gbp=best, fee_pct=runtime.platform_fee_pct,
            shipping_gbp=runtime.default_shipping_gbp, min_roi_pct=0.0 if entering else runtime.min_roi_pct,
            min_net_profit_gbp=runtime.min_net_profit_gbp,
            cashback_pct=getattr(runtime, "default_cashback_pct", 0.0) or 0.0).qualified

    def never(self, channel: str) -> bool:
        """A channel whose posts get no paid search."""
        return self.guard is not None and self.guard.never(channel)

    async def price(self, lead: NormalizedLead, runtime, speed=None) -> LeadAnalysis | None:
        """A finished analysis from eBay sales alone, or None when it needs the AI."""
        if not getattr(self.settings, "fast_price_enabled", True):
            return None
        from app.services import streetwear
        from app.services.trainer_pricing import is_euro_post, pick_trainer_median

        text, urls = lead.unified_text or "", list(lead.urls or [])
        post = read_monitor_post(text, urls)
        if post is None or not (post.price and post.title):
            post = read_plain_post(text, urls)
        if post is not None and post.title:
            shop_title = post.title
            post.title = plain_title(post.title)  # "Booster Box (36x Packs)" is one box, not 36 things
        shop = (post.product_url if post else "") or first_shop_url(text, urls)
        if not shop and "ebay" in (lead.channel_name or "").lower():
            from app.services.monitor_embed import first_ebay_item_url

            shop = first_ebay_item_url(text, urls)
        if is_euro_post(text, shop) and (post is None or streetwear.kind_of(post.title) == streetwear.SNEAKERS):
            lead.not_priced = "eu_shop_import_costs"
            lead.no_profit = True
            self.stats["eu_shop_import_costs"] += 1
            return None
        # For eBay listing posts that include "Avg Market Price" (e.g. #ebay-tcg-new-listings),
        # only pay for a search when price + delivery is at least £15 below Avg Market Price.
        if post is not None and post.price:
            avg_mkt, delivery = _ebay_avg_market_and_delivery(text)
            if avg_mkt is not None:
                landed = round(post.price + delivery, 2)
                if avg_mkt - landed < 15.0:
                    lead.not_priced = "ebay_market_gap_under_15"
                    lead.no_profit = True
                    self.stats["ebay_market_gap_under_15"] += 1
                    return None
                if delivery > 0:
                    post.price = landed
        # If the post already states a CeX or resale/market value (e.g. "CeX Value: £180"),
        # use it directly and skip running an eBay / CompsAPI search.
        from app.services.posted_value import extract_posted_resale_value
        from app.services.price_basis import POSTED_VALUE

        posted_val = extract_posted_resale_value(text) if (post is not None and post.title and post.price and shop and not post_is_accessory(text)) else None
        if posted_val is not None:
            rt_sized = with_postage(runtime, post.title, post.price)
            cashback = getattr(rt_sized, "default_cashback_pct", 0.0) or 0.0
            fee_pct = 0.0 if posted_val.is_cex else rt_sized.platform_fee_pct
            ship_gbp = 0.0 if posted_val.is_cex else rt_sized.default_shipping_gbp
            roi = calculate_uk_roi(
                buy_price_gbp=post.price,
                avg_sold_price_gbp=posted_val.value_gbp,
                fee_pct=fee_pct,
                shipping_gbp=ship_gbp,
                min_roi_pct=rt_sized.min_roi_pct,
                min_net_profit_gbp=rt_sized.min_net_profit_gbp,
                cashback_pct=cashback,
            )
            note = f"{posted_val.label}: £{posted_val.value_gbp:.2f} listed in the post (no eBay search used)."
            research = MarketResearchResult(
                avg_sold_price_gbp=posted_val.value_gbp,
                comps=[],
                price_basis=POSTED_VALUE,
                price_basis_note=note,
                value_driver=note,
                sell_through_velocity="",
                risk_liquidity_notes="Priced from value listed in the post (0 eBay searches spent).",
                retail_availability="",
                model_used=f"{posted_val.label} (0 searches)",
            )
            number = number_in_post(text, urls) if names_lego_set(post.title) else ""
            extracted = ExtractedLead(
                is_product_lead=True,
                title=post.title[:300],
                sku=number or post.asin or "N/A",
                buy_price_gbp=post.price,
                retailer=post.retailer or retailer_name(shop),
                buy_url=shop,
                search_query=search_words(post.title),
                image_url=lead.image_urls[0] if lead.image_urls else "",
            )
            payout = compute_payout_matrix(
                roi.buy_price_gbp,
                roi.avg_sold_price_gbp,
                FeeConfig.from_settings(rt_sized),
                cashback_pct=cashback,
            )
            self.stats["posted_value_used"] += 1
            self.stats["priced"] += 1
            self.stats["winners"] += int(roi.qualified)
            return LeadAnalysis(extracted, research, roi, payout, SaturationResult())

        # the maker, when only its own sales can price the item: no model number or well-known product name says it
        maker = post_brand(text) if post is not None and not is_hype(post.title) and not model_numbers(post.title) and "insta360" not in post.title.lower() else ""
        number = number_in_post(text, urls) if post is not None and names_lego_set(post.title) else ""
        if post is None or not (post.price and post.title and shop) or is_multi(post.title) or names_two_sets(post.title) \
                or not (number or names_product(post.title if is_worn(post.title) else without_brand(post.title, maker))):  # "Ribbed Scarf" names nothing, whoever makes it
            lead.not_priced = "not_priced_unclear_post"
            self.stats["not_priced_unclear_post"] += 1
            return None
        paid = ebay_uk.COMPSAPI is not None and ebay_uk.COMPSAPI.paid_plan
        # about to be told with a guess: one of the few searches kept for that may be used
        look = paid and lead.big_cut and self.guard is not None and not self.guard.never_early(lead.channel_name)
        unbranded = is_unbranded(text)
        if unbranded and not look:  # its name fits other makers' products, so eBay sales of the name prove nothing. (A big cut has a known make in its title)
            self.stats["not_priced_no_brand"] += 1
            lead.not_priced, lead.no_profit = "not_priced_no_brand", True
            return None
        if post_is_accessory(text):  # a light kit "for LEGO 10274" is not worth what set 10274 sells for
            self.stats["lego_accessory"] += 1
            lead.not_priced, lead.no_profit = "lego_accessory", True
            return None
        cheap = post.price < self.settings.apify_min_buy_gbp
        if paid and cheap and not look:
            lead.not_priced = "not_priced_too_cheap"
            self.stats["not_priced_too_cheap"] += 1  # not worth a search, and the home route can take 15 s
            return None
        # what decides the price in a resell lane may stand beside the title: "Size: 50ml", "Tester, no cap", "/paperback/" (said_elsewhere.py)
        bare, height = post.title, told_height(post.title, text)
        told = full_title(post.title, text, shop)
        if not told:  # "100ml" in the title, "Size: 50ml" below it
            lead.not_priced = UNSAID
            self.stats[UNSAID] += 1
            return None
        post.title, shop_title = told[:300], shop_title + told[len(post.title):]
        query, started = search_words(post.title), time.monotonic()
        if names_lego_set(post.title):
            if not number:
                lead.not_priced, lead.no_profit = "lego_no_set_number", True
                self.stats["lego_no_set_number"] += 1
                return None
            query = f"lego {number}"
            if number not in post.title:  # the number was only in the link: judge the sales with it
                post.title = f"{post.title} {number}"[:300]
        if maker and not names_brand(query, maker):  # its words are ones a search leaves out ("On", "A.P.C.", "Off White")
            query = " ".join(dict.fromkeys([*brand_words(maker).split(), *query.split()]))

        # a Steam key, a tester, an ordinary £25 Jellycat: nobody pays more for it, so it is not searched for either (services/lanes.py)
        was = old_price(post, text) or 0
        reduced = reduced_machine(shop_title, post.price, was, shop)  # a Dyson in the sale is priced by the rules for any other post
        if why := why_not_worth(shop_title, post.price, max(was, _usual_price(getattr(lead, "price_signal", ""))), shop):
            # (a proven channel posts one because it is worth more: it has a search for it, within its own cap)
            if why != NO_EDGE or (paid and not ebay_uk.is_cached(query) and not (self.guard is not None and self.guard.has_proven_itself(lead.channel_name))):
                lead.not_priced = why
                self.stats[why] += 1
                return None
        if leaves_out(shop_title) and paid and not ebay_uk.is_cached(query):  # "Dior Sauvage" in 60ml or 200ml: its sales could not say (edition_guard.py)
            lead.not_priced = UNSAID
            self.stats[UNSAID] += 1
            return None
        if self.guard is not None and self.never(lead.channel_name) and not ebay_uk.is_cached(query):
            lead.not_priced = OVER_CAP  # whatever the plan and whoever would answer
            self.stats[OVER_CAP] += 1
            return None
        # Part 2a: One stored value per shoe (by style code, else name) — reuse without spending a new search.
        if (
            self.trainer_cache is not None
            and streetwear.kind_of(post.title) == streetwear.SNEAKERS
            and lead.guild_name != "Day-After Release Check"
        ):
            cached_tv = self.trainer_cache.get(post.title)
            if cached_tv is not None:
                if cached_tv.status == "no_sales_yet":
                    lead.not_priced = "value_not_known_yet"
                    lead.no_profit = True
                    self.stats["trainer_cache_no_sales"] += 1
                    return None
                if cached_tv.status == "valued" and cached_tv.median_gbp > 0:
                    rt_sized = with_postage(runtime, post.title, post.price)
                    cashback = getattr(rt_sized, "default_cashback_pct", 0.0) or 0.0
                    roi = calculate_uk_roi(
                        buy_price_gbp=post.price,
                        avg_sold_price_gbp=cached_tv.median_gbp,
                        fee_pct=rt_sized.platform_fee_pct,
                        shipping_gbp=rt_sized.default_shipping_gbp,
                        min_roi_pct=rt_sized.min_roi_pct,
                        min_net_profit_gbp=rt_sized.min_net_profit_gbp,
                        cashback_pct=cashback,
                    )
                    note = f"Reused stored shoe value from {cached_tv.valued_at.date().isoformat()} ({cached_tv.total_sales} sales)."
                    if cached_tv.falling_note:
                        note = f"{note} {cached_tv.falling_note}."
                    research = MarketResearchResult(
                        avg_sold_price_gbp=cached_tv.median_gbp,
                        comps=[],
                        price_basis=VERIFIED,
                        price_basis_note=note,
                        value_driver=f"Stored shoe median £{cached_tv.median_gbp:.2f} ({cached_tv.total_sales} sales, cached {cached_tv.valued_at.date().isoformat()}).",
                        sell_through_velocity=f"{cached_tv.sold_30d} sold in 30 days.",
                        sold_30d_count=cached_tv.sold_30d,
                        risk_liquidity_notes="Reused stored trainer value (0 extra searches).",
                        retail_availability="",
                        model_used="Stored trainer value (0 searches)",
                    )
                    extracted = ExtractedLead(
                        is_product_lead=True,
                        title=post.title[:300],
                        sku=cached_tv.style_code or post.asin or "N/A",
                        buy_price_gbp=post.price,
                        retailer=post.retailer or retailer_name(shop),
                        buy_url=shop,
                        search_query=query,
                        image_url=lead.image_urls[0] if lead.image_urls else "",
                    )
                    payout = compute_payout_matrix(
                        roi.buy_price_gbp,
                        roi.avg_sold_price_gbp,
                        FeeConfig.from_settings(rt_sized),
                        cashback_pct=cashback,
                    )
                    self.stats["trainer_cache_hit"] += 1
                    self.stats["priced"] += 1
                    self.stats["winners"] += int(roi.qualified)
                    return LeadAnalysis(extracted, research, roi, payout, SaturationResult())

        guard = self.guard if paid else None

        def buys(best: float) -> bool:
            return self._could_profit(post, best, runtime)

        def pays(best: float) -> bool:
            return self._could_profit(post, best, runtime, entering=lead.kind == "draw")

        product = query if number else (is_worn(post.title) and product_key(post.title)) or " ".join(sorted(title_tokens(post.title)))
        # what one search alone found is a dead end for the posts that never get a second one, and for them only
        ends = [product, f"{product}|one search"] if guard is not None and guard.one_search_only(lead.channel_name, post.title, shop, reduced=reduced) else [product]
        known = ebay_uk.is_cached(query)
        if guard is not None and not known and ebay_uk.COMPSAPI.left_today() <= self.settings.search_keep_for_boxes:
            # on the renewal day nothing seems to be left until the service is asked how many there are now (free, every 10 minutes at most)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ebay_uk.COMPSAPI.refresh_quota(), 3)
        ordinary, early = "not_priced_too_cheap" if cheap else OVER_CAP if unbranded else "", False  # why the ordinary rules give it no search; the last one was one of those few

        def ask(second: bool = False) -> str:
            """"" and the search is counted, or why there is none: by the ordinary rules, else out of the few for big price cuts."""
            nonlocal early
            why = ordinary or guard.spend(lead.channel_name, post.title, second=second, url=shop, reduced=reduced)
            early = bool(why) and look and guard.spend_on_cut(lead.channel_name, post.title, url=shop, reduced=reduced)
            lead.cut_search = lead.cut_search or early
            return "" if early else why

        use_apify_overflow = False
        if guard is not None:
            ended = next((p for p in ends if guard.is_dead_end(p, buys)), "")
            again = look and bool(ended) and ended != product  # its long name alone found nothing: the shorter one may, and only a big cut gets it
            if again:
                ordinary = ordinary or OVER_CAP
            refused = DEAD_END if ended and not again else "" if known else ask()
            if refused and again:
                refused = DEAD_END  # no search for it now: what the first one found still counts
            if (
                refused == RESERVED
                and not cheap
                and not self.never(lead.channel_name)
                and ebay_uk.APIFY is not None
                and ebay_uk.APIFY.can_spend_sold()
            ):
                use_apify_overflow = True
                refused = ""
                self.stats["apify_overflow_used"] += 1
            if refused:
                lead.not_priced = refused
                self.stats[refused] += 1
                lead.seen_sales = guard.seen_sales(ended) if refused == DEAD_END else []
                if refused == DEAD_END and lead.kind == "draw" and guard.all_lost(ended, pays):
                    lead.not_priced, lead.no_profit = NO_PROFIT_AT_BEST, True  # not unknown: an invitation to it must not be told as that
                if refused == DEAD_END and (few := guard.few_sales(ended)) is not None:
                    lead.too_few_sales, lead.few_sales = True, few
                    lead.far_below = bool(few) and min(c.price_gbp for c in few) > post.price * MAX_MARKUP
                return None
            if not use_apify_overflow:
                lead.searches += int(not known)
        lead.searched, asked = query, time.monotonic()
        try:
            if use_apify_overflow:
                apify_comps = await ebay_uk.sold_from_apify(query, max_items=60)
                comps, ok = (apify_comps, True) if apify_comps is not None else ([], False)
            else:
                comps, ok = await fetch_ebay_uk_sold_comps_checked(
                    query, max_items=60, paid_fallback=look or not cheap)
        except Exception as exc:
            logger.info("Fast price lookup failed for %r: %s", query, exc)
            comps, ok = [], False
        if speed is not None:
            speed.record_stage("ebay_lookup" if ok else "ebay_lookup_failed", time.monotonic() - started)
        if not ok:
            if guard is not None and not known and not use_apify_overflow and time.monotonic() - asked < ebay_uk.QUICK_SECONDS:
                guard.refund(lead.channel_name, post.title, url=shop, reduced=reduced, big_cut=early)  # refused at once: nothing was charged. A slow one may have been
                lead.searches -= 1
            lead.not_priced = "not_priced_no_ebay"
            self.stats["not_priced_no_ebay"] += 1
            lead.lookup_failed = True
            return None
        if comps:
            lead.sold_query = query  # the AI route reuses these results

        def usable_of(found: list) -> list:
            # a box of 100 packs is not a box of 50, a 25cm toy no 40cm one, and the 256GB phone not what a post without a size may be
            return of_one_storage(post.title, [c for c in found if c.price_gbp > 0 and is_verified_url(c.url) and (not maker or sold_as(c.title, maker))
                                               and same_count(shop_title, c.title) and not other_height(height, c.title)])

        usable = usable_of(comps)
        matches = agreeing(post.title, usable)[:30]  # newest first
        # a model number that finds too little falls back to the product's name: nothing priced before is lost
        named = "" if number or maker else search_words(post.title, by_name=True)
        makers = set(brand_words(maker).split())  # "Kate Spade New York" alone finds everything she makes
        shorter = named if named and named != query else " ".join(query.split()[:max(4, 2 + sum(w in makers for w in query.split()))])
        thorough, ours = True, told == bare + HOBBY_BOX
        if ours:  # the word is ours, not the shop's: many sellers write "... Sapphire Edition Box Sealed"
            shorter = " ".join([*re.sub(r"\b20\d\d(?: \d\d)?\b", "", search_words(bare)).split(), "box"])
        if set(query.split()) <= set(shorter.split()) and ebay_uk.was_all(query):
            shorter = query  # the same words and more can find nothing that was not in the first answer
        if len(matches) < 2 and paid and shorter != query:
            thorough = ebay_uk.is_cached(shorter) or not ask(second=True) \
                if guard is not None else ebay_uk.COMPSAPI.has_spare()
        if len(matches) < 2 and paid and shorter != query and thorough:
            # every searched word must be in a listing's title: ask again with fewer, and judge the titles just as strictly
            self.stats["second_search"] += 1
            known, asked = ebay_uk.is_cached(shorter), time.monotonic()
            lead.searches += int(guard is not None and not known)
            try:
                more, answered = await fetch_ebay_uk_sold_comps_checked(shorter, max_items=60, paid_fallback=True)
            except Exception as exc:
                logger.info("Second search failed for %r: %s", shorter, exc)
                more, answered = [], False
            thorough = answered  # no answer is no dead end
            if guard is not None and not answered and not known and time.monotonic() - asked < ebay_uk.QUICK_SECONDS:
                guard.refund(lead.channel_name, post.title, url=shop, reduced=reduced, big_cut=early)
                lead.searches -= 1
            if ours:  # a sale that names no kind of box, and nothing the shop does not say, is this one
                more = [c.model_copy(update={"title": c.title + HOBBY_BOX}) if not kind_of_box(c.title) and not unexplained(bare, c.title) - {"box"} else c for c in more]
            wider = usable_of(more)
            found = agreeing(post.title, wider)[:30]
            if len(found) > len(matches):
                self.stats["second_search_helped"] += 1
                comps, usable, matches, query = more, wider, found, shorter
                lead.sold_query = query
        same_ones = [c for c in usable if is_same_item(post.title, c)]
        same = [c.price_gbp for c in same_ones]
        lead.seen_sales = matches

        def unsettled(reason: str) -> None:
            if same and not pays(max(same)):
                reason = NO_PROFIT_AT_BEST  # settled after all: no need for the hourly check
                lead.no_profit = True
            lead.not_priced = reason
            self.stats[reason] += 1

        def dead_end(reason: str) -> None:
            unsettled(reason)
            lost = bool(same) and not buys(max(same))  # judged as a purchase, also when a draw writes it: this memory is there for every post
            for end in () if guard is None else ends[:1] if thorough else ends:
                if thorough or lost or end != product:  # a second look that had to wait is no answer yet
                    guard.remember_dead_end(end, lead.channel_name, post.title, thorough=thorough or end != product,
                                            best=max(same) if lost else min(same) if same and not buys(min(same)) else None, dearest=lost,
                                            few=lead.few_sales if lead.too_few_sales and not lost else None, seen=matches)

        two_agree = len(matches) == 2 and max(c.price_gbp for c in matches) <= min(c.price_gbp for c in matches) * 1.25
        if len(matches) < MIN_MATCHES and not two_agree and is_worn(post.title) and len(same_ones) >= MIN_MATCHES:
            lead.unsettled = same_ones  # a box logo hoodie, and nobody says of which year. No dead end: next week somebody may
            unsettled("not_priced_odd_prices")
            return None
        if len(matches) < MIN_MATCHES and not two_agree and of_several_kinds(post.title, usable):
            dead_end(UNSAID)  # enough was sold, so what other shops ask does not settle it either
            return None
        if look and not matches and not thorough:
            unsettled(OVER_CAP)  # every word of a long name found nothing, and the shorter search had to wait: that is no "nobody buys it"
            return None
        is_trainer = streetwear.kind_of(post.title) == streetwear.SNEAKERS
        if len(matches) < MIN_MATCHES and not two_agree:
            if is_trainer and not matches and thorough and self.trainer_cache is not None:
                self.trainer_cache.put(post.title, [], uk_shop_url=shop, buy_price_gbp=post.price)
            lead.too_few_sales, lead.few_sales = True, matches
            dead_end("not_priced_few_matches")
            return None
        counted = considered(post.title, same_ones) if is_worn(post.title) else same  # there some are left out on purpose: the dearer half, another year's release
        if len(matches) < AGREE_SHARE * min(len(counted), 30):
            dead_end("not_priced_odd_prices")  # too many had to be left out for the rest to be trusted
            return None
        prices = [c.price_gbp for c in matches]
        worth = value_sales(post.title, matches)
        value, asked_elsewhere = worth.price, ""
        falling_note = ""
        if is_trainer:
            chosen_med, _med14, _falling, falling_note = pick_trainer_median(matches)
            if chosen_med > 0:
                value = chosen_med
        if len(matches) < MIN_MATCHES and self.asks is not None:
            value, asked_elsewhere = self.asks.second_opinion(post.title, post.retailer or retailer_name(shop), worth.price, bare=bare)
        if _too_spread(prices):
            dead_end("not_priced_odd_prices")
            return None
        cut = is_worn(post.title) and sold_by_known_shop(post.product_url, post.retailer, post.seller) and value <= (old_price(post, text) or 0) * 0.8  # House of Fraser: £16, was £155, sold for £62
        if is_worn(post.title) and of_an_older_release(post.title, value, max(post.price, old_price(post, text) or 0), matches, comps):  # (all of them: what says "2020" is no longer among the usable)
            lead.unsettled = same_ones
            unsettled("not_priced_odd_prices")
            return None
        if value > post.price * MAX_MARKUP and not cut:  # depends on this post's price, so the product itself is not a dead end
            unsettled("not_priced_odd_prices")
            return None
        if is_trainer and self.trainer_cache is not None:
            self.trainer_cache.put(post.title, matches, uk_shop_url=shop, buy_price_gbp=post.price)
        if number and value > post.price * DOUBT_MARKUP and may_be_accessory(post.title, shop):
            lead.seen_sales = []  # they are the set's
            unsettled("lego_maybe_accessory")  # "LEGO 10497 Galaxy Explorer Stand" at a third of the set's price: Claude looks at it
            return None
        runtime = with_postage(runtime, post.title, post.price)
        cashback = getattr(runtime, "default_cashback_pct", 0.0) or 0.0
        roi = calculate_uk_roi(
            buy_price_gbp=post.price, avg_sold_price_gbp=value, fee_pct=runtime.platform_fee_pct,
            shipping_gbp=runtime.default_shipping_gbp, min_roi_pct=runtime.min_roi_pct,
            min_net_profit_gbp=runtime.min_net_profit_gbp, cashback_pct=cashback)
        sold_30d = sold_in_30_days(same_items(post.title, usable))
        basis, note = classify_single(matches, query=query, model="eBay")
        note += asked_elsewhere
        if falling_note:
            note = f"{note} {falling_note}.".strip()
        if asked_elsewhere and value < worth.price:  # the shops' prices decided it, so it must say so
            basis, note = ASK_ESTIMATE, f"{ASK_LABEL}: {note}"
            worth = judge(post.title, value, basis, matches)
            worth.low, worth.market, worth.high, worth.count = value, value, max(prices), len(matches)
        research = MarketResearchResult(
            avg_sold_price_gbp=value, comps=matches[:12], price_basis=basis or VERIFIED, price_basis_note=note,
            value_driver=f"{len(matches)} recent eBay UK sales match this title (£{min(prices):.2f}–£{max(prices):.2f}).",
            sell_through_velocity=f"{len(matches)} matching sales in eBay UK's recent sold results."
            + (f" {count_text(sold_30d)}: {SPEED_LABELS[rating(sold_30d)]}." if sold_30d is not None else ""),
            sold_30d_count=sold_30d,
            risk_liquidity_notes="Quick check: matched on the title only. Compare the sold listings before buying.",
            retail_availability="", model_used="eBay UK sold listings (fast check, no AI)",
            comps_rejected=len(comps) - len(matches))
        put_on(research, worth)
        extracted = ExtractedLead(
            is_product_lead=True, title=post.title[:300], sku=post.asin or "N/A", buy_price_gbp=post.price,
            retailer=post.retailer or retailer_name(shop), buy_url=shop, search_query=query,
            image_url=lead.image_urls[0] if lead.image_urls else "")
        payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime),
                                       cashback_pct=cashback)
        self.stats["priced"] += 1
        self.stats["winners"] += int(roi.qualified)
        return LeadAnalysis(extracted, research, roi, payout, SaturationResult())
