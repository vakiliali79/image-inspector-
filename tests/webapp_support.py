"""Shared helpers for the Mini App browser tests (P13).

The page is loaded from a fake origin; Playwright's request routing serves the real static
files (the same in-memory map and CSP as the API process) and a mocked ``/api/v1`` built
from synthetic responses captured from the real API (``tests/support/webapp_api.json``;
``test_webapp_e2e`` checks that their shape still matches the live API).
"""

import asyncio
import copy
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from PIL import Image
from playwright.async_api import Page, Route

from image_inspector.webapi.static import SHELL_CSP, StaticFile, load

ORIGIN = "https://mini.test"
DATA: dict[str, Any] = json.loads(
    (Path(__file__).parent / "support" / "webapp_api.json").read_text(encoding="utf-8")
)
FILES: dict[str, StaticFile] = load()
ID_RE = re.compile(r"/[0-9a-f]{32}")
LIGHT = {"bg_color": "#ffffff", "text_color": "#000000", "button_color": "#2481cc"}
DARK = {"bg_color": "#17212b", "text_color": "#f5f5f5", "button_color": "#5288c1"}
# Screens: (name, how to open, main endpoint, has an empty state).
MORE_ORDER = ("queue", "usage", "export", "settings", "trash", "help", "deleteall")
SCREENS: dict[str, tuple[str, bool]] = {
    "dashboard": ("/dashboard", False),
    "history": ("/images", True),
    "records": ("/records", True),
    "review": ("/review-queue", True),
    "queue": ("/jobs", True),
    "usage": ("/usage", False),
    "export": ("/exports", True),
    "settings": ("/me/storage", False),
    "trash": ("/trash", True),
    "help": ("/help", False),
    "image": ("/images/{id}", False),
    "record": ("/records/{id}", False),
}
EMPTY: dict[str, Any] = {
    "/images": {"items": [], "next_cursor": None},
    "/records": {"items": [], "next_cursor": None},
    "/review-queue": {"items": []},
    "/jobs": {"items": []},
    "/exports": {"items": []},
    "/trash": {"items": [], "next_cursor": None},
    "/images/{id}/audit": {"items": []},
}


def png(color: tuple[int, int, int] = (200, 210, 230)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(out, "PNG")
    return out.getvalue()


@dataclass
class MockApi:
    """Configurable API double. ``modes[pattern]``: ``hang``, ``abort``, ``empty``,
    ``(status, code)`` or a callable returning ``(status, body)``."""

    data: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DATA))
    modes: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, str, str]] = field(default_factory=list)  # method, pattern, token
    session: Any = None  # None: issue tokens; else (status, code)
    tokens_issued: int = 0
    hanging: list[Route] = field(default_factory=list)
    foreign: list[str] = field(default_factory=list)
    image: bytes | None = None  # the full image (default: the small PNG)

    async def handle(self, route: Route) -> None:
        request = route.request
        url = urlparse(request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            self.foreign.append(request.url)
            await route.abort()
            return
        if url.path.startswith("/app"):
            await self._static(route, url.path)
            return
        if not url.path.startswith("/api/v1/"):
            await route.fulfill(status=404, body="")
            return
        pattern = ID_RE.sub("/{id}", url.path.removeprefix("/api/v1"))
        token = (request.headers.get("authorization") or "").removeprefix("Bearer ")
        self.calls.append((request.method, pattern, token))
        await self._api(route, request.method, pattern, token)

    async def _static(self, route: Route, path: str) -> None:
        rel = path.removeprefix("/app").lstrip("/") or "index.html"
        item = FILES.get(rel)
        if item is None:
            await route.fulfill(status=404, body="")
            return
        await route.fulfill(
            status=200, body=item.body,
            headers={"Content-Type": item.content_type, "Content-Security-Policy": SHELL_CSP},
        )  # fmt: skip

    async def _api(self, route: Route, method: str, pattern: str, token: str) -> None:
        if pattern == "/session" and method == "POST":
            if self.session is not None:
                status, code = self.session
                await self._json(route, status, {"error": code})
                return
            self.tokens_issued += 1
            await self._json(route, 200, {"token": f"t-{self.tokens_issued}", "expires_in": 900})
            return
        mode = self.modes.get(pattern)
        if mode == "abort":
            await route.abort("internetdisconnected")
            return
        if mode == "hang":
            self.hanging.append(route)
            return
        if callable(mode):
            status, body = mode(method, token)
            await self._json(route, status, body)
            return
        if isinstance(mode, tuple):
            await self._json(route, mode[0], {"error": mode[1]})
            return
        if pattern.endswith(("/thumb", "/image")):
            body = self.image if self.image and pattern.endswith("/image") else png()
            await route.fulfill(status=200, body=body, headers={"Content-Type": "image/png"})
            return
        if method != "GET":
            await self._json(route, 200, self._write_answer(pattern))
            return
        if mode == "empty":
            await self._json(route, 200, EMPTY[pattern])
            return
        body = self.data.get(pattern)
        await self._json(route, 200 if body is not None else 404,
                         body if body is not None else {"error": "not_found"})  # fmt: skip

    @staticmethod
    def _write_answer(pattern: str) -> Any:
        if pattern.endswith("/link"):
            return {"url": "/api/v1/exports/download/tok", "expires_at": "2026-01-01T00:10:00Z"}
        if pattern == "/exports":
            return {"id": "e" * 32, "status": "queued"}
        if pattern == "/me/delete-all":
            return {"state": "deleted"}
        return {"ok": True}

    @staticmethod
    async def _json(route: Route, status: int, body: Any) -> None:
        await route.fulfill(
            status=status, body=json.dumps(body), headers={"Content-Type": "application/json"}
        )

    def count(self, method: str, pattern: str) -> int:
        return sum(1 for m, p, _ in self.calls if (m, p) == (method, pattern))


def launch_url(init_data: str = "query_id=x&user=%7B%22id%22%3A1%7D&hash=0", *,
               theme: dict[str, str] | None = None, version: str = "8.0") -> str:  # fmt: skip
    url = f"{ORIGIN}/app/#tgWebAppVersion={version}&tgWebAppPlatform=android"
    if init_data:
        url += "&tgWebAppData=" + quote(init_data, safe="")
    if theme is not None:
        url += "&tgWebAppThemeParams=" + quote(json.dumps(theme), safe="")
    return url


async def start(page: Page, mock: MockApi, url: str | None = None) -> None:
    await page.route("**/*", mock.handle)
    await page.goto(url or launch_url(theme=LIGHT))


async def ready(page: Page) -> None:
    await page.wait_for_selector("#view[data-screen=dashboard]")


async def open_screen(page: Page, name: str) -> None:
    """Navigate like a user. The list screens must be able to load for image/record."""
    if name in ("dashboard", "history", "records", "review", "more"):
        await page.click(f"#tabs button[data-tab={name}]")
    elif name in MORE_ORDER:
        await page.click("#tabs button[data-tab=more]")
        await page.locator(".menu button").nth(MORE_ORDER.index(name)).click()
    elif name == "image":
        await page.click("#tabs button[data-tab=history]")
        await page.locator("#view .list .item").first.click()
    elif name == "record":
        await page.click("#tabs button[data-tab=records]")
        await page.locator("#view .list .item").first.click()
    await page.wait_for_selector(f"#view[data-screen={name}]")


async def settle(page: Page, check: Callable[[], Any] | None = None) -> None:
    """Let pending fetches and renders finish."""
    await page.wait_for_load_state("networkidle")
    await asyncio.sleep(0)
    if check is not None:
        await check()


def long_image_details(mock: MockApi) -> None:
    """Image details as the Android recording showed them: a tall phone-screenshot receipt,
    long Persian lines, unbroken IBAN and tracking numbers, JSON in "uncertain", every
    quality chip, and two usage rows (synthetic values only)."""
    d = mock.data["/images/{id}"]
    text = (
        "\u062f\u0631 \u0627\u06cc\u0646 \u062a\u0635\u0648\u06cc\u0631"
        " \u0627\u0637\u0644\u0627\u0639\u0627\u062a \u0632\u06cc\u0631"
        " \u062e\u0648\u0627\u0646\u062f\u0647 \u0634\u062f:\n"
        "\u0634\u0628\u0627: IR290190000000215335461003\n"
        "\u0645\u0628\u0644\u063a: 100,000,000\n"
        "\u0634\u0645\u0627\u0631\u0647 \u067e\u06cc\u06af\u06cc\u0631\u06cc:"
        " 140503132026532620563602736360140503132026\n"
        "https://bank.invalid/transfer/receipt/averylongpathsegmentwithoutanybreaks1234567890\n"
    )
    d["section1"]["raw_text"] = text
    d["section2"]["corrected_text"] = text
    d["section2"]["corrections"] = [
        {"original": "IR29019000000021533546100300000", "corrected": "IR290190000000215335461003",
         "reason": "\u0627\u0635\u0644\u0627\u062d \u0631\u0642\u0645 \u0634\u0628\u0627"},
    ]  # fmt: skip
    d["section2"]["uncertain"] = [
        "140503132026532620563602736360140503132026",
        {"field": "tracking", "value": "1405031320265326205636027363601405"},
    ]
    d["section2"]["suspicious_numbers"] = [
        {"value": "140503132026532620563602736360140503", "reason": "checksum_mismatch"}
    ]
    d["quality"]["issues"] = [
        "blurry",
        "lighting_or_glare",
        "cropped_or_incomplete",
        "low_resolution",
    ]
    d["usage"] = [
        {"pass": 1, "attempt": 1, "usage_available": True, "input_tokens": 1830,
         "output_tokens": 707, "total_tokens": 2537, "estimated_cost_usd": 0.001234},
        {"pass": 2, "attempt": 2, "usage_available": True, "input_tokens": 1831,
         "output_tokens": 708, "total_tokens": 2539, "estimated_cost_usd": 0.0012345},
    ]  # fmt: skip
    mock.data["/images/{id}/audit"] = {"items": [{
        "at": "2026-01-01T01:00:00Z", "action": "edit_field",
        "old_value": "IR290190000000215335461003000", "new_value": "IR290190000000215335461003",
    }]}  # fmt: skip
    out = io.BytesIO()
    Image.new("RGB", (1080, 2400), (30, 33, 40)).save(out, "PNG")
    mock.image = out.getvalue()
