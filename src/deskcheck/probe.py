# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Questions about filesystems, asked in child processes under one deadline.

A call such as ``statvfs`` on the mount of a cloud drive whose program hangs never returns, and
the process that made it cannot even be killed until the kernel lets go. deskcheck therefore
never asks such a question itself: each mount that may hang gets a small child process of its
own (all local disks share one), every child starts at once, and the answers are read as they
come until a common deadline. A child still alive at the deadline is killed; one that survives
the kill is stuck in the kernel, and it is written down with its start time so that later runs
send no new probe to that mount while it lives. There is thus never more than one stuck child
per mount.
"""

from __future__ import annotations

import contextlib
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

from deskcheck.run import ABANDONED, GRACE
from deskcheck.state import State

PROBE_SRC = r"""
import json, os, sys
op = sys.argv[1]
for i, p in enumerate(sys.argv[2:]):
    p = os.fsencode(p)
    r = {"i": i}
    try:
        if op == "statvfs":
            s = os.statvfs(p)
            r.update(frsize=s.f_frsize, blocks=s.f_blocks, bfree=s.f_bfree, bavail=s.f_bavail,
                     files=s.f_files, ffree=s.f_ffree, flag=s.f_flag)
        elif op == "stat":
            s = os.stat(p)
            r.update(mode=s.st_mode, size=s.st_size, mtime=s.st_mtime, dev=s.st_dev,
                     ino=s.st_ino, blocks=s.st_blocks, nlink=s.st_nlink)
        elif op == "newest":
            import glob, stat
            names = glob.glob(p) if any(c in p for c in b"*?[") else [p]
            best = None
            last_errno = None
            for name in names:
                try:
                    s = os.stat(name)
                except OSError as e:
                    last_errno = e.errno
                    continue
                if stat.S_ISDIR(s.st_mode):
                    try:
                        with os.scandir(name) as entries:
                            for entry in entries:
                                try:
                                    t = entry.stat(follow_symlinks=False).st_mtime
                                except OSError:
                                    continue
                                if best is None or t > best[0]:
                                    best = (t, os.fsdecode(entry.path))
                    except OSError as e:
                        last_errno = e.errno
                        continue
                elif best is None or s.st_mtime > best[0]:
                    best = (s.st_mtime, os.fsdecode(name))
            if best is None and last_errno is not None and not any(c in p for c in b"*?["):
                r["errno"] = last_errno
            else:
                r.update(matches=len(names), mtime=best[0] if best else None,
                         path=best[1] if best else None)
        else:
            r["errno"] = 22
    except OSError as e:
        r["errno"] = e.errno
    sys.stdout.write(json.dumps(r) + "\n")
    sys.stdout.flush()
"""

STUCK_FILE = "stuck.json"


@dataclass
class Job:
    """One child and the paths it was asked about."""

    tag: str
    op: str
    paths: list[bytes]
    answers: list[dict | None] = field(default_factory=list)
    stuck_since: float | None = None
    started: float = 0.0
    finished: float | None = None
    error: str = ""
    proc: subprocess.Popen | None = field(default=None, repr=False)
    buffer: bytes = b""

    def __post_init__(self) -> None:
        self.answers = [None] * len(self.paths)

    @property
    def complete(self) -> bool:
        return all(answer is not None for answer in self.answers)

    def answer(self, index: int = 0) -> dict | None:
        return self.answers[index] if 0 <= index < len(self.answers) else None


def process_start(pid: int, proc_root: str = "/proc") -> int | None:
    """The start time of a process in clock ticks since boot, read from /proc/PID/stat only
    (never /proc/PID/cmdline, which can block behind a process stuck on a mount)."""
    try:
        with open(f"{proc_root}/{pid}/stat", "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    try:
        fields = data[data.rindex(b")") + 2:].split()
        return int(fields[19])
    except (ValueError, IndexError):
        return None


class Prober:
    """Asks the questions; tests replace :meth:`spawn` to imitate a mount that never answers."""

    def __init__(self, state: State | None, timeout: float = 3.0, proc_root: str = "/proc"):
        self.state = state
        self.timeout = timeout
        self.proc_root = proc_root

    def spawn(self, job: Job) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", PROBE_SRC, job.op, *job.paths],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"LC_ALL": "C.UTF-8"},
            start_new_session=True,
            close_fds=True,
        )

    def _stuck_record(self) -> dict:
        if self.state is None:
            return {}
        record = self.state.read_json(STUCK_FILE, {})
        return record if isinstance(record, dict) else {}

    def run(self, jobs: list[Job]) -> list[Job]:
        """Ask every job's question at once and wait for the answers until the deadline."""
        record = self._stuck_record()
        alive: dict[str, dict] = {}
        for tag, entry in record.items():
            try:
                pid, start = int(entry["pid"]), int(entry["start"])
            except (KeyError, TypeError, ValueError):
                continue
            if process_start(pid, self.proc_root) == start:
                alive[tag] = entry
        sel = selectors.DefaultSelector()
        now = time.monotonic()
        deadline = now + self.timeout
        for job in jobs:
            job.started = now
            if job.tag in alive:
                try:
                    since_val = float(alive[job.tag].get("since"))
                except (TypeError, ValueError):
                    since_val = time.time()
                job.stuck_since = since_val
                continue
            if not job.paths:
                job.finished = now
                continue
            try:
                job.proc = self.spawn(job)
            except OSError as err:
                job.error = err.strerror or str(err)
                job.finished = now
                continue
            stream = job.proc.stdout
            if stream is None:
                continue
            os.set_blocking(stream.fileno(), False)
            sel.register(stream, selectors.EVENT_READ, job)
        try:
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                for key, _events in sel.select(remaining):
                    job = key.data
                    try:
                        chunk = os.read(key.fileobj.fileno(), 65536)
                    except BlockingIOError:
                        continue
                    except OSError:
                        chunk = b""
                    if not chunk:
                        sel.unregister(key.fileobj)
                        if job.buffer.strip():
                            self._take(job, job.buffer)
                            job.buffer = b""
                        job.finished = time.monotonic()
                        continue
                    job.buffer += chunk
                    *lines, job.buffer = job.buffer.split(b"\n")
                    for line in lines:
                        self._take(job, line)
        finally:
            sel.close()
        changed = False
        late: list[Job] = []
        for job in jobs:
            proc = job.proc
            if proc is None:
                continue
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()
            if job.finished is not None and job.complete:
                if proc.poll() is not None:
                    continue
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.05)
                if proc.poll() is not None:
                    continue
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            late.append(job)
        grace_end = time.monotonic() + GRACE
        for job in late:
            proc = job.proc
            try:
                proc.wait(timeout=max(0.0, grace_end - time.monotonic()))
            except subprocess.TimeoutExpired:
                ABANDONED.append(proc)
                if not job.complete:
                    start = process_start(proc.pid, self.proc_root)
                    if start is not None:
                        elapsed = max(0.0, time.monotonic() - job.started)
                        job.stuck_since = time.time() - elapsed
                        record[job.tag] = {"pid": proc.pid, "start": start, "since": job.stuck_since}
                        changed = True
        for tag in list(record):
            if tag not in alive and not any(j.tag == tag and j.stuck_since for j in jobs):
                del record[tag]
                changed = True
        if changed and self.state is not None:
            self.state.write_json(STUCK_FILE, record)
        return jobs

    @staticmethod
    def _take(job: Job, line: bytes) -> None:
        try:
            answer = json.loads(line)
            index = int(answer.get("i", -1))
        except (ValueError, AttributeError, TypeError):
            return
        if 0 <= index < len(job.answers):
            job.answers[index] = answer
