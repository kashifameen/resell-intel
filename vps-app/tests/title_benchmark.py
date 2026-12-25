"""The offline price benchmark: does a sold eBay title show what a shop's product sells for, and is the price then right?

* ``fixtures/title_pairs.json``: over 3,600 pairs of a UK shop's title and an eBay UK title, each labelled twice by readers who had not
  seen the code, and kept only where both agreed. "unseen-1" and "unseen-2" were written after the rules. Scored before any rule was
  changed for them, they gave 7 wrong matches in 180 (47 of 81 genuine sales kept), then 5 in 198 (53 of 90): that is what to expect
  of titles nobody has tried yet. Every one of those is fixed now, so the score below is of titles the rules know.
  "lanes-dev" (170 pairs, labelled like the others) and "lanes-own" (written along with services/edition_guard.py, in eleven rounds) are of
  the resell lanes: books, Warhammer, Pop Mart, Jellycat, vinyl, games, perfume, beauty tech. Scored before a rule was changed for it, a
  round of "lanes-own" gave 0 to 3 wrong matches in about 110 different products.
  "lanes-unseen-1" (170) and "lanes-unseen-2" (150) are exams of the lanes, written by somebody who had not seen the rules. Their first
  scores: 0 wrong matches of 101 other products with only 24 of 69 genuine sales kept, and 0 of 90 with 33 of 60. So the rules were safe and
  much too strict, and have been widened since. The four rounds of "lanes-own" written for that, each scored before a rule was changed for
  it: 0 wrong of 89 with 25 of 88 kept (before the widening), then 3 of 96 with 46 of 60, 0 of 109 with 19 of 25, 2 of 62 with 34 of 50.
  "lanes-unseen-3" (200) is the third exam, again by somebody who had not seen the rules, taken after the widening. Its first score: 0 wrong of
  100 other products, and only 41 of 100 genuine sales kept.
  "lanes-unseen-4" (160) is the fourth and last, again blind, taken after the third had been learnt from. Its first score, which is also today's,
  because no rule was changed for it: 0 wrong of 96 other products, 49 of 64 genuine sales kept. Most of the 15 missed have a misspelt name.
  What to expect of new titles: between four and eight genuine sales in ten are found at first sight, fewer the messier they are written. (That
  exam 3 stands at 68 of 100 now is because its words are known now.) Near misses let through: 0 of 387 in the four blind exams, 5 of 267 in
  the author's own rounds since the widening. So a price is seldom made of the wrong sales, and often of fewer sales than there are, or there is
  none.
* ``fixtures/valuation_cases.json``: 110 lists of sales with the band in which a careful reseller would price the item. The 40 "lane-..." ones
  are of the resell lanes; in 12 of them ("none_right") no sale is of the product, and the right answer is no price at all. First score: all
  12 without a price, and of the other 28 22 in the band, 5 without a price, 1 too low.

Run it alone for the score:  python tests/title_benchmark.py
A wrong match sets a wrong price, so one is enough to fail the tests. A genuine sale that is missed only costs a data point.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

from app.schemas import SoldCompItem  # noqa: E402
from app.services.product_key import plain_title  # noqa: E402
from app.services.same_item import agreeing, is_same_item, same_count  # noqa: E402
from app.services.valuation import value_sales  # noqa: E402

TODAY = date(2026, 12, 23)


def pairs() -> list[dict]:
    return json.loads((HERE / "fixtures" / "title_pairs.json").read_text(encoding="utf-8"))


def scenarios() -> list[dict]:
    return json.loads((HERE / "fixtures" / "valuation_cases.json").read_text(encoding="utf-8"))


def of_the_lanes(case: dict) -> bool:
    return case["set"].startswith("lanes-")


def matches(post: str, sale: str) -> bool:
    """What the app decides, in the same steps as the fast lane (services/fast_price.py)."""
    return same_count(post, sale) and is_same_item(plain_title(post), SoldCompItem(title=sale, price_gbp=10, condition="Brand New"))


def left_out_on_purpose(case: dict) -> bool:
    """LEGO is priced by its set number only (the user's rule since the Daily Bugle): a sale without it never counts."""
    number = re.search(r"\b\d{5}\b", case["post"])
    return "lego" in case["post"].lower() and (number is None or number.group(0) not in case["sale"])


@dataclass
class Score:
    cases: int = 0
    genuine: int = 0
    kept: int = 0
    wrong: list[dict] = field(default_factory=list)
    missed: list[dict] = field(default_factory=list)

    @property
    def kept_share(self) -> float:
        return self.kept / self.genuine if self.genuine else 1.0

    @property
    def right_share(self) -> float:
        return 1 - (len(self.wrong) + len(self.missed)) / self.cases if self.cases else 1.0


def score_titles(cases: list[dict]) -> Score:
    s = Score()
    for case in cases:
        if case["same"] and left_out_on_purpose(case):
            continue
        s.cases += 1
        s.genuine += case["same"]
        got = matches(case["post"], case["sale"])
        if got and not case["same"]:
            s.wrong.append(case)
        elif case["same"] and not got:
            s.missed.append(case)
        elif got:
            s.kept += 1
    return s


def value(case: dict):
    sales = [SoldCompItem(title=s["title"], price_gbp=s["price"], condition="Brand New",
                          sold_date=f"{TODAY - timedelta(days=s['days_ago']):%d %b %Y}" if s["days_ago"] is not None else "") for s in case["sales"]]
    title = plain_title(case["post"])
    kept = agreeing(title, [c for c in sales if same_count(case["post"], c.title)])
    return value_sales(title, kept, TODAY) if kept else None


def score_prices(cases: list[dict]) -> dict:
    """How often the price lands in the reseller's band, and what is wrong with the others ("none" priced nothing).

    A case where no sale is of the product ("none_right") is right without a price: it is not among the "cases"."""
    priced = [c for c in cases if not c.get("none_right")]
    out = {"cases": len(priced), "in band": 0, "too high": [], "too low": [], "none": [], "too sure": [], "none is right": len(cases) - len(priced),
           "should be none": [(c["id"], v.price) for c in cases if c.get("none_right") and (v := value(c)) is not None]}
    for case in priced:
        v = value(case)
        if v is None:
            out["none"].append(case["id"])
            continue
        where = "too high" if v.price > case["fair_high"] else "too low" if v.price < case["fair_low"] else ""
        if where:
            out[where].append((case["id"], round(v.price / (case["fair_high"] if where == "too high" else case["fair_low"]), 3), v.confidence))
        else:
            out["in band"] += 1
        if case["confidence"] == ["low"] and v.confidence != "low":
            out["too sure"].append(case["id"])
    return out


def report() -> str:
    lines, cases = [], pairs()
    lanes = sorted({c["category"] for c in cases if of_the_lanes(c)})
    parts = [("all", cases), *((n, [c for c in cases if c["set"] == n]) for n in ("first", "unseen-1", "unseen-2", "lanes-dev", "lanes-own", "lanes-unseen-1", "lanes-unseen-2", "lanes-unseen-3", "lanes-unseen-4")),
             *((lane, [c for c in cases if of_the_lanes(c) and c["category"] == lane]) for lane in lanes)]
    for name, part in parts:
        if part:
            s = score_titles(part)
            lines.append(f"titles, {name:14} {s.cases:4} cases: {len(s.wrong)} wrong matches, {s.kept} of {s.genuine} genuine sales kept "
                         f"({s.kept_share:.0%}), {s.right_share:.1%} right")
            if name == "all":
                lines.append("  missed most often: " + ", ".join(f"{k} {n}" for k, n in Counter(c["kind"] for c in s.missed).most_common(5)))
                lines += [f"  WRONG {c['id']}: {c['post']} | {c['sale']} ({c['why']})" for c in s.wrong]
    p = score_prices(scenarios())
    lines.append(f"prices                {p['cases']:4} cases: {p['in band']} in the band, {len(p['too high'])} too high, {len(p['too low'])} too low, {len(p['none'])} without a price; "
                 f"{p['none is right'] - len(p['should be none'])} of {p['none is right']} rightly without one")
    lines += [f"  {k}: {p[k]}" for k in ("too high", "too low", "none", "too sure", "should be none") if p[k]]
    return "\n".join(lines)


if __name__ == "__main__":
    print(report())
