"""Integration tests that execute the REAL OCR engine (Tesseract 5.3.4 + tessdata models).

Marked ``requires_ocr_engine``: skipped, with the reason shown by ``pytest -rs``, when
the library or models are not installed (they are in the Docker test image; locally set
II_TEST_TESSERACT_LIB and II_TEST_TESSDATA_DIR). Every other OCR test uses fakes.

Fixtures (tests/fixtures/ocr) are rendered deterministically by
``python -m tools.ocr_bench.fixtures`` with OFL fonts; ``expected.json`` holds the
ground truth and the SHA-256 of each PNG. Assertions use character error rates and
specific facts, not exact strings, where OCR can legitimately differ by a character.
"""

import hashlib
import json
import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from image_inspector.ocr.engine import OcrConfig, TesseractOcr
from image_inspector.ocr.result import OcrResult
from tests.ocr_engine import ENGINE, requires_ocr_engine

pytestmark = requires_ocr_engine

FIXTURES = Path(__file__).parent / "fixtures" / "ocr"
EXPECTED: dict[str, dict[str, object]] = json.loads(
    (FIXTURES / "expected.json").read_text(encoding="utf-8")
)
ZWNJ = chr(0x200C)


@pytest.fixture(scope="module")
def engine() -> Iterator[TesseractOcr]:
    assert ENGINE is not None
    ocr = TesseractOcr(OcrConfig(tesseract_lib=ENGINE.lib, tessdata_dir=ENGINE.tessdata))
    yield ocr
    ocr.close()


def load(name: str) -> Image.Image:
    with Image.open(FIXTURES / f"{name}.png") as image:
        return image.convert("RGB")


def expected_lines(name: str) -> list[str]:
    lines = EXPECTED[name]["lines"]
    assert isinstance(lines, list)
    return [str(x) for x in lines]


def cer(reference: str, hypothesis: str) -> float:
    previous = list(range(len(hypothesis) + 1))
    for i, a in enumerate(reference, 1):
        current = [i]
        for j, b in enumerate(hypothesis, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1] / max(1, len(reference))


def norm_digits(text: str) -> str:
    table = {0x06F0 + i: 0x30 + i for i in range(10)}
    return text.translate(table)


def page_text(result: OcrResult) -> str:
    return "\n".join(line.text_norm for line in result.lines)


def assert_boxes_valid(result: OcrResult) -> None:
    w, h = result.image_width, result.image_height
    for line in result.lines:
        assert 0 <= line.box[0] < line.box[2] <= w
        assert 0 <= line.box[1] < line.box[3] <= h
        for word in line.words:
            assert 0 <= word.box[0] <= word.box[2] <= w
            assert 0 <= word.box[1] <= word.box[3] <= h
            assert 0.0 <= word.confidence <= 1.0
        assert 0.0 <= line.min_confidence <= line.confidence <= 1.0


def test_fixture_files_match_their_checksums() -> None:
    for name, spec in EXPECTED.items():
        digest = hashlib.sha256((FIXTURES / f"{name}.png").read_bytes()).hexdigest()
        assert digest == spec["sha256"], name


def test_english(engine: TesseractOcr) -> None:
    result = engine.recognise(load("en_lines"))
    assert [ln.text_norm for ln in result.lines] == expected_lines("en_lines")
    assert result.dominant_direction == "ltr"
    assert all(ln.direction == "ltr" and ln.script == "latin" for ln in result.lines)
    assert all(ln.tier == "confident" for ln in result.lines)
    assert result.layout == "lines"
    assert_boxes_valid(result)
    # Lines are top to bottom and every word lies inside its line.
    tops = [ln.box[1] for ln in result.lines]
    assert tops == sorted(tops)
    for ln in result.lines:
        for word in ln.words:
            assert ln.box[0] <= word.box[0]
            assert word.box[2] <= ln.box[2]


def test_persian_rtl_with_zwnj_and_digits(engine: TesseractOcr) -> None:
    result = engine.recognise(load("fa_lines"))
    reference = norm_digits("\n".join(expected_lines("fa_lines")))
    assert cer(reference, page_text(result)) <= 0.05
    assert len(result.lines) == 3
    assert result.dominant_direction == "rtl"
    assert all(ln.direction == "rtl" for ln in result.lines)
    assert result.lines[0].text_norm == "گزارش بازدید از کارخانه"
    assert f"می{ZWNJ}رویم" in result.lines[2].text_raw  # ZWNJ preserved
    # Numbers are either read correctly or not presented as confident (a disputed or
    # low-confidence reading); digits in text_norm are ASCII.
    numbers = [w for w in result.lines[1].words if any(c.isdigit() for c in w.text_norm)]
    assert numbers
    for word in numbers:
        assert word.text_norm in {"15", "1403"} or word.tier != "confident", word
        assert word.text_norm.isascii()
    assert_boxes_valid(result)


def test_persian_digits_normalised_to_ascii(engine: TesseractOcr) -> None:
    result = engine.recognise(load("fa_digits"))
    (line,) = result.lines
    assert "1234567890" in line.text_norm
    assert "۱۲۳۴۵۶۷۸۹۰" in line.text_raw  # the original is kept as extracted
    assert "N1" in line.applied_rules
    assert not any("۰" <= ch <= "۹" for ch in line.text_norm)


def test_mixed_persian_english_logical_order(engine: TesseractOcr) -> None:
    result = engine.recognise(load("mixed_lines"))
    first = result.lines[0]
    assert first.text_norm == "نسخه جدید Python روی سرور نصب شد"
    assert first.script == "mixed"
    assert first.direction == "rtl"
    assert "N5" in first.applied_rules  # LRM/RLM around "Python" removed in text_norm
    reference = norm_digits("\n".join(expected_lines("mixed_lines")))
    assert cer(reference, page_text(result)) <= 0.08


def test_two_columns_read_right_column_first(engine: TesseractOcr) -> None:
    result = engine.recognise(load("two_columns_fa"))
    assert [ln.text_norm for ln in result.lines] == expected_lines("two_columns_fa")
    assert len(result.blocks) >= 2
    first_block = result.blocks[result.lines[0].block]
    last_block = result.blocks[result.lines[-1].block]
    assert first_block.box[0] > last_block.box[2]  # right column before left column


@pytest.mark.parametrize(
    ("degrees", "transpose"),
    [
        (90, Image.Transpose.ROTATE_270),  # turned clockwise; corrected by 90 CCW
        (180, Image.Transpose.ROTATE_180),
        (270, Image.Transpose.ROTATE_90),
    ],
)
@pytest.mark.parametrize("name", ["fa_lines", "en_lines"])
def test_rotated_pages_are_corrected(
    engine: TesseractOcr, name: str, degrees: int, transpose: Image.Transpose
) -> None:
    upright = engine.recognise(load(name))
    result = engine.recognise(load(name).transpose(transpose))
    assert result.orientation_degrees == degrees
    assert result.orientation_source in {"osd", "osd_rotated"}
    assert cer(page_text(upright), page_text(result)) <= 0.05
    # Boxes are in the frame of the image as given (rotated), not of the corrected one.
    assert (result.image_width, result.image_height) == load(name).transpose(transpose).size
    assert_boxes_valid(result)


def test_blank_image_has_no_text(engine: TesseractOcr) -> None:
    result = engine.recognise(Image.new("RGB", (800, 600), "white"))
    assert not result.text_detected
    assert result.lines == ()
    assert result.unreadable == ()


def test_noise_is_not_turned_into_text(engine: TesseractOcr) -> None:
    rng = random.Random(11)  # noqa: S311 - reproducible test noise
    noise = Image.frombytes("L", (640, 480), bytes(rng.randrange(256) for _ in range(640 * 480)))
    result = engine.recognise(noise.convert("RGB"))
    assert all(ln.tier != "confident" for ln in result.lines)


def test_unreadable_text_is_marked_not_guessed(engine: TesseractOcr) -> None:
    result = engine.recognise(load("unreadable_fa"))
    # Ink is there, so something is reported; nothing may be presented as confident text.
    assert result.lines or result.unreadable
    assert all(ln.tier == "unreadable" for ln in result.lines)
    assert result.stats.unreadable_regions >= len(result.lines)
    assert all(u.reason in {"low_confidence", "not_recognised"} for u in result.unreadable)


def test_large_image_is_reduced_and_boxes_mapped_back(engine: TesseractOcr) -> None:
    small = load("en_lines")
    big = small.resize((small.width * 4, small.height * 4), Image.Resampling.LANCZOS)
    result = engine.recognise(big)
    assert [ln.text_norm for ln in result.lines] == expected_lines("en_lines")
    assert (result.image_width, result.image_height) == big.size
    first_small = engine.recognise(small).lines[0].box
    first_big = result.lines[0].box
    for a, b in zip(first_small, first_big, strict=True):
        assert abs(a * 4 - b) <= 24


def test_result_round_trips_through_json(engine: TesseractOcr) -> None:
    result = engine.recognise(load("mixed_lines"))
    data = json.loads(json.dumps(result.to_json(), ensure_ascii=True))
    assert OcrResult.from_json(data) == result
