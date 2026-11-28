# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""Shared helpers of the tests: a machine built from sample files and a fake runner."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from deskcheck import config  # noqa: E402
from deskcheck.host import Host  # noqa: E402
from deskcheck.run import Result  # noqa: E402
from deskcheck.state import State  # noqa: E402

DATA = Path(__file__).parent / "data"


class FakeRunning:
    def __init__(self, result: Result):
        self._result = result

    def result(self) -> Result:
        return self._result


class FakeRunner:
    """Answers commands from a table of argument prefixes; anything else is 'not found'."""

    def __init__(self, table=None):
        self.table = dict(table or {})
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        for prefix, answer in self.table.items():
            if tuple(argv[: len(prefix)]) == tuple(prefix):
                result = answer(argv, kwargs) if callable(answer) else answer
                return FakeRunning(result)
        return FakeRunning(Result(argv=argv, error=f"{argv[0]}: not found"))


def ok(stdout: str | bytes = b"", stderr: str | bytes = b"", code: int = 0) -> Result:
    out = stdout.encode() if isinstance(stdout, str) else stdout
    err = stderr.encode() if isinstance(stderr, str) else stderr
    return Result(argv=[], returncode=code, stdout=out, stderr=err)


def mount_line(number: int, device: str, point: str, fstype: str, source: str, options: str = "rw") -> str:
    escaped = point.replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011").replace("\n", "\\012")
    return f"{number} 1 {device} / {escaped} {options},relatime shared:{number} - {fstype} {source} rw"


@pytest.fixture
def machine(tmp_path):
    """A machine made of sample files: root, home, and a writer for the files of /proc and /sys."""
    root = tmp_path / "root"
    home = tmp_path / "home"
    for folder in ("proc/self", "sys/class/dmi/id", "sys/class/hwmon", "sys/class/power_supply", "etc", "run",
                   "dev/disk/by-uuid"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    home.mkdir()
    runner = FakeRunner()

    class Machine:
        def __init__(self):
            self.root = root
            self.home = home
            self.runner = runner
            self.clock = [1_795_786_194.0]
            self.env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "XDG_STATE_HOME": str(tmp_path / "state"),
                        "XDG_CONFIG_HOME": str(tmp_path / "config")}

        def write(self, relative: str, content: str | bytes) -> Path:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content)
            return path

        def mounts(self, *lines: str) -> None:
            base = [mount_line(1, "259:2", "/", "ext4", "/dev/nvme0n1p2")]
            self.write("proc/self/mountinfo", "\n".join(base + list(lines)) + "\n")

        def host(self) -> Host:
            return Host(root=str(root), home=str(home), env=self.env, uid=os.getuid(),
                        clock=lambda: self.clock[0], starter=runner)

        def state(self) -> State:
            state = State(tmp_path / "state" / "deskcheck")
            state.ensure()
            return state

        def config(self, text: str = "", label: str | None = None) -> config.Config:
            path = tmp_path / "config.toml"
            path.write_text(text)
            return config.load(self.env, str(home), label, explicit=str(path))

    return Machine()
