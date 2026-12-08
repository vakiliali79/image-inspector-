"""Fail-closed logging regression tests (Phase 1 security correction).

Logging goes to the real ``sys.stderr``, and both stdout and stderr are captured at the
file-descriptor level (``capfd``). Every test asserts that no private test value
appears in either stream.
"""

import json
import logging
from collections.abc import Callable
from pathlib import Path

import pytest

# Imported for their module-level declare_events() calls: the legitimate-event tests
# check the application's real declarations, independent of test ordering.
import image_inspector.__main__
import image_inspector.security.tempfiles
from image_inspector.config import load_settings
from image_inspector.logging_setup import (
    DROPPED_FIELDS_KEY,
    EVENT_NAME_PATTERN,
    INVALID_LOGGER_NAME,
    PROJECT_MESSAGE_OMITTED,
    REDACTED,
    THIRD_PARTY_OMITTED,
    InvalidEventNameError,
    configure_logging,
    declare_events,
    is_emittable_event,
    is_valid_event_name,
    log_event,
    register_secret,
)
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY

# Private stand-ins. Some are deliberately ASCII so that only the event-name rule
# (not secret scrubbing or length limits) can stop them.
OCR_TEXT = "شماره ملی ۰۰۱۲۳۴۵۶۷۸ OCR-PRIVATE-LINE"
USER_TEXT = "Private message: my card PIN is 4321"
CAPTION = "PRIVATE-CAPTION-حساب"
FILENAME = "passport_scan_private.jpg"
RAW_USER_ID = 5512345678
PRIVATE_VALUES = [
    OCR_TEXT,
    "OCR-PRIVATE-LINE",
    "۰۰۱۲۳۴۵۶۷۸",
    USER_TEXT,
    "PIN is 4321",
    CAPTION,
    "PRIVATE-CAPTION",
    FILENAME,
    "passport_scan",
    str(RAW_USER_ID),
    FAKE_BOT_TOKEN,
    FAKE_PSEUDONYM_KEY,
]

LogCall = Callable[[], None]
Emit = Callable[[LogCall], tuple[list[dict[str, object]], str]]

TEST_EVENTS = (
    "ocr.completed",
    "ocr_failed",
    "job_done",
    "job_failed",
    "worker-3.ready",
    "a",
    "a" * 64,
)
declare_events(*TEST_EVENTS)


@pytest.fixture
def emit(valid_env: Path, capfd: pytest.CaptureFixture[str]) -> Emit:
    """Run a logging call with logging on the real stderr. Return (records, out+err)."""
    settings = load_settings()

    def run(call: LogCall) -> tuple[list[dict[str, object]], str]:
        # Configured here (test call phase), so the handler binds the sys.stderr that
        # capfd captures during the call, not the setup-phase stream.
        configure_logging(settings, level="DEBUG")  # stream=None: sys.stderr
        capfd.readouterr()  # discard anything printed before the call
        call()
        captured = capfd.readouterr()
        both = captured.out + captured.err
        for value in PRIVATE_VALUES:
            assert value not in both, f"private value leaked ({len(value)} chars)"
        records = [json.loads(line) for line in captured.err.splitlines() if line.strip()]
        return records, both

    return run


PROJECT = logging.getLogger("image_inspector.pipeline")


# 1. Direct project logger call with an f-string containing private text.
def test_project_fstring_with_private_text_is_omitted(emit: Emit) -> None:
    records, _ = emit(lambda: PROJECT.info(f"OCR result: {USER_TEXT}"))
    assert [r["event"] for r in records] == [PROJECT_MESSAGE_OMITTED]


# 2. Direct project logger call with a pre-built OCR-like message.
@pytest.mark.parametrize(
    "message",
    [
        OCR_TEXT,
        "ocr: " + OCR_TEXT,
        FILENAME,  # matches the identifier format, but is not a declared event
        "ocr_result",  # well-formed but undeclared
        f"user {RAW_USER_ID}",
        CAPTION,
    ],
)
def test_project_prebuilt_message_is_omitted(emit: Emit, message: str) -> None:
    def call() -> None:
        PROJECT.warning(message)

    records, _ = emit(call)
    assert [r["event"] for r in records] == [PROJECT_MESSAGE_OMITTED]


def test_project_non_string_message_is_omitted(emit: Emit) -> None:
    class Leaky:
        def __str__(self) -> str:
            return USER_TEXT

    records, _ = emit(lambda: PROJECT.error(Leaky()))
    assert [r["event"] for r in records] == [PROJECT_MESSAGE_OMITTED]


def test_project_identifier_shaped_secret_is_omitted(emit: Emit) -> None:
    # A lowercase-hex key matches the identifier pattern by format alone.
    hex_key = "a" + "0123456789abcdef" * 3 + "0123456789abcde"
    assert is_valid_event_name(hex_key)  # format alone would accept it
    declare_events(hex_key)  # even a (mistakenly) declared name is blocked once secret

    def call() -> None:
        register_secret(hex_key)
        PROJECT.info(hex_key)
        with pytest.raises(InvalidEventNameError):
            log_event(PROJECT, logging.INFO, hex_key)

    records, both = emit(call)
    assert hex_key not in both
    assert [r["event"] for r in records] == [PROJECT_MESSAGE_OMITTED]


# 3. log_event() called with private text as its event.
# 4. log_event() called with an invalid event identifier.
@pytest.mark.parametrize(
    "event",
    [
        USER_TEXT,
        OCR_TEXT,
        f"ocr_result {USER_TEXT}",
        FILENAME,  # well-formed, undeclared
        "user_note",  # well-formed, undeclared
        str(RAW_USER_ID),
        FAKE_BOT_TOKEN,
        FAKE_PSEUDONYM_KEY,
        "",
        "Job_Done",
        "1job",
        "job done",
        "job_done\n",
        "job%s",
        "a" * 65,
        "job" + chr(0x200C) + "done",  # ZWNJ
        chr(0xFB01) + "le",  # non-ASCII ligature lookalike
    ],
)
def test_log_event_rejects_invalid_event_before_creating_record(emit: Emit, event: str) -> None:
    created: list[logging.LogRecord] = []
    factory = logging.getLogRecordFactory()

    def recording_factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = factory(*args, **kwargs)
        created.append(record)
        return record

    def call() -> None:
        logging.setLogRecordFactory(recording_factory)
        try:
            with pytest.raises(InvalidEventNameError) as excinfo:
                log_event(PROJECT, logging.INFO, event, user_key="ab" * 32)
        finally:
            logging.setLogRecordFactory(factory)
        # The error message is fixed and never contains the rejected value.
        assert str(excinfo.value) == (
            f"log event name must match {EVENT_NAME_PATTERN} and be declared"
        )
        if event:
            assert event not in str(excinfo.value)
            assert event not in repr(excinfo.value)

    records, _ = emit(call)
    assert records == []
    assert created == []


@pytest.mark.parametrize("event", [None, 42, b"job_done", ["job_done"]])
def test_log_event_rejects_non_string_events(emit: Emit, event: object) -> None:
    def call() -> None:
        with pytest.raises(InvalidEventNameError):
            log_event(PROJECT, logging.INFO, event)  # type: ignore[arg-type]

    records, _ = emit(call)
    assert records == []


# 5. Valid event identifier with sensitive structured fields.
def test_valid_event_with_sensitive_fields(emit: Emit) -> None:
    def call() -> None:
        log_event(
            PROJECT,
            logging.INFO,
            "ocr.completed",
            text=OCR_TEXT,
            ocr_text=OCR_TEXT,
            caption=CAPTION,
            filename=FILENAME,
            user_id=RAW_USER_ID,
            bot_token=FAKE_BOT_TOKEN,
            line_count=3,
            **{f"note {USER_TEXT}": 1, OCR_TEXT: 2},  # non-identifier field names
        )

    records, _ = emit(call)
    (rec,) = records
    assert rec["event"] == "ocr.completed"
    fields = rec["fields"]
    assert isinstance(fields, dict)
    for name in ("text", "ocr_text", "caption", "filename", "user_id", "bot_token"):
        assert fields[name] == REDACTED
    assert fields["line_count"] == 3
    assert fields[DROPPED_FIELDS_KEY] == 2


# 6. Valid event identifier with printf-style arguments.
def test_valid_event_with_printf_args_drops_args(emit: Emit) -> None:
    def call() -> None:
        PROJECT.info("job_done", USER_TEXT, RAW_USER_ID)
        PROJECT.info("job_done %s", OCR_TEXT)  # template: not an identifier
        PROJECT.info("job_done", {"text": CAPTION})
        log_event(PROJECT, logging.INFO, "job_failed", reason="timeout")

    records, _ = emit(call)
    assert [r["event"] for r in records] == [
        "job_done",
        PROJECT_MESSAGE_OMITTED,
        "job_done",
        "job_failed",
    ]


# 7. Third-party logger with a pre-built private message.
def test_third_party_prebuilt_private_message(emit: Emit) -> None:
    lib = logging.getLogger("aiogram.dispatcher")

    def call() -> None:
        lib.info(f"Update from {RAW_USER_ID}: {USER_TEXT}")
        lib.info(OCR_TEXT)
        lib.info("job_done")  # identifier-shaped third-party text is still omitted
        lib.info("Update id=%s from %s", 42, USER_TEXT)

    records, _ = emit(call)
    assert [r["event"] for r in records] == [
        THIRD_PARTY_OMITTED,
        THIRD_PARTY_OMITTED,
        THIRD_PARTY_OMITTED,
        f"Update id={REDACTED} from {REDACTED}",
    ]


# 8. Exception logging where exception messages contain private data.
def test_exception_messages_with_private_data(emit: Emit) -> None:
    lib = logging.getLogger("some.library")

    def call() -> None:
        try:
            try:
                raise FileNotFoundError(FILENAME)
            except FileNotFoundError as exc:
                raise RuntimeError(f"OCR failed on {OCR_TEXT} for {RAW_USER_ID}") from exc
        except RuntimeError:
            PROJECT.exception("ocr_failed")
            PROJECT.exception(f"ocr failed: {USER_TEXT}")
            lib.exception("worker crashed: %s", CAPTION)
            log_event(PROJECT, logging.ERROR, "ocr_failed", error_type="RuntimeError")

    records, _ = emit(call)
    assert [r["event"] for r in records] == [
        "ocr_failed",
        PROJECT_MESSAGE_OMITTED,
        f"worker crashed: {REDACTED}",
        "ocr_failed",
    ]
    for rec in records[:3]:
        exc = rec["exception"]
        assert isinstance(exc, dict)
        assert exc["type"] == "builtins.RuntimeError"
        assert exc["caused_by"] == ["FileNotFoundError"]


def test_format_and_declaration_are_both_required() -> None:
    assert is_valid_event_name(FILENAME)
    assert not is_emittable_event(FILENAME)
    assert is_emittable_event("ocr.completed")
    with pytest.raises(InvalidEventNameError):
        declare_events("Not Valid")
    with pytest.raises(InvalidEventNameError):
        declare_events(OCR_TEXT)


def test_invalid_logger_names_are_replaced(emit: Emit) -> None:
    def call() -> None:
        logging.getLogger(f"image_inspector.{USER_TEXT}").info("job_done")
        logging.getLogger(OCR_TEXT).info("x %s", 1)

    records, _ = emit(call)
    assert [r["logger"] for r in records] == [INVALID_LOGGER_NAME, INVALID_LOGGER_NAME]


# Legitimate application events keep working.
@pytest.mark.parametrize(
    "event",
    [
        "startup",
        "foundation_ready",
        "temp_storage_unavailable",
        "temp_sweep_done",
        "temp_sweep_entry_failed",
        "temp_cleanup_failed",
        "python_warning",
        "ocr.completed",
        "worker-3.ready",
        "a",
        "a" * 64,
    ],
)
def test_legitimate_events_are_emitted(emit: Emit, event: str) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, event, duration_ms=12, user_key="ab" * 32)

    records, _ = emit(call)
    (rec,) = records
    assert rec["event"] == event
    assert rec["fields"] == {"duration_ms": 12, "user_key": "ab" * 32}


def test_application_entrypoint_events_unchanged(
    valid_env: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    capfd.readouterr()
    assert image_inspector.__main__.main() == 0
    captured = capfd.readouterr()
    events = [json.loads(line)["event"] for line in captured.err.splitlines() if line.strip()]
    assert events == ["startup", "temp_sweep_done", "foundation_ready"]
    assert PROJECT_MESSAGE_OMITTED not in captured.err
    assert FAKE_BOT_TOKEN not in captured.out + captured.err
    assert FAKE_PSEUDONYM_KEY not in captured.out + captured.err
