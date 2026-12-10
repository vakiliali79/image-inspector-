"""P11: the Mini App API — authentication, sessions, the route allow-list, the IDOR suite,
headers, rate limits, content-free logs, editing and deletion routes, jobs, failure cases
and list performance. Real key-holder and KMS-emulator processes; the API opens the
database as a separate, non-owning connection (as the separate process does)."""

import asyncio
import json
import logging
import sqlite3
import statistics
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from image_inspector.clock import FileClock
from image_inspector.crypto import aead
from image_inspector.logging_setup import safe_record
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.storage.vault import content_aad
from image_inspector.webapi import app as app_module
from image_inspector.webapi import static as static_module
from image_inspector.webapi.auth import (
    SESSION_ABSOLUTE,
    SESSION_IDLE,
    AuthError,
    SessionStore,
    validate_init_data,
)
from image_inspector.webapi.config import (
    ApiSettings,
    forbidden_secrets_present,
    load_api_settings,
)
from tests.api_support import (
    AI_AMOUNT,
    ORIGINAL_MARKER,
    PREPARED,
    PSEUDONYM,
    THUMB,
    USER_A,
    USER_B,
    USER_DENIED,
    VALID_CARD,
    WEBAPP_KEY,
    Api,
    init_data,
    open_api,
)
from tests.kh_harness import Harness, harness

pytestmark = pytest.mark.asyncio
NOW = 1_800_000_000.0


@pytest.fixture
def kh(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield hh


@pytest_asyncio.fixture
async def api(kh: Harness) -> AsyncIterator[Api]:
    async for value in open_api(kh):
        await value.login(USER_A)
        await value.login(USER_B)
        yield value


# ------------------------------------------------------------------ initData (unit)


def _validate(data: str, now: float = NOW) -> int:
    return validate_init_data(data, WEBAPP_KEY, now=now)


async def test_init_data_valid() -> None:
    assert _validate(init_data(USER_A, auth_date=NOW - 10)) == USER_A
    assert _validate(init_data(USER_A, auth_date=NOW - 3_599)) == USER_A


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda: "", "missing"),
        (lambda: init_data(USER_A, auth_date=NOW).replace("query_id=AAH-test", "query_id=X"),
         "bad_signature"),
        (lambda: init_data(USER_A, auth_date=NOW, key=b"k" * 32), "bad_signature"),
        (lambda: init_data(USER_A, auth_date=NOW - 3_601), "expired"),
        (lambda: init_data(USER_A, auth_date=NOW + 3_600), "expired"),
        (lambda: init_data(USER_A, auth_date=NOW) + "&hash=00", "malformed"),
        (lambda: "auth_date=1&user=%7B%7D", "malformed"),
        (lambda: "a" * 5_000, "malformed"),
        (lambda: init_data(0, auth_date=NOW), "no_user"),
        (lambda: init_data(USER_A, auth_date=NOW).replace("%22id%22%3A1001", "%22id%22%3Atrue"),
         "bad_signature"),
    ],
)  # fmt: skip
async def test_init_data_refused(make: Any, reason: str) -> None:
    with pytest.raises(AuthError) as err:
        _validate(make())
    assert err.value.reason == reason


async def test_init_data_bool_user_id_is_refused() -> None:
    import hashlib
    import hmac
    from urllib.parse import urlencode

    fields = {"auth_date": str(int(NOW)), "user": '{"id":true}'}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    fields["hash"] = hmac.new(WEBAPP_KEY, check.encode(), hashlib.sha256).hexdigest()
    with pytest.raises(AuthError) as err:
        _validate(urlencode(fields))
    assert err.value.reason == "no_user"


class _Clock:
    def __init__(self) -> None:
        self.t = NOW

    def now(self) -> float:
        return self.t


async def test_session_idle_and_absolute_expiry() -> None:
    clock = _Clock()
    store = SessionStore(clock)
    token, _ = store.create("k" * 64)
    clock.t += SESSION_IDLE - 1
    assert store.resolve(token) == "k" * 64  # activity refreshes the idle timer
    clock.t += SESSION_IDLE - 1
    assert store.resolve(token) == "k" * 64
    clock.t += SESSION_IDLE + 1
    assert store.resolve(token) is None  # idle timeout
    token, _ = store.create("k" * 64)
    for _ in range(int(SESSION_ABSOLUTE // (SESSION_IDLE - 60)) + 1):
        clock.t += SESSION_IDLE - 60
        if store.resolve(token) is None:
            break
    assert clock.t - NOW > SESSION_ABSOLUTE - SESSION_IDLE
    assert store.resolve(token) is None  # absolute lifetime


async def test_sessions_are_bounded_and_stored_hashed() -> None:
    clock = _Clock()
    store = SessionStore(clock, max_sessions=3, per_user=2)
    tokens = [store.create("u" * 64)[0] for _ in range(3)]
    assert store.resolve(tokens[0]) is None  # per-user cap: the oldest is dropped
    assert store.resolve(tokens[2]) == "u" * 64
    for i in range(5):
        store.create(str(i) * 64)
    assert len(store) == 3
    assert all(t not in repr(store.__dict__) for t in tokens)


# ------------------------------------------------------------------ settings (least privilege)


async def test_api_settings_refuse_bot_secrets(tmp_path: Path) -> None:
    assert forbidden_secrets_present({"BOT_TOKEN": "x", "KMS_CREDENTIAL": "y"}) == [
        "BOT_TOKEN", "KMS_CREDENTIAL"]  # fmt: skip
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "deepseek_api_key").write_text("x")
    assert forbidden_secrets_present({}, secrets) == ["DEEPSEEK_API_KEY"]
    from image_inspector.errors import ConfigError

    with pytest.raises(ConfigError) as err:
        load_api_settings(secrets)
    assert "x" not in str(err.value.problems)


async def test_api_settings_profile_rules(tmp_path: Path) -> None:
    base: dict[str, Any] = {
        "webapp_secret": WEBAPP_KEY.hex(), "pseudonym_key": PSEUDONYM, "app_env": "test",
        "data_dir": tmp_path, "keyholder_socket": tmp_path / "kh.sock",
    }  # fmt: skip
    s = ApiSettings(**base)
    assert s.webapp_key == WEBAPP_KEY
    assert s.api_host == "127.0.0.1"
    for bad in (
        {"webapp_secret": "nothex"},
        {"app_env": "production"},
        {"api_host": "0.0.0.0"},  # noqa: S104 - refused in the test profile
        {"pseudonym_key": "x" * 40},
    ):
        with pytest.raises(ValueError):  # noqa: PT011 - pydantic ValidationError
            ApiSettings(**{**base, **bad})


# ------------------------------------------------------------------ session route


async def test_session_route(api: Api) -> None:
    c = api.client
    now = api.ctx.clock.now()
    resp = await c.post("/api/v1/session", json={"init_data": init_data(USER_A, auth_date=now)})
    body = await resp.json()
    assert resp.status == 200
    assert set(body) == {"token", "expires_at", "idle_timeout_seconds"}
    old = init_data(USER_A, auth_date=now - 7_200)
    assert (await c.post("/api/v1/session", json={"init_data": old})).status == 401
    denied = init_data(USER_DENIED, auth_date=now)
    assert (await c.post("/api/v1/session", json={"init_data": denied})).status == 403
    assert (await c.post("/api/v1/session", data="init_data=x")).status == 415
    assert (await c.post("/api/v1/session", json={})).status == 401
    resp = await api.client.delete(
        "/api/v1/session", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert resp.status == 200
    resp = await c.get("/api/v1/dashboard", headers={"Authorization": f"Bearer {body['token']}"})
    assert resp.status == 401


async def test_every_private_route_needs_a_session(api: Api) -> None:
    for method, path, name in app_module.ROUTES:
        if name in app_module.PUBLIC_ROUTES:
            continue
        url = "/api/v1" + path.replace("{id}", "a" * 32).replace("{subject}", "images")
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic x"}):
            resp = await api.client.request(method, url, headers=headers, json={})
            assert resp.status == 401, (name, headers)
            assert await resp.json() == {"error": "unauthenticated"}


async def test_route_allow_list(api: Api) -> None:
    app = api.client.app
    assert app is not None
    routes = [r for r in app.router.routes() if r.resource is not None and r.method != "HEAD"]
    actual = {
        (r.method, r.resource.canonical.removeprefix("/api/v1"))
        for r in routes
        if r.name not in app_module.STATIC_ROUTE_NAMES
    }
    assert actual == {(m, p) for m, p, _ in app_module.ROUTES}
    static = {(r.method, r.resource.canonical) for r in routes
              if r.name in app_module.STATIC_ROUTE_NAMES}  # fmt: skip
    assert static == {("GET", "/app"), ("GET", "/app/"), ("GET", "/app/{path}")}
    for _, path, name in app_module.ROUTES:
        text = (path + name).lower()
        for word in FORBIDDEN_ROUTE_WORDS:
            assert word not in text, (path, word)


FORBIDDEN_ROUTE_WORDS = (
    "pay", "transfer", "settle", "post_", "confirm", "approve", "authori", "transaction",
    "admin", "users", "all_users", "backup", "original",
)  # fmt: skip


# ------------------------------------------------------------------ IDOR


async def test_idor_every_route_with_a_foreign_id_is_404(api: Api) -> None:
    a = api.a
    resp = await api.post("/exports", {"image_ids": [a.image], "acknowledge": "OUTSIDE_CONTROL"})
    export_id = (await resp.json())["id"]
    await api.ctx.exports.join()
    ids = {
        "images": a.image,
        "records": a.receipt,
        "fields": a.amount,
        "jobs": a.job,
        "exports": export_id,
    }
    bodies: dict[str, Any] = {
        "record_classification": {"dimension": "receipt_category", "value": "paya"},
        "record_restore_ai": {"dimension": "receipt_category"},
        "marks": {"mark": "reviewed"},
        "field_edit": {"value": "x", "expected_version": 1},
        "field_restore": {"version": 1, "expected_version": 1},
        "field_undo": {"expected_version": 1},
    }
    checked = 0
    for method, path, name in app_module.ROUTES:
        if "{id}" not in path:
            continue
        subjects = ["images", "records", "fields"] if "{subject}" in path else [path.split("/")[1]]
        for subject in subjects:
            url = path.replace("{subject}", subject).replace("{id}", ids[subject])
            resp = await api.client.request(
                method, "/api/v1" + url, json=bodies.get(name, {}), headers=api.auth(USER_B)
            )
            assert resp.status == 404, (name, subject, resp.status)
            assert await resp.json() == {"error": "not_found"}
            checked += 1
    assert checked == 21  # 6 image, 3 record, 3 marks, 4 field, 2 job and 3 export routes
    # Batch restore with A's IDs restores nothing of A's.
    await api.post(f"/images/{a.image}/delete")
    resp = await api.post("/images/restore", {"ids": [a.image]}, user_id=USER_B)
    assert (await resp.json()) == {"restored": 0}
    trash = await (await api.get("/trash")).json()
    assert [i["id"] for i in trash["items"]] == [a.image]
    # A's data is untouched by every attempt.
    assert await (await api.post("/images/restore", {"ids": [a.image]})).json() == {"restored": 1}
    versions = await (await api.get(f"/fields/{a.amount}/versions")).json()
    assert [v["version"] for v in versions["versions"]] == [1]


async def test_lists_never_contain_another_users_data(api: Api) -> None:
    for path in ("/images", "/records", "/jobs", "/review-queue", "/trash"):
        a_body = json.dumps(await (await api.get(path)).json())
        b_body = json.dumps(await (await api.get(path, USER_B)).json())
        for ident in (api.b.image, api.b.receipt, api.b.job):
            assert ident not in a_body, path
        for ident in (api.a.image, api.a.receipt, api.a.job):
            assert ident not in b_body, path
    # Filter manipulation: another user's values or IDs in filters change nothing.
    resp = await api.get("/images", params={"category": "card_to_card"}, user_id=USER_B)
    assert [i["id"] for i in (await resp.json())["items"]] == [api.b.image]


async def test_malformed_ids_and_unknown_paths_are_404(api: Api) -> None:
    for url in ("/images/xyz", "/images/" + "A" * 32,
                "/nope", "/images/" + "a" * 33):  # fmt: skip
        resp = await api.get(url)
        assert resp.status == 404, url
    resp = await api.post(f"/users/{api.a.image}/marks", {"mark": "reviewed"})
    assert resp.status == 404


# ------------------------------------------------------------------ responses and headers


async def test_security_headers_and_csp(api: Api) -> None:
    for resp in (
        await api.client.get("/api/v1/health"),
        await api.get("/dashboard"),
        await api.get("/images/" + "a" * 32),
        await api.client.get("/api/v1/dashboard"),
        await api.get(f"/images/{api.a.image}/thumb"),
    ):
        h = resp.headers
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["Referrer-Policy"] == "no-referrer"
        assert h["Cache-Control"] == "no-store"
        assert "default-src 'none'" in h["Content-Security-Policy"]
        assert "frame-ancestors https://web.telegram.org" in h["Content-Security-Policy"]
        assert "Set-Cookie" not in h


# ------------------------------------------------------------------ Mini App shell (P13)


async def test_shell_is_served_with_its_own_csp(api: Api) -> None:
    resp = await api.client.get("/app", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"] == "/app/"
    resp = await api.client.get("/app/")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
    assert resp.headers["Content-Security-Policy"] == static_module.SHELL_CSP
    assert resp.headers["Cache-Control"] == "no-cache"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "Set-Cookie" not in resp.headers
    assert '<html lang="fa" dir="rtl"' in await resp.text()
    etag = resp.headers["ETag"]
    again = await api.client.get("/app/", headers={"If-None-Match": etag})
    assert again.status == 304
    assert await again.read() == b""
    for path, kind in (("js/main.js", "text/javascript; charset=utf-8"),
                       ("css/app.css", "text/css; charset=utf-8"),
                       ("fonts/vazirmatn-subset.woff2", "font/woff2")):  # fmt: skip
        resp = await api.client.get("/app/" + path)
        assert resp.status == 200, path
        assert resp.headers["Content-Type"] == kind
        assert await resp.read() == (static_module.ROOT / path).read_bytes()


async def test_shell_serves_only_listed_files(api: Api) -> None:
    for path in ("/app/nope.js", "/app/../pyproject.toml", "/app/%2e%2e/pyproject.toml",
                 "/app/js/../../webapi/app.py", "/app/fonts/", "/app/js",
                 "/app/..%2f..%2fpyproject.toml", "/app/js/main.js.map",
                 "/app/index.html/", "/app//etc/passwd"):  # fmt: skip
        resp = await api.client.get(path)
        assert resp.status == 404, path
        assert await resp.json() == {"error": "not_found"}
    resp = await api.client.post("/app/", json={})
    assert resp.status == 405
    # Public: no session needed, and a bad one is not an error.
    resp = await api.client.get("/app/js/api.js", headers={"Authorization": "Bearer nope"})
    assert resp.status == 200


async def test_image_routes_stream_derivatives_only(api: Api) -> None:
    resp = await api.get(f"/images/{api.a.image}/thumb")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/jpeg"
    assert await resp.read() == THUMB
    resp = await api.get(f"/images/{api.a.image}/image")
    assert await resp.read() == PREPARED


async def test_metadata_and_identifiers_never_in_responses(api: Api) -> None:
    a = api.a
    paths = ["/dashboard", "/images", f"/images/{a.image}", f"/images/{a.image}/audit",
             "/records", f"/records/{a.card}", f"/fields/{a.amount}/versions", "/jobs",
             "/usage", "/limits", "/me/storage", "/me/settings", "/review-queue", "/help",
             f"/images/{a.image}/thumb", f"/images/{a.image}/image"]  # fmt: skip
    forbidden = [ORIGINAL_MARKER, api.key(USER_A).encode(), str(USER_A).encode(),
                 b"blob_", b"exif", b"gps", b"user_key", str(api.h.data_dir).encode()]  # fmt: skip
    for path in paths:
        resp = await api.get(path)
        assert resp.status == 200, path
        body = (await resp.read()).lower()
        for needle in forbidden:
            assert needle.lower() not in body, (path, needle)


async def test_image_detail_content(api: Api) -> None:
    body = await (await api.get(f"/images/{api.a.image}")).json()
    assert body["section1"]["raw_text"].startswith("amount: " + AI_AMOUNT)
    assert body["section2"]["status"] == "ok"
    kinds = [r["kind"] for r in body["records"]]
    assert kinds == ["receipt", "card"]
    card = body["records"][1]
    assert card["fields"][0]["value"] == VALID_CARD
    assert card["classifications"]["card_role"]["value"] == "destination"
    assert body["jobs"][0]["state"] == "done"


# ------------------------------------------------------------------ rate limits and logs


async def test_rate_limits(kh: Harness) -> None:
    async for api in open_api(kh, user=5, write=2, session=3):
        for _ in range(3):
            await api.login(USER_A)
        resp = await api.client.post(
            "/api/v1/session", json={"init_data": init_data(USER_A, auth_date=api.ctx.clock.now())}
        )
        assert resp.status == 429
        assert int(resp.headers["Retry-After"]) >= 1
        statuses = [(await api.get("/me/settings")).status for _ in range(6)]
        assert statuses[:5] == [200] * 5
        assert statuses[5] == 429
        api.h.clock.advance(61)
        writes = [(await api.post("/me/settings", {"detail": "full"})).status for _ in range(3)]
        assert writes == [200, 200, 429]


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def test_shell_requests_are_logged_without_paths(api: Api) -> None:
    collect = _Collect()
    root = logging.getLogger()
    root.addHandler(collect)
    old_level = root.level
    root.setLevel(logging.DEBUG)
    try:
        await api.client.get("/app/js/screens/history.js")
        await api.client.get("/app/secret-name.js")
    finally:
        root.removeHandler(collect)
        root.setLevel(old_level)
    dumped = json.dumps([safe_record(r) for r in collect.records], default=str)
    assert "webapp_file" in dumped
    assert "history.js" not in dumped
    assert "secret-name" not in dumped


async def test_logs_carry_no_content(api: Api) -> None:
    collect = _Collect()
    root = logging.getLogger()
    root.addHandler(collect)
    old_level = root.level
    root.setLevel(logging.DEBUG)
    try:
        await _make_noise(api)
    finally:
        root.removeHandler(collect)
        root.setLevel(old_level)
    a = api.a
    dumped = json.dumps([safe_record(r) for r in collect.records], default=str)
    assert "api_request" in dumped
    needles = ("SECRET-VALUE-77", "SECRET-QUERY-88", AI_AMOUNT, VALID_CARD, a.image, a.amount,
               api.tokens[USER_A], api.key(USER_A), str(USER_A), "/api/v1/")  # fmt: skip
    for needle in needles:
        assert needle not in dumped, needle


async def _make_noise(api: Api) -> None:
    a = api.a
    await api.patch(f"/fields/{a.amount}", {"value": "SECRET-VALUE-77", "expected_version": 1})
    await api.get("/records", params={"query": "SECRET-QUERY-88"})
    await api.get(f"/images/{a.image}")
    await api.client.post("/api/v1/session", json={"init_data": init_data(USER_A, auth_date=1)})


# ------------------------------------------------------------------ editing and review


async def test_editing_routes(api: Api) -> None:
    a = api.a
    resp = await api.patch(f"/fields/{a.amount}", {"value": "21126000", "expected_version": 1})
    body = await resp.json()
    assert [(v["version"], v["source"]) for v in body["versions"]] == [(1, "ai_pass2"), (2, "user")]
    resp = await api.patch(f"/fields/{a.amount}", {"value": "x", "expected_version": 1})
    assert (resp.status, await resp.json()) == (409, {"error": "conflict"})
    resp = await api.patch(f"/fields/{a.amount}", {"value": 5, "expected_version": 2})
    assert resp.status == 422
    resp = await api.patch(f"/fields/{a.amount}", {"value": "x" * 3000, "expected_version": 2})
    assert resp.status == 422
    body = await (await api.post(f"/fields/{a.amount}/undo", {"expected_version": 2})).json()
    assert body["versions"][-1]["value"] == AI_AMOUNT
    body = await (await api.post(f"/fields/{a.amount}/restore",
                                 {"version": 2, "expected_version": 3})).json()  # fmt: skip
    assert body["versions"][-1]["value"] == "21126000"
    resp = await api.post(f"/records/{a.card}/classifications",
                          {"dimension": "card_role", "value": "source"})  # fmt: skip
    assert (await resp.json())["value"] == "source"
    resp = await api.post(f"/records/{a.card}/classifications",
                          {"dimension": "card_role", "value": "payer"})  # fmt: skip
    assert resp.status == 422
    resp = await api.post(f"/records/{a.card}/restore-ai", {"dimension": "card_role"})
    assert (await resp.json())["value"] == "destination"
    assert (await (await api.post(f"/fields/{a.card_number}/marks", {"mark": "uncertain"})).json()
            == {"state": "marked_uncertain"})  # fmt: skip
    queue = await (await api.get("/review-queue")).json()
    assert [i["id"] for i in queue["items"]] == [a.image]
    await api.post(f"/images/{a.image}/marks", {"mark": "reviewed"})
    assert (await (await api.get("/review-queue")).json())["items"] == []
    audit = await (await api.get(f"/images/{a.image}/audit")).json()
    actions = [e["action"] for e in audit["items"]]
    assert actions == ["edit_field", "restore_ai", "restore_version", "change_role",
                       "restore_ai", "mark_uncertain", "mark_reviewed"]  # fmt: skip
    assert (await api.post(f"/fields/{a.amount}/marks", {"mark": "approved"})).status == 422
    resp = await api.client.patch(f"/api/v1/fields/{a.amount}", data=b"{", headers={
        **api.auth(), "Content-Type": "application/json"})  # fmt: skip
    assert resp.status == 400
    resp = await api.client.patch(f"/api/v1/fields/{a.amount}", data=b"x" * 70_000, headers={
        **api.auth(), "Content-Type": "application/json"})  # fmt: skip
    assert resp.status == 413


async def test_lists_filters_and_cursors(api: Api) -> None:
    for _ in range(3):
        from tests.api_support import seed

        await api.db.run(lambda: None)
        seed(api.bot, api.key(USER_A))
    page = await (await api.get("/images", params={"limit": "2"})).json()
    assert len(page["items"]) == 2
    nxt = await (
        await api.get("/images", params={"limit": "2", "cursor": page["next_cursor"]})
    ).json()
    assert len(nxt["items"]) == 2
    assert nxt["next_cursor"] is None
    assert not {i["id"] for i in page["items"]} & {i["id"] for i in nxt["items"]}
    recs = await (await api.get("/records", params={"kind": "card"})).json()
    assert len(recs["items"]) == 4
    assert all(r["kind"] == "card" for r in recs["items"])
    found = await (await api.get("/records", params={"query": VALID_CARD[-6:]})).json()
    assert len(found["items"]) == 4
    assert (await api.get("/records", params={"role": "destination"})).status == 200
    for bad in ({"limit": "0"}, {"limit": "x"}, {"cursor": "!!"}, {"from": "2026-13-01"},
                {"from": "2020-01-01", "to": "2026-01-01"}, {"kind": "spaceship"},
                {"status": "weird"}):  # fmt: skip
        path = "/records" if "kind" in bad else "/images"
        assert (await api.get(path, params=bad)).status == 400, bad


# ------------------------------------------------------------------ deletion lifecycle


async def test_delete_restore_purge_and_empty_trash(api: Api) -> None:
    a = api.a
    assert (await api.post(f"/images/{a.image}/delete")).status == 200
    assert (await api.get(f"/images/{a.image}")).status == 404
    assert (await api.get(f"/images/{a.image}/thumb")).status == 404
    assert (await api.post(f"/images/{a.image}/delete")).status == 404
    resp = await api.post("/images/restore", {"ids": [a.image]})
    assert await resp.json() == {"restored": 1}
    assert (await api.get(f"/images/{a.image}")).status == 200
    resp = await api.post(f"/images/{a.image}/purge")
    assert (resp.status, await resp.json()) == (202, {"state": "purge_pending"})
    assert (await api.get(f"/images/{a.image}")).status == 404
    assert (await (await api.get("/trash")).json())["items"] == []  # pending: not listed
    assert await (await api.post("/images/restore", {"ids": [a.image]})).json() == {"restored": 0}
    # The bot (sole writer of the deletion ledger) completes the purge at its next tick.
    report = api.bot.tick()
    assert report.purged == 1
    left = api.bot.conn.execute("SELECT COUNT(*) FROM images WHERE id = ?", (a.image,))
    assert left.fetchone()[0] == 0
    # Empty Recently Deleted.
    from tests.api_support import seed

    other = seed(api.bot, api.key(USER_A))
    await api.post(f"/images/{other.image}/delete")
    resp = await api.post("/trash/empty")
    assert (resp.status, await resp.json()) == (202, {"purge_pending": 1})
    assert api.bot.tick().purged == 1
    assert (await (await api.get("/images")).json())["items"] == []
    # The API's own vault cannot purge (no ledger write in the API process).
    from image_inspector.errors import StorageError

    with pytest.raises(StorageError):
        await api.db.run(api.ctx.storage.vault.purge, api.key(USER_B), [api.b.image])


async def test_delete_all(api: Api) -> None:
    resp = await api.post("/me/delete-all", {"confirm": "yes"})
    assert (resp.status, await resp.json()) == (422, {"error": "confirmation_required"})
    resp = await api.post("/me/delete-all", {"confirm": "DELETE_ALL"})
    assert (resp.status, await resp.json()) == (202, {"state": "deletion_pending"})
    assert (await api.get("/images")).status == 401  # every session of the user ended
    now = api.ctx.clock.now()
    resp = await api.client.post("/api/v1/session",
                                 json={"init_data": init_data(USER_A, auth_date=now)})  # fmt: skip
    assert (resp.status, await resp.json()) == (409, {"error": "deletion_in_progress"})
    assert api.bot.tick().deletions == 1
    key = api.key(USER_A)
    for table in ("images", "users", "records", "audit_events", "key_store"):
        sql = f"SELECT COUNT(*) FROM {table} WHERE user_key = ?"  # noqa: S608 - fixed names
        count = api.bot.conn.execute(sql, (key,)).fetchone()[0]
        assert count == 0, table
    await api.login(USER_A)
    assert (await (await api.get("/images")).json())["items"] == []
    # B is untouched.
    assert (await api.get(f"/images/{api.b.image}", USER_B)).status == 200


# ------------------------------------------------------------------ jobs, usage, settings


async def test_jobs_cancel_and_retry(api: Api) -> None:
    a = api.a
    jobs = await (await api.get("/jobs")).json()
    assert [(j["id"], j["state"]) for j in jobs["items"]] == [(a.job, "done")]
    assert (await api.post(f"/jobs/{a.job}/cancel")).status == 409
    assert (await api.post(f"/jobs/{a.job}/retry")).status == 409  # done: not retryable
    api.bot.vault.finish_job(api.key(USER_A), a.job, status="failed", reason="E_X")
    resp = await api.post(f"/jobs/{a.job}/retry")
    body = await resp.json()
    assert resp.status == 202
    assert (await api.post(f"/jobs/{a.job}/retry")).status == 409  # one queued at a time
    assert api.bot.vault.api_jobs() == [(api.key(USER_A), body["job_id"], a.image)]
    queued = await (await api.get("/jobs", params={"state": "queued"})).json()
    assert [j["id"] for j in queued["items"]] == [body["job_id"]]
    resp = await api.post(f"/jobs/{body['job_id']}/cancel")
    assert (resp.status, await resp.json()) == (202, {"state": "cancel_requested"})
    assert api.bot.vault.api_jobs() == []
    assert api.bot.vault.cancel_requests() == [(api.key(USER_A), body["job_id"], "queued")]
    assert api.bot.vault.cancel_queued(api.key(USER_A), body["job_id"])
    assert (await api.get("/jobs", params={"state": "bogus"})).status == 400


async def test_usage_limits_storage_settings_dashboard_help(api: Api) -> None:
    usage = await (await api.get("/usage", params={"range": "30d"})).json()
    assert usage["cost_is_estimate"] is True
    assert set(usage["totals"]) >= {"requests", "total_tokens", "estimated_cost_usd"}
    assert (await api.get("/usage", params={"range": "forever"})).status == 400
    limits = await (await api.get("/limits")).json()
    assert limits["daily_images"] == 50
    assert limits["today"] == {"images": 0}
    storage = await (await api.get("/me/storage")).json()
    assert storage["images"] == 1
    assert storage["used_bytes"] > 0
    assert await (await api.get("/me/settings")).json() == {
        "detail": "short", "attach_txt": False, "low_conf_list": True}  # fmt: skip
    resp = await api.post("/me/settings", {"detail": "full", "attach_txt": True})
    assert (await resp.json())["detail"] == "full"
    for bad in ({"detail": "huge"}, {"attach_txt": "yes"}, {"admin": True}):
        assert (await api.post("/me/settings", bad)).status == 422
    dash = await (await api.get("/dashboard", params={"range": "7d"})).json()
    assert dash["records"]["card"] == 1
    assert dash["categories"] == {"card_to_card": 1}
    help_body = await (await api.get("/help")).json()
    assert "تأییدنشده" in help_body["disclaimer"]
    assert "DeepSeek" not in json.dumps(help_body, ensure_ascii=False)
    health = await api.client.get("/api/v1/health")
    assert await health.json() == {"status": "ok"}


# ------------------------------------------------------------------ failure and recovery


async def test_database_busy_returns_503(api: Api) -> None:
    await api.db.run(lambda: api.ctx.storage.conn.execute("PRAGMA busy_timeout=50"))
    api.bot.conn.execute("BEGIN IMMEDIATE")
    try:
        resp = await api.patch(f"/fields/{api.a.amount}", {"value": "x", "expected_version": 1})
        assert (resp.status, await resp.json()) == (503, {"error": "busy"})
        assert "Retry-After" in resp.headers
        assert (await api.get(f"/images/{api.a.image}")).status == 200  # WAL: reads go on
    finally:
        api.bot.conn.execute("ROLLBACK")
    resp = await api.patch(f"/fields/{api.a.amount}", {"value": "x", "expected_version": 1})
    assert resp.status == 200


async def test_bot_restart_during_api_use(api: Api) -> None:
    from tests.kh_harness import open_storage

    api.bot_db.close()
    assert (await api.get(f"/images/{api.a.image}")).status == 200
    bot_db, _ = open_storage(api.h)
    try:
        assert isinstance(bot_db, Database)
        assert (await api.get(f"/images/{api.a.image}/thumb")).status == 200
        resp = await api.patch(f"/fields/{api.a.amount}", {"value": "y", "expected_version": 1})
        assert resp.status == 200
    finally:
        bot_db.close()  # type: ignore[attr-defined]
        api.bot_db = Database(api.h.data_dir / DB_FILENAME)
        api.bot_db.open()


async def test_purge_while_client_reads(api: Api) -> None:
    a = api.a
    assert (await api.get(f"/images/{a.image}/thumb")).status == 200
    api.bot.vault.purge(api.key(USER_A), [a.image])  # the bot purges (e.g. expiry)
    for path in (f"/images/{a.image}", f"/images/{a.image}/thumb", f"/images/{a.image}/image",
                 f"/records/{a.card}", f"/fields/{a.amount}/versions"):  # fmt: skip
        assert (await api.get(path)).status == 404, path


async def test_migration_mismatch_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "data" / DB_FILENAME
    owner = Database(path)
    owner.open()
    owner.connection.execute("PRAGMA user_version = 3")
    owner.close()
    from image_inspector.errors import StorageError

    with pytest.raises(StorageError):
        Database(path, owner=False).open()


# ------------------------------------------------------------------ performance


def _bulk_records(api: Api, user_key: str, image_id: str, count: int) -> None:
    """10,000 records with one sealed field each, written directly (setup only)."""
    import secrets

    conn = api.bot.conn
    account, key = api.bot.vault.keys.image_key(user_key, image_id)
    job = api.bot.vault.create_job(user_key, image_id)
    conn.execute("BEGIN IMMEDIATE")
    for n in range(count):
        rid, fid = secrets.token_hex(16), secrets.token_hex(16)
        conn.execute(
            "INSERT INTO records (id, user_key, image_id, job_id, kind, ordinal)"
            " VALUES (?, ?, ?, ?, 'transaction', ?)",
            (rid, user_key, image_id, job, n),
        )
        conn.execute(
            "INSERT INTO extracted_fields (id, user_key, record_id, name, field_status)"
            " VALUES (?, ?, ?, 'amount', 'readable')",
            (fid, user_key, rid),
        )
        sealed = aead.seal(
            key,
            str(n).encode(),
            content_aad(account, image_id, "field_versions", "value", f"{fid}:1"),
        )
        conn.execute(
            "INSERT INTO field_versions (field_id, user_key, version, value, source, actor,"
            " created_at) VALUES (?, ?, 1, ?, 'ai_pass2', 'ai', 0)",
            (fid, user_key, sealed),
        )
    conn.execute("COMMIT")  # fmt: skip


async def test_list_performance_10000_records(api: Api) -> None:
    _bulk_records(api, api.key(USER_A), api.a.image, 10_000)
    timings: dict[str, list[float]] = {"records": [], "images": [], "records_filtered": []}
    cursor = None
    for _ in range(10):
        started = time.perf_counter()
        params = {"limit": "50", **({"cursor": cursor} if cursor else {})}
        body = await (await api.get("/records", params=params)).json()
        timings["records"].append(time.perf_counter() - started)
        assert len(body["items"]) == 50
        cursor = body["next_cursor"]
        started = time.perf_counter()
        assert (await api.get("/images")).status == 200
        timings["images"].append(time.perf_counter() - started)
        started = time.perf_counter()
        resp = await api.get("/records", params={"kind": "card", "limit": "50"})
        assert resp.status == 200
        timings["records_filtered"].append(time.perf_counter() - started)
    report = {k: round(statistics.median(v) * 1000, 1) for k, v in timings.items()}
    print(f"\nP11 list latency, median ms over 10 requests (10,000 records): {report}")
    assert max(max(v) for v in timings.values()) < 2.0  # generous bound for a shared CI host
    started = time.perf_counter()
    body = await (await api.get("/records", params={"query": "9999"})).json()
    search_ms = (time.perf_counter() - started) * 1000
    print(f"P11 search over the newest 2,000 records: {search_ms:.0f} ms")
    assert search_ms < 5_000


async def test_concurrent_requests_are_serialised_safely(api: Api) -> None:
    results = await asyncio.gather(*[api.get(f"/images/{api.a.image}") for _ in range(20)],
                                   *[api.get("/records", USER_B) for _ in range(20)])  # fmt: skip
    assert {r.status for r in results} == {200}


async def test_harness_clock_drives_auth(api: Api) -> None:
    assert isinstance(api.ctx.clock, FileClock)
    api.h.clock.advance(SESSION_IDLE + 1)  # the session idles out on the shared clock
    assert (await api.get("/me/settings")).status == 401
    assert sqlite3.sqlite_version_info >= (3, 35)


# ------------------------------------------------------------------ entry point


async def test_derive_secret_tool_writes_0600_and_prints_nothing_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from image_inspector.webapi import __main__ as entry

    token = "123456:TEST-token-for-webapp-secret-derivation"
    monkeypatch.setattr("getpass.getpass", lambda _prompt: token)
    out = tmp_path / "webapp_secret"
    assert entry.main(["derive-secret", str(out)]) == 0
    assert out.stat().st_mode & 0o777 == 0o600
    assert out.read_text() == WEBAPP_KEY.hex()
    printed = capsys.readouterr()
    assert WEBAPP_KEY.hex() not in printed.out + printed.err
    assert "TEST-token" not in printed.out + printed.err
    assert entry.main(["derive-secret"]) == 2
    with pytest.raises(FileExistsError):  # never overwrites an existing file
        entry.main(["derive-secret", str(out)])


async def test_api_refuses_to_start_with_bot_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from image_inspector.webapi import __main__ as entry

    monkeypatch.setenv("BOT_TOKEN", "123456:TEST-should-not-be-here")
    monkeypatch.setattr(entry, "load_api_settings", lambda: load_api_settings(Path("/nonexistent")))
    assert entry.main([]) == 2
    err = capsys.readouterr().err
    assert "BOT_TOKEN" in err
    assert "should-not-be-here" not in err
