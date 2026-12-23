"""Installing the site on a phone: the manifest, its icons, the service worker and the offline page."""

from __future__ import annotations

import json
import re
import struct


def test_the_manifest_is_complete_and_its_icons_are_the_sizes_it_says(anon_client):
    reply = anon_client.get("/manifest.json")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("application/manifest+json")
    m = reply.json()
    assert m["name"] == "Resell Intel UK" and m["start_url"] == "/" and m["scope"] == "/" and m["display"] == "standalone"
    assert {(i["sizes"], i["purpose"]) for i in m["icons"]} == {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}
    for icon in m["icons"]:
        picture = anon_client.get(icon["src"])
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/png"
        assert "x".join(str(n) for n in struct.unpack(">II", picture.content[16:24])) == icon["sizes"]
    for shortcut in m["shortcuts"]:
        assert anon_client.get(shortcut["url"], follow_redirects=False).status_code in (200, 303)


def test_the_service_worker_covers_the_site_and_keeps_only_static_files(anon_client):
    reply = anon_client.get("/sw.js")
    assert reply.status_code == 200 and "javascript" in reply.headers["content-type"] and reply.headers["cache-control"] == "no-cache"
    code = reply.text
    assert "__VERSION__" not in code and "__SHELL__" not in code
    shell = json.loads(re.search(r"const SHELL = (\[.*?\]);", code).group(1))
    assert "/offline" in shell and all(a.startswith("/static/") or a == "/offline" for a in shell)
    for address in shell:  # one missing file and the browser refuses the whole worker
        assert anon_client.get(address).status_code == 200, address
    assert "request.method !== 'GET'" in code and "startsWith('/static/')" in code


def test_a_new_release_of_any_kept_file_is_a_new_worker(monkeypatch):
    from app.routers import pwa

    pwa._worker.cache_clear()
    before = pwa._worker()
    pwa._worker.cache_clear()
    monkeypatch.setattr(pwa, "static_url", lambda name: f"/static/{name}?v=other")
    after = pwa._worker()
    pwa._worker.cache_clear()
    version = lambda code: re.search(r'const VERSION = "(\w+)"', code).group(1)  # noqa: E731
    assert version(before) != version(after)


def test_the_offline_page_is_the_same_for_everyone(client, anon_client):
    page = client.get("/offline")
    assert page.status_code == 200 and "You're offline" in page.text and page.text == anon_client.get("/offline").text
