"""Phase 1 entry point: ``python -m image_inspector``.

This is a **placeholder entry point**. It validates the configuration, installs the
redacting logger, prepares the temporary root and runs one stale-directory sweep,
then exits. The Telegram bot and the analysis pipeline are not implemented yet
(Phase 2 and later), so nothing is started and no network connection is made.

Exit codes: 0 = foundation ready, 2 = configuration invalid, 3 = temporary storage error.
"""

import logging
import sys

from image_inspector import __version__
from image_inspector.config import load_settings
from image_inspector.errors import ConfigError, TempStorageError
from image_inspector.log_fields import ERROR_CODE_FIELD, VERSION_FIELD, EnumField, IntField
from image_inspector.logging_setup import (
    configure_logging,
    correlation_scope,
    declare_event,
    log_event,
)
from image_inspector.security.tempfiles import TempStorage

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
)
declare_event("temp_storage_unavailable", error_code=ERROR_CODE_FIELD)
declare_event("foundation_ready", phase=IntField(1, 1))

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_STORAGE = 3

logger = logging.getLogger("image_inspector")


def main() -> int:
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
        storage = TempStorage(
            settings.temp_root, stale_after_seconds=settings.stale_dir_max_age_seconds
        )
        try:
            storage.prepare()
            storage.sweep_stale()
        except TempStorageError as exc:
            log_event(logger, logging.ERROR, "temp_storage_unavailable", error_code=exc.code.value)
            return EXIT_STORAGE
        log_event(
            logger,
            logging.INFO,
            "foundation_ready",
            phase=1,  # Phase 1 placeholder: no Telegram bot yet; the process exits.
        )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
