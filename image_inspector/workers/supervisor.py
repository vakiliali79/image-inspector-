"""WorkerSupervisor: dedicated, killable worker processes (ARCHITECTURE §11.2).

* Workers are started with the ``spawn`` context, from the event-loop (main) thread
  only, because the parent-death signal fires when the *thread* that created the
  child exits. ``expected_parent_pid`` is recorded here, before spawning.
* Messages are read without blocking the event loop (``loop.add_reader`` on the pipe).
* A monitor task enforces per-job deadlines, the RSS cap (summed over the worker's
  process group) and detects worker death.
* **Termination sequence** (deadline, RSS cap, crash, protocol error, cancellation,
  recycling, shutdown): SIGTERM to the process group → grace period → SIGKILL to the
  group → confirm the worker has exited *and* the group is empty (post-mortem, re-sending
  SIGKILL) → close the pipe → delete the job and scratch dirs → only then spawn a
  replacement → resolve the job's outcome.
* **D state:** if exit cannot be confirmed within ``kill_confirm_timeout`` (T_KILL), the
  slot stays out of service, the job dir is kept, an alert is logged, and cleanup and
  replacement happen only after the exit is confirmed by later checks.
* **Job-dir ownership:** :meth:`WorkerSupervisor.run_job` takes ownership of the job dir
  and deletes it once the worker has returned a result or has been confirmed dead.
"""

import asyncio
import contextlib
import dataclasses
import enum
import logging
import os
import signal
import stat
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Final, Literal

from image_inspector.errors import ErrorCode, WorkerError
from image_inspector.log_fields import BoolField, EnumField, IntField
from image_inspector.logging_setup import declare_event, log_event
from image_inspector.security.tempfiles import TempStorage
from image_inspector.workers import protocol
from image_inspector.workers.procutil import ProcessInspector, kill_group
from image_inspector.workers.recovery import recovery_sweep
from image_inspector.workers.worker_main import worker_entry

logger = logging.getLogger(__name__)

DEFAULT_PIPELINE: Final[str] = "image_inspector.pipeline.stub:run"
MAX_START_FAILURES: Final[int] = 3

TerminationReason = Literal[
    "timeout", "memory", "crash", "protocol", "cancelled", "recycle", "shutdown", "start_failed"
]
_REASONS: Final[frozenset[str]] = frozenset(TerminationReason.__args__)  # type: ignore[attr-defined]
OutcomeStatus = Literal["ok", "rejected", "timeout", "crashed", "memory", "unavailable"]
_STATUSES: Final[frozenset[str]] = frozenset(OutcomeStatus.__args__)  # type: ignore[attr-defined]
_PROC_STATES: Final[frozenset[str]] = frozenset(
    {"R", "S", "D", "T", "t", "W", "Z", "X", "x", "I", "K", "P", "unknown"}
)

_SLOT = IntField(0, 31)
declare_event("worker_spawned", slot=_SLOT)
declare_event("worker_ready", slot=_SLOT)
declare_event("worker_terminating", slot=_SLOT, reason=EnumField(_REASONS))
declare_event("worker_exited", slot=_SLOT, exit_code=IntField(-64, 255), confirmed=BoolField())
declare_event("worker_stuck", slot=_SLOT, proc_state=EnumField(_PROC_STATES))
declare_event("worker_slot_disabled", slot=_SLOT)
declare_event("job_finished", status=EnumField(_STATUSES), duration_ms=IntField(0, 86_400_000))


@dataclass(frozen=True, slots=True)
class SupervisorConfig:
    worker_count: int
    job_timeout: float
    kill_grace: float
    start_timeout: float
    rss_limit_bytes: int
    max_jobs_per_worker: int
    max_pixels: int
    min_side: int
    pipeline: str = DEFAULT_PIPELINE
    # JSON-primitive options passed to the pipeline module's optional ``load(options)``,
    # called in the worker before READY (the vision-prep size and JPEG quality).
    pipeline_options: Mapping[str, object] = field(default_factory=dict)
    helper_allowlist: Mapping[str, str] = field(default_factory=dict)
    kill_confirm_timeout: float = 5.0  # T_KILL (ACCEPTANCE_CRITERIA)
    monitor_interval: float = 0.1
    rss_check_interval: float = 0.5
    stuck_recheck_interval: float = 1.0
    test_pre_pdeathsig_delay: float = 0.0  # test hook only


@dataclass(frozen=True, slots=True)
class JobOutcome:
    status: OutcomeStatus
    metadata: protocol.ImageMetadata | None = None
    error_code: ErrorCode | None = None
    duration_ms: int = 0
    # The sanitised JPEG for the vision API (read from the job directory before it is
    # removed); None for a pipeline that prepares no image. Held in memory only.
    image: bytes | None = None
    # The metadata-stripped thumbnail, read the same way; None if none was written.
    thumbnail: bytes | None = None


def _read_prepared(
    job_dir: Path,
    expected: int,
    name: str = protocol.PREPARED_NAME,
    cap: int = protocol.MAX_PREPARED_BYTES,
) -> bytes | None:
    """Read a JPEG the worker wrote: a regular file (no symlink) of exactly the size the
    worker reported, at most ``cap`` bytes, starting with a JPEG marker. Anything else is
    treated as a protocol failure (None)."""
    if expected > cap:
        return None
    path = job_dir / name
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
            return None
        chunks: list[bytes] = []
        remaining = min(expected, cap) + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) != expected or not data.startswith(b"\xff\xd8\xff"):
        return None
    return data


class SlotState(enum.Enum):
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    TERMINATING = "terminating"
    STUCK = "stuck"
    STOPPED = "stopped"


@dataclass
class _Job:
    job_id: str
    job_dir: Path
    future: "asyncio.Future[JobOutcome]"
    started: float
    deadline: float


@dataclass
class _Worker:
    slot: int
    worker_id: str
    process: BaseProcess
    conn: Connection
    pid: int
    scratch: Path
    start_deadline: float
    state: SlotState = SlotState.STARTING
    pgid: int | None = None
    jobs_done: int = 0
    job: _Job | None = None
    reader: bool = False
    term_task: "asyncio.Task[None] | None" = None


_REASON_TO_STATUS: Final[dict[str, tuple[OutcomeStatus, ErrorCode]]] = {
    "timeout": ("timeout", ErrorCode.JOB_TIMEOUT),
    "memory": ("memory", ErrorCode.WORKER_MEMORY),
    "crash": ("crashed", ErrorCode.WORKER_CRASHED),
    "protocol": ("crashed", ErrorCode.PROTOCOL),
    "cancelled": ("unavailable", ErrorCode.SHUTTING_DOWN),
    "recycle": ("crashed", ErrorCode.WORKER_CRASHED),
    "shutdown": ("unavailable", ErrorCode.SHUTTING_DOWN),
    "start_failed": ("crashed", ErrorCode.WORKER_CRASHED),
}


def spawn_worker_process(cfg: dict[str, object]) -> tuple[BaseProcess, Connection]:
    """Start one worker with the ``spawn`` context. Must run on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        raise WorkerError("workers must be spawned from the main thread")
    ctx = get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=True)
    process = ctx.Process(target=worker_entry, args=(child_conn, cfg), daemon=True)
    process.start()
    child_conn.close()
    return process, parent_conn


class WorkerSupervisor:
    def __init__(
        self,
        config: SupervisorConfig,
        storage: TempStorage,
        *,
        inspector: ProcessInspector | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._storage = storage
        self._inspector = inspector or ProcessInspector()
        self._clock = clock
        self._workers: dict[int, _Worker] = {}
        self._generation = 0
        self._start_failures: dict[int, int] = {}
        self._waiters: deque[asyncio.Future[None]] = deque()
        self._accepting = False
        self._shutting_down = False
        self._monitor_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        # Test-visible record of replacements: (slot, old pid, group members at that time).
        self.replacements: list[tuple[int, int, int]] = []

    def _require_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise WorkerError("supervisor is not started")
        return self._loop

    # ---------------------------------------------------------------- properties

    @property
    def accepting(self) -> bool:
        return self._accepting

    def ready_count(self) -> int:
        return sum(1 for w in self._workers.values() if w.state is SlotState.READY)

    def worker_pids(self) -> dict[int, int]:
        return {slot: w.pid for slot, w in self._workers.items()}

    def slot_state(self, slot: int) -> SlotState:
        return self._workers[slot].state

    def active_paths(self) -> list[Path]:
        """Scratch and job dirs still in use (or kept for a stuck worker): the periodic
        stale sweep must skip them, however old they are."""
        paths: list[Path] = []
        for worker in self._workers.values():
            if worker.state is not SlotState.STOPPED:
                paths.append(worker.scratch)
            if worker.job is not None:
                paths.append(worker.job.job_dir)
        return paths

    # ---------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Recover from a previous crash, then start all workers and wait for READY."""
        self._loop = asyncio.get_running_loop()
        recovery_sweep(self._storage.workers_dir, self._inspector)
        self._storage.purge_all()
        self._accepting = True
        for slot in range(self._config.worker_count):
            self._spawn(slot)
        self._monitor_task = asyncio.create_task(self._monitor(), name="worker-monitor")
        deadline = self._clock() + self._config.start_timeout * MAX_START_FAILURES
        while self.ready_count() < self._config.worker_count:
            disabled = [w for w in self._workers.values() if w.state is SlotState.STOPPED]
            if disabled or self._clock() > deadline:
                await self.shutdown(grace=0)
                raise WorkerError("workers failed to start")
            await asyncio.sleep(0.02)

    async def shutdown(self, *, grace: float) -> None:
        """Stop accepting, let in-flight jobs finish up to `grace`, then terminate all."""
        self._accepting = False
        self._shutting_down = True
        self._wake_all()
        deadline = self._clock() + grace
        while self._clock() < deadline and any(
            w.state is SlotState.BUSY for w in self._workers.values()
        ):
            await asyncio.sleep(0.05)
        for worker in list(self._workers.values()):
            self._begin_terminate(worker, "shutdown")
        tasks = [w.term_task for w in self._workers.values() if w.term_task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._monitor_task is not None:
            self._monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor_task
        keep = [w.scratch for w in self._workers.values() if w.state is SlotState.STUCK]
        keep += [w.job.job_dir for w in self._workers.values() if w.job is not None]
        self._storage.purge_all(active=keep)

    # ---------------------------------------------------------------- jobs

    async def run_job(self, job_dir: Path, input_name: str) -> JobOutcome:
        """Run the job in `job_dir` on an idle worker. Takes ownership of `job_dir`."""
        started = self._clock()
        worker = await self._acquire()
        if worker is None:
            self._remove_dir(job_dir)
            return self._finish(
                JobOutcome("unavailable", error_code=ErrorCode.SHUTTING_DOWN), started
            )
        loop = self._require_loop()
        future: asyncio.Future[JobOutcome] = loop.create_future()
        worker.job = _Job(
            job_id=job_dir.name,
            job_dir=job_dir,
            future=future,
            started=started,
            deadline=self._clock() + self._config.job_timeout,
        )
        try:
            worker.conn.send_bytes(
                protocol.encode_bot_message(protocol.Job(job_dir.name, str(job_dir), input_name))
            )
        except OSError:
            self._begin_terminate(worker, "crash")
        try:
            outcome = await asyncio.shield(future)
        except asyncio.CancelledError:
            if not future.done() and worker.job is not None and worker.job.future is future:
                self._begin_terminate(worker, "cancelled")
            raise
        return self._finish(outcome, started)

    def _finish(self, outcome: JobOutcome, started: float) -> JobOutcome:
        duration = max(0, int((self._clock() - started) * 1000))
        final = dataclasses.replace(outcome, duration_ms=duration)
        log_event(logger, logging.INFO, "job_finished", status=final.status, duration_ms=duration)
        return final

    async def _acquire(self) -> _Worker | None:
        loop = self._require_loop()
        deadline = self._clock() + self._config.start_timeout + self._config.job_timeout
        while self._accepting:
            for worker in self._workers.values():
                if worker.state is SlotState.READY:
                    worker.state = SlotState.BUSY
                    return worker
            remaining = deadline - self._clock()
            if remaining <= 0:
                return None
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.append(waiter)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(waiter, timeout=remaining)
        return None

    def _wake_all(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)

    # ---------------------------------------------------------------- spawning

    def _spawn(self, slot: int) -> None:
        self._generation += 1
        worker_id = f"w{slot}-{self._generation}"
        scratch = self._storage.create_worker_scratch_dir(worker_id)
        cfg: dict[str, object] = {
            "worker_id": worker_id,
            "expected_parent_pid": os.getpid(),
            "scratch_dir": str(scratch),
            "jobs_dir": str(self._storage.jobs_dir),
            "pipeline": self._config.pipeline,
            "pipeline_options": dict(self._config.pipeline_options),
            "max_pixels": self._config.max_pixels,
            "min_side": self._config.min_side,
            "helper_allowlist": dict(self._config.helper_allowlist),
            "test_pre_pdeathsig_delay": float(self._config.test_pre_pdeathsig_delay),
        }
        process, conn = spawn_worker_process(cfg)
        if process.pid is None:
            raise WorkerError("worker process did not start")
        worker = _Worker(
            slot=slot,
            worker_id=worker_id,
            process=process,
            conn=conn,
            pid=process.pid,
            scratch=scratch,
            start_deadline=self._clock() + self._config.start_timeout,
        )
        self._workers[slot] = worker
        loop = self._require_loop()
        loop.add_reader(conn.fileno(), self._on_readable, worker)
        worker.reader = True
        log_event(logger, logging.INFO, "worker_spawned", slot=slot)

    # ---------------------------------------------------------------- messages

    def _remove_reader(self, worker: _Worker) -> None:
        if worker.reader and self._loop is not None:
            with contextlib.suppress(Exception):
                self._loop.remove_reader(worker.conn.fileno())
            worker.reader = False

    def _on_readable(self, worker: _Worker) -> None:
        if worker.state not in (SlotState.STARTING, SlotState.READY, SlotState.BUSY):
            self._remove_reader(worker)
            return
        try:
            data = worker.conn.recv_bytes(protocol.MAX_MESSAGE_BYTES)
        except (EOFError, OSError):
            self._remove_reader(worker)
            self._begin_terminate(worker, "crash")
            return
        try:
            msg = protocol.decode_worker_message(data)
        except protocol.ProtocolError:
            self._begin_terminate(worker, "protocol")
            return
        if isinstance(msg, protocol.Ready):
            if worker.state is not SlotState.STARTING or msg.worker_id != worker.worker_id:
                self._begin_terminate(worker, "protocol")
                return
            worker.state = SlotState.READY
            worker.pgid = worker.pid  # the worker called setsid() before READY
            self._start_failures[worker.slot] = 0
            log_event(logger, logging.INFO, "worker_ready", slot=worker.slot)
            self._wake_all()
            return
        job = worker.job
        if worker.state is not SlotState.BUSY or job is None or msg.job_id != job.job_id:
            self._begin_terminate(worker, "protocol")
            return
        if isinstance(msg, protocol.Result):
            image = None
            if msg.prepared_bytes is not None:
                image = _read_prepared(job.job_dir, msg.prepared_bytes)
            thumbnail = None
            if msg.thumb_bytes is not None:
                thumbnail = _read_prepared(
                    job.job_dir, msg.thumb_bytes, protocol.THUMB_NAME, protocol.MAX_THUMB_BYTES
                )
            if (msg.prepared_bytes is not None and image is None) or (
                msg.thumb_bytes is not None and thumbnail is None
            ):
                outcome = JobOutcome("crashed", error_code=ErrorCode.PROTOCOL)
            else:
                outcome = JobOutcome("ok", metadata=msg.metadata, image=image, thumbnail=thumbnail)
        else:
            outcome = JobOutcome("rejected", error_code=msg.code)
        worker.job = None
        self._remove_dir(job.job_dir)
        worker.jobs_done += 1
        if worker.jobs_done >= self._config.max_jobs_per_worker:
            self._begin_terminate(worker, "recycle")
        else:
            worker.state = SlotState.READY
            self._wake_all()
        if not job.future.done():
            job.future.set_result(outcome)

    # ---------------------------------------------------------------- monitoring

    async def _monitor(self) -> None:
        next_rss = self._clock()
        while True:
            now = self._clock()
            check_rss = now >= next_rss
            if check_rss:
                next_rss = now + self._config.rss_check_interval
            for worker in list(self._workers.values()):
                self._check(worker, now, check_rss)
            await asyncio.sleep(self._config.monitor_interval)

    def _check(self, worker: _Worker, now: float, check_rss: bool) -> None:
        if worker.state not in (SlotState.STARTING, SlotState.READY, SlotState.BUSY):
            return
        if not worker.process.is_alive():
            self._begin_terminate(worker, "crash")
        elif worker.state is SlotState.STARTING and now > worker.start_deadline:
            self._begin_terminate(worker, "start_failed")
        elif worker.state is SlotState.BUSY and worker.job and now >= worker.job.deadline:
            self._begin_terminate(worker, "timeout")
        elif (
            check_rss
            and worker.pgid is not None
            and self._inspector.group_rss_bytes(worker.pgid) > self._config.rss_limit_bytes
        ):
            self._begin_terminate(worker, "memory")

    # ---------------------------------------------------------------- termination

    def _begin_terminate(self, worker: _Worker, reason: TerminationReason) -> None:
        if worker.state in (SlotState.TERMINATING, SlotState.STUCK, SlotState.STOPPED):
            return
        if worker.state is SlotState.STARTING and reason == "crash":
            reason = "start_failed"
        worker.state = SlotState.TERMINATING
        worker.term_task = asyncio.create_task(
            self._terminate(worker, reason), name=f"terminate-{worker.worker_id}"
        )

    def _group_of(self, worker: _Worker) -> int | None:
        if worker.pgid is not None:
            return worker.pgid
        st = self._inspector.stat(worker.pid)
        if st is not None and st.pgid == worker.pid:
            worker.pgid = worker.pid
        return worker.pgid

    def _signal(self, worker: _Worker, sig: int) -> None:
        pgid = self._group_of(worker)
        try:
            if pgid is not None:
                kill_group(pgid, sig)
            elif worker.process.is_alive():
                os.kill(worker.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def _is_dead(self, worker: _Worker) -> tuple[bool, str]:
        """(confirmed dead, state of a remaining process). Also reaps the worker."""
        exited = not worker.process.is_alive()
        pgid = self._group_of(worker)
        members = self._inspector.group_members(pgid) if pgid is not None else []
        if exited and not members:
            return True, ""
        state = members[0].state if members else "unknown"
        return False, state if state in _PROC_STATES else "unknown"

    async def _wait_dead(
        self, worker: _Worker, timeout: float, *, resend: bool
    ) -> tuple[bool, str]:
        deadline = self._clock() + timeout
        while True:
            dead, state = self._is_dead(worker)
            if dead or self._clock() >= deadline:
                return dead, state
            if resend:
                self._signal(worker, signal.SIGKILL)  # post-mortem: kill any group remnant
            await asyncio.sleep(0.02)

    async def _terminate(self, worker: _Worker, reason: TerminationReason) -> None:
        cfg = self._config
        log_event(
            logger,
            logging.WARNING if reason not in ("recycle", "shutdown") else logging.INFO,
            "worker_terminating",
            slot=worker.slot,
            reason=reason,
        )
        self._remove_reader(worker)
        if reason == "recycle" or (reason == "shutdown" and worker.job is None):
            with contextlib.suppress(OSError):
                worker.conn.send_bytes(protocol.encode_bot_message(protocol.Stop()))
            dead, _ = await self._wait_dead(worker, cfg.kill_grace, resend=False)
        else:
            dead = False
        if not dead:
            self._signal(worker, signal.SIGTERM)
            dead, _ = await self._wait_dead(worker, cfg.kill_grace, resend=False)
        self._signal(worker, signal.SIGKILL)
        dead, state = await self._wait_dead(worker, cfg.kill_confirm_timeout, resend=True)
        job = worker.job
        status, code = _REASON_TO_STATUS[reason]
        if not dead:
            # Residual D-state limitation: keep the slot and the job dir until confirmed.
            worker.state = SlotState.STUCK
            log_event(logger, logging.ERROR, "worker_stuck", slot=worker.slot, proc_state=state)
            if job is not None and not job.future.done():
                job.future.set_result(JobOutcome(status, error_code=code))
            while not dead:
                if self._shutting_down and reason == "shutdown":
                    return  # leave the dirs; the next start-up recovery handles them
                await asyncio.sleep(cfg.stuck_recheck_interval)
                self._signal(worker, signal.SIGKILL)
                dead, state = self._is_dead(worker)
        worker.conn.close()
        exit_code = worker.process.exitcode
        log_event(
            logger,
            logging.INFO,
            "worker_exited",
            slot=worker.slot,
            exit_code=exit_code if exit_code is not None else -64,
            confirmed=True,
        )
        if job is not None:
            worker.job = None
            self._remove_dir(job.job_dir)
        self._remove_dir(worker.scratch)
        worker.state = SlotState.STOPPED
        replace = not self._shutting_down and reason != "shutdown"
        if reason == "start_failed":
            failures = self._start_failures.get(worker.slot, 0) + 1
            self._start_failures[worker.slot] = failures
            if failures >= MAX_START_FAILURES:
                log_event(logger, logging.ERROR, "worker_slot_disabled", slot=worker.slot)
                replace = False
            else:
                await asyncio.sleep(min(5.0, 0.5 * failures))
        if replace and not self._shutting_down:
            pgid = worker.pgid
            members = len(self._inspector.group_members(pgid)) if pgid is not None else 0
            self.replacements.append((worker.slot, worker.pid, members))
            self._spawn(worker.slot)
        if job is not None and not job.future.done():
            job.future.set_result(JobOutcome(status, error_code=code))

    def _remove_dir(self, path: Path) -> None:
        try:
            self._storage.remove_dir(path)
        except Exception as exc:  # cleanup must never break supervision; sweep is the backstop
            log_event(logger, logging.WARNING, "temp_cleanup_failed", error_type=type(exc).__name__)
