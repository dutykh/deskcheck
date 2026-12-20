# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The forms of the report: the full text, the brief one, problems-only, and JSON.

Colour and Unicode drawing adapt to the terminal: four selectable palettes (``dark`` tuned to
Tokyo Night Moon, ``light`` tuned to Tokyo Night Day and paper, ``universal`` and 16-colour
``ansi``) plus ``auto`` background detection degrade cleanly across 24-bit truecolor, 256-colour
(SSH/tmux) and 16-colour terminals, while pipes, log redirection, non-UTF-8 locales and
``--ascii`` switch automatically to aligned pure ASCII. Every verdict carries a distinct
geometric symbol so colour never conveys meaning alone. The JSON output carries a schema number,
so programs reading it can tell when its shape changes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Mapping

from deskcheck import fmt
from deskcheck.model import Finding, Level, Report, Row, Section
from deskcheck.theme import (
    ASCII_GLYPHS,
    UNICODE_GLYPHS,
    detect_color_depth,
    palette_for,
    resolve_theme,
    use_color,
    use_unicode,
)

SCHEMA = 1
BRIEF_LABELS = {
    "disks": "Disk",
    "drives": "Drive",
    "firmware": "Firmware",
    "sensors": "Sensors",
    "clouds": "Cloud",
    "space": "Space",
    "folders": "Folders",
    "system": "System",
    "battery": "Battery",
    "backups": "Backup",
}
SECTION_TITLES = {
    "Disks": "Disks",
    "Drives": "Drives",
    "Firmware": "Firmware",
    "Sensors": "Sensors",
    "Cloud services": "Cloud Services",
    "Space to free": "Space to Free",
    "Folders": "Folders",
    "System": "System",
    "Battery": "Battery",
    "Backups": "Backups",
    "What needs attention": "What Needs Attention",
    "Summary": "Summary",
    "Machine": "Machine",
    "Settings and state": "Settings and State",
    "Mounts": "Mounts",
    "Cloud clients": "Cloud Clients",
    "Programs used": "Programs Used",
    "Capabilities": "Capabilities",
    "SAFE TO FREE": "Safe to Free",
    "NEEDING YOUR PASSWORD": "Needing Your Password",
}
SPACE_GROUP_HEADS = {
    "safe": "Safe to free",
    "password": "Needing your password",
    "review": "Worth reviewing",
    "kept": "Kept on purpose",
}
FOLDER_GROUP_HEADS = {
    "largest": "Largest folders",
    "grew": "Growing fastest",
    "new": "New folders",
    "old file": "Large untouched files",
}
BADGE_WIDTH = 10
BAR_WIDTH = 16
COMPACT_BAR_WIDTH = 12
BRIEF_BAR_WIDTH = 12
MIN_WIDTH = 72
MAX_AUTO_WIDTH = 112
DEFAULT_WIDTH = 96

_SAFE_FREE_RE = re.compile(r"\s+\(deskcheck --free ([^)]+)\)$")
_SINCE_SUFFIX_RE = re.compile(r"\s+(?:\(new )?since ([^)]+)\)?$")
_TAIL_PAREN_RE = re.compile(r"^(.*?)(\s+\([^()]+\))$")


class Style:
    """Theme- and capability-aware terminal styling with Unicode and pure-ASCII glyph sets."""

    def __init__(self, enabled: bool = False, *, theme: str = "dark", depth: str = "truecolor",
                 unicode: bool = True):
        self.enabled = enabled
        self.theme = theme if theme in ("dark", "light", "universal", "ansi") else "dark"
        self.palette, self.depth = palette_for(self.theme, depth)
        self.unicode = unicode
        self.g = UNICODE_GLYPHS if unicode else ASCII_GLYPHS

    @classmethod
    def from_env(cls, color_mode: str = "auto", theme_mode: str = "auto", unicode_mode: str = "auto",
                 stream=None, env: Mapping[str, str] | None = None) -> Style:
        env = os.environ if env is None else env
        enabled = use_color(color_mode, stream, env)
        resolved = resolve_theme(theme_mode, env)
        depth = detect_color_depth(env)
        unicode_on = use_unicode(unicode_mode, stream, env)
        return cls(enabled, theme=resolved, depth=depth, unicode=unicode_on)

    def describe(self) -> str:
        uni = "unicode on" if self.unicode else "ASCII"
        if not self.enabled:
            return f"colour off, {uni}"
        depth_label = {"truecolor": "truecolor", "256": "256-colour", "16": "16-colour"}.get(self.depth, self.depth)
        return f"theme {self.theme} ({depth_label}), {uni}"

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled and text and code else text

    @staticmethod
    def _compose(attr: str, code: str) -> str:
        if not code:
            return attr
        if code.startswith(attr + ";") or code == attr:
            return code
        return f"{attr};{code}"

    def clean(self, text: str) -> str:
        safe = fmt.safe(text)
        return safe if self.unicode else fmt.ascii_text(safe)

    def glyph(self, level: Level | None, *, acknowledged: bool = False, state: str = "") -> str:
        if state == "off":
            return self.g.off
        if state:
            return self.g.na
        if acknowledged:
            return self.g.known
        if level == Level.OK:
            return self.g.ok
        if level == Level.NOTICE:
            return self.g.notice
        if level == Level.WARNING:
            return self.g.warn
        if level == Level.CRITICAL:
            return self.g.crit
        return ""

    def level(self, level: Level | None, text: str, *, bold_elevated: bool = True) -> str:
        if level is None:
            return text
        if level == Level.OK:
            return self._wrap(self.palette.ok, text)
        if level == Level.NOTICE:
            return self._wrap(self.palette.notice, text)
        if level == Level.WARNING:
            code = self._compose("1", self.palette.warn) if bold_elevated else self.palette.warn
            return self._wrap(code, text)
        code = self._compose("1", self.palette.crit) if bold_elevated else self.palette.crit
        return self._wrap(code, text)

    def pill(self, level: Level) -> str:
        label = f"{self.glyph(level)} {level.word}"
        if not self.enabled:
            return label
        codes = {
            Level.OK: self.palette.pill_ok,
            Level.NOTICE: self.palette.pill_notice,
            Level.WARNING: self.palette.pill_warn,
            Level.CRITICAL: self.palette.pill_crit,
        }
        return self._wrap(codes[level], f" {label} ")

    def inline_badge(self, level: Level | None, *, acknowledged: bool = False) -> str:
        if acknowledged:
            return self.known(f"{self.g.known} KNOWN")
        if level is None or level <= Level.OK:
            return ""
        return self.level(level, f"{self.glyph(level)} {level.word}")

    def status_dot(self, level: Level | None, *, acknowledged: bool = False) -> str:
        if acknowledged:
            return self.known(f"{self.g.known} KNOWN")
        if level is None:
            return ""
        if level == Level.OK:
            return self.level(Level.OK, self.g.ok)
        return self.level(level, f"{self.glyph(level)} {level.word}")

    def accent(self, text: str) -> str:
        return self._wrap(self.palette.accent, text)

    def teal(self, text: str) -> str:
        return self._wrap(self.palette.teal, text)

    def known(self, text: str) -> str:
        return self._wrap(self.palette.known, text)

    def muted(self, text: str) -> str:
        return self._wrap(self.palette.muted, text)

    def dim(self, text: str) -> str:
        return self._wrap(self.palette.dim, text)

    def rule(self, text: str) -> str:
        return self._wrap(self.palette.rule, text)

    def heading(self, text: str) -> str:
        return self._wrap(self._compose("1", self.palette.accent), text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def italic(self, text: str) -> str:
        return self._wrap("3", text)

    def muted_italic(self, text: str) -> str:
        return self._wrap(self._compose("3", self.palette.muted), text)

    def dim_italic(self, text: str) -> str:
        return self.muted_italic(text)

    def command(self, text: str) -> str:
        if text.startswith("$ "):
            return f"{self.muted('$')} {self.teal(text[2:])}"
        return self.teal(text)

    def subhead(self, title: str, meta: str = "") -> str:
        lead = f"{self.accent(self.g.sub)} {self.bold(self.clean(title))}"
        if meta:
            return f"{lead}  {self.muted(self.clean(meta))}"
        return lead

    def tag(self, kind: str, text: str) -> str:
        if kind in ("safe", "found"):
            return self.level(Level.OK, text, bold_elevated=False)
        if kind in ("password", "grew"):
            return self.level(Level.NOTICE, text, bold_elevated=False)
        if kind in ("review", "new"):
            return self.accent(text)
        if kind == "largest":
            return self.teal(text)
        if kind == "old file":
            return self.muted(text)
        if kind == "kept":
            return self.dim(text)
        if kind == "critical":
            return self.level(Level.CRITICAL, text)
        return text

    def bar(self, percent: float, level: Level | None, width: int = BAR_WIDTH, *,
            muted: bool = False, known: bool = False) -> str:
        prefix, filled, empty, suffix = fmt.gauge(percent, width, unicode=self.unicode)
        if muted:
            f_part = self.dim(filled)
        elif known:
            f_part = self.known(filled)
        elif level is None:
            f_part = self.teal(filled)
        else:
            f_part = self.level(level, filled, bold_elevated=False)
        return self.rule(prefix) + f_part + self.rule(empty) + self.rule(suffix)


def terminal_width(explicit: int | None = None, stream=None) -> int:
    """Layout width in columns: explicit override, else clamped terminal width or a clean default."""
    if explicit is not None:
        return max(56, min(240, explicit))
    stream = sys.stdout if stream is None else stream
    try:
        is_tty = stream.isatty()
    except (AttributeError, ValueError, OSError):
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
    """Fixed-width status or category badge with a geometric symbol."""
    if tag:
        raw = fmt.pad_right(style.clean(tag), width)
        return style.tag(tag, raw)
    if state:
        word = state.upper() if uppercase else state.lower()
        raw = fmt.pad_right(f"{style.glyph(None, state=state)} {word}", width)
        return style.dim(raw)
    if acknowledged:
        word = "KNOWN" if uppercase else "known"
        raw = fmt.pad_right(f"{style.g.known} {word}", width)
        return style.known(raw)
    if level is None:
        return " " * width
    word = level.word if (uppercase or level >= Level.WARNING) else level.lower
    raw = fmt.pad_right(f"{style.glyph(level)} {word}", width)
    return style.level(level, raw)


def _display_title(title: str) -> str:
    return SECTION_TITLES.get(title, title)


def section_rule(title: str, meta: str, style: Style, width: int) -> str:
    """A Title Case section heading framed by quiet hairline rules of exact ``width``."""
    head = style.clean(_display_title(title))
    head_w = fmt.display_width(head)
    h = style.g.h
    lead = style.rule(h * 2)
    meta_safe = style.clean(meta) if meta else ""
    if meta_safe:
        meta_w = fmt.display_width(meta_safe)
        mid = width - head_w - meta_w - 8
        if mid < 2:
            avail = width - head_w - 10
            if avail >= 6:
                meta_safe = fmt.truncate(meta_safe, avail, unicode=style.unicode)
                meta_w = fmt.display_width(meta_safe)
                mid = width - head_w - meta_w - 8
            else:
                meta_safe = ""
        if meta_safe:
            mid = max(2, mid)
            return f"{lead} {style.heading(head)} {style.rule(h * mid)} {style.muted(meta_safe)} {lead}"
    mid = max(2, width - head_w - 4)
    return f"{lead} {style.heading(head)} {style.rule(h * mid)}"


def banner_rule(style: Style, width: int, heavy: bool = False) -> str:
    del heavy
    return style.rule(style.g.h * width)


def header_card(left_title: str, left_version: str, right_primary: str, right_secondary: str,
                subtitle_parts: list[str], style: Style, width: int) -> list[str]:
    """Two-line rounded card header of exact ``width`` columns."""
    g = style.g
    inner = width - 2
    l_title = style.clean(left_title)
    l_ver = style.clean(left_version)
    left_plain = f"  {l_title}" + (f"  {l_ver}" if l_ver else "")
    left_w = fmt.display_width(left_plain)

    r_prim = style.clean(right_primary)
    r_sec = style.clean(right_secondary)

    def _right_plain(rp: str, rs: str) -> str:
        if rp and rs:
            return f"{rp} {g.sep} {rs}  "
        if rp:
            return f"{rp}  "
        if rs:
            return f"{rs}  "
        return ""

    max_right = max(0, inner - left_w - 2)
    right_plain = _right_plain(r_prim, r_sec)
    if fmt.display_width(right_plain) > max_right:
        if r_prim and r_sec:
            avail_sec = max_right - fmt.display_width(r_prim) - fmt.display_width(f" {g.sep}   ")
            if avail_sec >= 6:
                r_sec = fmt.truncate(r_sec, avail_sec, unicode=style.unicode)
            else:
                r_sec = ""
            right_plain = _right_plain(r_prim, r_sec)
        if fmt.display_width(right_plain) > max_right:
            avail_prim = max(0, max_right - 2)
            r_prim = fmt.truncate(r_prim or r_sec, avail_prim, unicode=style.unicode) if avail_prim >= 4 else ""
            r_sec = ""
            right_plain = _right_plain(r_prim, r_sec)

    gap1 = max(1, inner - left_w - fmt.display_width(right_plain))
    left_styled = f"  {style.heading(l_title)}" + (f"  {style.muted(l_ver)}" if l_ver else "")
    if r_prim and r_sec:
        right_styled = f"{style.bold(r_prim)} {style.muted(f'{g.sep} {r_sec}')}  "
    elif r_prim:
        right_styled = f"{style.bold(r_prim)}  "
    elif r_sec:
        right_styled = f"{style.muted(r_sec)}  "
    else:
        right_styled = ""

    sep_s = f"  {g.sep}  "
    sub_clean = sep_s.join(style.clean(p) for p in subtitle_parts if p)
    l2_text = fmt.truncate(sub_clean, max(8, inner - 4), unicode=style.unicode)
    l2_plain = f"  {l2_text}"
    l2_pad = max(0, inner - fmt.display_width(l2_plain))

    v = style.rule(g.v)
    return [
        style.rule(f"{g.tl}{g.h * inner}{g.tr}"),
        f"{v}{left_styled}{' ' * gap1}{right_styled}{v}",
        f"{v}{style.muted(l2_plain)}{' ' * l2_pad}{v}",
        style.rule(f"{g.bl}{g.h * inner}{g.br}"),
    ]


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


def _wrap_block(text: str, indent: int, width: int, style: Style, transform=None) -> list[str]:
    avail = max(24, width - indent)
    prefix = " " * indent
    lines = fmt.wrap_lines(style.clean(text), avail)
    if transform is not None:
        return [prefix + transform(line) for line in lines]
    return [prefix + line for line in lines]


def _render_more_line(line: str, indent: int, width: int, style: Style) -> list[str]:
    safe = style.clean(line)
    prefix = " " * indent
    if safe.startswith("$ "):
        return [prefix + style.command(safe)]
    return _wrap_block(safe, indent, width, style, transform=style.muted_italic)


def _bar_width(cols: int, brief: bool = False) -> int:
    if brief:
        return 10 if cols <= 84 else BRIEF_BAR_WIDTH
    return COMPACT_BAR_WIDTH if cols <= 84 else BAR_WIDTH


def _pack_joined(parts: list[str], width: int, style: Style) -> list[list[str]]:
    """Pack short items into lines up to ``width``, returning groups of items per line."""
    sep_w = fmt.display_width(f" {style.g.sep} ")
    lines: list[list[str]] = []
    current: list[str] = []
    cur_w = 0
    for raw in parts:
        item = style.clean(raw)
        if not item:
            continue
        iw = fmt.display_width(item)
        if not current:
            if iw <= width:
                current = [item]
                cur_w = iw
            else:
                for wrapped in fmt.wrap_lines(item, width):
                    lines.append([wrapped])
        elif cur_w + sep_w + iw <= width:
            current.append(item)
            cur_w += sep_w + iw
        else:
            lines.append(current)
            if iw <= width:
                current = [item]
                cur_w = iw
            else:
                for wrapped in fmt.wrap_lines(item, width):
                    lines.append([wrapped])
                current = []
                cur_w = 0
    if current:
        lines.append(current)
    return lines


def _style_joined_line(items: list[str], style: Style) -> str:
    sep = f" {style.muted(style.g.sep)} "
    return sep.join(_mute_paren_suffix(item, style) for item in items)


def _mute_paren_suffix(text: str, style: Style) -> str:
    """Style a trailing parenthetical remark in muted slate while keeping the lead intact."""
    match = _TAIL_PAREN_RE.match(text)
    if match and match.group(1):
        return match.group(1) + style.muted(match.group(2))
    return text


def _wrap_summary_text(text: str, avail: int, style: Style, inactive: bool) -> list[str]:
    """Wrap summary text while muting a trailing parenthetical threshold note even across line breaks."""
    clean = style.clean(text)
    if inactive:
        return [style.dim(line) for line in fmt.wrap_lines(clean, avail)]
    match = _TAIL_PAREN_RE.match(clean)
    if not match or not match.group(1):
        return fmt.wrap_lines(clean, avail)
    body, paren = match.group(1), match.group(2).strip()
    if fmt.display_width(clean) <= avail:
        return [f"{body}  {style.muted(paren)}"]
    body_lines = fmt.wrap_lines(body, avail)
    if fmt.display_width(body_lines[-1]) + 2 + fmt.display_width(paren) <= avail:
        body_lines[-1] = f"{body_lines[-1]}  {style.muted(paren)}"
        return body_lines
    return body_lines + [style.muted(line) for line in fmt.wrap_lines(paren, avail)]


def _pct_styled(pct_val: float, level: Level | None, style: Style, *, acknowledged: bool = False) -> str:
    raw = fmt.pad_left(fmt.pct(pct_val), 5)
    if acknowledged:
        return style.known(raw)
    if level is not None and level > Level.OK:
        return style.level(level, raw)
    return style.bold(raw)


def _render_disk_row(row: Row, label: str, label_w: int, fstype_w: int, style: Style, width: int,
                     *, acknowledged: bool = False) -> list[str]:
    extra = row.extra
    pct_val, meter_lvl = row.meter
    bw = _bar_width(width)
    fstype_plain = style.clean(str(extra["fstype"]))
    fstype = fmt.pad_right(fstype_plain, fstype_w)
    bar_str = style.bar(pct_val, meter_lvl, bw, known=acknowledged)
    pct_str = _pct_styled(pct_val, meter_lvl, style, acknowledged=acknowledged)
    used_s = fmt.size(extra["used"])
    size_s = fmt.size(extra["size"])
    avail_s = fmt.size(extra["avail"])
    size_pair_plain = f"{used_s} / {size_s}"
    size_pair_styled = f"{used_s} {style.muted('/ ' + size_s)}"
    tail_parts = [f"({avail_s} free)"]
    if extra.get("readonly"):
        tail_parts.append("read-only")
    if extra.get("inodes_text"):
        tail_parts.append(style.clean(str(extra["inodes_text"])))
    tail_plain = "  " + f" {style.g.sep} ".join(tail_parts)
    tail_styled = "  " + style.muted(f" {style.g.sep} ".join(tail_parts))
    badge_str = style.inline_badge(row.level, acknowledged=acknowledged)
    badge_plain = fmt.strip_ansi(badge_str)

    gauge_indent = 2 + label_w + 2 + fstype_w + 2
    label_styled = _mute_paren_suffix(label, style)
    lines: list[str] = []
    if fmt.display_width(label) <= label_w:
        lbl = fmt.pad_right(label_styled, label_w)
        head = f"  {lbl}  {style.muted(fstype)}  {bar_str}  {pct_str}  "
    else:
        lines.append(f"  {label_styled}")
        head = f"  {' ' * label_w}  {style.muted(fstype)}  {bar_str}  {pct_str}  "

    head_w = fmt.display_width(head)
    size_w = fmt.display_width(size_pair_plain)
    tail_w = fmt.display_width(tail_plain)
    badge_w = (2 + fmt.display_width(badge_plain)) if badge_plain else 0
    if head_w + size_w + tail_w + badge_w <= width:
        end = f"{size_pair_styled}{tail_styled}" + (f"  {badge_str}" if badge_str else "")
        lines.append(head + end)
    elif head_w + size_w + badge_w <= width:
        lines.append(head + size_pair_styled + (f"  {badge_str}" if badge_str else ""))
        lines.extend(_wrap_block(tail_plain.strip(), gauge_indent, width, style, transform=style.muted))
    else:
        lines.append(head + size_pair_styled)
        extra_text = tail_plain.strip()
        if extra_text:
            lines.extend(_wrap_block(extra_text, gauge_indent, width, style, transform=style.muted))
        if badge_str:
            lines.append(" " * gauge_indent + badge_str)
    for more in row.more:
        lines.extend(_render_more_line(more, gauge_indent, width, style))
    return lines


def _render_unmounted_disk_row(row: Row, label: str, label_w: int, fstype_w: int, style: Style, width: int,
                               *, acknowledged: bool = False) -> list[str]:
    fstype_plain = style.clean(str(row.extra.get("fstype") or "-"))
    fstype = fmt.pad_right(fstype_plain, fstype_w)
    detail = style.clean(str(row.extra.get("detail") or row.text))
    badge_str = style.inline_badge(row.level, acknowledged=acknowledged)
    indent = 2 + label_w + 2 + fstype_w + 2
    label_styled = _mute_paren_suffix(label, style)
    lines: list[str] = []
    if fmt.display_width(label) <= label_w:
        lbl = fmt.pad_right(label_styled, label_w)
        head = f"  {lbl}  {style.muted(fstype)}  "
    else:
        lines.append(f"  {label_styled}")
        head = f"  {' ' * label_w}  {style.muted(fstype)}  "
    avail = max(20, width - indent)
    wrapped = fmt.wrap_lines(detail, avail)
    text_style = (lambda s: s) if (row.level is not None and row.level > Level.OK and not acknowledged) else style.muted
    first = text_style(wrapped[0])
    fits_badge = (
        badge_str
        and fmt.display_width(head) + fmt.display_width(wrapped[0]) + 2 + fmt.display_width(badge_str) <= width
    )
    if fits_badge:
        lines.append(f"{head}{first}  {badge_str}")
        badge_str = ""
    else:
        lines.append(f"{head}{first}")
    for cont in wrapped[1:]:
        lines.append(" " * indent + text_style(cont))
    if badge_str:
        lines.append(" " * indent + badge_str)
    for more in row.more:
        lines.extend(_render_more_line(more, indent, width, style))
    return lines


def _render_drive_row(row: Row, label: str, style: Style, width: int, *, acknowledged: bool = False) -> list[str]:
    parts = [style.clean(p) for p in row.extra.get("parts") or []]
    holds = [p for p in parts if p.startswith("holds ")]
    metrics = [p for p in parts if not p.startswith("holds ")]
    dot = style.status_dot(row.level, acknowledged=acknowledged)
    indent = 5
    avail = max(30, width - indent)
    if acknowledged or (row.level is not None and row.level > Level.OK):
        lines = [f"  {style.bold(label)}  {dot}"]
        indent = 4
        avail = max(30, width - indent)
    else:
        lines = [f"  {dot}  {style.bold(label)}"]
    for group in _pack_joined(metrics, avail, style):
        lines.append(" " * indent + _style_joined_line(group, style))
    for item in holds:
        lines.extend(_wrap_block(item, indent, width, style, transform=style.muted))
    for more in row.more:
        lines.extend(_render_more_line(more, indent, width, style))
    return lines


def _render_sensor_row(row: Row, style: Style, width: int, *, acknowledged: bool = False) -> list[str]:
    grid = row.extra.get("sensor_grid") or []
    indent = 2
    avail = max(36, width - indent)
    cols = 3 if avail >= 66 else (2 if avail >= 42 else 1)
    name_w = max((fmt.display_width(style.clean(g)) for g, *_r in grid), default=9)
    unit = "°C" if style.unicode else "C"
    cells = []
    for group, celsius, crit, lvl in grid:
        temp = fmt.pad_left(f"{celsius:.0f} {unit}", 6)
        eff_lvl = Level.OK if acknowledged else lvl
        temp_styled = style.level(eff_lvl, temp) if eff_lvl > Level.OK else style.bold(temp)
        limit = f" {style.muted(f'(limit {crit:.0f} {unit})')}" if (lvl > Level.OK and crit is not None) else ""
        cells.append(f"{style.muted(fmt.pad_right(style.clean(group), name_w))} {temp_styled}{limit}")
    col_widths = [
        max((fmt.display_width(cells[i]) for i in range(c, len(cells), cols)), default=0)
        for c in range(cols)
    ]
    sep = f"  {style.rule(style.g.sep)}  "
    lines = []
    for i in range(0, len(cells), cols):
        chunk = cells[i: i + cols]
        rendered = sep.join(
            fmt.pad_right(cell, col_widths[j]) if j < len(chunk) - 1 else cell
            for j, cell in enumerate(chunk)
        )
        lines.append(" " * indent + rendered)
    badge_str = style.inline_badge(row.level, acknowledged=acknowledged)
    if badge_str:
        if fmt.display_width(lines[0]) + 2 + fmt.display_width(badge_str) <= width:
            lines[0] = f"{lines[0]}  {badge_str}"
        else:
            lines.append(" " * indent + badge_str)
    return lines


def _render_watch_row(row: Row, label: str, label_w: int, style: Style, width: int,
                      known: set[str], counted: set[str], *, acknowledged: bool = False) -> list[str]:
    meters = row.extra.get("watch_meters") or []
    indent = 2 + label_w + 2
    bw = 8 if width <= 78 else (COMPACT_BAR_WIDTH if width <= 96 else BAR_WIDTH)
    name_w = max((fmt.display_width(style.clean(entry[0])) for entry in meters), default=15)
    lines = []
    for idx, entry in enumerate(meters):
        name, pct_val, step, ratio = entry[0], entry[1], entry[2], entry[3]
        mkey = entry[4] if len(entry) > 4 else ""
        m_ack = (mkey in known and mkey not in counted) if mkey else acknowledged
        bar_str = style.bar(pct_val, step, bw, known=m_ack)
        pct_str = _pct_styled(pct_val, step, style, acknowledged=m_ack)
        badge_str = style.inline_badge(step, acknowledged=m_ack)
        ratio_clean = style.clean(ratio).replace(" of ", " / ")
        lead = f"  {style.muted(fmt.pad_right(label, label_w))}  " if idx == 0 else " " * indent
        core = f"{style.muted(fmt.pad_right(style.clean(name), name_w))}  {bar_str}  {pct_str}"
        line = lead + core
        if fmt.display_width(line) + 2 + fmt.display_width(ratio_clean) <= width:
            line += f"  {style.muted(ratio_clean)}"
            if badge_str and fmt.display_width(line) + 2 + fmt.display_width(badge_str) <= width:
                line += f"  {badge_str}"
                lines.append(line)
            else:
                lines.append(line)
                if badge_str:
                    lines.append(" " * (indent + name_w + 2) + badge_str)
        else:
            lines.append(line)
            tail = style.muted(ratio_clean) + (f"  {badge_str}" if badge_str else "")
            lines.append(" " * (indent + name_w + 2) + tail)
    return lines


def _render_cloud_row(row: Row, label: str, label_w: int, style: Style, width: int,
                      *, acknowledged: bool = False) -> list[str]:
    parts = [style.clean(p) for p in row.extra.get("parts") or []]
    plan_meter = row.extra.get("plan_meter")
    indent = 2 + label_w + 2
    bw = _bar_width(width)
    lbl = style.muted(fmt.pad_right(label, label_w))
    dot = style.status_dot(row.level, acknowledged=acknowledged)

    def _plan_line(pm) -> str:
        pct_val, q_lvl, detail = pm
        bar_str = style.bar(pct_val, q_lvl, bw, known=acknowledged)
        pct_str = _pct_styled(pct_val, q_lvl, style, acknowledged=acknowledged)
        clean_detail = style.clean(detail)
        if " of " in clean_detail:
            left_d, right_d = clean_detail.split(" of ", 1)
            detail_styled = f"{left_d} {style.muted('/ ' + right_d)}"
        else:
            detail_styled = clean_detail
        q_badge = style.inline_badge(q_lvl, acknowledged=acknowledged)
        tail = f"  {q_badge}" if q_badge else ""
        return f"{bar_str}  {pct_str}  {detail_styled}{tail}"

    if plan_meter and len(parts) == 1:
        return [f"  {lbl}  {_plan_line(plan_meter)}"]

    non_plan = [p for p in parts if not p.startswith("plan ")]
    log_notes = [
        p for p in non_plan
        if p.startswith("its log ") or p.startswith("its request ")
        or (" takes " in p and p.endswith(" on this disk"))
    ]
    primary = [p for p in non_plan if p not in log_notes]
    lines: list[str] = []
    if primary:
        dot_prefix = f"{dot} " if dot else ""
        dot_w = fmt.display_width(dot_prefix)
        packed = _pack_joined(primary, max(24, width - indent - dot_w), style)
        lines.append(f"  {lbl}  {dot_prefix}{_style_joined_line(packed[0], style)}")
        for cont in packed[1:]:
            lines.append(" " * (indent + (2 if row.level == Level.OK and not acknowledged else 0))
                         + _style_joined_line(cont, style))
    if plan_meter:
        bar_line = _plan_line(plan_meter)
        if not lines:
            lines.append(f"  {lbl}  {bar_line}")
        else:
            sub_indent = indent + (2 if row.level == Level.OK and not acknowledged else 0)
            lines.append(" " * sub_indent + bar_line)
    note_indent = indent + (2 if lines and row.level == Level.OK and not acknowledged and primary else 0)
    for note in log_notes:
        lines.extend(_wrap_block(note, note_indent, width, style, transform=style.muted))
    if not lines:
        dot_prefix = f"{dot} " if dot else ""
        lines.append(f"  {lbl}  {dot_prefix}{style.clean(row.text)}")
    for more in row.more:
        lines.extend(_render_more_line(more, note_indent, width, style))
    return lines


def _render_space_section(section: Section, style: Style, width: int) -> list[str]:
    lines: list[str] = []
    groups: list[tuple[str, list[Row]]] = []
    for row in section.rows:
        gkey = row.group or row.tag or "other"
        if not groups or groups[-1][0] != gkey:
            groups.append((gkey, [row]))
        else:
            groups[-1][1].append(row)

    # Extract per-group totals from section.meta ("366 MiB safe · 9.63 GiB review") when present.
    group_totals: dict[str, str] = {}
    for token in (section.meta or "").split(" · "):
        parts = token.strip().rsplit(" ", 1)
        if len(parts) == 2 and parts[1] in SPACE_GROUP_HEADS:
            group_totals[parts[1]] = f"({parts[0]})"

    size_w = max(9, max((fmt.display_width(style.clean(r.label)) for r in section.rows), default=9))
    body_indent = 4 + size_w + 2
    for idx, (gkey, rows) in enumerate(groups):
        if idx > 0:
            lines.append("")
        heading = SPACE_GROUP_HEADS.get(gkey, gkey.capitalize())
        lines.append("  " + style.subhead(heading, group_totals.get(gkey, "")))
        for row in rows:
            size_plain = fmt.pad_left(style.clean(row.label), size_w)
            size_styled = style.dim(size_plain) if gkey == "kept" else style.bold(size_plain)
            text_clean = style.clean(row.text)
            if gkey == "safe":
                match = _SAFE_FREE_RE.search(text_clean)
                item_id = match.group(1) if match else ""
                title = text_clean[: match.start()] if match else text_clean
                tag_plain = f"[{item_id}]" if item_id else ""
                tag_styled = style.teal(tag_plain) if tag_plain else ""
                avail = max(24, width - body_indent)
                if tag_plain and fmt.display_width(title) + 2 + fmt.display_width(tag_plain) <= avail:
                    gap = width - body_indent - fmt.display_width(title) - fmt.display_width(tag_plain)
                    lines.append(f"    {size_styled}  {title}{' ' * max(2, gap)}{tag_styled}")
                else:
                    wrapped = fmt.wrap_lines(title, avail)
                    lines.append(f"    {size_styled}  {wrapped[0]}")
                    for cont in wrapped[1:]:
                        lines.append(" " * body_indent + cont)
                    if tag_styled:
                        lines.append(" " * body_indent + tag_styled)
            elif gkey == "kept":
                wrapped = fmt.wrap_lines(text_clean, max(24, width - body_indent))
                lines.append(f"    {size_styled}  {style.dim(wrapped[0])}")
                for cont in wrapped[1:]:
                    lines.append(" " * body_indent + style.dim(cont))
            else:
                wrapped = fmt.wrap_lines(text_clean, max(24, width - body_indent))
                lines.append(f"    {size_styled}  {wrapped[0]}")
                for cont in wrapped[1:]:
                    lines.append(" " * body_indent + cont)
            for more in row.more:
                lines.extend(_render_more_line(more, body_indent, width, style))
    for note in section.notes:
        for line in note.splitlines():
            lines.extend(_wrap_block(line, 2, width, style, transform=style.muted_italic))
    return lines


def _common_since(rows: list[Row], style: Style) -> str:
    stamps: set[str] = set()
    for row in rows:
        match = _SINCE_SUFFIX_RE.search(style.clean(row.text))
        if not match:
            return ""
        stamps.add(match.group(1))
    return next(iter(stamps)) if len(stamps) == 1 else ""


def _render_folders_section(section: Section, style: Style, width: int) -> list[str]:
    lines: list[str] = []
    groups: list[tuple[str, list[Row]]] = []
    for row in section.rows:
        gkey = row.group or row.tag or "largest"
        if not groups or groups[-1][0] != gkey:
            groups.append((gkey, [row]))
        else:
            groups[-1][1].append(row)

    size_w = max(9, max((fmt.display_width(style.clean(r.label)) for r in section.rows), default=9))
    body_indent = 4 + size_w + 2
    for idx, (gkey, rows) in enumerate(groups):
        if idx > 0:
            lines.append("")
        if gkey.startswith("largest:"):
            heading = FOLDER_GROUP_HEADS["largest"]
            disk = rows[0].extra.get("disk") or gkey.split(":", 1)[1]
            disk_label = rows[0].extra.get("disk_label") or ""
            shared_since = ""
            meta = f"({disk} {style.g.sep} {disk_label})" if disk_label else f"({disk})"
        else:
            heading = FOLDER_GROUP_HEADS.get(gkey, gkey.capitalize())
            shared_since = _common_since(rows, style) if gkey in ("grew", "new") else ""
            meta = f"(since {shared_since})" if shared_since else ""
        lines.append("  " + style.subhead(heading, meta))
        for row in rows:
            size_plain = fmt.pad_left(style.clean(row.label), size_w)
            is_kept = bool(row.extra.get("kept"))
            if gkey == "grew":
                size_styled = style.level(Level.NOTICE, size_plain, bold_elevated=False)
            elif is_kept:
                size_styled = style.dim(size_plain)
            else:
                size_styled = style.bold(size_plain)

            text_clean = style.clean(row.text)
            if shared_since:
                text_clean = _SINCE_SUFFIX_RE.sub("", text_clean)

            if row.meter is not None and (gkey == "largest" or gkey.startswith("largest:")):
                share, _lvl = row.meter
                bw = COMPACT_BAR_WIDTH
                bar_str = style.bar(share, None, bw, muted=is_kept)
                text_indent = body_indent + bw + 2
                avail = max(20, width - text_indent)
                if "  (kept:" in text_clean:
                    main_part, kept_note = text_clean.split("  (kept:", 1)
                    kept_full = "(kept:" + kept_note
                    if fmt.display_width(main_part) + 2 + fmt.display_width(kept_full) <= avail:
                        lines.append(f"    {size_styled}  {bar_str}  {main_part}  {style.muted(kept_full)}")
                    else:
                        lines.append(f"    {size_styled}  {bar_str}  {main_part}")
                        lines.extend(_wrap_block(kept_full, text_indent, width, style, transform=style.muted))
                else:
                    lines.append(f"    {size_styled}  {bar_str}  {text_clean}")
            elif gkey == "old file" and ", untouched since " in text_clean:
                path_part, age_part = text_clean.split(", untouched since ", 1)
                note = f"(untouched since {age_part})"
                avail = max(24, width - body_indent)
                if fmt.display_width(path_part) + 2 + fmt.display_width(note) <= avail:
                    lines.append(f"    {size_styled}  {path_part}  {style.muted(note)}")
                else:
                    lines.append(f"    {size_styled}  {path_part}")
                    lines.extend(_wrap_block(note, body_indent, width, style, transform=style.muted))
            else:
                lines.append(f"    {size_styled}  {text_clean}")
    for note in section.notes:
        for line in note.splitlines():
            lines.extend(_wrap_block(line, 2, width, style, transform=style.muted_italic))
    return lines


def _rows(section: Section, style: Style, width: int) -> list[str]:
    if section.id == "space" and section.rows:
        return _render_space_section(section, style, width)
    if section.id == "folders" and section.rows:
        return _render_folders_section(section, style, width)

    lines: list[str] = []
    known = {f.key for f in section.findings if f.acknowledged}
    counted = {f.key for f in section.findings if not f.acknowledged and f.level > Level.OK}
    label_cap = 22 if section.id in ("disks", "clouds") else 24
    raw_label_w = max(
        (fmt.display_width(style.clean(r.label)) for r in section.rows
         if not (section.id == "drives" and r.extra.get("parts"))
         and not r.extra.get("sensor_grid")),
        default=8,
    )
    label_w = min(label_cap, max(8, raw_label_w))
    fstype_w = max((len(str(r.extra.get("fstype") or "")) for r in section.rows), default=5)
    last_group = ""
    for row in section.rows:
        if row.group and last_group and row.group != last_group:
            lines.append("")
        if row.group:
            last_group = row.group
        acknowledged = _row_acknowledged(row, known, counted)
        label = style.clean(row.label)
        if section.id == "disks" and row.extra.get("fstype") and row.meter is not None:
            lines.extend(_render_disk_row(row, label, label_w, fstype_w, style, width, acknowledged=acknowledged))
            continue
        if section.id == "disks" and row.extra.get("unmounted"):
            lines.extend(_render_unmounted_disk_row(row, label, label_w, fstype_w, style, width,
                                                    acknowledged=acknowledged))
            continue
        if section.id == "drives" and row.extra.get("parts"):
            lines.extend(_render_drive_row(row, label, style, width, acknowledged=acknowledged))
            continue
        if row.extra.get("sensor_grid"):
            lines.extend(_render_sensor_row(row, style, width, acknowledged=acknowledged))
            continue
        if row.extra.get("watch_meters"):
            lines.extend(_render_watch_row(row, label, label_w, style, width, known, counted,
                                           acknowledged=acknowledged))
            continue
        if section.id == "clouds" and row.extra.get("parts"):
            lines.extend(_render_cloud_row(row, label, label_w, style, width, acknowledged=acknowledged))
            continue

        # Standard labelled detail row (Firmware, System, Battery, Backups, error rows).
        use_plain_label = section.id == "disks"
        if fmt.display_width(label) <= label_w:
            padded = fmt.pad_right(label, label_w)
            lbl_styled = padded if use_plain_label else style.muted(padded)
            indent = 2 + label_w + 2
            prefix = f"  {lbl_styled}  "
        else:
            lines.append(f"  {label if use_plain_label else style.muted(label)}")
            indent = 4
            prefix = " " * indent

        if row.meter is not None:
            pct_val, m_lvl = row.meter
            bw = _bar_width(width)
            bar_str = style.bar(pct_val, m_lvl, bw, known=acknowledged)
            pct_str = _pct_styled(pct_val, m_lvl, style, acknowledged=acknowledged)
            text_clean = style.clean(row.text)
            suffix = f" ({fmt.pct(pct_val)})"
            if text_clean.endswith(suffix):
                text_clean = text_clean[: -len(suffix)]
            if " of " in text_clean:
                left_t, right_t = text_clean.split(" of ", 1)
                body_styled = f"{left_t} {style.muted('/ ' + right_t)}"
            else:
                body_styled = _mute_paren_suffix(text_clean, style)
            badge_str = style.inline_badge(row.level, acknowledged=acknowledged)
            head = f"{prefix}{bar_str}  {pct_str}  "
            head_w = fmt.display_width(head)
            body_w = fmt.display_width(body_styled)
            badge_w = (2 + fmt.display_width(badge_str)) if badge_str else 0
            if head_w + body_w + badge_w <= width:
                lines.append(head + body_styled + (f"  {badge_str}" if badge_str else ""))
            else:
                lines.append(head + body_styled)
                if badge_str:
                    lines.append(" " * indent + badge_str)
            for more in row.more:
                lines.extend(_render_more_line(more, indent, width, style))
            continue

        dot = style.status_dot(row.level, acknowledged=acknowledged) if row.level is not None else ""
        if dot and (acknowledged or (row.level is not None and row.level > Level.OK)):
            dot_prefix = f"{dot}  "
        elif dot:
            dot_prefix = f"{dot} "
        else:
            dot_prefix = ""
        dot_w = fmt.display_width(dot_prefix)
        text_clean = style.clean(row.text)
        avail = max(24, width - indent - dot_w)
        wrapped = fmt.wrap_lines(text_clean, avail)
        first = style.dim(wrapped[0]) if row.tag == "kept" else _mute_paren_suffix(wrapped[0], style)
        lines.append(f"{prefix}{dot_prefix}{first}")
        cont_indent = indent + (2 if dot and row.level == Level.OK and not acknowledged else 0)
        for cont in wrapped[1:]:
            cont_styled = style.dim(cont) if row.tag == "kept" else _mute_paren_suffix(cont, style)
            lines.append(" " * cont_indent + cont_styled)
        for more in row.more:
            lines.extend(_render_more_line(more, cont_indent, width, style))
    for note in section.notes:
        for line in note.splitlines():
            lines.extend(_wrap_block(line, 2, width, style, transform=style.muted_italic))
    return lines


def _header(report: Report, style: Style, width: int) -> list[str]:
    machine = report.machine
    right_primary = machine.get("name") or machine.get("hostname") or ""
    right_secondary = machine.get("os") or ""
    model = machine.get("model") or "unknown model"
    chassis = machine.get("chassis") or ""
    model_str = f"{model} ({chassis})" if chassis else model
    sub_parts = [fmt.stamp(report.generated), model_str]
    if machine.get("uptime_s") is not None:
        sub_parts.append(f"up {fmt.duration(machine['uptime_s'])}")
    out = header_card("deskcheck", f"v{report.version}", right_primary, right_secondary, sub_parts, style, width)

    meta_parts: list[str] = []
    if machine.get("kernel"):
        meta_parts.append(f"kernel {machine['kernel']}")
    home = report.home or os.path.expanduser("~")
    if report.config_file:
        meta_parts.append(f"settings {fmt.home_path(report.config_file, home)}")
    if report.disk_filter:
        word = "disk" if len(report.disk_filter) == 1 else "disks"
        meta_parts.append(f"{word} {', '.join(report.disk_filter)}")
    if meta_parts:
        sep = f"  {style.g.sep}  "
        meta_text = sep.join(style.clean(p) for p in meta_parts)
        prefix = f"  {style.muted(fmt.pad_right('System', 14))}  "
        wrapped = fmt.wrap_lines(meta_text, max(24, width - 18))
        out.append(prefix + style.muted(wrapped[0]))
        for cont in wrapped[1:]:
            out.append(" " * 18 + style.muted(cont))
    for note in report.notes:
        out.extend(_wrap_block(note, 2, width, style, transform=style.muted_italic))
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
    name_w = max((fmt.display_width(style.clean(line.name)) for s in report.sections for line in s.summary), default=10)
    indent = 2 + BADGE_WIDTH + 2 + name_w + 2
    claimed: set[str] = set()
    for section in report.sections:
        for line in section.summary:
            level, known_only = summary_level(report, line.prefixes)
            claimed.update(f.key for f in report.findings if f.key.startswith(line.prefixes))
            inactive = bool(line.state and level == Level.OK and not known_only)
            if inactive:
                mark = badge(None, style, state=line.state, uppercase=True)
            else:
                mark = badge(level, style, acknowledged=known_only, uppercase=True)
            wrapped = _wrap_summary_text(line.text, max(24, cols - indent), style, inactive)
            name_cell = fmt.pad_right(style.clean(line.name), name_w)
            name_styled = style.dim(name_cell) if inactive else style.bold(name_cell)
            out.append(f"  {mark}  {name_styled}  {wrapped[0]}")
            for cont in wrapped[1:]:
                out.append(" " * indent + cont)
    others = [f for f in report.counted() if f.key not in claimed]
    if others:
        level = max(f.level for f in others)
        mark = badge(level, style, uppercase=True)
        wrapped = fmt.wrap_lines(style.clean("; ".join(f.message for f in others)), max(24, cols - indent))
        out.append(f"  {mark}  {style.bold(fmt.pad_right('Other', name_w))}  {wrapped[0]}")
        for cont in wrapped[1:]:
            out.append(" " * indent + cont)
    out.append("")
    out.append(banner_rule(style, cols))
    out.append(overall(report, style, cols))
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
        out.append("  " + style.level(Level.OK, f"{style.g.ok} Everything checked is in order."))
    out.append("")
    out.append(banner_rule(style, cols))
    out.append(overall(report, style, cols))
    return "\n".join(out) + "\n"


def _finding_lines(finding: Finding, style: Style, width: int = DEFAULT_WIDTH) -> list[str]:
    mark = badge(finding.level, style, acknowledged=finding.acknowledged)
    indent = 2 + BADGE_WIDTH + 2
    wrapped = fmt.wrap_lines(style.clean(finding.message), max(24, width - indent))
    first = style.muted(wrapped[0]) if finding.acknowledged else wrapped[0]
    lines = [f"  {mark}  {first}"]
    for cont in wrapped[1:]:
        lines.append(" " * indent + (style.muted(cont) if finding.acknowledged else cont))
    if finding.acknowledged and finding.reason:
        lines.extend(_wrap_block(f"accepted in the settings: {finding.reason}", indent, width, style,
                                 transform=style.muted_italic))
        return lines
    if finding.hint:
        lines.extend(_wrap_block(finding.hint, indent, width, style, transform=style.muted_italic))
    if finding.command:
        lines.append(" " * indent + style.command("$ " + style.clean(finding.command)))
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


def overall(report: Report, style: Style, width: int | None = None) -> str:
    del width
    level = report.status
    summary = style.clean(counts(report))
    if style.enabled:
        return (f"  {style.pill(level)}  {style.bold(f'exit {report.exit_code}')}  "
                f"{style.muted(style.g.sep)}  {summary}")
    return f"  Overall  {level.word} (exit {report.exit_code})  {style.g.sep}  {summary}"


def _strip_plan_pct(body: str, pct_val: float) -> str:
    """Remove duplicate ``plan XX % (...)`` percentage beside a gauge without harming other parentheses."""
    pattern = re.compile(r"\bplan " + re.escape(fmt.pct(pct_val)) + r" \(([^()]+)\)")
    return pattern.sub(r"plan \1", body, count=1)


def brief_report(report: Report, style: Style, width: int | None = None) -> str:
    cols = terminal_width(width)
    machine = report.machine
    who = machine.get("model") or "unknown model"
    if machine.get("name"):
        who = f"{machine['name']}, {who}"
    if machine.get("chassis"):
        who = f"{who} ({machine['chassis']})"
    clock = fmt.when(report.generated, report.generated)
    sep = f"  {style.g.sep}  "
    avail_who = max(12, cols - fmt.display_width(f"deskcheck{sep}{sep}{clock}"))
    who_clean = fmt.truncate(style.clean(who), avail_who, unicode=style.unicode)
    out = [
        f"{style.heading('deskcheck')}{style.muted(sep)}{who_clean}{style.muted(sep + clock)}",
        banner_rule(style, cols),
    ]
    known = {f.key for f in report.findings if f.acknowledged}
    counted = {f.key for f in report.findings if not f.acknowledged and f.level > Level.OK}
    rows: list[tuple[str, Row, bool]] = []
    for section in report.sections:
        for row in section.brief:
            ack = _row_acknowledged(row, known, counted)
            rows.append((BRIEF_LABELS.get(section.id, section.title), row, ack))
    kind_w = max(6, max((fmt.display_width(style.clean(k)) for k, _r, _a in rows), default=6))
    short_labels = [fmt.display_width(style.clean(row.label)) for _k, row, _a in rows
                    if row.meter is not None or fmt.display_width(style.clean(row.label)) <= 16]
    label_w = min(18, max(short_labels, default=8))
    brief_bw = _bar_width(cols, brief=True)
    for kind, row, ack in rows:
        lvl = Level.OK if ack else (row.level or Level.OK)
        kind_padded = fmt.pad_right(style.clean(kind), kind_w)
        if ack:
            mark = style.known(kind_padded)
        elif lvl > Level.OK:
            mark = style.level(lvl, kind_padded)
        else:
            mark = style.muted(kind_padded)
        label_clean = style.clean(row.label)
        if row.meter is not None:
            label_trunc = fmt.truncate(label_clean, label_w, unicode=style.unicode)
            label_padded = fmt.pad_right(_mute_paren_suffix(label_trunc, style), label_w)
            pct_val, m_lvl = row.meter
            bar_str = style.bar(pct_val, m_lvl, brief_bw, known=ack)
            pct_str = _pct_styled(pct_val, m_lvl, style, acknowledged=ack)
            body = _strip_plan_pct(style.clean(row.text), pct_val).replace(" of ", " / ")
            head = f"  {mark}  {label_padded}  {bar_str}  {pct_str}  "
            head_w = fmt.display_width(head)
            avail = max(20, cols - head_w)
            wrapped = fmt.wrap_lines(body, avail)
            out.append(head + wrapped[0])
            for cont in wrapped[1:]:
                out.append(" " * head_w + cont)
        else:
            effective_lw = max(label_w, fmt.display_width(label_clean))
            label_padded = fmt.pad_right(label_clean, effective_lw)
            indent = 2 + kind_w + 2 + effective_lw + 2
            wrapped = fmt.wrap_lines(style.clean(row.text), max(24, cols - indent))
            out.append(f"  {mark}  {label_padded}  {wrapped[0]}")
            for cont in wrapped[1:]:
                out.append(" " * indent + cont)
    said = ("space.",)
    shown_findings = [
        f for f in sorted(report.counted(), key=lambda f: -f.level)
        if not (f.key.startswith(said) and f.level < Level.WARNING)
    ]
    out.append(banner_rule(style, cols))
    for finding in shown_findings:
        word = finding.level.word if finding.level >= Level.WARNING else finding.level.lower.capitalize()
        mark = style.level(finding.level, fmt.pad_right(f"{style.glyph(finding.level)} {word}", BADGE_WIDTH))
        indent = 2 + BADGE_WIDTH + 2
        wrapped = fmt.wrap_lines(style.clean(finding.message), max(24, cols - indent))
        out.append(f"  {mark}  {wrapped[0]}")
        for cont in wrapped[1:]:
            out.append(" " * indent + cont)
        if finding.command:
            out.append(" " * indent + style.command("$ " + style.clean(finding.command)))
        elif finding.hint and finding.level >= Level.WARNING:
            out.extend(_wrap_block(finding.hint, indent, cols, style, transform=style.muted_italic))
    out.append(overall(report, style, cols))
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
    if report.disk_filter:
        data["disk_filter"] = list(report.disk_filter)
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
