"""The rules classifier: a transparent score table over ``features.Features``.

Each class score is the sum of the weights of the rules that hold for the image, capped
to [0, 1]. The table (``RULES``) is the whole model: every rule has a reason key that
the reply can show. Decision (PHASE_5.md §2):

1. A blank image (quality check ``blank_image`` detected) is ``unknown``.
2. If the best score is below ``MIN_SCORE``, the result is ``unknown`` (low evidence).
3. If the runner-up is within ``MIN_MARGIN`` of the best, the result is ``unknown``
   (close candidates); both are listed as alternatives.
4. Otherwise the best class wins; other classes within ``ALTERNATIVE_GAP`` and above
   ``ALTERNATIVE_MIN`` are listed as alternatives (at most two).

Scores and confidence are heuristic strengths of rule evidence, **not calibrated
probabilities**, and never proof or authorisation of anything (PHASE_5.md §7).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from image_inspector.classify.features import Features
from image_inspector.classify.result import CLASSES

MIN_SCORE: Final[float] = 0.50
MIN_MARGIN: Final[float] = 0.10
ALTERNATIVE_GAP: Final[float] = 0.20
ALTERNATIVE_MIN: Final[float] = 0.35
MAX_REASONS: Final[int] = 4

# Screen shapes: phones (portrait, height/width >= 1.9) and 16:9 / 16:10 displays.
_PHONE_MIN: Final[float] = 1.9
_DISPLAY: Final[tuple[float, ...]] = (16 / 9, 16 / 10)


def _screen_shape(f: Features) -> bool:
    portrait = 1 / max(f.aspect, 1e-6)
    return portrait >= _PHONE_MIN or any(abs(f.aspect - r) < 0.03 for r in _DISPLAY)


def _plain_page(f: Features) -> bool:
    """Low colour saturation and no two-way ruled grid: paper with pen ink."""
    return f.saturation < 0.15 and not (f.h_lines >= 3 and f.v_lines >= 3)


@dataclass(frozen=True, slots=True)
class Rule:
    label: str
    reason: str
    weight: float
    holds: Callable[[Features], bool]


RULES: Final[tuple[Rule, ...]] = (
    # Document / certificate: many regular text lines on a plain page.
    Rule("document", "many_text_lines", 0.30, lambda f: f.lines >= 5 and f.short_lines < 0.5),
    Rule(
        "document",
        "regular_text_lines",
        0.20,
        lambda f: (
            f.lines >= 4
            and f.short_lines < 0.5
            and f.line_height_cv < 0.35
            and f.colour_share < 0.10
        ),
    ),
    Rule("document", "document_keywords", 0.25, lambda f: f.document_hits >= 1),
    Rule("document", "document_keywords", 0.15, lambda f: f.document_hits >= 2),
    # Invoice / receipt: payment vocabulary and amounts.
    Rule("invoice_receipt", "invoice_keywords", 0.30, lambda f: f.invoice_hits >= 1),
    Rule("invoice_receipt", "invoice_keywords", 0.20, lambda f: f.invoice_hits >= 3),
    Rule("invoice_receipt", "amounts", 0.20, lambda f: f.amounts >= 3),
    Rule(
        "invoice_receipt", "narrow_receipt_shape", 0.15, lambda f: f.aspect <= 0.55 and f.lines >= 4
    ),
    Rule("invoice_receipt", "many_text_lines", 0.10, lambda f: f.lines >= 5),
    # Screenshot: exact flat colours (no camera noise), screen shape, UI colour bars.
    Rule("screenshot", "flat_ui_colours", 0.40, lambda f: f.flat_share >= 0.55 and f.lines >= 1),
    Rule(
        "screenshot", "flat_ui_colours", 0.15, lambda f: f.flat_share >= 0.75 and f.palette <= 4096
    ),
    Rule("screenshot", "screen_shape", 0.20, lambda f: _screen_shape(f) and f.flat_share >= 0.35),
    Rule(
        "screenshot",
        "colour_blocks",
        0.10,
        lambda f: f.flat_share >= 0.55 and 0.02 <= f.colour_share <= 0.6 and f.lines >= 2,
    ),
    # Poster / advertisement: colourful, a large headline, few short lines.
    Rule("poster", "colourful", 0.30, lambda f: f.colour_share >= 0.25),
    Rule("poster", "large_headline", 0.30, lambda f: f.headline >= 0.045),
    Rule("poster", "few_short_lines", 0.15, lambda f: 1 <= f.lines <= 10 and f.short_lines >= 0.5),
    # Handwriting: rows of ink that OCR could not read.
    Rule(
        "handwriting",
        "irregular_ink_rows",
        0.30,
        lambda f: f.ink_rows >= 0.6 and 0.02 <= f.ink_share <= 0.25 and _plain_page(f),
    ),
    Rule(
        "handwriting",
        "unrecognised_ink",
        0.35,
        lambda f: (
            f.ink_share >= 0.02
            and f.unrecognised >= 0.5
            and f.unread_regions >= 3
            and _plain_page(f)
        ),
    ),
    Rule(
        "handwriting", "unrecognised_ink", 0.10, lambda f: f.lines >= 1 and f.ocr_confidence < 0.6
    ),
    # Chart / table: ruled grids, or axes with coloured blocks.
    Rule(
        "chart_table",
        "ruled_grid",
        0.55,
        lambda f: f.h_lines >= 3 and f.v_lines >= 3 and f.ink_share < 0.15,
    ),
    Rule("chart_table", "chart_axes", 0.35, lambda f: f.axes >= 1 and f.text_area < 0.10),
    Rule(
        "chart_table",
        "chart_axes",
        0.20,
        lambda f: f.axes >= 1 and f.lines >= 3 and f.short_lines >= 0.6,
    ),
    Rule(
        "chart_table",
        "colour_blocks",
        0.20,
        lambda f: f.axes >= 1 and f.colour_share >= 0.03 and f.flat_share >= 0.3,
    ),
    Rule(
        "chart_table",
        "amounts",
        0.10,
        lambda f: f.h_lines >= 3 and f.v_lines >= 3 and f.amounts >= 3,
    ),
    # Natural photo: rich palette, camera noise, no text.
    Rule(
        "photo",
        "natural_texture",
        0.35,
        lambda f: f.palette > 4096 and f.flat_share < 0.2 and f.lines <= 2,
    ),
    Rule("photo", "no_text", 0.25, lambda f: f.lines == 0 and f.unrecognised < 0.5),
    Rule("photo", "colourful", 0.15, lambda f: f.saturation >= 0.15 and f.flat_share < 0.2),
    Rule(
        "photo",
        "natural_texture",
        0.10,
        lambda f: f.h_lines == 0 and f.v_lines == 0 and f.ink_rows < 0.6,
    ),
)


@dataclass(frozen=True, slots=True)
class Decision:
    label: str
    confidence: float
    scores: dict[str, float]
    alternatives: tuple[str, ...]
    reasons: tuple[str, ...]


def score(f: Features) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores = dict.fromkeys(CLASSES, 0.0)
    reasons: dict[str, list[str]] = {c: [] for c in CLASSES}
    for rule in RULES:
        if rule.holds(f):
            scores[rule.label] += rule.weight
            if rule.reason not in reasons[rule.label]:
                reasons[rule.label].append(rule.reason)
    return {c: round(min(1.0, s), 4) for c, s in scores.items()}, reasons


def decide(f: Features, *, blank: bool = False) -> Decision:
    scores, reasons = score(f)
    ranked = sorted(CLASSES, key=lambda c: (-scores[c], CLASSES.index(c)))
    best, second = ranked[0], ranked[1]
    if blank:
        return Decision("unknown", 0.0, scores, (), ("blank_image",))
    if scores[best] < MIN_SCORE:
        alts = tuple(c for c in ranked[:2] if scores[c] >= 0.25)
        return Decision("unknown", 0.0, scores, alts, ("low_evidence",))
    if scores[best] - scores[second] < MIN_MARGIN:
        return Decision("unknown", 0.0, scores, (best, second), ("close_candidates",))
    alts = tuple(
        c
        for c in ranked[1:3]
        if scores[c] >= ALTERNATIVE_MIN and scores[best] - scores[c] <= ALTERNATIVE_GAP
    )
    return Decision(best, scores[best], scores, alts, tuple(reasons[best][:MAX_REASONS]))
