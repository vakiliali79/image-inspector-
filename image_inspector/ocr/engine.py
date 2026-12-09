"""Tesseract OCR engine: orientation, adaptive scaling, two-pass recognition, layout.

Selected by the Phase 3 benchmark (docs/phases/PHASE_3.md §3). Processing steps:

1. Grayscale; downscale so the long side is at most ``max_side`` (FR-IN-08).
2. Orientation (FR-OCR-13): Tesseract OSD. OSD does not decide for Persian pages turned
   by 90/270 degrees (it returns no result), so when OSD has no confident answer the
   image is turned by 90 degrees and OSD asked again. Without a confident answer the
   image is used as it is (``orientation_source = "none"``).
3. Lines (primary path, ``segment.py``): deskew, split into blocks (XY-cut) and text
   lines (row projection). Each line is cropped, scaled so that it is
   ``target_line_height`` pixels tall (within ``[min_scale, max_scale]``) and recognised
   on its own (Tesseract PSM 7, single line). Measured in Phase 3: Tesseract's own page
   layout splits, drops or merges Persian lines erratically depending on the scale; per
   line recognition on our segmentation is stable. A line that yields no word is
   reported as a ``not_recognised`` region.
   Fallback (``layout = "engine"``), when segmentation finds no line or no line yields a
   word: Tesseract's page layout (PSM 3) on the whole image, scaled by the median
   line height from its layout analysis, with the checks of step 5.
4. Recognition with ``fas+eng`` (primary). Combination strategy (b) of ARCHITECTURE
   §6.1, chosen by measurement: the image is also recognised with ``fas`` alone
   (secondary). A primary word below ``swap_below`` confidence is replaced by the
   secondary word(s) covering at least half of its area when their mean confidence is at
   least ``swap_margin`` higher. This corrects short Persian words and Persian digits
   that the multi-language model mis-assigns to English.
5. Fallback checks (``ink.py``): ink bands not covered by any word, lines much taller
   than the median (two lines merged) and lines split into pieces side by side. If any
   are found, recognition is retried
   at other scales (at most ``retry_scales``) and the attempt with the fewest anomalies
   is kept. Remaining uncovered bands become ``not_recognised`` unreadable regions, so
   text the engine missed is reported instead of silently dropped.
6. Layout and result assembly (``layout.py``); boxes mapped back to image coordinates.

Engine output is used as-is: no dictionary, no spell checking, no reordering of
characters. The engine runs in the worker process (no helper subprocess).
"""

import ctypes
import math
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Final

from image_inspector.errors import OcrUnavailableError
from image_inspector.ocr.ink import uncovered_bands
from image_inspector.ocr.layout import (
    EngineBlock,
    EngineLine,
    EngineWord,
    ResultMeta,
    Tiers,
    build_result,
)
from image_inspector.ocr.normalize import NormalizationConfig, normalize
from image_inspector.ocr.result import Box, OcrResult
from image_inspector.ocr.script import direction, letter_counts
from image_inspector.ocr.segment import segment
from image_inspector.ocr.tesseract_capi import PageSegMode, TesseractApi, TesseractLibrary, Word

if TYPE_CHECKING:
    from PIL import Image

PRIMARY_LANGUAGES: Final[str] = "fas+eng"
SECONDARY_LANGUAGES: Final[str] = "fas"
# Model files the engine needs (tessdata 4.1.0, see models/MANIFEST.json).
MODEL_FILES: Final[tuple[str, ...]] = ("fas.traineddata", "eng.traineddata", "osd.traineddata")
_L_SEVERITY_NONE: Final[int] = 6


@dataclass(frozen=True, slots=True)
class OcrConfig:
    tesseract_lib: Path
    tessdata_dir: Path
    max_side: int = 2560
    target_line_height: int = 48
    min_scale: float = 0.5
    max_scale: float = 3.0
    max_work_pixels: int = 16_000_000
    orientation: bool = True
    osd_min_confidence: float = 1.5
    combine: bool = True
    swap_below: float = 0.80
    swap_margin: float = 0.05
    check_missed_text: bool = True
    # Relative to the initial scale, tried in order until an attempt has no anomaly.
    retry_scales: tuple[float, ...] = (0.9, 1.15, 0.8, 1.3)
    # Per-line re-reads (lines path) relative to the line's scale, in order.
    line_retry_factors: tuple[float, ...] = (0.8, 1.2)
    # No per-line re-reads once the lines path has run this long (bounds large pages
    # well inside JOB_TIMEOUT_SECONDS; lines after it keep their first reading).
    line_retry_budget_seconds: float = 8.0
    # Words with digits must agree between two readings at different scales, or they
    # are marked disputed (tier capped at "low"). Measured: "۱۵" read as "۵" with
    # confidence 0.90 at one scale; a confident wrong number is the worst error.
    verify_digits: bool = True
    verify_factor: float = 0.85
    merged_line_factor: float = 1.7
    tiers: Tiers = field(default_factory=Tiers)
    normalization: NormalizationConfig = field(default_factory=NormalizationConfig)


def _silence_leptonica(lib_path: Path) -> None:
    """Leptonica prints diagnostics to stderr; they must not reach the logs."""
    for candidate in sorted(lib_path.parent.glob("libleptonica.so*")):
        try:
            lept = ctypes.CDLL(str(candidate))
            lept.setMsgSeverity.argtypes = [ctypes.c_int]
            lept.setMsgSeverity(_L_SEVERITY_NONE)
            return
        except (OSError, AttributeError):
            continue


def _overlap_fraction(inner: Box, outer: Box) -> float:
    """Fraction of ``inner``'s area covered by ``outer``."""
    ix = max(0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
    iy = max(0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    area = (inner[2] - inner[0]) * (inner[3] - inner[1])
    return ix * iy / area if area > 0 else 0.0


def combine_words(
    primary: Sequence[Word],
    secondary: Sequence[Word],
    swap_below: float,
    swap_margin: float,
    *,
    persian_line: bool = False,
) -> list[Word]:
    """Strategy (b): replace uncertain primary words by confident secondary readings.

    Confidences are Tesseract's 0-100 values; ``swap_below``/``swap_margin`` are 0-1.
    Replacement words keep the secondary engine's own (logical) order and take over the
    primary word's line/block start flags.

    ``persian_line`` (per-line recognition, Persian-dominant line): a Latin primary word
    is also replaced when the Persian-only reading is Arabic-script and at least as
    confident. The multi-language model reads some Persian words as short English
    "words" with high confidence (measured: رمز read as "joy" at 89 while the Persian
    model reads رمز at 93); genuine Latin words (names, codes) get low confidence from
    the Persian-only model and are kept.
    """
    out: list[Word] = []
    for word in primary:
        latin = persian_line and _is_latin_word(word.text)
        if word.confidence < swap_below * 100 or latin:
            cover = [s for s in secondary if _overlap_fraction(s.box, word.box) >= 0.5]
            if cover:
                mean = sum(s.confidence for s in cover) / len(cover)
                margin = 0.0 if latin else swap_margin * 100
                arabic_cover = all(
                    letter_counts(s.text)[0] > 0 and letter_counts(s.text)[1] == 0 for s in cover
                )
                if mean >= word.confidence + margin and (arabic_cover or not latin):
                    for k, s in enumerate(cover):
                        out.append(
                            Word(
                                s.text,
                                s.confidence,
                                s.box,
                                word.line_start and k == 0,
                                word.block_start and k == 0,
                                s.language,
                            )
                        )
                    continue
        out.append(word)
    return out


def _covered_width(spans: Sequence[tuple[int, int]], left: int, right: int) -> int:
    total, end = 0, left
    for a, b in sorted(spans):
        a, b = max(a, end), min(b, right)
        if b > a:
            total += b - a
            end = b
    return total


def _ltr_word(text: str) -> bool:
    """Latin words and numbers keep left-to-right order inside a right-to-left line."""
    arabic, latin, _ = letter_counts(text)
    if arabic:
        return False
    return latin > 0 or any(ch.isdigit() for ch in text)


def bidi_order(words: Sequence[EngineWord]) -> list[EngineWord]:
    """Logical (reading) order of one line's words from their positions.

    Tesseract's single-line mode sometimes returns the words of a mixed Persian/English
    line in the wrong order (measured: "سرعت اینترنت 100 Mbps است" returned as
    "است Mbps 100 سرعت اینترنت"). Word boxes are reliable, so the order is rebuilt
    with a word-level version of the Unicode bidi rules: a Persian-dominant line reads
    right to left, and a run of consecutive Latin/number words inside it reads left to
    right; an English-dominant line is the mirror image. Characters inside a word are
    never reordered.

    The engine's order is kept unless it is evidently wrong, because the reconstruction
    is not exact: word boxes are occasionally wrong (measured: one Persian word's box
    spanning its two neighbours), and numbers are ambiguous (the rendered positions of
    "IR 742" and of "100 Mbps", where the number follows Persian text, look alike).
    Evidently wrong means: a mixed line (Arabic-script words with Latin or number
    words) whose Arabic-script words are not in right-to-left position order.
    """
    if len(words) < 2:
        return list(words)
    arabic_words = [w for w in words if letter_counts(w.text)[0] > 0]
    ltr_words = [w for w in words if _ltr_word(w.text)]
    if not arabic_words or not ltr_words:
        return list(words)
    centres = [(w.box[0] + w.box[2]) / 2 for w in arabic_words]
    tolerance = 0.25 * max(1, max(w.box[3] - w.box[1] for w in words))
    if all(a + tolerance >= b for a, b in pairwise(centres)):
        return list(words)
    # Direction by word count: a Persian sentence may contain more Latin letters than
    # Persian ones ("فایل report.pdf را دانلود کنید").
    rtl = len(arabic_words) >= len([w for w in ltr_words if letter_counts(w.text)[1] > 0])
    visual = sorted(words, key=lambda w: (w.box[0] + w.box[2]) / 2, reverse=rtl)
    out: list[EngineWord] = []
    run: list[EngineWord] = []
    for word in visual:
        embedded = _ltr_word(word.text) if rtl else letter_counts(word.text)[0] > 0
        if embedded:
            run.append(word)
            continue
        out.extend(reversed(run))
        run = []
        out.append(word)
    out.extend(reversed(run))
    return out


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _digits_key(text: str) -> str:
    return normalize(text, NormalizationConfig(False, False, False, True))[0].strip()


def mark_disputed(
    words: Sequence[EngineWord], others: Sequence[Sequence[EngineWord]]
) -> list[EngineWord]:
    """Mark digit words that another reading of the same line reads differently.

    For each word containing a digit, the words of every other reading that overlap it
    horizontally (by at least half of the shorter box) are joined; if that text differs
    (after digit normalisation), the word is disputed. Text is never changed.
    """
    out: list[EngineWord] = []
    for word in words:
        if not _has_digit(word.text):
            out.append(word)
            continue
        disputed = False
        for reading in others:
            overlapping = [
                o
                for o in reading
                if min(o.box[2], word.box[2]) - max(o.box[0], word.box[0])
                >= 0.5 * min(o.box[2] - o.box[0], word.box[2] - word.box[0])
            ]
            other_text = "".join(_digits_key(o.text) for o in overlapping)
            if other_text != _digits_key(word.text):
                disputed = True
                break
        out.append(replace(word, disputed=True) if disputed else word)
    return out


def _is_latin_word(text: str) -> bool:
    arabic, latin, _ = letter_counts(text)
    return latin > 0 and arabic == 0


def is_persian_line(words: Sequence[Word]) -> bool:
    return direction(" ".join(w.text for w in words)) == "rtl"


def count_fragments(line_boxes: Sequence[Box], line_height: float) -> int:
    """Pairs of lines side by side on the same text row, close together horizontally.

    Tesseract sometimes splits one text line into several short "lines" (measured on
    clean Persian pages, scale-dependent). Two genuine lines never overlap vertically
    by more than half their height unless they are in different columns, which are
    separated by a gutter; pieces of one split line are separated by a word gap.
    """
    count = 0
    gap_limit = 1.5 * line_height
    for i, a in enumerate(line_boxes):
        for b in line_boxes[i + 1 :]:
            v_overlap = min(a[3], b[3]) - max(a[1], b[1])
            if v_overlap <= 0.5 * min(a[3] - a[1], b[3] - b[1]):
                continue
            h_gap = max(a[0], b[0]) - min(a[2], b[2])
            if h_gap < gap_limit:
                count += 1
    return count


def group_words(words: Sequence[Word]) -> list[list[list[Word]]]:
    """Blocks -> lines -> words, from the engine's start flags."""
    blocks: list[list[list[Word]]] = []
    for word in words:
        if word.block_start or not blocks:
            blocks.append([])
        if word.line_start or not blocks[-1]:
            blocks[-1].append([])
        blocks[-1][-1].append(word)
    return blocks


def group(words: Sequence[Word]) -> list[EngineBlock]:
    blocks = group_words(words)
    return [
        EngineBlock(
            tuple(
                EngineLine(tuple(EngineWord(w.text, w.confidence / 100.0, w.box) for w in line))
                for line in block
            )
        )
        for block in blocks
    ]


class TesseractOcr:
    """Loaded models for one worker process. Not thread-safe; one job at a time."""

    def __init__(self, config: OcrConfig) -> None:
        self._config = config
        _silence_leptonica(config.tesseract_lib)
        self._library = TesseractLibrary(config.tesseract_lib)
        self.version = self._library.version()
        tessdata = config.tessdata_dir
        for name in MODEL_FILES:
            if not (tessdata / name).is_file():
                raise OcrUnavailableError("a tesseract model file is missing")
        self._primary = TesseractApi(self._library, tessdata, PRIMARY_LANGUAGES)
        self._secondary = (
            TesseractApi(self._library, tessdata, SECONDARY_LANGUAGES) if config.combine else None
        )
        self._osd = TesseractApi(self._library, tessdata, "osd") if config.orientation else None

    def close(self) -> None:
        for api in (self._primary, self._secondary, self._osd):
            if api is not None:
                api.close()

    # ------------------------------------------------------------------ steps

    def _orientation(self, image: "Image.Image") -> tuple[int, str]:
        from PIL import Image

        if self._osd is None:
            return 0, "disabled"
        min_conf = self._config.osd_min_confidence
        for extra, source in ((0, "osd"), (90, "osd_rotated")):
            probe = image if extra == 0 else image.transpose(Image.Transpose.ROTATE_90)
            self._osd.set_image(probe.tobytes(), probe.width, probe.height)
            found = self._osd.detect_orientation()
            self._osd.clear()
            if found is not None and found.confidence >= min_conf:
                return (extra + found.degrees) % 360, source
        return 0, "none"

    def _scale(self, image: "Image.Image") -> float:
        """Initial scale from the median text-line height of a layout-only pass."""
        cfg = self._config
        self._primary.set_image(image.tobytes(), image.width, image.height)
        heights = self._primary.line_heights()
        self._primary.clear()
        if not heights:
            return 1.0
        scale = cfg.target_line_height / statistics.median(heights)
        scale = min(cfg.max_scale, max(cfg.min_scale, scale))
        pixel_cap = (cfg.max_work_pixels / (image.width * image.height)) ** 0.5
        scale = min(scale, pixel_cap)
        return 1.0 if abs(scale - 1.0) < 0.05 else scale

    def _recognise(
        self, api: TesseractApi, image: "Image.Image", psm: PageSegMode = PageSegMode.AUTO
    ) -> list[Word]:
        api.set_image(image.tobytes(), image.width, image.height)
        try:
            return api.recognise(psm)
        finally:
            api.clear()

    def _recognise_line(
        self, image: "Image.Image", box: Box, retry: bool = True
    ) -> tuple[list[EngineWord], float]:
        """Recognise one text line; word boxes in ``image`` coordinates.

        The LSTM's reading of a line depends on its scale: measured, "8 characters" was
        read as the single word "5" at one scale and correctly at another. A reading
        with a suspicious word (much wider than its characters can be, or below the
        confident threshold) is retried at ``line_retry_factors`` of the scale, and the
        reading with the fewest suspicious words, then the highest confidence, is kept.
        """
        cfg = self._config
        line_h = max(1, box[3] - box[1])
        base = min(cfg.max_scale, max(cfg.min_scale, cfg.target_line_height / line_h))
        best = self._read_line(image, box, base)
        readings = [best]
        if best.suspicious and retry:
            for factor in cfg.line_retry_factors:
                scale = min(cfg.max_scale, max(cfg.min_scale, base * factor))
                attempt = self._read_line(image, box, scale)
                readings.append(attempt)
                if attempt.rank < best.rank:
                    best = attempt
                if not best.suspicious:
                    break
        if cfg.verify_digits and any(_has_digit(w.text) for w in best.words):
            others = [r for r in readings if r is not best]
            if not others and retry:
                scale = min(cfg.max_scale, max(cfg.min_scale, best.scale * cfg.verify_factor))
                others = [self._read_line(image, box, scale)]
            if others:
                return mark_disputed(best.words, [r.words for r in others]), best.scale
        return best.words, best.scale

    def _read_line(self, image: "Image.Image", box: Box, scale: float) -> "_LineReading":
        from PIL import Image

        cfg = self._config
        x0, y0, x1, y1 = box
        line_h = max(1, y1 - y0)
        pad_v, pad_h = round(0.35 * line_h), round(0.6 * line_h)
        cx0, cy0 = max(0, x0 - pad_h), max(0, y0 - pad_v)
        cx1, cy1 = min(image.width, x1 + pad_h), min(image.height, y1 + pad_v)
        crop = image.crop((cx0, cy0, cx1, cy1))
        if abs(scale - 1.0) > 0.02:
            crop = crop.resize(
                (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                Image.Resampling.LANCZOS,
            )
        else:
            scale = 1.0
        words = self._recognise(self._primary, crop, PageSegMode.SINGLE_LINE)
        # Persian-only second reading only for Persian-dominant lines: on English lines
        # it would replace Latin text by Persian-model guesses (measured: A7X -> ۸72).
        if self._secondary is not None and words and is_persian_line(words):
            secondary = self._recognise(self._secondary, crop, PageSegMode.SINGLE_LINE)
            words = combine_words(
                words, secondary, cfg.swap_below, cfg.swap_margin, persian_line=True
            )
        sx, sy = crop.width / (cx1 - cx0), crop.height / (cy1 - cy0)
        out = [
            EngineWord(
                w.text,
                w.confidence / 100.0,
                (
                    cx0 + round(w.box[0] / sx),
                    cy0 + round(w.box[1] / sy),
                    cx0 + round(w.box[2] / sx),
                    cy0 + round(w.box[3] / sy),
                ),
            )
            for w in words
        ]
        out = bidi_order(out)
        if not out:  # an empty reading is the worst outcome (text silently missing)
            return _LineReading(out, scale, 10_000)
        suspicious = sum(
            1
            for w in out
            if w.confidence < cfg.tiers.confident
            or (w.box[2] - w.box[0]) > line_h * (1.0 + 1.2 * len(w.text.strip()))
        )
        # Width of the line not covered by any word: a reading that drops a word must
        # not win over one that reads it with low confidence.
        covered = _covered_width([(w.box[0], w.box[2]) for w in out], x0, x1)
        uncovered = 1.0 - covered / max(1, x1 - x0)
        return _LineReading(out, scale, suspicious + round(10 * max(0.0, uncovered)))

    def _lines_path(self, upright: "Image.Image") -> "_LinesResult | None":
        """Primary path: own segmentation, one recognition per line (``layout="lines"``)."""
        deskewed, seg = segment(upright)
        if not seg.blocks:
            return None
        to_upright = _Unrotate(seg.angle, upright.width, upright.height)
        blocks: list[EngineBlock] = []
        missed: list[Box] = []
        scales: list[float] = []
        retry_until = time.monotonic() + self._config.line_retry_budget_seconds
        for block in seg.blocks:
            lines: list[EngineLine] = []
            for box in block:
                retry = time.monotonic() < retry_until
                words, scale = self._recognise_line(deskewed, box, retry)
                scales.append(scale)
                if not words:
                    missed.append(to_upright(box))
                    continue
                lines.append(EngineLine(tuple(replace(w, box=to_upright(w.box)) for w in words)))
            if lines:
                blocks.append(EngineBlock(tuple(lines)))
        if not blocks:
            return None
        return _LinesResult(blocks, missed, statistics.median(scales), seg.angle)

    def _attempt(self, upright: "Image.Image", scale: float) -> "_Attempt":
        from PIL import Image

        cfg = self._config
        target = upright
        if scale != 1.0:
            target = upright.resize(
                (max(1, round(upright.width * scale)), max(1, round(upright.height * scale))),
                Image.Resampling.LANCZOS,
            )
        words = self._recognise(self._primary, target)
        if self._secondary is not None and words:
            secondary = self._recognise(self._secondary, target)
            words = combine_words(words, secondary, cfg.swap_below, cfg.swap_margin)
        bands: list[Box] = []
        merged = 0
        fragmented = 0
        if cfg.check_missed_text:
            line_boxes = [
                (
                    min(w.box[0] for w in ln),
                    min(w.box[1] for w in ln),
                    max(w.box[2] for w in ln),
                    max(w.box[3] for w in ln),
                )
                for blk in group_words(words)
                for ln in blk
            ]
            heights = [b[3] - b[1] for b in line_boxes if b[3] > b[1]]
            if not heights:
                self._primary.set_image(target.tobytes(), target.width, target.height)
                heights = self._primary.line_heights()
                self._primary.clear()
            if heights:
                median = statistics.median(heights)
                merged = sum(1 for h in heights if h > cfg.merged_line_factor * median)
                fragmented = count_fragments(line_boxes, median)
                bands = uncovered_bands(target, [w.box for w in words], median)
        return _Attempt(scale, target, words, bands, merged, fragmented)

    def _scaled(self, upright: "Image.Image", scale: float) -> float:
        cfg = self._config
        pixel_cap = float((cfg.max_work_pixels / (upright.width * upright.height)) ** 0.5)
        return min(cfg.max_scale, max(cfg.min_scale, scale), pixel_cap)

    # ------------------------------------------------------------------ public

    def recognise(self, image: "Image.Image") -> OcrResult:
        from PIL import Image

        started = time.monotonic()
        cfg = self._config
        gray = image.convert("L")
        width, height = gray.size
        down = min(1.0, cfg.max_side / max(width, height))
        work = gray
        if down < 1.0:
            work = gray.resize(
                (max(1, round(width * down)), max(1, round(height * down))),
                Image.Resampling.LANCZOS,
            )
        degrees, source = self._orientation(work)
        transpose = {
            90: Image.Transpose.ROTATE_90,
            180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_270,
        }
        upright = work.transpose(transpose[degrees]) if degrees else work
        lines = self._lines_path(upright)
        if lines is not None:
            blocks, missed, scale, skew, layout = (
                lines.blocks,
                lines.missed,
                lines.scale,
                lines.skew,
                "lines",
            )
            sx = sy = 1.0
        else:
            best = self._engine_layout(upright)
            blocks, missed, scale, skew, layout = (
                group(best.words),
                best.bands,
                best.scale,
                0.0,
                "engine",
            )
            sx, sy = best.target.width / upright.width, best.target.height / upright.height
        mapper = _BoxMapper(
            sx=sx,
            sy=sy,
            degrees=degrees,
            work_w=work.width,
            work_h=work.height,
            fx=width / work.width,
            fy=height / work.height,
            image_w=width,
            image_h=height,
        )
        meta = ResultMeta(
            engine_version=self.version[:32],
            languages=PRIMARY_LANGUAGES + (f"|{SECONDARY_LANGUAGES}" if self._secondary else ""),
            image_width=width,
            image_height=height,
            orientation_degrees=degrees,
            orientation_source=source,
            scale=scale * down,
            duration_ms=int((time.monotonic() - started) * 1000),
            skew_degrees=skew,
            layout=layout,
        )
        return build_result(
            blocks, meta, mapper, cfg.tiers, cfg.normalization, not_recognised=missed
        )

    def _engine_layout(self, upright: "Image.Image") -> "_Attempt":
        """Fallback path: Tesseract page layout with anomaly checks and retries."""
        best = self._attempt(upright, self._scale(upright))
        if best.anomalies:
            for factor in self._config.retry_scales:
                alt = self._scaled(upright, best.scale * factor)
                if abs(alt - best.scale) < 0.05:
                    continue
                attempt = self._attempt(upright, alt)
                if attempt.rank < best.rank:
                    best = attempt
                if not best.anomalies:
                    break
        return best


@dataclass(frozen=True, slots=True)
class _LineReading:
    words: list[EngineWord]
    scale: float
    suspicious: int

    @property
    def rank(self) -> tuple[int, float]:
        chars = sum(len(w.text) for w in self.words)
        conf = sum(w.confidence * len(w.text) for w in self.words) / chars if chars else 0.0
        return (self.suspicious, -conf)


@dataclass(frozen=True, slots=True)
class _LinesResult:
    blocks: list[EngineBlock]
    missed: list[Box]
    scale: float
    skew: float


@dataclass(frozen=True, slots=True)
class _Unrotate:
    """Maps a box in the deskewed image back to the upright image.

    ``segment`` rotated the upright image by ``angle`` degrees counter-clockwise about
    its centre (PIL ``rotate``, same size). The inverse rotation is applied to the
    box corners and their bounding box is returned, clamped to the image.
    """

    angle: float
    width: int
    height: int

    def __call__(self, box: Box) -> Box:
        if not self.angle:
            return box
        theta = math.radians(self.angle)
        cos, sin = math.cos(theta), math.sin(theta)
        cx, cy = self.width / 2, self.height / 2
        xs: list[float] = []
        ys: list[float] = []
        for x, y in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3])):
            dx, dy = x - cx, y - cy
            xs.append(cx + dx * cos - dy * sin)
            ys.append(cy + dx * sin + dy * cos)
        return (
            _clamp(min(xs), self.width),
            _clamp(min(ys), self.height),
            _clamp(max(xs), self.width),
            _clamp(max(ys), self.height),
        )


@dataclass(frozen=True, slots=True)
class _Attempt:
    scale: float
    target: "Image.Image"
    words: list[Word]
    bands: list[Box]
    merged: int
    fragmented: int

    @property
    def anomalies(self) -> int:
        return len(self.bands) + self.merged + self.fragmented

    @property
    def rank(self) -> tuple[int, float]:
        """Fewest anomalies first, then the highest character-weighted confidence."""
        chars = sum(len(w.text) for w in self.words)
        conf = sum(w.confidence * len(w.text) for w in self.words) / chars if chars else 0.0
        return (self.anomalies, -conf)


@dataclass(frozen=True, slots=True)
class _BoxMapper:
    """Maps a box in the recognised image back to the original image frame."""

    sx: float
    sy: float
    degrees: int
    work_w: int
    work_h: int
    fx: float
    fy: float
    image_w: int
    image_h: int

    def __call__(self, box: Box) -> Box:
        # 1. undo the scale: box in the upright working image
        x0, y0, x1, y1 = box[0] / self.sx, box[1] / self.sy, box[2] / self.sx, box[3] / self.sy
        # 2. undo the counter-clockwise rotation: box in the working image
        w, h = self.work_w, self.work_h
        if self.degrees == 90:  # (x, y) -> (y, w - x) was applied
            x0, y0, x1, y1 = w - y1, x0, w - y0, x1
        elif self.degrees == 180:
            x0, y0, x1, y1 = w - x1, h - y1, w - x0, h - y0
        elif self.degrees == 270:  # (x, y) -> (h - y, x) was applied
            x0, y0, x1, y1 = y0, h - x1, y1, h - x0
        # 3. undo the working-size reduction
        x0, x1 = x0 * self.fx, x1 * self.fx
        y0, y1 = y0 * self.fy, y1 * self.fy
        return (
            _clamp(x0, self.image_w),
            _clamp(y0, self.image_h),
            _clamp(x1, self.image_w),
            _clamp(y1, self.image_h),
        )


def _clamp(value: float, limit: int) -> int:
    return min(limit, max(0, round(value)))
