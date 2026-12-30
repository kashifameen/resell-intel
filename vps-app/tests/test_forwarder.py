"""Tests for the Proxmox LXC read-only Discord forwarder."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest


def _load_forwarder_module():
    """Import lxc-forwarder/forwarder.py with a lightweight discord stub if discord.py-self is absent."""
    if "discord" not in sys.modules:
        stub = types.ModuleType("discord")

        class _Client:
            def __init__(self, **kwargs):
                self.user = SimpleNamespace(name="burner")

            async def close(self):
                pass

            def get_guild(self, guild_id):
                return None

        stub.Client = _Client
        stub.Message = object
        stub.LoginFailure = type("LoginFailure", (Exception,), {})
        stub.Object = lambda id: SimpleNamespace(id=id)
        sys.modules["discord"] = stub

    forwarder_path = Path(__file__).resolve().parents[2] / "lxc-forwarder" / "forwarder.py"
    spec = importlib.util.spec_from_file_location("lxc_forwarder_mod", forwarder_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_channel_allowlist():
    mod = _load_forwarder_module()
    assert mod.parse_channel_allowlist("") == set()
    assert mod.parse_channel_allowlist("111, 222 ,333") == {111, 222, 333}


def test_should_forward_and_build_payload():
    mod = _load_forwarder_module()
    embed = SimpleNamespace(
        title="LEGO Star Wars Venator 75367",
        description="Restock live now!",
        url="https://www.johnlewis.com/lego-75367",
        author=SimpleNamespace(name="UK Monitor", url=""),
        footer=SimpleNamespace(text="Stock Alert"),
        image=SimpleNamespace(url="https://img.example.com/lego.png"),
        thumbnail=None,
        fields=[
            SimpleNamespace(name="Price", value="£399.99", inline=True),
            SimpleNamespace(name="SKU", value="75367", inline=True),
        ],
    )
    msg = SimpleNamespace(
        guild=SimpleNamespace(id=999, name="UK Cooks"),
        channel=SimpleNamespace(id=1234, name="lego-restocks"),
        content="Go go go!",
        embeds=[embed],
        created_at=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
    )

    assert mod.should_forward_message(msg, target_guild_id=999, watch_channel_ids=set()) is True
    assert mod.should_forward_message(msg, target_guild_id=999, watch_channel_ids={1234}) is True
    assert mod.should_forward_message(msg, target_guild_id=999, watch_channel_ids={5555}) is False
    assert mod.should_forward_message(msg, target_guild_id=888, watch_channel_ids=set()) is False

    payload = mod.build_payload(msg)
    assert payload["guild_name"] == "UK Cooks"
    assert payload["channel_name"] == "lego-restocks"
    assert payload["channel_id"] == "1234"
    assert payload["content"] == "Go go go!"
    assert len(payload["embeds"]) == 1
    assert payload["embeds"][0]["title"] == "LEGO Star Wars Venator 75367"
    assert payload["embeds"][0]["fields"][0]["value"] == "£399.99"


@pytest.mark.asyncio
async def test_forward_payload_sends_api_key_header():
    mod = _load_forwarder_module()
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["api_key"] = request.headers.get("X-API-Key")
        captured["url"] = str(request.url)
        return httpx.Response(202, json={"status": "queued"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as mock_http:
        client = mod.ReadOnlyForwarderClient(
            target_guild_id=999,
            watch_channel_ids=set(),
            vps_ingest_url="https://deals.example.com/api/ingest",
            ingest_secret="my-secret-key",
            http_client=mock_http,
        )
        ok = await client.forward_payload(
            {
                "guild_name": "UK Cooks",
                "channel_name": "argos-alerts",
                "channel_id": "123",
                "content": "PS5 Pro £499 https://www.argos.co.uk/product/12345",
                "embeds": [],
                "timestamp": "2026-12-12T12:00:00+00:00",
            }
        )

    assert ok is True
    assert captured["api_key"] == "my-secret-key"
    assert captured["url"] == "https://deals.example.com/api/ingest"


# ---------------------------------------------------------------- catch-up, edits, heartbeat

def _msg(mod_id: int, *, channel_id: int = 1234, minutes_ago: float = 5, content: str = "PS5 £399 https://argos.co.uk/p/1",
         embeds=None, attachments=None):
    return SimpleNamespace(
        id=mod_id,
        guild=SimpleNamespace(id=999, name="UK Cooks"),
        channel=SimpleNamespace(id=channel_id, name="argos-alerts"),
        content=content,
        embeds=embeds or [],
        attachments=attachments or [],
        created_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
    )


class _FakeChannel:
    def __init__(self, channel_id: int, messages):
        self.id = channel_id
        self.name = f"chan-{channel_id}"
        self.messages = messages
        self.calls: list[dict] = []

    def history(self, *, limit, after, oldest_first):
        self.calls.append({"limit": limit, "after": after.id, "oldest_first": oldest_first})

        async def gen():
            for m in self.messages:
                if m.id > after.id:
                    yield m

        return gen()


def _client(mod, tmp_path, handler, **kw):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return mod.ReadOnlyForwarderClient(
        target_guild_id=999, watch_channel_ids=set(), vps_ingest_url="https://deals.example.com/api/ingest",
        ingest_secret="k", http_client=http, state_path=tmp_path / "state.json", catch_up_pace=0, **kw,
    )


def _then(mod, minutes_ago, n=0, **kw):
    """A post of then, with the ID Discord would have given it."""
    return _msg(mod.first_id_at(datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)) + n, minutes_ago=minutes_ago, **kw)


@pytest.mark.asyncio
async def test_catch_up_forwards_only_missed_recent_messages_and_saves_state(tmp_path):
    mod = _load_forwarder_module()
    sent: list[str] = []

    def handler(request):
        sent.append(json.loads(request.content)["message_id"])
        return httpx.Response(202)

    seen, old, missed, empty = _then(mod, 60 * 9), _then(mod, 60 * 8), _then(mod, 30), _then(mod, 20, content="", embeds=[])
    (tmp_path / "state.json").write_text(json.dumps({"last_ids": {"1234": seen.id}}))
    client = _client(mod, tmp_path, handler)
    watched = _FakeChannel(1234, [seen, old, missed, empty])
    fresh = _FakeChannel(5678, [_then(mod, 10, channel_id=5678)])  # never forwarded from: no first-run flood
    guild = SimpleNamespace(id=999, name="UK Cooks", text_channels=[watched, fresh], get_channel=lambda cid: None)

    now = datetime.now(timezone.utc)
    assert await client.catch_up(guild, now=now) == 1
    assert sent == [str(missed.id)]
    assert watched.calls == [{"limit": 50, "after": mod.first_id_at(now - timedelta(hours=6)), "oldest_first": True}]
    assert fresh.calls == []
    assert json.loads((tmp_path / "state.json").read_text())["last_ids"]["1234"] == missed.id
    watched.calls.clear()
    assert await client.catch_up(guild) == 0 and watched.calls[0]["after"] == missed.id  # from the last one on, when that is not so long ago
    await client._http.aclose()


def test_the_id_of_a_moment_is_discords():
    mod = _load_forwarder_module()
    assert mod.first_id_at(datetime(2016, 4, 30, 11, 18, 25, 796000, tzinfo=timezone.utc)) == 175928847299117063 >> 22 << 22  # the example in Discord's own documentation
    assert mod.first_id_at(datetime(2010, 1, 1, tzinfo=timezone.utc)) == 0


@pytest.mark.asyncio
async def test_posts_that_come_in_during_a_catch_up_hide_nothing_and_are_sent_once(tmp_path):
    """Sixty channels take minutes, and in each a live post came in before its turn: 195 of 716 missed posts were fetched."""
    mod = _load_forwarder_module()
    sent: list[int] = []

    def handler(request):
        sent.append(int(json.loads(request.content)["message_id"]))
        return httpx.Response(202)

    channels = [_FakeChannel(cid, [_then(mod, 60 - n, n=cid, channel_id=cid) for n in range(5)]) for cid in (11, 12, 13)]
    client = _client(mod, tmp_path, handler)
    client.state.last_ids = {str(c.id): mod.first_id_at(datetime.now(timezone.utc) - timedelta(hours=2)) for c in channels}
    missed = [m.id for c in channels for m in c.messages]
    live = [_then(mod, 0, n=c.id, channel_id=c.id) for c in channels]
    first = channels[0].history

    def history(**kw):
        async def gen():
            async for m in first(**kw):
                if m is channels[0].messages[0]:
                    for c, post in zip(channels, live):  # everybody posts while we are at the first channel
                        c.messages.append(post)
                        await client.forward_payload(mod.build_payload(post))
                yield m

        return gen()

    channels[0].history = history
    guild = SimpleNamespace(id=999, name="UK Cooks", text_channels=channels, get_channel=lambda cid: None)
    assert await client.catch_up(guild) == 15
    assert sorted(sent) == sorted(missed + [m.id for m in live])
    await client._http.aclose()


@pytest.mark.asyncio
async def test_after_a_day_away_the_last_six_hours_are_fetched(tmp_path):
    """The fifty posts after the last one we saw are all too old then."""
    mod = _load_forwarder_module()
    channel = _FakeChannel(1234, [_then(mod, m) for m in range(24 * 60, 0, -10)])
    plain = channel.history

    def limited(*, limit, **kw):
        async def gen():
            n = 0
            async for m in plain(limit=limit, **kw):
                if n >= limit:
                    return
                n += 1
                yield m

        return gen()

    channel.history = limited
    client = _client(mod, tmp_path, lambda request: httpx.Response(202))
    client.state.last_ids = {"1234": mod.first_id_at(datetime.now(timezone.utc) - timedelta(hours=24, minutes=5))}
    guild = SimpleNamespace(id=999, name="UK Cooks", text_channels=[channel], get_channel=lambda cid: None)
    assert await client.catch_up(guild) == 35  # one every ten minutes
    await client._http.aclose()


def test_it_does_not_remember_every_post_for_ever(tmp_path, monkeypatch):
    mod = _load_forwarder_module()
    monkeypatch.setattr(mod, "SENT_REMEMBERED", 3)
    client = _client(mod, tmp_path, lambda request: httpx.Response(202))
    for n in range(1, 6):
        client._record_forward({"channel_id": "1", "message_id": str(n)})
    client._record_forward({"channel_id": "1", "message_id": "x"})
    assert list(client._sent) == [3, 4, 5] and client.state.last_ids == {"1": 5}


# ---- a login that Discord refuses ----
async def _refused(mod, tmp_path, monkeypatch, caplog, meanwhile):
    beats, starts = [], []

    def handler(request):
        beats.append((request.url.path, json.loads(request.content)))
        return httpx.Response(202)

    client = _client(mod, tmp_path, handler, heartbeat_url="https://deals.example.com/api/forwarder/heartbeat")

    async def start(token):
        starts.append(token)
        raise mod.discord.LoginFailure("Improper token has been passed.")

    client.start = start
    stop = asyncio.Event()
    with caplog.at_level("INFO"):
        task = asyncio.create_task(mod.run(client, "very-secret-token", stop))
        await asyncio.sleep(0.05)
        await meanwhile(task, stop)
        await asyncio.wait_for(task, 2)
    assert starts == ["very-secret-token"] and "very-secret-token" not in caplog.text and "Log in to the account yourself first" in caplog.text
    assert [(path, beat["connected"], beat["reason"]) for path, beat in beats] == [("/api/forwarder/heartbeat", False, "login_refused")]


@pytest.mark.asyncio
async def test_a_refused_login_is_told_once_and_not_tried_again_at_once(tmp_path, monkeypatch, caplog):
    mod = _load_forwarder_module()
    assert mod.REFUSED_WAIT_SECONDS == 900

    async def restarted_by_hand(task, stop):
        assert not task.done()
        stop.set()

    await _refused(mod, tmp_path, monkeypatch, caplog, restarted_by_hand)


@pytest.mark.asyncio
async def test_after_the_wait_it_ends_and_is_started_again(tmp_path, monkeypatch, caplog):
    mod = _load_forwarder_module()
    monkeypatch.setattr(mod, "REFUSED_WAIT_SECONDS", 0.2)

    async def wait(task, stop):
        assert not task.done()

    await _refused(mod, tmp_path, monkeypatch, caplog, wait)


@pytest.mark.asyncio
async def test_another_fault_ends_it_as_before(tmp_path):
    mod = _load_forwarder_module()
    client = _client(mod, tmp_path, lambda request: httpx.Response(202))

    async def start(token):
        raise OSError("no network")

    client.start = start
    with pytest.raises(OSError):
        await mod.run(client, "t", asyncio.Event())
    assert client.heartbeat_payload()["reason"] == ""


def test_edit_forwarded_only_when_it_adds_deal_info():
    mod = _load_forwarder_module()
    bare = _msg(1, content="Restock incoming")
    with_price = _msg(1, content="Restock incoming £49.99")
    typo = _msg(1, content="Restock incoming!")
    photo_embed = SimpleNamespace(title="", description="", url="", author=None, footer=None,
                                  image=SimpleNamespace(url="https://cdn.example.com/p.jpg"), thumbnail=None, fields=[])
    with_photo = _msg(1, content="Restock incoming", embeds=[photo_embed])
    assert mod.edit_adds_deal_info(bare, with_price)
    assert mod.edit_adds_deal_info(bare, with_photo)
    assert not mod.edit_adds_deal_info(bare, typo)
    assert not mod.edit_adds_deal_info(with_price, _msg(1, content="Restock incoming £49.99 !!"))


@pytest.mark.asyncio
async def test_heartbeat_reports_forward_activity(tmp_path):
    mod = _load_forwarder_module()
    beats: list[dict] = []

    def handler(request):
        if request.url.path.endswith("/heartbeat"):
            assert request.headers["X-API-Key"] == "k"
            beats.append(json.loads(request.content))
        return httpx.Response(202)

    client = _client(mod, tmp_path, handler, heartbeat_url=mod.default_heartbeat_url("https://deals.example.com/api/ingest"))
    assert client.heartbeat_url == "https://deals.example.com/api/forwarder/heartbeat"
    await client.forward_payload(mod.build_payload(_msg(7)))
    assert await client.send_heartbeat()
    beat = beats[0]
    assert beat["forwarded_1h"] == 1 and beat["last_message_at"]
    assert set(beat) >= {"connected", "guild", "channels_watched", "last_message_at", "forwarded_1h", "last_catch_up"}
    await client._http.aclose()


@pytest.mark.asyncio
async def test_forwarder_sends_channel_list_with_categories(tmp_path):
    mod = _load_forwarder_module()
    sent: list[dict] = []

    def handler(request):
        sent.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(202, json={"status": "ok"})

    client = _client(mod, tmp_path, handler, channels_url=mod.default_channels_url("https://deals.example.com/api/ingest"))
    flips = SimpleNamespace(name="💸 FLIPS")
    chans = [SimpleNamespace(id=1, name="tcg-singles", category=flips, position=0),
             SimpleNamespace(id=2, name="rules", category=None, position=1)]
    guild = SimpleNamespace(id=999, name="UK Cooks", text_channels=chans)
    client.get_guild = lambda gid: guild

    assert await client.send_channel_catalogue() is True
    assert sent[0]["url"] == "https://deals.example.com/api/forwarder/channels"
    assert sent[0]["body"]["channels"] == [
        {"id": "1", "name": "tcg-singles", "category": "💸 FLIPS", "position": 0},
        {"id": "2", "name": "rules", "category": "", "position": 1},
    ]
    payload = mod.build_payload(SimpleNamespace(
        id=5, content="x", embeds=[], attachments=[], created_at=None, guild=guild,
        channel=SimpleNamespace(id=1, name="tcg-singles", category=flips)))
    assert payload["category_name"] == "💸 FLIPS"
