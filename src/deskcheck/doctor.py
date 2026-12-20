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
from deskcheck.mounts import MountTable, norm_mount, read_fstab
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

_LABEL_W = 10


def _kv(out, label: str, text: str, style, width: int, *, styled: bool = False, transform=None) -> None:
    key = style.muted(fmt.pad_right(label, _LABEL_W))
    indent = 2 + _LABEL_W + 2
    if styled:
        out(f"  {key}  {text}\n")
        return
    wrapped = fmt.wrap_lines(style.clean(text), max(24, width - indent))
    apply = transform if transform is not None else (lambda s: s)
    out(f"  {key}  {apply(wrapped[0])}\n")
    for cont in wrapped[1:]:
        out(" " * indent + apply(cont) + "\n")


def _mount_class_styled(klass: str, cell: str, style) -> str:
    if klass == "local":
        return style.level(Level.OK, cell, bold_elevated=False)
    if klass == "cloud":
        return style.known(cell)
    if klass in ("network", "fuse"):
        return style.accent(cell)
    if klass in ("memory", "removable"):
        return style.teal(cell)
    return style.dim(cell)


def run(host, cfg, state, style, width: int | None = None) -> int:
    out = sys.stdout.write
    width = render.terminal_width(width)
    g = style.g
    label = machine.label(host)
    info = machine.describe(host, cfg.machine_name)
    model_str = f"{info['model']} ({info['chassis']})" if info.get("chassis") else info["model"]
    who = info.get("name") or info.get("hostname") or ""
    sub_parts = [f"Python {sys.version.split()[0]}", model_str]
    for line in render.header_card("deskcheck", f"v{__version__}", who, "machine diagnosis", sub_parts, style, width):
        out(line + "\n")
    out("\n")

    out(render.section_rule("Machine", info["chassis"], style, width) + "\n")
    _kv(out, "model", f"{style.bold(style.clean(info['model']))} {style.muted('(' + info['chassis'] + ')')}",
        style, width, styled=True)
    sys_text = f"{info['os']} {g.sep} kernel {info['kernel']} {g.sep} host {info['hostname']}"
    _kv(out, "system", sys_text, style, width)
    if label:
        table_hint = f'[machine."{label}"]'
        line_plain = f"{label}  (machine table: {table_hint})"
        if 2 + _LABEL_W + 2 + fmt.display_width(line_plain) <= width:
            _kv(out, "label",
                f"{style.bold(label)}  {style.muted('(machine table: ')}{style.teal(table_hint)}{style.muted(')')}",
                style, width, styled=True)
        else:
            _kv(out, "label", style.bold(label), style, width, styled=True)
            out(" " * (2 + _LABEL_W + 2)
                + f"{style.muted('machine table: ')}{style.teal(table_hint)}\n")
        if cfg.machine_name:
            _kv(out, "named", cfg.machine_name, style, width)
    else:
        _kv(out, "label", "no machine identifier (/etc/machine-id), so no per-machine table",
            style, width, transform=style.muted)

    out("\n" + render.section_rule("Settings and state", "", style, width) + "\n")
    path, _named = config.config_path(host.env, host.home)
    where = fmt.home_path(cfg.file, host.home) if cfg.file else (
        f"defaults (no file at {fmt.home_path(path, host.home)})")
    _kv(out, "settings", where, style, width)
    state_path = style.clean(fmt.home_path(str(state.path), host.home))
    state_badge = (style.level(Level.OK, f"{g.ok} writable") if state.writable
                   else style.level(Level.WARNING, f"{g.warn} NOT writable: {style.clean(state.problem)}"))
    indent = 2 + _LABEL_W + 2
    if indent + fmt.display_width(state_path) + 2 + fmt.display_width(state_badge) <= width:
        _kv(out, "state", f"{state_path}  {state_badge}", style, width, styled=True)
    else:
        _kv(out, "state", state_path, style, width)
        out(" " * indent + state_badge + "\n")
    _kv(out, "display", style.describe(), style, width)
    lines = state.read_lines(HISTORY)
    _kv(out, "history", fmt.plural(len(lines), "measurement"), style, width)
    survey = scan.load(state)
    if survey and survey.get("finished"):
        roots_shown = [fmt.home_path(r, host.home) for r in (survey.get("roots") or [])]
        roots_part = f"; {', '.join(roots_shown)}" if roots_shown else ""
        _kv(out, "survey",
            f"{fmt.when(float(survey['finished']), host.now())} ({survey.get('status') or 'unknown'}{roots_part})",
            style, width)
    else:
        _kv(out, "survey", "none yet (deskcheck --scan runs one)", style, width, transform=style.muted)

    out("\n" + render.section_rule("Mounts", "", style, width) + "\n")
    mounts = MountTable.read(host)
    visible_mounts = [m for m in mounts.visible() if m.klass != "pseudo"]
    mounted_points = {norm_mount(m.path) for m in visible_mounts}
    missing_fstab = [e for e in read_fstab(host) if e.point not in mounted_points]
    point_names = [style.clean(fmt.home_path(m.point, host.home)) for m in visible_mounts] + [
        style.clean(fmt.home_path(e.point, host.home)) for e in missing_fstab
    ]
    point_w = min(32, max((fmt.display_width(p) for p in point_names), default=8))
    for mount in visible_mounts:
        meta_bits = [mount.fstype]
        if mount.provider:
            meta_bits.append(mount.provider)
        if mount.label:
            meta_bits.append(mount.label)
        point_raw = style.clean(fmt.home_path(mount.point, host.home))
        point = fmt.pad_right(point_raw, point_w)
        cls_cell = fmt.pad_right(mount.klass, _LABEL_W)
        meta = f"({', '.join(meta_bits)})"
        if mount.klass == "appimage":
            out(f"  {style.dim(cls_cell)}  {style.dim(point)}  {style.dim(meta)}\n")
        else:
            out(f"  {_mount_class_styled(mount.klass, cls_cell, style)}  {point}  {style.muted(meta)}\n")
    for entry in missing_fstab:
        point_raw = style.clean(fmt.home_path(entry.point, host.home))
        point = fmt.pad_right(point_raw, point_w)
        cls_cell = fmt.pad_right("unmounted", _LABEL_W)
        meta_bits = [entry.fstype]
        if entry.label:
            meta_bits.append(entry.label)
        meta_bits.append("fstab, attached" if entry.attached else "fstab, not attached")
        if entry.noauto:
            meta_bits.append("noauto")
        elif entry.nofail:
            meta_bits.append("nofail")
        out(f"  {style.level(Level.NOTICE, cls_cell, bold_elevated=False)}  {point}  "
            f"{style.muted('(' + ', '.join(meta_bits) + ')')}\n")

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
        out(f"  {style.level(Level.OK, g.ok)} {style.bold(style.clean(spec['name']))} "
            f"{style.muted('(' + spec['kind'] + ')')}  {how}\n")
    if not found:
        out("  " + style.muted("none found") + "\n")

    n_found = sum(1 for prog, _p in PROGRAMS if host.program(prog))
    out("\n" + render.section_rule("Programs used", f"{n_found} of {len(PROGRAMS)} found", style, width) + "\n")
    prog_indent = 2 + 9 + 2 + 12 + 2
    for program, purpose in PROGRAMS:
        where_bin = host.program(program)
        wrapped = fmt.wrap_lines(style.clean(purpose), max(24, width - prog_indent))
        if where_bin:
            mark = style.level(Level.OK, fmt.pad_right(f"{g.ok} found", 9))
            out(f"  {mark}  {style.bold(f'{program:<12}')}  {wrapped[0]}\n")
            for cont in wrapped[1:]:
                out(" " * prog_indent + cont + "\n")
        else:
            mark = style.dim(fmt.pad_right(f"{g.na} missing", 9))
            out(f"  {mark}  {style.dim(f'{program:<12}')}  {style.dim(wrapped[0])}\n")
            for cont in wrapped[1:]:
                out(" " * prog_indent + style.dim(cont) + "\n")

    out("\n" + render.section_rule("Capabilities", "", style, width) + "\n")
    sensors_ok = os.path.isdir(host.path("sys", "class", "hwmon"))
    apt_check = os.path.exists(host.path("usr", "lib", "update-notifier", "apt-check"))
    out(f"  {style.level(Level.OK, g.ok) if sensors_ok else style.dim(g.na)} "
        f"{'temperature sensors readable' if sensors_ok else style.muted('no temperature sensors')}\n")
    out(f"  {style.level(Level.OK, g.ok) if apt_check else style.dim(g.na)} "
        f"{'Ubuntu update counter (apt-check) available' if apt_check else style.muted('no apt-check')}\n")
    preset = cfg["notify"]["preset"]
    if preset == "none":
        out(f"  {style.dim(g.na)} {style.muted('alerts: none configured ([notify] preset)')}\n")
    else:
        alert_bin = alert_program(cfg)
        has_bin = bool(host.program(alert_bin))
        mark = style.level(Level.OK, g.ok) if has_bin else style.level(Level.WARNING, g.warn)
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
