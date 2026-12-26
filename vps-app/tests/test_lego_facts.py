"""What each LEGO set is, from the open catalogue's files: the facts behind "why hold it"."""

import asyncio
import gzip
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.services import lego_facts
from app.services.lego_facts import LegoFacts, work_out

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
THEMES = [(1, "Star Wars", ""), (2, "Ultimate Collector Series", 1), (3, "Horizon Adventures", ""), (4, "Collectible Minifigures", ""), (5, "Icons", "")]
SETS = [("75367-1", "Venator-Class Republic Attack Cruiser", 2023, 2, 5381), ("75441-1", "Venator-Class Attack Cruiser", 2026, 1, 643), ("8039-1", "Venator-Class Republic Attack Cruiser", 2009, 1, 1170),
        ("77037-1", "Aloy & Varl vs. Shell-Walker & Sawtooth", 2025, 3, 768), ("76989-1", "Horizon Forbidden West: Tallneck", 2022, 3, 1222), ("71045-1", "Pilot", 2024, 4, 9),
        ("10316-1", "The Lord of the Rings: Rivendell", 2023, 5, 6167), ("76000-1", "The Shire", 2025, 5, 2000), ("1234-1", "An old set", 1999, 5, 200)]
INVENTORIES = [(n, 1, s[0]) for n, s in enumerate(SETS, 1)] + [(90, 2, "77037-1")]
FIGURES = [("f1", "Aloy, Smile"), ("f2", "Aloy, Blue Paint"), ("f3", "Varl, Dark Brown Hair"), ("f4", "Frodo"), ("f5", "Frodo Baggins, Cape"), ("f6", "Elf Statue, Sand Green"), ("f7", "Museum Employee, Black Vest"),
           ("f8", "Admiral Yularen"), ("f9", "Red Torso, Tan Legs"), ("f10", "Elrond")]
IN_SET = [(4, "f9", 1), (90, "f1", 1), (90, "f3", 1), (5, "f2", 1), (7, "f4", 1), (7, "f6", 1), (7, "f7", 1), (7, "f10", 1), (7, "f9", 2), (8, "f5", 1), (1, "f8", 1), (2, "f8", 1)]


def packed(columns, rows):
    return gzip.compress(("\n".join([",".join(columns), *(",".join(f'"{v}"' for v in row) for row in rows)]) + "\n").encode())


def files(**changed):
    more = [(f"9{n:05}-1", f"Filler {n}", 2020, 5, 10) for n in range(lego_facts.FEWEST_SETS)]
    out = {"themes": packed(("id", "name", "parent_id"), THEMES), "sets": packed(("set_num", "name", "year", "theme_id", "num_parts", "img_url"), [(*s, "x") for s in SETS + more]),
           "inventories": packed(("id", "version", "set_num"), INVENTORIES), "inventory_minifigs": packed(("inventory_id", "fig_num", "quantity"), IN_SET),
           "minifigs": packed(("fig_num", "name", "num_parts", "img_url"), [(*f, 4, "x") for f in FIGURES])}
    return {**out, **changed}


@pytest.fixture(scope="module")
def facts():
    return work_out(files(), 2026)


def test_a_set_with_its_theme_at_the_top(facts):
    venator = facts["75367"]
    assert (venator.name, venator.year, venator.pieces, venator.theme, venator.series) == ("Venator-Class Republic Attack Cruiser", 2023, 5381, "Ultimate Collector Series", "Star Wars")


def test_other_sets_of_the_same_subject_newest_first(facts):
    assert [s[0] for s in facts["75367"].like] == ["75441", "8039"] and facts["77037"].like == []


def test_only_a_character_no_other_set_has_counts_as_found_nowhere_else(facts):
    assert facts["77037"].alone == ["Varl"], "Aloy is in another set too, in another version"
    assert facts["77037"].figures == 2, "the newest list of what is in the box counts"
    assert facts["10316"].alone == ["Elrond"], "Frodo is Frodo Baggins, and nobody looks for a statue, an employee or a torso"
    assert facts["75367"].alone == [], "the same figure in two sets"


def test_the_names_of_all_its_figures(facts):
    assert facts["77037"].who == ["aloy", "varl"] and facts["75367"].who == ["admiral", "yularen"]


def test_no_figure_from_a_blind_bag_and_no_old_set(facts):
    assert "71045" not in facts and "1234" not in facts


@pytest.mark.parametrize("name, data", [("sets", packed(("set_num", "name", "year", "theme_id", "num_parts"), SETS)), ("sets", b"<html>no</html>"), ("minifigs", packed(("a", "b"), [(1, 2)])),
                                        ("inventories", files()["inventories"][:-20])], ids=["too short", "a web page", "other columns", "cut off"])
def test_files_that_are_not_the_catalogue_are_refused(name, data):
    with pytest.raises(ValueError):
        work_out(files(**{name: data}), 2026)


@pytest.fixture()
def reader(test_settings, tmp_path):
    test_settings.version_file_path, test_settings.retiring_lego_enabled = str(tmp_path / "version.json"), True
    clock, asked, answers = [NOW], [], files()

    def answer(request):
        asked.append(request)
        body = answers[request.url.path.rsplit("/", 1)[1].removesuffix(".csv.gz")]
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, content=body)

    def make():
        out = LegoFacts(test_settings, httpx.AsyncClient(transport=httpx.MockTransport(answer)), now=lambda: clock[0])
        out.clock, out.asked, out.answers, out.again = clock, asked, answers, make
        return out

    return make()


def test_it_is_read_once_a_week_and_kept_over_a_restart(reader):
    assert reader.due() and asyncio.run(reader.poll()) > 5 and not reader.due()
    assert len(reader.asked) == 5 and all("@" not in r.headers["user-agent"] and "Mozilla" not in r.headers["user-agent"] for r in reader.asked)
    again = reader.again()
    assert again.of("77037").alone == ["Varl"] and not again.due() and again.of("99999") is None
    reader.clock[0] = NOW + timedelta(days=8)
    assert again.due()


def test_after_a_failure_the_old_facts_stay_and_no_restart_asks_again_the_same_day(reader):
    asyncio.run(reader.poll())
    reader.clock[0] = NOW + timedelta(days=8)
    reader.answers["inventories"] = 503
    assert asyncio.run(reader.poll()) == 0 and reader.of("77037").year == 2025 and "503" in reader.status()["last_error"]
    assert not reader.due() and not reader.again().due(), "at most one download a day"
    reader.clock[0] += timedelta(days=1, hours=1)
    assert reader.again().due()


def test_switched_off_with_the_retiring_sets(reader):
    reader.settings.retiring_lego_enabled = False
    assert not reader.due()


def test_a_damaged_file_of_ours_is_read_anew(reader):
    reader.path.parent.mkdir(parents=True, exist_ok=True)
    reader.path.write_text('{"sets": {"77037": {"nonsense": 1}}, "read_at": "x"}', encoding="utf-8")
    assert reader.of("77037") is None and reader.due()


@pytest.fixture()
def small(monkeypatch):
    """A catalogue of a few sets will do."""
    monkeypatch.setattr(lego_facts, "FEWEST_SETS", 5)


def two_sets(first, second):
    """``alone`` of a set with the figure ``first``, where another set has ``second``."""
    figures = [("a", first), ("b", second)]
    changed = files(minifigs=packed(("fig_num", "name", "num_parts", "img_url"), [(*f, 4, "x") for f in figures]), inventory_minifigs=packed(("inventory_id", "fig_num", "quantity"), [(90, "a", 1), (5, "b", 1)]))
    return work_out(changed, 2026)["77037"].alone


@pytest.mark.parametrize("name, elsewhere", [
    ("Homer Simpson", "Homer Simpsons, Tie"), ("Hector Barbossa", "Captain Hector Barbosa"), ("Admiral Yularen", "Colonel Wulf Yularen"), ("Garazeb Orrelios", "Garazeb 'Zeb' Orrelios"),
    ("Zeb Orrelios", "Garazeb (Zeb) Orrelios"), ("Jasmine", "Jasmin, Blue Dress"), ("Tin Man", "Tinman"), ("Acronix", "Time Twin, Young (Acronix)"), ("Kuiil", "Kuill, Ugnaught"),
    ("Franklin Webb", "Franklin Web"), ("General Pythor", "Pythor P. Chumsworth"), ("Padmé Amidala", "Padme Amidala"), ("Kurt Wagner / Nightcrawler", "Nightcrawler")])
def test_a_name_spelt_another_way_is_no_new_character(name, elsewhere, small):
    assert two_sets(name, elsewhere) == [] and two_sets(elsewhere, name) == []


@pytest.mark.parametrize("name", ["Barber", "Innkeeper", "Cleaner", "Workman", "Rancher", "Botanist", "Supervisor", "Manager, Red Tie", "Museum Food Critic", "Soldier of Gondor", "Carnival Goer", "V"])
def test_a_trade_is_no_character(name, small):
    assert two_sets(name, "Aloy") == []


@pytest.mark.parametrize("name, elsewhere", [("Varl", "Carl"), ("Varl", "Val"), ("Mythrol", "Aloy"), ("Officer Jefferson", "Officer Clancy")])
def test_and_somebody_else_stays_somebody_else(name, elsewhere, small):
    assert two_sets(name, elsewhere) == [name]


def subject(mine, *others):
    """The other sets that count as the same subject. Each is (name, year, theme id)."""
    rows = [("50000-1", *mine, 500), *((f"{50001 + n}-1", *other, 500) for n, other in enumerate(others))]
    more = [(f"9{n:05}-1", f"Filler {n}", 2020, 5, 10) for n in range(lego_facts.FEWEST_SETS)]
    facts = work_out(files(sets=packed(("set_num", "name", "year", "theme_id", "num_parts", "img_url"), [(*r, "x") for r in rows + more])), 2026)
    return [s[1] for s in facts["50000"].like]


@pytest.mark.parametrize("mine, other", [
    ("AT-AT Driver Helmet", "AT-AT"), ("Stitch", "Stitch and Angel"), ("Stitch", "Beach House with Stitch"), ("Spider-Man", "Spider-Man Prison Transport Chase"), ("Venom", "Venom Muscle Car"),
    ("Penguin Slushy Van", "The LEGO Van"), ("Darth Vader Helmet", "Darth Vader TIE Fighter"), ("Gingerbread AT-AT Walker", "AT-AT Walker"), ("Heartlake City Park", "Heartlake City Water Park"),
    ("Wild Animals: Majestic Rhino", "Wild Animals"), ("F1 Truck", "Recycling Truck"), ("Ducati Panigale V4 Motorcycle", "Motorcycle"), ("Hogwarts Castle Owlery", "Hogwarts Castle"), ("Holiday Santa", "Santa")])
def test_a_word_in_common_does_not_make_the_same_thing(mine, other, small):
    assert subject((mine, 2023, 1), (other, 2026, 1)) == [] and subject((other, 2023, 1), (mine, 2026, 1)) == []


@pytest.mark.parametrize("mine, other", [("Millennium Falcon", "Millennium Falcon"), ("Venator-Class Republic Attack Cruiser", "Venator-Class Attack Cruiser"), ("Belle and the Beast's Castle", "Belle & the Beast's Enchanted Castle"),
                                         ("Fawkes, Dumbledore's Phoenix", "Fawkes: Dumbledore's Phoenix"), ("Titanic", "Titanic - Collector's Edition")])
def test_the_same_thing_by_nearly_the_same_name_is(mine, other, small):
    assert subject((mine, 2023, 1), (other, 2026, 1)) == [other]


def test_only_within_the_same_series(small):
    assert subject(("Millennium Falcon", 2023, 1), ("Millennium Falcon", 2026, 5)) == []


def test_what_cannot_be_noted_is_not_fetched(small, reader, monkeypatch):
    """Their files may be fetched once a day. With nowhere to write that down, each hour would fetch them again."""
    monkeypatch.setattr(lego_facts.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("no space left")))
    assert asyncio.run(reader.poll()) == 0 and reader.asked == [] and "could not save" in reader.status()["last_error"]


def test_many_who_ask_at_once_all_get_the_facts(small, reader, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import time

    asyncio.run(reader.poll())
    again, real = reader.again(), lego_facts.SetFacts
    monkeypatch.setattr(lego_facts, "SetFacts", lambda **row: (time.sleep(0.02), real(**row))[1])  # slow enough to be overtaken
    with ThreadPoolExecutor(8) as pool:
        assert all(f is not None for f in pool.map(again.of, ["77037"] * 8))


def named(first, second, *, box="The Shire", theme=5):
    """``alone`` of a set with the figure ``first``, where another set has ``second`` and is called ``box``."""
    sets = [s if s[0] != "76000-1" else (s[0], box, *s[2:3], theme, s[4]) for s in SETS]
    more = [(f"9{n:05}-1", f"Filler {n}", 2020, 5, 10) for n in range(lego_facts.FEWEST_SETS)]
    changed = files(sets=packed(("set_num", "name", "year", "theme_id", "num_parts", "img_url"), [(*s, "x") for s in sets + more]),
                    minifigs=packed(("fig_num", "name", "num_parts", "img_url"), [("a", first, 4, "x"), ("b", second, 4, "x")]),
                    inventory_minifigs=packed(("inventory_id", "fig_num", "quantity"), [(90, "a", 1), (5, "b", 1)]))
    return work_out(changed, 2026)["77037"].alone


@pytest.mark.parametrize("name, elsewhere, box", [
    ("Michael Schumacher", "Race Driver, M. Schumacher", "Ferrari F1"), ("Lionel Messi", "Player", "Lionel Messi - Football Legend"), ("Anxiety", "Player", "Joy, Sadness & Anxiety"), ("Krux", "Saunders", "Museum"),
    ("Saunders", "Krux", "Museum"), ("Gollum", "Smeagol", "The Shire"), ("Smeagol", "Gollum", "The Shire")])
def test_a_character_who_is_somewhere_else_by_another_name(name, elsewhere, box, small):
    assert named(name, elsewhere, box=box) == []


def test_a_first_name_on_a_box_counts_within_the_same_theme(small):
    assert named("Carl Fredricksen", "Player", box="Carl, Russell & Kevin", theme=3) == [] and named("Carl Fredricksen", "Player", box="Carl, Russell & Kevin", theme=1) == ["Carl Fredricksen"]


def test_nobody_else_takes_a_name_away(small):
    assert named("Nigel Mansell", "Race Driver, M. Schumacher", box="Ferrari F1") == ["Nigel Mansell"]
