"""Entry point: ``classify(image, ocr, quality)`` -> :class:`ClassificationResult`.

Runs in the worker after OCR and quality analysis (pipeline/ocr_pipeline.py) on the
same decoded, EXIF-corrected image. The OCR result supplies text, layout and keyword
evidence; the quality result supplies the blank-image decision. Either may be missing.
"""

import time
from typing import TYPE_CHECKING

from image_inspector.classify import features as feat
from image_inspector.classify.result import SCHEMA_VERSION, ClassificationResult
from image_inspector.classify.rules import decide

if TYPE_CHECKING:
    from PIL import Image

    from image_inspector.ocr.result import OcrResult
    from image_inspector.quality.result import QualityResult


def _blank(quality: "QualityResult | None") -> bool:
    if quality is None or quality.status != "ok":
        return False
    issue = quality.issue("blank_image")
    return issue is not None and issue.status == "detected"


def classify(
    image: "Image.Image",
    ocr: "OcrResult | None" = None,
    quality: "QualityResult | None" = None,
) -> ClassificationResult:
    started = time.monotonic()
    features = feat.extract(image, ocr)
    decision = decide(features, blank=_blank(quality))
    return ClassificationResult(
        schema_version=SCHEMA_VERSION,
        status="ok",
        mode="rules",
        label=decision.label,  # type: ignore[arg-type]
        confidence=decision.confidence,
        scores=decision.scores,
        alternatives=decision.alternatives,
        reasons=decision.reasons,
        features=features.as_dict(),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
