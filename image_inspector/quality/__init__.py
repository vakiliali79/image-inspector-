"""Phase 4: image quality analysis (blur, exposure, contrast, resolution, rotation, skew,
glare, cropping, JPEG compression). Assessment only: it never creates, approves or posts
anything. See ``docs/phases/PHASE_4.md``.
"""

from image_inspector.quality.analyse import analyse
from image_inspector.quality.result import QualityResult

__all__ = ["QualityResult", "analyse"]
