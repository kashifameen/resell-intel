"""Sealed trading card games (Pokémon, One Piece, Magic, Yu-Gi-Oh!, Lorcana...): what sort of thing a title sells.

One set is sold as a pack, a booster box, a bundle, a tin and an Elite Trainer Box at very different prices, and eBay finds them
all with the same words. A £5 pack was matched to £150 booster boxes until 23 Dec 2026. So the form must agree, and the names that
sellers spell in several ways ("OP-18"/"OP18", "MTG"/"Magic The Gathering", "Yu-Gi-Oh!"/"Yugioh") are made one.
Sports and film cards (Topps, Panini) have their own rules in card_box.py.
"""

from __future__ import annotations

import re
from typing import Callable

_GAME_RE = re.compile(
    r"\b(?:pok[eé]mon|one\s+piece|dragon\s*ball|digimon|gundam|union\s+arena|weiss\s+schwarz|lorcana|riftbound|star\s+wars\s*:?\s+unlimited|"
    r"flesh\s+and\s+blood|yu[\s-]?gi[\s-]?oh|yugioh|magic\s*:?\s*(?:the\s+)?gathering|mtg|tcg|ccg|card\s+game|"
    r"booster\s+(?:box|pack|bundle|display|case)|boosters|(?:collector|play|draft|set|extra|premium|sleeved)\s+booster|starter\s+deck|commander\s+deck|"
    r"magic(?=\s*:.*\bbundle\b|.*\b(?:scene\s+box|beginner\s+box|secret\s+lair)\b)|"  # (not "Magic Mixies Bundle")
    r"magic(?=\s*:.*\bstarter\s+kit\b)|elite\s+trainer|etb)\b", re.IGNORECASE)
_NOT_A_GAME_RE = re.compile(r"\blego\b|\b(?:serum|seat|cushion|cable|jump\s+starter|vaccine|signal|"
                            r"puzzles?|jigsaw|model\s+kit|plush|funko|tamagotchi|figuarts)\b", re.IGNORECASE)  # "Booster Serum", "Pokémon 1000 Piece Puzzle"
CODE = r"(?:op|eb|prb|st|fb|fs|bt|gd|sb)"  # a set's code: "OP-18", "ST-34"
IN_BRACKETS = rf"(?:{CODE}-?\d\d|sv\d{{1,2}}[a-z]?|m\d[a-z]?|ue\d\dbt)"  # the ones shops put behind the name: "Booster Box (SV8a)"
_CODE_RE = re.compile(rf"\b({CODE})[\s-]?(\d\d)\b")
_MAGIC_RE = re.compile(r"\bmagic\s*:?\s*(?:the\s+)?gathering\b")
_JUST_MAGIC_RE = re.compile(r"\bmagic\b")  # "Magic: Final Fantasy Play Booster Box"; not Yu-Gi-Oh!'s "Magic Ruler" or Disney's magic
_OTHER_GAME_RE = re.compile(r"\b(?:pok[eé]mon|one\s+piece|dragon\s*ball|digimon|gundam|lorcana|disney|riftbound|star\s+wars|yu[\s-]?gi[\s-]?oh)\b")
_YUGIOH_RE = re.compile(r"\byu[\s-]?gi[\s-]?oh\b")
# Who makes or prints the game: on the shop's page, not in a seller's title
_PUBLISHER_RE = re.compile(r"\b(?:ravensburger|wizards\s+of\s+the\s+coast|konami|bandai(?:\s+namco)?|asmodee|the\s+pok[eé]mon\s+company)\b|\bdisney(?:'?s)?\s+(?=lorcana\b)"
                           r"|\bccg\b|(?<=super\s)cg\b")
# Pokémon, Gundam and One Piece are on toys as well, and there the maker says whose it is
_CARDS_RE = re.compile(r"\b(?:tcg|ccg|cg|card\s+game|lorcana|riftbound|union\s+arena|boosters?|decks?|elite\s+trainer|etb|yu[\s-]?gi[\s-]?oh|mtg|gathering)\b"
                       rf"|\b{CODE}[\s-]?\d\d\b")
_DISPLAY_RE = re.compile(r"\bbooster\s+(?:display(?:\s+box)?|box\s+display)\b")
# The first that fits says what is sold; what it contains comes later in the list ("Booster Bundle 6 Booster Packs")
_FORMS = tuple((name, re.compile(rf"\b(?:{words})\b")) for name, words in (
    ("case", r"cases?"), ("trainer", r"elite\s+trainer"), ("gift bundle", r"gift\s+bundles?"), ("bundle", r"bundles?"), ("tin", r"tins?"), ("blister", r"blisters?|checklanes?"),
    ("box", r"booster\s+box(?:es)?|box(?:es)?\s+of\s+(?:\d+\s+)?boosters?"),  # before "Rarity Collection", the name of a set
    ("deck", r"decks?"), ("collection", r"collections?|trove"), ("battle", r"build\s+(?:(?:&|and)\s+)?battle"),
    ("gift", r"(?:gift|prize)\s+(?:set|box)"), ("booster", r"boosters?")))
# Not what is sold: the set's own name ("Rarity Collection II Booster Pack"), and where a pack was taken from
_SET_NAME_RE = re.compile(r"\b(?:rarity|memorial|legendary|anime\s+25th)\s+collection\b")
_TAKEN_FROM_RE = re.compile(r"\bfrom\s+(?:an?\s+|the\s+|my\s+)?(?:(?:sealed|new|fresh)\s+)*(?:booster\s+|elite\s+trainer\s+)?(?:box|bundle|case|display)\b.*$")


def is_card_game(title: str) -> bool:
    return bool(_GAME_RE.search(title or "")) and not _NOT_A_GAME_RE.search(title or "")


_A_FORM_RE = re.compile(r"\bex\s+box|\bblisters?\b|\btins?\b|\btrainer\b|\betbs?\b|\bbooster\b|\bbundle\b|\bbinder\b|\bposter\b|\bsticker\b|\bdeck\b|\bpremium\b", re.IGNORECASE)


def one_name(text: str) -> str:
    """A card game's title (in lower case) with one spelling for the game, the set's code and the kind of box."""
    if not is_card_game(text):
        return text
    text = re.sub(r"\blol\s+tcg\b", "riftbound", text)
    if "riftbound" in text:  # "Riftbound: League of Legends": sellers leave the second half out
        text = re.sub(r"[-–|:(]?\s*\bleague\s+of\s+legends\b\s*\)?", " ", text)
    text = re.sub(r"\b30th\s+anniversary\b(?!\s+celebration)", "30th celebration", text)  # what sellers call that set
    if _A_FORM_RE.search(text):  # and Waitrose: "ex Box Greninja 30th Collection Cards". Alone, "30th Collection Box" is a kind of box of its own
        text = re.sub(r"\b30th\s+collection\b(?!\s+(?:celebration|box))", "30th celebration", text)
    t = _MAGIC_RE.sub("mtg", _PUBLISHER_RE.sub(" ", text) if _CARDS_RE.search(text) else text)
    t = _YUGIOH_RE.sub("yugioh", t if _OTHER_GAME_RE.search(t) else _JUST_MAGIC_RE.sub("mtg", t))
    t = re.sub(r"\betbs?\b", "elite trainer box", re.sub(r"\bupcs?\b", "ultra premium collection", t))
    t = re.sub(r"\bpc\s+(?=elite\s+trainer\b)|(?<=\belite trainer box)\s*[(-]?\s*\bpc\b\)?", " pokemon center ", t)  # the dearer box of its own shop: "PC ETB"
    t = re.sub(r"\bkr\b", "korean", re.sub(r"\bch(?:n|ina)\b", "chinese", t))
    t = re.sub(r"\bultra-?premium\b", "ultra premium", _DISPLAY_RE.sub("booster box", t))
    return _CODE_RE.sub(r"\1\2", t)


def form(title: str) -> str:
    """"box", "pack", "bundle", "trainer"... "booster" when it only says that, "" when it does not say."""
    name = one_name((title or "").lower())
    t = _TAKEN_FROM_RE.sub(" ", _SET_NAME_RE.sub(" ", name))
    found = next((name for name, words in _FORMS if words.search(t)), "") if is_card_game(t) else ""
    if found != "booster" and (found or not _SET_NAME_RE.search(name)):
        return found
    found = found or "collection"  # "Rarity Collection II" alone does not say what is sold: it is neither a pack nor a box
    return "box" if re.search(r"\bbox(?:es)?\b", t) else "pack" if re.search(r"\bpacks?\b", t) else found  # "Booster Sealed Box 12 Packs"


# Pokémon's eras. "Mega Evolution" is one; "Mega Charizard" is another card than Charizard
_ERAS = tuple((name, re.compile(rx)) for name, rx in (
    ("sv", r"\bscarlet\b|\bviolet\b|\bsv\d*\b"), ("swsh", r"\bswsh\w*|\bsword\b(?=\s*(?:&|and|[/+,])?\s*shield)"), ("mega", r"\bmega\s+(?!tins?\b|box|pack|bundle)[a-z]|\bme0?\d\b"),
    ("sun", r"\bsun\s*(?:&|and|[/+,])?\s*moon\b"), ("xy", r"\bxy\b")))
_MEGA_RE = re.compile(r"\bmega\s+(?!evolution|tins?\b|box|pack|bundle|forces|charizard\s+(?:tin|collection)s?\b)([a-z]+)")


_POKEMON_RE = re.compile(r"\b(?:etb|elite\s+trainer|booster\s+bundle|scarlet|swsh)\b")


def fold_e(text: str) -> str:
    return text.replace("é", "e")


def _other_era(a: str, b: str) -> bool:
    """The two name different eras of Pokémon, or only one says "Mega" of a Pokémon that both name."""
    mine, theirs = ({name for name, rx in _ERAS if rx.search(t)} for t in (a, b))
    if mine and theirs and not mine & theirs:
        return True
    megas, others = set(_MEGA_RE.findall(a)), set(_MEGA_RE.findall(b))
    return any(re.search(rf"\b{name}\b", a) and re.search(rf"\b{name}\b", b) for name in megas ^ others)


_BOOSTER_KIND_RE = re.compile(r"\b(draft|set|play|collector|jumpstart|theme|omega|jumbo|carbonite)\s+(?:booster|display)")


def other_form(title: str, other: str) -> bool:
    """The two are not the same sort of thing. "Collector Booster" alone may be a pack: it is never taken for a box."""
    kinds = [set(_BOOSTER_KIND_RE.findall((t or "").lower())) for t in (title, other)]
    if kinds[0] != kinds[1] and (all(kinds) or {"collector", "carbonite"} & (kinds[0] | kinds[1])):
        return True  # Magic's Set, Draft, Play and Collector boosters are sold side by side
    names = [fold_e((t or "").lower()) for t in (title, other)]
    if all("pokemon" in t or _POKEMON_RE.search(t) for t in names) and _other_era(*names):
        return True
    a, b = form(title), form(other)
    if not a or not b or a == b:
        return False
    return {a, b} not in ({"pack", "booster"}, {"gift", "collection"})


_ERA_NAME_RE = re.compile(r"\b(?:me\d{0,2}|mega\s+evolution|swsh\d{0,2}|sword\s*(?:&|and|[/+,])?\s*shield|sun\s*(?:&|and|[/+,])?\s*moon|scarlet\s*(?:&|and|[/+,])?\s*violet)\b")


def without_era(text: str, names_no_set: Callable[[str], bool]) -> str:
    """"ME Delta Reign Booster Bundle": a search with the era in it leaves out the sellers who only give the set's own name.

    The era's first set has no other name, and then it stays: "Mega Evolution Booster Box English"."""
    rest = _ERA_NAME_RE.sub(" ", text)
    return text if all(map(names_no_set, re.findall(r"[a-zé]{3,}|\d+", rest))) else rest


# A Pokémon set's code: "ME04", "SV8.5", "SWSH12", and with a letter behind it a Japanese one: "SV2a", "SV11B"
_SET_CODE_RE = re.compile(r"[(\[]?(?<![\w-])(me|sv|swsh|sm|xy)(?:-?0*(\d{1,2})|\s(0\d|\d{1,2}(?=\.5)))(\.5|pt5)?([a-z]?)(?![\w-])[)\]]?", re.IGNORECASE)
_SETS_OF_PLAIN_WORDS_RE = re.compile(r"\b(?:pitch\s+black|perfect\s+order|black\s+bolt|white\s+flare|battle\s+styles|prismatic\s+evolutions|ultra\s+prism|team\s+up)\b")  # with a word that alone names nothing


def set_codes(title: str) -> set[tuple[str, int, bool, str]]:
    """The codes of Pokémon sets in a title. "SV01" is "SV1", and "SV85" is "SV8.5"."""
    if not is_card_game(title) or _OTHER_GAME_RE.search(re.sub(r"pok[eé]mon", " ", title.lower())):
        return set()
    found = set()
    for era, joined, apart, half, letter in _SET_CODE_RE.findall(title.lower()):
        number = int(joined or apart)
        found.add((era, number // 10, True, letter) if number > 20 and number % 10 == 5 else (era, number, bool(half), letter))
    return found


def without_set_code(title: str, needed: Callable[[str], bool]) -> str:
    """"Pokemon TCG: Chaos Rising ME04 - Booster Box": hardly a seller gives the code, and the set's name says the same.

    It stays unless two more words name the set, both ``needed`` in a sale's title: not in "ME04 Booster Box Pre-Order" or "ME04 Elite Trainer
    Box Greninja". It also stays when it ends in a letter, for often nothing else says that the box is Japanese. An era's first set has the
    era's name, so "Mega Evolution ME01" does without. (26 Dec: a £160 booster box had no sale "of it".)"""
    codes = set_codes(title)
    if len(codes) != 1 or not form(title) or (code := next(iter(codes)))[3]:
        return title
    rest = _SET_CODE_RE.sub(" ", title)
    name = _ERA_NAME_RE.sub(" ", rest.lower())
    named = {w for w in re.findall(r"[a-zé]{3,}", name) if needed(w)}
    first = not named and code[1:3] == (1, False) and _ERA_NAME_RE.search(rest.lower())
    if len(named) >= 2 or _SETS_OF_PLAIN_WORDS_RE.search(name) or re.search(r"\b151\b", name) or first:
        return " ".join(rest.split())
    return title


def another_set(title: str, other: str) -> bool:
    """Both give a set's code, and not the same one."""
    ours, theirs = set_codes(title), set_codes(other)
    return bool(ours and theirs and not ours & theirs)


def names_era(title: str, other: str) -> bool:
    """``other`` names the era of ``title``, whose only name that is, and no later set of it by its code."""
    eras = [{name for name, rx in _ERAS if rx.search(t)} for t in (title, other)]
    return bool(eras[0] & eras[1]) and all(code[1:] == (1, False, "") for code in set_codes(other))


def for_search(words: list[str], limit: int) -> list[str]:
    """A card game's search without the words that sellers spell in different ways, when the set's own name is enough.

    "Final Fantasy Bundle" is a PlayStation bundle and "2025 Mega Tin" is Match Attax: without a word that only cards have, the
    game stays in."""
    if not {"mtg", "yugioh", "ball"} & set(words):
        return words
    generic = {"booster", "box", "pack", "deck", "starter", "commander", "collector", "bundle", "collection", "tin", "display", "play", "draft", "edition"}
    rest = [w for w in words if w not in ("mtg", "yugioh", "x")]  # ("MTG x Marvel")
    if len(rest) >= 3 and {"booster", "commander", "structure"} & {w.rstrip("s") for w in rest} and [w for w in rest if w not in generic]:
        words = rest
    else:  # "magic" is in both "Magic: The Gathering" and "Magic TCG"; eBay reads "Yu-Gi-Oh!" as three words
        words = [part for w in words if w != "x" for part in {"mtg": ("magic",), "yugioh": ("yu", "gi", "oh")}.get(w, (w,))]
    if len(words) > limit and "ball" in words:
        words = [w for w in words if w not in ("super", "masters")]
    return words


_COUNT_OF_ONE_RE = re.compile(r"[(\[]\s*1\s+(?:assorted|random|sealed|single)?\s*(?:tin|box|pack|blister|deck|unit)\s*[)\]]", re.IGNORECASE)
_PACK_OR_BOX_RE = re.compile(r"[(\[]?\s*\b(?:packs?\s*(?:or|/|&|and)\s*box(?:es)?|box(?:es)?\s*(?:or|/|&|and)\s*packs?)\b\s*[)\]]?", re.IGNORECASE)
_CARDS_IN_PACK_RE = re.compile(r"[(\[]\s*(?:contains\s+)?\d{1,2}\s+(?:additional\s+|game\s+)?cards?(?:\s+per\s+pack)?\s*[)\]]", re.IGNORECASE)


def plain(title: str) -> str:
    """A shop's title without counts that do not say which product it is. "(Pack or Box)" at one price is the pack."""
    if not is_card_game(title):
        return title
    t = _PACK_OR_BOX_RE.sub(" Pack ", re.sub(r"\bTin(?=[A-Z][a-z]{2})", "Tin ", title))  # "Mega Moonlit TinMega Clefable ex"
    return " ".join(_CARDS_IN_PACK_RE.sub(" ", _COUNT_OF_ONE_RE.sub(" ", t)).split())
