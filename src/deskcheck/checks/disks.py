# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The disks: their use, their inodes, their forecast, and the mounts that do not answer."""

from __future__ import annotations

import fnmatch
import os

from deskcheck import config, fmt
from deskcheck.history import fit
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.mounts import (
    Mount,
    dedupe,
    device_labels,
    device_name,
    device_uuids,
    display_label,
    matches_disk_spec,
    norm_mount,
    read_fstab,
)

GIB = 1 << 30
ENOTCONN = 107
FORECAST_MIN_SIZE = 8 * GIB  # a small partition such as /boot/efi is judged by its percentage alone
_GLOB_CHARS = set("*?[")


def _uuids(host) -> dict[str, str]:
    """The filesystem identifier of each device, so that the history survives a renamed device."""
    return device_uuids(host)


def _swap_devices(host) -> set[str]:
    out: set[str] = set()
    for line in (host.read_text("proc", "swaps", default="") or "").splitlines()[1:]:
        parts = line.split()
        if parts and parts[0].startswith("/dev/"):
            try:
                out.add(os.path.basename(os.path.realpath(host.path(parts[0]))))
            except OSError:
                out.add(os.path.basename(parts[0]))
    return out


def _sysfs_unmounted(host, mounted_devs: set[str], mounted_uuids: set[str]) -> list[dict]:
    """Fallback list of unmounted local block devices when UDisks2 is unavailable."""
    uuids = device_uuids(host)
    labels = device_labels(host)
    swaps = _swap_devices(host)
    out: list[dict] = []
    for dev in sorted(set(uuids) | set(labels)):
        if not dev or dev.startswith(("loop", "zram", "ram", "sr")):
            continue
        if dev in mounted_devs or dev in swaps:
            continue
        uuid = uuids.get(dev, "")
        if uuid and uuid.lower() in mounted_uuids:
            continue
        if not os.path.exists(host.path("sys", "class", "block", dev)):
            continue
        raw_sectors = (host.read_text("sys", "class", "block", dev, "size", default="") or "").strip()
        try:
            size = int(raw_sectors) * 512 if raw_sectors else 0
        except ValueError:
            size = 0
        out.append({
            "device": f"/dev/{dev}",
            "name": dev,
            "fstype": "",
            "label": labels.get(dev, ""),
            "uuid": uuid,
            "size": size,
        })
    return out


def discover_unmounted(ctx) -> list[dict]:
    """Unmounted local filesystems: missing /etc/fstab entries, required [[disk]] rules and
    (when ``--all-disks`` or ``--disk`` is active) unmounted partitions on attached drives."""
    from deskcheck.checks import drives as drives_check

    mounted_points = {norm_mount(m.path) for m in ctx.mounts.visible() if m.klass not in ("pseudo", "appimage")}
    mounted_devs = ctx.mounts.mounted_devices(ctx.host)
    uuids = device_uuids(ctx.host)
    mounted_uuids = {uuids[d].lower() for d in mounted_devs if d in uuids}

    block_items: list[dict] = []
    want_blocks = ctx.all_disks or bool(ctx.disk_filter)
    fstab_entries = [
        e for e in read_fstab(ctx.host)
        if e.point not in mounted_points
        and not (e.device and os.path.basename(e.device) in mounted_devs)
        and not (e.uuid and e.uuid.lower() in mounted_uuids)
    ]
    if want_blocks or fstab_entries:
        udisks_list = drives_check.udisks_filesystems(ctx) if ctx.cfg["drives"]["enabled"] else None
        if udisks_list is not None:
            for item in udisks_list:
                if item["mounted"] or item["name"] in mounted_devs:
                    continue
                if item["uuid"] and item["uuid"].lower() in mounted_uuids:
                    continue
                block_items.append(item)
        else:
            block_items = _sysfs_unmounted(ctx.host, mounted_devs, mounted_uuids)

    consumed: set[int] = set()
    records: list[dict] = []

    for entry in fstab_entries:
        matched_idx: int | None = None
        for idx, blk in enumerate(block_items):
            if idx in consumed:
                continue
            if (entry.device and os.path.basename(entry.device) == blk["name"]) or (
                entry.uuid and blk["uuid"] and entry.uuid.lower() == blk["uuid"].lower()
            ) or (entry.label and blk["label"] and entry.label.lower() == blk["label"].lower()):
                matched_idx = idx
                break
        if matched_idx is not None:
            blk = block_items[matched_idx]
            consumed.add(matched_idx)
            records.append({
                "point": entry.point,
                "display": ctx.display(entry.point),
                "device": blk["device"],
                "label": blk["label"] or entry.label,
                "uuid": blk["uuid"] or entry.uuid,
                "fstype": blk["fstype"] if entry.fstype == "auto" and blk["fstype"] else entry.fstype,
                "size": blk["size"],
                "attached": True,
                "in_fstab": True,
                "noauto": entry.noauto,
                "nofail": entry.nofail,
                "automount": entry.automount,
                "required_cfg": False,
            })
        else:
            records.append({
                "point": entry.point,
                "display": ctx.display(entry.point),
                "device": entry.device,
                "label": entry.label,
                "uuid": entry.uuid,
                "fstype": entry.fstype,
                "size": 0,
                "attached": entry.attached,
                "in_fstab": True,
                "noauto": entry.noauto,
                "nofail": entry.nofail,
                "automount": entry.automount,
                "required_cfg": False,
            })

    if want_blocks:
        for idx, blk in enumerate(block_items):
            if idx in consumed:
                continue
            records.append({
                "point": "",
                "display": blk["device"],
                "device": blk["device"],
                "label": blk["label"],
                "uuid": blk["uuid"],
                "fstype": blk["fstype"],
                "size": blk["size"],
                "attached": True,
                "in_fstab": False,
                "noauto": False,
                "nofail": False,
                "automount": False,
                "required_cfg": False,
            })

    # Any [[disk]] rule marked required = true with a concrete mount point that is neither mounted
    # nor listed in /etc/fstab still appears as a missing required disk.
    known_points = mounted_points | {r["point"] for r in records if r["point"]}
    for rule in ctx.cfg["disk"]:
        want_mount = (rule.get("mount") or "").strip()
        if not rule.get("required") or not want_mount or any(ch in want_mount for ch in _GLOB_CHARS):
            continue
        point = norm_mount(fmt.expand_home(want_mount, ctx.host.home))
        if point in known_points:
            continue
        known_points.add(point)
        records.append({
            "point": point,
            "display": ctx.display(point),
            "device": "",
            "label": (rule.get("label") or "").strip(),
            "uuid": "",
            "fstype": "",
            "size": 0,
            "attached": False,
            "in_fstab": False,
            "noauto": False,
            "nofail": False,
            "automount": False,
            "required_cfg": True,
        })

    return records


def _candidates(ctx) -> list[Mount]:
    candidates = dedupe(ctx.mounts.of_class("local", "removable", "memory"))
    pools: dict[str, list[Mount]] = {}
    for mount in candidates:
        if mount.fstype == "zfs":
            pools.setdefault(mount.source.split("/", 1)[0], []).append(mount)
    candidates = [m for m in candidates if m.fstype != "zfs"]
    candidates += [_pool(name, members) for name, members in pools.items()]
    return candidates


def available_disks(ctx) -> list[dict]:
    """Every disk a ``--disk`` selector can name: mounted filesystems, ZFS pools and unmounted disks."""
    out: list[dict] = []
    for mount in _candidates(ctx):
        is_pool = mount.fstype == "zpool"
        display = f"pool {mount.source}" if is_pool else ctx.display(mount.point)
        dev_base = "" if is_pool else device_name(ctx.host, mount)
        out.append({
            "point": "" if is_pool else mount.path,
            "display": display,
            "label": mount.label,
            "device": f"/dev/{dev_base}" if dev_base else "",
            "pool": mount.source if is_pool else "",
        })
    for mount in dedupe(ctx.mounts.of_class("network", "fuse")):
        out.append({
            "point": mount.path,
            "display": ctx.display(mount.point),
            "label": mount.label,
            "device": "",
            "pool": "",
        })
    for item in discover_unmounted(ctx):
        out.append({
            "point": item["point"],
            "display": item["display"],
            "label": item["label"],
            "device": item["device"],
            "pool": "",
        })
    return out


def _matches_any(specs: list[str], *, point: str = "", display: str = "", label: str = "",
                 device: str = "", pool: str = "") -> bool:
    return any(
        matches_disk_spec(spec, point=point, display=display, label=label, device=device, pool=pool)
        for spec in specs
    )


def _disk_hint(ctx, mount: Mount, display: str, home_mount: Mount | None) -> str:
    if mount.klass != "local":
        return ""
    if mount.path == "/" or (home_mount is not None and mount.point == home_mount.point):
        return "deskcheck --free list shows what can be freed safely."
    if mount.path == "/boot" or mount.path.startswith("/boot/"):
        return "Old kernels can be removed with sudo apt-get autoremove --purge."
    target = mount.label or display
    return (f"deskcheck --disk {fmt.shell_path(target, ctx.host.home)} --section folders "
            f"shows the largest folders on {display}.")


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
    home_mount = ctx.mounts.locate(ctx.host.home)
    entries = []
    forecast_targets: list[tuple[str, str, Row, dict, float, dict, Mount]] = []
    measured: list[dict] = []
    evaluated_disks: set[str] = set()
    candidates = _candidates(ctx)
    for mount in candidates:
        is_pool = mount.fstype == "zpool"
        display = f"pool {mount.source}" if is_pool else ctx.display(mount.point)
        dev_base = "" if is_pool else device_name(ctx.host, mount)
        dev_path = f"/dev/{dev_base}" if dev_base else ""
        pool_name = mount.source if is_pool else ""
        dcfg = config.disk_settings(ctx.cfg, mount="" if is_pool else mount.path, display=display, label=mount.label)
        if ctx.disk_filter:
            if not _matches_any(ctx.disk_filter, point="" if is_pool else mount.path, display=display,
                                label=mount.label, device=dev_path, pool=pool_name):
                continue
        else:
            if dcfg["ignore_disk"] or any(
                fnmatch.fnmatchcase(mount.path, pattern)
                or fnmatch.fnmatchcase(display, pattern)
                or (mount.label and fnmatch.fnmatchcase(mount.label, pattern))
                for pattern in ignore
            ):
                continue
        evaluated_disks.add(display)
        answer, status = _pool_statvfs(ctx, mount) if is_pool else ctx.statvfs(mount)
        if status != "ok":
            akey = f"disks.answer:{display}"
            silence_finding(section, ctx, mount, status, akey, display,
                            critical=mount.klass == "local")
            row_lbl = display_label(display, mount.label, mount.klass)
            section.rows.append(Row(section.findings[-1].level, row_lbl, section.findings[-1].message, key=akey))
            measured.append({"mount": display, "label": mount.label or None, "fstype": mount.fstype,
                             "class": mount.klass, "answered": False})
            continue
        m = measure(answer)
        info = {"mount": display, "label": mount.label or None, "points": [ctx.display(p) for p in mount.points],
                "fstype": mount.fstype, "class": mount.klass, "answered": True, "size": m["size"], "used": m["used"],
                "available": m["avail"], "used_pct": round(m["pct"], 2),
                "inodes_pct": None if m["inodes_pct"] is None else round(m["inodes_pct"], 2),
                "readonly": m["readonly"] or mount.readonly}
        level = Level.OK
        key = f"disks.usage:{display}"
        row_keys = [key]
        if not info["readonly"] and m["size"] > 0:
            level = ctx.graded(key, m["pct"], dcfg["notice_pct"], dcfg["warning_pct"], dcfg["critical_pct"], margin=2)
            free_gib = m["avail"] / GIB
            if dcfg["critical_free_gib"] > 0 and m["size"] >= 10 * dcfg["critical_free_gib"] * GIB:
                floor = ctx.graded_low(key, free_gib, None, None, dcfg["critical_free_gib"], margin=0.25)
                level = max(level, floor)
            if dcfg["warning_free_gib"] > 0 and m["size"] >= 10 * dcfg["warning_free_gib"] * GIB:
                floor = ctx.graded_low(key, free_gib, None, dcfg["warning_free_gib"], None, margin=0.5)
                level = max(level, floor)
            if mount.klass == "removable":
                level = min(level, Level.NOTICE)
        text = (f"{fmt.size(m['used'])} of {fmt.size(m['size'])} used ({fmt.pct(m['pct'])}), "
                f"{fmt.size(m['avail'])} free")
        if info["readonly"]:
            text += ", read-only"
        if level > Level.OK:
            who = display_label(display, mount.label, "local") if mount.label else display
            section.add(key, level, f"{who} is {fmt.pct(m['pct'])} full: {fmt.size(m['avail'])} free "
                        f"of {fmt.size(m['size'])}.",
                        hint=_disk_hint(ctx, mount, display, home_mount))
        row_level = level
        if m["inodes_pct"] is not None and not info["readonly"]:
            ikey = f"disks.inodes:{display}"
            row_keys.append(ikey)
            ilevel = ctx.graded(ikey, m["inodes_pct"], dcfg["inode_notice_pct"], dcfg["inode_warning_pct"], None, 2)
            if ilevel > Level.OK:
                who = display_label(display, mount.label, "local") if mount.label else display
                section.add(ikey, ilevel, f"{who} has used {fmt.pct(m['inodes_pct'])} of its inodes "
                            "(the number of files it can hold).")
                text += f"; inodes {fmt.pct(m['inodes_pct'])}"
                row_level = max(row_level, ilevel)
        label = display_label(display, mount.label, mount.klass)
        row = Row(row_level, label, f"{mount.fstype:<6} {text}", keys=tuple(row_keys),
                  meter=(m["pct"], level) if m["size"] > 0 else None,
                  extra={"fstype": mount.fstype, "used": m["used"], "size": m["size"], "avail": m["avail"],
                         "pct": m["pct"], "readonly": info["readonly"], "fs_label": mount.label,
                         "inodes_text": f"inodes {fmt.pct(m['inodes_pct'])}" if "; inodes " in text else ""})
        section.rows.append(row)
        if mount.klass == "local" and not info["readonly"] and m["size"] >= FORECAST_MIN_SIZE:
            hkey = history_key(ctx.host, mount, uuids)
            entries.append((hkey, display, m["size"], m["used"], m["avail"]))
            forecast_targets.append((hkey, display, row, info, m["avail"], dcfg, mount))
            info["history_key"] = hkey
        measured.append(info)
    if ctx.state.writable:
        ctx.history.record(entries, ctx.now)
    elif not ctx.history.loaded:
        ctx.history.load()
    for hkey, display, row, info, avail, dcfg, mount in forecast_targets:
        trend = fit(ctx.history.series.get(hkey, []), dcfg["trend_days"], dcfg["trend_min_hours"],
                    dcfg["trend_min_growth_gib"] * GIB)
        info["trend"] = trend_json(trend)
        row.more.append(trend_text(trend, dcfg))
        if trend.state == "growing" and trend.days_to_full is not None:
            fkey = f"disks.fill:{display}"
            level = ctx.graded_low(fkey, trend.days_to_full, dcfg["fill_notice_days"],
                                   dcfg["fill_warning_days"], dcfg["fill_critical_days"], margin=2)
            info["trend"]["level"] = level.lower
            if level > Level.OK:
                who = display_label(display, mount.label, "local") if mount.label else display
                section.add(fkey, level,
                            f"{who} will be full in {fmt.days_phrase(trend.days_to_full)} at the pace of "
                            f"the last {dcfg['trend_days']:g} days ({fmt.rate(trend.slope)}).",
                            hint=_disk_hint(ctx, mount, display, home_mount))
                row.level = max(row.level or Level.OK, level)
                row.keys = (*row.keys, fkey)
        else:
            level = Level.OK
        if trend.pace is not None and trend.pace >= 256 * (1 << 20):
            pace_days = avail / trend.pace
            if pace_days < dcfg["fill_critical_days"] and level < Level.CRITICAL:
                bkey = f"disks.burst:{display}"
                who = display_label(display, mount.label, "local") if mount.label else display
                section.add(bkey, Level.WARNING,
                            f"{who} grew by {fmt.size(trend.pace)} in the last 24 hours; at that pace it "
                            f"is full in {fmt.days_phrase(pace_days)}.",
                            hint="deskcheck --scan shows which folders grew.")
                row.more.append(f"24-hour burst: +{fmt.size(trend.pace)}/day, full in {fmt.days_phrase(pace_days)}")
                row.level = max(row.level or Level.OK, Level.WARNING)
                row.keys = (*row.keys, bkey)

    other = []
    for mount in dedupe(ctx.mounts.of_class("network", "fuse")):
        display = ctx.display(mount.point)
        if ctx.disk_filter:
            if not _matches_any(ctx.disk_filter, point=mount.path, display=display, label=mount.label):
                continue
        elif any(fnmatch.fnmatchcase(mount.path, p) or fnmatch.fnmatchcase(display, p) for p in ignore):
            continue
        evaluated_disks.add(display)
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

    shown_unmounted: list[dict] = []
    for item in discover_unmounted(ctx):
        display = item["display"]
        dcfg = config.disk_settings(ctx.cfg, mount=item["point"], display=display, label=item["label"],
                                    allow_unknown_label=not item["attached"])
        if ctx.disk_filter:
            if not _matches_any(ctx.disk_filter, point=item["point"], display=display,
                                label=item["label"], device=item["device"]):
                continue
        else:
            if dcfg["ignore_disk"] or any(
                (item["point"] and fnmatch.fnmatchcase(item["point"], pat))
                or fnmatch.fnmatchcase(display, pat)
                or (item["label"] and fnmatch.fnmatchcase(item["label"], pat))
                for pat in ignore
            ):
                continue
        is_required = bool(
            item["required_cfg"]
            or dcfg["required"]
            or (item["in_fstab"] and not item["noauto"] and not item["automount"]
                and (not item["nofail"] or item["attached"]))
        )
        is_nofail_absent = bool(
            item["in_fstab"] and item["nofail"] and not item["noauto"] and not item["automount"]
            and not item["attached"] and not is_required
        )
        if not (is_required or ctx.all_disks or ctx.disk_filter):
            continue
        evaluated_disks.add(display)
        ukey = f"disks.unmounted:{display}"
        who = display_label(display, item["label"], "local") if item["label"] else display
        details: list[str] = []
        if item["size"]:
            details.append(fmt.size(item["size"]))
        if item["point"] and item["device"]:
            details.append(item["device"])
        if item["noauto"]:
            details.append("noauto")
        elif item["automount"]:
            details.append("automount")
        elif item["nofail"] and not item["attached"]:
            details.append("nofail, not attached")
        elif not item["attached"]:
            details.append("not attached")
        state_word = "not mounted" if (item["in_fstab"] or item["required_cfg"] or dcfg["required"]) else "unmounted"
        row_text = state_word + (f" ({'; '.join(details)})" if details else "")
        row_level: Level | None = None
        if is_required:
            row_level = Level.WARNING
            where_txt = "listed in /etc/fstab" if item["in_fstab"] else "marked required in the settings"
            attach_txt = f" Its device {item['device']} is attached." if (item["attached"] and item["device"]) else (
                " Its device is not attached." if not item["attached"] else ""
            )
            hint = (f"Check the drive or run sudo mount {fmt.shell_path(item['point'], ctx.host.home)}."
                    if item["point"] else "Check the drive connection and mount it.")
            section.add(ukey, Level.WARNING, f"{who} is {where_txt} but is not mounted.{attach_txt}", hint=hint)
        elif is_nofail_absent:
            row_level = Level.NOTICE
            section.add(ukey, Level.NOTICE,
                        f"{who} is listed in /etc/fstab with nofail and is not attached.",
                        hint="Connect the drive if you expect it to be mounted.")
        row_label = display_label(display, item["label"], "local")
        section.rows.append(Row(
            row_level,
            row_label,
            f"{(item['fstype'] or '-'):<6} {row_text}",
            key=ukey if row_level is not None else "",
            extra={"fstype": item["fstype"] or "-", "unmounted": True, "fs_label": item["label"],
                   "size": item["size"], "detail": row_text},
        ))
        shown_unmounted.append({
            "mount": item["point"] or None,
            "device": item["device"] or None,
            "label": item["label"] or None,
            "fstype": item["fstype"] or None,
            "size": item["size"] or None,
            "attached": item["attached"],
            "in_fstab": item["in_fstab"],
            "required": is_required,
            "noauto": item["noauto"],
            "nofail": item["nofail"],
        })
        if row_level is not None or ctx.all_disks or ctx.disk_filter:
            brief_lbl = row_label if len(row_label) <= 18 else display
            brief_body = row_text if brief_lbl == row_label or not item["label"] else f"{item['label']}; {row_text}"
            section.brief.append(Row(row_level, brief_lbl, brief_body, key=ukey if row_level is not None else ""))

    ctx.shared["evaluated_disks"] = evaluated_disks
    section.data = {"filesystems": measured, "other_mounts": other, "unmounted": shown_unmounted}
    local_rows = [i for i in measured if i.get("class") == "local" and i.get("answered")]
    data_disks = [i for i in local_rows if i.get("size", 0) >= FORECAST_MIN_SIZE]
    meta_parts: list[str] = []
    if len(data_disks) >= 2:
        total_size = sum(i["size"] for i in data_disks)
        total_avail = sum(i["available"] for i in data_disks)
        meta_parts.append(f"{len(data_disks)} disks · {fmt.size(total_avail)} free of {fmt.size(total_size)}")
    if shown_unmounted:
        meta_parts.append(fmt.plural(len(shown_unmounted), "unmounted"))
    section.meta = " · ".join(meta_parts)

    usage = ", ".join(f"{i['mount']} {fmt.pct(i['used_pct'])}" for i in local_rows)
    unm_summary = ", ".join(
        f"{u['mount'] or u['device']} not mounted" for u in shown_unmounted if u["required"] or u["in_fstab"]
    )
    space_text = ", ".join(p for p in (usage, unm_summary) if p)
    inodes_text = ", ".join(f"{i['mount']} {fmt.pct(i['inodes_pct'])}" for i in local_rows
                            if i.get("inodes_pct") is not None)
    growth_text = growth_summary(measured, cfg)
    section.summary = [
        SummaryLine("Disk space", ("disks.usage", "disks.answer", "disks.unmounted"),
                    f"{space_text} (notice {cfg['notice_pct']:g}, warning {cfg['warning_pct']:g}, "
                    f"critical {cfg['critical_pct']:g} %)" if usage else (
                        space_text or "no local disk measured"),
                    state="" if space_text else "n/a"),
        SummaryLine("Inodes", ("disks.inodes",), inodes_text or "n/a", state="" if inodes_text else "n/a"),
        SummaryLine("Disk growth", ("disks.fill", "disks.burst"), growth_text,
                    state="" if growth_text != "n/a" else "n/a"),
    ]
    brief_local: list[Row] = []
    for info in local_rows:
        brief = f"{fmt.size(info['used'])} of {fmt.size(info['size'])}, {fmt.size(info['available'])} free"
        trend = info.get("trend") or {}
        if trend.get("state") == "growing" and trend.get("days_to_full") is not None:
            brief += f"; full in {fmt.days_phrase(trend['days_to_full'])}"
        elif trend.get("state") in ("steady", "shrinking"):
            brief += f"; {trend['state']}"
        mount_findings = [f for f in section.findings if ":" in f.key and f.key.split(":", 1)[1] == info["mount"]]
        level = max((f.level for f in mount_findings), default=Level.OK)
        full_lbl = display_label(info["mount"], info.get("label") or "", "local")
        if len(full_lbl) <= 18:
            brief_lbl = full_lbl
        else:
            brief_lbl = info["mount"]
            if info.get("label"):
                brief = f"{info['label']}; {brief}"
        brief_local.append(Row(level, brief_lbl, brief, keys=tuple(f.key for f in mount_findings),
                               meter=(info["used_pct"], level)))
    section.brief = brief_local + section.brief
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
