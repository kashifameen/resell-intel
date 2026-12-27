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

from app.services.safe_web import host_of

# One monitor lists every option of a listing, each with its basket links or "OOS"
_OPTION_RE = re.compile(r'^"[^\n]*?" \[\d+\]: *(.*)$', re.MULTILINE)


def is_sold_out(text: str) -> bool:
    """The post itself says that every option is out of stock: a page just added, or a shop's old listing."""
    options = _OPTION_RE.findall(text or "")
    return bool(options) and all(o.strip().upper() == "OOS" for o in options)


# ---- lines

# "UK In Stock Monitor" is who posts it, and "Old status: In stock", "Stock yesterday: 40" and "In stock at: 09:02" tell of before
_NOT_THE_POST_RE = re.compile(r"^(?:Footer|Author|URL):|^\W{0,6}(?:(?:old|previous|prior|last)\s[\w ]{1,20}|(?:stock|status)\s(?:yesterday|before|earlier)|(?:in|out of) stock (?:at|since))\W{0,6}:", re.IGNORECASE)
_LINK_RE = re.compile(r"https?://\S+")
_SCHEMA_RE = re.compile(r"https?://schema\.org/(?=[A-Z])")  # "https://schema.org/SoldOut" is the word shops give to search engines
_NO_WORDS_RE = re.compile(r"https?://\S+|~~[^~\n]{0,200}~~|@everyone\b|@here\b|<(?:a?:\w{1,40}|@[!&]?|#):?\d{1,25}>|\((?:was|previously|before):?\s[^()\n£]{1,30}\)",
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
                         r"\b(?:available now|now available|on general sale now|now on general sale)\b|^\W*stock(?: level)?\W{0,3}:\W*(?=[1-9])(?!\d+\s?(?:ml|gb|tb|cm|mm|kg|oz)\b)|" + r'^"[^\n]*" \[\d+\]: *\[', re.IGNORECASE)
_NOT_YET_RE = re.compile(r"\b(?:not|no longer|never|none|nothing|cannot|can'?t|isn'?t|won'?t|when|once|if|until|will|expected|due)\b|\b(?:was|were|had)\s+(?:back\s+)?(?:\d+\+?\s+)?$", re.IGNORECASE)
_NO = r"no(?!\s+(?!longer|more|stock)\w)"  # "In stock: No", but not "In stock - no limit"
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may(?=\W*(?:$|\||\d))|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_LATER = rf"[\s:]*(?:tomorrow|next\s+(?:week|month|year)|within\s+\d+\s+(?:working\s+)?(?:days?|weeks?)|(?:(?:on|this|next)\s+)?{_WEEKDAY})\b"  # not "next day delivery"
_NOT_NOW_RE = re.compile(rf"^{_LATER}|^\W*(?:out of stock|not in stock|soon|yesterday|{_NO}|none|false|0|from\s+(?!£)|on\s+\d|(?:\d{{1,2}}(?:st|nd|rd|th)?\s+)?{_MONTH}|monitor|alerts?|for\s+\d+\s+min\w*|ended|over|disabled|removed|greyed)\b|"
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
                        r"state|inventory|in[ -]?stock|type|sizes?|online|website|event|change|current|update|(?:quantity|qty)(?: available)?|remaining|badge|label)", re.IGNORECASE)
_COUNTS_RE = re.compile(r"stock|inventory|availab|quantity|qty|remaining", re.IGNORECASE)  # of those, the ones that count what is there
_CAN_RE = re.compile(r"purchasable|buyable|orderable|add to (?:cart|basket|bag|trolley)", re.IGNORECASE)
_NOBODY_CAN_RE = re.compile(r"(?:sold[ -]?out|out[ -]?of[ -]?stock|oos)", re.IGNORECASE)  # as the name of a field: "out_of_stock: true"
_ONLINE_RE, _SHOPS_RE = re.compile(r"online|(?:home )?delivery", re.IGNORECASE), re.compile(r"(?:in )?stores?(?: with stock| stock)?|in[ -]stores?|click (?:&|and) collect|collection|c&c", re.IGNORECASE)
_RED, _GREEN = "❌🔴✖✗🚫⛔🟥", "✅🟢✔🟩"
_GONE = (r"(?:out[ -]?of[ -]?stock|outta stock|sold[ -]?out|oos|o/s|no longer (?:in stock|available(?: (?:to (?:order|buy|purchase)|for (?:pre-?order|sale|purchase)))?)|(?:(?:currently|temporarily) )?unavailable|not (?:currently )?available(?: to (?:order|buy))?|not stocked|zero stock|stock (?:depleted|exhausted)|nothing left|all (?:sold(?! out)|gone)|"
         r"no stock(?: (?:left|available|found|remaining|online))?|none (?:left|available|in stock)|r[au]n out|can no longer be (?:ordered|bought)|(?:been )?(?:withdrawn|removed) from sale|pre-?orders (?:are |have )?(?:now )?closed)")
_NOUGHT = r"(?:(?:0|zero|nil)(?:\s*(?:units?|items?|pcs|left|available|remaining|in stock)|\s*(?:of|/)\s*\d+)?|no|none|false|empty)"
_NONE_VALUE_RE = re.compile(rf"\W*(?:{_NOUGHT}|{_GONE})?\W*$", re.IGNORECASE)
_ZERO_RE = re.compile(rf"\W*{_NOUGHT}(?:\W*$|\s*[-–—|,(]\s*[a-z])", re.IGNORECASE)  # not "0 - 3 Months - 4"
_THERE_RE = re.compile(rf"[\s:*_-]*(?:available(?!\s+(?:soon|from|on|in|to|later)\b)|(?:very\s+)?(?:low|limited|medium|high|few|live|buyable)\b|last\s+few|only\s+\d+\s+left|(?:yes|true|now)\b|[1-9]\d*\s*(?:of|/)\s*\d+|[{_GREEN}])", re.IGNORECASE)
_SIZE = r"(?:(?:uk|eu|us|size)\s*)?\d{1,2}(?:\.5|½)?|(?:\d?x{0,3})[sl]|m|\d+(?:\.\d+)?\s?(?:ml|gb|tb|cm|mm|kg|g|oz|l)|small|medium|large"
_OF_ONE_RE = re.compile(rf"\W*({_SIZE}|[^\W\d][^:|,\n]{{0,30}}?)(?:\s*[:–—]\s*|\s+-\s+|\s+)(\S[^:|,\n]{{0,40}})$", re.IGNORECASE)  # "UK 7 - sold out", "Leeds 🔴 none"
_SIZE_RE = re.compile(_SIZE, re.IGNORECASE)


def _is_none(value: str) -> bool:
    value = value.strip()
    return len(value) <= 60 and bool(_NONE_VALUE_RE.match(value)) and bool(re.search(rf"\w|[{_RED}]", value)) and not re.search(rf"[{_GREEN}]", value)


def _each_is_gone(lines: list[str]) -> str:
    """A list of sizes or shops that has none of any: "S: 0 | M: 0 | L: 0", or a line for each."""
    gone, in_list = 0, False
    for line in lines:
        field = _FIELD_RE.match(line)
        name = " ".join(field[1].split()).lower() if field else ""
        if field and not _SIZE_RE.fullmatch(name):
            in_list = bool(_STATUS_RE.fullmatch(name) or _SHOPS_RE.fullmatch(name))
            line = field[2]
        elif field:
            line = f"{name}: {field[2]}"
        for part in re.split(r"[|,]", line[:2000]) if in_list or field and _SIZE_RE.fullmatch(name) or _SIZE_RE.match(line.strip()) else ():
            one = _OF_ONE_RE.match(part.strip())
            if one is None:
                continue
            if _is_none(one[2]) and (in_list or _SIZE_RE.fullmatch(one[1].strip())):
                gone += 1
            elif _THERE_RE.match(one[2]) or re.match(r"[1-9]", one[2]):
                return ""
    return "none of any size or shop" if gone > 1 else ""


# ---- nothing to buy: what a sentence says

_SAYS_IT = {"title", "description", "note", "notes", "info", "message", "reason", "button", "details", "comment", "price", "current price", "retail price", "important", "ps", "nb", "heads up", "badge", "deal expired"}
_EDIT_RE = re.compile(r"^\W{0,6}(?:Description:\s*)?(?:edit(?:ed)?|update)(?:\s*\d{1,2}(?![:.]?\d))?(?:\s*\([^()\n]{1,20}\))?(?:\s*\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm)?)?\s*[:–—-]", re.IGNORECASE)
_AGAIN_RE = re.compile(r"\b(?:available again|back (?:in|on|up|again|now)|more (?:added|stock)|restocked|(?:in|live) again|working again|added more)\b", re.IGNORECASE)
_GONE_RE = re.compile(rf"\b{_GONE}(?!\w)", re.IGNORECASE)
_NOT_YET_THERE_RE = re.compile(rf"\b(?:(?:\w+n't|not)\s+(?:\w+\s+)?in[ -]stock\b|(?:coming|(?:back )?in[ -]stock)\s+soon\b|in[ -]stock{_LATER})", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_NUMBERS_RE = re.compile(r"£\s*\d[\d,.]*|\b\d{1,2}[:.]\d\d\b")  # prices and times
_MONEY_RE = re.compile(r"£\s*\d[\d,.]*")

# The words that may stand before it: that it is this very thing, and that it is so now
_ABOUT_IT = set("this it it's its these they they're they've item items product products listing page is are has have now all both everything currently temporarily already just completely totally "
                "fully officially properly sadly unfortunately sorry showing shown shows show as says saying looks like seems appears marked listed status stock online website site the a went gone "
                "update edit edited again and confirmed oh to be back restock restocks new pre preorder preorders order orders today morning afternoon evening our of edition allocation deal offer expired ended "
                "join waitlist we've set retired".split())
_EVERY_ONE_RE = re.compile(r"\b(?:every|all|both|any)\s+(?:the\s+)?(?:single\s+)?(?:sizes?|colou?rs?|options?|variants?|versions?|styles?)\b", re.IGNORECASE)
_LATER_TOO = {"will", "should", "expected", "due", "coming", "restocking"}  # "Expected back in stock Friday"
# And behind it. "Everywhere" is praise: "Sold out everywhere, grab it here"
_AS_IT_IS = set("now already again online today tonight atm currently sadly unfortunately sorry here completely fully right the moment at present this time temporarily guys folks "
                "all sizes and oos unavailable none left".split())
_COLOURS = {"black", "white", "blue", "red", "green", "pink", "grey", "gray", "silver", "gold", "purple", "yellow", "orange", "cream", "brown", "navy", "beige", "rose", "clear"}
_AT_THAT_PRICE = {"was", "now", "rrp", "price", "retail", "at", "for", "from", "only", "online"}
_UNTIL = {"until", "till", "since", "as", "will", "won't", "back", "due", "expected", "restock", "restocking", "eta"}
_FOR = {"now", "the", "today", "weeks", "months", "ages", "both", "all", "me"}
# Said of another time or another thing, right before it in a title, or taken for a word of the title in a sentence
_WAS = {"was", "were", "been", "had"}
_NOT_IT = _WAS | set("often usually normally always quickly fast frequently regularly constantly keeps keep goes go going gets get getting nearly almost previously formerly before last "
                     "first original next probably likely may might could can will would if when once until till while unless either never not most some many other others more which who that after "
                     "yesterday earlier initially originally expect soon instantly elsewhere everywhere one half only".split())
# "Argos sold out, Currys has it": no words of a product's name, unless the link goes there
_SHOPS = set("aldi amazon ao argos asda boots bourne costco currys debenhams dunelm ebay ebuyer escentual flannels frasers halfords hamleys harrods hmv homebase ikea jadlam john lewis lidl littlewoods "
             "lookfantastic morrisons overclockers sainsbury's sainsburys screwfix selfridges shopto smyths superdrug tesco toolstation waitrose waterstones wayfair wayland whsmith wickes wilko zatu zavvi".split())
_WHAT_SELLS_OUT = {"tour", "tours", "show", "shows", "gig", "gigs", "concert", "concerts", "arena", "stadium", "crowd", "crowds", "run", "event", "events", "dates", "venue", "venues", "festival"}
# Another way to have it, in the same breath
_YET_TO_BE_HAD_RE = re.compile(r"\b(?:but(?!(?:\W+\w+){0,3}\W+restock)|however|though|although|still|instead|try|(?<!when )available(?!\s+(?:soon|again|from|on|later))|in[- ]?stores?|(?:and|&|for|to|you can) collect(?:ion)?|others?|now live|"
                               r"live (?:now|at|on)|grab|(?:back-?)?orders?|buy|get\s+(?:it|them|yours|one)\s+(?:at|from|here|in|now|while)|(?:has|have|got)\s+(?:it|them|this|these|some|stock|plenty|loads|more))\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"[.!?](?=\s|$)|[;|•\n]")
_PART_RE = re.compile(r"[,()\[\]{}–—\u2600-\u27bf\U0001f300-\U0001faff]|\s-+\s|:\s")
_PRE_ORDER_RE = re.compile(r"\bpre-?\s?(?:orders?|ordered|sale)\b(?!\W{0,6}:\W*(?:no|false|0|❌|🔴))", re.IGNORECASE)
_ANY_RE = re.compile(rf"stock|sold|\boos\b|\bo/s\b|availab|coming soon|none (?:left|in)|\b(?:status|state|inventory|online|quantity|qty|remaining|gone|r[au]n out|purchasable|buyable|orderable|from sale|nothing left|no longer be|"
                     rf"pre-?orders|current|change|badge|event)\b|[{_RED}]", re.IGNORECASE)


def _shops_of(text: str) -> list[str]:
    return [host.replace("-", "") for u in _LINK_RE.findall(text)[:20] if (host := host_of(u).removeprefix("www."))]


def _of_this_shop(name: str, hosts: list[str]) -> bool:
    """"Sold out at Argos" under a link to Argos, or with no link at all."""
    words = _WORD_RE.findall(name.lower())
    return bool(words) and (not hosts or any(host.startswith(("".join(words[:2]), words[0])) for host in hosts))


def _means_it(line: str, start: int, end: int, *, ours: set[str], hosts: list[str], title: bool = False, typed: bool = False, later: bool = False, in_shops: bool = False) -> bool:
    """The words found there say it of this product and of now. ``in_shops``: the post speaks of the shops too, so that "sold out online" is not all."""
    before = _EVERY_ONE_RE.sub("all", _SENTENCE_RE.split(line[max(0, start - 160):start])[-1])
    behind = _SENTENCE_RE.split(line[end:end + 160])
    first, *others = _PART_RE.split(behind[0], maxsplit=1)
    words = _WORD_RE.findall(first.lower())
    if title:
        if not _WORD_RE.search(before.lower()) and line[start:end].lower() in ("unavailable", "not available"):
            return False  # the name of a record
        if any(w in _NOT_IT for w in _WORD_RE.findall(_PART_RE.split(before)[-1].lower())[-2:]):
            return False
    else:
        *earlier, own = (_WORD_RE.findall(part) for part in _PART_RE.split(_NUMBERS_RE.sub(" ", before).lower()))
        if not all(w in _ABOUT_IT or w in ours or later and w in _LATER_TOO for w in own) or own and _COLOURS & set(own) and not set(own) - _COLOURS - _ABOUT_IT:
            return False  # ("Black is sold out" speaks of one colour of several)
        now = not {"now", "completely", "totally"}.isdisjoint(own) or words[:1] in (["now"], ["already"], ["again"]) or words[-1:] == ["ago"]  # "Was £25 at Boots, sold out now"
        if any(w in _NOT_IT - _WAS - {"that"} or w in _SHOPS and w not in ours if now else w not in _ABOUT_IT and w not in ours for part in earlier for w in part):
            return False
    price = _MONEY_RE.search(behind[0])
    if price and _WORD_RE.search(before.lower()) and not _AT_THAT_PRICE.issuperset(_WORD_RE.findall(behind[0][:price.start()].lower())):
        return False  # "Black sold out, white £50"
    if _YET_TO_BE_HAD_RE.search(" ".join((first, *others, *behind[1:2]))):
        return False
    if in_shops and "online" in words[:3]:
        return False
    if later:
        return not words or words[0] not in {"in", "limit"}  # "coming soon in stores, order online now"
    while words and words[0] in _AS_IT_IS:
        if words[0] == "at" and words[1:2] not in (["the"], ["present"], ["this"]):
            break
        words.pop(0)
    if not words or words[0] in _UNTIL or words[0] == "for" and words[1:2] and words[1] in _FOR or words[-1] == "ago" or words[:2] in (["on", "this"], ["of", "this"], ["of", "these"]):
        return True
    if words[0] in ("at", "on", "from") and len(words) <= 5:
        return words[-1] in {"website", "site", "app", "web"} or _of_this_shop(" ".join(words[1:]), hosts)
    # "SOLD OUT Pokemon Elite Trainer Box", but not "The Sold Out Tour"
    return not typed and not _WORD_RE.search(line[:start].lower()) and all(w in ours for w in words) and words[0] not in _WHAT_SELLS_OUT


_IN_SHOPS_RE = re.compile(r"\bin[- ]?stores?\b", re.IGNORECASE)
_EMBED_RE = re.compile(r"^\[Embed \d+\]$", re.MULTILINE)


def _first_product(text: str) -> str:
    """Without the later embeds that have a title of their own: the post is priced by its first."""
    head, *embeds = _EMBED_RE.split(text)
    named = [n for n, part in enumerate(embeds) if part.startswith("Title:") or "\nTitle:" in part]
    return "\n".join([head, *(part for n, part in enumerate(embeds) if n not in named[1:])])


def _name_words(lines: list[str], hosts: list[str]) -> set[str]:
    """The words of the product's name: of the title, or of the first line somebody typed."""
    titles = [line for line in lines if line.startswith("Title:")]
    words = {w for line in titles or [line for line in lines if line.strip()][:1] for w in _WORD_RE.findall(_MONEY_RE.sub(" ", line.lower()))} - _NOT_IT
    return words - {w for w in words & _SHOPS if not _of_this_shop(w, hosts)} | {w for w in _SHOPS if hosts and _of_this_shop(w, hosts)}


def _last_edit(lines: list[str], text: str) -> str | None:
    """What the last "EDIT: ..." that speaks of stock says: the words by which it is gone, "" when it is there, None without one."""
    edits = [(line, m.end()) for line in lines if (m := _EDIT_RE.match(line))]
    if not edits:
        return None
    hosts = _shops_of(text)
    ours = _name_words(lines, hosts)
    for line, start in reversed(edits):
        said = line[start:]
        if _says_there(said) or _AGAIN_RE.search(said) and not _NOT_YET_THERE_RE.search(said):
            return ""
        for m in _GONE_RE.finditer(said):
            if _means_it(said, m.start(), m.end(), ours=ours, hosts=hosts):
                return m[0]
    return None


def none_left(text: str) -> str:
    """The words by which the post itself says that there is nothing to buy just now, or ""."""
    if not _ANY_RE.search(text or ""):
        return ""
    lines = _lines(text)
    if (edited := _last_edit(lines, text)) is not None:
        return edited
    if any(map(_says_there, lines)):
        return ""
    typed, text = "[Embed 1]" not in text, _first_product(text)
    options, lines = _OPTION_RE.findall(text), _lines(text)
    if options:
        return "OOS" if all(_GONE_RE.fullmatch(o.strip()) for o in options) else ""
    hosts = _shops_of(text)
    ours = _name_words(lines, hosts)
    priced = [line for line in lines if _MONEY_RE.search(line) and not re.match(r"\W*(?:was|rrp|old price|retail)\b", line, re.IGNORECASE)]
    in_shops = any(_IN_SHOPS_RE.search(line) for line in lines)
    gone = not_yet = ""
    ways: dict[str, bool] = {}  # online, in the shops: whether it can be had there
    for line in lines:
        field = _FIELD_RE.match(line)
        name, value = (" ".join(field[1].split()).strip(" *_").lower(), field[2]) if field else ("", line)
        if _NOBODY_CAN_RE.fullmatch(name):
            if re.match(r"\W*(?:no|false|0)\b", value, re.IGNORECASE):
                return ""
            gone = gone or (f"{name}: {value.strip()}"[:80] if re.match(r"\W*(?:yes|true|1)\b", value, re.IGNORECASE) else "")
        for way in (_ONLINE_RE, _SHOPS_RE):
            if way.fullmatch(name) and (_THERE_RE.match(value) or re.match(r"\W*[1-9]", value) or _is_none(value)):
                ways[way.pattern] = ways.get(way.pattern, False) or not _is_none(value)
        if status := bool(name) and bool(_STATUS_RE.fullmatch(name) or _CAN_RE.fullmatch(name)):
            if _THERE_RE.match(value):
                return ""
            if (_COUNTS_RE.search(name) or _CAN_RE.fullmatch(name)) and _ZERO_RE.match(value) or name not in ("type", "event", "update", "change", "online") and _is_none(value) and not re.search(r"\w", value):
                not_yet = not_yet or f"{name}: {value.strip()}"[:80]
                continue
        elif name and name not in _SAYS_IT:
            value = line  # "Argos: sold out", "Click and collect: unavailable": the name is what it is said of
        if typed and line in priced and len(priced) > 1:
            continue  # one of several things in a list
        for m in _GONE_RE.finditer(value):
            if not gone and not (status and _ONLINE_RE.fullmatch(name)) and _means_it(value, m.start(), m.end(), title=name == "title", ours=ours, hosts=hosts, typed=typed, in_shops=in_shops):
                gone = m[0]
        for m in _NOT_YET_THERE_RE.finditer(value):
            if not not_yet and _means_it(value, m.start(), m.end(), title=name == "title", ours=ours, hosts=hosts, typed=typed, later=True):
                not_yet = m[0]
    if any(ways.values()):
        return ""
    if not gone and ways and (len(ways) == 2 or _ONLINE_RE.pattern in ways and any(re.match(r"\W*online\b", line, re.IGNORECASE) for line in lines)):
        gone = "nowhere: " + " or ".join(["online"] * (_ONLINE_RE.pattern in ways) + ["in the shops"] * (_SHOPS_RE.pattern in ways))
    # A pre-order has no stock yet, and can be had
    return gone or ("" if any(_PRE_ORDER_RE.search(line) for line in lines) else not_yet or _each_is_gone(lines))


def says_none_left(text: str) -> bool:
    """The post itself says that there is nothing to buy just now."""
    return bool(none_left(text))


_COMES_RE = re.compile(r"\b(?:back|in[ -]stock|restock\w*|coming|available|expected|due|returns?|returning|drops?|dropping|launch\w*|live|on sale|released?|releases)\b", re.IGNORECASE)
_WHEN_RE = re.compile(rf"\b(?:tomorrow|tonight|later today|next (?:week|month)|{_WEEKDAY}s?|\d{{1,2}}(?:st|nd|rd|th)?(?: of)? {_MONTH}|{_MONTH} \d{{1,2}}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|\d{{1,2}}(?:[:.]\d\d)?\s?[ap]m|"
                      r"\d{1,2}:\d\d|(?:in|within) \d{1,3} (?:working )?(?:hours?|days?|weeks?))\b", re.IGNORECASE)


def comes_back(text: str) -> str:
    """When a post with nothing to buy says that there will be, in its own words: "Back in stock Friday 10am". "" when it names no time."""
    for line in _lines(text):
        if line.startswith("Title:"):
            continue
        field = _FIELD_RE.match(line)
        for part in _SENTENCE_RE.split((field[2] if field and not re.search(r"\d$", field[1]) else line)[:2000]):
            if _COMES_RE.search(part) and _WHEN_RE.search(_MONEY_RE.sub(" ", part)):
                return " ".join(part.split()).strip(" -–—,*_")[:120]
    return ""

