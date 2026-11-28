# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""``deskcheck --doctor`` (what this machine offers to the checks) and ``--init-config``."""

from __future__ import annotations

import os
import sys
from importlib.resources import files

from deskcheck import __version__, config, fmt, machine, scan
from deskcheck.checks.cloud import specs
from deskcheck.history import HISTORY
from deskcheck.mounts import MountTable
from deskcheck.procs import ProcTable

PROGRAMS = [
    ("busctl", "drive health through UDisks2"),
    ("fwupdmgr", "firmware updates known to the firmware service"),
    ("systemctl", "failed services"),
    ("timedatectl", "clock synchronisation"),
    ("gsettings", "the settings of the search indexer"),
    ("du", "the survey of the folders"),
    ("find", "big old files"),
    ("ionice", "a survey at the lowest priority"),
    ("gio", "emptying the Trash"),
    ("snap", "old snap revisions"),
    ("journalctl", "the size of the system journal"),
    ("apt-get", "packages no longer needed"),
    ("flatpak", "unused Flatpak runtimes"),
    ("uv", "the uv cache"),
    ("pnpm", "the pnpm store"),
    ("npm", "the npm cache"),
    ("tg-ping", "alerts on Telegram"),
    ("notify-send", "alerts on the desktop"),
    ("fusermount3", "unmounting a dead FUSE mount"),
]


def run(host, cfg, state, style) -> int:
    out = sys.stdout.write
    label = machine.label(host)
    info = machine.describe(host, cfg.machine_name)
    out(style.bold(f"deskcheck {__version__}") + f" on Python {sys.version.split()[0]}\n\n")
    out(style.heading("MACHINE") + "\n")
    out(f"  {info['model']} ({info['chassis']}), {info['os']}, host name {info['hostname']}\n")
    if label:
        out(f"  label {label}: settings for this machine alone go in a table headed\n")
        out(f'    [machine."{label}"]\n')
        if cfg.machine_name:
            out(f"  named {cfg.machine_name} by the settings\n")
    else:
        out("  no machine identifier (/etc/machine-id), so no table for this machine alone\n")
    out("\n" + style.heading("SETTINGS AND STATE") + "\n")
    path, _named = config.config_path(host.env, host.home)
    where = fmt.home_path(cfg.file, host.home) if cfg.file else "none (defaults); expected at " + fmt.home_path(
        path, host.home)
    out(f"  settings: {where}\n")
    out(f"  state folder: {fmt.home_path(str(state.path), host.home)}"
        f" ({'writable' if state.writable else 'NOT writable: ' + state.problem})\n")
    lines = state.read_lines(HISTORY)
    out(f"  disk history: {fmt.plural(len(lines), 'measurement')}\n")
    survey = scan.load(state)
    if survey:
        out(f"  last survey of the folders: {fmt.when(survey['finished'], host.now())} ({survey.get('status')})\n")
    else:
        out("  no survey of the folders yet (deskcheck --scan runs one)\n")
    out("\n" + style.heading("MOUNTS") + "\n")
    mounts = MountTable.read(host)
    for mount in mounts.visible():
        if mount.klass in ("pseudo",):
            continue
        extra = f", {mount.provider}" if mount.provider else ""
        out(f"  {mount.klass:<10} {fmt.home_path(mount.point, host.home)}  ({mount.fstype}{extra})\n")
    out("\n" + style.heading("CLOUD CLIENTS") + "\n")
    procs = ProcTable.read(host, mounts)

    class Lite:
        pass

    lite = Lite()
    lite.cfg, lite.procs, lite.mounts, lite.host = cfg, procs, mounts, host
    found = specs(lite)
    for spec in found:
        how = {"running": "its program runs", "autostart": "it starts with the session",
               "mounted": "its drive is mounted", "settings": "described in the settings"}.get(spec.get("found"), "")
        out(f"  {spec['name']} ({spec['kind']}): {how}\n")
    if not found:
        out("  none found\n")
    out("\n" + style.heading("PROGRAMS USED") + "\n")
    for program, purpose in PROGRAMS:
        where = host.program(program)
        mark = style.level(None, "found  ") if where else style.dim("missing")
        out(f"  {mark} {program:<12} {purpose}\n")
    sensors = os.path.isdir(host.path("sys", "class", "hwmon"))
    out(f"\n  temperature sensors: {'readable' if sensors else 'none'}\n")
    preset = cfg["notify"]["preset"]
    out(f"  alerts: {preset}" + ("" if preset == "none" else
                                 f" ({'program found' if host.program(alert_program(cfg)) else 'PROGRAM MISSING'})")
        + "\n")
    return 0


def alert_program(cfg) -> str:
    preset = cfg["notify"]["preset"]
    if preset == "command":
        return (cfg["notify"]["command"] or ["?"])[0]
    return preset


def example_text() -> str:
    return files("deskcheck").joinpath("config.example.toml").read_text(encoding="utf-8")


def init_config(host) -> int:
    path, _named = config.config_path(host.env, host.home)
    if os.path.exists(path):
        sys.stderr.write(f"deskcheck: {fmt.home_path(path, host.home)} exists already; it was left as it is\n")
        return 3
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(example_text())
    print(f"deskcheck: wrote {fmt.home_path(path, host.home)}; every setting in it is commented out, "
          "so it changes nothing until you edit it")
    return 0
