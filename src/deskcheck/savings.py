# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The space that can be freed, and the clean-ups of ``--clean`` and ``--free``.

Items come in three kinds. Safe items (caches of package managers, thumbnails, the Trash) can
be freed without a password; ``--free`` frees them without questions and ``--clean`` asks
before each. Items that need a password (old snap revisions, the system journal, the package
cache, packages no longer needed) are shown with their exact command and run only through
``--clean``, which asks first and lets sudo ask for the password. Items only a person should
judge (browser caches, large old downloads) are listed and never touched.

Each item is sized by what freeing it would really give back: a file with several hard links
(as in the caches of uv, pnpm and conda, which link their files into environments) frees
nothing, so only files with a single link count, by the blocks they occupy. Every action goes
through the fixed table :data:`ACTIONS`; no stored text of a command is ever run, and a folder
is removed only when its path has one of the shapes of :func:`path_allowed`, is not a link and
belongs to the user.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from deskcheck import fmt
from deskcheck.mounts import MountTable, dedupe, device_name, display_label, matches_disk_spec
from deskcheck.run import find_program

GIB = 1 << 30
MIB = 1 << 20
C_ENV = {"LC_ALL": "C"}
SNAP_LIST = ["snap", "list", "--all"]
JOURNAL_USAGE = ["journalctl", "--disk-usage"]
AUTOREMOVE = ["apt-get", "-s", "autoremove", "--purge"]
AUTOREMOVE_ENV = C_ENV
FLATPAK_RUNTIMES = ["flatpak", "list", "--runtime", "--columns=application,size"]
PASSWORD_PROBES = [(SNAP_LIST, 15, C_ENV), (JOURNAL_USAGE, 15, C_ENV), (AUTOREMOVE, 30, C_ENV),
                   (FLATPAK_RUNTIMES, 15, C_ENV)]


@dataclass
class Item:
    id: str
    title: str
    kind: str
    path: str | None
    size: int | None
    complete: bool = True
    command: str = ""
    action: str | None = None
    note: str = ""
    extra: dict = field(default_factory=dict)

    def to_json(self, home: str) -> dict:
        return {"id": self.id, "title": self.title, "kind": self.kind,
                "path": fmt.home_path(self.path, home) if self.path else None,
                "bytes": self.size, "complete": self.complete, "command": self.command or None,
                "note": self.note or None}


def tree_size(path: str, single_link: bool = False, budget: float = 5.0) -> tuple[int, bool]:
    """Bytes a folder occupies (files with one link only, when asked), within a time budget."""
    total = 0
    stop = time.monotonic() + budget
    try:
        st = os.lstat(path)
    except OSError:
        return 0, True
    if not os.path.isdir(path) or os.path.islink(path):
        return st.st_blocks * 512 if (not single_link or st.st_nlink == 1) else 0, True
    device = st.st_dev
    stack = [path]
    while stack:
        if time.monotonic() > stop:
            return total, False
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_dev != device:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        total += st.st_blocks * 512
                    elif not single_link or st.st_nlink == 1:
                        total += st.st_blocks * 512
        except OSError:
            continue
    return total, True


def _no_symlink_chain(root: str, leaf: str) -> bool:
    """True when neither ``leaf`` nor any intermediate component below ``root`` is a symlink."""
    root = os.path.normpath(root)
    leaf = os.path.normpath(leaf)
    if leaf == root or not leaf.startswith(root.rstrip("/") + "/"):
        return False
    current = root
    for part in leaf[len(root.rstrip("/")) + 1:].split("/"):
        current = os.path.join(current, part)
        if os.path.islink(current):
            return False
    return True


def path_allowed(path: str, home: str, *, uid: int | None = None,
                 trash_mounts: Sequence[str] | None = None) -> bool:
    """The only shapes of folder that a clean-up may remove."""
    if os.path.normpath(path) != path:
        return False
    home = home.rstrip("/")
    relative = path[len(home) + 1:] if path.startswith(home + "/") else None
    if relative is not None:
        allowed = (
            r"\.cache/(pip|uv|yarn|node-gyp|go-build|thumbnails)",
            r"\.npm/_cacache",
            r"\.cargo/registry/cache",
            r"\.julia/compiled/v\d+\.\d+",
            r"\.local/share/Trash/(files|info|expunged)",
        )
        if any(re.fullmatch(pattern, relative) for pattern in allowed):
            return True
    if trash_mounts:
        user_id = os.getuid() if uid is None else uid
        for mount_point in trash_mounts:
            mp = os.path.normpath(mount_point).rstrip("/")
            if not mp:
                continue
            if not path.startswith(mp + "/"):
                continue
            rel = path[len(mp) + 1:]
            if re.fullmatch(rf"\.Trash-{user_id}/(files|info|expunged)", rel):
                return _no_symlink_chain(mp, path)
            if re.fullmatch(rf"\.Trash/{user_id}/(files|info|expunged)", rel):
                top = os.path.join(mp, ".Trash")
                try:
                    top_st = os.lstat(top)
                except OSError:
                    return False
                if stat.S_ISDIR(top_st.st_mode) and bool(top_st.st_mode & stat.S_ISVTX):
                    return _no_symlink_chain(mp, path)
    return False


def _anywhere(path: str) -> str | None:
    return path


def under(path: str | None, folders: list[str]) -> bool:
    """Whether a path is one of the folders or lies inside one of them."""
    if not path:
        return False
    path = os.path.normpath(path)
    return any(path == f or path.startswith(f.rstrip("/") + "/") for f in folders)


def julia_versions(home: str) -> set[str] | None:
    """The minor versions of Julia installed through juliaup, or None when unknown."""
    path = os.path.join(home, ".julia", "juliaup", "juliaup.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    versions = set()
    for key in (data.get("InstalledVersions") or {}):
        match = re.match(r"(\d+)\.(\d+)", str(key))
        if match:
            versions.add(f"{match.group(1)}.{match.group(2)}")
    return versions or None


def conda_roots(home: str) -> list[str]:
    return [os.path.join(home, name) for name in ("miniconda3", "anaconda3", "miniforge3", "mambaforge")
            if os.path.isdir(os.path.join(home, name, "pkgs"))]


def _trash_slug(mount_path: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", mount_path.strip("/").lower()).strip("-") or "disk"
    slug = base
    n = 2
    while slug in used:
        slug = f"{base}-{n}"
        n += 1
    used.add(slug)
    return slug


def disk_trashes(host, mounts: MountTable | None, where: Callable[[str], str | None] = _anywhere) -> list[Item]:
    """Per-disk FreeDesktop Trash folders on mounted local filesystems."""
    if mounts is None:
        return []
    home = host.home
    uid = host.uid
    home_mount = mounts.locate(home)
    items: list[Item] = []
    used_slugs: set[str] = set()
    for mount in dedupe(mounts.of_class("local")):
        path = mount.path
        if mount.readonly or mount.may_hang:
            continue
        if path in ("/", "/tmp", "/var/tmp") or path.startswith(("/boot", "/snap", "/var/snap")):
            continue
        if home_mount is not None and mount.point == home_mount.point:
            continue
        try:
            mount_st = os.lstat(path)
        except OSError:
            continue
        candidates: list[str] = [os.path.join(path, f".Trash-{uid}")]
        shared_trash = os.path.join(path, ".Trash")
        try:
            shared_st = os.lstat(shared_trash)
            if (stat.S_ISDIR(shared_st.st_mode) and not stat.S_ISLNK(shared_st.st_mode)
                    and bool(shared_st.st_mode & stat.S_ISVTX) and shared_st.st_dev == mount_st.st_dev):
                candidates.append(os.path.join(shared_trash, str(uid)))
        except OSError:
            pass
        for tdir in candidates:
            if where(tdir) is None:
                continue
            try:
                st = os.lstat(tdir)
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
                continue
            if st.st_uid != uid or st.st_dev != mount_st.st_dev:
                continue
            slug = _trash_slug(path, used_slugs)
            shown = fmt.home_path(mount.point, home)
            who = display_label(shown, mount.label, "local")
            items.append(Item(
                f"trash:{slug}",
                f"the Trash on {who}",
                "safe",
                tdir,
                None,
                command=f"rm -rf {fmt.shell_path(tdir, home)}/files/* {fmt.shell_path(tdir, home)}/info/*",
                action="trash",
                extra={"mount": path, "label": mount.label},
            ))
            break
    return items


def safe_items(host, where: Callable[[str], str | None] = _anywhere, *, mounts: MountTable | None = None) -> list[Item]:
    """The items that can be freed without a password, found but not yet measured. ``where``
    gives the path to use, or None for a path deskcheck must not touch (on a mount that may hang)."""
    home = host.home
    env = host.env
    items: list[Item] = []

    def add(ident, title, path, command, action, single=False, note=""):
        if where(path) is None:
            return
        if os.path.isdir(path) and not os.path.islink(path):
            items.append(Item(ident, title, "safe", path, None, command=command, action=action,
                              note=note, extra={"single_link": single}))

    trash = os.path.join(home, ".local", "share", "Trash")
    if where(trash) is not None and os.path.isdir(trash) and not os.path.islink(trash):
        items.append(Item("trash", "the Trash of the home folder", "safe", trash, None,
                          command="rm -rf ~/.local/share/Trash/files/* ~/.local/share/Trash/info/*",
                          action="trash"))
    items.extend(disk_trashes(host, mounts, where))
    add("thumbnails", "thumbnails of pictures", os.path.join(home, ".cache", "thumbnails"),
        "rm -rf ~/.cache/thumbnails/*", "rm-contents")
    add("pip-cache", "pip cache", os.path.join(home, ".cache", "pip"), "rm -rf ~/.cache/pip", "rm-dir")
    uv_env = env.get("UV_CACHE_DIR")
    uv_dir = fmt.expand_home(uv_env, home) if uv_env else os.path.join(home, ".cache", "uv")
    add("uv-cache", "uv cache, files no environment shares", uv_dir, "uv cache clean", "uv-clean", single=True)
    pnpm_stores = [
        store for store in sorted(glob.glob(os.path.join(home, ".local", "share", "pnpm", "store", "v*")))
        if where(store) is not None and os.path.isdir(store) and not os.path.islink(store)
    ]
    if pnpm_stores:
        items.append(Item("pnpm-store", "pnpm store, packages no project uses", "safe", pnpm_stores[0], None,
                          command="pnpm store prune", action="pnpm-prune",
                          extra={"single_link": True, "paths": pnpm_stores}))
    add("npm-cache", "npm cache", os.path.join(home, ".npm", "_cacache"), "npm cache clean --force", "npm-clean")
    add("yarn-cache", "yarn cache", os.path.join(home, ".cache", "yarn"), "rm -rf ~/.cache/yarn", "rm-dir")
    add("node-gyp", "node-gyp headers", os.path.join(home, ".cache", "node-gyp"), "rm -rf ~/.cache/node-gyp",
        "rm-dir")
    add("go-build", "Go build cache", os.path.join(home, ".cache", "go-build"), "go clean -cache", "go-clean")
    add("cargo-cache", "Cargo downloaded crates cache", os.path.join(home, ".cargo", "registry", "cache"),
        "rm -rf ~/.cargo/registry/cache", "rm-dir")
    for root in conda_roots(home):
        add(f"conda-pkgs:{os.path.basename(root)}", f"conda packages of ~/{os.path.basename(root)} no "
            "environment uses", os.path.join(root, "pkgs"), f"~/{os.path.basename(root)}/bin/conda clean --all --yes",
            "conda-clean", single=True)
    installed = julia_versions(home)
    compiled = os.path.join(home, ".julia", "compiled")
    if installed and os.path.isdir(compiled):
        for name in sorted(os.listdir(compiled)):
            match = re.fullmatch(r"v(\d+\.\d+)", name)
            if match and match.group(1) not in installed:
                add(f"julia-compiled:{name}", f"Julia files compiled for {name}, a version no longer installed",
                    os.path.join(compiled, name), f"rm -rf ~/.julia/compiled/{name}", "rm-dir")
    return items


def password_items(host, run, keep_mib: float) -> list[Item]:
    """The items that need a password, sized from the system's own commands."""
    items: list[Item] = []
    if find_program("snap", host.env):
        result = run(SNAP_LIST, timeout=15, extra_env=C_ENV)
        revisions = []
        for line in result.text.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 6 and "disabled" in parts[-1].split(","):
                revisions.append((parts[0], parts[2]))
        if revisions:
            size = 0
            for name, rev in revisions:
                try:
                    size += os.stat(host.path("var", "lib", "snapd", "snaps", f"{name}_{rev}.snap")).st_blocks * 512
                except OSError:
                    pass
            items.append(Item("snaps", f"{fmt.plural(len(revisions), 'old snap revision')} kept after updates",
                              "password", None, size,
                              command="snap list --all | awk '/disabled/{print $1, $3}' | "
                                      "while read n r; do sudo snap remove \"$n\" --revision=\"$r\"; done",
                              action="snap-remove", extra={"revisions": revisions}))
    if find_program("journalctl", host.env):
        result = run(JOURNAL_USAGE, timeout=15, extra_env=C_ENV)
        match = re.search(r"take up ([\d.]+)([KMGT]?)", result.text)
        if result.ok and match:
            scale = {"": 1, "K": 1 << 10, "M": MIB, "G": GIB, "T": 1 << 40}[match.group(2)]
            used = float(match.group(1)) * scale
            extra = used - keep_mib * MIB
            if extra > 0:
                # Space form (--vacuum-size SIZE), not --vacuum-size=SIZE: sudo-rs forbids a
                # wildcard inside one argument, so passwordless sudoers matches the next word.
                items.append(Item("journal", f"system journal beyond {keep_mib:g} MiB", "password", None, int(extra),
                                  command=f"sudo journalctl --vacuum-size {keep_mib:g}M", action="journal-vacuum"))
    archives = host.path("var", "cache", "apt", "archives")
    try:
        debs = [os.path.join(archives, n) for n in os.listdir(archives) if n.endswith(".deb")]
    except OSError:
        debs = []
    if debs:
        size = 0
        for deb in debs:
            try:
                size += os.stat(deb).st_blocks * 512
            except OSError:
                pass
        items.append(Item("apt-cache", "downloaded packages kept by apt", "password", None, size,
                          command="sudo apt-get clean", action="apt-clean"))
    if find_program("apt-get", host.env):
        result = run(AUTOREMOVE, timeout=30, extra_env=C_ENV)
        names = re.findall(r"^Purg (\S+)", result.text, re.M) or re.findall(r"^Remv (\S+)", result.text, re.M)
        if names:
            size = 0
            query = run(["dpkg-query", "-W", "-f=${Installed-Size}\n", *names], timeout=15)
            for line in query.text.split():
                if line.isdigit():
                    size += int(line) * 1024
            items.append(Item("autoremove", f"{fmt.plural(len(names), 'package')} no longer needed "
                              f"({', '.join(names[:3])}{', ...' if len(names) > 3 else ''})", "password", None, size,
                              command="sudo apt-get autoremove --purge", action="apt-autoremove",
                              extra={"packages": names}))
    if find_program("flatpak", host.env):
        result = run(FLATPAK_RUNTIMES, timeout=15, extra_env=C_ENV)
        lines = [line for line in result.text.splitlines() if line.strip()]
        if result.ok and lines:
            items.append(Item("flatpak", f"Flatpak runtimes ({len(lines)} installed) that no application may use",
                              "review", None, None,
                              command="flatpak uninstall --unused",
                              note="flatpak lists the unused ones and asks before removing them; "
                                   "system-wide ones need your password"))
    return items


def review_items(host, where: Callable[[str], str | None] = _anywhere) -> list[Item]:
    home = host.home
    items: list[Item] = []
    candidates = [
        ("chrome-cache", "Chrome's cache", os.path.join(home, ".cache", "google-chrome")),
        ("chrome-model", "Chrome's on-device language model", os.path.join(home, ".config", "google-chrome",
                                                                          "OptGuideOnDeviceModel")),
        ("chromium-cache", "Chromium's cache", os.path.join(home, ".cache", "chromium")),
        ("chromium-snap-cache", "Chromium's cache", os.path.join(home, "snap", "chromium", "common", ".cache")),
        ("firefox-cache", "Firefox's cache", os.path.join(home, ".cache", "mozilla", "firefox")),
        ("firefox-snap-cache", "Firefox's cache", os.path.join(home, "snap", "firefox", "common", ".cache")),
        ("indexer-db", "the database of the desktop search indexer", os.path.join(home, ".cache", "tracker3")),
    ]
    notes = {
        "chrome-model": "Chrome downloads it again unless its on-device AI is turned off",
        "indexer-db": "the indexer rebuilds it; it shrinks when the indexer is told to leave folders out",
    }
    for ident, title, path in candidates:
        if where(path) is not None and os.path.isdir(path) and not os.path.islink(path):
            items.append(Item(ident, title, "review", path, None,
                              command=f"du -sh {fmt.shell_path(path, home)}",
                              note=notes.get(ident, "close the browser before clearing it from its settings")))
    return items


def downloads_dir(home: str) -> str:
    try:
        with open(os.path.join(home, ".config", "user-dirs.dirs"), encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r'XDG_DOWNLOAD_DIR="(.*)"', line.strip())
                if match:
                    return match.group(1).replace("$HOME", home)
    except OSError:
        pass
    return os.path.join(home, "Downloads")


def old_downloads(home: str, days: float, min_mib: float, now: float, limit: int = 5,
                  where: Callable[[str], str | None] = _anywhere) -> list[dict]:
    folder = where(downloads_dir(home))
    if folder is None:
        return []
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                disk_bytes = st.st_blocks * 512
                if entry.is_file(follow_symlinks=False) and disk_bytes >= min_mib * MIB \
                        and now - st.st_mtime >= days * 86400:
                    found.append({"path": entry.path, "size": disk_bytes, "mtime": st.st_mtime})
    except OSError:
        return []
    found.sort(key=lambda f: -f["size"])
    return found[:limit]


def measure(items: list[Item], budget: float) -> None:
    """Size the items that are not sized yet, sharing a time budget."""
    stop = time.monotonic() + budget
    for item in items:
        if item.size is not None or item.path is None:
            continue
        remaining = stop - time.monotonic()
        if remaining <= 0:
            item.complete = False
            continue
        if item.action == "trash":
            total, complete = 0, True
            for part in ("files", "info", "expunged"):
                left = stop - time.monotonic()
                if left <= 0:
                    complete = False
                    break
                size, done = tree_size(os.path.join(item.path, part), budget=left)
                total += size
                complete = complete and done
            item.size, item.complete = total, complete
        elif item.extra.get("paths"):
            total, complete = 0, True
            single = item.extra.get("single_link", False)
            for folder in item.extra["paths"]:
                left = stop - time.monotonic()
                if left <= 0:
                    complete = False
                    break
                size, done = tree_size(folder, single_link=single, budget=left)
                total += size
                complete = complete and done
            item.size, item.complete = total, complete
        else:
            item.size, item.complete = tree_size(item.path, single_link=item.extra.get("single_link", False),
                                                 budget=remaining)


# ---------------------------------------------------------------------------------------------
# Acting: the fixed table of actions
# ---------------------------------------------------------------------------------------------

def _owned(path: str) -> bool:
    try:
        return os.lstat(path).st_uid == os.getuid()
    except OSError:
        return False


def safe_remove(path: str, home: str, contents_only: bool = False, *,
                uid: int | None = None, trash_mounts: Sequence[str] | None = None) -> bool:
    if os.path.islink(path) or not os.path.isdir(path):
        print(f"  left alone (not a folder): {fmt.home_path(path, home)}")
        return False
    if not path_allowed(path, home, uid=uid, trash_mounts=trash_mounts) or not _owned(path):
        print(f"  refused: {fmt.home_path(path, home)} is not a folder deskcheck may empty")
        return False
    if contents_only:
        ok = True
        for entry in os.listdir(path):
            target = os.path.join(path, entry)
            try:
                if os.path.isdir(target) and not os.path.islink(target):
                    shutil.rmtree(target)
                else:
                    os.unlink(target)
            except OSError:
                ok = False
        return ok
    try:
        shutil.rmtree(path)
        return True
    except OSError as err:
        print(f"  could not remove {fmt.home_path(path, home)}: {err.strerror}")
        return False


def _call(argv: list[str], interactive: bool) -> bool:
    program = find_program(argv[0])
    if not program:
        print(f"  {argv[0]} is not installed")
        return False
    stdin = None if interactive else subprocess.DEVNULL
    return subprocess.call([program, *argv[1:]], stdin=stdin) == 0


def _sudo(interactive: bool) -> list[str]:
    return ["sudo"] if interactive else ["sudo", "-n"]


def do(item: Item, home: str, interactive: bool, *, uid: int | None = None,
       trash_mounts: Sequence[str] | None = None) -> bool:
    """Free one item through the fixed table of actions."""
    action = item.action
    if action == "trash":
        results = [safe_remove(os.path.join(item.path, p), home, contents_only=True,
                               uid=uid, trash_mounts=trash_mounts)
                   for p in ("files", "info", "expunged") if os.path.isdir(os.path.join(item.path, p))]
        return all(results)
    if action == "rm-dir":
        return safe_remove(item.path, home)
    if action == "rm-contents":
        return safe_remove(item.path, home, contents_only=True)
    if action == "uv-clean":
        if find_program("uv"):
            default = os.path.join(home, ".cache", "uv")
            extra = [] if os.path.normpath(item.path) == default else ["--cache-dir", item.path]
            return _call(["uv", "cache", "clean", *extra], interactive)
        return safe_remove(item.path, home)
    if action == "pnpm-prune":
        return _call(["pnpm", "store", "prune"], interactive)
    if action == "npm-clean":
        if find_program("npm"):
            return _call(["npm", "cache", "clean", "--force"], interactive)
        return safe_remove(item.path, home)
    if action == "go-clean":
        if find_program("go"):
            return _call(["go", "clean", "-cache"], interactive)
        return safe_remove(item.path, home)
    if action == "conda-clean":
        conda = os.path.join(os.path.dirname(item.path), "bin", "conda")
        if not os.access(conda, os.X_OK):
            print(f"  no conda next to {fmt.home_path(item.path, home)}")
            return False
        return subprocess.call([conda, "clean", "--all", "--yes"],
                               stdin=None if interactive else subprocess.DEVNULL) == 0
    if action == "snap-remove":
        ok = True
        for name, rev in item.extra.get("revisions", []):
            ok = _call([*_sudo(interactive), "snap", "remove", name, f"--revision={rev}"], interactive) and ok
        return ok
    if action == "journal-vacuum":
        match = re.search(r"--vacuum-size[= ](\S+)", item.command)
        size = match.group(1) if match else "200M"
        return _call([*_sudo(interactive), "journalctl", "--vacuum-size", size], interactive)
    if action == "apt-clean":
        return _call([*_sudo(interactive), "apt-get", "clean"], interactive)
    if action == "apt-autoremove":
        if not interactive:
            print("  packages are removed only with --clean, where apt asks you first")
            return False
        return _call(["sudo", "apt-get", "autoremove", "--purge"], interactive)
    print(f"  {item.id}: nothing deskcheck can do by itself")
    return False


def _free_bytes(path: str | None) -> int | None:
    try:
        st = os.statvfs(path or os.path.expanduser("~"))
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def _path_matches_disk(path: str | None, host, table: MountTable, disk_filter: Sequence[str]) -> bool:
    if not disk_filter:
        return True
    mount = table.locate(path or "/")
    if mount is None:
        return False
    dev = device_name(host, mount)
    return any(
        matches_disk_spec(
            spec,
            point=mount.path,
            display=fmt.home_path(mount.point, host.home),
            label=mount.label,
            device=f"/dev/{dev}" if dev else "",
        )
        for spec in disk_filter
    )


def act(host, cfg, state, style, clean: bool, free: str | None, dry_run: bool, width: int | None = None, *,
        disk_filter: Sequence[str] | None = None) -> int:
    """The modes --clean and --free."""
    from deskcheck import render
    from deskcheck import run as runmod
    from deskcheck.model import Level

    wanted: list[str] | None = None
    is_list = False
    if free is not None:
        if free.strip().lower() == "list":
            is_list = True
        else:
            wanted = [w.strip() for w in re.split(r"[,\s]+", free) if w.strip()]
            if not wanted:
                print("deskcheck: --free needs 'list', 'all' or item names", file=sys.stderr)
                return 3
    elif clean and not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("deskcheck: --clean asks before each item and needs a terminal; use --free instead",
              file=sys.stderr)
        return 3

    def run(argv, timeout, **kwargs):
        return runmod.run(argv, timeout=timeout, env=host.env, **kwargs)

    table = MountTable.read(host)
    runmod.UNSAFE_PREFIXES[:] = table.unsafe_points()
    trash_mounts = [
        m.path for m in dedupe(table.of_class("local", "removable"))
        if not m.may_hang and not m.readonly
    ]
    keep = [fmt.expand_home(k["path"], host.home) for k in cfg["keep"]]
    items = [i for i in safe_items(host, table.touchable, mounts=table) if not under(i.path, keep)]
    if disk_filter:
        items = [i for i in items if _path_matches_disk(i.path, host, table, disk_filter)]
    print("deskcheck: measuring what can be freed...", file=sys.stderr)
    measure(items, budget=60)
    extra = password_items(host, run, cfg["space"]["journal_keep_mib"])
    if disk_filter:
        extra = [i for i in extra if _path_matches_disk("/var", host, table, disk_filter)
                 or _path_matches_disk("/", host, table, disk_filter)]
    minimum = cfg["space"]["min_mib"] * MIB
    safe = sorted([i for i in items if (i.size or 0) >= minimum], key=lambda i: -(i.size or 0))
    password = sorted([i for i in extra if i.kind == "password" and (i.size or 0) >= minimum],
                      key=lambda i: -(i.size or 0))
    cols = render.terminal_width(width)
    g = style.g
    if is_list:
        safe_total = sum(i.size or 0 for i in safe)
        pwd_total = sum(i.size or 0 for i in password)
        sep = f"  {g.sep}  "
        print(render.section_rule("SAFE TO FREE", f"total {fmt.size(safe_total)}{sep}deskcheck --free NAME or all",
                                  style, cols))
        id_width = max((fmt.display_width(i.id) for i in safe + password), default=12)
        title_indent = 2 + id_width + 2 + 10 + 2
        for item in safe:
            approx = "+" if not item.complete else " "
            size_col = fmt.pad_left(fmt.size(item.size), 9) + approx
            wrapped = fmt.wrap_lines(style.clean(item.title), max(24, cols - title_indent))
            print(f"  {style.teal(fmt.pad_right(item.id, id_width))}  {style.bold(size_col)}  {wrapped[0]}")
            for cont in wrapped[1:]:
                print(" " * title_indent + cont)
        if not safe:
            print("  " + style.muted("nothing worth freeing"))
        if password:
            print()
            print(render.section_rule("NEEDING YOUR PASSWORD", f"total {fmt.size(pwd_total)}{sep}deskcheck --clean",
                                      style, cols))
            for item in password:
                size_col = fmt.pad_left(fmt.size(item.size), 9) + " "
                wrapped = fmt.wrap_lines(style.clean(item.title), max(24, cols - title_indent))
                print(f"  {style.level(Level.NOTICE, fmt.pad_right(item.id, id_width), bold_elevated=False)}  "
                      f"{style.bold(size_col)}  {wrapped[0]}")
                for cont in wrapped[1:]:
                    print(" " * title_indent + cont)
        return 0
    if wanted is not None:
        by_id = {i.id: i for i in safe}
        refused = [w for w in wanted if any(w == i.id for i in password)]
        if refused:
            print(f"deskcheck: {', '.join(refused)} needs your password; deskcheck --clean offers it and asks first",
                  file=sys.stderr)
            wanted = [w for w in wanted if w not in refused]
            if not wanted:
                return 3
        if [w.lower() for w in wanted] == ["all"]:
            chosen = list(safe)
        else:
            unknown = [w for w in wanted if w not in by_id]
            if unknown:
                print(f"deskcheck: unknown item {', '.join(unknown)}; deskcheck --free list names them",
                      file=sys.stderr)
                if len(unknown) == len(wanted):
                    return 3
            chosen = [by_id[w] for w in wanted if w in by_id]
        return _run_items(chosen, host.home, interactive=False, dry_run=dry_run, style=style, state=state,
                          mounts=table, uid=host.uid, trash_mounts=trash_mounts)
    chosen = []
    for item in safe + password:
        tag = (style.level(Level.NOTICE, "needs your password", bold_elevated=False)
               if item.kind == "password" else style.level(Level.OK, "safe", bold_elevated=False))
        print(f"\n{style.bold(style.clean(item.title))}  {style.muted(g.sep)}  "
              f"{style.bold(fmt.size(item.size))} ({tag})\n"
              f"  {style.command('$ ' + style.clean(item.command))}")
        if dry_run:
            continue
        try:
            answer = input("  Free it? [y/N] ").strip().lower()
        except EOFError:
            break
        if answer in ("y", "yes"):
            chosen.append(item)
    if dry_run:
        return 0
    return _run_items(chosen, host.home, interactive=True, dry_run=False, style=style, state=state,
                      mounts=table, uid=host.uid, trash_mounts=trash_mounts)


def _touched_disks(items: list[Item], home: str, mounts: MountTable | None) -> list[tuple[str, str]]:
    """Distinct ``(probe_path, heading)`` pairs for the disks holding ``items``."""
    if not items:
        return []
    if mounts is None:
        return [(home, "the disk of the home folder")]
    home_mount = mounts.locate(home)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in items:
        target = item.path or home
        mount = mounts.locate(target)
        key = mount.path if mount is not None else home
        if key in seen:
            continue
        seen.add(key)
        if mount is None or (home_mount is not None and mount.point == home_mount.point):
            out.append((home, "the disk of the home folder"))
        else:
            shown = fmt.home_path(mount.point, home)
            out.append((mount.path, display_label(shown, mount.label, "local")))
    return out


def _run_items(items: list[Item], home: str, interactive: bool, dry_run: bool, style, state=None, *,
               mounts: MountTable | None = None, uid: int | None = None,
               trash_mounts: Sequence[str] | None = None) -> int:
    from deskcheck.model import Level

    g = style.g
    failed = 0
    freed: list[str] = []
    disks = _touched_disks(items, home, mounts)
    before = {path: _free_bytes(path) for path, _title in disks}
    for item in items:
        size_s = fmt.pad_left(fmt.size(item.size), 9)
        if dry_run:
            print(f"  {style.muted('would free')} {style.teal(item.id)}  {style.bold(size_s)}  "
                  f"{style.clean(item.title)}")
            print(f"             {style.command('$ ' + style.clean(item.command))}")
            continue
        print(f"  {style.muted('freeing')} {style.teal(item.id)}  {style.clean(item.title)}")
        if do(item, home, interactive, uid=uid, trash_mounts=trash_mounts):
            freed.append(item.id)
            print(f"  {style.level(Level.OK, f'{g.ok} freed')} {item.id}")
        else:
            failed += 1
            print(f"  {style.level(Level.CRITICAL, f'{g.crit} failed')} {item.id}")
            if item.kind == "password":
                print(f"    to do it yourself: {style.command(style.clean(item.command))}")
    if freed and state is not None:
        # The sizes of the last survey no longer hold for what was just freed.
        survey = state.read_json("scan.json", None)
        if isinstance(survey, dict) and isinstance(survey.get("savings"), dict):
            for ident in freed:
                survey["savings"].pop(ident, None)
            state.write_json("scan.json", survey)
    if not dry_run and items:
        printed = False
        for path, heading in disks:
            b = before.get(path)
            a = _free_bytes(path)
            if b is None or a is None:
                continue
            gained = a - b
            delta = f" (+{fmt.size(gained)})" if gained > 0 else ""
            lead = "\n" if not printed else ""
            printed = True
            print(f"{lead}Free space on {heading}: {fmt.size(b)} {g.arrow} {style.bold(fmt.size(a))}{delta}")
    return 1 if failed else 0
