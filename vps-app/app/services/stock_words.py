"""What a post says of its stock: whether anybody can buy it (``says_on_sale``), whether there is nothing to buy (``says_none_left``), and when
it comes back (``comes_back``).

Since 27 Dec a post with nothing to buy goes no further than the door (routers/ingest.py), so a wrong yes costs a deal and a wrong no only an
alert too many. A monitor's own field is taken at its word ("Status: Sold Out", "Stock: 0", "in_stock: false"). A sentence only counts when every
word of it is known to be about this product and about now: of the first four sentences found in 4,000 real posts three were "... which quickly sold
out, so be quick", "Goes out of stock quite often" and "either out of stock or not very good", each under a deal anybody could buy. In doubt the
post is let through.
"""

from __future__ import annotations

import re
from datetime import date

from app.services.safe_web import host_of

# One monitor lists every option of a listing, each with its basket links or "OOS"
_OPTION_RE = re.compile(r'^"[^\n]*?" \[\d+\]: *(.*)$', re.MULTILINE)


def is_sold_out(text: str) -> bool:
    """The post itself says that every option is out of stock: a page just added, or a shop's old listing."""
    options = _OPTION_RE.findall(text or "")
    return bool(options) and all(o.strip().upper() == "OOS" for o in options)


# ---- lines

# "UK In Stock Monitor" is who posts it, and "Old status: In stock", "Stock yesterday: 40" and "In stock at: 09:02" tell of before
_NOT_THE_POST_RE = re.compile(r"^(?:Footer|Author|URL):|^\W{0,6}(?:(?:old|previous|prior)\s[\w ]{1,20}|last\s(?:status|stock|state|seen|known|in stock|restock\w*|check\w*|update\w*|change\w*|sold)[\w ]{0,12}|(?:stock|status)\s(?:yesterday|before|earlier)"
                              r"|went (?:oos|out of stock)|(?:in|out of) stock (?:at|since)(?=\W{0,6}:\W*(?:<t:|\d{1,2}[:.]\d\d|\d{1,2}\s?[ap]m|\d{1,4}[-/]\d|\d{1,2} (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))))\W{0,6}:", re.IGNORECASE)
_LINK_RE = re.compile(r"https?://\S+")
_SCHEMA_RE = re.compile(r"https?://schema\.org/(?=[A-Z])")  # "https://schema.org/SoldOut" is the word shops give to search engines
_NO_WORDS_RE = re.compile(r"https?://\S+|~~[^~\n]{0,200}~~|@everyone\b|@here\b|<(?:a?:\w{1,40}|@[!&]?|#|t):?\d{1,25}(?::[a-zA-Z])?>|\((?:was|previously|before):?\s[^()\n£]{1,30}\)",
                          re.IGNORECASE)  # links, what is struck out, Discord's mentions and emoji, "Sold Out (was: In Stock)"
_ONE_WORD_RE = re.compile(r"(?<=[A-Za-z])_(?=[A-Za-z])")  # "in_stock", "SOLD_OUT"
_ARROWS = ("→", "⇒", "➡️", "➡", "➜", "➔", "->", "=>")
_NEW_STATE_RE = re.compile(r"\W*(?:\d+\+?\W*$|(?:back )?in[ -]?stock|(?:low|limited) stock|out[ -]?of[ -]?stock|sold[ -]?out|oos\b|(?:un)?available)", re.IGNORECASE)
_WAS_GONE_RE = re.compile(r"\b(?:out[ -]?of[ -]?stock|sold[ -]?out|oos)[^\w\n]{1,8}$", re.IGNORECASE)
_TAKEN_AWAY_RE = re.compile(r"^(?:Description: )?- \S")  # a page's change as two lines: "- Add to basket", "+ Sold out"
_CHANGED_RE = re.compile(r"\bfrom\s[^\n]{1,40}\sto\s", re.IGNORECASE)  # 'Button changed from "Add to basket" to "Sold out"'


def _now(line: str) -> str:
    """"Stock: 12 → 0" says 0, and "Status: Out of Stock → In Stock" that it is there."""
    cut = max(line.rfind(arrow) + len(arrow) if arrow in line else 0 for arrow in _ARROWS)
    if not cut and (changed := _CHANGED_RE.search(line[:200])) and "chang" in line[:changed.start()].lower():
        cut = changed.end()
    if not cut or not (_NEW_STATE_RE.match(line, cut) or _WAS_GONE_RE.search(line[max(0, cut - 40):cut])):
        return line
    name, colon, _ = line[:cut].partition(":")
    return f"{name}: {line[cut:].strip()}" if colon and len(name) <= 44 else line[cut:].strip()  # "RESTOCK: OOS ➡️ IS"


def _lines(text: str) -> list[str]:
    """The lines that speak of the product as it is now, without links and what is struck out."""
    lines = (text or "").replace("’", "'").splitlines()
    return [_now(_ONE_WORD_RE.sub(" ", _NO_WORDS_RE.sub(" ", _SCHEMA_RE.sub("", line)))) for line, after in zip(lines, [*lines[1:], ""])
            if not _NOT_THE_POST_RE.match(line.strip()) and not (after.startswith("+ ") and _TAKEN_AWAY_RE.match(line))]


# ---- anybody can buy it

# Also a field "Stock: 12" and an option of a list with its basket link, but not a field "Add to Basket: <links>"
_ON_SALE_RE = re.compile(r"\bin[ -]?stock\b|\badd to (?:basket|cart|bag)\b(?![^\[\]\n]{0,40}\]\()(?!\W{0,3}[:\[])|\bavailable to (?:all|everyone|everybody)\b|"
                         r"\b(?:available now|now available|on general sale now|now on general sale)\b|^\W*stock(?: level)?\W{0,3}:\W*(?=[1-9])(?!\d+\+?\s?(?:ml|gb|tb|cm|mm|kg|oz|sold)\b)|" + r'^"[^\n]*" \[\d+\]: *\[', re.IGNORECASE)
_NOT_YET_RE = re.compile(r"\b(?:not|no longer|never|none|nothing|cannot|can'?t|isn'?t|won'?t|when|once|if|until|will|expected|due|should|might|may|could|waiting|who|anyone|anybody)\b|(?:^|[^\d.,])0\s+$|\b(?:was|were|had)\s+(?:back\s+)?(?:\d+\+?\s+)?$", re.IGNORECASE)
_NO = r"no(?!\s+(?!longer|more|stock)\w)"  # "In stock: No", but not "In stock - no limit"
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may(?=\W*(?:$|\||\d))|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_LATER = rf"[\s:]*(?:tomorrow|next\s+(?:week|month|year)|within\s+\d+\s+(?:working\s+)?(?:days?|weeks?)|(?:(?:on|this|next)\s+)?{_WEEKDAY})\b"  # not "next day delivery"
_WHEN_RE = re.compile(rf"\b(?:tomorrow|tonight|later today|next (?:week|month)|{_WEEKDAY}s?|\d{{1,2}}(?:st|nd|rd|th)?(?: of)? {_MONTH}|{_MONTH} \d{{1,2}}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|\d{{4}}-\d\d-\d\d|\d{{1,2}}(?:[:.]\d\d)?\s?[ap]m|"
                      r"\d{1,2}:\d\d|(?:in|within) \d{1,3} (?:working )?(?:hours?|days?|weeks?))\b", re.IGNORECASE)
_NOT_NOW_RE = re.compile(rf"^{_LATER}|^\W*(?:out of stock|not in stock|soon|yesterday(?!'s)|{_NO}|none|false|0|later|w/c|notif\w+|missing|(?:button |is |are )+(?:missing|gone|greyed|disabled)|from\s+(?:the\s+)?(?:today|tomorrow|next|\d{{1,2}}(?:st|nd|rd|th|[:.]\d\d|\s?[ap]m)|(?:\d{{1,2}}\s+)?{_MONTH}|{_WEEKDAY})|in\s+(?:the new year|early|late|mid|{_MONTH})|on\s+\d|(?:\d{{1,2}}(?:st|nd|rd|th)?\s+)?{_MONTH}|monitor|alerts?|for\s+\d+\s+min\w*|ended|disabled|removed|greyed)\b|"
                         r"^[\s:=*_?-]*[❌🔴✖✗]", re.IGNORECASE)


def _says_there(line: str) -> bool:
    for m in _ON_SALE_RE.finditer(line):
        before = re.split(r"[.,;:!?|]|\s[-–—]\s", line[max(0, m.start() - 40):m.start()])[-1]
        if not _NOT_YET_RE.search(before) and not _NOT_NOW_RE.search(line[m.end():m.end() + 30]):
            return True
    return False


def says_on_sale(text: str) -> bool:
    """The post says that anybody can buy it now. "Restock" alone does not: monitors say so of invitations too, and put a link
    "[Add to Basket](...)" under every post."""
    lines = _lines(text)
    there = any(map(_says_there, lines))
    edited = _last_edit(lines, text)  # the last word is the one that counts
    return there if edited is None else not edited


# ---- nothing to buy: what a field says

_FIELD_RE = re.compile(r"^\W{0,12}([^\W\d_][^:\n]{0,40}?)[\s*_?]{0,6}:[\s*_]{0,6}(.*)$")
# What a monitor calls it. "Confirmed Stock: 0" is not here: one shop's new pages all say it, pre-orders perhaps among them
_STATUS_RE = re.compile(r"(?:(?:current|new|latest|total|product|item|online|web|website|shop|stock|variants?|sizes?)\s+){0,2}(?:status|stock(?: (?:level|count|check|today|now|state|by size))?|availability|available(?: sizes)?|"
                        r"state|inventory|in[ -]?stock|type|sizes?|online|website|event|change|current|update|(?:quantity|qty)(?: available)?|remaining|badge|(?:units?|copies|items?|pieces|stock|qty|quantity) (?:left|remaining|available))", re.IGNORECASE)
_COUNTS_RE = re.compile(r"stock|inventory|availab|quantity|qty|remaining|left", re.IGNORECASE)  # of those, the ones that count what is there
_CAN_RE = re.compile(r"purchasable|buyable|orderable|add to (?:cart|basket|bag|trolley)", re.IGNORECASE)
_NOBODY_CAN_RE = re.compile(r"(?:(?:is|item|product|currently)\s+){0,2}(?:sold[ -]?out|out[ -]?of[ -]?stock|oos)", re.IGNORECASE)  # as the name of a field: "out_of_stock: true"
_ONLINE_RE = re.compile(r"(?:online|website|web|site|app|(?:home )?delivery)(?: (?:stock|status|availability))?", re.IGNORECASE)
_SHOPS_RE = re.compile(r"(?:in[ -]?|(?:(?!online|web)[\w-]+ ){1,2})?(?:stores?|shops?|branch(?:es)?)(?: (?:with stock|in stock|stock|status|availability|available|pick-?\s?up|collection))?|(?:click|reserve|collect)\s?(?:&|and|\+|n|'n')\s?(?:collect|reserve|collection)(?: (?:stores?|stock|status|availability))?|"
                       r"(?:local|store) (?:stock|availability)|(?:(?!online|web)[\w-]+ ){0,2}(?:collection|collect|pick-?\s?up)(?: (?:in|from) (?:stores?|shops?)| (?:stock|status|availability))?|c&c(?: (?:stores?|stock))?", re.IGNORECASE)
_PLACE_RE = re.compile(r"(?:store )?location|found(?: (?:at|in))?|where|spotted(?: (?:at|in))?|branch|address|seen (?:at|in)", re.IGNORECASE)  # somebody stood in front of it
_OTHER_SELLERS_RE = re.compile(r"buy ?box|marketplace|(?:[\w-]+ )?(?:sellers?|(?:3rd|third)[ -]party(?: sellers?)?)|resellers?|used|new from|fba|fbm", re.IGNORECASE)
_RED, _GREEN = "❌🔴✖✗🚫⛔🟥", "✅🟢✔🟩"
_GONE = (r"(?:out[ -]?of[ -]?stock|outta stock|sold[ -]?out|oos|no longer (?:in stock|sold|stocked|available(?: (?:to (?:order|buy|purchase)|for (?:pre-?order|sale|purchase)))?)|(?:(?:currently|temporarily) )?unavailable|not (?:currently )?available(?: to (?:order|buy))?|not stocked|zero stock|stock (?:depleted|exhausted)|nothing left|all (?:sold(?! out)|gone)|"
         r"no stock(?: (?:left|available|found|remaining|online))?|no (?:sizes?|options?|variants?|units?|copies) (?:left|available|in stock)|(?:all )?(?:the |our )?stock (?:has |is )?(?:now )?(?:all )?gone|none (?:left|available|in stock)|r[au]n out|can no longer be (?:ordered|bought)|(?:been )?(?:withdrawn|removed) from sale|pre-?orders (?:are |have )?(?:now )?closed)")
_NOUGHT = r"(?:(?:0|zero|nil)(?:\s*(?:units?|items?|pcs|left|available|remaining|in stock)|\s*(?:of|/)\s*\d+)?|no|none|false|empty)"
_NONE_VALUE_RE = re.compile(rf"\W*(?:{_NOUGHT}|{_GONE})?\W*$", re.IGNORECASE)
_ZERO_RE = re.compile(rf"\W*{_NOUGHT}(?:\W*$|(?=\s*[-–—|,(]\s*[a-z]))", re.IGNORECASE)  # not "0 - 3 Months - 4"
# What only a monitor's status field says so shortly
_ENDED_RE = re.compile(r"\W*(?:(?:deal|offer|listing|now|has)\s+)*(?:expired|ended|gone|finished|discontinued|out)\W*", re.IGNORECASE)
_AWAITED_RE = re.compile(r"\W*(?:not (?:yet )?(?:available|released|live)(?: yet)?|awaiting (?:stock|restock|delivery)(?:, (?:cannot|can't) be ordered\b[\w ]{0,20})?|(?:notify|email|e-mail) me\b[\w ]{0,40}|(?:notify|email|e-mail|alert) (?:me )?when\b[\w ]{0,40}|join (?:the )?wait(?:ing )?list)\W*", re.IGNORECASE)
_THERE_RE = re.compile(rf"[\s:*_-]*(?:restocked\b(?!\s+(?:soon|on|at|then|but|and)\b)|available(?!\s+(?:soon|from|on|in|to|later)\b)|available\s+(?:to|for|on)\s+(?:back\s?-?\s?|pre\s?-?\s?)?(?:orders?|buy|purchase|collect\w*|delivery)\b|(?:very\s+)?(?:low|limited|medium|high|few|live|buyable)\b|last\s+few|only\s+\d+\s+left|(?:yes|true|now)\b|[1-9]\d*\s*(?:of|/)\s*\d+|[{_GREEN}])", re.IGNORECASE)
_SIZE = r"(?:(?:uk|eu|us|size)\s*)?\d{1,2}(?:\.5|½)?|(?:\d?x{0,3})[sl]|m|\d+(?:\.\d+)?\s?(?:ml|gb|tb|cm|mm|kg|g|oz|l)|small|medium|large"
_OF_ONE_RE = re.compile(rf"\W*({_SIZE}|[^\W\d][^:|,\n]{{0,30}}?)(?:\s*[:–—]\s*|\s+-\s+|\s+)(\S[^:|,\n]{{0,40}})$", re.IGNORECASE)  # "UK 7 - sold out", "Leeds 🔴 none"
_SIZE_RE = re.compile(_SIZE, re.IGNORECASE)
_SIZE_LINE_RE = re.compile(rf"\W*(?!\d{{1,2}}:\d\d)(?:{_SIZE})(?:\s*[:–—|]|\s+-\s|\s+(?={_GONE}|[{_RED}{_GREEN}]))", re.IGNORECASE)
_LISTS_RE = re.compile(r"(?:(?:in[ -]?stock|available|stock|shop|store|variants?|by|per)\s+){0,2}(?:stock|sizes?|variants?|options?|availability|inventory|stores?|shops?)(?: (?:in[ -]stock|available|level|check|count|status|by (?:size|store|shop)))?", re.IGNORECASE)
_BUTTON_RE = re.compile(r"\b(?:atc|add|buy|cart|basket|checkout|restock(?:ed)?|back|yes)\b|£\s*\d|^\W*[1-9]", re.IGNORECASE)
_ORDER_RE = re.compile(r"(?:pre|back)\s?-?\s?orders?(?: (?:now|link|here|page))?", re.IGNORECASE)  # the name of a field
_NO_ORDER_RE = re.compile(rf"\W*(?:$|(?:not?|n|none|false|0|closed|ended|over|unavailable|n/?a|tbc|soon|coming|when|from)\b|{_GONE}|[{_RED}])", re.IGNORECASE)
_RELEASE_RE = re.compile(r"(?:(?:release|launch|street|dispatch|shipping|publication|on[ -]sale|drop|sale)(?: date| day| time)?|releas(?:es|ed|ing)|published|ships|out(?: on)?)", re.IGNORECASE)


# A shop that sells on without stock: Shopify's "Inventory policy: continue selling when out of stock", "Checkout: open"
_SELLS_ON_RE = re.compile(r"\b(?:continues?|keeps?|allows?)\s+(?:selling|over-?\s?selling|(?:back-?\s?)?orders?)\b|^\W*(?:checkout|ordering|orders?)\W{0,4}:\W*(?:open|live|enabled|working|yes)\b", re.IGNORECASE)
_ITS_SIZES_RE = re.compile(r"(?:still |now |also )?(?:available|in[ -]stock|left)(?: (?:sizes?|in|options?))?|sizes? (?:still )?(?:available|in[ -]stock|left)", re.IGNORECASE)  # "Still available: S, L, XL"
_ANYWHERE_RE = re.compile(r"\(?\b(?:(?:online|web)\s+)?(?:(?:and|or|nor|&)\s+)?(?:no\s+stock\s+)?(?:in|at)?\s*(?:all|any|every)\s+(?:\w+\s+)?(?:stores?|shops?|branch(?:es)?|sizes?|colou?rs?)\b\)?", re.IGNORECASE)  # "(all branches)", "in all sizes"
_NO_SHOP_RE = re.compile(r"\W*(?:no|zero|0)\s+(?:stores?|shops?|branch(?:es)?)\s+(?:hold|have|has|with|in)\s+(?:any\s+)?stock\W*", re.IGNORECASE)


def _is_nought(value: str) -> bool:
    """"0", "0 - notify me", but not "0 (online), 14 (in store)" or "No, only in store"."""
    m = _ZERO_RE.match(value)
    rest = _WHEN_RE.sub(" ", re.split(r"\b(?:next|due|expected|eta|restock\w*)\b", value[m.end():], maxsplit=1, flags=re.IGNORECASE)[0]) if m else ""
    return bool(m) and not re.search(r"[1-9]", rest) and not _MAYBE_RE.search(rest)


def _is_none(value: str) -> bool:
    value = value.strip()
    return len(value) <= 60 and bool(_NONE_VALUE_RE.match(value)) and bool(re.search(rf"\w|[{_RED}]", value)) and not re.search(rf"[{_GREEN}]", value)


_HEDGED = {"not", "never", "nearly", "almost", "but", "if", "was", "were", "had", "usually", "often"}


def _sizes(lines: list[str]) -> tuple[str, bool]:
    """A list of sizes or shops: the words by which it has none of any ("S: 0 | M: 0 | L: 0", or a line for each), and whether one of the sizes
    is there. What is not understood ("L: [ATC]", "XL" without a word) might be there, so the list says nothing."""
    gone, unclear, there, in_list = 0, False, False, False
    for line in lines:
        field = _FIELD_RE.match(line)
        name = " ".join(field[1].split()).strip(" *_").lower() if field else ""
        of_one = bool(field) and bool(_SIZE_RE.fullmatch(name))
        if of_one:
            parts = [f"{name}: {field[2]}"]
        elif field:
            in_list = bool(_LISTS_RE.fullmatch(name))
            parts = re.split(r"[|,]", field[2][:2000]) if in_list else []
        else:
            of_one = not in_list and (bool(_SIZE_LINE_RE.match(line)) or bool(_SIZE_RE.fullmatch(line.strip(" \t()[]*•-"))))
            parts = re.split(r"[|,]", line[:2000]) if in_list or of_one else []
        for part in map(str.strip, parts):
            if not re.search(rf"\w|[{_RED}{_GREEN}]", part) or _is_none(part):
                continue
            one = _OF_ONE_RE.match(part)
            if in_list and any(_is_none(part[m.end():]) and not _HEDGED & set(_WORD_RE.findall(part[:m.start()].lower())) for m in list(re.finditer(r"[\s:–—-]+", part))[:12]):  # "all other stores none"
                gone += 1
                continue
            if one and _is_none(one[2]) and (in_list or _SIZE_RE.fullmatch(one[1].strip())):
                gone += 1
                continue
            unclear = True
            if one and _SIZE_RE.fullmatch(one[1].strip()) and (_THERE_RE.match(one[2]) or _BUTTON_RE.search(one[2])):
                there = True
    return "none of any size or shop" if gone > 1 and not unclear else "", there


# ---- nothing to buy: what a sentence says

_SAYS_IT = {"title", "description", "note", "notes", "info", "message", "reason", "button", "details", "comment", "price", "current price", "retail price", "important", "ps", "nb", "heads up", "badge", "deal expired", "notice", "stock message", "stock note", "button text", "site message", "buy box", "buybox"}
_EDIT_RE = re.compile(r"^\W{0,6}(?:Description:\s*)?(?:edit(?:ed)?|update)(?:\s*\d{1,2}(?![:.]?\d))?(?:\s*\([^()\n]{1,20}\))?(?:\s*\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm)?)?\s*[:–—-]", re.IGNORECASE)
_AGAIN_RE = re.compile(r"\b(?:available again|back (?:in|on|up|again|now)|more (?:added|stock)|restocked|(?:in|live) again|working again|added more)\b", re.IGNORECASE)
_GONE_RE = re.compile(rf"\b{_GONE}(?!\w)", re.IGNORECASE)
_NOT_YET_THERE_RE = re.compile(rf"\b(?:(?:\w+n't|not)\s+(?:\w+\s+)?in[ -]stock\b|(?:coming|(?:back )?in[ -]stock)\s+soon\b|in[ -]stock{_LATER})", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_NUMBERS_RE = re.compile(r"£\s*\d+(?:[,.]\d+)*|\b\d{1,2}[:.]\d\d\b")  # prices and times
_MONEY_RE = re.compile(r"£\s*\d+(?:[,.]\d+)*")

# The words that may stand before it: that it is this very thing, and that it is so now
_ABOUT_IT = set("this it it's its these they they're they've item items product products listing page is are has have now all both everything currently temporarily already just completely totally "
                "fully officially properly sadly unfortunately sorry showing shown shows show as says saying looks like seems appears marked listed status stock online website site the a went gone "
                "update edit edited again and confirmed oh to be back restock restocks new pre preorder preorders order orders today morning afternoon evening our of edition allocation deal offer expired ended "
                "join waitlist we've set retired we we're dead restocked discontinued".split())
_EVERY_ONE_RE = re.compile(r"\b(?:every|all|both|any)\s+(?:the\s+)?(?:single\s+)?(?:sizes?|colou?rs?|options?|variants?|versions?|styles?)\b", re.IGNORECASE)
_LATER_TOO = {"will", "should", "expected", "due", "coming", "restocking"}  # "Expected back in stock Friday"
# And behind it. "Everywhere" is praise: "Sold out everywhere, grab it here"
_AS_IT_IS = set("now already again online today tonight atm currently sadly unfortunately sorry here completely fully right the moment at present this time temporarily guys folks "
                "all sizes and oos unavailable none left lads everyone everybody peeps people mate chaps".split())
_THANKS = {"thanks", "thank", "for", "votes", "according", "checked"}
_COLOURS = {"black", "white", "blue", "red", "green", "pink", "grey", "gray", "silver", "gold", "purple", "yellow", "orange", "cream", "brown", "navy", "beige", "rose", "clear"}
_AT_THAT_PRICE = {"was", "now", "rrp", "price", "retail", "at", "for", "from", "only", "online"}
_UNTIL = {"since", "as", "will", "won't", "back", "due", "expected", "restock", "restocking", "eta"}
_UNTIL_WHEN = {"further", "restock", "restocked", "next", "new", "spring", "summer", "autumn", "winter", "christmas", "later", "early", "late", "mid", "the", "end", "after"}  # not "until you add your postcode"
_TIMES = {"from", "at", "on", "in", "by", "the", "this", "next", "am", "pm", "soon", "week", "month", "year", "around", "about", "early", "late", "mid", "end", "of", "days", "weeks", "day", "morning", "evening", "until", "till"}
_FOR = {"now", "the", "today", "weeks", "months", "ages", "both", "all", "me"}
# Said of another time or another thing, right before it in a title, or taken for a word of the title in a sentence
_WAS = {"was", "were", "been", "had"}
_NOT_IT = _WAS | set("often usually normally always quickly fast frequently regularly constantly keeps keep goes go going gets get getting nearly almost previously formerly before last "
                     "first original next probably likely may might could can will would if when once until till while unless either never not most some many other others more which who that after "
                     "yesterday earlier initially originally expect soon instantly elsewhere everywhere one half only longer no thought think gonna about bound ignore believe surprised how why".split())
_NEGATED = set("not never no longer nearly almost previously was were been had thought think gonna about ignore believe surprised if before until like expected".split())  # wherever they stand in a title
_AFTER_A_WHILE_RE = re.compile(r"\W*(?:(?:after|within|in)\s+(?:just\s+|only\s+|under\s+|about\s+|less than\s+)?(?:\d+|a few|a couple of)?\s*(?:seconds?|secs?|minutes?|mins?|hours?)|at\s+(?:\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm)?))\W*", re.IGNORECASE)
# "Argos sold out, Currys has it": no words of a product's name, unless the link goes there
_SHOPS = set("aldi amazon ao argos asda boots bourne costco currys debenhams dunelm ebay ebuyer escentual flannels frasers halfords hamleys harrods hmv homebase ikea jadlam john lewis lidl littlewoods "
             "lookfantastic morrisons overclockers sainsbury's sainsburys screwfix selfridges shopto smyths superdrug tesco toolstation waitrose waterstones wayfair wayland whsmith wickes wilko zatu zavvi".split())
_WHAT_SELLS_OUT = {"tour", "tours", "show", "shows", "gig", "gigs", "concert", "concerts", "arena", "stadium", "crowd", "crowds", "run", "event", "events", "dates", "venue", "venues", "festival"}
# Another way to have it, in the same breath
_MAYBE_RE = re.compile(r"\b(?:found|spotted|local|shel(?:f|ves)|branch(?:es)?|works?|working|apps?|managed|postcode|refresh\w*|keep (?:trying|checking)|pops?|popping|loads|out (?:now|today)|(?:now |just |been )released|general release|"
                       r"releas(?:es|ed) (?:today|now)|via|through|[1-9]\d*\+? (?:more |still )?(?:left|available|in)|but(?!(?:\W+\w+){0,3}\W+restock)|however|though|although|still|instead|try|(?<!when )available(?!\s+(?:soon|again|from|on|later))|(?<!online and )(?<!online or )(?<!online & )in[- ]?stores?|(?:and|&|for|to|you can) collect(?:ion)?|others?|now live|"
                               r"live (?:now|at|on)|grab|(?:back-?)?orders?|buy|get\s+(?:it|them|yours|one)\s+(?:at|from|here|in|now|while)|(?:has|have|got)\s+(?:it|them|this|these|some|stock|plenty|loads|more))\b", re.IGNORECASE)
_BACK_RE = re.compile(r"\b(?:restocked|returned|back(?=\s+(?:in[ -]stock|on sale|live|online)\b)|(?<!went )(?<!go )(?<!gone )(?<!going )(?<!popped )back(?=\W*$|\s*[!,.;£()–—-]|\s+(?:in|on|now|again|at|up|online|for|and|with|today|this|available|live)\b))(?!\w)", re.IGNORECASE)
_NOT_BACK_RE = re.compile(r"\b(?:be|coming|comes?|when|once|until|till|if|not|never|soon|expected|due|will|going|gets?|got|send|money|cash|hopefully|may|might|should|could|way|to|last|the|\w+n't)\b(?:\W+[\w']+)?\W*$", re.IGNORECASE)
_BACK_LATER_RE = re.compile(rf"\W*(?:(?:in[ -]stock|on sale|online|again|live)\W*)?(?:soon|later|dates?|tbc|eta|orders?|(?:on|in|this|next|by|from|around)?\s*(?:the\s+)?(?:tomorrow|next|{_WEEKDAY}|{_MONTH}|(?:early|late|mid)\b|\d{{1,2}}(?:st|nd|rd|th)?(?: of)? {_MONTH}|\d{{1,2}}/\d|\d+ (?:days?|weeks?|hours?)))\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"[.!?](?=\s|$)|[;|•\n]")
_PART_RE = re.compile(r"[,()\[\]{}–—\u2600-\u27bf\U0001f300-\U0001faff]|\s-+\s|:\s")
_PRE_ORDER_RE = re.compile(r"\bpre-?\s?(?:orders?|ordered|sale)\b(?!\W{0,6}:\W*(?:no|false|0|❌|🔴))", re.IGNORECASE)
_ANY_RE = re.compile(rf"stock|sold|\boos\b|\bo/s\b|availab|coming soon|none (?:left|in)|\b(?:status|state|inventory|online|quantity|qty|remaining|gone|r[au]n out|purchasable|buyable|orderable|from sale|nothing left|no longer be|"
                     rf"pre-?orders|current|change|badge|event|sizes?|expired|ended|finished|awaiting|notify|e-?mail|waitlist|waiting list|dead|(?:units?|copies|items?|pieces) left)\b|[{_RED}]", re.IGNORECASE)


def _shops_of(text: str) -> list[str]:
    return [host.replace("-", "") for u in _LINK_RE.findall(text)[:20] if (host := host_of(u).removeprefix("www."))]


def _of_this_shop(name: str, hosts: list[str]) -> bool:
    """"Sold out at Argos" under a link to Argos, or with no link at all."""
    words = _WORD_RE.findall(name.lower())
    return bool(words) and (not hosts or any(host.startswith(("".join(words[:2]), words[0])) for host in hosts))


def _is_back(said: str) -> bool:
    """"... just restocked", "... and back again", but not "back in stock soon" or "not coming back"."""
    return any(not _NOT_BACK_RE.search(said[max(0, m.start() - 40):m.start()]) and not _BACK_LATER_RE.match(said, m.end()) for m in _BACK_RE.finditer(said))


def _is_there_again(line: str) -> bool:
    """"10:41 live again" under "10:03 sold out", but not "email me when it is available again"."""
    return _FIELD_RE.match(line) is None and any(m[0].lower().endswith("again") and not _NOT_BACK_RE.search(line[max(0, m.start() - 40):m.start()]) and not _BACK_LATER_RE.match(line, m.end())
                                                 for m in _AGAIN_RE.finditer(line))


def _part_of_the_name(words: set[str], sides: list[set[str]]) -> bool:
    """"Digital is sold out" under "PS5 Disc / Digital" speaks of one of the two."""
    return bool(words) and len(sides) > 1 and any(words <= side for side in sides)


def _named_before(whole: str, *, first: bool) -> bool:
    """In the line that names the product every word would pass for its name, so there "sold out" must follow the name itself ("Elite Trainer Box
    sold out") or stand alone ("... £45 @ Amazon (sold out)"), not "(Smyths OOS)", "- size M sold out" or "£45 no longer sold out"."""
    *earlier, own = re.split(rf"{_MONEY_RE.pattern}|[|;•,()\[\]{{}}–—\u2600-\u27bf\U0001f300-\U0001faff]|\s-+\s|[.!?](?=\s)", whole)
    words = _WORD_RE.findall(own.lower())
    if first and not any(_WORD_RE.search(part.lower()) for part in earlier):
        return _NEGATED.isdisjoint(words)
    return all(w in _ABOUT_IT for w in words) and not {"online", "website", "new"} & set(words)


def _means_it(line: str, start: int, end: int, *, ours: set[str], hosts: list[str], title: bool = False, typed: bool = False, later: bool = False, in_shops: bool = False,
              sides: list[set[str]] = [], names_it: bool = False) -> bool:
    """The words found there say it of this product and of now. ``in_shops``: the post speaks of the shops too, so that "sold out online" is not all.
    ``sides``: the words of each thing, when the name is of several. ``names_it``: this line is the one that gives the product its name."""
    whole = line[max(0, start - 400):start]
    before = _EVERY_ONE_RE.sub("all", _SENTENCE_RE.split(whole)[-1])
    behind = _SENTENCE_RE.split(line[end:end + 160])
    behind[0] = _ANYWHERE_RE.sub(" ", behind[0], count=1) if _ANYWHERE_RE.match(behind[0].lstrip()) else behind[0]
    first, *others = _PART_RE.split(behind[0], maxsplit=1)
    if re.match(r"[\s*_]*:", line[end:end + 6]) and not all(w in ours and not _SIZE_RE.fullmatch(w) or w in _ABOUT_IT for w in _WORD_RE.findall(behind[0].lower())):
        return False  # "Just sold out: M"
    if title and line[max(0, start - 1):start] in ('"', "“", "'", "‘"):
        return False  # a shirt that says "Out of Stock"
    words = _WORD_RE.findall(_NUMBERS_RE.sub(" ", first).lower())
    if re.match(r"[^.!;|\n,\u2600-\u27bf\U0001f300-\U0001faff]{0,30}\?", line[end:end + 40]) or any(w.endswith("n't") for w in _WORD_RE.findall((before if names_it else _PART_RE.split(before)[-1]).lower())):
        return False  # "Is it OOS already?", "still hasn't sold out"
    if (title or names_it) and not _named_before(whole, first=start <= 400):
        return False
    both = words[:3] in (["online", "and", "in"], ["online", "or", "in"]) and words[-1] in ("store", "stores", "shops", "branches")  # "out of stock online and in all stores"
    if names_it and not all(w in _ABOUT_IT or w in _AS_IT_IS or w in _TIMES or w in _THANKS or w[0].isdigit() or re.fullmatch(rf"{_WEEKDAY}|{_MONTH}|tomorrow", w) for w in _WORD_RE.findall(" ".join((*others, *behind[1:])).lower())):
        return False  # "shows OOS, add it anyway"
    if in_shops and not both and "online" in _WORD_RE.findall(f"{_PART_RE.split(before)[-1]} {line[start:end]} {' '.join(words[:3])}".lower()):
        return False
    if title:
        if not _WORD_RE.search(before.lower()) and line[start:end].lower() in ("unavailable", "not available"):
            return False  # the name of a record
        if any(w in _NOT_IT for w in _WORD_RE.findall(_PART_RE.split(before)[-1].lower())[-2:]) or not _IN_TITLES_RE.fullmatch(line[start:end]) or "online" in words:
            return False
    else:
        *earlier, own = (_WORD_RE.findall(part) for part in _PART_RE.split(_NUMBERS_RE.sub(" ", before).lower()))
        if not all(w in _ABOUT_IT or w in ours or later and w in _LATER_TOO for w in own) or own and _COLOURS & set(own) and not set(own) - _COLOURS - _ABOUT_IT:
            return False  # ("Black is sold out" speaks of one colour of several)
        its = set(own) - _ABOUT_IT
        if its and all(_SIZE_RE.fullmatch(w) or w in ("uk", "eu", "us", "size", "sizes") for w in its):
            return False  # "XL sold out" under "Hoodie S M L XL"
        if _part_of_the_name(its, sides) or names_it and _MONEY_RE.search("|".join(_PART_RE.split(before)[:-1])) and not its <= {w for part in earlier for w in part}:
            return False  # "Elite Trainer Box £50 at Argos, bundle sold out"
        if later and own[-1:] in (["update"], ["edit"]):
            return False
        now = not {"now", "completely", "totally"}.isdisjoint(own) or words[:1] in (["now"], ["already"], ["again"]) or words[-1:] == ["ago"]  # "Was £25 at Boots, sold out now"
        if any(w in _NOT_IT - _WAS - {"that"} or w in _SHOPS and w not in ours if now else w not in _ABOUT_IT and w not in ours for part in earlier for w in part):
            return False
    price = _MONEY_RE.search(behind[0])
    if price and _WORD_RE.search(before.lower()) and not _AT_THAT_PRICE.issuperset(_WORD_RE.findall(behind[0][:price.start()].lower())):
        return False  # "Black sold out, white £50"
    if _MAYBE_RE.search(" ".join((first, *others, *behind[1:2]))) or _is_back(line[end:end + 400]):
        return False
    if later:  # "Won't be in stock for long" is praise, and "not in stock at Amazon" speaks of Amazon
        if words[:1] in (["at"], ["on"], ["from"], ["to"]) and len(words) <= 4 and words[1:2] and not (words[1][0].isdigit() or words[1] in {"the", "present", "this"}) and not _WHEN_RE.search(first):
            return words[-1] in {"website", "site", "app", "web"} or _of_this_shop(" ".join(words[1:]), hosts)
        return all(w in _AS_IT_IS or w in _TIMES or w in ("yet", "cannot", "be", "ordered", "bought") or w[0].isdigit() or re.fullmatch(rf"{_WEEKDAY}|{_MONTH}|tomorrow", w) for w in words)
    if _AFTER_A_WHILE_RE.fullmatch(behind[0]) and not {"now", "has", "gone", "went", "edit", "update", "restocked"}.isdisjoint(_WORD_RE.findall(before.lower())):
        return True  # "Went out of stock at 14:32"
    if both:
        words = [w for w in words if w not in ("and", "or", "in", "all", "any", "store", "stores", "shops", "branches")]
    while words and words[0] in _AS_IT_IS:
        if words[0] == "at" and words[1:2] not in (["the"], ["present"], ["this"]):
            break
        words.pop(0)
    if words[:1] in (["until"], ["till"]):
        return words[1:2] == [] or words[1] in _UNTIL_WHEN or bool(_WHEN_RE.search(first)) or bool(re.fullmatch(_MONTH, words[1]))
    if not words or words[0] in _UNTIL or words[0] == "for" and words[1:2] and words[1] in _FOR or words[-1] == "ago" or words[:2] in (["on", "this"], ["of", "this"], ["of", "these"]):
        return True
    if words[0] in ("at", "on", "from") and len(words) <= 5:
        return words[-1] in {"website", "site", "app", "web"} or _of_this_shop(" ".join(words[1:]), hosts)
    # "SOLD OUT Pokemon Elite Trainer Box", but not "The Sold Out Tour"
    return not typed and not _WORD_RE.search(line[:start].lower()) and all(w in ours for w in words) and words[0] not in _WHAT_SELLS_OUT | {"in", "alert", "alerts"}


_IN_SHOPS_RE = re.compile(r"\bin[- ]?stores?\b|\bin\s+(?:[\w']+\s+){1,2}(?:stores?|branch(?:es)?|shops?)\b|\bshel(?:f|ves)\b|\b(?:found|spotted|seen|picked up|got|bought|grabbed)\b[^.\n£]{0,40}\b(?:in|at)\s|" + rf"\bin\s+(?:{'|'.join(_SHOPS)})\b", re.IGNORECASE)
_IN_TITLES_RE = re.compile(r"out[ -]?of[ -]?stock|sold[ -]?out|oos|no longer available|(?:(?:currently|temporarily) )?unavailable|not (?:currently )?available|coming soon|(?:back )?in[ -]?stock soon|not in[ -]stock", re.IGNORECASE)
_WORKS_RE = re.compile(r"\b(?:vinyl|lps?|cds?|cassette|hardbacks?|hardcovers?|paperbacks?|books?|novels?|blu-?\s?rays?|dvds?|4k|steelbooks?|albums?|singles?)\b", re.IGNORECASE)  # "Sold Out", "It's All Gone" and "Coming Soon" are names of such
_EMBED_RE = re.compile(r"^\[Embed \d+\]$", re.MULTILINE)


def _first_product(text: str) -> str:
    """Without the later embeds that have a title of their own: the post is priced by its first."""
    head, *embeds = _EMBED_RE.split(text)
    named = [n for n, part in enumerate(embeds) if part.startswith("Title:") or "\nTitle:" in part]
    return "\n".join([head, *(part for n, part in enumerate(embeds) if n not in named[1:])])


def _own_shops(text: str, lines: list[str], typed: bool) -> list[str]:
    """The shop the post is about: a link "Amazon: [sold out](...)" under a page of Argos does not make it Amazon's. ["?"] when it links to several."""
    pages = [line[4:] for line in text.splitlines() if line.startswith("URL:")]
    hosts = list(dict.fromkeys(_shops_of("\n".join(pages) if pages and not typed else text)))
    return hosts if len(hosts) < 2 else ["?"]


def _name_words(text: str, lines: list[str], hosts: list[str]) -> tuple[set[str], list[set[str]], str]:
    """The words of the product's name (of the title, or of the first line with a price or a link), those of each thing when it names several ("Disc / Digital"),
    and that line."""
    titles = [line for line in lines if line.startswith("Title:")]
    written = [line for line in lines if _WORD_RE.search(line.lower())]
    beside = {line for line in _lines("\n".join(line for line in text.splitlines() if _LINK_RE.search(line))) if _WORD_RE.search(line.lower())}
    named = titles or [line for line in written if (_MONEY_RE.search(line) or line in beside) and re.search(r"[a-z]{2}", _MONEY_RE.sub(" ", line.lower()))][:1] or written[:1]  # "sold out already lads" above it is chatter
    words = {w for line in named for w in _WORD_RE.findall(_MONEY_RE.sub(" ", line.lower()))} - _NOT_IT
    sides = [set(_WORD_RE.findall(side)) for side in re.split(rf"[/&+|,]|\band\b|\bor\b|{_MONEY_RE.pattern}", _GONE_RE.sub(" ", named[0].lower()))] if named else []
    sides = [side for side in sides if side - _ABOUT_IT - _SHOPS - _NOT_IT - {"title", "at", "in", "from", "for", "with", "on"}]
    return words - {w for w in words & _SHOPS if not _of_this_shop(w, hosts)} | {w for w in _SHOPS if hosts and _of_this_shop(w, hosts)}, [side for side in sides if side], "" if titles else "".join(named)


def _elsewhere(line: str) -> bool:
    """The line speaks of a shop somebody can walk into, or has a green sign, so that "Online: ❌" is not all: "Location: Tesco Extra", "Note: in store only"."""
    field = _FIELD_RE.match(line)
    name = field[1].strip(" *_") if field else ""
    return bool(re.search(rf"[{_GREEN}]", line) or _PLACE_RE.fullmatch(name) or not _SHOPS_RE.fullmatch(name) and _IN_SHOPS_RE.search(line))


def _field_there(line: str) -> bool:
    """A monitor's own field that says it can be had: "Status: In stock", "Stock: 12"."""
    field = _FIELD_RE.match(line)
    name = " ".join(field[1].split()).strip(" *_").lower() if field else ""
    return bool(name) and name not in ("update", "event", "change") and bool(_STATUS_RE.fullmatch(name)) and bool(_says_there(line) or _THERE_RE.match(field[2]))


_SPEAKS_RE = re.compile(r"\b(?:back|left|there|has|have|got|still|again|available|stock|found|live|more|works?|working|can|longer|not|sold|gone|loads|some)\b|n't\b|£", re.IGNORECASE)


_BARELY_RE = re.compile(r"\W*(?:(?:it's|its|it|is|has|all|now|this|deal|offer|sadly|a{1,9}nd|they're|been)\s+){0,4}(?:gone|expired|ended|finished|dead|over)(?:\s+(?:now|already|again|folks|guys|lads|all|sorry)){0,2}\W*", re.IGNORECASE)  # "EDIT: gone"
_EXPIRED_RE = re.compile(r"\W*[\[(](?:expired|ended)[\])]|.*[\[(](?:expired|ended)[\])]\W*$", re.IGNORECASE)


def _last_edit(lines: list[str], text: str) -> str | None:
    """What the last "EDIT: ..." that speaks of stock says: the words by which it is gone, "" when it is there, None without one, or when it is not understood."""
    edits = [(n, m.end()) for n, line in enumerate(lines) if (m := _EDIT_RE.match(line))]
    if not edits:
        return None
    hosts = _own_shops(text, lines, "[Embed 1]" not in text)
    ours, sides, _ = _name_words(text, lines, hosts)
    for n, start in reversed(edits):
        said = lines[n][start:]
        if _says_there(said) or (_AGAIN_RE.search(said) or _is_back(said)) and not _NOT_YET_THERE_RE.search(said):
            return ""
        shortly = _PART_RE.split(_SENTENCE_RE.split(said.strip())[0])[0]  # "and it's gone. Thanks for the votes"
        rest = said.strip()[len(shortly):]
        barely = _BARELY_RE.fullmatch(shortly) if not _MAYBE_RE.search(rest) and not _is_back(rest) and not _MONEY_RE.search(rest) else None
        for m in [barely] if barely else _GONE_RE.finditer(said):
            if barely or _means_it(said, m.start(), m.end(), ours=ours, hosts=hosts, sides=sides):
                since = any(_is_back(line) or _FIELD_RE.match(line) is None and _AGAIN_RE.search(line) for line in lines[n + 1:])  # "Back in stock now" below it
                return "" if since or any(map(_field_there, lines)) else m[0]  # a field says how it is, whatever the edit says
        if _SPEAKS_RE.search(said):
            return None
    return None


def _verdict(text: str) -> tuple[str, str, bool]:
    """The words by which nobody can buy it; those by which there is none yet; and whether it is announced ("Coming soon")."""
    nothing = "", "", False
    if not _ANY_RE.search(text or ""):
        return nothing
    lines = _lines(text)
    if (edited := _last_edit(lines, text)) is not None:
        return edited, "", False
    if any(map(_says_there, lines)):
        return nothing
    typed, text = "[Embed 1]" not in text, _first_product(text)
    if any(map(_SELLS_ON_RE.search, lines)):
        return nothing
    options, lines = _OPTION_RE.findall(text), [line for line in _lines(text) if not _EDIT_RE.match(line)]
    if options:
        return ("OOS" if all(_GONE_RE.fullmatch(o.strip()) for o in options) else ""), "", False
    hosts = _own_shops(text, lines, typed)
    if typed and hosts == ["?"]:  # "Amazon <link> - sold out", "Argos <link>": what stands beside a link is said of that shop
        beside = set(_lines("\n".join(line for line in text.splitlines() if _LINK_RE.search(line))))
        lines = [line for line in lines if line not in beside]
    ours, sides, called = _name_words(text, lines, hosts)
    priced = [line for line in lines if _MONEY_RE.search(line) and not re.match(r"\W*(?:was|rrp|old price|retail)\b", line, re.IGNORECASE)]
    in_shops, a_work = any(_IN_SHOPS_RE.search(line) for line in lines), bool(_WORKS_RE.search(text))
    gone = not_yet = ""
    pre_order = soon = False
    said = len(lines)  # the line of the sentence that says so, when no field does
    ways: dict[str, bool | None] = {}  # online, in the shops: whether it can be had there, None when that is not clear
    for n, line in enumerate(lines):
        field = _FIELD_RE.match(line)
        name, value = (" ".join(field[1].split()).strip(" *_").lower(), field[2]) if field else ("", line)
        if _NOBODY_CAN_RE.fullmatch(name):
            if re.match(rf"\W*(?:no?|false|0|none)\b|\W*[{_RED}]", value, re.IGNORECASE):
                return nothing
            gone = gone or (f"{name}: {value.strip()}"[:80] if re.match(rf"\W*(?:y|yes|true|1)\b|\W*[{_GREEN}]", value, re.IGNORECASE) else "")
        if _ITS_SIZES_RE.fullmatch(name) and any(_SIZE_RE.fullmatch(part.strip()) and part.strip() != "0" for part in re.split(r"[,|/]", value[:300])):
            return nothing
        if _ORDER_RE.fullmatch(name) and not _NO_ORDER_RE.match(value):
            return nothing
        pre_order = pre_order or bool(_PRE_ORDER_RE.search(line)) or bool(_RELEASE_RE.fullmatch(name)) and bool(_WHEN_RE.search(value) or re.search(rf"\b{_MONTH}\b", value, re.IGNORECASE)) and not _is_past(value)
        for way in (_ONLINE_RE, _SHOPS_RE):
            if way.fullmatch(name):
                there = False if _is_none(_ANYWHERE_RE.sub(" ", value[:200])) or _NO_SHOP_RE.fullmatch(value) or _sizes([f"stores: {value}"])[0] or re.fullmatch(r"\W*[^\W\d][\w ]{0,30}\s\W*none\W*", value, re.IGNORECASE) else True if _THERE_RE.match(value) or re.search(r"[1-9]", value) and not re.match(rf"\W*{_NOUGHT}\b", value, re.IGNORECASE) else None
                if there is None and "stores" in name and re.search(r"[a-z]{3}", value, re.IGNORECASE) and not _GONE_RE.search(value):
                    there = True  # "Stores: Leeds, York"
                ways[way.pattern] = ways.get(way.pattern) or there
        if status := bool(name) and bool(_STATUS_RE.fullmatch(name) or _CAN_RE.fullmatch(name)):
            if _THERE_RE.match(value):
                return nothing
            if name.endswith(("status", "state", "stock", "availability", "level")) and (_ENDED_RE.fullmatch(value) or _AWAITED_RE.fullmatch(value)):
                gone, not_yet = gone or value.strip() if _ENDED_RE.fullmatch(value) else gone, not_yet or value.strip()
                continue
            if re.fullmatch(r"\W*o/s\W*", value, re.IGNORECASE) and not name.endswith(("size", "sizes")):
                gone = gone or value.strip()  # (as a size it is "one size")
            if (_COUNTS_RE.search(name) or _CAN_RE.fullmatch(name)) and _is_nought(value) or name not in ("type", "event", "update", "change") and not _ONLINE_RE.fullmatch(name) and _is_none(value) and not re.search(r"\w", value):
                not_yet = not_yet or f"{name}: {value.strip()}"[:80]
                continue
        elif _OTHER_SELLERS_RE.fullmatch(name) and re.search(r"[1-9]", value):
            return nothing  # "Buy Box: £49.99"
        elif name and name not in _SAYS_IT:
            value = line  # "Argos: sold out", "Click and collect: unavailable": the name is what it is said of
        if typed and line in priced and len(priced) > 1 or name == "title" and a_work and not re.match(r"\W*[\[(](?:sold[ -]?out|out of stock|oos)[\])]", value, re.IGNORECASE) or name in _SAYS_IT and re.fullmatch(r"\W*(?:not available|unavailable)\W*", value, re.IGNORECASE):
            continue  # one of several things in a list; a record called "Sold Out"; a price the monitor did not find
        if name == "title" and not a_work and _EXPIRED_RE.match(value):
            gone, said = gone or "expired", n
        if name in ("", "description", "note") and not a_work and (typed or name) and _BARELY_RE.fullmatch(value):
            gone, said = gone or value.strip(), n
        about = {"title": name == "title", "ours": ours, "hosts": hosts, "typed": typed, "sides": sides, "names_it": typed and line == called}
        for m in _GONE_RE.finditer(value):
            if not gone and not (status and _ONLINE_RE.fullmatch(name)) and _means_it(value, m.start(), m.end(), in_shops=in_shops, **about):
                gone, said = m[0], len(lines) if status else n
        for m in _NOT_YET_THERE_RE.finditer(value):
            if (not not_yet or not soon) and _means_it(value, m.start(), m.end(), later=True, **about):
                not_yet, soon = not_yet or m[0], soon or m[0].lower() == "coming soon"
    sizes, one_there = _sizes(lines)
    if any(ways.values()) or one_there or any(_is_back(line) or _is_there_again(line) for line in lines[said + 1:]):
        return nothing
    if not gone and ways and not any(map(_elsewhere, lines)) and None not in ways.values() and (len(ways) == 2 or _ONLINE_RE.pattern in ways and any(re.match(r"\W*(?:online|website)\b", line, re.IGNORECASE) for line in lines)):
        gone = "nowhere: " + " or ".join(["online"] * (_ONLINE_RE.pattern in ways) + ["in the shops"] * (_SHOPS_RE.pattern in ways))
    # A pre-order has no stock yet, and can be had
    return gone, "" if pre_order else not_yet or sizes, soon and not gone and not pre_order


def none_left(text: str) -> str:
    """The words by which the post itself says that there is nothing to buy just now, or ""."""
    gone, not_yet, _ = _verdict(text)
    return gone or not_yet


def announced(text: str) -> bool:
    """Nothing to buy yet because it is still to come out ("Coming soon"), whatever its stock says; not something that sold out."""
    return _verdict(text)[2]


def says_none_left(text: str) -> bool:
    """The post itself says that there is nothing to buy just now."""
    return bool(none_left(text))


_COMES_RE = re.compile(
    r"\b(?:back|in[ -]stock|restock(?:s|ing)?|(?:stock|shipment|(?:next|new|stock) delivery|drop)(?: is| are)? (?:due|expected|lands?|arriv\w+)|more stock|(?:next|new) (?:delivery|drop|stock|batch|shipment|wave)|(?:drop|launch)(?=\W+(?:date|time|day)\b)|eta|coming|available|expected|due|returns|returning|drops|dropping|launches|launching|"
    r"(?:goes|go|going) live|live again|on sale|releases|releasing|release)\b((?:[\s,:*_-]+(?:in|stock|on|at|from|the|is|are|again|due|expected|arriving|landing|coming|back|live|sale|online|around|approx|approximately|about|by|this|date|day|time|"
    r"eta|to|be|week|early|late|mid|soon|of|for|next|every|monday|tuesday|wednesday|thursday|friday|saturday|sunday))*?)[\s,:*_-]*$", re.IGNORECASE)
_NOT_COMING_RE = re.compile(r"\b(?:not|never|was|were|went|had|been|free|delivery|dispatch\w*|ship\w*|last|since|sold|\w+n't)\b(?:\W+\w+){0,2}\W*$", re.IGNORECASE)


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_BY_NUMBER_RE = re.compile(r"\b(?:(?P<y>(?:19|20)\d\d)-(?P<m>\d\d)-(?P<d>\d\d)|(?P<d2>\d{1,2})[/.](?P<m2>\d{1,2})(?:[/.](?P<y2>(?:20)?\d\d))?)\b")


def _is_past(words: str) -> bool:
    """"12 March 2025", "03/11/2025", and just after Christmas also "26 December". Without a year a day is taken for the nearest of that name:
    "3 November" said in December was last month, "5 January" is next week. A weekday or an hour is still to come."""
    today = date.today()
    if m := _BY_NUMBER_RE.search(words):
        year, month, day = m["y"] or m["y2"], int(m["m"] or m["m2"]), int(m["d"] or m["d2"])
        year = int(year) + (2000 if len(year) == 2 else 0) if year else 0
    else:
        named, whole_year = re.search(rf"\b{_MONTH}\b", words, re.IGNORECASE), re.search(r"\b(?:19|20)\d\d\b", words)
        year, number = int(whole_year[0]) if whole_year else 0, re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b(?![:.]?\d|\s?[ap]m)", words)
        if not named:
            return bool(year) and year < today.year
        month, day = _MONTHS.index(named[0][:3].lower()) + 1, int(number[1]) if number else 31
    if year:
        return (year, month, day) < (today.year, today.month, today.day)
    ahead = ((month - today.month) * 30.4 + day - today.day) % 365
    return ahead > 200


# What may stand before the words of coming: "The next delivery is due Friday", not "Trade in available from 1 January" or "Price drop Friday"
_OF_ITS_COMING = _ABOUT_IT | set("next more stock delivery shipment batch drop will should due expected but until till now sold out gone currently we i think said they'll it'll we'll due in some when hopefully expect "
                                 "date time day wave first second third next coming of for on at by from eta back again live no not left none and".split())


def comes_back(text: str) -> str:
    """When a post with nothing to buy says that there will be, in its own words: "Back in stock Friday 10am". "" when it names no time, or
    one that is about something else: "Went live at 9am", "Free returns within 30 days"."""
    lines = _lines(text := text or "")
    ours, sides, _ = _name_words(text, lines, _own_shops(text, lines, "[Embed 1]" not in text))
    known = _OF_ITS_COMING | (ours - {"collection"} if len(sides) < 2 else set())  # ("Collection available within 2 hours")
    for line in lines:
        field = _FIELD_RE.match(line)
        name = " ".join(field[1].split()).strip(" *_").lower() if field and not re.search(r"\d$", field[1]) else ""
        if name == "title":
            continue
        whole = f"{field[1].strip(' *_')}: {field[2]}" if name and name not in _SAYS_IT and not _STATUS_RE.fullmatch(name) else field[2] if name else line
        for part in _SENTENCE_RE.split(_MONEY_RE.sub(" ", whole[:2000])):
            for when in list(_WHEN_RE.finditer(part))[:4]:
                said = _COMES_RE.search(part[max(0, when.start() - 90):when.start()])
                if said is None or _is_past(part[when.start():when.end() + 6]) or part[when.start():when.end()] == "24/7":
                    continue
                if not all(w in known or w[0].isdigit() for w in _WORD_RE.findall(_PART_RE.split(part[:max(0, when.start() - 90) + said.start()])[-1].lower())):
                    continue  # it is the film, the trade-in or the black one that comes
                if _NOT_COMING_RE.search(part[:max(0, when.start() - 90) + said.start()]) or re.match(r"restock|release", said[0], re.IGNORECASE) and re.fullmatch(r"[\d:.\s]+(?:[ap]m)?", when[0], re.IGNORECASE):
                    continue  # ("Restock 14:32" is when it was seen)
                return " ".join(part.split()).strip(" -–—,*_")[:120]
    return ""
