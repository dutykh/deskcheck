# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The forms of the report: the full text, the brief one, problems-only, and JSON.

Colour is used only when the output is a terminal, never under ``NO_COLOR`` or ``TERM=dumb``,
unless ``--color=always`` asks for it. Standard ANSI accents and dim/bold attributes are used
throughout so that every report remains crisp on both dark and light terminal themes, and status
symbols accompany every verdict so colour never carries information alone. The JSON output has a
schema number, so that programs reading it can tell when its form changes.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Mapping

from deskcheck import fmt
from deskcheck.model import Finding, Level, Report, Row, Section

SCHEMA = 1
BRIEF_LABELS = {"disks": "Disk", "drives": "Drive", "firmware": "Firmware", "sensors": "Sensors", "clouds": "Cloud",
                "space": "Space", "folders": "Folders", "system": "System", "battery": "Battery",
                "backups": "Backup"}
BADGE_WIDTH = 10
BAR_WIDTH = 12
BRIEF_BAR_WIDTH = 10
MIN_WIDTH = 72
MAX_AUTO_WIDTH = 112
DEFAULT_WIDTH = 96

GLYPHS = {
    Level.OK: "✓",
    Level.NOTICE: "●",
    Level.WARNING: "▲",
    Level.CRITICAL: "✖",
}
KNOWN_GLYPH = "○"
INACTIVE_GLYPH = "·"


class Style:
    """Minimal, light- and dark-theme safe ANSI styling."""

    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled and text else text

    def level(self, level: Level | None, text: str) -> str:
        codes = {Level.OK: "32", Level.NOTICE: "33", Level.WARNING: "1;33", Level.CRITICAL: "1;31"}
        return self._wrap(codes.get(level, "0"), text) if level is not None else text

    def known(self, text: str) -> str:
        return self._wrap("36", text)

    def tag(self, kind: str, text: str) -> str:
        codes = {
            "safe": "32",
            "password": "33",
            "review": "34",
            "kept": "2",
            "largest": "36",
            "grew": "33",
            "new": "35",
            "old file": "2;33",
            "critical": "1;31",
            "found": "32",
        }
        code = codes.get(kind)
        return self._wrap(code, text) if code else text

    def heading(self, text: str) -> str:
        return self._wrap("1;36", text)

    def rule(self, text: str) -> str:
        return self._wrap("2", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def italic(self, text: str) -> str:
        return self._wrap("3", text)

    def dim_italic(self, text: str) -> str:
        return self._wrap("2;3", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def command(self, text: str) -> str:
        return self._wrap("1", text)

    def bar(self, percent: float, level: Level | None, width: int = BAR_WIDTH, muted: bool = False) -> str:
        filled, track = fmt.bar(percent, width)
        if muted:
            f_part = self.dim(filled)
        elif level is None:
            f_part = self._wrap("36", filled)
        else:
            f_part = self.level(level, filled)
        return f_part + self.dim(track)


def use_color(mode: str, stream=None, env: Mapping[str, str] | None = None) -> bool:
    stream = sys.stdout if stream is None else stream
    env = os.environ if env is None else env
    if mode == "always":
        return True
    if mode == "never":
        return False
    if env.get("NO_COLOR"):
        return False
    if env.get("TERM") == "dumb":
        return False
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def terminal_width(explicit: int | None = None, stream=None) -> int:
    """Layout width in columns: explicit override, else clamped terminal width or a clean default."""
    if explicit is not None:
        return max(56, min(240, explicit))
    stream = sys.stdout if stream is None else stream
    try:
        is_tty = stream.isatty()
    except (AttributeError, ValueError):
        is_tty = False
    if not is_tty:
        return DEFAULT_WIDTH
    cols = shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns
    return max(MIN_WIDTH, min(MAX_AUTO_WIDTH, cols))


def level_word(level: Level | None, acknowledged: bool = False) -> str:
    if acknowledged:
        return "known"
    if level is None:
        return ""
    return level.word if level >= Level.WARNING else level.lower


def badge(level: Level | None, style: Style, *, acknowledged: bool = False, tag: str = "",
          state: str = "", uppercase: bool = False, width: int = BADGE_WIDTH) -> str:
    """Fixed-width status or category badge with a semantic symbol."""
    if tag:
        raw = fmt.pad_right(tag, width)
        return style.tag(tag, raw)
    if state:
        word = state.upper() if uppercase else state.lower()
        raw = fmt.pad_right(f"{INACTIVE_GLYPH} {word}", width)
        return style.dim(raw)
    if acknowledged:
        word = "KNOWN" if uppercase else "known"
        raw = fmt.pad_right(f"{KNOWN_GLYPH} {word}", width)
        return style.known(raw)
    if level is None:
        return " " * width
    word = level.word if (uppercase or level >= Level.WARNING) else level.lower
    raw = fmt.pad_right(f"{GLYPHS[level]} {word}", width)
    return style.level(level, raw)


def section_rule(title: str, meta: str, style: Style, width: int) -> str:
    """A section title anchored by a hairline horizontal rule and optional right-aligned summary."""
    head = title.upper()
    if meta:
        meta_safe = fmt.safe(meta)
        fill = width - fmt.display_width(head) - fmt.display_width(meta_safe) - 2
        if fill >= 3:
            return f"{style.heading(head)} {style.rule('─' * fill)} {style.dim(meta_safe)}"
        return f"{style.heading(head)}  {style.dim(meta_safe)}"
    fill = max(3, width - fmt.display_width(head) - 1)
    return f"{style.heading(head)} {style.rule('─' * fill)}"


def banner_rule(style: Style, width: int, heavy: bool = True) -> str:
    return style.rule(("━" if heavy else "─") * width)


def machine_parts(machine: dict) -> list[str]:
    parts = [machine.get("model") or "unknown model"]
    if machine.get("name"):
        parts.insert(0, machine["name"])
    if machine.get("chassis"):
        parts.append(machine["chassis"])
    if machine.get("os"):
        parts.append(machine["os"])
    if machine.get("kernel"):
        parts.append(f"kernel {machine['kernel']}")
    if machine.get("uptime_s") is not None:
        parts.append(f"up {fmt.duration(machine['uptime_s'])}")
    return parts


def machine_line(machine: dict) -> str:
    return " · ".join(machine_parts(machine))


def summary_level(report: Report, prefixes: tuple[str, ...]) -> tuple[Level, bool]:
    """The verdict of a summary line, and whether only acknowledged findings stand behind it."""
    hits = [f for f in report.findings if f.key.startswith(prefixes) and f.level > Level.OK]
    counted = [f for f in hits if not f.acknowledged]
    if counted:
        return max(f.level for f in counted), False
    return Level.OK, bool(hits)


def _row_acknowledged(row: Row, known: set[str], counted: set[str]) -> bool:
    keys = row.all_keys()
    if not keys:
        return False
    return any(k in known for k in keys) and not any(k in counted for k in keys)


def _wrap_block(text: str, indent: int, width: int, transform=None) -> list[str]:
    avail = max(24, width - indent)
    prefix = " " * indent
    lines = fmt.wrap_lines(fmt.safe(text), avail)
    if transform is not None:
        return [prefix + transform(line) for line in lines]
    return [prefix + line for line in lines]


def _render_more_line(line: str, indent: int, width: int, style: Style) -> list[str]:
    safe = fmt.safe(line)
    prefix = " " * indent
    if safe.startswith("$ "):
        return [prefix + style.command(safe)]
    return _wrap_block(safe, indent, width, transform=style.dim_italic)


def _bar_width(cols: int, brief: bool = False) -> int:
    if brief:
        return 8 if cols <= 84 else BRIEF_BAR_WIDTH
    return 10 if cols <= 84 else BAR_WIDTH


def _pack_joined(parts: list[str], width: int, sep: str = " · ") -> list[str]:
    """Join short items with ``sep``, wrapping cleanly between items so no line starts or ends with ``sep``."""
    lines: list[str] = []
    current = ""
    sep_w = fmt.display_width(sep)
    for raw in parts:
        item = fmt.safe(raw)
        if not item:
            continue
        if not current:
            if fmt.display_width(item) <= width:
                current = item
            else:
                lines.extend(fmt.wrap_lines(item, width))
        elif fmt.display_width(current) + sep_w + fmt.display_width(item) <= width:
            current += sep + item
        else:
            lines.append(current)
            if fmt.display_width(item) <= width:
                current = item
            else:
                lines.extend(fmt.wrap_lines(item, width))
                current = ""
    if current:
        lines.append(current)
    return lines


def _render_disk_row(row: Row, mark: str, label: str, label_w: int, fstype_w: int,
                     style: Style, width: int) -> list[str]:
    extra = row.extra
    pct_val, meter_lvl = row.meter
    bw = _bar_width(width)
    fstype = fmt.pad_right(fmt.safe(extra["fstype"]), fstype_w)
    bar_str = style.bar(pct_val, meter_lvl, bw)
    pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
    pct_styled = style.level(meter_lvl, pct_str) if meter_lvl and meter_lvl > Level.OK else style.bold(pct_str)
    detail = f"{fmt.size(extra['used'])} of {fmt.size(extra['size'])}, {fmt.size(extra['avail'])} free"
    if extra.get("readonly"):
        detail += ", read-only"
    if extra.get("inodes_text"):
        detail += f" · {extra['inodes_text']}"
    lbl = fmt.pad_right(label, label_w)
    lines = [f"  {mark}  {lbl}  {style.dim(fstype)}  {bar_str}  {pct_styled}  {fmt.safe(detail)}"]
    indent = 2 + BADGE_WIDTH + 2 + label_w + 2 + fstype_w + 2
    for more in row.more:
        lines.extend(_render_more_line(more, indent, width, style))
    return lines


def _render_drive_row(row: Row, mark: str, label: str, style: Style, width: int) -> list[str]:
    parts = [fmt.safe(p) for p in row.extra.get("parts") or []]
    holds = [p for p in parts if p.startswith("holds ")]
    metrics = [p for p in parts if not p.startswith("holds ")]
    indent = 2 + BADGE_WIDTH + 2
    avail = max(30, width - indent)
    lines = [f"  {mark}  {style.bold(label)}"]
    for line in _pack_joined(metrics, avail):
        lines.append(" " * indent + line)
    for item in holds:
        lines.extend(_wrap_block(item, indent, width, transform=style.dim))
    for more in row.more:
        lines.extend(_render_more_line(more, indent, width, style))
    return lines


def _render_sensor_row(row: Row, mark: str, style: Style, width: int) -> list[str]:
    grid = row.extra.get("sensor_grid") or []
    indent = 2 + BADGE_WIDTH + 2
    avail = max(36, width - indent)
    cols = 3 if avail >= 58 else (2 if avail >= 38 else 1)
    name_w = max((len(g) for g, *_r in grid), default=9)
    cells = []
    for group, celsius, crit, lvl in grid:
        temp = fmt.pad_left(f"{celsius:.0f} °C", 6)
        temp_styled = style.level(lvl, temp) if lvl > Level.OK else style.bold(temp)
        limit = f" {style.dim(f'(limit {crit:.0f} °C)')}" if (lvl > Level.OK and crit is not None) else ""
        cells.append(f"{fmt.pad_right(group, name_w)} {temp_styled}{limit}")
    col_widths = [
        max((fmt.display_width(cells[i]) for i in range(c, len(cells), cols)), default=0)
        for c in range(cols)
    ]
    sep = f"  {style.dim('·')}  "
    lines = []
    for i in range(0, len(cells), cols):
        chunk = cells[i: i + cols]
        rendered = sep.join(
            fmt.pad_right(cell, col_widths[j]) if j < len(chunk) - 1 else cell
            for j, cell in enumerate(chunk)
        )
        prefix = f"  {mark}  " if i == 0 else " " * indent
        lines.append(prefix + rendered)
    return lines


def _render_watch_row(row: Row, mark: str, label: str, label_w: int, style: Style, width: int) -> list[str]:
    meters = row.extra.get("watch_meters") or []
    indent = 2 + BADGE_WIDTH + 2 + label_w + 2
    bw = _bar_width(width)
    name_w = max((len(name) for name, *_rest in meters), default=15)
    lines = []
    for idx, (name, pct_val, step, ratio) in enumerate(meters):
        bar_str = style.bar(pct_val, step, bw)
        pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
        pct_styled = style.level(step, pct_str) if step > Level.OK else style.bold(pct_str)
        body = f"{fmt.pad_right(name, name_w)}  {bar_str}  {pct_styled}  {style.dim(ratio)}"
        if idx == 0:
            lines.append(f"  {mark}  {fmt.pad_right(label, label_w)}  {body}")
        else:
            lines.append(" " * indent + body)
    return lines


def _render_cloud_row(row: Row, mark: str, label: str, label_w: int, style: Style, width: int) -> list[str]:
    parts = [fmt.safe(p) for p in row.extra.get("parts") or []]
    plan_meter = row.extra.get("plan_meter")
    indent = 2 + BADGE_WIDTH + 2 + label_w + 2
    bw = _bar_width(width)
    lbl = fmt.pad_right(label, label_w)
    if plan_meter and len(parts) == 1:
        pct_val, q_lvl, detail = plan_meter
        bar_str = style.bar(pct_val, q_lvl, bw)
        pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
        pct_styled = style.level(q_lvl, pct_str) if q_lvl > Level.OK else style.bold(pct_str)
        return [f"  {mark}  {lbl}  {bar_str}  {pct_styled}  {fmt.safe(detail)}"]
    non_plan = [p for p in parts if not p.startswith("plan ")]
    log_notes = [p for p in non_plan if p.startswith("its log ") or p.startswith("its request ")
                 or (" takes " in p and p.endswith(" on this disk"))]
    primary = [p for p in non_plan if p not in log_notes]
    lines: list[str] = []
    if primary:
        packed = _pack_joined(primary, max(24, width - indent))
        lines.append(f"  {mark}  {lbl}  {packed[0]}")
        for cont in packed[1:]:
            lines.append(" " * indent + cont)
    if plan_meter:
        pct_val, q_lvl, detail = plan_meter
        bar_str = style.bar(pct_val, q_lvl, bw)
        pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
        pct_styled = style.level(q_lvl, pct_str) if q_lvl > Level.OK else style.bold(pct_str)
        bar_line = f"{bar_str}  {pct_styled}  {fmt.safe(detail)}"
        if not lines:
            lines.append(f"  {mark}  {lbl}  {bar_line}")
        else:
            lines.append(" " * indent + bar_line)
    for note in log_notes:
        lines.extend(_wrap_block(note, indent, width, transform=style.dim))
    if not lines:
        lines.append(f"  {mark}  {lbl}  {fmt.safe(row.text)}")
    for more in row.more:
        lines.extend(_render_more_line(more, indent, width, style))
    return lines


def _rows(section: Section, style: Style, width: int) -> list[str]:
    lines: list[str] = []
    known = {f.key for f in section.findings if f.acknowledged}
    counted = {f.key for f in section.findings if not f.acknowledged and f.level > Level.OK}
    label_w = min(28, max((fmt.display_width(fmt.safe(r.label)) for r in section.rows
                           if not (section.id == "drives" and r.extra.get("parts"))
                           and not r.extra.get("sensor_grid")), default=8))
    fstype_w = max((len(str(r.extra.get("fstype") or "")) for r in section.rows), default=5)
    last_group = ""
    for row in section.rows:
        if row.group and last_group and row.group != last_group:
            lines.append("")
        if row.group:
            last_group = row.group
        acknowledged = _row_acknowledged(row, known, counted)
        mark = badge(row.level, style, acknowledged=acknowledged, tag=row.tag)
        label = fmt.safe(row.label)
        if section.id == "disks" and row.extra.get("fstype") and row.meter is not None:
            lines.extend(_render_disk_row(row, mark, label, label_w, fstype_w, style, width))
            continue
        if section.id == "drives" and row.extra.get("parts"):
            lines.extend(_render_drive_row(row, mark, label, style, width))
            continue
        if row.extra.get("sensor_grid"):
            lines.extend(_render_sensor_row(row, mark, style, width))
            continue
        if row.extra.get("watch_meters"):
            lines.extend(_render_watch_row(row, mark, label, label_w, style, width))
            continue
        if section.id == "clouds" and row.extra.get("parts"):
            lines.extend(_render_cloud_row(row, mark, label, label_w, style, width))
            continue
        padded = fmt.pad_left(label, label_w) if row.align_label == "right" else fmt.pad_right(label, label_w)
        if row.align_label == "right":
            styled_label = style.tag(row.tag, padded) if row.tag == "grew" else (
                style.dim(padded) if row.tag == "kept" else style.bold(padded))
        else:
            styled_label = padded
        indent = 2 + BADGE_WIDTH + 2 + max(label_w, fmt.display_width(label)) + 2
        if row.meter is not None and section.id == "folders":
            share, _lvl = row.meter
            bw = _bar_width(width)
            bar_str = style.bar(share, None, bw, muted=bool(row.extra.get("kept")))
            body_text = fmt.safe(row.text)
            text_indent = indent + bw + 2
            avail = max(20, width - text_indent)
            if "  (kept:" in body_text:
                main, kept_note = body_text.split("  (kept:", 1)
                kept_full = "(kept:" + kept_note
                if fmt.display_width(body_text) <= avail:
                    lines.append(f"  {mark}  {styled_label}  {bar_str}  {main}  {style.dim(kept_full)}")
                else:
                    lines.append(f"  {mark}  {styled_label}  {bar_str}  {main}")
                    lines.extend(_wrap_block(kept_full, text_indent, width, transform=style.dim))
            else:
                lines.append(f"  {mark}  {styled_label}  {bar_str}  {body_text}")
            continue
        if row.meter is not None:
            pct_val, m_lvl = row.meter
            bw = _bar_width(width)
            bar_str = style.bar(pct_val, m_lvl, bw)
            pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
            pct_styled = style.level(m_lvl, pct_str) if m_lvl and m_lvl > Level.OK else style.bold(pct_str)
            # Strip trailing "(XX %)" when already shown right beside the bar to avoid repetition.
            text_clean = fmt.safe(row.text)
            suffix = f" ({fmt.pct(pct_val)})"
            if text_clean.endswith(suffix):
                text_clean = text_clean[: -len(suffix)]
            lines.append(f"  {mark}  {styled_label}  {bar_str}  {pct_styled}  {text_clean}")
            for more in row.more:
                lines.extend(_render_more_line(more, indent, width, style))
            continue
        text_safe = fmt.safe(row.text)
        avail = max(24, width - indent)
        if row.tag == "safe" and "  (deskcheck --free " in text_safe:
            title_part, cmd_part = text_safe.split("  (", 1)
            cmd_part = "(" + cmd_part
            if fmt.display_width(text_safe) <= avail:
                lines.append(f"  {mark}  {styled_label}  {title_part}  {style.dim(cmd_part)}")
            else:
                lines.append(f"  {mark}  {styled_label}  {title_part}")
                lines.append(" " * indent + style.dim(cmd_part))
        else:
            wrapped = fmt.wrap_lines(text_safe, avail)
            first = style.dim(wrapped[0]) if row.tag == "kept" else wrapped[0]
            lines.append(f"  {mark}  {styled_label}  {first}")
            for cont in wrapped[1:]:
                lines.append(" " * indent + (style.dim(cont) if row.tag == "kept" else cont))
        for more in row.more:
            lines.extend(_render_more_line(more, indent, width, style))
    for note in section.notes:
        for line in note.splitlines():
            lines.extend(_wrap_block(line, 2, width, transform=style.dim_italic))
    return lines


def _header(report: Report, style: Style, width: int) -> list[str]:
    level = report.status
    status_pill = style.level(level, f"{GLYPHS[level]} {level.word}")
    summary_counts = counts(report)
    title = (f"{style.bold(f'deskcheck {report.version}')}  {style.dim('·')}  "
             f"{fmt.stamp(report.generated)}  {style.dim('·')}  {status_pill}")
    if summary_counts != "nothing to report":
        title += f"  {style.dim('(' + summary_counts + ')')}"
    out = [title]
    for line in _pack_joined(machine_parts(report.machine), width):
        out.append(style.dim(line))
    home = report.home or os.path.expanduser("~")
    if report.config_file:
        out.append(style.dim(f"settings: {fmt.home_path(report.config_file, home)}"))
    for note in report.notes:
        out.extend(_wrap_block(note, 0, width, transform=style.dim_italic))
    out.append(banner_rule(style, width, heavy=True))
    return out


def text_report(report: Report, style: Style, width: int | None = None) -> str:
    cols = terminal_width(width)
    out = _header(report, style, cols)
    for section in report.sections:
        if not section.rows and not section.notes:
            continue
        out.append("")
        out.append(section_rule(section.title, section.meta, style, cols))
        out.extend(_rows(section, style, cols))
    attention = [f for f in report.findings if f.level > Level.OK]
    if attention:
        out.append("")
        out.append(section_rule("What needs attention", counts(report), style, cols))
        ordered = sorted(attention, key=lambda f: (f.acknowledged, -f.level))
        for idx, finding in enumerate(ordered):
            if idx > 0:
                out.append("")
            out.extend(_finding_lines(finding, style, cols))
    out.append("")
    out.append(section_rule("Summary", "", style, cols))
    name_w = max((fmt.display_width(line.name) for s in report.sections for line in s.summary), default=10)
    indent = 2 + BADGE_WIDTH + 2 + name_w + 2
    claimed: set[str] = set()
    for section in report.sections:
        for line in section.summary:
            level, known_only = summary_level(report, line.prefixes)
            claimed.update(f.key for f in report.findings if f.key.startswith(line.prefixes))
            if line.state and level == Level.OK and not known_only:
                mark = badge(None, style, state=line.state, uppercase=True)
            else:
                mark = badge(level, style, acknowledged=known_only, uppercase=True)
            wrapped = fmt.wrap_lines(fmt.safe(line.text), max(24, cols - indent))
            name_cell = fmt.pad_right(line.name, name_w)
            first_text = style.dim(wrapped[0]) if (line.state and level == Level.OK and not known_only) else wrapped[0]
            out.append(f"  {mark}  {style.bold(name_cell)}  {first_text}")
            for cont in wrapped[1:]:
                out.append(" " * indent + cont)
    others = [f for f in report.counted() if f.key not in claimed]
    if others:
        level = max(f.level for f in others)
        mark = badge(level, style, uppercase=True)
        wrapped = fmt.wrap_lines(fmt.safe("; ".join(f.message for f in others)), max(24, cols - indent))
        out.append(f"  {mark}  {style.bold(fmt.pad_right('Other', name_w))}  {wrapped[0]}")
        for cont in wrapped[1:]:
            out.append(" " * indent + cont)
    out.append("")
    out.append(banner_rule(style, cols, heavy=True))
    out.append(overall(report, style))
    return "\n".join(out) + "\n"


def problems_report(report: Report, style: Style, width: int | None = None) -> str:
    """Only what needs attention, with the header and overall verdict."""
    cols = terminal_width(width)
    out = _header(report, style, cols)
    attention = [f for f in report.findings if f.level > Level.OK]
    if attention:
        out.append("")
        out.append(section_rule("What needs attention", counts(report), style, cols))
        ordered = sorted(attention, key=lambda f: (f.acknowledged, -f.level))
        for idx, finding in enumerate(ordered):
            if idx > 0:
                out.append("")
            out.extend(_finding_lines(finding, style, cols))
    else:
        out.append("")
        out.append("  " + style.level(Level.OK, f"{GLYPHS[Level.OK]} Everything checked is in order."))
    out.append("")
    out.append(banner_rule(style, cols, heavy=True))
    out.append(overall(report, style))
    return "\n".join(out) + "\n"


def _finding_lines(finding: Finding, style: Style, width: int = DEFAULT_WIDTH) -> list[str]:
    mark = badge(finding.level, style, acknowledged=finding.acknowledged)
    indent = 2 + BADGE_WIDTH + 2
    wrapped = fmt.wrap_lines(fmt.safe(finding.message), max(24, width - indent))
    first = style.dim(wrapped[0]) if finding.acknowledged else wrapped[0]
    lines = [f"  {mark}  {first}"]
    for cont in wrapped[1:]:
        lines.append(" " * indent + (style.dim(cont) if finding.acknowledged else cont))
    if finding.acknowledged and finding.reason:
        lines.extend(_wrap_block(f"accepted in the settings: {finding.reason}", indent, width,
                                 transform=style.dim_italic))
        return lines
    if finding.hint:
        lines.extend(_wrap_block(finding.hint, indent, width, transform=style.dim_italic))
    if finding.command:
        lines.append(" " * indent + style.command("$ " + fmt.safe(finding.command)))
    return lines


def counts(report: Report) -> str:
    counted = report.counted()
    parts = []
    for level in (Level.CRITICAL, Level.WARNING, Level.NOTICE):
        n = sum(1 for f in counted if f.level == level)
        if n:
            parts.append(fmt.plural(n, level.lower))
    known = sum(1 for f in report.findings if f.acknowledged)
    if known:
        parts.append(f"{known} known")
    return fmt.join_words(parts) if parts else "nothing to report"


def overall(report: Report, style: Style) -> str:
    level = report.status
    return (style.bold("Overall  ")
            + style.level(level, f"{GLYPHS[level]} {level.word}")
            + f" {style.dim(f'(exit {report.exit_code})')}  {style.dim('·')}  {counts(report)}")


def brief_report(report: Report, style: Style, width: int | None = None) -> str:
    cols = terminal_width(width)
    machine = report.machine
    who = machine.get("model") or "unknown model"
    if machine.get("name"):
        who = f"{machine['name']}, {who}"
    out = [
        style.bold("deskcheck") + f" · {who}" + (f" ({machine['chassis']})" if machine.get("chassis") else "")
        + f" · {fmt.when(report.generated, report.generated)}",
        banner_rule(style, cols, heavy=False),
    ]
    known = {f.key for f in report.findings if f.acknowledged}
    counted = {f.key for f in report.findings if not f.acknowledged and f.level > Level.OK}
    rows: list[tuple[str, Row, bool]] = []
    for section in report.sections:
        for row in section.brief:
            ack = _row_acknowledged(row, known, counted)
            rows.append((BRIEF_LABELS.get(section.id, section.title), row, ack))
    label_w = min(24, max((fmt.display_width(fmt.safe(row.label)) for _k, row, _a in rows), default=4))
    brief_bw = _bar_width(cols, brief=True)
    for kind, row, ack in rows:
        lvl = Level.OK if ack else (row.level or Level.OK)
        kind_padded = fmt.pad_right(kind, 7)
        mark = style.level(lvl, kind_padded) if lvl > Level.OK else style.dim(kind_padded)
        label_padded = fmt.pad_right(fmt.safe(row.label), label_w)
        if row.meter is not None:
            pct_val, m_lvl = row.meter
            bar_lvl = Level.OK if ack else m_lvl
            bar_str = style.bar(pct_val, bar_lvl, brief_bw)
            pct_str = fmt.pad_left(fmt.pct(pct_val), 5)
            pct_styled = style.level(bar_lvl, pct_str) if bar_lvl and bar_lvl > Level.OK else style.bold(pct_str)
            body = fmt.safe(row.text)
            # Avoid duplicating "plan XX % (...)" next to the bar when the bar already displays XX %.
            pct_tok = f"plan {fmt.pct(pct_val)} ("
            if pct_tok in body:
                body = body.replace(pct_tok, "plan ", 1).replace(")", "", 1)
            out.append(f"  {mark}  {label_padded}  {bar_str}  {pct_styled}  {body}")
        else:
            indent = 2 + 7 + 2 + label_w + 2
            wrapped = fmt.wrap_lines(fmt.safe(row.text), max(24, cols - indent))
            out.append(f"  {mark}  {label_padded}  {wrapped[0]}")
            for cont in wrapped[1:]:
                out.append(" " * indent + cont)
    said = {"space."}  # the line of the space to free already says it
    shown_findings = [
        f for f in sorted(report.counted(), key=lambda f: -f.level)
        if not (f.key.startswith(tuple(said)) and f.level < Level.WARNING)
    ]
    out.append(banner_rule(style, cols, heavy=False))
    for finding in shown_findings:
        word = finding.level.word if finding.level >= Level.WARNING else finding.level.lower.capitalize()
        mark = style.level(finding.level, fmt.pad_right(f"{GLYPHS[finding.level]} {word}", BADGE_WIDTH))
        indent = 2 + BADGE_WIDTH + 2
        wrapped = fmt.wrap_lines(fmt.safe(finding.message), max(24, cols - indent))
        out.append(f"  {mark}  {wrapped[0]}")
        for cont in wrapped[1:]:
            out.append(" " * indent + cont)
        if finding.command:
            out.append(" " * indent + style.command("$ " + fmt.safe(finding.command)))
        elif finding.hint and finding.level >= Level.WARNING:
            out.extend(_wrap_block(finding.hint, indent, cols, transform=style.dim_italic))
    level = report.status
    out.append(f"  {style.bold(fmt.pad_right('Overall', BADGE_WIDTH))}  "
               + style.level(level, f"{GLYPHS[level]} {level.word}")
               + f"  {style.dim('·')}  {counts(report)}")
    return "\n".join(out) + "\n"


def json_report(report: Report) -> str:
    sections = {}
    for section in report.sections:
        sections[section.id] = section.data
    data = {
        "schema": SCHEMA,
        "program": "deskcheck",
        "version": report.version,
        "generated": fmt.iso(report.generated),
        "machine": report.machine,
        "settings_file": report.config_file,
        "status": report.status.lower,
        "exit_code": report.exit_code,
        "findings": [f.to_json() for f in report.findings],
        "summary": [
            {"name": line.name, "status": _summary_status(report, line), "text": line.text}
            for section in report.sections for line in section.summary
        ],
        "sections": sections,
    }
    return json.dumps(_clean(data), indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _summary_status(report: Report, line) -> str:
    level, known_only = summary_level(report, line.prefixes)
    if line.state and level == Level.OK and not known_only:
        return line.state
    return "known" if known_only else level.lower


def _clean(value):
    """Make every string valid text and every number finite, so that the JSON always parses."""
    if isinstance(value, dict):
        return {fmt.safe(str(k)): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, bytes):
        return fmt.safe(value)
    if isinstance(value, str):
        return fmt.text(value)
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


def error_json(message: str) -> str:
    return json.dumps(_clean({"schema": SCHEMA, "program": "deskcheck", "status": "unknown", "exit_code": 3,
                              "error": message}), ensure_ascii=False) + "\n"
