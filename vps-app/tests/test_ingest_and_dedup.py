"""Tests for POST /api/ingest auth, chatter filtering, ignored channels, and 24h deduplication."""

from __future__ import annotations

from app.services.normalizer import canonicalize_url


def test_canonicalize_url_strips_tracking_params():
    raw = "https://www.argos.co.uk/product/998877?utm_source=discord&ref=bot&color=black"
    assert canonicalize_url(raw) == "https://argos.co.uk/product/998877?color=black"


def test_ingest_rejects_invalid_api_key(client):
    resp = client.post(
        "/api/ingest",
        json={"guild_name": "UK Cooks", "channel_name": "deals", "content": "test"},
        headers={"X-API-Key": "wrong-key"},
    )
    assert resp.status_code == 401


def test_ingest_ignores_chatter_and_ignored_channels(client, test_settings):
    headers = {"X-API-Key": test_settings.ingest_secret}

    # Ignored channel
    r1 = client.post(
        "/api/ingest",
        json={
            "guild_name": "UK Cooks",
            "channel_name": "general",
            "channel_id": "1",
            "content": "LEGO 75192 £450 https://www.argos.co.uk/product/75192",
            "embeds": [],
        },
        headers=headers,
    )
    assert r1.status_code == 202
    assert r1.json()["reason"] == "ignored_channel"

    # Non-product chatter
    r2 = client.post(
        "/api/ingest",
        json={
            "guild_name": "UK Cooks",
            "channel_name": "lego-alerts",
            "channel_id": "2",
            "content": "Anyone cop anything good today?",
            "embeds": [],
        },
        headers=headers,
    )
    assert r2.status_code == 202
    assert r2.json()["reason"] == "non_product_chatter"

    # Excluded categories: show tickets and sneakers
    r3 = client.post(
        "/api/ingest",
        json={
            "guild_name": "UK Cooks",
            "channel_name": "uk-alerts",
            "channel_id": "3",
            "content": "Oasis Tour Tickets £120 https://www.ticketmaster.co.uk/event/123",
            "embeds": [],
        },
        headers=headers,
    )
    assert r3.status_code == 202
    assert r3.json()["reason"] == "excluded_category"

    r4 = client.post(
        "/api/ingest",
        json={
            "guild_name": "UK Cooks",
            "channel_name": "uk-alerts",
            "channel_id": "4",
            "content": "Air Jordan 4 Retro UK 9 £189.99 https://www.size.co.uk/product/aj4",
            "embeds": [],
        },
        headers=headers,
    )
    assert r4.status_code == 202
    assert r4.json()["reason"] == "ordinary_shoes"  # no colour named, so nothing says that it sells above the shop's price


def test_ingest_queues_product_lead_and_deduplicates_24h(client, test_settings):
    headers = {"X-API-Key": test_settings.ingest_secret}

    # Stop background worker from calling fake Gemini during this HTTP-layer test
    client.app.state.worker_pool.enqueue_nowait = lambda lead: True

    payload_a = {
        "guild_name": "UK Cooks",
        "channel_name": "lego-alerts",
        "channel_id": "42",
        "content": "Restock alert!",
        "embeds": [
            {
                "title": "LEGO Star Wars Venator 75367",
                "url": "https://www.johnlewis.com/lego-75367?utm_source=monitor1",
                "fields": [{"name": "Price", "value": "£399.99", "inline": True}],
            }
        ],
    }
    payload_b = {
        "guild_name": "UK Cooks",
        "channel_name": "lego-alerts",
        "channel_id": "42",
        "content": "Second ping same item",
        "embeds": [
            {
                "title": "LEGO Star Wars Venator 75367",
                "url": "https://johnlewis.com/lego-75367?ref=otherbot",
                "fields": [{"name": "Price", "value": "£399.99", "inline": True}],
            }
        ],
    }

    r1 = client.post("/api/ingest", json=payload_a, headers=headers)
    assert r1.status_code == 202
    assert r1.json()["status"] == "queued"

    r2 = client.post("/api/ingest", json=payload_b, headers=headers)
    assert r2.status_code == 202
    assert r2.json()["status"] == "ignored"
    assert r2.json()["reason"] == "duplicate_24h"
