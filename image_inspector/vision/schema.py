"""The structured extraction result and its local post-processing.

DeepSeek returns JSON (``response_format: json_object``); it is validated here with
pydantic. Unknown keys are ignored, wrong types fail validation (the user then gets a
"bad response" error, never a half-parsed result). After validation every field is
post-processed **locally**, so the bot never relies on the model for these rules:

* ``normalized`` is recomputed from ``raw``: Persian and Arabic-Indic digits become
  ASCII; for numeric fields separators and spaces are dropped; masking characters are
  kept as ``*`` so a masked number is never completed;
* a value with masking characters is ``masked``; a value without ``raw`` is
  ``unreadable`` (or ``absent`` if the model said so);
* the check digits of fully readable 16-digit card numbers (Luhn) and of Sheba numbers
  (ISO 13616, mod 97) are verified. A failed check only adds a warning (a likely
  misread); nothing is corrected or completed.

Nothing here authenticates a document or confirms a transaction: the result is
unverified information read from an image.
"""

import re
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from image_inspector.report.digits import normalize_digits

Status = Literal["readable", "partial", "masked", "unreadable", "absent"]
ImageType = Literal["bank_receipt", "bank_card", "payment_screenshot", "other", "unknown"]
Readability = Literal["good", "fair", "poor", "unknown"]

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
LongText = Annotated[str, StringConstraints(max_length=12_000)]

_MASK_CHARS: Final[str] = "*×xX•●∗"
_MASK_RE: Final[re.Pattern[str]] = re.compile(r"[*×•●∗]|(?<=\d)[xX]|[xX](?=\d)|^[xX]+$")
_NON_DIGIT_RE: Final[re.Pattern[str]] = re.compile(r"[^0-9*]")


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, str_strip_whitespace=True)


class ExtractedField(_Model):
    raw: ShortText | None = None
    normalized: ShortText | None = None
    status: Status = "unreadable"
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class Transaction(_Model):
    transaction_type: ExtractedField = ExtractedField(status="absent")
    status_text: ExtractedField = ExtractedField(status="absent")
    amount: ExtractedField = ExtractedField(status="absent")
    currency: ExtractedField = ExtractedField(status="absent")
    date: ExtractedField = ExtractedField(status="absent")
    time: ExtractedField = ExtractedField(status="absent")
    tracking_number: ExtractedField = ExtractedField(status="absent")
    reference_number: ExtractedField = ExtractedField(status="absent")
    sender_name: ExtractedField = ExtractedField(status="absent")
    recipient_name: ExtractedField = ExtractedField(status="absent")
    source_card_number: ExtractedField = ExtractedField(status="absent")
    destination_card_number: ExtractedField = ExtractedField(status="absent")
    source_account_number: ExtractedField = ExtractedField(status="absent")
    destination_account_number: ExtractedField = ExtractedField(status="absent")
    source_sheba: ExtractedField = ExtractedField(status="absent")
    destination_sheba: ExtractedField = ExtractedField(status="absent")
    destination_bank: ExtractedField = ExtractedField(status="absent")
    description: ExtractedField = ExtractedField(status="absent")


class Card(_Model):
    card_number: ExtractedField = ExtractedField(status="absent")
    cardholder_name: ExtractedField = ExtractedField(status="absent")
    bank_name: ExtractedField = ExtractedField(status="absent")
    expiry: ExtractedField = ExtractedField(status="absent")
    account_number: ExtractedField = ExtractedField(status="absent")
    sheba: ExtractedField = ExtractedField(status="absent")
    # CVV2, PIN and similar secrets are never transcribed; only their visibility.
    security_code_visible: bool = False


class OtherField(_Model):
    label: ShortText
    raw: ShortText | None = None
    status: Status = "readable"


class ImageQuality(_Model):
    readability: Readability = "unknown"
    issues: list[ShortText] = Field(default_factory=list, max_length=20)


class Extraction(_Model):
    image_type: ImageType = "unknown"
    summary: ShortText | None = None
    bank_name: ExtractedField = ExtractedField(status="absent")
    transaction: Transaction | None = None
    card: Card | None = None
    other_fields: list[OtherField] = Field(default_factory=list, max_length=60)
    visible_text: LongText | None = None
    uncertain_fields: list[ShortText] = Field(default_factory=list, max_length=60)
    image_quality: ImageQuality = ImageQuality()
    notes: ShortText | None = None


# Fields whose value is a number: normalized keeps only ASCII digits and "*".
NUMERIC_TRANSACTION_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "amount",
        "tracking_number",
        "reference_number",
        "source_card_number",
        "destination_card_number",
        "source_account_number",
        "destination_account_number",
    }
)
NUMERIC_CARD_FIELDS: Final[frozenset[str]] = frozenset({"card_number", "account_number"})
SHEBA_FIELDS: Final[frozenset[str]] = frozenset({"source_sheba", "destination_sheba", "sheba"})
CARD_FIELDS: Final[frozenset[str]] = frozenset(
    {"source_card_number", "destination_card_number", "card_number"}
)


def has_mask(raw: str) -> bool:
    return bool(_MASK_RE.search(raw))


def numeric(raw: str) -> str:
    """ASCII digits and ``*`` (for every masking character); everything else dropped."""
    text = normalize_digits(raw)
    text = "".join("*" if ch in _MASK_CHARS and not ch.isdigit() else ch for ch in text)
    return _NON_DIGIT_RE.sub("", text)


def sheba(raw: str) -> str:
    """``IR`` + digits (and ``*``) from a Sheba number as printed."""
    body = numeric(raw)
    return f"IR{body}" if body else ""


def luhn_ok(digits: str) -> bool:
    total = 0
    for index, ch in enumerate(reversed(digits)):
        value = int(ch)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def sheba_ok(value: str) -> bool:
    """ISO 13616 check for an Iranian IBAN: ``IR`` + 24 digits, mod 97 == 1."""
    if not re.fullmatch(r"IR\d{24}", value):
        return False
    rearranged = value[4:] + "1827" + value[2:4]  # I=18, R=27
    return int(rearranged) % 97 == 1


def _post(name: str, field: ExtractedField, warnings: list[str]) -> ExtractedField:
    raw = field.raw or None
    status: Status = field.status
    if raw is None:
        return ExtractedField(
            raw=None,
            normalized=None,
            status="absent" if status == "absent" else "unreadable",
            confidence=field.confidence,
        )
    if status in ("absent", "unreadable"):
        status = "partial"  # some text was returned, so it is at best partial
    if has_mask(raw):
        status = "masked"
    if name in SHEBA_FIELDS:
        normalized: str | None = sheba(raw) or None
    elif name in NUMERIC_TRANSACTION_FIELDS or name in NUMERIC_CARD_FIELDS:
        normalized = numeric(raw) or None
    else:
        normalized = normalize_digits(raw)
    if normalized and status == "readable":
        if name in CARD_FIELDS and len(normalized) == 16 and normalized.isdigit():
            if not luhn_ok(normalized):
                warnings.append(name)
        elif name in SHEBA_FIELDS and "*" not in normalized and not sheba_ok(normalized):
            warnings.append(name)
    return ExtractedField(
        raw=raw, normalized=normalized, status=status, confidence=field.confidence
    )


class Processed(_Model):
    """The validated extraction plus local check warnings (field names only)."""

    extraction: Extraction
    check_failed: list[str] = Field(default_factory=list)


def post_process(extraction: Extraction) -> Processed:
    warnings: list[str] = []
    bank = _post("bank_name", extraction.bank_name, warnings)
    transaction = None
    if extraction.transaction is not None:
        transaction = Transaction(
            **{
                name: _post(name, getattr(extraction.transaction, name), warnings)
                for name in Transaction.model_fields
            }
        )
    card = None
    if extraction.card is not None:
        values: dict[str, object] = {
            name: _post(name, getattr(extraction.card, name), warnings)
            for name in Card.model_fields
            if name != "security_code_visible"
        }
        values["security_code_visible"] = extraction.card.security_code_visible
        card = Card.model_validate(values)
    others = [
        OtherField(
            label=other.label,
            raw=other.raw,
            status="masked" if other.raw and has_mask(other.raw) else other.status,
        )
        for other in extraction.other_fields
    ]
    cleaned = extraction.model_copy(
        update={"bank_name": bank, "transaction": transaction, "card": card, "other_fields": others}
    )
    return Processed(extraction=cleaned, check_failed=warnings)
