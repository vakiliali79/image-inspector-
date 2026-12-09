"""Strict, explicit value schemas for structured log fields.

Every declared log event names its allowed fields and gives each one a
:class:`FieldSpec`. A value that is not of the exact allowed type, or does not pass
the field's validation, is omitted. Only these kinds of field exist:

* :class:`IntField`: an ``int`` (never ``bool``) within inclusive bounds.
* :class:`FloatField`: a finite ``int`` or ``float`` (never ``bool``) within
  inclusive bounds.
* :class:`BoolField`: a ``bool``.
* :class:`EnumField`: a ``str`` from a fixed set of code constants (for example error
  codes, setting choices or exception class names).
* Fixed-format fields with a narrow, bounded pattern, provided as ready-made
  instances only: :data:`VERSION_FIELD`, :data:`USER_KEY_FIELD` and
  :data:`SOURCE_LOCATION_FIELD`.

There is deliberately **no free-text string field**. Shortness is not a safety
property, and a "safe string" schema would admit extracted text, filenames and IDs.
"""

import builtins
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import Final

from image_inspector import errors as _errors


class InvalidValue:
    """Sentinel type for a value that failed validation."""

    _instance: "InvalidValue | None" = None

    def __new__(cls) -> "InvalidValue":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "INVALID"


INVALID: Final[InvalidValue] = InvalidValue()

LogValue = int | float | bool | str


class FieldSpecError(ValueError):
    """Raised for an invalid field specification (a programming error).

    The message is fixed and contains no values.
    """


class FieldSpec(ABC):
    """Validation rule for one structured log field."""

    @abstractmethod
    def validate(self, value: object) -> LogValue | InvalidValue:
        """Return the value to emit, or :data:`INVALID`."""


class IntField(FieldSpec):
    """An ``int`` (not ``bool``) with ``min_value <= value <= max_value``."""

    def __init__(self, min_value: int, max_value: int) -> None:
        if type(min_value) is not int or type(max_value) is not int or min_value > max_value:
            raise FieldSpecError("IntField needs int bounds with min_value <= max_value")
        self.min_value = min_value
        self.max_value = max_value

    def validate(self, value: object) -> LogValue | InvalidValue:
        if type(value) is int and self.min_value <= value <= self.max_value:
            return value
        return INVALID

    def __eq__(self, other: object) -> bool:
        return isinstance(other, IntField) and (self.min_value, self.max_value) == (
            other.min_value,
            other.max_value,
        )

    def __hash__(self) -> int:
        return hash((IntField, self.min_value, self.max_value))


class FloatField(FieldSpec):
    """A finite ``int`` or ``float`` (not ``bool``) within inclusive bounds."""

    def __init__(self, min_value: float, max_value: float) -> None:
        if not (math.isfinite(min_value) and math.isfinite(max_value)) or min_value > max_value:
            raise FieldSpecError("FloatField needs finite bounds with min_value <= max_value")
        self.min_value = float(min_value)
        self.max_value = float(max_value)

    def validate(self, value: object) -> LogValue | InvalidValue:
        if type(value) in (int, float):
            number = float(value)  # type: ignore[arg-type]  # int or float per check above
            if math.isfinite(number) and self.min_value <= number <= self.max_value:
                return value  # type: ignore[return-value]  # int or float per check above
        return INVALID

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FloatField) and (self.min_value, self.max_value) == (
            other.min_value,
            other.max_value,
        )

    def __hash__(self) -> int:
        return hash((FloatField, self.min_value, self.max_value))


class BoolField(FieldSpec):
    """A ``bool``."""

    def validate(self, value: object) -> LogValue | InvalidValue:
        return value if type(value) is bool else INVALID

    def __eq__(self, other: object) -> bool:
        return isinstance(other, BoolField)

    def __hash__(self) -> int:
        return hash(BoolField)


# Enum members are code constants; this bounds their shape.
_ENUM_MEMBER_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")


class EnumField(FieldSpec):
    """A ``str`` that is exactly one of a fixed set of code constants."""

    def __init__(self, values: Iterable[str]) -> None:
        members = frozenset(values)
        if not members or not all(type(m) is str and _ENUM_MEMBER_RE.fullmatch(m) for m in members):
            raise FieldSpecError("EnumField needs a non-empty set of constant identifiers")
        self.values = members

    def validate(self, value: object) -> LogValue | InvalidValue:
        if type(value) is str and value in self.values:
            return value
        return INVALID

    def __eq__(self, other: object) -> bool:
        return isinstance(other, EnumField) and self.values == other.values

    def __hash__(self) -> int:
        return hash((EnumField, self.values))


class _FixedFormatField(FieldSpec):
    """A ``str`` matching one narrow, bounded pattern. Not public: use the instances."""

    def __init__(self, pattern: str) -> None:
        self.pattern = re.compile(pattern)

    def validate(self, value: object) -> LogValue | InvalidValue:
        if type(value) is str and self.pattern.fullmatch(value):
            return value
        return INVALID

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _FixedFormatField) and self.pattern == other.pattern

    def __hash__(self) -> int:
        return hash((_FixedFormatField, self.pattern.pattern))


#: Package version such as ``0.1.0``.
VERSION_FIELD: Final[FieldSpec] = _FixedFormatField(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
#: Pseudonymous user key: 64 lowercase hex characters (HMAC-SHA256). This is the only
#: user reference that may be logged; raw Telegram IDs have no field type.
USER_KEY_FIELD: Final[FieldSpec] = _FixedFormatField(r"[0-9a-f]{64}")
#: Source location ``<module>.py:<line>`` (a code file basename, not a user file).
SOURCE_LOCATION_FIELD: Final[FieldSpec] = _FixedFormatField(r"[a-z_][a-z0-9_]{0,63}\.py:\d{1,6}")


def _class_names(base: type[BaseException]) -> frozenset[str]:
    return frozenset(
        name
        for name, obj in vars(builtins).items()
        if isinstance(obj, type) and issubclass(obj, base)
    )


_PROJECT_ERROR_NAMES: Final[frozenset[str]] = frozenset(
    name
    for name, obj in vars(_errors).items()
    if isinstance(obj, type) and issubclass(obj, BaseException)
)

#: Exception class name: a built-in exception or a project error class.
EXCEPTION_TYPE_FIELD: Final[EnumField] = EnumField(
    _class_names(BaseException) | _PROJECT_ERROR_NAMES
)
#: Warning category: a built-in warning class name.
WARNING_CATEGORY_FIELD: Final[EnumField] = EnumField(_class_names(Warning))
#: Project error codes (``E_...``).
ERROR_CODE_FIELD: Final[EnumField] = EnumField(code.value for code in _errors.ErrorCode)
