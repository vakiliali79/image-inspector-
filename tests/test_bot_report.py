"""Phase 6 report in the bot: HTML replies, user settings, the TXT attachment, the
fallback when report generation fails, logs without content, and no persistence."""

from dataclasses import dataclass
from pathlib import Path

import pytest
from aiogram.methods import EditMessageText, SendDocument, SendMessage

from image_inspector.bot import report_fa
from image_inspector.errors import StorageError
from image_inspector.logging_setup import configure_logging
from image_inspector.storage.db import UserSettings
from image_inspector.workers.supervisor import JobOutcome
from tests.support import images
from tests.support.fake_telegram import message_update
from tests.support.ocr import make_result
from tests.support.report_txt import split_txt
from tests.test_bot import META, Factory, Harness, _h, make_harness  # noqa: F401 - fixture
from tests.test_bot_classification import decided
from tests.test_bot_quality import issue, result_with
from tests.test_report_fa import long_ocr

pytestmark = pytest.mark.asyncio

CARD = "4111111111111111"
SECRET_WORD = "محرمانه"


async def run(h: Harness, ocr: object, **outcome: object) -> None:
    h.runner.outcome = JobOutcome(
        "ok",
        metadata=META,
        duration_ms=12,
        ocr=ocr,  # type: ignore[arg-type]
        **outcome,  # type: ignore[arg-type]
    )
    h.session.files["d"] = images.make_image("PNG")
    await h.feed(message_update(document=("d", "image/png", None, "x.png")))


@dataclass(frozen=True)
class Sent:
    text: str
    parse_mode: str | None


def result_calls(h: Harness) -> list[Sent]:
    """The edit that carries the first report message and the replies after it."""
    calls = [c for c in h.session.calls if isinstance(c, EditMessageText | SendMessage)]
    start = max(i for i, c in enumerate(calls) if isinstance(c, EditMessageText))
    out = []
    for call in calls[start:]:
        assert isinstance(call.text, str)
        mode = call.parse_mode
        out.append(Sent(call.text, mode if isinstance(mode, str) else None))
    return out


async def test_report_is_sent_as_html_with_scores_and_text(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    ocr = make_result([[(SECRET_WORD, 0.95), (CARD, 0.95), ("<b>", 0.95)]])
    await run(h, ocr, quality=result_with(issue("blur", "possible")), classification=decided())
    calls = result_calls(h)
    assert len(calls) == 1
    assert calls[0].parse_mode == "HTML"
    text = calls[0].text
    assert text.startswith("✅ متن تصویر استخراج شد.")
    assert "امتیازها (تخمینی)" in text
    assert SECRET_WORD in text
    assert CARD in text
    assert "&lt;b&gt;" in text
    assert report_fa.SAFETY in text
    assert h.session.sent(SendDocument) == []
    err = capsys.readouterr().err
    line = next(x for x in err.splitlines() if '"event":"report_built"' in x)
    for fragment in ('"detail":"short"', '"messages":1', '"txt":"none"'):
        assert fragment in line
    for secret in (SECRET_WORD, CARD, "امتیاز", "invoice"):
        assert secret not in err
    assert h.job_dirs() == []


async def test_full_detail_and_attach_txt_settings_are_used(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await h.ctx.db.set_settings(
        h.user_key(), UserSettings(detail="full", attach_txt=True, low_conf_list=True)
    )
    ocr = make_result([[("سلام", 0.95), ("دنیا", 0.70)]])
    await run(h, ocr, quality=result_with(), classification=decided())
    text = result_calls(h)[0].text
    assert "خلاصهٔ متن" in text
    assert "• خطوط: 1 | کلمات: 2" in text  # full detail
    assert "خطوط نامطمئن" in text
    assert h.session.documents
    name, data, caption = h.session.documents[0]
    assert name == report_fa.TXT_NAME
    assert caption == report_fa.TXT_CAPTION
    txt = data.decode("utf-8")
    assert txt.startswith(report_fa.TITLE)
    assert "سلام" in txt
    assert "دنیا(?)" in txt


async def test_long_report_sends_summary_and_txt(
    make_harness: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    ocr = long_ocr(400)
    await run(h, ocr, quality=result_with(), classification=decided())
    calls = result_calls(h)
    assert 1 <= len(calls) <= report_fa.MAX_MESSAGES
    assert all(c.parse_mode == "HTML" for c in calls)
    assert all(len(c.text.encode("utf-16-le")) // 2 <= 4096 for c in calls)
    assert report_fa.TXT_NAME in calls[-1].text
    (name, data, _caption), *_ = h.session.documents
    assert name == report_fa.TXT_NAME
    parts = split_txt(data)
    words = [w.text_norm for line in ocr.lines for w in line.words]
    assert parts.report.split()[-len(words) :] == words
    assert parts.norm == [line.text_norm for line in ocr.lines]
    assert parts.raw == [line.text_raw for line in ocr.lines]
    assert '"txt":"long"' in capsys.readouterr().err


async def test_report_failure_falls_back_to_the_phase5_reply(
    make_harness: Factory,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)

    def broken(*args: object, **kwargs: object) -> object:
        raise ValueError(SECRET_WORD)

    monkeypatch.setattr(report_fa, "render", broken)
    ocr = make_result([[("سلام", 0.95)]])
    before = ocr.to_json()
    await run(h, ocr, quality=result_with(), classification=decided())
    calls = result_calls(h)
    assert calls[0].parse_mode is None  # plain Phase 5 reply
    assert calls[0].text.startswith("✅ متن تصویر استخراج شد.")
    assert "سلام" in calls[0].text
    assert ocr.to_json() == before  # the OCR result was not touched
    err = capsys.readouterr().err
    assert '"event":"report_failed"' in err
    assert '"error_type":"ValueError"' in err
    assert SECRET_WORD not in err


async def test_settings_storage_error_uses_defaults(
    make_harness: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await _h(make_harness)

    async def failing(user_key: str) -> UserSettings:
        raise StorageError("down")

    monkeypatch.setattr(h.ctx.db, "get_settings", failing)
    await run(h, make_result([[("سلام", 0.95)]]), quality=result_with())
    calls = result_calls(h)
    assert calls[0].parse_mode == "HTML"
    assert "• خطوط:" not in calls[0].text  # default: short
    assert h.session.documents == []


async def test_document_send_failure_keeps_the_messages(make_harness: Factory) -> None:
    h = await _h(make_harness)
    h.session.fail_methods.add(SendDocument)
    await run(h, long_ocr(400), quality=result_with())
    calls = result_calls(h)
    assert calls[0].text.startswith("✅ متن تصویر استخراج شد.")
    assert h.job_dirs() == []


async def test_ocr_disabled_reply_is_unchanged(make_harness: Factory) -> None:
    h = await _h(make_harness)
    await run(h, None)
    calls = result_calls(h)
    assert calls[0].parse_mode is None
    assert calls[0].text.startswith("✅ تصویر دریافت و بررسی اولیه شد.")


async def test_nothing_is_persisted(make_harness: Factory, tmp_path: Path) -> None:
    h = await _h(make_harness)
    await h.ctx.db.set_settings(h.user_key(), UserSettings(attach_txt=True))
    before = {p for p in tmp_path.rglob("*") if p.is_file()}
    ocr = make_result([[(SECRET_WORD, 0.95), (CARD, 0.95)]])
    await run(h, ocr, quality=result_with(), classification=decided())
    assert h.session.documents  # a TXT was sent ...
    after = {p for p in tmp_path.rglob("*") if p.is_file()}
    new = after - before
    assert not any(p.suffix == ".txt" for p in after)  # ... but never written to disk
    assert h.job_dirs() == []
    for path in after:
        data = path.read_bytes()
        assert CARD.encode() not in data, path.name
        assert SECRET_WORD.encode() not in data, path.name
    assert all(p.parent.name != "jobs" for p in new)


async def test_txt_document_carries_exact_raw_and_norm_sections(
    make_harness: Factory, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    h = await _h(make_harness)
    configure_logging(h.ctx.settings)
    await h.ctx.db.set_settings(h.user_key(), UserSettings(attach_txt=True))
    ocr = make_result([[(SECRET_WORD, 0.95), ("۱۲۳۴", 0.95), ("Card", 0.95), (CARD, 0.95)]])
    await run(h, ocr, quality=result_with(), classification=decided())
    (name, data, _caption), *_ = h.session.documents
    assert name == report_fa.TXT_NAME
    parts = split_txt(data)
    assert parts.raw == [f"{SECRET_WORD} ۱۲۳۴ Card {CARD}"]  # exactly text_raw
    assert parts.norm == [f"{SECRET_WORD} 1234 Card {CARD}"]
    for message in (c.text for c in result_calls(h)):
        assert report_fa.RAW_TITLE not in message  # the Telegram report is unchanged
    err = capsys.readouterr().err
    for secret in (SECRET_WORD, CARD, "۱۲۳۴", report_fa.RAW_TITLE):
        assert secret not in err
    for path in (p for p in tmp_path.rglob("*") if p.is_file()):
        assert CARD.encode() not in path.read_bytes(), path.name
    assert h.job_dirs() == []
