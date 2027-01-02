"""Lead normalization, non-product chatter filtering, and 24-hour deduplication."""

from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import SeenLead
from app.schemas import IngestPayload, NormalizedLead
from app.services import card_games, streetwear
from app.services.lanes import JELLYCAT, POPMART, VINYL, held_lane, is_worn, lanes
from app.services.lego import names_lego_set, number_in_post
from app.services.monitor_embed import IN_HOUSE, branded_title, post_brand, read_monitor_post, read_price, without_brand
from app.services.prefilter import old_price

URL_REGEX = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
PRICE_REGEX = re.compile(r"(?:£\s*\d+(?:[.,]\d{1,2})?|\b\d+(?:[.,]\d{1,2})?\s*gbp\b)", re.IGNORECASE)
SKU_OR_DEAL_KEYWORDS = re.compile(
    r"\b(sku|pid|asin|ean|upc|rrp|price|restock|in\s+stock|live\s+now|checkout|atc|add\s+to\s+cart|retail|resell|profit|roi|drop|release|discount|clearance|price\s+error|code)\b",
    re.IGNORECASE,
)

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
    "ref_",
    "tag",
    "affiliate",
    "affid",
    "clickid",
    "mc_cid",
    "mc_eid",
    "igshid",
}

NON_PRODUCT_DOMAINS = {
    "discord.com",
    "discordapp.com",
    "cdn.discordapp.com",
    "media.discordapp.net",
    "tenor.com",
    "giphy.com",
}


def canonicalize_url(raw_url: str) -> str:
    """Strip trailing punctuation and tracking query parameters for reliable deduplication."""
    cleaned = raw_url.strip().rstrip(".,);]>\"'")
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return cleaned

    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_query.sort()
    normalized_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower() or "https",
            host,
            normalized_path,
            "",
            urlencode(filtered_query),
            "",
        )
    )


def _is_product_url(url: str) -> bool:
    try:
        host = (urlparse(url).netloc or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return bool(host) and host not in NON_PRODUCT_DOMAINS


# One monitor writes "$49.95" for shops whose currency it does not know. The Card Vault and Overlord Games (.co.uk) ask £49.95:
# their own pages say so (checked 23 Dec 2026). A ".uk" shop sells in pounds; for a ".com" there is no telling.
_UK_SHOP_RE = re.compile(r"https?://[^/\s]+\.uk(?=[/:?]|$)", re.IGNORECASE)
MAX_POST = 24_000  # characters; Discord allows about 10,000 in one post, embeds included
_IN_DOLLARS_RE = re.compile(r"(^|[\s~*>])\$(?=\s?\d)")


_WEB_CODE_RE = re.compile(r"&(?:#\d{1,6}|#x[0-9a-f]{1,5}|[a-z]{2,8}\d?);", re.IGNORECASE)


def without_web_codes(text: str) -> str:
    """"Pitch Black &#8211; Elite Trainer Box" the way a shop's page shows it. Its 8211 went into the eBay search and found nothing.

    Only codes closed with a semicolon: the "&reg" in a link's "&region=uk" is none. A code never starts a new line."""
    return _WEB_CODE_RE.sub(lambda m: re.sub(r"[\x00-\x1f\x7f\s]", " ", html.unescape(m[0])), text or "")


# The Argos stock checker's help text, and its list of what no shop near you has: neither is what the post is about
_NO_PRODUCT_RE = re.compile(r"\W*(?:buying\s+process|no\s+stock\s+found)\W*", re.IGNORECASE)
_HELP_TEXT = "store is showing stock"
# Office's and Offspring's monitors write maker, model and colour on lines of their own. Any other line behind a title is no part of the
# name: how many are left, the price, the day it comes out
_NAME_IN_LINES_RE = re.compile(r"\b(?:office|offspring)\.co\.uk\b", re.IGNORECASE)
_NO_COLOUR_RE = re.compile(r"[\d£$€%:!?]|\b(?:stock|left|prices?|sold|sale|deals?|friday|only|new|sizes?)\b", re.IGNORECASE)


def _whole_title(title: str) -> str:
    """"ASICS\\nGel-kayano 14 Trainers\\n\\nCream Black Silver" in one line. Only shoes and clothes, and only the model behind a bare maker or a colour."""
    name, *more = [line.strip() for line in title.split("\n") if line.strip()] or [""]
    joined = 0
    for line in more[:4]:
        said = streetwear.read(name)
        bare = said.makers and not (said.models or said.names or said.colours or said.kind)
        if not streetwear.kind_of(f"{name} {line}") or not (bare or streetwear.read(line).colours and not _NO_COLOUR_RE.search(line)):
            break
        name, joined = f"{name} {line}", joined + 1
    return "\n".join([name, *more[joined:]]) if joined else title


_SHOP_IN_TITLE_RE = re.compile(r"\s*\|\s*official\s+topps\s+store\s*$", re.IGNORECASE)  # "2026 Topps Star Wars Masterwork | Official Topps Store" was searched with "store"


def flatten_payload(payload: IngestPayload) -> tuple[str, list[str]]:
    """Combine message content and all embed fields into a unified text block and URL list."""
    sections: list[str] = []
    raw_urls: list[str] = []

    if payload.content and payload.content.strip():
        sections.append(payload.content.strip())
        raw_urls.extend(URL_REGEX.findall(payload.content))

    for idx, embed in enumerate(payload.embeds, start=1):
        embed_lines: list[str] = []
        if not embed.url and _NO_PRODUCT_RE.fullmatch(embed.title or "") and any(e.url for e in payload.embeds) \
                and ("stock" in (embed.title or "").lower() or _HELP_TEXT in (embed.description or "").lower()):
            continue
        pounds = _UK_SHOP_RE.match(embed.url or "")
        if embed.author_name:
            embed_lines.append(f"Author: {embed.author_name}")
        if embed.title:  # the maker belongs in the name: every later step (search, matching, memory) reads this line
            in_house = IN_HOUSE in f"{embed.footer_text or ''} {payload.content or ''}"
            whole = _whole_title(embed.title) if _NAME_IN_LINES_RE.search(f"{embed.url} {embed.author_name}") else embed.title
            whole = _SHOP_IN_TITLE_RE.sub("", whole) or whole
            title = streetwear.titled(without_web_codes(whole), embed.url or "", [(field.name, field.value) for field in embed.fields])  # "Tri-Ferg Hood" at Palace's own shop
            embed_lines.append(f"Title: {branded_title(title, without_web_codes(embed.author_name)) if in_house else title}")
        if embed.url:
            embed_lines.append(f"URL: {embed.url}")
            raw_urls.append(embed.url)
        if embed.description:
            embed_lines.append(f"Description: {embed.description}")
            raw_urls.extend(URL_REGEX.findall(embed.description))
        for field in embed.fields:
            if field.name or field.value:
                value = field.value
                if pounds and "price" in (field.name or "").lower() and not re.search(r"\bUSD?\b", value or ""):
                    value = _IN_DOLLARS_RE.sub(r"\1£", value or "")
                embed_lines.append(f"{field.name}: {value}".strip(": "))
                raw_urls.extend(URL_REGEX.findall(field.value))
        if embed.footer_text:
            embed_lines.append(f"Footer: {embed.footer_text}")

        if embed_lines:
            sections.append(f"[Embed {idx}]\n" + "\n".join(embed_lines))

    unified_text = without_web_codes("\n\n".join(sections))[:MAX_POST].strip()

    seen_urls: set[str] = set()
    product_urls: list[str] = []
    for u in raw_urls:
        canon = canonicalize_url(u)
        if _is_product_url(canon) and canon not in seen_urls:
            seen_urls.add(canon)
            product_urls.append(canon)

    return unified_text, product_urls


def is_likely_chatter(unified_text: str, urls: list[str], has_embeds: bool) -> bool:
    """Quick deterministic filter to discard obvious conversational chatter before calling Gemini."""
    if not unified_text:
        return True

    has_price = bool(PRICE_REGEX.search(unified_text))
    has_keywords = bool(SKU_OR_DEAL_KEYWORDS.search(unified_text))

    # Rich monitor embeds or product URLs always pass to analysis
    if urls:
        return False
    if has_embeds and (has_price or has_keywords or len(unified_text) >= 40):
        return False

    # Plain chat messages must have both a price/deal signal or reasonable product detail
    if has_price and has_keywords:
        return False
    if has_price and len(unified_text) >= 25:
        return False

    return True


# A buy price somewhere in the post: "£12.99", "12.99 GBP", "Price: 12.99", "now 7.50", a bare "12.99"
PRICE_SIGNAL_REGEX = re.compile(
    r"£\s*\d|\b\d+(?:[.,]\d{1,2})?\s*(?:gbp|quid)\b"
    r"|\b(?:price|now|was|rrp|cost|only|reduced\s+to|deal)\b\s*[:=\-]?\s*\d"
    r"|\b\d{1,5}\.\d{2}\b|\d{1,3}\s*%\s*off\b",
    re.IGNORECASE,
)


def lacks_price_signal(unified_text: str, has_images: bool) -> bool:
    """Free pre-filter before any AI call: a deal we can analyse needs a buy price in the post.

    Gemini can't find a price that isn't there (extraction runs without web search), so posts with no
    price anywhere were costing a call each for nothing. A photo can carry the price (shelf/clearance
    stickers), so photo posts with deal wording still go through.
    """
    if PRICE_SIGNAL_REGEX.search(unified_text or ""):
        return False
    if has_images and SKU_OR_DEAL_KEYWORDS.search(unified_text or ""):
        return False
    return True


# Lines that change between repeat posts of the same item (stock pings, timestamps, monitor branding)
VOLATILE_LINE_RE = re.compile(
    r"^[^\S\n]*(?:footer|author|url|stock|qty|quantity|sizes?|size\s+run|available|time|date|posted|updated|last\s+seen|"
    r"checked|views|watchers|likes|favourites|seller\s+rating|feedback|ping|pinged|powered\s+by|via|status)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_MENTION_RE = re.compile(r"<(?:@[!&]?|#|a?:\w+:)\d+>|@everyone|@here")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b|\b\d{4}-\d{2}-\d{2}t?[\d:.+z-]*", re.IGNORECASE)
_RELATIVE_RE = re.compile(r"\b\d+\s*(?:s|sec|secs|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?)\s+ago\b", re.IGNORECASE)


def content_fingerprint(unified_text: str) -> str:
    """The item's details with the noise stripped, so a reply/re-ping/cross-post of the same deal matches.

    Drops URLs, mentions, emoji, timestamps, "x mins ago", embed numbering and stock/size/footer lines; keeps the
    title, brand, model numbers and price, which is what makes it the same deal.
    """
    text = URL_REGEX.sub(" ", unified_text or "")
    text = _MENTION_RE.sub(" ", text)
    text = re.sub(r"\[embed \d+\]", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"^[^\S\n]*(?:title|description)\s*:\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)
    text = VOLATILE_LINE_RE.sub(" ", text)
    text = _TIME_RE.sub(" ", text)
    text = _RELATIVE_RE.sub(" ", text)
    text = re.sub(r"[^a-z0-9£.\s]", " ", text.lower())
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:400]


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def same_item_hashes(unified_text: str, urls: list[str], primary: str) -> list[str]:
    """Extra dedup keys beyond the primary one: the content fingerprint and every other product URL."""
    keys = [f"url:{u}" for u in urls[1:4]]
    content = content_fingerprint(unified_text)
    if len(content) >= 12:  # too little text would make unrelated posts collide
        keys.append(f"content:{content}")
    return [h for h in dict.fromkeys(_hash(k) for k in keys) if h != primary]


def build_dedup_key(unified_text: str, urls: list[str]) -> tuple[str, str | None, str]:
    """Build a stable SHA-256 deduplication hash from canonical product URL or normalized text."""
    if urls:
        canonical_url = urls[0]
        fingerprint = f"url:{canonical_url}"
    else:
        canonical_url = None
        compact = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9£.\s]", " ", unified_text.lower())).strip()
        fingerprint = f"text:{compact[:180]}"

    dedup_hash = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return dedup_hash, canonical_url, fingerprint[:255]


EXCLUDED_DOMAINS = {
    "ticketmaster.co.uk",
    "ticketmaster.com",
    "axs.com",
    "seetickets.com",
    "livenation.co.uk",
    "stubhub.co.uk",
    "viagogo.co.uk",
    "gigsandtours.com",
    "eventim.co.uk",
    "dice.fm",
    "footpatrol.com",
    "size.co.uk",
    "offspring.co.uk",
    "kickgame.co.uk",
}

# Resale sites. Monitor posts carry "StockX" quick links beside the real shop link, so these only exclude a post when
# no other shop link is present (a Panini box post with a StockX lookup link is not a sneaker post).
RESALE_LOOKUP_DOMAINS = {"stockx.com", "goat.com"}
# With a resale lookup link present, any of these words means footwear even when a shop link sits beside it.
_FOOTWEAR_WITH_RESALE_RE = re.compile(
    r"\b(?:trainers?|shoes?|jordans?|dunks?|sambas?|gazelles?|campus\s+00s|asics|new\s+balance|nike|adidas|puma|"
    r"reebok|converse|vans|crocs|slides?|sliders|foam\s+runners?|uk\s*\d{1,2}(?:\.5)?\b|size\s+run|sizes?\s*:)",
    re.IGNORECASE,
)
_NOT_A_SHOP_LINK = ("discord", "ebay.", "cdn.", "bit.ly", "tinyurl.", "keepa.", "camelcamelcamel.", "google.")

# Whole-word/phrase exclusions only: a bare "boot"/"boots" (e.g. Boots the UK retailer, "car boot", "boot camp")
# is NOT excluded; only explicit footwear phrases are.
EXCLUDED_TEXT_REGEX = re.compile(
    r"\b(?:presale\s+code|ticketmaster|seetickets|tour\s+tickets|concert\s+tickets|show\s+tickets"
    r"|air\s+jordan\s+\d+|nike\s+dunks?|air\s+max|vapormax|yeezys?|snkrs\s+drop|hoka|saucony|new\s+balance\s+\d{3,4}"
    r"|(?:football|rugby|hiking|walking|chelsea|ugg|work|safety|ankle|wellington|timberland|dr\.?\s*martens?)\s+boots?"
    r"|running\s+shoes|used\s+shoes|trainers\s+size|sneakers?|footwear)\b",
    re.IGNORECASE,
)

_WORN_RE = re.compile(r"(?:football|rugby|hiking|walking|chelsea|work|ankle|wellington)\s+boots?|sneakers?|running\s+shoes", re.IGNORECASE)

CHANNEL_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def channel_tokens(name: str) -> list[str]:
    """Split a Discord channel name like '👟│sneaker-drops' into ['sneaker', 'drops'] (emoji/separators stripped)."""
    return [t for t in CHANNEL_TOKEN_SPLIT_RE.split((name or "").lower()) if t]


# Words that don't change what a channel is about: "#general-chat" is still "general", "#events-uk" still "events"
_NEUTRAL_SUFFIXES = {"chat", "talk", "talking", "discussion", "discuss", "lounge", "banter", "room", "hangout",
                     "uk", "gb", "eu", "us", "usa", "global", "intl"}


def is_ignored_channel(channel_name: str, ignored: set[str]) -> bool:
    """Whole-token channel exclusion. A channel is about its LAST words, so an entry matches when it is the whole
    name or its trailing token run, or its leading run followed only by talk/region words.

    Examples with ignored={'general', 'shows', 'boots'}: '#general' and '#general-chat' -> True; '#tv-shows' -> True;
    '#tv-shows-merch' -> False; '#showstoppers' -> False; '#sneakers-boots' -> True; '#boots-deals' (Boots UK) -> False.
    Names are tokenised on anything that isn't a letter/digit ([-_ |·┇│] and emoji).
    """
    tokens = channel_tokens(channel_name)
    if not tokens:
        return False
    for entry in ignored:
        entry_tokens = channel_tokens(entry)
        n = len(entry_tokens)
        if not n or n > len(tokens):
            continue
        if tokens[-n:] == entry_tokens:
            return True
        if tokens[:n] == entry_tokens and all(t in _NEUTRAL_SUFFIXES for t in tokens[n:]):
            return True
    return False
    joined = "-".join(tokens)
    for entry in ignored:
        entry_tokens = channel_tokens(entry)
        if not entry_tokens:
            continue
        if "-".join(entry_tokens) == joined:
            return True
        n = len(entry_tokens)
        for i in range(len(tokens) - n + 1):
            if tokens[i : i + n] == entry_tokens:
                return True
    return False

CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "trading_cards": ("🃏", "Trading Cards"),
    "clothes": ("🧥", "Clothes & Shoes"),
    "lego_toys": ("🧱", "LEGO & Toys"),
    "retail_tech": ("🏷️", "Retail & Tech"),
    "other": ("📦", "Other Flips"),
}


def _kw_regex(words: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")s?\b", re.IGNORECASE)


_CARDS_RE = _kw_regex(("tcg", "pokemon", "pokémon", "yu-gi-oh", "yugioh", "magic the gathering", "psa 10", "psa 9", "holo", "booster", "trading card", "topps", "panini"))
_TOYS_RE = _kw_regex(("lego", "minifig", "playmobil", "funko", "hot wheels", "smyths", "squishmallow", "jellycat"))
_CLOTHES_RE = _kw_regex(("outerwear", "ralph lauren", "jacket", "coat", "hoodie", "fleece", "jumper", "polo shirt", "polo", "north face", "patagonia", "arcteryx", "arc'teryx", "carhartt", "stone island", "pyjamas", "clothing", "vest", "gilet"))
_RETAIL_RE = _kw_regex(("discount", "argos", "currys", "john lewis", "amazon", "asda", "sony", "nintendo", "playstation", "xbox", "dyson", "ninja", "apple", "samsung", "tech"))


def classify_deal_category(
    channel_name: str,
    title: str = "",
    buy_url: str = "",
    llm_category: str = "",
) -> tuple[str, str]:
    """Return (category, source_platform) for a deal."""
    ch = " ".join(channel_tokens(channel_name))
    txt = f"{ch} {(title or '').lower()}"
    url_l = (buy_url or "").lower()

    from app.services.local_marketplace import is_fb_marketplace_post

    if "vinted.co.uk" in url_l or "vinted.com" in url_l or "vinted" in ch:
        source_platform = "vinted"
    elif is_fb_marketplace_post(channel_name, title, [buy_url]):
        source_platform = "facebook_marketplace"
    else:
        source_platform = "retail"

    if is_worn(title or ""):  # "adidas x Pokémon Superstar" is a shoe
        return "clothes", source_platform
    if _CARDS_RE.search(txt):
        return "trading_cards", source_platform
    if _TOYS_RE.search(txt):
        return "lego_toys", source_platform
    if _CLOTHES_RE.search(txt):
        return "clothes", source_platform
    if llm_category in CATEGORY_LABELS:
        return llm_category, source_platform
    if _RETAIL_RE.search(txt):
        return "retail_tech", source_platform
    return "retail_tech" if source_platform in ("retail", "facebook_marketplace") else "other", source_platform


_LEGO_WORD_RE = re.compile(r"\b(?:lego|minifig(?:ure)?s?)\b", re.IGNORECASE)
_UNSEALED_RE = re.compile(
    # "used" but not "used code SAVE10"; "opened" only about the box/set, not "pre-orders opened"
    r"\b(?:(?<!\bbe\s)used(?!\s+(?:code|codes|voucher|discount|promo|with|at|on|to|for|in|the|by)\b)|pre[-\s]?owned|"
    r"box\s+opened|opened\s+(?:box|set|bags?|but)|open(?:ed)?\s+box|unsealed|no\s+box|without\s+(?:the\s+)?box|"
    r"box(?:es)?\s+missing|loose|built(?!-in)|assembled|incomplete|missing\s+(?:pieces|parts|minifig(?:ure)?s?)|job\s*lot|bulk\s+bricks?|"
    r"spares|bricks\s+only|minifig(?:ure)?s?\s+only|second[-\s]?hand|played\s+with)\b",
    re.IGNORECASE,
)


_BRICK_BUILT_RE = re.compile(r"\bbrick[-\s]built\b", re.IGNORECASE)
_DESCRIPTION_LINE_RE = re.compile(r"^Description:.*$", re.IGNORECASE | re.MULTILINE)
_BUILDING_RE = re.compile(r"\b(?:built|assembled|loose)\b", re.IGNORECASE)


def is_unsealed_lego(text: str) -> bool:
    """LEGO that isn't a sealed, boxed set (used, opened, loose, built, job lots). Only sealed LEGO is tracked."""
    text = _BRICK_BUILT_RE.sub(" ", text or "")
    if not any(host in text.lower() for host in SECOND_HAND_HOSTS):
        # a shop's blurb says "once assembled" or "built display model" about a sealed set: judge the rest of the post
        text = _DESCRIPTION_LINE_RE.sub(lambda m: _BUILDING_RE.sub(" ", m.group(0)), text)
    return bool(_LEGO_WORD_RE.search(text) and _UNSEALED_RE.search(text))


SECOND_HAND_HOSTS = ("vinted.", "depop.com", "preloved.co.uk", "gumtree.com", "facebook.com/marketplace",
                     "shpock.com", "musicmagpie", "cex.uk", "webuy.com", "backmarket", "mercari")
_SECOND_HAND_RE = re.compile(  # (a new one "can be used as a mouse", a game "can be played with three others", and "Which one gets used...")
    r"\b(?:(?<!\bbe\s)(?<!\bwhich\sone\sgets\s)used(?!\s+(?:code|codes|voucher|discount|promo|with|at|on|to|for|in|the|by)\b)|pre[-\s]?owned|"
    r"pre[-\s]?loved|second[-\s]?hand|worn(?:\s+(?:once|twice|a\s+few))?|refurb(?:ished)?|ex[-\s]?display|"
    r"box\s+opened|opened\s+(?:box|set|bags?|but)|open(?:ed)?[-\s]+box|re-?certified|unsealed|(?:(?<!\bcan\sbe\s)(?<!\bcan\salso\sbe\s)played\s+with|played\s+with(?!\s+(?:(?:up\s+to|other|two|three|four|five|six|\d{1,2})\s+){0,3}(?:others|players?|people|persons|friends|family)\b))|"
    r"spares\s+(?:or|and|&)\s+repairs?|re-?conditioned|(?:amazon|certified)\s+renewed)\b",
    re.IGNORECASE,
)
# Words that a brand-new product's description says too ("like new in minutes", "Amazon Warehouse £171"): only the lines that
# say what is for sale, in what condition and by whom are read for them, and every line for what no blurb says of a new one
_RESOLD_LINE_RE = re.compile(r"^[^\w\n]{0,8}(?:title|(?:item\s+)?condition|sold\s+(?:and\s+dispatched\s+)?by|fulfilled\s+by|seller|author|retailer|merchant|vendor|shop|store|site)\b.*$", re.IGNORECASE | re.MULTILINE)
_RESOLD_RE = re.compile(
    r"\b(?:condition|used|grade)\s*[-:]?\s*(?:very\s+good|like\s+new)\b|\bcustomer\s+returns?\s+(?:stock|unit|item|grade|pallet)|"
    r"(?:[(\[]|\s[-–]|[-–]\s)\s*(?:renewed|like\s+new(?!\s+in\b))\b|(?<!\bnot\s)(?<!-)\brenewed\s*$", re.IGNORECASE)
_NOT_FROM_RE = re.compile(r"\b(?:not|dispatched\s+from(?!\s+(?:and|&)\s+sold\s+by)|vs|versus|compare)\b.*$", re.IGNORECASE)
_LIKE_NEW_RE = re.compile(
    r"[(\[]\s?(?:amazon\s)?(?:renewed|like[\s-]new)\s?[)\]]|\s[-–|]\s?(?:renewed|like[\s-]new)\s?(?:[-–|:]\s?)?£\s?\d|"
    r"[(\[]\s?renewed\b[^()\[\]\n]{0,20}[)\]]|\brenewed\s(?:premium|unlocked)\b|"
    r"(?<!auto[\s-])(?<!subscription )(?<!is )(?<!be )\brenewed\s?[-–|:]?\s?£\s?\d|\blike[\s-]new\s+condition\b|"
    r"(?<!air )(?<!voucher )\bcondition\s?[-–:=*]{1,4}\s?(?:used\s?[-–,]?\s?)?(?:like[\s-]?new|(?:very\s)?good|acceptable|fair|renewed|open[\s-]box)\b"
    r"(?!\s+(?:for|until|till|to|through)\b)", re.IGNORECASE)
_LIKE_NEW_PRICE_RE = re.compile(r"(?<!\bas )\blike[\s-]new\s?£\s?\d", re.IGNORECASE)
_LOOKS_LIKE_RE = re.compile(r"^\W{0,8}looks\s+like\s+new\b", re.IGNORECASE)  # "Looks like new £99 price at Argos"
# Said about something else: what it is not, and the old phone that is taken in part payment
_NOT_ABOUT_IT_RE = re.compile(r"\b(?:not|non)[\s-]+(?:an?\s+)?(?:(?:refurb(?:ished)?|renewed|re-?manufactured|re-?conditioned)(?:\s*(?:,|/|\bor\b|\bnor\b|\band\b)\s*)?){1,4}|"
                              r"\b(?:comparison|reference)[ ]prices?[ ](?:(?:that[ ])?(?:i|we)[ ](?:have[ ]|'?ve[ ])?)?used\b|"
                              r"\b(?:i|we)(?:[ ]have|[ ]?['’]?ve)?[ ]used[ ](?:that|this|the|its|their)[ ](?:was|old|previous|list|full)[ ](?:prices?|rrp)[ ]as\b|"
                              r"\btrade[\s-]?in\s+(?:your|an?|any|old)\b[^.,;:|(\n–-]{0,60}", re.IGNORECASE)
_RENEWED_FIRST_RE = re.compile(r"^\W{0,8}renewed\s+(?!for\b|energy|hope|interest)\w", re.IGNORECASE)
# What a cleaner or a repair kit makes of your own things. Of anything else for sale, "like new condition" says that it is used
_CARE_RE = re.compile(r"(?<!vacuum )(?<!hoover )\b(?:clean(?:er|ers|ing|s)?|wash|polish|restor(?:er|ing|es?)|repair|sharpen(?:er|ing)?|protect(?:or|ion)?|cure|care|vax|bissell|spotclean|rug\s+doctor)\b",
                      re.IGNORECASE)
_YOUR_THINGS_RE = re.compile(r"\b(?:your|carpets|rugs|sofas?|upholstery|stairs|trainers|shoes|boots|sneakers|kniv(?:es)|decking|leather|fabrics?|clothes|floors|furniture|paintwork|worktops|patios?)\b"
                             r"[^.\n]{0,60}?\blike[\s-]new\b(?:\s+condition\b)?", re.IGNORECASE)
_TITLE_LINE_RE = re.compile(r"^\W{0,8}title\s*[-:]\s*", re.IGNORECASE)
_AMAZON_USED_RE = re.compile(r"\bamazon\s+(?:warehouse|resale)\b", re.IGNORECASE)
# ... not when it is only where a new one is sent from, what it is not, or what it is cheaper than. A price in between is the used one's own
# ("under £180 at Amazon Warehouse"), but for "vs £219 at Amazon Warehouse"
_SAID_OF = r"(?:(?:from|sold|by|at|on|the|an?|via|stock|one|of|those)\s+){0,4}amazon\s+(?:warehouse|resale)\b"
_AMAZON_NEW_RE = re.compile(
    r"(?<!sold and )(?<!sold & )\b(?:dispatche[ds]|shipped|ships|sent|delivered)\s+(?:from|by)\s*:?\s*(?:an?\s+|the\s+)?amazon\s+warehouse\b|"
    rf"\b(?:no|not|never|isn'?t|aren'?t|(?:cheaper|less|lower|better)\s+than|beats)\s+{_SAID_OF}|"
    rf"\b(?:vs\.?|versus|compared?(?:\s+(?:to|with)|\s*:)|cheaper\s+than)\s+(?:£\s?\d[\d.,]*\s+)?{_SAID_OF}", re.IGNORECASE)
# The line that says who sells it settles it, whatever else stands there
_AMAZON_SELLS_RE = re.compile(r"^\W{0,8}(?:sold\s+(?:(?:and|&)\s+dispatched\s+)?by|fulfilled\s+by|seller|retailer|merchant|vendor|shop|store|site|author)\b[^\n]{0,40}?\bamazon\s+(?:warehouse|resale)\b",
                              re.IGNORECASE)
_OTHER_PRICES_RE = re.compile(
    r"\b(?:amazon(?!\s+(?:warehouse|resale))(?:\.co\.uk|\s+uk)?|argos|currys|john\s+lewis|very|smyths|boots|ao|ebay|costco|game|tesco|asda|selfridges)\s?[-–:(]?\s?£\s?\d|"
    r"£\s?\d[\d.,]*\s+(?:(?:at|from|on)\s+)?(?:amazon(?!\s+(?:warehouse|resale))|argos|currys|john\s+lewis|very|smyths|boots|ao|ebay|costco|game|tesco|asda|selfridges)\b", re.IGNORECASE)
_PRICE_LINE_RE = re.compile(r"^\W{0,8}(?:(?:current|sale|deal|new)\s+)?price\b\s?[-:]?\s?£", re.IGNORECASE | re.MULTILINE)
_POUNDS_RE = re.compile(r"£\s?(\d[\d,]*(?:\.\d\d)?)")
_ITS_PRICE_RE = re.compile(r"^(?:\s?deals?)?\s?[-–:(|]?\s?(?:(?:for|at|now|only|just|price|is)\s){0,2}£\s?(\d[\d,]*(?:\.\d\d)?)(?![\d.]*\d)"
                           r"(?!\s*(?:less|off|cheaper|more|delivery|postage|p&p|voucher|coupon|cashback|credit|new|rrp|→|->|to)\b|\s*(?:→|->))", re.IGNORECASE)
_PRICE_BEFORE_RE = re.compile(r"£\s?(\d[\d,]*(?:\.\d\d)?)\s?(?:(?:at|from|on|via|with|@|[-–|(])\s?)?$", re.IGNORECASE)


def _pounds(found: re.Match | None) -> float | None:
    return float(found[1].replace(",", "")) if found else None


def _sold_by_amazon_resale(text: str) -> bool:
    """The returns shop is the one selling it. Only a price of its own, below the price of the post, makes it one that the post compares with."""
    own = read_price(text)[0] or _pounds(_POUNDS_RE.search(text))
    compares = own is not None and bool(_PRICE_LINE_RE.search(text) or _OTHER_PRICES_RE.search(text))
    for line in text.split("\n"):
        if not _AMAZON_USED_RE.search(line):
            continue
        line = _AMAZON_NEW_RE.sub(" ", line)
        if _AMAZON_SELLS_RE.search(line):
            return True
        for said in list(_AMAZON_USED_RE.finditer(line))[:20]:
            price = _pounds(_ITS_PRICE_RE.search(line[said.end():said.end() + 40])) or _pounds(_PRICE_BEFORE_RE.search(line[max(0, said.start() - 30):said.start()]))
            if price is None or not compares or price > own - 0.5:
                return True
    return False


def _said_like_new(text: str) -> bool:
    lines = text.strip().split("\n")
    titles = [line for at, line in enumerate(lines) if at == 0 or _TITLE_LINE_RE.match(line)]
    if any(map(_CARE_RE.search, titles)):
        text, titles = _YOUR_THINGS_RE.sub(" ", text), [_YOUR_THINGS_RE.sub(" ", line) for line in titles]
    return bool(_LIKE_NEW_RE.search(text)) or any(
        _RENEWED_FIRST_RE.search(_TITLE_LINE_RE.sub("", line)) or _LIKE_NEW_PRICE_RE.search(_LOOKS_LIKE_RE.sub(" ", line)) for line in titles)


_THE_BAND_RE = re.compile(r"\b(?:The Used|THE USED)\b|(?<=[/_+-])the[_+-]used(?=[/?#&._+-]|\s|$)")  # in the shop's link too


# "Includes game-worn patches", of a sealed box of cards: about a card inside it. A match-worn shirt stays second-hand, and so does a card pulled from a box
_CARD_MAKER_RE = re.compile(r"\b(?:topps|panini|upper\s+deck|trading\s+cards?)\b", re.IGNORECASE)
_CARD_BOX_RE = re.compile(r"\b(?:hobby|jumbo|blaster|booster|mega|value)\s+(?:box|case)(?:es)?\b", re.IGNORECASE)
_OUT_OF_A_BOX_RE = re.compile(r"\b(?:from|out\s+of|pulled|hit)\b[^.\n]{0,40}\b(?:hobby|jumbo|blaster|booster|mega|value)\s+(?:box|case)|\b(?:hobby|jumbo|blaster|booster|mega|value)\s+(?:box|case)(?:es)?\s+(?:pulls?|hits?|breaks?|exclusives?)\b|(?<![\w/])/\s?\d{1,3}\b|\b1\s?(?:/|of)\s?1\b", re.IGNORECASE)
_WORN_PATCH_RE = re.compile(r"\b(?:game|player|match|race|event)[\s-]+(?:worn|used)\b(?!\s+(?:shirts?|jerseys?|boots?|kits?|gloves?|helmets?|suits?)\b(?!\s+(?:cards?|relics?|patch(?:es)?|swatch(?:es)?|per\s+box)\b))", re.IGNORECASE)


def _is_box_of_cards(text: str) -> bool:
    """The box is what is sold: it stands in the title, or heads a line of its own."""
    lines = [line.strip(" *_#•-") for line in text.splitlines() if line.strip()]
    title = next((line for line in lines if line.startswith("Title:")), lines[0] if lines else "")
    return bool(_CARD_MAKER_RE.search(text)) and not _OUT_OF_A_BOX_RE.search(title if _CARD_BOX_RE.search(title) else text) and (bool(_CARD_BOX_RE.search(title)) or any(map(_CARD_BOX_RE.match, lines)))


def is_second_hand(text: str, urls: list[str] | None = None) -> bool:
    """A second-hand listing (Vinted, Depop, used/pre-owned/refurbished...). Only brand-new stock is tracked."""
    text = text or ""
    if _THE_BAND_RE.search(title := _title_line(text)) and VINYL in lanes(title):  # "The Used - In Love and Death Vinyl LP"
        text = _THE_BAND_RE.sub(" ", text)
    for u in urls or []:
        low = (u or "").lower()
        if any(h in low for h in SECOND_HAND_HOSTS):
            return True
    text = _NOT_ABOUT_IT_RE.sub(" ", text)
    if _is_box_of_cards(text):
        text = _WORN_PATCH_RE.sub(" ", text)
    if _SECOND_HAND_RE.search(text) or _said_like_new(text) or _AMAZON_USED_RE.search(text) and _sold_by_amazon_resale(text):
        return True
    first = text.strip().split("\n", 1)[0]
    return any(_RESOLD_RE.search(_NOT_FROM_RE.sub("", line)) for line in {first, *_RESOLD_LINE_RE.findall(text)})


# Single trading cards (Pokémon etc.) are not tracked: one card number sells for anything from £2 to £200, so
# sold-price checks mislead. Sealed product (ETBs, booster boxes/bundles, tins, collections) is fine.
_CARD_WORD_RE = re.compile(
    r"\b(?:pok[eé]mon|tcg|trading\s+cards?|cards?|yu-?gi-?oh|mtg|magic\s+the\s+gathering|one\s+piece|lorcana|"
    r"topps|panini|charizard|pikachu)\b",
    re.IGNORECASE,
)
# A card number ("125/197", "SV-P 123", "TG05/TG30") or a grade always means a single card. "Expected 01/01/2027" is a date.
_CARD_NUMBER_RE = re.compile(
    r"\b(?:(?!\d{1,2}\s*/\s*\d{1,2}\s*/\s*(?:20)?\d\d\b)(?<!\d/)(?<!\d\s/\s)\d{1,3}\s*/\s*\d{2,3}|tg\d{2}\s*/\s*tg\d{2}|sv-?p\s*\d{1,3}|swsh\d{3})\b", re.IGNORECASE)
_GRADED_RE = re.compile(r"\b(?:psa|bgs|cgc|ace)\s*(?:\d{1,2}(?:\.5)?|gem\s*mint)\b|\bgraded\b|\bslab(?:bed|s)?\b",
                        re.IGNORECASE)
_SINGLE_WORD_RE = re.compile(
    r"\b(?:singles?(?![\s-]+player\b(?!\s+(?:cards?(?!\s+(?:games?|battler))|inserts?|promo|parallel)))|full\s+art|alt(?:ernate)?\s+art|illustration\s+rare|special\s+illustration|secret\s+rare|"
    r"hyper\s+rare|holo\s+rare|reverse\s+holo|gold\s+star|card\s+lots?|(?<!\btcg[\s+-])(?<!\btcg%20)binder|(?:ex|gx|vmax|vstar|v)\s+card)\b",
    re.IGNORECASE,
)
# "Family Card Game, 2-5 Players: it all starts with a single tree" is no card. "A single near mint card" is one, whatever game it is from
_FAMILY_GAME_RE = re.compile(r"\b(?:family|board|party|strategy)\s+(?:card\s+)?games?\b|\b\d\s?-\s?\d{1,2}\s+players\b", re.IGNORECASE)
_A_SINGLE_THING_RE = re.compile(r"\ba\s+single\s+(?!(?:[^\s.!?\n]+\s+){0,5}?\W?(?:[\w-]+/)?(?:cards?|[a-z]{2,4}\d{2}-\d{2,3}|scr|foils?|holos?|rares?|copy|mint|rookie|promo|refractor|parallel|slab)\b)(?=[a-z])", re.IGNORECASE)
_SEALED_TCG_RE = re.compile(
    r"\b(?:etbs?|elite\s+trainer|booster\s+(?:box|boxes|bundles?|packs?|display|case)|display\s+box|tins?|"
    r"collections?|upc|blister|build\s*(?:&|and)\s*battle|premium|starter\s+decks?|deck\s+box|sealed|"
    r"advent\s+calendar|binder\s+collection|poster\s+box|mini\s+tins?|stacking\s+tin|bundle)\b",
    re.IGNORECASE,
)


_SPORTS_CARDS_RE = re.compile(r"\b(?:topps|panini|merlin|match\s+attax|premier\s+league|uefa|champions\s+league|football|formula\s*(?:1|one)|"
                              r"f1|nba|nfl|ufc|bundesliga|la\s+liga)\b", re.IGNORECASE)
_SEASON_RE = re.compile(r"\b(?:20)?(\d\d)\s?[/-]\s?(?:20)?(\d\d)\b")


def season_as_word(text: str) -> str:
    """"Topps Chrome 24/25 Hobby Box" with its season as one word ("s2425"): two years in a row, not a card's number.

    Only for sports cards: a Pokémon "24/25" is a card."""
    t = text or ""
    if not _SPORTS_CARDS_RE.search(t) or re.search(r"\b(?:pok[eé]mon|one\s+piece|lorcana)\b", t, re.IGNORECASE):
        return t
    return _SEASON_RE.sub(lambda m: f"s{m[1]}{m[2]}" if 10 <= int(m[1]) <= 40 and int(m[2]) == int(m[1]) + 1 else m[0], t)


# "Comes with an art card", "incl. download card": nothing to do with trading cards
_NO_TRADING_CARD_RE = re.compile(r"\b(?:(?:game[\s-]*)?key|gift|download|lyric|credit|debit|loyalty|advantage|greetings?|birthday|thank[\s-]you|(?<!alt )(?<!alternate )(?<!full )art)\s+cards?\b",
                                 re.IGNORECASE)
_NAMES_CARDS_RE = re.compile(r"\b(?:pok[eé]mon|tcg|trading\s+cards?|yu-?gi-?oh|mtg|magic\s+the\s+gathering|lorcana|topps|panini|charizard|pikachu|"
                             r"one\s+piece\s+(?:card|tcg|op))\b", re.IGNORECASE)
_PRINT_RE = re.compile(r"\b(?:(?:art|screen|giclee|gicl[eé]e|fine\s+art|signed)\s?-?\s?prints?|lithographs?|screenprints?|gicl[eé]es?)\b", re.IGNORECASE)


def _numbered_thing(text: str) -> bool:
    """A record, book, print or blind box: "No. 123/500" is its number and "1/144" the chance of the secret one, no card's number."""
    title = _title_line(text)
    return bool(held_lane(title) or _PRINT_RE.search(title)) and not _NAMES_CARDS_RE.search(text)


_SHOP_META_LINE_RE = re.compile(
    r"(?im)^\s*(?:Author|Shop|Site|Store|Retailer|Seller|Website|Merchant)\s*:.*$"
)


def is_single_card(text: str, urls: list[str] | None = None) -> bool:
    """A single (or graded) trading card: not tracked. Sealed TCG product is allowed."""
    t = _NO_TRADING_CARD_RE.sub(" ", season_as_word(text))
    if not _CARD_WORD_RE.search(t) and not any("pokemoncenter.com" in (u or "").lower() for u in urls or []):
        return False
    graded_scope = URL_REGEX.sub(" ", _SHOP_META_LINE_RE.sub(" ", t))
    if _GRADED_RE.search(graded_scope):
        return True
    if _numbered_thing(text or ""):
        return False
    if _FAMILY_GAME_RE.search(t) and not _NAMES_CARDS_RE.search(t):
        t = _A_SINGLE_THING_RE.sub(" ", t)
    has_number = bool(_CARD_NUMBER_RE.search(t))
    if _SEALED_TCG_RE.search(t) and not has_number:
        return False
    return has_number or bool(_SINGLE_WORD_RE.search(t))


# eBay "tracker" posts ("Pokemon 30th Booster Bundle SOLD!") report what just sold on eBay: the only link is that eBay
# listing and the price quoted is retail, so there is nothing to buy at that price. They are price data, not deals.
_TRACKER_SOLD_RE = re.compile(r"\bSOLD\s*!|\bjust\s+sold\b|\bsold\s+for\b", re.IGNORECASE)


def is_ebay_tracker_post(text: str, urls: list[str], channel_name: str = "") -> bool:
    """A post whose product links are all eBay listings and which reports a sale (or comes from a *tracker* channel)."""
    product = [u for u in urls or [] if "discord" not in (u or "").lower()]
    if not product or not all("ebay." in (u or "").lower() for u in product):
        return False
    channel = (channel_name or "").lower()
    return bool(_TRACKER_SOLD_RE.search(text or "")) or "tracker" in channel


# Shoes whose post never says "shoes": the pitch codes on football boots, model names, and the shop's own link
_BOOT_CODE_RE = re.compile(r"(?i:\b(?:nike|adidas|puma|new\s+balance|umbro|lotto|diadora|mizuno|asics|skechers|under\s+armour|"
                           r"pantofola|concave|kappa|joma)\b)[^\n]*\b(?:FG|SG|AG|TF|MG)\b")
_SHOE_MODEL_RE = re.compile(
    r"\b(?:(?:adidas|originals)\s+(?:\w+\s+){0,2}(?:gazelle|samba|campus|spezial|superstar|stan\s+smith|sl\s*72|rivalry|tokyo|"
    r"f50|predator|copa)|nike\s+(?:\w+\s+){0,2}(?:air\s+(?:force|max)|dunk|tiempo|mercurial|phantom|cortez|p-?6000)|"
    r"new\s+balance\s+(?:\w+\s+){0,2}(?:\d{3,4}r?|furon|tekela|trn)\b|converse\s+(?:chuck|all\s+star|weapon|pro\s+leather|one\s+star)|"
    r"vans\s+(?:womens\s+|mens\s+|kids\s+)?(?:ua|old\s+skool|knu|authentic|era|sk8|classic)|chuck\s+(?:70|taylor))", re.IGNORECASE)
_SHOE_LINK_RE = re.compile(r"[/-](?:boots|trainers|shoes|sneakers|sandals|sliders|loafers|footwear)(?=[/?#-]|$)", re.IGNORECASE)
_SIZED_CLOTHES_RE = re.compile(
    r"\b(?:t-?shirts?|shirts?|jerseys?|jackets?|vests?|hood(?:ie|y|ies)|sweat(?:er|shirt|pant)s?|jumpers?|cardigans?|dress(?:es)?|skirts?|"
    r"skorts?|jeans|trousers|culottes|joggers|leggings|shorts|tracksuits?|blazers?|coats?|gilets?|polos?|blouses?|tote|"
    r"(?:cross-?body|shoulder)\s+bag)\b", re.IGNORECASE)
_SPORTSWEAR_SHOPS = ("prodirectsport.", "prodirectsoccer.")


_NOT_SHOES_RE = re.compile(r"\b(?:back\s?packs?|bags?|rucksacks?|holdalls?|caps?|hats?|beanies?|wallets?|purses?|belts?|socks?|scarf|scarves|gloves?|"
                            r"(?:track|tank|crop|training)\s*tops?)\b", re.IGNORECASE)


def _title_line(text: str) -> str:
    # not "^\s*": from every blank line that would read all the blank lines behind it
    m = re.search(r"^[^\S\n]*Title:\s*(.+)$", text or "", re.IGNORECASE | re.MULTILINE)
    return m.group(1) if m else (text or "")[:160]


def _own_name(text: str) -> str:
    """The product's name without the maker flatten_payload put before it: a Polo Ralph Lauren wallet is no polo shirt."""
    return without_brand(_title_line(text), post_brand(text))


# "Jellycat Cordy Roy Fox in a Jumper", "Labubu Sneaker Head": what the toy wears. Shoes and clothes with the toy on them are still that
_FOR_PEOPLE_RE = re.compile(
    r"\b(?:nike|adidas|jordans?|vans|converse|crocs|puma|reebok|asics|ugg|timberland|dr\.?\s*martens?|skechers|new\s+balance|moon\s+boots?|uniqlo|"
    r"men'?s|women'?s|ladies|adults?|size\s+(?:x{0,3}[sml]|x+l|uk|eu|\d)|uk\s?\d{1,2}|age\s+\d|"
    r"(?<!in )(?<!in a )(?<!with )(?<!wearing )(?<!wearing a )(?:t-?shirts?|hood(?:ie|y|ies)|sweat(?:er|shirt|pant)s?|joggers|leggings|tracksuits?|jeans|jerseys?|pyjamas?|trainers|slippers))\b",
    re.IGNORECASE)


def _is_toy(title: str) -> bool:
    return bool(lanes(title) & {JELLYCAT, POPMART}) and not _FOR_PEOPLE_RE.search((title or "").replace("’", "'"))


# A shoe maker's name together with a word for shoes, or for one of its models: refused even when LEGO or Pokémon is named as well
_SHOE_MAKER_RE = re.compile(
    r"\b(?:nike|adidas|puma|reebok|asics|vans|converse|new\s+balance|air\s+jordans?|ugg|timberland|(?:dr|doc)s?\.?\s*martens?|crocs|skechers|birkenstocks?|clarks|sorel|"
    r"joules|kickers|red\s+wing|merrell|salomon|superga|fitflop|havaianas|hey\s?dude|moon\s+boots?|muck\s+boots?|(?<!hungry )caterpillar|le\s+chameau|aigle|barbour|"
    r"(?<!monster )(?<!demon )(?<!bounty )(?<!witch )hunter(?=.*\b(?:boots?|well(?:y|ies|ingtons?))\b))\b", re.IGNORECASE)
_SHOE_WORD_RE = re.compile(
    r"\b(?:boots?|booties|clogs?|well(?:y|ies|ingtons?)|slip-?\s?(?:ins?|ons?)|trainers|sneakers?|sandals?|slides|sliders?|loafers?|shoes?|slippers?|flip-?\s?flops?|"
    r"brogues?|espadrilles?|plimsolls?)\b", re.IGNORECASE)
# These makers sell next to nothing else, so a model or a size will do. A football is a size 5 as well
_ONLY_SHOES_RE = re.compile(
    r"\b(?:(?:dr|doc)s?\.?\s*martens?\b.*\b(?:1460|1461|2976|jadon|sinclair)|ugg\b.*\b(?:classic|tasman|tazz|disquette|neumel|mini|short|tall)|"
    r"(?:(?:dr|doc)s?\.?\s*martens?|ugg|timberland|crocs|skechers|birkenstocks?|clarks|sorel)\b.*\b(?:uk\s?\d{1,2}|sizes?\s?(?:uk\s?)?\d{1,2}))\b", re.IGNORECASE)
_BY_THE_SHOE_RE = re.compile(  # with a shoe maker's name on it, but no shoe
    r"\b(?:figures?|figurines?|plush|dolls?|toys?(?!\s+story)|funko|building\s+(?:set|toy|kit)|puzzle|jigsaw|poster|print|book|key\s?(?:rings?|chains?)|jibbitz|charms?|laces|insoles?|cleaner|cleaning|"
    r"polish|protector|spray|care\s+kit|eau\s+de|ed[tpc]|\d+\s?ml|fragrance|perfume|after\s?shave|deodorant|shower|gift\s+set|towels?|bottle|ball|balls)\b", re.IGNORECASE)
_LEGO_SET_RE = re.compile(r"\blego\b.*\b\d{5}\b|\b\d{5}\b.*\blego\b", re.IGNORECASE)  # "LEGO Nike Dunk 43008" is made of bricks
# "Vans x One Piece Old Skool", "adidas x LEGO Ultraboost DNA": a collaboration that names only the model. "LEGO adidas Superstar" is the set
_COLLABORATION_RE = re.compile(
    r"^(?!\W*lego\b).*\b(?:old\s+skool|sk8-?\s?(?:hi|low|mid)|slip-?\s?on|chuck\s+(?:70|taylor)|all\s+star\s+(?:hi|low|ox)|ultra\s?boost|nmd|superstar|samba|gazelle|campus|spezial|"
    r"stan\s+smith|forum\s+(?:low|mid|hi)|rs-?\s?x|speedcat|club\s+c|instapump|gel-?\s?(?:lyte|kayano|nimbus|1130)|air\s+(?:force|max|jordan|presto)|(?:sb\s+)?dunk|cortez|"
    r"new\s+balance\s+(?:\w+\s+){0,2}\d{3,4}r?)\b", re.IGNORECASE | re.DOTALL)
_CHEMIST_RE = re.compile(r"(?:\b(?:at|from|in|via|exclusive\s+to)\s+|@\s?|£\s?[\d.,]+\s+)boots\b|\bboots(?:\.com|\s+(?:the\s+)?(?:uk\b(?!\s*(?:sizes?|\d))|chemist|pharmacy|advantage|opticians|exclusive))", re.IGNORECASE)
_SHOE_SITE_RE = re.compile(r"(?:^|\.)(?:drmartens|timberland|crocs|ugg|birkenstock|skechers|clarks|hunterboots|sorelfootwear|sorel)\.(?:co\.uk|com|eu)$")


def _by_a_shoe_maker(title: str) -> bool:
    """"Dr. Martens 1460 Smooth Leather Lace Up Boots", "Crocs Classic Clog Pokemon Pikachu". Not "Adidas Gift Set at Boots", nor a LEGO set of a shoe."""
    title = _CHEMIST_RE.sub(" ", title[:300])
    if not _SHOE_MAKER_RE.search(title) or _LEGO_SET_RE.search(title) or _BY_THE_SHOE_RE.search(title) or _NOT_SHOES_RE.search(title) or _SIZED_CLOTHES_RE.search(title):
        return False
    return bool(_SHOE_WORD_RE.search(title) or _ONLY_SHOES_RE.search(title) or _COLLABORATION_RE.search(title))


def _on_a_shoe_site(urls: list[str]) -> bool:
    return any(_SHOE_SITE_RE.search(re.sub(r"^https?://|[/?#:].*$", "", u.strip().lower(), flags=re.DOTALL)) for u in urls or [])


# Boots the chemist, not boots: "/deals/no7-gift-set-at-boots-4507123", "boots.com/boots-advent-calendar"
_AT_BOOTS_RE = re.compile(r"(?<=[/-])(?:(?:at|from|in|via|exclusive-to)-(?:the-)?boots|boots-(?:com|chemist|pharmacy|advantage|star-gifts?|opticians))(?=[/?#-]|$)", re.IGNORECASE)
# "boots-uk" is as often a pair of boots for the UK: the chemist only when the post says so
_BOOTS_UK_RE = re.compile(r"(?<=[/-])boots-(?:uk|app|online|stores?)(?=[/?#-]|$)", re.IGNORECASE)


def _shoe_link(url: str, at_boots: bool = False) -> bool:
    try:
        parts = urlparse(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    path = _AT_BOOTS_RE.sub("", _BOOTS_UK_RE.sub("", parts.path) if at_boots else parts.path)
    if host == "boots.com" or host.endswith(".boots.com"):
        path = re.sub(r"(?<=/)boots(?=[/-]|$)", "", path, flags=re.IGNORECASE)  # "/boots-vitamin-c", its own brand. Not "/lotto-solista-adult-boots"
    return bool(_SHOE_LINK_RE.search(path))

# The post says that the chemist sells it: "/boots-wash-bag-10385120" then names the shop, not footwear
_WORN_FROM_BOOTS_RE = re.compile(r"\b(?:well(?:y|ies|ingtons?)|trainers|sneakers?|sandals?|loafers?|shoes|slippers?|flip-?\s?flops?|espadrilles?|plimsolls?|clogs)\b", re.IGNORECASE)
_SOLD_BY_BOOTS_RE = re.compile(r"^\s*(?:Retailer:\s*Boots\s*$|URL:\s*https?://(?:www\.)?boots\.com/)", re.IGNORECASE | re.MULTILINE)


def is_footwear_post(text: str, urls: list[str]) -> bool:
    title = _title_line(text)
    if _by_a_shoe_maker(title):
        return True
    if re.search(r"\b(?:lego|pok[eé]mon|funko|hot\s+wheels|barbie|dolls?|soft\s+toys?|plush\s+toys?|plushies?|action\s+figures?)\b", title, re.IGNORECASE) or _is_toy(title):
        return False
    own = _own_name(text)  # "Classic Backpack" by Vans is not the shoe "Vans Classic"
    if _BOOT_CODE_RE.search(title) or (_SHOE_MODEL_RE.search(title) and (
            own == title or not (_NOT_SHOES_RE.search(own) or _SIZED_CLOTHES_RE.search(own)))):
        return True
    named = _CHEMIST_RE.sub(" ", title)
    if _SOLD_BY_BOOTS_RE.search(text or ""):
        named = re.sub(r"^\s*boots\b", " ", named, flags=re.IGNORECASE)  # "Boots Hot Water Bottle", its own brand
        if _WORN_FROM_BOOTS_RE.search(named) and not _BY_THE_SHOE_RE.search(named) and not _NOT_SHOES_RE.search(named):
            return True  # "Scholl Pescura Heel Sandals". Not its insoles, shoe spray or slipper socks
    no_shoe = not _SHOE_WORD_RE.search(named) and not _SHOE_MAKER_RE.search(title)
    if no_shoe and _SOLD_BY_BOOTS_RE.search(text or ""):
        return False
    return any(_shoe_link(u, no_shoe and bool(_CHEMIST_RE.search(title))) for u in urls if u.startswith("http"))


def is_clothing_post(text: str, urls: list[str]) -> bool:
    """Sized clothing: hard to price from sold listings, so the weaker channels' posts of it are not worth a search."""
    if names_lego_set(text) and number_in_post(text, urls):  # "LEGO Maleficent's and Cruella De Vil's Dresses" (43262) is a set
        return False
    return bool(_SIZED_CLOTHES_RE.search(_own_name(text)) and not _is_toy(_title_line(text))) or any(s in u.lower() for u in urls for s in _SPORTSWEAR_SHOPS)


# Card and collectible products are never shoes, whatever quick links, "Sizes:" lines or footers the monitor adds
_CARD_PRODUCT_RE = re.compile(
    r"\b(?:trading\s+cards?|card\s+game|tcg|hobby\s+box|(?:booster|blaster|value|mega|jumbo)\s+(?:box|bundle|pack|display|tin)s?|"
    r"elite\s+trainer|etb|boosters?|starter\s+deck|commander\s+decks?|panini|prizm|topps|bowman|pok[eé]mon|yu-?gi-?oh|"
    r"magic\s*:?\s+the\s+gathering|lorcana|riftbound|dragon\s*ball|one\s+piece|gundam|digimon|lego)\b", re.IGNORECASE)
_CARD_CHANNEL_RE = re.compile(r"\b(?:tcg|pokemon|panini|topps|mtg|one-piece|lorcana|riftbound|dragonball|yugioh|gundam|pbandai|pkc)\b", re.IGNORECASE)


# "Lorcana - Into the Inkdark Prerelease Monday 8th February 2027 6pm", £30: a seat at a shop's table. Only these words: a "Champions League"
# box, a "Bowman Draft" and an "event exclusive" have their hour in the title too, the one they come out at
_EVENT_RE = re.compile(r"\b(?:pre-?\s?release|tournament)\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(r"(?<!black )\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.IGNORECASE)
_CLOCK_RE = re.compile(r"\b(?:1[0-2]|0?[1-9])(?:[:.][0-5]\d)?\s?[ap]\.?m\b|\b(?:1\d|2[0-3]):[0-5]\d\b", re.IGNORECASE)
_NO_SEAT_RE = re.compile(
    r"\b(?:box(?:es)?|packs?|boosters?|bundles?|tins?|decks?|kits?|cases?|displays?|sets?|collections?|trove|etbs?|elite|sleeves|playmats?|binders?|promos?|figures?|plush|lego|"
    r"hobby|jumbo|blaster|raffles?|ballot|draw|pre-?\s?orders?|restocks?|drops?|live|launch(?:es)?|exclusives?|steelbook|vinyl|lp|ps[45]|switch|xbox|"
    r"battle|funko|pop|warhammer|albums?|stickers?|blisters?|multipacks?|editions?|companion|replica|book|martial\s+arts)\b", re.IGNORECASE)


# "Pokemon Flowing Fists Pre-Release Event Entry", and "Pokémon TCG Flowing Fists Pre-release - 23/01/2027": a card game's pre-release with nothing behind it but the day
_ENTRY_RE = re.compile(r"\b(?:event|tournament|pre-?\s?release)\s+(?:entry|tickets?)\b", re.IGNORECASE)
_PRERELEASE_DAY_RE = re.compile(r"\bpre-?\s?release\W+\d{1,2}[/.]\d{1,2}[/.](?:20)?\d\d\W*$", re.IGNORECASE)


def _is_an_event(text: str) -> bool:
    """An evening at a card shop, by its day and its hour: a ticket, whatever the monitor calls it. Only a post with a title says so clearly."""
    title = m.group(1) if (m := re.search(r"^[^\S\n]*Title:\s*(.+)$", text or "", re.IGNORECASE | re.MULTILINE)) else ""
    return bool(all(rx.search(title) for rx in (_EVENT_RE, _WEEKDAY_RE, _CLOCK_RE)) or _ENTRY_RE.search(title)
                or _PRERELEASE_DAY_RE.search(title) and card_games.is_card_game(title) and not card_games.form(title.lower())) and not _NO_SEAT_RE.search(title)


_TICKET_RE = re.compile(r"\b(?:presale\s+code|ticketmaster|seetickets|(?:tour|concert|show)\s+tickets)\b", re.IGNORECASE)
# Who sells flights, beds, seats and cashback, by the shop a deal site names. "£20 Bonus Cashback on £100+ Spend at Argos" took a paid search
_NO_GOODS_SHOP_RE = re.compile(
    r"^[^\S\n]*Retailer:\s*((?:skyscanner|google\s+flights|easyjet|ryanair|jet2\w*|british\s+airways|wizz\s+air|tui|booking\.com|expedia|lastminute|loveholidays|on\s+the\s+beach|airbnb|"
    r"hotels\.com|trip\.com|travelodge|premier\s+inn|(?:the\s+)?trainline|lner|avanti|eurostar|european\s+sleeper|national\s+express|megabus|flixbus|seascanner|p&o|quidco|top\s?cashback|airtime|(cineworld|odeon))\b[^\n]*)",
    re.IGNORECASE | re.MULTILINE)
_CINEMA_SEAT_RE = re.compile(r"\b(?:(?<!\bno )tickets?|films|unlimited(?!\s+(?:members?|refills?)))\b", re.IGNORECASE)  # a cinema sells cups and popcorn buckets too, and those are collected
_SHOE_SHOPS = {"footpatrol.com", "size.co.uk", "offspring.co.uk"}  # of the addresses above, those that sell shoes at the shop's price. (Kick Game asks what collectors pay)
TICKETS, SHOES = "tickets", "shoes"
ORDINARY_SHOES = "ordinary_shoes"  # why a post was left out, as against "excluded_category" for tickets and events


def _what_it_is(unified_text: str, urls: list[str], channel: str = "") -> tuple[str, str]:
    """(what kind of thing the app does not deal in, or "", what says so)."""
    title = _title_line(unified_text)
    if _is_an_event(unified_text):
        return TICKETS, "a seat at an event"
    if (m := _NO_GOODS_SHOP_RE.search(unified_text)) and (not m[2] or _CINEMA_SEAT_RE.search(title)):
        return TICKETS, f"sold by {m[1].strip()[:60]}"
    if (own := re.findall(r"^URL:\s*(\S+)", unified_text, re.MULTILINE)) and all("hotukdeals.com/vouchers/" in u.lower() for u in own):  # the post's own page. Anywhere else it is where a product's code comes from
        return TICKETS, "a voucher and no product"
    toy = _is_toy(title)
    if _CARD_PRODUCT_RE.search(title) or _CARD_CHANNEL_RE.search(channel or ""):
        m = None if _LEGO_SET_RE.search(title[:300]) else EXCLUDED_TEXT_REGEX.search(title)
        why = f"title says {m.group(0)!r}" if m else "looks like shoes" if _by_a_shoe_maker(title) or _on_a_shoe_site(urls) else ""
        return (TICKETS if m and _TICKET_RE.search(title) else SHOES if why else ""), why
    resale, shops = "", False
    for u in urls:
        try:
            host = (urlparse(u).netloc or "").lower()
        except ValueError:
            continue
        if host.startswith("www."):
            host = host[4:]
        if host in EXCLUDED_DOMAINS or _SHOE_SITE_RE.search(host) or "/snkrs" in u.lower():
            return (TICKETS if host in EXCLUDED_DOMAINS - _SHOE_SHOPS else SHOES), f"link to {host}"
        if host in RESALE_LOOKUP_DOMAINS:
            resale = host
        elif host and not any(t in host for t in _NOT_A_SHOP_LINK):
            shops = True
    if resale and not shops:
        return TICKETS, f"{resale} link and no shop link"
    if (m := _TICKET_RE.search(unified_text)):
        return TICKETS, f"text says {m.group(0)!r}"
    if resale and not toy and (m := _FOOTWEAR_WITH_RESALE_RE.search(unified_text)):
        return SHOES, f"{resale} link with {m.group(0)!r}"
    if (m := EXCLUDED_TEXT_REGEX.search(unified_text)) and not (toy and _WORN_RE.fullmatch(m.group(0))):
        return SHOES, f"text says {m.group(0)!r}"
    return (SHOES, "looks like shoes") if is_footwear_post(unified_text, urls) else ("", "")


def worn_edge(unified_text: str, urls: list[str]) -> str:
    """Why these shoes or clothes may sell for more than they cost, or "" when they are ordinary ones (services/streetwear.py)."""
    from app.services.fast_price import read_plain_post

    title = _title_line(unified_text)
    if not is_worn(title):
        return ""
    post = read_monitor_post(unified_text, urls)
    if (post is None or not post.title) and (typed := read_plain_post(unified_text, urls)) is not None and is_worn(typed.title):
        post, title = typed, typed.title  # by a person: "Travis Scott x Air Jordan 1 Low - £139.99", and the link below
    return streetwear.edge(title) if post is None else streetwear.edge(title, post.price, old_price(post, unified_text))


def why_excluded(unified_text: str, urls: list[str], channel: str = "", *, any_shoes: bool = True) -> str:
    """What marks this post as a ticket or as shoes that nobody pays more for, or "" when nothing does.

    ``any_shoes`` False: shoes stay out whatever they sell for (the auctions, by the owner's rule of 25 Dec)."""
    what, why = _what_it_is(unified_text, urls, channel)
    if what == SHOES and any_shoes and "used shoes" not in why.lower() and worn_edge(unified_text, urls):
        return ""
    return why


def is_excluded_category(unified_text: str, urls: list[str], channel: str = "") -> bool:
    """Filter out show/event tickets, and shoes that sell for no more than the shop asks."""
    return bool(why_excluded(unified_text, urls, channel))


IMAGE_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|heic)(?:$|[?#])", re.IGNORECASE)


def collect_image_urls(payload: IngestPayload, limit: int = 6) -> list[str]:
    """Listing photos: embed images first (the monitor's product shot), then thumbnails and image attachments."""
    candidates: list[str] = []
    for embed in payload.embeds:
        candidates.append(embed.image_url)
    for embed in payload.embeds:
        candidates.append(embed.thumbnail_url)
    candidates.extend(a for a in payload.attachments if IMAGE_EXT_RE.search(a or ""))
    seen: set[str] = set()
    out: list[str] = []
    for url in candidates:
        url = (url or "").strip()
        if url.startswith("https://") and url not in seen:
            seen.add(url)
            out.append(url)
    return out[:limit]


def normalize_ingest_payload(payload: IngestPayload) -> tuple[NormalizedLead | None, str | None]:
    """Normalize payload and return (NormalizedLead, None) or (None, ignore_reason)."""
    unified_text, urls = flatten_payload(payload)
    if is_excluded_category(unified_text, urls, payload.channel_name):
        return None, ORDINARY_SHOES if _what_it_is(unified_text, urls, payload.channel_name)[0] == SHOES else "excluded_category"
    if is_unsealed_lego(unified_text):
        return None, "unsealed_lego"
    from app.services.local_marketplace import is_birmingham_location, is_fb_marketplace_post

    if is_fb_marketplace_post(payload.channel_name, unified_text, urls):
        if not is_birmingham_location(unified_text, payload.channel_name):
            return None, "fb_marketplace_not_birmingham"
    elif is_second_hand(unified_text, urls):
        return None, "second_hand"
    if is_single_card(unified_text, urls):
        return None, "single_card"
    if is_ebay_tracker_post(unified_text, urls, payload.channel_name):
        return None, "ebay_tracker"
    if is_likely_chatter(unified_text, urls, has_embeds=bool(payload.embeds)):
        return None, "non_product_chatter"
    image_urls = collect_image_urls(payload)
    if lacks_price_signal(unified_text, has_images=bool(image_urls)):
        return None, "no_price"

    dedup_hash, canonical_url, fingerprint = build_dedup_key(unified_text, urls)
    lead = NormalizedLead(
        guild_name=payload.guild_name,
        channel_name=payload.channel_name,
        channel_id=payload.channel_id,
        timestamp=payload.timestamp or datetime.now(timezone.utc).isoformat(),
        unified_text=unified_text,
        urls=urls,
        canonical_url=canonical_url,
        dedup_hash=dedup_hash,
        item_fingerprint=fingerprint,
        image_urls=image_urls,
        extra_hashes=same_item_hashes(unified_text, urls, dedup_hash),
    )
    return lead, None


def is_duplicate_within_24h(db: Session, dedup_hash: str | list[str]) -> bool:
    """Return True if any of the given dedup hashes was recorded in the last 24 hours."""
    hashes = [dedup_hash] if isinstance(dedup_hash, str) else list(dedup_hash)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    # Opportunistic cleanup of expired entries older than 48h
    prune_cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
    db.execute(delete(SeenLead).where(SeenLead.created_at < prune_cutoff))

    existing = db.execute(
        select(SeenLead.id).where(
            SeenLead.dedup_hash.in_(hashes),
            SeenLead.created_at >= cutoff,
        ).limit(1)
    ).scalar_one_or_none()
    return existing is not None


def claim_lead_if_new(db: Session, lead: NormalizedLead) -> bool:
    """Atomically check-and-record a lead for 24h dedup in ONE transaction. Returns False if it was already seen.

    Prune, check and insert (primary + same-item keys) share a single SQLite transaction that is committed once or
    rolled back as a whole, and run synchronously with no await in between, so on the single-process asyncio server
    two concurrent identical posts cannot both pass.
    """
    try:
        if is_duplicate_within_24h(db, [lead.dedup_hash, *lead.extra_hashes, *_own_keys(lead)]):
            db.rollback()
            return False
        record_seen_lead(db, lead, commit=False)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def dedup_with_price(lead: NormalizedLead, price: float) -> None:
    """Let the same page through again within 24 hours when its price is a different one."""
    lead.dedup_hash = hashlib.sha256(f"{lead.dedup_hash}|{price:.2f}".encode()).hexdigest()
    lead.extra_hashes = []


def forget_seen_lead(db: Session, lead: NormalizedLead) -> None:
    """This post never got its check and will come again: it must not count as a repeat of itself."""
    db.execute(delete(SeenLead).where(SeenLead.dedup_hash.in_([lead.dedup_hash, *lead.extra_hashes])))
    db.commit()


def _own_keys(lead: NormalizedLead) -> list[str]:
    """This offer in this channel only, whichever of its links or wordings comes again."""
    return [hashlib.sha256(f"{lead.channel_name}|{h}".encode()).hexdigest() for h in dict.fromkeys((lead.dedup_hash, *lead.extra_hashes))]


def leave_for_others(db: Session, lead: NormalizedLead) -> None:
    """This channel's post may not be searched for: the same offer in another channel still may, and is no repeat of it.
    The channel's own reposts still are."""
    db.execute(delete(SeenLead).where(SeenLead.dedup_hash.in_([lead.dedup_hash, *lead.extra_hashes]),
                                      SeenLead.channel_name == lead.channel_name))  # another channel may have it by now
    if not is_duplicate_within_24h(db, _own_keys(lead)):
        for key in _own_keys(lead):
            db.add(SeenLead(dedup_hash=key, canonical_url=lead.canonical_url, item_fingerprint=lead.item_fingerprint, channel_name=lead.channel_name))
    db.commit()


def take_for_all(db: Session, lead: NormalizedLead) -> None:
    """This offer has been priced: it is a repeat in every channel from now on, also when its claim had been given up."""
    if not is_duplicate_within_24h(db, [lead.dedup_hash, *lead.extra_hashes]):
        record_seen_lead(db, lead, commit=False)


def record_seen_lead(db: Session, lead: NormalizedLead, *, commit: bool = True) -> SeenLead:
    """Persist a SeenLead entry for 24-hour deduplication."""
    entry = SeenLead(
        dedup_hash=lead.dedup_hash,
        canonical_url=lead.canonical_url,
        item_fingerprint=lead.item_fingerprint,
        channel_name=lead.channel_name,
    )
    db.add(entry)
    for extra in lead.extra_hashes:  # so a later repost matching on content or another URL is caught too
        db.add(SeenLead(dedup_hash=extra, canonical_url=lead.canonical_url,
                        item_fingerprint=lead.item_fingerprint, channel_name=lead.channel_name))
    if commit:
        db.commit()
    return entry
