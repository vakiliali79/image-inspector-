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
    # Phase 2: intake and validation.
    NOT_AN_IMAGE = "E_NOT_AN_IMAGE"
    FILE_TOO_LARGE = "E_FILE_TOO_LARGE"
    UNSUPPORTED_FORMAT = "E_UNSUPPORTED_FORMAT"
    IMAGE_CORRUPT = "E_IMAGE_CORRUPT"
    IMAGE_TOO_LARGE = "E_IMAGE_TOO_LARGE"
    IMAGE_TOO_SMALL = "E_IMAGE_TOO_SMALL"
    DOWNLOAD_FAILED = "E_DOWNLOAD_FAILED"
    # Phase 2: limits and access.
    ACCESS_DENIED = "E_ACCESS_DENIED"
    RATE_LIMITED = "E_RATE_LIMITED"
    USER_BUSY = "E_USER_BUSY"
    QUEUE_FULL = "E_QUEUE_FULL"
    SHUTTING_DOWN = "E_SHUTTING_DOWN"
    # Phase 2: worker supervision.
    JOB_TIMEOUT = "E_JOB_TIMEOUT"
    WORKER_CRASHED = "E_WORKER_CRASHED"
    WORKER_MEMORY = "E_WORKER_MEMORY"
    WORKER_UNAVAILABLE = "E_WORKER_UNAVAILABLE"
    PROTOCOL = "E_PROTOCOL"
    STORAGE = "E_STORAGE"
    # Phase 3: OCR.
    OCR_UNAVAILABLE = "E_OCR_UNAVAILABLE"
    OCR_FAILED = "E_OCR_FAILED"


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


class ImageRejectedError(InspectorError):
    """A file is not an acceptable image. ``code`` says why; the message is the code only."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__("image rejected")
        self.code = code


class WorkerError(InspectorError):
    """A worker-supervision operation failed (start-up, protocol or termination)."""

    code = ErrorCode.WORKER_UNAVAILABLE


class StorageError(InspectorError):
    """A persistent-storage (SQLite) operation failed."""

    code = ErrorCode.STORAGE


class OcrUnavailableError(InspectorError):
    """The OCR engine or a model could not be loaded or used (no user data in the text)."""

    code = ErrorCode.OCR_UNAVAILABLE
