"""Bot lifecycle: start-up, polling, periodic maintenance and graceful shutdown.

Start-up order: temp root → database (+ retention pruning) → worker supervisor
(startup recovery sweep, purge, spawn, READY) → Telegram polling.
Shutdown order (SIGTERM/SIGINT, handled by aiogram's polling loop): stop polling →
stop admitting jobs → let in-flight jobs finish within ``SHUTDOWN_GRACE_SECONDS`` →
terminate all workers (the full termination sequence) → close the database → purge
the temp root → close the Telegram and DeepSeek HTTP sessions.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Final

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from image_inspector.bot.handlers import (
    AccessControl,
    BotContext,
    CorrelationAndErrorBoundary,
    build_router,
)
from image_inspector.bot.limits import AdmissionControl
from image_inspector.config import Settings
from image_inspector.log_fields import BoolField, IntField
from image_inspector.logging_setup import correlation_scope, declare_event, log_event
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.security.tempfiles import TempStorage
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database, Retention
from image_inspector.vision.client import DeepSeekVision, VisionConfig
from image_inspector.workers.supervisor import SupervisorConfig, WorkerSupervisor

logger = logging.getLogger(__name__)

MAINTENANCE_INTERVAL_SECONDS: Final[float] = 3600.0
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
    wal_cleared=BoolField(),
)
# A WAL checkpoint after a deletion could not complete (another reader); retried hourly.
declare_event("db_wal_checkpoint_pending")
declare_event("bot_polling_started")
declare_event("bot_stopping")
declare_event("bot_stopped")
declare_event("maintenance_failed")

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
    )


@dataclass
class Services:
    temp: TempStorage
    db: AsyncDatabase
    supervisor: WorkerSupervisor
    admission: AdmissionControl


async def start_services(settings: Settings) -> Services:
    """Start temp storage, database and workers. Raises on failure (nothing left running)."""
    temp = TempStorage(settings.temp_root, stale_after_seconds=settings.stale_dir_max_age_seconds)
    temp.prepare()
    db = AsyncDatabase(Database(settings.data_dir / DB_FILENAME))
    await db.open()
    try:
        await prune(db, settings)
        supervisor = WorkerSupervisor(supervisor_config(settings), temp)
        await supervisor.start()
    except BaseException:
        await db.close()
        raise
    admission = AdmissionControl(
        workers=settings.worker_count,
        queue_max=settings.queue_max_size,
        per_minute=settings.rate_limit_per_minute,
    )
    return Services(temp, db, supervisor, admission)


async def stop_services(services: Services, settings: Settings) -> None:
    services.admission.close()
    try:
        await services.supervisor.shutdown(grace=float(settings.shutdown_grace_seconds))
    finally:
        with contextlib.suppress(Exception):
            await services.db.close()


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


async def run_bot(settings: Settings) -> None:
    for name in _THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    services = await start_services(settings)
    bot = make_bot(settings)
    vision = DeepSeekVision(vision_config(settings))
    ctx = BotContext(
        settings=settings,
        pseudonymizer=Pseudonymizer(settings.pseudonym_key),
        db=services.db,
        runner=services.supervisor,
        temp=services.temp,
        admission=services.admission,
        vision=vision,
    )
    dispatcher = build_dispatcher(ctx)
    maintenance = asyncio.create_task(_maintenance(services, settings, ctx), name="maintenance")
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
        maintenance.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await maintenance
        try:
            await stop_services(services, settings)
        finally:
            with contextlib.suppress(Exception):
                await bot.session.close()
            with contextlib.suppress(Exception):
                await vision.close()
        log_event(logger, logging.INFO, "bot_stopped")
