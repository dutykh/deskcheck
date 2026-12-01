# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The rest of the machine: memory, swap, load, restarts, services, clock, updates, and large
deleted files still held open.

Swap in memory (zram) is reported apart from swap on disk: a desktop that compresses memory
into zram uses it on purpose. The load is data only unless the settings give it thresholds,
since a long computation keeps a desktop busy by design. Updates are counted from the local
package lists (``/usr/lib/update-notifier/apt-check``), without the network.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex

from deskcheck import fmt, machine
from deskcheck.model import Level, Row, Section, SummaryLine


def meminfo(host) -> dict[str, int]:
    out = {}
    for line in (host.read_text("proc", "meminfo", default="") or "").splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2:
            try:
                out[parts[0]] = int(parts[1]) * 1024
            except ValueError:
                continue
    return out


def swaps(host) -> list[dict]:
    out = []
    for line in (host.read_text("proc", "swaps", default="") or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4:
            try:
                out.append({"name": parts[0], "size": int(parts[2]) * 1024, "used": int(parts[3]) * 1024,
                            "zram": parts[0].startswith("/dev/zram")})
            except ValueError:
                continue
    return out


def _version_key(text: str) -> list:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def newest_kernel(host) -> str | None:
    try:
        names = os.listdir(host.path("boot"))
    except OSError:
        return None
    versions = [n[len("vmlinuz-"):] for n in names if re.match(r"vmlinuz-\d", n) and not n.endswith(".old")]
    return max(versions, key=_version_key) if versions else None


CLOCK = ["timedatectl", "show", "-p", "NTPSynchronized", "--value"]


def failed_argv(user: bool) -> list[str]:
    return ["systemctl"] + (["--user"] if user else []) + ["--failed", "--output=json", "--no-pager"]


def failed_units(ctx, user: bool) -> list[str] | None:
    result = ctx.run(failed_argv(user), timeout=10)
    if not result.ok:
        return None
    try:
        rows = json.loads(result.stdout or b"[]")
        return [str(row.get("unit")) for row in rows if row.get("unit")]
    except (ValueError, AttributeError):
        text = result.text
        out = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("●", "*")):
                parts = stripped.split()
                if len(parts) >= 2:
                    out.append(parts[1])
        return out


def check(ctx) -> Section:
    cfg = ctx.cfg["system"]
    section = Section("system", "System")
    data: dict = {}
    mem = meminfo(ctx.host)
    total, available = mem.get("MemTotal"), mem.get("MemAvailable")
    if total and available is not None:
        used = max(0, total - available)
        pct = 100.0 * used / total
        data["memory"] = {"total": total, "used": used, "available": available, "used_pct": round(pct, 1)}
        level = ctx.graded("system.memory", pct, cfg["memory_notice_pct"], cfg["memory_warning_pct"], None, 2)
        text = f"{fmt.size(used)} of {fmt.size(total)} in use ({fmt.pct(pct)})"
        if level > Level.OK:
            top = ctx.procs.top_by("rss_bytes", limit=3)
            who = fmt.join_words([
                f"{comm} {fmt.size(rss)}" + (f" ({n} processes)" if n > 1 else "")
                for comm, rss, n in top
            ])
            extra = f"; the most: {who}" if who else ""
            section.add("system.memory", level,
                        f"Memory is {fmt.pct(pct)} in use ({fmt.size(available)} left){extra}.",
                        hint="Close what you do not need; the programs using the most are named by 'top -o %MEM'.")
        section.rows.append(Row(level, "memory", text, key="system.memory", meter=(pct, level)))
    disk_swaps = [s for s in swaps(ctx.host) if not s["zram"]]
    zram = [s for s in swaps(ctx.host) if s["zram"]]
    swap_text = "none"
    if disk_swaps:
        size = sum(s["size"] for s in disk_swaps)
        used = sum(s["used"] for s in disk_swaps)
        pct = 100.0 * used / size if size else 0.0
        level = ctx.graded("system.swap", pct, cfg["swap_notice_pct"], cfg["swap_warning_pct"], None, 2)
        swap_text = f"{fmt.size(used)} of {fmt.size(size)} on disk ({fmt.pct(pct)})"
        if level > Level.OK:
            section.add("system.swap", level, f"Swap on disk is {fmt.pct(pct)} in use: memory runs short.")
        data["swap"] = {"size": size, "used": used, "used_pct": round(pct, 1)}
        section.rows.append(Row(level, "swap", swap_text + (f"; zram {fmt.size(sum(s['used'] for s in zram))} "
                                                             "in use" if zram else ""),
                                key="system.swap", meter=(pct, level) if size > 0 else None))
    elif zram:
        swap_text = f"zram {fmt.size(sum(s['used'] for s in zram))} of {fmt.size(sum(s['size'] for s in zram))}"
        section.rows.append(Row(Level.OK, "swap", swap_text))
    loadavg = (ctx.host.read_text("proc", "loadavg", default="") or "").split()
    cores = os.cpu_count() or 1
    if len(loadavg) >= 3:
        try:
            loads = [float(x) for x in loadavg[:3]]
        except ValueError:
            loads = None
    else:
        loads = None
    if loads is not None:
        data["load"] = {"1min": loads[0], "5min": loads[1], "15min": loads[2], "cores": cores}
        level = Level.OK
        per_core = loads[1] / cores
        notice, warning = cfg["load_notice_per_core"] or None, cfg["load_warning_per_core"] or None
        if notice or warning:
            level = ctx.graded("system.load", per_core, notice, warning, None, 0.1)
            if level > Level.OK:
                section.add("system.load", level, f"The load over five minutes is {loads[1]:.1f} on {cores} cores.")
        section.rows.append(Row(level, "load", f"{loads[0]:.1f}, {loads[1]:.1f}, {loads[2]:.1f} "
                                f"(1, 5 and 15 min) on {fmt.plural(cores, 'core')}", key="system.load"))
    _restart(ctx, section, cfg, data)
    _units(ctx, section, cfg, data)
    _clock(ctx, section, data)
    if cfg["updates"]:
        _updates(ctx, section, data)
    _deleted(ctx, section, cfg, data)
    section.data = data
    section.summary = [
        SummaryLine("Memory", ("system.memory", "system.swap"),
                    f"{fmt.pct(data['memory']['used_pct'])} in use; swap {swap_text}" if "memory" in data else "n/a",
                    state="" if "memory" in data else "n/a"),
        SummaryLine("Restart", ("system.reboot", "system.kernel"), data.get("restart_text", "not needed")),
        SummaryLine("Services", ("system.unit",), data.get("units_text", "n/a"),
                    state="" if "units" in data else "n/a"),
        SummaryLine("Clock", ("system.time",), data.get("clock_text", "n/a"), state="" if "clock" in data else "n/a"),
        SummaryLine("Updates", ("system.updates", "system.security"), data.get("updates_text", "n/a"),
                    state="" if "updates" in data else ("off" if not cfg["updates"] else "n/a")),
        SummaryLine("Deleted files", ("system.deleted",), data.get("deleted_text", "none held open")),
    ]
    return section


def _restart(ctx, section, cfg, data) -> None:
    flag = ctx.host.path("run", "reboot-required")
    level = Level.OK
    text = "not needed"
    try:
        since = os.stat(flag).st_mtime
    except OSError:
        since = None
    if since is not None:
        days = (ctx.now - since) / 86400
        packages = (ctx.host.read_text("run", "reboot-required.pkgs", default="") or "").split()
        level = Level.WARNING if days >= cfg["reboot_warning_days"] else Level.NOTICE
        what = f" for {fmt.join_words(sorted(set(packages))[:4])}" if packages else ""
        text = f"required since {fmt.when(since, ctx.now)}{what}"
        section.add("system.reboot", level, f"An update asks for a restart{what}, since {fmt.when(since, ctx.now)}.",
                    hint="Restart when convenient.")
    else:
        running = machine.kernel_release(ctx.host)
        newest = newest_kernel(ctx.host)
        if newest and newest != running and _version_key(newest) > _version_key(running):
            level = Level.NOTICE
            text = f"kernel {newest} is installed, {running} runs"
            section.add("system.kernel", Level.NOTICE, f"A newer kernel ({newest}) is installed; a restart starts it.")
    data["restart"] = {"required": since is not None, "level": level.lower}
    data["restart_text"] = text
    section.rows.append(Row(level, "restart", text, key="system.reboot" if since is not None else "system.kernel"))


def _units(ctx, section, cfg, data) -> None:
    ignored = cfg["ignore_units"]
    found = {}
    unit_keys = []
    for user in (False, True):
        units = failed_units(ctx, user)
        if units is None:
            continue
        found["user" if user else "system"] = units
        for unit in units:
            if any(fnmatch.fnmatchcase(unit, p) for p in ignored):
                continue
            level = Level.NOTICE if user else Level.WARNING
            where = "of your user " if user else ""
            command = f"systemctl {'--user ' if user else ''}status {shlex.quote(unit)}"
            ukey = f"system.unit:{unit}"
            unit_keys.append(ukey)
            section.add(ukey, level, f"The service {where}{unit} has failed.",
                        hint="Its last lines of log say why.", command=command)
    if not found:
        data["units_text"] = "systemctl did not answer"
        return
    failed = [u for kind in found.values() for u in kind if not any(fnmatch.fnmatchcase(u, p) for p in ignored)]
    known = [u for kind in found.values() for u in kind if any(fnmatch.fnmatchcase(u, p) for p in ignored)]
    data["units"] = {"failed": found, "ignored": known}
    text = "no failed service"
    if failed:
        text = f"{fmt.plural(len(failed), 'failed service')}: {', '.join(failed[:5])}"
    if known:
        text += f" ({len(known)} known and ignored)"
    data["units_text"] = text
    level = max((f.level for f in section.findings if f.key.startswith("system.unit:")), default=Level.OK)
    section.rows.append(Row(level, "services", text, keys=tuple(unit_keys)))


def _clock(ctx, section, data) -> None:
    result = ctx.run(CLOCK, timeout=5)
    if not result.ok:
        return
    synced = result.text.strip() == "yes"
    data["clock"] = {"synchronised": synced}
    data["clock_text"] = "synchronised" if synced else "not synchronised"
    level = Level.OK if synced else Level.NOTICE
    if not synced:
        section.add("system.time", Level.NOTICE, "The clock is not synchronised with a time server.",
                    hint="Check the network, then: timedatectl status.")
    section.rows.append(Row(level, "clock", data["clock_text"], key="system.time"))


def _updates(ctx, section, data) -> None:
    checker = ctx.host.path("usr", "lib", "update-notifier", "apt-check")
    if not os.path.exists(checker):
        return
    result = ctx.run([checker], timeout=30)
    if not result.ok:
        return
    match = re.search(r"(?m)^\s*(\d+);(\d+)\s*$", result.errtext + "\n" + result.text)
    if not match:
        return
    pending, security = int(match.group(1)), int(match.group(2))
    data["updates"] = {"pending": pending, "security": security}
    if security:
        section.add("system.security", Level.WARNING,
                    f"{fmt.plural(security, 'security update')} {'waits' if security == 1 else 'wait'} "
                    "to be installed.",
                    command="sudo apt update && sudo apt upgrade")
        level = Level.WARNING
    elif pending:
        section.add("system.updates", Level.NOTICE,
                    f"{fmt.plural(pending, 'update')} {'waits' if pending == 1 else 'wait'} to be installed.")
        level = Level.NOTICE
    else:
        level = Level.OK
    text = "none waiting" if not pending else f"{pending} waiting, {security} of them for security"
    data["updates_text"] = text
    section.rows.append(Row(level, "updates", text, key="system.security" if security else "system.updates"))


def _deleted(ctx, section, cfg, data) -> None:
    files = sorted(ctx.procs.deleted, key=lambda f: -f.size)
    total = sum(f.size for f in files)
    data["deleted_open"] = [{"process": f.comm, "pid": f.pid, "path": ctx.display(f.path), "size": f.size}
                            for f in files[:10]]
    if total >= cfg["deleted_open_notice_mib"] * (1 << 20):
        named = fmt.join_words([f"{ctx.display(f.path)} ({fmt.size(f.size)}, held by {f.comm})" for f in files[:3]])
        section.add("system.deleted", Level.NOTICE,
                    f"Deleted files still take {fmt.size(total)} because programs keep them open: {named}.",
                    hint="The space comes back when those programs close the files or stop.")
        data["deleted_text"] = f"{fmt.size(total)} held open"
        section.rows.append(Row(Level.NOTICE, "deleted files", f"{fmt.size(total)} still held open",
                                key="system.deleted"))
    elif total:
        data["deleted_text"] = f"{fmt.size(total)} held open"
