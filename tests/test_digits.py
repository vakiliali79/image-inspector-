import sys

import pytest
from hypothesis import given
from hypothesis import strategies as st

from image_inspector.report.digits import (
    ARABIC_INDIC_DIGITS,
    ASCII_DIGITS,
    PERSIAN_DIGITS,
    normalize_digits,
)

DIGIT_CODEPOINTS = {ord(c) for c in PERSIAN_DIGITS + ARABIC_INDIC_DIGITS}


def test_digit_tables_are_the_expected_code_points() -> None:
    assert [ord(c) for c in PERSIAN_DIGITS] == list(range(0x06F0, 0x06FA))
    assert [ord(c) for c in ARABIC_INDIC_DIGITS] == list(range(0x0660, 0x066A))
    assert ASCII_DIGITS == "0123456789"


def test_all_twenty_digits_map_to_ascii() -> None:
    assert normalize_digits(PERSIAN_DIGITS) == "0123456789"
    assert normalize_digits(ARABIC_INDIC_DIGITS) == "0123456789"
    for i, (fa, ar) in enumerate(zip(PERSIAN_DIGITS, ARABIC_INDIC_DIGITS, strict=True)):
        assert normalize_digits(fa) == str(i)
        assert normalize_digits(ar) == str(i)


def test_exhaustive_every_non_digit_code_point_is_unchanged() -> None:
    """Every Unicode code point (including lone surrogates) except the 20 digits."""
    others = "".join(chr(cp) for cp in range(sys.maxunicode + 1) if cp not in DIGIT_CODEPOINTS)
    assert len(others) == sys.maxunicode + 1 - 20
    assert normalize_digits(others) == others


# Characters are built with chr() so that no editor or formatter can silently turn
# an escape into an invisible literal character in this source file.
ZWNJ = chr(0x200C)
PRESERVED_CHARS = {
    "ZWNJ": ZWNJ,
    "ZWJ": chr(0x200D),
    "Arabic Yeh (must not become Persian Yeh)": chr(0x064A),
    "Arabic Kaf (must not become Persian Kaf)": chr(0x0643),
    "Persian Yeh": chr(0x06CC),
    "Persian Kaf": chr(0x06A9),
    "Arabic decimal separator": chr(0x066B),
    "Arabic thousands separator": chr(0x066C),
    "Arabic percent sign": chr(0x066A),
    "tatweel": chr(0x0640),
    "fathatan (diacritic)": chr(0x064B),
    "LRM": chr(0x200E),
    "RLM": chr(0x200F),
    "no-break space": chr(0x00A0),
    "presentation form (NFKC would change it)": chr(0xFB8F),
    "percent": "%",
    "full stop": ".",
    "comma": ",",
    "slash": "/",
    "space": " ",
    "tab": "\t",
    "newline": "\n",
}


@pytest.mark.parametrize("char", list(PRESERVED_CHARS.values()), ids=list(PRESERVED_CHARS))
def test_specific_characters_are_preserved(char: str) -> None:
    assert normalize_digits(char) == char


def test_mixed_persian_text_example() -> None:
    word_with_zwnj = "\u0645\u06cc" + ZWNJ + "\u062e\u0648\u0627\u0647\u0645"
    raw = "قیمت ۲۵۰" + chr(0x066B) + "۵ تومان، تخفیف " + chr(0x066A) + "۱۰ — "
    raw += word_with_zwnj + " Total 1405/09/15"
    expected = "قیمت 250" + chr(0x066B) + "5 تومان، تخفیف " + chr(0x066A) + "10 — "
    expected += word_with_zwnj + " Total 1405/09/15"
    assert normalize_digits(raw) == expected
    assert ZWNJ in normalize_digits(raw)


def test_rejects_non_str() -> None:
    with pytest.raises(TypeError):
        normalize_digits(b"123")  # type: ignore[arg-type]


@given(st.text())
def test_property_only_digit_positions_change(text: str) -> None:
    out = normalize_digits(text)
    assert len(out) == len(text)
    for before, after in zip(text, out, strict=True):
        if ord(before) in DIGIT_CODEPOINTS:
            assert after in ASCII_DIGITS
        else:
            assert after == before


@given(st.text())
def test_property_idempotent(text: str) -> None:
    once = normalize_digits(text)
    assert normalize_digits(once) == once


@given(st.text(alphabet=st.sampled_from(PERSIAN_DIGITS + ARABIC_INDIC_DIGITS + ASCII_DIGITS)))
def test_property_digit_only_strings_become_ascii(text: str) -> None:
    out = normalize_digits(text)
    assert out.isascii()
    assert all(c in ASCII_DIGITS for c in out)
