"""Development / test / production separation (DELIVERY_PLAN P7; Plan §7.3).

* the test profile requires test secrets (prefix ``test-``); other profiles refuse them;
* production refuses the KMS emulator, and accepts ``STORAGE_ENABLED`` only with
  ``DATA_READ_GID`` (a key holder in its own user ID, P15); the bot and the API refuse a
  production key holder that runs in their own user ID;
* the bot never accepts the KMS credential; the emulator refuses the production profile.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from image_inspector.config import load_settings
from image_inspector.errors import ConfigError
from image_inspector.keyholder.config import load_keyholder_settings
from tests.conftest import FAKE_PSEUDONYM_KEY, FAKE_TEST_PSEUDONYM_KEY

TEST_CRED = "test-kms-credential-0123456789"
DEV_CRED = "dev-kms-credential-0123456789"


def _problems(exc: pytest.ExceptionInfo[ConfigError]) -> str:
    return " ".join(exc.value.problems)


# ---------------------------------------------------------------------- bot settings


@pytest.mark.parametrize(
    ("profile", "key", "ok"),
    [
        ("test", FAKE_TEST_PSEUDONYM_KEY, True),
        ("test", FAKE_PSEUDONYM_KEY, False),
        ("development", FAKE_PSEUDONYM_KEY, True),
        ("development", FAKE_TEST_PSEUDONYM_KEY, False),
        ("production", FAKE_TEST_PSEUDONYM_KEY, False),
    ],
)
def test_pseudonym_key_profile_rules(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, profile: str, key: str, ok: bool
) -> None:
    monkeypatch.setenv("APP_ENV", profile)
    monkeypatch.setenv("PSEUDONYM_KEY", key)
    if ok:
        assert load_settings().app_env == profile
    else:
        with pytest.raises(ConfigError) as exc:
            load_settings()
        assert "PSEUDONYM_KEY" in _problems(exc)
        assert key not in _problems(exc)


def test_bot_refuses_the_kms_credential(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KMS_CREDENTIAL", DEV_CRED)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "KMS_CREDENTIAL" in _problems(exc)
    assert DEV_CRED not in _problems(exc)


def test_storage_settings(valid_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("STORAGE_ENABLED", "true")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "KEYHOLDER_SOCKET" in _problems(exc)
    monkeypatch.setenv("KEYHOLDER_SOCKET", str(tmp_path / "kh" / "kh.sock"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "ii-data" / "backup"))
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "separate from DATA_DIR" in _problems(exc)
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    settings = load_settings()
    assert settings.storage_enabled
    assert settings.user_storage_quota_bytes == 2 * 1024**3


def test_production_storage_needs_a_separate_key_holder_user(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("STORAGE_ENABLED", "true")
    monkeypatch.setenv("KEYHOLDER_SOCKET", str(tmp_path / "kh.sock"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "DATA_READ_GID" in _problems(exc)
    monkeypatch.setenv("DATA_READ_GID", "10020")
    settings = load_settings()
    assert settings.storage_enabled
    assert settings.data_read_gid == 10020


def test_storage_stays_off_by_default_in_production(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("STORAGE_ENABLED", raising=False)
    assert load_settings().storage_enabled is False


@pytest.mark.parametrize("bad", ["0", "-5", "abc"])
def test_data_read_gid_is_validated(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("DATA_READ_GID", bad)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "DATA_READ_GID" in _problems(exc)


def test_client_refuses_a_key_holder_in_its_own_user_id(tmp_path: Path) -> None:
    """Production: the key holder must be another user; the check runs before any byte
    is sent, on every connection (SO_PEERCRED)."""
    import socket
    import threading

    from image_inspector.keyholder.client import KeyHolderClient, KeyHolderRefusedError

    path = tmp_path / "kh.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    received: list[bytes] = []

    def accept() -> None:
        conn, _ = server.accept()
        conn.settimeout(2.0)
        try:
            received.append(conn.recv(64))
        except OSError:
            received.append(b"")
        conn.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        with pytest.raises(KeyHolderRefusedError):
            KeyHolderClient(str(path), separate_uid=True).status()
        thread.join(5)
        assert received == [b""]  # nothing was sent to a same-user key holder
    finally:
        server.close()


# ---------------------------------------------------------------------- key-holder settings


@pytest.fixture
def kh_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("APP_ENV", "KMS_CREDENTIAL", "KMS_EMULATOR_SOCKET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KEYHOLDER_SOCKET", str(tmp_path / "kh.sock"))
    monkeypatch.setenv("KMS_EMULATOR_SOCKET", str(tmp_path / "kms.sock"))


@pytest.mark.parametrize(
    ("profile", "credential", "fragment"),
    [
        ("test", TEST_CRED, None),
        ("test", DEV_CRED, "non-test KMS credentials"),
        ("development", DEV_CRED, None),
        ("development", TEST_CRED, "refuses test KMS credentials"),
        ("production", TEST_CRED, "refuses test KMS credentials"),
        ("production", DEV_CRED, "refuses the KMS emulator"),
    ],
)
def test_keyholder_profile_rules(
    kh_env: None, monkeypatch: pytest.MonkeyPatch, profile: str, credential: str,
    fragment: str | None,
) -> None:  # fmt: skip
    monkeypatch.setenv("APP_ENV", profile)
    monkeypatch.setenv("KMS_CREDENTIAL", credential)
    if fragment is None:
        assert load_keyholder_settings().app_env == profile
        return
    with pytest.raises(ConfigError) as exc:
        load_keyholder_settings()
    assert fragment in _problems(exc)
    assert credential not in _problems(exc)


def test_keyholder_process_refuses_production(kh_env: None, tmp_path: Path) -> None:
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("II_")}
    env.update(APP_ENV="production", KMS_CREDENTIAL=DEV_CRED, PYTHONPATH=os.pathsep.join(sys.path))
    out = subprocess.run(
        [sys.executable, "-m", "image_inspector.keyholder"],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert out.returncode == 2
    assert "emulator" in out.stderr
    assert DEV_CRED not in out.stderr + out.stdout


def test_emulator_refuses_production(tmp_path: Path) -> None:
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "image_inspector.kms.emulator", "--state-dir", str(tmp_path),
         "--socket", str(tmp_path / "s"), "--profile", "production", "--init"],
        env={"KMS_CREDENTIAL": DEV_CRED, "PYTHONPATH": ":".join(sys.path)}, capture_output=True,
        text=True,
        timeout=30, check=False,
    )  # fmt: skip
    assert out.returncode == 2
    assert "production" in out.stderr
    assert not list(tmp_path.iterdir())


def test_keyholder_test_faults_only_in_test_profile(kh_env: None, tmp_path: Path) -> None:
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("II_")}
    env.update(APP_ENV="development", KMS_CREDENTIAL=DEV_CRED,
               PYTHONPATH=os.pathsep.join(sys.path))  # fmt: skip
    out = subprocess.run(
        [sys.executable, "-m", "image_inspector.keyholder", "--successor-fd", "99",
         "--test-fault", "crash"],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert out.returncode == 2
