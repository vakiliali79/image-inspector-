"""Process containment (ACCEPTANCE_CRITERIA Phase 2, process-cleanup test rules).

T_KILL = 5 s. Liveness is checked through /proc against PID start times. These tests
run a harness process (tests/support/containment_harness.py) that acts as a child
subreaper and as the bot. Failures are failures: nothing here is retried or skipped
on Linux.
"""

import ast
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import image_inspector
from image_inspector.workers.procutil import ProcessInspector, read_exe, read_stat
from image_inspector.workers.recovery import recovery_sweep

pytestmark = [
    pytest.mark.linux_only,
    pytest.mark.skipif(sys.platform != "linux", reason="needs Linux /proc and prctl"),
]

T_KILL = 5.0
ROOT = Path(__file__).resolve().parent.parent


def run_harness(scenario: str, base: Path) -> dict[str, object]:
    proc = subprocess.run(  # noqa: S603 - fixed argv, test harness
        [sys.executable, "-m", "tests.support.containment_harness", scenario, str(base)],
        cwd=ROOT,
        capture_output=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-2000:]
    result: dict[str, object] = json.loads(proc.stdout.decode().strip().splitlines()[-1])
    return result


def test_parent_death_race_worker_exits_without_loading(tmp_path: Path) -> None:
    result = run_harness("worker-race", tmp_path.resolve())
    assert result["how"] == "exited"
    assert result["code"] == 75  # worker_main.EXIT_ORPHANED
    assert result["pgid_record_written"] is False  # stopped before step 4 (no models)


def test_helper_launcher_race_never_executes_helper(tmp_path: Path) -> None:
    result = run_harness("helper-race", tmp_path.resolve())
    assert result["how"] == "exited"
    assert result["code"] == 71  # helpers.LAUNCHER_ORPHANED
    assert result["helper_ran"] is False


def test_bot_kill_without_container_l2(tmp_path: Path) -> None:
    result = run_harness("bot-kill", tmp_path.resolve())
    assert result["same_group"] is True
    assert result["survivors"] == {}, result
    gone = result["gone_after_seconds"]
    assert isinstance(gone, dict)
    assert set(gone) == {"worker", "helper", "tracker"}  # tracker: multiprocessing's helper
    assert all(v is not None and v < T_KILL for v in gone.values()), result


def test_worker_kill_with_helper(tmp_path: Path) -> None:
    result = run_harness("worker-kill", tmp_path.resolve())
    assert result["survivors"] == {}, result
    gone = result["gone_after_seconds"]
    assert isinstance(gone, dict)
    assert gone["helper"] is not None
    assert gone["helper"] < T_KILL
    outcome = result["outcome"]
    assert isinstance(outcome, dict)
    assert outcome["status"] == "crashed"
    assert result["helper_gone_before_replacement"] is True


# ------------------------------------------------------------------ startup sweep


def _start_group_leader(argv: list[str]) -> subprocess.Popen[bytes]:
    # Test-only stand-in for a stale worker group (the package never does this).
    return subprocess.Popen(argv, start_new_session=True)  # noqa: S603


def _record(workers: Path, name: str, pid: int, start_time: int, exe: str | None) -> None:
    directory = workers / name
    directory.mkdir(parents=True)
    record = {"pgid": pid, "pid": pid, "start_time": start_time, "exe": exe}
    (directory / "pgid").write_text(json.dumps(record))


def _wait_gone(pid: int, start_time: int, timeout: float = T_KILL) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = read_stat(pid)
        if st is None or st.state in ("Z", "X", "x") or st.start_time != start_time:
            return True
        time.sleep(0.01)
    return False


def test_startup_sweep_kills_matching_and_ignores_reused_pgid(tmp_path: Path) -> None:
    workers = tmp_path / "workers"
    matching = _start_group_leader(["/bin/sleep", "1000"])
    unrelated = _start_group_leader(["/bin/sleep", "1000"])
    try:
        m_stat, u_stat = read_stat(matching.pid), read_stat(unrelated.pid)
        assert m_stat is not None
        assert u_stat is not None
        _record(workers, "w0-1", matching.pid, m_stat.start_time, read_exe(matching.pid))
        # Same PGID, different start time: the PGID "now belongs to" another process.
        _record(workers, "w1-1", unrelated.pid, u_stat.start_time - 1, read_exe(unrelated.pid))
        _record(workers, "w2-1", os.getpgid(0), 0, None)  # our own group: never touched
        records, killed, ignored = recovery_sweep(workers, ProcessInspector())
        assert (records, killed, ignored) == (3, 1, 2)
        matching.wait(timeout=T_KILL)
        assert matching.returncode == -signal.SIGKILL
        assert unrelated.poll() is None  # untouched
        assert read_stat(unrelated.pid) is not None
    finally:
        for proc in (matching, unrelated):
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_startup_sweep_kills_orphaned_members_of_dead_leader(tmp_path: Path) -> None:
    workers = tmp_path / "workers"
    pid_file = tmp_path / "child.pid"
    leader = _start_group_leader(
        ["/bin/sh", "-c", f'/bin/sleep 1000 & echo $! > "{pid_file}"; exit 0']
    )
    leader_stat = read_stat(leader.pid)
    assert leader_stat is not None
    leader.wait(timeout=10)
    deadline = time.monotonic() + 5
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    child_pid = int(pid_file.read_text())
    child = read_stat(child_pid)
    assert child is not None
    assert child.pgid == leader.pid
    try:
        _record(workers, "w0-1", leader.pid, leader_stat.start_time, "/bin/sh")
        _, killed, _ = recovery_sweep(workers, ProcessInspector())
        assert killed == 1
        assert _wait_gone(child_pid, child.start_time)
    finally:
        if read_stat(child_pid) is not None:
            os.kill(child_pid, signal.SIGKILL)


@pytest.mark.parametrize(
    "content",
    [b"", b"not json", b"[]", b'{"pgid": "1", "pid": 1, "start_time": 0}', b"x" * 5000],
)
def test_startup_sweep_ignores_malformed_records(tmp_path: Path, content: bytes) -> None:
    directory = tmp_path / "workers" / "w0-1"
    directory.mkdir(parents=True)
    (directory / "pgid").write_bytes(content)
    assert recovery_sweep(tmp_path / "workers", ProcessInspector()) == (0, 0, 0)


def test_startup_sweep_does_not_follow_symlinked_record(tmp_path: Path) -> None:
    directory = tmp_path / "workers" / "w0-1"
    directory.mkdir(parents=True)
    target = tmp_path / "elsewhere"
    target.write_text(json.dumps({"pgid": 2, "pid": 2, "start_time": 0, "exe": None}))
    (directory / "pgid").symlink_to(target)
    assert recovery_sweep(tmp_path / "workers", ProcessInspector()) == (0, 0, 0)


# ------------------------------------------------------------------ source scan

PACKAGE = Path(image_inspector.__file__).resolve().parent
FORBIDDEN_CALL_NAMES = {
    "system",
    "popen",
    "spawnl",
    "spawnv",
    "spawnve",
    "spawnlp",
    "execv",
    "execve",
    "execvp",
    "fork",
    "forkpty",
    "posix_spawn",
    "posix_spawnp",
}


def _sources() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_only_helpers_module_imports_subprocess() -> None:
    offenders = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n == "subprocess" or n.startswith("subprocess.") for n in names):
                offenders.append(path.relative_to(PACKAGE))
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in FORBIDDEN_CALL_NAMES
            ):
                offenders.append(path.relative_to(PACKAGE))
    # keyholder/server.py starts only its own successor for the in-memory hand-over
    # (Plan §7.3): a fixed argument list of this interpreter, the key passed over an
    # inherited socketpair. It never runs a worker or a shell.
    # cli.py re-executes the bot itself after a key roll (Plan §7.3 recycling), pinned by
    # test_cli_reexec_is_fixed below.
    assert sorted(set(offenders)) == [
        Path("cli.py"), Path("keyholder/server.py"), Path("workers/helpers.py"),
    ]  # fmt: skip


def test_cli_reexec_is_fixed() -> None:
    source = (PACKAGE / "cli.py").read_text(encoding="utf-8")
    assert source.count("os.exec") == 1
    assert 'os.execv(sys.executable, [sys.executable, "-m", "image_inspector"])' in source


def test_keyholder_spawns_only_its_successor() -> None:
    source = (PACKAGE / "keyholder" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert [c.func.attr for c in calls] == ["Popen"]  # type: ignore[attr-defined]
    keywords = {k.arg for k in calls[0].keywords}
    assert "shell" not in keywords
    assert '"-m", "image_inspector.keyholder", "--successor-fd"' in source


def test_helpers_module_never_detaches_children() -> None:
    source = (PACKAGE / "workers" / "helpers.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    keywords = {
        kw.arg for node in ast.walk(tree) if isinstance(node, ast.Call) for kw in node.keywords
    }
    for forbidden in ("start_new_session", "process_group", "preexec_fn", "shell"):
        assert forbidden not in keywords
    for token in ("setsid", "setpgid", "setpgrp", "shell=True"):
        assert token not in source.replace("``setsid``", "")


def test_only_worker_main_calls_setsid() -> None:
    callers = [
        path.relative_to(PACKAGE)
        for path in _sources()
        if "os.setsid(" in path.read_text(encoding="utf-8")
    ]
    assert callers == [Path("workers/worker_main.py")]
