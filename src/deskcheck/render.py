# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The three forms of the report: the full text, the brief one, and JSON.

Colour is used only when the output is a terminal, never under ``NO_COLOR`` or ``TERM=dumb``,
unless ``--color=always`` asks for it. The JSON output has a schema number, so that programs
reading it can tell when its form changes.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping

from deskcheck import fmt
from deskcheck.model import Finding, Level, Report, Row, Section

SCHEMA = 1
BRIEF_LABELS = {"disks": "Disk", "drives": "Drive", "sensors": "Sensors", "clouds": "Cloud",
                "space": "Space", "folders": "Folders", "system": "System", "battery": "Battery",
                "backups": "Backup"}


class Style:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled and text else text

    def level(self, level: Level | None, text: str) -> str:
        codes = {Level.OK: "32", Level.NOTICE: "33", Level.WARNING: "1;33", Level.CRITICAL: "1;31"}
        return self._wrap(codes.get(level, "0"), text) if level is not None else text

    def heading(self, text: str) -> str:
        return self._wrap("1;36", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)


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


def level_word(level: Level | None, acknowledged: bool = False) -> str:
    if acknowledged:
        return "known"
    if level is None:
        return ""
    return level.word if level >= Level.WARNING else level.lower


def machine_line(machine: dict) -> str:
    parts = [machine.get("model") or "unknown model"]
    if machine.get("name"):
        parts[0] = f"{machine['name']}: {parts[0]}"
    if machine.get("chassis"):
        parts.append(machine["chassis"])
    if machine.get("os"):
        parts.append(machine["os"])
    if machine.get("kernel"):
        parts.append(f"kernel {machine['kernel']}")
    if machine.get("uptime_s") is not None:
        parts.append(f"up {fmt.duration(machine['uptime_s'])}")
    return " · ".join(parts)


def summary_level(report: Report, prefixes: tuple[str, ...]) -> tuple[Level, bool]:
    """The verdict of a summary line, and whether only acknowledged findings stand behind it."""
    hits = [f for f in report.findings if f.key.startswith(prefixes) and f.level > Level.OK]
    counted = [f for f in hits if not f.acknowledged]
    if counted:
        return max(f.level for f in counted), False
    return Level.OK, bool(hits)


def _rows(section: Section, style: Style, width: int) -> list[str]:
    lines = []
    known = {f.key for f in section.findings if f.acknowledged}
    counted = {f.key for f in section.findings if not f.acknowledged and f.level > Level.OK}
    for row in section.rows:
        acknowledged = bool(row.key) and row.key in known and row.key not in counted
        word = row.tag or level_word(row.level, acknowledged=acknowledged)
        label = fmt.safe(row.label)
        pad = " " * max(1, width - len(label) + 1)
        lines.append(f"  {style.level(row.level, f'{word:<9}')}{label}{pad}{fmt.safe(row.text)}")
        indent = " " * (2 + 9 + width + 1)
        for more in row.more:
            lines.append(indent + style.dim(fmt.safe(more)))
    for note in section.notes:
        for line in note.splitlines():
            lines.append("  " + style.dim(fmt.safe(line)))
    return lines


def text_report(report: Report, style: Style) -> str:
    out = [style.bold(f"deskcheck {report.version}") + f" · report of {fmt.stamp(report.generated)}",
           machine_line(report.machine)]
    if report.config_file:
        out.append(style.dim(f"settings: {fmt.home_path(report.config_file, os.path.expanduser('~'))}"))
    for note in report.notes:
        out.append(style.dim(note))
    for section in report.sections:
        if not section.rows and not section.notes:
            continue
        width = min(30, max((len(fmt.safe(r.label)) for r in section.rows), default=8))
        out.append("")
        out.append(style.heading(section.title.upper()))
        out.extend(_rows(section, style, width))
    attention = [f for f in report.findings if f.level > Level.OK]
    if attention:
        out.append("")
        out.append(style.heading("WHAT NEEDS ATTENTION"))
        for finding in sorted(attention, key=lambda f: (f.acknowledged, -f.level)):
            out.extend(_finding_lines(finding, style))
    out.append("")
    out.append(style.heading("SUMMARY"))
    width = max((len(line.name) for s in report.sections for line in s.summary), default=10)
    claimed: set[str] = set()
    for section in report.sections:
        for line in section.summary:
            level, known_only = summary_level(report, line.prefixes)
            claimed.update(f.key for f in report.findings if f.key.startswith(line.prefixes))
            if line.state and level == Level.OK and not known_only:
                word = line.state.upper()
                shown = style.dim(f"{word:<9}")
            else:
                word = level.word if not known_only else "KNOWN"
                shown = style.level(level, f"{word:<9}")
            out.append(f"  {shown}{line.name:<{width}}  {fmt.safe(line.text)}")
    others = [f for f in report.counted() if f.key not in claimed]
    if others:
        level = max(f.level for f in others)
        out.append(f"  {style.level(level, f'{level.word:<9}')}{'Other':<{width}}  "
                   + fmt.safe("; ".join(f.message for f in others)))
    out.append("")
    out.append(overall(report, style))
    return "\n".join(out) + "\n"


def _finding_lines(finding: Finding, style: Style) -> list[str]:
    word = level_word(finding.level, finding.acknowledged)
    lines = [f"  {style.level(finding.level if not finding.acknowledged else None, f'{word:<9}')}"
             f"{fmt.safe(finding.message)}"]
    indent = " " * 11
    if finding.acknowledged and finding.reason:
        lines.append(indent + style.dim(f"accepted in the settings: {fmt.safe(finding.reason)}"))
        return lines
    if finding.hint:
        lines.append(indent + fmt.safe(finding.hint))
    if finding.command:
        lines.append(indent + style.bold("$ " + fmt.safe(finding.command)))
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
    return (style.bold("Overall: ") + style.level(level, level.word)
            + f" (exit {report.exit_code}), {counts(report)}")


def brief_report(report: Report, style: Style) -> str:
    machine = report.machine
    who = machine.get("model") or "unknown model"
    if machine.get("name"):
        who = f"{machine['name']}, {who}"
    out = [style.bold("deskcheck") + f" · {who}" + (f" ({machine['chassis']})" if machine.get("chassis") else "")
           + f" · {fmt.when(report.generated, report.generated)}"]
    rows: list[tuple[str, Row]] = []
    for section in report.sections:
        for row in section.brief:
            rows.append((BRIEF_LABELS.get(section.id, section.title), row))
    width = max((len(fmt.safe(row.label)) for _k, row in rows), default=4)
    for kind, row in rows:
        mark = style.level(row.level, f"{kind:<8}") if row.level and row.level > Level.OK else f"{kind:<8}"
        out.append(f"{mark} {fmt.safe(row.label):<{width}}  {fmt.safe(row.text)}")
    said = {"space."}  # the line of the space to free already says it
    for finding in sorted(report.counted(), key=lambda f: -f.level):
        if finding.key.startswith(tuple(said)) and finding.level < Level.WARNING:
            continue
        word = finding.level.word if finding.level >= Level.WARNING else finding.level.lower.capitalize()
        out.append(f"{style.level(finding.level, f'{word:<8}')} {fmt.safe(finding.message)}")
        if finding.command:
            out.append(" " * 9 + style.bold("$ " + fmt.safe(finding.command)))
        elif finding.hint and finding.level >= Level.WARNING:
            out.append(" " * 9 + fmt.safe(finding.hint))
    level = report.status
    out.append(style.bold(f"{'Overall':<8}") + " " + style.level(level, level.word) + f", {counts(report)}")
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
        return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


def error_json(message: str) -> str:
    return json.dumps({"schema": SCHEMA, "program": "deskcheck", "status": "unknown", "exit_code": 3,
                       "error": message}, ensure_ascii=False) + "\n"
