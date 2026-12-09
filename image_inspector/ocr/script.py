"""Script and direction of a piece of text, from its code points (no language model)."""

import unicodedata
from typing import Final, Literal

Script = Literal["persian", "latin", "mixed", "digits", "other", "none"]
Direction = Literal["rtl", "ltr"]

_ARABIC_BLOCKS: Final[tuple[tuple[int, int], ...]] = (
    (0x0600, 0x06FF),  # Arabic (includes Persian letters and digits)
    (0x0750, 0x077F),  # Arabic Supplement
    (0x08A0, 0x08FF),  # Arabic Extended-A
    (0xFB50, 0xFDFF),  # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF),  # Arabic Presentation Forms-B
)


def is_arabic_letter(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _ARABIC_BLOCKS) and unicodedata.category(ch)[0] == "L"


def is_latin_letter(ch: str) -> bool:
    return (ch.isascii() and ch.isalpha()) or (
        unicodedata.category(ch)[0] == "L" and "LATIN" in unicodedata.name(ch, "")
    )


def letter_counts(text: str) -> tuple[int, int, int]:
    """(Arabic-script letters, Latin letters, digits of any script)."""
    arabic = latin = digits = 0
    for ch in text:
        if is_arabic_letter(ch):
            arabic += 1
        elif is_latin_letter(ch):
            latin += 1
        elif unicodedata.category(ch) == "Nd":
            digits += 1
    return arabic, latin, digits


def classify(text: str) -> Script:
    arabic, latin, digits = letter_counts(text)
    if arabic and latin:
        return "mixed"
    if arabic:
        return "persian"
    if latin:
        return "latin"
    if digits:
        return "digits"
    if text.strip():
        return "other"
    return "none"


def direction(text: str) -> Direction:
    """Base direction: RTL when Arabic-script words are at least as many as Latin words.

    Words, not letters: a Persian sentence with one long English name ("نسخه Python")
    has more Latin letters than Persian ones but is still a right-to-left sentence.
    """
    arabic_words = latin_words = 0
    for token in text.split():
        arabic, latin, _ = letter_counts(token)
        if arabic >= latin and arabic:
            arabic_words += 1
        elif latin:
            latin_words += 1
    return "rtl" if arabic_words and arabic_words >= latin_words else "ltr"
