"""``python -m image_inspector.kms.reaper``: scheduled destruction of epoch keys in OpenBao.

OpenBao has no destruction scheduled at creation. The reaper provides it: every
``REAPER_INTERVAL_SECONDS`` (at most one hour, so far inside the contract's 24-hour
maximum delay) it lists the Transit keys and deletes every key named
``ii-e-<destroy_at>-<8 hex>`` whose ``destroy_at`` has passed. The time is fixed in the
name at creation, so nothing can postpone it.

It also enforces what OpenBao's policies cannot express: an ``ii-e-`` key with a malformed
name, or with a destruction time more than 60 days ahead (``MAX_DESTROY_HORIZON``, which
the key holder never exceeds), is deleted at once as invalid, so even a misbehaving key
holder cannot create a key that escapes destruction. Keys without the ``ii-e-`` prefix
are never touched (the key holder's policy cannot create them).

It runs in its own container with its own token (policy ``ii-reaper``: list key names,
and delete keys named ``ii-e-*``; nothing else: no configuration, create, rotate, read,
encrypt, decrypt, export or backup). A key is deletable because the key holder marks it
so (``deletion_allowed``) when it creates it. An ``ii-e-`` key without that mark cannot be
deleted by the reaper and is counted as ``failed`` in every pass (a warning) until an
administrator removes it. The token comes
from the secrets file ``/run/secrets/reaper_token`` and is never logged. Log events
carry counts only. A sealed or unreachable OpenBao is reported and retried.
"""

import logging
import signal
import sys
import threading
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from image_inspector.clock import Clock, clock_from_env
from image_inspector.config import DEFAULT_SECRETS_DIR
from image_inspector.errors import ConfigError
from image_inspector.kms.base import KmsError, KmsUnavailableError
from image_inspector.kms.openbao import KEY_FAMILY, MAX_DESTROY_HORIZON, OpenBaoClient, destroy_time
from image_inspector.log_fields import BoolField, IntField
from image_inspector.logging_setup import (
    configure_logging,
    declare_event,
    log_event,
    register_secret,
)

logger = logging.getLogger("image_inspector.kms.reaper")
_COUNT: Final = IntField(min_value=0, max_value=1_000_000)
declare_event("kms_reaper_started")
declare_event(
    "kms_reaper_pass", deleted=_COUNT, due=_COUNT, invalid=_COUNT, kept=_COUNT, failed=_COUNT
)
declare_event("kms_reaper_unavailable", sealed_or_down=BoolField())
declare_event("kms_reaper_refused")


class ReaperSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True, frozen=True
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    kms_openbao_socket: Path
    reaper_token: SecretStr
    reaper_interval_seconds: Annotated[int, Field(ge=10, le=3600)] = 300
    kms_timeout_seconds: Annotated[float, Field(ge=0.5, le=60.0)] = 5.0

    @field_validator("reaper_token")
    @classmethod
    def _check_token(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < 16:
            raise ValueError("REAPER_TOKEN must be at least 16 characters")
        return SecretStr(value.get_secret_value().strip())


def load_reaper_settings(secrets_dir: Path | None = None) -> ReaperSettings:
    directory = secrets_dir
    if directory is None and DEFAULT_SECRETS_DIR.is_dir():
        directory = DEFAULT_SECRETS_DIR
    try:
        if directory is not None:
            return ReaperSettings(_secrets_dir=directory)
        return ReaperSettings()
    except ValidationError as exc:
        problems = tuple(
            f"{'.'.join(str(p) for p in e['loc']).upper() or 'SETTINGS'}: "
            + str(e["msg"]).removeprefix("Value error, ")
            for e in exc.errors(include_input=False)
        )
        raise ConfigError("reaper configuration is invalid", problems) from None


def reap_once(bao: OpenBaoClient, clock: Clock) -> dict[str, int]:
    """One pass. Returns counts; raises ``KmsUnavailableError`` when OpenBao is down or
    sealed, ``KmsError`` when the token is refused."""
    bao.renew_if_due()
    status, body = bao.request("LIST", "transit/keys")
    if status == 404:  # no keys yet
        names: list[str] = []
    elif status == 200 and isinstance(body.get("data"), dict):
        raw = body["data"].get("keys")
        names = [n for n in raw if isinstance(n, str)] if isinstance(raw, list) else []
    else:
        raise KmsError("KMS refused to list keys")
    now = clock.now()
    counts = {"deleted": 0, "due": 0, "invalid": 0, "kept": 0, "failed": 0}
    for name in names:
        if not name.startswith(KEY_FAMILY + "-"):
            continue  # not ours: never touched
        at = destroy_time(name)
        if at is None or at > now + MAX_DESTROY_HORIZON:
            counts["invalid"] += 1  # malformed or beyond any legitimate schedule
        elif at > now:
            counts["kept"] += 1
            continue
        else:
            counts["due"] += 1
        gone, _ = bao.request("DELETE", f"transit/keys/{name}")
        if gone in (200, 204):
            counts["deleted"] += 1
        else:
            counts["failed"] += 1
    return counts


def run(settings: ReaperSettings, clock: Clock, stop: threading.Event) -> None:
    bao = OpenBaoClient(
        str(settings.kms_openbao_socket),
        settings.reaper_token.get_secret_value(),
        settings.kms_timeout_seconds,
        clock,
    )
    log_event(logger, logging.INFO, "kms_reaper_started")
    while not stop.is_set():
        try:
            counts = reap_once(bao, clock)
            level = logging.WARNING if counts["failed"] else logging.INFO
            log_event(logger, level, "kms_reaper_pass", **counts)
        except KmsUnavailableError:
            log_event(logger, logging.WARNING, "kms_reaper_unavailable", sealed_or_down=True)
        except KmsError:
            log_event(logger, logging.ERROR, "kms_reaper_refused")
        stop.wait(settings.reaper_interval_seconds)


def main() -> int:
    try:
        settings = load_reaper_settings()
        clock = clock_from_env(settings.app_env)
    except ConfigError as exc:
        print(f"{exc}:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    register_secret(settings.reaper_token.get_secret_value())
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    run(settings, clock, stop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
