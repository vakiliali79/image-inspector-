"""Structured logging that fails closed.

Every record emitted through the handler installed by :func:`configure_logging`
passes through :func:`safe_record`, which enforces these rules:

* **Declared event identifiers, not prose.** Application code logs a fixed event
  identifier plus structured fields:
  ``log_event(logger, logging.INFO, "temp_sweep_done", removed=2, errors=0)``.
  An event must (a) fully match :data:`EVENT_NAME_PATTERN`
  (``^[a-z][a-z0-9_.-]{0,63}$``), (b) have been declared in code with
  :func:`declare_event`, and (c) contain no registered secret. :func:`log_event`
  raises :class:`InvalidEventNameError` (fixed, content-free message) otherwise,
  before a record is created. A direct project-logger call whose message is not an
  emittable event, for example ``logger.info(f"OCR result: {text}")``, is emitted as
  the fixed marker :data:`PROJECT_MESSAGE_OMITTED`. printf arguments are never
  rendered or inspected.
* **Every event has an explicit field schema.** :func:`declare_event` names each
  allowed field and its :class:`~image_inspector.log_fields.FieldSpec` (bounded int
  or float, bool, enum of code constants, or a narrow fixed format). Unknown fields
  and values that fail validation are omitted; only their *count* is emitted
  (:data:`OMITTED_FIELDS_KEY`), never their names or values. There is no free-text
  field type. Raw validation happens in :func:`log_event`, so rejected values never
  enter the ``LogRecord``; the formatter validates again.
* **Field names that look sensitive cannot be declared** (defence in depth, not the
  primary control): for example ``text``, ``caption``, ``filename``, ``user_id``,
  ``telegram_id`` or anything containing ``token``/``secret``/``password``.
  ``user_key`` (the pseudonymous HMAC) may be declared, only with
  :data:`~image_inspector.log_fields.USER_KEY_FIELD`.
* **Third-party messages are never emitted.** Every message from a logger outside
  ``image_inspector.*`` becomes :data:`THIRD_PARTY_OMITTED`, with or without
  arguments; neither the template nor the arguments are inspected.
* **Logger names** that are not plain dotted names are replaced by a fixed marker.
* **Python warnings are logged as category and location only**, never their message.
* **Exceptions are logged without their message**: only the exception type, the chain
  of cause types, and stack frames (file, line, function). Locals are never captured.
* **Registered secrets and Telegram-token-shaped strings** are scrubbed from frame
  paths and can never be part of an emitted event identifier or field value.

Records carry a correlation ID from :func:`correlation_scope` when one is active.
"""

import contextlib
import json
import logging
import re
import secrets
import sys
import time
import traceback
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType, TracebackType
from typing import IO, TYPE_CHECKING, Any, Final, Literal, TypeGuard

from image_inspector.log_fields import (
    INVALID,
    SOURCE_LOCATION_FIELD,
    USER_KEY_FIELD,
    WARNING_CATEGORY_FIELD,
    FieldSpec,
    InvalidValue,
    LogValue,
)

if TYPE_CHECKING:
    from image_inspector.config import Settings

REDACTED_SECRET: Final[str] = "[REDACTED_SECRET]"  # noqa: S105 - marker, not a secret
REDACTED_TOKEN: Final[str] = "[REDACTED_TOKEN]"  # noqa: S105 - marker, not a secret
MAX_FRAMES: Final[int] = 30
_MIN_SECRET_LEN: Final[int] = 8

_FIELDS_ATTR: Final[str] = "ii_fields"
_OMITTED_COUNT_ATTR: Final[str] = "ii_omitted_fields"

# Fixed event identifiers: the only message text project code may emit.
EVENT_NAME_PATTERN: Final[str] = r"^[a-z][a-z0-9_.-]{0,63}$"
_EVENT_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
# Declared field names (keyword-argument style identifiers).
_FIELD_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_]{0,63}")
OMITTED_FIELDS_KEY: Final[str] = "ii_omitted_fields"
# Logger names: plain dotted module-style names.
_LOGGER_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
INVALID_LOGGER_NAME: Final[str] = "[invalid logger name]"

PROJECT_LOGGER: Final[str] = "image_inspector"
THIRD_PARTY_OMITTED: Final[str] = "[third-party message omitted]"
PROJECT_MESSAGE_OMITTED: Final[str] = "[non-event project message omitted]"

# Telegram bot tokens: "<bot id>:<35 chars>"; matched anywhere in text.
_TELEGRAM_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,}")

# Field names that may never be declared (defence in depth; schemas are the control).
_SENSITIVE_EXACT: Final[frozenset[str]] = frozenset(
    {
        "text",
        "text_raw",
        "text_norm",
        "ocr_text",
        "result",
        "message",
        "message_text",
        "msg_text",
        "caption",
        "filename",
        "file_name",
        "original_filename",
        "path",
        "file_path",
        "file_id",
        "file_unique_id",
        "user_id",
        "chat_id",
        "telegram_id",
        "tg_id",
        "from_id",
        "sender_id",
        "message_id",
        "from_user",
        "username",
        "first_name",
        "last_name",
        "full_name",
        "phone",
        "phone_number",
        "image",
        "image_bytes",
        "content",
        "data",
        "payload",
        "body",
        "key",
        "exif",
        "metadata",
    }
)
_SENSITIVE_SUBSTRINGS: Final[tuple[str, ...]] = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "cookie",
    "private",
    "telegram",
)
_USER_KEY_NAME: Final[str] = "user_key"

_correlation_id: ContextVar[str | None] = ContextVar("ii_correlation_id", default=None)
_registered_secrets: set[str] = set()
# Declared events: event identifier -> {field name -> FieldSpec}.
_event_schemas: dict[str, Mapping[str, FieldSpec]] = {}

LogFormat = Literal["json", "console"]


# ------------------------------------------------------------------ correlation IDs


def new_correlation_id() -> str:
    """Return a new random 16-hex-character correlation ID."""
    return secrets.token_hex(8)


def get_correlation_id() -> str | None:
    return _correlation_id.get()


_CORRELATION_ID_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{16}")


@contextmanager
def correlation_scope(correlation_id: str | None = None) -> Iterator[str]:
    """Bind a correlation ID to log records emitted inside the block.

    A given ID must be 16 lowercase hex characters (the :func:`new_correlation_id`
    format), so that no other data can be logged under its name.
    """
    if correlation_id is not None and (
        type(correlation_id) is not str or not _CORRELATION_ID_RE.fullmatch(correlation_id)
    ):
        raise ValueError("correlation ID must be 16 lowercase hex characters")
    cid = correlation_id or new_correlation_id()
    token = _correlation_id.set(cid)
    try:
        yield cid
    finally:
        _correlation_id.reset(token)


# ------------------------------------------------------------------ secrets registry


def register_secret(value: str) -> None:
    """Register a secret value to be scrubbed from all log output."""
    if len(value) >= _MIN_SECRET_LEN:
        _registered_secrets.add(value)


def clear_registered_secrets() -> None:
    _registered_secrets.clear()


def scrub(text: str) -> str:
    """Remove registered secrets and Telegram-token-shaped substrings from `text`."""
    for value in sorted(_registered_secrets, key=len, reverse=True):
        if value in text:
            text = text.replace(value, REDACTED_SECRET)
    return _TELEGRAM_TOKEN_RE.sub(REDACTED_TOKEN, text)


# ------------------------------------------------------------------ event declarations


class InvalidEventNameError(ValueError):
    """Raised by :func:`log_event` for an event that is not a declared identifier.

    The message is fixed: the rejected value is never included, because it may be
    private content (for example an f-string built from OCR text).
    """

    def __init__(self) -> None:
        super().__init__(f"log event name must match {EVENT_NAME_PATTERN} and be declared")


class EventDeclarationError(ValueError):
    """Raised by :func:`declare_event` for an invalid declaration (a programming error).

    Messages are fixed and contain no names or values.
    """


def is_sensitive_key(key: str) -> bool:
    """True for field names that may not be declared (``user_key`` is allowed)."""
    k = key.lower()
    if k == _USER_KEY_NAME:
        return False
    if k in _SENSITIVE_EXACT or k.endswith("_key"):
        return True
    return any(part in k for part in _SENSITIVE_SUBSTRINGS)


def is_valid_event_name(event: object) -> TypeGuard[str]:
    """True only for a ``str`` that fully matches :data:`EVENT_NAME_PATTERN` (format only)."""
    return type(event) is str and _EVENT_NAME_RE.fullmatch(event) is not None


def declare_event(name: str, **fields: FieldSpec) -> None:
    """Declare a fixed event identifier and its field schema. Call at module import.

    Each keyword names an allowed field and gives its :class:`FieldSpec`. Declaring the
    same event again is allowed only with an identical schema. Raises
    :class:`InvalidEventNameError` for a malformed name and
    :class:`EventDeclarationError` for an invalid schema. Never pass runtime data.
    """
    if not is_valid_event_name(name):
        raise InvalidEventNameError
    for field_name, spec in fields.items():
        if _FIELD_NAME_RE.fullmatch(field_name) is None:
            raise EventDeclarationError("log field names must match ^[a-z][a-z0-9_]{0,63}$")
        if not isinstance(spec, FieldSpec):
            raise EventDeclarationError("log field schema values must be FieldSpec instances")
        if is_sensitive_key(field_name):
            raise EventDeclarationError("a sensitive log field name cannot be declared")
        if field_name == _USER_KEY_NAME and spec != USER_KEY_FIELD:
            raise EventDeclarationError("user_key must use USER_KEY_FIELD")
    schema = MappingProxyType(dict(fields))
    existing = _event_schemas.get(name)
    if existing is not None and dict(existing) != dict(schema):
        raise EventDeclarationError("log event already declared with a different schema")
    _event_schemas[name] = schema


def event_schema(event: str) -> Mapping[str, FieldSpec] | None:
    """The declared schema of `event`, or ``None`` if it is not declared."""
    return _event_schemas.get(event)


def is_emittable_event(event: object) -> TypeGuard[str]:
    """True if `event` may be emitted: valid format, declared, and no registered secret.

    The secret check matters even for declared names: a ``secrets.token_hex`` key is
    lowercase hex and matches the identifier format by itself.
    """
    return is_valid_event_name(event) and event in _event_schemas and scrub(event) == event


# ------------------------------------------------------------------ field validation


def _validate_fields(
    schema: Mapping[str, FieldSpec], fields: Mapping[Any, object]
) -> tuple[dict[str, LogValue], int]:
    """Keep only declared fields whose values pass their spec; count the rest."""
    kept: dict[str, LogValue] = {}
    omitted = 0
    for key, value in fields.items():
        spec = schema.get(key) if type(key) is str else None
        result = spec.validate(value) if spec is not None else INVALID
        if isinstance(result, InvalidValue) or (type(result) is str and scrub(result) != result):
            omitted += 1
            continue
        kept[key] = result
    return kept, omitted


def safe_fields(event: object, fields: Mapping[Any, object]) -> dict[str, object]:
    """Validated fields of `event`, plus the count of omitted fields if any.

    For an event that is not emittable, every field is omitted.
    """
    schema: Mapping[str, FieldSpec] = (
        _event_schemas[event] if is_emittable_event(event) else MappingProxyType({})
    )
    kept, omitted = _validate_fields(schema, fields)
    out: dict[str, object] = dict(kept)
    if omitted:
        out[OMITTED_FIELDS_KEY] = omitted
    return out


def log_event(logger: logging.Logger, level: int, event: str, **fields: object) -> None:
    """Emit a declared event with schema-validated fields.

    Raises :class:`InvalidEventNameError` before any record is created if `event` is
    not emittable (see :func:`is_emittable_event`). Fields not in the event's schema,
    and values that fail validation, are omitted before the record is created; only
    their count is kept.
    """
    if not is_emittable_event(event):
        raise InvalidEventNameError
    kept, omitted = _validate_fields(_event_schemas[event], fields)
    logger.log(level, event, extra={_FIELDS_ATTR: kept, _OMITTED_COUNT_ATTR: omitted})


# ------------------------------------------------------------------ message & exception


def _is_project_logger(name: str) -> bool:
    return name == PROJECT_LOGGER or name.startswith(PROJECT_LOGGER + ".")


def _safe_message(record: logging.LogRecord) -> str:
    if type(record.name) is str and _is_project_logger(record.name):
        # Fail closed: project code may emit only a declared event identifier. Anything
        # else (f-strings, pre-built text, non-str objects) is replaced by a marker.
        # printf arguments are never rendered or inspected.
        msg = record.msg
        return msg if is_emittable_event(msg) else PROJECT_MESSAGE_OMITTED
    # Third-party: the template may itself have been built from user content (for
    # example an f-string followed by "%s"), so no part of it is ever emitted, and
    # its arguments are never touched.
    return THIRD_PARTY_OMITTED


def _exception_summary(
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
) -> dict[str, Any]:
    exc_type, exc_value, exc_tb = exc_info
    te = traceback.TracebackException(exc_type, exc_value, exc_tb, capture_locals=False)
    frames = [f"{scrub(fs.filename)}:{fs.lineno} in {fs.name}" for fs in te.stack][-MAX_FRAMES:]
    chain: list[str] = []
    cur = te
    seen = 0
    while seen < 10:
        nxt = cur.__cause__ or (None if cur.__suppress_context__ else cur.__context__)
        if nxt is None:
            break
        chain.append(nxt.exc_type.__qualname__ if nxt.exc_type is not None else "unknown")
        cur = nxt
        seen += 1
    return {
        "type": f"{exc_type.__module__}.{exc_type.__qualname__}",
        "frames": frames,
        "caused_by": chain,
    }


_MARKERS: Final[frozenset[str]] = frozenset({PROJECT_MESSAGE_OMITTED, THIRD_PARTY_OMITTED})


def safe_record(record: logging.LogRecord) -> dict[str, Any]:
    """Build the redacted, structured representation of a log record."""
    out: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
        + f".{int(record.msecs):03d}Z",
        "level": record.levelname,
        "logger": record.name
        if type(record.name) is str and _LOGGER_NAME_RE.fullmatch(record.name)
        else INVALID_LOGGER_NAME,
        "event": _safe_message(record),
    }
    # Only the context variable is used: a record attribute could be set by any
    # library through ``extra=``.
    cid = _correlation_id.get()
    if cid:
        out["correlation_id"] = cid
    # Fields were validated by log_event(); validate again here so that a record built
    # any other way (or for a non-emittable event) can never carry unvalidated data.
    raw_fields = getattr(record, _FIELDS_ATTR, None)
    fields: Mapping[Any, object] = raw_fields if isinstance(raw_fields, Mapping) else {}
    prior = getattr(record, _OMITTED_COUNT_ATTR, 0)
    prior_omitted = prior if type(prior) is int and prior > 0 else 0
    if fields or prior_omitted:
        event = out["event"] if out["event"] not in _MARKERS else None
        validated = safe_fields(event, fields)
        if prior_omitted:
            previous = validated.get(OMITTED_FIELDS_KEY, 0)
            validated[OMITTED_FIELDS_KEY] = (
                previous if type(previous) is int else 0
            ) + prior_omitted
        out["fields"] = validated
    if record.exc_info and record.exc_info[0] is not None:
        exc_type, exc_value, exc_tb = record.exc_info
        if exc_value is not None:
            out["exception"] = _exception_summary((exc_type, exc_value, exc_tb))
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(safe_record(record), ensure_ascii=False, separators=(",", ":"))


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = safe_record(record)
        parts = [data["ts"], data["level"], data["logger"], data["event"]]
        if "correlation_id" in data:
            parts.append(f"cid={data['correlation_id']}")
        for key, value in data.get("fields", {}).items():
            parts.append(f"{key}={value}")
        if "exception" in data:
            exc = data["exception"]
            parts.append(f"exception={exc['type']}")
            parts.extend(f"  at {frame}" for frame in exc["frames"])
        return " ".join(str(p) for p in parts)


class SafeStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """StreamHandler whose error path never prints the record.

    The default ``Handler.handleError`` writes the raw message, its arguments and
    the traceback (including exception messages) to stderr, which would bypass
    redaction. This handler writes one fixed, content-free JSON line instead.
    """

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 (stdlib name)
        with contextlib.suppress(Exception):  # nothing safe is left to do on failure
            sys.stderr.write(
                '{"level":"ERROR","logger":"image_inspector.logging",'
                '"event":"log_record_dropped","fields":{"reason":"formatting_failed"}}\n'
            )


declare_event("python_warning", category=WARNING_CATEGORY_FIELD, location=SOURCE_LOCATION_FIELD)


def _log_warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: IO[str] | None = None,
    line: str | None = None,
) -> None:
    """Replacement for ``warnings.showwarning``: logs category and location only.

    The warning message (and the source line) can contain user content, so neither is
    logged. ``logging.captureWarnings`` is deliberately not used: it logs the fully
    formatted warning text. A category or location that fails its field schema (for
    example a non-built-in warning class) is omitted.
    """
    log_event(
        logging.getLogger(f"{PROJECT_LOGGER}.warnings"),
        logging.WARNING,
        "python_warning",
        category=category.__name__,
        location=f"{filename.rsplit('/', 1)[-1]}:{lineno}",
    )


def configure_logging(
    settings: "Settings | None" = None,
    *,
    level: str | None = None,
    log_format: LogFormat | None = None,
    stream: IO[str] | None = None,
) -> logging.Handler:
    """Install a single redacting handler on the root logger and return it.

    Existing root handlers are removed so that no unredacted handler remains. The
    secrets from `settings` (bot token, pseudonymisation key) are registered for
    scrubbing. Python warnings are routed to :func:`_log_warning`. Only handlers
    installed by this function are redacted.
    """
    if settings is not None:
        register_secret(settings.bot_token.get_secret_value())
        register_secret(settings.pseudonym_key.get_secret_value())
        level = level or settings.log_level
        log_format = log_format or settings.log_format
    handler = SafeStreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(ConsoleFormatter() if log_format == "console" else JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level or "INFO")
    warnings.showwarning = _log_warning
    return handler
