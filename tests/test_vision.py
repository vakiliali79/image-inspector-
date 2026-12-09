"""DeepSeek vision: free-text request/response handling, rendering and error mapping
(no network: the HTTP call is replaced), and the worker-side image preparation."""

import io
import json
from pathlib import Path

import aiohttp
import pytest
from PIL import Image

from image_inspector.bot import vision_fa
from image_inspector.errors import ErrorCode, VisionError
from image_inspector.pipeline import vision_prep
from image_inspector.vision import client as vc

KEY = "fake-deepseek-key-for-tests-0123456789"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


# ------------------------------------------------------------------ request / response


def test_request_carries_the_image_and_no_json_mode() -> None:
    body = vc.build_request("deepseek-flash", JPEG, 4096)
    assert body["model"] == "deepseek-flash"
    assert "response_format" not in body  # free text, no enforced structure
    content = body["messages"][1]["content"]
    image = next(part for part in content if part["type"] == "image_url")
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
    system = body["messages"][0]["content"]
    for rule in ("Never guess digits", "Persian", "Never state or imply that the receipt"):
        assert rule in system


def _reply(content: object, finish: str = "stop") -> bytes:
    return json.dumps(
        {
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 300},
        }
    ).encode()


PERSIAN = "این تصویر یک رسید بانکی است.\nمبلغ: ۲۱٬۱۲۵٬۰۰۰ ریال\nشمارهٔ پیگیری: ۱۲؟۴ (بخشی ناخوانا)"


def test_plain_persian_text_is_accepted_as_is() -> None:
    result, prompt, completion = vc.parse_response(b"\n\n" + _reply("  " + PERSIAN + "\n"))
    assert result == vc.VisionResult(PERSIAN, truncated=False)
    assert (prompt, completion) == (900, 300)


@pytest.mark.parametrize(
    "content",
    [
        "فقط یک خط",
        "خط اول\n\nخط سوم\n- مورد\n- مورد دیگر",
        '{"not": "the old schema"}',
        "```\nکد\n```",
    ],
)
def test_any_non_empty_text_is_accepted(content: str) -> None:
    result, _, _ = vc.parse_response(_reply(content))
    assert result.text == content


def test_answer_cut_at_the_token_limit_is_kept_and_flagged() -> None:
    result, _, _ = vc.parse_response(_reply(PERSIAN, "length"))
    assert result == vc.VisionResult(PERSIAN, truncated=True)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"not json", ErrorCode.VISION_BAD_RESPONSE),  # broken API envelope
        (b'{"choices": []}', ErrorCode.VISION_BAD_RESPONSE),
        (_reply(None), ErrorCode.VISION_BAD_RESPONSE),  # empty answers
        (_reply(""), ErrorCode.VISION_BAD_RESPONSE),
        (_reply(" \n\t "), ErrorCode.VISION_BAD_RESPONSE),
        (_reply(PERSIAN, "content_filter"), ErrorCode.VISION_REFUSED),
    ],
)
def test_empty_or_broken_responses_are_errors(body: bytes, code: ErrorCode) -> None:
    with pytest.raises(VisionError) as info:
        vc.parse_response(body)
    assert info.value.code is code


# ------------------------------------------------------------------ rendering


def test_multiline_answer_rendered_verbatim_with_disclaimer() -> None:
    rendered = vision_fa.render(vc.VisionResult(PERSIAN), attach_txt=False)
    (message,) = rendered.messages
    assert "مبلغ: ۲۱٬۱۲۵٬۰۰۰ ریال\nشمارهٔ پیگیری: ۱۲؟۴ (بخشی ناخوانا)" in message
    assert message.endswith(vision_fa.DISCLAIMER)
    assert rendered.attachments == []


def test_bidi_controls_removed_and_markup_escaped() -> None:
    text = "نام: " + chr(0x202E) + "abc" + chr(0x2066) + " <i>x</i>"
    (message,) = vision_fa.render(vc.VisionResult(text), attach_txt=False).messages
    assert chr(0x202E) not in message
    assert chr(0x2066) not in message
    assert "&lt;i&gt;x&lt;/i&gt;" in message


def test_long_answer_split_and_very_long_answer_attached() -> None:
    from image_inspector.report.layout import utf16_len

    line = "مقدار: " + "۱۲۳۴۵۶۷۸۹۰ " * 40
    medium = vision_fa.render(vc.VisionResult("\n".join([line] * 30)), attach_txt=False)
    assert 1 < len(medium.messages) <= vision_fa.MAX_MESSAGES
    assert all(utf16_len(m) <= 4096 for m in medium.messages)
    assert medium.txt_reason == "none"
    huge = vision_fa.render(vc.VisionResult("\n".join([line] * 400)), attach_txt=False)
    assert len(huge.messages) == vision_fa.MAX_MESSAGES
    assert huge.txt_reason == "long"
    ((name, data),) = huge.attachments
    assert name == vision_fa.TXT_NAME
    assert data.decode("utf-8").count(line.strip()) == 400  # the file has everything
    assert huge.messages[-1].endswith(vision_fa.DISCLAIMER)


def test_truncated_answer_is_marked() -> None:
    result = vc.VisionResult("متن", truncated=True)
    (message,) = vision_fa.render(result, attach_txt=False).messages
    assert vision_fa.TRUNCATED in message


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
    content = "مبلغ: 987654321 ریال"

    async def fake_post(self: vc.DeepSeekVision, body: bytes) -> vc._Reply:
        return vc._Reply(200, _reply(content))

    monkeypatch.setattr(vc.DeepSeekVision, "_post", fake_post)
    result = await _client().analyse(JPEG)
    assert result.text == content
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
