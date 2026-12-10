"""aiogram 3 routers, middlewares and the image flow (FR-BOT-01..14).

Privacy: handlers never log, store or echo message text, captions, file names, file
IDs or raw Telegram user IDs. The raw user ID is used only for the access check and
to derive the pseudonymous ``user_key``; it is never passed further.
"""

import asyncio
import contextlib
import dataclasses
import html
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
from image_inspector.bot.storage_bridge import (
    PASS_CORRECTION,
    PricedAttempt,
    StorageBridge,
    price_only,
    totals,
)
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
from image_inspector.pricing import select as pricing_select
from image_inspector.queue.idempotency import KeyedHashes, SeenSources
from image_inspector.queue.scheduler import AdmissionRefused, FairScheduler, Ticket, TicketCancelled
from image_inspector.queue.usage_limits import LimitDecision, UsageLimits, worst_case_micro
from image_inspector.report.layout import Line
from image_inspector.review import render as review_render
from image_inspector.review.schema import parse_review
from image_inspector.review.validate import validate
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import AsyncDatabase, EventStatus, UserSettings
from image_inspector.storage.keys import KeysUnavailableError
from image_inspector.storage.records import TECHNICAL_REASONS, technical_reason
from image_inspector.storage.vault import DuplicateSourceError, QuotaExceededError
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
    {
        "precheck",
        "admission",
        "download",
        "worker",
        "vision",
        "maintenance",
        "quota",
        "storage",
        "limits",
    }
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
# P8 queue events: counts and outcomes only.
declare_event("duplicate_update")
declare_event("duplicate_reused")
declare_event("job_cancelled", stage=EnumField({"queued", "in_flight"}))
declare_event(
    "job_cancel_requested",
    outcome=EnumField({"queued", "in_flight", "not_cancellable", "unknown"}),
)
# P9 pass-2 events: counts and fixed reason classes only, never content.
_REVIEW_REASONS = EnumField({"cancelled", "limit", *TECHNICAL_REASONS.values()})
declare_event("review_skipped", reason=_REVIEW_REASONS)
declare_event("review_failed", reason=_REVIEW_REASONS)
declare_event(
    "review_done",
    records=IntField(0, 1000),
    findings=IntField(0, 1000),
    manual_review=BoolField(),
)
declare_event("jobs_recovered", requeued=IntField(0, 1_000_000), interrupted=IntField(0, 1_000_000))
# P11: job actions recorded by the Mini App API and carried out by the bot.
declare_event("api_jobs_synced", started=IntField(0, 1_000), cancelled=IntField(0, 1_000))


def _error_type(exc: BaseException) -> str:
    return type(exc).__name__


class JobRunner(Protocol):
    async def run_job(self, job_dir: Path, input_name: str) -> JobOutcome: ...


class VisionAnalyser(Protocol):
    """The DeepSeek client (vision/client.py); raises VisionError on any failure."""

    async def analyse(
        self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult: ...

    async def review(
        self, image_jpeg: bytes, raw_text: str, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult: ...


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
    # P8: fair queue, usage limits, idempotency keys.
    scheduler: FairScheduler = field(default_factory=FairScheduler)
    limits: UsageLimits | None = None
    hashes: KeyedHashes | None = None
    seen: SeenSources = field(default_factory=SeenSources)
    # (user_key, content key) -> future resolved with the image ID when that job ends.
    inflight: dict[tuple[str, str], "asyncio.Future[str | None]"] = field(default_factory=dict)
    background: set["asyncio.Task[None]"] = field(default_factory=set)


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
# P8: cancel a job (job ID follows) and re-analyse a stored image (image ID follows).
CB_JOB_CANCEL: Final[str] = "job:cx:"
CB_JOB_REANALYSE: Final[str] = "job:re:"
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
            fa.trash_item(
                index=n,
                deleted_day=deleted,
                days_left=left,
                size_kb=max(1, item.stored_bytes // 1024),
            )
        )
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
        if ctx.storage is not None and await ctx.storage.available():
            text += fa.needs_review(await ctx.storage.needs_review_count(user_key))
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

    @router.callback_query(F.data.startswith("job:"))
    async def on_job_button(query: CallbackQuery, ctx: BotContext, event_from_user: User) -> None:
        user_key = ctx.pseudonymizer.user_key(event_from_user.id)
        message = query.message if isinstance(query.message, Message) else None
        data = query.data or ""
        if data.startswith(CB_JOB_CANCEL):
            job_id = _image_id(data, CB_JOB_CANCEL)
            if job_id is None:
                await _safe(query.answer(fa.CANCEL_NOT_POSSIBLE))
                return
            text = await cancel_job(ctx, user_key, job_id)
            await _safe(query.answer(text))
            if text != fa.CANCEL_NOT_POSSIBLE and message is not None:
                await _safe(message.edit_reply_markup(reply_markup=None))
            return
        if data.startswith(CB_JOB_REANALYSE):
            image_id = _image_id(data, CB_JOB_REANALYSE)
            await _safe(query.answer())
            if image_id is None or message is None:
                return
            if ctx.storage is None:
                await _safe(message.answer(fa.STORAGE_OFF))
                return
            task = asyncio.create_task(reanalyse(ctx, message, user_key, image_id))
            ctx.background.add(task)
            task.add_done_callback(ctx.background.discard)
            return
        await _safe(query.answer())

    @router.message(F.photo)
    async def on_photo(message: Message, ctx: BotContext, bot: Bot, event_from_user: User) -> None:
        photo = message.photo[-1] if message.photo else None
        if photo is None:
            await _reply(message, fa.NOT_IMAGE_MESSAGE)
            return
        await process_image(
            message,
            ctx,
            bot,
            event_from_user.id,
            kind="photo",
            file_id=photo.file_id,
            file_size=photo.file_size,
            mime_type=None,
        )

    @router.message(F.document)
    async def on_document(
        message: Message, ctx: BotContext, bot: Bot, event_from_user: User
    ) -> None:
        document = message.document
        if document is None:  # pragma: no cover - guaranteed by the filter
            return
        await process_image(
            message,
            ctx,
            bot,
            event_from_user.id,
            kind="document",
            file_id=document.file_id,
            file_size=document.file_size,
            mime_type=document.mime_type or "application/octet-stream",
        )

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
            user_key,
            status=status,
            error_code=code,
            duration_ms=duration_ms,
            input_tokens=t.input_tokens,
            output_tokens=t.output_tokens,
            cost_micro=t.cost_micro,
            cost_unknown=t.cost_unknown,
        )
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)


@dataclass(frozen=True, slots=True)
class ReplyPlan:
    """What to send for a successful analysis: HTML messages and optional attachments.
    Built in memory only; never stored."""

    messages: list[str]
    parse_mode: str | None = None
    attachments: list[tuple[str, bytes]] = field(default_factory=list)


def usage_lines(
    priced: list[PricedAttempt], review: list[PricedAttempt] | None = None
) -> list[str]:
    """The per-request usage block (Plan §9.4): one line per request of each pass;
    unknown values never shown as 0; the second request's consumption never hidden."""
    lines = []
    for items, label in ((priced, fa.PASS1_LABEL), (review or [], fa.PASS2_LABEL)):
        lines += [
            fa.usage_line(
                attempt=a.usage.attempt,
                attempts=len(items),
                input_tokens=a.usage.prompt_tokens if a.usage.usage_available else None,
                output_tokens=a.usage.completion_tokens if a.usage.usage_available else None,
                total_tokens=_total(a.usage),
                cost_usd=format_usd(a.cost_micro),
                label=label,
            )
            for a in items
        ]
    return [*lines, fa.USAGE_NOTE] if lines else []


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


def cancel_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=fa.BTN_CANCEL, callback_data=CB_JOB_CANCEL + job_id)]
        ]
    )


def result_keyboard(image_id: str, *, reanalyse: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=fa.BTN_IMAGE_DELETE, callback_data=CB_IMG_DELETE + image_id)]
    ]
    if reanalyse:
        rows.insert(
            0,
            [
                InlineKeyboardButton(
                    text=fa.BTN_REANALYSE, callback_data=CB_JOB_REANALYSE + image_id
                )
            ],
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dataclass
class JobView:
    """One image's Telegram status message (edited in place, Plan §19.1)."""

    chat: Message | None
    status: Message | None = None
    last_text: str | None = None

    async def show(self, text: str, **kwargs: Any) -> None:
        if text == self.last_text and not kwargs:
            return
        self.last_text = text
        if self.chat is None:  # a job resumed after a restart: no chat to answer
            return
        if self.status is None:
            self.status = await _reply(self.chat, text, **kwargs)
        else:
            await _edit(self.status, self.chat, text, **kwargs)


async def _limit_check(ctx: BotContext, user_key: str, job_id: str | None) -> LimitDecision | None:
    """None when no limits are configured (tests that build an old-style context)."""
    if ctx.limits is None:
        return None
    reservation = await _reservation(ctx)
    today = await ctx.db.today()
    return await ctx.limits.check(user_key, today, reservation, job_id=job_id)


async def _reservation(ctx: BotContext) -> int | None:
    if ctx.limits is None:
        return None
    try:
        conn = ctx.db.sync.connection
        version = await ctx.db.run(pricing_select, conn, ctx.settings.deepseek_model, time.time())
    except StorageError:
        version = None
    return worst_case_micro(version, ctx.limits.config)


def _warnings(decision: LimitDecision | None) -> list[str]:
    if decision is None:
        return []
    return [fa.limit_warning(w, decision.remaining_today) for w in decision.warnings]


async def _source_is_new(ctx: BotContext, message: Message) -> bool | str | None:
    """Idempotency (Plan §19.5). Returns the source key (or None without hashing), or
    False when this Telegram message was already accepted."""
    if ctx.hashes is None:
        return None
    key = ctx.hashes.source(message.chat.id, message.message_id)
    if not ctx.seen.claim(key):
        return False
    if ctx.storage is not None:
        try:
            if await ctx.storage.source_seen(key):
                return False
        except StorageError:
            pass
    return key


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
    """Intake → admission → download → validation → storage → queue → pass 1 → reply.

    Plan §19: every image is its own job with one status message and a cancel button;
    the provider stage waits for a fair slot; limits are checked at intake and again
    before the request; duplicates are idempotent; always cleans up."""
    settings = ctx.settings
    user_key = ctx.pseudonymizer.user_key(telegram_user_id)
    log_event(logger, logging.INFO, "image_received", kind=kind)
    correlation_id = get_correlation_id()
    source = await _source_is_new(ctx, message)
    if source is False:
        log_event(logger, logging.INFO, "duplicate_update")
        return
    source_key = source if isinstance(source, str) else None
    try:
        precheck(file_size=file_size, mime_type=mime_type, max_bytes=settings.max_file_size_bytes)
    except ImageRejectedError as exc:
        log_event(
            logger, logging.INFO, "image_rejected", stage="precheck", error_code=exc.code.value
        )
        await _record(ctx, user_key, "rejected", exc.code, 0)
        await _reply(message, fa.error(exc.code, correlation_id))
        return

    rate = ctx.admission.check_rate(user_key)
    if rate is not None:
        log_event(logger, logging.INFO, "image_rejected", stage="admission", error_code=rate.value)
        await _reply(message, fa.error(rate, correlation_id))
        return
    bridge = ctx.storage
    if bridge is not None:
        # Secure storage: no new image unless the current key is held (Plan §7.2), and
        # no upload past the quota (Plan §7.5); both before any download or cost.
        if not await bridge.available():
            log_event(
                logger,
                logging.INFO,
                "image_rejected",
                stage="maintenance",
                error_code=ErrorCode.STORAGE.value,
            )
            await _reply(message, fa.MAINTENANCE)
            return
        try:
            await bridge.check_quota(user_key, file_size or settings.max_file_size_bytes)
        except QuotaExceededError:
            log_event(
                logger,
                logging.INFO,
                "image_rejected",
                stage="quota",
                error_code=ErrorCode.STORAGE.value,
            )
            await _reply(message, fa.quota_exceeded(fa.size_text(bridge.quota_bytes)))
            return
    decision = await _limit_check(ctx, user_key, None)
    if decision is not None and not decision.allowed:
        code = decision.code or ErrorCode.INTERNAL
        log_event(logger, logging.INFO, "image_rejected", stage="limits", error_code=code.value)
        await _reply(message, fa.error(code, correlation_id))
        return
    try:
        ticket = ctx.scheduler.admit(user_key)
    except AdmissionRefused as refused:
        log_event(
            logger, logging.INFO, "image_rejected", stage="admission", error_code=refused.code.value
        )
        await _reply(message, fa.error(refused.code, correlation_id))
        return
    view = JobView(message)
    try:
        if kind == "photo":
            await _reply(message, fa.PHOTO_HINT)
        await view.show(fa.RECEIVING, reply_markup=cancel_keyboard(ticket.job_id))
        await _safe(bot.send_chat_action(message.chat.id, ChatAction.TYPING))
        prepared = await _intake(
            ctx,
            bot,
            ticket,
            view,
            user_key,
            kind=kind,
            file_id=file_id,
            source_key=source_key,
            correlation_id=correlation_id,
        )
        if prepared is None:
            return
        image, image_id, content = prepared
        try:
            await _provider_stage(
                ctx,
                ticket,
                view,
                user_key,
                image,
                image_id,
                correlation_id=correlation_id,
                warnings=_warnings(decision),
            )
        finally:
            _release_inflight(ctx, user_key, content, image_id)
    except Exception as exc:
        log_event(logger, logging.ERROR, "update_failed", error_type=_error_type(exc))
        await view.show(fa.error(ErrorCode.INTERNAL, correlation_id))
    finally:
        ctx.scheduler.finish(ticket)


def _release_inflight(
    ctx: BotContext, user_key: str, content: str | None, image_id: str | None
) -> None:
    if content is None:
        return
    waiter = ctx.inflight.pop((user_key, content), None)
    if waiter is not None and not waiter.done():
        waiter.set_result(image_id)


async def _intake(
    ctx: BotContext,
    bot: Bot,
    ticket: Ticket,
    view: JobView,
    user_key: str,
    *,
    kind: ImageKind,
    file_id: str,
    source_key: str | None,
    correlation_id: str | None,
) -> tuple[bytes, str | None, str | None] | None:
    """Download and validate in the worker, then (storage on) handle duplicates and
    store the image. Returns (prepared JPEG, image ID, content key) or None when the job
    ended here (rejected, cancelled, reused duplicate)."""
    settings = ctx.settings
    started = time.monotonic()
    job_dir = ctx.temp.create_job_dir()
    ctx.active_jobs.add(job_dir)
    handed_over = False
    try:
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
            await view.show(fa.error(exc.code, correlation_id))
            return None
        if ticket.cancel_requested:
            await view.show(fa.CANCEL_QUEUED)
            return None
        bridge = ctx.storage
        # The exact bytes as received (Plan §7.1), read before the supervisor owns the dir.
        original = (job_dir / INPUT_NAME).read_bytes() if bridge is not None else b""
        await view.show(fa.PROCESSING, reply_markup=cancel_keyboard(ticket.job_id))
        handed_over = True  # from here on the supervisor owns and deletes job_dir
        outcome = await ctx.runner.run_job(job_dir, INPUT_NAME)
        if outcome.status != "ok" or outcome.image is None:
            code = outcome.error_code or ErrorCode.INTERNAL
            log_event(logger, logging.INFO, "image_rejected", stage="worker", error_code=code.value)
            status: EventStatus = outcome.status if outcome.status != "ok" else "crashed"
            await _record(ctx, user_key, status, code, outcome.duration_ms or _ms(started))
            await view.show(fa.error(code, correlation_id))
            return None
        if ticket.cancel_requested:
            await view.show(fa.CANCEL_QUEUED)
            return None
        if bridge is None:
            return outcome.image, None, None
        content = ctx.hashes.content(user_key, original) if ctx.hashes is not None else None
        if content is not None:
            if await _reuse_duplicate(ctx, view, user_key, content):
                return None
            ctx.inflight[(user_key, content)] = asyncio.get_running_loop().create_future()
        meta = outcome.metadata
        try:
            image_id, _ = await bridge.store_image(
                user_key,
                source=kind,
                fmt=meta.format if meta else None,
                width=meta.original_width if meta else None,
                height=meta.original_height if meta else None,
                original=original,
                prepared=outcome.image,
                thumb=outcome.thumbnail or b"",
                content_hmac=content,
                source_hash=source_key,
                job_id=ticket.job_id,
            )
        except DuplicateSourceError:
            _release_inflight(ctx, user_key, content, None)
            log_event(logger, logging.INFO, "duplicate_update")
            await view.show(fa.DUPLICATE_UPDATE)
            return None
        except QuotaExceededError:
            _release_inflight(ctx, user_key, content, None)
            log_event(
                logger,
                logging.INFO,
                "image_rejected",
                stage="quota",
                error_code=ErrorCode.STORAGE.value,
            )
            await view.show(fa.quota_exceeded(fa.size_text(bridge.quota_bytes)))
            return None
        except StorageError as exc:
            _release_inflight(ctx, user_key, content, None)
            maintenance = isinstance(exc, KeysUnavailableError)
            log_event(
                logger,
                logging.ERROR,
                "image_rejected",
                stage="maintenance" if maintenance else "storage",
                error_code=ErrorCode.STORAGE.value,
            )
            await view.show(fa.MAINTENANCE if maintenance else fa.STORAGE_FAILED)
            return None
        finally:
            original = b""
        ticket.persisted = True
        return outcome.image, image_id, content
    finally:
        ctx.active_jobs.discard(job_dir)
        if not handed_over:
            with contextlib.suppress(Exception):
                ctx.temp.remove_dir(job_dir)


async def _reuse_duplicate(ctx: BotContext, view: JobView, user_key: str, content: str) -> bool:
    """D14: identical bytes with an active result → show it, no request, no charge.
    Identical bytes still in flight → wait for that job and reuse its result."""
    bridge = ctx.storage
    if bridge is None:
        return False
    waiter = ctx.inflight.get((user_key, content))
    if waiter is not None:
        await view.show(fa.WAITING_FOR_DUPLICATE)
        with contextlib.suppress(Exception):
            await asyncio.shield(waiter)
    try:
        found = await bridge.find_reusable(user_key, content)
    except StorageError:
        return False
    if found is None:
        return False
    image_id, job_id = found
    try:
        text = await bridge.read_extraction(user_key, job_id)
        priced = await bridge.usage_of_job(user_key, job_id)
    except StorageError:
        return False
    log_event(logger, logging.INFO, "duplicate_reused")
    plan = _result_plan(VisionResult(text), await _prefs(ctx, user_key), usage_lines(priced))
    await _send_plan(
        view, plan, result_keyboard(image_id, reanalyse=True), header=[fa.DUPLICATE_REUSED]
    )
    return True


async def _send_plan(
    view: JobView,
    plan: "ReplyPlan",
    markup: InlineKeyboardMarkup | None,
    *,
    header: list[str] | None = None,
    footer: list[str] | None = None,
) -> None:
    messages = list(plan.messages)
    if header and plan.parse_mode == "HTML":
        messages[0] = "\n".join([*(html.escape(h) for h in header), "", messages[0]])
    elif header:
        messages[0] = "\n".join([*header, "", messages[0]])
    if footer:
        extra = (
            "\n".join(html.escape(f) for f in footer)
            if plan.parse_mode == "HTML"
            else "\n".join(footer)
        )
        messages[-1] = messages[-1] + "\n\n" + extra
    first, *rest = messages
    if rest:
        await view.show(first, parse_mode=plan.parse_mode)
        for text in rest[:-1]:
            if view.chat is not None:
                await _reply(view.chat, text, parse_mode=plan.parse_mode)
        if view.chat is not None:
            await _reply(view.chat, rest[-1], parse_mode=plan.parse_mode, reply_markup=markup)
    else:
        await view.show(first, parse_mode=plan.parse_mode, reply_markup=markup)
    if view.chat is not None:
        for name, data in plan.attachments:
            await _safe(
                view.chat.answer_document(
                    BufferedInputFile(data, filename=name), caption=vision_fa.TXT_CAPTION
                )
            )


QUEUE_STATUS_INTERVAL: Final[float] = 5.0


async def _wait_for_slot(ctx: BotContext, ticket: Ticket, view: JobView) -> None:
    """Wait for a fair processing slot, showing the queue position while waiting."""
    acquire = asyncio.ensure_future(ctx.scheduler.acquire(ticket))
    try:
        await asyncio.sleep(0)  # let acquire() register and be granted if a slot is free
        if not acquire.done() and (position := ctx.scheduler.position(ticket)) > 0:
            await view.show(fa.queued(position), reply_markup=cancel_keyboard(ticket.job_id))
        while True:
            done, _ = await asyncio.wait(
                {acquire}, timeout=QUEUE_STATUS_INTERVAL if view.chat else None
            )
            if done:
                acquire.result()
                return
            position = ctx.scheduler.position(ticket)
            if position > 0:
                await view.show(fa.queued(position), reply_markup=cancel_keyboard(ticket.job_id))
    finally:
        if not acquire.done():
            acquire.cancel()
            with contextlib.suppress(BaseException):
                await acquire


async def _provider_stage(
    ctx: BotContext,
    ticket: Ticket,
    view: JobView,
    user_key: str,
    image: bytes,
    image_id: str | None,
    *,
    correlation_id: str | None,
    warnings: list[str] | None = None,
) -> None:
    """Queue → limit re-check and reservation → pass 1 → persist → reply."""
    bridge = ctx.storage
    job_id = ticket.job_id if ticket.persisted else None
    started = time.monotonic()
    try:
        await _wait_for_slot(ctx, ticket, view)
    except TicketCancelled:
        log_event(logger, logging.INFO, "job_cancelled", stage="queued")
        if bridge is not None and job_id is not None:
            with contextlib.suppress(StorageError):
                await bridge.finish_job(
                    user_key, job_id, "cancelled", ErrorCode.CANCELLED.value, stage="cancelled"
                )
        await view.show(fa.CANCEL_QUEUED)
        return
    decision = await _limit_check(ctx, user_key, ticket.job_id)
    if decision is not None and not decision.allowed:
        code = decision.code or ErrorCode.INTERNAL
        log_event(logger, logging.INFO, "image_rejected", stage="limits", error_code=code.value)
        if bridge is not None and job_id is not None:
            with contextlib.suppress(StorageError):
                await bridge.finish_job(user_key, job_id, "rejected", code.value, stage="failed")
        await view.show(fa.error(code, correlation_id))
        return
    if ctx.limits is not None:
        ctx.limits.reserve(ticket.job_id, user_key, await _reservation(ctx))
    try:
        if bridge is not None and job_id is not None:
            await bridge.set_stage(user_key, job_id, "pass1")
        await view.show(fa.ANALYSING, reply_markup=cancel_keyboard(ticket.job_id))
        try:
            result = await ctx.vision.analyse(image, stop=lambda: ticket.cancel_requested)
        except VisionError as exc:
            log_event(
                logger, logging.INFO, "image_rejected", stage="vision", error_code=exc.code.value
            )
            priced = await _store_failure(ctx, user_key, job_id, exc)
            await _record_request(
                ctx,
                ticket,
                user_key,
                _VISION_STATUS.get(exc.code, "unavailable"),
                exc.code,
                _ms(started),
                priced,
            )
            header = [fa.CANCELLED_RESULT_HEADER] if ticket.cancel_requested else []
            await view.show("\n".join([*header, fa.error(exc.code, correlation_id)]))
            return
        review_on = ctx.settings.review_pass_enabled
        priced = await _store_result(ctx, user_key, job_id, result, finish=not review_on)
        markup = result_keyboard(image_id) if image_id is not None else None
        prefix = [fa.CANCELLED_RESULT_HEADER] if ticket.cancel_requested else None
        prefs = await _prefs(ctx, user_key)
        if not review_on:
            await _record_request(ctx, ticket, user_key, "ok", None, _ms(started), priced)
            plan = _result_plan(result, prefs, usage_lines(priced))
            await _send_plan(view, plan, markup, header=prefix, footer=warnings or None)
            return
        # Section 1 at once (Q3), then pass 2; Section 2 always comes last.
        await _send_plan(view, ReplyPlan(vision_fa.render_section1(result), "HTML"), None,
                         header=prefix)  # fmt: skip
        status = JobView(view.chat)
        await status.show(review_render.IN_PROGRESS, reply_markup=cancel_keyboard(ticket.job_id))
        section2, reviewed, state = await _review_stage(
            ctx, ticket, user_key, image, result, job_id, priced
        )
        await _record_request(ctx, ticket, user_key, "ok", None, _ms(started), priced + reviewed)
        if bridge is not None and job_id is not None:
            try:
                await bridge.finish_job(user_key, job_id, "ok", None, pass2=state)
            except StorageError as exc:
                log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        rendered = vision_fa.render_section2(
            result, section2, attach_txt=prefs.attach_txt, usage=usage_lines(priced, reviewed)
        )
        log_event(
            logger,
            logging.INFO,
            "report_built",
            detail=prefs.detail,
            messages=min(len(rendered.messages), 50),
            txt=rendered.txt_reason,
        )
        plan = ReplyPlan(rendered.messages, "HTML", rendered.attachments)
        late = [fa.CANCELLED_RESULT_HEADER] if ticket.cancel_requested and not prefix else None
        await _send_plan(status, plan, markup, header=late, footer=warnings or None)
    finally:
        if ctx.limits is not None:
            ctx.limits.settle(ticket.job_id)


async def _review_stage(
    ctx: BotContext,
    ticket: Ticket,
    user_key: str,
    image: bytes,
    result: VisionResult,
    job_id: str | None,
    pass1: list[PricedAttempt],
) -> tuple[list[Line], list[PricedAttempt], str]:
    """Pass 2 (Plan §3.1 steps 6-9). Returns Section 2's lines, the priced pass-2
    attempts and the pass-2 state. A failure keeps Section 1 and explains it (§3.4)."""
    bridge = ctx.storage
    if ticket.cancel_requested:  # D15: an in-flight cancellation starts no later stage
        log_event(logger, logging.INFO, "review_skipped", reason="cancelled")
        return review_render.failure_lines("cancelled"), [], "skipped"
    if ctx.limits is not None:
        reservation = await _review_reservation(ctx, ticket.job_id, pass1)
        today = await ctx.db.today()
        decision = await ctx.limits.check(user_key, today, reservation, job_id=ticket.job_id)
        if not decision.allowed:
            log_event(logger, logging.INFO, "review_skipped", reason="limit")
            return review_render.failure_lines("limit"), [], "skipped"
        ctx.limits.reserve(ticket.job_id, user_key, reservation)
    if bridge is not None and job_id is not None:
        with contextlib.suppress(StorageError):
            await bridge.set_stage(user_key, job_id, "pass2")
    try:
        answer = await ctx.vision.review(image, result.text, stop=lambda: ticket.cancel_requested)
    except VisionError as exc:
        attempts = tuple(a for a in exc.attempts if isinstance(a, AttemptUsage))
        priced = await _record_review_usage(ctx, user_key, job_id, attempts)
        reason = technical_reason(exc.code)
        log_event(logger, logging.INFO, "review_failed", reason=reason)
        await _store_review_failure(ctx, user_key, job_id, "failed", reason)
        return review_render.failure_lines(reason), priced, "failed"
    priced = await _record_review_usage(ctx, user_key, job_id, answer.attempts)
    parsed = parse_review(answer.text)
    if parsed is None:
        log_event(logger, logging.INFO, "review_failed", reason="api_bad_response")
        await _store_review_failure(ctx, user_key, job_id, "unusable", "api_bad_response")
        return review_render.failure_lines("api_bad_response"), priced, "unusable"
    check = validate(result.text, parsed)
    log_event(
        logger,
        logging.INFO,
        "review_done",
        records=min(len(parsed.records), 1000),
        findings=min(len(check.findings), 1000),
        manual_review=check.manual_review,
    )
    if bridge is not None and job_id is not None:
        try:
            await bridge.store_review(user_key, job_id, parsed, check)
        except StorageError as exc:
            log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
    return review_render.section2_lines(parsed, check, vision_fa.clean), priced, "ok"


async def _review_reservation(
    ctx: BotContext, job_id: str, pass1: list[PricedAttempt]
) -> int | None:
    """Worst case for the whole job before pass 2: pass 1 as priced (its worst-case
    reservation when its cost is unknown) plus pass 2 at the highest price with its own
    output limit. None when no pricing exists (the limit check then fails closed)."""
    limits = ctx.limits
    assert limits is not None  # noqa: S101 - only called with limits
    cfg = dataclasses.replace(
        limits.config,
        max_output_tokens=ctx.settings.review_max_tokens,
        reservation_input_tokens=2 * limits.config.reservation_input_tokens,
    )
    try:
        conn = ctx.db.sync.connection
        version = await ctx.db.run(pricing_select, conn, ctx.settings.deepseek_model, time.time())
    except StorageError:
        version = None
    second = worst_case_micro(version, cfg)
    if second is None:
        return None
    if pass1 and all(p.cost_micro is not None for p in pass1):
        first = sum(p.cost_micro or 0 for p in pass1)
    else:
        first = limits.reservation(job_id)
    return first + second


async def _record_review_usage(
    ctx: BotContext, user_key: str, job_id: str | None, attempts: tuple[AttemptUsage, ...]
) -> list[PricedAttempt]:
    if ctx.storage is None or job_id is None:
        return await _price_only(ctx, attempts)
    try:
        return await ctx.storage.record_usage(user_key, job_id, attempts, PASS_CORRECTION)
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        return await _price_only(ctx, attempts)


async def _store_review_failure(
    ctx: BotContext, user_key: str, job_id: str | None, status: str, reason: str
) -> None:
    if ctx.storage is None or job_id is None:
        return
    try:
        await ctx.storage.store_review_failure(user_key, job_id, status=status, reason=reason)
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)


async def _record_request(
    ctx: BotContext,
    ticket: Ticket,
    user_key: str,
    status: EventStatus,
    code: ErrorCode | None,
    duration_ms: int,
    priced: list[PricedAttempt],
) -> None:
    """Aggregates for a job that reached the provider: one request job; unknown usage
    keeps its reservation counted for limits (never shown as a cost)."""
    unknown = any(p.cost_micro is None for p in priced) or not priced
    reserved = ctx.limits.reservation(ticket.job_id) if (ctx.limits is not None and unknown) else 0
    t = totals(priced)
    try:
        await ctx.db.record_job(
            user_key,
            status=status,
            error_code=code,
            duration_ms=duration_ms,
            input_tokens=t.input_tokens,
            output_tokens=t.output_tokens,
            cost_micro=t.cost_micro,
            cost_unknown=t.cost_unknown,
            requests=1,
            cost_reserved_micro=reserved,
        )
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)


async def _store_result(
    ctx: BotContext,
    user_key: str,
    job_id: str | None,
    result: VisionResult,
    *,
    finish: bool = True,
) -> list[PricedAttempt]:
    """Persist the pass-1 text exactly as received, the usage rows and the job state.
    Without storage, only price the attempts for the usage line."""
    if ctx.storage is None or job_id is None:
        return await _price_only(ctx, result.attempts)
    try:
        await ctx.storage.set_stage(user_key, job_id, "persisting")
        priced = await ctx.storage.record_usage(user_key, job_id, result.attempts)
        await ctx.storage.record_extraction(user_key, job_id, result.text)
        if finish:  # with pass 2 the job stays open until Section 2 is ready
            await ctx.storage.finish_job(user_key, job_id, "ok", None, pass2="skipped")
    except StorageError as exc:
        log_event(logger, logging.ERROR, "storage_failed", error_code=exc.code.value)
        return await _price_only(ctx, result.attempts)
    return priced


async def _store_failure(
    ctx: BotContext, user_key: str, job_id: str | None, exc: VisionError
) -> list[PricedAttempt]:
    """Failed requests that report usage are recorded too (Plan §9.1)."""
    attempts = tuple(a for a in exc.attempts if isinstance(a, AttemptUsage))
    if ctx.storage is None or job_id is None:
        return await _price_only(ctx, attempts)
    try:
        priced = await ctx.storage.record_usage(user_key, job_id, attempts)
        await ctx.storage.finish_job(user_key, job_id, "failed", exc.code.value)
    except StorageError as err:
        log_event(logger, logging.ERROR, "storage_failed", error_code=err.code.value)
        return await _price_only(ctx, attempts)
    return priced


# ------------------------------------------------------------------ cancel, re-analysis, resume


async def cancel_job(ctx: BotContext, user_key: str, job_id: str) -> str:
    ticket = ctx.scheduler.get(job_id)
    persisted = ticket is not None and ticket.persisted
    outcome = ctx.scheduler.cancel(job_id, user_key)
    if outcome in ("queued", "in_flight") and ctx.storage is not None and persisted:
        with contextlib.suppress(StorageError):
            await ctx.storage.request_cancel(user_key, job_id)
    log_event(logger, logging.INFO, "job_cancel_requested", outcome=outcome)
    if outcome == "queued":
        return fa.CANCEL_QUEUED
    if outcome == "in_flight":
        return fa.CANCEL_IN_FLIGHT
    return fa.CANCEL_NOT_POSSIBLE


async def reanalyse(ctx: BotContext, message: Message, user_key: str, image_id: str) -> None:
    """D14: an explicit, charged re-analysis of a stored image (a new job)."""
    bridge = ctx.storage
    correlation_id = get_correlation_id()
    if bridge is None:
        await _reply(message, fa.STORAGE_OFF)
        return
    if not await bridge.available():
        await _reply(message, fa.MAINTENANCE)
        return
    rate = ctx.admission.check_rate(user_key)
    if rate is not None:
        await _reply(message, fa.error(rate, correlation_id))
        return
    decision = await _limit_check(ctx, user_key, None)
    if decision is not None and not decision.allowed:
        await _reply(message, fa.error(decision.code or ErrorCode.INTERNAL, correlation_id))
        return
    try:
        job_id = await bridge.create_job(user_key, image_id)
        image = await bridge.read_prepared(user_key, image_id)
    except StorageError:
        await _reply(message, fa.IMAGE_NOT_FOUND)
        return
    try:
        ticket = ctx.scheduler.admit(user_key, job_id)
    except AdmissionRefused as refused:
        with contextlib.suppress(StorageError):
            await bridge.finish_job(
                user_key, job_id, "rejected", refused.code.value, stage="failed"
            )
        await _reply(message, fa.error(refused.code, correlation_id))
        return
    ticket.persisted = True
    view = JobView(message)
    try:
        await view.show(fa.REANALYSE_STARTED, reply_markup=cancel_keyboard(job_id))
        await _provider_stage(
            ctx,
            ticket,
            view,
            user_key,
            image,
            image_id,
            correlation_id=correlation_id,
            warnings=_warnings(decision),
        )
    except Exception as exc:
        log_event(logger, logging.ERROR, "update_failed", error_type=_error_type(exc))
        await view.show(fa.error(ErrorCode.INTERNAL, correlation_id))
    finally:
        ctx.scheduler.finish(ticket)


async def resume_jobs(ctx: BotContext) -> tuple[int, int]:
    """Start-up recovery (Plan §19.7): jobs stored but never sent are re-queued and
    processed in the background (their results appear in the user's history; no chat ID
    is stored, so no Telegram reply is possible); jobs that may have been sent become
    ``interrupted`` and are never re-sent. Returns (re-queued, interrupted)."""
    bridge = ctx.storage
    if bridge is None:
        return 0, 0
    requeue, interrupted = await bridge.recover_jobs()
    tasks: list[asyncio.Task[None]] = []
    for user_key, job_id, image_id in requeue:
        try:
            ticket = ctx.scheduler.admit(user_key, job_id)
        except AdmissionRefused:
            with contextlib.suppress(StorageError):
                await bridge.finish_job(
                    user_key, job_id, "rejected", ErrorCode.QUEUE_FULL.value, stage="failed"
                )
            continue
        ticket.persisted = True
        tasks.append(asyncio.create_task(_resume_one(ctx, ticket, user_key, image_id)))
    ctx.background.update(tasks)
    for task in tasks:
        task.add_done_callback(ctx.background.discard)
    log_event(logger, logging.INFO, "jobs_recovered", requeued=len(tasks), interrupted=interrupted)
    return len(tasks), interrupted


async def sync_api_jobs(ctx: BotContext) -> tuple[int, int]:
    """Carry out job actions the Mini App API recorded (Plan §14.1: the API process never
    calls the processor). Cancel requests reach the jobs the bot holds (D15 applies);
    retries recorded by the API are admitted within the same queue and limits and run in
    the background (their result appears in the Mini App). Returns (started, cancelled)."""
    bridge = ctx.storage
    if bridge is None or not bridge.storage.started:
        return 0, 0
    cancelled = 0
    for user_key, job_id, stage in await bridge.cancel_requests():
        ticket = ctx.scheduler.get(job_id)
        if ticket is not None:
            if not ticket.cancel_requested and ctx.scheduler.cancel(job_id, user_key) in (
                "queued", "in_flight"
            ):  # fmt: skip
                cancelled += 1
        elif stage == "queued" and await bridge.cancel_queued(user_key, job_id):
            cancelled += 1
    started = 0
    for user_key, job_id, image_id in await bridge.api_jobs():
        if ctx.scheduler.get(job_id) is not None:
            continue
        decision = await _limit_check(ctx, user_key, None)
        if decision is not None and not decision.allowed:
            code = decision.code or ErrorCode.INTERNAL
            await bridge.finish_job(user_key, job_id, "rejected", code.value, stage="failed")
            continue
        try:
            ticket = ctx.scheduler.admit(user_key, job_id)
        except AdmissionRefused:
            await bridge.finish_job(
                user_key, job_id, "rejected", ErrorCode.QUEUE_FULL.value, stage="failed"
            )
            continue
        ticket.persisted = True
        task = asyncio.create_task(_resume_one(ctx, ticket, user_key, image_id))
        ctx.background.add(task)
        task.add_done_callback(ctx.background.discard)
        started += 1
    if started or cancelled:
        log_event(logger, logging.INFO, "api_jobs_synced", started=started, cancelled=cancelled)
    return started, cancelled


async def _resume_one(ctx: BotContext, ticket: Ticket, user_key: str, image_id: str) -> None:
    try:
        assert ctx.storage is not None  # noqa: S101 - only scheduled with storage on
        image = await ctx.storage.read_prepared(user_key, image_id)
        await _provider_stage(
            ctx, ticket, JobView(None), user_key, image, image_id, correlation_id=None
        )
    except Exception as exc:
        log_event(logger, logging.ERROR, "update_failed", error_type=_error_type(exc))
    finally:
        ctx.scheduler.finish(ticket)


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
