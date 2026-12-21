"""CompsAPI: key from the Integrations page, pounds only, inside the free quota, first only once it is a paid plan."""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from app.services import ebay_uk
from app.services.compsapi import CompsApi, read_sale
from app.services.sold_compare import PRODUCTS

SALE = {"item_id": "940141794355", "title": PRODUCTS[0], "last_sold": "2026-12-03T11:25:00Z", "price": 160.0,
        "native_price": 120.0, "native_currency": "GBP", "best_offer": True, "url": "https://www.ebay.com/itm/940141794355"}


def _api(test_settings, tmp_path, handler, day=21):
    settings = test_settings.model_copy(update={"compsapi_key": "key-123", "version_file_path": str(tmp_path / "v.txt")})
    return CompsApi(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                    now=lambda: datetime(2026, 12, day, 12, tzinfo=timezone.utc))


def test_only_pound_prices_are_used():
    sale = read_sale(SALE)
    assert sale.price_gbp == 120 and sale.url == "https://www.ebay.co.uk/itm/940141794355" and "Offer" not in sale.condition
    assert read_sale({**SALE, "native_currency": "USD"}) is None and read_sale({**SALE, "native_price": None}) is None


def test_searches_uk_new_and_spreads_the_free_quota(test_settings, tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"items": [SALE]})

    api = _api(test_settings, tmp_path, handler)
    assert api.left_today() == 9  # 100 free searches over the last 11 days
    results = [asyncio.run(api.sold_comps("lego 75192")) for _ in range(12)]
    assert len([r for r in seen if r.url.path == "/v1/sold"]) == 9 and results[0][0].price_gbp == 120 and results[-1] is None
    q = seen[0].url.params
    assert q["site"] == "UK" and q["native_price"] == "1" and q["condition"] == "new"
    assert "key-123" not in str(seen[0].url) and seen[0].headers["x-api-key"] == "key-123"
    assert "key-123" not in str(api.status()) and api.paid_plan is False


def test_a_bad_key_pauses_and_the_test_can_be_retried(test_settings, tmp_path):
    answers = [401]

    def handler(request):
        return httpx.Response(answers[0], json={"items": [SALE]})

    api = _api(test_settings, tmp_path, handler)

    async def go():
        assert await api.sold_comps("lego 75192") is None and await api.sold_comps("lego 75192") is None
        assert api.stats == {"http_401": 1} and api.status()["last_error"] == "key not accepted"
        answers[0] = 200
        api.start_trial()
        await api._task
        first = api._task
        api.start_trial()  # finished: not repeated
        assert api._task is first

    asyncio.run(go())
    report = api.trial_report()
    assert report["state"] == "done" and report["rows"][0]["price"] == 120 and api.stats["ok"] == len(PRODUCTS)


@pytest.mark.parametrize("paid,order", [(False, ["apify", "comps"]), (True, ["comps"])])
def test_order_depends_on_the_plan(monkeypatch, paid, order):
    asked = []

    class Source:
        enabled = True
        paid_plan = paid

        def __init__(self, name, answer):
            self.name, self.answer = name, answer

        async def sold_comps(self, query):
            asked.append(self.name)
            return self.answer

    async def blocked(*a, **k):
        return [], False

    monkeypatch.setattr(ebay_uk, "_fetch_sold_direct", blocked)
    monkeypatch.setattr(ebay_uk, "APIFY", Source("apify", None))  # out of allowance
    monkeypatch.setattr(ebay_uk, "COMPSAPI", Source("comps", [read_sale(SALE)]))
    comps, ok = asyncio.run(ebay_uk.fetch_ebay_uk_sold_comps_checked(f"order {paid}", paid_fallback=True))
    assert ok and comps[0].price_gbp == 120 and asked == order


def test_saving_the_key_starts_the_test(app, client, monkeypatch):
    started = []
    monkeypatch.setattr(app.state.comps_api, "start_trial", lambda: started.append(app.state.settings.compsapi_key))
    page = client.post("/settings/integrations", data={"compsapi_key": "key-xyz"})
    assert started == ["key-xyz"] and "Testing CompsAPI" in page.text and "key-xyz" not in page.text
    assert client.get("/health").json()["compsapi"]["enabled"] is True and "key-xyz" not in client.get("/health").text


def test_settings_shows_the_keys_button_to_the_admin_only(app, client):
    from conftest import register_user

    assert "Integrations and API keys" in client.get("/settings").text
    assert 'id="compsapi_key"' in client.get("/settings/integrations").text
    assert "Integrations and API keys" not in register_user(app, "second@example.com").get("/settings").text


def test_an_upgrade_is_noticed_the_same_day(test_settings, tmp_path):
    def handler(request):
        if request.url.path == "/v1/usage":
            return httpx.Response(200, json={"ok": True}, headers={"X-Quota-Monthly": "5000", "X-Quota-Used": "9"})
        assert request.url.params["match"] == "strict"
        return httpx.Response(200, json={"items": [SALE]})

    api = _api(test_settings, tmp_path, handler)

    async def go():
        return [await api.sold_comps("lego 75192") for _ in range(11)]

    assert all(asyncio.run(go())) and api.paid_plan and api.left_today() > 400


def test_second_round_only_repeats_the_weak_products(test_settings, tmp_path):
    import json

    asked = []

    def handler(request):
        asked.append(request.url.params["q"])
        return httpx.Response(200, json={"items": [SALE]})

    api = _api(test_settings, tmp_path, handler)
    api.trial_path.write_text(json.dumps({"state": "done", "rows": [
        {"product": PRODUCTS[0], "matched": 36, "returned": 60}, {"product": PRODUCTS[4], "matched": 1, "returned": 54}]}))

    async def go():
        api.start_trial()
        await api._task

    asyncio.run(go())
    assert asked == [PRODUCTS[4]] and api.trial_report()["round"] == 2 and api.trial_report()["first_round"]["rows"]
