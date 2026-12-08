"""Containment test harness (ACCEPTANCE_CRITERIA Phase 2). Run as a separate process.

The harness makes itself a *child subreaper*, so orphaned descendants are re-parented
to it and it can reap them and read their exit status. It forks a "bot" child that
plays the bot's role, then reports what happened as one JSON line on stdout.

Scenarios:

* ``worker-race``  - the bot spawns a worker whose entry is delayed *before*
  ``PR_SET_PDEATHSIG``, then exits during the delay. Expect worker exit code 75.
* ``helper-race``  - a worker-like child starts a helper through ``workers/helpers.py``
  with the launcher delayed before its ``prctl``, then exits. Expect launcher exit code
  71 and the helper binary never executed (its marker file is never created).
* ``bot-kill``     - the bot runs the real ``WorkerSupervisor`` with a job that starts a
  long-running helper, then receives ``SIGKILL``. Expect the worker and the helper to
  be gone within ``T_KILL``, with no startup sweep run.
* ``worker-kill``  - like ``bot-kill``, but only the worker gets ``SIGKILL``; the bot
  survives. Expect the helper gone within ``T_KILL`` and the supervisor to replace the
  worker only after its group is empty.

No real image or user data is involved.
"""

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path

T_KILL = 5.0
EXIT_TIMEOUT = 20.0


def _wait_reap(pid: int, timeout: float) -> tuple[str, int | None, float]:
    """Wait for `pid` (a child, or an orphan re-parented to us) to exit and reap it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            done, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            # Not our child (yet): still a child of someone else, or already gone.
            if not Path(f"/proc/{pid}").exists():
                return ("gone", None, time.monotonic())
            time.sleep(0.005)
            continue
        if done == pid:
            if os.WIFEXITED(status):
                return ("exited", os.WEXITSTATUS(status), time.monotonic())
            return ("signaled", os.WTERMSIG(status), time.monotonic())
        time.sleep(0.005)
    return ("timeout", None, time.monotonic())


def _alive(pid: int, start_time: int | None) -> bool:
    from image_inspector.workers.procutil import read_stat

    st = read_stat(pid)
    if st is None or st.state in ("Z", "X", "x"):
        return False
    return start_time is None or st.start_time == start_time


def _reap_all_children() -> None:
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _wait_file(path: Path, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise TimeoutError("marker did not appear")
        time.sleep(0.01)
    return path.read_text()


def _storage(base: Path):  # type: ignore[no-untyped-def]
    from image_inspector.security.tempfiles import TempStorage

    storage = TempStorage(base / "ii-tmp", stale_after_seconds=600)
    storage.prepare()
    return storage


# --------------------------------------------------------------------- scenarios


def worker_race(base: Path) -> dict[str, object]:
    from image_inspector.workers.supervisor import spawn_worker_process

    pid_file = base / "worker.pid"
    bot = os.fork()
    if bot == 0:  # ---- bot
        try:
            storage = _storage(base)
            scratch = storage.create_worker_scratch_dir("race-1")
            cfg: dict[str, object] = {
                "worker_id": "race-1",
                "expected_parent_pid": os.getpid(),
                "scratch_dir": str(scratch),
                "jobs_dir": str(storage.jobs_dir),
                "pipeline": "image_inspector.pipeline.stub:run",
                "max_pixels": 40_000_000,
                "min_side": 32,
                "helper_allowlist": {},
                "test_pre_pdeathsig_delay": 1.5,
            }
            process, _conn = spawn_worker_process(cfg)
            pid_file.write_text(str(process.pid))
        finally:
            os._exit(0)  # the bot exits during the worker's delay
    _wait_reap(bot, EXIT_TIMEOUT)
    worker_pid = int(_wait_file(pid_file, 10))
    died_at = time.monotonic()
    how, code, at = _wait_reap(worker_pid, EXIT_TIMEOUT)
    scratch = base / "ii-tmp" / "workers" / "race-1"
    return {
        "how": how,
        "code": code,
        "seconds_after_bot_exit": round(at - died_at, 3),
        "pgid_record_written": (scratch / "pgid").exists(),
    }


def helper_race(base: Path) -> dict[str, object]:
    marker = base / "helper-ran"
    pid_file = base / "launcher.pid"
    worker = os.fork()
    if worker == 0:  # ---- worker stand-in
        try:
            from image_inspector.workers import helpers

            helpers.configure(allowlist={"touch": "/usr/bin/touch"}, cwd=base)
            proc = helpers.start_helper_for_test("touch", [str(marker)], test_launcher_delay=1.5)
            pid_file.write_text(str(proc.pid))
        finally:
            os._exit(0)  # the worker dies before the launcher installs PDEATHSIG
    _wait_reap(worker, EXIT_TIMEOUT)
    launcher = int(_wait_file(pid_file, 10))
    how, code, _ = _wait_reap(launcher, EXIT_TIMEOUT)
    time.sleep(0.3)
    return {"how": how, "code": code, "helper_ran": marker.exists()}


def _bot_with_helper_job(base: Path, kill_target: str) -> None:
    """Bot body: start the supervisor, run a 'helper' job, then get killed."""
    from image_inspector.workers.supervisor import SupervisorConfig, WorkerSupervisor

    os.environ["II_TEST_MARKER_DIR"] = str(base)
    storage = _storage(base)
    config = SupervisorConfig(
        worker_count=1,
        job_timeout=60.0,
        kill_grace=0.3,
        start_timeout=30.0,
        rss_limit_bytes=1024 * 1024 * 1024,
        max_jobs_per_worker=100,
        max_pixels=40_000_000,
        min_side=32,
        pipeline="tests.support.stub_pipelines:dispatch",
        helper_allowlist={"sleeper": "/bin/sleep"},
        kill_confirm_timeout=T_KILL,
    )

    async def body() -> None:
        sup = WorkerSupervisor(config, storage)
        await sup.start()
        job_dir = storage.create_job_dir()
        (job_dir / "in.bin").write_text("helper")
        task = asyncio.create_task(sup.run_job(job_dir, "in.bin"))
        while not (base / "helper.pid").exists():
            await asyncio.sleep(0.01)
        (base / "bot.ready").write_text(str(sup.worker_pids()[0]))
        if kill_target == "bot":
            await asyncio.sleep(1000)  # the harness kills us
        outcome = await task  # worker-kill: the harness kills the worker
        while sup.ready_count() < 1:
            await asyncio.sleep(0.01)
        (base / "outcome.json").write_text(
            json.dumps(
                {
                    "status": outcome.status,
                    "replacements": sup.replacements,
                    "new_worker": sup.worker_pids()[0],
                }
            )
        )
        await sup.shutdown(grace=0)

    asyncio.run(body())


def bot_kill(base: Path, kill_target: str) -> dict[str, object]:
    from image_inspector.workers.procutil import read_stat

    bot = os.fork()
    if bot == 0:
        code = 0
        try:
            _bot_with_helper_job(base, kill_target)
        except BaseException:
            code = 1
        os._exit(code)
    worker_pid = int(_wait_file(base / "bot.ready", 60))
    helper_pid = int(_wait_file(base / "helper.pid", 5))
    worker_stat = read_stat(worker_pid)
    helper_stat = read_stat(helper_pid)
    if worker_stat is None or helper_stat is None:
        return {"error": "processes not running before the kill"}
    same_group = helper_stat.pgid == worker_stat.pgid == worker_pid
    # Python's multiprocessing resource tracker: a child of the bot, outside the worker
    # group. It is not a worker or helper, but it must not outlive the bot either.
    watch = [("worker", worker_pid, worker_stat), ("helper", helper_pid, helper_stat)]
    if kill_target == "bot":
        from image_inspector.workers.procutil import iter_pids

        for pid in iter_pids():
            st = read_stat(pid)
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            if st is not None and st.ppid == bot and b"resource_tracker" in cmdline:
                watch.append(("tracker", pid, st))
    victim = bot if kill_target == "bot" else worker_pid
    killed_at = time.monotonic()
    os.kill(victim, signal.SIGKILL)
    # Assert within T_KILL, before any new bot or startup sweep exists.
    gone_at: dict[str, float | None] = {name: None for name, _, _ in watch}
    while time.monotonic() - killed_at < T_KILL:
        _reap_all_children()
        for name, pid, st in watch:
            if gone_at[name] is None and not _alive(pid, st.start_time):
                gone_at[name] = round(time.monotonic() - killed_at, 3)
        if all(v is not None for v in gone_at.values()):
            break
        time.sleep(0.005)
    survivors = {}
    for name, pid, st in watch:
        if _alive(pid, st.start_time):
            now = read_stat(pid)
            survivors[name] = now.state if now else "?"
            os.kill(pid, signal.SIGKILL)  # cleanup after recording the failure
    result: dict[str, object] = {
        "same_group": same_group,
        "gone_after_seconds": gone_at,
        "survivors": survivors,
    }
    if kill_target == "worker":
        outcome = json.loads(_wait_file(base / "outcome.json", 30))
        result["outcome"] = outcome
        result["helper_gone_before_replacement"] = outcome["replacements"][0][2] == 0
    _wait_reap(bot, EXIT_TIMEOUT)
    _reap_all_children()
    return result


def main() -> int:
    scenario, base = sys.argv[1], Path(sys.argv[2])
    from image_inspector.workers.procutil import set_child_subreaper

    set_child_subreaper()
    if scenario == "worker-race":
        result = worker_race(base)
    elif scenario == "helper-race":
        result = helper_race(base)
    elif scenario == "bot-kill":
        result = bot_kill(base, "bot")
    elif scenario == "worker-kill":
        result = bot_kill(base, "worker")
    else:
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
