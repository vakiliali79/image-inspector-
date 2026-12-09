"""Report layout for Telegram (TD-14, ARCHITECTURE §10).

A rendered report is a list of :class:`Line` objects (plain text plus a style). From
the same lines this module builds:

* Telegram HTML messages: every line's text is escaped (``&``, ``<``, ``>``); only
  ``<b>`` is generated, and only around a whole heading line, so a message never
  contains a broken tag or entity. Lines are digit-normalised (rule N1, TD-12) except
  ``raw`` lines, which show values exactly as printed on the image.
* A UTF-8 ``.txt`` attachment (no BOM, ``\\n`` line ends): the same lines, no markup.

Splitting is deterministic: messages are filled line by line up to ``MESSAGE_LIMIT``
UTF-16 code units of HTML source (Telegram's limit is 4096 characters of parsed text;
the source is never shorter, so this is conservative). A line longer than the limit is
split at spaces, and a single over-long word at character boundaries, always before
escaping, so an entity such as ``&amp;`` is never cut.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from image_inspector.report.digits import normalize_digits

Style = Literal["heading", "text", "raw"]
MESSAGE_LIMIT: Final[int] = 4000  # UTF-16 code units of HTML source per message
TELEGRAM_LIMIT: Final[int] = 4096


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    style: Style = "text"


def utf16_len(text: str) -> int:
    """Length as Telegram counts it (UTF-16 code units)."""
    return len(text.encode("utf-16-le")) // 2


def _final(text: str) -> str:
    return normalize_digits(text)


def to_html(line: Line) -> str:
    text = line.text if line.style == "raw" else _final(line.text)
    body = html.escape(text, quote=False)
    return f"<b>{body}</b>" if line.style == "heading" and body else body


def _pieces(line: Line, limit: int) -> list[Line]:
    """Split one line so that each piece renders within ``limit``."""
    if utf16_len(to_html(line)) <= limit:
        return [line]
    pieces: list[Line] = []
    current = ""
    for word in line.text.split(" "):
        candidate = f"{current} {word}" if current else word
        if utf16_len(to_html(Line(candidate, line.style))) <= limit:
            current = candidate
            continue
        if current:
            pieces.append(Line(current, line.style))
        current = ""
        if utf16_len(to_html(Line(word, line.style))) <= limit:
            current = word
            continue
        for ch in word:  # a single word longer than a message
            if utf16_len(to_html(Line(current + ch, line.style))) > limit:
                pieces.append(Line(current, line.style))
                current = ""
            current += ch
    if current:
        pieces.append(Line(current, line.style))
    return pieces


def split_messages(lines: list[Line], limit: int = MESSAGE_LIMIT) -> list[str]:
    """HTML messages of at most ``limit`` UTF-16 units, filled in order. Leading and
    trailing blank lines of a message are dropped (Telegram rejects empty messages)."""
    messages: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        for piece in _pieces(line, limit):
            rendered = to_html(piece)
            extra = utf16_len(rendered) + (1 if current else 0)
            if current and size + extra > limit:
                messages.append("\n".join(current))
                current, size = [], 0
                extra = utf16_len(rendered)
            if not current and not rendered.strip():
                continue  # no blank line at the top of a message
            current.append(rendered)
            size += extra
    if current:
        messages.append("\n".join(current))
    return [m.strip("\n") for m in messages if m.strip()]


def to_txt(title: str, lines: list[Line], verbatim: Sequence[str] = ()) -> bytes:
    """UTF-8 text without BOM or markup; digits normalised like the messages.

    ``verbatim`` lines are appended after the report **exactly as given**: no digit
    pass, no stripping, no escaping. Encoding is
    strict UTF-8, so every character is kept or the call fails; nothing is replaced."""
    body = "\n".join(
        [
            _final(title),
            "",
            *(line.text if line.style == "raw" else _final(line.text) for line in lines),
        ]
    ).rstrip("\n")
    if verbatim:
        body += "\n" + "\n".join(verbatim)
    return (body + "\n").encode("utf-8")
