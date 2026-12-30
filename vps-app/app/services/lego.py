"""LEGO is priced by its set number, never by its name.

23 Dec 2026: a shop sold "Lego Super Heroes Marvel Daily Bugle" (set 76342, 781 pieces) without giving a number. The
valuation filled in 76178, the retired 3,772-piece Daily Bugle, and priced it at £425. The user bought it.

So: the number must come from the shop's own post (or be read off the box in a photo), the eBay search is
"lego <number>", only sales with that number in the title count, and with no number there is no price and no alert.

The same day two light kits "for Lego 10274", at £55 and £68, were valued at the £202 the Ghostbusters car itself sells for.
So a post for something made for a set is told apart from the set first (``is_accessory``) and never gets the set's price.
No list of words is complete, so a title that only might be one (``may_be_accessory``) is not alerted when the set's price
looks too good for it: it waits for the hourly Claude check.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.services.price_basis import realistic_of

MIN_SALES = 2
ACCESSORY = "This is an accessory for a LEGO set, not the set itself, so the set's sold prices say nothing about it."
NO_NUMBER = "LEGO set number not given, so it can't be priced safely: different sets share the same name. Check the number on the box."

_LEGO_RE = re.compile(r"\blegos?\b", re.IGNORECASE)
_GAME_RE = re.compile(r"\b(?:ps\s?[345]|playstation\s?[345]|xbox|(?:nintendo\s+)?switch(?:\s+2)?\s+(?:game|edition)|pc\s+game)\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?<![\w.,£$€#/])(\d{4,6})(?:-1)?(?![\w%]|[.,]\d)(?!\s*(?:pcs?|pieces?|parts|bricks|piece)\b)", re.IGNORECASE)
_SLUG_RE = re.compile(r"(?<![a-z0-9])(\d{5})(?![a-z0-9])", re.IGNORECASE)
_TITLE_RE = re.compile(r"^[^\S\n]*(?:\*\*)?Title:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_LABELLED_RE = re.compile(r"\b(?:set|model|item|product)\s*(?:no|num|number|#)\.?\s*[:#]?\s*(\d{4,6})\b", re.IGNORECASE)
_NOT_THE_SET_RE = re.compile(
    r"\b(?:light(?:ing)?\s+(?:kit|set)|led\s+(?:kit|light)|display\s+(?:stand|case)|instructions?|manual|box\s+only|empty\s+box|"
    r"wall\s+(?:mount|bracket)|dust\s+(?:cover|case)|acrylic|stickers?\s+(?:only|sheet|set)|liver(?:y|ies)|decals?|(?:for|fits)\s+(?:the\s+)?lego|minifig(?:ure)?s?\s+(?:only|from)|spares?|no\s+(?:box|minifig\w*)|incomplete|compatible|job\s*lot|bundle)\b",
    re.IGNORECASE)

# "Light Kit for LEGO 10274", "compatible with Lego", but not "a gift for LEGO Star Wars fans"
_FOR_LEGO_RE = re.compile(
    r"\b(?:for|fits?|fitting|suits|compatible(?:\s+with)?|works\s+with|to\s+fit)\s+(?:use\s+with\s+)?(?:(?:the|your|all|any|most|official|genuine)\s+)?$",
    re.IGNORECASE)
_FANS_RE = re.compile(r"(?:\s+[\w'&-]+){0,3}\s+(?:fans?|lovers?|collectors?|builders?|enthusiasts?)\b", re.IGNORECASE)
_SET_LEFT_OUT_RE = re.compile(
    r"(?<!starter )(?<!course )(?<!train )\b(?:legos?|set|model|bricks?|blocks?|building\s+kit)\s*(?:is\s+|are\s+)?not\s+(?:be\s+)?(?:included?|supplied)\b"
    r"|\bnot\s+includ(?:ed?|ing)\s+(?:the\s+|any\s+)?(?:legos?|set|model|bricks?|blocks?|building)\b"
    r"|\b(?:no|without|excluding|excludes)\s+(?:the\s+|any\s+)?(?:legos?|set|bricks?|building\s+(?:set|blocks?))\b|\b(?:lights?|leds?)\s+(?:kit\s+)?only\b", re.IGNORECASE)
# They make light kits and display cases for sets, and no sets
_MAKERS_RE = re.compile(
    r"\b(?:light\s*my\s*bricks|bri(?:ck|k)s?max|game\s+of\s+bricks|lightailing|kyglaring|vonado|yeabricks|geament|locolee|joy\s*mags|brick\s+loot|"
    r"wicked\s+brick|idisplayit|toybricks|tree\s+dazzler)\b", re.IGNORECASE)
# Another maker's bricks sold on LEGO's name. "LEGO Clone Trooper" is Star Wars
_COPY_RE = re.compile(r"\blego[\s-]*(?:compatible|style|alternative|type|clone(?!\s+(?:troop|command|wars|captain|shock|scout|pilot|turbo|walker|force)))\b|\b(?:alternative|similar)\s+to\s+lego\b|\b(?:not|clone|non)[\s-]+(?:a\s+|genuine\s+|official\s+)?lego\b",
                      re.IGNORECASE)
# "Turntable for Eiffel Tower LEGO 10307"
_NOUN = (r"(?:lights?|lighting|leds?|lamps?|stands?|mounts?|brackets?|hangers?|turntables?|motors?|remotes?|stickers?|decals?|cases?|covers?|frames?|shel(?:f|ves)|racks?|holders?|"
         r"vases?|upgrades?|parts|spares?|bases?|baseplates?|plaques?|mats?|posters?|manuals?|instructions?|protectors?|showcases?|cabinets?)")
_NOUN_FOR_LEGO_RE = re.compile(rf"\b{_NOUN}\b[^,|–-]{{0,30}}?\s(?:for|fits?|to\s+fit)\s+(?:[^\s,|]+\s+){{0,5}}$", re.IGNORECASE)
# Things sold for a set. A real set can come with one ("with Display Stand"), and says so
_MADE_FOR_SETS_RE = re.compile(
    r"\b(?:light(?:s|ing)?\s+(?:kit|set|strip)s?|light\s?-?\s?up\s+kits?|lightkits?|(?:lamp|illumination)\s+kits?|led\s+(?:kit|set|strip|light|lighting)s?|led\s+\w+\s+kits?|"
    r"display\s?(?:case|cabinet|shel(?:f|ves)|rack|frame|mount)s?|display\s+base\s?plates?|show\s?cases?|"
    r"acrylic|perspex|plexiglass|dust\s?-?\s?(?:cover|case|proof)s?|wall\s+(?:mount|bracket|hanger)s?|mounting\s+(?:kit|bracket)s?|3d\s+print(?:ed)?|"
    r"sticker\s+(?:set|sheet|pack|kit)s?|stickers?\s+(?:only|for)|instructions?\s+(?:only|manual|book(?:let)?s?|for)|(?:manual|box|case|stand|minifig(?:ure)?s?)\s+only|empty\s+box|"
    r"replacement|spare|motori[sz]ation|motor\s+(?:upgrade\s+)?kits?|(?:upgrade|rc)\s+kits?|moc|play\s?mat|number\s+plates?|plaque\s+stickers?)\b"
    r"|\b(?:lights?|lighting|leds?|stickers?)(?:\s+(?:remote(?:\s+control)?|sound|classic|basic|deluxe|version|usb|pirelli))*\s*$", re.IGNORECASE)
_OR_PART_OF_ONE_RE = re.compile(r"\b(?:display\s+(?:stand|box|plinth|riser)|(?:vertical|angled|tilted|tilt)\s+stand|decal|livery\s+sticker)(?:e?s)?\b", re.IGNORECASE)
_WORD = r"(?:\s+(?:[a-z][a-z0-9'’-]*|\d\d?))"  # no set numbers: "& Hogwarts 76419 Display Case" is a case
_COMES_WITH_RE = re.compile(rf"(?:\bwith|\bw/|\bincl(?:udes?|uding)?\.?|\bfeatur(?:es|ing)|\bplus|\bfree){_WORD}{{0,3}}(?:\s+(?:and|&){_WORD}{{0,2}})?\s*$", re.IGNORECASE)
_LISTED_RE = re.compile(rf"(?:\bwith|\bw/|\bincl(?:udes?|uding)?\.?|\bfeatur(?:es|ing)|\bplus|\bfree|\band|[,&+–-]){_WORD}{{0,3}}\s*$", re.IGNORECASE)
_STAND_LISTED_RE = re.compile(rf"(?:[|(/]|\bon){_WORD}{{0,3}}\s*$", re.IGNORECASE)  # "| Display Stand |", "(Display Stand & Nameplate)", "on Angled Stand"
_INCLUDED_RE = re.compile(rf"{_WORD}{{0,3}}\s+(?:is\s+|are\s+)?included\b", re.IGNORECASE)
_MINIFIGURE_CASE_RE = re.compile(r"\bminifigures?\b.*\bseries\b|\bseries\s+\d+.*\bminifigures?\b|\bof\s+(?:20|36|60)\b", re.IGNORECASE)
# In the description only what no real set says about itself
_BODY_RE = re.compile(r"\b(?:light(?:ing)?|led)\s+kits?\s+(?:only\s+)?(?:for|compatible\s+with)\b[^\n]{0,60}\blego|\b(?:lego|building)\s+(?:set|model|bricks?)\s+(?:is\s+|are\s+)?not\s+includ",
                      re.IGNORECASE)
# Words an accessory's title always has one of. Real sets have them too ("Ice Cream Stand", "with Light Brick")
_DOUBT_RE = re.compile(rf"\b(?:{_NOUN}|compatible|clone(?!\s+(?:troop|command|wars|captain|shock|scout|pilot|turbo|walker|force))|custom|building\s+blocks|protective|wall\s+(?:display|stand)|storage|table|wheels|extension|rc|key\s?rings?|key\s?chains?|print|tiles|box|chrome|ceiling|wheel\s+sets?|hanging\s+(?:kit|wire|mount|bracket)|minifig(?:ure)?s\s+only)\b",
                       re.IGNORECASE)
# These sell sets, not other firms' light kits. (Amazon, Debenhams, B&Q and the like also list other sellers' goods)
_SELLS_SETS_RE = re.compile(r"//(?:[\w-]+\.)*(?:argos|smythstoys|johnlewis|lego|currys|very|asda|sainsburys|selfridges|harrods|hamleys|zavvi|boots|costco|waterstones|next|toysrus|"
                            r"houseoffraser|thetoyshop|jadlamracingmodels)\.", re.IGNORECASE)


# Named after a dash or comma these are the product ("LEGO 76419 Hogwarts Castle - LED Light Kit USB Powered"), not a part of it
_NEVER_A_FEATURE_RE = re.compile(r"(?:(?:lights?|lighting|leds?)\s+(?:\w+\s+)?(?:kit|strip)|light\s?-?\s?up\s+kit|lightkit|dust|wall\s+(?:mount|bracket)|acrylic|perspex)", re.IGNORECASE)
_CASE_RE = re.compile(r"(?:show\s?case|display\s?(?:case|cabinet))s?\b(?!\s+set)", re.IGNORECASE)


def _comes_with_it(text: str, m: re.Match, first: int, listed: bool, typed: bool = False) -> bool:
    """The set comes with this thing: "with Display Stand", "+ FREE light kit", "display stand included"."""
    before, after = text[:m.start()], text[m.end():]
    if m.start() <= first:
        return False
    return bool((_LISTED_RE if listed else _COMES_WITH_RE).search(before) or _INCLUDED_RE.match(after)
                # "LEGO 21335 Lighthouse Set, LED Light and Rotating Lens": named among a numbered set's features
                or (first == 0 and _NUMBER_RE.search(before) and _LISTED_RE.search(before) and not _NEVER_A_FEATURE_RE.match(text[m.start():])
                    and (typed or not _CASE_RE.match(text[m.start():])) and len(re.findall(r"[a-z]{3,}", after, re.IGNORECASE)) >= 2))


def is_accessory(title: str, brand: str = "", *, typed: bool = False) -> bool:
    """Something made for a LEGO set and not a set: a light kit, display case, wall mount, sticker sheet, another maker's copy...

    ``typed``: a sentence somebody wrote ("£220 for LEGO Technic 42143"), where "for LEGO" alone means nothing."""
    text = " ".join(f"{brand} {re.sub(r'[®™©]', ' ', title or '')}".split())
    first = _LEGO_RE.search(text)
    if first is None:
        return False
    if _SET_LEFT_OUT_RE.search(text) or _MAKERS_RE.search(text) or _COPY_RE.search(text):
        return True
    before = text[:first.start()]
    made_for = _FOR_LEGO_RE.search(before)
    if made_for and typed and re.match(r"for\b", made_for.group(0), re.IGNORECASE):
        made_for = None
    if re.search(r"\bexpansion\s+sets?\b", before, re.IGNORECASE):
        made_for = None  # "Expansion Set for LEGO Super Mario"
    if (made_for or _NOUN_FOR_LEGO_RE.search(before)) and not _FANS_RE.match(text, first.end()):
        return True
    for m in _MADE_FOR_SETS_RE.finditer(text):
        if not _comes_with_it(text, m, first.start(), listed=bool(re.match(r"(?:lights?|lighting|stickers?)\b[^k]*$", m.group(0), re.IGNORECASE)), typed=typed) \
                and not ("sticker" in m.group(0).lower() and re.search(r"\bdots\b", text, re.IGNORECASE)):
            return True
    return any(not (_comes_with_it(text, m, first.start(), listed=True, typed=typed)
                    or (m.start() > first.start() and _STAND_LISTED_RE.search(text[:m.start()]))) for m in _OR_PART_OF_ONE_RE.finditer(text)
               if not (m.group(0).lower().startswith("display box") and _MINIFIGURE_CASE_RE.search(text)))


def _named_line(text: str) -> str:
    """The line of a post without a title that names the LEGO product: not the lines around it."""
    lines = [re.sub(r"https?://\S+", " ", line) for line in (text or "").splitlines()]
    return next((line[:200] for line in lines if _LEGO_RE.search(line)), "")


def post_is_accessory(text: str) -> bool:
    """``is_accessory`` for a whole post: judged on its title, or on the line that names the product when it has none."""
    titles = _TITLE_RE.findall(text or "")
    if not titles:
        return is_accessory(_named_line(text), typed=True)
    return is_accessory(titles[0]) or (bool(_LEGO_RE.search(titles[0])) and bool(_BODY_RE.search(text)))


def may_be_accessory(title: str, url: str = "") -> bool:
    """No rule says this is an accessory, but no list of words is complete: its title has a word they use, and the shop is
    not one that sells only sets. Such a post must not be alerted on the set's price alone when that looks too good."""
    text = re.sub(r"[®™©]", " ", title or "")
    first = _LEGO_RE.search(text)
    if first is None or _SELLS_SETS_RE.search(url or ""):
        return False
    return any(not (m.start() > first.start() and _COMES_WITH_RE.search(text[:m.start()])) for m in _DOUBT_RE.finditer(text))


def is_lego_set(title: str, brand: str = "") -> bool:
    """A LEGO product that has a set number (not a LEGO video game)."""
    return bool(_LEGO_RE.search(f"{brand} {title}")) and not _GAME_RE.search(title or "")


def _pick(text: str) -> str:
    found = [n for n in _NUMBER_RE.findall(text or "") if not (len(n) == 4 and n[:2] in ("19", "20"))]
    return next((n for n in found if len(n) == 5), found[0] if found else "")


def number_in(*texts: str) -> str:
    """The set number written in the first of these short texts that has one, or ""."""
    return next((n for n in map(_pick, texts) if n), "")


# This number is not for sale here: the present, the set it can be put together with, the shop's own. (Free delivery is no present.)
_MENTIONED_RE = re.compile(r"\b(?:free(?!\s+(?:uk\s+)?(?:delivery|postage|shipping|returns?|p\s?&\s?p|c\s?&\s?c|click|collect))|gwp|gift\s+with\s+purchase|works\s+with|goes\s+with|needs|requires|compatible\s+with|replaces|sku|item\s+(?:no|number|code)|product\s+code)\b[^,;/|£\d]{0,40}\d{5}\b", re.IGNORECASE)


def names_two_sets(title: str) -> bool:
    """"Venator 75441 £42, Munchlax 72150 £36": the price of one must never be compared with what another sells for."""
    said, head = ({n for n in _NUMBER_RE.findall(t) if len(n) == 5} for t in (title or "", _MENTIONED_RE.sub(" ", title or "")))
    return is_lego_set(title) and len(head or said) > 1


def number_in_post(text: str, urls: list[str] | None = None) -> str:
    """The set number the shop itself gave: in the title, next to the word LEGO, labelled, or in the product link."""
    plain = re.sub(r"https?://\S+", " ", text or "")
    titles = _TITLE_RE.findall(plain)
    near = [m.group(0) for m in re.finditer(r"\blego\b[^\n]{0,120}", plain, re.IGNORECASE)]
    if number := number_in(*titles, *near):
        return number
    if m := _LABELLED_RE.search(plain):
        return m.group(1)
    for url in [*(urls or []), *re.findall(r"https?://[^\s)>\]]+", text or "")]:
        if "lego" in url.lower() and not re.search(r"ebay\.|stockx\.|google\.|bricklink\.|/search|[?&](?:q|s|_nkw|keywords)=", url, re.IGNORECASE):
            if m := _SLUG_RE.search(url):
                return m.group(1)
    return ""


def names_lego_set(text: str) -> bool:
    """The post's product is a LEGO set: judged on its title, or on its first lines when it has none."""
    titles = _TITLE_RE.findall(text or "")
    head = titles[0] if titles else re.sub(r"https?://\S+", " ", text or "")[:160]
    return is_lego_set(head)


def sale_is_of(number: str, sale_title: str) -> bool:
    """This sale is of exactly that set: its number is in the title, no other set's is, and it isn't an accessory."""
    text = sale_title or ""
    if not re.search(rf"(?<!\d){re.escape(number)}(?!\d)", text) or _NOT_THE_SET_RE.search(text):
        return False
    others = {n for n in _NUMBER_RE.findall(text) if len(n) == 5} - {number}
    return not others


def set_query(query: str) -> tuple[str, str]:
    """("lego 76342", "76342") for a LEGO search that names a set; the search unchanged and "" for anything else."""
    number = number_in(query) if is_lego_set(query) and not is_accessory(query) else ""
    return (f"lego {number}", number) if number else (query, "")


def not_priced_here(title: str, brand: str, number: str, post: str = "") -> str:
    """Why a LEGO product has no price, in words for the user: ``enforce`` would call it worth £0. "" for a set with its number, and for anything else."""
    if not is_lego_set(title, brand):
        return ""
    return "things made for a LEGO set are not priced here" if is_accessory(title) or post_is_accessory(post) else "" if number else "a LEGO set needs its number, and none could be read"


DEEP_DISCOUNT_PCT = 40.0
DEEP_DISCOUNT_MIN_RRP = 50.0
DEEP_DISCOUNT_MIN_ROI = 15.0


def deep_discount_pct(buy_price: float, post_text: str | None = None) -> float | None:
    """Discount % off RRP when a LEGO post states a clear 'was' price >= £50 above the buy price."""
    if not buy_price or buy_price <= 0 or not post_text:
        return None
    from app.services.monitor_embed import read_monitor_post
    from app.services.prefilter import old_price

    post = read_monitor_post(post_text)
    was = old_price(post, post_text) if post is not None else None
    if not was or was < DEEP_DISCOUNT_MIN_RRP or was <= buy_price:
        return None
    return round((was - buy_price) / was * 100.0, 1)


def enforce(analysis, runtime, post_text: str | None = None, urls: list[str] | None = None):
    """Hold a finished valuation to the set number, whoever made it (AI, photo or Claude). Returns the same analysis.

    post_text: the shop's own words. A number that isn't in them was guessed. None for a photo of the box."""
    from app.services.payouts import FeeConfig, compute_payout_matrix
    from app.services.price_basis import classify_single
    from app.services.research import calculate_uk_roi

    if analysis is None:
        return None
    ext, res = analysis.extracted, analysis.research
    if ext.is_bundle or not is_lego_set(ext.title, ext.brand):
        return analysis
    number = number_in_post(post_text, urls) if post_text is not None else number_in(f"LEGO {ext.sku}", ext.title)
    accessory = is_accessory(ext.title) or (post_text is not None and post_is_accessory(post_text))
    if accessory:
        number = ""
    kept = [c for c in res.comps if number and sale_is_of(number, c.title)]
    dropped = len(res.comps) - len(kept)
    disc_pct = deep_discount_pct(ext.buy_price_gbp or 0.0, post_text) if (number and not accessory) else None
    deep_leeway = bool(disc_pct is not None and disc_pct >= DEEP_DISCOUNT_PCT)
    reason = ""
    if accessory:
        reason = ACCESSORY
    elif not number:
        reason = NO_NUMBER
    elif len(kept) < MIN_SALES and not (deep_leeway and len(kept) >= 1):
        reason = f"Fewer than {MIN_SALES} recent sales with set number {number} in the title, so its value isn't proven."
    if not dropped and not reason and not deep_leeway:
        if number:
            ext.search_query, ext.sku = f"lego {number}", number
        return analysis
    res.comps = kept
    res.comps_rejected += dropped
    res.price_confidence = ""  # judged again from the sales that are left (worker.build_deal_from_analysis)
    if dropped or not res.avg_sold_price_gbp:
        res.avg_sold_price_gbp = realistic_of(kept)[0] if kept else 0.0
    if number:
        ext.search_query, ext.sku = f"lego {number}", number
        guessed = number_in(ext.title)
        if guessed and guessed != number:
            ext.title = ext.title.replace(guessed, number)
    res.price_basis, res.price_basis_note = classify_single(
        kept, query=ext.search_query, model="" if res.model_used.startswith("eBay UK sold listings") else "LEGO set number check")
    if dropped:
        res.price_basis_note += f" {dropped} sale{'s' if dropped != 1 else ''} " + \
            ("left out." if accessory else "without this set number left out.")
    if deep_leeway and len(kept) == 1:
        res.price_basis_note = (
            f"{res.price_basis_note} Deep LEGO discount ({disc_pct:.0f}% off RRP) — only 1 verified sale, check eBay UK sold before buying."
        ).strip()
    cashback = getattr(runtime, "default_cashback_pct", 0.0) or 0.0
    eff_min_roi = min(runtime.min_roi_pct, DEEP_DISCOUNT_MIN_ROI) if deep_leeway else runtime.min_roi_pct
    roi = calculate_uk_roi(
        buy_price_gbp=ext.buy_price_gbp, avg_sold_price_gbp=res.avg_sold_price_gbp, fee_pct=runtime.platform_fee_pct,
        shipping_gbp=analysis.roi.shipping_gbp, min_roi_pct=eff_min_roi,
        min_net_profit_gbp=runtime.min_net_profit_gbp, cashback_pct=cashback)
    if reason:
        roi = replace(roi, qualified=False, disqualification_reason=reason)
    analysis.roi = roi
    analysis.payout = compute_payout_matrix(roi.buy_price_gbp, roi.avg_sold_price_gbp, FeeConfig.from_settings(runtime), cashback_pct=cashback)
    return analysis


def check_bundle_item(item) -> None:
    """One LEGO set inside a bundle: worth nothing to us until its number and its sales are proven."""
    if not is_lego_set(item.name, item.brand):
        return
    number = "" if is_accessory(item.name) else number_in(f"LEGO {item.identifier}", item.name)
    item.comps = [c for c in item.comps if number and sale_is_of(number, c.title)]
    item.est_price_gbp = realistic_of(item.comps)[0] if item.comps else 0.0
    item.price_source = "ebay_sold" if len(item.comps) >= MIN_SALES else "ai_estimate" if item.comps else ""


def recheck_stored(session_factory) -> dict:
    """Profitable LEGO deals already stored whose set number the shop never gave, or that are an accessory priced as the
    set: marked unproven. Safe to repeat."""
    from sqlalchemy import select

    from app.models import Deal

    counts = {"checked": 0, "unproven": 0}
    with session_factory() as db:
        for deal in db.execute(select(Deal).where(Deal.qualified.is_(True), Deal.title.ilike("%lego%"))).scalars():
            if deal.owner_user_id is not None or deal.bundle_items or not (deal.raw_text or "").strip() or not is_lego_set(deal.title, deal.brand):
                continue
            counts["checked"] += 1
            if is_accessory(deal.title) or post_is_accessory(deal.raw_text):
                deal.qualified, deal.is_gem, deal.disqualification_reason = False, False, ACCESSORY
                counts["unproven"] += 1
                continue
            said = number_in_post(deal.raw_text, [deal.buy_url] if deal.buy_url else [])
            claimed = number_in(deal.title, f"LEGO {deal.sku}")
            if said and (not claimed or claimed == said):
                continue
            deal.qualified, deal.is_gem = False, False
            deal.disqualification_reason = f"The shop's post gives set {said}, not {claimed}." if said else NO_NUMBER
            counts["unproven"] += 1
        db.commit()
    return counts
