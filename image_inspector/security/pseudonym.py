"""HMAC-SHA256 pseudonymisation of Telegram user identifiers.

This is **pseudonymisation, not anonymisation**. Telegram user IDs come from a
small, enumerable space, so anyone holding `PSEUDONYM_KEY` can recompute the
key for every possible ID and re-link a `user_key` to an account. Data keyed
by `user_key` is therefore still personal data (ARCHITECTURE.md section 5.2).

The module never logs, stores or returns the raw identifier, and its objects
never expose the key in `repr()`/`str()`.

The derivation is versioned (`v1`) so that it can never change silently: a
change would orphan every stored row. The input is domain-separated as
``b"image-inspector:user:v1:" + ascii(decimal(user_id))``.
"""

import hashlib
import hmac
from typing import Final

from pydantic import SecretStr

DOMAIN_PREFIX: Final[bytes] = b"image-inspector:user:v1:"
MIN_KEY_BYTES: Final[int] = 32


class Pseudonymizer:
    """Derives stable pseudonymous user keys from Telegram user IDs."""

    __slots__ = ("_key",)

    def __init__(self, key: SecretStr | bytes) -> None:
        raw = key.get_secret_value().encode("utf-8") if isinstance(key, SecretStr) else key
        if not isinstance(raw, bytes):
            raise TypeError("pseudonymisation key must be SecretStr or bytes")
        if len(raw) < MIN_KEY_BYTES:
            raise ValueError(f"pseudonymisation key must be at least {MIN_KEY_BYTES} bytes")
        self._key = raw

    def user_key(self, user_id: int) -> str:
        """Return the 64-character lowercase hex HMAC-SHA256 user key for `user_id`.

        Only positive integers are accepted (Telegram user IDs). `bool` is rejected
        explicitly even though it is an `int` subclass.
        """
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise TypeError("user_id must be int")
        if user_id <= 0:
            raise ValueError("user_id must be a positive integer")
        message = DOMAIN_PREFIX + str(user_id).encode("ascii")
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def __repr__(self) -> str:
        return "Pseudonymizer(key=**********)"

    __str__ = __repr__

    def __reduce__(self) -> tuple[object, ...]:
        # Prevent accidental pickling (for example into a log record or a worker pipe).
        raise TypeError("Pseudonymizer cannot be pickled")
