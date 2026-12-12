"""Client of the key-holder process, used by the bot (and, from P11, the API).

The client never sees an epoch key or the KMS credential. Errors:
:class:`KeyHolderUnavailableError` (process unreachable, or no usable key: the caller enters
maintenance) and :class:`KeyHolderRefusedError` (the request is not allowed).
"""

import os
import time
from collections.abc import Callable
from typing import Any, Final

from image_inspector.errors import InspectorError
from image_inspector.ipc import IpcError, PeerRefusedError, b64, request, unb64

_RETRIES: Final[int] = 5
_RETRY_DELAY: Final[float] = 0.05


class KeyHolderUnavailableError(InspectorError):
    """The key holder cannot serve (unreachable, no current key, KMS unreachable)."""


class KeyHolderRefusedError(InspectorError):
    """The key holder refused the request (wrong or expired epoch, expired client)."""


class _UnregisteredError(Exception):
    pass


class KeyHolderClient:
    def __init__(
        self,
        socket_path: str,
        timeout: float = 10.0,
        served_oldest: Callable[[], int | None] | None = None,
        *,
        separate_uid: bool = False,
    ) -> None:
        """``separate_uid`` (production): refuse a key holder that runs in this process's
        own user ID. The key holder must be a separate user, so the bot's and the API's
        user never holds the KMS credential or the epoch keys (docs/DEPLOYMENT.md)."""
        self._path = socket_path
        self._timeout = timeout
        self._refuse_uid = os.geteuid() if separate_uid else None
        # Reports this process's oldest unwrapped generation when it (re-)registers, so a
        # restarted key holder still applies the client's age limit (Plan §7.3).
        self.served_oldest = served_oldest

    @property
    def socket_path(self) -> str:
        return self._path

    def call(self, op: str, **fields: Any) -> dict[str, Any]:
        try:
            return self._call(op, **fields)
        except _UnregisteredError:
            if op == "hello":
                raise KeyHolderRefusedError("key holder refused (unregistered)") from None
            self.hello()
            try:
                return self._call(op, **fields)
            except _UnregisteredError:
                raise KeyHolderRefusedError("key holder refused (unregistered)") from None

    def _call(self, op: str, **fields: Any) -> dict[str, Any]:
        """One request. Connection failures and a key holder that has just handed over
        are retried briefly (the successor takes over the socket atomically)."""
        last = "unavailable"
        for attempt in range(_RETRIES):
            try:
                reply = request(
                    self._path, {"op": op, **fields}, self._timeout, refuse_uid=self._refuse_uid
                )
            except PeerRefusedError:
                raise KeyHolderRefusedError("key holder refused (same user ID)") from None
            except (IpcError, TimeoutError, OSError):
                last = "unavailable"
            else:
                if reply.get("ok") is True:
                    return reply
                last = str(reply.get("error", "internal"))
                if last == "unregistered":
                    raise _UnregisteredError("unregistered")
                if last != "unavailable":
                    break
            if attempt + 1 < _RETRIES:
                time.sleep(_RETRY_DELAY * (attempt + 1))
        if last == "refused" or last == "forbidden":
            raise KeyHolderRefusedError(f"key holder refused ({last})")
        raise KeyHolderUnavailableError(f"key holder unavailable ({last})")

    def hello(self) -> dict[str, Any]:
        oldest = self.served_oldest() if self.served_oldest is not None else None
        return self._call("hello", served_oldest=oldest)

    def status(self) -> dict[str, Any]:
        return self.call("status")

    def wrap(self, purpose: str, epoch: int, aad: bytes, plaintext: bytes) -> bytes:
        reply = self.call("wrap", purpose=purpose, epoch=epoch, aad=b64(aad), data=b64(plaintext))
        return unb64(reply["data"])

    def unwrap(self, purpose: str, epoch: int, aad: bytes, ciphertext: bytes) -> bytes:
        reply = self.call(
            "unwrap", purpose=purpose, epoch=epoch, aad=b64(aad), data=b64(ciphertext)
        )
        return unb64(reply["data"])

    def bootstrap(self) -> list[dict[str, Any]]:
        return list(self.call("bootstrap")["rows"])

    def provision(self) -> list[dict[str, Any]]:
        return list(self.call("provision")["rows"])

    def reload(self) -> dict[str, Any]:
        return self.call("reload")

    def roll_prepare(self, incoming: int) -> dict[str, Any] | None:
        row = self.call("roll_prepare", incoming=incoming).get("row")
        return dict(row) if isinstance(row, dict) else None

    def roll_confirm(self) -> str:
        return str(self.call("roll_confirm")["result"])

    def roll_abort(self) -> str:
        return str(self.call("roll_abort")["result"])

    def handover(self) -> bool:
        return bool(self.call("handover")["handed_over"])

    def kms_status(self, refs: list[str]) -> dict[str, dict[str, Any]]:
        return dict(self.call("kms_status", refs=refs)["states"])

    def kms_request_destroy(self, refs: list[str]) -> int:
        return int(self.call("kms_request_destroy", refs=refs)["sent"])

    def kms_rotate_if_due(self) -> bool:
        return bool(self.call("kms_rotate_if_due")["rotated"])

    def kms_delete_key(self, key_id: str) -> bool:
        return bool(self.call("kms_delete_key", key_id=key_id)["deleted"])

    def test_fault(self, fault: str | None) -> None:
        self.call("test_fault", fault=fault)
