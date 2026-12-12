"""Bot lifecycle: start-up, polling, periodic maintenance and graceful shutdown.

Start-up order: temp root → database (+ migrations, retention pruning) → secure storage
when ``STORAGE_ENABLED`` (bot lock, key holder, ledger verification, start-up replay;
fail closed on a missing ledger, maintenance mode while no key is held) → worker
supervisor (startup recovery sweep, purge, spawn, READY) → Telegram polling.

With secure storage the maintenance loop ticks every minute (roll, backup, hand-over,
auto-purge, verifier, pool top-up). After a committed roll, and before the process's key
lifetime limit, the bot stops polling and re-executes itself, which drops every cached key
(Plan §7.3; ``docs/phases/PHASE_7.md`` P7-6). A watchdog thread exits the process at its
hard limit independently of the event loop.
Shutdown order (SIGTERM/SIGINT, handled by aiogram's polling loop): stop polling →
stop admitting jobs → let in-flight jobs finish within ``SHUTDOWN_GRACE_SECONDS`` →
terminate all workers (the full termination sequence) → close the database → purge
the temp root → close the Telegram and DeepSeek HTTP sessions.
"""

import asyncio
import contextlib
import logging
import os
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Final

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import MenuButtonWebApp, WebAppInfo

from image_inspector.bot.handlers import (
    AccessControl,
    BotContext,
    CorrelationAndErrorBoundary,
    build_router,
    resume_jobs,
    sync_api_jobs,
)
from image_inspector.bot.limits import AdmissionControl
from image_inspector.bot.storage_bridge import StorageBridge
from image_inspector.clock import clock_from_env
from image_inspector.config import Settings
from image_inspector.errors import StorageError
from image_inspector.keyholder.client import KeyHolderClient
from image_inspector.log_fields import BoolField, IntField
from image_inspector.logging_setup import correlation_scope, declare_event, log_event
from image_inspector.queue.idempotency import KeyedHashes
from image_inspector.queue.resilience import CircuitBreaker, RequestPacer, RetryPolicy
from image_inspector.queue.scheduler import FairScheduler
from image_inspector.queue.usage_limits import LimitConfig, UsageLimits
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database, Retention
from image_inspector.storage.keys import KeysUnavailableError, alert
from image_inspector.storage.restore import bot_lock
from image_inspector.storage.secure import SecureStorage
from image_inspector.vision.client import DeepSeekVision, Reliability, VisionConfig
from image_inspector.workers.supervisor import SupervisorConfig, WorkerSupervisor

logger = logging.getLogger(__name__)

MAINTENANCE_INTERVAL_SECONDS: Final[float] = 3600.0
STORAGE_TICK_SECONDS: Final[float] = 60.0
API_SYNC_SECONDS: Final[float] = 2.0  # P11: cancel and retry requests from the Mini App
# Recycle this long before the key lifetime limit; the watchdog exits at the limit.
LIFETIME_MARGIN_SECONDS: Final[float] = 3600.0
EXIT_LIFETIME: Final[int] = 81
# Decode, sanitise, fit and re-encode the image in the isolated worker; the bot then
# sends the prepared JPEG to DeepSeek (docs/phases/DEEPSEEK_MIGRATION.md).
VISION_PREP_PIPELINE: Final[str] = "image_inspector.pipeline.vision_prep:run"
_ROWS = IntField(0, 1_000_000_000)

declare_event(
    "db_pruned",
    events=_ROWS,
    user_daily_usage=_ROWS,
    user_settings=_ROWS,
    global_daily_stats=_ROWS,
    pre_migration_copies=_ROWS,
    wal_cleared=BoolField(),
)
# A WAL checkpoint after a deletion could not complete (another reader); retried hourly.
declare_event("db_wal_checkpoint_pending")
declare_event("bot_polling_started")
declare_event("webapp_menu_button", ok=BoolField())
declare_event("bot_stopping")
declare_event("bot_stopped")
declare_event("maintenance_failed")
declare_event("bot_recycling")
declare_event("storage_started", bootstrapped=BoolField(), replayed=_ROWS)
declare_event("storage_maintenance_mode")

# aiogram's own records are replaced by a fixed marker by the fail-closed formatter;
# keep only warnings and errors so that the log is not flooded with markers.
_THIRD_PARTY_LOGGERS: Final[tuple[str, ...]] = ("aiogram", "aiohttp", "asyncio")


def supervisor_config(settings: Settings) -> SupervisorConfig:
    return SupervisorConfig(
        worker_count=settings.worker_count,
        job_timeout=float(settings.job_timeout_seconds),
        kill_grace=settings.worker_kill_grace_seconds,
        start_timeout=float(settings.worker_start_timeout_seconds),
        rss_limit_bytes=settings.worker_rss_limit_mb * 1024 * 1024,
        max_jobs_per_worker=settings.worker_max_jobs,
        max_pixels=settings.max_image_pixels,
        min_side=settings.min_image_side,
        pipeline=VISION_PREP_PIPELINE,
        pipeline_options=settings.prep_options(),
    )


def retention(settings: Settings) -> Retention:
    return Retention(
        events_days=settings.events_retention_days,
        usage_days=settings.usage_retention_days,
        settings_inactive_days=settings.settings_inactive_days,
        global_stats_days=settings.global_stats_retention_days,
    )


def vision_config(settings: Settings) -> VisionConfig:
    key = settings.deepseek_api_key
    return VisionConfig(
        api_key=key.get_secret_value() if key is not None else None,
        base_url=settings.deepseek_base_url,
        model=settings.deepseek_model,
        timeout_seconds=float(settings.deepseek_timeout_seconds),
        max_tokens=settings.deepseek_max_tokens,
        review_max_tokens=settings.review_max_tokens,
    )


def scheduler(settings: Settings) -> FairScheduler:
    return FairScheduler(
        global_capacity=settings.queue_capacity,
        user_capacity=settings.user_queue_capacity,
        user_concurrency=settings.user_concurrency,
        provider_concurrency=settings.provider_concurrency,
    )


def limit_config(settings: Settings) -> LimitConfig:
    return LimitConfig(
        user_daily_images=settings.user_daily_image_limit,
        user_monthly_images=settings.user_monthly_image_limit,
        user_monthly_cost_micro=settings.usd_micro(settings.user_monthly_cost_ceiling_usd),
        global_daily_cost_micro=settings.usd_micro(settings.global_daily_cost_ceiling_usd),
        global_monthly_cost_micro=settings.usd_micro(settings.global_monthly_cost_ceiling_usd),
        reservation_input_tokens=settings.cost_reservation_input_tokens,
        max_output_tokens=settings.deepseek_max_tokens,
    )


def reliability(settings: Settings) -> Reliability:
    return Reliability(
        policy=RetryPolicy(
            max_retries=settings.provider_max_retries,
            deadline_seconds=float(settings.provider_pass_deadline_seconds),
        ),
        breaker=CircuitBreaker(
            threshold=settings.circuit_breaker_threshold,
            cooldown=float(settings.circuit_breaker_cooldown_seconds),
        ),
        pacer=RequestPacer(per_minute=settings.provider_requests_per_minute),
    )


BREAKER_STATE: Final[str] = "provider_breaker"


WEBAPP_BUTTON_TEXT: Final[str] = "برنامه"


async def set_menu_button(bot: Bot, url: str) -> None:
    """Point Telegram's menu button at the Mini App. A failure is logged and ignored: the
    bot works without the button."""
    try:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text=WEBAPP_BUTTON_TEXT, web_app=WebAppInfo(url=url))
        )
        ok = True
    except Exception:
        ok = False
    log_event(logger, logging.INFO if ok else logging.WARNING, "webapp_menu_button", ok=ok)


async def persist_breaker(
    bridge: StorageBridge, breaker: CircuitBreaker
) -> list[asyncio.Task[None]]:
    """Load the persisted breaker state (Plan §19.4) and keep it saved on every change."""
    with contextlib.suppress(StorageError, ValueError, KeysUnavailableError):
        raw = await bridge.queue_state(BREAKER_STATE)
        if raw:
            failures, _, open_until = raw.partition(":")
            breaker.load({"failures": float(failures), "open_until": float(open_until)})
    pending: list[asyncio.Task[None]] = []

    async def save(value: str) -> None:
        with contextlib.suppress(StorageError, KeysUnavailableError):
            await bridge.set_queue_state(BREAKER_STATE, value)

    def changed(b: CircuitBreaker) -> None:
        task = asyncio.get_running_loop().create_task(save(f"{b.failures}:{b.open_until:.3f}"))
        pending.append(task)
        task.add_done_callback(lambda t: pending.remove(t) if t in pending else None)

    breaker.on_change = changed
    return pending


@dataclass
class Services:
    temp: TempStorage
    db: AsyncDatabase
    supervisor: WorkerSupervisor
    admission: AdmissionControl
    storage: StorageBridge | None = None
    locks: ExitStack = field(default_factory=ExitStack)
    recycle: asyncio.Event = field(default_factory=asyncio.Event)


def make_storage(settings: Settings, db: AsyncDatabase) -> StorageBridge:
    if settings.keyholder_socket is None or settings.backup_dir is None:  # pragma: no cover
        raise StorageError("storage settings incomplete")  # also refused by Settings
    storage = SecureStorage(
        conn=db.sync.connection,
        clock=clock_from_env(settings.app_env),
        kh=KeyHolderClient(
            str(settings.keyholder_socket), separate_uid=settings.app_env == "production"
        ),
        data_dir=settings.data_dir,
        backup_dir=settings.backup_dir,
        offsite_dir=settings.offsite_dir,
        roll_offset=settings.roll_offset,
        app_env=settings.app_env,
        quota_bytes=settings.user_storage_quota_bytes,
    )
    return StorageBridge(db, storage, model=settings.deepseek_model)


async def start_storage(bridge: StorageBridge, db: AsyncDatabase) -> bool:
    """Start secure storage. False while the key holder cannot serve (maintenance mode);
    a missing or truncated ledger raises (the bot refuses to start, Plan §8.2)."""
    try:
        report = await db.run(bridge.storage.start)
    except KeysUnavailableError:
        log_event(logger, logging.WARNING, "storage_maintenance_mode")
        return False
    replayed = (report.replay.images + report.replay.users) if report.replay else 0
    log_event(logger, logging.INFO, "storage_started", bootstrapped=report.bootstrapped,
              replayed=min(replayed, 1_000_000_000))  # fmt: skip
    return True


async def start_services(settings: Settings) -> Services:
    """Start temp storage, database and workers. Raises on failure (nothing left running)."""
    temp = TempStorage(settings.temp_root, stale_after_seconds=settings.stale_dir_max_age_seconds)
    temp.prepare()
    locks = ExitStack()
    if settings.storage_enabled:
        # Held for the process lifetime; the restore tool takes the same lock.
        locks.enter_context(bot_lock(settings.data_dir))
    backup_dir = settings.backup_dir / "pre-migration" if settings.backup_dir else None
    db = AsyncDatabase(
        Database(
            settings.data_dir / DB_FILENAME, backup_dir=backup_dir, read_gid=settings.data_read_gid
        )
    )
    try:
        await db.open()
    except BaseException:
        locks.close()
        raise
    bridge: StorageBridge | None = None
    try:
        await prune(db, settings)
        if settings.storage_enabled:
            bridge = make_storage(settings, db)
            await start_storage(bridge, db)
        supervisor = WorkerSupervisor(supervisor_config(settings), temp)
        await supervisor.start()
    except BaseException:
        await db.close()
        locks.close()
        raise
    admission = AdmissionControl(
        workers=settings.worker_count,
        queue_max=settings.queue_max_size,
        per_minute=settings.rate_limit_per_minute,
    )
    return Services(temp, db, supervisor, admission, bridge, locks)


async def stop_services(services: Services, settings: Settings) -> None:
    services.admission.close()
    try:
        await services.supervisor.shutdown(grace=float(settings.shutdown_grace_seconds))
    finally:
        with contextlib.suppress(Exception):
            await services.db.close()
        services.locks.close()


async def prune(db: AsyncDatabase, settings: Settings) -> None:
    counts = await db.prune(retention(settings))
    wal_cleared = bool(counts.pop("wal_cleared"))
    log_event(logger, logging.INFO, "db_pruned", wal_cleared=wal_cleared, **counts)
    if not wal_cleared:
        log_event(logger, logging.WARNING, "db_wal_checkpoint_pending")


def sweep_temp(services: Services, ctx: BotContext) -> int:
    """Periodic stale sweep that never touches a live worker's or job's directory."""
    active = [*services.supervisor.active_paths(), *ctx.active_jobs]
    return services.temp.sweep_stale(active=active)


async def _maintenance(services: Services, settings: Settings, ctx: BotContext) -> None:
    while True:
        await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
        with correlation_scope():
            try:
                await prune(services.db, settings)
                sweep_temp(services, ctx)
            except Exception:
                log_event(logger, logging.ERROR, "maintenance_failed")


async def _storage_loop(services: Services, dispatcher: Dispatcher) -> None:
    """Every minute: start storage if it is in maintenance mode, then one maintenance
    tick. Recycles the process after a committed roll and before the lifetime limit."""
    bridge = services.storage
    if bridge is None:
        return
    while True:
        await asyncio.sleep(STORAGE_TICK_SECONDS)
        with correlation_scope():
            try:
                if not bridge.storage.started:
                    await start_storage(bridge, services.db)
                    continue
                await bridge.tick()
                limit = await bridge.lifetime_limit()
                near_limit = (
                    limit is not None and await bridge.now() >= limit - LIFETIME_MARGIN_SECONDS
                )
                if bridge.storage.recycle_requested or near_limit:
                    log_event(logger, logging.INFO, "bot_recycling")
                    services.recycle.set()
                    await dispatcher.stop_polling()
                    return
            except StorageError:
                log_event(logger, logging.ERROR, "maintenance_failed")
            except Exception:
                log_event(logger, logging.ERROR, "maintenance_failed")


async def _api_sync_loop(ctx: BotContext) -> None:
    """Every 2 seconds: carry out job actions recorded by the Mini App API (P11)."""
    while True:
        await asyncio.sleep(API_SYNC_SECONDS)
        with correlation_scope():
            try:
                await sync_api_jobs(ctx)
            except Exception:
                log_event(logger, logging.ERROR, "maintenance_failed")


def start_watchdog(bridge: StorageBridge) -> threading.Thread:
    """Exit at the hard key lifetime limit, independently of the event loop (Plan §7.3)."""

    def watch() -> None:
        while True:
            time.sleep(5.0)
            limit = bridge.storage.keys.lifetime_limit()
            if limit is not None and bridge.storage.clock.now() >= limit:
                alert("lifetime_exit")
                logging.shutdown()
                os._exit(EXIT_LIFETIME)

    thread = threading.Thread(target=watch, daemon=True, name="bot-key-watchdog")
    thread.start()
    return thread


def build_dispatcher(ctx: BotContext) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.update.outer_middleware(CorrelationAndErrorBoundary())
    access = AccessControl(ctx.settings)
    dispatcher.message.outer_middleware(access)
    dispatcher.callback_query.outer_middleware(access)
    dispatcher["ctx"] = ctx
    dispatcher.include_router(build_router())
    return dispatcher


def make_bot(settings: Settings) -> Bot:
    return Bot(
        token=settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=None, link_preview_is_disabled=True),
    )


async def run_bot(settings: Settings) -> bool:
    """Run until stopped. True if the process must re-execute itself (key recycling)."""
    for name in _THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    services = await start_services(settings)
    bot = make_bot(settings)
    shared = reliability(settings)
    breaker_saves: list[asyncio.Task[None]] = []
    if services.storage is not None:
        breaker_saves = await persist_breaker(services.storage, shared.breaker)
    vision = DeepSeekVision(vision_config(settings), reliability=shared)
    ctx = BotContext(
        settings=settings,
        pseudonymizer=Pseudonymizer(settings.pseudonym_key),
        db=services.db,
        runner=services.supervisor,
        temp=services.temp,
        admission=services.admission,
        vision=vision,
        storage=services.storage,
        scheduler=scheduler(settings),
        limits=UsageLimits(limit_config(settings), services.db.usage_window),
        hashes=KeyedHashes(settings.pseudonym_key.get_secret_value().encode("utf-8")),
    )
    dispatcher = build_dispatcher(ctx)
    if services.storage is not None and services.storage.storage.started:
        with contextlib.suppress(StorageError, KeysUnavailableError):
            await resume_jobs(ctx)
    maintenance = asyncio.create_task(_maintenance(services, settings, ctx), name="maintenance")
    storage_task = asyncio.create_task(_storage_loop(services, dispatcher), name="storage")
    api_sync = asyncio.create_task(_api_sync_loop(ctx), name="api-sync")
    if services.storage is not None:
        start_watchdog(services.storage)
    if settings.webapp_url:
        await set_menu_button(bot, settings.webapp_url)
    try:
        log_event(logger, logging.INFO, "bot_polling_started")
        await dispatcher.start_polling(
            bot,
            handle_signals=True,
            close_bot_session=False,
            allowed_updates=["message", "callback_query"],
        )
    finally:
        log_event(logger, logging.INFO, "bot_stopping")
        ctx.scheduler.close()
        for job in list(ctx.background):
            job.cancel()
        for job in list(ctx.background) + breaker_saves:
            with contextlib.suppress(BaseException):
                await job
        for task in (maintenance, storage_task, api_sync):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        try:
            await stop_services(services, settings)
        finally:
            with contextlib.suppress(Exception):
                await bot.session.close()
            with contextlib.suppress(Exception):
                await vision.close()
        log_event(logger, logging.INFO, "bot_stopped")
    return services.recycle.is_set()
