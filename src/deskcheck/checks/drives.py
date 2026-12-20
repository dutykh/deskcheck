# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The health of the drives, read through UDisks2 without a password.

One call to UDisks2 lists every drive with its properties; an NVMe drive is then asked once
more for its SMART attributes (wear, spare capacity, media errors, data written), which needs
no password either. A SATA drive is read from its properties only, so that it is never woken
from sleep. UDisks2 gives temperatures in kelvin.
"""

from __future__ import annotations

import json
import os
import re

from deskcheck import fmt
from deskcheck.machine import short_hash
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.mounts import LOCAL_TYPES, display_label, matches_disk_spec, read_fstab

UD = "org.freedesktop.UDisks2"
DRIVE = f"{UD}.Drive"
NVME = f"{UD}.NVMe.Controller"
ATA = f"{UD}.Drive.Ata"
BLOCK = f"{UD}.Block"
FS = f"{UD}.Filesystem"
_UNSET = object()
WARNINGS = {
    "spare": "the spare capacity is below its threshold",
    "temperature": "the temperature is beyond its limit",
    "degraded": "its reliability is degraded by media errors",
    "readonly": "it has turned read-only",
    "volatile_mem": "its volatile memory backup has failed",
    "pmr_readonly": "its persistent memory has turned read-only",
}


def _unwrap(value):
    """busctl writes a variant as {"type": ..., "data": ...}; this takes the data out."""
    if isinstance(value, dict) and set(value) == {"type", "data"}:
        return _unwrap(value["data"])
    if isinstance(value, dict):
        return {k: _unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unwrap(v) for v in value]
    return value


def _bytes_text(value) -> str:
    if isinstance(value, list):
        return bytes(v for v in value if isinstance(v, int)).rstrip(b"\0").decode("utf-8", "replace")
    return str(value or "")


MANAGED = ["busctl", "--system", "--json=short", "call", UD, "/org/freedesktop/UDisks2",
           "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"]


def managed_objects(ctx) -> dict | None:
    cached = ctx.shared.get("_udisks", _UNSET)
    if cached is not _UNSET:
        return cached
    if not ctx.host.program("busctl"):
        ctx.shared["_udisks"] = None
        return None
    result = ctx.run(MANAGED, timeout=10)
    if not result.ok:
        ctx.shared["_udisks"] = None
        return None
    try:
        data = json.loads(result.stdout)
        objects = data["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        ctx.shared["_udisks"] = None
        return None
    parsed = {path: _unwrap(ifaces) for path, ifaces in objects.items()}
    ctx.shared["_udisks"] = parsed
    return parsed


def smart_attributes(ctx, path: str) -> dict:
    result = ctx.run(["busctl", "--system", "--allow-interactive-authorization=no", "--json=short", "call", UD,
                      path, NVME, "SmartGetAttributes", "a{sv}", "0"], timeout=10)
    if not result.ok:
        return {}
    try:
        data = json.loads(result.stdout)
        return _unwrap(data["data"][0])
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


def _celsius(kelvin) -> float | None:
    try:
        value = float(kelvin) - 273.15
    except (TypeError, ValueError):
        return None
    return value if -30 < value < 150 else None


def _block_index(objects: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    by_device: dict[str, dict] = {}
    by_path: dict[str, dict] = {}
    for path, ifaces in objects.items():
        block = ifaces.get(BLOCK)
        if block:
            by_device[_bytes_text(block.get("Device"))] = block
            by_path[path] = block
    return by_device, by_path


def _drives_of_mounts(ctx, objects: dict) -> dict[str, list[dict]]:
    """For each drive, the mounted filesystems it holds, through LUKS and LVM."""
    by_device, by_path = _block_index(objects)
    out: dict[str, list[dict]] = {}
    for mount in ctx.mounts.of_class("local", "removable"):
        if not mount.source.startswith("/dev/"):
            continue
        try:
            name = os.path.basename(os.path.realpath(ctx.host.path(mount.source)))
        except OSError:
            continue
        shown = ctx.display(mount.point)
        entry = {"display": shown, "path": mount.path, "label": mount.label, "device": f"/dev/{name}"}
        for drive in _drives_of_block(ctx, name, by_device, by_path, depth=0):
            mounts_list = out.setdefault(drive, [])
            if not any(m["display"] == shown for m in mounts_list):
                mounts_list.append(entry)
    return out


def udisks_filesystems(ctx, objects: dict | None = None) -> list[dict] | None:
    """Local filesystem block devices reported by UDisks2, with their backing drives."""
    if objects is None:
        objects = managed_objects(ctx)
    if objects is None:
        return None
    by_device, by_path = _block_index(objects)
    out: list[dict] = []
    for path, ifaces in sorted(objects.items()):
        if "/block_devices/" not in path:
            continue
        block = ifaces.get(BLOCK)
        if not block:
            continue
        device = _bytes_text(block.get("Device"))
        name = os.path.basename(device)
        if not name or name.startswith(("loop", "zram", "ram", "sr")):
            continue
        usage = str(block.get("IdUsage") or "")
        fstype = str(block.get("IdType") or "")
        if usage != "filesystem" or fstype not in LOCAL_TYPES:
            continue
        fs = ifaces.get(FS) or {}
        mount_points = [mp for mp in (_bytes_text(raw) for raw in (fs.get("MountPoints") or [])) if mp]
        drives_set = _drives_of_block(ctx, name, by_device, by_path, depth=0)
        size_raw = block.get("Size")
        try:
            size = int(size_raw) if size_raw is not None else 0
        except (TypeError, ValueError):
            size = 0
        out.append({
            "device": device,
            "name": name,
            "fstype": fstype,
            "label": str(block.get("IdLabel") or "").strip(),
            "uuid": str(block.get("IdUUID") or "").strip(),
            "size": size,
            "mounted": bool(mount_points),
            "mount_points": mount_points,
            "drives": sorted(drives_set),
        })
    return out


def _unmounted_of_drives(ctx, objects: dict) -> dict[str, list[dict]]:
    """For each drive, the unmounted local filesystems it holds."""
    mounted_devs = ctx.mounts.mounted_devices(ctx.host)
    fstab_by_dev: dict[str, str] = {}
    fstab_by_uuid: dict[str, str] = {}
    for entry in read_fstab(ctx.host):
        if entry.device:
            fstab_by_dev[os.path.basename(entry.device)] = entry.point
        if entry.uuid:
            fstab_by_uuid[entry.uuid.lower()] = entry.point
    out: dict[str, list[dict]] = {}
    for item in udisks_filesystems(ctx, objects) or []:
        if item["mounted"] or item["name"] in mounted_devs:
            continue
        fstab_point = fstab_by_dev.get(item["name"]) or fstab_by_uuid.get(item["uuid"].lower(), "")
        rec = {**item, "fstab_point": fstab_point}
        for drive in item["drives"]:
            out.setdefault(drive, []).append(rec)
    return out


def _drives_of_block(ctx, name: str, by_device: dict, by_path: dict, depth: int) -> set[str]:
    if depth > 8:
        return set()
    block = by_device.get(f"/dev/{name}")
    found: set[str] = set()
    if block:
        drive = block.get("Drive") or "/"
        if drive != "/":
            return {drive}
        backing = block.get("CryptoBackingDevice") or "/"
        if backing != "/" and backing in by_path:
            device = _bytes_text(by_path[backing].get("Device"))
            found |= _drives_of_block(ctx, os.path.basename(device), by_device, by_path, depth + 1)
    try:
        slaves = os.listdir(ctx.host.path("sys", "class", "block", name, "slaves"))
    except OSError:
        slaves = []
    for slave in slaves:
        found |= _drives_of_block(ctx, slave, by_device, by_path, depth + 1)
    return found


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "drive"


def check(ctx) -> Section:
    cfg = ctx.cfg["drives"]
    section = Section("drives", "Drives")
    summary = SummaryLine("Drive health", ("drives.",), "")
    section.summary = [summary]
    if not cfg["enabled"]:
        summary.state, summary.text = "off", "switched off in the settings"
        return section
    if not ctx.host.program("busctl"):
        summary.state, summary.text = "n/a", "busctl is not installed, so UDisks2 cannot be asked"
        section.notes.append("drive health: busctl is not installed, so UDisks2 cannot be asked")
        return section
    objects = managed_objects(ctx)
    if objects is None:
        summary.state, summary.text = "n/a", "UDisks2 does not answer"
        section.notes.append("drive health: UDisks2 does not answer (is the udisks2 service running?)")
        return section
    holds = _drives_of_mounts(ctx, objects)
    unmounted_map = _unmounted_of_drives(ctx, objects) if (ctx.all_disks or ctx.disk_filter) else {}
    data = []
    texts = []
    for path, ifaces in sorted(objects.items()):
        if "/drives/" not in path or DRIVE not in ifaces:
            continue
        drive = ifaces[DRIVE]
        model = str(drive.get("Model") or drive.get("Vendor") or "drive").strip()
        nvme, ata = ifaces.get(NVME), ifaces.get(ATA)
        mount_entries = holds.get(path, [])
        unmounted_entries = unmounted_map.get(path, [])
        if ctx.disk_filter:
            matched_mount = any(
                matches_disk_spec(spec, point=m["path"], display=m["display"], label=m["label"], device=m["device"])
                for spec in ctx.disk_filter for m in mount_entries
            )
            matched_unmounted = any(
                matches_disk_spec(spec, point=u["fstab_point"],
                                  display=ctx.display(u["fstab_point"]) if u["fstab_point"] else "",
                                  label=u["label"], device=u["device"])
                for spec in ctx.disk_filter for u in unmounted_entries
            )
            if not matched_mount and not matched_unmounted:
                continue
        if not nvme and not ata and not mount_entries and not (ctx.all_disks and unmounted_entries):
            continue
        subject = f"{_slug(model)}-{short_hash(str(drive.get('Serial') or path))}"
        before_findings = len(section.findings)
        mounts = [m["display"] for m in mount_entries]
        info = {"model": model, "key": subject, "size": drive.get("Size"), "bus": drive.get("ConnectionBus") or None,
                "removable": bool(drive.get("Removable")), "holds": mounts}
        parts: list[str] = []
        level = Level.OK
        if nvme:
            level, parts = _nvme(ctx, section, cfg, path, nvme, model, subject, info)
        elif ata:
            level, parts = _ata(section, ata, model, subject, info)
        else:
            parts = ["no health data (the drive offers none to UDisks2)"]
        if mount_entries:
            held_labels = [display_label(m["display"], m["label"], "local") for m in mount_entries]
            parts.append("holds " + ", ".join(held_labels))
        if unmounted_entries and (ctx.all_disks or ctx.disk_filter):
            unm_parts = []
            for u in unmounted_entries:
                bits = [b for b in (u["label"], u["fstype"], fmt.size(u["size"]) if u["size"] else "") if b]
                head = ctx.display(u["fstab_point"]) if u["fstab_point"] else u["device"]
                unm_parts.append(f"{head} ({', '.join(bits)})" if bits else head)
            parts.append("unmounted: " + ", ".join(unm_parts))
            info["unmounted"] = [
                {"device": u["device"], "label": u["label"] or None, "fstype": u["fstype"],
                 "size": u["size"], "fstab_mount": u["fstab_point"] or None}
                for u in unmounted_entries
            ]
        row_keys = tuple(f.key for f in section.findings[before_findings:]) or (f"drives.health:{subject}",)
        section.rows.append(Row(level, model, "; ".join(parts), keys=row_keys, extra={"parts": list(parts)}))
        texts.append(f"{model} {parts[0] if parts else ''}".strip())
        data.append(info)
    section.data = {"drives": data}
    summary.text = "; ".join(texts) if texts else "no drive with health data"
    if not texts:
        summary.state = "n/a"
    return section


def _nvme(ctx, section, cfg, path, nvme, model, subject, info) -> tuple[Level, list[str]]:
    attrs = smart_attributes(ctx, path)
    warnings = [str(w) for w in (nvme.get("SmartCriticalWarning") or [])]
    temperature = _celsius(nvme.get("SmartTemperature"))
    hours = nvme.get("SmartPowerOnHours")
    selftest = str(nvme.get("SmartSelftestStatus") or "")
    used = attrs.get("percent_used")
    spare, spare_threshold = attrs.get("avail_spare"), attrs.get("spare_thresh")
    media = attrs.get("media_errors")
    written = attrs.get("total_data_written")
    warning_c = _celsius(attrs.get("wctemp"))
    critical_c = _celsius(attrs.get("cctemp"))
    info.update({"kind": "nvme", "critical_warnings": warnings, "temperature_c": temperature,
                 "power_on_hours": hours, "percent_used": used, "available_spare": spare,
                 "spare_threshold": spare_threshold, "media_errors": media, "data_written": written,
                 "selftest": selftest or None})
    level = Level.OK
    parts = []
    if used is not None:
        parts.append(f"wear {used} %")
    if spare is not None:
        parts.append(f"spare {spare} %" + (f" (threshold {spare_threshold} %)" if spare_threshold else ""))
    if temperature is not None:
        parts.append(f"{temperature:.0f} °C")
    if hours is not None:
        parts.append(f"{fmt.count(int(hours))} h of power")
    if written:
        parts.append(f"{fmt.size(written)} written")
    if warnings:
        said = [WARNINGS.get(w, w) for w in warnings]
        section.add(f"drives.health:{subject}", Level.CRITICAL,
                    f"The drive {model} reports a critical warning: {fmt.join_words(said)}.",
                    hint="Copy what matters from it now, and replace it.")
        level = Level.CRITICAL
    if spare is not None and spare_threshold and spare <= spare_threshold:
        section.add(f"drives.spare:{subject}", Level.CRITICAL,
                    f"The drive {model} has used its spare capacity ({spare} %, threshold {spare_threshold} %).",
                    hint="Copy what matters from it now, and replace it.")
        level = Level.CRITICAL
    if used is not None:
        wear = ctx.graded(f"drives.wear:{subject}", float(used), cfg["wear_notice_pct"], cfg["wear_warning_pct"], None,
                          margin=1)
        if wear > Level.OK:
            section.add(f"drives.wear:{subject}", wear, f"The drive {model} is {used} % worn, by its own count.",
                        hint="It still works; plan its replacement.")
            level = max(level, wear)
    if media:
        section.add(f"drives.media:{subject}", Level.WARNING,
                    f"The drive {model} has recorded {fmt.plural(int(media), 'media error')}.",
                    hint="Keep a copy of what matters; a growing count announces a failure.")
        level = max(level, Level.WARNING)
    if temperature is not None and critical_c is not None and temperature >= critical_c:
        section.add(f"drives.temperature:{subject}", Level.CRITICAL,
                    f"The drive {model} is at {temperature:.0f} °C, beyond its critical {critical_c:.0f} °C.")
        level = Level.CRITICAL
    elif temperature is not None and warning_c is not None and temperature >= warning_c:
        section.add(f"drives.temperature:{subject}", Level.WARNING,
                    f"The drive {model} is at {temperature:.0f} °C, beyond its limit of {warning_c:.0f} °C.")
        level = max(level, Level.WARNING)
    if selftest in ("fatal_error", "known_seg_fail", "unknown_seg_fail"):
        section.add(f"drives.selftest:{subject}", Level.WARNING,
                    f"The last self-test of the drive {model} ended with '{selftest}'.")
        level = max(level, Level.WARNING)
    return level, parts


def _ata(section, ata, model, subject, info) -> tuple[Level, list[str]]:
    read = int(ata.get("SmartUpdated") or 0) > 0
    failing = read and bool(ata.get("SmartFailing"))
    bad = max(0, int(ata.get("SmartNumBadSectors") or 0)) if read else 0
    attrs_failing = max(0, int(ata.get("SmartNumAttributesFailing") or 0)) if read else 0
    temperature = _celsius(ata.get("SmartTemperature"))
    seconds = ata.get("SmartPowerOnSeconds")
    power_hours = int(seconds) // 3600 if seconds is not None and int(seconds) > 0 else None
    info.update({"kind": "ata", "failing": failing, "bad_sectors": bad, "attributes_failing": attrs_failing,
                 "temperature_c": temperature,
                 "power_on_hours": power_hours,
                 "smart_enabled": bool(ata.get("SmartEnabled"))})
    parts = []
    level = Level.OK
    if not ata.get("SmartSupported"):
        return level, ["no SMART data"]
    if not read:
        return level, ["SMART not read yet (the drive may be asleep)"]
    parts.append("SMART says failing" if failing else "SMART healthy")
    if bad:
        parts.append(f"{fmt.plural(bad, 'bad sector')}")
    if temperature is not None:
        parts.append(f"{temperature:.0f} °C")
    if power_hours is not None:
        parts.append(f"{fmt.count(power_hours)} h of power")
    if failing:
        section.add(f"drives.health:{subject}", Level.CRITICAL,
                    f"The drive {model} says it is failing.", hint="Copy what matters from it now, and replace it.")
        level = Level.CRITICAL
    if bad:
        section.add(f"drives.media:{subject}", Level.WARNING,
                    f"The drive {model} has {fmt.plural(bad, 'bad sector')}.",
                    hint="Keep a copy of what matters; a growing count announces a failure.")
        level = max(level, Level.WARNING)
    if attrs_failing:
        section.add(f"drives.attributes:{subject}", Level.WARNING,
                    f"The drive {model} has {fmt.plural(attrs_failing, 'SMART attribute')} beyond their limits.")
        level = max(level, Level.WARNING)
    return level, parts
