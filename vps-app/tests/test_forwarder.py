"""Tests for the Proxmox LXC read-only Discord forwarder."""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime, timezone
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
        title="Nike Dunk Low Panda UK 9",
        description="Restock live now!",
        url="https://www.nike.com/gb/t/dunk-low-dd1391-100",
        author=SimpleNamespace(name="UK Monitor", url=""),
        footer=SimpleNamespace(text="Stock Alert"),
        image=SimpleNamespace(url="https://img.example.com/dunk.png"),
        thumbnail=None,
        fields=[
            SimpleNamespace(name="Price", value="£89.99", inline=True),
            SimpleNamespace(name="SKU", value="DD1391-100", inline=True),
        ],
    )
    msg = SimpleNamespace(
        guild=SimpleNamespace(id=999, name="UK Cooks"),
        channel=SimpleNamespace(id=1234, name="sneaker-restocks"),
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
    assert payload["channel_name"] == "sneaker-restocks"
    assert payload["channel_id"] == "1234"
    assert payload["content"] == "Go go go!"
    assert len(payload["embeds"]) == 1
    assert payload["embeds"][0]["title"] == "Nike Dunk Low Panda UK 9"
    assert payload["embeds"][0]["fields"][0]["value"] == "£89.99"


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
