# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Dropbox, asked through its own local socket.

The Dropbox daemon answers questions on the Unix socket ~/.dropbox/command_socket, the one its
command ``dropbox status`` uses. A request is the name of a command on one line, one line per
argument (``key<TAB>value``) and the line ``done``; the reply starts with ``ok`` (or anything
else on failure), then ``key<TAB>value...`` lines, then ``done``. Only four questions that
change nothing are ever sent: ``get_dropbox_status``, ``needs_link``,
``icon_overlay_file_status`` and ``get_ignore_set``. Some commands whose names sound harmless
change things (``get_public_link`` creates a link on the server), so no other command is
allowed.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import time
import urllib.parse

READ_ONLY = {"get_dropbox_status", "needs_link", "icon_overlay_file_status", "get_ignore_set"}
MAX_REPLY = 64 * 1024
MAX_LINES = 40


class DropboxSilent(Exception):
    """The daemon accepted the question but did not answer in time."""


def ask(path: str, command: str, args: dict[str, str] | None = None, timeout: float = 2.0) -> tuple[bool, dict]:
    """Send one read-only question; returns (ok, reply). Raises OSError when there is no daemon
    listening, and DropboxSilent when it does not answer in time."""
    if command not in READ_ONLY:
        raise ValueError(f"{command} is not one of the read-only questions")
    lines = [command] + [f"{key}\t{value}" for key, value in (args or {}).items()] + ["done", ""]
    request = "\n".join(lines).encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(path)
            sock.sendall(request)
        except TimeoutError:
            raise DropboxSilent()
        buffer = b""
        deadline = time.monotonic() + timeout
        while True:
            if b"\ndone\n" in b"\n" + buffer or len(buffer) > MAX_REPLY or buffer.count(b"\n") > MAX_LINES:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DropboxSilent()
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                raise DropboxSilent()
            if not chunk:
                break
            buffer += chunk
    text = buffer.decode("utf-8", "replace").split("\n")
    if not text or not text[0]:
        raise DropboxSilent()
    ok = text[0] == "ok"
    reply: dict = {} if ok else {"problems": []}
    for line in text[1:]:
        if line == "done":
            break
        if ok:
            parts = line.split("\t")
            reply[parts[0]] = parts[1:]
        else:
            reply["problems"].append(line)
    return ok, reply


def folders(home: str) -> list[str]:
    """The synchronised folders named in ~/.dropbox/info.json (personal and business)."""
    try:
        with open(os.path.join(home, ".dropbox", "info.json"), encoding="utf-8") as handle:
            info = json.load(handle)
    except (OSError, ValueError):
        return []
    out = []
    for account in ("personal", "business"):
        entry = info.get(account) if isinstance(info, dict) else None
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            out.append(entry["path"])
    return out


def running_pid(host, procs) -> int | None:
    """The daemon's process, from its pid file, checked against /proc/PID/comm."""
    try:
        with open(os.path.join(host.home, ".dropbox", "dropbox.pid"), encoding="ascii") as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        pid = None
    if pid is not None:
        comm = (host.read_text("proc", str(pid), "comm", default="") or "").strip()
        if comm == "dropbox":
            return pid
    found = procs.named("dropbox")
    return found[0].pid if found else None


def last_sync(home: str) -> float | None:
    """The time of the newest event in the daemon's sync history, read without writing."""
    base = os.path.join(home, ".dropbox")
    try:
        instances = sorted(name for name in os.listdir(base) if name.startswith("instance"))
    except OSError:
        return None
    newest = None
    for name in instances:
        path = os.path.join(base, name, "sync_history.db")
        if not os.path.exists(path):
            continue
        try:
            connection = sqlite3.connect(f"file:{urllib.parse.quote(path)}?mode=ro", uri=True, timeout=1)
            try:
                row = connection.execute("SELECT max(timestamp) FROM sync_history").fetchone()
            finally:
                connection.close()
            value = float(row[0]) if row and row[0] else None
        except (sqlite3.Error, TypeError, ValueError):
            continue
        if value is not None:
            newest = value if newest is None else max(newest, value)
    return newest
