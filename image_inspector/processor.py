"""The image-processor abstraction (Plan §23).

The bot depends on this interface only. ``extract`` is pass 1 (free Persian text) and
``review`` is pass 2 (contextual correction and structure, JSON as text). Both return a
:class:`VisionResult` whose ``attempts`` carry the normalised usage of every request
attempt (unknown counts are ``None``, never 0).

The current provider is one adapter: :class:`image_inspector.vision.client.DeepSeekVision`
(its prompts, pricing rows and response parsing are its own). Replacing the provider
means adding an adapter, a pricing version and adapter tests (the same contract suite,
``tests/test_processor_contract.py``) — not changing the queue, storage or reports.
User-facing text always says «پردازشگر تصویر», whatever the adapter.
"""

from collections.abc import Callable
from typing import Protocol

from image_inspector.vision.client import VisionResult

Stop = Callable[[], bool]


class ImageProcessor(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def configured(self) -> bool: ...

    async def extract(self, image_jpeg: bytes, *, stop: Stop | None = None) -> VisionResult: ...

    async def review(
        self, image_jpeg: bytes, raw_text: str, *, stop: Stop | None = None
    ) -> VisionResult: ...
