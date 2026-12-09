"""Phase 5: image classification (rules only; no ML model is shipped, PHASE_5.md §4).

Advisory only: a label describes what the image looks like. It never validates,
approves or records anything, and its confidence is not proof (PHASE_5.md §7).
"""

from image_inspector.classify.classifier import classify
from image_inspector.classify.result import ClassificationResult

__all__ = ["ClassificationResult", "classify"]
