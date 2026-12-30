"""Model numbers for everything that isn't LEGO: used for the eBay search, and a caution when the model isn't certain.

LEGO without its set number is never priced (services/lego.py). Other products are still shown and alerted (user,
23 Dec: "I don't want them hidden, just take precaution"), with a plain warning to check the model first.
"""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"(?<![\w£$€/.,-])([a-z0-9]+(?:-[a-z0-9]+)*)(/\d{2}\b)?(?![\w-])", re.IGNORECASE)
_MEASURE_RE = re.compile(
    r"\d+(?:\.\d+)?(?:gb|tb|mb|mm|cm|m|km|ft\d*|in|inch|ml|cl|l|ltr|litres?|w|kw|v|a|mah|wh|kg|g|gsm|mg|lb|oz|hz|khz|mhz|ghz|"
    r"p|k|fps|mp|db|rpm|bar|psi|btu|tc|qt|x|pcs?|pk|pack|piece|ct|th|st|nd|rd|yr|yrs|s|bit|lm|dpi|mbps)|\d+x\d+\w*(?:x\d+\w*)?", re.IGNORECASE)
# "1000-Piece", "180gm", "1000-Lumen", "3200MT/s": how many or how big, not which one
_AMOUNT_RE = re.compile(r"\d+-?(?:pieces?|pcs?|gm|grams?|lumens?|mts?|watts?|volts?|inch|hours?|days?|years?|series|editions?|packs?|cards?|"
                        r"sheets?|puffs?|strong)", re.IGNORECASE)
_RUN_ON_RE = re.compile(r"(?:with|upto)\d+\w*", re.IGNORECASE)  # "with120H Playtime": a space that the shop forgot
_PLAYS_RE = re.compile(r"(?<![\w-])\d{3}h(?:rs?)?\s+(?=(?:of\s+)?(?:play|battery|listening|music))", re.IGNORECASE)  # "100H Playtime" (Canon's "054H" is a toner)
_WATCH_RE = re.compile(r"[a-z]{2}\d{4}-\d{2}[a-z]", re.IGNORECASE)  # Citizen's "AT2610-53L" and "CA4500-32A": no litres and no amps ...
_CITIZEN_RE = re.compile(r"\b(?:citizen|eco-?\s?drive)\b", re.IGNORECASE)  # ... but a "DW1234-18V" drill has its volts there
_ASIN_RE = re.compile(r"b0[a-z0-9]{8}", re.IGNORECASE)
_GAME_RE = re.compile(r"\b(?:ps\s?[345]|playstation|xbox|nintendo|switch|steam|dualsense|joy-?con)\b", re.IGNORECASE)
# "Blink-182" and "UB40" make records, not models; what plays them does have a model number
_RECORD_RE = re.compile(r"\b(?:vinyl|lps?|\dx?lp|cds?|cassette|album)\b", re.IGNORECASE)
_PLAYER_RE = re.compile(r"\b(?:turntables?|players?|record\s+decks?|stylus|cartridges?|needles?|speakers?|boombox|radio|hi-?fi|cleaner|amplifier)\b|\bLP\d", re.IGNORECASE)
_NO_MODELS = {"trading_cards", "clothes"}  # named by set or style, not by a model number
BIG_GAP = 2.5  # sold value this many times the price: more often another version than a miracle (the wrong Daily Bugle was 4x)


def model_numbers(text: str) -> list[str]:
    """Model numbers such as LU250UKT, WH-1000XM5 or XP9407 (from "XP9407/37"), best first. Not sizes or Amazon ids."""
    found: list[tuple[bool, str]] = []
    if _RECORD_RE.search(text or "") and not _PLAYER_RE.search(text):
        return []
    for m in _TOKEN_RE.finditer(_PLAYS_RE.sub(" ", text or "")):
        word = m.group(1)
        digits = sum(c.isdigit() for c in word)
        if not (3 <= digits <= 7 and any(c.isalpha() for c in word) and 4 <= len(word) <= 20):
            continue
        # "9610S" is a shaver, "100s" a count: a lone trailing unit only rules out short or round numbers
        if _MEASURE_RE.fullmatch(word) and not re.fullmatch(r"(?!19|20)\d{4}(?<!00)s", word, re.IGNORECASE) or _ASIN_RE.fullmatch(word):
            continue
        if _AMOUNT_RE.fullmatch(word) or _RUN_ON_RE.fullmatch(word):
            continue
        if not (_WATCH_RE.fullmatch(word) and _CITIZEN_RE.search(text)) and any(_MEASURE_RE.fullmatch(part) for part in word.split("-")[1:]) or re.search(r"-in-\d", word, re.IGNORECASE):
            continue
        if word.lower() not in ("insta360", *(w for _, w in found)):  # the maker: "Insta360 GO 3S" is not every camera of theirs
            found.append((bool(m.group(2)), word.lower()))
    return [w for _, w in sorted(found, key=lambda f: not f[0])]  # "I9000 shaver XP9200/30": the full code wins


def is_watch(model: str) -> bool:
    return bool(_WATCH_RE.fullmatch(model))


def mentions(model: str, text: str) -> bool:
    """The text gives exactly this model, however it is spaced ("WH-1000XM5", "WH1000XM5")."""
    parts = [p for word in model.split("-") for p in re.findall(r"[a-z]+|\d+", word.lower())]  # "Tune310C", "TUNE 310C"
    pattern = r"[-\s.]?".join(parts)
    return bool(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", (text or "").lower()))


def _titles(deal) -> list[str] | None:
    try:
        return [c.title or "" for c in deal.comps]
    except Exception:  # sold prices never loaded
        return None


def caution(deal) -> tuple[bool, str]:
    """(check before anything else, message) for a profitable-looking deal whose exact model isn't proven."""
    from app.services.lanes import is_worn
    from app.services.lego import is_lego_set
    from app.services.normalizer import _CARD_PRODUCT_RE
    from app.services.streetwear import colour_unsaid, plain_piece

    title, category = getattr(deal, "title", "") or "", getattr(deal, "category", "") or ""
    if (getattr(deal, "net_profit_gbp", 0) or 0) <= 0 or getattr(deal, "bundle_items", None):
        return False, ""
    scanned = getattr(deal, "owner_user_id", None) is not None or bool(getattr(deal, "identified_from_image", False))
    sku = (getattr(deal, "sku", "") or "").strip()
    if is_lego_set(title, getattr(deal, "brand", "") or ""):
        return False, f"⚠️ Set number read from a photo: check the box says {sku}" if scanned and sku not in ("", "N/A") else ""

    strong, message = False, ""
    if category not in _NO_MODELS and not _GAME_RE.search(title) and not _CARD_PRODUCT_RE.search(title):
        post = f"{getattr(deal, 'raw_text', '') or ''} {getattr(deal, 'buy_url', '') or ''}"
        claimed = model_numbers(title) or model_numbers(sku)
        sales = _titles(deal)
        if claimed:
            model = claimed[0].upper()
            proven = sum(mentions(claimed[0], t) for t in sales or [])
            if (getattr(deal, "raw_text", "") or "").strip() and not mentions(claimed[0], post) and not scanned:
                strong, message = True, f"⚠️ Check the model: the shop's post never says {model}. Make sure the product page does before buying"
            elif sales is not None and proven * 2 < max(len(sales), 1):
                strong, message = True, f"⚠️ Check the model: only {proven} of {len(sales)} sold listings say {model}" if sales else \
                    f"⚠️ Check the model: no sold listing found for {model}"
            elif scanned:
                message = f"⚠️ Model read from a photo: check the box says {model}"
        elif getattr(deal, "qualified", False):
            message = "⚠️ No model number given: check the shop's product matches the sold listings before buying"
    if category == "clothes" and getattr(deal, "qualified", False) and is_worn(title):
        message = "⚠️ Sizes sell for different prices: look at what yours sold for before buying"
        if colour_unsaid(title):
            message = "⚠️ The post doesn't say the colour. The price is from the cheaper half of all its plain colours: look at what this colour and your size sold for before buying"
        elif plain_piece(title):
            message = "⚠️ The post doesn't say which one of the maker's it is. The price is from the cheaper half of what fits these words: compare the pictures before buying"
    buy, sold = getattr(deal, "buy_price_gbp", 0) or 0, getattr(deal, "avg_sold_price_gbp", 0) or 0
    if buy > 0 and sold >= buy * BIG_GAP:
        gap = f"valued at {sold / buy:.1f}x the price, so open the sold listings first"
        message = f"{message}. It's {gap}" if message else f"⚠️ Check it's the same version: {gap}"
    return strong, message


def model_note(deal) -> str:
    return caution(deal)[1]
