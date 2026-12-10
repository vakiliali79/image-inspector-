"""``KeyManager`` backed by a self-hosted OpenBao server (Transit engine).

Mapping onto the KMS contract of :mod:`image_inspector.kms.base` (Plan §7.3):

- Every daily epoch version is its **own** Transit key, named
  ``ii-e-<destroy_at>-<8 hex>`` (``aes256-gcm96``, non-exportable, no plaintext backup).
  The destruction time is part of the name: fixed at creation and never changeable.
- ``wrap``/``unwrap`` are Transit ``encrypt``/``decrypt`` with ``associated_data`` (AAD
  authenticated by AES-GCM; checked against OpenBao 2.7.3).
- Destruction is enforced by the separate reaper process (:mod:`image_inspector.kms.reaper`),
  which deletes every key whose time has passed. The key holder marks each key deletable
  (``deletion_allowed``) when it creates it, because the reaper's token may only delete
  ``ii-e-*`` keys, not configure them. The key holder's token cannot delete, so
  ``request_destroy`` is a no-op here; the guarantee never depended on it.
- Each epoch already has a fresh key, so the 30-day key-object rotation of the contract
  has nothing to rotate: ``rotate`` returns the key family and ``info`` reports it as
  just created.

Transport: HTTP over the OpenBao Unix socket only (no TCP, no TLS needed; the socket's
group admits only the key holder and the reaper). The token is sent in a header and
never logged; error messages are fixed and carry no key material, token or response
text.
"""

import base64
import http.client
import json
import re
import secrets
import socket
from typing import Any, Final

from image_inspector.clock import Clock
from image_inspector.kms.base import (
    MAX_DESTROY_DELAY_SECONDS,
    KmsInfo,
    KmsRefusedError,
    KmsUnavailableError,
    VersionRef,
    VersionState,
    VersionStatus,
)

KEY_FAMILY: Final[str] = "ii-e"
KEY_NAME: Final[re.Pattern[str]] = re.compile(r"ii-e-(\d{9,11})-([0-9a-f]{8})")
KEY_TYPE: Final[str] = "aes256-gcm96"
CIPHERTEXT_PREFIX: Final[str] = "vault:v1:"  # OpenBao keeps Vault's prefix
MAX_DESTROY_HORIZON: Final[float] = 60 * 86400.0
RENEW_INTERVAL: Final[float] = 86400.0
_MAX_RESPONSE: Final[int] = 1 << 20


def key_name(destroy_at: float) -> str:
    return f"{KEY_FAMILY}-{int(destroy_at)}-{secrets.token_hex(4)}"


def destroy_time(name: str) -> float | None:
    """The destruction time fixed in a key's name, or None for a foreign name."""
    match = KEY_NAME.fullmatch(name)
    return float(match.group(1)) if match else None


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("openbao", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


class OpenBaoClient:
    """Minimal OpenBao HTTP client over a Unix socket (shared by key holder and reaper)."""

    def __init__(self, socket_path: str, token: str, timeout: float, clock: Clock) -> None:
        self._socket = socket_path
        self._token = token
        self._timeout = timeout
        self._clock = clock
        self._renewed: float | None = None

    def __repr__(self) -> str:  # never shows the token
        return f"OpenBaoClient(socket={self._socket!r})"

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        payload = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-Vault-Token": self._token, "Content-Type": "application/json"}
        conn = _UnixConnection(self._socket, self._timeout)
        try:
            conn.request(method, "/v1/" + path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(_MAX_RESPONSE + 1)
            status = resp.status
        except (OSError, http.client.HTTPException):
            raise KmsUnavailableError("KMS unreachable") from None
        finally:
            conn.close()
        if len(raw) > _MAX_RESPONSE:
            raise KmsRefusedError("KMS response too large")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            raise KmsUnavailableError("KMS sent an invalid response") from None
        if not isinstance(data, dict):
            raise KmsUnavailableError("KMS sent an invalid response")
        if status in (429, 500, 502, 503, 504):  # sealed, standby, overloaded
            raise KmsUnavailableError("KMS unavailable")
        return status, data

    def renew_if_due(self) -> None:
        """Keep the periodic token alive; at most once a day. Failures are left to the
        next call (an expired token shows up as a refusal there)."""
        now = self._clock.now()
        if self._renewed is not None and now - self._renewed < RENEW_INTERVAL:
            return
        status, _ = self.request("POST", "auth/token/renew-self", {})
        if status == 200:
            self._renewed = now


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _data(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    if not isinstance(data, dict):
        raise KmsUnavailableError("KMS sent an invalid response")
    return data


class OpenBaoKeyManager:
    """The key holder's and restore tool's view of OpenBao (contract: ``KeyManager``)."""

    def __init__(
        self, socket_path: str, token: str, timeout: float, clock: Clock, profile: str
    ) -> None:
        self._bao = OpenBaoClient(socket_path, token, timeout, clock)
        self._clock = clock
        self._profile = profile

    def __repr__(self) -> str:
        return "OpenBaoKeyManager()"

    def _call(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        self._bao.renew_if_due()
        return self._bao.request(method, path, body)

    @staticmethod
    def _name(ref: VersionRef) -> str:
        if ref.version != 1 or destroy_time(ref.key_id) is None:
            raise KmsRefusedError("invalid version reference")
        return ref.key_id

    def info(self) -> KmsInfo:
        return KmsInfo(
            profile=self._profile,
            backend="openbao",
            max_destroy_delay_seconds=MAX_DESTROY_DELAY_SECONDS,
            current_key_id=KEY_FAMILY,
            current_key_created=self._clock.now(),
        )

    def create_version(self, destroy_at: float) -> VersionRef:
        now = self._clock.now()
        if not now < destroy_at <= now + MAX_DESTROY_HORIZON:
            raise KmsRefusedError("destruction time out of range")
        name = key_name(destroy_at)
        status, _ = self._call("POST", f"transit/keys/{name}", {"type": KEY_TYPE})
        if status not in (200, 204):
            raise KmsRefusedError("KMS refused to create a key")
        # Mark it deletable now: the reaper's token may only delete `ii-e-*` keys and has
        # no right to change any setting (docker/openbao/policies/ii-reaper.hcl).
        status, _ = self._call("POST", f"transit/keys/{name}/config", {"deletion_allowed": True})
        if status not in (200, 204):
            raise KmsRefusedError("KMS refused to mark a key deletable")
        status, body = self._call("GET", f"transit/keys/{name}")
        if status != 200:
            raise KmsRefusedError("KMS refused to read the new key")
        data = _data(body)
        # Defence in depth: the policy already forbids these; refuse a key that has them.
        if (
            data.get("type") != KEY_TYPE
            or data.get("exportable") is not False
            or data.get("allow_plaintext_backup") is not False
            or data.get("latest_version") != 1
            or data.get("deletion_allowed") is not True
        ):
            raise KmsRefusedError("KMS key has unsafe settings")
        return VersionRef(name, 1)

    def wrap(self, ref: VersionRef, plaintext: bytes, aad: bytes) -> bytes:
        name = self._name(ref)
        status, body = self._call(
            "POST",
            f"transit/encrypt/{name}",
            {"plaintext": _b64(plaintext), "associated_data": _b64(aad)},
        )
        if status != 200:
            raise KmsRefusedError("KMS refused to wrap")
        ciphertext = _data(body).get("ciphertext")
        if not isinstance(ciphertext, str) or not ciphertext.startswith(CIPHERTEXT_PREFIX):
            raise KmsUnavailableError("KMS sent an invalid response")
        return ciphertext.encode("ascii")

    def unwrap(self, ref: VersionRef, ciphertext: bytes, aad: bytes) -> bytes:
        name = self._name(ref)
        try:
            text = ciphertext.decode("ascii")
        except UnicodeDecodeError:
            raise KmsRefusedError("invalid wrapped key") from None
        if not text.startswith(CIPHERTEXT_PREFIX):
            raise KmsRefusedError("invalid wrapped key")
        status, body = self._call(
            "POST", f"transit/decrypt/{name}", {"ciphertext": text, "associated_data": _b64(aad)}
        )
        if status != 200:  # destroyed key, wrong AAD, tampered ciphertext, bad token
            raise KmsRefusedError("version destroyed or unknown")
        plaintext = _data(body).get("plaintext")
        if not isinstance(plaintext, str):
            raise KmsUnavailableError("KMS sent an invalid response")
        try:
            return base64.b64decode(plaintext, validate=True)
        except ValueError:
            raise KmsUnavailableError("KMS sent an invalid response") from None

    def status(self, ref: VersionRef) -> VersionStatus:
        name = self._name(ref)
        destroy_at = destroy_time(name)
        if destroy_at is None:  # unreachable: checked by _name
            raise KmsRefusedError("invalid version reference")
        status, _ = self._call("GET", f"transit/keys/{name}")
        past = self._clock.now() >= destroy_at
        state: VersionState
        if status == 200:
            state = "destroy_pending" if past else "enabled"
        elif status == 404:
            state = "destroyed" if past else "unknown"
        else:
            raise KmsRefusedError("KMS refused to report a key")
        return VersionStatus(state, destroy_at)

    def request_destroy(self, ref: VersionRef) -> None:
        """No-op: only the reaper may delete keys (its token, not the key holder's)."""
        self._name(ref)

    def rotate(self) -> str:
        return KEY_FAMILY

    def delete_key_object(self, key_id: str) -> bool:
        return False
