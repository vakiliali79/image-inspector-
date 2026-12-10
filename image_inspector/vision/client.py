"""DeepSeek vision client (Chat Completions, one fixed model, no fallback).

``POST {DEEPSEEK_BASE_URL}/chat/completions`` with the image as a base64 ``data:`` URL
(``image_url`` content block, ``detail: "high"``, which DeepSeek treats as the original
resolution). The model answers in free Persian text; there is no JSON mode and no
response schema (docs/phases/DEEPSEEK_MIGRATION.md §3).

Failure handling: every failure becomes a :class:`~image_inspector.errors.VisionError`
with a fixed code (401 → auth, 402 → balance, 429 → rate limit, 413 → image too
large, 400/422 → rejected, 5xx → unavailable, timeout, network). A 200 response is
classified by :func:`inspect_response`: a content-filter stop or a ``refusal`` →
refused; ``aborted``, ``insufficient_system_resource`` or an API error object →
unavailable; an envelope that is not Chat Completions JSON, or no usable answer text →
bad response. The answer text is never rejected for its form or structure. Each 200
response logs its shape (``vision_response_shape``), never its content.
Retries follow the P8 policy (``queue/resilience.py``; Plan §19.3): up to
``max_retries`` (default 3) for a connection failure before sending, HTTP 429 (honouring
``Retry-After``), HTTP 500/502/503 and 200 answers reporting ``aborted`` or
``insufficient_system_resource``; **never** after a read timeout or a broken connection
once the request was sent (it may have been processed and billed), never for 504 and
never for permanent errors. A circuit breaker pauses every request after repeated
429/5xx failures; a global pacer limits requests per minute; a deadline bounds each pass.
Every attempt is returned for its own usage row. There is no OCR fallback and no other
provider.

Privacy: the API key is sent only in the ``Authorization`` header and never logged;
log events carry the outcome, the HTTP status, token counts and timing only, never
the image, the prompt, the response body or extracted text. Exception messages are
never logged (an aiohttp message can contain the URL; ours never contain the key).
"""

import asyncio
import base64
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

import aiohttp

from image_inspector.errors import ErrorCode, VisionError
from image_inspector.log_fields import BoolField, EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.queue.resilience import (
    RETRYABLE,
    CircuitBreaker,
    RequestPacer,
    RetryClass,
    RetryPolicy,
    parse_retry_after,
)
from image_inspector.review import prompt as review_prompt
from image_inspector.vision.prompt import SYSTEM_PROMPT, USER_PROMPT

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES: Final[int] = 2 * 1024 * 1024
_SERVER_STATUS: Final[frozenset[int]] = frozenset({500, 502, 503})
_SERVER_REASONS: Final[frozenset[str]] = frozenset({"aborted", "insufficient_system_resource"})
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
    attempt=IntField(1, 11),
    retry_class=EnumField(
        {"none", "before_send", "rate_limited", "server", "uncertain", "permanent"}
    ),
    image_kb=IntField(0, 64 * 1024),
    input_units=IntField(0, 10_000_000),
    output_units=IntField(0, 10_000_000),
    duration_ms=IntField(0, 3_600_000),
)


# Why a 200 response was accepted or rejected (diagnostics; never content).
REASONS: Final[frozenset[str]] = frozenset(
    {
        "ok",
        "too_large",  # body over MAX_RESPONSE_BYTES
        "not_utf8",
        "not_json",
        "not_object",
        "error_object",  # an API-level {"error": ...} in a 200 body
        "no_choices",
        "choice_not_object",
        "no_message",
        "content_null",
        "content_empty",  # string/array content that is empty or only white space
        "content_unsupported",  # neither text nor an array of text parts
        "reasoning_only",  # thinking used the output budget; no answer was written
        "tool_calls",
        "content_filter",
        "refusal",
        "aborted",
        "insufficient_system_resource",
    }
)
FINISH_REASONS: Final[frozenset[str]] = frozenset(
    {"stop", "length", "content_filter", "tool_calls", "insufficient_system_resource",
     "aborted", "missing", "other"}
)  # fmt: skip
_KNOWN_TOP_KEYS: Final[frozenset[str]] = frozenset(
    {"id", "object", "created", "model", "choices", "usage", "system_fingerprint", "error"}
)
_COUNT = IntField(0, 1_000_000_000)

# One event per HTTP 200 response: its shape only. Never the content, the reasoning,
# key names outside the documented set, the request or the image.
declare_event(
    "vision_response_shape",
    reason=EnumField(REASONS),
    top_keys=IntField(0, 1_000_000),
    unknown_keys=IntField(0, 1_000_000),
    has_choices=BoolField(),
    choices_count=IntField(0, 1_000_000),
    has_message=BoolField(),
    content_type=EnumField({"string", "array", "null", "missing", "other"}),
    content_chars=_COUNT,
    reasoning_chars=_COUNT,
    reasoning_units=_COUNT,
    refusal_present=BoolField(),
    tool_calls_present=BoolField(),
    error_object=BoolField(),
    finish_reason=EnumField(FINISH_REASONS),
)


@dataclass(frozen=True, slots=True)
class VisionConfig:
    api_key: str | None
    base_url: str
    model: str
    timeout_seconds: float
    max_tokens: int
    review_max_tokens: int = 8192


@dataclass(frozen=True, slots=True)
class AttemptUsage:
    """Token usage of one request attempt (Plan §9.1). A count the API did not report is
    None, never 0."""

    attempt: int
    outcome: str
    duration_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    reasoning_tokens: int | None = None

    @property
    def usage_available(self) -> bool:
        return self.prompt_tokens is not None and self.completion_tokens is not None


@dataclass(frozen=True, slots=True)
class VisionResult:
    """The model's answer exactly as decoded from the response ``content`` (Plan §3.3:
    never trimmed or normalised here; presentation trims). ``truncated``: it stopped at
    the token limit. ``attempts``: usage of every attempt, the failed ones included."""

    text: str
    truncated: bool = False
    attempts: tuple[AttemptUsage, ...] = ()


@dataclass(frozen=True, slots=True)
class _Reply:
    status: int
    body: bytes
    retry_after: str | None = None


@dataclass
class Reliability:
    """Shared retry policy, circuit breaker and pacer (one per process)."""

    policy: RetryPolicy = field(default_factory=RetryPolicy)
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    pacer: RequestPacer | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    monotonic: Callable[[], float] = time.monotonic
    rng: random.Random | None = None


def _classify(status: int, reason: str | None) -> RetryClass:
    if status == 429:
        return "rate_limited"
    if status in _SERVER_STATUS or (status == 200 and reason in _SERVER_REASONS):
        return "server"
    if status in (504, 408):
        return "uncertain"
    return "permanent"


def build_request(model: str, image_jpeg: bytes, max_tokens: int) -> dict[str, Any]:
    """The Chat Completions request body (no secrets in it).

    Thinking mode is disabled explicitly: ``deepseek-flash`` thinks by default, its
    reasoning tokens then consume ``max_tokens`` and the answer (``content``) can come
    back empty with ``finish_reason: length``. Reading an image needs no reasoning."""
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
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
    }


def build_review_request(
    model: str, image_jpeg: bytes, raw_text: str, max_tokens: int
) -> dict[str, Any]:
    """Pass 2 (Plan §3.1 step 6): the same prepared image and the complete pass-1 text,
    marked as untrusted, with JSON output requested; thinking disabled as in pass 1."""
    data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode("ascii")
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": review_prompt.SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                    {"type": "text", "text": review_prompt.user_prompt(raw_text)},
                ],
            },
        ],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
    }


@dataclass(slots=True)
class ResponseShape:
    """Safe facts about a 200 response, for the diagnostic log event."""

    reason: str = "ok"
    top_keys: int = 0
    unknown_keys: int = 0
    has_choices: bool = False
    choices_count: int = 0
    has_message: bool = False
    content_type: str = "missing"
    content_chars: int = 0
    reasoning_chars: int = 0
    reasoning_units: int = 0
    refusal_present: bool = False
    tool_calls_present: bool = False
    error_object: bool = False
    finish_reason: str = "missing"

    def fields(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.__slots__}


def _text_of(content: object) -> tuple[str, str | None]:
    """``(content_type, text)``; text is ``None`` when the type carries no text.

    Documented: a string or null. Also accepted, defensively: an array of text parts
    (``"text"`` strings, or ``{"type": "text"|"output_text", "text": "..."}``)."""
    if content is None:
        return "null", None
    if isinstance(content, str):
        return "string", content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif (
                isinstance(part, dict)
                and part.get("type") in ("text", "output_text")
                and isinstance(part.get("text"), str)
            ):
                parts.append(part["text"])
            else:
                return "array", None
        return "array", "".join(parts)
    return "other", None


def _int(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def inspect_response(body: bytes) -> tuple[ResponseShape, VisionResult | None, ErrorCode]:
    """Classify a 200 response. Returns the shape, the result (``None`` on failure) and
    the error code to raise on failure. Only the envelope is parsed; the answer text is
    never parsed, validated against a schema or rewritten (only trimmed)."""
    shape = ResponseShape()
    bad = ErrorCode.VISION_BAD_RESPONSE

    def fail(reason: str, code: ErrorCode = bad) -> tuple[ResponseShape, None, ErrorCode]:
        shape.reason = reason
        return shape, None, code

    try:
        decoded = body.decode("utf-8")
    except UnicodeDecodeError:
        return fail("not_utf8")
    try:
        payload = json.loads(decoded.strip())  # blank keep-alive lines are skipped
    except json.JSONDecodeError:
        return fail("not_json")
    if not isinstance(payload, dict):
        return fail("not_object")
    shape.top_keys = len(payload)
    shape.unknown_keys = sum(1 for k in payload if k not in _KNOWN_TOP_KEYS)
    shape.error_object = payload.get("error") is not None
    usage = payload.get("usage")
    if isinstance(usage, dict):
        details = usage.get("completion_tokens_details")
        if isinstance(details, dict):
            shape.reasoning_units = _int(details.get("reasoning_tokens"))
    choices = payload.get("choices")
    shape.has_choices = isinstance(choices, list)
    shape.choices_count = len(choices) if isinstance(choices, list) else 0
    if not isinstance(choices, list) or not choices:
        # A 200 carrying an API error object is a provider failure, not a bad answer.
        if shape.error_object:
            return fail("error_object", ErrorCode.VISION_UNAVAILABLE)
        return fail("no_choices")
    choice = choices[0]
    if not isinstance(choice, dict):
        return fail("choice_not_object")
    finish = choice.get("finish_reason")
    if finish is None:
        shape.finish_reason = "missing"
    else:
        shape.finish_reason = finish if finish in FINISH_REASONS else "other"
    message = choice.get("message")
    shape.has_message = isinstance(message, dict)
    if not isinstance(message, dict):
        return fail("no_message")
    shape.content_type, text = (
        _text_of(message["content"]) if "content" in message else ("missing", None)
    )
    shape.content_chars = len(text) if text is not None else 0
    reasoning = message.get("reasoning_content")
    shape.reasoning_chars = len(reasoning) if isinstance(reasoning, str) else 0
    refusal = message.get("refusal")
    shape.refusal_present = isinstance(refusal, str) and bool(refusal.strip())
    shape.tool_calls_present = bool(message.get("tool_calls"))

    # Failures the provider reports, whatever the content holds.
    if finish == "content_filter":
        return fail("content_filter", ErrorCode.VISION_REFUSED)
    if shape.refusal_present:  # the image failed the provider's safety review
        return fail("refusal", ErrorCode.VISION_REFUSED)
    if finish == "aborted":
        return fail("aborted", ErrorCode.VISION_UNAVAILABLE)
    if finish == "insufficient_system_resource":
        return fail("insufficient_system_resource", ErrorCode.VISION_UNAVAILABLE)
    # The answer itself.
    if text is None:
        if shape.content_type in ("array", "other"):
            return fail("content_unsupported")
        if shape.reasoning_chars or shape.reasoning_units:
            return fail("reasoning_only")
        if shape.tool_calls_present:
            return fail("tool_calls")
        return fail("content_null")
    if not text.strip():
        if shape.reasoning_chars or shape.reasoning_units:
            return fail("reasoning_only")
        return fail("content_empty")
    return shape, VisionResult(text, truncated=finish == "length"), bad


def log_shape(shape: ResponseShape) -> None:
    level = logging.INFO if shape.reason == "ok" else logging.WARNING
    log_event(logger, level, "vision_response_shape", **shape.fields())


def _count(obj: object, key: str) -> int | None:
    if not isinstance(obj, dict):
        return None
    value = obj.get(key)
    return value if type(value) is int and value >= 0 else None


def usage_of(body: bytes) -> dict[str, int | None]:
    """Token counts reported in a response body; None where not reported."""
    try:
        payload = json.loads(body.decode("utf-8").strip())
    except (UnicodeDecodeError, ValueError):
        payload = None
    usage = payload.get("usage") if isinstance(payload, dict) else None
    details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
    return {
        "prompt_tokens": _count(usage, "prompt_tokens"),
        "completion_tokens": _count(usage, "completion_tokens"),
        "total_tokens": _count(usage, "total_tokens"),
        "cache_hit_tokens": _count(usage, "prompt_cache_hit_tokens"),
        "cache_miss_tokens": _count(usage, "prompt_cache_miss_tokens"),
        "reasoning_tokens": _count(details, "reasoning_tokens"),
    }


def parse_response(body: bytes) -> tuple[VisionResult, int, int]:
    """Read a 200 response; returns the answer text and token counts, or raises
    :class:`VisionError`. Logs the response shape (never its content)."""
    shape, result, code = inspect_response(body)
    log_shape(shape)
    if result is None:
        raise VisionError(code)
    usage = usage_of(body)
    return result, usage["prompt_tokens"] or 0, usage["completion_tokens"] or 0


def _elapsed_ms(started: float) -> int:
    return min(int((time.monotonic() - started) * 1000), 3_600_000)


class DeepSeekVision:
    """Sends one image per call to the configured DeepSeek model."""

    def __init__(
        self,
        config: VisionConfig,
        session: aiohttp.ClientSession | None = None,
        reliability: Reliability | None = None,
    ):
        self._config = config
        self._session = session
        self._own_session = session is None
        self.reliability = reliability or Reliability()

    @property
    def configured(self) -> bool:
        return bool(self._config.api_key)

    @property
    def model(self) -> str:
        return self._config.model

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
                log_shape(ResponseShape(reason="too_large"))
                raise VisionError(ErrorCode.VISION_BAD_RESPONSE)
            return _Reply(response.status, data, response.headers.get("Retry-After"))

    async def analyse(
        self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        """Analyse one prepared JPEG. Raises :class:`VisionError` on any failure.

        ``stop``: checked before every retry; when it returns True (the job was
        cancelled in flight) no further request is sent (Plan §19.4)."""
        if not self.configured:
            raise VisionError(ErrorCode.VISION_NOT_CONFIGURED)
        body = json.dumps(
            build_request(self._config.model, image_jpeg, self._config.max_tokens),
            ensure_ascii=False,
        ).encode("utf-8")
        return await self.send(body, len(image_jpeg) // 1024, stop=stop)

    async def extract(
        self, image_jpeg: bytes, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        """``ImageProcessor.extract`` (Plan §23): pass 1."""
        return await self.analyse(image_jpeg, stop=stop)

    async def review(
        self, image_jpeg: bytes, raw_text: str, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        """``ImageProcessor.review`` (Plan §23): pass 2. The answer text is the JSON as
        returned; it is parsed by :mod:`image_inspector.review.schema`."""
        if not self.configured:
            raise VisionError(ErrorCode.VISION_NOT_CONFIGURED)
        body = json.dumps(
            build_review_request(
                self._config.model, image_jpeg, raw_text, self._config.review_max_tokens
            ),
            ensure_ascii=False,
        ).encode("utf-8")
        return await self.send(body, len(image_jpeg) // 1024, stop=stop)

    async def send(
        self, body: bytes, image_kb: int, *, stop: Callable[[], bool] | None = None
    ) -> VisionResult:
        """POST one Chat Completions request under the retry policy."""
        rel = self.reliability
        policy = rel.policy
        deadline = rel.monotonic() + policy.deadline_seconds
        attempts: list[AttemptUsage] = []
        attempt = 0
        while True:
            attempt += 1
            await self._wait_for_breaker(deadline, attempts)
            if rel.pacer is not None:
                await rel.pacer.wait_turn()
            started = time.monotonic()
            status = 0
            usage: dict[str, int | None] = {}
            retry_after: float | None = None
            try:
                reply = await self._post(body)
                status = reply.status
                usage = usage_of(reply.body)
                retry_after = parse_retry_after(reply.retry_after)
                if status == 200:
                    shape, result, code = inspect_response(reply.body)
                    log_shape(shape)
                    if result is not None:
                        rel.breaker.record_success()
                        self._log("ok", status, attempt, image_kb, started,
                                  usage["prompt_tokens"] or 0, usage["completion_tokens"] or 0,
                                  "none")  # fmt: skip
                        attempts.append(AttemptUsage(attempt, "ok", _elapsed_ms(started), **usage))
                        return VisionResult(result.text, result.truncated, tuple(attempts))
                    kind = _classify(status, shape.reason)
                else:
                    code = _STATUS_CODES.get(status, ErrorCode.VISION_UNAVAILABLE)
                    kind = _classify(status, None)
            except VisionError as exc:
                code, kind = exc.code, "permanent"
            except aiohttp.ClientConnectorError:
                # The connection was never established: nothing was sent.
                code, kind = ErrorCode.VISION_NETWORK, "before_send"
            except TimeoutError:
                code, kind = ErrorCode.VISION_TIMEOUT, "uncertain"
            except aiohttp.ClientError:
                # Broken after the request may have been sent: may have been billed.
                code, kind = ErrorCode.VISION_NETWORK, "uncertain"
            self._log(code.value, status, attempt, image_kb, started, 0, 0, kind)
            attempts.append(AttemptUsage(attempt, code.value, _elapsed_ms(started), **usage))
            if kind in ("rate_limited", "server"):
                rel.breaker.record_failure(retry_after)
            if (
                kind not in RETRYABLE
                or attempt > policy.max_retries
                or (stop is not None and stop())
            ):
                raise VisionError(code, tuple(attempts))
            pause = policy.delay(attempt, rel.rng)
            if retry_after is not None:
                pause = max(pause, retry_after)
            if rel.monotonic() + pause > deadline:
                raise VisionError(code, tuple(attempts))
            await rel.sleep(pause)

    async def _wait_for_breaker(self, deadline: float, attempts: list[AttemptUsage]) -> None:
        """An open breaker pauses the request (it waits; nothing is dropped) until the
        cool-down ends or the pass deadline would be passed."""
        rel = self.reliability
        remaining = rel.breaker.remaining()
        if remaining <= 0:
            return
        if rel.monotonic() + remaining > deadline:
            raise VisionError(ErrorCode.PROVIDER_PAUSED, tuple(attempts))
        await rel.sleep(remaining)

    @staticmethod
    def _log(
        outcome: str,
        status: int,
        attempt: int,
        image_kb: int,
        started: float,
        prompt_tokens: int,
        completion_tokens: int,
        retry_class: str,
    ) -> None:
        log_event(
            logger,
            logging.INFO if outcome == "ok" else logging.WARNING,
            "vision_request",
            outcome=outcome,
            http_status=status,
            attempt=min(attempt, 11),
            retry_class=retry_class,
            image_kb=min(image_kb, 64 * 1024),
            input_units=min(prompt_tokens, 10_000_000),
            output_units=min(completion_tokens, 10_000_000),
            duration_ms=min(int((time.monotonic() - started) * 1000), 3_600_000),
        )
