"""KMS emulator for development and tests (never production).

A separate process, ``python -m image_inspector.kms.emulator``, that behaves like the
external KMS the plan requires (Plan §7.3): non-exportable versioned keys, destruction
times fixed when a version is created and enforced by the emulator itself (no request
from the service needed), a configurable destruction delay of at most 24 hours,
destruction state reporting, credential checks and key-object rotation. An outage is a
stopped emulator process. ``--fail-destroy`` simulates a provider that does not enforce
destruction (failure case F6).

It refuses to run with ``--profile production``; the key holder's production profile
refuses the emulator as a backend. Its version material lives in a state file (0600)
because it is a stand-in: a real KMS never exposes it. Destroyed versions have their
material removed from that file.

:class:`EmulatorKeyManager` is the client side of the ``KeyManager`` interface.
"""

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import signal
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any, Final

from image_inspector.clock import Clock, clock_from_env
from image_inspector.crypto import aead
from image_inspector.ipc import IpcError, b64, recv_msg, request, send_msg, unb64
from image_inspector.kms.base import (
    MAX_DESTROY_DELAY_SECONDS,
    KmsInfo,
    KmsRefusedError,
    KmsUnavailableError,
    VersionRef,
    VersionState,
    VersionStatus,
)

STATE_NAME: Final[str] = "kms-emulator-state.json"
_MAX_DESTROY_HORIZON: Final[float] = 60 * 86400.0
_ENFORCE_INTERVAL: Final[float] = 0.2


def credential_hash(credential: str) -> str:
    return hashlib.sha256(b"ii-kms-emulator:" + credential.encode("utf-8")).hexdigest()


class EmulatorState:
    """The emulator's persistent state; all access under one lock."""

    def __init__(self, directory: Path, clock: Clock, delay: float, fail_destroy: bool) -> None:
        self._path = directory / STATE_NAME
        self._clock = clock
        self._delay = delay
        self._fail_destroy = fail_destroy
        self.lock = threading.Lock()
        self.data: dict[str, Any] = json.loads(self._path.read_text(encoding="ascii"))

    @staticmethod
    def initialise(directory: Path, profile: str, credential: str, now: float) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / STATE_NAME
        if path.exists():
            raise SystemExit("emulator state already exists")
        key_id = "k" + secrets.token_hex(8)
        data = {
            "profile": profile,
            "credential_sha256": credential_hash(credential),
            "current_key_id": key_id,
            "keys": {key_id: {"created": now, "next_version": 1, "versions": {}}},
        }
        _write_json(path, data)

    def save(self) -> None:
        _write_json(self._path, self.data)

    def enforce(self) -> None:
        """Provider-side destruction: every version past ``destroy_at + delay`` loses its
        material, without any request from the service."""
        now = self._clock.now()
        changed = False
        for key in self.data["keys"].values():
            for version in key["versions"].values():
                if version["state"] == "destroyed" or self._fail_destroy:
                    continue
                if now >= version["destroy_at"] + self._delay:
                    version["state"] = "destroyed"
                    version.pop("material", None)
                    changed = True
                elif now >= version["destroy_at"] and version["state"] != "destroy_pending":
                    version["state"] = "destroy_pending"
                    changed = True
        if changed:
            self.save()


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        try:
            msg = recv_msg(self.request)
        except IpcError:
            return
        try:
            reply = self.server.dispatch(msg)
        except KmsRefusedError as exc:
            reply = {"ok": False, "error": "refused", "reason": exc.message}
        except Exception:
            reply = {"ok": False, "error": "internal"}
        with contextlib.suppress(IpcError):
            send_msg(self.request, reply)


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, state: EmulatorState, clock: Clock, delay: float) -> None:
        self.state = state
        self.clock = clock
        self.delay = delay
        super().__init__(path, _Handler)

    def dispatch(self, msg: dict[str, Any]) -> dict[str, Any]:
        cred = msg.get("credential")
        st = self.state
        with st.lock:
            st.enforce()
            data = st.data
            if type(cred) is not str or not hmac.compare_digest(
                credential_hash(cred), data["credential_sha256"]
            ):
                raise KmsRefusedError("credential rejected")
            op = msg.get("op")
            now = self.clock.now()
            if op == "info":
                key = data["keys"][data["current_key_id"]]
                return {
                    "ok": True,
                    "profile": data["profile"],
                    "delay": int(self.delay),
                    "key_id": data["current_key_id"],
                    "key_created": key["created"],
                }
            if op == "create_version":
                destroy_at = msg.get("destroy_at")
                if not isinstance(destroy_at, int | float) or not (
                    now < destroy_at <= now + _MAX_DESTROY_HORIZON
                ):
                    raise KmsRefusedError("destruction time out of range")
                key_id = data["current_key_id"]
                key = data["keys"][key_id]
                number = key["next_version"]
                key["next_version"] = number + 1
                key["versions"][str(number)] = {
                    "material": b64(aead.new_key()),
                    "created": now,
                    "destroy_at": float(destroy_at),
                    "state": "enabled",
                }
                st.save()
                return {"ok": True, "ref": VersionRef(key_id, number).encode()}
            ref = VersionRef.decode(str(msg.get("ref", "")))
            key = data["keys"].get(ref.key_id)
            version = key["versions"].get(str(ref.version)) if key else None
            if op == "status":
                if version is None:
                    return {"ok": True, "state": "unknown", "destroy_at": None}
                return {"ok": True, "state": version["state"], "destroy_at": version["destroy_at"]}
            if op == "request_destroy":
                if version is not None and version["state"] != "destroyed":
                    version["destroy_at"] = min(version["destroy_at"], now)
                    st.save()
                    st.enforce()
                return {"ok": True}
            if op == "delete_key":
                if key is None or ref.key_id == data["current_key_id"]:
                    return {"ok": True, "deleted": False}
                if all(v["state"] == "destroyed" for v in key["versions"].values()):
                    del data["keys"][ref.key_id]
                    st.save()
                    return {"ok": True, "deleted": True}
                return {"ok": True, "deleted": False}
            if version is None or version["state"] == "destroyed" or "material" not in version:
                raise KmsRefusedError("version destroyed or unknown")
            material = unb64(version["material"])
            payload = unb64(msg.get("data"))
            context = unb64(msg.get("aad"))
            if op == "wrap":
                return {"ok": True, "data": b64(aead.seal(material, payload, context))}
            if op == "unwrap":
                try:
                    return {"ok": True, "data": b64(aead.open_sealed(material, payload, context))}
                except aead.CryptoError:
                    raise KmsRefusedError("unwrap failed") from None
            raise KmsRefusedError("unknown operation")


def _rotate(state: EmulatorState, now: float) -> str:
    key_id = "k" + secrets.token_hex(8)
    state.data["keys"][key_id] = {"created": now, "next_version": 1, "versions": {}}
    state.data["current_key_id"] = key_id
    state.save()
    return key_id


class _RotatingServer(_Server):
    def dispatch(self, msg: dict[str, Any]) -> dict[str, Any]:
        if msg.get("op") == "rotate":
            cred = msg.get("credential")
            with self.state.lock:
                if type(cred) is not str or not hmac.compare_digest(
                    credential_hash(cred), self.state.data["credential_sha256"]
                ):
                    raise KmsRefusedError("credential rejected")
                return {"ok": True, "key_id": _rotate(self.state, self.clock.now())}
        return super().dispatch(msg)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="image_inspector.kms.emulator")
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--profile", required=True, choices=["development", "test", "production"])
    parser.add_argument("--destroy-delay-seconds", type=float, default=MAX_DESTROY_DELAY_SECONDS)
    parser.add_argument("--fail-destroy", action="store_true")
    parser.add_argument("--init", action="store_true", help="create the state, then exit")
    args = parser.parse_args(argv)
    if args.profile == "production":
        print("the KMS emulator refuses the production profile", file=sys.stderr)
        return 2
    if not 0 <= args.destroy_delay_seconds <= MAX_DESTROY_DELAY_SECONDS:
        print("destruction delay must be between 0 and 24 hours", file=sys.stderr)
        return 2
    credential = os.environ.get("KMS_CREDENTIAL", "")
    if len(credential) < 16:
        print("KMS_CREDENTIAL must be set (at least 16 characters)", file=sys.stderr)
        return 2
    clock = clock_from_env(args.profile)
    state_dir = Path(args.state_dir)
    if args.init:
        EmulatorState.initialise(state_dir, args.profile, credential, clock.now())
        return 0
    state = EmulatorState(state_dir, clock, args.destroy_delay_seconds, args.fail_destroy)
    if state.data["profile"] != args.profile:
        print("emulator state belongs to another profile", file=sys.stderr)
        return 2
    with contextlib.suppress(FileNotFoundError):
        os.unlink(args.socket)
    server = _RotatingServer(args.socket, state, clock, args.destroy_delay_seconds)
    os.chmod(args.socket, 0o600)
    stop = threading.Event()

    def enforce_loop() -> None:
        while not stop.wait(_ENFORCE_INTERVAL):
            with state.lock:
                state.enforce()

    threading.Thread(target=enforce_loop, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        stop.set()
        server.server_close()
    return 0


class EmulatorKeyManager:
    """Client of the emulator process, implementing ``KeyManager``."""

    def __init__(self, socket_path: str, credential: str, timeout: float = 5.0) -> None:
        self._path = socket_path
        self._credential = credential
        self._timeout = timeout

    def __repr__(self) -> str:
        return "EmulatorKeyManager(credential=**********)"

    def _call(self, op: str, **fields: Any) -> dict[str, Any]:
        try:
            reply = request(
                self._path, {"op": op, "credential": self._credential, **fields}, self._timeout
            )
        except (IpcError, TimeoutError):
            raise KmsUnavailableError("KMS unreachable") from None
        if reply.get("ok") is not True:
            if reply.get("error") == "refused":
                raise KmsRefusedError("KMS refused the operation")
            raise KmsUnavailableError("KMS internal error")
        return reply

    def info(self) -> KmsInfo:
        r = self._call("info")
        return KmsInfo(
            profile=str(r["profile"]),
            backend="emulator",
            max_destroy_delay_seconds=int(r["delay"]),
            current_key_id=str(r["key_id"]),
            current_key_created=float(r["key_created"]),
        )

    def create_version(self, destroy_at: float) -> VersionRef:
        return VersionRef.decode(str(self._call("create_version", destroy_at=destroy_at)["ref"]))

    def wrap(self, ref: VersionRef, plaintext: bytes, aad: bytes) -> bytes:
        return unb64(
            self._call("wrap", ref=ref.encode(), data=b64(plaintext), aad=b64(aad))["data"]
        )

    def unwrap(self, ref: VersionRef, ciphertext: bytes, aad: bytes) -> bytes:
        reply = self._call("unwrap", ref=ref.encode(), data=b64(ciphertext), aad=b64(aad))
        return unb64(reply["data"])

    def status(self, ref: VersionRef) -> VersionStatus:
        r = self._call("status", ref=ref.encode())
        state: VersionState = "unknown"
        if r["state"] == "enabled":
            state = "enabled"
        elif r["state"] == "destroy_pending":
            state = "destroy_pending"
        elif r["state"] == "destroyed":
            state = "destroyed"
        destroy_at = r.get("destroy_at")
        return VersionStatus(state, float(destroy_at) if destroy_at is not None else None)

    def request_destroy(self, ref: VersionRef) -> None:
        self._call("request_destroy", ref=ref.encode())

    def rotate(self) -> str:
        return str(self._call("rotate")["key_id"])

    def delete_key_object(self, key_id: str) -> bool:
        return bool(self._call("delete_key", ref=f"{key_id}/0")["deleted"])


if __name__ == "__main__":
    sys.exit(main())
