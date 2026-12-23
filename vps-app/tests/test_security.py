"""What a stranger, another member or another website must not be able to do."""

import asyncio
import logging
import re
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import protect, security
from app.auth import SESSION_COOKIE_NAME, create_session_token, safe_next
from app.config import Settings, published
from app.main import create_app
from app.models import AppSettings, DeviceToken, LedgerEntry, LedgerExpense, User
from app.protect import Pace, from_elsewhere
from starlette.datastructures import Headers
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, login, register_user

KEY = {"X-API-Key": "super-secret-ingest-key"}


def sign_in(client, email=ADMIN_EMAIL, password=ADMIN_PASSWORD, **kw):
    return client.post("/login", data={"email": email, "password": password}, follow_redirects=False, **kw)


def user_of(app, email=ADMIN_EMAIL) -> User:
    with app.state.session_factory() as db:
        return db.execute(select(User).where(User.email == email)).scalar_one()


# ---- the session cookie --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("headers, base, secure", [
    ({}, "http://testserver", False),
    ({"X-Forwarded-Proto": "https"}, "http://testserver", True),
    ({}, "http://deals.kashjelly.vip", True),  # the proxy forgot to say https, but this is the public address
])
def test_the_session_cookie_cannot_be_read_by_scripts_or_sent_by_other_sites(app, headers, base, secure):
    cookie = sign_in(TestClient(app, base_url=base), headers=headers).headers["set-cookie"].lower()
    assert cookie.startswith(SESSION_COOKIE_NAME) and "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert ("; secure" in cookie) is secure


def test_a_forged_or_foreign_cookie_is_nobody(app, test_settings):
    client = TestClient(app)
    for secret in ("dev-session-secret-change-me", "replace_with_generated_session_secret", "guess"):
        client.cookies.set(SESSION_COOKIE_NAME, create_session_token(secret, 1))
        assert client.get("/ledger", follow_redirects=False).status_code == 303


def test_a_cookie_from_before_this_version_still_works(app, test_settings):
    from app.auth import _get_serializer

    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, _get_serializer(test_settings.session_secret).dumps({"uid": 1}))
    assert client.get("/ledger", follow_redirects=False).status_code == 200


def test_a_new_password_ends_every_other_session(app):
    here, phone = login(TestClient(app)), login(TestClient(app))
    done = here.post("/settings/password", data={"current_password": ADMIN_PASSWORD, "new_password": "a much better one 77"})
    assert "Every other phone" in done.text
    assert here.get("/ledger", follow_redirects=False).status_code == 200
    assert phone.get("/ledger", follow_redirects=False).status_code == 303
    assert sign_in(TestClient(app)).status_code == 401 and sign_in(TestClient(app), password="a much better one 77").status_code == 303


def test_sign_out_everywhere(app):
    here, phone, other = login(TestClient(app)), login(TestClient(app)), register_user(app, "friend@example.com")
    assert here.post("/settings/sign-out-everywhere", follow_redirects=False).headers["location"] == "/login"
    assert [c.get("/ledger", follow_redirects=False).status_code for c in (here, phone, other)] == [303, 303, 200]
    assert sign_in(TestClient(app)).status_code == 303


# ---- passwords -----------------------------------------------------------------------------------------------------------------
def test_guessing_is_stopped_for_that_address_only(app):
    guesser = TestClient(app)
    codes = [sign_in(guesser, password=f"guess number {n}").status_code for n in range(12)]
    assert codes == [401] * 10 + [429] * 2
    assert sign_in(guesser).status_code == 429  # not even with the right one
    assert sign_in(guesser, headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 303  # the owner, somewhere else, gets in
    # a made-up first hop does not make a new visitor: our own proxy writes the last one
    assert sign_in(guesser, headers={"X-Forwarded-For": "1.1.1.1, 198.51.100.7"}, password="x").status_code == 401
    for n in range(9):
        sign_in(guesser, headers={"X-Forwarded-For": f"2.2.2.{n}, 198.51.100.7"}, password="x")
    assert sign_in(guesser, headers={"X-Forwarded-For": "3.3.3.3, 198.51.100.7"}).status_code == 429


def test_signing_in_often_with_the_right_password_is_no_guessing(app):
    assert {sign_in(TestClient(app)).status_code for _ in range(15)} == {303}


def test_the_admin_is_told_about_a_long_attack_once(app):
    told = []

    async def alert(title, body):
        told.append(title)

    app.state.sign_in_guard.alert = alert
    for n in range(120):
        sign_in(TestClient(app), password="x", headers={"X-Forwarded-For": f"198.51.{n}.1"})
    assert told == ["Someone is guessing your password"]


def test_an_unknown_address_costs_the_same_work_as_a_known_one(app, monkeypatch):
    done = []
    real = security.verify_password_hash
    monkeypatch.setattr(security, "verify_password_hash", lambda *a: done.append(1) or real(*a))
    a = sign_in(TestClient(app), password="x")
    b = sign_in(TestClient(app), email="nobody@example.com", password="x")
    assert len(done) == 2 and a.status_code == b.status_code == 401
    assert "Incorrect email or password" in a.text and "Incorrect email or password" in b.text


def test_passwords_are_checked_away_from_the_event_loop_and_a_crowd_is_turned_away(monkeypatch):
    monkeypatch.setattr(security, "verify_password_hash", lambda *a: time.sleep(0.02) or True)

    async def crowd():
        ticks, stop = 0, False

        async def tick():
            nonlocal ticks
            while not stop:
                ticks += 1
                await asyncio.sleep(0.005)

        ticker = asyncio.create_task(tick())
        answers = await asyncio.gather(*(security.check_password("x", "stored") for _ in range(60)), return_exceptions=True)
        stop = True
        await ticker
        return ticks, answers

    ticks, answers = asyncio.run(crowd())
    assert ticks > 10 and sum(isinstance(a, security.TooBusy) for a in answers) >= 30 and True in answers


@pytest.mark.parametrize("password", ["short", "password12", "PASSWORD2026!", "aaaaaaaaaaaa", "new@example.com", "x" * 201])
def test_passwords_that_would_be_guessed_first_are_refused(app, password):
    other = TestClient(app)
    answer = other.post("/register", data={"email": "new@example.com", "password": password, "invite_code": "INVITE-2026"}, follow_redirects=False)
    assert answer.status_code == 400


def test_an_older_password_hash_is_made_stronger_at_the_next_sign_in(app, monkeypatch):
    monkeypatch.setattr(security, "_SCRYPT_P", 2)
    assert security.outdated(user_of(app).password_hash)
    client = login(TestClient(app))
    assert not security.outdated(user_of(app).password_hash)
    assert client.get("/ledger", follow_redirects=False).status_code == 200 and sign_in(TestClient(app)).status_code == 303


def test_the_real_cost_of_a_password_check():
    source = open(security.__file__, encoding="utf-8").read()
    assert "_SCRYPT_N = 2**14" in source and "_SCRYPT_P = 5" in source  # the tests themselves use a cheaper one (conftest.py)


def test_a_password_changed_in_settings_survives_a_restart_and_one_changed_in_env_wins(test_settings):
    first = create_app(custom_settings=test_settings)
    login(TestClient(first)).post("/settings/password", data={"current_password": ADMIN_PASSWORD, "new_password": "chosen on the site 1"})
    again = create_app(custom_settings=test_settings.model_copy())
    assert sign_in(TestClient(again), password="chosen on the site 1").status_code == 303 and sign_in(TestClient(again)).status_code == 401
    session = login(TestClient(again), password="chosen on the site 1")
    reset = create_app(custom_settings=test_settings.model_copy(update={"admin_password": "written in env 2"}))
    assert sign_in(TestClient(reset), password="written in env 2").status_code == 303
    old = TestClient(reset, cookies=dict(session.cookies))
    assert old.get("/ledger", follow_redirects=False).status_code == 303


# ---- who may have an account ---------------------------------------------------------------------------------------------------
def test_nobody_can_sign_up_with_an_address_that_will_be_an_admin(test_settings):
    test_settings.open_registration = True
    test_settings.admin_emails = "owner@example.com"
    app = create_app(custom_settings=test_settings)
    form = {"email": "Owner@example.com", "password": "a strangers password", "next_url": "/"}
    assert TestClient(app).post("/register", data=form, follow_redirects=False).status_code == 403
    assert TestClient(app).post("/register", data={**form, "invite_code": "INVITE-2026"}, follow_redirects=False).status_code == 303  # the owner has it
    assert TestClient(app).post("/register", data={**form, "email": "friend@example.com"}, follow_redirects=False).status_code == 303


def test_new_accounts_from_one_address_are_limited(test_settings):
    test_settings.open_registration = True
    app = create_app(custom_settings=test_settings)
    codes = [TestClient(app).post("/register", data={"email": f"u{n}@example.com", "password": "long enough 123"}, follow_redirects=False).status_code for n in range(7)]
    assert codes == [303] * 5 + [429] * 2


@pytest.fixture()
def microsoft(app):
    """Signs in with Microsoft as whoever ``claims`` say."""
    import base64
    import json

    def go(client, claims, start="/auth/microsoft/login", method="GET"):
        token = "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".x"
        app.state.oauth_http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id_token": token, "access_token": "a"})))
        first = client.request(method, start, follow_redirects=False)
        state = re.search(r"state=([^&]+)", first.headers["location"]).group(1)
        return client.get(f"/auth/microsoft/callback?code=c&state={state}", follow_redirects=False)

    return go


def test_microsoft_opens_no_account_because_of_an_email_address(app, microsoft):
    stranger = TestClient(app)
    answer = microsoft(stranger, {"email": ADMIN_EMAIL, "oid": "strangers-id"})
    assert answer.headers["location"].startswith("/login?error=") and stranger.get("/ledger", follow_redirects=False).status_code == 303
    assert user_of(app).ms_oid is None


def test_microsoft_opens_the_account_it_was_linked_to_from_inside(app, microsoft):
    mine = {"email": "someone.else@outlook.com", "oid": "my-id"}
    owner = login(TestClient(app))
    assert "Link Microsoft sign-in" in owner.get("/settings").text
    assert microsoft(owner, mine, "/settings/microsoft/link", "POST").headers["location"] == "/settings#account"
    fresh = TestClient(app)
    assert microsoft(fresh, mine).headers["location"] == "/" and "admin@kashjelly.vip" in fresh.get("/settings").text
    # and nobody else can link the same Microsoft account to theirs
    assert "error=" in microsoft(register_user(app, "friend@example.com"), mine, "/settings/microsoft/link", "POST").headers["location"]


# ---- other websites ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("headers, refused", [
    ({}, False),  # the forwarder, webhooks
    ({"origin": "https://deals.kashjelly.vip"}, False),
    ({"origin": "http://testserver"}, False),
    ({"origin": "https://evil.example"}, True),
    ({"origin": "https://notify.kashjelly.vip"}, True),
    ({"origin": "https://deals.kashjelly.vip.evil.example"}, True),
    ({"origin": "null"}, True),
    ({"origin": "null", "sec-fetch-site": "same-origin"}, False),
    ({"sec-fetch-site": "cross-site"}, True),
    ({"sec-fetch-site": "same-site"}, True),
    ({"sec-fetch-site": "same-origin"}, False),
    ({"sec-fetch-site": "none"}, False),
])
def test_posts_from_other_websites_are_refused(headers, refused):
    assert from_elsewhere(Headers({"host": "testserver", **headers}), "deals.kashjelly.vip") is refused


def test_every_route_that_changes_something_is_behind_that_check(client, app):
    elsewhere, n = {"Origin": "https://evil.example"}, 0
    for route in _routes(app):
        for method in route.methods & protect.UNSAFE:
            path = re.sub(r"\{[^}]+\}", "1", route.path)
            assert client.request(method, path, headers=elsewhere).status_code == 403, f"{method} {path}"
            n += 1
    assert n > 40


def _routes(app):
    from fastapi.routing import APIRoute

    out = []

    def walk(routes):
        for r in routes:
            if isinstance(r, APIRoute):
                out.append(r)
            elif getattr(r, "original_router", None) is not None:
                walk(r.original_router.routes)
            elif getattr(r, "routes", None):
                walk(r.routes)

    walk(app.routes)
    return out


@pytest.mark.parametrize("raw, goes_to", [
    ("/holdings?tab=1", "/holdings?tab=1"), ("/?q=lego set", "/?q=lego set"), ("", "/"), (None, "/"), ("https://evil.example", "/"), ("//evil.example", "/"),
    ("/\\evil.example", "/"), ("\\\\evil.example", "/"), ("/\t/evil.example", "/"), ("/\n/evil.example", "/"), ("javascript:alert(1)", "/"), ("/a\\..\\b", "/"),
])
def test_after_signing_in_one_stays_on_this_site(app, raw, goes_to):
    assert safe_next(raw) == goes_to
    if raw:
        answer = TestClient(app).post("/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "next_url": raw}, follow_redirects=False)
        assert not re.match(r"^(?:[a-z]+:|//|/\\|\\)", answer.headers["location"], re.I)


# ---- headers -------------------------------------------------------------------------------------------------------------------
def test_every_page_carries_the_security_headers(client):
    for path in ("/", "/ledger", "/settings", "/login", "/nothing-here"):
        h = client.get(path, headers={"X-Forwarded-Proto": "https"}, follow_redirects=False).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY" and "max-age" in h["strict-transport-security"]
        assert "includesubdomains" not in h["strict-transport-security"].lower()  # the domain's other sites are not this app's business
        assert h["referrer-policy"] == "strict-origin-when-cross-origin"
    page = client.get("/").headers
    assert "strict-transport-security" not in page  # plain http, as on a developer's machine
    rules = dict(part.split(" ", 1) for part in page["content-security-policy"].split("; "))
    assert rules["script-src"] == rules["default-src"] == "'self'" and rules["object-src"] == rules["frame-ancestors"] == rules["base-uri"] == "'none'"
    assert "no-store" in page["cache-control"]
    assert "no-store" not in client.get("/static/app.css").headers.get("cache-control", "")


def test_there_is_no_public_map_of_the_routes(client):
    assert {client.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")} == {404}


# ---- size and pace -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path, kind", [("/api/ingest", "application/json"), ("/login", "application/x-www-form-urlencoded"), ("/api/radar/import", "application/json"),
                                        ("/api/inbound-email/x", "application/json"), ("/register", "multipart/form-data; boundary=x")])
def test_a_huge_body_is_refused_before_it_is_read(app, path, kind):
    client, sent = TestClient(app), []

    def endless():  # no length given: only counting helps
        for _ in range(400):
            sent.append(1)
            yield b"x" * 65536

    assert client.post(path, content=endless(), headers={"Content-Type": kind}).status_code == 413
    assert client.post(path, content=b"x" * (7 * 1024 * 1024), headers={"Content-Type": kind}).status_code == 413


def test_ordinary_sizes_go_through(app):
    client = TestClient(app)
    big = {"content": "x" * 60_000, "embeds": [{"title": "t", "fields": [{"name": "n", "value": "v"}] * 40}] * 60}
    assert client.post("/api/ingest", json=big, headers=KEY).status_code == 202  # cut down, never refused
    assert client.post("/api/ingest", json=big).status_code == 401


def test_one_visitor_cannot_keep_the_app_busy_and_the_forwarder_is_never_slowed(app):
    client = TestClient(app)
    codes = [client.get("/login").status_code for _ in range(protect.PAGES_A_MINUTE + 5)]
    assert codes.count(429) == 5
    assert client.get("/health").status_code == 200 and client.get("/static/app.css").status_code == 200
    assert client.get("/login", headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 200
    assert {client.post("/api/forwarder/heartbeat", json={}, headers=KEY).status_code for _ in range(5)} == {202}
    assert client.post("/api/forwarder/heartbeat", json={}, headers={"X-API-Key": "wrong"}).status_code == 429


def test_pace_forgets_what_is_old_and_does_not_grow_without_end():
    now = [0.0]
    pace = Pace(2, 10, clock=lambda: now[0], keys=100)
    pace.add("a"), pace.add("a")
    assert 0 < pace.wait("a") <= 11 and not pace.wait("b")
    now[0] = 10.1
    assert not pace.wait("a")
    for n in range(1000):
        pace.add(n)
    assert len(pace._seen) == 100


def test_a_member_can_have_a_few_photos_priced_a_day_not_the_whole_allowance(test_settings):
    test_settings.scans_per_day = 2
    app = create_app(custom_settings=test_settings)
    asked = []

    async def analyze(*_):
        asked.append(1)

    app.state.research_engine.analyze_image = analyze
    photo, json_please = {"image": ("a.jpg", b"x", "image/jpeg")}, {"Accept": "application/json"}
    member = register_user(app, "friend@example.com")
    assert [member.post("/api/scan", files=photo, headers=json_please).status_code for _ in range(4)] == [422, 422, 429, 429]
    others = [register_user(app, f"f{n}@example.com") for n in range(3)]
    for other in others:
        for _ in range(2):
            other.post("/api/scan", files=photo, headers=json_please)
    assert len(asked) == 6  # three times one member's share for all of them together
    assert login(TestClient(app)).post("/api/scan", files=photo, headers=json_please).status_code == 422  # the owner is not held up by them


# ---- secrets -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value, public", [("", True), ("  ", True), ("dev-ingest-secret", True), ("replace_with_generated_secret", True), ("k3J9x-real", False)])
def test_which_secrets_are_none(value, public):
    assert published(value) is public


def test_the_app_never_runs_on_a_secret_from_the_repository(test_settings, tmp_path):
    def start():
        settings = test_settings.model_copy(update={"session_secret": "replace_with_generated_session_secret", "ingest_secret": "dev-ingest-secret",
                                                    "registration_invite_code": "replace_with_invite_code"})
        return create_app(custom_settings=settings)

    app = start()
    assert app.state.settings.session_secret not in ("", "replace_with_generated_session_secret") and len(app.state.settings.session_secret) > 40
    client = TestClient(app)
    for key in ("dev-ingest-secret", "", "é"):
        assert client.post("/api/ingest", json={}, headers={"X-API-Key": key.encode()}).status_code == 401
    assert client.post("/register", data={"email": "a@example.com", "password": "long enough 123", "invite_code": "replace_with_invite_code"}).status_code == 403
    signed_in = login(TestClient(app))
    kept = tmp_path / "session_secret"
    assert kept.stat().st_mode & 0o777 == 0o600
    after = TestClient(start(), cookies=dict(signed_in.cookies))
    assert after.get("/ledger", follow_redirects=False).status_code == 200  # the same one after a restart


def test_an_admin_password_from_the_repository_opens_nothing(test_settings):
    example = "replace_with_strong_admin_password"
    with create_app(custom_settings=test_settings).state.session_factory() as db:
        db.execute(text("UPDATE users SET password_hash = :h"), {"h": security.hash_password(example)})
        db.commit()
    app = create_app(custom_settings=test_settings.model_copy(update={"admin_password": example}))
    assert sign_in(TestClient(app), password=example).status_code == 401


def test_the_log_never_shows_the_addresses_that_hold_a_secret(app):
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO) and not logging.getLogger("httpcore").isEnabledFor(logging.INFO)


def test_no_example_or_default_in_the_repository_is_a_real_secret():
    from pathlib import Path

    example = (Path(security.__file__).resolve().parents[1] / ".env.example").read_text()
    for name in ("INGEST_SECRET", "SESSION_SECRET", "ADMIN_PASSWORD", "REGISTRATION_INVITE_CODE", "INBOUND_EMAIL_SECRET", "GEMINI_API_KEY"):
        assert published(re.search(rf"^{name}=(.*)$", example, re.M).group(1)), name
    defaults = Settings(_env_file=None)
    for name in ("compsapi_key", "telegram_bot_token", "ms_client_secret", "token_encryption_key", "backup_passphrase", "backup_s3_secret", "admin_password", "reader_key"):
        assert getattr(defaults, name) == "", name


# ---- the private posts ---------------------------------------------------------------------------------------------------------
LISTS = ("/api/backlog", "/api/channels", "/api/blocked", "/api/raffles", "/api/sneaker-log", "/api/sold-compare")


def test_the_lists_for_the_tasks_ask_for_a_key_once_one_is_set(app, test_settings):
    client = TestClient(app)
    assert {client.get(p).status_code for p in LISTS} == {200}  # as before, until the owner sets READER_KEY
    test_settings.reader_key = "for-the-tasks"
    assert {client.get(p).status_code for p in LISTS} == {401}
    assert {client.get(p, headers={"X-Reader-Key": "wrong"}).status_code for p in LISTS} == {401}
    assert {client.get(p, headers={"X-Reader-Key": "for-the-tasks"}).status_code for p in LISTS} == {200}
    member, owner = register_user(app, "friend@example.com"), login(TestClient(app))
    assert {member.get(p).status_code for p in LISTS} == {401}
    assert {owner.get(p).status_code for p in LISTS} == {200}


# ---- who may see and do what ---------------------------------------------------------------------------------------------------
PUBLIC_POSTS = {"/login", "/register", "/logout", "/api/deploy/check"}  # deploy/check only makes the updater look at GitHub, once in 20 s
KEYED = ("/api/ingest", "/api/forwarder/", "/api/radar", "/api/inbound-email")


def test_a_guest_can_change_nothing(app):
    guest, n = TestClient(app), 0
    for route in _routes(app):
        if route.path in PUBLIC_POSTS:
            continue
        for method in route.methods & protect.UNSAFE:
            path = re.sub(r"\{[^}]+\}", "1", route.path)
            app.state.sign_in_guard.wrong._seen.clear()
            answer = guest.request(method, path, headers={"X-Forwarded-For": f"198.51.100.{n % 250}"}, follow_redirects=False)
            to_sign_in = answer.status_code == 303 and re.match(r"/(login|register)\?", answer.headers["location"])
            assert to_sign_in or answer.status_code in (401, 403, 404, 422), f"{method} {path}: {answer.status_code}"
            n += 1
    assert n > 35


def test_members_cannot_use_the_admin_routes(app):
    member = register_user(app, "friend@example.com")
    for path in ("/settings/backup", "/settings/integrations", "/settings/update", "/settings/sources", "/analytics/apply"):
        answer = member.post(path, data={}, follow_redirects=False)
        assert answer.status_code in (303, 403, 404, 405, 422), f"{path}: {answer.status_code}"
    assert 'id="backups"' not in member.get("/settings").text


# ---- one member against the others ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("topic", ["a/b", "a?b=1", "a b", "../v1/account", "a\nb", "ü", "x" * 65])
def test_an_ntfy_topic_is_a_plain_name(client, app, topic):
    form = {"min_roi_pct": 25, "min_net_profit_gbp": 15, "platform_fee_pct": 13, "default_shipping_gbp": 4.5}
    assert client.post("/settings", data={**form, "ntfy_topic": topic}).status_code == 400
    assert client.post("/settings", data={**form, "ntfy_topic": "my-topic_1"}).status_code == 200
    with app.state.session_factory() as db:
        assert db.execute(select(AppSettings.ntfy_topic).where(AppSettings.user_id == 1)).scalar_one() == "my-topic_1"


def test_a_bad_topic_saved_long_ago_stops_nobody(app, test_settings):
    from app.services.notifier import send_user_alert

    sent = asyncio.run(send_user_alert(test_settings, app.state.session_factory, user_id=1, topic="a\x01b", title="t", body="b", click_url="https://x.example"))
    assert sent is False


@pytest.mark.parametrize("amount", ["inf", "1e999", "nan", "-5", "99999999"])
def test_impossible_amounts_are_refused(client, app, amount):
    from tests.test_feed_ui import deal, put

    deal_id = "d-amount"
    put(app, deal(deal_id))
    for field in ("actual_buy_gbp", "actual_sell_gbp"):
        assert client.post(f"/deals/{deal_id}/profit", data={field: amount}).status_code == 400
    if amount != "-5":
        assert client.post(f"/deals/{deal_id}/profit", data={"realized_profit_gbp": amount}).status_code == 400


def test_repeating_costs_and_phones_have_an_end(client, app):
    cost = {"category": "subscription", "description": "x", "amount_gbp": "1", "spent_on": "2026-01-01", "repeats": "monthly"}
    codes = [client.post("/ledger/costs", data=cost, follow_redirects=False).status_code for _ in range(52)]
    assert codes == [303] * 50 + [400] * 2
    for n in range(25):
        assert client.post("/api/devices", json={"token": f"token-number-{n:04d}-long-enough"}).status_code == 200
    with app.state.session_factory() as db:
        tokens = set(db.execute(select(DeviceToken.token)).scalars())
        assert len(tokens) == 20 and "token-number-0024-long-enough" in tokens and "token-number-0000-long-enough" not in tokens
        assert db.query(LedgerExpense).count() == 50 and db.query(LedgerEntry).count() == 0
