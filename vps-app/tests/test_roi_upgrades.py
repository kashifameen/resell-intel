"""Spend the AI budget where the money is: channel review feed, no-margin filter, hot list, one card per product."""

from __future__ import annotations


def test_channels_api_lists_names_and_counts(anon_client, app):
    app.state.channel_picker.store_catalogue("G", [{"id": "11", "name": "online-flips", "category": "Deals"},
                                                   {"id": "12", "name": "general-chat", "category": "Community"}])
    app.state.worker_pool.channels.record("12", "general-chat", "received")
    data = anon_client.get("/api/channels").json()
    by_name = {c["name"]: c for c in data["channels"]}
    assert by_name["online-flips"]["watch"] is True and by_name["general-chat"]["watch"] is False
    assert by_name["general-chat"]["posts_since_restart"] == 1
    assert "id" not in by_name["general-chat"] and data["summary"]["channels_known"] == 2
