"""Dashboard cards open their related screens (Mini App UI fix, after P15 step 5).

Each card with a matching screen is one native button that navigates through the shell's
screen stack (no reload), carrying the dashboard's 30-day window where the target filters by
date. Back (top-bar button, Escape, Telegram's BackButton) returns to the dashboard. Cards
without a destination stay plain. Chromium against the mocked API, like test_webapp_ui.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Locator, Page, async_playwright

from tests.webapp_support import MockApi, ready, start

pytestmark = pytest.mark.asyncio

# The dashboard's window: the API's `range=30d` preset (UTC today and the 29 days before).
FROM = (datetime.now(UTC) - timedelta(days=29)).strftime("%Y-%m-%d")

# card label -> (screen, API path the screen loads, query parameters expected on that call)
LINKS: dict[str, tuple[str, str, dict[str, str]]] = {
    "تصویرهای ارسالی": ("history", "/api/v1/images", {"from": FROM}),
    "خطای فنی": ("queue", "/api/v1/jobs", {"state": "failed"}),
    "رسیدها": ("records", "/api/v1/records", {"kind": "receipt", "from": FROM}),
    "تراکنش\u200cها": ("records", "/api/v1/records", {"kind": "transaction", "from": FROM}),
    "کارت\u200cها": ("records", "/api/v1/records", {"kind": "card", "from": FROM}),
    "حساب\u200cها و شباها": ("records", "/api/v1/records", {"kind": "account", "from": FROM}),
    "نیازمند بازبینی": ("review", "/api/v1/review-queue", {}),
    "توکن ورودی / خروجی": ("usage", "/api/v1/usage", {}),
    "کل توکن\u200cها": ("usage", "/api/v1/usage", {}),
    "هزینهٔ برآوردی": ("usage", "/api/v1/usage", {}),
    "فضای مصرف\u200cشده": ("settings", "/api/v1/me/storage", {}),
}
PLAIN = ("پردازش موفق", "کیفیت پایین یا ناخوانا", "میانگین زمان پردازش")


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Browser]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        try:
            yield b
        finally:
            await b.close()


async def new_page(browser: Browser, width: int = 390, telegram: bool = False) -> Page:
    context = await browser.new_context(viewport={"width": width, "height": 844}, locale="fa-IR")
    if telegram:  # a Telegram client: events go through the proxy and are recorded
        await context.add_init_script(
            "window.__tg = []; window.TelegramWebviewProxy ="
            " { postEvent: (t, d) => window.__tg.push([t, d ? JSON.parse(d) : null]) };"
        )
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors  # type: ignore[attr-defined]
    return page


@pytest_asyncio.fixture
async def page(browser: Browser) -> AsyncIterator[Page]:
    p = await new_page(browser)
    try:
        yield p
    finally:
        await p.context.close()


async def dashboard(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await page.locator("#view .stat").first.wait_for()


def card(page: Page, label: str) -> Locator:
    return (
        page.locator("#view .tiles .stat")
        .filter(has=page.locator(".stat-label", has_text=label))
        .first
    )


def label_is(label: str) -> str:
    return f"#view .tiles .stat:has(.stat-label:text-is('{label}'))"


async def back_to_dashboard(page: Page) -> None:
    await page.wait_for_selector("#view[data-screen=dashboard]")
    await page.locator("#view .tiles .stat").first.wait_for()


@pytest.mark.parametrize("label", list(LINKS))
async def test_card_opens_its_screen_and_back_returns(page: Page, label: str) -> None:
    screen, path, query = LINKS[label]
    calls: list[str] = []
    page.on("request", lambda r: calls.append(r.url))
    await dashboard(page)
    navigations: list[str] = []
    page.on("framenavigated", lambda f: navigations.append(f.url))
    target = page.locator(label_is(label))
    assert await target.evaluate("e => e.tagName") == "BUTTON"
    await target.click()
    await page.wait_for_selector(f"#view[data-screen={screen}]")
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=loading]')", timeout=5000
    )
    hits = [urlparse(u) for u in calls if urlparse(u).path == path]
    assert hits, f"{screen} did not load {path}"
    got = {k: v[0] for k, v in parse_qs(hits[-1].query).items()}
    assert {k: got.get(k) for k in query} == query
    # The tab bar keeps the dashboard as the root; the screen offers a way back.
    current = page.locator("#tabs button[aria-current=page]")
    assert await current.get_attribute("data-tab") == "dashboard"
    await page.click(".topbar button[aria-label=بازگشت]")
    await back_to_dashboard(page)
    assert navigations == []  # same document throughout: no reload
    assert page.errors == []  # type: ignore[attr-defined]


async def test_filters_show_in_target_controls(page: Page) -> None:
    await dashboard(page)
    await page.locator(label_is("تصویرهای ارسالی")).click()
    await page.wait_for_selector("#view[data-screen=history]")
    assert await page.locator("#view input[type=date]").first.input_value() == FROM
    await page.click(".topbar button[aria-label=بازگشت]")
    await back_to_dashboard(page)
    await page.locator(label_is("کارت\u200cها")).click()
    await page.wait_for_selector("#view[data-screen=records]")
    selected = page.locator("#view .segmented [aria-selected=true]")
    assert await selected.inner_text() == "کارت\u200cها"


async def test_repeated_clicks_start_fresh_each_time(page: Page) -> None:
    await dashboard(page)
    for _ in range(3):
        await page.locator(label_is("رسیدها")).click()
        await page.wait_for_selector("#view[data-screen=records]")
        selected = page.locator("#view .segmented [aria-selected=true]")
        assert await selected.inner_text() == "رسیدها"
        # Change the filter inside the screen; the next card click must not inherit it.
        await page.locator("#view .segmented button", has_text="تراکنش\u200cها").click()
        await page.wait_for_selector("#view .segmented [aria-selected=true]:text('تراکنش\u200cها')")
        await page.keyboard.press("Escape")
        await back_to_dashboard(page)
    # A fast double tap opens the screen once: the first tap replaces the card.
    await page.locator(label_is("نیازمند بازبینی")).dblclick()
    await page.wait_for_selector("#view[data-screen=review]")
    await page.click(".topbar button[aria-label=بازگشت]")
    await back_to_dashboard(page)


async def test_plain_cards_do_not_navigate(page: Page) -> None:
    await dashboard(page)
    links = await page.locator("#view .tiles button.stat-link").count()
    assert links == len(LINKS)
    for label in PLAIN:
        target = page.locator(label_is(label))
        assert await target.evaluate("e => e.tagName") == "DIV"
        assert await target.get_attribute("role") is None
        assert await target.get_attribute("tabindex") is None
        await target.click()
        assert await page.get_attribute("#view", "data-screen") == "dashboard"


async def test_keyboard_enter_and_space(page: Page) -> None:
    await dashboard(page)
    await page.locator(label_is("هزینهٔ برآوردی")).focus()
    await page.keyboard.press("Enter")
    await page.wait_for_selector("#view[data-screen=usage]")
    await page.keyboard.press("Escape")
    await back_to_dashboard(page)
    await page.locator(label_is("فضای مصرف\u200cشده")).focus()
    await page.keyboard.press("Space")
    await page.wait_for_selector("#view[data-screen=settings]")


async def test_accessible_names_and_no_nested_controls(page: Page) -> None:
    await dashboard(page)
    for label in LINKS:
        target = page.locator(label_is(label))
        name = await target.get_attribute("aria-label")
        assert name is not None
        assert name.startswith(label)
        assert await target.locator("button, a, input, select, [tabindex]").count() == 0
        assert await target.locator(".stat-go").get_attribute("aria-hidden") == "true"
    # Focus is visible on the glass card.
    first = page.locator("#view .tiles button.stat-link").first
    await first.focus()
    await page.keyboard.press("Shift+Tab")
    await page.keyboard.press("Tab")
    outline = await first.evaluate("e => getComputedStyle(e).outlineStyle")
    assert outline == "solid"


async def test_telegram_back_button(browser: Browser) -> None:
    page = await new_page(browser, telegram=True)
    try:
        await dashboard(page)
        await page.locator(label_is("رسیدها")).click()
        await page.wait_for_selector("#view[data-screen=records]")
        # Inside Telegram the native BackButton is used, not the in-page one.
        assert await page.locator(".topbar button[aria-label=بازگشت]").count() == 0
        events = await page.evaluate("window.__tg")
        backs = [d for t, d in events if t == "web_app_setup_back_button"]
        assert backs
        assert backs[-1] == {"is_visible": True}
        await page.evaluate("window.Telegram.WebView.receiveEvent('back_button_pressed')")
        await back_to_dashboard(page)
        events = await page.evaluate("window.__tg")
        backs = [d for t, d in events if t == "web_app_setup_back_button"]
        assert backs[-1] == {"is_visible": False}
    finally:
        await page.context.close()


async def test_scrolling_over_cards_does_not_navigate(page: Page) -> None:
    await page.set_viewport_size({"width": 390, "height": 560})
    await dashboard(page)
    box = await card(page, "رسیدها").bounding_box()
    assert box is not None
    await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await page.mouse.wheel(0, 400)
    await page.wait_for_function("() => window.scrollY > 0")
    assert await page.get_attribute("#view", "data-screen") == "dashboard"
    # Scroll position is restored on the way back.
    y = await page.evaluate("scrollY")
    await page.locator(label_is("حساب\u200cها و شباها")).click()
    await page.wait_for_selector("#view[data-screen=records]")
    await page.click(".topbar button[aria-label=بازگشت]")
    await back_to_dashboard(page)
    # Restored once the dashboard's data has loaded and the page is tall enough again.
    await page.wait_for_function("y => Math.abs(window.scrollY - y) <= 2", arg=y, timeout=3000)
    # The tab bar and the chart controls still work.
    await page.click("#tabs button[data-tab=history]")
    await page.wait_for_selector("#view[data-screen=history]")


@pytest.mark.parametrize("width", [320, 360, 390])
async def test_rtl_and_narrow_layout(browser: Browser, width: int) -> None:
    page = await new_page(browser, width=width)
    try:
        await dashboard(page)
        assert await page.evaluate("document.documentElement.dir") == "rtl"
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        sizes = await page.evaluate(
            "[...document.querySelectorAll('#view .tiles .stat')].map(e => {"
            " const r = e.getBoundingClientRect(); return [r.left, r.right, r.height]; })"
        )
        for left, right, height in sizes:
            assert left >= 0
            assert right <= width
            assert height >= 44
        # Links and plain stats share one size: the change adds no layout of its own.
        link = await page.evaluate(
            "(() => { const e = document.querySelector('#view .tiles button.stat-link');"
            " const s = getComputedStyle(e); return [s.minHeight, s.paddingTop, s.borderRadius,"
            " s.backgroundColor]; })()"
        )
        plain = await page.evaluate(
            "(() => { const e = document.querySelector('#view .tiles div.stat');"
            " const s = getComputedStyle(e); return [s.minHeight, s.paddingTop, s.borderRadius,"
            " s.backgroundColor]; })()"
        )
        assert link == plain
        # The chevron sits on the inline end (left in RTL), clear of the label.
        go = await page.evaluate(
            "(() => { const c = document.querySelector('#view .tiles button.stat-link');"
            " const g = c.querySelector('.stat-go').getBoundingClientRect();"
            " const r = c.getBoundingClientRect();"
            " return [g.left - r.left, r.right - g.right]; })()"
        )
        assert go[0] < go[1]
    finally:
        await page.context.close()
