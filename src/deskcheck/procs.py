# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""One pass over the processes of the user.

It gathers what several checks need: the names of the running programs (is the sync client
up?), the file watches and watch instances each one holds and on which device (the limits of
the kernel are counted per user, and a desktop search indexer may hold tens of thousands of
watches on a cloud drive), and the deleted files that programs still hold open on the local
disks. Only /proc/PID/comm, stat, fd and fdinfo are read: /proc/PID/cmdline can block behind a
process stuck on a mount, and a deleted file is measured only when its mount is a local disk.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from deskcheck.mounts import MountTable


@dataclass
class Proc:
    pid: int
    comm: str
    start_ticks: int
    state: str
    instances: int = 0
    watches: int = 0
    watch_devs: dict[int, int] = field(default_factory=dict)


@dataclass
class OpenDeleted:
    pid: int
    comm: str
    path: str
    size: int
    dev: int
    ino: int


@dataclass
class ProcTable:
    procs: list[Proc] = field(default_factory=list)
    deleted: list[OpenDeleted] = field(default_factory=list)

    def named(self, *names: str) -> list[Proc]:
        """Processes whose name is one of ``names`` (the kernel keeps 15 characters of a name)."""
        wanted = {n[:15] for n in names}
        return [p for p in self.procs if p.comm in wanted]

    @property
    def instances(self) -> int:
        return sum(p.instances for p in self.procs)

    @property
    def watches(self) -> int:
        return sum(p.watches for p in self.procs)

    def watches_on(self, kernel_dev: int) -> int:
        return sum(p.watch_devs.get(kernel_dev, 0) for p in self.procs)

    @classmethod
    def read(cls, host, mounts: MountTable | None, uid: int | None = None) -> ProcTable:
        uid = host.uid if uid is None else uid
        table = cls()
        proc_root = host.path("proc")
        by_id = {m.mount_id: m for m in mounts.mounts} if mounts else {}
        try:
            pids = [int(name) for name in os.listdir(proc_root) if name.isdigit()]
        except OSError:
            return table
        seen_files: set[tuple[int, int]] = set()
        for pid in sorted(pids):
            base = os.path.join(proc_root, str(pid))
            try:
                if os.stat(base).st_uid != uid:
                    continue
                with open(os.path.join(base, "comm"), "rb") as handle:
                    comm = handle.read().decode("utf-8", "replace").strip()
                with open(os.path.join(base, "stat"), "rb") as handle:
                    raw = handle.read()
            except OSError:
                continue
            try:
                rest = raw[raw.rindex(b")") + 2:].split()
                state, start = rest[0].decode(), int(rest[19])
            except (ValueError, IndexError):
                state, start = "?", 0
            proc = Proc(pid=pid, comm=comm, start_ticks=start, state=state)
            table.procs.append(proc)
            fd_dir = os.path.join(base, "fd")
            try:
                fds = os.listdir(fd_dir)
            except OSError:
                continue
            for fd in fds:
                try:
                    target = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if target == "anon_inode:inotify":
                    proc.instances += 1
                    try:
                        with open(os.path.join(base, "fdinfo", fd), "rb") as handle:
                            info = handle.read().decode("ascii", "replace")
                    except OSError:
                        continue
                    for line in info.splitlines():
                        if not line.startswith("inotify wd:"):
                            continue
                        proc.watches += 1
                        for part in line.split():
                            if part.startswith("sdev:"):
                                try:
                                    dev = int(part[5:], 16)
                                except ValueError:
                                    break
                                proc.watch_devs[dev] = proc.watch_devs.get(dev, 0) + 1
                                break
                elif target.endswith(" (deleted)") and target.startswith("/") and not target.startswith("/memfd:"):
                    found = _deleted(base, fd, target, by_id, mounts, proc, seen_files)
                    if found is not None:
                        table.deleted.append(found)
        return table


def _deleted(base, fd, target, by_id, mounts, proc, seen) -> OpenDeleted | None:
    try:
        with open(os.path.join(base, "fdinfo", fd), "rb") as handle:
            info = handle.read().decode("ascii", "replace")
    except OSError:
        return None
    mount = None
    for line in info.splitlines():
        if line.startswith("mnt_id:"):
            try:
                mount = by_id.get(int(line.split()[1]))
            except (IndexError, ValueError):
                mount = None
            break
    if mount is None or mount.klass != "local" or mount.may_hang:
        return None
    try:
        st = os.stat(os.path.join(base, "fd", fd))
    except OSError:
        return None
    if (st.st_dev, st.st_ino) in seen:
        return None
    seen.add((st.st_dev, st.st_ino))
    return OpenDeleted(pid=proc.pid, comm=proc.comm, path=target[: -len(" (deleted)")],
                       size=st.st_blocks * 512, dev=st.st_dev, ino=st.st_ino)
