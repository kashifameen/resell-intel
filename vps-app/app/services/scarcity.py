"""How scarce a drop is: a numbered or capped run, or a window in which as many are made as are ordered.

The user, 26 Dec 2026, after 19 messages about Bad World's records in one evening: "Not all limited vinyl is worth buying." What tells
the two apart is on the shops' own pages:

* Blood Records writes "hand-numbered and limited to 500 copies"; Dinked and Assai "Limited pressing of 1000", "Limited to 300 copies".
  Nobody can make more of those, so they are told at once.
* Bad World states a number on 3 of its 112 records (read 26 Dec). The others are sold from a "vault": a clock on the page ("Vault Closes
  In") and as many copies as are ordered before it stops, sent out ten to twelve weeks later. The money is tied up until then and supply meets demand,
  so those are only listed (/drops) unless the artist is on the user's A-List or stored eBay prices already clear their bar.

Everything here reads text it is given: no network, no database.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
CAPPED, VAULT, UNSTATED = "capped", "vault", "unstated"  # a number is stated; made to order in a window; "limited" at most, and no number
LONG_WAIT_DAYS = 60  # from here on a pre-order is flagged: the money is gone for two months or more
SMALL_RUN = 2000  # copies; up to here a run is small enough for the louder alert

MOST_COPIES = 50_000  # above it the number is something else

# How a run is stated. Every number in the text is looked at in its own phrase: what leads to it, what it counts, and whether it is about this
# record at all. "Limited edition 12" vinyl", "9 / 10 NME" and "their debut EP was limited to 300 copies" are no runs of this one.
_NUMBER_RE = re.compile(r"(?<![\w£$€#])(?<!\d[.,:])(?:\d{1,3}(?:,\d{3})+|\d{2,5})(?![\w])(?![,.:]\d)")
_YEAR_RE = re.compile(r"19[5-9]\d|20(?:0[1-9]|[1-3]\d)")
_THEM = r"(?:copies|copy|units?|pieces|pcs|records|(?:\d?x?)?lps?|vinyls|sets|bundles|box(?:ed)?[\s-]?sets)"
_HOW = r"(?:(?:signed|autographed|numbered|(?:hand|individually|foil)[\s-]*(?:signed|numbered)|limited|exclusive|colou?red|physical|vinyl|total|and|&)\s+){0,4}"
_ABOUT = (r"(?:(?:just|only|approx(?:imately)?|around|about|roughly|exactly|some|a\s+mere|no\s+more\s+than|an?\s+(?:grand\s+)?total(?:\s+run)?\s+of|a\s+maximum\s+of|up\s+to|max(?:imum)?"
          r"|an?\s+(?:[\w-]+\s+){0,3}(?:edition|press(?:ing)?|run)\s+of)\s+)*")
_END = r"\s*(?:$|[*†.,;:!?)\]|•·●]|\s[-–—+&/]\s)"
_LEFT = r"\s*(?:left|remain\w*|(?:in\s+total\s+)?sold|to\s+go)\b"
_EACH = r"\s*(?:\([^)]*\)\s*)?(?:(?:per|each|an?)\s+(?:person|customer|store|shop|branch|buyer|fan|household|order|account|address|transaction|user)\b|each\b(?!\s+colou?r))"
_MADE = r"(?:made|pressed|produced|created|manufactured|in\s+existence|in\s+total|worldwide|globally|world\s?wide|in\s+the\s+(?:world|uk)|exist(?:s|ing)?|total|only)\b"
# what stands behind the number
_A_MEASURE_RE = re.compile(  # 12" vinyl, 24-page booklet, 180 gram, 16 bonus tracks, 72 hours
    r"\s*[-–]?\s*(?:[\"”″“%]|''|’’|(?:(?:new|brand|bonus|live|unreleased|extra|classic|original|more|other|full|colou?r)\s+){0,3}"
    r"(?:inch(?:es)?|ins?\.|in\s+(?:vinyl|single|lp|records?)|pages?|pp|tracks?|songs?|cuts|titles|grams?|gsm|g|kg|rpm|k?hz|bit|kbps|mm|cm|min(?:ute)?s?|h(?:ou)?rs?|days?|weeks?|months?|years?|yrs?"
    r"|panel|sided?|discs?|cds?|million|billion|thousand|percent|st|nd|rd|th)\b|\s?x\s?\d|(?<=[-–])piece\b|\s?pieces?\s+of\s+(?:\w+\s+)?(?:music|work|art(?!\s+vinyl)|writing)\b)", re.IGNORECASE)
_NOBODY_YET = rf"(?!(?:{_THEM}|for|on|in|with|and|at|to|from|by|of|worldwide|featuring|feat|includ(?:es|ing)|through|via|across|exclusively|only|plus|vinyl|signed|[\w-]*numbered)\b)[\w'’][\w'’-]*\s+"
_SOMEBODY = (r"(?:people|persons?|fans|guests|tickets?|attendees|places|spots|seats|countries|cities|territories|towns|dates|shows|nights"
             r"|gigs|winners|orders|customers|stores|shops|venues|artists|bands)\b")
_BY_THE_BAND = r"(?:albums|singles)\b"  # "a run of 12 singles", but "limited to 500 hand-painted albums"
_SOMETHING = r"(?:awards?|nominations?|hits?|number\s+ones|recordings?|demos?|remix(?:es)?|performances?|musicians|members|outtakes|streams|sales|plays)\b"
_SOMEBODY_RE = re.compile(rf"\s*(?:(?:{_NOBODY_YET}){{0,2}}{_SOMEBODY}|(?:{_NOBODY_YET})?{_SOMETHING})", re.IGNORECASE)  # "limited to 250 people", "500 sold-out dates"
_COUNTED_WHAT_RE = re.compile(rf"\s*(?:{_NOBODY_YET}){{0,4}}(?:{_SOMEBODY}|{_SOMETHING})", re.IGNORECASE)
_ALBUMS_RE = re.compile(rf"\s*(?:{_NOBODY_YET}){{0,4}}{_BY_THE_BAND}", re.IGNORECASE)  # "a total of 14 Grammy nominations", "a run of 12 sold-out UK arena shows"
_THEM_NEXT_RE = re.compile(rf"\s*(?P<how>{_HOW}){_THEM}\b(?P<rest>.*)", re.IGNORECASE)
_ENDS_RE = re.compile(rf"{_END}|\s*{_HOW}{_THEM}\b|\s+{_MADE}", re.IGNORECASE)
# what leads to it
_LIMIT_RE = re.compile(rf"\b(?:limited|ltd|restricted|capped)(?:\s+(?:and|&)\s+(?:(?:hand|individually)[\s-]*)?numbered)?\s*(?:to|at|[:(])\s*{_ABOUT}$", re.IGNORECASE)
_BOX_OF_RE = re.compile(r"\b(?:limited|ltd)\b.*\bbox(?:ed)?[\s-]?sets?\s+of\s+$", re.IGNORECASE)  # "Limited deluxe box set of 1,000 copies", not "of 10 LPs"
_COUNTED_RE = re.compile(r"\b(?:total|run|batch)\s+of\s+(?:\w+\s+){0,2}$", re.IGNORECASE)
_RUN_OF_RE = re.compile(rf"\b(?:edition|ed|press(?:ing)?|run)\s+of\s+{_ABOUT}$", re.IGNORECASE)
_TOTAL_OF_RE = re.compile(rf"\b(?:batch|total)\s+of\s+{_ABOUT}$|\b(?:limited|ltd)\b.*\b(?:vinyl|lps?|records?|(?:7|10|12)\s?(?:[\"”″]|inch))\s+of\s+$|\bexclusive\b.*\bvinyl\s+of\s+$", re.IGNORECASE)  # "a total of 14 Grammys": only where copies are named
_ONE_OF_RE = re.compile(rf"\b(?:one|1)\s+of\s+{_ABOUT}$", re.IGNORECASE)
_RUN_RE = re.compile(r"\b(?:limited|ltd|numbered|exclusive),?\s+(?:[\w'’-]+,?\s+){0,3}?(?:edition|ed|press(?:ing)?|run)\s*[-–(]?\s*$", re.IGNORECASE)
_WERE_MADE_RE = re.compile(rf"\s+(?:(?:were|are|have\s+been|being|will\s+be)\s+)?{_MADE}|\s+(?:on|in)\s+(?:[\w'’-]+\s+){{0,3}}(?:vinyl|wax)\b|\s+(?:(?:individually|hand)[\s-]*)?numbered\b", re.IGNORECASE)
_LIMITED_N_RE = re.compile(r"\b(?:limited|ltd)\s+$", re.IGNORECASE)
_N_PRESSING_RE = re.compile(rf"\s*(?:{_HOW}{_THEM}|press(?:ing)?|run|edition)\b", re.IGNORECASE)
_LABEL_RE = re.compile(rf"\b(?:(?:run|edition|press(?:ing)?)(?:\s+(?:size|run|quantity|qty))?|copies|(?:quantity|number|copies|units)\s+(?:pressed|made|produced|manufactured))\s*:\s*{_ABOUT}$", re.IGNORECASE)
_QUANTITY_RE = re.compile(r"(?P<whose>\b(?:max(?:imum)?|min(?:imum)?|order|remaining|available|online|basket|stock|current|per\s+\w+)\s+)?\b(?:quantity|qty|units)\s*:\s*$", re.IGNORECASE)  # a run beside "limited" or "RSD", else what a shop has in stock
_SCARCE_RE = re.compile(r"\b(?:limited|ltd|rsd|record\s+store\s+day|exclusive|numbered)\b", re.IGNORECASE)
_RSD_RE = re.compile(r"\b(?:rsd|record\s+store\s+day)\b", re.IGNORECASE)
_STOCK_RE = re.compile(r"\b(?:stock(?:\s+(?:level|count))?|inventory|in\s+stock|available|allocation)\s*[:=]\s*$", re.IGNORECASE)
_AVAILABLE_RE = re.compile(r"\bavailable\s*:\s*$", re.IGNORECASE)  # "Now available: 500 copies on splatter vinyl"
_IN_THE_WORLD_RE = re.compile(rf"\s*(?:{_HOW}{_THEM}\s+)?(?:worldwide|world\s?wide|globally|in\s+(?:total|existence|the\s+world))\b", re.IGNORECASE)
_RANGE_RE = re.compile(r"\bnumbered\s*[-:(]?\s*(?:from\s+)?(?:0*1\s*(?:[-–/]|to|of|out\s+of)\s*|(?:out\s+)?of\s+|(?:up\s+)?to\s+)$", re.IGNORECASE)
_SLASH_RE = re.compile(  # "/500", "LP/500", "xx/500", "No. 12/500", "numbered 001 / 1,000", but not "24/192", "12/2026", "Brooke / 1712 North Crescent" or "9 / 10"
    r"(?:(?:^|[\s(\[,*–-])(?:x{1,4}|0{2,4}|#|(?:\d?x?)?lp|vinyl|copies|edition|ltd|limited|numbered)?/|\b(?:numbered|no|nos|number|copy|copies|edition)\s*[#:]?\s*#?\d{1,5}\s?/\s?|#\d{1,5}\s?/\s?)$", re.IGNORECASE)
_OF_THIS_ONE = (  # "Red vinyl: 300 copies in a hand-stamped sleeve", but not "35,000 copies in week one", "40 copies with corner dings", "15 copies in"
    r"\s+(?:pressed|via|for\s+(?:the|indies?|independent|nintendo|switch|ps\s?[45]|playstation|xbox)|on(?!\s+(?:the\s+(?:shelf|shelves|way)|shelves|hold|order|sale(?!\s+(?:(?:this|on|from)\s+)?\w+day\b)|hand(?!-)|display)\b)|across(?!\s+(?:(?:all\s+)?(?:our|the)\s+)?(?:our|stores?|shops?|branches)\b)"
    r"|with(?!\s+(?:[\w-]+\s+){0,2}(?:corner|damag\w*|dings?|dents?|creas\w*|bump\w*|wear|marks?|splits?)\b)"
    r"|of\s+(?:[\w-]+\s+){0,3}(?:vinyl|wax|splatter)|in\s+(?!the\b)(?:[\w'’-]+\s+){0,4}(?:wallets?|press(?:ing)?|run|edition|sleeves?|vinyl|wax|box(?:es)?|jackets?|slipcases?|colou?rs?|packaging|gatefolds?|cases?|covers?|bags?|tins?))\b")
_JUST_IN_RE = re.compile(r"\b(?:just\s+(?:in|landed|arrived)|now\s+in|re-?stock(?:ed|s)?|back\s+in(?:\s+stock)?|warehouse\s+find|found)\W*$|\bback\s+in\s+stock\b", re.IGNORECASE)  # what follows is what the shop has
_NOT_ALL_RE = re.compile(r"\b(?:(?:sales|sold|streams|shipments|shipped)\s+(?:a\s+)?(?:total\s+)?of|first|last|final|remaining|next|another|additional|extra|other|further|sold|shifted|sell(?:s|ing)?|over|(?<!no more )than|nearly|almost|these|those|top)\s+$", re.IGNORECASE)
_WE_HAVE_RE = re.compile(r"\b(?:(?:we|i)(?:['’]ve|\s+have)(?:\s+got)?|got)\s+(?:only|just)\s+$", re.IGNORECASE)  # "We have just 15 copies"
_THERE_ARE_RE = re.compile(r"\bthere\s+(?:are|will)\s+(?:(?:only|just|ever|be)\s+){0,4}$", re.IGNORECASE)
_OF_THIS_EDITION_RE = re.compile(r"\s+of\s+this\s+(?:[\w-]+\s+){0,2}(?:edition|press(?:ing)?|version|variant|record|vinyl|lp)\b(?![^.!?]*\b(?:stock|left|available|remaining|sold)\b)", re.IGNORECASE)  # "There will only ever be 750 copies of this edition"
_WE_MADE_RE = re.compile(r"\b(?:(?:only|just)\s+(?:pressed|made|produced|manufactured)(?:\s+up)?|(?:pressed|made|produced|manufactured)(?:\s+up)?\s+(?:only|just))\s+$", re.IGNORECASE)  # "We've only pressed 400 of these"
_ONLY_RE = re.compile(rf"\b(?:just|only|strictly|a\s+mere|no\s+more\s+than)\s+{_ABOUT}$", re.IGNORECASE)
# what makes it another record's: an earlier pressing of it, or one that is gone
_NOT_LIMITED_RE = re.compile(r"\b(?:not|isn['’]?t|aren['’]?t|never|no\s+longer|without)\b(?!\s+more\s+than\b)(?![^,]*\b(?:and|but)\b)", re.IGNORECASE)
_PRESSING = r"(?:press(?:ing)?|edition|run|release|issue|version|variant|batch|print|ep|single|album|debut|record|lp)s?"
_THIS_WAS_RE = re.compile(  # "This pressing was limited to", "The Dinked edition was limited to": the one that is for sale
    rf"\b(?:this|our|each|the)\s+(?:(?!(?:first|second|third|fourth|last|initial|original|previous|earlier|former|tour|debut|rsd|record|(?:19|20)\d\d|sold|out|self)\b|[\w'’]+['’]s\b)[\w'’-]+\s+){{0,4}}(?:exclusive|colou?r(?:way)?|vinyl|title|reissue|repress|{_PRESSING})\s+(?:was|were|had|has\s+been)\b"
    r"|^\s*(?:[\w-]+\s+)?vinyl\s+(?:edition|pressing|variant|version)\s+was\b"
    r"|(?:^|[.,:]\s*)(?:this|these)\s+(?:was|were)\b|\bthere\s+(?:were|are|have\s+been)\s+(?=(?:only|just)\b)|\b(?:the|this)\s+(?:rsd|record\s+store\s+day)\s+(?:19|20)\d\d\s+(?:exclusive|release|title)\s+was\b|^\s*rsd\s*(?:20)?\d\d\s+(?:exclusive|release|title)\s+was\b"
    r"|\b(?:was|were|been)\s+(?:\w+ly\s+)?(?:recorded|written|produced|mixed|mastered|cut|tracked|captured|filmed|composed|inspired|named|nominated|refined|crafted|conceived|designed)\b"  # says nothing of how many there are
    r"|\b(?:reissue|repress(?:ing)?|recreat\w+|replica|version)\s+(?:of\s+)?(?:the\s+)?original\b|\boriginal\s+(?=(?:motion|game|video|film|television|tv|cast|score|music|series|sound\s?track)\b)", re.IGNORECASE)
_EARLIER_RE = re.compile(  # "the original pressing was limited to", "originally limited to", but not "from the original tapes and limited to"
    rf"\boriginally\b|\b(?:previous|earlier|former)\s+(?!in\b|(?:[\w'’-]+\s+){{0,2}}(?:eps|albums|singles|records|releases|lps)\b)(?:[\w'’-]+\s+){{0,2}}{_PRESSING}\b|\boriginal\s+(?:(?!(?:in|on|and|with|for|as|now)\b)[\w'’-]+\s+){{0,3}}(?:press(?:ing)?|edition|run|release|issue|variant|batch|print)s?\b(?!\s+(?:artwork|sleeve|tapes?|masters?|art|cover))|\bdebut\b.*\b(?:was|were)\b"
    r"|\b(?:previously|formerly|initially|once|only\s+ever)\s+(?:only\s+)?(?:limited|released|issued|pressed|sold|available|made)\b(?!\s+(?:digital\w*|on\s+(?:cd|cassette|tape|streaming)|as\s+a\s+download|online|to\s+stream)\b)|\bfirst\s+(?:released|issued|came\s+out)\b"
    rf"|\b(?:was|were|had)\b|\bafter\s+(?:selling\s+out|(?:the|a|an|its|their|his|her|that|two|three)\s+(?:[\w'’-]+\s+){{0,3}}{_PRESSING})\b|\bsince\s+(?:the|a|an|its|their)\s+(?:[\w'’-]+\s+){{0,3}}(?:press(?:ing)?|edition|run|batch)\b|\bsold[\s-]?out\b", re.IGNORECASE)
_NOW_RE = re.compile(r"\b(?:now|is|are|comes?|this|reissued?|repress(?:ed)?|newly|new|here)\b", re.IGNORECASE)
_GONE_SINCE_RE = re.compile(r"(?:(?!\b(?:once|when|before|until|till|if|most|half|nearly|almost|many|fast)\b|['‘“\"])[^.!?;]){0,80}?\b(?:is|are|now|long|all|already)\s+gone\b(?!\s+(?:at|from)\s+(?:the\s+)?(?:source|label|supplier|distributor))|[^.!?;]{0,80}?(?:\b(?:is|are|now)\s+(?:no\s+longer\s+available|out\s+of\s+print|deleted)\b|\b(?:has|have|had|is|are|now|long|since|already|quickly|all)\s+(?:now\s+|already\s+|long\s+|since\s+)?sold[\s-]?out\b(?!\s+(?:at\s+(?:the\s+)?(?:source|label|supplier|distributor)))|\bsold[\s-]?out\s+(?:in|within|immediately|instantly)\b"
                            r"|[-–—(]\s*sold[\s-]?out\b(?!\s+(?:at\s+(?:the\s+)?(?:source|label|supplier|distributor)))|\bin\s+(?:19|20)\d\d\b[^.!?;]{0,20}\b(?:now|repress\w*|reissue\w*)\b)", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"[.!?;|•·●]|\s[-–—]\s")
_SHORT_RE = re.compile(r"\b(approx|ltd|no|nos|ed|vol|feat|ft|st|inc|dr|mr|mrs)\.(?=\s)", re.IGNORECASE)
_WORDS = {w: i for i, w in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)}
_IN_WORDS_RE = re.compile(rf"\b({'|'.join(_WORDS)})\s+(hundred|thousand)\b(?!\s+and\b)", re.IGNORECASE)
_GLUED_RE = re.compile(r"(?<=\d)(?=(?:pcs|copies|units)\b)", re.IGNORECASE)
_K_RE = re.compile(rf"\b(\d{{1,2}})k(?=\s+{_HOW}{_THEM}\b)|(?<=limited to )(\d{{1,2}})k\b", re.IGNORECASE)

# the ways a list of facts is written, brought to the one the rules above read: "**Limited to:** 500", "Edition Size - 1,000", "300 x oxblood", "limited x500"
_LIMITED_TO_RE = re.compile(r"\b(limited\s+to)\b[\s*]*[:–—-][\s*]*(?=(?:just\s+|only\s+)?\d)|\b(limited)\s+x\s?(?=\d{2})", re.IGNORECASE)
_SIZE_RE = re.compile(r"\b(?:(?:edition|run|press(?:ing)?)\s+(?:size|run|quantity|qty|info(?:rmation)?)|(?:quantity|number|copies|units)\s+(?:pressed|made|produced|manufactured)|total\s+press(?:ing|ed))\b[\s*]*[:–—-]?[\s*]*(?=\d)", re.IGNORECASE)
_TIMES_RE = re.compile(r"(?<![\w,.£$€])(\d{3,5})\s?x\s+(?=[a-z'‘“\"])", re.IGNORECASE)

# "numbered" as said of the copies, and not of days, sides or tracks
_NUMBERED_RE = re.compile(r"\b(?P<by>(?:(?:hand|individually|foil|laser|machine|sequentially|uniquely|all|each)[\s-]*)?)numbered\b|\bstamped\s+with\s+its\s+(?:own\s+)?number\b|\b(?:unique|individual)\s+(?:hand-?\s?(?:written|stamped)\s+)?number\b(?!\s+of)", re.IGNORECASE)
_NUMBERED_WHAT_RE = re.compile(
    rf"{_END}|\s*[/(\"”#]|\s*\d|\s+(?!(?:but|until|till|when|while|and|yet|so|the)\b)(?:(?!(?:days?|among\w*|in|on|by|for|until|when|while)\b)[\w'’-]+\s+){{1,4}}(?:prints?|stickers?|inserts?|sleeves?|cards?|certificates?|obi|vinyl|\d?x?lps?|edition|press(?:ing)?|variant|box(?:\s?sets?)?|slipcase|booklets?|lithographs?|sheets?"
    r"|bands?|cop(?:y|ies)|jackets?|exclusive)\b|\s+(?:box\s?sets?|booklets?|lithographs?|slipcase|collector'?s|double|indie|and|&|or|limited|deluxe|exclusive|signed|colou?red|edition|cop(?:y|ies)|press(?:ing)?|run|version|variant|sleeves?|obi|inserts?|stickers?|certificates?|cards?|prints?"
    r"|vinyl|\d?x?lps?|picture|jackets?|series|sets?|box|outer|inner|belly|slip|gatefold|out\s+of|of|from|on|by|to|with|in|at|for|via)\b", re.IGNORECASE)
_NOT_COPIES_RE = re.compile(r"\b(?:(?:days?|sides?|tracks?|songs?|chapters?|pages?)(?:\s+(?:are|were|is|was|may|might|could|seem(?:ed)?|looked?|said|thought|to|be|been|have|had|now|surely)){0,5}|not|isn['’]?t|aren['’]?t|un|non|no|without|previous(?:ly)?|first\s+[\d,]+(?:\s+[\w'’-]+){0,4})[\s-]*$", re.IGNORECASE)
_EACH_COPY_RE = re.compile(r"(?:^|\b(?:cop(?:y|ies)|each|all|sleeves?|records?|prints?)\s+(?:(?:is|are|comes?|were)\s+)?)$", re.IGNORECASE)
_AND_SO_ON_RE = re.compile(r"\s+(?:but|until|till|while|so|the|as|when)\b", re.IGNORECASE)  # "Numbered while stocks last", "copies are numbered but not signed"
_A_CROWD_RE = re.compile(r"\b(?:crowds?|they|audiences?|people|fans|group|band|members)[\s-]*$", re.IGNORECASE)  # "they numbered 200", but not "they hand-numbered every copy"
_OF_ALL_SOLD_RE = re.compile(r"[^.!?;]{0,30}\b(?:the\s+)?(?:total|final)\s+(?:number|amount|quantity)\b", re.IGNORECASE)

_NOT_SO_RE = re.compile(r"\b(?:not|no|non|isn'?t|aren'?t|without|un|after|since|once|previous(?:ly)?|sold[\s-]out)\b(?:[\s-]+\w+){0,3}[\s-]*$", re.IGNORECASE)
_TIMED_RE = re.compile(
    r"\bvault\s+(?:closes|closing|(?:is\s+)?(?:now\s+)?open|ends)\b|\b(?:made|pressed)[\s-]+(?:to[\s-]+order|on[\s-]+demand)\b|\btimed\s+(?:edition|release|pressing|drop|window|vault)\b"
    r"|\b(?:pre-?\s?)?order(?:ing)?\s+window\b|\bavailable\s+to\s+(?:pre-?\s?)?order\s+(?:until|for)\b|\bopen\s+(?:edition|pre-?\s?orders?)\b"
    r"|\b\d+[\s-]*(?:hour|day)\s+(?:pre-?\s?order|order\s+window|window|vault)\b|\b(?:total|final)\s+(?:number|amount|quantity)\s+(?:sold|ordered|of\s+(?:pre-?\s?)?orders)\b"
    r"|\bonly\s+(?:be\s+)?available\s+for\s+(?:\d+|one|two|three|a\s+(?:few|limited))\s+(?:hours?|days?|weeks?|time)\b"
    r"|\bavailable\s+for\s+(?:just\s+|only\s+)?(?:\d+|one|two|three)\s+(?:hours?|days?|weeks?)\s+only\b|\bonly\s+(?:be\s+)?available\s+(?:until|till)\b(?!\s+(?:(?!(?:\w*day|or|midnight|noon|clock|time|timer|countdown|vault|window|\d{1,2}(?:st|nd|rd|th|\s?[ap]m|[:.]\d\d)|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\b)[\w'’,-]+\s+){0,7}?(?:stocks?|suppl(?:y|ies)|sold|sells?|gone|exhausted|(?:run|runs)\s+out)\b)|\bpre-?\s?orders?\s+(?:will\s+)?(?:close|end)s?\b(?!\s+(?:when|once|if|as\s+(?:we|soon|stocks?|they))\b|[^.!?;]{0,40}\bor\s+(?:when|once|until|till|if|as\s+soon\s+as)\b[^.!?;]{0,30}\b(?:gone|sold|out)\b)"
    r"|\b(?:no|without\s+a)\s+(?:cap|limit)\s+(?:on|to)\s+(?:the\s+)?(?:number\s+of\s+)?(?:copies|quantit(?:y|ies)|orders|units|numbers)\b|\bunlimited\s+(?:copies|quantit(?:y|ies)|pressing)\b|\bopen\s+vault\b|\bwindow\s+(?:shuts|closes)\b"
    r"|\b(?:press|mak|produc)(?:e|ing)?\s+(?:only\s+|exactly\s+)?(?:as\s+many\s+as\s+(?:you|are|is)|what(?:['’]s|\s+is|\s+has)?(?:\s+been)?)\s+(?:pre-?\s?)?order(?:ed)?\b|\bedition\s+size\s+(?:will\s+be|is)\s+(?:set|determined|decided)\s+by\b"
    r"|\blimited\s+to\s+(?:the\s+(?:number|amount|quantity)\s+of\s+(?:copies|units|records)\s+(?:pre-?\s?)?(?:ordered|sold)|(?:pre-?\s?)?orders\s+(?:placed|received|made))\b"
    r"|\bon\s+sale\s+for\s+(?:(?:just|only)\s+(?:\d+|one|two|three|a\s+few)\s+(?:hours?|days?|weeks?)|(?:\d+|one|two|three)\s+(?:hours?|days?|weeks?)\s+only)\b|\b\d+[\s-]*hour\s+edition\b"
    r"|\b(?:pre-?\s?)?orders\s+(?:are\s+)?(?:now\s+)?open\s+(?:until|till|for)\b(?!\s+(?:sold|stocks?|they|we|all|gone|supplies)\b)"
    r"|\b(?:as\s+many\s+as|(?:exactly\s+)?the\s+(?:exact\s+)?(?:number|amount|quantity))\s+(?:that\s+)?(?:(?:is|are|was|were)\s+)?(?:pre-?\s?)?ordered\b(?!\s+(?:exceeds?|was|is(?!\s+(?:the|what|how)\b))\b)|\blimited\s+to\s+the\s+(?:number|amount|quantity)\s+of\s+(?:pre-?\s?)?orders\b"
    r"|\b(?:limited-?\s?time|time-limited)\s+(?:press(?:ing)?|edition|vinyl|variant|release|drop)\b", re.IGNORECASE)
_PRE_ORDER_RE = re.compile(r"\bpre-?\s?orders?\b", re.IGNORECASE)

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
_WHEN_RE = re.compile(  # the ways a shop writes a day: day first in numbers, as in the UK
    rf"\b(?P<iso>20\d\d-\d\d-\d\d)\b|(?<![\d/.])(?P<nd>\d{{1,2}})(?P<sep>[/.-])(?P<nm>\d{{1,2}})(?P=sep)(?P<ny>20\d\d|\d\d)(?![\d/]|\.\d)"
    rf"|(?<![\d£$€.])(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m1>{_MONTH})(?:,?\s+(?P<y1>(?:19|20)\d\d)\b)?"
    rf"|\b(?P<m2>{_MONTH})\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\b(?!\s*(?:copies|tracks|lp))(?:,?\s+(?P<y2>(?:19|20)\d\d)\b)?"
    rf"|\b(?P<m3>{_MONTH}),?\s+(?P<y3>20\d\d)\b|\bq(?P<q>[1-4])\s+(?P<y4>20\d\d)\b"
    rf"|\b(?:in|from|early|mid|late)(?:\s+(?:early|mid|late))?[\s-]+(?P<m4>{_MONTH})(?!,?\s*\d)", re.IGNORECASE)  # "Shipping in March": only of the day it is sent
_MOVED_RE = re.compile(rf"\b(?:moved|changed|pushed|put|delayed|postponed)(?:\s+back)?\s+from\s+[^.!?;]{{3,30}}?\s+to\s+(?:the\s+)?(?=\d|end\b|early\b|mid\b|late\b|{_MONTH})", re.IGNORECASE)  # the new day counts
_IN_WEEKS_RE = re.compile(r"\b(?:\d{1,2}\s*(?:-|–|to)\s*)?(\d{1,2})\s*(weeks?|months?)\b", re.IGNORECASE)
_SENT_RE = re.compile(r"\b(?:ship(?:s|ped|ping)?|dispatch(?:ed|es|ing)?|despatch(?:ed|es|ing)?|deliver(?:y|ed|ies)|sent\s+out|send(?:ing)?\s+out|arriv(?:e|es|ing|al)|(?:back\s+)?in\s+stock)\b", re.IGNORECASE)
_RELEASED_RE = re.compile(r"\b(?:release(?:d|s)?|releasing|out|due|expected|available|coming|street\s+date|lands?|landing|availability|publish(?:ed|es|ing)|publication(?:\s+date)?)\b", re.IGNORECASE)
_NOT_THIS_DATE_RE = re.compile(  # between the word and the day: another day's business
    r"\b(?:until|till|before|by\s+midnight|clos(?:e|es|ed|ing)|ends?|ending|now|today|tour\w*|shows?|gigs?|festival|digital\w*|stream\w*|download\w*|dsps?|singles?|pre-?\s?orders?|orders?|recorded|signing)\b",
    re.IGNORECASE)
_NOT_THIS_RELEASE_RE = re.compile(r"\b(?:original(?:ly)?|previous(?:ly)?|was|were|initial(?:ly)?|digital(?:ly)?|since|singles?|tour|sold)\b(?:\W+\w+){0,3}\W*$|\bfirst\W*$", re.IGNORECASE)
_THE_DAY_ITSELF_RE = re.compile(  # said of the very day: "by the end of", "on or before", "week ending", "is now", "Dispatch of pre-orders:"
    r"\b(?:by|before|at)?\s*(?:the\s+)?end\s+of(?:\s+the)?\s*$|\bon\s+or\s+before\s*$|\b(?:week|w/?)\s+ending:?\s*$|\bis\s+now:?\s*$|\bof\s+(?:all\s+)?pre-?\s?orders?\s*[:–-]?\s*$", re.IGNORECASE)
_UP_TO_RE = re.compile(r"(?<!moved )(?<!pushed )(?<!delayed )(?<!back )\bto\s+(?:the\s+)?end\s+of(?:\s+the)?\s*$", re.IGNORECASE)  # "free delivery to the end of March"
_A_RECORD_RE = re.compile(r"(?<!\bfirst )(?<!\blead )(?<!\bnext )\b(?:7|10|12)\s?(?:[\"”″]|''|’’|-?\s?inch)\s+singles?\b", re.IGNORECASE)
_VINYL_WORD_RE = re.compile(r"\b(?:vinyl|physical(?:ly)?|lps?|records?)\b", re.IGNORECASE)
NEXT_DAYS, NEXT_DAYS_UNDATED = 270, 120  # how far ahead a day without a year may be: from the listing's own date, or from today when that is not known

_COUNTDOWN_RE = re.compile(r"<[\w-]*countdown\b[^>]*?\bdata-end(?:-timestamp|-time|-date)?=[\"']([^\"']{0,40})[\"']", re.IGNORECASE)
_OTHERS_RE = re.compile(r"product[-_ ]recommendations|complementary[-_ ]products|you\s+(?:may|might)\s+also|(?:customers|people|others)\s+also\s+(?:bought|viewed|like)|related[\s-]+products"
                        r"|recommended\s+(?:for\s+you|products)|recently[\s-]+viewed|</main", re.IGNORECASE)  # from here on a page is about other records
_VAULT_WORDS_RE = re.compile(r"\bvault\s+closes\s+in\b", re.IGNORECASE)
_PAGE_DATE_RE = re.compile(r"release\s+date:?(?:\s|&nbsp;|\*|<[^>]*>){0,12}?<time\b[^>]*\bdatetime=[\"'](\d{4}-\d\d-\d\d)", re.IGNORECASE)
_NOT_TEXT_RE = re.compile(r"<(script|style|svg|template|noscript)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_ROW_RE = re.compile(r"</?(?:p|li|ul|ol|div|h\d|tr|td|table|br)\b[^>]*>", re.IGNORECASE)  # each ends what was said before it


def plain(about: str, most: int = 20_000) -> str:
    """A shop's description as text, each line of it a sentence of its own. "3</span><span>50 copies" is 350."""
    text = re.sub(r"(?<=\d)(?:</?(?:span|strong|b|em|i|u|font)\b[^>]*>)+(?=\d)", "", (about or "")[:3 * most], flags=re.IGNORECASE)
    return " ".join(html.unescape(_TAG_RE.sub(" ", _ROW_RE.sub(" . ", text))).split())[:most]


def says(pattern: re.Pattern, text: str) -> re.Match | None:
    """The first match that the words before it do not deny: "this edition is not numbered", "after the limited edition sold out"."""
    m = pattern.search(text)
    for _ in range(20):
        if m is None or not _NOT_SO_RE.search(re.split(r"[.!?;:•|]|\s[-–—]\s", text[max(0, m.start() - 60):m.start()])[-1]):
            return m
        m = pattern.search(text, m.start() + 1)
    return None


def _digits(m: re.Match) -> str:
    return str(_WORDS[m[1].lower()] * (100 if m[2].lower() == "hundred" else 1000))


def stated_copies(text: str) -> str:
    """The number of copies of this pressing, as it is written ("1,000"), or ""."""
    text = _LIMITED_TO_RE.sub("limited to ", text or "")
    if len(_TIMES_RE.findall(text)) < 2:  # ("300 x red, 200 x blue" are two)
        text = _TIMES_RE.sub(r"\1 copies on ", _SIZE_RE.sub("Edition size: ", text))
    text = _SHORT_RE.sub(r"\1 ", _K_RE.sub(lambda m: f"{m[1] or m[2]}000", _IN_WORDS_RE.sub(_digits, _GLUED_RE.sub(" ", text))))
    for m in _NUMBER_RE.finditer(text):
        if 10 <= int(m[0].replace(",", "")) <= MOST_COPIES and _is_a_run(m[0], text[max(0, m.start() - 110):m.start()], text[m.end():m.end() + 110]):
            return m[0]
    return ""


def _is_a_run(number: str, before: str, after: str) -> bool:
    not_all = re.compile(rf"\s*(?:{_HOW}{_THEM}\b)?(?:{_EACH}|{_LEFT})", re.IGNORECASE).match(after) is not None  # "10 copies per customer", "12 left"
    if (quantity := _QUANTITY_RE.search(before)) and not _LABEL_RE.search(before):  # ("Pressing quantity: 500" is a run whatever stands beside it)
        return not quantity["whose"] and not not_all and (_IN_THE_WORLD_RE.match(after) is not None or len(number) > 2 and _RSD_RE.search(before) is not None or _SCARCE_RE.search(before) is not None and _ENDS_RE.match(after) is not None
                                                          and (len(number) > 2 or _THEM_NEXT_RE.match(after) is not None))  # ("Qty: 45" is what is in stock)
    whole, before = before, _SENTENCE_RE.split(before)[-1]
    if len(number) < 3 and (_JUST_IN_RE.search(whole) or _WE_HAVE_RE.search(before)):
        return False  # "Restocked - 20 copies"
    if len(number) < 3 and _ALBUMS_RE.match(after):
        return False
    if not_all or _STOCK_RE.search(before) and not _IN_THE_WORLD_RE.match(after) and not (len(number) > 2 and _AVAILABLE_RE.search(before) and re.match(r"\s+copies\s+(?:only|on)\b", after, re.IGNORECASE)) or _A_MEASURE_RE.match(after) or (_COUNTED_WHAT_RE if _COUNTED_RE.search(before) else _SOMEBODY_RE).match(after):
        return False
    them, ends = _THEM_NEXT_RE.match(after), _ENDS_RE.match(after) is not None
    if not _leads_to_a_run(before, after, them, ends, bool(_YEAR_RE.fullmatch(number)) and them is None, int(number.replace(",", ""))):
        return False
    phrase = re.split(r"[,:](?=\s)", re.sub(r"[,:\s]+$", " ", before))[-1]  # "Originally released in 1983 in a run of", not what a comma has ended
    phrase = _NOW_RE.split(_THIS_WAS_RE.sub(" ", phrase))[-1]
    return not (_NOT_LIMITED_RE.search(phrase) or _EARLIER_RE.search(phrase) or _GONE_SINCE_RE.match(after))


def _leads_to_a_run(before: str, after: str, them: re.Match | None, ends: bool, year: bool, number: int) -> bool:
    if _RANGE_RE.search(before) or _SLASH_RE.search(before) and not year:
        return True
    if _WE_MADE_RE.search(before) and (ends or re.match(r"\s+of\s+(?:these|this|them|it)\b", after, re.IGNORECASE)):
        return True
    if them is not None and _THERE_ARE_RE.search(before) and _OF_THIS_EDITION_RE.match(them["rest"]):
        return True
    if _LIMIT_RE.search(before):
        return not (year and re.search(r"\bcapped\b|[:(]\s*$", before, re.IGNORECASE))
    if _RUN_OF_RE.search(before) and not year or _TOTAL_OF_RE.search(before) and (them or _WERE_MADE_RE.match(after) or re.search(r"\b(?:limited|run|press(?:ing|ed)?)\b", before, re.IGNORECASE)) and not _NOT_ALL_RE.search(before):
        return True
    if number >= 100 and ends and not year and re.search(r"(?:^|[,:(–-])\s*(?:an?\s+)?total\s+of\s+$", before, re.IGNORECASE):
        return True  # "Red vinyl, total of 500"
    if _BOX_OF_RE.search(before) and re.match(rf"\s*{_HOW}(?:copies|units)\b", after, re.IGNORECASE):
        return True
    if _ONE_OF_RE.search(before) and re.match(rf"\s*{_HOW}(?:records|lps?)\s+(?:to|you|that|which|we|i)\b", after, re.IGNORECASE):
        return False  # "one of 50 records to hear before you die"
    if _ONE_OF_RE.search(before) and re.match(r"\s+(?:on|in)\s+(?!the\b)(?:(?:[\w'’-]+|[/&+])\s+){0,7}(?:vinyl|lps?|wax)\b", after, re.IGNORECASE):
        return True
    if (_ONE_OF_RE.search(before) or _RUN_RE.search(before) or _LABEL_RE.search(before)) and ends and not year:
        return True
    if _LIMITED_N_RE.search(before) and (_N_PRESSING_RE.match(after) or ends and not year) or re.match(r"[\s-]*copy\s+(?:edition|press(?:ing)?|run)\b", after, re.IGNORECASE):
        return True
    if _NOT_ALL_RE.search(before):
        return False
    only, alone = _ONLY_RE.search(before) is not None, re.search(r"(?:^|[,:(\[*–-]|\bexclusive|\bin\s+total)\s*$", before, re.IGNORECASE) is not None and not _JUST_IN_RE.search(before) and number <= 10_000  # ("A cult hit: 20,000 copies across Europe")
    there = r"\s*available\b(?!\s+(?:in|now|at|on|for|to|from|online|via|as)\b)"
    if them is not None:
        rest = them["rest"]
        if re.match(r"\s+(?:(?:are|is|now|still)\s+){0,2}(?:in\s+(?:stock|hand(?!-)|at)|on\s+(?:the\s+)?(?:shelf|shelves|hold|order))\b", rest, re.IGNORECASE):
            return False  # "Only 20 copies in stock"
        return bool(only or re.match(rf"\s+(?:(?:were|are|have\s+been|being|will\s+be)\s+)?{_MADE}|{there}", rest, re.IGNORECASE)
                    or "numbered" in them["how"].lower()
                    or alone and re.match(rf"{_END}|{_OF_THIS_ONE}", rest, re.IGNORECASE))
    if year:
        return False
    if alone and re.match(r"\s+(?:[\w'’&+-]+\s+){1,7}(?:bundles|copies|lps|vinyls|sets)\s+available\b", after, re.IGNORECASE):
        return True
    return bool((only or alone) and re.match(rf"\s+(?:(?:were|are|have\s+been|being|will\s+be)\s+)?{_MADE}|{there}", after, re.IGNORECASE))


def is_numbered(text: str) -> bool:
    """Each copy has its number. "My Days Are Numbered" is a song, and a numbered edition that has sold out is not this one."""
    for m in _NUMBERED_RE.finditer(text or ""):
        before, after = _SENTENCE_RE.split(text[max(0, m.start() - 80):m.start()])[-1], text[m.end():m.end() + 110]
        own = re.match(r"\s+(?:(?:and\s+signed\s+)?(?:each|every|all\s+(?:the|of))|edition|cop(?:y|ies)|vinyl|\d?x?lps?)\b", after, re.IGNORECASE) is not None
        if _NOT_COPIES_RE.search(before) and not (own and re.search(r"\d[\s\w]*(?:tracks?|songs?|pages?|sides?)\s+$", before, re.IGNORECASE)) or not m["by"] and _A_CROWD_RE.search(before) and not own or _GONE_SINCE_RE.match(after) or _OF_ALL_SOLD_RE.match(after):
            continue
        if m["by"] or "numbered" not in m[0].lower() or _NUMBERED_WHAT_RE.match(after) or _EACH_COPY_RE.search(before) and _AND_SO_ON_RE.match(after):
            return True
    return False


def is_timed(text: str) -> bool:
    """Made to order, or on sale for a set time: as many as are ordered."""
    return says(_TIMED_RE, text) is not None


def is_pre_order(text: str) -> bool:
    return _PRE_ORDER_RE.search(text) is not None


def _day(year: str, month: int, day: int) -> str:
    try:
        return date(int(year), month, day).isoformat()
    except ValueError:
        return ""


def _written(m: re.Match, today: date, since: date | None) -> str:
    """The day a match names, "2027-03-12" or "2027-03". One without a year is the next of its kind after the listing went up."""
    if m["iso"]:
        return _day(m["iso"][:4], int(m["iso"][5:7]), int(m["iso"][8:]))
    if m["nd"]:
        return _day(m["ny"] if len(m["ny"]) == 4 else f"20{m['ny']}", int(m["nm"]), int(m["nd"]))
    if m["q"]:
        return _day(m["y4"], int(m["q"]) * 3, 1)[:7]
    if m["m3"]:
        return _day(m["y3"], _MONTHS[m["m3"][:3].lower()], 1)[:7]
    if m["m4"]:
        start, month = since or today, _MONTHS[m["m4"][:3].lower()]
        first = date(start.year + (month < start.month), month, 1)
        return first.isoformat()[:7] if (first - start).days <= (NEXT_DAYS if since else NEXT_DAYS_UNDATED) else ""
    month, day, year = (m["m1"], int(m["d1"]), m["y1"]) if m["m1"] else (m["m2"], int(m["d2"]), m["y2"])
    month = _MONTHS[month[:3].lower()]
    if year:
        return _day(year, month, day)
    start = since or today
    for y in (start.year, start.year + 1):
        if (found := _day(str(y), month, day)) and date.fromisoformat(found) >= start:
            return found if (date.fromisoformat(found) - start).days <= (NEXT_DAYS if since else NEXT_DAYS_UNDATED) else ""
    return ""


def out_date(text: str, today: date, since: date | None = None) -> str:
    """When it is sent out, or else released: "2027-03-12", or "2027-03" when only the month is given. "" when no date to come is named: an
    album's own "released on 12 March 1996" is not this one's, nor is the day the pre-orders close. ``since``: when the listing went up."""
    released = ""
    text = _MOVED_RE.sub("is ", _SHORT_RE.sub(r"\1 ", text or ""))
    for m in _WHEN_RE.finditer(text):
        before = _A_RECORD_RE.sub("record", re.split(r"[!?;]|(?<!\d)\.(?=\s)|\.\s", text[max(0, m.start() - 130):m.start()])[-1])
        sent, out = [list(p.finditer(before))[-1:] for p in (_SENT_RE, _RELEASED_RE)]
        word = max([*sent, *out], key=lambda w: w.start(), default=None)
        if word is None or m["m4"] and not (sent and word is sent[0]) or _UP_TO_RE.search(before[word.end():]) or _NOT_THIS_DATE_RE.search(_THE_DAY_ITSELF_RE.sub("", _VINYL_WORD_RE.split(before[word.end():])[-1])) or _NOT_THIS_RELEASE_RE.search(before[:word.start()]):
            continue
        found = _written(m, today, since)
        if not found or found < today.isoformat()[:len(found)] or found[:4] > str(today.year + 3):
            continue
        if sent and word is sent[0]:
            return found
        released = released or found
    if released:
        return released
    for m in _IN_WEEKS_RE.finditer(text):  # "ships in 10-12 weeks"
        if re.search(rf"{_SENT_RE.pattern}(?:\s+[\w-]+){{0,4}}\s+$", text[max(0, m.start() - 60):m.start()], re.IGNORECASE):
            day = (since or today) + timedelta(days=int(m[1]) * (7 if m[2].lower().startswith("week") else 30))
            return day.isoformat() if day >= today else ""
    return ""


def _moment(value: str) -> datetime | None:
    """The end of a shop's clock: seconds or milliseconds since 1970, or an ISO date and time."""
    value = value.strip()
    try:
        if re.fullmatch(r"\d{9,13}", value):
            seconds = int(value)
            when = datetime.fromtimestamp(seconds / 1000 if len(value) > 11 else seconds, timezone.utc)
        else:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
            when = when if when.tzinfo else when.replace(tzinfo=LONDON)
        return when.astimezone(timezone.utc) if 2020 <= when.year <= 2100 else None
    except (ValueError, OverflowError, OSError):
        return None


@dataclass(frozen=True)
class PageFacts:
    """What only the record's own page says."""

    closes_at: str = ""  # when its vault closes, UTC, "2026-12-30T18:00:00+00:00"
    timed: bool = False  # it has such a clock, whether or not its end could be read
    out_on: str = ""
    copies: str = ""
    numbered: bool = False


def page_facts(page: str, today: date) -> PageFacts:
    """From a product page: the vault's clock, the release date and a number of copies stated beside the product.

    Of the text only the page's own part counts: not the menus, and nothing from the shop's other products on."""
    body = _NOT_TEXT_RE.sub(" ", page or "")
    start = re.search(r"<main\b|\bid=[\"']MainContent", body, re.IGNORECASE)
    body = body[start.start():] if start else ""
    stop = _OTHERS_RE.search(body)
    body = body[:stop.start()] if stop else body
    clock = _COUNTDOWN_RE.search(body)
    end = _moment(clock[1]) if clock else None
    text = plain(body, 40_000)
    dated = _PAGE_DATE_RE.search(body)
    out = dated[1] if dated and dated[1] >= today.isoformat() else "" if dated else out_date(text, today)
    return PageFacts(closes_at=end.isoformat() if end else "", timed=bool(clock) or _VAULT_WORDS_RE.search(text) is not None, out_on=out,
                     copies=stated_copies(text), numbered=is_numbered(text))


def last_day(out_on: str) -> date | None:
    """The day it is out by: for "2027-03" the end of that month."""
    if not out_on:
        return None
    try:
        if len(out_on) == 7:
            return (date.fromisoformat(f"{out_on}-01") + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return date.fromisoformat(out_on[:10])
    except ValueError:
        return None


def wait_days(out_on: str, today: date) -> int:
    """Days until it is sent out; 0 when it is out or no date is known."""
    day = last_day(out_on)
    return max(0, (day - today).days) if day else 0


def is_long_wait(out_on: str, today: date) -> bool:
    return wait_days(out_on, today) >= LONG_WAIT_DAYS


def edition_kind(*, copies: int | None = None, numbered: bool = False, timed: bool = False, pre_order: bool = False, out_on: str = "", today: date) -> str:
    """CAPPED when a number is stated, whatever else is said. VAULT for a timed window, also when each copy gets its number ("hand-numbered
    out of the total number sold"), and for an open pre-order that is sent out in two months or more or names no day at all. UNSTATED for the
    rest: nobody says how many there are."""
    if copies or numbered and not timed:
        return CAPPED
    if timed or pre_order and (not out_on or is_long_wait(out_on, today)):
        return VAULT
    return UNSTATED


# ---- the A-List ------------------------------------------------------------------------------------------------
_JOINED_RE = re.compile(r"\s*(?:[,;/]|\s[&+]\s|\band\b|\bx\b|\bvs?\b\.?(?=\s)|\bfeat(?:uring\b|\.|\b)|\bft\b\.?|\bwith\b)\s*", re.IGNORECASE)
_CAP = "A-Z\u00c0-\u00d6\u00d8-\u00dd0-9"
_WORD = rf"(?:(?:[A-Z]\.){{2,}}[A-Z]?|[{_CAP}][^\s,.;:!?'\u2019]*)"
_WHOSE_RE = re.compile(rf"((?:{_WORD}(?:['\u2019]s(?=\s+[{_CAP}][^\s'\u2019]*['\u2019]s\s))?\s+){{0,4}}{_WORD})['\u2019]s\s")  # "Ariana Grande's 2026 studio album"
_NOBODY = frozenset(  # what a description opens with that is no artist: "Dublin's Fontaines D.C. return", "This year's best debut"
    "it he she that what who here there let today tomorrow year decade century world band duo trio group quartet singer rapper label album record country city nation "
    "london dublin manchester liverpool leeds bristol glasgow brighton sheffield birmingham cardiff belfast edinburgh nottingham newcastle norwich hull leicester coventry oxford cambridge cork galway swansea "
    "atlanta chicago detroit brooklyn nashville seattle toronto melbourne sydney berlin paris stockholm oslo copenhagen reykjavik montreal philadelphia portland austin houston memphis compton harlem la uk us nyc "
    "britain england scotland ireland wales america australia canada france germany sweden norway japan newyork losangeles southlondon eastlondon northlondon westlondon newzealand".split())
MOST_ARTISTS = 200
_LETTERS = str.maketrans({"\u00f8": "o", "\u00e6": "ae", "\u0153": "oe", "\u0142": "l", "\u00df": "ss", "\u0111": "d", "\u00f0": "d", "\u00fe": "th", "\u0131": "i"})  # those that are no letter with a mark


@lru_cache(maxsize=4096)
def _name(text: str) -> str:
    """"The Beatles" and "beatles", "Florence + The Machine" and "Florence and the Machine", "ADÉLA" and "Adela", "P!nk" and "Pink",
    "R.E.M." and "REM" are one name."""
    text = (text or "").replace("’", "'").lower().translate(_LETTERS)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode() if text.isascii() or re.search(r"[a-z]", text) else text
    text = re.sub(r"(?<=[a-z])!(?=[a-z])", "i", re.sub(r"\$(?=[a-z])|(?<=[a-z])\$", "s", text))
    text = re.sub(r"(?<![^\W_])(?:[a-z]\.){2,}(?:[a-z](?![^\W_]))?|(?<![^\W_])[a-z]\.[a-z](?![^\W_])", lambda m: m[0].replace(".", ""), text)
    text = re.sub(r"\b([a-z]{2})/([a-z]{2})\b", r"\1\2", text)  # AC/DC
    text = re.sub(r"\s*(?:&|\+)\s*", " and ", re.sub(r"'s\b", "", text))
    text = " ".join(re.findall(r"[^\W_]+", text.replace("'", "")))
    return re.sub(r"^the\s+|\s+the$", "", text)  # "Slow Country (The)" is how one shop writes it


def artist_list(text: str) -> list[str]:
    """The names a user typed, each once: one a line, for "Tyler, The Creator" has a comma of its own, or all on one line with commas between."""
    out: dict[str, str] = {}
    text = (text or "").strip()
    for part in re.split(r"[\n\r]+" if re.search(r"[\n\r]", text) else r"[;,]+", text):
        part = " ".join(part.split())[:80]
        if (key := _name(part)) and key not in out:
            out[key] = part
    return list(out.values())[:MOST_ARTISTS]


_CALL_RE = re.compile(r"^\s*[\[(]?\s*(?:pre-?\s?orders?|re-?stock(?:ed)?|back\s+in\s+stock|new(?:\s+in)?|live\s+now|rsd\s*(?:20)?\d\d|exclusive)\s*(?:[\])]\s*[:|-]?|[:|])\s*", re.IGNORECASE)  # "Pre-order: ", "[RESTOCK] ", "RSD 2027 | "


def artist_in(title: str) -> str:
    """"FLO" for "FLO - Therapy At The Club", "" when the title does not say who it is by."""
    head, dash, rest = re.sub(r"\s[–—]\s", " - ", _CALL_RE.sub("", title or "")).partition(" - ")
    return head.strip()[:120] if dash and rest.strip() else ""


def with_artist(title: str, artist: str) -> str:
    """"Ariana Grande - petal": some shops put the artist beside the title and not in it."""
    return title if not artist or _name(artist) in _name(title) else f"{artist} - {title}"


def whose(about: str) -> str:
    """The artist a description opens with, "Ariana Grande" for "Ariana Grande's 2026 studio album petal", or ""."""
    m = _WHOSE_RE.match((about or "").lstrip(" ."))
    if m is None:
        return ""
    name = re.sub(r"['\u2019]s\b", "", m[1])[:120]  # "Addison's Rae's debut album", as one shop wrote it
    return "" if _name(name).replace(" ", "") in _NOBODY or re.match(r"(?:this|last|next|the)\s", name, re.IGNORECASE) and _name(name).split()[-1] in _NOBODY else name


# Names that are words of their own: "Pink vinyl", "Blue Lines", "Heart of Gold". Found in running text only where it plainly speaks of somebody
_PLAIN_WORDS = frozenset(
    "pink blue red black white green gold silver cure band prince queen kiss europe boston chicago berlin asia heart journey yes free garbage hole blur pulp lush ride cream love doors who verve kinks jam clash "
    "cult air fun low wire television elbow doves embrace muse sleep tool train poison rush bush live angel america kansas japan oasis texas space cast shed seven dodgy "
    "wolf alice justice phoenix future common game self esteem idles shame squid wet leg sorry porches girl girls boy boys editors foals eels travis suede genesis sugar magazine curve slow".split())
_BY_RE = re.compile(r"(?:^|[\s(])(?:by|from)\s+(?:the\s+)?(?:(?!(?:to|with|of|for|in|on|at|as)\b)[\w'’.$-]+\s+){0,3}?(?:(?:(?:and|&|x)|(?:nominee|winner|winning|legends?|icons?|duo|band|trio|singer|rapper|producer|superstar|sensation)s?)\s+)?$", re.IGNORECASE)
_TITLE_OF_HONOUR_RE = re.compile(r"(?:nominees?|winners?|winning|nominated|legends?|icons?|duo|band|trio|quartet|singer|songwriter|rapper|producer|superstars?|stars?|sensations?|group|artist|act)$", re.IGNORECASE)
_NOT_BY_RE = re.compile(r"\b(?:(?:fans|members?|friends|songs|covers?|versions?|likes)\s+of|(?:produced|influenced|inspired|remix(?:e[sd])?|supported|written|covered|mixed|mastered|directed|engineered|designed|arranged)\s+by|like|than|supporting|alongside|a\s+remix\s+from|samples?|features|guests?(?:\s+(?:include|spots?\s+from|appearances?\s+(?:from|by)))?:?|riyl:?|(?:tracks|songs)\s+by|recorded\s+by|(?:reworking|music|trio|duo)\s+of|"
                        r"collaborat\w+\s+with|featuring|feat\.?|ft\.?|with)\s+(?:(?:[\w'’-]+,?\s+){0,2}|(?:(?!(?:by|from)\b)[\w'’-]+,?\s+){1,6}(?:and|&)\s+)$", re.IGNORECASE)
_WEAKLY_RE = re.compile(r"\s+(?:is|are|has|have|makes?|comes?|brings?|marks?|follows?|shares?|drops?)\b")  # what "self esteem" and "pale waves" do as well
_OPENS_RE = re.compile(  # what follows the artist a text opens with: "Sparks, brothers Ron and Russell", "Gorillaz (Damon Albarn's", not "Slipknot frontman" or "Radiohead, Portishead and"
    r"\s*,\s+(?:(?:the|a|an|aka|one|who|whose|led|fronted|formed|brothers?|sisters?|with|featuring|singer\s+and|singer-songwriter)\b|\d{1,2},|(?![^.]{0,80}\band\b)[A-Z\d])|\s+\((?=[A-Z])|\s+(?:return(?:ed|ing)|back|live|unplugged|on|at|in)\b")
_ONE_OF_THEM_RE = re.compile(  # "Slipknot frontman Corey Taylor", "from Adele and Dua Lipa songwriter Tobias", "from Adele to Dua Lipa"
    r"\s+(?:(?:and|&)\s+(?:[A-Z]\S*\s+){1,3})?(?:front\s?(?:man|woman|person)|singer|vocalist|guitarist|bassist|drummer|keyboardist|producer|songwriter|collaborator|founder|co-founder|member|fans?|tribute|covers(?!\s+[A-Z])|influenced|approved|inspired)\b")
_FROM_TO_RE = re.compile(r"\s+to\s+[A-Z]")
_OF_A_BAND_RE = re.compile(r"\b(?!(?:The|Best|Very|Music|Songs|Story|Sound|Album|LP|EP)\b)[A-Z][\w'’-]+\s+(?!(?:The|Best|Very|Music|Songs|Story|Sound|Album|Hits|LP|EP|Of|Year)\b)[A-Z][\w'’-]+\s+of\s+(?:the\s+)?$")  # "Adrianne Lenker of Big Thief"
_SENTENCE_END_RE = re.compile(r"(?<![A-Z.][A-Z])(?<!\b[A-Z])(?<!\b[Ff]eat)(?<!\b[Ff]t)(?<!\b[Vv]s)(?<!\bMr)(?<!\bMrs)(?<!\bDr)(?<!\bSt)[.!?]\s+")
_DOES_RE = re.compile(r"['\u2019]s?(?=\s)|\s+(?:returns?|releases?|are|is|have|has|announces?|shares?|presents?|delivers?|drops?|unveils?|comes?|makes?|celebrates?|follows?|marks?|unites?|brings?|reissues?|reunites?|continues?|teams?|launch(?:es)?|re-?records?)\b"
                      r"|\s+(?:[Tt]he\s+)?(?:\d{1,2}(?:st|nd|rd|th)|debut|new|latest|breakthrough|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|twelfth|classic|landmark|seminal|self-titled|sophomore|[Tt]enth|final)\s+(?:[\w-]+\s+){0,2}(?:album|EP|LP|record|single|mixtape)\b")
_WITH_ANOTHER_RE = re.compile(r"\s+(?:and|&|x)\s+[A-Z]\S*\s+(?:\S+\s+){0,2}?(?:team|link|drop|release|return|unite|join|deliver|share|announce|present|reissue|go|come)\b")  # "Drake and PARTYNEXTDOOR team up"
_COLOUR_NEXT_RE = re.compile(r"\s*(?:[&/-]|(?:vinyl|lps?|splatter\w*|marbled?|colou?red|swirl|smoke|ink|liquid|edition|disc|variant|ripple|galaxy)\b)", re.IGNORECASE)


@lru_cache(maxsize=2048)
def _names_in(text: str) -> dict[str, list[tuple[int, int]]]:
    """Every run of up to seven words, by the name it would be: "The Cure returns" holds "cure" and "cure returns"."""
    words, out = [m.span() for m in re.finditer(r"[^\s,;:()\"“”]+", text)], {}
    for i, (start, _) in enumerate(words[:60]):
        for _, end in words[i:i + 7]:
            raw = re.sub(r"['\u2019]s?$|[.!?]+$", "", text[start:end]) if not re.search(r"(?:\b\w\.){2,}$", text[start:end]) else text[start:end]
            if key := _name(raw):
                out.setdefault(key, []).append((start, start + len(raw)))
    return out


def _is_named(raw: str, typed: str) -> bool:
    """Written as a name: with capitals, or, for an artist who has none ("beabadoobee"), just as the user typed it. A name of three
    letters has to be written as the user wrote it: "FLO", not "Flo"."""
    small = {"and", "the", "of", "de", "la", "le", "y", "et", "&", "+"}
    words = [w for w in re.findall(r"[^\s/-]+", raw) if w.lower() not in small and re.search(r"\w", w)]
    if len(re.sub(r"\W", "", typed)) <= 3:
        return re.sub(r"\W", "", raw) == re.sub(r"\W", "", typed)
    return bool(words) and all(re.match(r"\W*[^\Wa-z_]", w) and not re.match(r"\W*[à-öø-ÿ]", w) for w in words) or raw in (typed, typed.rstrip("."))  # "Fred again.."


def _credited(text: str, start: int, end: int, *, one_word: bool, plain_word: bool, small: bool) -> bool:
    """Whether running text says here whose record it is."""
    before, after = _SENTENCE_END_RE.split(text[:start])[-1], text[end:]
    if _ONE_OF_THEM_RE.match(after) or _FROM_TO_RE.match(after) and re.search(r"\bfrom\s+$", before) or _OF_A_BAND_RE.search(before) or _NOT_BY_RE.search(before) and not (before.rstrip().endswith(",") and _DOES_RE.match(after)) or _COLOUR_NEXT_RE.match(after):
        return False
    lead = re.search(r"([^\s.!?]+)\s+$", before)
    longer = lead is not None and re.match(rf"[{_CAP}]", lead[1]) and not re.search(r"['\u2019]s$|[,;:)\"”]$", lead[1]) and not _TITLE_OF_HONOUR_RE.search(lead[1]) and _name(lead[1]) not in {"", "from", "by", "new", "a", "on", "for", "and"}
    if longer or one_word and re.match(rf"\s+(?!\d{{1,2}}(?:st|nd|rd|th)\b)[{_CAP}]", after):
        return False  # "Flo Rida", "Pink Floyd": somebody else's name
    opens = one_word and not plain_word and not re.search(r"\w", re.sub(r"(?i)\bthe\b", "", text[:start])) and (_OPENS_RE.match(after) or _WITH_ANOTHER_RE.match(after)) is not None  # "Gorillaz 9th studio album", "Sparks, brothers Ron and"
    does, by = _DOES_RE.match(after) is not None or opens, _BY_RE.search(before) is not None
    return does or by if plain_word or one_word or small else True


def on_list(artists: list[str], artist: str, title: str = "", about: str = "") -> str:
    """The name on the list this record is by, or "". ``artist`` decides, whole or split at "&" and "feat.": "Flo Rida" is not FLO.
    Where the title names none, its first words or the start of the description must, written as a name: "the cure" and "hot pink" are none."""
    if not artists:
        return ""
    artist, head = artist or artist_in(title), artist_in(title)  # (some shops give the record company as the maker: "Universal Music", "Queen - Queen II")
    names = {_name(artist), *(_name(part) for part in _JOINED_RE.split(artist))} - {""} if artist else set()
    if found := next((a for a in artists if head and _name(a) == _name(head)), ""):
        return found
    if found := next((a for a in artists if _name(a) in names), ""):
        return found
    about = (about or "")[:300]
    if names and len(names) == 1 and " " not in (short := next(iter(names))):  # "Miley - Bass Persuades", with Miley Cyrus in the text
        said = f" {_name(about)} "
        if found := next((a for a in artists if _name(a).startswith(f"{short} ") and f" {_name(a).split(' ', 1)[1]} " in said), ""):
            return found
    if artist and _name(artist_in(title)) == _name(artist):
        return ""  # "Artist - Title": nobody else's
    start = about[:160]
    in_title, in_text = _names_in(title or ""), _names_in(start)
    for a in artists:
        key = _name(a)
        if not key:
            continue
        one, common = " " not in key, key in _PLAIN_WORDS
        small = a == a.lower()
        for begin, end in in_title.get(key, ()):
            after = title[end:]
            if not re.sub(r"\W|^the\b", "", title[:begin], flags=re.IGNORECASE) and _is_named(title[begin:end], a) and not (one and _COLOUR_NEXT_RE.match(after)) \
                    and not (common and re.match(rf"\s+[{_CAP}]", after)) and not (small and title[begin:end] == a):
                return a
        for begin, end in in_text.get(key, ()):
            loose = not one and (_BY_RE.search(start[:begin]) or _DOES_RE.match(start[end:]) and not _WEAKLY_RE.match(start[end:]))  # "Charli xcx", "by twenty one pilots"
            named = _is_named(start[begin:end], a) or loose or one and not common and len(key) > 5 and re.match(r"['\u2019]s\s", start[end:])  # "beabadoobee's debut album"
            if named and _credited(start, begin, end, one_word=one, plain_word=common, small=small):
                return a
    return ""
