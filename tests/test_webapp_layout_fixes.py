"""Mini App layout fixes from the Android Telegram recording (after the dashboard links).

1. Image details: nothing wider than the phone (the usage table scrolls inside its own
   region; long IBANs, tracking numbers and JSON wrap inside their card).
2. Dashboard: the page's end always clears the floating tab bar, whatever its real height,
   Telegram's safe areas, or the part of the WebView Telegram's sheet still covers.
3. History: card-shaped loading placeholders, and only the latest filters' answer is shown.
Chromium against the mocked API, like test_webapp_ui.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, async_playwright

from tests.webapp_support import MockApi, long_image_details, open_screen, ready, start

pytestmark = pytest.mark.asyncio

WIDTHS = (320, 360, 390, 768)

# Elements outside the viewport, and elements whose own content spills past their box
# (excluding the regions that scroll on purpose: the table wrapper and the zoomed image).
OVERFLOW = """() => {
  const vw = document.documentElement.clientWidth;
  const outside = [];
  const spill = [];
  for (const el of document.querySelectorAll('#view *')) {
    if (el.closest('.table-wrap, .zoom')) continue;
    const r = el.getBoundingClientRect();
    const name = el.tagName + '.' + el.className;
    if (r.width && (r.right > vw + 0.5 || r.left < -0.5)) outside.push(name);
    if (el.clientWidth && el.scrollWidth > el.clientWidth + 1
        && getComputedStyle(el).overflowX === 'visible') spill.push(name);
  }
  return {vw, page: document.documentElement.scrollWidth, outside, spill};
}"""

# Scroll to the end; the last block of the screen against the tab bar's top.
BOTTOM = """async () => {
  scrollTo(0, document.documentElement.scrollHeight);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const tabs = document.getElementById('tabs').getBoundingClientRect();
  const blocks = document.querySelectorAll('#view .screen-body > *');
  const tiles = document.querySelectorAll('#view .tiles > *');
  return {
    tabsTop: tabs.top, tabsBottom: tabs.bottom, innerHeight,
    last: blocks[blocks.length - 1].getBoundingClientRect().bottom,
    lastTile: tiles[tiles.length - 1].getBoundingClientRect().bottom,
  };
}"""


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Browser]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        try:
            yield b
        finally:
            await b.close()


async def new_page(browser: Browser, width: int, height: int = 800, telegram: bool = False) -> Page:
    context = await browser.new_context(viewport={"width": width, "height": height}, locale="fa-IR")
    if telegram:
        await context.add_init_script("window.TelegramWebviewProxy = { postEvent: () => {} };")
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors  # type: ignore[attr-defined]
    return page


async def no_loading(page: Page) -> None:
    await page.wait_for_function(
        "() => !document.querySelector('#view [data-state=loading], #view .media .spinner')",
        timeout=5000,
    )


# ------------------------------------------------------------------ 1. image details


@pytest.mark.parametrize("width", WIDTHS)
async def test_image_details_fit_the_viewport(browser: Browser, width: int) -> None:
    page = await new_page(browser, width)
    mock = MockApi()
    long_image_details(mock)
    await start(page, mock)
    await ready(page)
    await open_screen(page, "image")
    await no_loading(page)
    await page.locator("#view .zoom-img").wait_for()
    m = await page.evaluate(OVERFLOW)
    assert m["page"] == m["vw"] == width  # no sideways panning
    assert m["outside"] == []
    assert m["spill"] == []
    assert await page.evaluate("document.documentElement.dir") == "rtl"
    # The long values are all there (wrapped, not cut).
    text = await page.locator("#view").inner_text()
    assert "averylongpathsegmentwithoutanybreaks" in text  # digits are masked
    assert page.errors == []  # type: ignore[attr-defined]
    await page.context.close()


async def test_usage_table_scrolls_inside_its_region(browser: Browser) -> None:
    page = await new_page(browser, 320)
    mock = MockApi()
    long_image_details(mock)
    await start(page, mock)
    await ready(page)
    await open_screen(page, "image")
    await no_loading(page)
    wrap = page.locator("#view .card .table-wrap")
    assert await wrap.get_attribute("role") == "region"
    assert await wrap.get_attribute("tabindex") == "0"  # reachable by keyboard to scroll
    assert await wrap.locator("tbody tr").count() == 2
    box = await wrap.evaluate(
        "(w) => ({sw: w.scrollWidth, cw: w.clientWidth, ox: getComputedStyle(w).overflowX,"
        " card: w.closest('.card').getBoundingClientRect().right,"
        " right: w.getBoundingClientRect().right})"
    )
    assert box["ox"] == "auto"
    assert box["sw"] > box["cw"]  # wider than the phone: it scrolls inside, not the page
    assert box["right"] <= box["card"]
    assert await page.evaluate("document.documentElement.scrollWidth") == 320
    await page.context.close()


async def test_page_never_pans_sideways(browser: Browser) -> None:
    # The guard: even an element wider than the screen cannot pan the page, and the top bar
    # stays sticky (clip, unlike hidden, makes no scroll container).
    page = await new_page(browser, 360)
    await start(page, MockApi())
    await ready(page)
    assert await page.evaluate("getComputedStyle(document.body).overflowX") == "clip"
    await page.evaluate(
        "document.querySelector('#view .screen-body').append(Object.assign("
        "document.createElement('div'), {textContent: 'x'})); "
        "document.querySelector('#view .screen-body').lastChild.style.width = '900px'"
    )
    await page.mouse.wheel(-400, 0)
    assert await page.evaluate("scrollX") == 0
    assert (
        await page.evaluate("getComputedStyle(document.querySelector('.topbar')).position")
        == "sticky"
    )
    await page.context.close()


# ------------------------------------------------------------------ 2. dashboard and tab bar


async def dashboard_loaded(page: Page) -> None:
    await start(page, MockApi())
    await ready(page)
    await page.locator("#view .tiles .stat").first.wait_for()
    await page.locator("#view .chart").wait_for()


def clears(m: dict[str, Any]) -> None:
    assert m["last"] <= m["tabsTop"] - 8, m  # the page's last block ends above the bar
    assert m["lastTile"] <= m["tabsTop"] - 8, m
    assert m["tabsBottom"] <= m["innerHeight"], m


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("height", [568, 800])
async def test_dashboard_end_clears_the_tab_bar(browser: Browser, width: int, height: int) -> None:
    page = await new_page(browser, width, height)
    await dashboard_loaded(page)
    clears(await page.evaluate(BOTTOM))
    # With the charts gone the last tile is the end of the page, and it clears the bar too.
    await page.evaluate("document.querySelector('#view .charts').remove()")
    clears(await page.evaluate(BOTTOM))
    await page.context.close()


async def test_padding_follows_the_real_tab_bar_height(browser: Browser) -> None:
    # A taller bar (large system font, Android text zoom) moves the page's end with it; the
    # old fixed 104 px padding let the last card slide under it.
    page = await new_page(browser, 360, 700)
    await dashboard_loaded(page)
    await page.evaluate(
        "document.querySelectorAll('#tabs button').forEach((b) => { b.style.minHeight = '110px'; })"
    )
    await page.wait_for_function(
        "() => getComputedStyle(document.documentElement)"
        ".getPropertyValue('--tabs-h').trim() !== '68px'"
    )
    m = await page.evaluate(BOTTOM)
    assert m["tabsBottom"] - m["tabsTop"] > 110
    clears(m)
    await page.context.close()


async def test_telegram_safe_areas_lift_bar_and_page_end(browser: Browser) -> None:
    page = await new_page(browser, 360, 700, telegram=True)
    await dashboard_loaded(page)
    before = await page.evaluate(BOTTOM)
    await page.evaluate(
        "Telegram.WebView.receiveEvent('safe_area_changed',"
        " {top: 24, bottom: 48, left: 0, right: 0});"
        "Telegram.WebView.receiveEvent('content_safe_area_changed',"
        " {top: 56, bottom: 0, left: 0, right: 0});"
    )
    m = await page.evaluate(BOTTOM)
    assert m["tabsTop"] == before["tabsTop"] - 48
    clears(m)
    await page.context.close()


async def test_telegram_viewport_covering_the_bottom(browser: Browser) -> None:
    # Telegram's sheet covers the WebView's last 140 px: the bar and the page's end move
    # above it (Telegram's advice: pin to the stable viewport height).
    page = await new_page(browser, 360, 700, telegram=True)
    await dashboard_loaded(page)
    await page.evaluate(
        "Telegram.WebView.receiveEvent('viewport_changed',"
        " {height: 560, is_expanded: false, is_state_stable: true})"
    )
    m = await page.evaluate(BOTTOM)
    assert m["tabsBottom"] <= 560 - 12 + 0.5
    assert m["last"] <= m["tabsTop"] - 8
    # Mid-animation heights are ignored; expanding to full height puts the bar back.
    await page.evaluate(
        "Telegram.WebView.receiveEvent('viewport_changed',"
        " {height: 300, is_expanded: false, is_state_stable: false})"
    )
    assert (await page.evaluate(BOTTOM))["tabsBottom"] <= 548.5
    await page.evaluate(
        "Telegram.WebView.receiveEvent('viewport_changed',"
        " {height: 700, is_expanded: true, is_state_stable: true})"
    )
    m = await page.evaluate(BOTTOM)
    assert m["tabsBottom"] == 700 - 12
    clears(m)
    # Nonsense values never push the bar off screen (at most half the height).
    await page.evaluate(
        "Telegram.WebView.receiveEvent('viewport_changed', {height: 1, is_state_stable: true});"
        "Telegram.WebView.receiveEvent('viewport_changed', {height: 'x', is_state_stable: true})"
    )
    m = await page.evaluate(BOTTOM)
    assert m["tabsTop"] >= 0
    clears(m)
    await page.context.close()


async def test_dashboard_links_still_work_after_layout_fixes(browser: Browser) -> None:
    page = await new_page(browser, 360)
    await dashboard_loaded(page)
    await page.mouse.wheel(0, 2000)
    card = page.locator("#view button.stat-link", has_text="فضای مصرف\u200cشده")
    await card.click()
    await page.wait_for_selector("#view[data-screen=settings]")
    await page.keyboard.press("Escape")
    await page.wait_for_selector("#view[data-screen=dashboard]")
    await page.context.close()


# ------------------------------------------------------------------ 3. history states


@pytest.mark.parametrize("width", [320, 360, 390])
async def test_history_skeleton_matches_the_cards(browser: Browser, width: int) -> None:
    page = await new_page(browser, width)
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes["/images"] = "hang"
    await page.click("#tabs button[data-tab=history]")
    rows = page.locator("#view .results .skeleton.items > div")
    await rows.first.wait_for()
    assert await rows.count() == 3  # about one screen, not a column of blank bars
    sk = await page.evaluate(
        "() => [...document.querySelectorAll('#view .skeleton > div')]"
        ".map((d) => d.getBoundingClientRect())"
        ".map((r) => ({top: r.top, h: r.height}))"
    )
    del mock.modes["/images"]
    await mock._api(mock.hanging.pop(), "GET", "/images", "")
    await page.locator("#view .results .item").first.wait_for()
    card = await page.locator("#view .results .item").first.evaluate(
        "(e) => { const r = e.getBoundingClientRect(); return {top: r.top, h: r.height}; }"
    )
    assert abs(card["top"] - sk[0]["top"]) < 1  # the first card lands where its placeholder was
    assert abs(card["h"] - sk[0]["h"]) <= 12
    assert await page.locator("#view [data-state=loading]").count() == 0
    await page.context.close()


async def test_history_shows_only_the_latest_filters(browser: Browser) -> None:
    page = await new_page(browser, 360)
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await open_screen(page, "history")
    await page.locator("#view .results .item").first.wait_for()
    mock.modes["/images"] = "hang"
    await page.select_option("#view select[aria-label=دسته]", index=1)  # answer A: held back
    await page.select_option("#view select[aria-label='وضعیت بازبینی']", "reviewed")  # answer B
    for _ in range(50):
        if len(mock.hanging) == 2:
            break
        await page.wait_for_timeout(50)
    assert len(mock.hanging) == 2
    first, second = mock.hanging
    mock.hanging.clear()
    del mock.modes["/images"]
    await MockApi._json(second, 200, {"items": [], "next_cursor": None})  # B: nothing found
    await page.locator("#view [data-state=empty]").wait_for()
    await MockApi._json(first, 200, mock.data["/images"])  # A arrives late
    await page.wait_for_timeout(300)
    assert await page.locator("#view [data-state=empty]").count() == 1  # B still shown
    assert await page.locator("#view .results .item").count() == 0
    assert await page.locator("#view [data-state=loading]").count() == 0
    await page.context.close()


async def test_history_loading_error_retry_success(browser: Browser) -> None:
    page = await new_page(browser, 360)
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    mock.modes["/images"] = (503, "busy")
    await page.click("#tabs button[data-tab=history]")
    await page.locator("#view [data-state=error]").wait_for()
    assert await page.locator("#view [data-state=loading]").count() == 0
    del mock.modes["/images"]
    await page.locator("#view [data-state=error] button").click()
    await page.locator("#view .results .item").first.wait_for()
    assert await page.locator("#view [data-state=error], #view [data-state=loading]").count() == 0
    # Empty after filtering, then back to results when the filter is cleared.
    mock.modes["/images"] = "empty"
    await page.select_option("#view select[aria-label='وضعیت بازبینی']", "reviewed")
    await page.locator("#view [data-state=empty]").wait_for()
    del mock.modes["/images"]
    await page.select_option("#view select[aria-label='وضعیت بازبینی']", "")
    await page.locator("#view .results .item").first.wait_for()
    assert await page.locator("#view [data-state=empty], #view [data-state=loading]").count() == 0
    await page.context.close()


async def test_section_keeps_only_the_latest_load(browser: Browser) -> None:
    # Dashboard chart: a quick mode switch is not overwritten by the slower first answer.
    page = await new_page(browser, 360)
    mock = MockApi()
    await start(page, mock)
    await ready(page)
    await page.locator("#view .chart").wait_for()
    mock.modes["/usage"] = "hang"
    await page.get_by_role("tab", name="ماهانه (12 ماه)").click()
    await page.locator("#view .charts [data-state=loading]").wait_for()
    held = mock.hanging.pop()
    # A second load of the same section fails fast; then the first answer arrives late.
    await page.evaluate(
        "import('./js/ui.js').then((m) => m.section(document.querySelector('#view .charts'),"
        " () => Promise.reject(new Error('x')), () => null))"
    )
    await page.locator("#view .charts [data-state=error]").wait_for()
    await MockApi._json(held, 200, mock.data["/usage"])
    await page.wait_for_timeout(300)
    assert await page.locator("#view .charts [data-state=error]").count() == 1
    await page.context.close()
