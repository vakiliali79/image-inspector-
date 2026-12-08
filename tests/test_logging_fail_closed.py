"""Fail-closed logging regression tests.

Logging goes to the real ``sys.stderr``, and both stdout and stderr are captured at the
file-descriptor level (``capfd``). Every test runs in the JSON and in the console
format, and asserts that no private test value appears in either stream.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

# Imported for their module-level declare_event() calls: the legitimate-event tests
# check the application's real declarations, independent of test ordering.
import image_inspector.cli
import image_inspector.security.tempfiles
from image_inspector.config import load_settings
from image_inspector.log_fields import (
    ERROR_CODE_FIELD,
    EXCEPTION_TYPE_FIELD,
    USER_KEY_FIELD,
    VERSION_FIELD,
    BoolField,
    EnumField,
    FloatField,
    IntField,
)
from image_inspector.logging_setup import (
    EVENT_NAME_PATTERN,
    INVALID_LOGGER_NAME,
    OMITTED_FIELDS_KEY,
    PROJECT_MESSAGE_OMITTED,
    THIRD_PARTY_OMITTED,
    InvalidEventNameError,
    LogFormat,
    configure_logging,
    declare_event,
    is_emittable_event,
    is_valid_event_name,
    log_event,
    register_secret,
)
from image_inspector.security.pseudonym import Pseudonymizer
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY
from tests.ocr_engine import ENGINE

# Private stand-ins. Several are plain ASCII, so that only the schema and event rules
# (not secret scrubbing) can stop them.
OCR_TEXT = "شماره ملی ۰۰۱۲۳۴۵۶۷۸ OCR-PRIVATE-LINE"
SHORT_OCR = "hi"  # short, harmless-looking text is still not allowed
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
    "Document content",
    "Update from",
]
USER_KEY = Pseudonymizer(b"k" * 32).user_key(RAW_USER_ID)

# Test-only events with one field of every kind.
declare_event(
    "test.ocr_completed",
    line_count=IntField(0, 10_000),
    confidence=FloatField(0.0, 1.0),
    rotated=BoolField(),
    status=EnumField({"ok", "partial", "failed"}),
    user_key=USER_KEY_FIELD,
)
declare_event("test.ocr_failed", error_type=EXCEPTION_TYPE_FIELD)
declare_event("test.job_done")
declare_event("test.worker-3.ready")
declare_event("a")
declare_event("b" * 64)


@dataclass
class Output:
    text: str  # stdout + stderr
    lines: list[str]  # stderr lines
    log_format: LogFormat

    def events(self) -> list[str]:
        if self.log_format == "json":
            return [str(json.loads(line)["event"]) for line in self.lines]
        # console: "<ts> <level> <logger> <event> ..."; markers contain spaces.
        out = []
        for line in self.lines:
            rest = line.split(" ", 3)[3]
            if rest.startswith("["):
                out.append(rest[: rest.index("]") + 1])
            else:
                out.append(rest.split(" ", 1)[0])
        return out

    def fields(self) -> list[dict[str, object]]:
        if self.log_format == "json":
            return [dict(json.loads(line).get("fields", {})) for line in self.lines]
        out: list[dict[str, object]] = []
        for line in self.lines:
            pairs = [tok.split("=", 1) for tok in line.split(" ") if "=" in tok]
            out.append({k: v for k, v in pairs if k != "cid"})
        return out


LogCall = Callable[[], None]
Emit = Callable[[LogCall], Output]


@pytest.fixture(params=["json", "console"])
def emit(
    request: pytest.FixtureRequest,
    valid_env: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Emit:
    """Run a logging call with logging on the real stderr and check for leaks."""
    log_format: LogFormat = request.param
    monkeypatch.setenv("LOG_FORMAT", log_format)  # also used by the entry-point test
    settings = load_settings()

    def run(call: LogCall) -> Output:
        # Configured in the test call phase, so the handler binds the sys.stderr that
        # capfd captures during the call (not the setup-phase stream).
        configure_logging(settings, level="DEBUG", log_format=log_format)
        capfd.readouterr()
        call()
        captured = capfd.readouterr()
        both = captured.out + captured.err
        for value in PRIVATE_VALUES:
            assert value not in both, f"private value leaked ({len(value)} chars)"
        lines = [line for line in captured.err.splitlines() if line.strip()]
        return Output(both, lines, log_format)

    return run


PROJECT = logging.getLogger("image_inspector.pipeline")
LIB = logging.getLogger("aiogram.dispatcher")


# ------------------------------------------------------------ third-party messages


def test_third_party_fstring_template_with_printf_args(emit: Emit) -> None:
    def call() -> None:
        LIB.warning(f"Document content: {USER_TEXT} %s", "value")
        LIB.warning(f"Document content: {OCR_TEXT} %s %d", FILENAME, RAW_USER_ID)
        LIB.info(f"{CAPTION}: %r", 1)

    assert emit(call).events() == [THIRD_PARTY_OMITTED] * 3


def test_third_party_mapping_style_args(emit: Emit) -> None:
    def call() -> None:
        LIB.info("Update from %(user)s: %(text)s", {"user": RAW_USER_ID, "text": USER_TEXT})
        LIB.info(f"Document content {OCR_TEXT} %(name)s", {"name": FILENAME})

    assert emit(call).events() == [THIRD_PARTY_OMITTED] * 2


def test_third_party_prebuilt_and_constant_messages(emit: Emit) -> None:
    def call() -> None:
        LIB.info(f"Update from {RAW_USER_ID}: {USER_TEXT}")
        LIB.info(OCR_TEXT)
        LIB.info("startup")  # identifier-shaped and even declared: still omitted
        LIB.info("Update id=%s is handled", 42)  # constant template: still omitted

    assert emit(call).events() == [THIRD_PARTY_OMITTED] * 4


def test_third_party_args_are_never_inspected(emit: Emit) -> None:
    class Explodes:
        def __str__(self) -> str:
            raise AssertionError("argument was rendered")

        __repr__ = __str__

    def call() -> None:
        LIB.info("value %s %r", Explodes(), Explodes())
        LIB.info("value %(x)s", {"x": Explodes()})

    assert emit(call).events() == [THIRD_PARTY_OMITTED] * 2


def test_third_party_fields_via_extra_are_dropped(emit: Emit) -> None:
    def call() -> None:
        LIB.info("x", extra={"ii_fields": {"line_count": 3, "result": OCR_TEXT}})
        LIB.info("y", extra={"correlation_id": USER_TEXT})

    out = emit(call)
    assert out.events() == [THIRD_PARTY_OMITTED] * 2
    assert out.fields()[0] == {OMITTED_FIELDS_KEY: 2} or out.log_format == "console"


# ------------------------------------------------------------ project messages


def test_project_fstring_with_private_text_is_omitted(emit: Emit) -> None:
    assert emit(lambda: PROJECT.info(f"OCR result: {USER_TEXT}")).events() == [
        PROJECT_MESSAGE_OMITTED
    ]


@pytest.mark.parametrize(
    "message",
    [OCR_TEXT, "ocr: " + OCR_TEXT, FILENAME, "ocr_result", f"user {RAW_USER_ID}", CAPTION],
)
def test_project_prebuilt_message_is_omitted(emit: Emit, message: str) -> None:
    def call() -> None:
        PROJECT.warning(message)

    assert emit(call).events() == [PROJECT_MESSAGE_OMITTED]


def test_project_non_string_message_is_omitted(emit: Emit) -> None:
    class Leaky:
        def __str__(self) -> str:
            return USER_TEXT

    assert emit(lambda: PROJECT.error(Leaky())).events() == [PROJECT_MESSAGE_OMITTED]


def test_valid_event_with_printf_args_drops_args(emit: Emit) -> None:
    def call() -> None:
        PROJECT.info("test.job_done", USER_TEXT, RAW_USER_ID)
        PROJECT.info("test.job_done %s", OCR_TEXT)  # template: not an identifier
        PROJECT.info("test.job_done", {"text": CAPTION})

    assert emit(call).events() == ["test.job_done", PROJECT_MESSAGE_OMITTED, "test.job_done"]


def test_project_logger_extra_fields_are_schema_checked(emit: Emit) -> None:
    def call() -> None:
        PROJECT.info(
            "test.ocr_completed",
            extra={"ii_fields": {"line_count": 3, "result": OCR_TEXT, "status": USER_TEXT}},
        )

    out = emit(call)
    assert out.events() == ["test.ocr_completed"]
    if out.log_format == "json":
        assert out.fields() == [{"line_count": 3, OMITTED_FIELDS_KEY: 2}]


# ------------------------------------------------------------ event identifiers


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
        "test.job_done\n",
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
                log_event(PROJECT, logging.INFO, event, user_key=USER_KEY)
        finally:
            logging.setLogRecordFactory(factory)
        expected = f"log event name must match {EVENT_NAME_PATTERN} and be declared"
        assert str(excinfo.value) == expected
        if event:
            assert event not in repr(excinfo.value)

    out = emit(call)
    assert out.lines == []
    assert created == []


@pytest.mark.parametrize("event", [None, 42, b"test.job_done", ["test.job_done"]])
def test_log_event_rejects_non_string_events(emit: Emit, event: object) -> None:
    def call() -> None:
        with pytest.raises(InvalidEventNameError):
            log_event(PROJECT, logging.INFO, event)  # type: ignore[arg-type]

    assert emit(call).lines == []


def test_identifier_shaped_secret_is_rejected(emit: Emit) -> None:
    hex_key = "a" + "0123456789abcdef" * 3 + "0123456789abcde"
    assert is_valid_event_name(hex_key)  # format alone would accept it
    declare_event(hex_key)  # even a (mistakenly) declared name is blocked once secret

    def call() -> None:
        register_secret(hex_key)
        PROJECT.info(hex_key)
        with pytest.raises(InvalidEventNameError):
            log_event(PROJECT, logging.INFO, hex_key)

    out = emit(call)
    assert hex_key not in out.text
    assert out.events() == [PROJECT_MESSAGE_OMITTED]


def test_format_and_declaration_are_both_required() -> None:
    assert is_valid_event_name(FILENAME)
    assert not is_emittable_event(FILENAME)
    assert is_emittable_event("test.ocr_completed")


# ------------------------------------------------------------ field schemas


def _only(out: Output) -> dict[str, object]:
    (fields,) = out.fields()
    return fields


def test_ocr_text_under_result_is_omitted(emit: Emit) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, "test.ocr_completed", result=OCR_TEXT, line_count=2)
        log_event(PROJECT, logging.INFO, "test.ocr_completed", result=SHORT_OCR)

    out = emit(call)
    assert out.events() == ["test.ocr_completed"] * 2
    first, second = out.fields()
    assert "result" not in first
    assert "result" not in second
    assert str(first[OMITTED_FIELDS_KEY]) == "1"


def test_raw_telegram_id_is_omitted(emit: Emit) -> None:
    def call() -> None:
        log_event(
            PROJECT,
            logging.INFO,
            "test.ocr_completed",
            telegram_id=RAW_USER_ID,
            user_id=RAW_USER_ID,
            chat_id=RAW_USER_ID,
            user_key=RAW_USER_ID,  # raw ID in the pseudonym field: wrong type
            line_count=RAW_USER_ID,  # raw ID in a metric: out of range
        )
        log_event(PROJECT, logging.INFO, "test.ocr_completed", user_key=str(RAW_USER_ID))

    out = emit(call)
    first, second = out.fields()
    assert set(first) == {OMITTED_FIELDS_KEY}
    assert str(first[OMITTED_FIELDS_KEY]) == "5"
    assert set(second) == {OMITTED_FIELDS_KEY}


def test_pseudonymous_user_key_is_allowed(emit: Emit) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, "test.ocr_completed", user_key=USER_KEY)

    assert _only(emit(call)) == {"user_key": USER_KEY}


@pytest.mark.parametrize("field", ["status", "user_key", "name", "label", "source", "kind"])
def test_filename_under_innocuous_field_names(emit: Emit, field: str) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, "test.ocr_completed", **{field: FILENAME})

    out = emit(call)
    assert set(_only(out)) == {OMITTED_FIELDS_KEY}


def test_unknown_fields_are_omitted_without_names(emit: Emit) -> None:
    def call() -> None:
        log_event(
            PROJECT,
            logging.INFO,
            "test.job_done",
            duration_ms=12,
            note=USER_TEXT,
            **{f"note {USER_TEXT}": 1, OCR_TEXT: 2, "passport_scan_private": 3},
        )

    out = emit(call)
    assert set(_only(out)) == {OMITTED_FIELDS_KEY}
    assert str(_only(out)[OMITTED_FIELDS_KEY]) == "5"
    assert "note" not in out.text
    assert "duration_ms" not in out.text


@pytest.mark.parametrize(
    "value",
    [USER_TEXT, OCR_TEXT, SHORT_OCR, "OK", "ok ", " ok", "ok\n", "", FILENAME, 1, True, None],
    # "ok" itself is a declared status value; see test_valid_values_of_every_kind.
)
def test_invalid_string_values_for_allowed_fields(emit: Emit, value: object) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, "test.ocr_completed", status=value, line_count=1)

    fields = _only(emit(call))
    assert "status" not in fields
    assert str(fields[OMITTED_FIELDS_KEY]) == "1"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("line_count", -1),
        ("line_count", 10_001),
        ("line_count", RAW_USER_ID),
        ("line_count", True),  # bool is not an int here
        ("line_count", 2.0),
        ("line_count", "3"),
        ("confidence", 1.5),
        ("confidence", -0.1),
        ("confidence", float("nan")),
        ("confidence", float("inf")),
        ("confidence", False),
        ("confidence", "0.5"),
        ("rotated", 1),
        ("rotated", "true"),
    ],
)
def test_invalid_numeric_values_and_out_of_range_metrics(
    emit: Emit, field: str, value: object
) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, "test.ocr_completed", **{field: value})

    fields = _only(emit(call))
    assert field not in fields
    assert str(fields[OMITTED_FIELDS_KEY]) == "1"


def test_valid_values_of_every_kind(emit: Emit) -> None:
    def call() -> None:
        log_event(
            PROJECT,
            logging.INFO,
            "test.ocr_completed",
            line_count=10_000,
            confidence=0.875,
            rotated=False,
            status="partial",
            user_key=USER_KEY,
        )

    out = emit(call)
    fields = _only(out)
    if out.log_format == "json":
        assert fields == {
            "line_count": 10_000,
            "confidence": 0.875,
            "rotated": False,
            "status": "partial",
            "user_key": USER_KEY,
        }
    else:
        assert fields == {
            "line_count": "10000",
            "confidence": "0.875",
            "rotated": "False",
            "status": "partial",
            "user_key": USER_KEY,
        }


def test_secret_values_in_allowed_fields_are_omitted(emit: Emit) -> None:
    hex_secret = "0123456789abcdef" * 4  # a valid USER_KEY_FIELD shape
    declare_event("test.secret_probe", status=EnumField({"abcdef0123456789"}))

    def call() -> None:
        register_secret(hex_secret)
        register_secret("abcdef0123456789")
        log_event(PROJECT, logging.INFO, "test.ocr_completed", user_key=hex_secret)
        log_event(PROJECT, logging.INFO, "test.secret_probe", status="abcdef0123456789")

    out = emit(call)
    assert hex_secret not in out.text
    assert "abcdef0123456789" not in out.text
    assert [set(f) for f in out.fields()] == [{OMITTED_FIELDS_KEY}] * 2


# ------------------------------------------------------------ exceptions


def test_exception_messages_with_private_data(emit: Emit) -> None:
    def call() -> None:
        try:
            try:
                raise FileNotFoundError(FILENAME)
            except FileNotFoundError as exc:
                raise RuntimeError(f"OCR failed on {OCR_TEXT} for {RAW_USER_ID}") from exc
        except RuntimeError as exc:
            PROJECT.exception("test.ocr_failed")
            PROJECT.exception(f"ocr failed: {USER_TEXT}")
            LIB.exception("worker crashed: %s", CAPTION)
            log_event(PROJECT, logging.ERROR, "test.ocr_failed", error_type=type(exc).__name__)

    out = emit(call)
    assert out.events() == [
        "test.ocr_failed",
        PROJECT_MESSAGE_OMITTED,
        THIRD_PARTY_OMITTED,
        "test.ocr_failed",
    ]
    if out.log_format == "json":
        records = [json.loads(line) for line in out.lines]
        for rec in records[:3]:
            assert rec["exception"]["type"] == "builtins.RuntimeError"
            assert rec["exception"]["caused_by"] == ["FileNotFoundError"]
        assert records[3]["fields"] == {"error_type": "RuntimeError"}
    else:
        assert out.text.count("exception=builtins.RuntimeError") == 3


def test_invalid_logger_names_are_replaced(emit: Emit) -> None:
    def call() -> None:
        logging.getLogger(f"image_inspector.{USER_TEXT}").info("test.job_done")
        logging.getLogger(OCR_TEXT).info("x %s", 1)

    out = emit(call)
    assert out.text.count(INVALID_LOGGER_NAME) == 2


# ------------------------------------------------------------ legitimate events


LEGITIMATE_EVENTS: list[tuple[str, dict[str, object]]] = [
    (
        "startup",
        {
            "version": "0.1.0",
            "app_env": "production",
            "log_level": "INFO",
            "log_format": "json",
            "job_timeout_seconds": 60,
            "worker_count": 1,
            "queue_max_size": 10,
            "max_file_size_mb": 20,
            "max_image_pixels": 40_000_000,
            "stale_dir_max_age_seconds": 600,
            "min_image_side": 32,
            "rate_limit_per_minute": 5,
            "worker_max_jobs": 200,
            "worker_rss_limit_mb": 1536,
            "allowed_user_count": 0,
            "admin_user_count": 0,
            "access_mode": "public",
        },
    ),
    ("self_check_passed", {"width": 64, "height": 48}),
    ("temp_storage_unavailable", {"error_code": "E_TEMP_STORAGE"}),
    ("temp_sweep_done", {"removed": 2, "errors": 0}),
    ("temp_sweep_entry_failed", {"error_type": "PermissionError"}),
    ("temp_cleanup_failed", {"error_type": "TempStorageError"}),
    ("python_warning", {"category": "UserWarning", "location": "test_x.py:12"}),
    ("test.worker-3.ready", {}),
    ("a", {}),
    ("b" * 64, {}),
]


@pytest.mark.parametrize(("event", "fields"), LEGITIMATE_EVENTS)
def test_legitimate_events_are_emitted(emit: Emit, event: str, fields: dict[str, object]) -> None:
    def call() -> None:
        log_event(PROJECT, logging.INFO, event, **fields)

    out = emit(call)
    assert out.events() == [event]
    if out.log_format == "json":
        assert out.fields() == [fields]
    else:
        assert _only(out) == {k: str(v) for k, v in fields.items()}


def test_application_entrypoint_events(emit: Emit) -> None:
    def call() -> None:
        assert image_inspector.cli.main(["--self-check"]) == 0

    out = emit(call)
    events = out.events()
    assert events[0] == "startup"
    assert events[-1] == "self_check_passed"
    for expected in ("db_pruned", "worker_recovery_sweep", "worker_ready", "job_finished"):
        assert expected in events
    assert OMITTED_FIELDS_KEY not in out.text
    assert PROJECT_MESSAGE_OMITTED not in out.text
    assert THIRD_PARTY_OMITTED not in out.text
    if out.log_format == "json":
        fields = out.fields()
        assert fields[0]["version"] == image_inspector.__version__
        assert fields[0]["app_env"] == "development"
        # With the OCR engine installed the self-check image carries rendered text.
        size = {"width": 480, "height": 96} if ENGINE is not None else {"width": 64, "height": 48}
        assert fields[-1] == size


def test_tempfiles_events_use_their_schema() -> None:
    assert image_inspector.security.tempfiles.TempStorage is not None
    assert EXCEPTION_TYPE_FIELD.validate("PermissionError") == "PermissionError"
    assert ERROR_CODE_FIELD.validate("E_TEMP_STORAGE") == "E_TEMP_STORAGE"
    assert VERSION_FIELD.validate(image_inspector.__version__) == image_inspector.__version__
