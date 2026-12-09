import subprocess
import sys
from pathlib import Path

import pytest

from image_inspector.cli import EXIT_CONFIG, EXIT_DATABASE, EXIT_OK, EXIT_STORAGE, main
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="workers need Linux")


@linux_only
def test_self_check_runs_a_job_and_leaves_nothing(
    valid_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--self-check"]) == EXIT_OK
    err = capsys.readouterr().err
    assert '"event":"self_check_passed"' in err
    assert '"event":"worker_ready"' in err
    assert list((valid_env / "jobs").iterdir()) == []
    assert list((valid_env / "workers").iterdir()) == []
    assert FAKE_BOT_TOKEN not in err
    assert FAKE_PSEUDONYM_KEY not in err


def test_main_config_error_exit_code_and_no_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leaked = "123456789:THIS-SECRET-IS-INVALID-FORMAT!!"
    monkeypatch.setenv("BOT_TOKEN", leaked)
    assert main(["--self-check"]) == EXIT_CONFIG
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
    assert main(["--self-check"]) == EXIT_STORAGE
    assert '"error_code":"E_TEMP_STORAGE"' in capsys.readouterr().err


def test_main_database_error_exit_code(
    valid_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = tmp_path / "data-is-a-file"
    blocker.write_text("x")
    monkeypatch.setenv("DATA_DIR", str(blocker))
    assert main(["--self-check"]) == EXIT_DATABASE
    assert '"error_code":"E_STORAGE"' in capsys.readouterr().err


def test_dunder_main_has_no_import_side_effects() -> None:
    # Spawned workers re-import the parent's main module; it must do nothing on import.
    code = (
        "import image_inspector.__main__ as m; "
        "print(sorted(k for k in vars(m) if not k.startswith('__')))"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert out.stdout.strip() == "[]"
