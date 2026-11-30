# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""How recent the backups are.

Each backup is an item of the settings, ``[[backup]]``, with the trace it leaves: a file, a
folder (whose newest entry counts) or a shell pattern of files, or else a command printing the
time of the last backup (a number of seconds since 1970 or an ISO 8601 date). A trace on a
mount that may hang is looked at by a child process, like the disks.
"""

from __future__ import annotations

import datetime as dt
import glob
import os
import re

from deskcheck import fmt
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.probe import Job, Prober


def _parse_time(text: str) -> float | None:
    text = text.strip()
    if re.fullmatch(r"\d{9,11}(\.\d+)?", text):
        return float(text)
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment.timestamp()
    return moment.timestamp()


def newest_local(pattern: str) -> tuple[float | None, str | None, int]:
    names = glob.glob(pattern) if any(c in pattern for c in "*?[") else [pattern]
    best: tuple[float, str] | None = None
    for name in names:
        try:
            st = os.stat(name)
        except OSError:
            continue
        if os.path.isdir(name):
            try:
                with os.scandir(name) as entries:
                    for entry in entries:
                        try:
                            moment = entry.stat(follow_symlinks=False).st_mtime
                        except OSError:
                            continue
                        if best is None or moment > best[0]:
                            best = (moment, entry.path)
            except OSError:
                continue
        elif best is None or st.st_mtime > best[0]:
            best = (st.st_mtime, name)
    return (best[0], best[1], len(names)) if best else (None, None, len(names))


def local_place(ctx, path: str) -> str | None:
    """The path to look at in this process, or None when the look must go to a child process:
    the path, with its links resolved, lies on a mount that may hang, a listing of it would meet
    such a mount point, or a pattern could match one."""
    if any(c in path for c in "*?["):
        static = []
        for part in path.split("/"):
            if any(c in part for c in "*?["):
                break
            static.append(part)
        prefix = "/".join(static) or "/"
        resolved = ctx.mounts.touchable(prefix)
        if resolved is None:
            return None
        return resolved + path[len(prefix):]
    return ctx.mounts.touchable(path)


def check(ctx) -> Section:
    section = Section("backups", "Backups")
    items = ctx.cfg["backup"]
    summary = SummaryLine("Backups", ("backups.",), "")
    section.summary = [summary]
    if not items:
        summary.state, summary.text = "n/a", "none described in the settings"
        section.data = {"backups": []}
        return section
    data = []
    texts = []
    remote_jobs: dict[int, Job] = {}
    local_paths: dict[int, str | None] = {}
    for idx, item in enumerate(items):
        if item["path"]:
            path = fmt.expand_home(item["path"], ctx.host.home)
            local = local_place(ctx, path)
            local_paths[idx] = local
            if local is None:
                # The trace lies on a mount that may hang, or a pattern could meet one: a child looks.
                remote_jobs[idx] = Job(tag=f"backup:{item['name']}", op="newest", paths=[os.fsencode(path)])
    if remote_jobs:
        Prober(ctx.state if ctx.state.writable else None, timeout=ctx.cfg["general"]["probe_timeout"],
               proc_root=ctx.host.path("proc")).run(list(remote_jobs.values()))
    for idx, item in enumerate(items):
        name = item["name"]
        moment, where = None, None
        how = ""
        if item["path"]:
            local = local_paths.get(idx)
            if local is not None:
                moment, where, _count = newest_local(local)
                how = "newest file"
            else:
                job = remote_jobs[idx]
                answer = job.answer(0) or {}
                moment, where = answer.get("mtime"), answer.get("path")
                how = "newest file"
                if job.stuck_since is not None or job.answer(0) is None:
                    how = "no answer from its mount"
        else:
            result = ctx.run(item["command"], timeout=ctx.cfg["general"]["command_timeout"])
            moment = _parse_time(result.first_line()) if result.ok else None
            how = "its command" if result.ok else f"its command failed ({result.describe()})"
        key = f"backups.age:{name}"
        info = {"name": name, "newest": moment, "where": ctx.display(where) if where else None,
                "max_age_hours": item["max_age_hours"], "critical_age_hours": item["critical_age_hours"]}
        if moment is None:
            level = Level.WARNING
            text = f"no trace found ({how})"
            section.add(key, level, f"No trace of the backup {name} was found ({how}).",
                        hint="Check that it runs, and the path or command in the settings.")
        else:
            age = (ctx.now - float(moment)) / 3600
            info["age_hours"] = round(age, 1)
            level = ctx.graded(key, age, None, item["max_age_hours"], item["critical_age_hours"])
            text = f"last {fmt.when(float(moment), ctx.now)}, {fmt.duration(age * 3600)} ago " \
                   f"(allowed {fmt.duration(item['max_age_hours'] * 3600)})"
            if level > Level.OK:
                section.add(key, level, f"The last backup {name} is {fmt.duration(age * 3600)} old "
                            f"({fmt.when(float(moment), ctx.now)}).", hint="Check that it still runs.")
        section.rows.append(Row(level, name, text, key=key))
        section.brief.append(Row(level, name, f"last {fmt.when(float(moment), ctx.now)}" if moment else "no trace",
                                 key=key))
        texts.append(f"{name} {text.split(' (')[0]}")
        data.append(info)
    section.data = {"backups": data}
    summary.text = "; ".join(texts)
    return section
