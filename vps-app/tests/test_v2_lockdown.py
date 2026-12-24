"""24 Dec 2026, phase 1 of the v2 upgrades: nobody pushes to main by a stored permission, sign-up needs the invite code, and
every reader gives the app's own name."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services import ebay_uk, listing_images
from app.services.remote_fetch import set_remote_fetcher
from app.services.user_agent import PAGE_READER

from test_forwarder import _load_forwarder_module

REPO = Path(__file__).resolve().parents[2]
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 600


def test_no_stored_permission_reaches_main():
    allowed = json.loads((REPO / ".claude" / "settings.json").read_text())["permissions"]["allow"]
    assert not [rule for rule in allowed if re.search(r"\bmain\b|\bpush\b|\bmerge\b", rule)]


def test_sign_up_needs_the_invite_code_unless_the_owner_says_otherwise(test_settings, monkeypatch):
    monkeypatch.delenv("OPEN_REGISTRATION", raising=False)
    assert Settings(_env_file=None).open_registration is False
    form = {"email": "friend@example.com", "password": "garden-shed-42"}
    closed = {k: v for k, v in test_settings.model_dump().items() if k != "open_registration"}
    app = create_app(custom_settings=Settings(_env_file=None, **closed))  # as on a server whose .env says nothing about it
    web = TestClient(app)
    assert 'name="invite_code"' in web.get("/register").text
    assert web.post("/register", data=form, follow_redirects=False).status_code == 403
    assert web.post("/register", data={**form, "invite_code": "wrong"}, follow_redirects=False).status_code == 403
    assert web.post("/register", data={**form, "invite_code": "INVITE-2026"}, follow_redirects=False).status_code == 303
    again = TestClient(app).post("/login", data={"email": form["email"], "password": form["password"]}, follow_redirects=False)
    assert again.status_code == 303 and again.headers["location"] == "/"


def test_no_reader_calls_itself_a_browser():
    sources = [*(REPO / "vps-app" / "app").rglob("*.py"), *(REPO / "lxc-forwarder").glob("*.py"), *(REPO / "vps-app" / "scripts").rglob("*.py")]
    assert len(sources) > 50
    assert not [p.name for p in sources if re.search(r"Mozilla/|AppleWebKit|Chrome/\d", p.read_text(encoding="utf-8"))]
    assert PAGE_READER.startswith("resell-intel/") and "@" not in PAGE_READER


@pytest.fixture()
def names():
    """Every request made through it answers with a photo; the names given are kept."""
    seen: list[str] = []

    def answer(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return client, seen


def test_the_photo_reader_and_the_ebay_reader_give_their_own_name(names, monkeypatch):
    client, seen = names
    set_remote_fetcher(None)
    monkeypatch.setattr(ebay_uk, "PAGE_READS", True)
    monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", True)

    async def go():
        photos = await listing_images.fetch_listing_images(["https://cdn.shopify.com/a.png"], http_client=client)
        await listing_images.find_og_image(client, "https://www.ebay.co.uk/itm/117318210332")
        await ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 10311", http_client=client)
        await ebay_uk.fetch_ebay_uk_active_asks("LEGO 10311", http_client=client)
        await ebay_uk.fetch_ebay_uk_listing_counts("LEGO 10311", http_client=client)
        await ebay_uk.verify_listing_url("https://www.ebay.co.uk/itm/117318210332", http_client=client)
        return photos

    assert len(asyncio.run(go())) == 1  # and it still brings the photo
    assert len(seen) == 7 and set(seen) == {PAGE_READER}


def test_the_forwarder_gives_one_name_to_ebay_and_to_the_app():
    forwarder = _load_forwarder_module()
    assert forwarder.EBAY_HEADERS["User-Agent"].startswith(forwarder.USER_AGENT) and forwarder.USER_AGENT.startswith("resell-intel-forwarder/")


def test_ebays_search_pages_are_left_alone_unless_switched_on(names, monkeypatch):
    client, seen = names
    assert Settings(_env_file=None).ebay_page_reads is False
    monkeypatch.setattr(ebay_uk, "PAGE_READS", False)
    monkeypatch.setattr(ebay_uk, "DIRECT_FALLBACK", True)

    async def go():
        return (await ebay_uk.fetch_ebay_uk_sold_comps_checked("LEGO 10311", http_client=client),
                await ebay_uk.fetch_ebay_uk_active_asks("LEGO 10311", http_client=client),
                await ebay_uk.fetch_ebay_uk_listing_counts("LEGO 10311", http_client=client))

    assert asyncio.run(go()) == (([], False), (None, []), (None, None)) and seen == []  # not read, which is not "no sales"
