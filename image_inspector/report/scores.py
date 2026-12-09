"""Quality and readability scores (ARCHITECTURE §9, FR-REP-01/02/05; PHASE_6.md §2).

Both scores are deterministic functions of the accepted Phase 3 and Phase 4 results,
bounded to 0-100 and non-increasing in every penalty. Each lists the factors that
lowered it, largest first. They are heuristic summaries, **not calibrated
probabilities or measured accuracy**; the report labels them as estimates.

Quality score = 100 - sum of issue penalties. An issue's penalty comes from its
severity, halved when it is only ``possible`` (PHASE_4.md §2.1: a possible issue is an
indication, not a finding). A detected blank image scores 0.

Readability score (only when text was detected) = 50 x mean OCR confidence
+ 30 x share of confident lines + 20 x (1 - unreadable share), minus half of the
penalty of every quality issue that affects reading text.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from image_inspector.ocr.result import OcrResult
    from image_inspector.quality.result import QualityIssue, QualityResult

SEVERITY_PENALTY: Final[dict[str, float]] = {
    "low": 5.0,
    "medium": 15.0,
    "high": 30.0,
    "critical": 60.0,
}
POSSIBLE_FACTOR: Final[float] = 0.5
BLANK_PENALTY: Final[float] = 100.0
# Quality issues that make text harder to read, and the share of their penalty that the
# readability score takes.
TEXT_ISSUES: Final[frozenset[str]] = frozenset(
    {
        "blur",
        "underexposed",
        "overexposed",
        "low_contrast",
        "low_resolution",
        "small_text",
        "glare",
        "text_cut_at_edge",
        "document_edge_cut",
        "jpeg_low_quality",
    }
)
TEXT_ISSUE_SHARE: Final[float] = 0.5
W_CONFIDENCE: Final[float] = 50.0
W_CONFIDENT_LINES: Final[float] = 30.0
W_READABLE: Final[float] = 20.0
MAX_FACTORS: Final[int] = 3
MIN_FACTOR_POINTS: Final[float] = 1.0


@dataclass(frozen=True, slots=True)
class Factor:
    """One reason a score is below 100. ``key`` is an issue type or a readability key
    (``ocr_confidence``, ``uncertain_lines``, ``unreadable``); ``points`` is how much it
    lowered the score; ``possible`` marks a factor from an uncertain quality issue."""

    key: str
    points: float
    possible: bool = False


@dataclass(frozen=True, slots=True)
class Score:
    value: int | None  # None: not computed (see ``missing``)
    factors: tuple[Factor, ...] = ()
    missing: str | None = None  # quality: disabled|failed; readability: no_text|no_ocr


def issue_penalty(issue: "QualityIssue") -> float:
    if issue.type == "blank_image" and issue.status == "detected":
        return BLANK_PENALTY
    base = SEVERITY_PENALTY[issue.severity]
    return base if issue.status == "detected" else base * POSSIBLE_FACTOR


def _clamp(value: float) -> int:
    return round(min(100.0, max(0.0, value)))


def _top(factors: list[Factor]) -> tuple[Factor, ...]:
    kept = [f for f in factors if f.points >= MIN_FACTOR_POINTS]
    # Stable: equal points keep their input order (the order of the result).
    return tuple(sorted(kept, key=lambda f: -f.points)[:MAX_FACTORS])


def quality_score(quality: "QualityResult | None") -> Score:
    if quality is None:
        return Score(None, missing="disabled")
    if quality.status != "ok":
        return Score(None, missing="failed")
    factors = [
        Factor(i.type, round(issue_penalty(i), 1), i.status == "possible") for i in quality.issues
    ]
    total = sum(f.points for f in factors)
    return Score(_clamp(100.0 - total), _top(factors))


def readability_score(ocr: "OcrResult | None", quality: "QualityResult | None") -> Score:
    if ocr is None:
        return Score(None, missing="no_ocr")
    if not ocr.text_detected or ocr.stats.line_count == 0:
        return Score(None, missing="no_text")
    lines = ocr.stats.line_count
    confidence = min(1.0, max(0.0, ocr.stats.mean_confidence))
    confident = sum(1 for line in ocr.lines if line.tier == "confident") / lines
    not_recognised = sum(1 for u in ocr.unreadable if u.reason == "not_recognised")
    unreadable = min(1.0, len(ocr.unreadable) / max(1, lines + not_recognised))
    factors = [
        Factor("ocr_confidence", round(W_CONFIDENCE * (1 - confidence), 1)),
        Factor("uncertain_lines", round(W_CONFIDENT_LINES * (1 - confident), 1)),
        Factor("unreadable", round(W_READABLE * unreadable, 1)),
    ]
    if quality is not None and quality.status == "ok":
        factors.extend(
            Factor(i.type, round(issue_penalty(i) * TEXT_ISSUE_SHARE, 1), i.status == "possible")
            for i in quality.issues
            if i.type in TEXT_ISSUES
        )
    total = sum(f.points for f in factors)
    return Score(_clamp(100.0 - total), _top(factors))
