"""Settings of the key-holder process (and the restore tool's KMS access).

Separate from the bot's settings on purpose: the KMS credential exists only here, and the
bot never reads it. Environment separation (DELIVERY_PLAN P7): the test profile requires
test credentials (prefix ``test-``), the production profile refuses them, and production
refuses the KMS emulator. The production backend is a self-hosted OpenBao server
(``KMS_BACKEND=openbao``, :mod:`image_inspector.kms.openbao`), reached over its Unix socket.
The credential is read from the secrets file ``/run/secrets/kms_credential`` when that
directory exists, so it need not be in any environment file.
"""

import os
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from image_inspector.config import DEFAULT_SECRETS_DIR, TEST_SECRET_PREFIX
from image_inspector.epochs import parse_roll_time
from image_inspector.errors import ConfigError

UidSet = Annotated[frozenset[int], NoDecode]


class KeyHolderSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True, frozen=True
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    data_dir: Path
    keyholder_socket: Path
    keyholder_allowed_uids: UidSet = frozenset()
    kms_backend: Literal["emulator", "openbao"] = "emulator"
    kms_emulator_socket: Path | None = None
    kms_openbao_socket: Path | None = None
    kms_credential: SecretStr
    # Used by the restore tool only, which rewrites the database (see the bot setting).
    data_read_gid: int | None = Field(default=None, ge=1, le=2**31 - 1)
    kms_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    roll_time_utc: str = "00:00"
    # Daily recycling of the key holder (Plan §7.3); hourly retries after a failure.
    keyholder_recycle_seconds: int = Field(default=86_400, ge=60, le=86_400)
    keyholder_handover_retry_seconds: int = Field(default=3_600, ge=10, le=3_600)

    @field_validator("keyholder_allowed_uids", mode="before")
    @classmethod
    def _parse_uids(cls, value: object) -> object:
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(",") if p.strip()]
            if not all(p.isascii() and p.isdigit() for p in parts):
                raise ValueError("must be a comma-separated list of numeric user IDs")
            return frozenset(int(p) for p in parts)
        return value

    @field_validator("data_read_gid", mode="before")
    @classmethod
    def _empty_gid_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("roll_time_utc")
    @classmethod
    def _check_roll_time(cls, value: str) -> str:
        parse_roll_time(value)
        return value

    @field_validator("kms_credential")
    @classmethod
    def _check_credential(cls, value: SecretStr) -> SecretStr:
        # A secrets file usually ends with a newline; it is not part of the credential.
        value = SecretStr(value.get_secret_value().strip())
        if len(value.get_secret_value()) < 16:
            raise ValueError("KMS_CREDENTIAL must be at least 16 characters")
        return value

    @model_validator(mode="after")
    def _check_profile(self) -> Self:
        cred = self.kms_credential.get_secret_value()
        if self.app_env == "test" and not cred.startswith(TEST_SECRET_PREFIX):
            raise ValueError("the test profile refuses non-test KMS credentials")
        if self.app_env != "test" and cred.startswith(TEST_SECRET_PREFIX):
            raise ValueError(f"the {self.app_env} profile refuses test KMS credentials")
        if self.app_env == "production" and self.kms_backend == "emulator":
            raise ValueError("the production profile refuses the KMS emulator")
        if self.kms_backend == "emulator" and self.kms_emulator_socket is None:
            raise ValueError("KMS_EMULATOR_SOCKET is required for the emulator backend")
        if self.kms_backend == "openbao" and self.kms_openbao_socket is None:
            raise ValueError("KMS_OPENBAO_SOCKET is required for the openbao backend")
        return self

    @property
    def roll_offset(self) -> float:
        return parse_roll_time(self.roll_time_utc)

    @property
    def allowed_uids(self) -> frozenset[int]:
        return self.keyholder_allowed_uids or frozenset({os.geteuid()})


def load_keyholder_settings(secrets_dir: Path | None = None) -> KeyHolderSettings:
    directory = secrets_dir
    if directory is None and DEFAULT_SECRETS_DIR.is_dir():
        directory = DEFAULT_SECRETS_DIR
    try:
        if directory is not None:
            return KeyHolderSettings(_secrets_dir=directory)
        return KeyHolderSettings()
    except ValidationError as exc:
        problems = tuple(
            f"{'.'.join(str(p) for p in e['loc']).upper() or 'SETTINGS'}: "
            + str(e["msg"]).removeprefix("Value error, ")
            for e in exc.errors(include_input=False)
        )
        raise ConfigError("key-holder configuration is invalid", problems) from None
