"""Keyword lexicons (Persian and English) for the rules classifier.

Matching is on the OCR ``text_norm`` (ASCII digits, N2/N3/N5 applied), after a
matching-only folding: Latin lower-cased, Arabic ``ي``/``ك`` folded to Persian
``ی``/``ک``, ZWNJ and tatweel removed, whitespace collapsed. The folding is used for
matching only; it never changes the OCR text the user sees (TD-13: N4 stays off).

A keyword is a hint, not proof: one matching word moves a score, it never decides a
class alone, and nothing here validates a document or a payment.
"""

import re
from typing import Final

_FOLD: Final[dict[int, str]] = {
    0x064A: chr(0x06CC),  # Arabic yeh -> Persian yeh
    0x0649: chr(0x06CC),  # alef maksura -> Persian yeh
    0x0643: chr(0x06A9),  # Arabic kaf -> keheh
    0x200C: "",
    0x0640: "",
}

INVOICE: Final[tuple[str, ...]] = (
    # Persian
    "فاکتور",
    "صورتحساب",
    "صورت حساب",
    "رسید",
    "جمع کل",
    "مبلغ",
    "قیمت",
    "تعداد",
    "فروشنده",
    "خریدار",
    "مالیات",
    "تخفیف",
    "پرداخت",
    "کارتخوان",
    "شماره پیگیری",
    "تراکنش",
    "مانده",
    "واریز",
    "برداشت",
    # English
    "invoice",
    "receipt",
    "total",
    "subtotal",
    "amount",
    "qty",
    "quantity",
    "price",
    "tax",
    "vat",
    "payment",
    "paid",
    "cash",
    "balance",
    "transaction",
    "terminal",
)
DOCUMENT: Final[tuple[str, ...]] = (
    # Persian
    "گواهی",
    "گواهینامه",
    "مدرک",
    "شناسنامه",
    "کارت ملی",
    "شماره ملی",
    "دانشنامه",
    "تقدیرنامه",
    "قرارداد",
    "شماره نامه",
    "تاریخ تولد",
    "صادره",
    "امضا",
    "اداره",
    "وزارت",
    "دانشگاه",
    # English
    "certificate",
    "certify",
    "certifies",
    "diploma",
    "contract",
    "agreement",
    "date of birth",
    "issued",
    "signature",
    "university",
    "ministry",
    "department",
    "license",
    "licence",
    "passport",
)

_SPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
_AMOUNT_RE: Final[re.Pattern[str]] = re.compile(r"\d[\d,.]*\d")


def fold(text: str) -> str:
    """Matching-only folding (see module docstring)."""
    folded = text.translate(_FOLD).lower()
    return " " + _SPACE_RE.sub(" ", folded).strip() + " "


def _phrase(keyword: str) -> str:
    return fold(keyword)


_INVOICE_FOLDED: Final[tuple[str, ...]] = tuple(_phrase(k) for k in INVOICE)
_DOCUMENT_FOLDED: Final[tuple[str, ...]] = tuple(_phrase(k) for k in DOCUMENT)
_PUNCT_RE: Final[re.Pattern[str]] = re.compile(r"[:;,.!?()\[\]{}«»\"'/\\|#*_+=<>-]")


def _hits(text: str, phrases: tuple[str, ...]) -> int:
    """Distinct lexicon entries that occur as whole words or phrases."""
    spaced = fold(_PUNCT_RE.sub(" ", text))
    return sum(1 for p in phrases if p in spaced)


def invoice_hits(text: str) -> int:
    return _hits(text, _INVOICE_FOLDED)


def document_hits(text: str) -> int:
    return _hits(text, _DOCUMENT_FOLDED)


def amounts(text: str) -> int:
    """Numbers with at least 3 digits (amounts, totals, reference numbers)."""
    return sum(1 for m in _AMOUNT_RE.finditer(text) if sum(c.isdigit() for c in m.group()) >= 3)
