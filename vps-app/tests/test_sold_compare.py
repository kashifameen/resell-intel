"""One-off comparison of eBay sold-price tools: runs once, caps cost, never leaks the token."""

import asyncio

import httpx

from app.services import sold_compare
from app.services.apify_sold import ApifySold
from app.services.sold_compare import PRODUCTS, TOOLS, SoldCompare, read_item


def test_reads_each_row_shape():
    for row in ({"soldPrice": "120.00", "soldCurrency": "GBP", "title": "A"}, {"sale_price": 120, "currency": "£", "title": "A"},
                {"price": {"value": "£120.00"}, "title": "A"}):
        comp, currency = read_item(row)
        assert comp.price_gbp == 120 and currency in ("GBP", "£", "")
    assert read_item({"title": "A"}) is None and read_item("x") is None


def test_runs_once_and_reports(test_settings, tmp_path, client):
    settings = test_settings.model_copy(update={"apify_token": "tok-123", "version_file_path": str(tmp_path / "cmp" / "v.txt")})
    calls = []

    def handler(request):
        calls.append(request)
        assert "tok-123" not in str(request.url) and "maxTotalChargeUsd=0.05" in str(request.url)
        if "topapi" in str(request.url):
            return httpx.Response(402, json={"error": {"type": "limit"}})
        return httpx.Response(201, json=[{"soldPrice": p, "soldCurrency": "GBP", "title": PRODUCTS[0], "condition": "New",
                                          "url": f"https://www.ebay.co.uk/itm/{p}"} for p in (100, 105, 110)])

    async def go():
        apify = ApifySold(settings)
        for _ in range(2):  # the second start, as after a restart, does nothing
            job = SoldCompare(apify, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
            await job.start()
            if job._task:
                await job._task
        return apify, job.report()

    apify, report = asyncio.run(go())
    assert len(calls) == len(PRODUCTS) * len(TOOLS) and report["state"] == "done" and report["round"] == sold_compare.ROUND
    good = report["summary"]["caffein.dev~ebay-sold-listings"]
    assert good["prices"][PRODUCTS[0]] == 105 and good["priced_3plus"] == 1
    assert report["summary"]["topapi~ebay-sold-listings-scraper"]["failed"] == len(PRODUCTS)
    assert apify.allowance()["month_used"] > 0 and "tok-123" not in str(report)
    assert client.get("/api/sold-compare").json() == {"state": "not run", "compsapi": {"state": "waiting for a key"}, "stockx": {"state": "not run"}}
