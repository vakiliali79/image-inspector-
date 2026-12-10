"""The OpenBao KMS adapter, the reaper, and the key holder on the OpenBao backend.

Everything here runs against ``tests.fake_openbao`` (real HTTP over a Unix socket, the
Transit and policy behaviour observed against OpenBao 2.7.3). The same checks were run
against a real OpenBao 2.7.3 container with the repository's policies; see
docs/OPENBAO_FA.md.
"""

import contextlib
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from image_inspector import epochs
from image_inspector.errors import ConfigError
from image_inspector.keyholder.config import KeyHolderSettings, load_keyholder_settings
from image_inspector.kms import reaper
from image_inspector.kms.base import KmsError, KmsRefusedError, KmsUnavailableError, VersionRef
from image_inspector.kms.openbao import (
    KEY_FAMILY,
    MAX_DESTROY_HORIZON,
    OpenBaoClient,
    OpenBaoKeyManager,
    destroy_time,
    key_name,
)
from image_inspector.kms.reaper import ReaperSettings, load_reaper_settings, reap_once
from image_inspector.storage.db import DB_FILENAME
from tests.fake_openbao import FakeOpenBao, fake_openbao
from tests.kh_harness import TEST_KMS_CREDENTIAL, Harness, harness
from tests.test_key_management import UK, _restore, bot, db_rows, roll_day

REAPER_TOKEN = "reaper-token-0123456789abcdef"
T = 1_800_000_000.0
DAY = 86_400.0
AAD = b"epoch-key|test|7"


@dataclass
class Clock:
    t: float = T

    def now(self) -> float:
        return self.t


@pytest.fixture
def bao() -> Iterator[FakeOpenBao]:
    with fake_openbao(TEST_KMS_CREDENTIAL, REAPER_TOKEN) as fake:
        yield fake


@pytest.fixture
def clock() -> Clock:
    return Clock()


def manager(bao: FakeOpenBao, clock: Clock) -> OpenBaoKeyManager:
    return OpenBaoKeyManager(str(bao.socket_path), TEST_KMS_CREDENTIAL, 5.0, clock, "test")


def reaper_client(bao: FakeOpenBao, clock: Clock, token: str = REAPER_TOKEN) -> OpenBaoClient:
    return OpenBaoClient(str(bao.socket_path), token, 5.0, clock)


# ---------------------------------------------------------------------- names


def test_key_names_carry_the_destruction_time() -> None:
    name = key_name(T + 6 * DAY + 0.9)
    assert name.startswith(KEY_FAMILY + "-")
    assert destroy_time(name) == float(int(T + 6 * DAY))
    assert key_name(T) != key_name(T)  # a random suffix: no reuse of a deleted name
    for foreign in ("ii-e-foo", "ii-e-1800000000", "ii-e-1800000000-XYZ12345", "other", ""):
        assert destroy_time(foreign) is None


# ---------------------------------------------------------------------- key manager


def test_wrap_unwrap_round_trip_and_refusals(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + 6 * DAY)
    assert ref.version == 1
    assert destroy_time(ref.key_id) == T + 6 * DAY
    key = bytes(range(32))
    wrapped = km.wrap(ref, key, AAD)
    assert wrapped.startswith(b"vault:v1:")
    assert km.unwrap(ref, wrapped, AAD) == key
    with pytest.raises(KmsRefusedError):
        km.unwrap(ref, wrapped, b"other aad")
    with pytest.raises(KmsRefusedError):
        km.unwrap(ref, wrapped[:-4] + b"AAAA", AAD)
    for bad in (b"no prefix", "vault:v1:é".encode()):
        with pytest.raises(KmsRefusedError):
            km.unwrap(ref, bad, AAD)
    for bad_ref in (VersionRef(ref.key_id, 2), VersionRef("other", 1)):
        with pytest.raises(KmsRefusedError):
            km.wrap(bad_ref, key, AAD)
    assert km.status(ref).state == "enabled"
    assert "test-kms" not in repr(km) + repr(km._bao)  # the token is never shown


@pytest.mark.parametrize("delta", [0.0, -DAY, MAX_DESTROY_HORIZON + 1])
def test_destruction_time_out_of_range_is_refused(
    bao: FakeOpenBao, clock: Clock, delta: float
) -> None:
    with pytest.raises(KmsRefusedError):
        manager(bao, clock).create_version(T + delta)
    assert bao.keys == {}


def test_a_key_with_unsafe_settings_is_refused(
    bao: FakeOpenBao, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bao.handle

    def exportable(method: str, path: str, token: str | None, body: dict[str, Any]) -> Any:
        status, out = real(method, path, token, body)
        if method == "GET" and isinstance(out, dict):
            out["data"]["exportable"] = True
        return status, out

    monkeypatch.setattr(bao, "handle", exportable)
    with pytest.raises(KmsRefusedError, match="unsafe"):
        manager(bao, clock).create_version(T + DAY)


def test_status_follows_the_reaper(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + DAY)
    wrapped = km.wrap(ref, b"k" * 32, AAD)
    clock.t = T + DAY
    assert km.status(ref).state == "destroy_pending"
    km.request_destroy(ref)  # a no-op: the key holder cannot delete
    assert ref.key_id in bao.keys
    assert reap_once(reaper_client(bao, clock), clock)["deleted"] == 1
    status = km.status(ref)
    assert (status.state, status.destroy_at) == ("destroyed", T + DAY)
    with pytest.raises(KmsRefusedError):
        km.unwrap(ref, wrapped, AAD)
    # A future name that does not exist is unknown, not destroyed.
    assert km.status(VersionRef(key_name(T + 5 * DAY), 1)).state == "unknown"


def test_contract_surface_without_rotation(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    info = km.info()
    assert (info.backend, info.current_key_id, info.current_key_created) == ("openbao", "ii-e", T)
    assert km.rotate() == KEY_FAMILY
    assert km.delete_key_object(KEY_FAMILY) is False


def test_sealed_or_absent_server_is_unavailable(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + DAY)
    bao.sealed = True
    with pytest.raises(KmsUnavailableError):
        km.wrap(ref, b"k" * 32, AAD)
    absent = OpenBaoKeyManager(str(bao.socket_path) + ".none", "x" * 20, 1.0, clock, "test")
    with pytest.raises(KmsUnavailableError):
        absent.status(ref)


def test_another_token_is_refused(bao: FakeOpenBao, clock: Clock) -> None:
    km = OpenBaoKeyManager(str(bao.socket_path), REAPER_TOKEN, 5.0, clock, "test")
    with pytest.raises(KmsRefusedError):
        km.create_version(T + DAY)
    real = manager(bao, clock)
    ref = real.create_version(T + DAY)
    with pytest.raises(KmsRefusedError):
        km.status(ref)


def test_token_is_renewed_once_a_day(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + 7 * DAY)
    for _ in range(3):
        km.status(ref)
    clock.t += DAY
    km.status(ref)
    renewals = [r for r in bao.requests if r[2] == "auth/token/renew-self"]
    assert len(renewals) == 2


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (b"not json", KmsUnavailableError),
        (b"[1, 2]", KmsUnavailableError),
        (b'{"data": "x"}', KmsUnavailableError),
        (b'{"data": {"ciphertext": "plain"}}', KmsUnavailableError),
        (b"x" * ((1 << 20) + 1), KmsRefusedError),
    ],
)
def test_malformed_replies(
    bao: FakeOpenBao, clock: Clock, monkeypatch: pytest.MonkeyPatch, reply: bytes, error: type
) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + DAY)
    km._bao._renewed = T  # no renewal in between

    def raw(method: str, path: str, token: str | None, body: dict[str, Any]) -> Any:
        return 200, reply

    monkeypatch.setattr(bao, "handle", raw)
    with pytest.raises(error):
        km.wrap(ref, b"k" * 32, AAD)


def test_malformed_decrypt_replies(
    bao: FakeOpenBao, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + DAY)
    wrapped = km.wrap(ref, b"k" * 32, AAD)
    km._bao._renewed = T
    for data in ({}, {"plaintext": "***"}):
        monkeypatch.setattr(bao, "handle", lambda *a, d=data: (200, {"data": d}))
        with pytest.raises(KmsUnavailableError):
            km.unwrap(ref, wrapped, AAD)
    monkeypatch.setattr(bao, "handle", lambda *a: (403, {}))
    with pytest.raises(KmsRefusedError):
        km.wrap(ref, b"k" * 32, AAD)


# ---------------------------------------------------------------------- reaper


def test_reaper_deletes_due_and_invalid_keys_only(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    due = km.create_version(T + DAY)
    kept = km.create_version(T + 6 * DAY)
    assert bao.keys[due.key_id].deletion_allowed  # marked by the key holder at creation
    key = bao.keys[due.key_id].__class__
    # What a misbehaving key holder could create (and mark) within its policy: invalid.
    for bad in ("ii-e-foo", f"ii-e-{int(T + 400 * DAY)}-0000abcd"):
        bao.keys[bad] = key("x", "aes256-gcm96", deletion_allowed=True)
    # A foreign key, even marked deletable by an administrator, is never touched.
    bao.keys["unrelated"] = key("y", "aes256-gcm96", deletion_allowed=True)
    client = reaper_client(bao, clock)
    assert reap_once(client, clock) == {"deleted": 2, "due": 0, "invalid": 2, "kept": 2,
                                        "failed": 0}  # fmt: skip
    clock.t = T + DAY
    assert reap_once(client, clock) == {"deleted": 1, "due": 1, "invalid": 0, "kept": 1,
                                        "failed": 0}  # fmt: skip
    assert sorted(bao.keys) == sorted([kept.key_id, "unrelated"])
    clock.t = T + 6 * DAY
    reap_once(client, clock)
    assert sorted(bao.keys) == ["unrelated"]


def test_reaper_token_cannot_configure_or_delete_foreign_keys(
    bao: FakeOpenBao, clock: Clock
) -> None:
    key = manager(bao, clock).create_version(T + DAY)
    bao.keys["unrelated"] = bao.keys[key.key_id].__class__("y", "aes256-gcm96", True)
    client = reaper_client(bao, clock)
    for method, path, body in [
        ("DELETE", "transit/keys/unrelated", None),
        ("POST", "transit/keys/unrelated/config", {"deletion_allowed": True}),
        ("POST", f"transit/keys/{key.key_id}/config", {"deletion_allowed": True}),
        ("POST", "transit/keys/ii-e-1800000000-0000bbbb", {"deletion_allowed": True}),
        ("POST", f"transit/keys/{key.key_id}/rotate", {"deletion_allowed": True}),
        ("GET", f"transit/keys/{key.key_id}", None),
    ]:
        assert client.request(method, path, body)[0] == 403, (method, path)
    assert sorted(bao.keys) == sorted([key.key_id, "unrelated"])


def test_an_unmarked_key_is_reported_not_deleted(bao: FakeOpenBao, clock: Clock) -> None:
    ref = manager(bao, clock).create_version(T + DAY)
    bao.keys[ref.key_id].deletion_allowed = False  # e.g. created by hand, never marked
    clock.t = T + DAY
    counts = reap_once(reaper_client(bao, clock), clock)
    assert (counts["due"], counts["deleted"], counts["failed"]) == (1, 0, 1)
    assert ref.key_id in bao.keys


def test_the_key_holder_cannot_unmark_a_key(bao: FakeOpenBao, clock: Clock) -> None:
    km = manager(bao, clock)
    ref = km.create_version(T + DAY)
    body = {"deletion_allowed": False}
    assert km._bao.request("POST", f"transit/keys/{ref.key_id}/config", body)[0] == 403
    assert bao.keys[ref.key_id].deletion_allowed


def test_create_refuses_when_the_key_cannot_be_marked(
    bao: FakeOpenBao, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bao.handle

    def no_config(method: str, path: str, token: str | None, body: dict[str, Any]) -> Any:
        if path.endswith("/config"):
            return 403, {"errors": ["permission denied"]}
        return real(method, path, token, body)

    monkeypatch.setattr(bao, "handle", no_config)
    with pytest.raises(KmsRefusedError, match="deletable"):
        manager(bao, clock).create_version(T + DAY)


def test_reaper_counts_failures_and_empty_store(
    bao: FakeOpenBao, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = reaper_client(bao, clock)
    assert reap_once(client, clock)["deleted"] == 0  # 404: no keys yet
    km = manager(bao, clock)
    km.create_version(T + DAY)
    clock.t = T + DAY
    real = bao.handle

    def no_delete(method: str, path: str, token: str | None, body: dict[str, Any]) -> Any:
        if method == "DELETE":
            return 403, {"errors": ["permission denied"]}
        return real(method, path, token, body)

    monkeypatch.setattr(bao, "handle", no_delete)
    assert reap_once(client, clock)["failed"] == 1


def test_reaper_with_the_wrong_token_is_refused(bao: FakeOpenBao, clock: Clock) -> None:
    with pytest.raises(KmsError):
        reap_once(reaper_client(bao, clock, TEST_KMS_CREDENTIAL), clock)
    bao.sealed = True
    with pytest.raises(KmsUnavailableError):
        reap_once(reaper_client(bao, clock), clock)


class _OnePass(threading.Event):
    def wait(self, timeout: float | None = None) -> bool:
        self.set()
        return True


@pytest.mark.parametrize("state", ["ok", "sealed", "refused", "failed"])
def test_reaper_loop_reports_each_outcome(
    bao: FakeOpenBao, clock: Clock, state: str, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    token = TEST_KMS_CREDENTIAL if state == "refused" else REAPER_TOKEN
    settings = ReaperSettings(kms_openbao_socket=bao.socket_path, reaper_token=token)
    bao.sealed = state == "sealed"
    if state == "failed":
        manager(bao, clock).create_version(T + DAY)
        clock.t = T + DAY
        monkeypatch.setattr(bao, "_reaper", _deny_delete(bao._reaper))
    calls: list[tuple[int, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        reaper, "log_event", lambda _l, level, event, **kw: calls.append((level, event, kw))
    )
    reaper.run(settings, clock, _OnePass())
    assert calls[0][1] == "kms_reaper_started"
    expected = {
        "ok": "kms_reaper_pass", "sealed": "kms_reaper_unavailable",
        "refused": "kms_reaper_refused", "failed": "kms_reaper_pass",
    }[state]  # fmt: skip
    assert [c[1] for c in calls[1:]] == [expected]
    if state == "failed":
        assert calls[1][0] == logging.WARNING
        assert calls[1][2]["failed"] == 1
    assert token not in repr(calls)


def _deny_delete(real: Any) -> Any:
    def deny(method: str, parts: list[str], body: dict[str, Any]) -> Any:
        if method == "DELETE":
            return 403, {"errors": ["permission denied"]}
        return real(method, parts, body)

    return deny


def test_reaper_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("REAPER_TOKEN", "KMS_OPENBAO_SOCKET", "REAPER_INTERVAL_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "reaper_token").write_text(REAPER_TOKEN + "\n")
    monkeypatch.setenv("KMS_OPENBAO_SOCKET", "/openbao/run/openbao.sock")
    settings = load_reaper_settings(secrets_dir)
    assert settings.reaper_token.get_secret_value() == REAPER_TOKEN  # newline stripped
    assert settings.reaper_interval_seconds == 300
    (secrets_dir / "reaper_token").write_text("short\n")
    with pytest.raises(ConfigError) as exc:
        load_reaper_settings(secrets_dir)
    assert "at least 16" in " ".join(exc.value.problems)
    monkeypatch.setenv("REAPER_INTERVAL_SECONDS", "7200")  # beyond the hour
    with pytest.raises(ConfigError):
        load_reaper_settings(secrets_dir)
    monkeypatch.delenv("REAPER_INTERVAL_SECONDS")
    monkeypatch.setenv("REAPER_TOKEN", REAPER_TOKEN)
    assert load_reaper_settings().reaper_token.get_secret_value() == REAPER_TOKEN


def test_reaper_main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for name in ("REAPER_TOKEN", "KMS_OPENBAO_SOCKET"):
        monkeypatch.delenv(name, raising=False)
    assert reaper.main() == 2
    assert "KMS_OPENBAO_SOCKET" in capsys.readouterr().err
    monkeypatch.setenv("KMS_OPENBAO_SOCKET", "/nonexistent/openbao.sock")
    monkeypatch.setenv("REAPER_TOKEN", REAPER_TOKEN)
    ran: list[ReaperSettings] = []
    monkeypatch.setattr(reaper, "configure_logging", lambda **_: None)
    monkeypatch.setattr(reaper, "run", lambda s, c, stop: ran.append(s))
    with _restored_signals():
        assert reaper.main() == 0
    assert ran[0].kms_openbao_socket == Path("/nonexistent/openbao.sock")


@contextlib.contextmanager
def _restored_signals() -> Iterator[None]:
    import signal

    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield
    finally:
        for s, handler in saved.items():
            signal.signal(s, handler)


# ---------------------------------------------------------------------- key holder settings


@pytest.fixture
def kh_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("APP_ENV", "KMS_CREDENTIAL", "KMS_EMULATOR_SOCKET", "KMS_OPENBAO_SOCKET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KEYHOLDER_SOCKET", str(tmp_path / "kh.sock"))
    monkeypatch.setenv("KMS_BACKEND", "openbao")


def test_keyholder_openbao_settings(
    kh_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    production = "s." + "q" * 24
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("KMS_CREDENTIAL", production)
    with pytest.raises(ConfigError) as exc:
        load_keyholder_settings()
    assert "KMS_OPENBAO_SOCKET is required" in " ".join(exc.value.problems)
    monkeypatch.setenv("KMS_OPENBAO_SOCKET", "/openbao/run/openbao.sock")
    settings = load_keyholder_settings()  # production accepts OpenBao
    assert (settings.app_env, settings.kms_backend) == ("production", "openbao")
    # The credential from a secrets file (as Docker mounts it), trailing newline dropped.
    monkeypatch.delenv("KMS_CREDENTIAL")
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "kms_credential").write_text(production + "\n")
    settings = load_keyholder_settings(secrets_dir)
    assert settings.kms_credential.get_secret_value() == production
    from image_inspector.keyholder.server import _make_kms

    assert isinstance(_make_kms(settings), OpenBaoKeyManager)
    assert isinstance(settings, KeyHolderSettings)


# ---------------------------------------------------------------------- integration


@pytest.fixture
def hb(tmp_path: Path, bao: FakeOpenBao) -> Iterator[tuple[Harness, FakeOpenBao]]:
    with harness(tmp_path / "h") as h:
        h.extra_env.update(KMS_BACKEND="openbao", KMS_OPENBAO_SOCKET=str(bao.socket_path))
        h.stop_kms()  # the emulator is not used: nothing may depend on it
        h.start_kh()
        yield h, bao


def test_keyholder_on_openbao_rolls_reaps_and_restores(hb: tuple[Harness, FakeOpenBao]) -> None:
    h, bao = hb
    with bot(h) as b:
        b.ok("start")
        image, _ = b.ok("store", user=UK, data="kept on openbao")
        state = b.ok("state")
        b.ok("backup")
    c0 = state["current"]
    ref_c0 = db_rows(h, "SELECT key_ref FROM epoch_keys WHERE epoch = ?", c0)[0][0]
    name_c0 = VersionRef.decode(ref_c0).key_id
    assert state["pool"] == epochs.POOL_SIZE
    names = {n for n in bao.keys if n.startswith("ii-e-")}
    assert len(names) == epochs.POOL_SIZE + 1  # current epoch + the pre-provisioned pool
    assert all(destroy_time(n) is not None for n in names)
    assert {r[0] for r in bao.requests} == {"keyholder"}
    assert not any(m == "DELETE" for _, m, _ in bao.requests)
    rp = OpenBaoClient(str(bao.socket_path), REAPER_TOKEN, 5.0, h.clock)
    for d in range(1, 8):
        roll_day(h, c0 + d)
        reap_once(rp, h.clock)
    # Epoch c0 is past S_c0 + 6 days: its key is gone from OpenBao, nothing else early.
    assert name_c0 not in bao.keys
    assert all(destroy_time(n) > h.clock.now() for n in bao.keys)  # type: ignore[operator]
    client = h.client()
    client.hello()
    assert client.call("kms_status", refs=[ref_c0])["states"][ref_c0]["state"] == "destroyed"
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "kept on openbao"
        assert b.ok("state")["problems"] == []
    # The restore tool shares the key holder's KMS choice: a fresh process, OpenBao only.
    sets = sorted((h.root / "backup" / "sets").glob("*.iibk"))
    assert sets
    h.stop_kh()
    out = _restore(h, "--set", str(sets[-1]))
    assert out.returncode == 0, out.stderr
    assert TEST_KMS_CREDENTIAL not in out.stdout + out.stderr
    h.start_kh()
    with bot(h) as b:
        b.ok("start")
        assert b.ok("read", user=UK, image=image) == "kept on openbao"
    # Sealed: the restore refuses with a clear message, the data stays as it was.
    h.stop_kh()
    bao.sealed = True
    out = _restore(h, "--set", str(sets[-1]))
    assert out.returncode == 3, out.stderr
    assert db_rows(h, "SELECT COUNT(*) FROM images WHERE id = ?", image) == [(1,)]
    assert (h.data_dir / DB_FILENAME).exists()
