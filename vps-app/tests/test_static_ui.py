"""What every page is made of: the app's own files only, nothing inline, and a stylesheet that was built from these templates."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = sorted((ROOT / "app" / "templates").rglob("*.html"))


def _stamp():
    spec = importlib.util.spec_from_file_location("stamp", ROOT / "ui" / "stamp.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_stylesheet_was_built_from_these_templates():
    stamp = _stamp()
    assert stamp.read() == stamp.words(), "a template, script or style changed: run ui/build.sh"


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.relative_to(ROOT / "app" / "templates").as_posix())
def test_no_template_has_inline_scripts_or_outside_files(path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"\s(on[a-z]+|hx-on[:a-z-]*)=[\"']", text), "an inline handler"
    for tag in re.findall(r"<script[^>]*>", text):
        assert 'type="application/json"' in tag or 'src="{{ static_url(' in tag, tag
    assert "javascript:" not in text
    for tag in re.findall(r"<(?:link|iframe|embed|object)[^>]*>", text):
        assert "http" not in tag and "//" not in tag, tag
    assert "unpkg" not in text and "googleapis" not in text and "tailwindcss.com" not in text


def test_every_static_file_a_template_names_exists(client):
    names = {n for p in TEMPLATES for n in re.findall(r"static_url\(['\"]([^'\"]+)", p.read_text(encoding="utf-8"))}
    assert {"app.css", "app.js", "feed.js", "htmx.min.js", "native.js", "scan.js"} <= names
    for name in names:
        reply = client.get(f"/static/{name}?v=1")
        assert reply.status_code == 200 and "immutable" in reply.headers["cache-control"], name


@pytest.mark.parametrize("path", ["/", "/settings", "/alerts", "/ledger", "/holdings", "/watchlist", "/auctions", "/scan", "/raffles", "/drops", "/analytics"])
def test_every_page_has_the_phone_bar_and_the_manifest(client, path):
    page = client.get(path).text
    assert 'id="tabBar"' in page and 'rel="manifest" href="/manifest.json"' in page
    assert not re.search(r"<script(?![^>]*(?:src=|application/json))", page) and not re.search(r"\son[a-z]+=\"", page)
    assert set(re.findall(r'<script[^>]*src="([^"?]+)', page)) <= {f"/static/{n}" for n in ("app.js", "htmx.min.js", "native.js", "feed.js", "scan.js", "charts.js")}


def test_the_htmx_copy_is_the_published_one():
    import hashlib

    # the hash of htmx.org 2.0.4 dist/htmx.min.js
    assert hashlib.sha256((ROOT / "app" / "static" / "htmx.min.js").read_bytes()).hexdigest().startswith("e209dda5")
