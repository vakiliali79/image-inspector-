"""Length-prefixed JSON messages over local stream sockets.

Used between the bot-side storage, the key-holder process and the KMS emulator. Each
message is a 4-byte big-endian length followed by a JSON object (ASCII; binary values
base64). Never pickle. Size is capped; malformed messages raise :class:`IpcError` with
a fixed message and no data.
"""

import base64
import json
import socket
import struct
from typing import Any, Final

from image_inspector.errors import InspectorError

MAX_MESSAGE_BYTES: Final[int] = 4 * 1024 * 1024
_HEADER: Final[struct.Struct] = struct.Struct(">I")


class IpcError(InspectorError):
    """A local IPC message could not be sent, received or decoded."""


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(value: object) -> bytes:
    if type(value) is not str:
        raise IpcError("invalid binary field")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        raise IpcError("invalid binary field") from None


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        try:
            chunk = sock.recv(min(remaining, 1 << 16))
        except OSError:
            raise IpcError("receive failed") from None
        if not chunk:
            raise IpcError("connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def send_msg(sock: socket.socket, obj: dict[str, Any]) -> None:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(data) > MAX_MESSAGE_BYTES:
        raise IpcError("message too large")
    try:
        sock.sendall(_HEADER.pack(len(data)) + data)
    except OSError:
        raise IpcError("send failed") from None


def recv_msg(sock: socket.socket) -> dict[str, Any]:
    (size,) = _HEADER.unpack(_recv_exact(sock, _HEADER.size))
    if size > MAX_MESSAGE_BYTES:
        raise IpcError("message too large")
    try:
        obj = json.loads(_recv_exact(sock, size).decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise IpcError("malformed message") from None
    if not isinstance(obj, dict):
        raise IpcError("malformed message")
    return obj


class PeerRefusedError(IpcError):
    """The server runs in a user ID this client must not talk to."""


def request(
    path: str, obj: dict[str, Any], timeout: float, *, refuse_uid: int | None = None
) -> dict[str, Any]:
    """One request/response on a fresh connection to the Unix socket at ``path``.

    ``refuse_uid``: raise :class:`PeerRefusedError`, before sending anything, when the
    server's user ID (``SO_PEERCRED``) is this one."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect(path)
        except OSError:
            raise IpcError("connect failed") from None
        if refuse_uid is not None and peer_credentials(sock)[1] == refuse_uid:
            raise PeerRefusedError("peer user ID refused")
        send_msg(sock, obj)
        return recv_msg(sock)
    finally:
        sock.close()


def peer_credentials(sock: socket.socket) -> tuple[int, int, int]:
    """``(pid, uid, gid)`` of the peer of a connected Unix socket (``SO_PEERCRED``)."""
    data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, gid = struct.unpack("3i", data)
    return pid, uid, gid
