# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The survey of the folders: the largest ones, those that grew, big old files, and the sizes
the report needs (what each clean-up would free, the synchronised folders, their conflicted
copies).

The survey runs ``du`` at the lowest priority (``nice -n 19 ionice -c 3``) with a time limit,
and never lets it reach a mount that may hang: ``du -x`` stays on one filesystem but still
looks at each mount point it meets, and that look alone hangs on a stuck cloud drive. A folder
that holds such a mount point somewhere below is therefore split, its entries handed to du one
by one, and the mount point itself left out. The result is kept in the state folder and reused
for twelve hours; an older one is refreshed in the background after a report, so that the
report never waits for it.
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import subprocess
import sys
import time

from deskcheck import fmt, savings
from deskcheck.mounts import MountTable

SCAN = "scan.json"
LOCK = "scan.lock"
MIN_KIB = 16 * 1024


def default_roots(host, mounts: MountTable) -> list[str]:
    roots = [host.home]
    for mount in mounts.of_class("local"):
        path = mount.path
        if path in ("/", "/tmp", "/var/tmp") or path.startswith(("/boot", "/snap", "/var/snap")) or mount.readonly:
            continue
        if path == host.home or path.startswith(host.home.rstrip("/") + "/"):
            continue
        if mount.may_hang:
            continue
        roots.append(path)
    return roots


def split_roots(root: str, danger: list[bytes], skip: list[str], depth: int) -> tuple[list[tuple[str, int]], list[str]]:
    """The folders handed to du with their depth, and the plain files found while splitting.

    A folder with no dangerous mount point and no skipped folder anywhere below it goes to du
    whole; one that has such a point is listed (a listing reads no mount point) and its entries
    are handled one by one, however deep the point lies. The depth handed to du never goes
    below zero (its total alone).
    """
    root = os.path.normpath(root)
    root_b = os.fsencode(root)
    if root_b in danger or any(root == s or fnmatch.fnmatchcase(root, s) for s in skip):
        return [], []
    blocked = list(danger) + [os.fsencode(os.path.normpath(s)) for s in skip]
    inside = [p for p in blocked if p.startswith(root_b.rstrip(b"/") + b"/")]
    if not inside:
        return [(root, max(0, depth))], []
    folders: list[tuple[str, int]] = []
    files: list[str] = []
    try:
        with os.scandir(root) as entries:
            listed = list(entries)
    except OSError:
        return [], []
    for entry in listed:
        path = entry.path
        if os.fsencode(path) in blocked:
            continue
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            continue
        if is_dir:
            more, extra = split_roots(path, danger, skip, depth - 1)
            folders.extend(more)
            files.extend(extra)
        else:
            files.append(path)
    return folders, files


def run_du(groups: dict[int, list[str]], timeout: float) -> tuple[dict[str, int], str]:
    """Sizes in KiB of every folder down to each group's depth; the status of the run."""
    sizes: dict[str, int] = {}
    status = "complete"
    prefix = []
    if savings.find_program("nice"):
        prefix += ["nice", "-n", "19"]
    if savings.find_program("ionice"):
        prefix += ["ionice", "-c", "3"]
    deadline = time.monotonic() + timeout
    for depth, roots in sorted(groups.items()):
        if not roots:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            return sizes, "partial"
        from deskcheck import run as runmod
        result = runmod.run([*prefix, "du", "-0", "-x", "-k", "-d", str(max(0, depth)), "--", *roots],
                            timeout=remaining)
        for record in result.stdout.split(b"\0"):
            if b"\t" not in record:
                continue
            size, path = record.split(b"\t", 1)
            try:
                sizes[os.fsdecode(path)] = int(size)
            except ValueError:
                continue
        if result.timed_out:
            status = "partial"
        elif result.error:
            return sizes, "failed"
    return sizes, status


def survey(host, cfg, mounts: MountTable, now: float) -> dict:
    scfg = cfg["scan"]
    roots = [fmt.expand_home(r, host.home) for r in (scfg["roots"] or default_roots(host, mounts))]
    skip = [fmt.expand_home(s, host.home) for s in scfg["skip"]]
    groups: dict[int, list[str]] = {}
    loose: list[str] = []
    walked: list[str] = []
    for root in roots:
        danger = mounts.danger_points(root)
        folders, files = split_roots(root, danger, skip, scfg["depth"])
        for folder, depth in folders:
            groups.setdefault(depth, []).append(folder)
            walked.append(folder)
        loose.extend(files)
    started = time.time()
    sizes, status = run_du(groups, scfg["timeout"])
    # A folder that was split gets its total back from its parts: the folders du measured,
    # then the files found directly in it while splitting.
    for root in roots:
        _fill_parents(sizes, root)
    loose_kib: dict[str, int] = {}
    for path in loose:
        try:
            kib = os.lstat(path).st_blocks // 2
        except OSError:
            continue
        loose_kib[os.path.dirname(path)] = loose_kib.get(os.path.dirname(path), 0) + kib
    for folder, kib in loose_kib.items():
        root = next((r for r in roots if folder == r or folder.startswith(r.rstrip("/") + "/")), folder)
        current = folder
        while True:
            sizes[current] = sizes.get(current, 0) + kib
            if current == root or current == "/":
                break
            current = os.path.dirname(current)
    dirs = {path: kib for path, kib in sizes.items() if kib >= MIN_KIB}
    result = {
        "version": 1, "started": started, "finished": time.time(), "status": status, "roots": roots,
        "dirs": dirs,
    }
    keep = [fmt.expand_home(k["path"], host.home) for k in cfg["keep"]]
    result["bigfiles"] = big_files(walked, scfg, now, leave_out=keep + skip + [os.path.join(host.home, ".cache")])
    items = [i for i in savings.safe_items(host, mounts.touchable) + savings.review_items(host, mounts.touchable)
             if not savings.under(i.path, keep)]
    savings.measure(items, budget=120)
    result["savings"] = {i.id: {"bytes": i.size, "complete": i.complete} for i in items}
    result.update(sync_folders(host, cfg, mounts))
    return result


def _fill_parents(sizes: dict[str, int], root: str) -> None:
    """Folders between a split root and the parts du measured get the sum of those parts."""
    root = root.rstrip("/") or "/"
    prefix = "/" if root == "/" else root + "/"
    totals: dict[str, int] = {}
    for path, kib in list(sizes.items()):
        if path != root and not path.startswith(prefix):
            continue
        parent = os.path.dirname(path)
        while (parent == root or parent.startswith(prefix)) and parent not in sizes and len(parent) >= len(root):
            totals[parent] = totals.get(parent, 0) + kib
            if parent == root:
                break
            parent = os.path.dirname(parent)
    for path, kib in totals.items():
        sizes.setdefault(path, kib)


def big_files(folders: list[str], scfg, now: float, leave_out: list[str], limit: int = 8) -> list[dict]:
    """Files above the size of the settings left untouched for long, found by ``find`` in the
    same folders du measured (so never near a mount that may hang)."""
    if not folders:
        return []
    prefix = []
    if savings.find_program("nice"):
        prefix += ["nice", "-n", "19"]
    if savings.find_program("ionice"):
        prefix += ["ionice", "-c", "3"]
    from deskcheck import run as runmod
    argv = [*prefix, "find", *folders, "-xdev", "-type", "f", "-size", f"+{int(scfg['bigfile_mib'])}M",
            "-mtime", f"+{int(scfg['stale_days'])}", "-links", "1", "-printf", r"%b\t%T@\t%p\0"]
    result = runmod.run(argv, timeout=min(300.0, scfg["timeout"] / 2))
    found = []
    for record in result.stdout.split(b"\0"):
        parts = record.split(b"\t", 2)
        if len(parts) != 3:
            continue
        path = os.fsdecode(parts[2])
        if any(path == p or path.startswith(p.rstrip("/") + "/") for p in leave_out):
            continue
        try:
            found.append({"path": path, "size": int(parts[0]) * 512, "mtime": float(parts[1])})
        except ValueError:
            continue
    found.sort(key=lambda f: -f["size"])
    return found[:limit]


def sync_folders(host, cfg, mounts: MountTable) -> dict:
    """The size of each synchronised folder on this disk, and its conflicted copies. A folder
    that lies on a mount that may hang, or links to one, is left alone; the walk stays on the
    folder's own filesystem and never meets a mount point."""
    from deskcheck.checks import dropbox
    from deskcheck.checks.cloud import PRESETS

    folders: dict[str, tuple[str, list[str]]] = {}
    for path in dropbox.folders(host.home):
        folders[path] = ("Dropbox", PRESETS["dropbox"]["conflicts"])
    for entry in cfg["cloud"]:
        if entry.get("folder"):
            kind = entry.get("kind") or "generic"
            patterns = entry.get("conflicts") or PRESETS.get(kind, {}).get("conflicts", [])
            folders[fmt.expand_home(entry["folder"], host.home)] = (entry.get("name") or kind, patterns)
    sizes, conflicts = {}, {}
    for path, (name, patterns) in folders.items():
        resolved = mounts.touchable(path)
        if resolved is None or not os.path.isdir(resolved):
            continue
        try:
            device = os.lstat(resolved).st_dev
        except OSError:
            continue
        danger = set(mounts.danger_points(resolved))
        total, count, examples = 0, 0, []
        stop = time.monotonic() + 60
        stack = [(resolved, 0)]
        while stack and time.monotonic() < stop:
            current, depth = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if os.fsencode(entry.path) in danger:
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if st.st_dev != device:
                            continue
                        total += st.st_blocks * 512
                        if patterns and any(fnmatch.fnmatchcase(entry.name, p) for p in patterns):
                            count += 1
                            if len(examples) < 3:
                                examples.append(os.path.relpath(entry.path, resolved))
                        if entry.is_dir(follow_symlinks=False) and depth < 12:
                            stack.append((entry.path, depth + 1))
            except OSError:
                continue
        sizes[path] = total
        conflicts[name] = {"count": count, "examples": examples}
    return {"folder_sizes": sizes, "conflicts": conflicts}


def load(state) -> dict | None:
    data = state.read_json(SCAN, None)
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def age_hours(data: dict | None, now: float) -> float | None:
    if not data or not data.get("finished"):
        return None
    return (now - float(data["finished"])) / 3600


def refresh(host, cfg, state, quiet: bool = True, wait: float = 0) -> int:
    """Run the survey now, unless another one is running (then wait for it, up to ``wait``)."""
    if not cfg["scan"]["enabled"] or not state.writable:
        return 0
    with state.lock(LOCK, wait=wait) as got:
        if not got:
            return 0
        now = host.now()
        mounts = MountTable.read(host)
        data = survey(host, cfg, mounts, now)
        state.write_json(SCAN, data)
        snapshot = time.strftime("dirs-%Y%m%d.json", time.localtime(now))
        state.write_json(snapshot, {"finished": data["finished"], "dirs": data["dirs"]})
        keep_days = cfg["disks"]["trend_days"] + 1
        try:
            existing = os.listdir(state.path)
        except OSError:
            existing = []
        for name in existing:
            if name.startswith("dirs-") and name.endswith(".json"):
                with contextlib.suppress(OSError):
                    if now - os.stat(state.file(name)).st_mtime > keep_days * 86400:
                        os.unlink(state.file(name))
    return 0


def maybe_background(host, cfg, state, interactive: bool) -> bool:
    """Start a quiet survey in the background when the last one is old, on mains power only."""
    from deskcheck.checks.hardware import on_mains

    scfg = cfg["scan"]
    if not (scfg["enabled"] and scfg["background"] and interactive and state.writable):
        return False
    age = age_hours(load(state), host.now())
    if age is not None and age < scfg["max_age_hours"]:
        return False
    if on_mains(host) is False:
        return False
    with state.lock(LOCK, wait=0) as got:
        if not got:
            return False
    argv = [sys.executable, "-P", "-m", "deskcheck", "--scan-only", "--quiet"]
    if cfg.file:
        argv.extend(["--config", cfg.file])
    try:
        subprocess.Popen(argv,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd="/", start_new_session=True, close_fds=True, env=dict(host.env))
    except OSError:
        return False
    return True


def snapshot_before(state, now: float, days: float) -> dict | None:
    """The oldest snapshot of the folders within the last days, today's left out."""
    today = time.strftime("dirs-%Y%m%d.json", time.localtime(now))
    try:
        entries = os.listdir(state.path)
    except OSError:
        return None
    names = sorted(n for n in entries if n.startswith("dirs-") and n.endswith(".json") and n != today)
    for name in names:
        data = state.read_json(name, None)
        if isinstance(data, dict) and now - float(data.get("finished") or 0) <= days * 86400:
            return data
    return None

