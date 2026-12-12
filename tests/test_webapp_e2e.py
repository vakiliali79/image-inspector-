"""Mini App end to end (P13): Chromium against the real API process and static files.

The real stack of the API tests (bot-side storage, key holder, KMS emulator, SQLite) with
synthetic seeded data. The browser signs in with Telegram-style launch data, walks every
screen, edits a field, builds and downloads an export and deletes the account. A second
test checks that the mocked API of ``test_webapp_ui`` still has the live API's shape.

Set ``WEBAPP_SCREENSHOTS=<dir>`` to also save the screenshots kept in
``docs/phases/phase15/screens/`` (synthetic data only; device scale 2, every screen in
both themes).
"""

import io
import json
import os
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
import pytest_asyncio
from PIL import Image, ImageDraw
from playwright.async_api import Page, Route, async_playwright

from tests.api_support import AI_AMOUNT, USER_A, VALID_CARD, Api, init_data, open_api
from tests.kh_harness import Harness, harness
from tests.webapp_support import DARK, DATA, LIGHT, MORE_ORDER

pytestmark = pytest.mark.asyncio
SHOTS = os.environ.get("WEBAPP_SCREENSHOTS")


@pytest.fixture
def kh(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as hh:
        hh.start_kh()
        yield hh


@pytest_asyncio.fixture
async def api(kh: Harness) -> AsyncIterator[Api]:
    async for value in open_api(kh):
        await value.login(USER_A)
        yield value


def _shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):  # the union of the items' shapes (records differ by kind)
        merged: Any = None
        for item in value:
            merged = _union(merged, _shape(item))
        return [merged] if value else []
    return None


def _union(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _union(a.get(k), b.get(k)) for k in sorted(set(a) | set(b))}
    if isinstance(a, list) and isinstance(b, list):
        return [_union(a[0] if a else None, b[0] if b else None)] if a or b else []
    return b if a is None else a


def _merge(a: Any, b: Any) -> bool:
    """True when every key present in ``b`` (live) is present in ``a`` (fixture)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return set(b) <= set(a) and all(_merge(a[k], b[k]) for k in b)
    if isinstance(a, list) and isinstance(b, list):
        return not a or not b or _merge(a[0], b[0])
    return True


async def test_mock_fixture_matches_live_api(api: Api) -> None:
    ids = {"/images/{id}": api.a.image, "/records/{id}": api.a.receipt,
           "/fields/{id}/versions": api.a.amount}  # fmt: skip
    for pattern, fixture in DATA.items():
        path = pattern
        for prefix, value in ids.items():
            path = path.replace(prefix, prefix.replace("{id}", value))
        path = path.replace("{id}", api.a.image)
        resp = await api.get(path)
        assert resp.status == 200, path
        live = await resp.json()
        assert _merge(_shape(fixture), _shape(live)), pattern
        assert _merge(_shape(live), _shape(fixture)), pattern


def _receipt_jpeg() -> bytes:
    """A synthetic receipt-like picture for the screenshots (no real data)."""
    img = Image.new("RGB", (480, 640), (250, 250, 246))
    draw = ImageDraw.Draw(img)
    draw.rectangle((24, 24, 456, 96), fill=(40, 90, 170))
    for i, line in enumerate(("TEST RECEIPT", f"amount: {AI_AMOUNT}", "card: **** 7893",
                              "ref: 000000", "synthetic sample")):  # fmt: skip
        draw.text((48, 140 + i * 56), line, fill=(30, 30, 30))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80)
    return out.getvalue()


async def _shot(page: Page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


async def _idle(page: Page) -> None:
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=loading], #view .media .spinner')",
        timeout=10_000,
    )


async def _goto(page: Page, screen: str) -> None:
    if screen in MORE_ORDER:
        await page.click("#tabs button[data-tab=more]")
        await page.locator(".menu button").nth(MORE_ORDER.index(screen)).click()
    else:
        await page.click(f"#tabs button[data-tab={screen}]")
    await page.wait_for_selector(f"#view[data-screen={screen}]")
    await _idle(page)


async def test_end_to_end(api: Api) -> None:
    jpeg = _receipt_jpeg()

    async def picture(route: Route) -> None:  # the seeded derivatives are not real JPEGs
        resp = await route.fetch()
        assert resp.status == 200
        await route.fulfill(response=resp, body=jpeg)

    base = str(api.client.make_url("/app/"))
    launch = init_data(USER_A, auth_date=api.ctx.clock.now())
    errors: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for theme, name in ((DARK, "dark"), (LIGHT, "light")):  # delete-all ends the light pass
            context = await browser.new_context(
                viewport={"width": 390, "height": 844},
                accept_downloads=True,
                locale="fa-IR",
                device_scale_factor=2 if SHOTS else 1,
            )
            page = await context.new_page()
            if SHOTS:  # the sandbox has 4 cores: show the glass path of a capable phone
                await page.add_init_script(
                    "Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});"
                )
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            await page.route("**/api/v1/images/*/thumb", picture)
            await page.route("**/api/v1/images/*/image", picture)
            url = (
                f"{base}#tgWebAppData={quote(launch, safe='')}&tgWebAppVersion=7.0"
                f"&tgWebAppPlatform=android&tgWebAppThemeParams={quote(json.dumps(theme))}"
            )
            await page.goto(url)
            await page.wait_for_selector("#view[data-screen=dashboard]")
            await _idle(page)
            await _shot(page, f"{name}-dashboard")
            if name == "dark":
                if SHOTS:
                    for screen in ("history", "records", "review", "more", *MORE_ORDER):
                        await _goto(page, screen)
                        await _shot(page, f"{name}-{screen}")
                await _goto(page, "history")
                await page.locator("#view .list .item").first.click()
                await _idle(page)
                await _shot(page, "dark-image")
                await context.close()
                continue
            for screen in ("history", "records", "review", "more", *MORE_ORDER[:-1]):
                await _goto(page, screen)
                assert await page.locator("#view [data-state=error]").count() == 0, screen
                await _shot(page, f"{name}-{screen}")
            # Image detail: masked numbers, both sections, real derivative stream.
            await _goto(page, "history")
            await page.locator("#view .list .item").first.click()
            await page.wait_for_selector("#view[data-screen=image] pre.raw")
            await _idle(page)
            body = await page.inner_text("#view")
            assert VALID_CARD not in body
            assert "7893" in body
            assert "متن استخراج اولیه" in body
            assert "نتیجه بازبینی و اصلاح هوشمند" in body
            await _shot(page, f"{name}-image")
            # Record detail: edit the amount through the real API.
            await _goto(page, "records")
            await page.locator("#view .list .item").filter(has_text="رسید").first.click()
            await page.wait_for_selector("#view[data-screen=record] .field-row")
            await _shot(page, f"{name}-record")
            await page.get_by_role("button", name="ویرایش").first.click()
            await page.locator("form input.input").fill("21125500")
            await page.get_by_role("button", name="ذخیره").click()
            await page.get_by_text("مقدار شما").wait_for()
            detail = await (await api.get(f"/records/{api.a.receipt}")).json()
            amount = next(f for f in detail["fields"] if f["name"] == "amount")
            assert (amount["value"], amount["ai_value"], amount["version"]) == (
                "21125500",
                AI_AMOUNT,
                2,
            )
            # Export: build, then download once through the fallback link.
            await _goto(page, "export")
            await page.locator("#ex-ack").check()
            await page.get_by_role("button", name="ساخت فایل").click()
            download_button = page.get_by_role("button", name="دانلود")
            await download_button.wait_for(timeout=20_000)
            await _shot(page, f"{name}-export-ready")
            async with page.expect_download() as info:
                await download_button.click()
            download = await info.value
            path = await download.path()
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
            assert "manifest.json" in names
            assert (await (await api.get("/exports")).json())["items"][0]["status"] == "downloaded"
            # Help, then delete everything.
            await _goto(page, "help")
            assert "پردازشگر تصویر" in (await page.text_content("#view") or "")
            await _goto(page, "deleteall")
            await _shot(page, f"{name}-deleteall")
            await page.locator("#da-check").check()
            await page.locator("#view .btn.danger").click()
            await page.get_by_role("alertdialog").get_by_role("button", name="ادامه").click()
            await page.get_by_role("alertdialog").get_by_role("button", name="حذف همه").click()
            await page.locator("[data-state=signed-out]").wait_for()
            storage = await page.evaluate(
                "[localStorage.length, sessionStorage.length, document.cookie]"
            )
            assert storage == [0, 0, ""]
            await context.close()
        await browser.close()
    assert errors == []
    resp = await api.get("/dashboard")
    assert resp.status == 401  # the session ended with the account
