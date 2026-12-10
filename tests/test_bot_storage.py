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
    CB_JOB_CANCEL,
    CB_JOB_REANALYSE,
    CB_TR_EMPTY,
    CB_TR_EMPTY_YES,
    CB_TR_PURGE,
    CB_TR_PURGE_YES,
    CB_TR_RESTORE,
    BotContext,
    resume_jobs,
)
from image_inspector.bot.limits import AdmissionControl
from image_inspector.clock import TEST_CLOCK_ENV
from image_inspector.config import load_settings
from image_inspector.errors import ErrorCode
from image_inspector.queue.idempotency import KeyedHashes
from image_inspector.queue.usage_limits import LimitConfig, UsageLimits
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
        limits=UsageLimits(LimitConfig(), db.usage_window),
        hashes=KeyedHashes(settings.pseudonym_key.get_secret_value().encode()),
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
    assert h.session.texts()[-1].startswith("<b>🧠")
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
        "callback_query:on_job_button", "callback_query:on_settings_button",
        "message:on_stats", "message:on_deleted",
        "callback_query:on_item_button", "message:on_photo", "message:on_document",
        "message:on_other",
    ])  # fmt: skip
    # Non-message updates (inline queries, chat members, payments, ...) have no handler.
    for observer_name in ("inline_query", "pre_checkout_query", "shipping_query",
                          "chosen_inline_result", "chat_member", "my_chat_member"):  # fmt: skip
        assert getattr(router, observer_name).handlers == []


# ------------------------------------------------------------------ P8: queue and idempotency


def _jobs(h: BotHarness) -> list[tuple[str, str, str | None]]:
    rows = (
        _vault(h)
        .conn.execute("SELECT stage, status, reused_from FROM processing_jobs ORDER BY queued_at")
        .fetchall()
    )
    return [(str(r[0]), str(r[1]), r[2]) for r in rows]


async def test_redelivered_update_creates_one_job(bot: BotHarness) -> None:
    h = bot
    h.session.files["p"] = images.make_jpeg_with_exif()
    update = message_update(document=("p", "image/jpeg", None, "x.jpg"))
    await h.feed(update)
    sent = len(h.session.calls)
    await h.feed(update)  # the same Telegram message delivered again: a silent no-op
    assert len(h.vision.images) == 1
    assert len(await h.ctx.db.run(lambda: _jobs(h))) == 1
    assert len(h.session.calls) == sent
    # After a restart (empty in-memory set) the stored source key still refuses it.
    h.ctx.seen = type(h.ctx.seen)()
    await h.feed(update)
    assert len(h.vision.images) == 1
    assert len(await h.ctx.db.run(lambda: _jobs(h))) == 1


async def test_identical_bytes_reuse_previous_result_without_request(bot: BotHarness) -> None:
    h = bot
    image_id = await _send_photo(h)
    await h.feed(message_update(document=("p", "image/jpeg", None, "again.jpg")))
    assert len(h.vision.images) == 1  # no second provider request
    assert any(fa.DUPLICATE_REUSED in t for t in h.session.texts())
    assert CB_JOB_REANALYSE + image_id in _markups(h)
    count = await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key()))
    assert count == (1, 0)  # no second copy stored
    # An explicit re-analysis is a new job and a new request.
    await h.feed(callback_update(CB_JOB_REANALYSE + image_id))
    for task in list(h.ctx.background):
        await task
    assert len(h.vision.images) == 2
    stages = [s for s, _, _ in await h.ctx.db.run(lambda: _jobs(h))]
    assert stages == ["completed", "completed"]


async def test_request_job_counted_for_limits(bot: BotHarness) -> None:
    h = bot
    await _send_photo(h)
    stats = await h.ctx.db.usage_window(h.user_key(), "2000-01-01", "2999-12-31")
    assert stats[0] == 1  # one request job counted for the limits


async def test_cancel_in_flight_keeps_result(bot: BotHarness) -> None:
    import asyncio

    h = bot
    h.session.files["p"] = images.make_jpeg_with_exif()
    h.vision.block = asyncio.Event()
    feeding = asyncio.create_task(
        h.feed(message_update(document=("p", "image/jpeg", None, "x.jpg")))
    )
    await asyncio.wait_for(h.vision.started.wait(), 5)
    job_id = next(d.removeprefix(CB_JOB_CANCEL) for d in _markups(h) if d.startswith(CB_JOB_CANCEL))
    await h.feed(callback_update(CB_JOB_CANCEL + job_id))
    assert h.session.sent(AnswerCallbackQuery)[-1].text == fa.CANCEL_IN_FLIGHT
    stop = h.vision.stops[-1]
    assert stop is not None
    assert stop()  # the client is told not to retry
    h.vision.block.set()
    await asyncio.wait_for(feeding, 10)
    assert any(fa.CANCELLED_RESULT_HEADER in t for t in h.session.texts())
    assert len(await h.ctx.db.run(lambda: _jobs(h))) == 1  # the result is still recorded


async def test_crash_recovery_never_resends_interrupted(bot: BotHarness) -> None:
    h = bot
    vault = _vault(h)
    user = h.user_key()

    def seed() -> tuple[str, str]:
        common = dict(source="document", fmt="JPEG", width=10, height=10, thumb=b"t")
        _, sent_job = vault.store_image(user, original=b"a", prepared=b"pa", **common)
        vault.set_stage(user, sent_job, "pass1")  # the request may have been sent
        _, queued_job = vault.store_image(user, original=b"b", prepared=b"pb", **common)
        return sent_job, queued_job

    sent_job, queued_job = await h.ctx.db.run(seed)
    requeued, interrupted = await resume_jobs(h.ctx)
    assert (requeued, interrupted) == (1, 1)
    for task in list(h.ctx.background):
        await task
    assert h.vision.images == [b"pb"]  # only the never-sent job is processed
    assert await h.ctx.db.run(lambda: vault.job_state(user, sent_job)) == (
        "interrupted",
        "interrupted",
    )
    state = await h.ctx.db.run(lambda: vault.job_state(user, queued_job))
    assert state is not None
    assert state[0] == "completed"


async def test_two_simultaneous_duplicates_make_one_request(bot: BotHarness) -> None:
    import asyncio

    h = bot
    h.session.files["p"] = images.make_jpeg_with_exif()
    h.vision.block = asyncio.Event()
    first = asyncio.create_task(h.feed(message_update(document=("p", "image/jpeg", None, "a.jpg"))))
    await asyncio.wait_for(h.vision.started.wait(), 5)
    second = asyncio.create_task(
        h.feed(message_update(document=("p", "image/jpeg", None, "b.jpg")))
    )
    for _ in range(100):
        if fa.WAITING_FOR_DUPLICATE in h.session.texts():
            break
        await asyncio.sleep(0.02)
    assert fa.WAITING_FOR_DUPLICATE in h.session.texts()
    h.vision.block.set()
    await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert len(h.vision.images) == 1
    assert any(fa.DUPLICATE_REUSED in t for t in h.session.texts())
    assert await h.ctx.db.run(lambda: _vault(h).count_images(h.user_key())) == (1, 0)


# ------------------------------------------------------------------ P9: pass 2


def _one(h: BotHarness, sql: str, *params: object) -> list[tuple[object, ...]]:
    return [tuple(r) for r in _vault(h).conn.execute(sql, params).fetchall()]


async def test_two_sections_and_pass2_persisted_separately(bot: BotHarness) -> None:
    from image_inspector.vision.client import AttemptUsage, VisionResult

    h = bot
    h.vision.result = VisionResult(ANSWER, attempts=(AttemptUsage(1, "ok", 5),))  # unknown usage
    h.vision.review_result = dataclasses.replace(
        h.vision.review_result,
        attempts=(AttemptUsage(1, "ok", 7, prompt_tokens=100, completion_tokens=50,
                               total_tokens=150),),
    )  # fmt: skip
    image_id = await _send_photo(h)
    texts = h.session.texts()
    s1 = next(i for i, t in enumerate(texts) if t.startswith("<b>🧾"))
    s2 = next(i for i, t in enumerate(texts) if t.startswith("<b>🧠"))
    assert s1 < s2 == len(texts) - 1  # Section 2 last
    final = texts[-1]
    assert fa.PASS1_LABEL in final and fa.PASS2_LABEL in final  # noqa: PT018
    assert "ورودی نامشخص" in final  # unknown usage never shown as 0
    assert "تأییدنشده" in final
    assert h.vision.reviews == [ANSWER]  # the complete pass-1 text went to pass 2
    vault = _vault(h)
    job = await h.ctx.db.run(lambda: _one(h, "SELECT id, stage, pass2_state FROM processing_jobs"))
    assert job[0][1:] == ("completed", "ok")
    raw = await h.ctx.db.run(lambda: vault.read_extraction(h.user_key(), str(job[0][0])))
    assert raw == ANSWER  # pass 1 never overwritten
    rows = await h.ctx.db.run(
        lambda: _one(h, "SELECT status, prompt_version FROM correction_results")
    )
    assert rows == [("ok", "pass2-v1")]
    kinds = await h.ctx.db.run(lambda: _one(h, "SELECT kind FROM records ORDER BY ordinal"))
    assert kinds == [("receipt",), ("card",)]
    cls = await h.ctx.db.run(
        lambda: _one(
            h,
            "SELECT dimension, value, source, is_current, confidence_kind"
            " FROM classifications ORDER BY dimension",
        )
    )
    assert ("card_role", "source", "ai_pass2", 1, "unavailable") in cls  # evidence in pass 1
    usage = await h.ctx.db.run(
        lambda: _one(h, "SELECT pass, input_tokens FROM token_usage ORDER BY pass")
    )
    assert usage == [("correction", 100), ("extraction", None)]  # unknown is NULL
    versions = await h.ctx.db.run(lambda: _one(h, "SELECT version, source FROM field_versions"))
    assert set(versions) == {(1, "ai_pass2")}
    review = await h.ctx.db.run(
        lambda: _one(
            h,
            "SELECT manual_review_required FROM review_states"
            " WHERE subject_type = 'image' AND subject_id = ?",
            image_id,
        )
    )
    assert review == [(1,)]  # partially readable → manual review


@pytest.mark.parametrize(
    ("error", "answer", "reason", "state"),
    [
        (ErrorCode.VISION_TIMEOUT, None, "api_timeout", "failed"),
        (ErrorCode.VISION_RATE_LIMITED, None, "api_rate_limit", "failed"),
        (ErrorCode.VISION_REFUSED, None, "api_refused", "failed"),
        (None, "not json at all", "api_bad_response", "unusable"),
        (None, '{"corrected_text": "x", "records": [', "api_bad_response", "unusable"),
    ],
)
async def test_pass2_failure_keeps_section1(
    bot: BotHarness, error: ErrorCode | None, answer: str | None, reason: str, state: str
) -> None:
    from image_inspector.review.render import FAILED
    from image_inspector.vision.client import VisionResult

    h = bot
    h.vision.review_error = error
    if answer is not None:
        h.vision.review_result = VisionResult(answer)
    await _send_photo(h)
    texts = h.session.texts()
    assert any(t.startswith("<b>🧾") and "مبلغ" in t for t in texts)
    assert FAILED in texts[-1]
    assert "تأییدنشده" in texts[-1]
    q = await h.ctx.db.run(
        lambda: _one(h, "SELECT processing_status, technical_reason FROM quality_assessments")
    )
    assert q == [("processing_failed", reason)]  # technical, never a quality issue
    assert await h.ctx.db.run(lambda: _one(h, "SELECT COUNT(*) FROM records")) == [(0,)]
    job = await h.ctx.db.run(lambda: _one(h, "SELECT status, pass2_state FROM processing_jobs"))
    assert job == [("ok", state)]


async def test_stats_shows_the_needs_review_count(bot: BotHarness) -> None:
    h = bot
    await h.feed(message_update(text="/stats"))
    assert "تصاویر نیازمند بازبینی: 0" in h.session.texts()[-1]
    h.vision.review_error = ErrorCode.VISION_TIMEOUT  # a pass-2 failure needs manual review
    await _send_photo(h)
    await h.feed(message_update(text="/stats"))
    assert "تصاویر نیازمند بازبینی: 1" in h.session.texts()[-1]


async def test_cancel_during_pass1_starts_no_pass2(bot: BotHarness) -> None:
    import asyncio

    h = bot
    h.session.files["p"] = images.make_jpeg_with_exif()
    h.vision.block = asyncio.Event()
    feeding = asyncio.create_task(
        h.feed(message_update(document=("p", "image/jpeg", None, "x.jpg")))
    )
    await asyncio.wait_for(h.vision.started.wait(), 5)
    job_id = next(d.removeprefix(CB_JOB_CANCEL) for d in _markups(h) if d.startswith(CB_JOB_CANCEL))
    await h.feed(callback_update(CB_JOB_CANCEL + job_id))
    h.vision.block.set()
    await asyncio.wait_for(feeding, 10)
    assert h.vision.reviews == []  # D15: no later stage
    job = await h.ctx.db.run(lambda: _one(h, "SELECT pass2_state FROM processing_jobs"))
    assert job == [("skipped",)]


async def test_crash_between_passes_is_interrupted(bot: BotHarness) -> None:
    h = bot
    vault = _vault(h)
    user = h.user_key()

    def seed() -> str:
        common = dict(source="document", fmt="JPEG", width=10, height=10, thumb=b"t")
        _, job = vault.store_image(user, original=b"a", prepared=b"pa", **common)
        vault.set_stage(user, job, "pass1")
        vault.record_extraction(user, job, ANSWER)
        vault.set_stage(user, job, "pass2")  # pass 2 was sent when the process died
        return str(job)

    job = await h.ctx.db.run(seed)
    assert await resume_jobs(h.ctx) == (0, 1)
    assert h.vision.images == []  # never re-sent
    assert await h.ctx.db.run(lambda: vault.read_extraction(user, job)) == ANSWER
    state = await h.ctx.db.run(
        lambda: _one(h, "SELECT stage, pass1_state, pass2_state FROM processing_jobs")
    )
    assert state == [("interrupted", "ok", "sent")]


async def test_review_pass_can_be_disabled(bot: BotHarness) -> None:
    h = bot
    h.ctx.settings = h.ctx.settings.model_copy(update={"review_pass_enabled": False})
    await _send_photo(h)
    assert h.vision.reviews == []
    assert h.session.texts()[-1].startswith("<b>🧾")


# ------------------------------------------------------------------ P11: API job actions


async def test_bot_runs_retries_and_cancels_recorded_by_the_api(bot: BotHarness) -> None:
    import asyncio

    from image_inspector.bot.handlers import sync_api_jobs

    h = bot
    image_id = await _send_photo(h)
    calls_before = len(h.vision.images)
    vault = _vault(h)
    uk = h.user_key()
    # A retry recorded by the API process: the bot admits and runs it (no Telegram reply).
    job = await h.ctx.db.run(lambda: vault.create_job(uk, image_id, requested_by="api"))
    assert await sync_api_jobs(h.ctx) == (1, 0)
    await asyncio.wait_for(asyncio.gather(*list(h.ctx.background)), 10)
    assert len(h.vision.images) == calls_before + 1
    state = await h.ctx.db.run(lambda: vault.job_state(uk, job))
    assert state == ("completed", "ok")
    assert await sync_api_jobs(h.ctx) == (0, 0)  # nothing twice
    # A cancel recorded by the API for a job still queued: cancelled, never sent.
    job2 = await h.ctx.db.run(lambda: vault.create_job(uk, image_id, requested_by="api"))
    await h.ctx.db.run(lambda: vault.request_cancel(uk, job2))
    assert await sync_api_jobs(h.ctx) == (0, 1)
    assert await h.ctx.db.run(lambda: vault.job_state(uk, job2)) == ("cancelled", "cancelled")
    assert len(h.vision.images) == calls_before + 1
