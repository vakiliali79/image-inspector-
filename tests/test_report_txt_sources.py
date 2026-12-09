"""Phase 6 TXT: the two verbatim OCR text sections at the end of ``image-report.txt``.

"Normalized OCR Text (text_norm)" comes first, then "Raw OCR Text (text_raw)". Each has one
line per OCR line, in reading order, exactly as the OCR stage produced it. The raw section
is never normalised, cleaned, escaped or marked. The Telegram messages do not change.
"""

import pytest

from image_inspector.bot import report_fa as rfa
from image_inspector.ocr.result import OcrResult
from image_inspector.report import layout as lo
from tests.support.ocr import make_result
from tests.support.report_txt import split_txt
from tests.test_bot_classification import decided
from tests.test_bot_quality import result_with
from tests.test_report_fa import long_ocr, report, shown

RLM = chr(0x200F)
LRM = chr(0x200E)
ZWNJ = chr(0x200C)
RLE, PDF = chr(0x202B), chr(0x202C)
FSI, PDI = chr(0x2068), chr(0x2069)
KASHIDA = chr(0x0640)
FATHA = chr(0x064E)
ARABIC_YEH, ARABIC_KAF = chr(0x064A), chr(0x0643)
LINE_SEP = chr(0x2028)


def tricky() -> OcrResult:
    """Persian, English and everything N1-N5, the bidi clean-up or HTML would touch."""
    return make_result(
        [
            [("فاکتور", 0.96), ("Invoice", 0.96), ("No.", 0.95), ("۱۲۳۴", 0.95)],
            [("مبلغ:", 0.95), ("۲٬۵۰۰٬۰۰۰", 0.90), ("ریال", 0.95), ("٪۹", 0.92)],
            [(f"{RLM}تاریخ{LRM}", 0.95), (f"{RLE}1403/05/12{PDF}", 0.93), (f"{FSI}A&B{PDI}", 0.9)],
            [(f"می{ZWNJ}شود", 0.95), (f"کـ{KASHIDA}تاب", 0.9), (f"دَ{FATHA}رس", 0.9)],
            [(f"{ARABIC_YEH}{ARABIC_KAF}", 0.95), ("<b>&amp;</b>", 0.95), ("(?)", 0.95)],
            [("[ناخوانا]", 0.95), ("😀", 0.95), (f"x{LINE_SEP}y", 0.95)],
            [("کم", 0.70), ("Low", 0.65)],  # low confidence: no (?) in the sections
            [("لغ", 0.10), ("zz", 0.05)],  # unreadable: raw text still given verbatim
        ]
    )


def txt_of(ocr: OcrResult | None, **kwargs: object) -> bytes:
    rendered = rfa.render(report(ocr, **kwargs), attach_txt=True)  # type: ignore[arg-type]
    assert rendered.txt is not None
    return rendered.txt


def test_both_sections_present_labelled_and_in_order() -> None:
    ocr = tricky()
    data = txt_of(ocr)
    text = data.decode("utf-8")
    norm_at = text.index(rfa.NORM_TITLE)
    raw_at = text.index(rfa.RAW_TITLE)
    end_at = text.index(rfa.RAW_END)
    assert text.index(rfa.SAFETY) < text.index("📝 متن استخراج") < norm_at < raw_at < end_at
    assert text.split("\n").count(rfa.NORM_TITLE) == 1
    assert text.split("\n").count(rfa.RAW_TITLE) == 1
    assert rfa.NORM_TITLE == "Normalized OCR Text (text_norm)"
    assert rfa.RAW_TITLE == "Raw OCR Text (text_raw)"
    parts = split_txt(data)  # strict layout: rules, titles, notes, counts, end marker
    assert parts.count == f"lines: {len(ocr.lines)}"


def test_raw_section_is_exactly_text_raw() -> None:
    ocr = tricky()
    data = txt_of(ocr)
    raw = [line.text_raw for line in ocr.lines]
    expected = "\n".join(
        [rfa.RULE, rfa.RAW_TITLE, rfa.RAW_NOTE, f"lines: {len(raw)}", rfa.SUBRULE, *raw]
    )
    expected += f"\n{rfa.RULE}\n{rfa.RAW_END}\n"
    assert data.endswith(expected.encode("utf-8"))  # byte-for-byte as UTF-8
    parts = split_txt(data)
    assert parts.raw == raw  # character-for-character, line by line
    joined = "\n".join(parts.raw)
    for kept in ("۱۲۳۴", "۲٬۵۰۰٬۰۰۰", "٪۹", RLM, LRM, RLE, PDF, FSI, PDI, ZWNJ, KASHIDA,
                 FATHA, ARABIC_YEH, ARABIC_KAF, "<b>&amp;</b>", "😀", LINE_SEP):  # fmt: skip
        assert kept in joined, hex(ord(kept[0]))
    assert "&lt;" not in joined  # not escaped
    assert "کم(?)" not in joined  # no uncertainty marks added
    assert parts.raw[-1] == "لغ zz"  # unreadable line: what OCR returned, not [ناخوانا]


def test_raw_and_norm_differ_where_rules_applied() -> None:
    ocr = tricky()
    parts = split_txt(txt_of(ocr))
    assert parts.norm == [line.text_norm for line in ocr.lines]
    assert parts.norm != parts.raw  # the pipeline's normalisation is visible
    assert "1234" in parts.norm[0]
    assert "۱۲۳۴" in parts.raw[0]
    assert parts.norm[1] == "مبلغ: 2,500,000 ریال %9"
    assert ZWNJ in parts.norm[3]  # N1-N5 keep ZWNJ
    assert ARABIC_YEH in parts.norm[4]  # N4 (Yeh/Kaf) is off: unchanged
    assert RLM not in parts.norm[2]  # N5 removed the marks in text_norm itself


def test_sections_do_not_change_the_rest_of_the_report_or_the_messages() -> None:
    ocr = tricky()
    rep = report(ocr, result_with(), decided())
    rendered = rfa.render(rep, attach_txt=True)
    assert rendered.messages == rfa.render(rep).messages
    for message in rendered.messages:
        assert rfa.NORM_TITLE not in message
        assert rfa.RAW_TITLE not in message
    assert rendered.txt is not None
    parts = split_txt(rendered.txt)
    assert parts.report + "\n" == lo.to_txt(rfa.TITLE, rfa.report_lines(rep)).decode("utf-8")


def test_inputs_unchanged_and_output_deterministic() -> None:
    ocr = tricky()
    before = ocr.to_json()
    first = txt_of(ocr, detail="full")
    assert first == txt_of(ocr, detail="full")
    assert ocr.to_json() == before


def test_empty_text() -> None:
    parts = split_txt(txt_of(make_result([])))
    assert parts.count == "lines: 0 (no text found)"
    assert parts.norm == []
    assert parts.raw == []


def test_ocr_disabled() -> None:
    parts = split_txt(txt_of(None))
    assert parts.count == "lines: 0 (OCR did not run)"
    assert parts.norm == []
    assert parts.raw == []


def test_mixed_persian_english_lines() -> None:
    ocr = make_result(
        [
            [("Total", 0.95), ("جمع", 0.95), ("۱۰۰", 0.95), ("USD", 0.95)],
            [("Hello", 0.95), ("سلام", 0.95), ("world", 0.95)],
            [("2024", 0.95), ("سال", 0.95)],
        ]
    )
    parts = split_txt(txt_of(ocr))
    assert parts.raw == [line.text_raw for line in ocr.lines]
    assert parts.norm == [line.text_norm for line in ocr.lines]
    assert parts.norm[0] == "Total جمع 100 USD"
    assert parts.raw[0] == "Total جمع ۱۰۰ USD"
    assert parts.raw[1] == parts.norm[1] == "Hello سلام world"


def test_long_report_txt_has_both_sections() -> None:
    ocr = long_ocr(400)
    rendered = rfa.render(report(ocr))
    assert rendered.txt_reason == "long"
    assert rendered.txt is not None
    parts = split_txt(rendered.txt)
    assert len(parts.raw) == len(parts.norm) == 400
    assert len(rendered.txt) < rfa.TXT_MAX_BYTES
    assert rfa.RAW_TITLE not in shown(rendered)


def test_oversized_txt_omits_the_sections_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    ocr = tricky()
    monkeypatch.setattr(rfa, "TXT_MAX_BYTES", 100)
    rendered = rfa.render(report(ocr), attach_txt=True)
    assert rendered.txt is not None
    text = rendered.txt.decode("utf-8")
    assert rfa.SOURCE_OMITTED in text
    assert rfa.RAW_TITLE + "\n" not in text  # no partial raw section
    assert ocr.lines[0].text_raw not in text
    assert rendered.messages == rfa.render(report(ocr)).messages
