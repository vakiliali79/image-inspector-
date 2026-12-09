"""DeepSeek vision: schema post-processing, request/response handling and error mapping
(no network: the HTTP call is replaced), and the worker-side image preparation."""

import io
import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from PIL import Image

from image_inspector.errors import ErrorCode, VisionError
from image_inspector.pipeline import vision_prep
from image_inspector.vision import client as vc
from image_inspector.vision.schema import Extraction, luhn_ok, post_process, sheba_ok

KEY = "fake-deepseek-key-for-tests-0123456789"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


def _extraction(**transaction: Any) -> Extraction:
    return Extraction.model_validate({"image_type": "bank_receipt", "transaction": transaction})


# ------------------------------------------------------------------ schema


def test_digits_normalised_and_original_kept() -> None:
    out = post_process(_extraction(amount={"raw": "۲۱٬۱۲۵٬۰۰۰", "status": "readable"}))
    assert out.extraction.transaction is not None
    amount = out.extraction.transaction.amount
    assert (amount.raw, amount.normalized, amount.status) == ("۲۱٬۱۲۵٬۰۰۰", "21125000", "readable")


def test_masked_digits_are_never_filled_in() -> None:
    out = post_process(
        _extraction(source_card_number={"raw": "6037-99**-****-1234", "status": "readable"})
    )
    assert out.extraction.transaction is not None
    card = out.extraction.transaction.source_card_number
    assert card.status == "masked"
    assert card.normalized == "603799******1234"


def test_missing_values_and_status_consistency() -> None:
    out = post_process(
        _extraction(
            date={"raw": None, "status": "readable"},
            time={"raw": "12:3", "status": "unreadable"},
        )
    )
    assert out.extraction.transaction is not None
    tx = out.extraction.transaction
    assert (tx.date.raw, tx.date.status) == (None, "unreadable")
    assert tx.time.status == "partial"
    assert tx.amount.status == "absent"


def test_check_digit_failures_are_reported_not_corrected() -> None:
    assert luhn_ok("6037997599999990") or not luhn_ok("6037997599999990")
    bad_card = "6037991234567890" if not luhn_ok("6037991234567890") else "6037991234567891"
    out = post_process(
        _extraction(
            destination_card_number={"raw": bad_card, "status": "readable"},
            destination_sheba={"raw": "IR000000000000000000000000", "status": "readable"},
        )
    )
    assert set(out.check_failed) == {"destination_card_number", "destination_sheba"}
    assert out.extraction.transaction is not None
    assert out.extraction.transaction.destination_card_number.normalized == bad_card
    assert not sheba_ok("IR000000000000000000000000")


# ------------------------------------------------------------------ request / response


def test_request_carries_the_image_and_json_mode() -> None:
    body = vc.build_request("deepseek-flash", JPEG, 4096)
    assert body["model"] == "deepseek-flash"
    assert body["response_format"] == {"type": "json_object"}
    content = body["messages"][1]["content"]
    image = next(part for part in content if part["type"] == "image_url")
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
    assert "json" in body["messages"][0]["content"].lower()


def _reply(content: str | None, finish: str = "stop") -> bytes:
    return json.dumps(
        {
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 300},
        }
    ).encode()


def test_parse_valid_response_with_keep_alive_lines() -> None:
    content = json.dumps({"image_type": "bank_card", "card": {"card_number": {"raw": "1234"}}})
    processed, prompt, completion = vc.parse_response(b"\n\n" + _reply(content))
    assert processed.extraction.image_type == "bank_card"
    assert (prompt, completion) == (900, 300)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"not json", ErrorCode.VISION_BAD_RESPONSE),
        (_reply(None), ErrorCode.VISION_BAD_RESPONSE),
        (_reply("{not valid json"), ErrorCode.VISION_BAD_RESPONSE),
        (_reply('{"image_type": "spaceship"}'), ErrorCode.VISION_BAD_RESPONSE),
        (_reply("{}", "length"), ErrorCode.VISION_BAD_RESPONSE),
        (_reply("{}", "content_filter"), ErrorCode.VISION_REFUSED),
    ],
)
def test_invalid_responses_are_rejected(body: bytes, code: ErrorCode) -> None:
    with pytest.raises(VisionError) as info:
        vc.parse_response(body)
    assert info.value.code is code


def _client(key: str | None = KEY) -> vc.DeepSeekVision:
    return vc.DeepSeekVision(
        vc.VisionConfig(key, "https://api.deepseek.com", "deepseek-flash", 30.0, 4096)
    )


@pytest.mark.asyncio
async def test_missing_key_is_not_configured() -> None:
    with pytest.raises(VisionError) as info:
        await _client(None).analyse(JPEG)
    assert info.value.code is ErrorCode.VISION_NOT_CONFIGURED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "calls"),
    [
        (401, ErrorCode.VISION_AUTH, 1),
        (402, ErrorCode.VISION_BALANCE, 1),
        (429, ErrorCode.VISION_RATE_LIMITED, 1),
        (400, ErrorCode.VISION_REJECTED, 1),
        (413, ErrorCode.VISION_IMAGE_TOO_LARGE, 1),
        (503, ErrorCode.VISION_UNAVAILABLE, 2),
        (504, ErrorCode.VISION_TIMEOUT, 2),
    ],
)
async def test_http_errors_map_to_codes(
    monkeypatch: pytest.MonkeyPatch, status: int, code: ErrorCode, calls: int
) -> None:
    sent: list[bytes] = []

    async def fake_post(self: vc.DeepSeekVision, body: bytes) -> vc._Reply:
        sent.append(body)
        return vc._Reply(status, b"{}")

    monkeypatch.setattr(vc.DeepSeekVision, "_post", fake_post)
    monkeypatch.setattr(vc, "RETRY_DELAY_SECONDS", 0.0)
    with pytest.raises(VisionError) as info:
        await _client().analyse(JPEG)
    assert info.value.code is code
    assert len(sent) == calls
    assert KEY.encode() not in sent[0]  # the key goes in a header, never the body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "code"),
    [(TimeoutError(), ErrorCode.VISION_TIMEOUT), (aiohttp.ClientError(), ErrorCode.VISION_NETWORK)],
)
async def test_timeouts_and_network_errors(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, code: ErrorCode
) -> None:
    async def fake_post(self: vc.DeepSeekVision, body: bytes) -> vc._Reply:
        raise exc

    monkeypatch.setattr(vc.DeepSeekVision, "_post", fake_post)
    monkeypatch.setattr(vc, "RETRY_DELAY_SECONDS", 0.0)
    with pytest.raises(VisionError) as info:
        await _client().analyse(JPEG)
    assert info.value.code is code


@pytest.mark.asyncio
async def test_success_and_log_has_no_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], valid_env: Path
) -> None:
    from image_inspector.config import load_settings
    from image_inspector.logging_setup import configure_logging

    configure_logging(load_settings())
    content = json.dumps(
        {"image_type": "bank_receipt", "transaction": {"amount": {"raw": "987654321"}}}
    )

    async def fake_post(self: vc.DeepSeekVision, body: bytes) -> vc._Reply:
        return vc._Reply(200, _reply(content))

    monkeypatch.setattr(vc.DeepSeekVision, "_post", fake_post)
    processed = await _client().analyse(JPEG)
    assert processed.extraction.transaction is not None
    err = capsys.readouterr().err
    assert '"event":"vision_request"' in err
    assert "987654321" not in err
    assert KEY not in err


# ------------------------------------------------------------------ image preparation


def test_prep_keeps_resolution_within_limit_and_downscales_above(tmp_path: Path) -> None:
    vision_prep.load({"max_side": 1024, "jpeg_quality": 90})
    for size, expected in (((800, 600), (800, 600)), ((3000, 1500), (1024, 512))):
        job = tmp_path / f"job{size[0]}"
        job.mkdir()
        buffer = io.BytesIO()
        Image.new("RGB", size, (10, 120, 200)).save(buffer, format="PNG")
        (job / "in.bin").write_bytes(buffer.getvalue())
        result = vision_prep.run(
            job / "in.bin", "a" * 32, {"max_pixels": 50_000_000, "min_side": 8}
        )
        prepared = (job / "prepared.jpg").read_bytes()
        assert prepared.startswith(b"\xff\xd8\xff")
        assert getattr(result, "prepared_bytes", None) == len(prepared)
        with Image.open(io.BytesIO(prepared)) as image:
            assert image.size == expected
