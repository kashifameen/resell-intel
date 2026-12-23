"""app.css is built from the class names in the templates. The stamp in its first line says which names it was built from,
so a test can tell when a template changed and ./build.sh was not run."""

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "app" / "static" / "app.css"
SOURCES = [*(ROOT / "app" / "templates").rglob("*.html"), *(ROOT / "app" / "static").glob("*.js")]


def words() -> str:
    found: set[str] = set()
    for path in SOURCES:
        if path.name != "htmx.min.js":
            found |= set(re.findall(r"[^\s\"'`<>={}]+", path.read_text(encoding="utf-8")))
    # only what can be a Tailwind class: lower case, with a dash, a colon or a bracket in it, or one of its short words
    names = {w for w in found if re.fullmatch(r"-?[a-z0-9][a-z0-9:/.\[\]()#%,_&>*+!-]*", w) and re.search(r"[-:\[]", w)}
    parts = [*sorted(names), *((ROOT / "ui" / name).read_text(encoding="utf-8") for name in ("styles.css", "tailwind.config.js"))]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def read() -> str:
    found = re.match(r"/\* built from ([0-9a-f]{16}) \*/", CSS.read_text(encoding="utf-8")[:60])
    return found.group(1) if found else ""


def write() -> None:
    css = re.sub(r"^/\* built from [0-9a-f]{16} \*/\n", "", CSS.read_text(encoding="utf-8"))
    CSS.write_text(f"/* built from {words()} */\n{css}", encoding="utf-8")
