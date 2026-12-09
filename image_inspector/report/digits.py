"""Digit normalisation: rule N1 of ARCHITECTURE.md section 6.4.

Maps exactly 20 code points to ASCII digits:

* Extended Arabic-Indic (Persian) digits U+06F0..U+06F9 -> "0".."9"
* Arabic-Indic digits U+0660..U+0669 -> "0".."9"

Every other code point is returned unchanged. That includes ZWNJ (U+200C),
ZWJ (U+200D), Arabic/Persian letters (for example U+064A and U+0643 are *not*
converted to U+06CC and U+06A9), the Arabic decimal and thousands separators
(U+066B, U+066C), the Arabic percent sign (U+066A), punctuation and whitespace.
No Unicode normalisation (NFC/NFKC) is applied. The function is idempotent.

This function builds the normalised text view and post-processes generated
report text. It must never be applied to a value shown as printed on the image (`raw`).
"""

from typing import Final

PERSIAN_DIGITS: Final[str] = "۰۱۲۳۴۵۶۷۸۹"
ARABIC_INDIC_DIGITS: Final[str] = "٠١٢٣٤٥٦٧٨٩"
ASCII_DIGITS: Final[str] = "0123456789"

_TABLE: Final[dict[int, str]] = {
    **{ord(ch): ASCII_DIGITS[i] for i, ch in enumerate(PERSIAN_DIGITS)},
    **{ord(ch): ASCII_DIGITS[i] for i, ch in enumerate(ARABIC_INDIC_DIGITS)},
}


def normalize_digits(text: str) -> str:
    """Return `text` with Persian and Arabic-Indic digits replaced by ASCII digits.

    Raises TypeError if `text` is not a `str` (bytes are not decoded implicitly).
    """
    if not isinstance(text, str):
        raise TypeError("normalize_digits expects str")
    return text.translate(_TABLE)
