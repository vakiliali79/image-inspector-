from pathlib import Path

import pytest

from image_inspector.__main__ import EXIT_CONFIG, EXIT_OK, EXIT_STORAGE, main
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY


def test_main_ok_prepares_temp_root(valid_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main() == EXIT_OK
    err = capsys.readouterr().err
    assert '"event":"foundation_ready"' in err
    assert (valid_env / "jobs").is_dir()
    assert (valid_env / "workers").is_dir()
    assert FAKE_BOT_TOKEN not in err
    assert FAKE_PSEUDONYM_KEY not in err


def test_main_config_error_exit_code_and_no_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leaked = "123456789:THIS-SECRET-IS-INVALID-FORMAT!!"
    monkeypatch.setenv("BOT_TOKEN", leaked)
    assert main() == EXIT_CONFIG
    captured = capsys.readouterr()
    assert "E_CONFIG_INVALID" in captured.err
    assert "BOT_TOKEN" in captured.err
    assert "PSEUDONYM_KEY: Field required" in captured.err
    assert leaked not in captured.err + captured.out


def test_main_storage_error_exit_code(
    valid_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    monkeypatch.setenv("TEMP_ROOT", str(blocker))
    assert main() == EXIT_STORAGE
    assert '"error_code":"E_TEMP_STORAGE"' in capsys.readouterr().err
