"""Searches for listings whose seller spelt the name wrong. Few people find those, so few people bid on them.

One word of the name is swapped for its usual misspellings ("(leggo,lgeo,lgo) 75192", which eBay reads as any one of them); the
other words stay, so that the results are still about the product. Brands that are often misspelt have a list of their own, any other
long word gets the slips fingers make: a letter left out, doubled or swapped with its neighbour.
"""

from __future__ import annotations

import re

from app.services.links import MOST_WORDS

# The word as it should be: what sellers write instead
_KNOWN = {
    "lego": ("leggo", "lgeo", "lgo", "legos", "leog"),
    "pokemon": ("pokeman", "pokmon", "pokemom", "pokemn", "pokimon"),
    "warhammer": ("warhamer", "warhammmer", "warhamma", "wathammer"),
    "nintendo": ("nintedo", "nitendo", "nintento", "nintnedo"),
    "playstation": ("playstaion", "playsation", "playstaton", "plastation"),
    "labubu": ("lububu", "labub", "labubo", "lalabu"),
    "jellycat": ("jelycat", "jellcat", "jelly-cat", "jellykat"),
    "topps": ("tops", "toppps", "topp"),
    "panini": ("pannini", "paninni", "panni"),
    "samsung": ("samsumg", "samsug", "samsong", "sumsung"),
    "dyson": ("dysen", "dison", "dysons"),
    "sennheiser": ("senheiser", "sennheizer", "seinheiser", "sennhieser"),
    "lorcana": ("lorcanna", "lorcan", "lorcarna"),
    "millennium": ("millenium", "milennium", "milenium", "millenniun"),
    "falcon": ("falcoln", "falcom", "facon"),
    "hogwarts": ("hogwart", "hogwartz", "hogwats"),
    "titanic": ("titantic", "tianic"),
    "prismatic": ("prizmatic", "prismatics", "prismatc"),
    "evolutions": ("evoltions", "evolution's", "evolutons"),
    "charizard": ("charzard", "charazard", "charizad"),
    "radiohead": ("radiohed", "radio-head", "raidohead"),
    "vinyl": ("vinal", "vynil", "vinly", "vynal"),
    "headphones": ("headphone's", "headpones", "headhpones"),
    "purple": ("purpel", "puple"),
}
_KNOWN = {right: tuple(w for w in wrong if re.fullmatch(r"[a-z]+", w)) for right, wrong in _KNOWN.items()}
_TOO_GENERAL = {"limited", "edition", "trainer", "booster", "collection", "library", "numbered", "surveillance", "wireless", "headphones", "portable", "premium", "vinyl", "purple"}
_SHORTEST = 6  # a slip in a shorter word gives another word


def slips(word: str) -> tuple[str, ...]:
    """What tired fingers make of a word: "bartholomew" -> "batholomew", "bartholmew", "bartohlomew"..."""
    if len(word) < _SHORTEST or not word.isalpha():
        return ()
    middle = len(word) // 2
    out = []
    for i in range(1, len(word)):  # one of a double letter left out, or one doubled that should not be
        if word[i] == word[i - 1]:
            out.append(word[:i] + word[i + 1:])
    out += [word[:i] + word[i + 1:] for i in (middle, middle - 2, len(word) - 2) if 0 < i < len(word)]
    out += [word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in (middle - 1, middle + 1) if 0 < i < len(word) - 1 and word[i] != word[i + 1]]
    return tuple(dict.fromkeys(w for w in out if w != word))[:5]


def typo_query(query: str) -> str:
    """The search with one word misspelt, or "" when no word of it can be: "lego 75192" -> "(leggo,lgeo,lgo,legos,leog) 75192"."""
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9'-]*", (query or "").lower())]
    best = next((w for w in words if w in _KNOWN and w not in _TOO_GENERAL), "") or max(
        (w for w in words if w not in _TOO_GENERAL and slips(w)), key=len, default="") or next((w for w in words if w in _KNOWN), "")
    if not best:
        return ""
    wrong, rest = list(_KNOWN.get(best) or slips(best)), [w for w in words if w != best]
    while wrong:
        text = " ".join([f"({','.join(wrong)})" if len(wrong) > 1 else wrong[0], *rest])
        if len(text) <= MOST_WORDS and rest:
            return text
        if len(wrong) > 2:
            wrong.pop()
        elif len(rest) > 1:
            rest.pop()
        else:
            break
    return ""
