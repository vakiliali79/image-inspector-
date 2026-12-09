"""Build the :class:`OcrResult` from engine words: tiers, reading order, coordinates.

Reading order (ARCHITECTURE §6.2, FR-OCR-05/06):

- Lines and the words inside them keep the order given by the engine module: Tesseract's
  logical order, corrected for mixed lines whose order is evidently wrong
  (``engine.bidi_order``). **Nothing here reverses strings, words or characters.**
- Blocks are ordered by a recursive XY-cut that tries a vertical cut (columns) first and
  a horizontal cut (rows) second. Columns are read right-to-left when the page is
  Persian-dominant (``script.direction``: at least as many Arabic-script words as Latin
  words), otherwise left-to-right.
  Blocks that cannot be separated by either cut are ordered top-to-bottom.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from image_inspector.ocr.normalize import NormalizationConfig, normalize
from image_inspector.ocr.result import (
    MAX_LINES,
    MAX_TEXT_CHARS,
    MAX_TOTAL_CHARS,
    MAX_UNREADABLE,
    MAX_WORDS_PER_LINE,
    SCHEMA_VERSION,
    Box,
    OcrBlock,
    OcrLine,
    OcrResult,
    OcrStats,
    OcrWord,
    Tier,
    UnreadableRegion,
)
from image_inspector.ocr.script import Direction, classify, direction


@dataclass(frozen=True, slots=True)
class EngineWord:
    """A word as the engine produced it, in the recognised image's coordinates."""

    text: str
    confidence: float  # 0-1
    box: Box
    disputed: bool = False  # two readings disagree (engine.mark_disputed)


@dataclass(frozen=True, slots=True)
class EngineLine:
    words: tuple[EngineWord, ...]


@dataclass(frozen=True, slots=True)
class EngineBlock:
    lines: tuple[EngineLine, ...]


@dataclass(frozen=True, slots=True)
class Tiers:
    confident: float = 0.85
    unreadable: float = 0.60

    def tier(self, confidence: float) -> Tier:
        if confidence >= self.confident:
            return "confident"
        if confidence >= self.unreadable:
            return "low"
        return "unreadable"


@dataclass(frozen=True, slots=True)
class ResultMeta:
    engine_version: str
    languages: str
    image_width: int
    image_height: int
    orientation_degrees: int
    orientation_source: str
    scale: float
    duration_ms: int
    skew_degrees: float = 0.0
    layout: str = "engine"


BoxMapper = Callable[[Box], Box]


def _union(boxes: Sequence[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _readable(text: str) -> bool:
    return bool(text.strip()) and not any(ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 for c in text)


def order_blocks(boxes: Sequence[Box], rtl: bool) -> list[int]:
    """Reading order of block boxes: recursive XY-cut, columns first."""

    def cut(indices: list[int], axis: int) -> list[list[int]]:
        lo, hi = (0, 2) if axis == 0 else (1, 3)
        groups: list[list[int]] = []
        end = None
        for i in sorted(indices, key=lambda k: boxes[k][lo]):
            if end is None or boxes[i][lo] >= end:
                groups.append([i])
                end = boxes[i][hi]
            else:
                groups[-1].append(i)
                end = max(end, boxes[i][hi])
        return groups

    def order(indices: list[int]) -> list[int]:
        if len(indices) <= 1:
            return indices
        columns = cut(indices, 0)
        if len(columns) > 1:
            if rtl:
                columns.reverse()
            return [i for col in columns for i in order(col)]
        rows = cut(indices, 1)
        if len(rows) > 1:
            return [i for row in rows for i in order(row)]
        return sorted(indices, key=lambda k: (boxes[k][1], -boxes[k][2] if rtl else boxes[k][0]))

    return order(list(range(len(boxes))))


def build_result(
    blocks: Sequence[EngineBlock],
    meta: ResultMeta,
    to_image: BoxMapper,
    tiers: Tiers,
    norm: NormalizationConfig,
    not_recognised: Sequence[Box] = (),
) -> OcrResult:
    """Assemble the result. ``to_image`` maps recognised-image boxes to image coordinates.

    ``not_recognised`` are regions (recognised-image coordinates) that contain ink but
    no recognised word; they are reported as unreadable regions with confidence 0.
    """
    blocks = [b for b in blocks if any(line.words for line in b.lines)]
    all_text = " ".join(w.text for b in blocks for line in b.lines for w in line.words)
    rtl_page = direction(all_text) == "rtl"
    block_boxes = [_union([w.box for line in b.lines for w in line.words]) for b in blocks]

    lines: list[OcrLine] = []
    out_blocks: list[OcrBlock] = []
    unreadable: list[UnreadableRegion] = []
    total_chars = 0
    truncated = False
    for block_pos in order_blocks(block_boxes, rtl_page):
        block_line_indices: list[int] = []
        block_texts: list[str] = []
        for engine_line in blocks[block_pos].lines:
            if len(lines) >= MAX_LINES:
                truncated = True
                break
            words: list[OcrWord] = []
            raw_parts: list[str] = []
            for w in engine_line.words:
                box = to_image(w.box)
                if not _readable(w.text):
                    if len(unreadable) < MAX_UNREADABLE:
                        unreadable.append(
                            UnreadableRegion(box, round(w.confidence, 4), "empty_recognition")
                        )
                    else:
                        truncated = True
                    continue
                if (
                    len(words) >= MAX_WORDS_PER_LINE
                    or len(w.text) > MAX_TEXT_CHARS
                    or (sum(len(p) + 1 for p in raw_parts) + len(w.text) > MAX_TEXT_CHARS)
                ):
                    truncated = True
                    continue
                text_norm, _ = normalize(w.text, norm)
                conf = round(min(1.0, max(0.0, w.confidence)), 4)
                tier = tiers.tier(conf)
                if w.disputed and tier == "confident":
                    tier = "low"  # never present a disputed reading as certain
                words.append(OcrWord(w.text, text_norm, conf, tier, box, w.disputed))
                raw_parts.append(w.text)
            if not words:
                continue
            text_raw = " ".join(raw_parts)
            if total_chars + len(text_raw) > MAX_TOTAL_CHARS:
                truncated = True
                break
            total_chars += len(text_raw)
            weights = [max(1, len(w.text_raw)) for w in words]
            conf = round(
                sum(w.confidence * n for w, n in zip(words, weights, strict=True)) / sum(weights), 4
            )
            text_norm, rules = normalize(text_raw, norm)
            tier = tiers.tier(conf)
            if tier == "confident" and any(w.disputed for w in words):
                tier = "low"  # a line holding a disputed reading is not presented as certain
            line = OcrLine(
                index=len(lines),
                block=len(out_blocks),
                text_raw=text_raw,
                text_norm=text_norm,
                applied_rules=rules,
                confidence=conf,
                min_confidence=min(w.confidence for w in words),
                tier=tier,
                script=classify(text_raw),
                direction=direction(text_raw),
                box=_union([w.box for w in words]),
                words=tuple(words),
            )
            if len(unreadable) < MAX_UNREADABLE:
                if tier == "unreadable":
                    unreadable.append(UnreadableRegion(line.box, conf, "low_confidence"))
                else:
                    unreadable.extend(
                        UnreadableRegion(w.box, w.confidence, "low_confidence")
                        for w in words
                        if w.tier == "unreadable"
                    )
                    del unreadable[MAX_UNREADABLE:]
            lines.append(line)
            block_line_indices.append(line.index)
            block_texts.append(text_raw)
        if block_line_indices:
            block_dir: Direction = direction(" ".join(block_texts))
            out_blocks.append(
                OcrBlock(
                    index=len(out_blocks),
                    direction=block_dir,
                    box=_union([lines[i].box for i in block_line_indices]),
                    lines=tuple(block_line_indices),
                )
            )
        if truncated and len(lines) >= MAX_LINES:
            break

    for band in not_recognised:
        if len(unreadable) >= MAX_UNREADABLE:
            truncated = True
            break
        mapped = to_image(band)
        if mapped[2] > mapped[0] and mapped[3] > mapped[1]:
            unreadable.append(UnreadableRegion(mapped, 0.0, "not_recognised"))

    weights = [max(1, len(line.text_raw)) for line in lines]
    mean = (
        round(
            sum(line.confidence * n for line, n in zip(lines, weights, strict=True)) / sum(weights),
            4,
        )
        if lines
        else 0.0
    )
    stats = OcrStats(
        line_count=len(lines),
        word_count=sum(len(line.words) for line in lines),
        mean_confidence=mean,
        min_confidence=min((line.confidence for line in lines), default=0.0),
        low_confidence_lines=sum(1 for line in lines if line.tier == "low"),
        unreadable_lines=sum(1 for line in lines if line.tier == "unreadable"),
        unreadable_regions=len(unreadable),
    )
    return OcrResult(
        schema_version=SCHEMA_VERSION,
        engine="tesseract",
        engine_version=meta.engine_version,
        languages=meta.languages,
        image_width=meta.image_width,
        image_height=meta.image_height,
        orientation_degrees=meta.orientation_degrees,
        orientation_source=meta.orientation_source,  # type: ignore[arg-type]
        scale=round(meta.scale, 4),
        skew_degrees=round(meta.skew_degrees, 2),
        layout=meta.layout,  # type: ignore[arg-type]
        text_detected=bool(lines),
        dominant_direction="rtl" if rtl_page else "ltr",
        truncated=truncated,
        lines=tuple(lines),
        blocks=tuple(out_blocks),
        unreadable=tuple(unreadable),
        stats=stats,
        duration_ms=meta.duration_ms,
    )
