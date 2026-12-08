"""General logging behaviour: record shape, correlation IDs, exceptions, warnings,
handler installation and formatter failures. Privacy regression tests for messages
and fields are in ``test_logging_fail_closed.py``.
"""

import io
import json
import logging
import warnings
from pathlib import Path

import pytest

from image_inspector.config import load_settings
from image_inspector.log_fields import USER_KEY_FIELD, IntField
from image_inspector.logging_setup import (
    OMITTED_FIELDS_KEY,
    THIRD_PARTY_OMITTED,
    configure_logging,
    correlation_scope,
    declare_event,
    get_correlation_id,
    is_sensitive_key,
    log_event,
    new_correlation_id,
)
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY

MESSAGE_TEXT = "سلام این متن پیام خصوصی کاربر است SECRET-MESSAGE-TEXT"
CAPTION = "PRIVATE-CAPTION-حساب بانکی"
OCR_TEXT = "شماره ملی ۰۰۱۲۳۴۵۶۷۸ OCR-SECRET-LINE"
FILE_ID = "AgACAgQAAxkBAAIBFAKE_TELEGRAM_FILE_ID_123"
SENSITIVE_STRINGS = [
    FAKE_BOT_TOKEN,
    FAKE_PSEUDONYM_KEY,
    MESSAGE_TEXT,
    CAPTION,
    OCR_TEXT,
    FILE_ID,
    "SECRET-MESSAGE-TEXT",
    "OCR-SECRET-LINE",
    "PRIVATE-CAPTION",
]
USER_KEY = "ab" * 32

declare_event("test.shape", duration_ms=IntField(0, 3_600_000), user_key=USER_KEY_FIELD)
declare_event("test.processing_failed")
declare_event("test.boom")


@pytest.fixture
def captured(valid_env: Path) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(load_settings(), stream=stream, level="DEBUG")
    return stream


def _assert_clean(output: str) -> None:
    for value in SENSITIVE_STRINGS:
        assert value not in output, f"sensitive value leaked: {len(value)} chars"


def _records(output: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def test_structured_record_shape(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    cid = "0123456789abcdef"
    with correlation_scope(cid) as bound:
        log_event(log, logging.INFO, "test.shape", duration_ms=12, user_key=USER_KEY)
    (rec,) = _records(captured.getvalue())
    assert bound == cid
    assert rec["event"] == "test.shape"
    assert rec["level"] == "INFO"
    assert rec["logger"] == "image_inspector.test"
    assert rec["correlation_id"] == cid
    assert rec["fields"] == {"duration_ms": 12, "user_key": USER_KEY}
    assert str(rec["ts"]).endswith("Z")
    assert set(rec) == {"ts", "level", "logger", "event", "correlation_id", "fields"}


def test_event_without_fields_has_no_fields_key(captured: io.StringIO) -> None:
    log_event(logging.getLogger("image_inspector.test"), logging.INFO, "test.boom")
    (rec,) = _records(captured.getvalue())
    assert "fields" not in rec


def test_correlation_scope_resets() -> None:
    assert get_correlation_id() is None
    with correlation_scope() as cid:
        assert get_correlation_id() == cid
        assert len(cid) == 16
    assert get_correlation_id() is None
    assert len(new_correlation_id()) == 16


@pytest.mark.parametrize(
    "bad", ["abc123", "0123456789ABCDEF", MESSAGE_TEXT, "5512345678", "0123456789abcdef0"]
)
def test_correlation_scope_rejects_non_id_values(bad: str) -> None:
    with pytest.raises(ValueError, match="16 lowercase hex") as excinfo, correlation_scope(bad):
        pass  # pragma: no cover - not reached
    assert bad not in str(excinfo.value)


def test_record_correlation_attribute_is_ignored(captured: io.StringIO) -> None:
    log = logging.getLogger("image_inspector.test")
    log.info("test.boom", extra={"correlation_id": MESSAGE_TEXT})
    out = captured.getvalue()
    _assert_clean(out)
    assert "correlation_id" not in _records(out)[0]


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
        log.exception("test.processing_failed", OCR_TEXT)
    out = captured.getvalue()
    _assert_clean(out)
    rec = _records(out)[0]
    exc_info = rec["exception"]
    assert isinstance(exc_info, dict)
    assert exc_info["type"] == "builtins.ValueError"
    assert exc_info["caused_by"] == ["KeyError"]
    assert any("in test_exceptions_logged_without_message" in f for f in exc_info["frames"])
    assert rec["event"] == "test.processing_failed"


def test_console_format(valid_env: Path) -> None:
    stream = io.StringIO()
    configure_logging(load_settings(), stream=stream, log_format="console")
    log = logging.getLogger("image_inspector.test")
    log_event(log, logging.INFO, "test.shape", duration_ms=2, text=MESSAGE_TEXT)
    try:
        raise RuntimeError(OCR_TEXT)
    except RuntimeError:
        log.exception("test.boom")
    out = stream.getvalue()
    _assert_clean(out)
    assert " INFO image_inspector.test test.shape duration_ms=2 ii_omitted_fields=1" in out
    assert "exception=builtins.RuntimeError" in out


def test_warnings_are_logged_without_message(captured: io.StringIO) -> None:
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


def test_custom_warning_category_and_location_are_omitted(captured: io.StringIO) -> None:
    class PrivateWarning(UserWarning):
        pass

    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn_explicit(MESSAGE_TEXT, PrivateWarning, "passport_scan.jpg", 3)
    out = captured.getvalue()
    assert "passport_scan" not in out
    assert "PrivateWarning" not in out
    (rec,) = _records(out)
    assert rec["event"] == "python_warning"
    assert rec["fields"] == {OMITTED_FIELDS_KEY: 2}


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
    assert _records(stream.getvalue())[0]["event"] == THIRD_PARTY_OMITTED


@pytest.mark.parametrize(
    ("key", "sensitive"),
    [
        ("user_key", False),
        ("duration_ms", False),
        ("error_type", False),
        ("removed", False),
        ("text", True),
        ("CAPTION", True),
        ("result", True),
        ("api_key", True),
        ("pseudonym_key", True),
        ("refresh_token", True),
        ("db_password", True),
        ("file_unique_id", True),
        ("chat_id", True),
        ("telegram_id", True),
        ("telegram_user", True),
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
