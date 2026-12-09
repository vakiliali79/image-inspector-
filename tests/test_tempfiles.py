import io
import logging
import os
import stat
import time
from pathlib import Path

import pytest

from image_inspector.errors import ErrorCode, PathRejectedError, TempStorageError
from image_inspector.logging_setup import configure_logging
from image_inspector.security.tempfiles import TempStorage

STALE = 600


@pytest.fixture
def storage(tmp_path: Path) -> TempStorage:
    s = TempStorage(tmp_path / "root", stale_after_seconds=STALE)
    s.prepare()
    return s


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _age(path: Path, seconds: float) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past), follow_symlinks=False)


# ------------------------------------------------------------------ construction


@pytest.mark.parametrize("root", [Path("relative"), Path("/")])
def test_rejects_bad_roots(root: Path) -> None:
    with pytest.raises(PathRejectedError):
        TempStorage(root, stale_after_seconds=STALE)


def test_rejects_non_positive_stale_age(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        TempStorage(tmp_path, stale_after_seconds=0)


def test_prepare_creates_layout_with_restrictive_modes(storage: TempStorage) -> None:
    for path in (storage.root, storage.jobs_dir, storage.workers_dir):
        assert path.is_dir()
        assert _mode(path) == 0o700


def test_prepare_is_idempotent_and_tightens_modes(storage: TempStorage) -> None:
    os.chmod(storage.jobs_dir, 0o777)  # noqa: S103 - deliberately loosened, then tightened
    storage.prepare()
    assert _mode(storage.jobs_dir) == 0o700


def test_prepare_rejects_symlink_in_root_path(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(PathRejectedError, match="symlinks"):
        TempStorage(link / "root", stale_after_seconds=STALE).prepare()


def test_prepare_rejects_symlinked_jobs_dir(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "jobs").symlink_to(outside)
    with pytest.raises(PathRejectedError, match="not a real directory"):
        TempStorage(root, stale_after_seconds=STALE).prepare()


def test_prepare_rejects_root_that_is_a_file(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.write_text("x")
    with pytest.raises(TempStorageError):
        TempStorage(root, stale_after_seconds=STALE).prepare()


@pytest.mark.requires_root
@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to chown to another uid")
def test_prepare_rejects_root_owned_by_another_user(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    os.chown(root, 12345, 12345)
    with pytest.raises(PathRejectedError, match="another user"):
        TempStorage(root, stale_after_seconds=STALE).prepare()


@pytest.mark.requires_non_root
@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory permissions")
def test_prepare_fails_cleanly_without_write_permission(tmp_path: Path) -> None:
    parent = tmp_path / "readonly"
    parent.mkdir()
    os.chmod(parent, 0o500)
    try:
        with pytest.raises(TempStorageError, match="PermissionError"):
            TempStorage(parent / "root", stale_after_seconds=STALE).prepare()
    finally:
        os.chmod(parent, 0o700)


# ------------------------------------------------------------------ job dirs


def test_job_dir_is_random_private_and_under_jobs(storage: TempStorage) -> None:
    a = storage.create_job_dir()
    b = storage.create_job_dir()
    assert a != b
    for path in (a, b):
        assert path.parent == storage.jobs_dir
        assert len(path.name) == 32
        assert all(c in "0123456789abcdef" for c in path.name)
        assert _mode(path) == 0o700


def test_job_context_cleans_up_on_success(storage: TempStorage) -> None:
    with storage.job() as path:
        with storage.open_new_file(path, "in.bin") as fh:
            fh.write(b"data")
        (path / "nested").mkdir()
        assert path.is_dir()
    assert not path.exists()
    assert list(storage.jobs_dir.iterdir()) == []


def test_job_context_cleans_up_on_exception(storage: TempStorage) -> None:
    captured: list[Path] = []

    def body() -> None:
        with storage.job() as path:
            captured.append(path)
            with storage.open_new_file(path, "in.bin") as fh:
                fh.write(b"data")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        body()
    assert not captured[0].exists()
    assert list(storage.jobs_dir.iterdir()) == []


def test_job_context_cleans_up_on_keyboard_interrupt(storage: TempStorage) -> None:
    with pytest.raises(KeyboardInterrupt), storage.job():
        raise KeyboardInterrupt
    assert list(storage.jobs_dir.iterdir()) == []


def test_original_exception_wins_if_cleanup_fails(
    storage: TempStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)

    def failing_remove(_path: Path) -> None:
        raise TempStorageError("cannot remove directory (PermissionError)")

    captured: list[Path] = []

    def body() -> None:
        with storage.job() as path:
            captured.append(path)
            monkeypatch.setattr(storage, "remove_dir", failing_remove)
            raise RuntimeError("original")

    with pytest.raises(RuntimeError, match="original"):
        body()
    assert "temp_cleanup_failed" in stream.getvalue()
    assert captured[0].name not in stream.getvalue()


def test_remove_dir_is_idempotent(storage: TempStorage) -> None:
    path = storage.create_job_dir()
    storage.remove_dir(path)
    storage.remove_dir(path)
    assert not path.exists()


# ------------------------------------------------------------------ traversal


@pytest.mark.parametrize(
    "make_path",
    [
        lambda s: s.root,
        lambda s: s.jobs_dir,
        lambda s: s.workers_dir,
        lambda s: s.root.parent,
        lambda s: Path("/"),
        lambda s: Path("/etc"),
        lambda s: s.jobs_dir / ".." / ".." / "outside",
        lambda s: s.jobs_dir / "0123456789abcdef0123456789abcdef" / "..",
        lambda s: s.jobs_dir / "0123456789abcdef0123456789abcdef" / "nested",
        lambda s: s.jobs_dir / "not-a-hex-name",
        lambda s: s.jobs_dir / "../workers/../../escape",
        lambda s: s.root / "other",
        lambda s: Path("relative/jobs/0123456789abcdef0123456789abcdef"),
    ],
)
def test_remove_dir_rejects_paths_outside_managed_dirs(storage: TempStorage, make_path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PathRejectedError) as info:
        storage.remove_dir(make_path(storage))
    assert info.value.code is ErrorCode.TEMP_PATH_REJECTED


def test_remove_dir_rejects_non_path(storage: TempStorage) -> None:
    with pytest.raises(PathRejectedError):
        storage.remove_dir(str(storage.create_job_dir()))  # type: ignore[arg-type]


def test_symlinked_job_dir_is_unlinked_not_followed(storage: TempStorage, tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("must survive")
    link = storage.jobs_dir / ("a" * 32)
    link.symlink_to(victim)
    storage.remove_dir(link)
    assert not link.exists()
    assert not link.is_symlink()
    assert (victim / "keep.txt").read_text() == "must survive"


def test_symlink_inside_job_dir_target_survives(storage: TempStorage, tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("must survive")
    with storage.job() as path:
        (path / "evil").symlink_to(victim)
    assert (victim / "keep.txt").read_text() == "must survive"


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "..",
        ".",
        ".hidden",
        "a/b",
        "/etc/passwd",
        "",
        "a" * 65,
        "x\x00y",
        "name with space",
        chr(0x202E) + "evil",  # right-to-left override
    ],
)
def test_child_path_rejects_bad_names(storage: TempStorage, name: str) -> None:
    job = storage.create_job_dir()
    with pytest.raises(PathRejectedError):
        storage.child_path(job, name)


def test_child_path_rejects_unmanaged_directory(storage: TempStorage, tmp_path: Path) -> None:
    with pytest.raises(PathRejectedError):
        storage.child_path(tmp_path, "in.bin")


def test_child_path_accepts_simple_names(storage: TempStorage) -> None:
    job = storage.create_job_dir()
    assert storage.child_path(job, "in.bin") == job / "in.bin"
    assert storage.child_path(job, "page-1.png") == job / "page-1.png"


def test_open_new_file_is_private_and_exclusive(storage: TempStorage) -> None:
    job = storage.create_job_dir()
    with storage.open_new_file(job, "in.bin") as fh:
        fh.write(b"x")
    assert _mode(job / "in.bin") == 0o600
    with pytest.raises(TempStorageError, match="FileExistsError"):
        storage.open_new_file(job, "in.bin")


def test_open_new_file_refuses_symlink(storage: TempStorage, tmp_path: Path) -> None:
    job = storage.create_job_dir()
    target = tmp_path / "target.txt"
    target.write_text("original")
    (job / "in.bin").symlink_to(target)
    with pytest.raises(TempStorageError):
        storage.open_new_file(job, "in.bin")
    assert target.read_text() == "original"


# ------------------------------------------------------------------ worker scratch dirs


def test_worker_scratch_dir(storage: TempStorage) -> None:
    path = storage.create_worker_scratch_dir("worker-1")
    assert path == storage.workers_dir / "worker-1"
    assert _mode(path) == 0o700
    with pytest.raises(TempStorageError, match="already exists"):
        storage.create_worker_scratch_dir("worker-1")
    storage.remove_dir(path)
    assert not path.exists()


@pytest.mark.parametrize("worker_id", ["", "..", "../x", "a/b", "-lead", "a" * 65, ".w"])
def test_worker_scratch_dir_rejects_bad_ids(storage: TempStorage, worker_id: str) -> None:
    with pytest.raises(PathRejectedError):
        storage.create_worker_scratch_dir(worker_id)


# ------------------------------------------------------------------ stale sweep


def test_sweep_removes_only_stale_entries(storage: TempStorage) -> None:
    fresh_job = storage.create_job_dir()
    stale_job = storage.create_job_dir()
    (stale_job / "file").write_text("x")
    _age(stale_job, STALE + 5)
    stale_worker = storage.create_worker_scratch_dir("w1")
    _age(stale_worker, STALE + 5)
    stray_file = storage.jobs_dir / "stray"
    stray_file.write_text("x")
    _age(stray_file, STALE + 5)
    assert storage.sweep_stale() == 3
    assert fresh_job.exists()
    assert not stale_job.exists()
    assert not stale_worker.exists()
    assert not stray_file.exists()


def test_sweep_skips_active_paths(storage: TempStorage) -> None:
    active = storage.create_job_dir()
    _age(active, STALE + 5)
    worker = storage.create_worker_scratch_dir("live")
    _age(worker, STALE + 5)
    assert storage.sweep_stale(active=[active, worker]) == 0
    assert active.exists()
    assert worker.exists()


def test_sweep_uses_injected_clock(storage: TempStorage) -> None:
    job = storage.create_job_dir()
    assert storage.sweep_stale(now=time.time() + STALE - 30) == 0
    assert storage.sweep_stale(now=time.time() + STALE + 30) == 1
    assert not job.exists()


def test_sweep_never_follows_symlinks_out_of_root(storage: TempStorage, tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("must survive")
    _age(victim, STALE * 10)
    link = storage.jobs_dir / ("b" * 32)
    link.symlink_to(victim)
    _age(link, STALE + 5)
    assert storage.sweep_stale() == 1
    assert not link.is_symlink()
    assert (victim / "keep.txt").read_text() == "must survive"


def test_sweep_never_touches_root_siblings_or_root_files(
    storage: TempStorage, tmp_path: Path
) -> None:
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    _age(sibling, STALE * 10)
    root_file = storage.root / "do-not-touch"
    root_file.write_text("x")
    _age(root_file, STALE * 10)
    _age(storage.jobs_dir, STALE * 10)
    storage.sweep_stale()
    assert sibling.exists()
    assert root_file.exists()
    assert storage.jobs_dir.exists()
    assert storage.workers_dir.exists()


def test_sweep_handles_missing_subdirs(tmp_path: Path) -> None:
    s = TempStorage(tmp_path / "never-prepared", stale_after_seconds=STALE)
    assert s.sweep_stale() == 0


def test_sweep_logs_counts_only(storage: TempStorage) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    job = storage.create_job_dir()
    _age(job, STALE + 5)
    storage.sweep_stale()
    out = stream.getvalue()
    assert '"removed":1' in out
    assert job.name not in out
    assert str(storage.root) not in out
    logging.getLogger().handlers.clear()
