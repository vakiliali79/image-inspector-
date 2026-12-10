"""End-to-end integration (P14): Telegram → bot → queue → both passes → encrypted storage →
API process → Mini App in a browser → export, with a privacy audit of every file and log.

Telegram is the fake session of the bot tests, the image processor is the fake provider,
and the key holder, KMS emulator and SQLite are real processes and files. The bot and the
API open the same database through separate connections, as in production.
"""

import asyncio
import contextlib
import io
import json
import logging
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from aiohttp.test_utils import TestClient, TestServer
from playwright.async_api import async_playwright

from image_inspector.logging_setup import safe_record
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database
from image_inspector.storage.secure import SecureStorage
from image_inspector.webapi.app import create_app
from tests.api_support import USER_A, init_data, make_context
from tests.kh_harness import Harness
from tests.support import images
from tests.support.fake_telegram import message_update
from tests.test_bot import SECRET_CARD
from tests.test_bot import Harness as BotHarness
from tests.test_bot_storage import bot, kh  # noqa: F401 - the shared fixtures

pytestmark = pytest.mark.asyncio

# Content that must never be readable at rest or in logs.
MARKERS = (
    SECRET_CARD.encode(),
    SECRET_CARD.replace("-", "").encode(),
    "بانک ملی".encode(),
    "شمارهٔ پیگیری".encode(),
    "کارت مبدأ".encode(),
    b"FakeCameraMaker",
)


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def logs() -> Iterator[_Collect]:
    collect = _Collect()
    root = logging.getLogger()
    level = root.level
    root.addHandler(collect)
    root.setLevel(logging.DEBUG)
    try:
        yield collect
    finally:
        root.removeHandler(collect)
        root.setLevel(level)


def _plaintext_hits(roots: list[Path]) -> list[str]:
    hits = []
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                data = path.read_bytes()
            except OSError:  # sockets and the like
                continue
            hits += [f"{path.name}: {m!r}" for m in MARKERS if m in data]
    return hits


@contextlib.asynccontextmanager
async def _open_api(h: Harness, bot_h: BotHarness) -> AsyncIterator[TestClient]:  # type: ignore[type-arg]
    db = AsyncDatabase(Database(h.data_dir / DB_FILENAME, owner=False))
    await db.open()
    storage = SecureStorage(
        conn=db.sync.connection, clock=h.clock, kh=h.client(), data_dir=h.data_dir,
        backup_dir=h.data_dir, offsite_dir=None, roll_offset=0.0, app_env="test",
    )  # fmt: skip
    await db.run(storage.attach)
    ctx = make_context(storage, db, bot_h.ctx.pseudonymizer)
    await ctx.exports.start()
    client = TestClient(TestServer(create_app(ctx, background=False)))
    await client.start_server()
    try:
        yield client
    finally:
        await ctx.exports.stop()
        await client.close()
        await db.close()


async def test_full_flow_and_privacy_audit(
    bot: BotHarness,  # noqa: F811
    kh: Harness,  # noqa: F811
    logs: _Collect,
) -> None:
    h = bot
    # 1. Telegram → bot → queue → pass 1 → pass 2 → encrypted storage.
    h.session.files["p"] = images.make_jpeg_with_exif()
    await h.feed(message_update(document=("p", "image/jpeg", None, "x.jpg")))
    texts = h.session.texts()
    assert any(t.startswith("<b>🧾") for t in texts)  # Section 1
    assert texts[-1].startswith("<b>🧠")  # Section 2 last
    assert len(h.vision.images) == 1
    assert h.vision.reviews  # pass 2 ran on the pass-1 text

    roots = [kh.root, h.temp.root]
    planted = kh.data_dir / "planted.bin"  # the audit itself must catch a leak
    planted.write_bytes(b"x" + SECRET_CARD.encode() + b"x")
    assert _plaintext_hits(roots) == [f"planted.bin: {SECRET_CARD.encode()!r}"]
    planted.unlink()
    assert _plaintext_hits(roots) == []

    # 2. The API process reads what the bot stored.
    async with _open_api(kh, h) as client:
        launch = init_data(USER_A, auth_date=kh.clock.now())
        resp = await client.post("/api/v1/session", json={"init_data": launch})
        assert resp.status == 200
        auth = {"Authorization": "Bearer " + (await resp.json())["token"]}

        async def get(path: str) -> Any:
            r = await client.get("/api/v1" + path, headers=auth)
            assert r.status == 200, (path, r.status)
            return await r.json()

        listed = (await get("/images"))["items"]
        assert len(listed) == 1
        image_id = listed[0]["id"]
        detail = await get(f"/images/{image_id}")
        assert SECRET_CARD in detail["section1"]["raw_text"]  # exact pass-1 text, decrypted
        assert detail["section2"]["status"] == "ok"
        assert detail["quality"]["processing_status"] == "partially_readable"
        kinds = sorted(r["kind"] for r in (await get("/records"))["items"])
        assert kinds == ["card", "receipt"]
        dashboard = await get("/dashboard")
        assert dashboard["images"] == 1
        assert dashboard["needs_review"] == 1

        # 3. The Mini App in a browser, served by the same API process.
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            fragment = f"#tgWebAppData={quote(launch, safe='')}&tgWebAppVersion=7.0"
            await page.goto(str(client.make_url("/app/")) + fragment)
            await page.wait_for_selector("#view[data-screen=dashboard]")
            assert await page.inner_text("#review-badge") == "1"
            await page.click("#tabs button[data-tab=history]")
            await page.locator("#view .list .item").first.click()
            await page.wait_for_selector("#view[data-screen=image] pre.raw")
            shown = await page.inner_text("#view")
            assert "بانک ملی" in shown
            assert SECRET_CARD not in shown  # masked by default
            assert "5678" in shown
            await browser.close()
            assert errors == []

        # 4. Export through the API; the sealed file on disk holds no plaintext.
        resp = await client.post("/api/v1/exports", headers=auth, json={
            "image_ids": [image_id], "parts": ["records", "raw", "corrected"],
            "acknowledge": "OUTSIDE_CONTROL"})  # fmt: skip
        assert resp.status == 202
        export_id = (await resp.json())["id"]
        for _ in range(100):
            if (await get(f"/exports/{export_id}"))["status"] == "ready":
                break
            await asyncio.sleep(0.05)
        assert (await get(f"/exports/{export_id}"))["status"] == "ready"
        assert _plaintext_hits(roots) == []
        link = await (await client.post(f"/api/v1/exports/{export_id}/link", headers=auth)).json()
        resp = await client.get(link["url"])
        assert resp.status == 200
        with zipfile.ZipFile(io.BytesIO(await resp.read())) as zf:
            names = zf.namelist()
            joined = b"".join(zf.read(n) for n in names)
        assert "manifest.json" in names
        assert "بانک ملی".encode() in joined  # the user's own copy is readable
        assert SECRET_CARD.encode() in joined  # raw text was selected
        assert (await client.get(link["url"])).status == 404  # single use

        # 5. Delete everything through the API: no plaintext anywhere afterwards.
        resp = await client.post("/api/v1/me/delete-all", headers=auth,
                                 json={"confirm": "DELETE_ALL"})  # fmt: skip
        assert resp.status == 202
    assert _plaintext_hits(roots) == []

    # 6. Logs: declared, content-free events only.
    dumped = json.dumps([safe_record(r) for r in logs.records], default=str, ensure_ascii=False)
    assert "api_request" in dumped
    for marker in (*[m.decode() for m in MARKERS], str(USER_A), "/api/v1/images/"):
        assert marker not in dumped, marker
