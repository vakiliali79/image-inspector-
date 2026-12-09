"""Command-line entry point (``python -m image_inspector``).

* ``python -m image_inspector`` runs the Telegram bot (long polling) until SIGTERM/SIGINT.
* ``python -m image_inspector --self-check`` validates the configuration, prepares the
  temp root and database, starts the workers, runs one generated test image through the
  pipeline (with OCR enabled, an image with rendered English text and digits that must
  be detected), shuts everything down and exits. It never contacts Telegram, so it is
  used for container smoke tests.

Exit codes: 0 = ok, 2 = configuration invalid, 3 = temporary storage error,
4 = database error, 5 = workers failed to start, 6 = self-check job failed,
7 = OCR library or model files missing.
"""

import argparse
import asyncio
import io
import logging
import sys
from collections.abc import Sequence

from image_inspector import __version__
from image_inspector.config import Settings, load_settings
from image_inspector.errors import (
    ConfigError,
    OcrUnavailableError,
    StorageError,
    TempStorageError,
    WorkerError,
)
from image_inspector.log_fields import (
    ERROR_CODE_FIELD,
    VERSION_FIELD,
    BoolField,
    EnumField,
    IntField,
)
from image_inspector.logging_setup import (
    configure_logging,
    correlation_scope,
    declare_event,
    log_event,
)

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_STORAGE = 3
EXIT_DATABASE = 4
EXIT_WORKERS = 5
EXIT_SELF_CHECK = 6
EXIT_OCR = 7

# Field schemas mirror the Settings constraints (checked by tests/test_log_schemas.py).
declare_event(
    "startup",
    version=VERSION_FIELD,
    app_env=EnumField({"development", "test", "production"}),
    log_level=EnumField({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}),
    log_format=EnumField({"json", "console"}),
    job_timeout_seconds=IntField(5, 600),
    worker_count=IntField(1, 32),
    queue_max_size=IntField(1, 1_000),
    max_file_size_mb=IntField(1, 20),
    max_image_pixels=IntField(1_000_000, 200_000_000),
    stale_dir_max_age_seconds=IntField(60, 86_400),
    min_image_side=IntField(1, 1_024),
    rate_limit_per_minute=IntField(1, 60),
    worker_max_jobs=IntField(1, 100_000),
    worker_rss_limit_mb=IntField(64, 16_384),
    allowed_user_count=IntField(0, 10_000),
    admin_user_count=IntField(0, 10_000),
    access_mode=EnumField({"allow_list", "public"}),
    ocr_enabled=BoolField(),
    ocr_target_line_height=IntField(24, 96),
    quality_enabled=BoolField(),
    classification_enabled=BoolField(),
)
declare_event("temp_storage_unavailable", error_code=ERROR_CODE_FIELD)
declare_event("database_unavailable", error_code=ERROR_CODE_FIELD)
declare_event("workers_unavailable", error_code=ERROR_CODE_FIELD)
declare_event("ocr_unavailable", error_code=ERROR_CODE_FIELD)
# Self-check OCR: counts only, never the recognised text.
declare_event("self_check_ocr", lines=IntField(0, 400), text_detected=BoolField())
declare_event("self_check_quality", status=EnumField({"ok", "failed"}), issues=IntField(0, 32))
# Self-check classification: status and decided flag only, never scores or text.
declare_event("self_check_classification", status=EnumField({"ok", "failed"}), decided=BoolField())
declare_event("self_check_passed", width=IntField(1, 10_000), height=IntField(1, 10_000))
declare_event("self_check_failed", error_code=ERROR_CODE_FIELD)

logger = logging.getLogger("image_inspector")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="image_inspector", description="Image Inspector bot")
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="start services, run one generated test image, stop (no Telegram access)",
    )
    return parser.parse_args(argv)


async def _self_check(settings: Settings) -> int:
    # Self-check only: the bot process otherwise never decodes images.
    from PIL import Image, ImageDraw, ImageFont

    from image_inspector.bot.app import start_services, stop_services
    from image_inspector.errors import ErrorCode

    services = await start_services(settings)
    try:
        job_dir = services.temp.create_job_dir()
        buffer = io.BytesIO()
        if settings.ocr_enabled:
            image = Image.new("RGB", (480, 96), "white")
            draw = ImageDraw.Draw(image)
            draw.text(
                (16, 24), "SELF CHECK 0123456789", fill="black", font=ImageFont.load_default(32)
            )
        else:
            image = Image.new("RGB", (64, 48), (200, 100, 50))
        image.save(buffer, format="PNG")
        with services.temp.open_new_file(job_dir, "in.bin") as handle:
            handle.write(buffer.getvalue())
        outcome = await services.supervisor.run_job(job_dir, "in.bin")
    finally:
        await stop_services(services, settings)
    leftovers = [*services.temp.jobs_dir.iterdir(), *services.temp.workers_dir.iterdir()]
    ocr_missing = settings.ocr_enabled and (outcome.ocr is None or not outcome.ocr.text_detected)
    quality_wanted = settings.ocr_enabled and settings.quality_enabled
    quality_missing = quality_wanted and (outcome.quality is None or outcome.quality.status != "ok")
    classification_wanted = settings.ocr_enabled and settings.classification_enabled
    classification_missing = classification_wanted and (
        outcome.classification is None or outcome.classification.status != "ok"
    )
    if (
        outcome.status != "ok"
        or outcome.metadata is None
        or leftovers
        or ocr_missing
        or quality_missing
        or classification_missing
    ):
        code = outcome.error_code or ErrorCode.INTERNAL
        log_event(logger, logging.ERROR, "self_check_failed", error_code=code.value)
        return EXIT_SELF_CHECK
    if outcome.ocr is not None:
        log_event(
            logger,
            logging.INFO,
            "self_check_ocr",
            lines=outcome.ocr.stats.line_count,
            text_detected=outcome.ocr.text_detected,
        )
    if outcome.quality is not None:
        log_event(
            logger,
            logging.INFO,
            "self_check_quality",
            status=outcome.quality.status,
            issues=len(outcome.quality.issues),
        )
    if outcome.classification is not None:
        log_event(
            logger,
            logging.INFO,
            "self_check_classification",
            status=outcome.classification.status,
            decided=outcome.classification.decided,
        )
    log_event(
        logger,
        logging.INFO,
        "self_check_passed",
        width=outcome.metadata.width,
        height=outcome.metadata.height,
    )
    return EXIT_OK


async def _run(settings: Settings, self_check: bool) -> int:
    from image_inspector.bot.app import run_bot

    if self_check:
        return await _self_check(settings)
    await run_bot(settings)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        # Logging is not configured yet; print field names and messages only.
        print(f"image-inspector: {exc}", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_CONFIG

    configure_logging(settings)
    with correlation_scope():
        log_event(logger, logging.INFO, "startup", version=__version__, **settings.public_summary())
        try:
            return asyncio.run(_run(settings, args.self_check))
        except TempStorageError as exc:
            log_event(logger, logging.ERROR, "temp_storage_unavailable", error_code=exc.code.value)
            return EXIT_STORAGE
        except StorageError as exc:
            log_event(logger, logging.ERROR, "database_unavailable", error_code=exc.code.value)
            return EXIT_DATABASE
        except OcrUnavailableError as exc:
            log_event(logger, logging.ERROR, "ocr_unavailable", error_code=exc.code.value)
            return EXIT_OCR
        except WorkerError as exc:
            log_event(logger, logging.ERROR, "workers_unavailable", error_code=exc.code.value)
            return EXIT_WORKERS
