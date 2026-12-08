"""The only way to run helper subprocesses (ARCHITECTURE §11.3).

Rules (verified by a source-scan test):

* No other module in the package starts a subprocess.
* Helpers inherit the worker's process group: this module never uses
  ``start_new_session``, ``process_group``, ``preexec_fn``, ``setsid`` or a shell.
* Only allow-listed executables (absolute paths) run. The allow-list is configured
  per worker by the supervisor. **It is empty in Phase 2**: no production helper
  exists yet (Tesseract would be the first, in Phase 3). Tests allow-list stubs.
* Every call has a timeout shorter than the job deadline; on expiry the helper is
  killed.
* Each helper is started through a minimal exec launcher (L2): an isolated
  interpreter (``-I -S``, no third-party imports) that installs
  ``PR_SET_PDEATHSIG=SIGKILL``, verifies its parent is still the worker that
  started it, and only then ``execv``s the helper. The parent-death setting survives
  ``execve``, so when the worker dies for any reason, the helper is killed.
* Helpers are launched from the worker's main thread only.
"""

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

# Exit codes of the launcher itself (asserted by tests).
LAUNCHER_PDEATHSIG_FAILED: Final[int] = 70
LAUNCHER_ORPHANED: Final[int] = 71
LAUNCHER_EXEC_FAILED: Final[int] = 72

# argv: [expected_parent_pid, test_delay_seconds, executable, *args]
LAUNCHER_CODE: Final[str] = (
    "import ctypes,os,signal,sys,time\n"
    "d=float(sys.argv[2])\n"
    "if d>0: time.sleep(d)\n"
    "try:\n"
    " r=ctypes.CDLL(None,use_errno=True).prctl(1,int(signal.SIGKILL),0,0,0)\n"
    "except BaseException:\n"
    " r=-1\n"
    "if r!=0: os._exit(70)\n"
    "if os.getppid()!=int(sys.argv[1]): os._exit(71)\n"
    "try:\n"
    " os.execv(sys.argv[3],sys.argv[3:])\n"
    "except BaseException:\n"
    " os._exit(72)\n"
)

_MAX_OUTPUT_BYTES: Final[int] = 1024 * 1024

_allowlist: dict[str, str] = {}
_cwd: Path | None = None


class HelperError(Exception):
    """A helper could not be run. Fixed messages only."""


@dataclass(frozen=True, slots=True)
class HelperResult:
    returncode: int
    stdout: bytes
    timed_out: bool


def configure(*, allowlist: dict[str, str], cwd: Path) -> None:
    """Set the allow-list (name -> absolute executable path) for this worker."""
    for path in allowlist.values():
        if not os.path.isabs(path):
            raise HelperError("helper executables must be absolute paths")
    _allowlist.clear()
    _allowlist.update(allowlist)
    global _cwd
    _cwd = cwd


def _launcher_argv(executable: str, args: list[str], test_delay: float) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-S",
        "-c",
        LAUNCHER_CODE,
        str(os.getpid()),
        repr(float(test_delay)),
        executable,
        *args,
    ]


def _start(
    name: str, args: list[str], *, test_launcher_delay: float = 0.0
) -> subprocess.Popen[bytes]:
    executable = _allowlist.get(name)
    if executable is None:
        raise HelperError("helper is not allow-listed")
    return subprocess.Popen(  # noqa: S603 - fixed argv, allow-listed absolute executable, no shell
        _launcher_argv(executable, args, test_launcher_delay),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        cwd=_cwd,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "TMPDIR": str(_cwd or "/nonexistent")},
    )


def run_helper(name: str, args: list[str], *, timeout: float) -> HelperResult:
    """Run allow-listed helper `name` with `args`; kill it if it exceeds `timeout` seconds."""
    if not timeout > 0:
        raise HelperError("helper timeout must be positive")
    proc = _start(name, args)
    try:
        stdout, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return HelperResult(returncode=proc.returncode, stdout=b"", timed_out=True)
    return HelperResult(
        returncode=proc.returncode, stdout=stdout[:_MAX_OUTPUT_BYTES], timed_out=False
    )


def start_helper_for_test(
    name: str, args: list[str], *, test_launcher_delay: float = 0.0
) -> subprocess.Popen[bytes]:
    """Test hook: start a helper without waiting (containment tests only)."""
    return _start(name, args, test_launcher_delay=test_launcher_delay)
