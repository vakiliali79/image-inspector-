"""AES-256-GCM sealing with associated data, and key-check values (Plan §7.2).

A sealed value is ``version (1 byte) || nonce (12 bytes) || ciphertext+tag``. Every seal
uses a fresh 96-bit random nonce. The associated data (AAD) binds a ciphertext to its
place (account, image, table, column, row, key scope, generation, epoch), so a ciphertext
copied elsewhere fails to open. There is no fallback to plaintext: every failure raises
:class:`CryptoError` with a fixed message.
"""

import hashlib
import hmac
import secrets
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from image_inspector.errors import InspectorError

KEY_BYTES: Final[int] = 32
NONCE_BYTES: Final[int] = 12
FORMAT_V1: Final[int] = 1
OVERHEAD: Final[int] = 1 + NONCE_BYTES + 16
_CHECK_LABEL: Final[bytes] = b"image-inspector:key-check:v1"


class CryptoError(InspectorError):
    """Decryption or key handling failed (wrong key, tampering, wrong AAD, bad format)."""


def new_key() -> bytes:
    return secrets.token_bytes(KEY_BYTES)


def _check_key(key: bytes | bytearray | memoryview) -> bytes:
    raw = bytes(key)
    if len(raw) != KEY_BYTES:
        raise CryptoError("invalid key length")
    return raw


def seal(key: bytes | bytearray | memoryview, plaintext: bytes, aad: bytes) -> bytes:
    nonce = secrets.token_bytes(NONCE_BYTES)
    body = AESGCM(_check_key(key)).encrypt(nonce, plaintext, aad)
    return bytes([FORMAT_V1]) + nonce + body


def open_sealed(key: bytes | bytearray | memoryview, sealed: bytes, aad: bytes) -> bytes:
    if len(sealed) < OVERHEAD or sealed[0] != FORMAT_V1:
        raise CryptoError("invalid ciphertext format")
    nonce = sealed[1 : 1 + NONCE_BYTES]
    try:
        return AESGCM(_check_key(key)).decrypt(nonce, sealed[1 + NONCE_BYTES :], aad)
    except InvalidTag:
        raise CryptoError("decryption failed") from None


def key_check(key: bytes | bytearray | memoryview) -> str:
    """A public check value for a key (HMAC of a fixed label; reveals nothing usable)."""
    return hmac.new(_check_key(key), _CHECK_LABEL, hashlib.sha256).hexdigest()[:32]


def aad(*parts: str | int) -> bytes:
    """Unambiguous AAD from parts (length-prefixed, so no two part lists collide)."""
    out = bytearray(b"ii1")
    for part in parts:
        data = str(part).encode("utf-8")
        out += len(data).to_bytes(4, "big") + data
    return bytes(out)
