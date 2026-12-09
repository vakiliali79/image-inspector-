"""``KeyManager``: the only interface between this service and the external KMS (Plan §7.3).

The master key never leaves the KMS. The service may only create versions whose
destruction time is fixed at creation, wrap and unwrap epoch keys with a version, ask for
a version's state, send an explicit (redundant) destruction request, and rotate the key
object. There is no operation that exports a master key or changes a destruction time.

Only the key-holder process and the restore tool construct a ``KeyManager``; they are the
only holders of the KMS credential.
"""

from dataclasses import dataclass
from typing import Final, Literal, Protocol

from image_inspector.errors import InspectorError

MAX_DESTROY_DELAY_SECONDS: Final[int] = 24 * 3600
VersionState = Literal["enabled", "destroy_pending", "destroyed", "unknown"]


class KmsError(InspectorError):
    """Base class for KMS failures. Messages are fixed and contain no key material."""


class KmsUnavailableError(KmsError):
    """The KMS could not be reached (network, outage, timeout)."""


class KmsRefusedError(KmsError):
    """The KMS refused the operation (destroyed version, bad credential, bad request)."""


@dataclass(frozen=True, slots=True)
class VersionRef:
    key_id: str
    version: int

    def encode(self) -> str:
        return f"{self.key_id}/{self.version}"

    @classmethod
    def decode(cls, text: str) -> "VersionRef":
        key_id, _, version = text.partition("/")
        if not key_id or not version.isdigit():
            raise KmsRefusedError("invalid version reference")
        return cls(key_id, int(version))


@dataclass(frozen=True, slots=True)
class KmsInfo:
    profile: str
    backend: str
    max_destroy_delay_seconds: int
    current_key_id: str
    current_key_created: float


@dataclass(frozen=True, slots=True)
class VersionStatus:
    state: VersionState
    destroy_at: float | None


class KeyManager(Protocol):
    def info(self) -> KmsInfo: ...

    def create_version(self, destroy_at: float) -> VersionRef:
        """A new version of the current key object, destroyed by the provider starting at
        ``destroy_at`` (fixed now, never changeable) and completed within the documented
        maximum delay."""
        ...

    def wrap(self, ref: VersionRef, plaintext: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, ref: VersionRef, ciphertext: bytes, aad: bytes) -> bytes: ...

    def status(self, ref: VersionRef) -> VersionStatus: ...

    def request_destroy(self, ref: VersionRef) -> None:
        """Redundant explicit destruction request; the guarantee never depends on it."""
        ...

    def rotate(self) -> str:
        """Create a new key object for new versions (30-day rotation); returns its id."""
        ...

    def delete_key_object(self, key_id: str) -> bool:
        """Delete a key object whose versions are all destroyed. False if not yet allowed."""
        ...
