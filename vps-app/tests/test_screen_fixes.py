"""Forms that must not be saved twice, and the screens in a real browser: back, filters, the purchase window, mistakes in a form.

The browser tests need Node.js with Playwright and its Chromium. They are skipped where those are missing."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import httpx
import pytest
import uvicorn
from conftest import login, register_user
from fastapi.testclient import TestClient

from app.models import Deal, LedgerEntry, LedgerExpense, UserDealState

NOW = datetime.now(timezone.utc)


def deal(deal_id: str, net: float = 50.0, **kw) -> Deal:
    base = dict(id=deal_id, title=f"LEGO Icons Set {deal_id}", retailer="Argos", brand="LEGO", category="lego_toys", channel_name="lego-deals", raw_text="x",
                buy_url=f"https://www.argos.co.uk/product/{deal_id}", buy_price_gbp=100.0, avg_sold_price_gbp=104.5 + net, fee_amount_gbp=0.0, shipping_gbp=4.5,
                net_profit_gbp=net, net_roi_pct=net, qualified=True, ingested_at=NOW)
    return Deal(**{**base, **kw})


def put(app, *rows) -> list[int]:
    with app.state.session_factory() as db:
        db.add_all(rows)
        db.commit()
        return [r.id for r in rows]


def lines(app) -> list[tuple]:
    with app.state.session_factory() as db:
        return [(e.quantity_bought, e.is_sold) for e in db.query(LedgerEntry).order_by(LedgerEntry.id)]


def stock_line(units: int = 5) -> LedgerEntry:
    return LedgerEntry(user_id=1, title="LEGO Icons Optimus Prime 10302", retailer="Argos", quantity_bought=units, actual_buy_gbp=50.0, bought_at=NOW - timedelta(days=9))


# ---- the server: the same form twice ----------------------------------------------------------------------------------------------

def test_a_sale_sent_twice_is_one_sale(app, client):
    [line] = put(app, stock_line())
    send = lambda **more: client.post(f"/ledger/{line}/sold", data={"actual_sell_gbp": "95", "quantity_sold": "1", **more}, follow_redirects=False)  # noqa: E731
    first, second = send(once="t1"), send(once="t1")
    assert (first.status_code, first.headers["location"]) == (second.status_code, second.headers["location"]) == (303, "/ledger")
    assert lines(app) == [(4, False), (1, True)]
    assert send(once="t2").status_code == 303 and lines(app) == [(3, False), (1, True), (1, True)]  # a new page: a new sale
    assert send().status_code == send().status_code == 303 and lines(app)[0] == (1, False)  # a page from before there were tokens


def test_a_holding_sent_twice_is_one_holding_even_at_the_same_moment(app, client):
    form = {"title": "LEGO Icons Rivendell 10316", "actual_buy_gbp": "300", "once": "t1"}

    async def both():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver", cookies=dict(client.cookies)) as web:
            return await asyncio.gather(web.post("/holdings", data=form), web.post("/holdings", data=form))

    assert [(r.status_code, r.headers["location"]) for r in asyncio.run(both())] == [(303, "/holdings#holding-1")] * 2
    assert lines(app) == [(1, False)]


def test_a_form_that_was_refused_can_be_put_right_and_sent_again(app, client):
    send = lambda who=client, **more: who.post("/holdings", data={"title": "Thing one", "actual_buy_gbp": "5", "once": "t1", **more}, follow_redirects=False)  # noqa: E731
    assert send(actual_buy_gbp="-5").status_code == 400
    assert send().status_code == 303 and len(lines(app)) == 1
    changed = send(actual_buy_gbp="6")  # the first one was saved after all, but its answer was lost
    assert changed.status_code == 409 and "saved a moment ago" in changed.json()["detail"] and len(lines(app)) == 1
    assert send(register_user(app, "bob@example.com")).status_code == 303 and len(lines(app)) == 2  # another person's token


def test_tokens_are_forgotten_after_a_while(app, client, monkeypatch):
    monkeypatch.setattr("app.routers.holdings.SENT_FORMS", 2)
    for token in ("a", "b", "c", "d"):
        client.post("/holdings", data={"title": "Thing one", "actual_buy_gbp": "5", "once": token})
    assert len(lines(app)) == 4 and len(app.state.sent_forms[1][1]) == 2


def test_programs_get_the_answers_they_always_got(app, client):
    [line] = put(app, stock_line())
    for held, headers in ((5, {}), (4, {"HX-Request": "true"})):
        no = client.post(f"/ledger/{line}/sold", data={"actual_sell_gbp": "95", "quantity_sold": "50"}, headers=headers)
        assert no.status_code == 400 and no.json() == {"detail": f"You hold {held} of these, so you cannot sell 50."}
        assert client.post(f"/ledger/{line}/sold", data={"actual_sell_gbp": "95", "quantity_sold": "1"}, headers=headers, follow_redirects=False).status_code == 303


def test_the_newest_holding(app, client, anon_client):
    go = lambda who=client: who.get("/holdings/latest", follow_redirects=False).headers["location"]  # noqa: E731
    assert go() == "/holdings"
    put(app, stock_line(), stock_line())
    assert go() == "/holdings#holding-2" and "/login" in go(anon_client)


def test_the_forms_say_what_they_need(app, client):
    put(app, stock_line(), deal("a"))
    ledger, holdings, log = client.get("/ledger").text, client.get("/holdings").text, client.get("/log/a").text
    box = lambda page, name: re.search(rf'<input[^>]*name="{name}"[^>]*>', page).group(0)  # noqa: E731
    assert all(w in box(ledger, "actual_sell_gbp") for w in ("required", 'type="number"', 'min="0"', 'max="100000"'))
    assert 'min="1"' in box(ledger, "quantity_sold") and 'max="5"' in box(ledger, "quantity_sold") and "required" in box(ledger, "quantity_sold")
    assert 'min="0.01"' in box(ledger, "amount_gbp") and 'max="2000"' in box(ledger, "miles")
    adding = holdings[holdings.index("Add something you already hold"):]
    assert "required" in box(adding, "title") and "required" in box(adding, "actual_buy_gbp") and 'max="10000"' in box(adding, "quantity_bought")
    tokens = [re.findall(r'name="once" value="(\d+)" autocomplete="off"', page) for page in (ledger, holdings, log, client.get("/ledger").text)]
    assert [len(t) for t in tokens] == [2, 1, 1, 2] and len({x for t in tokens for x in t}) == 6  # a new one for each form and each page


# ---- a real browser ---------------------------------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _node() -> str:
    node = shutil.which("node")
    there = "process.exit(require('fs').existsSync(require('playwright').chromium.executablePath()) ? 0 : 1)"
    return node if node and subprocess.run([node, "-e", there], capture_output=True).returncode == 0 else ""


SCRIPT = """
const { chromium } = require('playwright');
(async () => {
  const { base, cookies, phone } = %s;
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ serviceWorkers: 'block', ...(phone ? { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } : { viewport: { width: 1280, height: 900 } }) });
  await ctx.addCookies(Object.entries(cookies).map(([name, value]) => ({ name, value, url: base })));
  await ctx.addInitScript(() => { try { localStorage.setItem('resell_intel_welcome_seen_v1', '1'); } catch (e) { /* an error page */ } });
  await ctx.route(url => !url.href.startsWith(base), r => r.abort());
  const page = await ctx.newPage(), wrong = [], posts = [];
  page.setDefaultTimeout(15000);
  page.on('pageerror', e => wrong.push(e.message));
  page.on('dialog', d => d.accept());
  page.on('request', r => { if (r.method() === 'POST') posts.push(new URL(r.url()).pathname); });
  const wait = ms => new Promise(done => setTimeout(done, ms));
  const open = path => page.goto(base + path);
  const then = act => Promise.all([page.waitForEvent('load'), act()]);  // a new page is loaded by this
  const ids = () => page.$$eval('#feed [data-deal]:not([hidden])', all => all.map(card => card.dataset.deal));
  const path = () => page.url().replace(base, '');
  const answered = act => Promise.all([page.waitForResponse(r => r.request().method() === 'POST'), act()]);
  const out = await (async () => { %s })();
  if (wrong.length) throw new Error(wrong.join());
  process.stdout.write(JSON.stringify(out));
  await browser.close();
})().catch(e => { console.error(e.stack); process.exit(1); });
"""


@pytest.fixture()
def screen(app):
    """screen(script, phone=False): what the script returns, run in Chromium with the admin signed in on a server of its own."""
    if not _node():
        pytest.skip("needs Node.js with Playwright and Chromium")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until = time.monotonic() + 20
    while not server.started and time.monotonic() < until:
        time.sleep(0.02)
    base = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    cookies = dict(login(TestClient(app)).cookies)

    def run(script: str, *, phone: bool = False):
        done = subprocess.run([_node(), "-"], input=SCRIPT % (json.dumps({"base": base, "cookies": cookies, "phone": phone}), script),
                              capture_output=True, text=True, timeout=100)
        assert done.returncode == 0, done.stderr[-1500:]
        return json.loads(done.stdout)

    yield run
    server.should_exit = True
    thread.join(10)


def test_two_taps_send_a_form_once(app, screen):
    [line] = put(app, stock_line())
    said = screen("""
      await ctx.route('**/ledger/**', async r => { if (r.request().method() === 'POST') await wait(500); await r.continue().catch(() => {}); });
      const twice = async at => { posts.length = 0; const box = await page.locator(at).boundingBox(); const tap = () => page.touchscreen.tap(box.x + 30, box.y + 12);
        await then(async () => { await tap(); await wait(150); await tap(); }); return posts.length; };
      await open('/ledger'); await page.tap('[data-sell] summary'); await page.fill('[name=actual_sell_gbp]', '95'); await page.fill('[name=quantity_sold]', '1');
      await page.locator('[data-sell] button').scrollIntoViewIfNeeded(); const sale = await twice('[data-sell] button');
      const undo = 'form[action$="/unsold"] button'; await page.locator(undo).scrollIntoViewIfNeeded(); const shown = await page.textContent('[data-line-profit]');
      return { sale, shown: shown.includes('£'), undo: await twice(undo) };""", phone=True)
    assert said == {"sale": 1, "shown": True, "undo": 1} and lines(app) == [(5, False)]


def test_a_form_is_free_again_when_the_page_comes_back(app, screen):
    put(app, stock_line())
    said = screen("""
      await open('/ledger'); const token = () => page.inputValue('[data-cost-form] [name=once]'), first = await token();
      await page.$$eval('form[method=post]', all => all.forEach(f => f.setAttribute('aria-busy', 'true'))); await page.selectOption('[data-cost-kind]', 'mileage');
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
      return { busy: await page.$$eval('form[aria-busy]', all => all.length), renewed: first !== await token(), miles: await page.isVisible('[name=miles]') };""")
    assert said == {"busy": 0, "renewed": True, "miles": True}


def test_the_purchase_window_keeps_the_deal_it_was_opened_for(app, screen):
    put(app, deal("a"), deal("b"), deal("c"))
    said = screen("""
      let late = async r => { await wait(700); await r.continue().catch(() => {}); };
      await ctx.route('**/log/a', r => late(r)); await open('/');
      const log = id => page.click(`#deal-${id} [data-act=log]`), shut = () => page.click('#pageWindow [data-close-box]'), title = () => page.inputValue('[data-log-purchase] [name=title]');
      await log('a'); await shut(); await log('b'); await page.waitForSelector('[data-log-purchase]'); await page.fill('[name=quantity_bought]', '3'); await wait(1000);
      const kept = [await title(), await page.inputValue('[name=quantity_bought]')]; await shut();
      late = async r => { await wait(300); await r.abort().catch(() => {}); };
      await log('a'); await shut(); await wait(700); const at = path();  // the one that failed was closed: nothing happens
      await ctx.route('**/bought', async r => { await wait(400); await r.continue(); });
      await log('b'); await page.waitForSelector('[data-log-purchase]'); await answered(async () => { await page.click('[data-log-purchase] [type=submit]'); await shut(); await log('c'); });
      await page.waitForSelector('#deal-b[data-status=bought]');
      return { kept, at, after: path(), next: await title() };""")
    assert said == {"kept": ["LEGO Icons Set b", "3"], "at": "/", "after": "/", "next": "LEGO Icons Set c"}


def test_back_shows_the_list_that_the_boxes_describe(app, screen):
    put(app, deal("low", 12, ingested_at=NOW), deal("mid", 60, ingested_at=NOW - timedelta(hours=1)), deal("top", 90, ingested_at=NOW - timedelta(hours=2)))
    said = screen("""
      const now = async () => [await page.inputValue('[data-narrow=min]'), await page.inputValue('#feedSort'), (await ids()).join()];
      await open('/?category=all&filter=all&sort=newest'); await page.selectOption('[data-narrow=min]', '50'); await page.selectOption('#feedSort', 'profit');
      const chosen = await now(); await then(() => page.click('#deal-top h3 a')); await page.goBack(); await wait(200); const back = await now();
      await page.reload(); await wait(200); const again = await now(); await open('/?category=all&filter=all&sort=newest');
      return { chosen, back, again, link: await now() };""")
    assert said["chosen"] == said["back"] == said["again"] == ["50", "profit", "top,mid"]
    assert said["link"] == ["50", "newest", "mid,top"]  # a link's own order counts, the rest comes back


def test_a_feed_longer_than_the_page_is_put_in_order_and_counted_by_the_server(app, screen, monkeypatch):
    monkeypatch.setattr("app.routers.dashboard.FEED_SIZE", 3)
    put(app, *[deal(f"d{i}", 20 + i, ingested_at=NOW - timedelta(minutes=i)) for i in range(5)], deal("best", 300, category="trading_cards", ingested_at=NOW - timedelta(days=20)))
    said = screen("""
      const chips = () => page.$$eval('[data-kind] small', all => all.map(n => n.textContent).join());
      await open('/'); const first = await ids(), counted = await chips();
      await then(() => page.selectOption('#feedSort', 'profit')); const best = await ids(), at = path();
      await page.goBack(); await wait(200);
      return { first, counted, best, at, back: [await page.inputValue('#feedSort'), (await ids()).join()] };""")
    assert said["first"] == ["d0", "d1", "d2"] and said["counted"] == "6,1,5,0,0"
    assert said["best"] == ["best", "d4", "d3"] and "sort=profit" in said["at"] and said["back"] == ["newest", "d0,d1,d2"]


def test_filters_outlive_a_category_a_search_and_new_deals(app, screen, monkeypatch):
    monkeypatch.setattr("app.routers.dashboard.FEED_SIZE", 3)
    put(app, *[deal(f"d{i}", 60 if i % 2 else 12, retailer="Argos" if i < 3 else "Very", ingested_at=NOW - timedelta(minutes=i)) for i in range(6)])
    said = screen("""
      const now = async () => [await page.inputValue('[data-narrow=min]'), await page.inputValue('[data-narrow=shop]'), (await ids()).join()];
      await open('/'); await page.tap('#feedMore'); await page.selectOption('[data-narrow=min]', '50'); await page.selectOption('[data-narrow=shop]', 'Argos'); const chosen = await now();
      await then(() => page.tap('[data-kind=lego_toys]')); const category = await now();
      await page.fill('#feedSearch', 'lego'); await then(() => page.press('#feedSearch', 'Enter')); const search = [...await now(), await page.inputValue('#feedSearch')];
      await open('/?category=all&filter=all&sort=newest'); await page.$eval('#feed', n => { n.dataset.newest = '2020-01-01T00:00:00+00:00'; });
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await page.waitForSelector('#feedNew:not([hidden])'); await then(() => page.tap('#feedNew')); const fresh = await now();
      await open('/?q=Very'); return { chosen, category, search, fresh, none: await now() };""", phone=True)
    assert said["chosen"] == said["category"] == said["fresh"] == ["50", "Argos", "d1"] and said["search"] == ["50", "Argos", "d1", "lego"]
    assert said["none"] == ["50", "Argos", ""]  # a shop that is not on this page is still named in the box


def test_clear_after_a_search_goes_back_to_the_whole_feed(app, screen):
    put(app, deal("a"), deal("b", title="Dyson Airwrap", brand="Dyson", channel_name="online-flips"))
    said = screen("""
      await open('/?category=all&filter=all&sort=roi&q=LEGO'); await page.fill('#feedSearch', '');
      const words = await page.textContent('#feedCount'); await then(() => page.click('#feedClear'));
      const whole = { words, at: path(), ids: (await ids()).sort().join(), off: await page.isDisabled('#feedClear') };
      await open('/?q=LEGO'); await page.click('#feedSearch'); const box = await page.locator('#feedSearch').boundingBox();
      await then(() => page.mouse.click(box.x + box.width - 18, box.y + box.height / 2)); return { ...whole, cross: path() };""")
    assert said == {"words": '1 deal for "lego"', "at": "/?category=all&filter=all&sort=roi", "ids": "a,b", "off": True, "cross": "/"}


def test_a_key_held_down_dismisses_one_deal(app, screen):
    put(app, *[deal(f"d{i}", ingested_at=NOW - timedelta(minutes=i)) for i in range(6)])
    said = screen("""
      await open('/'); await page.keyboard.press('j'); await answered(() => page.keyboard.down('x'));
      for (let i = 0; i < 8; i++) { await page.keyboard.down('x'); await wait(30); }
      await page.keyboard.up('x'); await wait(200); const left = (await ids()).join();
      for (let i = 0; i < 3; i++) await page.keyboard.down('j');
      return { left, posts: posts.length, picked: await page.$eval('.is-picked', n => n.dataset.deal) };""")
    assert said == {"left": "d1,d2,d3,d4,d5", "posts": 1, "picked": "d4"}  # J goes on as long as it is held


@pytest.mark.parametrize("view", ["bought", "watching"])
def test_dismissing_from_your_own_lists_can_be_undone(app, screen, view):
    put(app, deal("a"), UserDealState(user_id=1, deal_id="a", status=view))
    said = screen("""
      const status = () => page.$eval('#deal-a', n => n.dataset.status), press = async at => { await answered(() => page.click(at)); await wait(150); return status(); };
      await open('/?filter=VIEW'); const x = '#deal-a [data-act=dismiss]';
      const gone = await press(x), words = await page.textContent('#toast'), undone = await press('#toast button:has-text("Undo")');
      return { gone, told: words.includes('Dismissed'), undone, twice: [await press(x), await press(x)] };""".replace("VIEW", view))
    assert said == {"gone": "passed", "told": True, "undone": view, "twice": ["passed", view]}


def test_muting_takes_the_card_off_every_shared_list_but_not_a_watched_one(app, screen):
    put(app, deal("gem", is_gem=True), deal("near", 12, qualified=False, title="LEGO Near 60400"), deal("seen", title="LEGO Seen 60401"), UserDealState(user_id=1, deal_id="seen", status="watching"))
    said = screen("""
      const mute = async (view, id) => { await open('/?filter=' + view); await page.$eval(`#deal-${id} .deal-more`, n => { n.open = true; });
        await answered(() => page.click(`#deal-${id} [data-act=mute]`)); await page.waitForSelector('#toast :text("Muted until")'); return (await ids()).includes(id); };
      return { gem: await mute('gems', 'gem'), near: await mute('near_miss', 'near'), seen: await mute('all', 'seen') };""")
    assert said == {"gem": False, "near": False, "seen": True}


def test_a_mistake_is_told_inside_the_form(app, screen):
    put(app, stock_line())
    said = screen("""
      const asks = at => page.$eval(at, n => (n.querySelector('input:invalid') || {}).name || ''), told = async at => { await page.waitForSelector(at + ' [data-form-error]:not([hidden])'); return page.textContent(at + ' [data-form-error]'); };
      const cost = '[data-cost-form]', sale = '[data-sell] form', add = 'form[action="/holdings"]', shop = 'form:has([list=shop-names])', at = [];
      await open('/ledger'); await page.tap(cost + ' button'); const amount = await asks(cost);
      await page.selectOption('[data-cost-kind]', 'mileage'); await page.tap(cost + ' button'); const miles = await asks(cost); const none = posts.length;
      await page.fill(cost + ' [name=miles]', '12'); await then(() => page.tap(cost + ' button')); at.push(path());
      await page.tap('[data-sell] summary'); await page.fill(sale + ' [name=actual_sell_gbp]', '95'); await page.$eval(sale + ' [name=quantity_sold]', n => { n.max = 99; n.value = 50; });  // sold elsewhere meanwhile
      await page.tap(sale + ' button'); const held = await told(sale), kept = await page.inputValue(sale + ' [name=actual_sell_gbp]'); at.push(path());
      await page.fill(sale + ' [name=quantity_sold]', '2'); await then(() => page.tap(sale + ' button')); at.push(path());
      await open('/holdings'); await page.tap('text=Add something you already hold'); await page.fill(add + ' [name=title]', '    '); await page.fill(add + ' [name=actual_buy_gbp]', '5'); await page.tap(add + ' button'); const name = await told(add);
      await page.fill(add + ' [name=title]', 'LEGO Rivendell 10316'); await then(() => page.tap(add + ' button')); at.push(path());
      await open('/settings'); await page.fill(shop + ' [name=shop]', 'Tesco'); await page.tap(shop + ' button'); const rate = await told(shop); at.push(path());
      return { amount, miles, none, held, kept, name, rate, at };""", phone=True)
    assert (said["amount"], said["miles"], said["none"]) == ("amount_gbp", "miles", 0)
    assert said["held"] == "You hold 5 of these, so you cannot sell 50." and said["kept"] == "95"
    assert said["name"].startswith("Please give the item's name") and said["rate"].startswith("Please give a gift-card or cashback")
    assert said["at"] == ["/ledger", "/ledger", "/ledger", "/holdings#holding-3", "/settings"]
    with app.state.session_factory() as db:
        assert db.query(LedgerExpense).one().miles == 12
    assert lines(app) == [(3, False), (2, True), (1, False)]


def test_the_cashback_hint_counts_every_unit(app, client, screen):
    put(app, deal("a", buy_price_gbp=130.0))
    client.post("/settings/discounts", data={"shop": "Argos", "gift_pct": "4", "gift_via": "JamDoughnut"})
    said = screen("""
      const hint = () => page.getAttribute('[name=cashback_earned_gbp]', 'placeholder'); await open('/log/a'); const one = await hint(); await page.fill('[name=quantity_bought]', '3');
      return [one, await hint()];""")
    assert said == ["5.20 expected", "15.60 expected"]
