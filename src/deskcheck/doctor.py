# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""``deskcheck --doctor`` (what this machine offers to the checks) and ``--init-config``."""

from __future__ import annotations

import os
import sys
from importlib.resources import files

from deskcheck import __version__, config, fmt, machine, render, scan
from deskcheck.checks.cloud import specs
from deskcheck.history import HISTORY
from deskcheck.model import Level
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
    ("nice", "running the survey at low CPU priority"),
    ("ionice", "running the survey at idle disk priority"),
    ("gio", "emptying the Trash"),
    ("snap", "old snap revisions"),
    ("journalctl", "the size of the system journal"),
    ("apt-get", "packages no longer needed"),
    ("flatpak", "unused Flatpak runtimes"),
    ("uv", "the uv cache"),
    ("pnpm", "the pnpm store"),
    ("npm", "the npm cache"),
    ("conda", "conda package caches"),
    ("go", "the Go build cache"),
    ("tg-ping", "alerts on Telegram"),
    ("notify-send", "alerts on the desktop"),
    ("fusermount3", "unmounting a dead FUSE mount"),
]


def run(host, cfg, state, style, width: int | None = None) -> int:
    out = sys.stdout.write
    width = render.terminal_width(width)
    label = machine.label(host)
    info = machine.describe(host, cfg.machine_name)
    out(f"{style.bold(f'deskcheck {__version__}')}  {style.dim('·')}  Python {sys.version.split()[0]}  "
        f"{style.dim('·')}  machine diagnosis\n")
    out(render.banner_rule(style, width, heavy=True) + "\n\n")

    out(render.section_rule("Machine", info["chassis"], style, width) + "\n")
    out(f"  {style.dim('model     ')}  {style.bold(info['model'])} ({info['chassis']})\n")
    out(f"  {style.dim('system    ')}  {info['os']} · kernel {info['kernel']} · host {info['hostname']}\n")
    if label:
        table_hint = f'(machine table: [machine."{label}"])'
        out(f"  {style.dim('label     ')}  {style.bold(label)}  {style.dim(table_hint)}\n")
        if cfg.machine_name:
            out(f"  {style.dim('named     ')}  {cfg.machine_name}\n")
    else:
        out(f"  {style.dim('label     ')}  "
            + style.dim("no machine identifier (/etc/machine-id), so no per-machine table") + "\n")

    out("\n" + render.section_rule("Settings and state", "", style, width) + "\n")
    path, _named = config.config_path(host.env, host.home)
    where = fmt.home_path(cfg.file, host.home) if cfg.file else (
        f"defaults (no file at {fmt.home_path(path, host.home)})")
    out(f"  {style.dim('settings  ')}  {where}\n")
    state_status = style.level(Level.OK, "✓ writable") if state.writable else (
        style.level(Level.WARNING, "▲ NOT writable: " + state.problem))
    out(f"  {style.dim('state     ')}  {fmt.home_path(str(state.path), host.home)}  {state_status}\n")
    lines = state.read_lines(HISTORY)
    out(f"  {style.dim('history   ')}  {fmt.plural(len(lines), 'measurement')}\n")
    survey = scan.load(state)
    if survey and survey.get("finished"):
        out(f"  {style.dim('survey    ')}  {fmt.when(float(survey['finished']), host.now())} "
            f"({survey.get('status') or 'unknown'})\n")
    else:
        out(f"  {style.dim('survey    ')}  " + style.dim("none yet (deskcheck --scan runs one)") + "\n")

    out("\n" + render.section_rule("Mounts", "", style, width) + "\n")
    mounts = MountTable.read(host)
    visible_mounts = [m for m in mounts.visible() if m.klass != "pseudo"]
    point_w = min(32, max((fmt.display_width(fmt.home_path(m.point, host.home)) for m in visible_mounts), default=8))
    for mount in visible_mounts:
        extra = f", {mount.provider}" if mount.provider else ""
        point = fmt.pad_right(fmt.home_path(mount.point, host.home), point_w)
        cls_cell = f"{mount.klass:<10}"
        if mount.klass == "appimage":
            out(f"  {style.dim(cls_cell)}  {style.dim(point)}  {style.dim(f'({mount.fstype}{extra})')}\n")
        else:
            kind_style = "safe" if mount.klass == "local" else ("review" if mount.klass == "cloud" else "largest")
            out(f"  {style.tag(kind_style, cls_cell)}  {point}  {style.dim(f'({mount.fstype}{extra})')}\n")

    out("\n" + render.section_rule("Cloud clients", "", style, width) + "\n")
    procs = ProcTable.read(host, mounts)

    class Lite:
        pass

    lite = Lite()
    lite.cfg, lite.procs, lite.mounts, lite.host = cfg, procs, mounts, host
    found = specs(lite)
    for spec in found:
        how = {"running": "its program runs", "autostart": "it starts with the session",
               "mounted": "its drive is mounted", "settings": "described in the settings"}.get(spec.get("found"), "")
        out(f"  {style.level(Level.OK, '✓')} {style.bold(spec['name'])} "
            f"{style.dim('(' + spec['kind'] + ')')}  {how}\n")
    if not found:
        out("  " + style.dim("none found") + "\n")

    n_found = sum(1 for prog, _p in PROGRAMS if host.program(prog))
    out("\n" + render.section_rule("Programs used", f"{n_found} of {len(PROGRAMS)} found", style, width) + "\n")
    for program, purpose in PROGRAMS:
        where_bin = host.program(program)
        if where_bin:
            mark = style.level(Level.OK, "✓ found  ")
            out(f"  {mark}  {style.bold(f'{program:<12}')}  {purpose}\n")
        else:
            mark = style.dim("· missing")
            out(f"  {mark}  {style.dim(f'{program:<12}')}  {style.dim(purpose)}\n")

    out("\n" + render.section_rule("Capabilities", "", style, width) + "\n")
    sensors_ok = os.path.isdir(host.path("sys", "class", "hwmon"))
    apt_check = os.path.exists(host.path("usr", "lib", "update-notifier", "apt-check"))
    out(f"  {style.level(Level.OK, '✓') if sensors_ok else style.dim('·')} "
        f"{'temperature sensors readable' if sensors_ok else style.dim('no temperature sensors')}\n")
    out(f"  {style.level(Level.OK, '✓') if apt_check else style.dim('·')} "
        f"{'Ubuntu update counter (apt-check) available' if apt_check else style.dim('no apt-check')}\n")
    preset = cfg["notify"]["preset"]
    if preset == "none":
        out(f"  {style.dim('·')} {style.dim('alerts: none configured ([notify] preset)')}\n")
    else:
        alert_bin = alert_program(cfg)
        has_bin = bool(host.program(alert_bin))
        mark = style.level(Level.OK, "✓") if has_bin else style.level(Level.WARNING, "▲")
        detail = "program found" if has_bin else style.level(Level.WARNING, "PROGRAM MISSING")
        out(f"  {mark} alerts: {preset} ({detail})\n")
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
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(example_text())
    print(f"deskcheck: wrote {fmt.home_path(path, host.home)}; every setting in it is commented out, "
          "so it changes nothing until you edit it")
    return 0
