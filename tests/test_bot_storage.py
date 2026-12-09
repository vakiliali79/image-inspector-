"""The bot with secure storage enabled (P7), against real key-holder and KMS processes:
storing, the per-image delete button, Recently Deleted (/deleted), delete-all, quota and
maintenance mode (F4)."""

import dataclasses
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage

from image_inspector.bot import messages_fa as fa
from image_inspector.bot.app import build_dispatcher, make_storage, start_storage
from image_inspector.bot.handlers import (
    CB_DELETE_YES,
    CB_IMG_DELETE,
    CB_TR_EMPTY,
    CB_TR_EMPTY_YES,
    CB_TR_PURGE,
    CB_TR_PURGE_YES,
    CB_TR_RESTORE,
    BotContext,
)
from image_inspector.bot.limits import AdmissionControl
from image_inspector.clock import TEST_CLOCK_ENV
from image_inspector.config import load_settings
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database
from tests.conftest import FAKE_TEST_PSEUDONYM_KEY
from tests.kh_harness import Harness, harness
from tests.support import images
from tests.support.fake_telegram import TOKEN, FakeSession, callback_update, message_update
from tests.test_bot import ANSWER, FakeRunner, FakeVision
from tests.test_bot import Harness as BotHarness

pytestmark = pytest.mark.asyncio


@pytest.fixture
def kh(tmp_path: Path) -> Iterator[Harness]:
    with harness(tmp_path / "h") as h:
        h.start_kh()
        yield h


@pytest_asyncio.fixture
async def bot(
    kh: Harness, valid_env: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[BotHarness]:
    for name, value in {
        "APP_ENV": "test",
        "PSEUDONYM_KEY": FAKE_TEST_PSEUDONYM_KEY,
        "DATA_DIR": str(kh.data_dir),
        "STORAGE_ENABLED": "true",
        "KEYHOLDER_SOCKET": str(kh.kh_socket),
        "BACKUP_DIR": str(kh.root / "backup"),
        "OFFSITE_DIR": str(kh.root / "offsite"),
        "USER_STORAGE_QUOTA_BYTES": str(64 * 1024 * 1024),
        TEST_CLOCK_ENV: str(kh.clock.path),
    }.items():
        monkeypatch.setenv(name, value)
    (kh.root / "offsite").mkdir(mode=0o700, exist_ok=True)
    settings = load_settings()
    temp = TempStorage(settings.temp_root, stale_after_seconds=600)
    temp.prepare()
    db = AsyncDatabase(Database(settings.data_dir / DB_FILENAME, backup_dir=kh.root / "pre"))
    await db.open()
    bridge = make_storage(settings, db)
    assert await start_storage(bridge, db) is True
    runner = FakeRunner(temp)
    runner.outcome = dataclasses.replace(runner.outcome, thumbnail=b"thumb")
    vision = FakeVision()
    ctx = BotContext(
        settings=settings, pseudonymizer=Pseudonymizer(settings.pseudonym_key), db=db,
        runner=runner, temp=temp,
        admission=AdmissionControl(workers=1, queue_max=4, per_minute=100),
        vision=vision, storage=bridge,
    )  # fmt: skip
    session = FakeSession()
    yield BotHarness(build_dispatcher(ctx), Bot(TOKEN, session=session), session, runner,
                     vision, ctx, temp)  # fmt: skip
    await db.close()


def _vault(h: BotHarness):  # type: ignore[no-untyped-def]
    assert h.ctx.storage is not None
    return h.ctx.storage.storage.vault


async def _send_photo(h: BotHarness) -> str:
    h.session.files["p"] = images.make_jpeg_with_exif()
    await h.feed(message_update(document=("p", "image/jpeg", None, "x.jpg")))
    vault = _vault(h)
    ids = await h.ctx.db.run(lambda: [i.id for i in vault.list_images(h.user_key(), deleted=False)])
    assert ids, h.session.texts()
    return ids[0]  # type: ignore[no-any-return]


def _markups(h: BotHarness) -> list[str]:
    out = []
    for call in h.session.calls:
        markup = getattr(call, "reply_markup", None)
        for row in getattr(markup, "inline_keyboard", None) or []:
            out += [b.callback_data for b in row]
    return out


async def test_image_is_stored_with_raw_text_and_delete_button(bot: BotHarness) -> None:
    h = bot
    image_id = await _send_photo(h)
    assert h.session.texts()[-1].startswith("<b>🧾")
    assert CB_IMG_DELETE + image_id in _markups(h)  # on the last message of the report
    vault = _vault(h)
    original = await h.ctx.db.run(lambda: vault.read_blob(h.user_key(), image_id, "original"))
    assert original == h.session.files["p"]  # stored exactly as received, EXIF included
    job = await h.ctx.db.run(
        lambda: vault.conn.execute("SELECT id FROM processing_jobs").fetchone()[0]
    )
    raw = await h.ctx.db.run(lambda: vault.read_extraction(h.user_key(), job))
    assert raw == ANSWER  # pass-1 text exactly as received (Plan §3.3)


async def test_delete_button_recently_deleted_restore_and_purge(bot: BotHarness) -> None:
    h = bot
    image_id = await _send_photo(h)
    await h.feed(callback_update(CB_IMG_DELETE + image_id))
    answers = [c.text for c in h.session.sent(AnswerCallbackQuery)]
    assert answers[-1] == fa.IMAGE_SOFT_DELETED
    await h.feed(message_update(text="/deleted"))
    listing = h.session.sent(SendMessage)[-1]
    assert CB_TR_RESTORE + image_id in _markups(h)
    assert CB_TR_PURGE + image_id in _markups(h)
    assert listing.text != fa.TRASH_EMPTY
    await h.feed(callback_update(CB_TR_RESTORE + image_id))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.RESTORED
    assert await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key())) == (1, 0)
    # Permanent delete needs a confirmation, and only from Recently Deleted.
    await h.feed(callback_update(CB_TR_PURGE_YES + image_id))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.IMAGE_NOT_FOUND
    await h.feed(callback_update(CB_IMG_DELETE + image_id))
    await h.feed(callback_update(CB_TR_PURGE + image_id))
    assert h.session.sent(EditMessageText)[-1].text == fa.PURGE_CONFIRM
    await h.feed(callback_update(CB_TR_PURGE_YES + image_id))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.PURGED_SHORT
    assert await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key())) == (0, 0)


async def test_empty_trash_and_other_users_ids(bot: BotHarness) -> None:
    h = bot
    image_id = await _send_photo(h)
    # Another user cannot delete, restore or purge it.
    await h.feed(callback_update(CB_IMG_DELETE + image_id, user_id=2002))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.IMAGE_NOT_FOUND
    await h.feed(callback_update(CB_IMG_DELETE + image_id))
    await h.feed(callback_update(CB_TR_PURGE_YES + image_id, user_id=2002))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.IMAGE_NOT_FOUND
    await h.feed(callback_update(CB_TR_EMPTY))
    assert h.session.sent(EditMessageText)[-1].text == fa.EMPTY_CONFIRM
    await h.feed(callback_update(CB_TR_EMPTY_YES))
    assert await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key())) == (0, 0)
    await h.feed(callback_update("img:del:../../etc"))  # malformed IDs are refused
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.IMAGE_NOT_FOUND


async def test_delete_all_with_storage(bot: BotHarness, kh: Harness) -> None:
    h = bot
    await _send_photo(h)
    await h.feed(callback_update(CB_DELETE_YES))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.DELETED_SHORT
    vault = _vault(h)
    counts = await h.ctx.db.run(
        lambda: [
            vault.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
            for t in ("users", "images", "key_store", "processing_jobs", "extraction_texts")
        ]
    )
    assert counts == [0, 0, 0, 0, 0]
    assert not [p for p in (kh.data_dir / "blobs").rglob("*") if p.is_file()]


async def test_quota_refused_before_download_and_cost(bot: BotHarness) -> None:
    h = bot
    assert h.ctx.storage is not None
    h.ctx.storage.storage.quota_bytes = 1024 * 1024
    _vault(h).quota_bytes = 1024 * 1024
    h.session.files["big"] = images.make_image("PNG")
    h.session.reported_sizes["big"] = 900 * 1024
    await h.feed(message_update(document=("big", "image/png", 900 * 1024, "x.png")))
    assert h.session.texts()[-1] == fa.quota_exceeded(fa.size_text(1024 * 1024))
    assert h.session.stream_urls == []
    assert h.vision.images == []


async def test_maintenance_mode_when_key_holder_is_gone(bot: BotHarness, kh: Harness) -> None:
    h = bot
    kh.stop_kh()
    h.session.files["p"] = images.make_jpeg_with_exif()
    await h.feed(message_update(document=("p", "image/jpeg", None, "x.jpg")))
    assert h.session.texts()[-1] == fa.MAINTENANCE
    assert h.session.stream_urls == []
    assert h.vision.images == []
    assert await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key())) == (0, 0)


async def test_help_describes_storage(bot: BotHarness) -> None:
    h = bot
    await h.feed(message_update(text="/help"))
    text = h.session.texts()[-1]
    assert "۳۰" in text or "30" in text  # Recently Deleted keeps items 30 days
    assert "DeepSeek" not in text


async def test_route_and_command_allow_list() -> None:
    """Plan §6 (Q11), §13: the bot's handlers are exactly these; no command or route reads
    another user's content, per-user records, Recently Deleted items or backups, and none
    creates or confirms a financial operation."""
    from image_inspector.bot.handlers import build_router

    router = build_router()
    commands: set[str] = set()
    handlers: list[str] = []
    for observer_name in ("message", "callback_query"):
        observer = getattr(router, observer_name)
        for handler in observer.handlers:
            handlers.append(f"{observer_name}:{handler.callback.__name__}")
            for flt in handler.filters or []:
                for name in getattr(flt.callback, "commands", ()) or ():
                    commands.add(str(name))
    assert commands == {"start", "help", "settings", "stats", "deleted"}
    assert sorted(handlers) == sorted([
        "message:on_start", "message:on_help", "message:on_settings",
        "callback_query:on_settings_button", "message:on_stats", "message:on_deleted",
        "callback_query:on_item_button", "message:on_photo", "message:on_document",
        "message:on_other",
    ])  # fmt: skip
    # Non-message updates (inline queries, chat members, payments, ...) have no handler.
    for observer_name in ("inline_query", "pre_checkout_query", "shipping_query",
                          "chosen_inline_result", "chat_member", "my_chat_member"):  # fmt: skip
        assert getattr(router, observer_name).handlers == []
