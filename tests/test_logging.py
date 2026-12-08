"""Redaction tests: sensitive test values must never appear in captured log output."""

import io
import json
import logging
import warnings
from pathlib import Path

import pytest

from image_inspector.config import load_settings
from image_inspector.logging_setup import (
    PROJECT_MESSAGE_OMITTED,
    REDACTED,
    configure_logging,
    correlation_scope,
    declare_events,
    get_correlation_id,
    is_sensitive_key,
    log_event,
)
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY

declare_events("job_done", "incoming", "shapes", "boom", "processing_failed")

# Fake sensitive values that stand in for user content.
MESSAGE_TEXT = "سلام این متن پیام خصوصی کاربر است SECRET-MESSAGE-TEXT"
CAPTION = "PRIVATE-CAPTION-حساب بانکی"
OCR_TEXT = "شماره ملی ۰۰۱۲۳۴۵۶۷۸ OCR-SECRET-LINE"
USER_FILENAME = "passport_scan_of_ali.jpg"
FILE_ID = "AgACAgQAAxkBAAIBFAKE_TELEGRAM_FILE_ID_123"
FILE_UNIQUE_ID = "AQADFAKEUNIQUEID"
RAW_USER_ID = 5512345678
IMAGE_BYTES = b"\xff\xd8\xff\xe0FAKEJPEGDATA"
SENSITIVE_STRINGS = [
    FAKE_BOT_TOKEN,
    FAKE_PSEUDONYM_KEY,
    MESSAGE_TEXT,
    CAPTION,
    OCR_TEXT,
    USER_FILENAME,
    FILE_ID,
    FILE_UNIQUE_ID,
    str(RAW_USER_ID),
    "FAKEJPEGDATA",
    "SECRET-MESSAGE-TEXT",
    "OCR-SECRET-LINE",
    "PRIVATE-CAPTION",
]


@pytest.fixture
def captured(valid_env: Path) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(load_settings(), stream=stream, level="DEBUG")
    return stream


def _assert_clean(output: str) -> None:
    for value in SENSITIVE_STRINGS:
        assert value not in output, f"sensitive value leaked: {value[:12]}..."


def _records(output: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def test_structured_record_shape(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    with correlation_scope("abc123") as cid:
        log_event(log, logging.INFO, "job_done", duration_ms=12, user_key="ab" * 32)
    (rec,) = _records(captured.getvalue())
    assert cid == "abc123"
    assert rec["event"] == "job_done"
    assert rec["level"] == "INFO"
    assert rec["logger"] == "image_inspector.test"
    assert rec["correlation_id"] == "abc123"
    assert rec["fields"] == {"duration_ms": 12, "user_key": "ab" * 32}
    assert str(rec["ts"]).endswith("Z")


def test_correlation_scope_resets() -> None:
    assert get_correlation_id() is None
    with correlation_scope() as cid:
        assert get_correlation_id() == cid
        assert len(cid) == 16
    assert get_correlation_id() is None


def test_sensitive_fields_are_redacted(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    log_event(
        log,
        logging.INFO,
        "incoming",
        text=MESSAGE_TEXT,
        caption=CAPTION,
        ocr_text=OCR_TEXT,
        text_raw=OCR_TEXT,
        text_norm=OCR_TEXT,
        filename=USER_FILENAME,
        file_name=USER_FILENAME,
        file_id=FILE_ID,
        file_unique_id=FILE_UNIQUE_ID,
        user_id=RAW_USER_ID,
        chat_id=RAW_USER_ID,
        bot_token=FAKE_BOT_TOKEN,
        pseudonym_key=FAKE_PSEUDONYM_KEY,
        api_secret="x" * 10,
        authorization="Bearer abc",
        image=IMAGE_BYTES,
    )
    out = captured.getvalue()
    _assert_clean(out)
    fields = _records(out)[0]["fields"]
    assert isinstance(fields, dict)
    assert all(v == REDACTED for v in fields.values())


def test_non_scalar_and_long_values_are_omitted(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    log_event(
        log,
        logging.INFO,
        "shapes",
        blob=IMAGE_BYTES,
        items=[MESSAGE_TEXT],
        mapping={"a": OCR_TEXT},
        long_value="x" * 150 + MESSAGE_TEXT,
        count=3,
        ok=True,
        ratio=0.5,
        nothing=None,
    )
    out = captured.getvalue()
    _assert_clean(out)
    fields = _records(out)[0]["fields"]
    assert isinstance(fields, dict)
    assert fields["blob"] == "[OMITTED type=bytes]"
    assert fields["items"] == "[OMITTED type=list]"
    assert fields["mapping"] == "[OMITTED type=dict]"
    assert str(fields["long_value"]).startswith("[OMITTED len=")
    assert fields["count"] == 3
    assert fields["ok"] is True
    assert fields["ratio"] == 0.5
    assert fields["nothing"] is None


def test_printf_args_are_never_rendered(captured: io.StringIO) -> None:
    log = logging.getLogger("some.library")
    log.info("received message %s from user %d with file %s", MESSAGE_TEXT, RAW_USER_ID, FILE_ID)
    log.info("mapping style %(text)s", {"text": CAPTION})
    log.info("bad format %d", "not-a-number " + OCR_TEXT)
    out = captured.getvalue()
    _assert_clean(out)
    events = [r["event"] for r in _records(out)]
    assert events[0] == f"received message {REDACTED} from user {REDACTED} with file {REDACTED}"
    assert events[1] == f"mapping style {REDACTED}"


def test_secrets_in_project_messages_are_omitted(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    log.warning(f"calling https://api.telegram.org/bot{FAKE_BOT_TOKEN}/getMe")
    log.warning(f"key is {FAKE_PSEUDONYM_KEY}")
    log.warning("other token 222222222:AnotherFakeTokenShape_abcdefghijk")
    out = captured.getvalue()
    _assert_clean(out)
    assert "222222222:AnotherFakeTokenShape" not in out
    assert [r["event"] for r in _records(out)] == [PROJECT_MESSAGE_OMITTED] * 3


def test_secrets_scrubbed_from_third_party_templates(captured: io.StringIO) -> None:
    lib = logging.getLogger("httpx")
    lib.info(f"POST https://api.telegram.org/bot{FAKE_BOT_TOKEN}/getMe %s", "200 OK")
    lib.info(f"key {FAKE_PSEUDONYM_KEY} %s", 1)
    lib.info("other bot 222222222:AnotherFakeTokenShape_abcdefghijk %s", 1)
    out = captured.getvalue()
    _assert_clean(out)
    assert "222222222:AnotherFakeTokenShape" not in out
    assert "[REDACTED_TOKEN]" in out
    assert "[REDACTED_SECRET]" in out


def test_third_party_prebuilt_messages_are_omitted(captured: io.StringIO) -> None:
    lib = logging.getLogger("aiogram.event")
    lib.info(f"Update from {RAW_USER_ID}: {MESSAGE_TEXT}")  # short, pre-built
    lib.info("Update id=%s is handled", 42)  # printf-style: template kept
    out = captured.getvalue()
    _assert_clean(out)
    events = [r["event"] for r in _records(out)]
    assert events == ["[third-party message omitted]", f"Update id={REDACTED} is handled"]


def test_long_third_party_templates_are_omitted(captured: io.StringIO) -> None:
    logging.getLogger("some.library").info("x" * 300 + MESSAGE_TEXT + " %s", 1)
    out = captured.getvalue()
    _assert_clean(out)
    assert str(_records(out)[0]["event"]).startswith("[OMITTED len=")


def test_exceptions_logged_without_message(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")

    def inner() -> None:
        raise KeyError(FILE_ID)

    try:
        try:
            inner()
        except KeyError as exc:
            raise ValueError(f"failed for {MESSAGE_TEXT} token {FAKE_BOT_TOKEN}") from exc
    except ValueError:
        log.exception("processing_failed", OCR_TEXT)
    out = captured.getvalue()
    _assert_clean(out)
    rec = _records(out)[0]
    exc_info = rec["exception"]
    assert isinstance(exc_info, dict)
    assert exc_info["type"] == "builtins.ValueError"
    assert exc_info["caused_by"] == ["KeyError"]
    assert any("in test_exceptions_logged_without_message" in f for f in exc_info["frames"])
    assert rec["event"] == "processing_failed"


def test_console_format_is_also_redacted(valid_env: Path) -> None:
    stream = io.StringIO()
    configure_logging(load_settings(), stream=stream, log_format="console")
    log = logging.getLogger("image_inspector.test")
    log_event(log, logging.INFO, "incoming", text=MESSAGE_TEXT, user_id=RAW_USER_ID, n=2)
    try:
        raise RuntimeError(OCR_TEXT)
    except RuntimeError:
        log.exception("boom")
    out = stream.getvalue()
    _assert_clean(out)
    assert "incoming" in out
    assert "n=2" in out
    assert "exception=builtins.RuntimeError" in out


def test_warnings_are_logged_without_message(captured: io.StringIO) -> None:
    # Short warning text: previously this was emitted verbatim by captureWarnings.
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(f"x {MESSAGE_TEXT}", UserWarning, stacklevel=1)
    out = captured.getvalue()
    _assert_clean(out)
    (rec,) = _records(out)
    assert rec["event"] == "python_warning"
    fields = rec["fields"]
    assert isinstance(fields, dict)
    assert fields["category"] == "UserWarning"
    assert str(fields["location"]).startswith("test_logging.py:")


def test_configure_replaces_existing_root_handlers(valid_env: Path) -> None:
    root = logging.getLogger()
    leaky = io.StringIO()
    root.addHandler(logging.StreamHandler(leaky))
    stream = io.StringIO()
    configure_logging(load_settings(), stream=stream)
    logging.getLogger("x").warning(f"token {FAKE_BOT_TOKEN}")
    assert leaky.getvalue() == ""
    assert len(root.handlers) == 1
    _assert_clean(stream.getvalue())


@pytest.mark.parametrize(
    ("key", "sensitive"),
    [
        ("user_key", False),
        ("duration_ms", False),
        ("error_type", False),
        ("removed", False),
        ("text", True),
        ("CAPTION", True),
        ("api_key", True),
        ("pseudonym_key", True),
        ("refresh_token", True),
        ("db_password", True),
        ("file_unique_id", True),
        ("chat_id", True),
        ("key", True),
    ],
)
def test_sensitive_key_classification(key: str, sensitive: bool) -> None:
    assert is_sensitive_key(key) is sensitive


def test_formatter_failure_does_not_print_record(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stream = io.StringIO()
    handler = configure_logging(load_settings(), stream=stream)

    def broken_format(_record: logging.LogRecord) -> str:
        raise RuntimeError(OCR_TEXT)

    monkeypatch.setattr(handler, "format", broken_format)
    try:
        raise ValueError(MESSAGE_TEXT)
    except ValueError:
        logging.getLogger("x").exception("failed %s", CAPTION)
    err = capsys.readouterr().err
    _assert_clean(err + stream.getvalue())
    assert "log_record_dropped" in err


def test_percent_literal_and_widths(captured: io.StringIO) -> None:
    logging.getLogger("x").info("100%% done %5.2f %-3d %r", 1.5, 2, OCR_TEXT)
    out = captured.getvalue()
    _assert_clean(out)
    assert _records(out)[0]["event"] == f"100% done {REDACTED} {REDACTED} {REDACTED}"
