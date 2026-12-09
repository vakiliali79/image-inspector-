"""OCR text rules: normalisation (N1-N5) and script/direction. Pure functions, no engine."""

import pytest

from image_inspector.ocr.normalize import ALL_RULES, NormalizationConfig, normalize
from image_inspector.ocr.script import classify, direction, letter_counts

ZWNJ = chr(0x200C)
LRM, RLM, ALM = chr(0x200E), chr(0x200F), chr(0x061C)
PERSIAN_DIGITS = "".join(chr(0x06F0 + i) for i in range(10))
ARABIC_DIGITS = "".join(chr(0x0660 + i) for i in range(10))
DEFAULT = NormalizationConfig()


# ------------------------------------------------------------------ N1 digits


@pytest.mark.parametrize("digits", [PERSIAN_DIGITS, ARABIC_DIGITS, "0123456789"])
def test_n1_all_digit_scripts_become_ascii(digits: str) -> None:
    text, rules = normalize(f"کد {digits}", DEFAULT)
    assert text == "کد 0123456789"
    assert rules == (() if digits.isascii() else ("N1",))


def test_n1_is_mandatory_even_with_every_optional_rule_off() -> None:
    off = NormalizationConfig(False, False, False, False)
    assert normalize("۱۴۰۳", off) == ("1403", ("N1",))


def test_mixed_digit_scripts_in_one_number() -> None:
    assert normalize("۱٤0۳", DEFAULT)[0] == "1403"


def test_no_other_digit_like_characters_change() -> None:
    # Superscripts and other Nd scripts are not in N1's mapping (only Persian/Arabic-Indic).
    text = "x² ½ ①"
    assert normalize(text, DEFAULT) == (text, ())


# ------------------------------------------------------------------ N2-N5


def test_n2_separators_and_n3_percent() -> None:
    text, rules = normalize("۱۲٬۵۰۰٫۷۵ و ۸۵٪", DEFAULT)
    assert text == "12,500.75 و 85%"
    assert rules == ("N1", "N2", "N3")
    off = NormalizationConfig(n2_separators=False, n3_percent=False)
    assert normalize("۱٫۵٪", off) == ("1٫5٪", ("N1",))


def test_n4_is_off_by_default_and_maps_yeh_kaf_when_on() -> None:
    arabic = "كتاب علي"  # Arabic Kaf U+0643 and Arabic Yeh U+064A
    assert normalize(arabic, DEFAULT) == (arabic, ())
    on = NormalizationConfig(n4_yeh_kaf=True)
    assert normalize(arabic, on) == ("کتاب علی", ("N4",))


def test_n5_strips_only_directional_marks() -> None:
    raw = f"نسخه {LRM}Python{RLM} و {ALM}x"
    assert normalize(raw, DEFAULT) == ("نسخه Python و x", ("N5",))
    keep = NormalizationConfig(n5_strip_marks=False)
    assert normalize(raw, keep) == (raw, ())


def test_zwnj_and_diacritics_are_preserved() -> None:
    raw = f"می{ZWNJ}خواهم کتاب{ZWNJ}ها را بِخوانم ـــ"
    assert normalize(raw, DEFAULT) == (raw, ())


def test_rules_are_reported_in_order_and_known() -> None:
    _, rules = normalize(f"{LRM}۵٪{RLM} كتاب", NormalizationConfig(n4_yeh_kaf=True))
    assert rules == ("N1", "N3", "N4", "N5")
    assert set(rules) <= set(ALL_RULES)


def test_text_raw_is_never_modified() -> None:
    raw = f"{LRM}۱۲۳{RLM}"
    before = str(raw)
    normalize(raw, DEFAULT)
    assert raw == before


# ------------------------------------------------------------------ script / direction


@pytest.mark.parametrize(
    ("text", "script", "dir_"),
    [
        ("سلام دنیا", "persian", "rtl"),
        ("Hello world", "latin", "ltr"),
        ("نسخه Python", "mixed", "rtl"),
        ("Order to شیراز today", "mixed", "ltr"),
        ("۱۲۳ 456", "digits", "ltr"),
        ("— * .", "other", "ltr"),
        ("   ", "none", "ltr"),
        ("", "none", "ltr"),
    ],
)
def test_classify_and_direction(text: str, script: str, dir_: str) -> None:
    assert classify(text) == script
    assert direction(text) == dir_


def test_letter_counts() -> None:
    assert letter_counts("ab سل ۱2") == (2, 2, 2)
