# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The folder where deskcheck keeps what it must remember between runs.

It holds the disk history, the last folder survey, the memory of alerts, the previous report
(for the hysteresis of the thresholds) and the record of probes stuck on a mount. Files are
replaced atomically, and a damaged file is set aside and started afresh rather than stopping
the report.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any


def default_dir(env: Mapping[str, str], home: str) -> Path:
    base = env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    return Path(base) / "deskcheck"


class State:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.writable = False
        self.problem = ""

    def ensure(self) -> bool:
        tmp = None
        try:
            self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path, prefix=".writable.")
            os.close(fd)
            os.unlink(tmp)
            tmp = None
            self.writable = True
        except OSError as err:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            self.writable = False
            self.problem = f"{self.path}: {err.strerror or err}"
        return self.writable

    def file(self, name: str) -> Path:
        return self.path / name

    def read_json(self, name: str, default: Any) -> Any:
        path = self.file(name)
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            self._set_aside(path)
            return default

    def write_json(self, name: str, data: Any) -> bool:
        return self.write_bytes(name, (json.dumps(data, indent=1, sort_keys=True) + "\n").encode())

    def write_bytes(self, name: str, data: bytes) -> bool:
        if not self.writable:
            return False
        path = self.file(name)
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=self.path, prefix=f".{name}.")
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            return True
        except OSError:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            return False

    def append_lines(self, name: str, lines: list[str]) -> bool:
        if not self.writable or not lines:
            return False
        try:
            with open(self.file(name), "a", encoding="utf-8") as handle:
                handle.write("".join(line.rstrip("\n") + "\n" for line in lines))
            return True
        except OSError:
            return False

    def read_lines(self, name: str) -> list[str]:
        try:
            with open(self.file(name), encoding="utf-8", errors="replace") as handle:
                return handle.read().splitlines()
        except OSError:
            return []

    @contextlib.contextmanager
    def lock(self, name: str, wait: float = 10.0) -> Iterator[bool]:
        """Hold an exclusive lock on a file of the folder; yields False when it was not got."""
        if not self.writable:
            yield False
            return
        try:
            handle = open(self.file(name), "a")  # noqa: SIM115 (held across the yield below)
        except OSError:
            yield False
            return
        got = False
        with handle:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    got = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
            try:
                yield got
            finally:
                if got:
                    with contextlib.suppress(OSError):
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _set_aside(self, path: Path) -> None:
        if not self.writable:
            return
        with contextlib.suppress(OSError):
            os.replace(path, path.with_name(f"{path.name}.damaged-{int(time.time())}"))
