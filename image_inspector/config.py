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
from typing import Annotated, Final, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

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


def _default_data_dir() -> Path:
    return Path.cwd() / "var" / "data"


def _check_dedicated_dir(value: Path, name: str) -> Path:
    if not value.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    if ".." in value.parts:
        raise ValueError(f"{name} must not contain '..' components")
    normalized = Path(os.path.normpath(value))
    if str(normalized) in _FORBIDDEN_TEMP_ROOTS:
        raise ValueError(f"{name} must be a dedicated directory, not a system directory")
    return normalized


# Telegram user IDs are positive integers; 2**52 bounds them generously.
_MAX_TELEGRAM_ID: Final[int] = 2**52
_MAX_USER_LIST: Final[int] = 10_000
UserIdSet = Annotated[frozenset[int], NoDecode]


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
    min_image_side: int = Field(default=32, ge=1, le=1_024)

    # Access control (raw Telegram IDs: configuration only, never stored or logged).
    allowed_user_ids: UserIdSet = frozenset()
    admin_user_ids: UserIdSet = frozenset()
    rate_limit_per_minute: int = Field(default=5, ge=1, le=60)

    # Telegram I/O.
    download_timeout_seconds: int = Field(default=60, ge=5, le=600)

    # Worker supervision (ARCHITECTURE §11).
    worker_max_jobs: int = Field(default=200, ge=1, le=100_000)
    worker_rss_limit_mb: int = Field(default=1_536, ge=64, le=16_384)
    worker_kill_grace_seconds: float = Field(default=2.0, ge=0.1, le=30.0)
    worker_start_timeout_seconds: int = Field(default=60, ge=1, le=600)
    shutdown_grace_seconds: int = Field(default=10, ge=0, le=300)

    # Persistent storage (SQLite) and retention (ARCHITECTURE §5.2).
    data_dir: Path = Field(default_factory=_default_data_dir)
    events_retention_days: int = Field(default=30, ge=1, le=365)
    usage_retention_days: int = Field(default=90, ge=1, le=730)
    settings_inactive_days: int = Field(default=365, ge=1, le=3_650)
    global_stats_retention_days: int = Field(default=365, ge=1, le=3_650)

    # OCR (Phase 3, docs/phases/PHASE_3.md). The library and models are installed in the
    # image under /opt/tesseract by the Dockerfile; workers load them before READY.
    ocr_enabled: bool = True
    ocr_tesseract_lib: Path = Path("/opt/tesseract/lib/libtesseract.so.5")
    ocr_tessdata_dir: Path = Path("/opt/tesseract/tessdata")
    ocr_max_side: int = Field(default=2560, ge=1024, le=8192)
    ocr_target_line_height: int = Field(default=48, ge=24, le=96)
    ocr_orientation: bool = True
    ocr_combine: bool = True
    ocr_check_missed_text: bool = True
    ocr_confident_threshold: float = Field(default=0.85, gt=0.0, le=1.0)
    ocr_unreadable_threshold: float = Field(default=0.60, ge=0.0, lt=1.0)
    # Normalisation rules N2-N5 (N1, digits to ASCII, is always applied).
    ocr_norm_separators: bool = True
    ocr_norm_percent: bool = True
    ocr_norm_yeh_kaf: bool = False
    ocr_norm_strip_marks: bool = True
    # Image quality analysis (Phase 4, docs/phases/PHASE_4.md). Runs in the OCR worker after
    # recognition; needs OCR_ENABLED. Assessment only: it never blocks or approves anything.
    quality_enabled: bool = True
    # Image classification (Phase 5, docs/phases/PHASE_5.md). Runs in the OCR worker after
    # quality analysis; needs OCR_ENABLED. Advisory only: it never blocks, approves or
    # creates anything.
    classification_enabled: bool = True

    @field_validator("allowed_user_ids", "admin_user_ids", mode="before")
    @classmethod
    def _parse_user_ids(cls, value: object) -> object:
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(",")]
            ids: set[int] = set()
            for part in parts:
                if not part:
                    continue
                if not part.isascii() or not part.isdigit():
                    raise ValueError("must be a comma-separated list of numeric Telegram user IDs")
                ids.add(int(part))
            return frozenset(ids)
        return value

    @field_validator("allowed_user_ids", "admin_user_ids")
    @classmethod
    def _check_user_ids(cls, value: frozenset[int]) -> frozenset[int]:
        if any(not 0 < v < _MAX_TELEGRAM_ID for v in value):
            raise ValueError("Telegram user IDs must be positive integers")
        if len(value) > _MAX_USER_LIST:
            raise ValueError(f"at most {_MAX_USER_LIST} user IDs are allowed")
        return value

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
        return _check_dedicated_dir(value, "TEMP_ROOT")

    @field_validator("data_dir")
    @classmethod
    def _check_data_dir(cls, value: Path) -> Path:
        return _check_dedicated_dir(value, "DATA_DIR")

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
            if "data_dir" not in self.model_fields_set:
                raise ValueError("DATA_DIR must be set explicitly when APP_ENV=production")
        if self.data_dir == self.temp_root or self.data_dir.is_relative_to(self.temp_root):
            raise ValueError("DATA_DIR must not be TEMP_ROOT or inside it (temp files are swept)")
        if self.temp_root.is_relative_to(self.data_dir):
            raise ValueError("TEMP_ROOT must not be inside DATA_DIR")
        if self.ocr_unreadable_threshold >= self.ocr_confident_threshold:
            raise ValueError("OCR_UNREADABLE_THRESHOLD must be lower than OCR_CONFIDENT_THRESHOLD")
        return self

    def ocr_options(self) -> dict[str, object]:
        """JSON-primitive options for the OCR pipeline's ``load`` (pipeline/ocr_pipeline.py)."""
        return {
            "tesseract_lib": str(self.ocr_tesseract_lib),
            "tessdata_dir": str(self.ocr_tessdata_dir),
            "max_side": self.ocr_max_side,
            "target_line_height": self.ocr_target_line_height,
            "orientation": self.ocr_orientation,
            "combine": self.ocr_combine,
            "check_missed_text": self.ocr_check_missed_text,
            "tier_confident": float(self.ocr_confident_threshold),
            "tier_unreadable": float(self.ocr_unreadable_threshold),
            "n2_separators": self.ocr_norm_separators,
            "n3_percent": self.ocr_norm_percent,
            "n4_yeh_kaf": self.ocr_norm_yeh_kaf,
            "n5_strip_marks": self.ocr_norm_strip_marks,
            "quality_enabled": self.quality_enabled,
            "classification_enabled": self.classification_enabled,
        }

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_user_ids

    def is_allowed(self, user_id: int) -> bool:
        """Empty ALLOWED_USER_IDS means public access. Admins are always allowed."""
        if not self.allowed_user_ids:
            return True
        return user_id in self.allowed_user_ids or user_id in self.admin_user_ids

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
            "min_image_side": self.min_image_side,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "worker_max_jobs": self.worker_max_jobs,
            "worker_rss_limit_mb": self.worker_rss_limit_mb,
            "ocr_enabled": self.ocr_enabled,
            "quality_enabled": self.quality_enabled and self.ocr_enabled,
            "classification_enabled": self.classification_enabled and self.ocr_enabled,
            "ocr_target_line_height": self.ocr_target_line_height,
            # Counts only: raw Telegram IDs are never logged.
            "allowed_user_count": len(self.allowed_user_ids),
            "admin_user_count": len(self.admin_user_ids),
            "access_mode": "allow_list" if self.allowed_user_ids else "public",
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
