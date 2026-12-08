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
from image_inspector.logging_setup import (
    configure_logging,
    correlation_scope,
    declare_events,
    log_event,
)
from image_inspector.security.tempfiles import TempStorage

declare_events("startup", "temp_storage_unavailable", "foundation_ready")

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
            note="phase 1 placeholder: telegram bot not implemented; exiting",
        )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
