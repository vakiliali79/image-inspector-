"""Messages between the bot process and a worker process.

Messages are **JSON, never pickle**. A worker decodes untrusted images with native
code; if a decoder bug were exploited, a pickled message from the worker could run
code in the bot process. JSON plus strict validation here limits a compromised worker
to sending wrong numbers.

Bot → worker: ``JOB``, ``STOP``. Worker → bot: ``READY``, ``RESULT``, ``ERROR``.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Final, Literal

from image_inspector.classify.result import ClassificationResult, ClassificationResultError
from image_inspector.errors import ErrorCode
from image_inspector.ocr.result import OcrResult, OcrResultError
from image_inspector.quality.result import QualityResult, QualityResultError

# Phase 3: a RESULT carries the OCR result (text, boxes, confidences). Its own limits
# (ocr/result.py: 400 lines, 20000 characters, 400 unreadable regions) keep a legal
# result under about 1.5 MB of ASCII-escaped JSON; tests/test_protocol.py checks a
# maximal one fits. The cap bounds what a compromised worker can make the bot read.
MAX_MESSAGE_BYTES: Final[int] = 4 * 1024 * 1024
_JOB_ID_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{32}")
_WORKER_ID_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_MAX_DIMENSION: Final[int] = 1_000_000
RESULT_FORMATS: Final[frozenset[str]] = frozenset({"JPEG", "PNG", "WEBP", "BMP", "TIFF"})
# Error codes a worker may report for a job.
WORKER_ERROR_CODES: Final[frozenset[ErrorCode]] = frozenset(
    {
        ErrorCode.UNSUPPORTED_FORMAT,
        ErrorCode.IMAGE_CORRUPT,
        ErrorCode.IMAGE_TOO_LARGE,
        ErrorCode.IMAGE_TOO_SMALL,
        ErrorCode.OCR_FAILED,
        ErrorCode.INTERNAL,
    }
)


class ProtocolError(ValueError):
    """A message is malformed. The message text is fixed and contains no data."""


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    """Result of the Phase 2 stub pipeline: facts about the image, no content."""

    format: str
    width: int
    height: int
    original_width: int
    original_height: int
    exif_orientation: int
    had_metadata: bool
    frame_count: int
    decode_ms: int

    def to_json(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "width": self.width,
            "height": self.height,
            "original_width": self.original_width,
            "original_height": self.original_height,
            "exif_orientation": self.exif_orientation,
            "had_metadata": self.had_metadata,
            "frame_count": self.frame_count,
            "decode_ms": self.decode_ms,
        }

    @classmethod
    def from_json(cls, data: object) -> "ImageMetadata":
        if not isinstance(data, dict) or set(data) != _METADATA_KEYS:
            raise ProtocolError("invalid result")
        fmt = data["format"]
        if type(fmt) is not str or fmt not in RESULT_FORMATS:
            raise ProtocolError("invalid result")
        ints = {
            "width": (1, _MAX_DIMENSION),
            "height": (1, _MAX_DIMENSION),
            "original_width": (1, _MAX_DIMENSION),
            "original_height": (1, _MAX_DIMENSION),
            "exif_orientation": (0, 8),
            "frame_count": (1, 100_000),
            "decode_ms": (0, 3_600_000),
        }
        for key, (low, high) in ints.items():
            value = data[key]
            if type(value) is not int or not low <= value <= high:
                raise ProtocolError("invalid result")
        if type(data["had_metadata"]) is not bool:
            raise ProtocolError("invalid result")
        return cls(**data)


_METADATA_KEYS: Final[frozenset[str]] = frozenset(ImageMetadata.__dataclass_fields__)


@dataclass(frozen=True, slots=True)
class Ready:
    worker_id: str


@dataclass(frozen=True, slots=True)
class Result:
    job_id: str
    metadata: ImageMetadata
    ocr: OcrResult | None = None  # None when OCR is disabled (stub pipeline)
    # Phase 4: image quality assessment; None when disabled (QUALITY_ENABLED) or stub.
    quality: QualityResult | None = None
    # Phase 5: image classification; None when disabled (CLASSIFICATION_ENABLED) or stub.
    classification: ClassificationResult | None = None


@dataclass(frozen=True, slots=True)
class Error:
    job_id: str
    code: ErrorCode


@dataclass(frozen=True, slots=True)
class Job:
    job_id: str
    job_dir: str
    input_name: str


@dataclass(frozen=True, slots=True)
class Stop:
    pass


WorkerMessage = Ready | Result | Error
BotMessage = Job | Stop


def _dump(obj: dict[str, Any]) -> bytes:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError("message too large")
    return data


def _load(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError("message too large")
    try:
        obj = json.loads(data.decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ProtocolError("malformed message") from None
    if not isinstance(obj, dict) or type(obj.get("type")) is not str:
        raise ProtocolError("malformed message")
    return obj


def _job_id(value: object) -> str:
    if type(value) is not str or not _JOB_ID_RE.fullmatch(value):
        raise ProtocolError("invalid job id")
    return value


def encode_worker_message(msg: WorkerMessage) -> bytes:
    match msg:
        case Ready(worker_id):
            return _dump({"type": "READY", "worker_id": worker_id})
        case Result(job_id, metadata, ocr, quality, classification):
            return _dump(
                {
                    "type": "RESULT",
                    "job_id": job_id,
                    "metadata": metadata.to_json(),
                    "ocr": None if ocr is None else ocr.to_json(),
                    "quality": None if quality is None else quality.to_json(),
                    "classification": (
                        None if classification is None else classification.to_json()
                    ),
                }
            )
        case Error(job_id, code):
            return _dump({"type": "ERROR", "job_id": job_id, "code": code.value})
    raise ProtocolError("unknown message")  # pragma: no cover - exhaustive


_RESULT_KEYS: Final[frozenset[str]] = frozenset(
    {"type", "job_id", "metadata", "ocr", "quality", "classification"}
)


def decode_worker_message(data: bytes) -> WorkerMessage:
    obj = _load(data)
    kind: Literal["READY", "RESULT", "ERROR"] = obj["type"]
    if kind == "READY" and set(obj) == {"type", "worker_id"}:
        worker_id = obj["worker_id"]
        if type(worker_id) is not str or not _WORKER_ID_RE.fullmatch(worker_id):
            raise ProtocolError("invalid worker id")
        return Ready(worker_id)
    if kind == "RESULT" and set(obj) == _RESULT_KEYS:
        ocr = quality = classification = None
        try:
            if obj["ocr"] is not None:
                ocr = OcrResult.from_json(obj["ocr"])
            if obj["quality"] is not None:
                quality = QualityResult.from_json(obj["quality"])
            if obj["classification"] is not None:
                classification = ClassificationResult.from_json(obj["classification"])
        except (OcrResultError, QualityResultError, ClassificationResultError):
            raise ProtocolError("invalid result") from None
        metadata = ImageMetadata.from_json(obj["metadata"])
        return Result(_job_id(obj["job_id"]), metadata, ocr, quality, classification)
    if kind == "ERROR" and set(obj) == {"type", "job_id", "code"}:
        code = obj["code"]
        try:
            parsed = ErrorCode(code) if type(code) is str else None
        except ValueError:
            parsed = None
        if parsed is None or parsed not in WORKER_ERROR_CODES:
            raise ProtocolError("invalid error code")
        return Error(_job_id(obj["job_id"]), parsed)
    raise ProtocolError("unknown message")


def encode_bot_message(msg: BotMessage) -> bytes:
    match msg:
        case Job(job_id, job_dir, input_name):
            return _dump(
                {"type": "JOB", "job_id": job_id, "job_dir": job_dir, "input_name": input_name}
            )
        case Stop():
            return _dump({"type": "STOP"})
    raise ProtocolError("unknown message")  # pragma: no cover - exhaustive


def decode_bot_message(data: bytes) -> BotMessage:
    obj = _load(data)
    if obj["type"] == "STOP" and set(obj) == {"type"}:
        return Stop()
    if obj["type"] == "JOB" and set(obj) == {"type", "job_id", "job_dir", "input_name"}:
        job_dir, input_name = obj["job_dir"], obj["input_name"]
        if type(job_dir) is not str or type(input_name) is not str:
            raise ProtocolError("invalid job")
        return Job(_job_id(obj["job_id"]), job_dir, input_name)
    raise ProtocolError("unknown message")
