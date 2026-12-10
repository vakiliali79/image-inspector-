"""Bot core with a mocked Telegram session (no network): commands, intake, limits,
errors, cleanup and privacy (ACCEPTANCE_CRITERIA Phase 2)."""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetFile, SendMessage

from image_inspector.bot import app as app_module
from image_inspector.bot import messages_fa as fa
from image_inspector.bot import vision_fa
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
from image_inspector.errors import ErrorCode, VisionError
from image_inspector.logging_setup import configure_logging
from image_inspector.queue.idempotency import KeyedHashes
from image_inspector.queue.usage_limits import UsageLimits
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database, UserSettings
from image_inspector.vision.client import VisionResult
from image_inspector.workers.protocol import ImageMetadata
from image_inspector.workers.supervisor import JobOutcome
from tests.support import images
from tests.support.fake_telegram import (
    TOKEN,
    FakeSession,
    callback_update,
    message_update,
    network_error,
)

pytestmark = pytest.mark.asyncio

META = ImageMetadata("JPEG", 40, 80, 80, 40, 6, True, 1, 5)
PREPARED = b"\xff\xd8\xff\xe0fake-jpeg"
SECRET_CARD = "6037-9975-1234-5678"
# A free-text answer as DeepSeek writes it: Persian, multiline, original digits.
ANSWER = (
    "این تصویر یک رسید انتقال کارت به کارت از بانک ملی است.\n"
    "مبلغ: ۲۱٬۱۲۵٬۰۰۰ ریال\n"
    "کارت مبدأ: 6037-99**-****-1234\n"
    f"کارت مقصد: {SECRET_CARD}\n"
    "شمارهٔ پیگیری: ۱۲۳؟ (بخشی ناخوانا)\n"
    "<b>متن</b> & سایر"
)


class FakeVision:
    """Stands in for DeepSeekVision: records the images and returns a fixed result."""

    def __init__(self) -> None:
        self.images: list[bytes] = []
        self.error: ErrorCode | None = None
        self.result = VisionResult(ANSWER)
        self.block: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.stops: list[Callable[[], bool] | None] = []
        self.review_result = VisionResult(REVIEW_JSON)
        self.review_error: ErrorCode | None = None
        self.reviews: list[str] = []

    async def analyse(
        self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        self.images.append(image_jpeg)
        self.stops.append(stop)
        self.started.set()
        if self.block is not None:
            await self.block.wait()
        if self.error is not None:
            raise VisionError(self.error)
        return self.result

    async def review(
        self, image_jpeg: bytes, raw_text: str, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        self.reviews.append(raw_text)
        if self.review_error is not None:
            raise VisionError(self.review_error)
        return self.review_result


# A pass-2 answer consistent with ANSWER (values exactly as in pass 1).
REVIEW = {
    "corrected_text": "این تصویر یک رسید انتقال کارت به کارت از بانک ملی است.",
    "corrections": [],
    "uncertain": ["شمارهٔ پیگیری بخشی ناخواناست"],
    "suspicious_numbers": [],
    "records": [
        {"kind": "receipt", "fields": [{"name": "amount", "value": "۲۱٬۱۲۵٬۰۰۰ ریال",
         "status": "readable", "evidence": "مبلغ: ۲۱٬۱۲۵٬۰۰۰ ریال"}],
         "classification": {"receipt_category": "card_to_card"}},
        {"kind": "card", "fields": [{"name": "card_number", "value": "6037-99**-****-1234",
         "status": "masked", "evidence": "کارت مبدأ: 6037-99**-****-1234"}],
         "classification": {"card_role": "source", "card_visibility": "masked"},
         "evidence": {"role": "کارت مبدأ"}},
    ],
    "quality": {"processing_status": "partially_readable", "issues": []},
}  # fmt: skip
REVIEW_JSON = json.dumps(REVIEW, ensure_ascii=False)


CORRELATION_RE = re.compile(r"کد پیگیری: [0-9a-f]{16}$")


class FakeRunner:
    """Stands in for WorkerSupervisor: owns and deletes the job dir like the real one."""

    def __init__(self, temp: TempStorage) -> None:
        self.temp = temp
        self.outcome = JobOutcome("ok", metadata=META, duration_ms=12, image=PREPARED)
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
    vision: FakeVision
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
        vision = FakeVision()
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
            vision=vision,
            scheduler=app_module.scheduler(settings),
            limits=UsageLimits(app_module.limit_config(settings), db.usage_window),
            hashes=KeyedHashes(settings.pseudonym_key.get_secret_value().encode()),
        )
        session = FakeSession()
        harness = Harness(
            build_dispatcher(ctx), Bot(TOKEN, session=session), session, runner, vision, ctx, temp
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
    assert texts[3] == fa.ANALYSING
    assert "پردازشگر تصویر" in texts[3]
    assert "DeepSeek" not in texts[3]  # the processing message names no provider
    assert texts[4].startswith("<b>🧾")
    assert "private caption text" not in "".join(texts)
    assert h.runner.inputs == [data]  # the largest photo size was downloaded
    assert h.vision.images == [PREPARED]  # the prepared image went to the vision client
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


async def test_bounded_queue_per_user_and_global(make_harness: Factory) -> None:
    """P8 (Plan §19.2): per-user and global queue capacity are refused at intake with a
    clear message; a user's second image is queued, not refused, below the user cap."""
    h = await _h(make_harness, QUEUE_CAPACITY="2", USER_QUEUE_CAPACITY="1")
    h.session.files["d"] = images.make_image("PNG")
    h.runner.block = asyncio.Event()
    doc = ("d", "image/png", None, "x.png")
    first = asyncio.create_task(h.feed(message_update(document=doc, user_id=1)))
    await asyncio.wait_for(h.runner.started.wait(), 5)
    await h.feed(message_update(document=doc, user_id=1))
    assert h.session.texts()[-1] == fa.error(ErrorCode.USER_QUEUE_FULL, None)
    second = asyncio.create_task(h.feed(message_update(document=doc, user_id=2)))
    await asyncio.sleep(0.2)
    await h.feed(message_update(document=doc, user_id=3))
    assert h.session.texts()[-1] == fa.error(ErrorCode.QUEUE_FULL, None)
    h.runner.block.set()
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert h.ctx.scheduler.unfinished() == 0
    assert h.job_dirs() == []


async def test_provider_queue_shows_position(make_harness: Factory) -> None:
    h = await _h(make_harness, PROVIDER_CONCURRENCY="1")
    h.session.files["d"] = images.make_image("PNG")
    h.vision.block = asyncio.Event()
    doc = ("d", "image/png", None, "x.png")
    first = asyncio.create_task(h.feed(message_update(document=doc, user_id=1)))
    await asyncio.wait_for(h.vision.started.wait(), 5)
    second = asyncio.create_task(h.feed(message_update(document=doc, user_id=2)))
    for _ in range(50):
        if fa.queued(1) in h.session.texts():
            break
        await asyncio.sleep(0.02)
    assert fa.queued(1) in h.session.texts()
    assert len(h.vision.images) == 1  # the second job waits for the provider slot
    h.vision.block.set()
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert len(h.vision.images) == 2
    assert h.ctx.scheduler.unfinished() == 0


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
    # edits failed, so the results were sent as new messages instead
    assert any(t.startswith("<b>🧾") for t in h.session.texts())
    assert h.session.texts()[-1].startswith("<b>🧠")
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
                assert final.startswith("<b>🧠")  # Section 2 last (Plan §3.3)
                assert h.vision.images[-1].startswith(b"\xff\xd8\xff")
            else:
                assert final == fa.error(code, None), name
            assert h.job_dirs() == []
    finally:
        await supervisor.shutdown(grace=0)
    assert list(h.temp.workers_dir.iterdir()) == []


# ------------------------------------------------------------------ DeepSeek result


async def test_vision_result_rendered_in_persian(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    section1 = next(t for t in h.session.texts() if t.startswith("<b>🧾"))
    final = h.session.texts()[-1]
    # The model's text is shown as written: lines, original digits, masks, markers.
    assert "مبلغ: ۲۱٬۱۲۵٬۰۰۰ ریال\nکارت مبدأ: 6037-99**-****-1234" in section1
    assert "۱۲۳؟ (بخشی ناخوانا)" in section1
    assert "&lt;b&gt;متن&lt;/b&gt; &amp; سایر" in section1  # escaped, not markup
    assert "تأییدنشده" not in section1  # the disclaimer comes last, after Section 2
    assert "تأییدنشده" in final
    stats = await h.ctx.db.user_stats(h.user_key())
    assert stats.images == 1


@pytest.mark.parametrize(
    "code",
    [
        ErrorCode.VISION_NOT_CONFIGURED,
        ErrorCode.VISION_AUTH,
        ErrorCode.VISION_BALANCE,
        ErrorCode.VISION_RATE_LIMITED,
        ErrorCode.VISION_TIMEOUT,
        ErrorCode.VISION_NETWORK,
        ErrorCode.VISION_UNAVAILABLE,
        ErrorCode.VISION_REJECTED,
        ErrorCode.VISION_IMAGE_TOO_LARGE,
        ErrorCode.VISION_REFUSED,
        ErrorCode.VISION_BAD_RESPONSE,
    ],
)
async def test_vision_errors_map_to_persian_messages(
    make_harness: Factory, code: ErrorCode
) -> None:
    h = await _h(make_harness)
    h.vision.error = code
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    final = h.session.texts()[-1]
    assert final.startswith(fa.ERRORS[code])
    assert bool(CORRELATION_RE.search(final)) == (code in fa.SHOW_REFERENCE)
    assert h.job_dirs() == []
    stats = await h.ctx.db.user_stats(h.user_key())
    assert stats.errors == 1


async def test_vision_attachments_and_logs_without_content(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    from aiogram.methods import SendDocument

    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    await h.ctx.db.set_settings(h.user_key(), UserSettings("full", True, True))
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    documents = [c for c in h.session.calls if isinstance(c, SendDocument)]
    assert len(documents) == 1
    err = capsys.readouterr().err
    assert '"event":"report_built"' in err
    assert SECRET_CARD not in err
    assert "۲۱٬۱۲۵٬۰۰۰" not in err


async def test_long_answer_is_split_within_telegram_limits(make_harness: Factory) -> None:
    from image_inspector.report.layout import utf16_len

    h = await _h(make_harness)
    h.vision.result = VisionResult("\n".join(f"سطر {i}: " + "متن " * 60 for i in range(60)))
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))
    sent = [t for t in h.session.texts() if t not in (fa.RECEIVING, fa.PROCESSING, fa.ANALYSING)]
    assert len(sent) > 1
    assert all(0 < utf16_len(text) <= 4096 for text in sent)
    joined = "\n".join(sent)
    assert "سطر 0: " in joined
    assert "سطر 59: " in joined  # nothing summarised away
    assert sent[-1].endswith(vision_fa.DISCLAIMER)


async def test_no_provider_name_in_any_telegram_reply(make_harness: Factory) -> None:
    """End to end: success with attachment, every vision error, commands and settings."""
    from aiogram.methods import SendDocument

    from tests.test_user_texts_no_provider import PROVIDER_RE

    h = await _h(make_harness)
    for command in ("/start", "/help", "/settings", "/stats", "hello"):
        await h.feed(message_update(text=command))
    h.session.files["d"] = images.make_image("PNG")
    codes = [None, *(c for c in ErrorCode if c.name.startswith("VISION_"))]
    for i, code in enumerate(codes):
        settings = UserSettings("full", True, True)  # attach the .txt report too
        await h.ctx.db.set_settings(h.user_key(200 + i), settings)
        h.vision.error = code
        await h.feed(message_update(document=("d", "image/png", None, "x.png"), user_id=200 + i))
    texts = h.session.texts()
    assert len(texts) > len(codes)
    documents = [c for c in h.session.calls if isinstance(c, SendDocument)]
    assert documents
    texts += [d.caption or "" for d in documents]
    texts += [d.document.data.decode("utf-8") for d in documents]  # type: ignore[union-attr]
    assert [t for t in texts if PROVIDER_RE.search(t)] == []
