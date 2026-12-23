"""eBay searches go through the Proxmox LXC (home connection) and fall back to the VPS directly."""

from __future__ import annotations

import asyncio
import gzip
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import ebay_uk
from app.services.remote_fetch import RemoteFetchBroker, is_allowed_url, set_remote_fetcher

from test_forwarder import _load_forwarder_module

SOLD_HTML = """<ul class="srp-results">
  <li class="s-card" data-listingid="123456789012"><div class="s-card__title">LEGO Icons Orchid 10311</div>
  <span class="s-card__price">£34.99</span><div class="s-card__caption">Sold  9 Dec 2026</div>
  <a class="su-link" href="https://www.ebay.co.uk/itm/123456789012">x</a></li>
  <li class="s-card" data-listingid="223456789012"><div class="s-card__title">LEGO Orchid 10311 sealed</div>
  <span class="s-card__price">£36.00</span><div class="s-card__caption">Sold  8 Dec 2026</div>
  <a class="su-link" href="https://www.ebay.co.uk/itm/223456789012">x</a></li>
</ul>"""
CAPTCHA_HTML = "<html><title>Pardon Our Interruption</title></html>"
KEY = {"X-API-Key": "super-secret-ingest-key"}


@pytest.fixture(autouse=True)
def _reset_broker():
    yield
    set_remote_fetcher(None)


def test_only_ebay_urls_are_ever_handed_out():
    assert is_allowed_url("https://www.ebay.co.uk/sch/i.html?_nkw=x")
    for bad in ("http://www.ebay.co.uk/sch", "https://ebay.co.uk.evil.com/x", "https://10.0.0.1/", "https://deals.kashjelly.vip/"):
        assert not is_allowed_url(bad), bad

    async def go():
        broker = RemoteFetchBroker()
        broker.last_poll_at = time.monotonic()
        return await broker.fetch("https://example.com/", timeout=0.1)

    assert asyncio.run(go()) is None


def test_broker_round_trip_timeout_and_offline():
    async def go():
        broker = RemoteFetchBroker()
        assert await broker.fetch("https://www.ebay.co.uk/sch/i.html?_nkw=a", timeout=0.1) is None  # nobody polling
        poll = asyncio.create_task(broker.next_jobs(wait=2))
        await asyncio.sleep(0.01)
        fetch = asyncio.create_task(broker.fetch("https://www.ebay.co.uk/sch/i.html?_nkw=a", timeout=2))
        jobs = await poll
        assert [j["url"] for j in jobs] == ["https://www.ebay.co.uk/sch/i.html?_nkw=a"]
        assert broker.complete(jobs[0]["id"], status=200, final_url="u", html="<html>ok</html>")
        result = await fetch
        assert result.status == 200 and result.html == "<html>ok</html>"
        assert not broker.complete(jobs[0]["id"], status=200, final_url="u", html="late")  # already done

        assert await broker.fetch("https://www.ebay.co.uk/sch/i.html?_nkw=b", timeout=0.05) is None  # times out
        assert broker.stats().get("home_timeout") == 1
        broker.paused_until = time.monotonic() + 60
        assert not broker.online  # eBay captcha at home: VPS goes direct

    asyncio.run(go())


def test_job_endpoints_need_key_and_cap_size(test_settings):
    app = create_app(custom_settings=test_settings)
    c = TestClient(app)
    assert c.get("/api/forwarder/jobs?wait=0").status_code == 401
    assert c.get("/api/forwarder/jobs?wait=0", headers=KEY).json() == {"jobs": []}
    assert c.post("/api/forwarder/jobs/j1/result", content=b"{}", headers={"Content-Type": "application/json"}).status_code == 401
    ok = c.post("/api/forwarder/jobs/j1/result", content=gzip.compress(b'{"status":200,"html":"x"}'),
                headers={**KEY, "Content-Encoding": "gzip"})
    assert ok.status_code == 202 and ok.json()["status"] == "expired"
    bomb = gzip.compress(json.dumps({"html": "a" * (5 * 1024 * 1024)}).encode())
    assert c.post("/api/forwarder/jobs/j1/result", content=bomb, headers={**KEY, "Content-Encoding": "gzip"}).status_code == 413
    health = c.get("/health").json()
    assert health["ebay"] == {"via_home_online": True, "last_hour": {}}  # the poll above counts as online


def _direct_client(calls: list[str], html: str = "<html>nothing</html>") -> httpx.AsyncClient:
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=html)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_end_to_end_forwarder_fetches_ebay_for_the_vps(test_settings, tmp_path):
    """Real forwarder client <-> real app (ASGI): the sold search is served from 'home', not the VPS."""
    mod = _load_forwarder_module()
    app = create_app(custom_settings=test_settings)
    ebay_calls: list[str] = []

    def ebay_handler(request):
        ebay_calls.append(str(request.url))
        return httpx.Response(200, text=SOLD_HTML)

    async def go():
        vps = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://deals.example.com")
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="super-secret-ingest-key", http_client=vps, state_path=tmp_path / "s.json",
            jobs_url=mod.default_jobs_url("https://deals.example.com/api/ingest"), ebay_min_gap=0,
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(ebay_handler)),
        )
        assert fwd.jobs_url == "https://deals.example.com/api/forwarder/jobs"
        await fwd.poll_jobs_once(wait=0)  # first poll marks the home connection online
        direct_calls: list[str] = []
        lookup = asyncio.create_task(ebay_uk.fetch_ebay_uk_sold_comps("lego 10311", http_client=_direct_client(direct_calls)))
        handled = 0
        for _ in range(20):
            handled += await fwd.poll_jobs_once(wait=0.2)
            if handled:
                break
        comps = await lookup
        await vps.aclose()
        return comps, direct_calls, handled, fwd.heartbeat_payload()

    comps, direct_calls, handled, beat = asyncio.run(go())
    assert handled == 1 and len(ebay_calls) == 1 and "LH_Sold=1" in ebay_calls[0]
    assert direct_calls == []  # the VPS never hit eBay itself
    assert [c.url for c in comps] == ["https://www.ebay.co.uk/itm/123456789012", "https://www.ebay.co.uk/itm/223456789012"]
    assert app.state.remote_fetch.stats().get("home_ok") == 1
    assert beat["ebay_fetches_1h"] == 1


def test_captcha_at_home_falls_back_to_direct_and_pauses(test_settings, tmp_path):
    mod = _load_forwarder_module()
    app = create_app(custom_settings=test_settings)

    async def go():
        vps = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://deals.example.com")
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="super-secret-ingest-key", http_client=vps, state_path=tmp_path / "s.json",
            jobs_url="https://deals.example.com/api/forwarder/jobs", ebay_min_gap=0,
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=CAPTCHA_HTML))),
        )
        await fwd.poll_jobs_once(wait=0)
        direct_calls: list[str] = []
        lookup = asyncio.create_task(ebay_uk.fetch_ebay_uk_sold_comps("lego 10311", http_client=_direct_client(direct_calls, SOLD_HTML)))
        for _ in range(20):
            if await fwd.poll_jobs_once(wait=0.2):
                break
        comps = await lookup
        # the next job is refused straight away while paused
        refused = await fwd.run_ebay_job({"id": "x", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=y"})
        await vps.aclose()
        return comps, direct_calls, fwd, refused

    comps, direct_calls, fwd, refused = asyncio.run(go())
    assert len(direct_calls) == 1 and len(comps) == 2  # served by the VPS fallback
    assert app.state.remote_fetch.stats().get("home_bot_check") == 1
    assert fwd.ebay_paused_until > time.monotonic() + 800
    assert refused["status"] == 429 and fwd.heartbeat_payload()["ebay_paused_seconds"] > 800


def test_forwarder_refuses_non_ebay_and_respects_hourly_cap(tmp_path):
    mod = _load_forwarder_module()
    hits: list[str] = []

    async def go():
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://d.example.com/api/ingest", ingest_secret="k",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(202))),
            state_path=tmp_path / "s.json", ebay_per_hour=2, ebay_min_gap=0,
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: hits.append(str(r.url)) or httpx.Response(200, text="ok"))),
        )
        bad = await fwd.run_ebay_job({"id": "1", "url": "https://192.168.1.1/admin"})
        results = [await fwd.run_ebay_job({"id": str(i), "url": f"https://www.ebay.co.uk/sch/i.html?_nkw={i}"}) for i in range(3)]
        return bad, results

    bad, results = asyncio.run(go())
    assert bad["status"] == 403
    assert [r["status"] for r in results] == [200, 200, 429]
    assert len(hits) == 2


def test_home_403_pauses_ebay_and_is_reported(tmp_path):
    mod = _load_forwarder_module()

    async def go():
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="k", state_path=tmp_path / "s.json", jobs_url="https://deals.example.com/api/forwarder/jobs",
            ebay_min_gap=0,
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(403, text="<title>Error Page | eBay</title>Something went wrong on our end"))),
        )
        first = await fwd.run_ebay_job({"id": "1", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=a"})
        second = await fwd.run_ebay_job({"id": "2", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=b"})
        return fwd, first, second

    fwd, first, second = asyncio.run(go())
    assert first["status"] == 403 and second["status"] == 429  # backs off instead of hammering a block
    beat = fwd.heartbeat_payload()
    assert beat["ebay_last_status"] == 403 and beat["ebay_paused_seconds"] > 800


def test_status_coded_failures_are_totalled():
    from app.services.remote_fetch import RemoteFetchBroker

    broker = RemoteFetchBroker()
    for event in ("home_failed_403", "home_failed_403", "home_failed_0", "direct_http_403"):
        broker.record(event)
    stats = broker.stats()
    assert stats["home_failed_403"] == 2 and stats["home_failed"] == 3 and stats["direct_http_error"] == 1


def test_home_backoff_escalates_and_resets(tmp_path):
    mod = _load_forwarder_module()
    statuses = [403, 403, 200]

    async def go():
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="k", state_path=tmp_path / "s.json", jobs_url="https://deals.example.com/api/forwarder/jobs",
            ebay_min_gap=0,
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(statuses.pop(0), text="x"))),
        )
        job = {"id": "1", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=a"}
        await fwd.run_ebay_job(job)
        first_pause = fwd.ebay_paused_until - time.monotonic()
        fwd.ebay_paused_until = 0
        await fwd.run_ebay_job(job)
        second_pause = fwd.ebay_paused_until - time.monotonic()
        fwd.ebay_paused_until = 0
        await fwd.run_ebay_job(job)
        return first_pause, second_pause, fwd.ebay_refusals

    first_pause, second_pause, refusals = asyncio.run(go())
    assert 3500 < first_pause <= 3600 and second_pause > 6 * 3600 - 100 and refusals == 0


def test_home_lookups_are_spaced_out(tmp_path):
    mod = _load_forwarder_module()

    async def go():
        fwd = mod.ReadOnlyForwarderClient(
            target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="k", state_path=tmp_path / "s.json", jobs_url="https://deals.example.com/api/forwarder/jobs",
            ebay_http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="ok"))),
        )
        job = {"id": "1", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=a"}
        return (await fwd.run_ebay_job(job))["status"], (await fwd.run_ebay_job(job))["status"], fwd.ebay_per_hour

    first, second, per_hour = asyncio.run(go())
    assert first == 200 and second == 429 and per_hour == 20  # second one within a minute is refused, not queued


def test_no_direct_ebay_attempt_when_fallback_off(monkeypatch):
    from app.services import ebay_uk as mod

    monkeypatch.setattr(mod, "DIRECT_FALLBACK", False)
    calls: list[str] = []
    comps, ok = asyncio.run(mod.fetch_ebay_uk_sold_comps_checked("lego 10311", http_client=_direct_client(calls)))
    assert comps == [] and ok is False and calls == []  # home offline and no VPS attempt


@pytest.mark.parametrize("to, followed", [
    ("https://www.ebay.co.uk/sch/i.html?_nkw=b", True), ("/sch/i.html?_nkw=b", True), ("http://192.168.1.1/admin", False), ("https://evil.example/", False),
    ("https://www.ebay.co.uk:8443/", False), ("http://www.ebay.co.uk/", False),
])
def test_a_redirect_never_leads_the_home_reader_into_the_home_network(tmp_path, to, followed):
    asked = []

    def ebay(request):
        asked.append(str(request.url))
        return httpx.Response(302, headers={"Location": to}) if len(asked) == 1 else httpx.Response(200, text="<html>router password</html>")

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(ebay), follow_redirects=True)
        fwd = _load_forwarder_module().ReadOnlyForwarderClient(
            target_guild_id=1, watch_channel_ids=set(), vps_ingest_url="https://d.example.com/api/ingest", ingest_secret="k", ebay_http_client=client, state_path=tmp_path / "s.json")
        return await fwd.run_ebay_job({"id": "1", "url": "https://www.ebay.co.uk/sch/i.html?_nkw=a"})

    result = asyncio.run(go())
    assert (result["status"] == 200 and len(asked) == 2) if followed else (result == {"status": 403, "final_url": "", "html": ""} and len(asked) == 1)


def test_a_circle_of_redirects_ends(tmp_path):
    asked = []

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: asked.append(1) or httpx.Response(302, headers={"Location": "/again"})))
        fwd = _load_forwarder_module().ReadOnlyForwarderClient(
            target_guild_id=1, watch_channel_ids=set(), vps_ingest_url="https://d.example.com/api/ingest", ingest_secret="k", ebay_http_client=client, state_path=tmp_path / "s.json")
        return await fwd.run_ebay_job({"id": "1", "url": "https://www.ebay.co.uk/a"})

    assert asyncio.run(go())["status"] == 302 and len(asked) == 4
