"""DeepSeek vision client (Chat Completions, one fixed model, no fallback).

``POST {DEEPSEEK_BASE_URL}/chat/completions`` with the image as a base64 ``data:`` URL
(``image_url`` content block, ``detail: "high"``, which DeepSeek treats as the original
resolution). The model answers in free Persian text; there is no JSON mode and no
response schema (docs/phases/DEEPSEEK_MIGRATION.md §3).

Failure handling: every failure becomes a :class:`~image_inspector.errors.VisionError`
with a fixed code (401 → auth, 402 → balance, 429 → rate limit, 413 → image too
large, 400/422 → rejected, 5xx → unavailable, timeout, network, an API envelope that is
not valid Chat Completions JSON or an empty answer → bad response, a content-filter stop
→ refused). The *content* of the answer is never rejected for its form or structure.
One retry, after a short pause, is made only for 500/503/504 and network errors. There
is no OCR fallback and no other provider.

Privacy: the API key is sent only in the ``Authorization`` header and never logged;
log events carry the outcome, the HTTP status, token counts and timing only, never
the image, the prompt, the response body or extracted text. Exception messages are
never logged (an aiohttp message can contain the URL; ours never contain the key).
"""

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Final

import aiohttp

from image_inspector.errors import ErrorCode, VisionError
from image_inspector.log_fields import EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.vision.prompt import SYSTEM_PROMPT, USER_PROMPT

logger = logging.getLogger(__name__)

RETRY_DELAY_SECONDS: Final[float] = 2.0
MAX_RESPONSE_BYTES: Final[int] = 2 * 1024 * 1024
_RETRYABLE_STATUS: Final[frozenset[int]] = frozenset({500, 503, 504})
_STATUS_CODES: Final[dict[int, ErrorCode]] = {
    400: ErrorCode.VISION_REJECTED,
    401: ErrorCode.VISION_AUTH,
    402: ErrorCode.VISION_BALANCE,
    403: ErrorCode.VISION_AUTH,
    408: ErrorCode.VISION_TIMEOUT,
    413: ErrorCode.VISION_IMAGE_TOO_LARGE,
    422: ErrorCode.VISION_REJECTED,
    429: ErrorCode.VISION_RATE_LIMITED,
    504: ErrorCode.VISION_TIMEOUT,
}
_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"ok", *(code.value for code in ErrorCode if code.name.startswith("VISION_"))}
)

declare_event(
    "vision_request",
    outcome=EnumField(_OUTCOMES),
    http_status=IntField(0, 599),
    attempt=IntField(1, 2),
    image_kb=IntField(0, 64 * 1024),
    input_units=IntField(0, 10_000_000),
    output_units=IntField(0, 10_000_000),
    duration_ms=IntField(0, 3_600_000),
)


@dataclass(frozen=True, slots=True)
class VisionConfig:
    api_key: str | None
    base_url: str
    model: str
    timeout_seconds: float
    max_tokens: int


@dataclass(frozen=True, slots=True)
class VisionResult:
    """The model's answer as plain text. ``truncated``: it stopped at the token limit."""

    text: str
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class _Reply:
    status: int
    body: bytes


def build_request(model: str, image_jpeg: bytes, max_tokens: int) -> dict[str, Any]:
    """The Chat Completions request body (no secrets in it)."""
    data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                    {"type": "text", "text": USER_PROMPT},
                ],
            },
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
    }


def parse_response(body: bytes) -> tuple[VisionResult, int, int]:
    """Read a 200 response; returns the answer text and token counts.

    Only the API envelope must be valid JSON. The answer itself is any text: it is not
    parsed, validated against a schema or rewritten (only trimmed). Non-streaming
    responses may start with blank keep-alive lines; they are skipped."""
    try:
        payload = json.loads(body.decode("utf-8").strip())
        choice = payload["choices"][0]
        finish = choice.get("finish_reason")
        content = choice["message"]["content"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
        raise VisionError(ErrorCode.VISION_BAD_RESPONSE) from None
    if finish == "content_filter":
        raise VisionError(ErrorCode.VISION_REFUSED)
    if not isinstance(content, str) or not content.strip():
        raise VisionError(ErrorCode.VISION_BAD_RESPONSE)  # empty answer
    usage = payload.get("usage") if isinstance(payload, dict) else None
    prompt_tokens = completion_tokens = 0
    if isinstance(usage, dict):
        p, c = usage.get("prompt_tokens"), usage.get("completion_tokens")
        prompt_tokens = p if type(p) is int and p >= 0 else 0
        completion_tokens = c if type(c) is int and c >= 0 else 0
    result = VisionResult(content.strip(), truncated=finish == "length")
    return result, prompt_tokens, completion_tokens


class DeepSeekVision:
    """Sends one image per call to the configured DeepSeek model."""

    def __init__(self, config: VisionConfig, session: aiohttp.ClientSession | None = None):
        self._config = config
        self._session = session
        self._own_session = session is None

    @property
    def configured(self) -> bool:
        return bool(self._config.api_key)

    async def close(self) -> None:
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(trust_env=True)
        return self._session

    async def _post(self, body: bytes) -> _Reply:
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=self._config.timeout_seconds)
        url = f"{self._config.base_url}/chat/completions"
        async with self._get_session().post(
            url, data=body, headers=headers, timeout=timeout, allow_redirects=False
        ) as response:
            data = await response.content.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise VisionError(ErrorCode.VISION_BAD_RESPONSE)
            return _Reply(response.status, data)

    async def analyse(self, image_jpeg: bytes) -> VisionResult:
        """Analyse one prepared JPEG. Raises :class:`VisionError` on any failure."""
        if not self.configured:
            raise VisionError(ErrorCode.VISION_NOT_CONFIGURED)
        body = json.dumps(
            build_request(self._config.model, image_jpeg, self._config.max_tokens),
            ensure_ascii=False,
        ).encode("utf-8")
        image_kb = len(image_jpeg) // 1024
        for attempt in (1, 2):
            started = time.monotonic()
            status = 0
            try:
                reply = await self._post(body)
                status = reply.status
                if status == 200:
                    result, p_tokens, c_tokens = parse_response(reply.body)
                    self._log("ok", status, attempt, image_kb, started, p_tokens, c_tokens)
                    return result
                code = _STATUS_CODES.get(status, ErrorCode.VISION_UNAVAILABLE)
                retry = status in _RETRYABLE_STATUS
            except VisionError as exc:
                code, retry = exc.code, False
            except TimeoutError:
                code, retry = ErrorCode.VISION_TIMEOUT, False
            except aiohttp.ClientError:
                code, retry = ErrorCode.VISION_NETWORK, True
            self._log(code.value, status, attempt, image_kb, started, 0, 0)
            if not retry or attempt == 2:
                raise VisionError(code)
            await asyncio.sleep(RETRY_DELAY_SECONDS)
        raise VisionError(ErrorCode.VISION_UNAVAILABLE)  # pragma: no cover - loop returns

    @staticmethod
    def _log(
        outcome: str,
        status: int,
        attempt: int,
        image_kb: int,
        started: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        log_event(
            logger,
            logging.INFO if outcome == "ok" else logging.WARNING,
            "vision_request",
            outcome=outcome,
            http_status=status,
            attempt=attempt,
            image_kb=min(image_kb, 64 * 1024),
            input_units=min(prompt_tokens, 10_000_000),
            output_units=min(completion_tokens, 10_000_000),
            duration_ms=min(int((time.monotonic() - started) * 1000), 3_600_000),
        )
