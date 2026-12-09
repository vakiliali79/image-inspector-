"""Phase 6 layout (report/layout.py): HTML escaping, ASCII digits, deterministic splitting
within Telegram's limit, and the UTF-8 TXT."""

import html
import re

import pytest

from image_inspector.report import layout as lo

NON_ASCII_DIGITS = re.compile("[۰-۹٠-٩]")
TAG = re.compile(r"</?b>")


def plain(message: str) -> str:
    """What Telegram shows for one of our messages: tags removed, entities decoded."""
    return html.unescape(TAG.sub("", message))


def test_html_escapes_markup_and_entities() -> None:
    line = lo.Line("<b>x</b> & <script> &amp; <a href='y'>")
    out = lo.to_html(line)
    assert "<" not in out
    assert ">" not in out
    assert out == "&lt;b&gt;x&lt;/b&gt; &amp; &lt;script&gt; &amp;amp; &lt;a href='y'&gt;"
    assert plain(out) == line.text


def test_heading_is_the_only_markup() -> None:
    assert lo.to_html(lo.Line("عنوان <x>", "heading")) == "<b>عنوان &lt;x&gt;</b>"
    assert lo.to_html(lo.Line("", "heading")) == ""
    assert lo.to_html(lo.Line("<b>", "ocr")) == "&lt;b&gt;"


def test_digits_are_ascii_in_html_and_txt() -> None:
    line = lo.Line("مبلغ ۱۲۳٬۴۵۶ ریال و ٧٨٩")
    out = lo.to_html(line)
    assert not NON_ASCII_DIGITS.search(out)
    assert "123" in out
    assert "789" in out
    txt = lo.to_txt("گزارش ۱", [line]).decode("utf-8")
    assert not NON_ASCII_DIGITS.search(txt)


def test_utf16_length_counts_surrogate_pairs() -> None:
    assert lo.utf16_len("abc") == 3
    assert lo.utf16_len("سلام") == 4
    assert lo.utf16_len("📄") == 2


def test_short_report_is_one_message() -> None:
    lines = [lo.Line("سلام", "heading"), lo.Line(""), lo.Line("متن")]
    assert lo.split_messages(lines) == ["<b>سلام</b>\n\nمتن"]


def test_no_message_starts_or_ends_with_blank_lines_and_none_is_empty() -> None:
    lines = [lo.Line(""), lo.Line("a" * 10), lo.Line(""), lo.Line(""), lo.Line("b" * 10)]
    messages = lo.split_messages(lines, limit=12)
    assert messages == ["a" * 10, "b" * 10]
    assert lo.split_messages([lo.Line(""), lo.Line("")]) == []


@pytest.mark.parametrize("limit", [20, 21, 22, 23])
def test_split_boundary_exactly_at_limit(limit: int) -> None:
    # two 10-unit lines joined by "\n" need exactly 21 units
    lines = [lo.Line("x" * 10), lo.Line("y" * 10)]
    messages = lo.split_messages(lines, limit=limit)
    if limit >= 21:
        assert messages == ["x" * 10 + "\n" + "y" * 10]
    else:
        assert messages == ["x" * 10, "y" * 10]


def test_long_line_splits_at_spaces_and_long_word_at_characters() -> None:
    words = " ".join(f"w{i:03d}" for i in range(100))  # 100 words of 4 chars
    messages = lo.split_messages([lo.Line(words)], limit=50)
    assert all(lo.utf16_len(m) <= 50 for m in messages)
    assert " ".join(messages).split() == words.split()  # nothing lost or reordered
    long_word = "ب" * 130
    pieces = lo.split_messages([lo.Line(long_word)], limit=50)
    assert [lo.utf16_len(p) for p in pieces] == [50, 50, 30]
    assert "".join(pieces) == long_word


def test_entities_are_never_cut() -> None:
    text = "&" * 40  # each "&" renders as "&amp;" (5 units)
    pieces = lo.split_messages([lo.Line(text)], limit=23)
    assert all(lo.utf16_len(p) <= 23 for p in pieces)
    assert all(p == "&amp;" * (len(p) // 5) for p in pieces)
    assert "".join(plain(p) for p in pieces) == text


def test_heading_split_keeps_tags_balanced() -> None:
    pieces = lo.split_messages([lo.Line("سر " * 30, "heading")], limit=30)
    for piece in pieces:
        assert piece.startswith("<b>")
        assert piece.endswith("</b>")
        assert piece.count("<b>") == piece.count("</b>") == 1
        assert lo.utf16_len(piece) <= 30


def test_splitting_is_deterministic_and_within_telegram_limit() -> None:
    lines = [lo.Line(f"خط {i} " + "کلمه " * (i % 40) + "<&>", "ocr") for i in range(600)]
    first = lo.split_messages(lines)
    assert first == lo.split_messages(lines)
    assert len(first) > 3
    for message in first:
        assert lo.utf16_len(message) <= lo.MESSAGE_LIMIT <= lo.TELEGRAM_LIMIT
        assert lo.utf16_len(plain(message)) <= lo.TELEGRAM_LIMIT
    shown = "\n".join(plain(m) for m in first).split()
    expected = "\n".join(line.text for line in lines).split()
    assert shown == expected  # every word, in order


def test_txt_is_utf8_without_bom_or_markup() -> None:
    lines = [lo.Line("عنوان", "heading"), lo.Line("<b>&</b>", "ocr"), lo.Line(""), lo.Line("")]
    data = lo.to_txt("گزارش", lines)
    assert not data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8")
    assert text == "گزارش\n\nعنوان\n<b>&</b>\n"  # raw text, not HTML
    assert "\r" not in text
