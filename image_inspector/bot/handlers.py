"""aiogram 3 routers, middlewares and the image flow (FR-BOT-01..14).

Privacy: handlers never log, store or echo message text, captions, file names, file
IDs or raw Telegram user IDs. The raw user ID is used only for the access check and
to derive the pseudonymous ``user_key``; it is never passed further.
"""

import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
    User,
)

from image_inspector.bot import messages_fa as fa
from image_inspector.bot import report_fa
from image_inspector.bot.intake import INPUT_NAME, download_to_job, precheck
from image_inspector.bot.limits import AdmissionControl
from image_inspector.classify.result import ClassificationResult
from image_inspector.config import Settings
from image_inspector.errors import ErrorCode, ImageRejectedError, StorageError
from image_inspector.log_fields import (
    ERROR_CODE_FIELD,
    EXCEPTION_TYPE_FIELD,
    BoolField,
    EnumField,
    IntField,
)
from image_inspector.logging_setup import (
    correlation_scope,
    declare_event,
    get_correlation_id,
    log_event,
)
from image_inspector.ocr.result import OcrResult
from image_inspector.quality.result import QualityResult
from image_inspector.report.model import build_report
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import AsyncDatabase, EventStatus, UserSettings
from image_inspector.workers.supervisor import JobOutcome

logger = logging.getLogger(__name__)

# aiogram's exception class names are fixed identifiers, safe to log.
_AIOGRAM_ERRORS: Final[frozenset[str]] = frozenset(
    {
        "AiogramError",
        "TelegramAPIError",
        "TelegramNetworkError",
        "TelegramRetryAfter",
        "TelegramMigrateToChat",
        "TelegramBadRequest",
        "TelegramNotFound",
        "TelegramConflictError",
        "TelegramUnauthorizedError",
        "TelegramForbiddenError",
        "TelegramServerError",
        "RestartingTelegram",
        "TelegramEntityTooLarge",
        "ClientDecodeError",
    }
)
BOT_ERROR_TYPE_FIELD: Final[EnumField] = EnumField(EXCEPTION_TYPE_FIELD.values | _AIOGRAM_ERRORS)
ImageKind = Literal["photo", "document"]
_STAGES: Final[frozenset[str]] = frozenset({"precheck", "admission", "download", "worker"})

declare_event("update_failed", error_type=BOT_ERROR_TYPE_FIELD)
declare_event("telegram_call_failed", error_type=BOT_ERROR_TYPE_FIELD)
declare_event("access_denied")
declare_event("image_received", kind=EnumField({"photo", "document"}))
declare_event("image_rejected", stage=EnumField(_STAGES), error_code=ERROR_CODE_FIELD)
declare_event("storage_failed", error_code=ERROR_CODE_FIELD)
declare_event("user_data_deleted", wal_cleared=BoolField())
declare_event("db_wal_checkpoint_pending")
# Phase 3: OCR counts and timing only (ocr/result.py limits bound every count).
declare_event(
    "ocr_finished",
    lines=IntField(0, 400),
    words=IntField(0, 60_000),
    low_confidence_lines=IntField(0, 400),
    unreadable_regions=IntField(0, 400),
    orientation=IntField(0, 270),
    text_detected=BoolField(),
    truncated=BoolField(),
    ocr_ms=IntField(0, 3_600_000),
)
# Phase 4: quality counts, the highest severity and timing (quality/result.py limits).
declare_event(
    "quality_finished",
    status=EnumField({"ok", "failed"}),
    issues=IntField(0, 32),
    detected=IntField(0, 32),
    possible=IntField(0, 32),
    max_severity=EnumField({"none", "low", "medium", "high", "critical"}),
    quality_ms=IntField(0, 3_600_000),
)
# Phase 5: classification status, whether a class was decided, and timing. The label is
# deliberately not logged: it describes what the image shows (PHASE_5.md §7).
declare_event(
    "classification_finished",
    status=EnumField({"ok", "failed"}),
    decided=BoolField(),
    classify_ms=IntField(0, 3_600_000),
)
# Phase 6: report shape only (detail level, message count, why a TXT was attached).
# Never the report, its text, scores or the label.
declare_event(
    "report_built",
    detail=EnumField({"short", "full"}),
    messages=IntField(1, 50),
    txt=EnumField({"none", "long", "requested"}),
)
declare_event("report_failed", error_type=BOT_ERROR_TYPE_FIELD)


def _error_type(exc: BaseException) -> str:
    return type(exc).__name__


class JobRunner(Protocol):
    async def run_job(self, job_dir: Path, input_name: str) -> JobOutcome: ...


@dataclass
class BotContext:
    settings: Settings
    pseudonymizer: Pseudonymizer
    db: AsyncDatabase
    runner: JobRunner
    temp: TempStorage
    admission: AdmissionControl
    # Job dirs created by handlers and not yet finished (skipped by the stale sweep).
    active_jobs: set[Path] = field(default_factory=set)


# ------------------------------------------------------------------ safe Telegram calls


async def _safe(call: Awaitable[Any]) -> Any:
    """Await a Telegram call; on a Telegram error, log the class name only."""
    try:
        return await call
    except TelegramAPIError as exc:
        log_event(logger, logging.WARNING, "telegram_call_failed", error_type=_error_type(exc))
        return None


async def _reply(message: Message, text: str, **kwargs: Any) -> Message | None:
    result = await _safe(message.answer(text, **kwargs))
    return result if isinstance(result, Message) else None


async def _edit(status: Message | None, chat: Message, text: str, **kwargs: Any) -> None:
    if status is not None:
        ok = await _safe(status.edit_text(text, **kwargs))
        if ok is not None:
            return
    await _reply(chat, text, **kwargs)


# ------------------------------------------------------------------ middlewares


class CorrelationAndErrorBoundary(BaseMiddleware):
    """Outer update middleware: one correlation ID per update; no exception escapes.

    Users never see stack traces: an unexpected error is logged (exception class name
    only) and answered with a fixed Persian message plus the correlation ID.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        with correlation_scope() as correlation_id:
            try:
                return await handler(event, data)
            except Exception as exc:
                log_event(logger, logging.ERROR, "update_failed", error_type=_error_type(exc))
                chat: Chat | None = data.get("event_chat")
                bot: Bot | None = data.get("bot")
                if chat is not None and bot is not None and chat.type == ChatType.PRIVATE:
                    await _safe(
                        bot.send_message(chat.id, fa.error(ErrorCode.INTERNAL, correlation_id))
                    )
                return None


class AccessControl(BaseMiddleware):
    """Private chats only; optional allow-list (FR-BOT-12). Bots are ignored."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        chat: Chat | None = data.get("event_chat")
        if user is None or user.is_bot:
            return None
        if chat is not None and chat.type != ChatType.PRIVATE:
            return None  # groups and channels are ignored silently
        if not self._settings.is_allowed(user.id):
            log_event(logger, logging.INFO, "access_denied")
            text = fa.error(ErrorCode.ACCESS_DENIED, None)
            if isinstance(event, Message):
                await _reply(event, text)
            elif isinstance(event, CallbackQuery):
                await _safe(event.answer(text, show_alert=True))
            return None
        return await handler(event, data)


# ------------------------------------------------------------------ keyboards

CB_DETAIL: Final[str] = "s:detail"
CB_TXT: Final[str] = "s:txt"
CB_LOW: Final[str] = "s:low"
CB_DELETE: Final[str] = "s:del"
CB_DELETE_YES: Final[str] = "s:del:yes"
CB_DELETE_NO: Final[str] = "s:del:no"
SETTINGS_CALLBACKS: Final[frozenset[str]] = frozenset(
    {CB_DETAIL, CB_TXT, CB_LOW, CB_DELETE, CB_DELETE_YES, CB_DELETE_NO}
)


def settings_keyboard(settings: UserSettings) -> InlineKeyboardMarkup:
    def button(text: str, data: str) -> list[InlineKeyboardButton]:
        return [InlineKeyboardButton(text=text, callback_data=data)]

    return InlineKeyboardMarkup(
        inline_keyboard=[
            button(fa.btn_detail(settings.detail == "full"), CB_DETAIL),
            button(fa.btn_attach_txt(settings.attach_txt), CB_TXT),
            button(fa.btn_low_conf(settings.low_conf_list), CB_LOW),
            button(fa.BTN_DELETE, CB_DELETE),
        ]
    )


def delete_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=fa.BTN_DELETE_YES, callback_data=CB_DELETE_YES),
                InlineKeyboardButton(text=fa.BTN_DELETE_NO, callback_data=CB_DELETE_NO),
            ]
        ]
    )


# ------------------------------------------------------------------ routers


def build_router() -> Router:
    router = Router(name="image_inspector")

    @router.message(CommandStart())
    async def on_start(message: Message) -> None:
        await _reply(message, fa.welcome())

    @router.message(Command("help"))
    async def on_help(message: Message, ctx: BotContext) -> None:
        s = ctx.settings
        await _reply(
            message,
            fa.help_text(
                max_mb=s.max_file_size_mb,
                max_megapixels=s.max_image_pixels // 1_000_000,
                min_side=s.min_image_side,
                per_minute=s.rate_limit_per_minute,
            ),
        )

    @router.message(Command("settings"))
    async def on_settings(message: Message, ctx: BotContext, event_from_user: User) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        current = await ctx.db.get_settings(user_key)
        await _reply(message, fa.SETTINGS_TITLE, reply_markup=settings_keyboard(current))

    @router.callback_query(F.data.in_(SETTINGS_CALLBACKS))
    async def on_settings_button(
        query: CallbackQuery, ctx: BotContext, event_from_user: User
    ) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        message = query.message if isinstance(query.message, Message) else None
        data = query.data
        if data == CB_DELETE:
            await _safe(query.answer())
            if message is not None:
                await _safe(message.edit_text(fa.DELETE_CONFIRM, reply_markup=delete_keyboard()))
            return
        if data == CB_DELETE_YES:
            deleted = await ctx.db.delete_user(user_key)
            log_event(logger, logging.INFO, "user_data_deleted", wal_cleared=deleted.wal_cleared)
            if not deleted.wal_cleared:
                # Rows are gone from the database; old page copies stay in the WAL until
                # the hourly maintenance checkpoint succeeds (storage/db.py docstring).
                log_event(logger, logging.WARNING, "db_wal_checkpoint_pending")
            # Only a cleared WAL counts as complete deletion; otherwise say what remains.
            reply = fa.DELETED if deleted.wal_cleared else fa.DELETED_WAL_PENDING
            await _safe(query.answer(reply))
            if message is not None:
                await _safe(message.edit_text(reply))
            return
        if data == CB_DELETE_NO:
            await _safe(query.answer(fa.DELETE_CANCELLED))
            if message is not None:
                await _safe(message.edit_text(fa.DELETE_CANCELLED))
            return
        current = await ctx.db.get_settings(user_key)
        if data == CB_DETAIL:
            new = UserSettings(
                "short" if current.detail == "full" else "full",
                current.attach_txt,
                current.low_conf_list,
            )
        elif data == CB_TXT:
            new = UserSettings(current.detail, not current.attach_txt, current.low_conf_list)
        else:
            new = UserSettings(current.detail, current.attach_txt, not current.low_conf_list)
        await ctx.db.set_settings(user_key, new)
        await _safe(query.answer(fa.SAVED))
        if message is not None:
            await _safe(message.edit_text(fa.SETTINGS_TITLE, reply_markup=settings_keyboard(new)))

    @router.message(Command("stats"))
    async def on_stats(message: Message, ctx: BotContext, event_from_user: User) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        own = await ctx.db.user_stats(user_key)
        text = fa.user_stats(
            images=own.images, errors=own.errors, average_ms=own.average_ms, days=own.days
        )
        if ctx.settings.is_admin(event_from_user.id):
            glob = await ctx.db.global_stats()
            text += fa.global_stats(
                images=glob.images,
                errors=glob.errors,
                average_ms=glob.average_ms,
                days=glob.days,
                users_with_settings=glob.active_users_with_settings,
            )
        await _reply(message, text)

    @router.message(F.photo)
    async def on_photo(message: Message, ctx: BotContext, bot: Bot, event_from_user: User) -> None:
        photo = message.photo[-1] if message.photo else None
        if photo is None:
            await _reply(message, fa.NOT_IMAGE_MESSAGE)
            return
        await process_image(
            message, ctx, bot, event_from_user.id,
            kind="photo", file_id=photo.file_id, file_size=photo.file_size, mime_type=None,
        )  # fmt: skip

    @router.message(F.document)
    async def on_document(
        message: Message, ctx: BotContext, bot: Bot, event_from_user: User
    ) -> None:
        document = message.document
        if document is None:  # pragma: no cover - guaranteed by the filter
            return
        await process_image(
            message, ctx, bot, event_from_user.id,
            kind="document", file_id=document.file_id, file_size=document.file_size,
            mime_type=document.mime_type or "application/octet-stream",
        )  # fmt: skip

    @router.message()
    async def on_other(message: Message) -> None:
        # Text, stickers, video, audio, voice, locations, ... (FR-BOT-14).
        await _reply(message, fa.NOT_IMAGE_MESSAGE)

    return router


# ------------------------------------------------------------------ image flow


async def _record(
    ctx: BotContext,
    user_key: str,
    status: EventStatus,
    code: ErrorCode | None,
    duration_ms: int,
) -> None:
    try:
        await ctx.db.record_job(user_key, status=status, error_code=code, duration_ms=duration_ms)
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    """What to send for a successful job (Phase 6): messages, their parse mode, and an
    optional ``.txt`` attachment. Built in memory only; never stored."""

    messages: list[str]
    parse_mode: str | None = None
    txt: bytes | None = None


def _facts(outcome: JobOutcome) -> list[str]:
    meta = outcome.metadata
    assert meta is not None  # noqa: S101 - "ok" always carries metadata
    return fa.image_facts(
        fmt=meta.format,
        width=meta.width,
        height=meta.height,
        original_width=meta.original_width,
        original_height=meta.original_height,
        rotated=(meta.width, meta.height) != (meta.original_width, meta.original_height),
        had_metadata=meta.had_metadata,
        frame_count=meta.frame_count,
    )


def _result_plan(outcome: JobOutcome, prefs: UserSettings) -> ReplyPlan:
    """The Phase 6 report when OCR ran (HTML, maybe a TXT), else the image facts.

    If building or rendering the report fails, the accepted Phase 5 plain-text reply is
    sent instead: the report reads the stage results and never modifies them, so the
    OCR, quality and classification results are still intact (PHASE_6.md §4)."""
    if outcome.metadata is None:  # pragma: no cover - "ok" always carries metadata
        return ReplyPlan([fa.error(ErrorCode.INTERNAL, get_correlation_id())])
    facts = _facts(outcome)
    if outcome.ocr is None:
        return ReplyPlan([fa.result(facts)])
    try:
        report = build_report(
            metadata=outcome.metadata,
            ocr=outcome.ocr,
            quality=outcome.quality,
            classification=outcome.classification,
            facts=facts,
            detail=prefs.detail,
            list_uncertain=prefs.low_conf_list,
        )
        rendered = report_fa.render(report, attach_txt=prefs.attach_txt)
    except Exception as exc:
        log_event(logger, logging.ERROR, "report_failed", error_type=_error_type(exc))
        fallback = fa.ocr_result(outcome.ocr, facts, outcome.quality, outcome.classification)
        return ReplyPlan(fallback)
    log_event(
        logger,
        logging.INFO,
        "report_built",
        detail=prefs.detail,
        messages=len(rendered.messages),
        txt=rendered.txt_reason,
    )
    return ReplyPlan(rendered.messages, "HTML", rendered.txt)


async def _prefs(ctx: BotContext, user_key: str) -> UserSettings:
    """The user's report settings; defaults if storage is unavailable."""
    try:
        return await ctx.db.get_settings(user_key)
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        return UserSettings()


async def process_image(
    message: Message,
    ctx: BotContext,
    bot: Bot,
    telegram_user_id: int,
    *,
    kind: ImageKind,
    file_id: str,
    file_size: int | None,
    mime_type: str | None,
) -> None:
    """Pre-check → admission → download → worker → reply. Always cleans up."""
    settings = ctx.settings
    user_key = ctx.pseudonymizer.user_key(telegram_user_id)
    log_event(logger, logging.INFO, "image_received", kind=kind)
    correlation_id = get_correlation_id()
    try:
        precheck(file_size=file_size, mime_type=mime_type, max_bytes=settings.max_file_size_bytes)
    except ImageRejectedError as exc:
        log_event(
            logger, logging.INFO, "image_rejected", stage="precheck", error_code=exc.code.value
        )
        await _record(ctx, user_key, "rejected", exc.code, 0)
        await _reply(message, fa.error(exc.code, correlation_id))
        return

    admission = ctx.admission.try_admit(user_key)
    if not admission.admitted:
        code = admission.error_code or ErrorCode.INTERNAL
        log_event(logger, logging.INFO, "image_rejected", stage="admission", error_code=code.value)
        await _reply(message, fa.error(code, correlation_id))
        return

    started = time.monotonic()
    job_dir: Path | None = None
    handed_over = False
    status: Message | None = None
    try:
        if kind == "photo":
            await _reply(message, fa.PHOTO_HINT)
        status = await _reply(message, fa.RECEIVING)
        await _safe(bot.send_chat_action(message.chat.id, ChatAction.TYPING))
        job_dir = ctx.temp.create_job_dir()
        ctx.active_jobs.add(job_dir)
        try:
            await download_to_job(
                bot,
                file_id=file_id,
                storage=ctx.temp,
                job_dir=job_dir,
                max_bytes=settings.max_file_size_bytes,
                timeout=float(settings.download_timeout_seconds),
            )
        except ImageRejectedError as exc:
            stage_status: EventStatus = (
                "download_failed" if exc.code is ErrorCode.DOWNLOAD_FAILED else "rejected"
            )
            log_event(
                logger, logging.INFO, "image_rejected", stage="download", error_code=exc.code.value
            )
            await _record(ctx, user_key, stage_status, exc.code, _ms(started))
            await _edit(status, message, fa.error(exc.code, correlation_id))
            return
        waiting = admission.position
        await _edit(status, message, fa.queued(waiting) if waiting > 0 else fa.PROCESSING)
        handed_over = True  # from here on the supervisor owns and deletes job_dir
        outcome = await ctx.runner.run_job(job_dir, INPUT_NAME)
        if outcome.status == "ok":
            await _record(ctx, user_key, "ok", None, outcome.duration_ms or _ms(started))
            if outcome.ocr is not None:
                _log_ocr(outcome.ocr)
            if outcome.quality is not None:
                _log_quality(outcome.quality)
            if outcome.classification is not None:
                _log_classification(outcome.classification)
            plan = _result_plan(outcome, await _prefs(ctx, user_key))
            first, *rest = plan.messages
            await _edit(status, message, first, parse_mode=plan.parse_mode)
            for text in rest:
                await _reply(message, text, parse_mode=plan.parse_mode)
            if plan.txt is not None:
                await _safe(
                    message.answer_document(
                        BufferedInputFile(plan.txt, filename=report_fa.TXT_NAME),
                        caption=report_fa.TXT_CAPTION,
                    )
                )
            return
        code = outcome.error_code or ErrorCode.INTERNAL
        log_event(logger, logging.INFO, "image_rejected", stage="worker", error_code=code.value)
        await _record(ctx, user_key, outcome.status, code, outcome.duration_ms or _ms(started))
        await _edit(status, message, fa.error(code, correlation_id))
    except Exception as exc:
        log_event(logger, logging.ERROR, "update_failed", error_type=_error_type(exc))
        await _edit(status, message, fa.error(ErrorCode.INTERNAL, correlation_id))
    finally:
        if job_dir is not None:
            ctx.active_jobs.discard(job_dir)
            if not handed_over:
                with contextlib.suppress(Exception):
                    ctx.temp.remove_dir(job_dir)
        ctx.admission.release(user_key)


def _log_ocr(ocr: OcrResult) -> None:
    """Counts and timings only: never text, boxes or anything derived from content."""
    log_event(
        logger,
        logging.INFO,
        "ocr_finished",
        lines=ocr.stats.line_count,
        words=ocr.stats.word_count,
        low_confidence_lines=ocr.stats.low_confidence_lines,
        unreadable_regions=ocr.stats.unreadable_regions,
        orientation=ocr.orientation_degrees,
        text_detected=ocr.text_detected,
        truncated=ocr.truncated,
        ocr_ms=ocr.duration_ms,
    )


def _log_quality(quality: QualityResult) -> None:
    """Counts, the highest severity and timing only: no boxes, metrics or content."""
    log_event(
        logger,
        logging.INFO,
        "quality_finished",
        status=quality.status,
        issues=len(quality.issues),
        detected=sum(1 for i in quality.issues if i.status == "detected"),
        possible=sum(1 for i in quality.issues if i.status == "possible"),
        max_severity=quality.max_severity or "none",
        quality_ms=quality.duration_ms,
    )


def _log_classification(result: ClassificationResult) -> None:
    """Status, decided flag and timing only: no label, scores, features or content."""
    log_event(
        logger,
        logging.INFO,
        "classification_finished",
        status=result.status,
        decided=result.decided,
        classify_ms=result.duration_ms,
    )


def _ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))
