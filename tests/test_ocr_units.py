"""OCR engine helpers without the engine: box mapping, word combination and order,
segmentation and missed-text detection on synthetic images (black bars as "words").

Everything here is engine-free (mocked words, generated images) and runs everywhere.
"""

import random
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from image_inspector.ocr.engine import (
    _BoxMapper,
    _Unrotate,
    bidi_order,
    combine_words,
    count_fragments,
    is_persian_line,
)
from image_inspector.ocr.ink import ink_mask, otsu_threshold, uncovered_bands
from image_inspector.ocr.layout import EngineWord
from image_inspector.ocr.segment import deskew_angle, segment
from image_inspector.ocr.tesseract_capi import Word
from image_inspector.pipeline.ocr_pipeline import config_from_options

ZWNJ = chr(0x200C)

# ------------------------------------------------------------------ box mapping


@pytest.mark.parametrize(("degrees", "transpose"), [
    (90, Image.Transpose.ROTATE_90),
    (180, Image.Transpose.ROTATE_180),
    (270, Image.Transpose.ROTATE_270),
])  # fmt: skip
def test_box_mapper_undoes_rotation_and_scaling(degrees: int, transpose: Image.Transpose) -> None:
    """A dot found in the rotated, scaled image maps back onto the original dot."""
    width, height = 300, 200
    original = Image.new("L", (width, height), 255)
    original.putpixel((40, 150), 0)
    rotated = original.transpose(transpose)
    scaled = rotated.resize((rotated.width * 2, rotated.height * 2), Image.Resampling.NEAREST)
    xs, ys = zip(
        *[
            (x, y)
            for y in range(scaled.height)
            for x in range(scaled.width)
            if scaled.getpixel((x, y)) == 0
        ],
        strict=True,
    )
    box = (min(xs), min(ys), max(xs) + 1, max(ys) + 1)
    mapper = _BoxMapper(
        sx=2.0, sy=2.0, degrees=degrees, work_w=width, work_h=height,
        fx=1.0, fy=1.0, image_w=width, image_h=height,
    )  # fmt: skip
    assert mapper(box) == (40, 150, 41, 151)


def test_box_mapper_undoes_working_downscale_and_clamps() -> None:
    mapper = _BoxMapper(
        sx=1.0, sy=1.0, degrees=0, work_w=100, work_h=50,
        fx=4.0, fy=4.0, image_w=400, image_h=200,
    )  # fmt: skip
    assert mapper((10, 5, 20, 10)) == (40, 20, 80, 40)
    assert mapper((90, 40, 120, 60)) == (360, 160, 400, 200)


@pytest.mark.parametrize("angle", [4.0, -2.5, 0.0])
def test_unrotate_maps_a_dot_back(angle: float) -> None:
    image = Image.new("L", (400, 300), 255)
    image.putpixel((300, 60), 0)
    rotated = image.rotate(angle, fillcolor=255)
    index = next(i for i, v in enumerate(rotated.tobytes()) if v < 128)
    x, y = index % 400, index // 400
    box = _Unrotate(angle, 400, 300)((x, y, x + 1, y + 1))
    assert all(abs(a - b) <= 1 for a, b in zip(box, (300, 60, 301, 61), strict=True))


# ------------------------------------------------------------------ combining readings


def tw(text: str, conf: float, box: tuple[int, int, int, int], *, start: bool = False) -> Word:
    return Word(text, conf, box, line_start=start, block_start=start, language="")


def test_low_confidence_word_swapped_for_clearly_better_reading() -> None:
    primary = [tw("x", 50, (0, 0, 40, 30), start=True), tw("خوب", 95, (50, 0, 90, 30))]
    secondary = [tw("۱۲", 90, (2, 0, 38, 30)), tw("خوب", 94, (50, 0, 90, 30))]
    out = combine_words(primary, secondary, 0.80, 0.05)
    assert [w.text for w in out] == ["۱۲", "خوب"]
    assert out[0].line_start  # flags move to the replacement


def test_confident_word_and_marginal_secondary_are_kept() -> None:
    primary = [tw("good", 90, (0, 0, 40, 30)), tw("x", 60, (50, 0, 90, 30))]
    secondary = [tw("گود", 99, (0, 0, 40, 30)), tw("y", 63, (50, 0, 90, 30))]
    assert [w.text for w in combine_words(primary, secondary, 0.80, 0.05)] == ["good", "x"]


def test_latin_word_in_persian_line_replaced_only_by_confident_persian() -> None:
    primary = [tw("joy", 89, (0, 0, 40, 30)), tw("Telegram", 93, (50, 0, 150, 30))]
    secondary = [tw("رمز", 93, (0, 0, 40, 30)), tw("تلگ", 40, (50, 0, 150, 30))]
    out = combine_words(primary, secondary, 0.80, 0.05, persian_line=True)
    assert [w.text for w in out] == ["رمز", "Telegram"]
    # Not on English lines.
    assert [w.text for w in combine_words(primary, secondary, 0.80, 0.05)] == ["joy", "Telegram"]


def test_is_persian_line() -> None:
    assert is_persian_line([tw("فایل", 90, (0, 0, 1, 1)), tw("report.pdf", 90, (0, 0, 1, 1))])
    assert not is_persian_line([tw("Order", 90, (0, 0, 1, 1)), tw("ID", 90, (0, 0, 1, 1))])


def ew(text: str, x0: int, x1: int) -> EngineWord:
    return EngineWord(text, 0.9, (x0, 0, x1, 30))


def test_bidi_order_keeps_a_consistent_engine_order() -> None:
    words = [ew("شماره", 800, 900), ew("پرواز", 650, 780), ew("IR", 500, 540), ew("742", 550, 620)]
    assert bidi_order(words) == words  # Persian words already right to left


def test_bidi_order_repairs_a_reversed_mixed_line() -> None:
    # Visual (left to right): است  Lenovo Pro  لپ-ZWNJ-تاپ ; the engine returned it reversed.
    engine = [
        ew("است", 0, 60),
        ew("Pro", 220, 300),
        ew("Lenovo", 80, 200),
        ew(f"لپ{ZWNJ}تاپ", 420, 520),
    ]
    assert [w.text for w in bidi_order(engine)] == [f"لپ{ZWNJ}تاپ", "Lenovo", "Pro", "است"]


def test_bidi_order_never_touches_single_script_lines() -> None:
    # A wrong box (spanning neighbours) must not reorder a pure Persian line.
    words = [ew("یک", 790, 820), ew("تمدید", 650, 880), ew("سال", 735, 777)]
    assert bidi_order(words) == words


def test_count_fragments() -> None:
    split = [(0, 0, 100, 30), (110, 2, 300, 31), (0, 60, 300, 90)]
    assert count_fragments(split, 30) == 1
    columns = [(0, 0, 100, 30), (400, 0, 500, 30)]  # a gutter wider than 1.5 lines
    assert count_fragments(columns, 30) == 0


# ------------------------------------------------------------------ synthetic pages


def page(
    lines: list[list[tuple[int, int]]],
    *,
    width: int = 900,
    line_h: int = 24,
    gap: int = 20,
    top: int = 30,
    x_offset: int = 0,
) -> Image.Image:
    """Black bars as words: ``lines`` holds (x, width) per word."""
    height = top * 2 + len(lines) * (line_h + gap)
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    for i, words in enumerate(lines):
        y = top + i * (line_h + gap)
        for x, w in words:
            draw.rectangle((x_offset + x, y, x_offset + x + w - 1, y + line_h - 1), fill=0)
            # Two "dots" above the word, as on Persian letters (must not form a line).
            draw.rectangle((x_offset + x + 4, y - 8, x_offset + x + 7, y - 5), fill=0)
    return image


LINE = [(600, 120), (450, 120), (300, 120), (150, 120)]


def test_segment_finds_lines_and_merges_dots() -> None:
    _, seg = segment(page([LINE] * 4))
    lines = [box for block in seg.blocks for box in block]
    assert len(lines) == 4
    assert seg.angle == 0.0
    assert all(box[0] <= 150 and box[2] >= 719 for box in lines)
    tops = [box[1] for box in lines]
    assert tops == sorted(tops)


def test_segment_separates_columns() -> None:
    left = page([[(50, 120), (200, 120)]] * 3, width=400)
    right = page([[(50, 120), (200, 120)]] * 3, width=400)
    image = Image.new("L", (900, left.height), 255)
    image.paste(left, (0, 0))
    image.paste(right, (500, 0))
    _, seg = segment(image)
    assert len(seg.blocks) == 2
    for block in seg.blocks:
        xs = {box[0] for box in block}
        assert all(x < 400 for x in xs) or all(x >= 500 for x in xs)


@pytest.mark.parametrize("angle", [3.0, -2.0])
def test_deskew_recovers_the_angle(angle: float) -> None:
    image = page([LINE] * 6).rotate(-angle, fillcolor=255, expand=True)
    found = deskew_angle(ink_mask(image))
    assert abs(found - angle) <= 0.3
    _, seg = segment(image)
    assert sum(len(b) for b in seg.blocks) == 6


def test_blank_and_noise_images_yield_no_lines() -> None:
    assert segment(Image.new("L", (500, 400), 255))[1].blocks == ()
    rng = random.Random(7)  # noqa: S311 - reproducible test noise
    noise = Image.frombytes("L", (400, 300), bytes(rng.randrange(256) for _ in range(400 * 300)))
    assert segment(noise)[1].blocks == ()


def test_light_text_on_dark_background() -> None:
    image = Image.eval(page([LINE] * 3), lambda v: 255 - v)
    _, seg = segment(image)
    assert sum(len(b) for b in seg.blocks) == 3


# ------------------------------------------------------------------ missed text


def test_otsu_threshold_separates_two_levels() -> None:
    histogram = [0] * 256
    histogram[20], histogram[230] = 100, 900
    assert 20 <= otsu_threshold(histogram) < 230


def test_uncovered_bands_report_a_line_without_words() -> None:
    image = page([LINE] * 3)
    lines = [box for block in segment(image)[1].blocks for box in block]
    covered = lines[0], lines[2]  # the middle line has no recognised word
    bands = uncovered_bands(image, list(covered), 24)
    assert len(bands) == 1
    top, bottom = bands[0][1], bands[0][3]
    assert lines[1][1] - 6 <= top
    assert bottom <= lines[1][3] + 6
    assert uncovered_bands(image, lines, 24) == []


# ------------------------------------------------------------------ options


def test_config_from_options_validates_types_and_keys() -> None:
    cfg = config_from_options(
        {"tesseract_lib": "/x/lib.so", "tessdata_dir": "/x/td", "target_line_height": 40,
         "combine": False, "tier_confident": 0.9, "n4_yeh_kaf": True}
    )  # fmt: skip
    assert cfg.tesseract_lib == Path("/x/lib.so")
    assert (cfg.target_line_height, cfg.combine, cfg.tiers.confident) == (40, False, 0.9)
    assert cfg.normalization.n4_yeh_kaf
    for bad in (
        {"tessdata_dir": "/x"},
        {"tesseract_lib": "/x", "tessdata_dir": "/x", "unknown": 1},
        {"tesseract_lib": "/x", "tessdata_dir": "/x", "max_side": "big"},
        {"tesseract_lib": "/x", "tessdata_dir": "/x", "combine": 1},
    ):
        with pytest.raises(ValueError, match="OCR option"):
            config_from_options(bad)  # type: ignore[arg-type]
