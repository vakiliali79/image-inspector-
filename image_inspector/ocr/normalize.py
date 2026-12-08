"""``text_norm`` rules (ARCHITECTURE §6.4). ``text_raw`` is never modified.

Rules, applied in this order (``applied_rules`` records which ones changed the text):

==== ============================================================================ =========
Rule Mapping                                                                      Default
==== ============================================================================ =========
N0   Visual-to-logical conversion                                                 absent
N1   Persian U+06F0-U+06F9 and Arabic-Indic U+0660-U+0669 digits -> ASCII 0-9    mandatory
N2   Arabic decimal separator U+066B -> ``.``; thousands separator U+066C -> ``,``  on
N3   Arabic percent sign U+066A -> ``%``                                          on
N4   Arabic Yeh U+064A -> Persian Yeh U+06CC; Arabic Kaf U+0643 -> Persian Kaf    off
     U+06A9
N5   Remove the directional marks the engine inserts around runs (LRM U+200E,     on
     RLM U+200F, ALM U+061C)
==== ============================================================================ =========

N0 does not exist: the selected engine (Tesseract) returns logical order (verified by the
output-order suite, PHASE_3.md). N2, N3 and N5 are on by default and N4 is off, pending
the owner's decision (PROJECT_VISION open question 9). Every other code point is
preserved, including ZWNJ U+200C, ZWJ U+200D, harakat, tatweel and Alef Maksura. No
dictionary, spelling or language-model correction is ever applied.
"""

from dataclasses import dataclass
from typing import Final

_N1: Final[dict[int, int]] = {
    **{0x06F0 + i: 0x30 + i for i in range(10)},
    **{0x0660 + i: 0x30 + i for i in range(10)},
}
_N2: Final[dict[int, int]] = {0x066B: ord("."), 0x066C: ord(",")}
_N3: Final[dict[int, int]] = {0x066A: ord("%")}
_N4: Final[dict[int, int]] = {0x064A: 0x06CC, 0x0643: 0x06A9}
_N5: Final[dict[int, None]] = {0x200E: None, 0x200F: None, 0x061C: None}

ALL_RULES: Final[tuple[str, ...]] = ("N1", "N2", "N3", "N4", "N5")


@dataclass(frozen=True, slots=True)
class NormalizationConfig:
    n2_separators: bool = True
    n3_percent: bool = True
    n4_yeh_kaf: bool = False
    n5_strip_marks: bool = True

    def tables(self) -> list[tuple[str, dict[int, int] | dict[int, None]]]:
        tables: list[tuple[str, dict[int, int] | dict[int, None]]] = [("N1", _N1)]
        if self.n2_separators:
            tables.append(("N2", _N2))
        if self.n3_percent:
            tables.append(("N3", _N3))
        if self.n4_yeh_kaf:
            tables.append(("N4", _N4))
        if self.n5_strip_marks:
            tables.append(("N5", _N5))
        return tables


def normalize(text_raw: str, config: NormalizationConfig) -> tuple[str, tuple[str, ...]]:
    """Return ``(text_norm, applied_rules)``. A rule is listed only if it changed the text."""
    text = text_raw
    applied: list[str] = []
    for name, table in config.tables():
        new = text.translate(table)
        if new != text:
            applied.append(name)
            text = new
    return text, tuple(applied)
