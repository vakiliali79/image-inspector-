"""Split a Phase 6 ``image-report.txt`` into its parts, strictly (any deviation from the
documented layout fails the test)."""

from dataclasses import dataclass

from image_inspector.bot import report_fa as rfa


@dataclass(frozen=True)
class TxtParts:
    report: str  # the Persian report (digit-normalised, no markup)
    count: str  # the "lines: ..." line, identical in both sections
    norm: list[str]  # one entry per OCR line: text_norm exactly
    raw: list[str]  # one entry per OCR line: text_raw exactly


def split_txt(data: bytes) -> TxtParts:
    assert not data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8")  # strict: invalid UTF-8 fails here
    assert text.endswith(f"\n{rfa.RULE}\n{rfa.RAW_END}\n")
    lines = text.split("\n")  # not splitlines(): raw text may hold other separators
    i = lines.index(rfa.NORM_TITLE)
    assert lines[i - 2 : i] == ["", rfa.RULE]
    assert lines[i + 1] == rfa.NORM_NOTE
    count = lines[i + 2]
    assert count.startswith("lines: ")
    n = int(count.split()[1])
    assert lines[i + 3] == rfa.SUBRULE
    norm = lines[i + 4 : i + 4 + n]
    j = i + 4 + n
    assert lines[j : j + 6] == ["", rfa.RULE, rfa.RAW_TITLE, rfa.RAW_NOTE, count, rfa.SUBRULE]
    raw = lines[j + 6 : j + 6 + n]
    assert lines[j + 6 + n :] == [rfa.RULE, rfa.RAW_END, ""]
    return TxtParts("\n".join(lines[: i - 2]), count, norm, raw)
