"""Settings of the Mini App API process (Plan §11, §14.1; P11).

Least privilege: the API process gets the **derived** WebApp secret (``WEBAPP_SECRET``,
64 hex characters, ``HMAC_SHA256("WebAppData", bot_token)``), the pseudonymisation key and
the key-holder socket. It refuses to start when it can see the bot token, the processor
API key or the KMS credential, so a compromised API process cannot act as the bot, call
the processor or reach the KMS.

The API binds to ``127.0.0.1`` by default. Public exposure (reverse proxy, TLS, DNS,
firewall) is a P15 deployment step that needs the owner's separate authorisation.
"""

import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from image_inspector.config import (
    DEFAULT_SECRETS_DIR,
    MIN_PSEUDONYM_KEY_BYTES,
    TEST_SECRET_PREFIX,
)
from image_inspector.errors import ConfigError

# Secrets the API process must never hold (checked in the environment and secrets dir).
FORBIDDEN_SECRETS: Final[tuple[str, ...]] = ("bot_token", "deepseek_api_key", "kms_credential")
_HEX64: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
_MAX_TELEGRAM_ID: Final[int] = 2**63
LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "::1", "localhost"})


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True, frozen=True,
        env_file=None,
    )  # fmt: skip

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    webapp_secret: SecretStr
    pseudonym_key: SecretStr
    allowed_user_ids: Annotated[frozenset[int], NoDecode] = frozenset()

    data_dir: Path
    keyholder_socket: Path
    # Group of the separate key-holder process (Compose: 10020). Set, the data directory
    # becomes 2710 and only the database files 0640 in that group, so the key holder can
    # read the epoch_keys rows through a read-only connection (docs/DEPLOYMENT.md).
    data_read_gid: int | None = Field(default=None, ge=1, le=2**31 - 1)
    user_storage_quota_bytes: int = Field(default=2 * 1024**3, ge=1024**2, le=1024**4)
    user_daily_image_limit: int = Field(default=50, ge=1, le=100_000)
    user_monthly_image_limit: int = Field(default=1_000, ge=1, le=1_000_000)
    user_monthly_cost_ceiling_usd: Decimal | None = Field(default=None, ge=0, le=100_000)

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8081, ge=1024, le=65_535)
    api_rate_limit_per_minute: int = Field(default=120, ge=10, le=6_000)
    api_write_rate_limit_per_minute: int = Field(default=30, ge=1, le=600)
    api_ip_rate_limit_per_minute: int = Field(default=600, ge=10, le=60_000)
    api_session_rate_limit_per_minute: int = Field(default=10, ge=1, le=600)
    api_trust_forwarded_for: bool = False
    export_max_images: int = Field(default=500, ge=1, le=5_000)
    export_max_bytes: int = Field(default=200 * 1024**2, ge=1024**2, le=2 * 1024**3)

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, value: object) -> object:
        if isinstance(value, str):
            ids: set[int] = set()
            for part in (p.strip() for p in value.split(",")):
                if not part:
                    continue
                if not part.isascii() or not part.isdigit():
                    raise ValueError("must be a comma-separated list of numeric Telegram user IDs")
                ids.add(int(part))
            return frozenset(ids)
        return value

    @field_validator("allowed_user_ids")
    @classmethod
    def _check_ids(cls, value: frozenset[int]) -> frozenset[int]:
        if any(not 0 < v < _MAX_TELEGRAM_ID for v in value):
            raise ValueError("Telegram user IDs must be positive integers")
        return value

    @field_validator("user_monthly_cost_ceiling_usd", "data_read_gid", mode="before")
    @classmethod
    def _empty_ceiling_is_off(cls, value: object) -> object:
        # Same as the bot: an empty value in .env means "no ceiling".
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("webapp_secret")
    @classmethod
    def _check_secret(cls, value: SecretStr) -> SecretStr:
        if not _HEX64.fullmatch(value.get_secret_value()):
            raise ValueError("WEBAPP_SECRET must be 64 lowercase hex characters (derived)")
        return value

    @field_validator("pseudonym_key")
    @classmethod
    def _check_pseudonym(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode("utf-8")) < MIN_PSEUDONYM_KEY_BYTES:
            raise ValueError(f"PSEUDONYM_KEY must be at least {MIN_PSEUDONYM_KEY_BYTES} bytes")
        return value

    @model_validator(mode="after")
    def _check_profile(self) -> Self:
        pseudonym = self.pseudonym_key.get_secret_value()
        if self.app_env == "test" and not pseudonym.startswith(TEST_SECRET_PREFIX):
            raise ValueError("the test profile refuses a non-test PSEUDONYM_KEY")
        if self.app_env != "test" and pseudonym.startswith(TEST_SECRET_PREFIX):
            raise ValueError(f"the {self.app_env} profile refuses a test PSEUDONYM_KEY")
        if self.api_host not in LOOPBACK_HOSTS and self.app_env == "test":
            raise ValueError("API_HOST must be a loopback address in the test profile")
        return self

    @property
    def webapp_key(self) -> bytes:
        return bytes.fromhex(self.webapp_secret.get_secret_value())

    def is_allowed(self, user_id: int) -> bool:
        return not self.allowed_user_ids or user_id in self.allowed_user_ids


def forbidden_secrets_present(
    environ: dict[str, str] | None = None, secrets_dir: Path | None = None
) -> list[str]:
    """Names of secrets the API must not hold that are visible to it (never values)."""
    env = os.environ if environ is None else environ
    found = [n.upper() for n in FORBIDDEN_SECRETS if env.get(n.upper()) or env.get(n)]
    if secrets_dir is not None and secrets_dir.is_dir():
        found += [n.upper() for n in FORBIDDEN_SECRETS if (secrets_dir / n).exists()]
    return sorted(set(found))


def load_api_settings(secrets_dir: Path | None = None) -> ApiSettings:
    directory = secrets_dir
    if directory is None and DEFAULT_SECRETS_DIR.is_dir():
        directory = DEFAULT_SECRETS_DIR
    present = forbidden_secrets_present(secrets_dir=directory)
    if present:
        raise ConfigError(
            "the API process must not receive these secrets",
            tuple(f"{name}: not allowed in the API process" for name in present),
        )
    try:
        if directory is not None:
            return ApiSettings(_secrets_dir=directory)
        return ApiSettings()
    except ValidationError as exc:
        problems = tuple(
            f"{'.'.join(str(p) for p in e['loc']).upper() or 'SETTINGS'}: "
            f"{str(e['msg']).removeprefix('Value error, ')}"
            for e in exc.errors(include_input=False)
        )
        raise ConfigError("configuration is invalid", problems) from None
