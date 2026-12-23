"""StockX: the one-off UK price test (five searches at most, never repeated)."""

import asyncio

import httpx

from app.services.compsapi import CompsApi
from app.services.stockx_check import PROBES, StockxCheck, summarise


def _api(test_settings, tmp_path, calls, quota=5000):
    def handler(request):
        if request.url.path == "/v1/usage":
            return httpx.Response(200, json={"monthly_quota": quota, "monthly_used": 9})
        calls.append(request.url.params)
        return httpx.Response(200, json={"items": [{"title": "Pokémon ETB", "price": 90, "native_price": 90, "native_currency": "USD"}]})

    settings = test_settings.model_copy(update={"compsapi_key": "key-123", "version_file_path": str(tmp_path / "v.txt")})
    return CompsApi(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _run(check):
    async def go():
        check.start()
        if check._task:
            await check._task
    asyncio.run(go())


def test_the_uk_test_spends_five_searches_once(test_settings, tmp_path):
    calls = []
    for _ in range(2):  # the second start finds the saved report
        _run(StockxCheck(_api(test_settings, tmp_path, calls)))
    assert len(calls) == len(PROBES) == 5 and all(c["source"] == "stockx" for c in calls)
    assert [c.get("market") for c in calls] == ["uk", "uk", "uk", None, "uk"]
    report = StockxCheck(_api(test_settings, tmp_path, calls)).report()
    assert report["state"] == "done" and report["probes"][0]["currencies"] == {"USD": 1} and "key-123" not in str(report)


def test_the_uk_test_is_not_repeated_after_a_restart_half_way(test_settings, tmp_path):
    calls = []
    check = StockxCheck(_api(test_settings, tmp_path, calls))
    check._write({"state": "started"})
    _run(check)
    assert calls == []


def test_no_answer_is_told_apart_from_no_sales():
    assert summarise(None) == {"answered": False} and summarise({"items": []})["rows"] == 0
