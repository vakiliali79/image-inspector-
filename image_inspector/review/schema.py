"""Tolerant parser of the pass-2 JSON (Plan §3.2).

* Unknown keys are ignored; missing keys become "unavailable" (empty or ``unknown``).
* One invalid record does not invalidate the others; nothing is filled in.
* Every value is kept exactly as returned (strings are never normalised here).
* A value outside an allowed set becomes the dimension's ``unknown`` / ``other``.
* If the answer is not a JSON object at all, :func:`parse_review` returns ``None`` and
  pass 2 counts as failed (Plan §3.4).
"""

import json
from dataclasses import dataclass, field
from typing import Final, Literal

RecordKind = Literal["receipt", "transaction", "card", "account"]
RECORD_KINDS: Final[frozenset[str]] = frozenset({"receipt", "transaction", "card", "account"})

FIELD_STATUSES: Final[frozenset[str]] = frozenset(
    {"readable", "partial", "masked", "unreadable", "absent"}
)
CORRECTION_KINDS: Final[frozenset[str]] = frozenset({"spelling", "terminology", "other"})

# dimension -> (allowed values, fallback value)
DIMENSIONS: Final[dict[str, tuple[frozenset[str], str]]] = {
    "receipt_category": (
        frozenset({"card_to_card", "paya", "satna", "pol", "deposit", "withdrawal",
                   "bill_payment", "purchase", "other", "unknown"}),
        "unknown",
    ),
    "transaction_type": (
        frozenset({"incoming_transfer", "outgoing_transfer", "deposit", "withdrawal",
                   "card_to_card", "purchase", "bill_payment", "fee", "other", "unknown"}),
        "unknown",
    ),
    "card_role": (frozenset({"source", "destination", "standalone", "unknown"}), "unknown"),
    "card_visibility": (frozenset({"full", "partial", "masked"}), "partial"),
    "account_kind": (frozenset({"account_number", "iban"}), "account_number"),
    "account_role": (frozenset({"source", "destination", "standalone", "unknown"}), "unknown"),
    "account_visibility": (frozenset({"full", "partial", "masked"}), "partial"),
}  # fmt: skip
KIND_DIMENSIONS: Final[dict[str, tuple[str, ...]]] = {
    "receipt": ("receipt_category",),
    "transaction": ("transaction_type",),
    "card": ("card_role", "card_visibility"),
    "account": ("account_kind", "account_role", "account_visibility"),
}
PROCESSING_STATUSES: Final[frozenset[str]] = frozenset(
    {"readable", "partially_readable", "low_confidence", "no_financial_info"}
)
QUALITY_ISSUES: Final[frozenset[str]] = frozenset(
    {"blurry", "low_resolution", "lighting_or_glare", "cropped_or_incomplete"}
)
MAX_ITEMS: Final[int] = 200  # per list; the rest is ignored (bounded work)
MAX_TEXT: Final[int] = 20_000  # characters per string value


@dataclass(frozen=True)
class Correction:
    original: str
    corrected: str
    kind: str
    reason: str


@dataclass(frozen=True)
class SuspiciousNumber:
    value: str
    reason: str


@dataclass(frozen=True)
class Field:
    name: str
    value: str | None
    status: str
    evidence: str | None


@dataclass(frozen=True)
class Record:
    kind: RecordKind
    ordinal: int
    fields: tuple[Field, ...]
    classification: dict[str, str]
    evidence: dict[str, str]

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


@dataclass(frozen=True)
class Quality:
    processing_status: str = "low_confidence"
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReviewOutput:
    corrected_text: str
    corrections: tuple[Correction, ...] = ()
    uncertain: tuple[str, ...] = ()
    suspicious: tuple[SuspiciousNumber, ...] = ()
    records: tuple[Record, ...] = ()
    quality: Quality = field(default_factory=Quality)
    invalid_records: int = 0


def _str(value: object) -> str | None:
    if isinstance(value, str):
        return value[:MAX_TEXT]
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return str(value)  # a bare JSON number: kept as its text, never reformatted
    return None


def _list(value: object) -> list[object]:
    return value[:MAX_ITEMS] if isinstance(value, list) else []


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _field(raw: object) -> Field | None:
    data = _dict(raw)
    name = _str(data.get("name"))
    if not name:
        return None
    status = _str(data.get("status")) or ""
    return Field(
        name=name.strip()[:64],
        value=_str(data.get("value")),
        status=status if status in FIELD_STATUSES else "unreadable",
        evidence=_str(data.get("evidence")),
    )


def _record(raw: object, ordinal: int) -> Record | None:
    data = _dict(raw)
    kind = data.get("kind")
    if kind not in RECORD_KINDS:
        return None
    fields = tuple(f for f in (_field(x) for x in _list(data.get("fields"))) if f is not None)
    given = _dict(data.get("classification"))
    classification: dict[str, str] = {}
    for dim in KIND_DIMENSIONS[str(kind)]:
        allowed, fallback = DIMENSIONS[dim]
        value = given.get(dim)
        classification[dim] = value if isinstance(value, str) and value in allowed else fallback
    evidence = {
        str(k): v
        for k, v in ((k, _str(v)) for k, v in _dict(data.get("evidence")).items())
        if v is not None and k in ("direction", "role", "category")
    }
    return Record(str(kind), ordinal, fields, classification, evidence)  # type: ignore[arg-type]


def parse_review(text: str) -> ReviewOutput | None:
    """Parse the pass-2 answer. ``None`` when it is not a usable JSON object."""
    try:
        payload = json.loads(text.strip())
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    corrected = _str(payload.get("corrected_text"))
    corrections = []
    for raw in _list(payload.get("corrections")):
        data = _dict(raw)
        original, new = _str(data.get("original")), _str(data.get("corrected"))
        if original is None or new is None or original == new:
            continue
        kind = _str(data.get("kind")) or "other"
        corrections.append(
            Correction(original, new, kind if kind in CORRECTION_KINDS else "other",
                       _str(data.get("reason")) or "")
        )  # fmt: skip
    uncertain = tuple(s for s in (_str(x) for x in _list(payload.get("uncertain"))) if s)
    suspicious = []
    for raw in _list(payload.get("suspicious_numbers")):
        data = _dict(raw) if isinstance(raw, dict) else {"value": raw}
        value = _str(data.get("value"))
        if value:
            suspicious.append(SuspiciousNumber(value, _str(data.get("reason")) or ""))
    records: list[Record] = []
    invalid = 0
    for raw in _list(payload.get("records")):
        record = _record(raw, len(records))
        if record is None:
            invalid += 1
        else:
            records.append(record)
    q = _dict(payload.get("quality"))
    status = _str(q.get("processing_status")) or ""
    issues = tuple(
        dict.fromkeys(i for i in (_str(x) for x in _list(q.get("issues"))) if i in QUALITY_ISSUES)
    )
    quality = Quality(status if status in PROCESSING_STATUSES else "low_confidence", issues)
    if corrected is None and not records:
        return None  # nothing usable at all
    return ReviewOutput(
        corrected_text=corrected or "",
        corrections=tuple(corrections),
        uncertain=uncertain,
        suspicious=tuple(suspicious),
        records=tuple(records),
        quality=quality,
        invalid_records=invalid,
    )
