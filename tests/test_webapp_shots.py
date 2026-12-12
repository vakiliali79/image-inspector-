"""Screenshots of the Mini App's states for the design record (docs/MINIAPP_DESIGN.md).

Runs only with ``WEBAPP_SCREENSHOTS=<dir>`` (mocked API, synthetic data, device scale 2):
loading skeleton, empty, error, confirmation sheet, success toast, the opaque fallback and
the dark theme's states. The screens with real data come from ``test_webapp_e2e``.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, async_playwright

from tests.webapp_support import (
    DARK,
    LIGHT,
    SCREENS,
    MockApi,
    launch_url,
    long_image_details,
    open_screen,
    ready,
)

SHOTS = os.environ.get("WEBAPP_SCREENSHOTS")
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not SHOTS, reason="screenshots only with WEBAPP_SCREENSHOTS"),
]


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Browser]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        try:
            yield b
        finally:
            await b.close()


async def _page(
    browser: Browser, theme: dict[str, str], mock: MockApi, *, init: str = "", width: int = 390
) -> Page:
    context = await browser.new_context(
        viewport={"width": width, "height": 844 if width >= 390 else 760},
        locale="fa-IR",
        device_scale_factor=2,
    )
    page = await context.new_page()
    await page.add_init_script(
        "Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});" + init
    )
    await page.route("**/*", mock.handle)
    await page.goto(launch_url(theme=theme))
    await ready(page)
    return page


async def _shot(page: Page, name: str) -> None:
    assert SHOTS
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    await page.wait_for_timeout(400)
    await page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


@pytest.mark.parametrize(("theme", "name"), [(LIGHT, "light"), (DARK, "dark")])
async def test_state_screenshots(browser: Browser, theme: dict[str, str], name: str) -> None:
    mock = MockApi()
    page = await _page(browser, theme, mock)
    mock.modes[SCREENS["history"][0]] = "hang"
    await open_screen(page, "history")
    await page.locator("#view [data-state=loading]").first.wait_for()
    await _shot(page, f"state-{name}-loading")
    mock.modes[SCREENS["trash"][0]] = "empty"
    await open_screen(page, "trash")
    await page.locator("#view [data-state=empty]").first.wait_for()
    await _shot(page, f"state-{name}-empty")
    mock.modes[SCREENS["usage"][0]] = (500, "internal")
    await open_screen(page, "usage")
    await page.locator("#view [data-state=error]").first.wait_for()
    await _shot(page, f"state-{name}-error")
    # The confirmation sheet (our dialog; Telegram's native popup is used when available).
    del mock.modes[SCREENS["history"][0]]
    await open_screen(page, "deleteall")
    await page.get_by_text("می\u200cدانم این کار قابل بازگشت نیست.").click()
    await page.locator("#view .btn.danger").click()
    await page.get_by_role("alertdialog").wait_for()
    await _shot(page, f"state-{name}-dialog")
    await page.get_by_role("alertdialog").get_by_role("button", name="انصراف").click()
    await page.context.close()


async def test_toast_and_fallback_screenshots(browser: Browser) -> None:
    mock = MockApi()
    page = await _page(browser, LIGHT, mock)
    await page.evaluate("import('./js/ui.js').then((m) => m.toast('تغییرات ذخیره شد.', 'good'))")
    await page.locator("#toasts .toast").wait_for()
    await _shot(page, "state-light-toast")
    await page.context.close()
    page = await _page(browser, LIGHT, MockApi(), init="CSS.supports = () => false;")
    await _shot(page, "state-light-fallback-dashboard")
    await page.context.close()


async def test_layout_fix_screenshots(browser: Browser) -> None:
    """The screens fixed after the Android recording, on a narrow (360 px) phone: image
    details with long values (top and at the usage table), the dashboard scrolled to its
    end above the tab bar, and history's card-shaped loading placeholders."""
    mock = MockApi()
    long_image_details(mock)
    page = await _page(browser, DARK, mock, width=360)
    await page.locator("#view .chart").wait_for()
    await page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    await _shot(page, "fix-dashboard-end")
    mock.modes[SCREENS["history"][0]] = "hang"
    await open_screen(page, "history")
    await page.locator("#view .skeleton.items").wait_for()
    await _shot(page, "fix-history-loading")
    del mock.modes[SCREENS["history"][0]]
    await mock._api(mock.hanging.pop(), "GET", "/images", "")
    await page.locator("#view .results .item").first.wait_for()
    await _shot(page, "fix-history-loaded")
    await page.locator("#view .results .item").first.click()
    await page.locator("#view .zoom-img").wait_for()
    await page.evaluate("document.querySelector('#view .card').scrollIntoView()")
    await _shot(page, "fix-image-text")
    await page.evaluate(
        "document.querySelector('#view .table-wrap').scrollIntoView({block: 'center'})"
    )
    await _shot(page, "fix-image-table")
    await page.context.close()
