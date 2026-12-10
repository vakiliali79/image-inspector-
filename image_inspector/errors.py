"""Shared exception types and stable error codes.

Exception messages raised by this package must never contain secrets, user
content (image data, extracted text, message text, captions, filenames) or raw user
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
    # DeepSeek vision analysis (docs/phases/DEEPSEEK_MIGRATION.md).
    VISION_NOT_CONFIGURED = "E_VISION_NOT_CONFIGURED"
    VISION_AUTH = "E_VISION_AUTH"
    VISION_BALANCE = "E_VISION_BALANCE"
    VISION_RATE_LIMITED = "E_VISION_RATE_LIMITED"
    VISION_TIMEOUT = "E_VISION_TIMEOUT"
    VISION_NETWORK = "E_VISION_NETWORK"
    VISION_UNAVAILABLE = "E_VISION_UNAVAILABLE"
    VISION_REJECTED = "E_VISION_REJECTED"
    VISION_IMAGE_TOO_LARGE = "E_VISION_IMAGE_TOO_LARGE"
    VISION_REFUSED = "E_VISION_REFUSED"
    VISION_BAD_RESPONSE = "E_VISION_BAD_RESPONSE"
    # P8: queue, limits and cost controls.
    USER_QUEUE_FULL = "E_USER_QUEUE_FULL"
    DAILY_LIMIT = "E_DAILY_LIMIT"
    MONTHLY_LIMIT = "E_MONTHLY_LIMIT"
    USER_COST_LIMIT = "E_USER_COST_LIMIT"
    GLOBAL_COST_LIMIT = "E_GLOBAL_COST_LIMIT"
    CANCELLED = "E_CANCELLED"
    INTERRUPTED = "E_INTERRUPTED"
    PROVIDER_PAUSED = "E_PROVIDER_PAUSED"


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


class VisionError(InspectorError):
    """A DeepSeek vision request failed. ``code`` says why; the message never contains
    the API key, the image, the response body or any extracted text."""

    def __init__(self, code: ErrorCode, attempts: tuple[object, ...] = ()) -> None:
        super().__init__("vision analysis failed")
        self.code = code
        # Per-attempt token usage (vision.client.AttemptUsage), recorded even on failure
        # (Plan §9.1). Counts only; never content.
        self.attempts = attempts
