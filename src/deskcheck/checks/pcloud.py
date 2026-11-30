# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""pCloud Drive, judged by its present state and by its own log.

The client mounts its drive through FUSE (source ``pCloud.fs``, at ~/pCloudDrive by default),
and the size of that mount is the plan of the account, so the use of the plan is read from the
probe of the mount. Its database is locked while it runs and is never opened. Its log
(~/.config/pcloud/logs/main.log, then main.old.log) keeps warnings and errors only, one line
each, ``[YYYY-MM-DD HH:MM:SS.mmm] [level] text`` in local time. A failure to start the drive
appears there about once a day even when the drive comes up, so it counts only while the drive
is missing; login problems and offline spells count only after the client last started. A request
for a login is judged together with the drive: the log says nothing of a good login, so the check
in cloud.py counts the request as met when the drive began after it.
"""

from __future__ import annotations

import os
import re
import time

LINE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\]\s+\[(\w+)\]\s+(.*)$")
LOGIN = ("No valid token found", "Bad Login Token", "LOGIN_REQUIRED")
OFFLINE = ("Status: Offline", "Drive is now offline")
MOUNT_FAILED = ("Failed to start filesystem", "Filesystem mount failed", "Detected stale pCloudDrive mount")
TAIL = 256 * 1024


def _tail(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    if size > TAIL:
        text = text.split("\n", 1)[-1]
    return text


def events(home: str) -> list[tuple[float, str, str]]:
    """The (time, kind, text) of the lines that matter, oldest first."""
    folder = os.path.join(home, ".config", "pcloud", "logs")
    out = []
    for name in ("main.old.log", "main.log"):
        for line in _tail(os.path.join(folder, name)).splitlines():
            match = LINE.match(line)
            if not match:
                continue
            try:
                moment = time.mktime(time.strptime(match.group(1), "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            text = match.group(3).strip()
            if any(word in text for word in LOGIN):
                kind = "login"
            elif any(word in text for word in OFFLINE):
                kind = "offline"
            elif any(word in text for word in MOUNT_FAILED):
                kind = "mount"
            else:
                continue
            out.append((moment, kind, text))
    out.sort()
    return out
