"""Bot/worker JSON protocol: strict validation, no pickle."""

import json

import pytest

from image_inspector.errors import ErrorCode
from image_inspector.workers import protocol

JOB_ID = "0123456789abcdef0123456789abcdef"
META = protocol.ImageMetadata("PNG", 10, 20, 10, 20, 0, False, 1, 3)


@pytest.mark.parametrize(
    "msg",
    [
        protocol.Ready("w0-1"),
        protocol.Result(JOB_ID, META),
        protocol.Error(JOB_ID, ErrorCode.IMAGE_CORRUPT),
    ],
)
def test_worker_round_trip(msg: protocol.WorkerMessage) -> None:
    assert protocol.decode_worker_message(protocol.encode_worker_message(msg)) == msg


@pytest.mark.parametrize(
    "msg", [protocol.Job(JOB_ID, "/x/jobs/" + JOB_ID, "in.bin"), protocol.Stop()]
)
def test_bot_round_trip(msg: protocol.BotMessage) -> None:
    assert protocol.decode_bot_message(protocol.encode_bot_message(msg)) == msg


def _meta(**changes: object) -> dict[str, object]:
    data = META.to_json()
    data.update(changes)
    return data


@pytest.mark.parametrize(
    "obj",
    [
        [],
        {"type": "READY"},
        {"type": "READY", "worker_id": "bad id!"},
        {"type": "READY", "worker_id": "w", "extra": 1},
        {"type": "RESULT", "job_id": "x", "metadata": META.to_json()},
        {"type": "RESULT", "job_id": JOB_ID.upper(), "metadata": META.to_json()},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(format="GIF")},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(width=0)},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(width=True)},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(width=1.5)},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(had_metadata=1)},
        {"type": "RESULT", "job_id": JOB_ID, "metadata": _meta(text="leak")},
        {"type": "ERROR", "job_id": JOB_ID, "code": "E_NOPE"},
        {"type": "ERROR", "job_id": JOB_ID, "code": ErrorCode.ACCESS_DENIED.value},
        {"type": "PICKLE", "data": "x"},
    ],
)
def test_invalid_worker_messages_rejected(obj: object) -> None:
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.decode_worker_message(json.dumps(obj).encode())
    assert "leak" not in str(info.value)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x80\x04\x95",  # a pickle header
        b"{" * 10_000 + b"}" * 10_000,
        b"x" * (protocol.MAX_MESSAGE_BYTES + 1),
        '{"type": "READY", "worker_id": "é"}'.encode(),
    ],
)
def test_malformed_bytes_rejected(data: bytes) -> None:
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_worker_message(data)


def test_oversized_message_cannot_be_encoded() -> None:
    with pytest.raises(protocol.ProtocolError):
        protocol.encode_bot_message(protocol.Job(JOB_ID, "x" * protocol.MAX_MESSAGE_BYTES, "in"))


@pytest.mark.parametrize(
    "obj",
    [
        {"type": "JOB", "job_id": "nope", "job_dir": "/a", "input_name": "in.bin"},
        {"type": "JOB", "job_id": JOB_ID, "job_dir": 3, "input_name": "in.bin"},
        {"type": "STOP", "now": True},
    ],
)
def test_invalid_bot_messages_rejected(obj: object) -> None:
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_bot_message(json.dumps(obj).encode())


# ------------------------------------------------------------------ prepared image size


PREP_META = protocol.ImageMetadata("PNG", 1000, 200, 1000, 200, 0, False, 1, 3)


def test_result_with_prepared_bytes_round_trips() -> None:
    msg = protocol.Result(JOB_ID, PREP_META, 12345)
    assert protocol.decode_worker_message(protocol.encode_worker_message(msg)) == msg


@pytest.mark.parametrize("value", [0, -1, protocol.MAX_PREPARED_BYTES + 1, "12", 1.5, True])
def test_invalid_prepared_bytes_rejected(value: object) -> None:
    good = json.loads(protocol.encode_worker_message(protocol.Result(JOB_ID, PREP_META, 10)))
    good["prepared_bytes"] = value
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_worker_message(json.dumps(good).encode())
