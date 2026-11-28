# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""One replaceable view of the machine.

Every check reads the system through a :class:`Host`: the files under /proc, /sys, /etc and
/run, the home folder, the environment, the clock and the programs it runs. The tests build a
Host over a folder of sample files and a fake runner, so that every check can be exercised
without the machine it describes.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from deskcheck import run as runmod


@dataclass
class Host:
    root: str = "/"
    home: str = field(default_factory=lambda: os.path.expanduser("~"))
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    uid: int = field(default_factory=os.getuid)
    clock: Callable[[], float] = time.time
    starter: Callable[..., runmod.Running] = runmod.start
    boot_time: float | None = None

    def path(self, *parts: str) -> str:
        """A system path such as ``path("proc", "meminfo")``, under the root of this view."""
        return os.path.join(self.root, *[p.lstrip("/") for p in parts])

    def read_text(self, *parts: str, default: str | None = None, limit: int = 1 << 20) -> str | None:
        try:
            with open(self.path(*parts), "rb") as handle:
                return handle.read(limit).decode("utf-8", "replace")
        except OSError:
            return default

    def read_bytes(self, *parts: str, default: bytes | None = None, limit: int = 4 << 20) -> bytes | None:
        try:
            with open(self.path(*parts), "rb") as handle:
                return handle.read(limit)
        except OSError:
            return default

    def now(self) -> float:
        return self.clock()

    def start(self, argv: list[str], timeout: float, **kwargs) -> runmod.Running:
        kwargs.setdefault("env", self.env)
        return self.starter(argv, timeout=timeout, **kwargs)

    def run(self, argv: list[str], timeout: float, **kwargs) -> runmod.Result:
        return self.start(argv, timeout, **kwargs).result()

    def program(self, name: str) -> str | None:
        return runmod.find_program(name, self.env)

    def home_file(self, *parts: str) -> str:
        return os.path.join(self.home, *parts)

    def boot(self) -> float:
        """The moment the machine started, from /proc/stat."""
        if self.boot_time is None:
            text = self.read_text("proc", "stat", default="") or ""
            for line in text.splitlines():
                if line.startswith("btime "):
                    try:
                        self.boot_time = float(line.split()[1])
                    except (IndexError, ValueError):
                        pass
                    break
            if self.boot_time is None:
                uptime = (self.read_text("proc", "uptime", default="") or "0").split()
                try:
                    self.boot_time = self.now() - float(uptime[0])
                except (IndexError, ValueError):
                    self.boot_time = 0.0
        return self.boot_time

    def ticks(self) -> int:
        try:
            return os.sysconf("SC_CLK_TCK")
        except (ValueError, OSError):
            return 100
