"""What each LEGO set is: its year, pieces, theme, the minifigures found nowhere else, and other sets of the same subject.

The facts behind "why hold it" (services/long_holds.py). They come from Rebrickable, the open LEGO catalogue, which offers its lists as
files for anyone to download (https://rebrickable.com/downloads/): five small ones, about 1.3 MB together, read once a week. No key, no
search, no AI, and never a page of the website itself. What is made of them is kept in ``lego_facts.json`` in the data folder, so a restart reads nothing again.

Careful on purpose, because a report quotes it. A figure counts as found nowhere else only when no figure of another set goes by that name,
a part of it, the same surname, or either of them a letter apart: "Frodo" and "Frodo Baggins" are one, "Homer Simpsons" is Homer Simpson.
People the catalogue only describes ("Red Torso, Tan Legs", "Barber") never do. That a set has a figure in a version of its own is not worth
a word: nine in ten sets with figures do. Another set is of the same subject only when the two names say nearly the same: an AT-AT driver's
helmet is no AT-AT. In doubt nothing is said.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
import threading
import unicodedata
import zlib
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import httpx

from app.services.safe_web import read_page, safe_client

logger = logging.getLogger("resell-intel.lego-facts")

FILE_URL = "https://cdn.rebrickable.com/media/downloads/{name}.csv.gz"
SOURCE_URL = "https://rebrickable.com/downloads/"
SET_URL = "https://rebrickable.com/sets/{number}-1/"
USER_AGENT = "shop-stock-reader/1.0 (personal stock tracker; five small files a week)"
FILES = {"themes": ("id", "name", "parent_id"), "sets": ("set_num", "name", "year", "theme_id", "num_parts"), "inventories": ("id", "version", "set_num"),
         "inventory_minifigs": ("inventory_id", "fig_num", "quantity"), "minifigs": ("fig_num", "name")}
EVERY, AGAIN_AFTER_FAILURE = timedelta(days=7), timedelta(days=1)
PAUSE_SECONDS = 3.0
MAX_PACKED, MAX_UNPACKED = 6_000_000, 80_000_000
FEWEST_SETS = 10_000  # the catalogue has 26,000: a list far shorter than that is not the whole of it
YEARS_BACK = 12  # older sets are not on a shop's shelf any more; they still count as "another set of the same subject"
MOST_LIKE = 4
_NUMBER_RE = re.compile(r"(\d{4,6})-1")
_YEAR_WORD_RE = re.compile(r"(?:19|20)\d\d")
_SMALL_WORDS = frozenset("the and with from for set lego of in on at a an vs to".split())
_EDITION_WORDS = frozenset("collectors collector edition ultimate series ucs exclusive".split())  # the same thing, however it was sold
_NEARLY_THE_SAME = 0.75  # of all the words in two names, how many they share: three of four, or all
# The same subject as a trinket: nobody buys it instead of the set
_NOT_THE_THING_RE = re.compile(r"\b(?:micro\w*|mini[\s-]?build|helmet|key\s?(?:ring|chain|light)|magnet|diorama|cockpit|gingerbread|advent|ornament|bust|clock|pen|brickheadz|mosaic|minifigures?|up-scaled)\b", re.IGNORECASE)
# One character under two names in the catalogue: the name he goes by in secret, or the one he had before
_ALIASES = {a: b for one, other in (("saunders", "krux"), ("smeagol", "gollum"), ("5d6-ra-7", "ra-7")) for a, b in ((one, other), (other, one))}
_NO_PRODUCT = frozenset({"collectible minifigures", "gear", "books", "key chain", "database sets"})  # "71045-1" there is one figure out of a box


@dataclass
class SetFacts:
    number: str
    name: str
    year: int
    pieces: int
    theme: str
    series: str  # the theme at the top: "Ultimate Collector Series" is part of "Star Wars"
    figures: int = 0
    alone: list[str] = field(default_factory=list)  # characters that are in no other set
    like: list[list[Any]] = field(default_factory=list)  # [number, name, year, pieces] of other sets of the same subject, newest first
    who: list[str] = field(default_factory=list)  # every word of the names of its characters: "without Rex" is not all of set 75367


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().replace("’", "'").replace("'s ", " ").removesuffix("'s"))
    return "".join(c for c in text if not unicodedata.combining(c))


def words_in(text: str) -> frozenset[str]:
    text = _plain(text).replace("heartlake city", " ")  # where nearly every Friends set stands
    return frozenset(w for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text) if w not in _SMALL_WORDS | _EDITION_WORDS and not _YEAR_WORD_RE.fullmatch(w))


# "Museum Employee", "Lime Robes", "Frodo Statue": nobody looks for those
_NOBODY_RE = re.compile(r"\b(?:torso|legs|shirt|jacket|robes?|tunic|outfit|statue|mannequin|creature|seller|owner|crew|employee|worker|controller|mover|agent|designer|writer|driver|officer|customer|"
                        r"tourist|visitor|vendor|clockmaker|glassblower|mum|dad|boy|girl|man|woman|barber|innkeeper|cleaner|workman|rancher|botanist|supervisor|manager|chef|cook|baker|farmer|mechanic|"
                        r"engineer|pilot|astronaut|scientist|firefighter|police|doctor|nurse|guard|soldier|knight|villager|passenger|musician|artist|photographer|reporter|judge|waiter|waitress|"
                        r"gardener|sailor|captain|racer|explorer|student|teacher|child|baby|elf|santa|snowman|mailman|postman|violist|purser|proprietor|critic|picnicker|puppet|cadet|warlord|goer|role)$"
                        r"|^(?:soldier|guard|knight)\b|\b(?:torso|legs|shirt|jacket|robes?|tunic|statue|mannequin)\b|^skeleton\b", re.IGNORECASE)


def _who(figure: str) -> str:
    """"Aloy" from "Aloy, Smile"; "" for somebody without a name of their own."""
    name = " ".join(re.sub(r"\(.*?\)", " ", figure.split(",")[0]).split())
    return "" if _NOBODY_RE.search(name) or re.search(r"\b(?:torso|legs)\b", figure, re.IGNORECASE) else name


def _in_order(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", _plain(name)) if w not in _SMALL_WORDS]


def _less(word: str) -> set[str]:
    """The word with any one letter left out."""
    return {word[:i] + word[i + 1:] for i in range(len(word))} if len(word) > 2 else set()


def _as_written(word: str) -> set[tuple[str, str]]:
    """What a word is found by when somebody asks for one a letter apart."""
    return {("", word), *(("-", w) for w in _less(word))}


def _as_asked(words: list[str]) -> set[tuple[str, str]]:
    """The same from the other side, for a whole name. "Web" finds "Webb", and "Simpsons" finds "Simpson"; a single name only from five
    letters on, for Varl is neither Carl nor Val. "Pythor P. Chumsworth" finds "General Pythor" too."""
    last, near = words[-1], ("", "-") if len(words[-1]) > 4 else ("",) if len(words) > 1 else ()
    return {("", "".join(words)), ("", last), ("-", last), *((kind, w) for kind in near for w in _less(last)), *(("last", w) for w in words)}


def _also_called(figure: str) -> list[str]:
    """Every name in it: "Garazeb (Zeb) Orrelios" is "Garazeb Orrelios" and "Zeb", "Time Twin, Young (Acronix)" is "Time Twin" and "Acronix"."""
    return [n for n in (*re.sub(r"\(.*?\)", " ", figure.split(",")[0]).split("/"), *re.findall(r"\((.*?)\)", figure)) if n.strip()]


def _rows(name: str, data: bytes) -> Iterator[dict[str, str]]:
    unpack = zlib.decompressobj(zlib.MAX_WBITS | 32)
    try:
        text = unpack.decompress(data, MAX_UNPACKED)
    except zlib.error as exc:
        raise ValueError(f"the file {name} is damaged") from exc
    if unpack.unconsumed_tail or not unpack.eof:
        raise ValueError(f"the file {name} is not whole")
    reader = csv.DictReader(io.StringIO(text.decode("utf-8", errors="replace"), newline=""))
    if not set(FILES[name]) <= set(reader.fieldnames or ()):
        raise ValueError(f"the file {name} has other columns")
    return reader


def _number(text: Any) -> int:
    return int(text) if str(text or "").isdigit() else 0


def work_out(files: dict[str, bytes], this_year: int) -> dict[str, SetFacts]:
    """The facts of every set of the last years, by set number. ValueError when the files are not the catalogue."""
    themes = {r["id"]: (r["name"], r["parent_id"]) for r in _rows("themes", files["themes"])}

    def series(theme: str) -> str:
        for _ in range(10):
            if themes.get(theme, ("", ""))[1] not in themes:
                break
            theme = themes[theme][1]
        return theme

    sets, tops = {}, {}
    for r in _rows("sets", files["sets"]):
        sets[r["set_num"]] = r
        tops[r["set_num"]] = series(r["theme_id"])
    if len(sets) < FEWEST_SETS:
        raise ValueError("the list of sets is too short")
    newest: dict[str, tuple[int, str]] = {}
    set_of = {}
    for r in _rows("inventories", files["inventories"]):
        if r["set_num"] in sets:
            set_of[r["id"]] = r["set_num"]
            newest[r["set_num"]] = max(newest.get(r["set_num"], (0, "")), (_number(r["version"]), r["id"]))
    figures, found_in = defaultdict(dict), defaultdict(set)
    for r in _rows("inventory_minifigs", files["inventory_minifigs"]):
        if key := set_of.get(r["inventory_id"]):
            found_in[r["fig_num"]].add(key)
            if newest[key][1] == r["inventory_id"]:
                figures[key][r["fig_num"]] = _number(r["quantity"])
    called = {r["fig_num"]: r["name"] for r in _rows("minifigs", files["minifigs"])}
    sets_of: dict[tuple[str, str], set[str]] = defaultdict(set)  # (how, a word of a name or the name in one word) -> the sets with somebody of it
    for fig, name in called.items():
        for each in _also_called(name):
            if words := _in_order(each):
                for key in {("", "".join(words)), *(k for w in words for k in _as_written(w)), *([("last", words[-1])] if _who(each) else [])}:
                    sets_of[key] |= found_in[fig]

    def top_name(key: str) -> str:
        return themes.get(tops[key], ("", ""))[0].lower()

    # Anywhere else: "Race Driver, M. Schumacher", and what stands on the box: "Joy, Sadness & Anxiety", "Lionel Messi - Football Legend"
    said_in, on_a_box = defaultdict(set), defaultdict(set)  # a word -> sets; (theme, a word) -> sets with it in their name
    for fig, name in called.items():
        for w in _in_order(name):
            said_in[w] |= found_in[fig]
    for key, r in sets.items():
        for w in _in_order(r["name"]):
            said_in[w].add(key)
            on_a_box[top_name(key), w].add(key)

    def others_called(name: str, theme: str) -> set[str]:
        """The sets with somebody who may be the same: of the same surname (or only name), or one a letter apart. A set's own name may
        give the first name only: "Carl, Russell & Kevin"."""
        out: set[str] = set()
        for words in filter(None, map(_in_order, _also_called(name))):
            out |= {key for near in _as_asked(words) for key in sets_of.get(near, ())} | said_in.get(words[-1], set()) | said_in.get(_ALIASES.get(words[-1], ""), set())
            out |= {key for w in words for box in (theme, "brickheadz") for key in on_a_box.get((box, w), ())}
        return out

    words_of, sets_with = {}, defaultdict(set)
    for key, r in sets.items():
        if (m := _NUMBER_RE.fullmatch(key)) and _number(r["num_parts"]) >= 100 and not _NOT_THE_THING_RE.search(r["name"]):
            words_of[key] = words_in(r["name"])
            for w in words_of[key]:
                sets_with[tops[key], w].add(key)

    def same_subject(key: str) -> list[list[Any]]:
        mine = words_of.get(key) or frozenset()  # a helmet or a trinket has none: a bigger set of that name is another thing
        near = {k for w in mine for k in sets_with.get((tops[key], w), ())} - {key}
        same = [k for k in near if len(words_of[k] & mine) >= _NEARLY_THE_SAME * len(words_of[k] | mine)]
        same.sort(key=lambda k: (-_number(sets[k]["year"]), -_number(sets[k]["num_parts"]), k))
        return [[k[:-2], sets[k]["name"], _number(sets[k]["year"]), _number(sets[k]["num_parts"])] for k in same[:MOST_LIKE]]

    out = {}
    for key, r in sets.items():
        m, year = _NUMBER_RE.fullmatch(key), _number(r["year"])
        theme, top = themes.get(r["theme_id"], ("", ""))[0], themes.get(tops[key], ("", ""))[0]
        if not m or year < this_year - YEARS_BACK or {theme.lower(), top.lower()} & _NO_PRODUCT:
            continue
        facts = SetFacts(m[1], r["name"], year, _number(r["num_parts"]), theme, top, sum(figures[key].values()) if key in figures else 0)
        facts.who = sorted({w for fig in figures.get(key, ()) for each in _also_called(called.get(fig, "")) if _who(each) for w in _in_order(_who(each)) if len(w) > 2})
        for fig in figures.get(key, ()):
            who = _who(called.get(fig, ""))
            if len(who) > 1 and who not in facts.alone and not {k for k in found_in[fig] | others_called(called[fig], top.lower()) if k.partition("-")[0] != m[1]}:
                facts.alone.append(who)
        facts.like = same_subject(key)
        out[m[1]] = facts
    return out


class LegoFacts:
    def __init__(self, settings, http_client: httpx.AsyncClient | None = None, now=lambda: datetime.now(timezone.utc)) -> None:
        self.settings, self.http_client, self._now = settings, http_client, now
        self.path = Path(settings.version_file_path).with_name("lego_facts.json")
        self.read_at = ""
        self.last_error = ""
        self.stats: Counter = Counter()
        self._next = ""
        self._sets: dict[str, SetFacts] | None = None
        self._lock = threading.Lock()  # pages ask from several threads
        self._task: asyncio.Task | None = None

    def _load(self) -> dict[str, SetFacts]:
        with self._lock:
            if self._sets is None:
                sets: dict[str, SetFacts] = {}
                try:
                    saved = json.loads(self.path.read_text(encoding="utf-8"))
                    sets = {number: SetFacts(**row) for number, row in saved["sets"].items()}
                    self.read_at, self._next = str(saved["read_at"]), max(self._next, str(saved["next"]))
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    sets = {}  # never read yet, or written by another version of the app: it is read again
                self._sets = sets
            return self._sets

    def of(self, number: str) -> SetFacts | None:
        return self._load().get(str(number))

    def due(self) -> bool:
        now = self._now().isoformat()
        self._load()
        if not self.settings.retiring_lego_enabled or self._next > now:
            return False
        return not self._sets or self.read_at < (self._now() - EVERY).isoformat()

    async def poll(self) -> int:
        """Read the catalogue when its week is over. Returns how many sets are known. What was known stays when anything goes wrong."""
        self._load()
        self._next = (self._now() + AGAIN_AFTER_FAILURE).isoformat()
        if not await asyncio.to_thread(self._save):  # before the reading: the files may be fetched once a day at most, restarts or not
            self.last_error = "could not save when it was read, so it was not read"
            return 0
        client, files = self.http_client or safe_client(30.0), {}
        try:
            for name in FILES:
                if files and self.http_client is None:
                    await asyncio.sleep(PAUSE_SECONDS)
                page = await read_page(client, FILE_URL.format(name=name), {"User-Agent": USER_AGENT}, max_bytes=MAX_PACKED, seconds=60.0)
                if page.status_code != 200 or page.cut:
                    raise ValueError(f"{name}: answered {page.status_code}" if page.status_code != 200 else f"{name}: too big")
                files[name] = page.data
            sets = await asyncio.to_thread(work_out, files, self._now().year)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            self.last_error = str(exc)[:120] or exc.__class__.__name__
            self.stats["failed"] += 1
            return 0
        finally:
            if self.http_client is None:
                await client.aclose()
        self._sets, self.read_at, self.last_error = sets, self._now().isoformat(timespec="seconds"), ""
        self.stats["read"] += 1
        await asyncio.to_thread(self._save)
        return len(sets)

    def _save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            part = self.path.with_suffix(".part")
            part.write_text(json.dumps({"read_at": self.read_at, "next": self._next, "sets": {n: asdict(s) for n, s in (self._sets or {}).items()}}, ensure_ascii=False), encoding="utf-8")
            os.replace(part, self.path)
            return True
        except OSError as exc:
            logger.warning("Could not save the LEGO catalogue: %s", exc)
            return False

    async def _loop(self) -> None:
        await asyncio.sleep(420)  # let the app settle after a restart
        while True:
            try:
                if await asyncio.to_thread(self.due):
                    await self.poll()
            except Exception as exc:
                self.last_error = exc.__class__.__name__
                logger.warning("Reading the LEGO catalogue failed: %s", exc)
            await asyncio.sleep(3600)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="lego-facts")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def status(self) -> dict[str, Any]:
        return {"sets": len(self._sets or {}), "read_at": self.read_at, "last_error": self.last_error, **dict(self.stats)}
