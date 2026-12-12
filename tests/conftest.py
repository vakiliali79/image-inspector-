"""Shared fixtures. All secret-looking values here are fake test values."""

import logging
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest

from image_inspector import config as config_module
from image_inspector import logging_setup

# Fake values with the right shape. They are not real credentials.
FAKE_BOT_TOKEN = "987654321:AAFakeTokenForTestsOnly_abcdefghijk"
# Development-profile key; the test profile requires (and every other profile refuses)
# secrets with the "test-" prefix (P7 profile separation).
FAKE_PSEUDONYM_KEY = "dev-pseudonym-key-0123456789abcdefghijklmnopq"
FAKE_TEST_PSEUDONYM_KEY = "test-pseudonym-key-0123456789abcdefghijklmnop"

SETTING_ENV_NAMES = (
    "APP_ENV",
    "LOG_LEVEL",
    "LOG_FORMAT",
    "BOT_TOKEN",
    "PSEUDONYM_KEY",
    "TEMP_ROOT",
    "STALE_DIR_MAX_AGE_SECONDS",
    "JOB_TIMEOUT_SECONDS",
    "WORKER_COUNT",
    "QUEUE_MAX_SIZE",
    "MAX_FILE_SIZE_MB",
    "MAX_IMAGE_PIXELS",
    "MIN_IMAGE_SIDE",
    "ALLOWED_USER_IDS",
    "ADMIN_USER_IDS",
    "RATE_LIMIT_PER_MINUTE",
    "DOWNLOAD_TIMEOUT_SECONDS",
    "WORKER_MAX_JOBS",
    "WORKER_RSS_LIMIT_MB",
    "WORKER_KILL_GRACE_SECONDS",
    "WORKER_START_TIMEOUT_SECONDS",
    "SHUTDOWN_GRACE_SECONDS",
    "DATA_DIR",
    "EVENTS_RETENTION_DAYS",
    "USAGE_RETENTION_DAYS",
    "SETTINGS_INACTIVE_DAYS",
    "GLOBAL_STATS_RETENTION_DAYS",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_MODEL",
    "DEEPSEEK_TIMEOUT_SECONDS",
    "DEEPSEEK_MAX_TOKENS",
    "VISION_MAX_SIDE",
    "VISION_JPEG_QUALITY",
    "STORAGE_ENABLED",
    "WEBAPP_URL",
    "KEYHOLDER_SOCKET",
    "BACKUP_DIR",
    "DATA_READ_GID",
    "OFFSITE_DIR",
    "ROLL_TIME_UTC",
    "USER_STORAGE_QUOTA_BYTES",
    "KMS_CREDENTIAL",
    "II_TEST_CLOCK_FILE",
)


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Remove any real settings from the environment and disable /run/secrets lookup."""
    for name in SETTING_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(config_module, "DEFAULT_SECRETS_DIR", tmp_path / "no-secrets-dir")


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    original_showwarning = warnings.showwarning
    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)
    warnings.showwarning = original_showwarning
    logging_setup.clear_registered_secrets()


@pytest.fixture
def valid_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Set a minimal valid environment. Returns the TEMP_ROOT used."""
    temp_root = tmp_path / "ii-tmp"
    monkeypatch.setenv("BOT_TOKEN", FAKE_BOT_TOKEN)
    monkeypatch.setenv("PSEUDONYM_KEY", FAKE_PSEUDONYM_KEY)
    monkeypatch.setenv("TEMP_ROOT", str(temp_root))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "ii-data"))
    return temp_root
