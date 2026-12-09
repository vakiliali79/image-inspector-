"""Development / test / production separation (DELIVERY_PLAN P7; Plan §7.3).

* the test profile requires test secrets (prefix ``test-``); other profiles refuse them;
* production refuses the KMS emulator, and (until the production KMS adapter of P15)
  refuses ``STORAGE_ENABLED``;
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


def test_production_refuses_storage_until_p15(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("STORAGE_ENABLED", "true")
    monkeypatch.setenv("KEYHOLDER_SOCKET", str(tmp_path / "kh.sock"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backup"))
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "production" in _problems(exc)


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
