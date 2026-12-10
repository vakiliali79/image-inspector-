"""Running the Mini App on the owner's VPS with storage disabled (deployment preparation).

- The API process accepts the production profile and a container bind address.
- Without storage keys the Mini App still opens: the shell, session, help and limits work,
  and every data route answers 503 ``storage_unavailable`` (never a 500).
- The API waits for the bot to create and migrate the database.
- The bot's optional ``WEBAPP_URL`` sets Telegram's menu button.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from image_inspector.bot.app import WEBAPP_BUTTON_TEXT, set_menu_button
from image_inspector.config import Settings
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.webapi import __main__ as api_main
from image_inspector.webapi.config import ApiSettings
from tests.api_support import USER_A, WEBAPP_KEY, Api, open_api
from tests.kh_harness import Harness, harness

pytestmark = pytest.mark.asyncio
PRODUCTION_KEY = "0123456789abcdef" * 4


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


def _api_settings(tmp_path: Path, **over: Any) -> ApiSettings:
    base: dict[str, Any] = {
        "webapp_secret": WEBAPP_KEY.hex(), "pseudonym_key": PRODUCTION_KEY,
        "app_env": "production", "data_dir": tmp_path, "keyholder_socket": tmp_path / "kh.sock",
    }  # fmt: skip
    return ApiSettings(**{**base, **over})


async def test_api_settings_for_the_vps_container(tmp_path: Path) -> None:
    s = _api_settings(tmp_path, api_host="0.0.0.0", user_monthly_cost_ceiling_usd="")  # noqa: S104
    assert s.app_env == "production"
    assert s.api_host == "0.0.0.0"  # noqa: S104 - inside the container; published on loopback
    assert s.user_monthly_cost_ceiling_usd is None
    with pytest.raises(ValueError):  # noqa: PT011 - pydantic ValidationError
        _api_settings(tmp_path, app_env="test", pseudonym_key="test-" + "x" * 40, api_host="::")


async def test_mini_app_opens_without_storage(api: Api) -> None:
    api.ctx.storage.started = False  # storage disabled: the key holder never served keys
    c = api.client
    assert (await c.get("/app/")).status == 200
    assert (await c.get("/app/js/main.js")).status == 200
    for path in ("/help", "/limits"):
        assert (await c.get("/api/v1" + path, headers=api.auth())).status == 200, path
    for path in ("/dashboard?range=30d", "/images", "/records", "/review-queue", "/usage"):
        resp = await c.get("/api/v1" + path, headers=api.auth())
        assert resp.status == 503, path
        assert (await resp.json())["error"] == "storage_unavailable"
        assert resp.headers["Retry-After"] == "30"
    resp = await c.post("/api/v1/images/x/delete", headers=api.auth())
    assert resp.status == 503
    assert (await c.get("/api/v1/dashboard")).status == 401  # authentication still first
    assert (await c.get("/api/v1/health")).status == 503
    assert (await c.delete("/api/v1/session", headers=api.auth())).status == 200


async def test_api_waits_for_the_bots_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_main, "DB_WAIT_SECONDS", 0.01)
    settings = _api_settings(tmp_path)
    waiting = asyncio.create_task(api_main.open_database(settings))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    assert not (tmp_path / DB_FILENAME).exists()  # the API never creates the file
    bot_db = Database(tmp_path / DB_FILENAME)  # the bot owns and migrates the schema
    bot_db.open()
    try:
        db = await asyncio.wait_for(waiting, 5)
        await db.close()
    finally:
        bot_db.close()


def _bot_settings(**over: Any) -> Settings:
    base: dict[str, Any] = {"bot_token": "123456:" + "A" * 35, "pseudonym_key": PRODUCTION_KEY}
    return Settings(**{**base, **over})


@pytest.mark.parametrize("value", ["", "  "])
async def test_webapp_url_is_optional(value: str) -> None:
    assert _bot_settings(webapp_url=value).webapp_url is None
    assert _bot_settings().webapp_url is None


async def test_webapp_url_must_be_https() -> None:
    assert _bot_settings(webapp_url="https://example.org/app/").webapp_url == (
        "https://example.org/app/"
    )
    for bad in ("http://example.org/app/", "https://example.org", "example.org/app/"):
        with pytest.raises(ValueError):  # noqa: PT011 - pydantic ValidationError
            _bot_settings(webapp_url=bad)


class _FakeBot:
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.calls: list[Any] = []

    async def set_chat_menu_button(self, menu_button: Any) -> bool:
        self.calls.append(menu_button)
        if self.fail:
            raise RuntimeError("network")
        return True


@pytest.mark.parametrize("fail", [False, True])
async def test_menu_button(fail: bool) -> None:
    bot = _FakeBot(fail)
    await set_menu_button(bot, "https://example.org/app/")  # type: ignore[arg-type]
    (button,) = bot.calls
    assert button.web_app.url == "https://example.org/app/"
    assert button.text == WEBAPP_BUTTON_TEXT
