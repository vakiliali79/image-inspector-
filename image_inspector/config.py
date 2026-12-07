"""Environment-based configuration (pydantic-settings).

Settings are read from environment variables (case-insensitive, no prefix) and,
optionally, from a secrets directory (Docker secrets: one file per setting,
named after the setting, for example ``/run/secrets/bot_token``). No ``.env``
file is loaded implicitly; use your shell, ``uv run --env-file .env`` or the
Compose ``env_file`` instead.

All numeric limits are configurable defaults, **not measurements** of any VPS.
The full reference is in ``docs/CONFIGURATION.md``.

Validation errors never contain secret values: ``hide_input_in_errors`` is set
and :func:`load_settings` converts pydantic errors into :class:`ConfigError`
with field names and messages only.
"""

import os
import re
import tempfile
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from image_inspector.errors import ConfigError

DEFAULT_SECRETS_DIR: Final[Path] = Path("/run/secrets")

_BOT_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,64}")
_PLACEHOLDER_PREFIX: Final[str] = "REPLACE"
MIN_PSEUDONYM_KEY_BYTES: Final[int] = 32
MIN_PSEUDONYM_KEY_DISTINCT_CHARS: Final[int] = 8

# A dedicated directory is required for TEMP_ROOT. Shared system locations are
# rejected outright, even though the stale sweep only touches jobs/ and workers/.
_FORBIDDEN_TEMP_ROOTS: Final[frozenset[str]] = frozenset(
    {
        "/",
        "/bin",
        "/boot",
        "/dev",
        "/etc",
        "/home",
        "/lib",
        "/lib32",
        "/lib64",
        "/media",
        "/mnt",
        "/opt",
        "/proc",
        "/root",
        "/run",
        "/sbin",
        "/srv",
        "/sys",
        "/tmp",  # noqa: S108 - listed to be *rejected* as a TEMP_ROOT
        "/usr",
        "/var",
        "/var/tmp",  # noqa: S108 - listed to be *rejected* as a TEMP_ROOT
        "/var/lib",
        "/var/log",
        "/app",
    }
)


def _default_temp_root() -> Path:
    return Path(tempfile.gettempdir()) / "image-inspector"


class Settings(BaseSettings):
    """Validated application settings. Instances are immutable."""

    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        env_file=None,
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    bot_token: SecretStr
    pseudonym_key: SecretStr

    temp_root: Path = Field(default_factory=_default_temp_root)
    stale_dir_max_age_seconds: int = Field(default=600, ge=60, le=86_400)

    job_timeout_seconds: int = Field(default=60, ge=5, le=600)
    worker_count: int = Field(default=1, ge=1, le=32)
    queue_max_size: int = Field(default=10, ge=1, le=1_000)
    max_file_size_mb: int = Field(default=20, ge=1, le=20)
    max_image_pixels: int = Field(default=40_000_000, ge=1_000_000, le=200_000_000)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("bot_token")
    @classmethod
    def _check_bot_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if raw.startswith(_PLACEHOLDER_PREFIX):
            raise ValueError("BOT_TOKEN is still the placeholder from .env.example")
        if not _BOT_TOKEN_RE.fullmatch(raw):
            raise ValueError("BOT_TOKEN does not have the Telegram bot token format")
        return value

    @field_validator("pseudonym_key")
    @classmethod
    def _check_pseudonym_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if raw.startswith(_PLACEHOLDER_PREFIX):
            raise ValueError("PSEUDONYM_KEY is still the placeholder from .env.example")
        if len(raw.encode("utf-8")) < MIN_PSEUDONYM_KEY_BYTES:
            raise ValueError(f"PSEUDONYM_KEY must be at least {MIN_PSEUDONYM_KEY_BYTES} bytes")
        if len(set(raw)) < MIN_PSEUDONYM_KEY_DISTINCT_CHARS:
            raise ValueError("PSEUDONYM_KEY has too little variety; generate a random key")
        return value

    @field_validator("temp_root")
    @classmethod
    def _check_temp_root(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("TEMP_ROOT must be an absolute path")
        if ".." in value.parts:
            raise ValueError("TEMP_ROOT must not contain '..' components")
        normalized = Path(os.path.normpath(value))
        if str(normalized) in _FORBIDDEN_TEMP_ROOTS:
            raise ValueError("TEMP_ROOT must be a dedicated directory, not a system directory")
        return normalized

    @model_validator(mode="after")
    def _check_combinations(self) -> Self:
        if self.bot_token.get_secret_value() == self.pseudonym_key.get_secret_value():
            raise ValueError("PSEUDONYM_KEY must differ from BOT_TOKEN")
        if self.stale_dir_max_age_seconds < 2 * self.job_timeout_seconds:
            raise ValueError(
                "STALE_DIR_MAX_AGE_SECONDS must be at least 2 x JOB_TIMEOUT_SECONDS, "
                "so the sweep can never remove a directory of a running job"
            )
        if self.app_env == "production":
            if self.log_level == "DEBUG":
                raise ValueError("LOG_LEVEL=DEBUG is not allowed when APP_ENV=production")
            if "temp_root" not in self.model_fields_set:
                raise ValueError("TEMP_ROOT must be set explicitly when APP_ENV=production")
        return self

    def public_summary(self) -> dict[str, object]:
        """Non-secret settings, safe to log."""
        return {
            "app_env": self.app_env,
            "log_level": self.log_level,
            "log_format": self.log_format,
            "job_timeout_seconds": self.job_timeout_seconds,
            "worker_count": self.worker_count,
            "queue_max_size": self.queue_max_size,
            "max_file_size_mb": self.max_file_size_mb,
            "max_image_pixels": self.max_image_pixels,
            "stale_dir_max_age_seconds": self.stale_dir_max_age_seconds,
        }


def _format_problem(error: dict[str, object]) -> str:
    loc = error.get("loc") or ()
    field = ".".join(str(part) for part in loc) if isinstance(loc, tuple) and loc else "settings"
    msg = str(error.get("msg", "invalid value"))
    msg = msg.removeprefix("Value error, ")
    if field == "settings":
        return msg
    return f"{field.upper()}: {msg}"


def load_settings(secrets_dir: Path | None = None) -> Settings:
    """Load and validate settings from the environment (and a secrets directory).

    `secrets_dir` defaults to ``/run/secrets`` when that directory exists. Raises
    :class:`ConfigError` listing every problem; secret values are never included.
    """
    directory = secrets_dir
    if directory is None and DEFAULT_SECRETS_DIR.is_dir():
        directory = DEFAULT_SECRETS_DIR
    try:
        if directory is not None:
            return Settings(_secrets_dir=directory)
        return Settings()
    except ValidationError as exc:
        problems = tuple(_format_problem(dict(e)) for e in exc.errors(include_input=False))
        raise ConfigError("configuration is invalid", problems) from None
