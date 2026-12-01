# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The disks: their use, their inodes, their forecast, and the mounts that do not answer."""

from __future__ import annotations

import fnmatch
import os

from deskcheck import fmt
from deskcheck.history import fit
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.mounts import Mount, dedupe

GIB = 1 << 30
ENOTCONN = 107
FORECAST_MIN_SIZE = 8 * GIB  # a small partition such as /boot/efi is judged by its percentage alone


def _uuids(host) -> dict[str, str]:
    """The filesystem identifier of each device, so that the history survives a renamed device."""
    folder = host.path("dev", "disk", "by-uuid")
    out: dict[str, str] = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        try:
            target = os.readlink(os.path.join(folder, name))
        except OSError:
            continue
        out[os.path.basename(target)] = name
    return out


def _pool(name: str, members: list[Mount]) -> Mount:
    """A stand-in mount for a ZFS pool, holding its mounted datasets."""
    first = min(members, key=lambda m: len(m.point))
    pool = Mount(mount_id=first.mount_id, parent_id=first.parent_id, major=first.major, minor=first.minor,
                 root=first.root, point=first.point, options=first.options, fstype="zpool", source=name,
                 super_options=[], klass="local")
    pool.points = [m.point for m in members]
    pool.members = members  # type: ignore[attr-defined]
    return pool


def _pool_statvfs(ctx, pool: Mount) -> tuple[dict | None, str]:
    """The pool's use: the sum of what its mounted datasets hold, plus the free space they share."""
    used = 0
    free = None
    files = ffree = 0
    for member in pool.members:  # type: ignore[attr-defined]
        answer, status = ctx.statvfs(member)
        if status != "ok":
            return answer, status
        frsize = int(answer.get("frsize") or 0)
        used += (int(answer.get("blocks") or 0) - int(answer.get("bfree") or 0)) * frsize
        free = max(free or 0, int(answer.get("bavail") or 0) * frsize)
        files += int(answer.get("files") or 0)
        ffree += int(answer.get("ffree") or 0)
    free = free or 0
    return ({"frsize": 1, "blocks": used + free, "bfree": free, "bavail": free, "files": files, "ffree": ffree,
             "flag": 0}, "ok")


def history_key(host, mount: Mount, uuids: dict[str, str]) -> str:
    if mount.fstype == "zpool":
        return f"disk:zpool:{mount.source}"
    if mount.source.startswith("/dev/"):
        try:
            device = os.path.basename(os.path.realpath(host.path(mount.source)))
        except OSError:
            device = os.path.basename(mount.source)
        if device in uuids:
            return f"disk:{uuids[device]}"
    return f"disk:{mount.fstype}:{mount.source}:{mount.path}"


def measure(answer: dict) -> dict:
    frsize = int(answer.get("frsize") or 0)
    size = int(answer.get("blocks") or 0) * frsize
    free = int(answer.get("bfree") or 0) * frsize
    avail = int(answer.get("bavail") or 0) * frsize
    used = max(0, size - free)
    pct = 100.0 * used / (used + avail) if used + avail > 0 else 0.0
    files = int(answer.get("files") or 0)
    ffree = int(answer.get("ffree") or 0)
    ipct = 100.0 * (files - ffree) / files if files > 0 else None
    return {"size": size, "used": used, "avail": avail, "pct": pct, "inodes_pct": ipct,
            "readonly": bool(int(answer.get("flag") or 0) & os.ST_RDONLY)}


def silence_finding(section: Section, ctx, mount: Mount, status: str, key: str, display: str,
                    critical: bool) -> None:
    """What to say about a mount that did not answer its probe."""
    level = Level.CRITICAL if critical else Level.WARNING
    dead = Level.CRITICAL if mount.klass != "removable" else Level.WARNING
    if status == "stuck":
        job, _index = ctx.jobs[mount.point]
        since = fmt.when(job.stuck_since, ctx.now) if job.stuck_since else "an earlier run"
        section.add(key, level, f"{display} has not answered since {since}; deskcheck sends it no new "
                    "question until the one still waiting returns.",
                    hint="The program serving this mount may hang; restarting it, or the machine, frees it.")
    elif status == "silent":
        section.add(key, level, f"{display} did not answer within "
                    f"{ctx.cfg['general']['probe_timeout']:g} s.",
                    hint="The program serving this mount may hang or the network may be down.")
    elif status == f"errno:{ENOTCONN}":
        tool = "fusermount3" if ctx.host.program("fusermount3") else "fusermount"
        section.add(key, dead, f"{display} is a dead mount: the program that served it has "
                    "stopped, and every access to it fails.",
                    hint="Unmount it, then start its program again.",
                    command=f"{tool} -uz {fmt.shell_path(mount.point, ctx.host.home)}")
    elif status.startswith("errno:"):
        number = int(status.split(":", 1)[1])
        section.add(key, level, f"{display} answered with an error ({os.strerror(number)}).")
    else:
        section.add(key, level, f"{display} could not be asked ({status}).")


def check(ctx) -> Section:
    cfg = ctx.cfg["disks"]
    section = Section("disks", "Disks")
    ignore = cfg["ignore"]
    uuids = _uuids(ctx.host)
    entries = []
    forecast_targets: list[tuple[str, str, Row, dict, float]] = []
    measured: list[dict] = []
    candidates = dedupe(ctx.mounts.of_class("local", "removable", "memory"))
    pools: dict[str, list[Mount]] = {}
    for mount in candidates:
        if mount.fstype == "zfs":
            pools.setdefault(mount.source.split("/", 1)[0], []).append(mount)
    candidates = [m for m in candidates if m.fstype != "zfs"]
    candidates += [_pool(name, members) for name, members in pools.items()]
    for mount in candidates:
        display = f"pool {mount.source}" if mount.fstype == "zpool" else ctx.display(mount.point)
        if any(fnmatch.fnmatchcase(mount.path, pattern) or fnmatch.fnmatchcase(display, pattern)
               for pattern in ignore):
            continue
        answer, status = _pool_statvfs(ctx, mount) if mount.fstype == "zpool" else ctx.statvfs(mount)
        if status != "ok":
            akey = f"disks.answer:{display}"
            silence_finding(section, ctx, mount, status, akey, display,
                            critical=mount.klass == "local")
            section.rows.append(Row(section.findings[-1].level, display, section.findings[-1].message, key=akey))
            measured.append({"mount": display, "fstype": mount.fstype, "class": mount.klass, "answered": False})
            continue
        m = measure(answer)
        info = {"mount": display, "points": [ctx.display(p) for p in mount.points], "fstype": mount.fstype,
                "class": mount.klass, "answered": True, "size": m["size"], "used": m["used"],
                "available": m["avail"], "used_pct": round(m["pct"], 2),
                "inodes_pct": None if m["inodes_pct"] is None else round(m["inodes_pct"], 2),
                "readonly": m["readonly"] or mount.readonly}
        level = Level.OK
        key = f"disks.usage:{display}"
        row_keys = [key]
        if not info["readonly"] and m["size"] > 0:
            level = ctx.graded(key, m["pct"], cfg["notice_pct"], cfg["warning_pct"], cfg["critical_pct"], margin=2)
            free_gib = m["avail"] / GIB
            if cfg["critical_free_gib"] > 0 and m["size"] >= 10 * cfg["critical_free_gib"] * GIB:
                floor = ctx.graded_low(key, free_gib, None, None, cfg["critical_free_gib"], margin=0.25)
                level = max(level, floor)
            if cfg["warning_free_gib"] > 0 and m["size"] >= 10 * cfg["warning_free_gib"] * GIB:
                floor = ctx.graded_low(key, free_gib, None, cfg["warning_free_gib"], None, margin=0.5)
                level = max(level, floor)
            if mount.klass == "removable":
                level = min(level, Level.NOTICE)
        text = (f"{fmt.size(m['used'])} of {fmt.size(m['size'])} used ({fmt.pct(m['pct'])}), "
                f"{fmt.size(m['avail'])} free")
        if info["readonly"]:
            text += ", read-only"
        if level > Level.OK:
            section.add(key, level, f"{display} is {fmt.pct(m['pct'])} full: {fmt.size(m['avail'])} free "
                        f"of {fmt.size(m['size'])}.",
                        hint="deskcheck --free list shows what can be freed safely." if mount.klass == "local" else "")
        row_level = level
        if m["inodes_pct"] is not None and not info["readonly"]:
            ikey = f"disks.inodes:{display}"
            row_keys.append(ikey)
            ilevel = ctx.graded(ikey, m["inodes_pct"], cfg["inode_notice_pct"], cfg["inode_warning_pct"], None, 2)
            if ilevel > Level.OK:
                section.add(ikey, ilevel, f"{display} has used {fmt.pct(m['inodes_pct'])} of its inodes "
                            "(the number of files it can hold).")
                text += f"; inodes {fmt.pct(m['inodes_pct'])}"
                row_level = max(row_level, ilevel)
        label = display + ("" if mount.klass == "local" else f" ({mount.klass})")
        row = Row(row_level, label, f"{mount.fstype:<6} {text}", keys=tuple(row_keys),
                  meter=(m["pct"], level) if m["size"] > 0 else None,
                  extra={"fstype": mount.fstype, "used": m["used"], "size": m["size"], "avail": m["avail"],
                         "pct": m["pct"], "readonly": info["readonly"],
                         "inodes_text": f"inodes {fmt.pct(m['inodes_pct'])}" if "; inodes " in text else ""})
        section.rows.append(row)
        if mount.klass == "local" and not info["readonly"] and m["size"] >= FORECAST_MIN_SIZE:
            hkey = history_key(ctx.host, mount, uuids)
            entries.append((hkey, display, m["size"], m["used"], m["avail"]))
            forecast_targets.append((hkey, display, row, info, m["avail"]))
            info["history_key"] = hkey
        measured.append(info)
    if ctx.state.writable:
        ctx.history.record(entries, ctx.now)
    elif not ctx.history.loaded:
        ctx.history.load()
    for hkey, display, row, info, avail in forecast_targets:
        trend = fit(ctx.history.series.get(hkey, []), cfg["trend_days"], cfg["trend_min_hours"],
                    cfg["trend_min_growth_gib"] * GIB)
        info["trend"] = trend_json(trend)
        row.more.append(trend_text(trend, cfg))
        if trend.state == "growing" and trend.days_to_full is not None:
            fkey = f"disks.fill:{display}"
            level = ctx.graded_low(fkey, trend.days_to_full, cfg["fill_notice_days"],
                                   cfg["fill_warning_days"], cfg["fill_critical_days"], margin=2)
            info["trend"]["level"] = level.lower
            if level > Level.OK:
                section.add(fkey, level,
                            f"{display} will be full in {fmt.days_phrase(trend.days_to_full)} at the pace of "
                            f"the last {cfg['trend_days']:g} days ({fmt.rate(trend.slope)}).",
                            hint="deskcheck --free list shows what can be freed safely.")
                row.level = max(row.level or Level.OK, level)
                row.keys = (*row.keys, fkey)
        else:
            level = Level.OK
        if trend.pace is not None and trend.pace >= 256 * (1 << 20):
            pace_days = avail / trend.pace
            if pace_days < cfg["fill_critical_days"] and level < Level.CRITICAL:
                bkey = f"disks.burst:{display}"
                section.add(bkey, Level.WARNING,
                            f"{display} grew by {fmt.size(trend.pace)} in the last 24 hours; at that pace it "
                            f"is full in {fmt.days_phrase(pace_days)}.",
                            hint="deskcheck --scan shows which folders grew.")
                row.more.append(f"24-hour burst: +{fmt.size(trend.pace)}/day, full in {fmt.days_phrase(pace_days)}")
                row.level = max(row.level or Level.OK, Level.WARNING)
                row.keys = (*row.keys, bkey)
    other = []
    for mount in dedupe(ctx.mounts.of_class("network", "fuse")):
        display = ctx.display(mount.point)
        if any(fnmatch.fnmatchcase(mount.path, p) or fnmatch.fnmatchcase(display, p) for p in ignore):
            continue
        answer, status = ctx.statvfs(mount)
        if status == "ok":
            m = measure(answer)
            ro = m["readonly"] or mount.readonly
            section.rows.append(Row(Level.OK, f"{display} ({mount.klass})",
                                    f"{mount.fstype:<6} answers; {fmt.size(m['used'])} of {fmt.size(m['size'])} used",
                                    meter=(m["pct"], Level.OK) if m["size"] > 0 else None,
                                    extra={"fstype": mount.fstype, "used": m["used"], "size": m["size"],
                                           "avail": m["avail"], "pct": m["pct"], "readonly": ro, "inodes_text": ""}))
            other.append({"mount": display, "fstype": mount.fstype, "class": mount.klass, "answered": True,
                          "size": m["size"], "used": m["used"], "available": m["avail"]})
        else:
            akey = f"disks.answer:{display}"
            silence_finding(section, ctx, mount, status, akey, display, critical=False)
            section.rows.append(Row(section.findings[-1].level, f"{display} ({mount.klass})",
                                    section.findings[-1].message, key=akey))
            other.append({"mount": display, "fstype": mount.fstype, "class": mount.klass, "answered": False})
    section.data = {"filesystems": measured, "other_mounts": other}
    local_rows = [i for i in measured if i.get("class") == "local" and i.get("answered")]
    usage = ", ".join(f"{i['mount']} {fmt.pct(i['used_pct'])}" for i in local_rows)
    inodes_text = ", ".join(f"{i['mount']} {fmt.pct(i['inodes_pct'])}" for i in local_rows
                            if i.get("inodes_pct") is not None)
    growth_text = growth_summary(measured, cfg)
    section.summary = [
        SummaryLine("Disk space", ("disks.usage", "disks.answer"),
                    f"{usage} (notice {cfg['notice_pct']:g}, warning {cfg['warning_pct']:g}, "
                    f"critical {cfg['critical_pct']:g} %)" if usage else "no local disk measured",
                    state="" if usage else "n/a"),
        SummaryLine("Inodes", ("disks.inodes",), inodes_text or "n/a", state="" if inodes_text else "n/a"),
        SummaryLine("Disk growth", ("disks.fill", "disks.burst"), growth_text,
                    state="" if growth_text != "n/a" else "n/a"),
    ]
    for info in local_rows:
        brief = f"{fmt.size(info['used'])} of {fmt.size(info['size'])}, {fmt.size(info['available'])} free"
        trend = info.get("trend") or {}
        if trend.get("state") == "growing" and trend.get("days_to_full") is not None:
            brief += f"; full in {fmt.days_phrase(trend['days_to_full'])}"
        elif trend.get("state") in ("steady", "shrinking"):
            brief += f"; {trend['state']}"
        mount_findings = [f for f in section.findings if ":" in f.key and f.key.split(":", 1)[1] == info["mount"]]
        level = max((f.level for f in mount_findings), default=Level.OK)
        section.brief.append(Row(level, info["mount"], brief, keys=tuple(f.key for f in mount_findings),
                                 meter=(info["used_pct"], level)))
    return section


def trend_json(trend) -> dict:
    return {"state": trend.state, "samples": trend.samples, "span_hours": round(trend.span_hours, 1),
            "slope_bytes_per_day": None if trend.slope is None else round(trend.slope),
            "pace_24h_bytes_per_day": None if trend.pace is None else round(trend.pace),
            "days_to_full": None if trend.days_to_full is None else round(trend.days_to_full, 1)}


def trend_text(trend, cfg) -> str:
    window = f"{cfg['trend_days']:g} days"
    if trend.state == "none":
        return "forecast: no measurement yet"
    if trend.state == "collecting":
        return (f"forecast: collecting measurements ({fmt.plural(trend.samples, 'measurement')} over "
                f"{fmt.duration(trend.span_hours * 3600)}; it needs 3 over {cfg['trend_min_hours']:g} hours)")
    if trend.state == "growing":
        text = f"growing {fmt.rate(trend.slope)} over the last {window}"
        if trend.days_to_full is not None:
            text += f"; full in {fmt.days_phrase(trend.days_to_full)}"
        return text
    if trend.state == "shrinking":
        return f"shrinking {fmt.rate(-trend.slope)} over the last {window}"
    return f"steady over the last {window}"


def growth_summary(measured: list[dict], cfg) -> str:
    parts = []
    for info in measured:
        trend = info.get("trend")
        if not trend:
            continue
        if trend["state"] == "growing" and trend.get("days_to_full") is not None:
            parts.append(f"{info['mount']} full in {fmt.days_phrase(trend['days_to_full'])}")
        else:
            parts.append(f"{info['mount']} {trend['state']}")
    if not parts:
        return "n/a"
    return ", ".join(parts) + f" (notice below {cfg['fill_notice_days']:g} days)"
