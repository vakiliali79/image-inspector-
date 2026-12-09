"""Worker process entry point (ARCHITECTURE §11.2).

This module is imported in the freshly spawned worker *before* the parent-death signal
is installed, so its top level imports only the standard-library modules the
race-safe start-up sequence needs. Everything else is imported after step 3.

Start-up sequence, executed first in :func:`worker_entry`:

1. ``prctl(PR_SET_PDEATHSIG, SIGKILL)``;
2. immediately check ``os.getppid() == expected_parent_pid``; if not, the parent died
   before step 1 took effect and no signal will ever come, so ``os._exit`` at once;
3. ``os.setsid()``: the worker leads a new session and process group (PGID = PID),
   which helper subprocesses inherit;
4. write the PGID record (PGID, start time, executable) for the startup recovery sweep;
5. limit native thread pools and point ``TMPDIR`` at the worker's scratch dir;
6. load the pipeline (the "models"): import its module and, if it defines
   ``load(options)``, call it with the supervisor's ``pipeline_options`` (Phase 3: the
   OCR engine and models are loaded here); then send ``READY``. A failing ``load``
   exits with ``EXIT_STARTUP_FAILED`` before ``READY``.

The worker never lets an exception escape: Python's default handling would print a
traceback, which can contain data, to stderr. It exits with a fixed code instead.
"""

import ctypes
import os
import signal
import time

# Exit codes (also asserted by tests).
EXIT_OK = 0
EXIT_PDEATHSIG_FAILED = 70
EXIT_ORPHANED = 75
EXIT_STARTUP_FAILED = 76
EXIT_INTERNAL = 77

_PR_SET_PDEATHSIG = 1


def worker_entry(conn: object, cfg: dict[str, object]) -> None:
    """Target of the spawned worker process. Never returns normally; always ``os._exit``."""
    # --- steps 1 and 2: race-safe parent-death signal ------------------------------
    delay = cfg.get("test_pre_pdeathsig_delay", 0.0)
    if isinstance(delay, float) and delay > 0:
        time.sleep(delay)  # test hook only: widens the race window deliberately
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
            os._exit(EXIT_PDEATHSIG_FAILED)
    except BaseException:
        os._exit(EXIT_PDEATHSIG_FAILED)
    if os.getppid() != cfg["expected_parent_pid"]:
        os._exit(EXIT_ORPHANED)
    # --- step 3 onwards ------------------------------------------------------------
    try:
        os.setsid()
        code = _run(conn, cfg)
    except BaseException:
        os._exit(EXIT_INTERNAL)
    os._exit(code)


def _run(conn: object, cfg: dict[str, object]) -> int:
    import importlib
    import json
    from multiprocessing.connection import Connection
    from pathlib import Path

    from image_inspector.errors import ErrorCode
    from image_inspector.workers import helpers, protocol
    from image_inspector.workers.procutil import own_start_time, read_exe

    if not isinstance(conn, Connection):
        return EXIT_STARTUP_FAILED
    worker_id = str(cfg["worker_id"])
    scratch = Path(str(cfg["scratch_dir"]))
    # Step 4: PGID record for the startup recovery sweep (written atomically).
    record = {
        "pgid": os.getpgid(0),
        "pid": os.getpid(),
        "start_time": own_start_time(),
        "exe": read_exe(os.getpid()),
    }
    tmp = scratch / "pgid.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        json.dump(record, handle)
    os.replace(tmp, scratch / "pgid")
    # Step 5: bounded native threads, private TMPDIR.
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"
    os.environ["TMPDIR"] = str(scratch)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    helpers.configure(
        allowlist={str(k): str(v) for k, v in dict(cfg.get("helper_allowlist", {})).items()},  # type: ignore[call-overload]
        cwd=scratch,
    )
    # Step 6: load the pipeline ("models"), then report READY.
    module_name, _, func_name = str(cfg["pipeline"]).partition(":")
    module = importlib.import_module(module_name)
    pipeline = getattr(module, func_name)
    load = getattr(module, "load", None)
    if load is not None:
        options = cfg.get("pipeline_options", {})
        try:
            load(dict(options) if isinstance(options, dict) else {})
        except Exception:
            return EXIT_STARTUP_FAILED
    limits = {"max_pixels": int(cfg["max_pixels"]), "min_side": int(cfg["min_side"])}  # type: ignore[call-overload]
    jobs_root = Path(str(cfg["jobs_dir"])).resolve()
    conn.send_bytes(protocol.encode_worker_message(protocol.Ready(worker_id)))

    while True:
        try:
            data = conn.recv_bytes(protocol.MAX_MESSAGE_BYTES)
        except (EOFError, OSError):
            return EXIT_OK  # bot closed the pipe
        msg = protocol.decode_bot_message(data)
        if isinstance(msg, protocol.Stop):
            return EXIT_OK
        job_dir = Path(msg.job_dir).resolve()
        input_path = (job_dir / msg.input_name).resolve()
        if job_dir.parent != jobs_root or input_path.parent != job_dir:
            reply: protocol.WorkerMessage = protocol.Error(msg.job_id, ErrorCode.INTERNAL)
        else:
            reply = pipeline(input_path, msg.job_id, limits)
        try:
            encoded = protocol.encode_worker_message(reply)
        except protocol.ProtocolError:  # e.g. a result over MAX_MESSAGE_BYTES
            encoded = protocol.encode_worker_message(protocol.Error(msg.job_id, ErrorCode.INTERNAL))
        conn.send_bytes(encoded)
