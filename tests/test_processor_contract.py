"""Adapter contract for ``ImageProcessor`` (Plan §23): the same suite runs against the
provider adapter (over a fake HTTP layer) and a second, independent fake adapter. A new
provider adapter must pass this suite unchanged."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from image_inspector.errors import ErrorCode, VisionError
from image_inspector.processor import ImageProcessor
from image_inspector.review.schema import parse_review
from image_inspector.vision import client as vc

JPEG = b"\xff\xd8\xff\xe0contract"
REVIEW = json.dumps({"corrected_text": "متن", "records": []}, ensure_ascii=False)
Mode = str  # "ok" | "timeout" | "refused"


@dataclass
class SecondAdapter:
    """A minimal independent adapter: proves the interface is not provider-specific."""

    mode: Mode = "ok"
    configured: bool = True
    calls: list[str] = field(default_factory=list)

    @property
    def model(self) -> str:
        return "fake-model"

    def _usage(self, outcome: str) -> tuple[vc.AttemptUsage, ...]:
        return (vc.AttemptUsage(1, outcome, 3, prompt_tokens=10, completion_tokens=5),)

    async def _answer(self, text: str) -> vc.VisionResult:
        if not self.configured:
            raise VisionError(ErrorCode.VISION_NOT_CONFIGURED)
        if self.mode == "timeout":
            raise VisionError(ErrorCode.VISION_TIMEOUT, self._usage("E_VISION_TIMEOUT"))
        if self.mode == "refused":
            raise VisionError(ErrorCode.VISION_REFUSED, self._usage("E_VISION_REFUSED"))
        return vc.VisionResult(text, attempts=self._usage("ok"))

    async def extract(
        self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
    ) -> vc.VisionResult:
        self.calls.append("extract")
        return await self._answer("متن استخراج")

    async def review(
        self, image_jpeg: bytes, raw_text: str, *, stop: Callable[[], bool] | None = None
    ) -> vc.VisionResult:
        self.calls.append("review")
        return await self._answer(REVIEW)


async def _no_sleep(_: float) -> None:
    return None


def _http_reply(mode: Mode, body: bytes) -> vc._Reply:
    request = json.loads(body)
    is_review = "response_format" in request
    content = REVIEW if is_review else "متن استخراج"
    payload: dict[str, object]
    if mode == "refused":
        payload = {"choices": [{"message": {"content": None, "refusal": "no"},
                                "finish_reason": "stop"}]}  # fmt: skip
    else:
        payload = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    return vc._Reply(200, json.dumps(payload, ensure_ascii=False).encode())


@pytest.fixture(params=["provider", "second"])
def adapter(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> tuple[ImageProcessor, Callable[[Mode], None], Callable[[], None]]:
    if request.param == "second":
        fake = SecondAdapter()

        def set_fake_mode(mode: Mode) -> None:
            fake.mode = mode

        def unconfigure_fake() -> None:
            fake.configured = False

        return fake, set_fake_mode, unconfigure_fake
    state = {"mode": "ok", "key": "sk-contract-test"}

    async def fake_post(self: vc.DeepSeekVision, body: bytes) -> vc._Reply:
        if state["mode"] == "timeout":
            raise TimeoutError
        return _http_reply(state["mode"], body)

    monkeypatch.setattr(vc.DeepSeekVision, "_post", fake_post)

    def build() -> vc.DeepSeekVision:
        return vc.DeepSeekVision(
            vc.VisionConfig(state["key"] or None, "https://example.invalid", "m", 30.0, 4096),
            reliability=vc.Reliability(sleep=_no_sleep),
        )

    holder = {"p": build()}

    class Proxy:
        """Forwards to the current adapter instance (rebuilt when unconfigured)."""

        @property
        def model(self) -> str:
            return holder["p"].model

        @property
        def configured(self) -> bool:
            return holder["p"].configured

        async def extract(self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
                          ) -> vc.VisionResult:  # fmt: skip
            return await holder["p"].extract(image_jpeg, stop=stop)

        async def review(self, image_jpeg: bytes, raw_text: str, *,
                         stop: Callable[[], bool] | None = None) -> vc.VisionResult:  # fmt: skip
            return await holder["p"].review(image_jpeg, raw_text, stop=stop)

    def set_mode(mode: Mode) -> None:
        state["mode"] = mode

    def unconfigure() -> None:
        state["key"] = ""
        holder["p"] = build()

    return Proxy(), set_mode, unconfigure


Adapter = tuple[ImageProcessor, Callable[[Mode], None], Callable[[], None]]


@pytest.mark.asyncio
async def test_extract_returns_text_and_usage(adapter: Adapter) -> None:
    processor, _, _ = adapter
    result = await processor.extract(JPEG)
    assert result.text.strip()
    assert result.attempts
    assert result.attempts[-1].outcome == "ok"
    assert result.attempts[-1].usage_available


@pytest.mark.asyncio
async def test_review_returns_parseable_structure(adapter: Adapter) -> None:
    processor, _, _ = adapter
    result = await processor.review(JPEG, "متن استخراج")
    assert parse_review(result.text) is not None
    assert result.attempts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "code"), [("timeout", ErrorCode.VISION_TIMEOUT), ("refused", ErrorCode.VISION_REFUSED)]
)
async def test_failures_raise_with_attempts(adapter: Adapter, mode: Mode, code: ErrorCode) -> None:
    processor, set_mode, _ = adapter
    set_mode(mode)
    for call in (processor.extract(JPEG), processor.review(JPEG, "x")):
        with pytest.raises(VisionError) as info:
            await call
        assert info.value.code is code
        assert info.value.attempts  # usage of the failed attempt is still reported


@pytest.mark.asyncio
async def test_unconfigured_adapter_refuses(adapter: Adapter) -> None:
    processor, _, unconfigure = adapter
    unconfigure()
    assert not processor.configured
    with pytest.raises(VisionError) as info:
        await processor.review(JPEG, "x")
    assert info.value.code is ErrorCode.VISION_NOT_CONFIGURED


def test_provider_adapter_satisfies_the_interface() -> None:
    processor: ImageProcessor = vc.DeepSeekVision(
        vc.VisionConfig(None, "https://example.invalid", "m", 30.0, 4096)
    )
    assert processor.model == "m"
