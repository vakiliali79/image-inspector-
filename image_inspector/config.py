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
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from image_inspector.epochs import parse_roll_time
from image_inspector.errors import ConfigError

# Secrets of the test profile carry this prefix; every other profile refuses it (P7).
TEST_SECRET_PREFIX: Final[str] = "test-"  # noqa: S105 - a marker, not a secret

DEFAULT_SECRETS_DIR: Final[Path] = Path("/run/secrets")

_BOT_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,64}")
_PLACEHOLDER_PREFIX: Final[str] = "REPLACE"
# Printable ASCII without spaces; the exact key format is DeepSeek's and not assumed.
_DEEPSEEK_KEY_RE: Final[re.Pattern[str]] = re.compile(r"[\x21-\x7e]{16,256}")
_BASE_URL_RE: Final[re.Pattern[str]] = re.compile(
    r"https://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?"
)
_MODEL_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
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
    # Per-user daily aggregates survive single-image purges for up to 400 days (Plan §8.8).
    usage_retention_days: int = Field(default=400, ge=1, le=730)
    settings_inactive_days: int = Field(default=365, ge=1, le=3_650)
    global_stats_retention_days: int = Field(default=365, ge=1, le=3_650)

    # DeepSeek vision API (docs/phases/DEEPSEEK_MIGRATION.md). Every accepted image is
    # sent to this one model; there is no OCR and no other provider. The key is optional
    # so that the bot can start and answer "not configured" until it is set.
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_timeout_seconds: int = Field(default=180, ge=10, le=600)
    deepseek_max_tokens: int = Field(default=4096, ge=512, le=16_384)
    # Pass 2: contextual correction and structuring (P9; Plan §3.1).
    review_pass_enabled: bool = True
    review_max_tokens: int = Field(default=8192, ge=1024, le=32_768)
    # Prepared image sent to the API: longest side (DeepSeek allows 8192 px) and JPEG
    # quality. The original resolution is kept when it is within the limit.
    vision_max_side: int = Field(default=4096, ge=1024, le=8192)
    vision_jpeg_quality: int = Field(default=92, ge=60, le=95)

    # Secure storage (P7; Plan §7-§8). Off by default: the bot then keeps its earlier
    # behaviour and stores no image or text. Enabling it needs a running key holder
    # (python -m image_inspector.keyholder). Production also needs DATA_READ_GID and a key
    # holder in its own user ID backed by OpenBao (docs/DEPLOYMENT.md, P15).
    storage_enabled: bool = False
    # Public HTTPS address of the Mini App (the API's /app/ path behind the owner's TLS
    # proxy). When set, the bot points Telegram's menu button at it on start-up.
    webapp_url: str | None = None
    keyholder_socket: Path | None = None
    backup_dir: Path | None = None
    # Group of the separate key-holder process (Compose: 10020). Set, the data directory
    # becomes 2710 and only the database files 0640 in that group, so the key holder can
    # read the epoch_keys rows through a read-only connection (docs/DEPLOYMENT.md).
    data_read_gid: int | None = Field(default=None, ge=1, le=2**31 - 1)
    offsite_dir: Path | None = None
    roll_time_utc: str = "00:00"
    user_storage_quota_bytes: int = Field(default=2 * 1024**3, ge=1024**2, le=1024**4)
    # Only present to be refused: the bot never holds the KMS credential (Plan §7.3).
    kms_credential: SecretStr | None = None

    # Queue, retries and cost controls (P8; Plan §19-§20; defaults approved as D13).
    provider_concurrency: int = Field(default=2, ge=1, le=16)
    user_concurrency: int = Field(default=1, ge=1, le=4)
    queue_capacity: int = Field(default=50, ge=1, le=10_000)
    user_queue_capacity: int = Field(default=10, ge=1, le=1_000)
    provider_max_retries: int = Field(default=3, ge=0, le=10)
    provider_requests_per_minute: int = Field(default=30, ge=1, le=10_000)
    provider_pass_deadline_seconds: int = Field(default=600, ge=30, le=3_600)
    circuit_breaker_threshold: int = Field(default=5, ge=1, le=100)
    circuit_breaker_cooldown_seconds: int = Field(default=60, ge=5, le=3_600)
    user_daily_image_limit: int = Field(default=50, ge=1, le=100_000)
    user_monthly_image_limit: int = Field(default=1_000, ge=1, le=1_000_000)
    # Optional ceilings in USD (empty = off). Estimates, never billing (Plan §9.3).
    user_monthly_cost_ceiling_usd: Decimal | None = Field(default=None, ge=0, le=100_000)
    global_daily_cost_ceiling_usd: Decimal | None = Field(default=None, ge=0, le=1_000_000)
    global_monthly_cost_ceiling_usd: Decimal | None = Field(default=None, ge=0, le=10_000_000)
    cost_reservation_input_tokens: int = Field(default=8_000, ge=100, le=1_000_000)

    @field_validator(
        "user_monthly_cost_ceiling_usd",
        "global_daily_cost_ceiling_usd",
        "global_monthly_cost_ceiling_usd",
        "data_read_gid",
        mode="before",
    )
    @classmethod
    def _empty_ceiling_is_off(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _check_queue(self) -> Self:
        if self.user_queue_capacity > self.queue_capacity:
            raise ValueError("USER_QUEUE_CAPACITY must not exceed QUEUE_CAPACITY")
        if self.user_monthly_image_limit < self.user_daily_image_limit:
            raise ValueError("USER_MONTHLY_IMAGE_LIMIT must not be below USER_DAILY_IMAGE_LIMIT")
        if self.provider_pass_deadline_seconds < self.deepseek_timeout_seconds:
            raise ValueError(
                "PROVIDER_PASS_DEADLINE_SECONDS must be at least DEEPSEEK_TIMEOUT_SECONDS"
            )
        return self

    @staticmethod
    def usd_micro(value: Decimal | None) -> int | None:
        return None if value is None else int(value * 1_000_000)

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

    @field_validator("webapp_url", mode="before")
    @classmethod
    def _check_webapp_url(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str) or not re.fullmatch(r"https://[^\s/?#]+/\S*", value):
            raise ValueError("WEBAPP_URL must be an https:// URL ending with a path, e.g. /app/")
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

    @field_validator("deepseek_api_key", mode="before")
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("deepseek_api_key")
    @classmethod
    def _check_deepseek_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if raw.startswith(_PLACEHOLDER_PREFIX):
            raise ValueError("DEEPSEEK_API_KEY is still the placeholder from .env.example")
        if not _DEEPSEEK_KEY_RE.fullmatch(raw):
            raise ValueError("DEEPSEEK_API_KEY has an unexpected format")
        return value

    @field_validator("deepseek_base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not _BASE_URL_RE.fullmatch(value):
            raise ValueError("DEEPSEEK_BASE_URL must be an https:// URL without credentials")
        return value

    @field_validator("deepseek_model")
    @classmethod
    def _check_model(cls, value: str) -> str:
        if not _MODEL_RE.fullmatch(value):
            raise ValueError("DEEPSEEK_MODEL is not a valid model identifier")
        return value

    @field_validator("temp_root")
    @classmethod
    def _check_temp_root(cls, value: Path) -> Path:
        return _check_dedicated_dir(value, "TEMP_ROOT")

    @field_validator("data_dir")
    @classmethod
    def _check_data_dir(cls, value: Path) -> Path:
        return _check_dedicated_dir(value, "DATA_DIR")

    @field_validator("roll_time_utc")
    @classmethod
    def _check_roll_time(cls, value: str) -> str:
        parse_roll_time(value)
        return value

    @model_validator(mode="after")
    def _check_storage(self) -> Self:
        pseudonym = self.pseudonym_key.get_secret_value()
        # Development, test and production use separate secrets (Plan §7.3; P7).
        if self.app_env == "test" and not pseudonym.startswith(TEST_SECRET_PREFIX):
            raise ValueError("the test profile refuses a non-test PSEUDONYM_KEY")
        if self.app_env != "test" and pseudonym.startswith(TEST_SECRET_PREFIX):
            raise ValueError(f"the {self.app_env} profile refuses a test PSEUDONYM_KEY")
        if self.kms_credential is not None:
            raise ValueError("KMS_CREDENTIAL must not be given to the bot (key holder only)")
        if not self.storage_enabled:
            return self
        if self.keyholder_socket is None or self.backup_dir is None:
            raise ValueError("STORAGE_ENABLED needs KEYHOLDER_SOCKET and BACKUP_DIR")
        if self.app_env == "production" and self.data_read_gid is None:
            # Production runs the key holder as its own user (docs/DEPLOYMENT.md), which
            # reads the database through this group; the bot also refuses a key holder in
            # its own user ID at run time (KeyHolderClient separate_uid).
            raise ValueError("STORAGE_ENABLED in production needs DATA_READ_GID")
        for name, path in (("BACKUP_DIR", self.backup_dir), ("OFFSITE_DIR", self.offsite_dir)):
            if path is None:
                continue
            _check_dedicated_dir(path, name)
            if (
                path == self.data_dir
                or path.is_relative_to(self.data_dir)
                or (self.data_dir.is_relative_to(path))
            ):
                raise ValueError(f"{name} must be separate from DATA_DIR")
            if path.is_relative_to(self.temp_root):
                raise ValueError(f"{name} must not be inside TEMP_ROOT")
        return self

    @property
    def roll_offset(self) -> float:
        return parse_roll_time(self.roll_time_utc)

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
        if self.deepseek_api_key is not None and self.deepseek_api_key.get_secret_value() in (
            self.bot_token.get_secret_value(),
            self.pseudonym_key.get_secret_value(),
        ):
            raise ValueError("DEEPSEEK_API_KEY must differ from BOT_TOKEN and PSEUDONYM_KEY")
        return self

    def prep_options(self) -> dict[str, object]:
        """JSON-primitive options for the worker's image preparation (pipeline/vision_prep.py)."""
        return {"max_side": self.vision_max_side, "jpeg_quality": self.vision_jpeg_quality}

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
            # Whether a key is present, never the key; the model and host are fixed
            # identifiers from configuration, logged as "is the documented default".
            "deepseek_api_key_configured": self.deepseek_api_key is not None,
            "deepseek_model_default": self.deepseek_model == "deepseek-flash",
            "deepseek_base_url_default": self.deepseek_base_url == "https://api.deepseek.com",
            "deepseek_timeout_seconds": self.deepseek_timeout_seconds,
            "vision_max_side": self.vision_max_side,
            # Counts only: raw Telegram IDs are never logged.
            "storage_enabled": self.storage_enabled,
            "user_storage_quota_bytes": self.user_storage_quota_bytes,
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
