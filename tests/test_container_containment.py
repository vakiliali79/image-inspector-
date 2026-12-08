"""Bot-kill test in the container (ACCEPTANCE_CRITERIA Phase 2, L2/L3).

Runs on the **host**. It starts the test image with ``--init`` (as compose.yaml does;
private PID namespace, read-only rootfs, all capabilities dropped), makes the in-container
bot run a job whose stub starts a long-running helper through ``workers/helpers.py``,
then sends ``SIGKILL`` to the bot process only. Within ``T_KILL`` the container must have
exited, and neither the worker nor the helper may still exist on the host (checked via
``/proc`` against PID start times). No new bot instance or startup sweep runs before the
assertion.

Skipped (with the reason) when Docker, the image or host ``/proc`` visibility of the
container's processes is unavailable, for example inside the test container itself.
Build the image first: ``make docker-test`` (or ``docker build --target test``).
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from image_inspector.workers.procutil import read_stat

T_KILL = 5.0
IMAGE = os.environ.get("II_TEST_IMAGE", "image-inspector:phase3-test")

pytestmark = [
    pytest.mark.requires_docker,
    pytest.mark.skipif(sys.platform != "linux", reason="needs Linux"),
]

BOT_CODE = """
from pathlib import Path
from tests.support.containment_harness import _bot_with_helper_job
base = Path('/tmp/bk')
base.mkdir()
_bot_with_helper_job(base, 'bot')
"""


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker") or "docker"
    return subprocess.run(  # noqa: S603 - fixed argv
        [docker, *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def _docker_available() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not installed"
    if _docker("info").returncode != 0:
        return "docker daemon not reachable"
    if _docker("image", "inspect", IMAGE).returncode != 0:
        return f"image {IMAGE} not built (run make docker-test)"
    return None


def _host_processes(container: str) -> list[tuple[int, str]]:
    out = _docker("top", container, "-eo", "pid,args").stdout.splitlines()[1:]
    result = []
    for line in out:
        pid, _, args = line.strip().partition(" ")
        result.append((int(pid), args.strip()))
    return result


def _alive(pid: int, start_time: int) -> bool:
    st = read_stat(pid)
    return st is not None and st.start_time == start_time and st.state not in ("Z", "X", "x")


def test_bot_kill_in_container_leaves_no_worker_or_helper() -> None:
    reason = _docker_available()
    if reason is not None:
        pytest.skip(reason)
    name = f"ii-botkill-{os.getpid()}"
    run = _docker(
        "run", "-d", "--name", name, "--init", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--pids-limit", "64",
        "--tmpfs", "/tmp:rw,size=64m", "--entrypoint", "python", IMAGE, "-c", BOT_CODE,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    try:
        deadline = time.monotonic() + 90
        procs: list[tuple[int, str]] = []
        while time.monotonic() < deadline:
            done = _docker("exec", name, "test", "-f", "/tmp/bk/bot.ready").returncode == 0
            if done:
                procs = _host_processes(name)
                break
            time.sleep(0.2)
        assert procs, "bot did not become ready: " + _docker("logs", name).stderr[-2000:]
        bot = [p for p, a in procs if "_bot_with_helper_job" in a and "docker-init" not in a]
        workers = [p for p, a in procs if "multiprocessing.spawn" in a]
        helpers = [p for p, a in procs if a.startswith("/bin/sleep 1000")]
        trackers = [p for p, a in procs if "resource_tracker" in a]
        assert len(bot) == 1, procs
        assert len(workers) == 1, procs
        assert len(helpers) == 1, procs
        if read_stat(bot[0]) is None:
            pytest.skip("container processes are not visible in host /proc")
        watched = {}
        # Python's multiprocessing resource tracker (started by the spawn context) is a
        # child of the bot outside the worker group; it must not survive either.
        others = [("tracker", p) for p in trackers]
        for label, pid in (("worker", workers[0]), ("helper", helpers[0]), *others):
            st = read_stat(pid)
            assert st is not None
            watched[label] = (pid, st.start_time)
        killed_at = time.monotonic()
        os.kill(bot[0], signal.SIGKILL)  # the bot process only, not the container's init
        exited_after = None
        gone_after: dict[str, float | None] = {k: None for k in watched}
        while time.monotonic() - killed_at < T_KILL:
            for label, (pid, start) in watched.items():
                if gone_after[label] is None and not _alive(pid, start):
                    gone_after[label] = round(time.monotonic() - killed_at, 3)
            state = _docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip()
            if exited_after is None and state == "false":
                # upper bound: measured after `docker inspect` returned
                exited_after = round(time.monotonic() - killed_at, 3)
            if exited_after is not None and all(v is not None for v in gone_after.values()):
                break
            time.sleep(0.02)
        survivors = {
            label: (read_stat(pid).state if read_stat(pid) else "?")  # type: ignore[union-attr]
            for label, (pid, start) in watched.items()
            if _alive(pid, start)
        }
        report = {"container_exited_after": exited_after, "gone_after": gone_after}
        print(json.dumps(report))
        assert survivors == {}, survivors
        assert exited_after is not None, report
        assert exited_after < T_KILL, report
    finally:
        _docker("rm", "-f", name)


def test_harness_paths_exist() -> None:
    assert (Path(__file__).parent / "support" / "containment_harness.py").is_file()
