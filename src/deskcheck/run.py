# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Running other programs with a time limit that always holds.

The helpers of the standard library wait without limit in the cases that matter here:
``subprocess.run(timeout=...)`` kills the child and then waits for it, and a child stuck in the
kernel (on a cloud drive whose daemon hangs, for instance) cannot be killed at all. Every
program deskcheck starts therefore goes through :func:`start`, which gives the child its own
session and no inherited streams, reads its output without blocking, kills its whole group at
the deadline, waits a fifth of a second at most, and otherwise leaves it behind.
"""

from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

# Children that outlived their deadline. Keeping a reference stops the interpreter from
# collecting the objects while the processes still run; nothing ever waits for them.
ABANDONED: list[subprocess.Popen] = []
_LIVE: set[subprocess.Popen] = set()
# Mount points where a system call may hang; the folders of the PATH below them are skipped.
UNSAFE_PREFIXES: list[str] = []

OUTPUT_LIMIT = 8 << 20
GRACE = 0.2


@dataclass
class Result:
    argv: list[str]
    returncode: int | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    error: str = ""
    duration: float = 0.0
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    @property
    def errtext(self) -> str:
        return self.stderr.decode("utf-8", "replace")

    def first_line(self) -> str:
        for line in (self.text + "\n" + self.errtext).splitlines():
            if line.strip():
                return line.strip()
        return ""

    def describe(self) -> str:
        """Why the command did not answer, in a few words."""
        if self.error:
            return self.error
        if self.timed_out:
            shown = f"{self.duration:.1f}" if self.duration < 10 else f"{self.duration:.0f}"
            return f"no answer within {shown} s"
        if self.returncode != 0:
            line = self.first_line()
            return f"exit status {self.returncode}" + (f": {line}" if line else "")
        return "ok"


def search_path(env: Mapping[str, str] | None = None) -> list[str]:
    """The folders searched for programs: the PATH, then ~/.local/bin, which systemd user
    units and some desktop sessions leave out."""
    env = os.environ if env is None else env
    folders = [p for p in env.get("PATH", "/usr/local/bin:/usr/bin:/bin").split(":") if p]
    home = env.get("HOME") or os.path.expanduser("~")
    for extra in (os.path.join(home, ".local", "bin"), "/usr/local/sbin", "/usr/sbin", "/sbin"):
        if extra not in folders:
            folders.append(extra)
    return folders


def _under_unsafe(path: str) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in UNSAFE_PREFIXES)


def find_program(name: str, env: Mapping[str, str] | None = None) -> str | None:
    if "/" in name:
        if _under_unsafe(os.path.abspath(name)):
            return None
        return name if os.path.isfile(name) and os.access(name, os.X_OK) else None
    for folder in search_path(env):
        if _under_unsafe(folder):
            continue
        candidate = os.path.join(folder, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


@dataclass
class Running:
    """A program started by :func:`start` whose result is collected later."""

    argv: list[str]
    proc: subprocess.Popen | None
    deadline: float
    started: float
    input: bytes | None = None
    error: str = ""
    _result: Result | None = field(default=None, repr=False)

    def result(self) -> Result:
        if self._result is None:
            self._result = _collect(self)
        return self._result


def start(argv: Sequence[str], *, timeout: float, input: bytes | None = None,
          env: Mapping[str, str] | None = None, cwd: str = "/",
          extra_env: Mapping[str, str] | None = None) -> Running:
    """Start a program now; :meth:`Running.result` collects what it printed."""
    argv = [str(a) if not isinstance(a, bytes) else os.fsdecode(a) for a in argv]
    now = time.monotonic()
    program = find_program(argv[0], env) if argv else None
    if not program:
        return Running(argv=argv, proc=None, deadline=now, started=now,
                       error=f"{argv[0] if argv else 'command'}: not found")
    child_env = dict(os.environ if env is None else env)
    child_env["PATH"] = ":".join(search_path(child_env))
    if extra_env:
        child_env.update(extra_env)
    try:
        proc = subprocess.Popen(
            argv,
            executable=program,
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=child_env,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as err:
        return Running(argv=argv, proc=None, deadline=now, started=now, error=f"{argv[0]}: {err.strerror}")
    _LIVE.add(proc)
    return Running(argv=argv, proc=proc, deadline=now + timeout, started=now, input=input)


def run(argv: Sequence[str], *, timeout: float, input: bytes | None = None,
        env: Mapping[str, str] | None = None, cwd: str = "/",
        extra_env: Mapping[str, str] | None = None) -> Result:
    """Run a program to its end or to its deadline, whichever comes first."""
    return start(argv, timeout=timeout, input=input, env=env, cwd=cwd, extra_env=extra_env).result()


def _collect(job: Running) -> Result:
    result = Result(argv=job.argv, error=job.error)
    proc = job.proc
    if proc is None:
        return result
    out: list[bytes] = []
    err: list[bytes] = []
    sizes = {"out": 0, "err": 0}
    sel = selectors.DefaultSelector()
    streams = {}
    for name, stream in (("out", proc.stdout), ("err", proc.stderr)):
        if stream is not None:
            os.set_blocking(stream.fileno(), False)
            sel.register(stream, selectors.EVENT_READ, name)
            streams[name] = stream
    pending = job.input or b""
    if proc.stdin is not None:
        if pending:
            os.set_blocking(proc.stdin.fileno(), False)
            sel.register(proc.stdin, selectors.EVENT_WRITE, "in")
        else:
            with contextlib.suppress(OSError):
                proc.stdin.close()
    try:
        while sel.get_map():
            remaining = job.deadline - time.monotonic()
            if remaining <= 0:
                result.timed_out = True
                break
            for key, _events in sel.select(remaining):
                if key.data == "in":
                    try:
                        sent = os.write(key.fileobj.fileno(), pending[:65536])
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        sent = len(pending)
                    pending = pending[sent:]
                    if not pending:
                        sel.unregister(key.fileobj)
                        with contextlib.suppress(OSError):
                            key.fileobj.close()
                    continue
                try:
                    chunk = os.read(key.fileobj.fileno(), 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if sizes[key.data] < OUTPUT_LIMIT:
                    (out if key.data == "out" else err).append(chunk)
                    sizes[key.data] += len(chunk)
                else:
                    result.truncated = True
        if not result.timed_out:
            remaining = job.deadline - time.monotonic()
            try:
                result.returncode = proc.wait(timeout=max(0.0, remaining))
            except subprocess.TimeoutExpired:
                result.timed_out = True
    finally:
        sel.close()
        if result.timed_out or proc.returncode is None:
            _bury(proc)
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        _LIVE.discard(proc)
    result.stdout = b"".join(out)
    result.stderr = b"".join(err)
    result.duration = time.monotonic() - job.started
    return result


def _bury(proc: subprocess.Popen) -> None:
    """Kill a child's whole group and wait a moment; a child stuck in the kernel is left."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    try:
        proc.wait(timeout=GRACE)
    except subprocess.TimeoutExpired:
        ABANDONED.append(proc)


def kill_all() -> None:
    """Kill every child still running, without waiting for any (used on Ctrl-C)."""
    for proc in list(_LIVE):
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        ABANDONED.append(proc)
    _LIVE.clear()
