"""aiogram 3 routers, middlewares and the image flow (FR-BOT-01..14).

Privacy: handlers never log, store or echo message text, captions, file names, file
IDs or raw Telegram user IDs. The raw user ID is used only for the access check and
to derive the pseudonymous ``user_key``; it is never passed further.
"""

import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
from image_inspector.bot import vision_fa
from image_inspector.bot.intake import INPUT_NAME, download_to_job, precheck
from image_inspector.bot.limits import AdmissionControl
from image_inspector.bot.storage_bridge import PricedAttempt, StorageBridge, price_only, totals
from image_inspector.config import Settings
from image_inspector.errors import ErrorCode, ImageRejectedError, StorageError, VisionError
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
from image_inspector.pricing import format_usd
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import AsyncDatabase, EventStatus, UserSettings
from image_inspector.storage.keys import KeysUnavailableError
from image_inspector.storage.vault import QuotaExceededError
from image_inspector.vision.client import AttemptUsage, VisionResult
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
_STAGES: Final[frozenset[str]] = frozenset(
    {"precheck", "admission", "download", "worker", "vision", "maintenance", "quota", "storage"}
)

declare_event("update_failed", error_type=BOT_ERROR_TYPE_FIELD)
declare_event("telegram_call_failed", error_type=BOT_ERROR_TYPE_FIELD)
declare_event("access_denied")
declare_event("image_received", kind=EnumField({"photo", "document"}))
declare_event("image_rejected", stage=EnumField(_STAGES), error_code=ERROR_CODE_FIELD)
declare_event("storage_failed", error_code=ERROR_CODE_FIELD)
declare_event("user_data_deleted", wal_cleared=BoolField())
declare_event("db_wal_checkpoint_pending")
# Report shape only (detail level, message count, why attachments were sent). Never
# the report, its text or any extracted value.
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


class VisionAnalyser(Protocol):
    """The DeepSeek client (vision/client.py); raises VisionError on any failure."""

    async def analyse(self, image_jpeg: bytes) -> VisionResult: ...


@dataclass
class BotContext:
    settings: Settings
    pseudonymizer: Pseudonymizer
    db: AsyncDatabase
    runner: JobRunner
    temp: TempStorage
    admission: AdmissionControl
    vision: VisionAnalyser
    # Job dirs created by handlers and not yet finished (skipped by the stale sweep).
    active_jobs: set[Path] = field(default_factory=set)
    # Secure storage (P7); None when STORAGE_ENABLED is false (earlier behaviour).
    storage: StorageBridge | None = None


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
# Per-image and Recently Deleted actions; the image ID (32 hex) follows the prefix. Every
# action is scoped by the caller's own user_key, so another user's ID matches nothing.
CB_IMG_DELETE: Final[str] = "img:del:"
CB_TR_RESTORE: Final[str] = "tr:res:"
CB_TR_PURGE: Final[str] = "tr:pur:"
CB_TR_PURGE_YES: Final[str] = "tr:purc:"
CB_TR_EMPTY: Final[str] = "tr:emp"
CB_TR_EMPTY_YES: Final[str] = "tr:empc"
CB_TR_NO: Final[str] = "tr:no"
TRASH_LIST_MAX: Final[int] = 10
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


def image_keyboard(image_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=fa.BTN_IMAGE_DELETE, callback_data=CB_IMG_DELETE + image_id)]
        ]
    )


def trash_keyboard(items: list[str]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=f"{n}. {fa.BTN_RESTORE}", callback_data=CB_TR_RESTORE + i),
            InlineKeyboardButton(text=f"{n}. {fa.BTN_PURGE}", callback_data=CB_TR_PURGE + i),
        ]
        for n, i in enumerate(items, 1)
    ]
    rows.append([InlineKeyboardButton(text=fa.BTN_EMPTY_TRASH, callback_data=CB_TR_EMPTY)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(yes: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=fa.BTN_DELETE_YES, callback_data=yes),
                InlineKeyboardButton(text=fa.BTN_DELETE_NO, callback_data=CB_TR_NO),
            ]
        ]
    )


def _image_id(data: str, prefix: str) -> str | None:
    value = data.removeprefix(prefix)
    if len(value) == 32 and all(c in "0123456789abcdef" for c in value):
        return value
    return None


async def _trash_view(ctx: BotContext, user_key: str) -> tuple[str, InlineKeyboardMarkup | None]:
    if ctx.storage is None:
        return fa.STORAGE_OFF, None
    items = await ctx.storage.list_deleted(user_key)
    if not items:
        return fa.TRASH_EMPTY, None
    now = await ctx.storage.now()
    shown = items[:TRASH_LIST_MAX]
    lines = [fa.trash_title(len(items), len(shown)), ""]
    for n, item in enumerate(shown, 1):
        deleted = datetime.fromtimestamp(item.deleted_at or 0, UTC).date().isoformat()
        left = max(0, math.ceil(((item.purge_after or now) - now) / 86_400))
        lines.append(
            fa.trash_item(index=n, deleted_day=deleted, days_left=left,
                          size_kb=max(1, item.stored_bytes // 1024))
        )  # fmt: skip
    return "\n".join(lines), trash_keyboard([i.id for i in shown])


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
                storage_enabled=ctx.storage is not None,
                quota_text=fa.size_text(s.user_storage_quota_bytes),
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
            text = fa.DELETE_CONFIRM if ctx.storage is None else fa.DELETE_CONFIRM_STORAGE
            if message is not None:
                await _safe(message.edit_text(text, reply_markup=delete_keyboard()))
            return
        if data == CB_DELETE_YES and ctx.storage is not None:
            # Every piece of the user's data, at once (Plan §8.1, §8.3); returns only after
            # the deletion committed and the blobs were unlinked.
            await ctx.storage.delete_all(user_key)
            deleted = await ctx.db.delete_user(user_key)
            log_event(logger, logging.INFO, "user_data_deleted", wal_cleared=deleted.wal_cleared)
            await _safe(query.answer(fa.DELETED_SHORT))
            if message is not None:
                await _safe(message.edit_text(fa.DELETED_STORAGE))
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

    @router.message(Command("deleted"))
    async def on_deleted(message: Message, ctx: BotContext, event_from_user: User) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        try:
            text, markup = await _trash_view(ctx, user_key)
        except KeysUnavailableError:
            text, markup = fa.MAINTENANCE, None
        await _reply(message, text, reply_markup=markup)

    @router.callback_query(F.data.startswith("img:") | F.data.startswith("tr:"))
    async def on_item_button(query: CallbackQuery, ctx: BotContext, event_from_user: User) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        message = query.message if isinstance(query.message, Message) else None
        data = query.data or ""
        bridge = ctx.storage
        if bridge is None:
            await _safe(query.answer(fa.STORAGE_OFF))
            return
        try:
            if data.startswith(CB_IMG_DELETE):
                image_id = _image_id(data, CB_IMG_DELETE)
                done = image_id is not None and await bridge.soft_delete(user_key, image_id)
                await _safe(query.answer(fa.IMAGE_SOFT_DELETED if done else fa.IMAGE_NOT_FOUND))
                if done and message is not None:
                    await _safe(message.edit_reply_markup(reply_markup=None))
                return
            if data.startswith(CB_TR_RESTORE):
                image_id = _image_id(data, CB_TR_RESTORE)
                done = image_id is not None and await bridge.restore(user_key, image_id)
                await _safe(query.answer(fa.RESTORED if done else fa.IMAGE_NOT_FOUND))
            elif data.startswith(CB_TR_PURGE_YES):
                image_id = _image_id(data, CB_TR_PURGE_YES)
                done = image_id is not None and await bridge.purge(user_key, image_id)
                await _safe(query.answer(fa.PURGED_SHORT if done else fa.IMAGE_NOT_FOUND))
            elif data.startswith(CB_TR_PURGE):
                image_id = _image_id(data, CB_TR_PURGE)
                await _safe(query.answer())
                if image_id is not None and message is not None:
                    await _safe(
                        message.edit_text(
                            fa.PURGE_CONFIRM,
                            reply_markup=confirm_keyboard(CB_TR_PURGE_YES + image_id),
                        )
                    )
                return
            elif data == CB_TR_EMPTY_YES:
                await bridge.empty_trash(user_key)
                await _safe(query.answer(fa.PURGED_SHORT))
            elif data == CB_TR_EMPTY:
                await _safe(query.answer())
                if message is not None:
                    await _safe(
                        message.edit_text(
                            fa.EMPTY_CONFIRM, reply_markup=confirm_keyboard(CB_TR_EMPTY_YES)
                        )
                    )
                return
            else:  # CB_TR_NO or unknown
                await _safe(query.answer(fa.DELETE_CANCELLED))
            text, markup = await _trash_view(ctx, user_key)
        except KeysUnavailableError:
            await _safe(query.answer(fa.MAINTENANCE_SHORT))
            return
        if message is not None:
            await _safe(message.edit_text(text, reply_markup=markup))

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
    priced: list[PricedAttempt] | None = None,
) -> None:
    t = totals(priced or [])
    try:
        await ctx.db.record_job(
            user_key, status=status, error_code=code, duration_ms=duration_ms,
            input_tokens=t.input_tokens, output_tokens=t.output_tokens,
            cost_micro=t.cost_micro, cost_unknown=t.cost_unknown,
        )  # fmt: skip
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    """What to send for a successful analysis: HTML messages and optional attachments.
    Built in memory only; never stored."""

    messages: list[str]
    parse_mode: str | None = None
    attachments: list[tuple[str, bytes]] = field(default_factory=list)


def usage_lines(priced: list[PricedAttempt]) -> list[str]:
    """The per-request usage block (Plan §9.4); unknown values never shown as 0."""
    if not priced:
        return []
    lines = [
        fa.usage_line(
            attempt=a.usage.attempt, attempts=len(priced),
            input_tokens=a.usage.prompt_tokens if a.usage.usage_available else None,
            output_tokens=a.usage.completion_tokens if a.usage.usage_available else None,
            total_tokens=_total(a.usage), cost_usd=format_usd(a.cost_micro),
        )
        for a in priced
    ]  # fmt: skip
    return [*lines, fa.USAGE_NOTE]


def _total(usage: AttemptUsage) -> int | None:
    if not usage.usage_available:
        return None
    if usage.total_tokens is not None:
        return usage.total_tokens
    return (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)


def _result_plan(
    result: VisionResult, prefs: UserSettings, usage: list[str] | None = None
) -> ReplyPlan:
    try:
        rendered = vision_fa.render(result, attach_txt=prefs.attach_txt, usage=usage)
    except Exception as exc:
        log_event(logger, logging.ERROR, "report_failed", error_type=_error_type(exc))
        return ReplyPlan([fa.error(ErrorCode.INTERNAL, get_correlation_id())])
    log_event(
        logger,
        logging.INFO,
        "report_built",
        detail=prefs.detail,
        messages=min(len(rendered.messages), 50),
        txt=rendered.txt_reason,
    )
    return ReplyPlan(rendered.messages, "HTML", rendered.attachments)


_VISION_STATUS: Final[dict[ErrorCode, EventStatus]] = {
    ErrorCode.VISION_TIMEOUT: "timeout",
    ErrorCode.VISION_REJECTED: "rejected",
    ErrorCode.VISION_IMAGE_TOO_LARGE: "rejected",
    ErrorCode.VISION_REFUSED: "rejected",
}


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
    bridge = ctx.storage
    try:
        if bridge is not None:
            # Secure storage: no new image unless the current key is held (Plan §7.2),
            # and no upload past the quota (Plan §7.5); both before any download or cost.
            if not await bridge.available():
                log_event(logger, logging.INFO, "image_rejected", stage="maintenance",
                          error_code=ErrorCode.STORAGE.value)  # fmt: skip
                await _reply(message, fa.MAINTENANCE)
                return
            try:
                await bridge.check_quota(user_key, file_size or settings.max_file_size_bytes)
            except QuotaExceededError:
                log_event(logger, logging.INFO, "image_rejected", stage="quota",
                          error_code=ErrorCode.STORAGE.value)  # fmt: skip
                await _reply(message, fa.quota_exceeded(fa.size_text(bridge.quota_bytes)))
                return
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
        # The exact bytes as received (Plan §7.1), read before the supervisor owns the dir.
        original = (job_dir / INPUT_NAME).read_bytes() if bridge is not None else b""
        waiting = admission.position
        await _edit(status, message, fa.queued(waiting) if waiting > 0 else fa.PROCESSING)
        handed_over = True  # from here on the supervisor owns and deletes job_dir
        outcome = await ctx.runner.run_job(job_dir, INPUT_NAME)
        if outcome.status == "ok":
            if outcome.image is None:
                raise VisionError(ErrorCode.INTERNAL)  # pragma: no cover - pipeline bug
            stored: tuple[str, str] | None = None
            if bridge is not None:
                meta = outcome.metadata
                try:
                    stored = await bridge.store_image(
                        user_key, source=kind, fmt=meta.format if meta else None,
                        width=meta.original_width if meta else None,
                        height=meta.original_height if meta else None,
                        original=original, prepared=outcome.image,
                        thumb=outcome.thumbnail or b"",
                    )  # fmt: skip
                except QuotaExceededError:
                    log_event(logger, logging.INFO, "image_rejected", stage="quota",
                              error_code=ErrorCode.STORAGE.value)  # fmt: skip
                    await _edit(status, message,
                                fa.quota_exceeded(fa.size_text(bridge.quota_bytes)))  # fmt: skip
                    return
                except StorageError as exc:
                    maintenance = isinstance(exc, KeysUnavailableError)
                    log_event(logger, logging.ERROR, "image_rejected",
                              stage="maintenance" if maintenance else "storage",
                              error_code=ErrorCode.STORAGE.value)  # fmt: skip
                    await _edit(status, message,
                                fa.MAINTENANCE if maintenance else fa.STORAGE_FAILED)  # fmt: skip
                    return
                finally:
                    original = b""
            await _edit(status, message, fa.ANALYSING)
            try:
                result = await ctx.vision.analyse(outcome.image)
            except VisionError as exc:
                log_event(
                    logger,
                    logging.INFO,
                    "image_rejected",
                    stage="vision",
                    error_code=exc.code.value,
                )
                priced = await _store_failure(ctx, user_key, stored, exc)
                await _record(
                    ctx, user_key, _VISION_STATUS.get(exc.code, "unavailable"), exc.code,
                    _ms(started), priced,
                )  # fmt: skip
                await _edit(status, message, fa.error(exc.code, correlation_id))
                return
            priced = await _store_result(ctx, user_key, stored, result)
            await _record(ctx, user_key, "ok", None, _ms(started), priced)
            plan = _result_plan(result, await _prefs(ctx, user_key), usage_lines(priced))
            first, *rest = plan.messages
            markup = image_keyboard(stored[0]) if stored is not None else None
            if rest:
                await _edit(status, message, first, parse_mode=plan.parse_mode)
                for text in rest[:-1]:
                    await _reply(message, text, parse_mode=plan.parse_mode)
                await _reply(message, rest[-1], parse_mode=plan.parse_mode, reply_markup=markup)
            else:
                await _edit(status, message, first, parse_mode=plan.parse_mode,
                            reply_markup=markup)  # fmt: skip
            for name, data in plan.attachments:
                await _safe(
                    message.answer_document(
                        BufferedInputFile(data, filename=name), caption=vision_fa.TXT_CAPTION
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


async def _store_result(
    ctx: BotContext, user_key: str, stored: tuple[str, str] | None, result: VisionResult
) -> list[PricedAttempt]:
    """Persist the pass-1 text exactly as received, the usage rows and the job state.
    Without storage, only price the attempts for the usage line."""
    if ctx.storage is None:
        return await _price_only(ctx, result.attempts)
    job_id = stored[1] if stored is not None else None
    try:
        priced = await ctx.storage.record_usage(user_key, job_id, result.attempts)
        if job_id is not None:
            await ctx.storage.record_extraction(user_key, job_id, result.text)
            await ctx.storage.finish_job(user_key, job_id, "ok", None)
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        return []
    return priced


async def _store_failure(
    ctx: BotContext, user_key: str, stored: tuple[str, str] | None, exc: VisionError
) -> list[PricedAttempt]:
    """Failed requests that report usage are recorded too (Plan §9.1)."""
    attempts = tuple(a for a in exc.attempts if isinstance(a, AttemptUsage))
    if ctx.storage is None:
        return await _price_only(ctx, attempts)
    job_id = stored[1] if stored is not None else None
    try:
        priced = await ctx.storage.record_usage(user_key, job_id, attempts)
        if job_id is not None:
            await ctx.storage.finish_job(user_key, job_id, "failed", exc.code.value)
    except StorageError as err:
        log_event(logger, logging.ERROR, "storage_failed", error_code=err.code.value)
        return []
    return priced


async def _price_only(ctx: BotContext, attempts: tuple[AttemptUsage, ...]) -> list[PricedAttempt]:
    if not attempts:
        return []
    try:
        conn = ctx.db.sync.connection
        return await ctx.db.run(
            price_only, conn, ctx.settings.deepseek_model, time.time(), attempts
        )
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        return [PricedAttempt(a, None) for a in attempts]


def _ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))
