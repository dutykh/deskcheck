# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Whether the desktop search indexer reads a cloud drive.

Since version 3.11, the GNOME indexer (localsearch, once tracker-miner-fs) indexes the whole
home folder, and with it a cloud drive mounted there: it opens every file to extract its text,
which makes the cloud client download it, and it holds file watches on the drive. Its settings
are in ``org.freedesktop.Tracker3.Miner.Files``; ``ignored-directories`` holds folder names
(shell patterns matched against each folder's own name), never full paths, so the remedy is to
add the name of the drive's folder to that list.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex

SCHEMA = "org.freedesktop.Tracker3.Miner.Files"
PROCESSES = ("localsearch-3", "localsearch", "tracker-miner-f", "tracker-extract")
XDG = {"&DESKTOP": "DESKTOP", "&DOCUMENTS": "DOCUMENTS", "&DOWNLOAD": "DOWNLOAD", "&MUSIC": "MUSIC",
       "&PICTURES": "PICTURES", "&PUBLIC_SHARE": "PUBLICSHARE", "&TEMPLATES": "TEMPLATES", "&VIDEOS": "VIDEOS"}
_QUOTED = re.compile(r"'((?:[^'\\]|\\.)*)'")


def parse_strings(text: str) -> list[str]:
    """The strings of a GVariant array as gsettings prints it: ['a', 'b'] or @as []."""
    return [re.sub(r"\\(.)", r"\1", item) for item in _QUOTED.findall(text or "")]


def user_dirs(home: str) -> dict[str, str]:
    out = {}
    try:
        with open(os.path.join(home, ".config", "user-dirs.dirs"), encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r'XDG_(\w+)_DIR="(.*)"', line.strip())
                if match:
                    out[match.group(1)] = match.group(2).replace("$HOME", home)
    except OSError:
        pass
    return out


def indexed_roots(values: list[str], home: str) -> list[str]:
    dirs = user_dirs(home)
    roots = []
    for value in values:
        if value == "$HOME":
            roots.append(home)
        elif value in XDG:
            folder = dirs.get(XDG[value])
            if folder:
                roots.append(folder)
        else:
            roots.append(os.path.expanduser(value.replace("$HOME", home)))
    return [os.path.normpath(r) for r in roots]


def excluded(path: str, root: str, ignored: list[str]) -> bool:
    """Whether a folder below an indexed root is left out by the names of ``ignored``."""
    relative = os.path.relpath(path, root)
    if relative.startswith(".."):
        return True
    for part in relative.split(os.sep):
        if part in ("", "."):
            continue
        if part.startswith("."):
            return True  # the indexer leaves hidden folders out
        if any(fnmatch.fnmatchcase(part, pattern) for pattern in ignored):
            return True
    return False


def errors_recorded(home: str) -> int | None:
    folder = os.path.join(home, ".cache", "tracker3", "files", "errors")
    try:
        with os.scandir(folder) as entries:
            return sum(1 for _ in entries)
    except OSError:
        return None


def _shell_word(text: str) -> str:
    """The text as one word for a shell: in double quotes when nothing inside them is special, which
    reads best, and quoted by shlex otherwise."""
    if not any(c in text for c in '"$`\\!'):
        return f'"{text}"'
    return shlex.quote(text)


def gsettings_argv(key: str) -> list[str]:
    return ["gsettings", "get", SCHEMA, key]


def gsettings_value(ctx, key: str) -> str | None:
    result = ctx.run(gsettings_argv(key), timeout=5)
    return result.text.strip() if result.ok else None


def inspect(ctx, section, cloud_mounts) -> dict | None:
    """Add a finding for each cloud drive the indexer reads; returns what was seen."""
    from deskcheck.model import Level, Row

    if not ctx.cfg["indexer"]["enabled"] or not cloud_mounts:
        return None
    indexers = ctx.procs.named(*PROCESSES)
    if not indexers:
        return {"running": False}
    recursive = gsettings_value(ctx, "index-recursive-directories")
    if recursive is None:
        return {"running": True, "settings": None}
    ignored_text = gsettings_value(ctx, "ignored-directories") or "[]"
    roots = indexed_roots(parse_strings(recursive), ctx.host.home)
    ignored = parse_strings(ignored_text)
    seen = {"running": True, "roots": [ctx.display(r) for r in roots], "ignored": ignored, "drives": []}
    errors = errors_recorded(ctx.host.home)
    exposed = []
    for mount in cloud_mounts:
        path = mount.path
        under = [root for root in roots if path == root or path.startswith(root.rstrip("/") + "/")]
        if not under or all(excluded(path, root, ignored) for root in under):
            continue
        name = os.path.basename(path.rstrip("/"))
        if not name:
            continue
        exposed.append((mount, name))
    all_names = list(dict.fromkeys(ignored + [name for _m, name in exposed]))
    listing = "[" + ", ".join("'" + item.replace("\\", "\\\\").replace("'", "\\'") + "'" for item in all_names) + "]"
    for mount, name in exposed:
        display = ctx.display(mount.point)
        watches = sum(p.watch_devs.get(mount.kernel_dev, 0) for p in indexers)
        evidence = []
        if watches:
            evidence.append(f"it holds {watches:,} file watches on it")
        if errors:
            evidence.append(f"{errors:,} files it failed to read are on record")
        message = (f"The desktop search indexer reads the cloud drive {display}, which can make the cloud "
                   "client download its files")
        message += f" ({'; '.join(evidence)})." if evidence else "."
        section.add(f"indexer.cloud:{display}", Level.NOTICE, message,
                    hint=f"Adding the folder name '{name}' to the folders the indexer ignores stops it "
                         "(the setting takes names, not paths).",
                    command=f"gsettings set {SCHEMA} ignored-directories {_shell_word(listing)}")
        section.rows.append(Row(Level.NOTICE, "search indexer", f"reads {display}"
                                + (f" ({watches:,} watches on it)" if watches else ""),
                                key=f"indexer.cloud:{display}"))
        seen["drives"].append({"mount": display, "watches": watches})
    seen["errors_recorded"] = errors
    return seen
