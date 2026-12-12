"""Mini App UI tests (P13, Plan §12) in Chromium against a mocked API.

Every screen in its loading, empty and error states; boot and request failures (offline,
timeout, expired session, missing launch data, one re-login on 401); RTL; both themes;
Telegram safe areas; the solid fallback without backdrop-filter; reduced motion;
accessibility (names, alternatives, 44 px targets, contrast); masking, CSP, storage and
same-origin checks. Static checks of the files live in ``test_webapp_static``.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, async_playwright

from tests.webapp_support import (
    DARK,
    LIGHT,
    ORIGIN,
    SCREENS,
    MockApi,
    launch_url,
    open_screen,
    ready,
    start,
)

pytestmark = pytest.mark.asyncio
CARD = "6037991234567893"


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Browser]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        try:
            yield b
        finally:
            await b.close()


@pytest_asyncio.fixture
async def page(browser: Browser) -> AsyncIterator[Page]:
    context = await browser.new_context(viewport={"width": 390, "height": 844}, locale="fa-IR")
    p = await context.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    p.errors = errors  # type: ignore[attr-defined]
    try:
        yield p
    finally:
        await context.close()


def page_errors(page: Page) -> list[str]:
    # Failed requests that the test provoked on purpose are logged by Chromium as errors.
    return [e for e in page.errors if "Failed to load resource" not in e]  # type: ignore[attr-defined]


async def text(page: Page) -> str:
    return str(await page.inner_text("#view"))


# ------------------------------------------------------------------ every screen, every state


@pytest.mark.parametrize("screen", sorted(SCREENS))
async def test_screen_loads_with_data(page: Page, screen: str) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await open_screen(page, screen)
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=loading]')", timeout=5000
    )
    assert await page.locator("#view [data-state=error]").count() == 0
    assert page_errors(page) == []
    assert mock.foreign == []


@pytest.mark.parametrize("screen", sorted(SCREENS))
async def test_screen_loading_state(page: Page, screen: str) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes[SCREENS[screen][0]] = "hang"
    await open_screen(page, screen)
    loading = page.locator("#view [data-state=loading]").first
    await loading.wait_for()
    assert await loading.get_attribute("role") == "status"


@pytest.mark.parametrize("screen", sorted(SCREENS))
async def test_screen_error_state_and_retry(page: Page, screen: str) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    endpoint = SCREENS[screen][0]
    mock.modes[endpoint] = (500, "internal")
    await open_screen(page, screen)
    error = page.locator("#view [data-state=error]").first
    await error.wait_for()
    assert await error.get_attribute("role") == "alert"
    assert "خطای داخلی رخ داد." in await error.inner_text()
    del mock.modes[endpoint]
    await error.locator("button").click()
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=error], #view [data-state=loading]')",
        timeout=5000,
    )


@pytest.mark.parametrize("screen", sorted(s for s, (_, e) in SCREENS.items() if e))
async def test_screen_empty_state(page: Page, screen: str) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes[SCREENS[screen][0]] = "empty"
    await open_screen(page, screen)
    await page.locator("#view [data-state=empty]").first.wait_for()
    assert await page.locator("#view [data-state=error]").count() == 0


async def test_image_audit_empty(page: Page) -> None:
    mock = MockApi()
    mock.modes["/images/{id}/audit"] = "empty"
    await start(page, mock)
    await ready(page)
    await open_screen(page, "image")
    await page.get_by_text("تغییری ثبت نشده است.").wait_for()


# ------------------------------------------------------------------ boot and request failures


async def test_no_launch_data(page: Page) -> None:
    mock = MockApi()
    await start(page, mock, launch_url(""))
    await page.get_by_text("این برنامه باید از داخل تلگرام باز شود.").wait_for()
    assert mock.count("POST", "/session") == 0
    assert await page.locator("#tabs").is_hidden()


async def test_expired_launch_data(page: Page) -> None:
    mock = MockApi(session=(401, "expired"))
    await start(page, mock)
    await page.get_by_text("اعتبار ورود تمام شده است").wait_for()
    assert await page.locator("#view [data-state=error] button").count() == 0  # no retry loop


async def test_not_allowed_user(page: Page) -> None:
    mock = MockApi(session=(403, "not_allowed"))
    await start(page, mock)
    await page.get_by_text("شما اجازهٔ استفاده از این برنامه را ندارید.").wait_for()


async def test_server_error_at_boot_offers_retry(page: Page) -> None:
    mock = MockApi(session=(503, "busy"))
    await start(page, mock)
    button = page.locator("#view [data-state=error] button")
    await button.wait_for()
    mock.session = None
    await button.click()
    await ready(page)
    assert await page.locator("#tabs").is_visible()


async def test_expired_session_relogs_once(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)

    def images(_method: str, token: str) -> tuple[int, Any]:
        if token == "t-1":
            return 401, {"error": "unauthenticated"}
        return 200, mock.data["/images"]

    mock.modes["/images"] = images
    await open_screen(page, "history")
    await page.locator("#view .list .item").first.wait_for()
    assert mock.tokens_issued == 2
    assert [t for m, p, t in mock.calls if p == "/images"] == ["t-1", "t-2"]


async def test_session_lost_for_good(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes["/images"] = (401, "unauthenticated")
    mock.session = (401, "expired")
    await open_screen(page, "history")
    await page.get_by_text("اعتبار ورود تمام شده است").wait_for()
    assert mock.count("GET", "/images") == 1  # one attempt, one failed re-login, no loop


async def test_offline(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await page.context.set_offline(True)
    mock.modes["/images"] = "abort"  # routing still answers while offline: fail like the network
    await open_screen(page, "history")
    await page.get_by_text("اتصال به اینترنت برقرار نیست.").wait_for()
    await page.context.set_offline(False)
    del mock.modes["/images"]
    await page.locator("#view [data-state=error] button").click()
    await page.locator("#view .list .item").first.wait_for()


async def test_timeout(page: Page) -> None:
    mock = MockApi()
    await page.clock.install()
    await start(page, mock)
    await ready(page)
    mock.modes["/images"] = "hang"
    await open_screen(page, "history")
    await page.locator("#view [data-state=loading]").wait_for()
    await page.clock.run_for(21_000)
    await page.get_by_text("پاسخ سرور طول کشید.").wait_for()


async def test_rate_limited_message(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes["/jobs"] = (429, "rate_limited")
    await open_screen(page, "queue")
    await page.get_by_text("تعداد درخواست").first.wait_for()


async def test_failed_action_shows_toast_and_keeps_screen(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await open_screen(page, "image")
    mock.modes["/images/{id}/marks"] = (409, "conflict")
    await page.get_by_role("button", name="علامت بررسی\u200cشده").click()
    await page.locator("#toasts .toast").get_by_text("تغییر کرده").wait_for()
    assert await page.locator("#view[data-screen=image]").count() == 1


# ------------------------------------------------------------------ direction, themes, safe areas


async def test_rtl_and_persian(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    assert await page.get_attribute("html", "dir") == "rtl"
    assert await page.get_attribute("html", "lang") == "fa"
    first = await page.locator("#tabs button[data-tab=dashboard]").bounding_box()
    last = await page.locator("#tabs button[data-tab=more]").bounding_box()
    assert first is not None
    assert last is not None
    assert first["x"] > last["x"]  # the first tab is on the right
    family = await page.evaluate("getComputedStyle(document.body).fontFamily")
    assert family.startswith("Vazirmatn")
    assert await page.evaluate("document.fonts.check('16px Vazirmatn', 'سلام')")


@pytest.mark.parametrize(("theme", "expected"), [(LIGHT, "light"), (DARK, "dark")])
async def test_theme_follows_telegram(page: Page, theme: dict[str, str], expected: str) -> None:
    await start(page, MockApi(), launch_url(theme=theme))
    await ready(page)
    assert await page.get_attribute("html", "data-theme") == expected
    accent = await page.evaluate(
        "getComputedStyle(document.documentElement).getPropertyValue('--tg-accent').trim()"
    )
    assert accent == theme["button_color"]


async def test_theme_change_event(page: Page) -> None:
    await start(page, MockApi(), launch_url(theme=LIGHT))
    await ready(page)
    await page.evaluate(
        "p => window.Telegram.WebView.receiveEvent('theme_changed', {theme_params: p})", DARK
    )
    assert await page.get_attribute("html", "data-theme") == "dark"


async def test_without_theme_uses_system_preference(page: Page) -> None:
    await page.emulate_media(color_scheme="dark")
    await start(page, MockApi(), launch_url())
    await ready(page)
    assert await page.get_attribute("html", "data-theme") == "dark"


async def test_safe_areas(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    before = await page.evaluate(
        "parseFloat(getComputedStyle(document.getElementById('app')).paddingTop)"
    )
    await page.evaluate(
        "() => { const w = window.Telegram.WebView;"
        " w.receiveEvent('safe_area_changed', {top: 40, bottom: 30, left: 0, right: 12});"
        " w.receiveEvent('content_safe_area_changed', {top: 20, bottom: 0, left: 0, right: 0}); }"
    )
    app = await page.evaluate(
        "(() => { const s = getComputedStyle(document.getElementById('app'));"
        " return [parseFloat(s.paddingTop), parseFloat(s.paddingRight)]; })()"
    )
    assert app[0] == before + 60
    assert app[1] >= 24
    tabs = await page.evaluate(
        "parseFloat(getComputedStyle(document.getElementById('tabs')).bottom)"
    )
    assert tabs >= 38


async def test_fallback_without_backdrop_filter(page: Page) -> None:
    await page.add_init_script("CSS.supports = () => false;")
    await start(page, MockApi())
    await ready(page)
    assert await page.evaluate("document.documentElement.classList.contains('no-blur')")
    style = await page.evaluate(
        "[...document.querySelectorAll('.glass')].map((el) => {"
        " const s = getComputedStyle(el); return [s.backdropFilter, s.backgroundColor]; })"
    )
    assert len(style) > 5
    assert {b for b, _ in style} == {"none"}
    assert all(c.startswith("rgb(") for _, c in style), style  # opaque tier colours
    assert "rgb(255, 255, 255)" in {c for _, c in style}


async def test_glass_blur_on_capable_devices(page: Page) -> None:
    """Every glass surface blurs what is behind it (owner requirement, MINIAPP_DESIGN.md),
    in three tiers; the scene itself never blurs or animates."""
    await page.add_init_script(
        "Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});"
    )
    await start(page, MockApi())
    await ready(page)
    await page.locator("#view .stat").first.wait_for()
    assert not await page.evaluate("document.documentElement.classList.contains('no-blur')")
    glass = await page.evaluate(
        "[...document.querySelectorAll('.glass, .topbar')].map((el) => {"
        " const s = getComputedStyle(el); return [el.id || el.className, s.backdropFilter]; })"
    )
    assert len(glass) > 5
    assert all("blur(" in b for _, b in glass), glass
    radii = await page.evaluate(
        "['#tabs', '.topbar', '.stat'].map((q) => getComputedStyle(document.querySelector(q))"
        ".backdropFilter)"
    )
    assert radii == ["blur(30px) saturate(1.65)", "blur(22px) saturate(1.65)",
                     "blur(16px) saturate(1.65)"]  # fmt: skip
    scene = await page.evaluate(
        "(() => { const s = getComputedStyle(document.querySelector('.scene'));"
        " return [s.position, s.backdropFilter, s.animationName, s.filter]; })()"
    )
    assert scene == ["fixed", "none", "none", "none"]


async def test_reduced_motion(page: Page) -> None:
    await page.emulate_media(reduced_motion="reduce")
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes["/images"] = "hang"
    await open_screen(page, "history")
    await page.locator("#view .skeleton > div").first.wait_for()
    duration = await page.evaluate(
        "getComputedStyle(document.querySelector('.skeleton > div'), '::after').animationDuration"
    )
    assert duration in ("1e-05s", "0.00001s")  # the skeleton's light sweep stops
    await page.click("#tabs button[data-tab=dashboard]")
    mock.modes["/dashboard"] = "hang"
    await page.click("#tabs button[data-tab=history]")
    await page.click("#tabs button[data-tab=dashboard]")
    await page.locator("#view .spinner").first.wait_for()
    duration = await page.evaluate(
        "getComputedStyle(document.querySelector('.spinner')).animationDuration"
    )
    assert duration in ("1e-05s", "0.00001s")


# ------------------------------------------------------------------ accessibility

A11Y = (Path(__file__).parent / "support" / "a11y.js").read_text(encoding="utf-8").split("\n", 1)[1]


@pytest.mark.parametrize("screen", sorted([*SCREENS, "more", "deleteall"]))
async def test_accessibility(page: Page, screen: str) -> None:
    await start(page, MockApi())
    await ready(page)
    await open_screen(page, screen)
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=loading]')", timeout=5000
    )
    assert await page.evaluate(A11Y) == []


async def test_focus_moves_to_screen_title(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await open_screen(page, "trash")
    assert await page.evaluate("document.activeElement.tagName") == "H1"


async def test_dialog_fallback_is_accessible(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await open_screen(page, "trash")
    await page.get_by_role("button", name="حذف دائمی").first.click()
    dialog = page.get_by_role("alertdialog")
    await dialog.wait_for()
    assert await dialog.get_attribute("aria-modal") == "true"
    assert await page.evaluate("document.activeElement.textContent") == "حذف دائمی"
    await dialog.get_by_role("button", name="انصراف").click()
    assert await page.locator("#modal-root").is_hidden()


# ------------------------------------------------------------------ privacy and security


async def test_identifiers_masked_by_default(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await open_screen(page, "records")
    await page.locator("#view .list .item").first.wait_for()
    shown = await text(page)
    assert CARD not in shown
    assert "7893" in shown
    await page.get_by_role("button", name="نمایش کامل شماره").first.click()
    assert CARD in await text(page)


async def test_extracted_text_masked_by_default(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await open_screen(page, "image")
    await page.locator("pre.raw").first.wait_for()
    assert CARD not in await text(page)
    assert "21125000" in await text(page)  # amounts are not identifiers
    await page.get_by_role("button", name="نمایش شماره\u200cهای کامل").first.click()
    assert CARD in await text(page)


async def test_stored_values_are_text_not_markup(page: Page) -> None:
    mock = MockApi()
    payload = '<img src=x onerror="window.pwned=1">'
    mock.data["/records/{id}"]["fields"][0]["value"] = payload
    mock.data["/records/{id}"]["fields"][0]["ai_value"] = payload
    mock.data["/images/{id}"]["section1"]["raw_text"] = payload
    await start(page, mock)
    await ready(page)
    await open_screen(page, "record")
    await page.get_by_text(payload).first.wait_for()
    await open_screen(page, "image")
    await page.locator("pre.raw").first.wait_for()
    assert await page.evaluate("window.pwned") is None
    assert await page.locator("img[src=x]").count() == 0


async def test_no_token_in_storage_url_or_cookies(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await open_screen(page, "history")
    state = await page.evaluate(
        "[localStorage.length, sessionStorage.length, document.cookie, location.href]"
    )
    assert state[:3] == [0, 0, ""]
    assert "t-1" not in state[3]
    assert all(t in ("", "t-1") for _, _, t in mock.calls)


async def test_csp_blocks_inline_script(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    blocked = await page.evaluate(
        "() => new Promise((resolve) => {"
        " document.addEventListener('securitypolicyviolation',"
        " (e) => resolve(e.violatedDirective));"
        " const s = document.createElement('script'); s.textContent = 'window.inline = 1';"
        " document.body.append(s); setTimeout(() => resolve(null), 1000); })"
    )
    assert blocked is not None
    assert blocked.startswith("script-src")
    assert await page.evaluate("window.inline") is None


async def test_only_same_origin_requests(page: Page) -> None:
    mock = MockApi()
    urls: list[str] = []
    page.on("request", lambda r: urls.append(r.url))
    await start(page, mock)
    await ready(page)
    for screen in ("history", "records", "image", "export", "settings", "help"):
        await open_screen(page, screen)
    assert urls
    assert all(u.startswith((ORIGIN + "/", "blob:" + ORIGIN)) for u in urls), urls
    assert mock.foreign == []


async def test_provider_name_not_rendered(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    for screen in ("help", "queue", "image", "usage"):
        await open_screen(page, screen)
        await page.wait_for_function("() => !document.querySelector('#view [data-state=loading]')")
        body = (await page.inner_text("body")).lower()
        assert "deepseek" not in body
        assert "deep seek" not in body


# ------------------------------------------------------------------ flows


async def test_delete_all_needs_two_confirmations(page: Page) -> None:
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await open_screen(page, "deleteall")
    button = page.locator("#view .btn.danger")
    assert await button.is_disabled()
    await page.get_by_text("می\u200cدانم این کار قابل بازگشت نیست.").click()
    await button.click()
    await page.get_by_role("alertdialog").get_by_role("button", name="انصراف").click()
    assert mock.count("POST", "/me/delete-all") == 0
    await button.click()
    await page.get_by_role("alertdialog").get_by_role("button", name="ادامه").click()
    await page.get_by_role("alertdialog").get_by_role("button", name="حذف همه").click()
    await page.locator("[data-state=signed-out]").wait_for()
    assert mock.count("POST", "/me/delete-all") == 1
    assert await page.locator("#tabs").is_hidden()


async def test_export_requires_acknowledgement_and_confirms_originals(page: Page) -> None:
    mock = MockApi()
    bodies: list[Any] = []

    def create(method: str, _token: str) -> tuple[int, Any]:
        if method == "POST":
            return 202, {"id": "e" * 32, "status": "queued"}
        return 200, mock.data["/exports"]

    mock.modes["/exports"] = create
    page.on("request", lambda r: bodies.append(r.post_data_json)
            if r.method == "POST" and r.url.endswith("/api/v1/exports") else None)  # fmt: skip
    await start(page, mock)
    await ready(page)
    await open_screen(page, "export")
    submit = page.get_by_role("button", name="ساخت فایل")
    await submit.click()
    await page.locator("#toasts .toast").first.wait_for()
    assert bodies == []
    await page.locator("#ex-ack").check()
    await page.locator("#ex-part-originals").check()
    assert await page.get_by_text("تصویر اصلی همراه با فراداده").is_visible()
    await submit.click()
    await page.get_by_role("alertdialog").get_by_role("button", name="ادامه").click()
    await page.wait_for_function("() => document.querySelector('#toasts .toast')")
    await page.wait_for_timeout(200)
    assert len(bodies) == 1
    body = bodies[0]
    assert body["acknowledge"] == "OUTSIDE_CONTROL"
    assert body["originals_confirm"] == "ORIGINALS_WITH_METADATA"
    assert body["full_numbers"] is False
    assert "records" in body["parts"]
    assert "originals" in body["parts"]


async def test_field_edit_sends_expected_version(page: Page) -> None:
    mock = MockApi()
    sent: list[Any] = []
    page.on("request", lambda r: sent.append(r.post_data_json) if r.method == "PATCH" else None)
    await start(page, mock)
    await ready(page)
    await open_screen(page, "record")
    await page.get_by_role("button", name="ویرایش").first.click()
    field = page.locator("form input.input")
    await field.fill("21125500")
    await page.get_by_role("button", name="ذخیره").click()
    await page.locator("#toasts .toast").first.wait_for()
    assert sent == [{"value": "21125500", "expected_version": 1}]


async def test_review_badge(page: Page) -> None:
    mock = MockApi()
    mock.data["/dashboard"]["needs_review"] = 3
    await start(page, mock)
    await ready(page)
    badge = page.locator("#review-badge")
    await badge.wait_for()
    assert await badge.inner_text() == "3"
