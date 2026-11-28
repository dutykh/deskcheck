# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The checks and what they share.

Every check is a function taking a :class:`Context` and returning a :class:`Section`. The
context holds the settings, the view of the machine, the mounts with the answers of their
probes, the processes of the user, the disk history and the previous report, which gives the
thresholds their hysteresis: a value that crossed a threshold keeps its level until it falls a
margin below it, so that a value hovering at a threshold does not come and go.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from deskcheck import fmt
from deskcheck.config import Config
from deskcheck.history import History
from deskcheck.host import Host
from deskcheck.model import Level, Section
from deskcheck.mounts import Mount, MountTable, dedupe
from deskcheck.probe import Job, Prober
from deskcheck.procs import ProcTable
from deskcheck.run import Result
from deskcheck.state import State

PREVIOUS = "last-report.json"


@dataclass
class Context:
    host: Host
    cfg: Config
    state: State
    mounts: MountTable
    procs: ProcTable
    history: History
    previous: dict[str, dict] = field(default_factory=dict)
    now: float = 0.0
    debug: bool = False
    jobs: dict[bytes, tuple[Job, int]] = field(default_factory=dict)
    shared: dict[str, Any] = field(default_factory=dict)

    def display(self, path: str | bytes) -> str:
        return fmt.home_path(path, self.host.home)

    def prev(self, key: str) -> Level | None:
        entry = self.previous.get(key)
        if not entry:
            return None
        try:
            return Level(int(entry.get("level", 0)))
        except (ValueError, TypeError):
            return None

    def graded(self, key: str, value: float, notice: float | None, warning: float | None,
               critical: float | None, margin: float = 0.0) -> Level:
        """The level of a value where higher is worse, with hysteresis against the last run."""
        steps = [(notice, Level.NOTICE), (warning, Level.WARNING), (critical, Level.CRITICAL)]
        level = Level.OK
        for threshold, step in steps:
            if threshold is not None and value >= threshold:
                level = step
        previous = self.prev(key)
        if previous is not None and previous > level and margin > 0:
            limit = dict((step, threshold) for threshold, step in steps).get(previous)
            if limit is not None and value >= limit - margin:
                level = previous
        return level

    def graded_low(self, key: str, value: float, notice: float | None, warning: float | None,
                   critical: float | None = None, margin: float = 0.0) -> Level:
        """The level of a value where lower is worse (the health of a battery)."""
        return self.graded(key, -value, None if notice is None else -notice,
                           None if warning is None else -warning,
                           None if critical is None else -critical, margin)

    def run(self, argv: list[str], timeout: float | None = None, **kwargs) -> Result:
        return self.host.run(argv, timeout or self.cfg["general"]["command_timeout"], **kwargs)

    def statvfs(self, mount: Mount) -> tuple[dict | None, str]:
        """The answer of the probe of a mount and how it went: ok, stuck, silent or an error."""
        found = self.jobs.get(mount.point)
        if found is None:
            return None, "unprobed"
        job, index = found
        if job.stuck_since is not None:
            return None, "stuck"
        if job.error:
            return None, "error"
        answer = job.answer(index)
        if answer is None:
            return None, "silent"
        if "errno" in answer:
            return answer, f"errno:{answer['errno']}"
        return answer, "ok"


def probe_mounts(ctx: Context, prober: Prober) -> None:
    """Ask every mount worth measuring for its size, all at once, under one deadline."""
    local: list[Mount] = []
    alone: list[Mount] = []
    for mount in dedupe(ctx.mounts.visible()):
        if mount.klass in ("pseudo", "appimage"):
            continue
        if mount.klass in ("local", "memory") and not mount.may_hang:
            local.append(mount)
        else:
            alone.append(mount)
    jobs: list[Job] = []
    if local:
        local.sort(key=lambda m: (m.point != b"/", m.point))
        job = Job(tag="local disks", op="statvfs", paths=[m.point for m in local])
        jobs.append(job)
        for index, mount in enumerate(local):
            ctx.jobs[mount.point] = (job, index)
    for mount in alone:
        job = Job(tag=mount.path, op="statvfs", paths=[mount.point])
        jobs.append(job)
        ctx.jobs[mount.point] = (job, 0)
    prober.run(jobs)


def guarded(ident: str, title: str, function: Callable[[Context], Section], ctx: Context) -> Section:
    """Run one check; a check that breaks becomes a notice instead of stopping the report."""
    try:
        return function(ctx)
    except Exception as err:  # a fault in one check must not hide the others
        section = Section(ident, title)
        detail = f"{type(err).__name__}: {err}"
        section.add(f"deskcheck.error:{ident}", Level.NOTICE,
                    f"The check of {title.lower()} failed ({detail}).",
                    hint="Run deskcheck --debug for the details, and report it if it persists.")
        if ctx.debug:
            section.notes.append(traceback.format_exc())
        return section


def all_checks() -> list[tuple[str, str, Callable[[Context], Section]]]:
    from deskcheck.checks import backups, cloud, disks, drives, hardware, space, system

    return [
        ("disks", "Disks", disks.check),
        ("drives", "Drives", drives.check),
        ("sensors", "Sensors", hardware.sensors),
        ("clouds", "Cloud services", cloud.check),
        ("space", "Space to free", space.check),
        ("folders", "Folders", space.folders),
        ("system", "System", system.check),
        ("battery", "Battery", hardware.battery),
        ("backups", "Backups", backups.check),
    ]
