"""WorkerSupervisor: real spawned workers on Linux (ARCHITECTURE §11, ACCEPTANCE Phase 2)."""

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from image_inspector.errors import ErrorCode, WorkerError
from image_inspector.security.tempfiles import TempStorage
from image_inspector.workers.procutil import ProcessInspector, ProcStat, read_stat
from image_inspector.workers.supervisor import (
    JobOutcome,
    SlotState,
    SupervisorConfig,
    WorkerSupervisor,
)
from tests.support import images

pytestmark = [
    pytest.mark.linux_only,
    pytest.mark.skipif(sys.platform != "linux", reason="needs Linux /proc and prctl"),
    pytest.mark.asyncio,
]

T_KILL = 5.0  # ACCEPTANCE_CRITERIA: confirm death within T_KILL seconds

BASE = SupervisorConfig(
    worker_count=2,
    job_timeout=3.0,
    kill_grace=0.3,
    start_timeout=30.0,
    rss_limit_bytes=512 * 1024 * 1024,
    max_jobs_per_worker=100,
    max_pixels=40_000_000,
    min_side=32,
    pipeline="tests.support.stub_pipelines:dispatch",
    helper_allowlist={"sleeper": "/bin/sleep"},
    kill_confirm_timeout=T_KILL,
)


@pytest.fixture
def markers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "markers"
    directory.mkdir()
    monkeypatch.setenv("II_TEST_MARKER_DIR", str(directory))
    return directory


@pytest.fixture
def storage(tmp_path: Path) -> TempStorage:
    store = TempStorage(tmp_path.resolve() / "ii-tmp", stale_after_seconds=600)
    store.prepare()
    return store


@asynccontextmanager
async def running(
    storage: TempStorage, config: SupervisorConfig = BASE, **kwargs: object
) -> AsyncIterator[WorkerSupervisor]:
    supervisor = WorkerSupervisor(config, storage, **kwargs)  # type: ignore[arg-type]
    await supervisor.start()
    try:
        yield supervisor
    finally:
        await supervisor.shutdown(grace=0)


def new_job(storage: TempStorage, command: str) -> Path:
    job_dir = storage.create_job_dir()
    (job_dir / "in.bin").write_text(command)
    return job_dir


def pid_alive(pid: int) -> bool:
    st = read_stat(pid)
    return st is not None and st.state not in ("Z", "X", "x")


async def wait_for_file(path: Path, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError("marker file did not appear")
        await asyncio.sleep(0.02)
    return path.read_text()


async def wait_ready(supervisor: WorkerSupervisor, count: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while supervisor.ready_count() < count:
        if time.monotonic() > deadline:
            raise AssertionError("workers did not become ready")
        await asyncio.sleep(0.02)


async def test_ok_job_and_job_dir_removed(storage: TempStorage, markers: Path) -> None:
    async with running(storage) as sup:
        assert sup.ready_count() == 2
        job_dir = new_job(storage, "ok")
        outcome = await sup.run_job(job_dir, "in.bin")
        assert outcome.status == "ok"
        assert outcome.metadata is not None
        assert outcome.metadata.format == "PNG"
        assert not job_dir.exists()
    assert list(storage.jobs_dir.iterdir()) == []
    assert list(storage.workers_dir.iterdir()) == []


async def test_real_stub_pipeline_end_to_end(storage: TempStorage, markers: Path) -> None:
    async with running(storage) as sup:
        job_dir = new_job(storage, "real")
        (job_dir / "image.bin").write_bytes(images.make_jpeg_with_exif((80, 40), 6))
        outcome = await sup.run_job(job_dir, "in.bin")
        assert outcome.status == "ok"
        assert outcome.metadata is not None
        assert (outcome.metadata.width, outcome.metadata.height) == (40, 80)
        assert outcome.metadata.had_metadata is True
        bad = new_job(storage, "real")
        (bad / "image.bin").write_bytes(b"definitely not an image")
        rejected = await sup.run_job(bad, "in.bin")
        assert rejected.status == "rejected"
        assert rejected.error_code is ErrorCode.UNSUPPORTED_FORMAT
        assert not bad.exists()


async def test_timeout_kills_native_blocked_worker_that_ignores_sigterm(
    storage: TempStorage, markers: Path
) -> None:
    config = replace(BASE, job_timeout=1.0)
    async with running(storage, config) as sup:
        old_pids = set(sup.worker_pids().values())
        job_dir = new_job(storage, "block")
        started = time.monotonic()
        outcome = await sup.run_job(job_dir, "in.bin")
        elapsed = time.monotonic() - started
        assert outcome.status == "timeout"
        assert outcome.error_code is ErrorCode.JOB_TIMEOUT
        worker_pid = int((markers / "worker.pid").read_text())
        assert worker_pid in old_pids
        assert not pid_alive(worker_pid)
        # deadline + grace + confirmation must stay well inside deadline + T_KILL
        assert elapsed < config.job_timeout + config.kill_grace + T_KILL
        assert not job_dir.exists()
        _slot, old_pid, members = sup.replacements[-1]
        assert old_pid == worker_pid
        assert members == 0
        await wait_ready(sup, 2)
        assert worker_pid not in sup.worker_pids().values()


async def test_timeout_kills_helper_in_worker_group(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, job_timeout=1.5)
    async with running(storage, config) as sup:
        job_dir = new_job(storage, "helper")
        task = asyncio.create_task(sup.run_job(job_dir, "in.bin"))
        helper_pid = int(await wait_for_file(markers / "helper.pid"))
        helper = read_stat(helper_pid)
        assert helper is not None
        worker_pids = set(sup.worker_pids().values())
        assert helper.pgid in worker_pids  # same group as its worker (no new session)
        outcome = await task
        assert outcome.status == "timeout"
        assert not pid_alive(helper_pid)
        assert sup.replacements[-1][2] == 0


async def test_crash_is_reported_and_worker_replaced(storage: TempStorage, markers: Path) -> None:
    async with running(storage) as sup:
        job_dir = new_job(storage, "crash")
        outcome = await sup.run_job(job_dir, "in.bin")
        assert outcome.status == "crashed"
        assert outcome.error_code is ErrorCode.WORKER_CRASHED
        assert not job_dir.exists()
        await wait_ready(sup, 2)
        again = await sup.run_job(new_job(storage, "ok"), "in.bin")
        assert again.status == "ok"


async def test_protocol_violation_terminates_worker(storage: TempStorage, markers: Path) -> None:
    async with running(storage) as sup:
        outcome = await sup.run_job(new_job(storage, "wrong"), "in.bin")
        assert outcome.status == "crashed"
        assert outcome.error_code is ErrorCode.PROTOCOL


async def test_rss_cap_kills_worker(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, rss_limit_bytes=200 * 1024 * 1024, job_timeout=20.0)
    async with running(storage, config) as sup:
        started = time.monotonic()
        outcome = await sup.run_job(new_job(storage, "hog:400"), "in.bin")
        assert outcome.status == "memory"
        assert outcome.error_code is ErrorCode.WORKER_MEMORY
        assert time.monotonic() - started < 15.0  # well before the job deadline


async def test_other_worker_keeps_serving_while_one_is_blocked(
    storage: TempStorage, markers: Path
) -> None:
    config = replace(BASE, job_timeout=4.0)
    async with running(storage, config) as sup:
        blocked = asyncio.create_task(sup.run_job(new_job(storage, "block"), "in.bin"))
        await wait_for_file(markers / "worker.pid")
        started = time.monotonic()
        quick = await sup.run_job(new_job(storage, "ok"), "in.bin")
        assert quick.status == "ok"
        assert time.monotonic() - started < 2.0
        assert (await blocked).status == "timeout"


async def test_worker_is_recycled_after_max_jobs(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, worker_count=1, max_jobs_per_worker=2)
    async with running(storage, config) as sup:
        first_pid = sup.worker_pids()[0]
        for _ in range(2):
            assert (await sup.run_job(new_job(storage, "ok"), "in.bin")).status == "ok"
        await wait_ready(sup, 1)
        assert sup.worker_pids()[0] != first_pid
        assert not pid_alive(first_pid)
        assert (await sup.run_job(new_job(storage, "ok"), "in.bin")).status == "ok"


async def test_queueing_when_all_workers_busy(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, worker_count=1)
    async with running(storage, config) as sup:
        results = await asyncio.gather(
            *(sup.run_job(new_job(storage, "slow:0.2"), "in.bin") for _ in range(3))
        )
        assert [r.status for r in results] == ["ok", "ok", "ok"]


async def test_cancellation_terminates_worker_and_cleans_up(
    storage: TempStorage, markers: Path
) -> None:
    async with running(storage) as sup:
        job_dir = new_job(storage, "block")
        task = asyncio.create_task(sup.run_job(job_dir, "in.bin"))
        worker_pid = int(await wait_for_file(markers / "worker.pid"))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        deadline = time.monotonic() + T_KILL + 2
        while (pid_alive(worker_pid) or job_dir.exists()) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not pid_alive(worker_pid)
        assert not job_dir.exists()
        await wait_ready(sup, 2)


async def test_shutdown_kills_busy_workers_and_empties_temp_root(
    storage: TempStorage, markers: Path
) -> None:
    sup = WorkerSupervisor(BASE, storage)
    await sup.start()
    pids = list(sup.worker_pids().values())
    job_dir = new_job(storage, "helper")
    task = asyncio.create_task(sup.run_job(job_dir, "in.bin"))
    helper_pid = int(await wait_for_file(markers / "helper.pid"))
    await sup.shutdown(grace=0.2)
    outcome = await task
    assert outcome.status == "unavailable"
    assert outcome.error_code is ErrorCode.SHUTTING_DOWN
    for pid in [*pids, helper_pid]:
        assert not pid_alive(pid)
    assert list(storage.jobs_dir.iterdir()) == []
    assert list(storage.workers_dir.iterdir()) == []
    after = await sup.run_job(new_job(storage, "ok"), "in.bin")
    assert after.status == "unavailable"
    assert list(storage.jobs_dir.iterdir()) == []


async def test_temp_root_empty_after_many_jobs(storage: TempStorage, markers: Path) -> None:
    commands = ["ok", "crash", "ok", "wrong", "real", "ok"] * 3
    async with running(storage) as sup:
        for command in commands:
            job_dir = new_job(storage, command)
            if command == "real":
                (job_dir / "image.bin").write_bytes(images.make_image("PNG"))
            await sup.run_job(job_dir, "in.bin")
            await wait_ready(sup, 2)
        assert list(storage.jobs_dir.iterdir()) == []
        assert len(list(storage.workers_dir.iterdir())) == 2  # only live workers' scratch
    assert list(storage.jobs_dir.iterdir()) == []
    assert list(storage.workers_dir.iterdir()) == []


async def test_start_fails_cleanly_for_broken_pipeline(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, pipeline="tests.support.no_such_module:run", start_timeout=5.0)
    sup = WorkerSupervisor(config, storage)
    with pytest.raises(WorkerError):
        await sup.start()
    assert list(storage.workers_dir.iterdir()) == []


class StuckInspector(ProcessInspector):
    """Pretends one PID never leaves the group, as a process in D state would."""

    def __init__(self) -> None:
        self.stuck_pid: int | None = None
        self.release = False

    def group_members(self, pgid: int) -> list[ProcStat]:
        members = super().group_members(pgid)
        if self.stuck_pid is not None and pgid == self.stuck_pid and not self.release:
            fake = ProcStat(self.stuck_pid, "D", 1, pgid, pgid, 0)
            return [*members, fake]
        return members


async def test_d_state_keeps_slot_out_of_service_and_job_dir(
    storage: TempStorage, markers: Path
) -> None:
    inspector = StuckInspector()
    config = replace(BASE, job_timeout=0.5, kill_confirm_timeout=0.5, stuck_recheck_interval=0.1)
    async with running(storage, config, inspector=inspector) as sup:
        job_dir = new_job(storage, "block")
        task = asyncio.create_task(sup.run_job(job_dir, "in.bin"))
        worker_pid = int(await wait_for_file(markers / "worker.pid"))
        slot = next(s for s, p in sup.worker_pids().items() if p == worker_pid)
        inspector.stuck_pid = worker_pid
        outcome: JobOutcome = await task
        assert outcome.status == "timeout"  # the user still gets an answer
        assert sup.slot_state(slot) is SlotState.STUCK
        assert job_dir.exists()  # kept until death is confirmed
        assert sup.ready_count() == 1
        assert sup.worker_pids()[slot] == worker_pid  # no replacement yet
        inspector.release = True
        deadline = time.monotonic() + 5
        while sup.worker_pids()[slot] == worker_pid and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert sup.worker_pids()[slot] != worker_pid
        assert not job_dir.exists()
        await wait_ready(sup, 2)


async def test_workers_are_in_their_own_session(storage: TempStorage, markers: Path) -> None:
    async with running(storage) as sup:
        for pid in sup.worker_pids().values():
            st = read_stat(pid)
            assert st is not None
            assert st.pgid == pid
            assert st.sid == pid
            assert st.ppid == os.getpid()
            assert st.pgid != os.getpgid(0)


async def test_periodic_sweep_never_removes_live_worker_or_job_dirs(
    storage: TempStorage, markers: Path
) -> None:
    from image_inspector.bot.app import Services, sweep_temp
    from image_inspector.bot.handlers import BotContext
    from image_inspector.bot.limits import AdmissionControl

    async with running(storage) as sup:
        old = time.time() - 10 * 86_400
        queued_job = new_job(storage, "ok")  # e.g. a download still waiting for a worker
        stale = storage.create_job_dir()  # a leftover nobody owns
        for path in [*storage.workers_dir.iterdir(), queued_job, stale]:
            os.utime(path, (old, old))
        admission = AdmissionControl(workers=1, queue_max=1, per_minute=1)
        services = Services(storage, None, sup, admission)  # type: ignore[arg-type]
        ctx = BotContext(None, None, None, sup, storage, services.admission)  # type: ignore[arg-type]
        ctx.active_jobs.add(queued_job)
        assert sweep_temp(services, ctx) == 1
        assert not stale.exists()
        assert queued_job.exists()
        assert len(list(storage.workers_dir.iterdir())) == 2
        assert (await sup.run_job(queued_job, "in.bin")).status == "ok"


# ------------------------------------------------------------------ Phase 3: pipeline load hook


async def test_pipeline_load_hook_gets_options_before_ready(
    storage: TempStorage, markers: Path
) -> None:
    options = {"tesseract_lib": "/opt/x.so", "target_line_height": 48, "combine": True}
    config = replace(
        BASE, worker_count=1, pipeline="tests.support.load_pipelines:run", pipeline_options=options
    )
    async with running(storage, config) as sup:
        assert json.loads((markers / "load.json").read_text()) == options  # before READY
        outcome = await sup.run_job(new_job(storage, "ok"), "in.bin")
        assert outcome.status == "ok"
        assert outcome.ocr is None


async def test_failing_load_hook_is_a_start_failure(storage: TempStorage, markers: Path) -> None:
    config = replace(BASE, pipeline="tests.support.failing_load_pipeline:run", start_timeout=10.0)
    sup = WorkerSupervisor(config, storage)
    with pytest.raises(WorkerError):
        await sup.start()
    assert list(storage.workers_dir.iterdir()) == []


async def test_result_too_large_for_a_message_becomes_internal_error(
    storage: TempStorage, markers: Path
) -> None:
    config = replace(BASE, worker_count=1, pipeline="tests.support.load_pipelines:run")
    async with running(storage, config) as sup:
        outcome = await sup.run_job(new_job(storage, "huge"), "in.bin")
        assert (outcome.status, outcome.error_code) == ("rejected", ErrorCode.INTERNAL)
        # The worker survives and serves the next job.
        assert (await sup.run_job(new_job(storage, "ok"), "in.bin")).status == "ok"
