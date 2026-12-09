"""Typed report data (PHASE_6.md §1): what the report says, independent of language and
of Telegram.

``build_report`` reads the accepted stage results (OCR, quality, classification) and
the image metadata **without modifying them** (all inputs are frozen dataclasses; the
report keeps references and derived copies only). It invents nothing: a stage that did
not run, or failed, is recorded as such, and text that OCR did not read confidently is
marked, never guessed.

The extracted text is built from each word's ``text_norm`` (Phase 3 rules N1-N5;
``text_raw`` is never used or changed). Presentation-only clean-up happens here, on
the copy: bidi embedding/override/isolate controls and the marks LRM, RLM and ALM are
removed so that recognised text cannot reorder the surrounding message (ARCHITECTURE
§6.3). Digits are normalised once more in the final rendering pass (TD-12).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from image_inspector.report.scores import Score, quality_score, readability_score

if TYPE_CHECKING:
    from image_inspector.classify.result import ClassificationResult
    from image_inspector.ocr.result import OcrLine, OcrResult
    from image_inspector.quality.result import QualityResult
    from image_inspector.workers.protocol import ImageMetadata

Detail = Literal["short", "full"]
TextStatus = Literal["found", "none", "disabled"]
Box = tuple[int, int, int, int]

# Presentation copy only: bidi controls and directional marks never reach the report.
_STRIP: Final[dict[int, None]] = dict.fromkeys(
    [0x200E, 0x200F, 0x061C, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)


def presentation(text: str) -> str:
    """The presentation copy of recognised text (see module docstring)."""
    return text.translate(_STRIP)


PartKind = Literal["word", "low", "unreadable"]


@dataclass(frozen=True, slots=True)
class Part:
    """A word (presentation copy of ``text_norm``), a low-confidence word, or a run of
    unreadable words (``text`` empty: nothing is guessed)."""

    text: str
    kind: PartKind


@dataclass(frozen=True, slots=True)
class TextLine:
    """One extracted line, in reading order."""

    block: int
    parts: tuple[Part, ...]
    uncertain: bool  # has a low-confidence or unreadable word
    unreadable: bool  # the whole line is unreadable


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One OCR line's two text versions exactly as the OCR stage produced them, for the
    verbatim sections of the TXT. Copies of immutable strings: nothing is cleaned,
    normalised or escaped here or later."""

    text_norm: str
    text_raw: str


@dataclass(frozen=True, slots=True)
class OcrSummary:
    lines: int
    words: int
    mean_confidence: float
    min_confidence: float
    low_confidence_lines: int
    unreadable_regions: int
    orientation_degrees: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class Report:
    detail: Detail
    list_uncertain: bool
    text_status: TextStatus
    quality_score: Score
    readability_score: Score
    ocr: OcrSummary | None
    text: tuple[TextLine, ...]
    unreadable_regions: tuple[Box, ...]  # image coordinates
    image_size: tuple[int, int]
    quality: "QualityResult | None"
    classification: "ClassificationResult | None"
    facts: tuple[str, ...]  # image facts, already worded by the caller
    source: tuple[SourceLine, ...] = ()  # verbatim text_norm/text_raw, in reading order


def _line(line: "OcrLine") -> TextLine:
    if line.tier == "unreadable":
        return TextLine(line.block, (Part("", "unreadable"),), True, True)
    parts: list[Part] = []
    uncertain = False
    for word in line.words:
        if word.tier == "unreadable":
            uncertain = True
            if not parts or parts[-1].kind != "unreadable":
                parts.append(Part("", "unreadable"))
            continue
        low = word.tier == "low"
        uncertain = uncertain or low
        parts.append(Part(presentation(word.text_norm), "low" if low else "word"))
    return TextLine(line.block, tuple(parts), uncertain, False)


def build_report(
    *,
    metadata: "ImageMetadata",
    ocr: "OcrResult | None",
    quality: "QualityResult | None",
    classification: "ClassificationResult | None",
    facts: list[str],
    detail: Detail = "short",
    list_uncertain: bool = True,
) -> Report:
    if ocr is None:
        status: TextStatus = "disabled"
    else:
        status = "found" if ocr.text_detected else "none"
    summary = None
    lines: tuple[TextLine, ...] = ()
    regions: tuple[Box, ...] = ()
    source: tuple[SourceLine, ...] = ()
    size = (metadata.width, metadata.height)
    if ocr is not None:
        s = ocr.stats
        summary = OcrSummary(
            lines=s.line_count,
            words=s.word_count,
            mean_confidence=s.mean_confidence,
            min_confidence=s.min_confidence,
            low_confidence_lines=s.low_confidence_lines,
            unreadable_regions=s.unreadable_regions,
            orientation_degrees=ocr.orientation_degrees,
            truncated=ocr.truncated,
        )
        lines = tuple(_line(line) for line in ocr.lines)
        source = tuple(SourceLine(line.text_norm, line.text_raw) for line in ocr.lines)
        regions = tuple(u.box for u in ocr.unreadable)
        size = (ocr.image_width, ocr.image_height)
    return Report(
        detail=detail,
        list_uncertain=list_uncertain,
        text_status=status,
        quality_score=quality_score(quality),
        readability_score=readability_score(ocr, quality),
        ocr=summary,
        text=lines,
        unreadable_regions=regions,
        image_size=size,
        quality=quality,
        classification=classification,
        facts=tuple(facts),
        source=source,
    )
