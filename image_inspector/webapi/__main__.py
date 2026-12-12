"""``python -m image_inspector.webapi`` — run the Mini App API process (P11).

``python -m image_inspector.webapi derive-secret OUTPUT`` is an owner tool: it reads the
bot token from the terminal (not echoed), derives ``WEBAPP_SECRET`` and writes it to
``OUTPUT`` with mode 0600. It never prints the token or the secret.

The process binds to ``API_HOST`` (default ``127.0.0.1``). Public exposure is a P15
deployment step that needs the owner's separate authorisation.
"""

import asyncio
import contextlib
import getpass
import logging
import os
import signal
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from aiohttp import web

from image_inspector.clock import clock_from_env
from image_inspector.errors import ConfigError, StorageError
from image_inspector.export.manager import ExportManager
from image_inspector.keyholder.client import KeyHolderClient
from image_inspector.logging_setup import (
    configure_logging,
    declare_event,
    log_event,
    register_secret,
)
from image_inspector.security.pseudonym import Pseudonymizer
from image_inspector.storage.db import DB_FILENAME, AsyncDatabase, Database
from image_inspector.storage.keys import KeysUnavailableError
from image_inspector.storage.secure import SecureStorage
from image_inspector.webapi.app import ApiContext, create_app
from image_inspector.webapi.auth import SessionStore, derive_webapp_secret
from image_inspector.webapi.config import LOOPBACK_HOSTS, ApiSettings, load_api_settings
from image_inspector.webapi.ratelimit import RateLimiter

logger = logging.getLogger("image_inspector.webapi")
declare_event("api_storage_unavailable")
declare_event("api_waiting_for_database")
DB_WAIT_SECONDS = 2.0


def limits_of(settings: ApiSettings) -> dict[str, object]:
    ceiling: Decimal | None = settings.user_monthly_cost_ceiling_usd
    return {
        "daily_images": settings.user_daily_image_limit,
        "monthly_images": settings.user_monthly_image_limit,
        "monthly_cost_ceiling_usd": None if ceiling is None else float(ceiling),
        "storage_quota_bytes": settings.user_storage_quota_bytes,
    }


def build_context(settings: ApiSettings, db: AsyncDatabase, storage: SecureStorage) -> ApiContext:
    clock = storage.clock
    return ApiContext(
        db=db,
        storage=storage,
        sessions=SessionStore(clock),
        pseudonymizer=Pseudonymizer(settings.pseudonym_key),
        webapp_key=settings.webapp_key,
        is_allowed=settings.is_allowed,
        clock=clock,
        quota_bytes=settings.user_storage_quota_bytes,
        limits=limits_of(settings),
        ip_limiter=RateLimiter(clock, settings.api_ip_rate_limit_per_minute),
        user_limiter=RateLimiter(clock, settings.api_rate_limit_per_minute),
        write_limiter=RateLimiter(clock, settings.api_write_rate_limit_per_minute),
        session_limiter=RateLimiter(clock, settings.api_session_rate_limit_per_minute),
        exports=ExportManager(
            db,
            storage,
            clock,
            max_images=settings.export_max_images,
            max_bytes=settings.export_max_bytes,
        ),
        trust_forwarded_for=settings.api_trust_forwarded_for,
    )


async def open_database(settings: ApiSettings) -> AsyncDatabase:
    """Wait until the bot has created and migrated the database (the bot owns the
    schema), so the API can start before or together with the bot."""
    path = settings.data_dir / DB_FILENAME
    waiting = False
    while True:
        if path.exists():
            db = AsyncDatabase(Database(path, owner=False, read_gid=settings.data_read_gid))
            try:
                await db.open()
                return db
            except StorageError:
                with contextlib.suppress(Exception):
                    await db.close()
        if not waiting:
            log_event(logger, logging.WARNING, "api_waiting_for_database")
            waiting = True
        await asyncio.sleep(DB_WAIT_SECONDS)


async def serve(settings: ApiSettings) -> None:
    db = await open_database(settings)
    try:
        storage = SecureStorage(
            conn=db.sync.connection,
            clock=clock_from_env(settings.app_env),
            kh=KeyHolderClient(
                str(settings.keyholder_socket), separate_uid=settings.app_env == "production"
            ),
            data_dir=settings.data_dir,
            backup_dir=settings.data_dir,  # unused: the API takes no backups
            offsite_dir=None,
            roll_offset=0.0,  # unused: the API never rolls
            app_env=settings.app_env,
            quota_bytes=settings.user_storage_quota_bytes,
        )
        try:
            await db.run(storage.attach)
        except KeysUnavailableError:
            # Storage disabled (no production KMS yet) or the key holder not running: serve
            # the Mini App and answer data routes with 503 until the keys become available.
            log_event(logger, logging.WARNING, "api_storage_unavailable")
        runner = web.AppRunner(create_app(build_context(settings, db, storage)), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, settings.api_host, settings.api_port).start()
        log_event(logger, logging.INFO, "api_started",
                  loopback=settings.api_host in LOOPBACK_HOSTS)  # fmt: skip
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        await runner.cleanup()
    finally:
        await db.close()


def derive_secret(output: Path) -> int:
    token = getpass.getpass("Bot token (not shown): ").strip()
    if not token:
        print("no token given", file=sys.stderr)
        return 2
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(derive_webapp_secret(token).hex())
    print(f"WEBAPP_SECRET written to {output} (mode 0600)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["derive-secret"]:
        if len(args) != 2:
            print("usage: python -m image_inspector.webapi derive-secret OUTPUT", file=sys.stderr)
            return 2
        return derive_secret(Path(args[1]))
    try:
        settings = load_api_settings()
    except ConfigError as exc:
        print(f"{exc}:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    register_secret(settings.webapp_secret.get_secret_value())
    register_secret(settings.pseudonym_key.get_secret_value())
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
