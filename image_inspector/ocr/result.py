"""The OCR result structure (schema version 1): stable, documented, JSON-serialisable.

Later phases (quality analysis, classification, report) consume this structure. The full
field reference is in ``docs/phases/PHASE_3.md`` §4. Summary:

- Coordinates are integer pixels ``[x0, y0, x1, y1]`` (axis-aligned rectangles, x1/y1
  exclusive) in the frame of the decoded, EXIF-corrected image, i.e. the image as the
  user sees it, *before* the OCR orientation correction and scaling. Tesseract reports
  axis-aligned boxes; for 90-degree rotations they stay axis-aligned.
- ``lines`` are in reading order (blocks ordered by column, right-to-left on a
  Persian-dominant page; lines top-to-bottom; words in logical order: the engine's
  order, rebuilt from word positions only on a mixed line whose order is evidently
  wrong, see ``engine.bidi_order``).
- ``text_raw`` is the engine's recognised words, unmodified, joined by one space in
  that order; characters inside a word are never changed or reordered. ``text_norm``
  is derived from it by the rules in ``normalize.py``.
- Confidence is the engine's value scaled to 0-1. It is **not** accuracy.
- Tiers (configurable thresholds, ARCHITECTURE §6.5): ``confident`` >= high,
  ``low`` >= unreadable, otherwise ``unreadable``. An unreadable line or word must not be
  shown as fact; unreadable lines are also listed in ``unreadable`` with their box.

``from_json`` validates everything strictly (types, ranges, lengths, allowed values),
because the structure crosses the worker -> bot process boundary (protocol.py).
"""

from dataclasses import dataclass
from typing import Any, Final, Literal

from image_inspector.ocr.normalize import ALL_RULES
from image_inspector.ocr.script import Direction, Script

SCHEMA_VERSION: Final[int] = 1
MAX_LINES: Final[int] = 400
MAX_WORDS_PER_LINE: Final[int] = 150
MAX_TEXT_CHARS: Final[int] = 1_000  # per line or word
MAX_TOTAL_CHARS: Final[int] = 20_000  # sum of text_raw over all lines
MAX_UNREADABLE: Final[int] = 400
MAX_COORD: Final[int] = 1_000_000

Tier = Literal["confident", "low", "unreadable"]
TIERS: Final[frozenset[str]] = frozenset({"confident", "low", "unreadable"})
SCRIPTS: Final[frozenset[str]] = frozenset({"persian", "latin", "mixed", "digits", "other", "none"})
DIRECTIONS: Final[frozenset[str]] = frozenset({"rtl", "ltr"})
ORIENTATION_SOURCES: Final[frozenset[str]] = frozenset({"osd", "osd_rotated", "none", "disabled"})
# "lines": own line segmentation (segment.py) + one recognition per line (primary path);
# "engine": Tesseract's page layout (fallback when segmentation finds no usable lines).
LAYOUT_SOURCES: Final[frozenset[str]] = frozenset({"lines", "engine"})
MAX_SKEW_DEGREES: Final[float] = 45.0
UNREADABLE_REASONS: Final[frozenset[str]] = frozenset(
    {"low_confidence", "empty_recognition", "not_recognised"}
)

Box = tuple[int, int, int, int]


class OcrResultError(ValueError):
    """The structure is invalid. The message is fixed and contains no data."""


@dataclass(frozen=True, slots=True)
class OcrWord:
    text_raw: str
    text_norm: str
    confidence: float
    tier: Tier
    box: Box
    # Two readings at different scales disagree on this word (only words with digits
    # are checked). A disputed word's tier is at most "low", and so is its line's.
    disputed: bool = False


@dataclass(frozen=True, slots=True)
class OcrLine:
    index: int  # position in reading order
    block: int  # index into OcrResult.blocks
    text_raw: str
    text_norm: str
    applied_rules: tuple[str, ...]
    confidence: float  # character-weighted mean of the word confidences
    min_confidence: float
    tier: Tier
    script: Script
    direction: Direction
    box: Box
    words: tuple[OcrWord, ...]


@dataclass(frozen=True, slots=True)
class OcrBlock:
    index: int
    direction: Direction
    box: Box
    lines: tuple[int, ...]  # line indices, in reading order


@dataclass(frozen=True, slots=True)
class UnreadableRegion:
    box: Box
    confidence: float
    reason: Literal["low_confidence", "empty_recognition", "not_recognised"]


@dataclass(frozen=True, slots=True)
class OcrStats:
    line_count: int
    word_count: int
    mean_confidence: float  # character-weighted over all lines; 0 when no text
    min_confidence: float  # lowest line confidence; 0 when no text
    low_confidence_lines: int
    unreadable_lines: int
    unreadable_regions: int


@dataclass(frozen=True, slots=True)
class OcrResult:
    schema_version: int
    engine: str
    engine_version: str
    languages: str
    image_width: int
    image_height: int
    orientation_degrees: int  # counter-clockwise rotation applied before recognition
    orientation_source: Literal["osd", "osd_rotated", "none", "disabled"]
    scale: float  # resize factor applied before recognition (median over lines)
    skew_degrees: float  # deskew rotation applied (counter-clockwise), 0 if none
    layout: Literal["lines", "engine"]
    text_detected: bool
    dominant_direction: Direction
    truncated: bool  # output limits were reached; some text was dropped
    lines: tuple[OcrLine, ...]
    blocks: tuple[OcrBlock, ...]
    unreadable: tuple[UnreadableRegion, ...]
    stats: OcrStats
    duration_ms: int

    # ------------------------------------------------------------------ JSON

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "engine": self.engine,
            "engine_version": self.engine_version,
            "languages": self.languages,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "orientation_degrees": self.orientation_degrees,
            "orientation_source": self.orientation_source,
            "scale": self.scale,
            "skew_degrees": self.skew_degrees,
            "layout": self.layout,
            "text_detected": self.text_detected,
            "dominant_direction": self.dominant_direction,
            "truncated": self.truncated,
            "lines": [_line_json(line) for line in self.lines],
            "blocks": [
                {
                    "index": b.index,
                    "direction": b.direction,
                    "box": list(b.box),
                    "lines": list(b.lines),
                }
                for b in self.blocks
            ],
            "unreadable": [
                {"box": list(u.box), "confidence": u.confidence, "reason": u.reason}
                for u in self.unreadable
            ],
            "stats": {
                "line_count": self.stats.line_count,
                "word_count": self.stats.word_count,
                "mean_confidence": self.stats.mean_confidence,
                "min_confidence": self.stats.min_confidence,
                "low_confidence_lines": self.stats.low_confidence_lines,
                "unreadable_lines": self.stats.unreadable_lines,
                "unreadable_regions": self.stats.unreadable_regions,
            },
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_json(cls, data: object) -> "OcrResult":
        d = _obj(data, _RESULT_KEYS)
        if d["schema_version"] != SCHEMA_VERSION or type(d["schema_version"]) is not int:
            raise OcrResultError("unsupported schema version")
        width = _int(d["image_width"], 1, MAX_COORD)
        height = _int(d["image_height"], 1, MAX_COORD)
        lines = _list(d["lines"], MAX_LINES)
        parsed_lines = tuple(_parse_line(item, i, width, height) for i, item in enumerate(lines))
        if sum(len(line.text_raw) for line in parsed_lines) > MAX_TOTAL_CHARS:
            raise OcrResultError("too much text")
        blocks = tuple(
            _parse_block(item, i, width, height, len(parsed_lines))
            for i, item in enumerate(_list(d["blocks"], MAX_LINES))
        )
        for line in parsed_lines:
            if line.block >= len(blocks):
                raise OcrResultError("invalid block reference")
        stats = _obj(d["stats"], _STATS_KEYS)
        return cls(
            schema_version=SCHEMA_VERSION,
            engine=_choice(d["engine"], frozenset({"tesseract"})),
            engine_version=_text(d["engine_version"], 32, ascii_only=True),
            languages=_text(d["languages"], 32, ascii_only=True),
            image_width=width,
            image_height=height,
            orientation_degrees=_choice_int(d["orientation_degrees"], (0, 90, 180, 270)),
            orientation_source=_choice(d["orientation_source"], ORIENTATION_SOURCES),  # type: ignore[arg-type]
            scale=_float(d["scale"], 0.01, 100.0),
            skew_degrees=_float(d["skew_degrees"], -MAX_SKEW_DEGREES, MAX_SKEW_DEGREES),
            layout=_choice(d["layout"], LAYOUT_SOURCES),  # type: ignore[arg-type]
            text_detected=_bool(d["text_detected"]),
            dominant_direction=_choice(d["dominant_direction"], DIRECTIONS),  # type: ignore[arg-type]
            truncated=_bool(d["truncated"]),
            lines=parsed_lines,
            blocks=blocks,
            unreadable=tuple(
                _parse_unreadable(item, width, height)
                for item in _list(d["unreadable"], MAX_UNREADABLE)
            ),
            stats=OcrStats(
                line_count=_int(stats["line_count"], 0, MAX_LINES),
                word_count=_int(stats["word_count"], 0, MAX_LINES * MAX_WORDS_PER_LINE),
                mean_confidence=_float(stats["mean_confidence"], 0.0, 1.0),
                min_confidence=_float(stats["min_confidence"], 0.0, 1.0),
                low_confidence_lines=_int(stats["low_confidence_lines"], 0, MAX_LINES),
                unreadable_lines=_int(stats["unreadable_lines"], 0, MAX_LINES),
                unreadable_regions=_int(stats["unreadable_regions"], 0, MAX_UNREADABLE),
            ),
            duration_ms=_int(d["duration_ms"], 0, 3_600_000),
        )


_RESULT_KEYS: Final[frozenset[str]] = frozenset(OcrResult.__dataclass_fields__)
_STATS_KEYS: Final[frozenset[str]] = frozenset(OcrStats.__dataclass_fields__)
_LINE_KEYS: Final[frozenset[str]] = frozenset(OcrLine.__dataclass_fields__)
_WORD_KEYS: Final[frozenset[str]] = frozenset(OcrWord.__dataclass_fields__)
_BLOCK_KEYS: Final[frozenset[str]] = frozenset(OcrBlock.__dataclass_fields__)
_UNREADABLE_KEYS: Final[frozenset[str]] = frozenset(UnreadableRegion.__dataclass_fields__)


def _line_json(line: OcrLine) -> dict[str, Any]:
    return {
        "index": line.index,
        "block": line.block,
        "text_raw": line.text_raw,
        "text_norm": line.text_norm,
        "applied_rules": list(line.applied_rules),
        "confidence": line.confidence,
        "min_confidence": line.min_confidence,
        "tier": line.tier,
        "script": line.script,
        "direction": line.direction,
        "box": list(line.box),
        "words": [
            {
                "text_raw": w.text_raw,
                "text_norm": w.text_norm,
                "confidence": w.confidence,
                "tier": w.tier,
                "box": list(w.box),
                "disputed": w.disputed,
            }
            for w in line.words
        ],
    }


# ------------------------------------------------------------------ validation helpers


def _obj(data: object, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != keys:
        raise OcrResultError("invalid ocr result")
    return data


def _list(data: object, limit: int) -> list[Any]:
    if not isinstance(data, list) or len(data) > limit:
        raise OcrResultError("invalid ocr result")
    return data


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise OcrResultError("invalid ocr result")
    return value


def _float(value: object, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:  # type: ignore[operator]
        raise OcrResultError("invalid ocr result")
    return float(value)  # type: ignore[arg-type]


def _bool(value: object) -> bool:
    if type(value) is not bool:
        raise OcrResultError("invalid ocr result")
    return value


def _choice(value: object, allowed: frozenset[str]) -> str:
    if type(value) is not str or value not in allowed:
        raise OcrResultError("invalid ocr result")
    return value


def _choice_int(value: object, allowed: tuple[int, ...]) -> int:
    if type(value) is not int or value not in allowed:
        raise OcrResultError("invalid ocr result")
    return value


def _text(value: object, limit: int, *, ascii_only: bool = False) -> str:
    if type(value) is not str or len(value) > limit:
        raise OcrResultError("invalid ocr result")
    # No C0/C1 control characters (tab and newline included): text is one line.
    if any(ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 for c in value):
        raise OcrResultError("invalid ocr result")
    if ascii_only and not value.isascii():
        raise OcrResultError("invalid ocr result")
    return value


def _box(value: object, width: int, height: int) -> Box:
    if not isinstance(value, list) or len(value) != 4:
        raise OcrResultError("invalid ocr result")
    x0, y0, x1, y1 = (_int(v, 0, MAX_COORD) for v in value)
    if not (x0 <= x1 <= width and y0 <= y1 <= height):
        raise OcrResultError("invalid ocr result")
    return (x0, y0, x1, y1)


def _parse_word(data: object, width: int, height: int) -> OcrWord:
    d = _obj(data, _WORD_KEYS)
    if d["disputed"] is True and d["tier"] == "confident":
        raise OcrResultError("invalid ocr result")  # a disputed word is never confident
    return OcrWord(
        text_raw=_text(d["text_raw"], MAX_TEXT_CHARS),
        text_norm=_text(d["text_norm"], MAX_TEXT_CHARS),
        confidence=_float(d["confidence"], 0.0, 1.0),
        tier=_choice(d["tier"], TIERS),  # type: ignore[arg-type]
        box=_box(d["box"], width, height),
        disputed=_bool(d["disputed"]),
    )


def _parse_line(data: object, position: int, width: int, height: int) -> OcrLine:
    d = _obj(data, _LINE_KEYS)
    rules = _list(d["applied_rules"], len(ALL_RULES))
    if any(type(r) is not str or r not in ALL_RULES for r in rules) or len(set(rules)) != len(
        rules
    ):
        raise OcrResultError("invalid ocr result")
    line = OcrLine(
        index=_int(d["index"], position, position),
        block=_int(d["block"], 0, MAX_LINES),
        text_raw=_text(d["text_raw"], MAX_TEXT_CHARS),
        text_norm=_text(d["text_norm"], MAX_TEXT_CHARS),
        applied_rules=tuple(rules),
        confidence=_float(d["confidence"], 0.0, 1.0),
        min_confidence=_float(d["min_confidence"], 0.0, 1.0),
        tier=_choice(d["tier"], TIERS),  # type: ignore[arg-type]
        script=_choice(d["script"], SCRIPTS),  # type: ignore[arg-type]
        direction=_choice(d["direction"], DIRECTIONS),  # type: ignore[arg-type]
        box=_box(d["box"], width, height),
        words=tuple(_parse_word(w, width, height) for w in _list(d["words"], MAX_WORDS_PER_LINE)),
    )
    if line.tier == "confident" and any(w.disputed for w in line.words):
        raise OcrResultError("invalid ocr result")  # nor is a line holding a disputed word
    return line


def _parse_block(data: object, position: int, width: int, height: int, n_lines: int) -> OcrBlock:
    d = _obj(data, _BLOCK_KEYS)
    lines = _list(d["lines"], MAX_LINES)
    return OcrBlock(
        index=_int(d["index"], position, position),
        direction=_choice(d["direction"], DIRECTIONS),  # type: ignore[arg-type]
        box=_box(d["box"], width, height),
        lines=tuple(_int(i, 0, max(0, n_lines - 1)) for i in lines),
    )


def _parse_unreadable(data: object, width: int, height: int) -> UnreadableRegion:
    d = _obj(data, _UNREADABLE_KEYS)
    return UnreadableRegion(
        box=_box(d["box"], width, height),
        confidence=_float(d["confidence"], 0.0, 1.0),
        reason=_choice(d["reason"], UNREADABLE_REASONS),  # type: ignore[arg-type]
    )
