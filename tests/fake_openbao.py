"""A small in-process stand-in for OpenBao's Transit engine, over a Unix socket.

It models what ``image_inspector.kms.openbao`` and the reaper rely on, as observed against
OpenBao 2.7.3 (docs/OPENBAO_FA.md, "verification"):

- ``ii-keyholder`` token: create ``ii-e-*`` keys (``aes256-gcm96`` only), mark them
  deletable (``deletion_allowed`` = true only), read them, encrypt/decrypt with
  ``associated_data``; nothing else (403).
- ``ii-reaper`` token: list key names and delete ``ii-e-*`` keys; nothing else (403), no
  configuration at all.
- Deletion needs ``deletion_allowed``; a deleted key is gone (404) and a re-created key
  of the same name cannot decrypt the old ciphertext.
- ``sealed`` makes every request answer 503, as a sealed server does.

The ciphertext is not encryption (it is a test double); it is bound to the key's
incarnation, the plaintext and the AAD, so a wrong AAD or a tampered text is refused.
"""

import base64
import contextlib
import http.server
import json
import os
import secrets
import socketserver
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PREFIX = "vault:v1:"


@dataclass
class _Key:
    incarnation: str
    type: str
    deletion_allowed: bool = False


@dataclass
class FakeOpenBao:
    socket_path: Path
    keyholder_token: str
    reaper_token: str
    sealed: bool = False
    keys: dict[str, _Key] = field(default_factory=dict)
    requests: list[tuple[str, str, str]] = field(default_factory=list)  # role, method, path
    _server: socketserver.ThreadingUnixStreamServer | None = None

    def role(self, token: str | None) -> str | None:
        if token == self.keyholder_token:
            return "keyholder"
        if token == self.reaper_token:
            return "reaper"
        return None

    # -------------------------------------------------------------- semantics

    def handle(
        self, method: str, path: str, token: str | None, body: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | bytes | None]:
        if self.sealed:
            return 503, {"errors": ["Vault is sealed"]}
        role = self.role(token)
        if role is None:
            return 403, {"errors": ["permission denied"]}
        self.requests.append((role, method, path))
        parts = path.split("/")
        if path == "auth/token/renew-self" and method == "POST":
            return 200, {"auth": {"lease_duration": 2592000}}
        if role == "keyholder":
            return self._keyholder(method, parts, body)
        return self._reaper(method, parts, body)

    def _keyholder(
        self, method: str, parts: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | None]:
        if (
            len(parts) == 4
            and parts[:2] == ["transit", "keys"]
            and parts[2].startswith("ii-e-")
            and parts[3] == "config"
            and method == "POST"
        ):
            if body != {"deletion_allowed": True}:  # `true` is the only allowed value
                return 403, {"errors": ["permission denied"]}
            key = self.keys.get(parts[2])
            if key is None:
                return 400, {"errors": ["no existing key named " + parts[2]]}
            key.deletion_allowed = True
            return 204, None
        if len(parts) != 3 or parts[0] != "transit" or not parts[2].startswith("ii-e-"):
            return 403, {"errors": ["permission denied"]}
        kind, name = parts[1], parts[2]
        if kind == "keys" and method == "POST":
            if set(body) - {"type"} or body.get("type") != "aes256-gcm96":
                return 403, {"errors": ["permission denied"]}
            self.keys.setdefault(name, _Key(secrets.token_hex(8), body["type"]))
            return 204, None
        if kind == "keys" and method == "GET":
            key = self.keys.get(name)
            if key is None:
                return 404, {"errors": []}
            return 200, {"data": {
                "name": name, "type": key.type, "exportable": False,
                "allow_plaintext_backup": False, "deletion_allowed": key.deletion_allowed,
                "latest_version": 1,
            }}  # fmt: skip
        key = self.keys.get(name)
        if kind == "encrypt" and method == "POST":
            if key is None:
                return 400, {"errors": ["encryption key not found"]}
            blob = json.dumps([key.incarnation, body["plaintext"], body.get("associated_data")])
            return 200, {"data": {"ciphertext": PREFIX + _b64(blob.encode())}}
        if kind == "decrypt" and method == "POST":
            text = str(body.get("ciphertext", ""))
            try:
                inc, plaintext, aad = json.loads(base64.b64decode(text.removeprefix(PREFIX)))
            except ValueError:
                return 400, {"errors": ["invalid ciphertext"]}
            if key is None:
                return 400, {"errors": ["encryption key not found"]}
            if inc != key.incarnation or aad != body.get("associated_data"):
                return 400, {"errors": ["cipher: message authentication failed"]}
            return 200, {"data": {"plaintext": plaintext}}
        return 403, {"errors": ["permission denied"]}

    def _reaper(
        self, method: str, parts: list[str], body: dict[str, Any]
    ) -> tuple[int, dict[str, Any] | None]:
        if parts == ["transit", "keys"] and method == "LIST":
            if not self.keys:
                return 404, {"errors": []}
            return 200, {"data": {"keys": sorted(self.keys)}}
        if (
            len(parts) == 3
            and parts[:2] == ["transit", "keys"]
            and parts[2].startswith("ii-e-")
            and method == "DELETE"
        ):
            key = self.keys.get(parts[2])
            if key is not None and not key.deletion_allowed:
                return 400, {"errors": ["deletion is not allowed for this key"]}
            self.keys.pop(parts[2], None)
            return 204, None
        return 403, {"errors": ["permission denied"]}

    # -------------------------------------------------------------- server

    def start(self) -> None:
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:  # quiet
                pass

            def _any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else {}
                path = self.path.removeprefix("/v1/")
                status, out = fake.handle(
                    self.command, path, self.headers.get("X-Vault-Token"), body
                )
                if isinstance(out, bytes):  # a malformed reply, sent verbatim
                    data = out
                else:
                    data = b"" if out is None else json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_LIST = _any  # noqa: N815

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True

            def handle_error(self, request: object, client_address: object) -> None:
                pass  # a client that gave up early (e.g. an oversized reply): not our concern

            def get_request(self) -> tuple[Any, Any]:
                sock, _ = super().get_request()
                return sock, ("openbao", 0)  # BaseHTTPRequestHandler wants a host pair

        self._server = Server(str(self.socket_path), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        with contextlib.suppress(FileNotFoundError):
            self.socket_path.unlink()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@contextlib.contextmanager
def fake_openbao(keyholder_token: str, reaper_token: str) -> Iterator[FakeOpenBao]:
    """A running fake on a short socket path (AF_UNIX paths are limited to ~107 bytes)."""
    directory = Path(f"/tmp/iib-{os.getpid()}-{secrets.token_hex(4)}")
    directory.mkdir(mode=0o700)
    fake = FakeOpenBao(directory / "bao.sock", keyholder_token, reaper_token)
    fake.start()
    try:
        yield fake
    finally:
        fake.stop()
        with contextlib.suppress(OSError):
            directory.rmdir()
