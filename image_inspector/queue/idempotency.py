"""Idempotency and duplicate detection (Plan §19.5; D14).

* **Source key:** a keyed hash of (chat ID, message ID). A redelivered update or an upload
  retry of the same Telegram message maps to the same key; the first one wins and the
  others are no-ops. Raw chat and message IDs are never stored.
* **Content key:** a per-user keyed hash of the original bytes, so identical images of
  different users are not linkable.

Both keys are HMAC-SHA256 under sub-keys derived from ``PSEUDONYM_KEY`` with distinct
labels (never the pseudonym key itself). With secure storage on, source keys live in
``job_sources`` (unique constraint, checked in the job-creating transaction). Without it,
a bounded in-memory set gives the same guarantee for the life of the process.
"""

import hashlib
import hmac
from collections import OrderedDict
from typing import Final

SOURCE_LABEL: Final[bytes] = b"image-inspector/job-source/v1"
CONTENT_LABEL: Final[bytes] = b"image-inspector/content/v1"
MAX_REMEMBERED: Final[int] = 10_000


class KeyedHashes:
    def __init__(self, pseudonym_key: bytes) -> None:
        if len(pseudonym_key) < 32:
            raise ValueError("pseudonym key too short")
        self._source_key = hmac.new(pseudonym_key, SOURCE_LABEL, hashlib.sha256).digest()
        self._content_key = hmac.new(pseudonym_key, CONTENT_LABEL, hashlib.sha256).digest()

    def source(self, chat_id: int, message_id: int) -> str:
        data = f"{int(chat_id)}:{int(message_id)}".encode()
        return hmac.new(self._source_key, data, hashlib.sha256).hexdigest()

    def content(self, user_key: str, original: bytes) -> str:
        digest = hashlib.sha256(original).digest()
        return hmac.new(
            self._content_key, user_key.encode() + b"\0" + digest, hashlib.sha256
        ).hexdigest()


class SeenSources:
    """In-memory, bounded set of source keys (storage off). Fails safe: the oldest keys
    are forgotten first; a redelivery that old is outside Telegram's retry window."""

    def __init__(self, limit: int = MAX_REMEMBERED) -> None:
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._limit = limit

    def claim(self, key: str) -> bool:
        """True if this is the first time the key is seen (the caller owns the job)."""
        if key in self._seen:
            return False
        self._seen[key] = None
        if len(self._seen) > self._limit:
            self._seen.popitem(last=False)
        return True

    def forget(self, key: str) -> None:
        self._seen.pop(key, None)
