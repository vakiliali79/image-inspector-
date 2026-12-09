"""The image quality result (schema version 1): stable, documented, JSON-serialisable.

Field reference: ``docs/phases/PHASE_4.md`` §3. Summary:

- ``checks``: one entry per check that ran, in a fixed order, with its outcome
  (``ok``, ``issue``, ``possible``, ``not_applicable``), the reason when not applicable,
  and its measured metrics (numbers only).
- ``issues``: what the user should know. ``status`` separates a ``detected`` problem
  (the evidence is clear) from a ``possible`` one (an uncertain indication, worded as
  such). ``severity`` is ``low`` / ``medium`` / ``high`` / ``critical``. ``confidence`` is
  a heuristic 0-1 strength of evidence, **not a calibrated probability**. ``regions`` are
  pixel boxes ``[x0, y0, x1, y1]`` (x1/y1 exclusive) in the same frame as the OCR result:
  the decoded, EXIF-corrected image as the user sees it. ``explanation`` (``EXPLANATIONS``)
  and ``suggestion`` (the issue type) are keys of the Persian texts in ``bot/quality_fa.py``.
- ``status: "failed"`` means the analysis raised; it then has no checks or issues. It
  never discards the OCR result of the same job.

No image content, text or file name is stored here: only numbers, keys and boxes.
``from_json`` validates everything strictly, because the structure crosses the worker
-> bot process boundary (``workers/protocol.py``).
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Final, Literal

SCHEMA_VERSION: Final[int] = 1
MAX_COORD: Final[int] = 1_000_000
MAX_ISSUES: Final[int] = 32
MAX_REGIONS: Final[int] = 16
MAX_METRICS: Final[int] = 16
_METRIC_LIMIT: Final[float] = 1e9
_KEY_RE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_]{0,39}")

Box = tuple[int, int, int, int]
Outcome = Literal["ok", "issue", "possible", "not_applicable"]
Status = Literal["detected", "possible"]
Severity = Literal["low", "medium", "high", "critical"]

# Fixed order of the checks.
CHECKS: Final[tuple[str, ...]] = (
    "content",
    "blur",
    "exposure",
    "contrast",
    "resolution",
    "rotation",
    "skew",
    "glare",
    "cropping",
    "jpeg",
)
OUTCOMES: Final[frozenset[str]] = frozenset({"ok", "issue", "possible", "not_applicable"})
STATUSES: Final[frozenset[str]] = frozenset({"detected", "possible"})
SEVERITIES: Final[tuple[str, ...]] = ("low", "medium", "high", "critical")
# Issue type -> the check that produces it.
ISSUE_TYPES: Final[dict[str, str]] = {
    "blank_image": "content",
    "blur": "blur",
    "underexposed": "exposure",
    "overexposed": "exposure",
    "low_contrast": "contrast",
    "low_resolution": "resolution",
    "small_text": "resolution",
    "rotated": "rotation",
    "skewed": "skew",
    "glare": "glare",
    "text_cut_at_edge": "cropping",
    "document_edge_cut": "cropping",
    "jpeg_low_quality": "jpeg",
}
# Explanation keys: the issue type, or a more specific variant of it.
EXPLANATIONS: Final[dict[str, str]] = {
    **{name: name for name in ISSUE_TYPES},
    "blur_text": "blur",  # measured on the text region
    "glare_text": "glare",  # the glare overlaps recognised text
    "rotated_90": "rotated",
    "rotated_180": "rotated",
    "rotated_270": "rotated",
}
NOT_APPLICABLE_REASONS: Final[frozenset[str]] = frozenset(
    {
        "blank",  # no visible detail
        "no_ocr",  # needs the OCR result, which is not available
        "no_text",  # OCR found no text
        "orientation_unknown",  # Tesseract OSD was not sure
        "not_text_like",  # the image does not look like text or a document
        "white_background",  # glare cannot be told apart from white paper
        "not_jpeg",
    }
)


class QualityResultError(ValueError):
    """The structure is invalid. The message is fixed and contains no data."""


def _rank(severity: str) -> int:
    return SEVERITIES.index(severity)


@dataclass(frozen=True, slots=True)
class QualityCheck:
    check: str
    outcome: Outcome
    reason: str | None = None  # NOT_APPLICABLE_REASONS, only when not applicable
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class QualityIssue:
    type: str
    status: Status
    severity: Severity
    confidence: float
    explanation: str
    suggestion: str
    regions: tuple[Box, ...] = ()
    metrics: dict[str, float] = field(default_factory=dict)

    @property
    def check(self) -> str:
        return ISSUE_TYPES[self.type]


@dataclass(frozen=True, slots=True)
class QualityResult:
    schema_version: int
    status: Literal["ok", "failed"]
    image_width: int
    image_height: int
    checks: tuple[QualityCheck, ...]
    issues: tuple[QualityIssue, ...]
    duration_ms: int

    @classmethod
    def failed(cls, width: int, height: int, duration_ms: int) -> "QualityResult":
        return cls(SCHEMA_VERSION, "failed", width, height, (), (), duration_ms)

    def issue(self, issue_type: str) -> QualityIssue | None:
        return next((i for i in self.issues if i.type == issue_type), None)

    def outcome(self, check: str) -> QualityCheck | None:
        return next((c for c in self.checks if c.check == check), None)

    @property
    def max_severity(self) -> str | None:
        if not self.issues:
            return None
        return max((i.severity for i in self.issues), key=_rank)

    # ------------------------------------------------------------------ JSON

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "checks": [
                {"check": c.check, "outcome": c.outcome, "reason": c.reason, "metrics": c.metrics}
                for c in self.checks
            ],
            "issues": [
                {
                    "type": i.type,
                    "status": i.status,
                    "severity": i.severity,
                    "confidence": i.confidence,
                    "explanation": i.explanation,
                    "suggestion": i.suggestion,
                    "regions": [list(r) for r in i.regions],
                    "metrics": i.metrics,
                }
                for i in self.issues
            ],
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_json(cls, data: object) -> "QualityResult":
        d = _obj(data, _RESULT_KEYS)
        if type(d["schema_version"]) is not int or d["schema_version"] != SCHEMA_VERSION:
            raise QualityResultError("unsupported schema version")
        status = _choice(d["status"], frozenset({"ok", "failed"}))
        width = _int(d["image_width"], 1, MAX_COORD)
        height = _int(d["image_height"], 1, MAX_COORD)
        checks = tuple(_parse_check(c) for c in _list(d["checks"], len(CHECKS)))
        names = [c.check for c in checks]
        if len(set(names)) != len(names) or names != sorted(names, key=CHECKS.index):
            raise QualityResultError("invalid quality result")
        issues = tuple(_parse_issue(i, width, height) for i in _list(d["issues"], MAX_ISSUES))
        if status == "failed" and (checks or issues):
            raise QualityResultError("invalid quality result")
        by_check = {c.check: c for c in checks}
        for issue in issues:
            # An issue needs its check, and that check's outcome must report it.
            check = by_check.get(issue.check)
            if check is None or check.outcome not in ("issue", "possible"):
                raise QualityResultError("invalid quality result")
        return cls(
            schema_version=SCHEMA_VERSION,
            status=status,  # type: ignore[arg-type]
            image_width=width,
            image_height=height,
            checks=checks,
            issues=issues,
            duration_ms=_int(d["duration_ms"], 0, 86_400_000),
        )


_RESULT_KEYS: Final[frozenset[str]] = frozenset(
    {"schema_version", "status", "image_width", "image_height", "checks", "issues", "duration_ms"}
)
_CHECK_KEYS: Final[frozenset[str]] = frozenset({"check", "outcome", "reason", "metrics"})
_ISSUE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "type",
        "status",
        "severity",
        "confidence",
        "explanation",
        "suggestion",
        "regions",
        "metrics",
    }
)


def _parse_check(data: object) -> QualityCheck:
    d = _obj(data, _CHECK_KEYS)
    outcome = _choice(d["outcome"], OUTCOMES)
    reason = d["reason"]
    if outcome == "not_applicable":
        reason = _choice(reason, NOT_APPLICABLE_REASONS)
    elif reason is not None:
        raise QualityResultError("invalid quality result")
    return QualityCheck(
        check=_choice(d["check"], frozenset(CHECKS)),
        outcome=outcome,  # type: ignore[arg-type]
        reason=reason,
        metrics=_metrics(d["metrics"]),
    )


def _parse_issue(data: object, width: int, height: int) -> QualityIssue:
    d = _obj(data, _ISSUE_KEYS)
    issue_type = _choice(d["type"], frozenset(ISSUE_TYPES))
    explanation = _choice(d["explanation"], frozenset(EXPLANATIONS))
    if EXPLANATIONS[explanation] != issue_type or d["suggestion"] != issue_type:
        raise QualityResultError("invalid quality result")
    return QualityIssue(
        type=issue_type,
        status=_choice(d["status"], STATUSES),  # type: ignore[arg-type]
        severity=_choice(d["severity"], frozenset(SEVERITIES)),  # type: ignore[arg-type]
        confidence=_float(d["confidence"], 0.0, 1.0),
        explanation=explanation,
        suggestion=issue_type,
        regions=tuple(_box(r, width, height) for r in _list(d["regions"], MAX_REGIONS)),
        metrics=_metrics(d["metrics"]),
    )


def _metrics(data: object) -> dict[str, float]:
    if not isinstance(data, dict) or len(data) > MAX_METRICS:
        raise QualityResultError("invalid quality result")
    out: dict[str, float] = {}
    for key, value in data.items():
        out[_key(key)] = _float(value, -_METRIC_LIMIT, _METRIC_LIMIT)
    return out


def _key(value: object) -> str:
    if type(value) is not str or not _KEY_RE.fullmatch(value):
        raise QualityResultError("invalid quality result")
    return value


def _obj(data: object, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != keys:
        raise QualityResultError("invalid quality result")
    return data


def _list(data: object, limit: int) -> list[Any]:
    if not isinstance(data, list) or len(data) > limit:
        raise QualityResultError("invalid quality result")
    return data


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise QualityResultError("invalid quality result")
    return value


def _float(value: object, low: float, high: float) -> float:
    if type(value) not in (int, float):
        raise QualityResultError("invalid quality result")
    number = float(value)  # type: ignore[arg-type]
    if not math.isfinite(number) or not low <= number <= high:
        raise QualityResultError("invalid quality result")
    return number


def _choice(value: object, allowed: frozenset[str]) -> str:
    if type(value) is not str or value not in allowed:
        raise QualityResultError("invalid quality result")
    return value


def _box(value: object, width: int, height: int) -> Box:
    if not isinstance(value, list) or len(value) != 4:
        raise QualityResultError("invalid quality result")
    x0, y0, x1, y1 = (_int(v, 0, MAX_COORD) for v in value)
    if not (x0 < x1 <= width and y0 < y1 <= height):
        raise QualityResultError("invalid quality result")
    return (x0, y0, x1, y1)
