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
FAKE_PSEUDONYM_KEY = "test-pseudonym-key-0123456789abcdefghijklmnop"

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
    return temp_root
