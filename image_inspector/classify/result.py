"""The classification result (schema version 1): JSON-serialisable and strictly validated.

Field reference: ``docs/phases/PHASE_5.md`` §3. Summary:

- ``label``: one of ``LABELS``; ``unknown`` when no class is clearly supported. The
  classifier never forces a label: a low top score or a close runner-up gives
  ``unknown`` (FR-CLS-05).
- ``confidence``: the top class score, a heuristic 0-1 strength of the rule evidence,
  **not a calibrated probability** and never proof or authorisation of anything.
- ``scores``: every class's rule score; ``alternatives``: up to two other classes whose
  score is close to the top one (FR-CLS-02); for ``unknown`` the best candidates.
- ``reasons``: keys of the Persian evidence texts (``bot/classify_fa.py``).
- ``features``: the measured numbers the rules used (numbers only).
- ``status: "failed"``: the classifier raised; the result then says nothing else and
  the OCR and quality results of the job are unaffected.

No image content, OCR text or file name is stored here: only keys and numbers. The
structure crosses the worker -> bot process boundary (``workers/protocol.py``).
"""

import math
from dataclasses import dataclass, field
from typing import Any, Final, Literal

SCHEMA_VERSION: Final[int] = 1
MAX_FEATURES: Final[int] = 32
MAX_REASONS: Final[int] = 8
MAX_ALTERNATIVES: Final[int] = 2
_FEATURE_LIMIT: Final[float] = 1e9

# The owner's Phase 5 categories (PHASE_5.md §1.1).
CLASSES: Final[tuple[str, ...]] = (
    "document",  # document / certificate
    "invoice_receipt",
    "screenshot",
    "poster",  # poster / advertisement
    "handwriting",
    "chart_table",
    "photo",  # natural photo
)
UNKNOWN: Final[str] = "unknown"  # other / unknown
LABELS: Final[tuple[str, ...]] = (*CLASSES, UNKNOWN)
MODES: Final[frozenset[str]] = frozenset({"rules"})
# Evidence keys (bot/classify_fa.py has a Persian sentence for each).
REASONS: Final[frozenset[str]] = frozenset(
    {
        "many_text_lines",
        "regular_text_lines",
        "document_keywords",
        "invoice_keywords",
        "amounts",
        "narrow_receipt_shape",
        "flat_ui_colours",
        "screen_shape",
        "large_headline",
        "few_short_lines",
        "colourful",
        "ruled_grid",
        "chart_axes",
        "colour_blocks",
        "irregular_ink_rows",
        "unrecognised_ink",
        "no_text",
        "natural_texture",
        "blank_image",
        "low_evidence",
        "close_candidates",
    }
)

Label = Literal[
    "document",
    "invoice_receipt",
    "screenshot",
    "poster",
    "handwriting",
    "chart_table",
    "photo",
    "unknown",
]


# Numeric layout/colour/text-count features (classify/features.py); never text.
FEATURE_NAMES: Final[frozenset[str]] = frozenset(
    {
        "aspect",
        "colour_share",
        "saturation",
        "flat_share",
        "palette",
        "edge_share",
        "ink_share",
        "ink_rows",
        "h_lines",
        "v_lines",
        "axes",
        "lines",
        "text_area",
        "ocr_confidence",
        "unrecognised",
        "unread_regions",
        "line_height_cv",
        "headline",
        "short_lines",
        "invoice_hits",
        "document_hits",
        "amounts",
    }
)


class ClassificationResultError(ValueError):
    """The structure is invalid. The message is fixed and contains no data."""


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    schema_version: int
    status: Literal["ok", "failed"]
    mode: str
    label: Label
    confidence: float
    scores: dict[str, float] = field(default_factory=dict)
    alternatives: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    features: dict[str, float] = field(default_factory=dict)
    duration_ms: int = 0

    @classmethod
    def failed(cls, duration_ms: int) -> "ClassificationResult":
        return cls(SCHEMA_VERSION, "failed", "rules", "unknown", 0.0, duration_ms=duration_ms)

    @property
    def decided(self) -> bool:
        return self.status == "ok" and self.label != UNKNOWN

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "mode": self.mode,
            "label": self.label,
            "confidence": self.confidence,
            "scores": dict(self.scores),
            "alternatives": list(self.alternatives),
            "reasons": list(self.reasons),
            "features": dict(self.features),
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_json(cls, data: object) -> "ClassificationResult":
        d = _obj(data, _KEYS)
        if type(d["schema_version"]) is not int or d["schema_version"] != SCHEMA_VERSION:
            raise ClassificationResultError("unsupported schema version")
        status = _choice(d["status"], frozenset({"ok", "failed"}))
        mode = _choice(d["mode"], MODES)
        label = _choice(d["label"], frozenset(LABELS))
        confidence = _float(d["confidence"], 0.0, 1.0)
        scores = _scores(d["scores"])
        alternatives = tuple(
            _choice(a, frozenset(CLASSES)) for a in _list(d["alternatives"], MAX_ALTERNATIVES)
        )
        reasons = tuple(_choice(r, REASONS) for r in _list(d["reasons"], MAX_REASONS))
        features = _features(d["features"])
        duration = d["duration_ms"]
        if type(duration) is not int or not 0 <= duration <= 86_400_000:
            raise ClassificationResultError("invalid classification result")
        if len(set(alternatives)) != len(alternatives) or label in alternatives:
            raise ClassificationResultError("invalid classification result")
        if len(set(reasons)) != len(reasons):
            raise ClassificationResultError("invalid classification result")
        if status == "failed":
            if label != UNKNOWN or confidence or scores or alternatives or reasons or features:
                raise ClassificationResultError("invalid classification result")
        else:
            if set(scores) != set(CLASSES):
                raise ClassificationResultError("invalid classification result")
            if label != UNKNOWN and not math.isclose(confidence, scores[label]):
                raise ClassificationResultError("invalid classification result")
        return cls(
            schema_version=SCHEMA_VERSION,
            status=status,  # type: ignore[arg-type]
            mode=mode,
            label=label,  # type: ignore[arg-type]
            confidence=confidence,
            scores=scores,
            alternatives=alternatives,
            reasons=reasons,
            features=features,
            duration_ms=duration,
        )


_KEYS: Final[frozenset[str]] = frozenset(
    {
        "schema_version",
        "status",
        "mode",
        "label",
        "confidence",
        "scores",
        "alternatives",
        "reasons",
        "features",
        "duration_ms",
    }
)


def _obj(data: object, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != keys:
        raise ClassificationResultError("invalid classification result")
    return data


def _list(data: object, limit: int) -> list[Any]:
    if not isinstance(data, list) or len(data) > limit:
        raise ClassificationResultError("invalid classification result")
    return data


def _choice(value: object, allowed: frozenset[str]) -> str:
    if type(value) is not str or value not in allowed:
        raise ClassificationResultError("invalid classification result")
    return value


def _float(value: object, low: float, high: float) -> float:
    if type(value) not in (int, float):
        raise ClassificationResultError("invalid classification result")
    number = float(value)  # type: ignore[arg-type]
    if not math.isfinite(number) or not low <= number <= high:
        raise ClassificationResultError("invalid classification result")
    return number


def _scores(data: object) -> dict[str, float]:
    if not isinstance(data, dict) or len(data) > len(CLASSES):
        raise ClassificationResultError("invalid classification result")
    return {_choice(k, frozenset(CLASSES)): _float(v, 0.0, 1.0) for k, v in data.items()}


def _features(data: object) -> dict[str, float]:
    if not isinstance(data, dict) or len(data) > MAX_FEATURES:
        raise ClassificationResultError("invalid classification result")
    out: dict[str, float] = {}
    for key, value in data.items():
        if type(key) is not str or key not in FEATURE_NAMES:
            raise ClassificationResultError("invalid classification result")
        out[key] = _float(value, -_FEATURE_LIMIT, _FEATURE_LIMIT)
    return out
