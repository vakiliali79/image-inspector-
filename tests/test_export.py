"""P12: data export (Plan §22) through the API, with the real key holder and KMS emulator.

Covers the Delivery Plan's P12 tests: JSON round-trip (raw text byte for byte, all
relationships), CSV as UTF-8 with BOM and Persian text, formula neutralisation only in CSV,
AI versus user columns, filters and caps, IDOR and filter manipulation, single-use links that
expire after 10 minutes, originals only after the warning and confirmation, cleanup at
expiry / item deletion / delete-all / cancel, nothing in the logs, a crash during
generation, disk full and a restart.
"""

import asyncio
import csv
import errno
import io
import json
import logging
import threading
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from image_inspector.export import builder
from image_inspector.export.manager import LINK_SECONDS, ExportManager
from image_inspector.export.spec import ORIGINALS_CONFIRMATION, OUTSIDE_CONTROL_ACK
from tests.api_support import (
    AI_AMOUNT,
    ORIGINAL_MARKER,
    PASS1,
    PREPARED,
    USER_A,
    USER_B,
    VALID_CARD,
    Api,
    open_api,
)
from tests.kh_harness import Harness, harness

PERSIAN = "۲۱٬۱۲۵٬۰۰۰ ریال"
FORMULA = '=HYPERLINK("http://x")'

pytestmark = pytest.mark.asyncio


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


def _body(**kw: Any) -> dict[str, Any]:
    return {"acknowledge": OUTSIDE_CONTROL_ACK, **kw}


async def _export(api: Api, body: dict[str, Any], user_id: int = USER_A) -> str:
    resp = await api.post("/exports", body, user_id=user_id)
    assert resp.status == 202, await resp.text()
    export_id = str((await resp.json())["id"])
    await api.ctx.exports.join()
    return export_id


async def _download(api: Api, export_id: str, user_id: int = USER_A) -> bytes:
    resp = await api.post(f"/exports/{export_id}/link", user_id=user_id)
    assert resp.status == 200, await resp.text()
    url = (await resp.json())["url"]
    got = await api.client.get(url)
    assert got.status == 200
    assert got.headers["Cache-Control"] == "no-store"
    assert got.headers["Content-Disposition"].startswith("attachment;")
    assert got.headers["Content-Type"] == "application/zip"
    return bytes(await got.read())


def _zip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _csv(files: dict[str, bytes], name: str) -> list[dict[str, str]]:
    raw = files[name]
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert "\r\n" in text
    assert "\n" not in text.replace("\r\n", "")
    return list(csv.DictReader(io.StringIO(text, newline="")))


def _files_in(api: Api) -> list[Path]:
    d = api.ctx.exports.directory
    return sorted(d.iterdir()) if d.exists() else []


async def _status(api: Api, export_id: str, user_id: int = USER_A) -> dict[str, Any]:
    resp = await api.get(f"/exports/{export_id}", user_id=user_id)
    assert resp.status == 200
    return dict(await resp.json())


# ------------------------------------------------------------------ content


async def test_json_round_trip_and_relationships(api: Api) -> None:
    a = api.a
    every = ["records", "raw", "corrected", "versions", "review", "processing", "usage"]
    export_id = await _export(api, _body(image_ids=[a.image], parts=every))
    status = await _status(api, export_id)
    assert status["status"] == "ready"
    assert status["images"] == 1
    files = _zip(await _download(api, export_id))
    assert {"records.json", "manifest.json", "README_FA.txt", "images.csv", "receipts.csv",
            "transactions.csv", "cards.csv", "accounts.csv", "fields.csv",
            "usage.csv"} <= set(files)  # fmt: skip
    doc = json.loads(files["records.json"])
    image = doc["images"][0]
    assert image["id"] == "img-1"
    assert image["pass1"]["raw_text"] == PASS1  # byte for byte
    assert image["pass1"]["source"] == "ai_pass1"
    assert image["pass2"]["source"] == "ai_pass2"
    kinds = [r["kind"] for r in image["records"]]
    assert kinds == ["receipt", "card"]
    amount = image["records"][0]["fields"][0]
    assert amount["name"] == "amount"
    assert amount["ai_value"] == AI_AMOUNT
    assert amount["versions"][0]["source"] == "ai_pass2"
    assert image["jobs"][0]["id"] == image["pass1"]["job_id"]
    # Export-local IDs only: no internal ID appears anywhere in the package.
    for body in files.values():
        for real in (a.image, a.job, a.receipt, a.card, a.amount, a.card_number):
            assert real.encode() not in body
    manifest = json.loads(files["manifest.json"])
    for name, info in manifest["files"].items():
        assert builder.sha256(files[name]) == info["sha256"]
    assert manifest["identifiers"] == "masked"
    assert "README_FA.txt" in manifest["files"]
    assert "پردازشگر تصویر" in files["README_FA.txt"].decode("utf-8")


async def test_csv_persian_text_formula_neutralisation_and_ai_user_columns(api: Api) -> None:
    a = api.a
    resp = await api.patch(f"/fields/{a.amount}", {"value": PERSIAN, "expected_version": 1})
    assert resp.status == 200, await resp.text()
    resp = await api.patch(f"/fields/{a.amount}", {"value": FORMULA, "expected_version": 2})
    assert resp.status == 200
    files = _zip(await _download(api, await _export(
        api, _body(image_ids=[a.image], parts=["records", "versions"]))))  # fmt: skip
    rows = {r["name"]: r for r in _csv(files, "fields.csv")}
    amount = rows["amount"]
    assert amount["ai_value"] == AI_AMOUNT
    assert amount["user_value"] == "'" + FORMULA  # neutralised in CSV only
    assert amount["effective_value"] == "'" + FORMULA
    assert amount["source"] == "user"
    assert amount["version"] == "3"
    doc = json.loads(files["records.json"])
    field = doc["images"][0]["records"][0]["fields"][0]
    assert field["user_value"] == FORMULA  # JSON stays exact
    assert [v["value"] for v in field["versions"]] == [AI_AMOUNT, PERSIAN, FORMULA]
    assert PERSIAN.encode("utf-8") in files["records.json"]


async def test_neutralise_rules() -> None:
    for cell in ("=1+1", "+98912", "@SUM(A1)", "\tx", "\rx", "-x", "-"):
        assert builder.neutralise(cell) == "'" + cell
    for cell in ("-12", "12", "abc", "۱۲", "a=b"):
        assert builder.neutralise(cell) == cell
    assert builder.neutralise(None) == ""
    assert builder.neutralise(True) == "true"


async def test_mask_identifier() -> None:
    assert builder.mask_identifier(VALID_CARD) == "*" * 12 + VALID_CARD[-4:]
    assert builder.mask_identifier("IR12 3456 7890") == "IR** **** 7890"
    assert builder.mask_identifier("۶۰۳۷۹۹۱۲۳۴") == "******۱۲۳۴"
    assert builder.mask_identifier("1234") == "****"
    assert builder.mask_identifier(None) is None


async def test_identifiers_masked_unless_full_numbers_chosen(api: Api) -> None:
    a = api.a
    masked = _zip(await _download(api, await _export(
        api, _body(image_ids=[a.image], parts=["records", "raw"]))))  # fmt: skip
    card = _csv(masked, "cards.csv")[0]
    assert card["card_number"] == "*" * 12 + VALID_CARD[-4:]
    assert card["identifier_form"] == "masked"
    assert card["card_role"] == "destination"
    doc = json.loads(masked["records.json"])
    # The raw text is exported exactly as stored (it was explicitly selected).
    assert doc["images"][0]["pass1"]["raw_text"] == PASS1
    fields_csv = masked["fields.csv"].decode("utf-8-sig")
    assert VALID_CARD not in fields_csv
    full = _zip(await _download(api, await _export(
        api, _body(image_ids=[a.image], full_numbers=True))))  # fmt: skip
    assert _csv(full, "cards.csv")[0]["card_number"] == VALID_CARD
    assert json.loads(full["manifest.json"])["identifiers"] == "full"
    # Without the raw part no raw text is in the package.
    assert "pass1" not in json.loads(full["records.json"])["images"][0]


# ------------------------------------------------------------------ images


async def test_images_cleaned_by_default_originals_only_after_confirmation(api: Api) -> None:
    a = api.a
    files = _zip(await _download(api, await _export(
        api, _body(image_ids=[a.image], parts=["records", "images"]))))  # fmt: skip
    assert files["images/img-1.jpg"] == PREPARED
    assert all(ORIGINAL_MARKER not in body for body in files.values())
    resp = await api.post("/exports", _body(image_ids=[a.image], parts=["originals"]))
    assert resp.status == 422
    assert await resp.json() == {"error": "originals_confirmation_required"}
    resp = await api.post("/exports", _body(image_ids=[a.image], parts=["originals"],
                                            originals_confirm="yes"))  # fmt: skip
    assert resp.status == 422
    files = _zip(
        await _download(
            api,
            await _export(
                api,
                _body(
                    image_ids=[a.image],
                    parts=["originals"],
                    originals_confirm=ORIGINALS_CONFIRMATION,
                ),
            ),
        )
    )
    assert files["images/original/img-1.jpg"] == ORIGINAL_MARKER
    assert "images/img-1.jpg" not in files


# ------------------------------------------------------------------ selection, filters, caps


async def test_filters_and_record_selection(api: Api) -> None:
    a = api.a
    files = _zip(await _download(api, await _export(
        api, _body(filters={"kind": "card"}))))  # fmt: skip
    doc = json.loads(files["records.json"])
    assert [r["kind"] for i in doc["images"] for r in i["records"]] == ["card"]
    assert _csv(files, "receipts.csv") == []
    files = _zip(await _download(api, await _export(api, _body(record_ids=[a.receipt]))))
    doc = json.loads(files["records.json"])
    assert [r["kind"] for i in doc["images"] for r in i["records"]] == ["receipt"]
    files = _zip(await _download(api, await _export(
        api, _body(filters={"category": "card_to_card", "range": "30d"}))))  # fmt: skip
    assert len(json.loads(files["records.json"])["images"]) == 1
    resp = await api.post("/exports", _body(filters={"category": "paya"}))
    assert resp.status == 422
    assert await resp.json() == {"error": "nothing_to_export"}
    history = await (await api.get("/exports")).json()
    assert [h["status"] for h in history["items"]] == ["downloaded"] * 3
    assert history["items"][-1]["selection"] == {"selection": "filters",
                                                 "filters": {"kind": "card"}}  # fmt: skip


async def test_search_query_is_not_stored_in_history(api: Api) -> None:
    export_id = await _export(api, _body(filters={"query": VALID_CARD[-6:]}))
    status = await _status(api, export_id)
    assert status["selection"] == {"selection": "filters", "filters": {"has_query": True}}
    row = api.bot.conn.execute("SELECT filters_json FROM exports WHERE id = ?",
                               (export_id,)).fetchone()  # fmt: skip
    assert VALID_CARD[-6:] not in row[0]


async def test_caps_and_one_export_at_a_time(api: Api) -> None:
    a = api.a
    api.ctx.exports.max_images = 0
    resp = await api.post("/exports", _body(image_ids=[a.image]))
    assert (resp.status, await resp.json()) == (422, {"error": "too_many_items"})
    api.ctx.exports.max_images = 10
    api.ctx.exports.max_bytes = 4
    resp = await api.post("/exports", _body(image_ids=[a.image], parts=["images"]))
    assert (resp.status, await resp.json()) == (413, {"error": "export_too_large"})
    # Within the estimate but the package itself is over the cap: failed, nothing left.
    export_id = await _export(api, _body(image_ids=[a.image]))
    status = await _status(api, export_id)
    assert (status["status"], status["failure"]) == ("failed", "too_large")
    assert _files_in(api) == []
    api.ctx.exports.max_bytes = 10 * 1024**2
    export_id = await _export(api, _body(image_ids=[a.image]))
    resp = await api.post("/exports", _body(image_ids=[a.image]))
    assert (resp.status, await resp.json()) == (409, {"error": "conflict"})
    resp = await api.post(f"/exports/{export_id}/cancel")
    assert resp.status == 200
    assert (await _status(api, export_id))["status"] == "cancelled"
    assert _files_in(api) == []
    assert (await api.post(f"/exports/{export_id}/cancel")).status == 409


# ------------------------------------------------------------------ IDOR, manipulation


async def test_idor_and_filter_manipulation(api: Api) -> None:
    a, b = api.a, api.b
    secret = "B-PRIVATE-VALUE-71"
    resp = await api.patch(f"/fields/{b.amount}", {"value": secret, "expected_version": 1},
                           user_id=USER_B)  # fmt: skip
    assert resp.status == 200
    for body in (
        _body(image_ids=[b.image]),
        _body(image_ids=[a.image, b.image]),
        _body(record_ids=[b.receipt]),
        _body(record_ids=[a.receipt, b.card]),
        _body(image_ids=["f" * 32]),
    ):
        resp = await api.post("/exports", body)
        assert (resp.status, await resp.json()) == (404, {"error": "not_found"}), body
    for filters in (
        {"category": "x' OR '1'='1"},
        {"kind": "card; DROP TABLE images"},
        {"user_key": api.key(USER_B)},
        {"from": "2000-01-01", "to": "2026-12-31"},
        {"range": "forever"},
        {"status": "deleted"},
        {"query": "x" * 101},
        {"kind": ["card"]},
    ):
        resp = await api.post("/exports", _body(filters=filters))
        assert resp.status == 422, filters
        assert (await resp.json())["error"] in ("invalid_filter",), filters
    for body in (
        {"image_ids": [a.image]},  # no acknowledgement
        _body(image_ids=[a.image], user_key=api.key(USER_B)),
        _body(image_ids=[a.image], record_ids=[a.receipt]),
        _body(image_ids=[a.image], parts=["everything"]),
        _body(image_ids=["A" * 32]),
        _body(image_ids=[a.image], full_numbers="yes"),
    ):
        resp = await api.post("/exports", body)
        assert resp.status == 422, body
    files = _zip(await _download(api, await _export(api, _body(
        filters={}, parts=["records", "raw", "corrected", "versions", "review", "processing",
                           "usage", "images"]))))  # fmt: skip
    for content in files.values():
        assert secret.encode() not in content
        assert b.image.encode() not in content
    assert len(json.loads(files["records.json"])["images"]) == 1
    # B cannot see, link, cancel or download A's export.
    export_id = await _export(api, _body(image_ids=[a.image]))
    for method, path in (("GET", ""), ("POST", "/link"), ("POST", "/cancel")):
        resp = await api.client.request(method, f"/api/v1/exports/{export_id}",
                                        json={}, headers=api.auth(USER_B))  # fmt: skip
        if path:
            resp = await api.client.request(method, f"/api/v1/exports/{export_id}{path}",
                                            json={}, headers=api.auth(USER_B))  # fmt: skip
        assert (resp.status, await resp.json()) == (404, {"error": "not_found"})
    assert (await (await api.get("/exports", user_id=USER_B)).json())["items"] == []


# ------------------------------------------------------------------ links


async def test_link_is_single_use_and_expires_after_ten_minutes(api: Api) -> None:
    a = api.a
    export_id = await _export(api, _body(image_ids=[a.image]))
    resp = await api.post(f"/exports/{export_id}/link")
    body = await resp.json()
    url = body["url"]
    assert url.startswith("/api/v1/exports/download/")
    assert (await api.post(f"/exports/{export_id}/link")).status == 409  # one link only
    assert (await api.client.get(url)).status == 200
    replay = await api.client.get(url)
    assert (replay.status, await replay.json()) == (404, {"error": "not_found"})
    assert _files_in(api) == []
    assert (await _status(api, export_id))["status"] == "downloaded"
    # Expiry: 10 minutes after the link was issued the file and key are gone.
    export_id = await _export(api, _body(image_ids=[a.image]))
    url = (await (await api.post(f"/exports/{export_id}/link")).json())["url"]
    assert len(_files_in(api)) == 1
    api.h.clock.advance(LINK_SECONDS + 1)
    resp = await api.client.get(url)
    assert resp.status == 404
    assert _files_in(api) == []
    assert (await _status(api, export_id))["status"] == "expired"
    for bad in ("x", "a" * 43, "../" * 5):
        assert (await api.client.get(f"/api/v1/exports/download/{bad}")).status == 404


async def test_sweeper_removes_unlinked_exports_after_an_hour(api: Api) -> None:
    export_id = await _export(api, _body(image_ids=[api.a.image]))
    assert len(_files_in(api)) == 1
    assert await api.ctx.exports.sweep() == 0
    api.h.clock.advance(3601)
    assert await api.ctx.exports.sweep() == 1
    assert _files_in(api) == []
    await api.login(USER_A)  # the session expired with the hour
    assert (await _status(api, export_id))["status"] == "expired"
    # A stray file in the directory (no live export owns it) is removed too.
    (api.ctx.exports.directory / "stray").write_bytes(b"x")
    assert await api.ctx.exports.sweep() == 1
    assert _files_in(api) == []


async def test_file_and_key_deleted_when_an_item_is_deleted(api: Api) -> None:
    a = api.a
    export_id = await _export(api, _body(image_ids=[a.image]))
    url = (await (await api.post(f"/exports/{export_id}/link")).json())["url"]
    assert (await api.post(f"/images/{a.image}/delete")).status == 200
    assert _files_in(api) == []  # removed at once by the API's own deletion
    assert (await api.client.get(url)).status == 404
    status = await _status(api, export_id)
    assert (status["status"], status["failure"]) == ("removed", "items_changed")


async def test_item_deleted_by_the_bot_is_caught_by_the_sweeper(api: Api) -> None:
    a = api.a
    export_id = await _export(api, _body(image_ids=[a.image]))
    api.bot.vault.soft_delete(api.key(USER_A), [a.image])  # the bot's /delete
    assert await api.ctx.exports.sweep() == 1
    assert _files_in(api) == []
    assert (await _status(api, export_id))["status"] == "removed"


async def test_delete_all_removes_exports_and_history(api: Api) -> None:
    export_id = await _export(api, _body(image_ids=[api.a.image]))
    resp = await api.post("/me/delete-all", {"confirm": "DELETE_ALL"})
    assert resp.status == 202
    assert _files_in(api) == []
    row = api.bot.conn.execute("SELECT status FROM exports WHERE id = ?",
                               (export_id,)).fetchone()  # fmt: skip
    assert row is not None
    assert row[0] == "cancelled"
    api.bot.vault.complete_deletions()
    assert api.bot.conn.execute("SELECT COUNT(*) FROM exports WHERE user_key = ?",
                                (api.key(USER_A),)).fetchone()[0] == 0  # fmt: skip
    assert api.bot.conn.execute("SELECT COUNT(*) FROM export_items").fetchone()[0] == 0


# ------------------------------------------------------------------ failures


async def test_crash_during_generation(api: Api) -> None:
    def crash(*args: object, **kwargs: object) -> bytes:
        raise RuntimeError("simulated crash")

    api.ctx.exports.package = crash
    export_id = await _export(api, _body(image_ids=[api.a.image]))
    status = await _status(api, export_id)
    assert (status["status"], status["failure"]) == ("failed", "internal")
    assert _files_in(api) == []
    # A new export may be requested after a failure.
    api.ctx.exports.package = builder.package
    assert (await _status(api, await _export(api, _body(image_ids=[api.a.image]))))[
        "status"] == "ready"  # fmt: skip


async def test_disk_full(api: Api) -> None:
    def full(path: Path, data: bytes) -> None:
        path.write_bytes(data[: len(data) // 2])
        raise OSError(errno.ENOSPC, "No space left on device")

    api.ctx.exports.write_file = full
    export_id = await _export(api, _body(image_ids=[api.a.image]))
    status = await _status(api, export_id)
    assert (status["status"], status["failure"]) == ("failed", "disk_full")
    assert _files_in(api) == []  # the partial file is removed


async def test_restart_removes_files_and_closes_rows(api: Api) -> None:
    export_id = await _export(api, _body(image_ids=[api.a.image]))
    assert len(_files_in(api)) == 1
    fresh = ExportManager(api.db, api.ctx.storage, api.ctx.clock, max_images=10,
                          max_bytes=10 * 1024**2)  # fmt: skip
    await fresh.start()
    assert _files_in(api) == []
    assert (await _status(api, export_id))["status"] == "expired"
    # The directory is private.
    assert (fresh.directory.stat().st_mode & 0o777) == 0o700


async def test_export_file_is_encrypted_and_private(api: Api) -> None:
    export_id = await _export(api, _body(image_ids=[api.a.image], parts=["records", "raw"]))
    (path,) = _files_in(api)
    assert (path.stat().st_mode & 0o777) == 0o600
    sealed = path.read_bytes()
    assert PASS1.encode() not in sealed
    assert b"records.json" not in sealed
    assert len(path.name) == 32
    assert export_id not in path.name


async def test_cancel_while_building(api: Api) -> None:
    started, release = threading.Event(), threading.Event()
    original = api.ctx.exports.package

    def slow(*args: Any, **kwargs: Any) -> bytes:
        started.set()
        release.wait(10)
        return original(*args, **kwargs)

    api.ctx.exports.package = slow
    resp = await api.post("/exports", _body(image_ids=[api.a.image]))
    export_id = (await resp.json())["id"]
    assert await asyncio.to_thread(started.wait, 10)
    assert (await _status(api, export_id))["status"] == "building"
    resp = await api.post(f"/exports/{export_id}/cancel")
    release.set()
    assert resp.status == 200
    await api.ctx.exports.join()
    assert (await _status(api, export_id))["status"] == "cancelled"
    assert _files_in(api) == []


# ------------------------------------------------------------------ logs


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def test_nothing_in_logs(api: Api) -> None:
    collect = _Collect()
    root = logging.getLogger()
    root.addHandler(collect)
    old = root.level
    root.setLevel(logging.DEBUG)
    try:
        export_id = await _export(api, _body(filters={"query": "6037"}, full_numbers=True,
                                             parts=["records", "raw"]))  # fmt: skip
        resp = await api.post(f"/exports/{export_id}/link")
        url = (await resp.json())["url"]
        token = url.rsplit("/", 1)[1]
        await api.client.get(url)
        await api.client.get(url)
    finally:
        root.removeHandler(collect)
        root.setLevel(old)
    dumped = json.dumps(
        [{"msg": r.getMessage(), **{k: str(v) for k, v in vars(r).items()}}
         for r in collect.records],
        default=str,
    )  # fmt: skip
    assert "export_finished" in dumped
    for needle in (token, export_id, api.a.image, VALID_CARD, AI_AMOUNT, "6037",
                   api.key(USER_A)):  # fmt: skip
        assert needle not in dumped, needle
