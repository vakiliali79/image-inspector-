"""Deterministic checks of the pass-2 output against pass 1 (Plan §4.2).

Checks only **add findings**; they never change a value. Digits are normalised to ASCII
for comparison only. What is flagged:

* ``digit_changed`` — a number in the corrected text that does not occur in pass 1;
* ``not_in_pass1`` — a structured field value whose numbers do not occur in pass 1;
* ``mask_changed`` — a value without mask characters where pass 1 printed a mask for the
  same visible digits (the hidden digits would have been invented);
* ``code_changed`` — a Latin letter-and-digit code (product, model, part number) absent
  from pass 1;
* ``luhn_fail`` / ``iban_fail`` / ``digit_count`` — checksum or length failures of a
  complete card number or IBAN;
* ``direction_without_evidence`` / ``role_without_evidence`` — a directional transaction
  type or a source/destination role whose evidence quote is missing or not found in
  pass 1; the effective value becomes ``unknown`` (source ``validation``).

Arithmetic inconsistencies are reported by pass 2 under ``suspicious_numbers`` and are
never rewritten. Table row associations are not modelled in the pass-2 schema; numbers
moved between rows are caught only as far as they change (a documented limitation).
"""

import re
from dataclasses import dataclass, field
from typing import Final

from image_inspector.review.schema import Record, ReviewOutput

_DIGITS: Final[dict[int, str]] = {
    **{0x06F0 + i: str(i) for i in range(10)},  # Persian
    **{0x0660 + i: str(i) for i in range(10)},  # Arabic-Indic
    0x066B: ".",  # Arabic decimal separator
}
_MASK: Final[str] = "*"
_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"[0-9*](?:[0-9*]|[ \-,.\u066c/](?=[0-9*]))*")
_CODE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?=[A-Za-z0-9\-]*[A-Za-z])(?=[A-Za-z0-9\-]*[0-9])[A-Za-z0-9][A-Za-z0-9\-]{2,}\b"
)
# Grouping separators are dropped; a decimal point and a date slash are significant.
_SEPARATORS: Final[re.Pattern[str]] = re.compile(r"[ \-,\u066c]")
# Mask characters next to a digit or mask: "*", "x", "X", "\u00d7", "\u2022", "\u25cf".
_MASK_RE: Final[re.Pattern[str]] = re.compile(
    "(?<=[0-9*])[xX\u00d7\u2022\u25cf]|[xX\u00d7\u2022\u25cf](?=[0-9*])"
)
_SPACE: Final[re.Pattern[str]] = re.compile(r"\s+")

DIRECTIONAL: Final[frozenset[str]] = frozenset({"incoming_transfer", "outgoing_transfer"})
ROLES_NEEDING_EVIDENCE: Final[frozenset[str]] = frozenset({"source", "destination"})


def ascii_digits(text: str) -> str:
    """Persian and Arabic-Indic digits to ASCII (comparison only, never stored)."""
    return text.translate(_DIGITS)


def numbers(text: str, *, masks: bool = False) -> list[str]:
    """Canonical numbers in a text: ASCII digits, separators removed, masks as ``*``.
    Only tokens containing at least one digit are returned."""
    normal = ascii_digits(text)
    if masks:
        normal = _MASK_RE.sub(_MASK, normal)
    out = []
    for match in _NUMBER_RE.finditer(normal):
        token = _SEPARATORS.sub("", match.group())
        if any(c.isdigit() for c in token):
            out.append(token)
    return out


def _groups(text: str) -> set[str]:
    """Every separator-delimited digit group of pass 1 (e.g. the parts of a date)."""
    return {g for g in re.split(r"[^0-9*]+", ascii_digits(text)) if any(c.isdigit() for c in g)}


def _matches_masked(candidate: str, masked: str) -> bool:
    return len(candidate) == len(masked) and all(
        m in (_MASK, c) for m, c in zip(masked, candidate, strict=True)
    )


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def iban_ok(iban: str) -> bool:
    text = iban[4:] + iban[:4]
    converted = "".join(str(int(c, 36)) for c in text)
    return int(converted) % 97 == 1


def _collapse(text: str) -> str:
    return _SPACE.sub(" ", ascii_digits(text)).strip()


@dataclass(frozen=True)
class Finding:
    record: int | None  # record ordinal; None for the corrected text
    field: str | None
    kind: str
    value: str | None = None  # the flagged number or code as returned (shown, not stored)


@dataclass
class Validation:
    findings: list[Finding] = field(default_factory=list)
    # (record ordinal, field name) -> source_check
    source_checks: dict[tuple[int, str], str] = field(default_factory=dict)
    # (record ordinal, dimension) -> value set by validation (overrides the AI value)
    overrides: dict[tuple[int, str], str] = field(default_factory=dict)
    manual_review: bool = False

    @property
    def suspicious_values(self) -> list[str]:
        seen: dict[str, None] = {}
        for f in self.findings:
            if f.value:
                seen.setdefault(f.value, None)
        return list(seen)

    def field_findings(self, record: int, name: str) -> list[str]:
        return [f.kind for f in self.findings if f.record == record and f.field == name]


class _Pass1:
    def __init__(self, text: str) -> None:
        self.canon = set(numbers(text, masks=True))
        self.groups = _groups(text)
        self.masked = [t for t in self.canon if _MASK in t]
        self.collapsed = _collapse(text)
        self.codes = set(_CODE_RE.findall(ascii_digits(text)))

    def has_number(self, token: str) -> bool:
        return token in self.canon or token in self.groups

    def mask_dropped(self, token: str) -> bool:
        return _MASK not in token and any(_matches_masked(token, m) for m in self.masked)

    def quotes(self, quote: str | None) -> bool:
        return bool(quote and quote.strip()) and _collapse(quote or "") in self.collapsed


def _check_numbers(p1: _Pass1, value: str, record: int | None, name: str | None,
                   kind: str, out: list[Finding]) -> bool:  # fmt: skip
    flagged = False
    for token in numbers(value, masks=True):
        if p1.has_number(token):
            continue
        flagged = True
        mask_kind = "mask_changed" if p1.mask_dropped(token) else kind
        out.append(Finding(record, name, mask_kind, token))
    for code in _CODE_RE.findall(ascii_digits(value)):
        if code not in p1.codes:
            flagged = True
            out.append(Finding(record, name, "code_changed", code))
    return flagged


def _check_identifiers(record: Record, out: list[Finding]) -> None:
    card = record.field("card_number") if record.kind == "card" else None
    if card is not None and card.value:
        digits = "".join(numbers(card.value, masks=True))
        if _MASK not in digits and digits.isdigit():
            if len(digits) != 16:
                out.append(Finding(record.ordinal, "card_number", "digit_count"))
            elif not luhn_ok(digits):
                out.append(Finding(record.ordinal, "card_number", "luhn_fail"))
    iban = record.field("iban") if record.kind == "account" else None
    if iban is not None and iban.value:
        compact = re.sub(r"[\s\-]", "", ascii_digits(iban.value)).upper()
        if _MASK not in compact and "*" not in iban.value:
            if not re.fullmatch(r"IR[0-9]{24}", compact):
                out.append(Finding(record.ordinal, "iban", "digit_count"))
            elif not iban_ok(compact):
                out.append(Finding(record.ordinal, "iban", "iban_fail"))


def validate(pass1_text: str, review: ReviewOutput) -> Validation:
    p1 = _Pass1(pass1_text)
    result = Validation()
    out = result.findings
    _check_numbers(p1, review.corrected_text, None, None, "digit_changed", out)
    for record in review.records:
        for f in record.fields:
            if not f.value:
                continue
            if _check_numbers(p1, f.value, record.ordinal, f.name, "not_in_pass1", out):
                result.source_checks[(record.ordinal, f.name)] = "not_in_pass1"
            else:
                result.source_checks[(record.ordinal, f.name)] = "ok"
        _check_identifiers(record, out)
        tx_type = record.classification.get("transaction_type")
        if tx_type in DIRECTIONAL and not p1.quotes(record.evidence.get("direction")):
            out.append(Finding(record.ordinal, None, "direction_without_evidence"))
            result.overrides[(record.ordinal, "transaction_type")] = "unknown"
        for dim in ("card_role", "account_role"):
            role = record.classification.get(dim)
            if role in ROLES_NEEDING_EVIDENCE and not p1.quotes(record.evidence.get("role")):
                out.append(Finding(record.ordinal, None, "role_without_evidence"))
                result.overrides[(record.ordinal, dim)] = "unknown"
    result.manual_review = bool(
        out
        or review.uncertain
        or review.suspicious
        or review.invalid_records
        or review.quality.processing_status != "readable"
        or any(f.status in ("partial", "unreadable") for r in review.records for f in r.fields)
    )
    return result
