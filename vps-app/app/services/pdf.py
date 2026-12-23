"""A small PDF writer for the accounts summary: A4 pages of text, lines and boxes in Helvetica.

The app runs in 384 MB, and a PDF library would take 50 MB of it for one page a month. Every PDF reader has Helvetica built in,
so nothing is embedded. Characters it cannot show (emoji, other alphabets) are left out or written plainly.
"""

from __future__ import annotations

import unicodedata
import zlib

WIDTH, HEIGHT = 595.28, 841.89  # A4 in points

# Character widths of Helvetica and Helvetica Bold from space to "~", in thousandths of the font size (Adobe's published metrics)
_REGULAR = (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278,
            278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722,
            667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556,
            556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584)
_BOLD = (278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333,
         584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944,
         667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556,
         333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584)


def plain(text: str) -> str:
    """The text in letters Helvetica has: accents kept where they can be, everything else dropped."""
    out = []
    for ch in " ".join(str(text).split()):
        for c in (ch, *unicodedata.normalize("NFKD", ch)):
            try:
                c.encode("cp1252")
            except UnicodeEncodeError:
                continue
            out.append(c)
            if c == ch:
                break
    return " ".join("".join(c for c in out if c.isprintable()).split())


def text_width(text: str, size: float, bold: bool = False) -> float:
    table, total = _BOLD if bold else _REGULAR, 0
    for ch in text:
        base = ch if " " <= ch <= "~" else unicodedata.normalize("NFKD", ch)[0]
        total += table[ord(base) - 32] if " " <= base <= "~" else 1000 if ch in "—…™" else 556
    return total * size / 1000


def fit(text: str, size: float, width: float, bold: bool = False) -> str:
    """Cut to the width, with an ellipsis."""
    if text_width(text, size, bold) <= width:
        return text
    while text and text_width(f"{text}…", size, bold) > width:
        text = text[:-1]
    return f"{text.rstrip()}…"


def wrap(text: str, size: float, width: float, bold: bool = False) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        if line and text_width(f"{line} {word}", size, bold) > width:
            lines.append(line)
            line = ""
        line = f"{line} {word}".strip()
    return [*lines, line] if line else lines


class Pdf:
    def __init__(self, title: str) -> None:
        self.title, self.pages = plain(title), []  # type: ignore[var-annotated]
        self.add_page()

    def add_page(self) -> None:
        self.pages.append([])

    def _put(self, op: str, page: int | None = None) -> None:
        self.pages[-1 if page is None else page].append(op)

    def text(self, x: float, y: float, text: str, size: float = 9, *, bold: bool = False, grey: float = 0.1, right: bool = False,
             page: int | None = None) -> None:
        """``y`` is measured from the top of the page. ``right`` ends the text at ``x``."""
        text = plain(text)
        x -= text_width(text, size, bold) if right else 0
        safe = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        self._put(f"{grey:.2f} g BT /F{2 if bold else 1} {size:g} Tf {x:.2f} {HEIGHT - y:.2f} Td ({safe}) Tj ET", page)

    def line(self, x1: float, y: float, x2: float, grey: float = 0.8, width: float = 0.5) -> None:
        self._put(f"{grey:.2f} G {width:g} w {x1:.2f} {HEIGHT - y:.2f} m {x2:.2f} {HEIGHT - y:.2f} l S")

    def box(self, x: float, y: float, width: float, height: float, grey: float = 0.95) -> None:
        self._put(f"{grey:.2f} g {x:.2f} {HEIGHT - y - height:.2f} {width:.2f} {height:.2f} re f")

    def output(self) -> bytes:
        objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", *(
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>".encode() for name in ("Helvetica", "Helvetica-Bold"))]
        kids = []
        for ops in self.pages:
            stream = zlib.compress("\n".join(ops).encode("cp1252"))
            objects.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(stream), stream))
            objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] /Contents {len(objects)} 0 R "
                           "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>".encode())
            kids.append(f"{len(objects)} 0 R")
        objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()
        title = self.title.encode("utf-16-be").hex().upper()
        objects.append(f"<< /Title <FEFF{title}> /Producer (Resell Intel) >>".encode())
        out, places = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
        for n, body in enumerate(objects, 1):
            places.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % p for p in places)
        out += b"trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, len(objects), xref)
        return bytes(out)
