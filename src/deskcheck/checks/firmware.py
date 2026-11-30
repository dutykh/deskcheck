# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The firmware: the BIOS of the board with its date, and the updates the firmware service knows of.

The version and date of the BIOS come from the firmware tables the kernel shows in
/sys/class/dmi/id, readable without a password; a BIOS older than a year gives a notice, a
reminder to look at the maker's site, since many makers publish their BIOS there and nowhere
else. The firmware service of Linux (fwupd) knows the updates its makers publish on the LVFS;
deskcheck reads them from its local list with ``fwupdmgr get-updates --json``, which needs no
network and asks no question, and says when that list itself has grown old.
"""

from __future__ import annotations

import json
import re
import time

from deskcheck import fmt
from deskcheck.model import Level, Row, Section, SummaryLine

GET_UPDATES = ["fwupdmgr", "get-updates", "--json", "--no-metadata-check", "--no-remote-check",
               "--no-unreported-check"]
GET_REMOTES = ["fwupdmgr", "get-remotes", "--json"]
URGENT = {"high", "critical"}


def bios(host) -> dict:
    """The vendor, version and date of the BIOS, from the firmware tables."""
    def read(name: str) -> str:
        return (host.read_text("sys", "class", "dmi", "id", name, default="") or "").strip()

    date_text = read("bios_date")
    moment = None
    for pattern in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            moment = time.mktime(time.strptime(date_text, pattern))
            break
        except ValueError:
            continue
    return {"vendor": read("bios_vendor") or None, "version": read("bios_version") or None,
            "date": date_text or None, "date_epoch": moment, "release": read("bios_release") or None}


def _json(result) -> dict | None:
    try:
        value = json.loads(result.stdout or b"")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "device"


def check(ctx) -> Section:
    cfg = ctx.cfg["firmware"]
    section = Section("firmware", "Firmware")
    summary = SummaryLine("Firmware", ("firmware.",), "")
    section.summary = [summary]
    if not cfg["enabled"]:
        summary.state, summary.text = "off", "switched off in the settings"
        return section
    data: dict = {"bios": bios(ctx.host), "updates": [], "fwupd": None}
    texts = []
    info = data["bios"]
    if info["version"]:
        dated = fmt.day(info["date_epoch"]) if info["date_epoch"] else (info["date"] or "of unknown date")
        text = f"version {info['version']}" + (f" ({info['vendor']})" if info["vendor"] else "") + f", dated {dated}"
        level = Level.OK
        if info["date_epoch"] and cfg["bios_notice_days"] > 0:
            age = (ctx.now - info["date_epoch"]) / 86400
            data["bios"]["age_days"] = round(age)
            if age > cfg["bios_notice_days"]:
                level = Level.NOTICE
                section.add("firmware.bios-age", Level.NOTICE,
                            f"The BIOS (version {info['version']}) is dated {dated}, {fmt.duration(age * 86400)} ago; "
                            "its maker may offer a newer one, which deskcheck cannot see.",
                            hint="Look for the model of the board or the laptop on its maker's site: a BIOS update "
                                 "mends security faults of the processor and the board.")
        section.rows.append(Row(level, "BIOS", text, key="firmware.bios-age"))
        texts.append(f"BIOS {info['version']} of {dated}")
    if cfg["fwupd"] and ctx.host.program("fwupdmgr"):
        fwupd = _fwupd(ctx, section, cfg)
        data["fwupd"] = fwupd
        data["updates"] = fwupd.get("updates", [])
        texts.append(fwupd["summary"])
    section.data = data
    summary.text = "; ".join(texts) if texts else "nothing readable"
    if not texts:
        summary.state = "n/a"
    return section


def _fwupd(ctx, section, cfg) -> dict:
    result = ctx.run(GET_UPDATES, timeout=20)
    answer = _json(result)
    if answer is None:
        why = result.describe() if not result.ok else "no answer it could read"
        section.rows.append(Row(None, "fwupd", f"the firmware service did not answer ({why})"))
        return {"answered": False, "summary": "the firmware service did not answer"}
    updates = []
    seen_slugs: dict[str, int] = {}
    for device in answer.get("Devices") or []:
        releases = device.get("Releases") or []
        if not releases:
            continue
        release = releases[0]
        name = str(device.get("Name") or "a device")
        vendor = str(device.get("Vendor") or "")
        label = name if not vendor or name.lower().startswith(vendor.lower()) else f"{vendor} {name}"
        urgency = str(release.get("Urgency") or "").lower()
        issues = [str(i) for i in (release.get("Issues") or [])]
        current, new = device.get("Version"), release.get("Version")
        level = Level.WARNING if urgency in URGENT or issues else Level.NOTICE
        message = f"A firmware update waits for {label}: from version {current} to {new}"
        if issues:
            message += f", which mends {fmt.plural(len(issues), 'security fault')}"
        elif urgency in URGENT:
            message += f", marked {urgency} by its maker"
        slug = _slug(label)
        seen_slugs[slug] = seen_slugs.get(slug, 0) + 1
        key = f"firmware.update:{slug}" if seen_slugs[slug] == 1 else f"firmware.update:{slug}-{seen_slugs[slug]}"
        section.add(key, level, message + ".",
                    hint="The morning update installs it, or run the command (it may ask for your password).",
                    command="fwupdmgr update")
        section.rows.append(Row(level, label, f"version {current}, update to {new} waiting", key=key))
        updates.append({"device": label, "version": current, "new_version": new, "urgency": urgency or None,
                        "issues": issues})
    age_days, never_refreshed = _metadata_age(ctx)
    if never_refreshed:
        section.add("firmware.metadata", Level.NOTICE,
                    "The list of firmware updates has never been refreshed, so updates may be missing from it.",
                    command="fwupdmgr refresh")
    elif age_days is not None and age_days > cfg["metadata_notice_days"]:
        section.add("firmware.metadata", Level.NOTICE,
                    f"The list of firmware updates has not been refreshed for {fmt.plural(round(age_days), 'day')}, "
                    "so newer updates may be missing from it.",
                    command="fwupdmgr refresh")
    if not updates:
        if never_refreshed:
            listed = " (list never refreshed)"
        elif age_days is not None:
            listed = f" (list of {fmt.duration(age_days * 86400)} ago)"
        else:
            listed = ""
        level = Level.NOTICE if any(f.key == "firmware.metadata" for f in section.findings) else Level.OK
        section.rows.append(Row(level, "fwupd", f"no firmware update waiting{listed}", key="firmware.metadata"))
    summary = (f"{fmt.plural(len(updates), 'firmware update')} waiting" if updates
               else "no firmware update waiting")
    return {"answered": True, "updates": updates, "metadata_age_days": None if age_days is None else round(age_days, 1),
            "summary": summary}


def _metadata_age(ctx) -> tuple[float | None, bool]:
    """Days since the newest list of an enabled download source of fwupd was fetched, and whether
    enabled download remotes exist whose list was never fetched (Mtime == 0)."""
    answer = _json(ctx.run(GET_REMOTES, timeout=20))
    if not answer:
        return None, False
    times = []
    enabled_download = False
    for remote in answer.get("Remotes") or []:
        if remote.get("Enabled") and remote.get("Kind") == "download":
            enabled_download = True
            try:
                mtime = float(remote.get("Mtime"))
            except (TypeError, ValueError):
                continue
            if mtime > 0:
                times.append(mtime)
    if not times:
        return None, enabled_download
    return max(0.0, (ctx.now - max(times)) / 86400), False
