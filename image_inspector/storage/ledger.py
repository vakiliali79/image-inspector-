"""The deletion ledger (Plan §8.2): deletion records that survive crashes and restores.

Each line of ``ledger.db`` is a JSON object. Entries carry only a sequence number, a scope
(``image`` or ``user``), a random target ID (``image_id`` or the internal ``account_id``;
never ``user_key`` or a Telegram ID), the purge time and a chained MAC::

    mac = HMAC-SHA256(mac_key, previous_mac || canonical(entry))

The first entry chains from 64 zeros. Pruning (14 days) replaces the pruned prefix by one
``checkpoint`` entry that names the MAC of the last pruned entry (the anchor) and is itself
authenticated, so the remaining chain stays verifiable. Removing, reordering or editing an
entry breaks the chain; forging one needs the MAC key.

Copies are kept in the data volume and the local backup volume (and in every backup set).
:meth:`Ledger.load` verifies every copy, ignores broken ones (reported), merges the valid
ones (the union of their tombstones; deleting more is the safe direction) and rewrites the
copies to the merged chain. Whether the result reaches the head recorded in the database is
checked by :meth:`LedgerState.reaches`; the caller fails closed when it does not.
"""

import contextlib
import hashlib
import hmac
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from image_inspector.errors import StorageError

LEDGER_FILENAME: Final[str] = "ledger.db"
GENESIS: Final[str] = "0" * 64
Scope = Literal["image", "user"]
SCOPES: Final[frozenset[str]] = frozenset({"image", "user"})
_MAX_LINE: Final[int] = 4096


@dataclass(frozen=True)
class Entry:
    seq: int
    scope: str  # "image", "user" or "checkpoint"
    target: str  # for a checkpoint: the anchor MAC
    at: float
    mac: str

    def body(self) -> bytes:
        return json.dumps(
            {"seq": self.seq, "scope": self.scope, "target": self.target, "at": self.at},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")

    def line(self) -> bytes:
        data = {"seq": self.seq, "scope": self.scope, "target": self.target, "at": self.at}
        data["mac"] = self.mac
        return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def _mac(key: bytes, prev: str, body: bytes) -> str:
    return hmac.new(key, prev.encode("ascii") + body, hashlib.sha256).hexdigest()


def _checkpoint_mac(key: bytes, body: bytes) -> str:
    return hmac.new(key, b"checkpoint:" + body, hashlib.sha256).hexdigest()


@dataclass
class Chain:
    """One verified copy: an optional checkpoint followed by chained entries."""

    entries: list[Entry] = field(default_factory=list)

    @property
    def head(self) -> tuple[int, str]:
        if not self.entries:
            return 0, GENESIS
        last = self.entries[-1]
        return last.seq, (last.target if last.scope == "checkpoint" else last.mac)

    def macs(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for e in self.entries:
            out[e.seq] = e.target if e.scope == "checkpoint" else e.mac
        return out

    def tombstones(self) -> set[tuple[str, str]]:
        return {(e.scope, e.target) for e in self.entries if e.scope in SCOPES}


def verify(data: bytes, key: bytes) -> Chain:
    """Parse and verify one copy. Raises :class:`StorageError` on any defect."""
    chain = Chain()
    prev = GENESIS
    expected_seq = 1
    for number, raw in enumerate(data.split(b"\n")):
        if not raw:
            continue
        if len(raw) > _MAX_LINE:
            raise StorageError("ledger line too long")
        try:
            obj: Any = json.loads(raw)
            entry = Entry(
                int(obj["seq"]), str(obj["scope"]), str(obj["target"]), float(obj["at"]),
                str(obj["mac"]),
            )  # fmt: skip
        except (ValueError, KeyError, TypeError):
            raise StorageError("ledger line malformed") from None
        if entry.scope == "checkpoint":
            if number != 0 or chain.entries:
                raise StorageError("ledger checkpoint not first")
            if not hmac.compare_digest(entry.mac, _checkpoint_mac(key, entry.body())):
                raise StorageError("ledger checkpoint MAC mismatch")
            prev = entry.target
            expected_seq = entry.seq + 1
            chain.entries.append(entry)
            continue
        if entry.scope not in SCOPES or entry.seq != expected_seq:
            raise StorageError("ledger chain broken")
        if not hmac.compare_digest(entry.mac, _mac(key, prev, entry.body())):
            raise StorageError("ledger MAC mismatch")
        chain.entries.append(entry)
        prev = entry.mac
        expected_seq += 1
    return chain


def _read(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        return b"\x00"  # unreadable: treated as broken
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


@dataclass
class LedgerState:
    chain: Chain
    valid: list[Path]
    broken: list[Path]
    missing: list[Path]
    # (seq -> mac) of every valid copy as read, before merging.
    seen: list[dict[int, str]]

    @property
    def any_valid(self) -> bool:
        return bool(self.valid)

    def reaches(self, seq: int, mac: str) -> bool:
        """True if some valid copy contains the database's recorded head, or is ahead of it
        with a checkpoint beyond it (the head was pruned)."""
        if seq == 0:
            return True
        for macs in self.seen:
            if macs.get(seq) == mac:
                return True
            if macs and min(macs) > seq:
                return True  # pruned past the head: the head is older than 14 days
        return False

    def tombstones(self) -> set[tuple[str, str]]:
        return self.chain.tombstones()


class Ledger:
    """The ledger copies at ``paths`` (data volume first, then the backup volume)."""

    def __init__(self, paths: Iterable[Path], mac_key: bytes) -> None:
        self._paths = list(paths)
        self._key = mac_key
        self._chain: Chain | None = None

    @property
    def paths(self) -> list[Path]:
        return list(self._paths)

    def load(self, extra: Iterable[bytes] = ()) -> LedgerState:
        """Verify every copy (plus ``extra`` copies, e.g. from backup sets), merge the valid
        ones and rewrite every local copy to the merged chain."""
        valid: list[Path] = []
        broken: list[Path] = []
        missing: list[Path] = []
        chains: list[Chain] = []
        for path in self._paths:
            data = _read(path)
            if data is None:
                missing.append(path)
                continue
            try:
                chains.append(verify(data, self._key))
                valid.append(path)
            except StorageError:
                broken.append(path)
        for data in extra:
            with contextlib.suppress(StorageError):
                chains.append(verify(data, self._key))
        seen = [c.macs() for c in chains]
        merged = self._merge(chains)
        self._chain = merged
        state = LedgerState(merged, valid, broken, missing, seen)
        if chains:
            self._rewrite_all()
        return state

    def _merge(self, chains: list[Chain]) -> Chain:
        if not chains:
            return Chain()
        base = max(chains, key=lambda c: c.head[0])
        merged = Chain(list(base.entries))
        known = merged.tombstones()
        extra: list[tuple[str, str, float]] = []
        for chain in chains:
            for e in chain.entries:
                if e.scope in SCOPES and (e.scope, e.target) not in known:
                    known.add((e.scope, e.target))
                    extra.append((e.scope, e.target, e.at))
        for scope, target, at in sorted(extra, key=lambda x: x[2]):
            merged.entries.append(self._next(merged, scope, target, at))
        return merged

    def _next(self, chain: Chain, scope: str, target: str, at: float) -> Entry:
        seq, prev = chain.head
        draft = Entry(seq + 1, scope, target, at, "")
        return Entry(seq + 1, scope, target, at, _mac(self._key, prev, draft.body()))

    def _data(self) -> bytes:
        if self._chain is None:
            raise StorageError("ledger not loaded")
        return b"".join(e.line() for e in self._chain.entries)

    def _rewrite_all(self) -> None:
        data = self._data()
        for path in self._paths:
            if _read(path) != data:
                _write_atomic(path, data)

    def initialise(self) -> None:
        """Create empty copies (a new installation with no user content)."""
        self._chain = Chain()
        for path in self._paths:
            if not path.exists():
                _write_atomic(path, b"")

    @property
    def chain(self) -> Chain:
        if self._chain is None:
            raise StorageError("ledger not loaded")
        return self._chain

    def contains(self, scope: str, target: str) -> bool:
        return (scope, target) in self.chain.tombstones()

    def append(self, scope: Scope, target: str, at: float) -> tuple[int, str]:
        """Append a tombstone to every copy with fsync. Any failure raises (the purge must
        not proceed without a durable ledger entry in both locations)."""
        if scope not in SCOPES or not target:
            raise StorageError("invalid ledger entry")
        chain = self.chain
        entry = self._next(chain, scope, target, at)
        line = entry.line()
        for path in self._paths:
            try:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(fd, line)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                raise StorageError("ledger write failed") from None
        chain.entries.append(entry)
        return entry.seq, entry.mac

    def prune(self, before: float) -> int:
        """Replace entries older than ``before`` by one checkpoint (Plan §8.2: 14 days)."""
        chain = self.chain
        real = [e for e in chain.entries if e.scope in SCOPES]
        old: list[Entry] = []
        for e in real:  # only a prefix can be pruned
            if e.at >= before:
                break
            old.append(e)
        if not old:
            return 0
        last = old[-1]
        draft = Entry(last.seq, "checkpoint", last.mac, last.at, "")
        checkpoint = Entry(
            last.seq, "checkpoint", last.mac, last.at, _checkpoint_mac(self._key, draft.body())
        )
        self._chain = Chain([checkpoint, *[e for e in real if e.seq > last.seq]])
        data = self._data()
        for path in self._paths:
            _write_atomic(path, data)
        return len(old)

    def copy_bytes(self) -> bytes:
        return self._data()
