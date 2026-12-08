"""Structured logging with redaction.

Every record emitted through the handler installed by :func:`configure_logging`
passes through :func:`safe_record`, which enforces these rules:

* **Fail-closed event identifiers, not prose.** Application code logs a fixed event
  identifier plus structured fields:
  ``log_event(logger, logging.INFO, "job_done", duration_ms=12)``. An identifier must
  (a) fully match :data:`EVENT_NAME_PATTERN` (``^[a-z][a-z0-9_.-]{0,63}$``),
  (b) have been declared in code with :func:`declare_events`, and (c) contain no
  registered secret. The format alone is not enough: a lowercase filename such as
  ``scan_01.jpg`` or a hex key would match it, and declaration closes that gap.
  :func:`log_event` raises :class:`InvalidEventNameError` (with a fixed, content-free
  message) for anything else, before a record is created. A direct project-logger
  call (``image_inspector.*``) whose message is not a valid, declared identifier, for
  example ``logger.info(f"OCR result: {text}")``, is emitted as the fixed marker
  :data:`PROJECT_MESSAGE_OMITTED`. Being a project logger confers no trust.
* **printf-style arguments are never rendered.** For project loggers they are dropped
  (only the validated identifier is emitted). For third-party loggers every conversion
  specifier in the template is replaced: ``"x %s"`` becomes ``"x [REDACTED]"``.
* **Field names must be identifiers** (``^[A-Za-z_][A-Za-z0-9_]{0,63}$``). Other field
  names are dropped and counted, never emitted.
* **Logger names** that are not plain dotted names are replaced by a fixed marker.
* **Sensitive field names are redacted** (for example ``text``, ``caption``,
  ``filename``, ``file_id``, ``user_id``, ``chat_id`` and anything containing
  ``token``/``secret``/``password``). ``user_key`` (the pseudonymous HMAC) is allowed.
* **Only scalar field values are emitted.** Bytes, containers and objects are
  replaced by a type marker. Strings longer than 200 characters are replaced by
  a length marker, never truncated (a prefix could still be content).
* **Third-party messages without printf arguments are omitted** (replaced by a fixed
  marker), because they may have been pre-built from user content. Third-party
  messages *with* arguments keep their constant template with every argument redacted.
* **Python warnings are logged as category and location only**, never their message.
* **Registered secrets and Telegram-token-shaped strings are scrubbed** from the
  event and from field values.
* **Exceptions are logged without their message**: only the exception type,
  the chain of cause types, and stack frames (file, line, function). Exception
  messages can contain user content; locals are never captured.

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
from types import TracebackType
from typing import IO, TYPE_CHECKING, Any, Final, Literal, TypeGuard

if TYPE_CHECKING:
    from image_inspector.config import Settings

REDACTED: Final[str] = "[REDACTED]"
REDACTED_SECRET: Final[str] = "[REDACTED_SECRET]"  # noqa: S105 - marker, not a secret
REDACTED_TOKEN: Final[str] = "[REDACTED_TOKEN]"  # noqa: S105 - marker, not a secret
MAX_FIELD_STR_LEN: Final[int] = 200
MAX_FRAMES: Final[int] = 30
_MIN_SECRET_LEN: Final[int] = 8

_FIELDS_ATTR: Final[str] = "ii_fields"

# Fixed event identifiers: the only message text project code may emit.
EVENT_NAME_PATTERN: Final[str] = r"^[a-z][a-z0-9_.-]{0,63}$"
_EVENT_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
# Structured field names (keyword-argument style identifiers).
_FIELD_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
DROPPED_FIELDS_KEY: Final[str] = "ii_dropped_fields"
# Logger names: plain dotted module-style names.
_LOGGER_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
INVALID_LOGGER_NAME: Final[str] = "[invalid logger name]"

# Telegram bot tokens: "<bot id>:<35 chars>"; matched anywhere in text.
_TELEGRAM_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,}")

_SENSITIVE_EXACT: Final[frozenset[str]] = frozenset(
    {
        "text",
        "text_raw",
        "text_norm",
        "ocr_text",
        "message",
        "message_text",
        "msg_text",
        "caption",
        "filename",
        "file_name",
        "original_filename",
        "file_id",
        "file_unique_id",
        "user_id",
        "chat_id",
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
)
_ALLOWED_KEY_NAMES: Final[frozenset[str]] = frozenset({"user_key"})

_correlation_id: ContextVar[str | None] = ContextVar("ii_correlation_id", default=None)
_registered_secrets: set[str] = set()
# Fixed event identifiers declared in code (see declare_events).
_declared_events: set[str] = set()

LogFormat = Literal["json", "console"]


# ------------------------------------------------------------------ correlation IDs


def new_correlation_id() -> str:
    """Return a new random 16-hex-character correlation ID."""
    return secrets.token_hex(8)


def get_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def correlation_scope(correlation_id: str | None = None) -> Iterator[str]:
    """Bind a correlation ID to log records emitted inside the block."""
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


# ------------------------------------------------------------------ field redaction


def is_sensitive_key(key: str) -> bool:
    k = key.lower()
    if k in _ALLOWED_KEY_NAMES:
        return False
    if k in _SENSITIVE_EXACT or k.endswith("_key"):
        return True
    return any(part in k for part in _SENSITIVE_SUBSTRINGS)


def _safe_value(value: object) -> object:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        if len(value) > MAX_FIELD_STR_LEN:
            return f"[OMITTED len={len(value)}]"
        return scrub(value)
    return f"[OMITTED type={type(value).__name__}]"


def safe_fields(fields: Mapping[str, object]) -> dict[str, object]:
    """Redact field values; drop (and count) field names that are not identifiers."""
    out: dict[str, object] = {}
    dropped = 0
    for key, value in fields.items():
        if type(key) is not str or _FIELD_NAME_RE.fullmatch(key) is None:
            dropped += 1
            continue
        out[key] = REDACTED if is_sensitive_key(key) else _safe_value(value)
    if dropped:
        out[DROPPED_FIELDS_KEY] = dropped
    return out


class InvalidEventNameError(ValueError):
    """Raised by :func:`log_event` for an event that is not a fixed identifier.

    The message is fixed: the rejected value is never included, because it may be
    private content (for example an f-string built from OCR text).
    """

    def __init__(self) -> None:
        super().__init__(f"log event name must match {EVENT_NAME_PATTERN} and be declared")


def is_valid_event_name(event: object) -> TypeGuard[str]:
    """True only for a ``str`` that fully matches :data:`EVENT_NAME_PATTERN` (format only)."""
    return type(event) is str and _EVENT_NAME_RE.fullmatch(event) is not None


def declare_events(*names: str) -> None:
    """Declare fixed event identifiers. Call at module import with string constants.

    Raises :class:`InvalidEventNameError` if a name does not match
    :data:`EVENT_NAME_PATTERN`. Never pass runtime data.
    """
    for name in names:
        if not is_valid_event_name(name):
            raise InvalidEventNameError
    _declared_events.update(names)


def is_emittable_event(event: object) -> bool:
    """True if `event` may be emitted: valid format, declared, and no registered secret.

    The secret check matters even for declared names: a ``secrets.token_hex`` key is
    lowercase hex and matches the identifier format by itself.
    """
    return is_valid_event_name(event) and event in _declared_events and scrub(event) == event


def log_event(logger: logging.Logger, level: int, event: str, **fields: object) -> None:
    """Emit a structured event. Field values are redacted by the formatter.

    Raises :class:`InvalidEventNameError` before any record is created if `event` is
    not a declared identifier matching :data:`EVENT_NAME_PATTERN` (see
    :func:`is_emittable_event`).
    """
    if not is_emittable_event(event):
        raise InvalidEventNameError
    logger.log(level, event, extra={_FIELDS_ATTR: fields})


# ------------------------------------------------------------------ message & exception


# printf-style conversion specifiers, e.g. %s, %d, %-5.2f, %(name)s; "%%" is kept as "%".
_PRINTF_SPEC_RE: Final[re.Pattern[str]] = re.compile(
    r"%(?:\([^)]*\))?[#0\- +]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[hlL]?[diouxXeEfFgGcrsa%]"
)


def _redact_spec(match: re.Match[str]) -> str:
    return "%" if match.group(0) == "%%" else REDACTED


PROJECT_LOGGER: Final[str] = "image_inspector"
THIRD_PARTY_OMITTED: Final[str] = "[third-party message omitted]"
PROJECT_MESSAGE_OMITTED: Final[str] = "[non-event project message omitted]"


def _is_project_logger(name: str) -> bool:
    return name == PROJECT_LOGGER or name.startswith(PROJECT_LOGGER + ".")


def _safe_message(record: logging.LogRecord) -> str:
    if _is_project_logger(record.name):
        # Fail closed: project code may emit only a fixed event identifier. Anything
        # else (f-strings, pre-built text, non-str objects) is replaced by a marker.
        # printf arguments are never rendered: a valid identifier contains no "%".
        msg = record.msg
        return msg if is_emittable_event(msg) else PROJECT_MESSAGE_OMITTED
    if not record.args:
        # A third-party message without printf arguments may have been pre-built
        # (f-string) from user content, so it is never emitted.
        return THIRD_PARTY_OMITTED
    # Third-party template: argument values are never rendered; every conversion
    # specifier is replaced.
    template = _PRINTF_SPEC_RE.sub(_redact_spec, str(record.msg))
    if len(template) > MAX_FIELD_STR_LEN:
        return f"[OMITTED len={len(template)}]"
    return scrub(template)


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
    cid = getattr(record, "correlation_id", None) or _correlation_id.get()
    if cid:
        out["correlation_id"] = cid
    fields = getattr(record, _FIELDS_ATTR, None)
    if isinstance(fields, Mapping) and fields:
        out["fields"] = safe_fields(fields)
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


declare_events("python_warning")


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
    formatted warning text.
    """
    location = f"{filename.rsplit('/', 1)[-1]}:{lineno}"
    log_event(
        logging.getLogger(f"{PROJECT_LOGGER}.warnings"),
        logging.WARNING,
        "python_warning",
        category=category.__name__,
        location=scrub(location),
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
