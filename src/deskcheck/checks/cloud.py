# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The cloud services: is each client running, is its drive or folder there and answering, is it
in step, and how full is its plan.

A client is found by itself when its program runs or starts with the session (an entry in
~/.config/autostart), and the settings may add any other with ``[[cloud]]``. The kinds pcloud
and dropbox are read in their own ways (see their modules). The kind command describes a plan
reached by a program rather than by a client, such as a Koofr drive used by another tool: its
``quota_command`` prints JSON with ``used`` and ``total`` in bytes, the form of
``rclone about REMOTE: --json``. Every other kind is a ready-made description of program names,
folder, status command and the names of conflicted copies, and the generic kind is described
entirely by the settings.
"""

from __future__ import annotations

import copy
import fnmatch
import json
import math
import os
import re

from deskcheck import fmt
from deskcheck.checks import dropbox, indexer, pcloud
from deskcheck.checks.disks import measure, silence_finding, trend_json
from deskcheck.history import fit
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.mounts import connection_started
from deskcheck.savings import tree_size

_DISABLED_AUTOSTART = re.compile(r"^\s*(?:Hidden\s*=\s*true|X-GNOME-Autostart-enabled\s*=\s*false)\s*$", re.I | re.M)

PRESETS: dict[str, dict] = {
    "pcloud": {"name": "pCloud", "processes": ["pcloud.bin", "pcloud"], "mount": "~/pCloudDrive",
               "caches": ["~/.pcloud/Cache"], "conflicts": ["*[[]conflicted[]]*"], "autostart": ["pcloud"]},
    "dropbox": {"name": "Dropbox", "processes": ["dropbox"], "folder": "~/Dropbox",
                "conflicts": ["*(*conflicted copy*)*"], "autostart": ["dropbox"]},
    "koofr": {"name": "Koofr", "processes": ["koofr"], "folder": "~/Koofr", "autostart": ["koofr"]},
    "nextcloud": {"name": "Nextcloud", "processes": ["nextcloud"], "folder": "~/Nextcloud",
                  "conflicts": ["*(conflicted copy*"], "autostart": ["nextcloud", "com.nextcloud.desktopclient"]},
    "owncloud": {"name": "ownCloud", "processes": ["owncloud"], "folder": "~/ownCloud",
                 "conflicts": ["*_conflict-*"], "autostart": ["owncloud"]},
    "megasync": {"name": "MEGA", "processes": ["megasync"], "folder": "~/MEGA", "autostart": ["megasync"]},
    "onedrive": {"name": "OneDrive", "processes": ["onedrive"], "folder": "~/OneDrive", "autostart": ["onedrive"]},
    "insync": {"name": "Insync", "processes": ["insync"], "status_command": ["insync", "get_status"],
               "autostart": ["insync"]},
    "syncthing": {"name": "Syncthing", "processes": ["syncthing"], "autostart": ["syncthing"]},
    "maestral": {"name": "Maestral", "processes": ["maestral_daemon", "maestral"],
                 "status_command": ["maestral", "status"], "autostart": ["maestral"]},
}
DEFAULT = {"name": "", "kind": "generic", "enabled": True, "processes": [], "folder": "", "mount": "",
           "status_command": [], "quota_command": [], "caches": [], "conflicts": [], "timeout": 0,
           "autostart": []}


def _autostart_names(home: str) -> set[str]:
    folder = os.path.join(home, ".config", "autostart")
    try:
        names = os.listdir(folder)
    except OSError:
        return set()
    out = set()
    for name in names:
        if not name.endswith(".desktop"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                text = handle.read(8192)
        except OSError:
            continue
        if _DISABLED_AUTOSTART.search(text):
            continue
        out.add(name[: -len(".desktop")].lower())
    return out


def specs(ctx) -> list[dict]:
    """The clients to look at: those found by themselves, merged with those of the settings."""
    out: list[dict] = []
    configured = ctx.cfg["cloud"]
    autostart = _autostart_names(ctx.host.home)
    taken = {(c.get("kind") or "generic") for c in configured if c.get("kind") in PRESETS}
    if ctx.cfg["clouds"]["autodetect"]:
        for kind, preset in PRESETS.items():
            if kind in taken:
                continue
            running = bool(ctx.procs.named(*preset["processes"]))
            starts = any(a == name or a.startswith(name) for a in autostart for name in preset.get("autostart", []))
            mounted = kind == "pcloud" and any(m.provider == "pcloud" for m in ctx.mounts.of_class("cloud"))
            if running or starts or mounted:
                spec = copy.deepcopy(DEFAULT)
                spec.update(copy.deepcopy(preset))
                spec.update({"kind": kind, "found": "running" if running else "autostart" if starts else "mounted"})
                out.append(spec)
    for entry in configured:
        spec = copy.deepcopy(DEFAULT)
        kind = entry.get("kind") or "generic"
        if kind in PRESETS:
            spec.update(copy.deepcopy(PRESETS[kind]))
        for key, value in entry.items():
            if value not in ("", [], 0, None) or key in ("enabled",):
                spec[key] = copy.deepcopy(value)
        spec["kind"] = kind
        spec["found"] = "settings"
        if not spec["name"]:
            spec["name"] = PRESETS.get(kind, {}).get("name", kind)
        same = [s for s in out if s["name"] == spec["name"] or (kind in PRESETS and s["kind"] == kind)]
        out = [s for s in out if s not in same]
        if spec["enabled"]:
            out.append(spec)
    return out


def _expand(ctx, path: str) -> str:
    return fmt.expand_home(path, ctx.host.home)


def _command_json(result) -> dict | None:
    text = result.text.strip()
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def check(ctx) -> Section:
    section = Section("clouds", "Cloud services")
    cfg = ctx.cfg["clouds"]
    found = specs(ctx)
    infos = []
    covered_mounts: set[bytes] = set()
    for spec in found:
        info = inspect_client(ctx, section, spec, covered_mounts)
        infos.append(info)
    for mount in ctx.mounts.of_class("cloud"):
        if mount.point in covered_mounts:
            continue
        infos.append(inspect_mount(ctx, section, mount))
    cloud_mounts = [m for m in ctx.mounts.of_class("cloud")]
    seen = indexer.inspect(ctx, section, cloud_mounts)
    watches = inspect_watches(ctx, section)
    section.data = {"clients": infos, "indexer": seen, "watches": watches}
    texts = [i["summary"] for i in infos if i.get("summary")]
    section.summary = [
        SummaryLine("Cloud services", ("cloud.",), "; ".join(texts) if texts else "no sync client found",
                    state="" if texts else "n/a"),
        SummaryLine("Search indexer", ("indexer.",),
                    "reads a cloud drive" if any(f.key.startswith("indexer.") for f in section.findings)
                    else ("leaves the cloud drives alone" if seen and seen.get("roots") is not None
                          else "not running or nothing to check"),
                    state="" if seen and seen.get("roots") is not None else "n/a"),
        SummaryLine("File watches", ("watches.",), watches.get("summary", "n/a") if watches else "n/a",
                    state="" if watches else "n/a"),
    ]
    del cfg
    return section


def _running_since(ctx, procs) -> float | None:
    if not procs:
        return None
    ticks = ctx.host.ticks()
    return ctx.host.boot() + min(p.start_ticks for p in procs) / ticks


def inspect_client(ctx, section, spec, covered) -> dict:
    name = spec["name"]
    kind = spec["kind"]
    cfg = ctx.cfg["clouds"]
    timeout = spec["timeout"] or cfg["timeout"]
    info = {"name": name, "kind": kind, "found": spec.get("found")}
    parts: list[str] = []
    brief: list[str] = []
    level = Level.OK
    quota_level = Level.OK
    before_findings = len(section.findings)
    procs = ctx.procs.named(*spec["processes"]) if spec["processes"] else []
    if kind == "dropbox":
        pid = dropbox.running_pid(ctx.host, ctx.procs)
        running = pid is not None
    else:
        running = bool(procs)
    since = _running_since(ctx, procs)
    if spec["processes"]:
        info["running"] = running
        if running:
            parts.append("running" + (f" since {fmt.when(since, ctx.now)}" if since else ""))
            brief.append("running")
        else:
            section.add(f"cloud.running:{name}", Level.WARNING, f"{name} is not running.",
                        hint="Start it from the menu of applications, or log out and in again.")
            parts.append("not running")
            brief.append("NOT running")
            level = Level.WARNING
    mount = None
    drive_since = None
    if kind == "pcloud":
        mount = next((m for m in ctx.mounts.of_class("cloud") if m.provider == "pcloud"), None)
    if mount is None and spec["mount"]:
        wanted = os.fsencode(_expand(ctx, spec["mount"]))
        mount = next((m for m in ctx.mounts.visible() if m.point == wanted), None)
        if mount is None:
            display = ctx.display(_expand(ctx, spec["mount"]))
            hint = "Its program may have failed to start the drive; restarting it usually helps."
            detail = ""
            if kind == "pcloud":
                cutoff = since if since is not None else ctx.now - cfg["log_hours"] * 3600
                failures = [e for e in pcloud.events(ctx.host.home) if e[1] == "mount" and e[0] >= cutoff]
                if not failures:
                    failures = [e for e in pcloud.events(ctx.host.home)
                                if e[1] == "mount" and e[0] >= ctx.now - cfg["log_hours"] * 3600]
                if failures:
                    detail = f" Its last attempt to start the drive failed at {fmt.when(failures[-1][0], ctx.now)}."
            if running or spec["found"] == "settings":
                section.add(f"cloud.mount:{display}", Level.WARNING,
                            f"The drive of {name} is not mounted at {display}.{detail}", hint=hint)
                level = max(level, Level.WARNING)
                parts.append(f"drive {display} not mounted")
                brief.append("drive not mounted")
    if mount is not None:
        covered.add(mount.point)
        display = ctx.display(mount.point)
        info["mount"] = display
        answer, status = ctx.statvfs(mount)
        if status == "ok":
            m = measure(answer)
            parts.append(f"drive {display} answers")
            brief.append("drive answers")
            info["mount_answers"] = True
            drive_since = connection_started(ctx.host, mount)
            if drive_since is not None:
                info["mount_started"] = drive_since
            if kind == "pcloud" and m["size"] > 0:
                quota_level = _quota(ctx, section, name, m["used"], m["size"], parts, brief, info)
                level = max(level, quota_level)
        else:
            silence_finding(section, ctx, mount, status, f"cloud.mount:{display}", display, critical=True)
            level = max(level, section.findings[-1].level)
            parts.append(f"drive {display} does not answer")
            brief.append("drive DOES NOT ANSWER")
            info["mount_answers"] = False
    if kind == "pcloud":
        level = max(level, _pcloud_log(ctx, section, name, since, parts, info, drive_since))
    if kind == "dropbox":
        level = max(level, _dropbox(ctx, section, name, running, parts, brief, info))
    elif spec["folder"]:
        folder = _expand(ctx, spec["folder"])
        info["folder"] = ctx.display(folder)
        resolved, safe = ctx.mounts.safe_resolve(folder)
        if safe:
            if os.path.isdir(resolved):
                parts.append(f"folder {ctx.display(folder)}")
            elif running:
                section.add(f"cloud.folder:{name}", Level.NOTICE,
                            f"The folder {ctx.display(folder)} of {name} is missing.")
                level = max(level, Level.NOTICE)
    if spec["status_command"]:
        result = ctx.run(spec["status_command"], timeout=timeout)
        line = result.first_line() or result.describe()
        info["status"] = line
        if result.ok:
            parts.append(f"status: {line}")
            brief.append(line[:40])
        else:
            section.add(f"cloud.status:{name}", Level.NOTICE, f"{name} reports: {result.describe()}.")
            level = max(level, Level.NOTICE)
            parts.append(f"status: {result.describe()}")
    if spec["quota_command"]:
        result = ctx.run(spec["quota_command"], timeout=timeout)
        data = _command_json(result)
        try:
            used, total = float(data["used"]), float(data["total"])
        except (TypeError, KeyError, ValueError):
            used = total = None
        valid_quota = (used is not None and total is not None
                       and math.isfinite(used) and math.isfinite(total) and total > 0 and used >= 0)
        if not valid_quota:
            why = result.describe() if not result.ok else "no valid used and total in its answer"
            section.add(f"cloud.quota:{name}", Level.NOTICE, f"The space of {name} could not be read ({why}).")
            level = max(level, Level.NOTICE)
            parts.append("plan unknown")
        else:
            quota_level = _quota(ctx, section, name, used, total, parts, brief, info)
            level = max(level, quota_level)
    caches = []
    for cache in spec["caches"]:
        folder = _expand(ctx, cache)
        resolved = ctx.mounts.touchable(folder)
        if resolved is not None and os.path.isdir(resolved):
            size, complete = tree_size(resolved, budget=1.0)
            caches.append({"path": ctx.display(folder), "size": size, "complete": complete})
            parts.append(f"cache {fmt.size(size)}{'' if complete else ' or more'}")
    info["caches"] = caches
    conflicts = (ctx.shared.get("conflicts") or {}).get(name)
    if conflicts:
        count = conflicts.get("count", 0)
        info["conflicts"] = conflicts
        if count:
            examples = conflicts.get("examples") or []
            section.add(f"cloud.conflicts:{name}", Level.NOTICE,
                        f"{name} holds {fmt.plural(count, 'conflicted copy', 'conflicted copies')}"
                        + (f", such as {examples[0]}" if examples else "") + ".",
                        hint="Each is a second version of a file changed in two places; keep the right one.")
            level = max(level, Level.NOTICE)
            parts.append(f"{fmt.plural(count, 'conflicted copy', 'conflicted copies')}")
    row_keys = tuple(f.key for f in section.findings[before_findings:]) or (f"cloud.running:{name}",)
    meter = (info["plan_used_pct"], quota_level) if "plan_used_pct" in info else None
    extra = {"parts": list(parts)}
    if meter is not None:
        extra["plan_meter"] = (info["plan_used_pct"], quota_level,
                               f"plan {fmt.size(info['plan_used'])} of {fmt.size(info['plan_total'])}")
    section.rows.append(Row(level, name, "; ".join(parts) if parts else "found", keys=row_keys,
                            meter=meter if len(parts) == 1 else None, extra=extra))
    section.brief.append(Row(level, name, ", ".join(brief) if brief else "found", keys=row_keys, meter=meter))
    info["summary"] = f"{name} " + (", ".join(brief) if brief else "found")
    info["level"] = level.lower
    return info


def _quota(ctx, section, name, used, total, parts, brief, info) -> Level:
    cfg = ctx.cfg["clouds"]
    pct = 100.0 * used / total if total else 0.0
    info.update({"plan_used": int(used), "plan_total": int(total), "plan_used_pct": round(pct, 2)})
    key = f"cloud.quota:{name}"
    level = ctx.graded(key, pct, cfg["quota_notice_pct"], cfg["quota_warning_pct"], cfg["quota_critical_pct"], 1)
    text = f"plan {fmt.pct(pct)} ({fmt.size(used)} of {fmt.size(total)})"
    parts.append(text)
    brief.append(text)
    if level > Level.OK:
        section.add(key, level, f"The plan of {name} is {fmt.pct(pct)} full: {fmt.size(used)} of {fmt.size(total)}.",
                    hint="Empty its trash online, or move what you no longer need off it.")
    hkey = f"cloud:{name}"
    if ctx.state.writable:
        ctx.history.record([(hkey, name, total, used, max(0.0, total - used))], ctx.now)
    elif not ctx.history.loaded:
        ctx.history.load()
    disks = ctx.cfg["disks"]
    trend = fit(ctx.history.series.get(hkey, []), disks["trend_days"], disks["trend_min_hours"],
                disks["trend_min_growth_gib"] * (1 << 30))
    info["trend"] = trend_json(trend)
    if trend.state == "growing" and trend.days_to_full is not None:
        parts.append(f"growing {fmt.rate(trend.slope)}, full in {fmt.days_phrase(trend.days_to_full)}")
        fkey = f"cloud.fill:{name}"
        fill = ctx.graded_low(fkey, trend.days_to_full, disks["fill_notice_days"], disks["fill_warning_days"],
                              disks["fill_critical_days"], margin=2)
        info["trend"]["level"] = fill.lower
        if fill > Level.OK:
            section.add(fkey, fill, f"The plan of {name} will be full in "
                        f"{fmt.days_phrase(trend.days_to_full)} at the pace of the last "
                        f"{disks['trend_days']:g} days ({fmt.rate(trend.slope)}).")
            level = max(level, fill)
    return level


def _pcloud_log(ctx, section, name, since, parts, info, drive_since=None) -> Level:
    hours = ctx.cfg["clouds"]["log_hours"]
    events = pcloud.events(ctx.host.home)
    start = since if since is not None else ctx.now - hours * 3600
    recent = [e for e in events if e[0] >= start]
    asked = [e for e in recent if e[1] == "login"]
    # The log keeps errors only, so a good login leaves no line to cancel the one that asked for it. A
    # client can start its drive only after it has logged in: a drive that answers and was made after
    # a request shows that the request was met. The log gives whole seconds, hence the second of margin.
    login = [e for e in asked if drive_since is None or drive_since < e[0] + 1]
    met = [e for e in asked if e not in login]
    offline = [e for e in recent if e[1] == "offline" and e[0] >= ctx.now - hours * 3600]
    info["log"] = {"since": start, "login_problems": len(login), "login_met": len(met),
                   "offline_spells": len(offline), "drive_start_failures": sum(1 for e in recent if e[1] == "mount")}
    level = Level.OK
    if login:
        section.add(f"cloud.login:{name}", Level.WARNING,
                    f"{name} asked for a new login at {fmt.when(login[-1][0], ctx.now)}; until then it does not "
                    "synchronise.", hint="Open its window and sign in again.")
        level = Level.WARNING
    elif met:
        parts.append(f"its request for a login at {fmt.when(met[-1][0], ctx.now)} was met when the drive started "
                     f"at {fmt.when(drive_since, ctx.now)}")
    if offline:
        times = fmt.plural(len(offline), "time")
        section.add(f"cloud.offline:{name}", Level.NOTICE,
                    f"{name} went offline at {fmt.when(offline[-1][0], ctx.now)} ({times} in the last "
                    f"{hours:g} hours); its log does not say when it came back.")
        level = max(level, Level.NOTICE)
    if not login and not met and not offline:
        parts.append("its log shows no problem" + (" since it started" if since else ""))
    return level


def _dropbox(ctx, section, name, running, parts, brief, info) -> Level:
    level = Level.OK
    folders = dropbox.folders(ctx.host.home)
    info["folders"] = [ctx.display(f) for f in folders]
    sock = os.path.join(ctx.host.home, ".dropbox", "command_socket")
    if running:
        try:
            ok, reply = dropbox.ask(sock, "get_dropbox_status", timeout=2.0)
            status = ", ".join(reply.get("status", [])) if ok else "; ".join(reply.get("problems", []))
            status = status or ("Idle" if ok else "no answer")
            info["status"] = status
            if ok and status.lower().startswith(("up to date", "idle")):
                parts.append(f"status: {status}")
                brief.append(status.lower())
            else:
                section.add(f"cloud.status:{name}", Level.NOTICE, f"{name} says: {status}.")
                level = Level.NOTICE
                parts.append(f"status: {status}")
                brief.append(status[:40])
            linked_ok, link = dropbox.ask(sock, "needs_link", timeout=2.0)
            if linked_ok and link.get("link_url"):
                section.add(f"cloud.login:{name}", Level.WARNING, f"{name} is not linked to an account.",
                            hint="Open Dropbox and sign in.")
                level = Level.WARNING
        except dropbox.DropboxSilent:
            section.add(f"cloud.status:{name}", Level.WARNING, f"{name} runs but does not answer on its socket.",
                        hint="Restart it: dropbox stop, then dropbox start.")
            level = Level.WARNING
            info["status"] = "no answer"
        except OSError as err:
            info["status"] = f"socket: {err.strerror or err}"
            parts.append("status unknown")
    last = dropbox.last_sync(ctx.host.home)
    if last:
        info["last_sync"] = last
        parts.append(f"last file synchronised {fmt.when(last, ctx.now)}")
    for folder in folders:
        resolved, safe = ctx.mounts.safe_resolve(folder)
        if safe and not os.path.isdir(resolved) and running:
            section.add(f"cloud.folder:{name}", Level.WARNING,
                        f"The folder {ctx.display(folder)} of {name} is missing.")
            level = max(level, Level.WARNING)
    sizes = (ctx.shared.get("folder_sizes") or {})
    for folder in folders:
        size = sizes.get(folder)
        if size:
            parts.append(f"{ctx.display(folder)} takes {fmt.size(size)} on this disk")
    return level


def inspect_mount(ctx, section, mount) -> dict:
    display = ctx.display(mount.point)
    provider = mount.provider or "cloud"
    answer, status = ctx.statvfs(mount)
    info = {"name": f"{provider} drive", "kind": "mount", "mount": display, "provider": provider}
    if status == "ok":
        level = Level.OK
        source = fmt.safe(mount.source)
        text = f"{provider} drive of {source} answers" if source else f"{provider} drive answers"
        info["mount_answers"] = True
    else:
        silence_finding(section, ctx, mount, status, f"cloud.mount:{display}", display, critical=True)
        level = section.findings[-1].level
        text = f"{provider} drive does not answer"
        info["mount_answers"] = False
    section.rows.append(Row(level, display, text, key=f"cloud.mount:{display}"))
    section.brief.append(Row(level, display, text, key=f"cloud.mount:{display}"))
    info["summary"] = f"{display} {'answers' if level == Level.OK else 'does not answer'}"
    info["level"] = level.lower
    return info


def inspect_watches(ctx, section) -> dict | None:
    cfg = ctx.cfg["watches"]

    def limit(name):
        try:
            return int((ctx.host.read_text("proc", "sys", "fs", "inotify", name, default="") or "").strip())
        except ValueError:
            return None

    max_instances, max_watches = limit("max_user_instances"), limit("max_user_watches")
    if not max_instances or not max_watches:
        return None
    instances, watches = ctx.procs.instances, ctx.procs.watches
    out = {"instances": instances, "max_instances": max_instances, "watches": watches, "max_watches": max_watches}
    short = {"instances": max_instances, "watches": max_watches}
    for kind, used, top in (("instances", instances, max_instances), ("watches", watches, max_watches)):
        if 100.0 * used / top >= cfg["notice_pct"]:
            short[kind] = top * 4
    raise_both = (f"printf 'fs.inotify.max_user_instances = {short['instances']}\\n"
                  f"fs.inotify.max_user_watches = {short['watches']}\\n' | sudo tee /etc/sysctl.d/60-inotify.conf "
                  "&& sudo sysctl --system")
    parts = []
    meters = []
    level = Level.OK
    for kind, used, top, attr in (("instances", instances, max_instances, "instances"),
                                  ("watches", watches, max_watches, "watches")):
        pct = 100.0 * used / top
        key = f"watches.{kind}"
        step = ctx.graded(key, pct, cfg["notice_pct"], cfg["warning_pct"], None, margin=2)
        heavy = ctx.procs.top_by(attr, limit=3)
        users = fmt.join_words([
            f"{comm} {total:,}" + (f" ({n} processes)" if n > 1 else "")
            for comm, total, n in heavy
        ])
        word = "watch instances" if kind == "instances" else "file watches"
        parts.append(f"{word} {used:,} of {top:,} ({fmt.pct(pct)})")
        meters.append((word, pct, step, f"{used:,} of {top:,}", key))
        out[f"{kind}_pct"] = round(pct, 1)
        if step > Level.OK:
            detail = f"; the most: {users}" if users else ""
            section.add(key, step, f"Your programs use {used:,} of the {top:,} {word} the system allows "
                        f"({fmt.pct(pct)}){detail}.",
                        hint="Sync clients and editors stop noticing changes when they run out; the limit "
                             "can be raised (this needs your password).",
                        command=raise_both)
            level = max(level, step)
    section.rows.append(Row(level, "file watches", "; ".join(parts), keys=("watches.instances", "watches.watches"),
                            extra={"watch_meters": meters}))
    out["summary"] = "; ".join(parts)
    return out


def match_any(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)
