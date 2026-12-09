"""Bot core with a mocked Telegram session (no network): commands, intake, limits,
errors, cleanup and privacy (ACCEPTANCE_CRITERIA Phase 2)."""

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetFile, SendMessage

from image_inspector.bot import messages_fa as fa
from image_inspector.bot.app import build_dispatcher
from image_inspector.bot.handlers import (
    CB_DELETE,
    CB_DELETE_NO,
    CB_DELETE_YES,
    CB_DETAIL,
    CB_TXT,
    BotContext,
)
from image_inspector.bot.limits import AdmissionControl
from image_inspector.config import Settings, load_settings
from image_inspector.errors import ErrorCode
from image_inspector.logging_setup import configure_logging
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database, UserSettings
from image_inspector.workers.protocol import ImageMetadata
from image_inspector.workers.supervisor import JobOutcome
from tests.ocr_engine import ENGINE
from tests.support import images
from tests.support.fake_telegram import (
    TOKEN,
    FakeSession,
    callback_update,
    message_update,
    network_error,
)
from tests.support.ocr import make_result

pytestmark = pytest.mark.asyncio

META = ImageMetadata("JPEG", 40, 80, 80, 40, 6, True, 1, 5)
CORRELATION_RE = re.compile(r"کد پیگیری: [0-9a-f]{16}$")


class FakeRunner:
    """Stands in for WorkerSupervisor: owns and deletes the job dir like the real one."""

    def __init__(self, temp: TempStorage) -> None:
        self.temp = temp
        self.outcome = JobOutcome("ok", metadata=META, duration_ms=12)
        self.inputs: list[bytes] = []
        self.block: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.error: Exception | None = None

    async def run_job(self, job_dir: Path, input_name: str) -> JobOutcome:
        self.inputs.append((job_dir / input_name).read_bytes())
        self.started.set()
        try:
            if self.block is not None:
                await self.block.wait()
            if self.error is not None:
                raise self.error
            return self.outcome
        finally:
            self.temp.remove_dir(job_dir)


@dataclass
class Harness:
    dp: Dispatcher
    bot: Bot
    session: FakeSession
    runner: FakeRunner
    ctx: BotContext
    temp: TempStorage

    async def feed(self, update: object) -> None:
        await self.dp.feed_update(self.bot, update)  # type: ignore[arg-type]

    def user_key(self, user_id: int = 1001) -> str:
        return self.ctx.pseudonymizer.user_key(user_id)

    def job_dirs(self) -> list[Path]:
        return list(self.temp.jobs_dir.iterdir())


def _settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return load_settings()


@pytest_asyncio.fixture
async def make_harness(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[object]:
    created: list[Harness] = []

    async def factory(**env: str) -> Harness:
        settings = _settings(monkeypatch, **env)
        temp = TempStorage(settings.temp_root, stale_after_seconds=600)
        temp.prepare()
        db = AsyncDatabase(Database(settings.data_dir / DB_FILENAME))
        await db.open()
        runner = FakeRunner(temp)
        ctx = BotContext(
            settings=settings,
            pseudonymizer=Pseudonymizer(settings.pseudonym_key),
            db=db,
            runner=runner,
            temp=temp,
            admission=AdmissionControl(
                workers=settings.worker_count,
                queue_max=settings.queue_max_size,
                per_minute=settings.rate_limit_per_minute,
            ),
        )
        session = FakeSession()
        harness = Harness(
            build_dispatcher(ctx), Bot(TOKEN, session=session), session, runner, ctx, temp
        )
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        await harness.ctx.db.close()


Factory = object  # typing helper for readability below


async def _h(make_harness: object, **env: str) -> Harness:
    return await make_harness(**env)  # type: ignore[operator, no-any-return]


# ------------------------------------------------------------------ commands


async def test_start_and_help_in_persian(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.feed(message_update(text="/start"))
    await h.feed(message_update(text="/help"))
    welcome, help_text = h.session.texts()
    assert welcome == fa.welcome()
    assert "سلام" in welcome
    assert "/settings" in welcome
    assert help_text.startswith("📖 راهنما")
    assert "20 مگابایت" in help_text
    assert "40 مگاپیکسل" in help_text
    assert "حریم خصوصی" in help_text
    assert not re.search("[۰-۹٠-٩]", welcome + help_text)  # ASCII digits only


async def test_settings_toggle_persists(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.feed(message_update(text="/settings"))
    first = h.session.sent(SendMessage)[0]
    assert first.text == fa.SETTINGS_TITLE
    labels = [row[0].text for row in first.reply_markup.inline_keyboard]
    assert labels[0] == fa.btn_detail(False)
    assert labels[-1] == fa.BTN_DELETE
    await h.feed(callback_update(CB_DETAIL))
    await h.feed(callback_update(CB_TXT))
    stored = await h.ctx.db.get_settings(h.user_key())
    assert stored == UserSettings(detail="full", attach_txt=True, low_conf_list=True)
    edit = h.session.sent(EditMessageText)[-1]
    assert edit.reply_markup.inline_keyboard[0][0].text == fa.btn_detail(True)
    assert fa.SAVED in [c.text for c in h.session.sent(AnswerCallbackQuery)]


async def test_unknown_callback_data_is_ignored(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.feed(callback_update("s:evil'; DROP TABLE"))
    assert h.session.sent(EditMessageText) == []
    assert await h.ctx.db.get_settings(h.user_key()) == UserSettings()


async def test_delete_my_data_with_confirmation(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.ctx.db.set_settings(h.user_key(), UserSettings(detail="full"))
    await h.ctx.db.record_job(h.user_key(), status="ok", error_code=None, duration_ms=5)
    await h.feed(callback_update(CB_DELETE))
    assert h.session.sent(EditMessageText)[-1].text == fa.DELETE_CONFIRM
    await h.feed(callback_update(CB_DELETE_NO))
    assert (await h.ctx.db.user_stats(h.user_key())).images == 1
    await h.feed(callback_update(CB_DELETE_YES))
    assert h.session.sent(EditMessageText)[-1].text == fa.DELETED
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.DELETED
    assert (await h.ctx.db.user_stats(h.user_key())).images == 0
    assert await h.ctx.db.get_settings(h.user_key()) == UserSettings()


async def test_delete_my_data_wal_cleared_confirms_complete_deletion(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    await h.ctx.db.record_job(h.user_key(), status="ok", error_code=None, duration_ms=5)
    await h.feed(callback_update(CB_DELETE_YES))
    assert h.session.sent(EditMessageText)[-1].text == fa.DELETED
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.DELETED
    assert fa.DELETED_WAL_PENDING not in h.session.texts()
    err = capsys.readouterr().err
    assert '"event":"user_data_deleted"' in err
    assert '"wal_cleared":true' in err
    assert "db_wal_checkpoint_pending" not in err
    for forbidden in ("1001", h.user_key(), TOKEN):
        assert forbidden not in err, forbidden


async def test_delete_my_data_wal_pending_is_not_reported_as_complete(
    make_harness: Factory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    await h.ctx.db.set_settings(h.user_key(), UserSettings(detail="full"))
    await h.ctx.db.record_job(h.user_key(), status="ok", error_code=None, duration_ms=5)
    # Simulates a checkpoint blocked by another reader; the real blocked case is covered by
    # tests/test_storage.py::test_checkpoint_blocked_by_reader_is_reported_and_retried.
    monkeypatch.setattr(Database, "checkpoint", lambda self: False)
    await h.feed(callback_update(CB_DELETE_YES))
    assert h.session.sent(EditMessageText)[-1].text == fa.DELETED_WAL_PENDING
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.DELETED_WAL_PENDING
    assert fa.DELETED not in h.session.texts()
    # The rows themselves are deleted.
    assert (await h.ctx.db.user_stats(h.user_key())).images == 0
    assert await h.ctx.db.get_settings(h.user_key()) == UserSettings()
    err = capsys.readouterr().err
    assert '"event":"user_data_deleted"' in err
    assert '"wal_cleared":false' in err
    assert '"event":"db_wal_checkpoint_pending"' in err
    for forbidden in ("1001", h.user_key(), TOKEN):
        assert forbidden not in err, forbidden


async def test_wal_pending_message_fits_a_callback_answer() -> None:
    assert len(fa.DELETED_WAL_PENDING) <= 200  # Telegram's callback answer text limit
    assert fa.DELETED_WAL_PENDING != fa.DELETED


async def test_stats_user_and_admin(make_harness: Factory) -> None:
    h = await _h(make_harness, ADMIN_USER_IDS="42")
    await h.ctx.db.record_job(h.user_key(), status="ok", error_code=None, duration_ms=100)
    await h.ctx.db.record_job(h.user_key(), status="ok", error_code=None, duration_ms=300)
    await h.feed(message_update(text="/stats"))
    text = h.session.texts()[-1]
    assert "تصاویر پردازش" in text
    assert ": 2" in text
    assert "200" in text
    assert "مدیر" not in text
    await h.feed(message_update(text="/stats", user_id=42))
    admin_text = h.session.texts()[-1]
    assert "آمار کلی (مدیر)" in admin_text


# ------------------------------------------------------------------ access control


async def test_allow_list_denies_others(make_harness: Factory) -> None:
    h = await _h(make_harness, ALLOWED_USER_IDS="1001")
    await h.feed(message_update(text="/start", user_id=2002))
    assert h.session.texts() == [fa.error(ErrorCode.ACCESS_DENIED, None)]
    await h.feed(message_update(text="/start", user_id=1001))
    assert h.session.texts()[-1] == fa.welcome()


async def test_group_chats_are_ignored(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.feed(message_update(text="/start", chat_type="group"))
    await h.feed(message_update(photo=True, chat_type="supergroup"))
    assert h.session.calls == []


# ------------------------------------------------------------------ image intake


async def test_photo_end_to_end_with_status_feedback(make_harness: Factory) -> None:
    h = await _h(make_harness)
    data = images.make_jpeg_with_exif()
    h.session.files["photo1"] = data
    await h.feed(message_update(photo=True, caption="private caption text"))
    texts = h.session.texts()
    assert texts[0] == fa.PHOTO_HINT
    assert texts[1] == fa.RECEIVING
    assert texts[2] == fa.PROCESSING
    assert texts[3].startswith("✅")
    assert "40×80" in texts[3]
    assert "جهت تصویر" in texts[3]
    assert "private caption text" not in "".join(texts)
    assert h.runner.inputs == [data]  # the largest photo size was downloaded
    assert h.job_dirs() == []
    stats = await h.ctx.db.user_stats(h.user_key())
    assert stats.images == 1


async def test_image_document_accepted(make_harness: Factory) -> None:
    h = await _h(make_harness)
    data = images.make_image("PNG")
    h.session.files["doc1"] = data
    await h.feed(message_update(document=("doc1", "image/png", len(data), "secret-name.png")))
    assert fa.PHOTO_HINT not in h.session.texts()
    assert h.runner.inputs == [data]
    assert h.job_dirs() == []


@pytest.mark.parametrize(
    ("mime", "code"),
    [
        ("application/pdf", ErrorCode.NOT_AN_IMAGE),
        ("video/mp4", ErrorCode.NOT_AN_IMAGE),
        ("image/gif", ErrorCode.UNSUPPORTED_FORMAT),
        ("image/svg+xml", ErrorCode.UNSUPPORTED_FORMAT),
    ],
)
async def test_non_image_documents_rejected_without_download(
    make_harness: Factory, mime: str, code: ErrorCode
) -> None:
    h = await _h(make_harness)
    await h.feed(message_update(document=("d", mime, 100, "x.bin")))
    assert h.session.texts() == [fa.error(code, None)]
    assert h.session.sent(GetFile) == []
    assert h.session.stream_urls == []


async def test_oversized_file_rejected_before_download(make_harness: Factory) -> None:
    h = await _h(make_harness, MAX_FILE_SIZE_MB="1")
    await h.feed(message_update(document=("big", "image/jpeg", 1024 * 1024 + 1, "big.jpg")))
    assert h.session.texts() == [fa.error(ErrorCode.FILE_TOO_LARGE, None)]
    assert h.session.sent(GetFile) == []
    assert h.session.stream_urls == []


async def test_download_is_capped_when_size_is_unknown(make_harness: Factory) -> None:
    h = await _h(make_harness, MAX_FILE_SIZE_MB="1")
    h.session.files["big"] = b"\xff\xd8\xff" + b"0" * (1024 * 1024)
    h.session.reported_sizes["big"] = None
    await h.feed(message_update(document=("big", "image/jpeg", None, "x.jpg")))
    assert h.session.texts()[-1] == fa.error(ErrorCode.FILE_TOO_LARGE, None)
    assert h.runner.inputs == []
    assert h.job_dirs() == []


async def test_getfile_size_rechecked(make_harness: Factory) -> None:
    h = await _h(make_harness, MAX_FILE_SIZE_MB="1")
    h.session.files["lie"] = b"\xff\xd8\xff" + b"0" * 10
    h.session.reported_sizes["lie"] = 50 * 1024 * 1024
    await h.feed(message_update(document=("lie", "image/jpeg", 10, "x.jpg")))
    assert h.session.texts()[-1] == fa.error(ErrorCode.FILE_TOO_LARGE, None)
    assert h.session.stream_urls == []


async def test_content_sniffing_rejects_fake_image(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["fake"] = b"MZ\x90\x00 this is not an image"
    await h.feed(message_update(document=("fake", "image/png", 30, "photo.png")))
    assert h.session.texts()[-1] == fa.error(ErrorCode.UNSUPPORTED_FORMAT, None)
    assert h.runner.inputs == []
    assert h.job_dirs() == []
    assert (await h.ctx.db.user_stats(h.user_key())).errors == 1


async def test_download_network_failure(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["n"] = images.make_image("PNG")
    h.session.download_error = network_error()
    await h.feed(message_update(document=("n", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith(fa.ERRORS[ErrorCode.DOWNLOAD_FAILED])
    assert CORRELATION_RE.search(final)
    assert h.job_dirs() == []


@pytest.mark.parametrize("kind", ["text", "sticker"])
async def test_other_content_rejected_politely(make_harness: Factory, kind: str) -> None:
    h = await _h(make_harness)
    update = message_update(text="hello") if kind == "text" else message_update(sticker=True)
    await h.feed(update)
    assert h.session.texts() == [fa.NOT_IMAGE_MESSAGE]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("rejected", ErrorCode.IMAGE_CORRUPT),
        ("rejected", ErrorCode.IMAGE_TOO_LARGE),
        ("rejected", ErrorCode.IMAGE_TOO_SMALL),
        ("timeout", ErrorCode.JOB_TIMEOUT),
        ("crashed", ErrorCode.WORKER_CRASHED),
        ("memory", ErrorCode.WORKER_MEMORY),
        ("unavailable", ErrorCode.SHUTTING_DOWN),
    ],
)
async def test_worker_outcomes_map_to_persian_messages(
    make_harness: Factory, status: str, code: ErrorCode
) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    h.runner.outcome = JobOutcome(status, error_code=code)  # type: ignore[arg-type]
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith(fa.ERRORS[code])
    assert bool(CORRELATION_RE.search(final)) == (code in fa.SHOW_REFERENCE)
    assert h.job_dirs() == []


# ------------------------------------------------------------------ limits


async def test_rate_limit(make_harness: Factory) -> None:
    h = await _h(make_harness, RATE_LIMIT_PER_MINUTE="1")
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    assert h.session.texts()[-1] == fa.error(ErrorCode.RATE_LIMITED, None)
    assert len(h.runner.inputs) == 1


async def test_single_active_job_and_bounded_queue(make_harness: Factory) -> None:
    h = await _h(make_harness, WORKER_COUNT="1", QUEUE_MAX_SIZE="1")
    h.session.files["d"] = images.make_image("PNG")
    h.runner.block = asyncio.Event()
    doc = ("d", "image/png", None, "x.png")
    first = asyncio.create_task(h.feed(message_update(document=doc, user_id=1)))
    await asyncio.wait_for(h.runner.started.wait(), 5)
    second = asyncio.create_task(h.feed(message_update(document=doc, user_id=2)))
    await asyncio.sleep(0.2)
    assert fa.queued(1) in h.session.texts()  # queue position feedback
    await h.feed(message_update(document=doc, user_id=1))
    assert h.session.texts()[-1] == fa.error(ErrorCode.USER_BUSY, None)
    await h.feed(message_update(document=doc, user_id=3))
    assert h.session.texts()[-1] == fa.error(ErrorCode.QUEUE_FULL, None)
    h.runner.block.set()
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert h.ctx.admission.in_flight == 0
    assert h.job_dirs() == []


# ------------------------------------------------------------------ failures and cleanup


async def test_unexpected_error_shows_correlation_id_no_traceback(
    make_harness: Factory,
) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    h.runner.error = RuntimeError("boom with secret detail")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith("❌")
    assert CORRELATION_RE.search(final)
    joined = "".join(h.session.texts())
    assert "Traceback" not in joined
    assert "boom" not in joined
    assert "RuntimeError" not in joined
    assert h.ctx.admission.in_flight == 0


async def test_error_boundary_for_command_handlers(
    make_harness: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _h(make_harness)

    async def broken(user_key: str) -> object:
        raise ValueError("database exploded")

    monkeypatch.setattr(h.ctx.db, "user_stats", broken)
    await h.feed(message_update(text="/stats"))
    (final,) = h.session.texts()
    assert final.startswith("❌")
    assert CORRELATION_RE.search(final)
    assert "exploded" not in final


async def test_telegram_errors_on_send_are_survived(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    h.session.fail_methods = {EditMessageText}
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    # edits failed, so the final result was sent as a new message instead
    assert h.session.texts()[-1].startswith("✅")
    assert h.job_dirs() == []
    h.session.fail_methods = {SendMessage}
    await h.feed(message_update(text="/start"))  # must not raise


async def test_cancellation_during_download_cleans_up(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    h.session.download_hang = asyncio.Event()
    task = asyncio.create_task(h.feed(message_update(document=("d", "image/png", None, "x.png"))))
    while not h.session.stream_urls:
        await asyncio.sleep(0.01)
    assert len(h.job_dirs()) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.job_dirs() == []
    assert h.ctx.admission.in_flight == 0


async def test_shutdown_rejects_new_jobs(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.ctx.admission.close()
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    assert h.session.texts() == [fa.error(ErrorCode.SHUTTING_DOWN, None)]


# ------------------------------------------------------------------ privacy


async def test_logs_never_contain_user_content_or_ids(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    h.session.files["d"] = images.make_image("PNG")
    secret_caption = "my bank account 987654"
    await h.feed(
        message_update(
            document=("d", "image/png", None, "passport-scan.png"),
            caption=secret_caption,
            user_id=55667788,
        )
    )
    await h.feed(message_update(text="private chat message", user_id=55667788))
    h.runner.error = RuntimeError("leaky exception message")
    await h.feed(message_update(document=("d", "image/png", None, "y.png"), user_id=55667788))
    err = capsys.readouterr().err
    assert '"event":"image_received"' in err
    assert '"event":"update_failed"' in err
    for forbidden in (
        secret_caption, "passport-scan", "private chat message", "55667788",
        "leaky exception", TOKEN, h.session.stream_urls[0],
    ):  # fmt: skip
        assert forbidden not in err, forbidden
    # Bot API file URLs contain the token; they never reach the log.
    assert all(TOKEN in url for url in h.session.stream_urls)


# ------------------------------------------------------------------ real workers


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="workers need Linux")
async def test_fixtures_through_real_workers(make_harness: Factory) -> None:
    from image_inspector.bot.app import supervisor_config
    from image_inspector.workers.supervisor import WorkerSupervisor

    h = await _h(make_harness, WORKER_COUNT="1")
    supervisor = WorkerSupervisor(supervisor_config(h.ctx.settings), h.temp)
    await supervisor.start()
    h.ctx.runner = supervisor
    try:
        cases = {
            "good": (images.make_jpeg_with_exif((80, 40), 6), None),
            "corrupt": (images.make_image("PNG", (200, 200))[:300], ErrorCode.IMAGE_CORRUPT),
            "bomb": (images.make_bomb_png(8000), ErrorCode.IMAGE_TOO_LARGE),
            "tiny": (images.make_image("PNG", (8, 8)), ErrorCode.IMAGE_TOO_SMALL),
        }
        for i, (name, (data, code)) in enumerate(cases.items()):
            h.session.files[name] = data
            await h.feed(
                message_update(document=(name, "image/png", len(data), "x"), user_id=100 + i)
            )
            final = h.session.texts()[-1]
            if code is None:
                # OCR enabled (engine installed): a blank image has no text; else stub.
                assert final.startswith("🔍" if ENGINE is not None else "✅")
                assert "40×80" in final
                assert "فراداده" in final
            else:
                assert final == fa.error(code, None), name
            assert h.job_dirs() == []
    finally:
        await supervisor.shutdown(grace=0)
    assert list(h.temp.workers_dir.iterdir()) == []


# ------------------------------------------------------------------ Phase 3: OCR reply
# Mocked OCR results (tests/support/ocr.py): these test the display and the handler,
# not the engine (tests/test_ocr_engine_real.py runs the real engine).


async def test_ocr_display_marks_uncertain_words_and_never_guesses() -> None:
    result = make_result(
        [
            [("گزارش", 0.95), ("سالانه", 0.70), ("??", 0.20)],
            [("??", 0.10)],
            [("مبلغ", 0.95), ("۱۲۵۰", 0.95)],
        ],
        not_recognised=[(0, 200, 300, 230)],
        disputed=frozenset({"۱۲۵۰"}),
    )
    (text,) = fa.ocr_result(result, ["• قالب: PNG"])
    assert text.startswith("✅ متن تصویر استخراج شد.")
    assert "• قالب: PNG" in text
    body = text.split("📝 متن:\n", 1)[1].splitlines()
    assert body[0] == f"گزارش سالانه{fa.LOW_CONFIDENCE_MARK} {fa.UNREADABLE_MARK}"
    assert body[1] == fa.UNREADABLE_MARK  # unreadable line: marker, never the text
    assert body[2] == f"مبلغ 1250{fa.LOW_CONFIDENCE_MARK}"  # disputed: ASCII, marked
    assert "??" not in text
    assert "1 ناحیه" in text  # the not_recognised region is announced
    assert not re.search("[۰-۹٠-٩]", text)  # ASCII digits only


async def test_ocr_display_no_text_and_rotation_notice() -> None:
    (text,) = fa.ocr_result(make_result([], orientation=90), [])
    assert text.startswith("🔍 متنی در این تصویر شناسایی نشد.")
    assert "90 درجه" in text
    assert "📝" not in text


async def test_ocr_display_strips_bidi_controls_and_is_chunked() -> None:
    rlo = chr(0x202E)
    lines = [[(f"word{rlo}{i}", 0.95), ("x" * 30, 0.95)] for i in range(300)]
    texts = fa.ocr_result(make_result(lines), [])
    assert len(texts) > 1
    assert all(len(t) <= fa.MESSAGE_LIMIT for t in texts)
    assert all(rlo not in t for t in texts)
    joined = "\n".join(texts)
    assert all(f"word{i}" in joined for i in range(300))  # nothing lost between chunks


async def test_ocr_result_is_sent_in_chunks_and_logged_without_content(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    secret_line = [("محرمانه", 0.95), ("4111111111111111", 0.95)]
    ocr = make_result([secret_line] * 260)
    h.runner.outcome = JobOutcome("ok", metadata=META, duration_ms=12, ocr=ocr)
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    texts = h.session.texts()
    sent = [t for t in texts if "محرمانه" in t]
    assert len(sent) >= 2  # first chunk edits the status message, the rest are replies
    assert sent[0].startswith("✅ متن تصویر استخراج شد.")
    err = capsys.readouterr().err
    assert '"event":"ocr_finished"' in err
    assert '"lines":260' in err
    assert "محرمانه" not in err
    assert "4111111111111111" not in err
    assert "\\u0645" not in err  # not even escaped Persian text
    assert h.job_dirs() == []


async def test_metadata_reply_when_ocr_disabled(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith("✅ تصویر دریافت و بررسی اولیه شد.")
    assert "استخراج متن غیرفعال است" in final


# ------------------------------------------------------------------ Phase 4: quality report


async def test_quality_report_sent_and_logged_as_counts_only(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    from image_inspector.quality.result import CHECKS, QualityCheck, QualityIssue, QualityResult

    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    checks = tuple(QualityCheck(c, "possible" if c == "glare" else "ok") for c in CHECKS)
    glare = QualityIssue(
        "glare", "possible", "high", 0.5, "glare_text", "glare", ((3, 4, 30, 40),), {"area": 0.1}
    )
    quality = QualityResult(1, "ok", 40, 80, checks, (glare,), 17)
    ocr = make_result([[("محرمانه", 0.95)]])
    h.runner.outcome = JobOutcome("ok", metadata=META, duration_ms=12, ocr=ocr, quality=quality)
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert "احتمال بازتاب نور" in final
    assert "قطعی نیست" in final
    err = capsys.readouterr().err
    line = next(x for x in err.splitlines() if '"event":"quality_finished"' in x)
    for fragment in ('"issues":1', '"detected":0', '"possible":1', '"max_severity":"high"',
                     '"quality_ms":17', '"status":"ok"'):  # fmt: skip
        assert fragment in line
    assert "glare" not in line
    assert "0.1" not in line
