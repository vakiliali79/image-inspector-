"""Shared exception types and stable error codes.

Exception messages raised by this package must never contain secrets, user
content (image data, OCR text, message text, captions, filenames) or raw user
identifiers. Messages describe *what kind* of problem occurred, not the data.
"""

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable, user-safe error codes (shown to users with a correlation ID in Phase 2)."""

    CONFIG_INVALID = "E_CONFIG_INVALID"
    TEMP_PATH_REJECTED = "E_TEMP_PATH_REJECTED"
    TEMP_STORAGE = "E_TEMP_STORAGE"
    INTERNAL = "E_INTERNAL"


class InspectorError(Exception):
    """Base class for all errors raised by Image Inspector code."""

    code: ErrorCode = ErrorCode.INTERNAL

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}"


class ConfigError(InspectorError):
    """Configuration is missing or invalid. The message never contains secret values."""

    code = ErrorCode.CONFIG_INVALID

    def __init__(self, message: str, problems: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.problems = problems


class TempStorageError(InspectorError):
    """A temporary-storage operation failed."""

    code = ErrorCode.TEMP_STORAGE


class PathRejectedError(TempStorageError):
    """A path was rejected because it is, or could resolve to, a location outside the
    temporary root, or because it is not a well-formed name."""

    code = ErrorCode.TEMP_PATH_REJECTED
