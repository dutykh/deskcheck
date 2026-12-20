# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Theme-aware ``--help`` screen and compact plain-text ``-h`` summary.

``--help`` renders the full CLI reference with the same rounded header card, framed Title Case
headings, colour hierarchy and Unicode/ASCII adaptation as the live report and ``--doctor``.
``-h`` renders a compact, pure-ASCII plain-text summary (usage and options, zero ANSI escapes)
that fits comfortably on one screen. Option definitions come straight from the argument parser
so neither view can drift from the options accepted on the command line.
"""

from __future__ import annotations

import argparse
import re

from deskcheck import __version__, fmt, render
from deskcheck.model import Level

GROUP_META: dict[str, str] = {
    "What to Print": "report views",
    "Disks": "selection and unmounted drives",
    "Appearance": "colours and glyphs",
    "Folder Survey": "disk usage",
    "Freeing Space": "safe clean-ups",
    "Alerts": "desktop and Telegram",
    "Settings & Diagnosis": "configuration and help",
}

QUICK_START: list[tuple[str, str, str]] = [
    ("deskcheck", "[options]", "full health report for this machine"),
    ("deskcheck --brief", "", "a dozen lines: disks, clouds, space, problems"),
    ("deskcheck --problems", "", "only what needs attention, with the overall verdict"),
    ("deskcheck --disk /data", "", "focus disks, drives, space and folders on one disk or label"),
    ("deskcheck --free list", "", "safe clean-ups and how much space each frees"),
    ("deskcheck --doctor", "", "what this machine offers to deskcheck"),
]

EXIT_CODES: list[tuple[int, str, Level | None, str]] = [
    (0, "OK", Level.OK, "nothing crossed a warning threshold (notices included)"),
    (1, "WARNING", Level.WARNING, "at least one warning threshold was crossed"),
    (2, "CRITICAL", Level.CRITICAL, "at least one critical problem was found"),
    (3, "USAGE", None, "a mistake in the command or in the settings"),
]

_DEFAULT_PAREN_RE = re.compile(r"(\(default(?::[^)]*)?\))")
_LABEL_W = 10


def _action_parts(action: argparse.Action) -> tuple[str, str, str]:
    """Return ``(short_flag, long_flag, metavar)`` for an option action."""
    shorts = [s for s in action.option_strings if s.startswith("-") and not s.startswith("--")]
    longs = [s for s in action.option_strings if s.startswith("--")]
    short = shorts[0] if shorts else ""
    long = longs[0] if longs else ""
    metavar = ""
    if action.nargs != 0:
        if isinstance(action.metavar, str):
            metavar = action.metavar
        elif action.dest:
            metavar = action.dest.upper()
    return short, long, metavar


def _format_spec(short: str, long: str, metavar: str, style: render.Style, *, gutter: bool) -> tuple[str, int]:
    """Format one option specification with exact visible width."""
    parts_plain: list[str] = []
    parts_styled: list[str] = []
    if short and long:
        parts_plain.append(f"{short}, {long}")
        parts_styled.append(f"{style.teal(short)}{style.muted(', ')}{style.teal(long)}")
    elif long:
        prefix = "    " if gutter else ""
        parts_plain.append(prefix + long)
        parts_styled.append(prefix + style.teal(long))
    elif short:
        parts_plain.append(short)
        parts_styled.append(style.teal(short))
    if metavar:
        parts_plain.append(f" {metavar}")
        parts_styled.append(f" {style.accent(metavar)}")
    plain = "".join(parts_plain)
    return "".join(parts_styled), fmt.display_width(plain)


def _style_desc(line: str, style: render.Style) -> str:
    """Keep descriptions clean foreground while softening ``(default...)`` notes."""
    if not style.enabled:
        return line
    return _DEFAULT_PAREN_RE.sub(lambda m: style.muted(m.group(1)), line)


def _visible_groups(parser: argparse.ArgumentParser) -> list[tuple[str, list[argparse.Action]]]:
    groups: list[tuple[str, list[argparse.Action]]] = []
    for group in parser._action_groups:
        actions = [a for a in group._group_actions if a.option_strings and a.help != argparse.SUPPRESS]
        if actions:
            groups.append((group.title or "Options", actions))
    return groups


def _render_usage(lines: list[str], style: render.Style, width: int) -> None:
    lines.append(render.section_rule("Usage", "quick start", style, width))
    cmd_widths = [
        fmt.display_width(f"$ {cmd}" + (f" {arg}" if arg else ""))
        for cmd, arg, _desc in QUICK_START
    ]
    col = max(cmd_widths) + 3
    stacked = 2 + col + 26 > width
    for cmd, arg, desc in QUICK_START:
        plain_cmd = f"$ {cmd}" + (f" {arg}" if arg else "")
        styled_cmd = style.command(f"$ {cmd}") + (f" {style.muted(arg)}" if arg else "")
        if stacked:
            lines.append(f"  {styled_cmd}")
            for wrapped in fmt.wrap_lines(style.clean(desc), max(20, width - 6)):
                lines.append("      " + style.muted(wrapped))
        else:
            pad = " " * max(2, col - fmt.display_width(plain_cmd))
            indent = 2 + col
            wrapped = fmt.wrap_lines(style.clean(desc), max(20, width - indent))
            lines.append(f"  {styled_cmd}{pad}{wrapped[0]}")
            for cont in wrapped[1:]:
                lines.append(" " * indent + cont)


def _render_options(lines: list[str], parser: argparse.ArgumentParser, style: render.Style, width: int) -> None:
    groups = _visible_groups(parser)
    gutter = width >= 72
    specs_by_group: list[tuple[str, list[tuple[str, int, str]]]] = []
    max_spec = 0
    for title, actions in groups:
        rows: list[tuple[str, int, str]] = []
        for action in actions:
            short, long, metavar = _action_parts(action)
            styled_spec, spec_w = _format_spec(short, long, metavar, style, gutter=gutter)
            max_spec = max(max_spec, spec_w)
            rows.append((styled_spec, spec_w, action.help or ""))
        specs_by_group.append((title, rows))

    desc_col = min(2 + max_spec + 3, max(20, width - 28))
    for title, rows in specs_by_group:
        lines.append("")
        lines.append(render.section_rule(title, GROUP_META.get(title, ""), style, width))
        for styled_spec, spec_w, help_text in rows:
            clean_help = style.clean(help_text)
            if 2 + spec_w + 2 <= desc_col:
                avail = max(20, width - desc_col)
                wrapped = fmt.wrap_lines(clean_help, avail)
                pad = " " * (desc_col - 2 - spec_w)
                lines.append(f"  {styled_spec}{pad}{_style_desc(wrapped[0], style)}")
                for cont in wrapped[1:]:
                    lines.append(" " * desc_col + _style_desc(cont, style))
            else:
                lines.append(f"  {styled_spec}")
                cont_indent = min(desc_col, 8)
                for wrapped in fmt.wrap_lines(clean_help, max(20, width - cont_indent)):
                    lines.append(" " * cont_indent + _style_desc(wrapped, style))


def _render_exit_codes(lines: list[str], style: render.Style, width: int) -> None:
    lines.append("")
    lines.append(render.section_rule("Exit Codes", "monitoring conventions", style, width))
    g = style.g
    badge_w = render.BADGE_WIDTH
    indent = 2 + 1 + 2 + badge_w + 3
    for code, word, level, desc in EXIT_CODES:
        num = style.bold(str(code))
        if level is not None:
            raw_badge = fmt.pad_right(f"{style.glyph(level)} {word}", badge_w)
            styled_badge = style.level(level, raw_badge)
        else:
            raw_badge = fmt.pad_right(f"{g.off} {word}", badge_w)
            styled_badge = style.muted(raw_badge)
        wrapped = fmt.wrap_lines(style.clean(desc), max(20, width - indent))
        lines.append(f"  {num}  {styled_badge}   {wrapped[0]}")
        for cont in wrapped[1:]:
            lines.append(" " * indent + cont)


def _kv_line(lines: list[str], label: str, plain: str, styled: str, style: render.Style, width: int, *,
             wrap_first=None, wrap_rest=None) -> None:
    key = style.muted(fmt.pad_right(label, _LABEL_W))
    indent = 2 + _LABEL_W + 2
    if indent + fmt.display_width(plain) <= width:
        lines.append(f"  {key}  {styled}")
        return
    wrapped = fmt.wrap_lines(style.clean(plain), max(20, width - indent))
    first_fn = wrap_first if wrap_first is not None else (lambda s: s)
    rest_fn = wrap_rest if wrap_rest is not None else first_fn
    lines.append(f"  {key}  {first_fn(wrapped[0])}")
    for cont in wrapped[1:]:
        lines.append(" " * indent + rest_fn(cont))


def _render_settings(lines: list[str], style: render.Style, width: int) -> None:
    lines.append("")
    lines.append(render.section_rule("Settings & Environment", "customising", style, width))
    g = style.g
    file_plain = "~/.config/deskcheck/config.toml  (or $DESKCHECK_CONFIG)"
    file_styled = f"{style.clean('~/.config/deskcheck/config.toml')}  {style.muted('(or $DESKCHECK_CONFIG)')}"
    _kv_line(lines, "file", file_plain, file_styled, style, width)

    env_plain = "DESKCHECK_SECTION__KEY=VALUE  (every setting works in the environment)"
    env_styled = (f"{style.accent('DESKCHECK_SECTION__KEY=VALUE')}  "
                  f"{style.muted('(every setting works in the environment)')}")
    _kv_line(lines, "env vars", env_plain, env_styled, style, width)

    ex_plain = "$ DESKCHECK_DISKS__WARNING_PCT=85 deskcheck --brief"
    _kv_line(lines, "example", ex_plain, style.command(ex_plain), style, width,
             wrap_first=style.command, wrap_rest=style.teal)

    sep = f"  {g.sep}  "
    st_plain = f"$ deskcheck --init-config{sep}$ deskcheck --print-config"
    st_styled = (f"{style.command('$ deskcheck --init-config')}"
                 f"  {style.muted(g.sep)}  "
                 f"{style.command('$ deskcheck --print-config')}")
    indent = 2 + _LABEL_W + 2
    if indent + fmt.display_width(st_plain) <= width:
        _kv_line(lines, "starter", st_plain, st_styled, style, width)
    else:
        _kv_line(lines, "starter", "$ deskcheck --init-config",
                 style.command("$ deskcheck --init-config"), style, width)
        lines.append(" " * indent + style.command("$ deskcheck --print-config"))


def render_short_help(parser: argparse.ArgumentParser, width: int | None = None) -> str:
    """Render a compact, pure-ASCII plain-text summary for ``deskcheck -h``."""
    width = render.terminal_width(width)
    plain = render.Style(enabled=False, unicode=False)
    lines: list[str] = []
    lines.extend(fmt.wrap_lines(
        f"deskcheck {__version__} - health report for Linux desktops and laptops", width,
    ))
    lines.append("Usage: deskcheck [options]")
    lines.append("")

    groups = _visible_groups(parser)
    gutter = width >= 72
    specs_by_group: list[tuple[str, list[tuple[str, int, str]]]] = []
    max_spec = 0
    for title, actions in groups:
        rows: list[tuple[str, int, str]] = []
        for action in actions:
            short, long, metavar = _action_parts(action)
            spec, spec_w = _format_spec(short, long, metavar, plain, gutter=gutter)
            max_spec = max(max_spec, spec_w)
            rows.append((spec, spec_w, action.help or ""))
        specs_by_group.append((title, rows))

    desc_col = min(2 + max_spec + 2, max(18, width - 28))
    for title, rows in specs_by_group:
        lines.append(f"{plain.clean(title)}:")
        for spec, spec_w, help_text in rows:
            clean_help = plain.clean(help_text)
            if 2 + spec_w + 2 <= desc_col:
                avail = max(20, width - desc_col)
                wrapped = fmt.wrap_lines(clean_help, avail)
                pad = " " * (desc_col - 2 - spec_w)
                lines.append(f"  {spec}{pad}{wrapped[0]}")
                for cont in wrapped[1:]:
                    lines.append(" " * desc_col + cont)
            else:
                lines.append(f"  {spec}")
                cont_indent = min(desc_col, 8)
                for wrapped in fmt.wrap_lines(clean_help, max(20, width - cont_indent)):
                    lines.append(" " * cont_indent + wrapped)

    lines.append("")
    lines.extend(fmt.wrap_lines(
        "Run 'deskcheck --help' for the full styled guide with examples, exit codes and settings.",
        width,
    ))
    return "\n".join(lines) + "\n"


def render_help(parser: argparse.ArgumentParser, style: render.Style, width: int | None = None) -> str:
    """Render the complete styled help screen for ``deskcheck --help``."""
    width = render.terminal_width(width)
    sub_parts = ["disks & forecasts", "cloud sync", "drive health", "space to free", "system"]
    lines = render.header_card(
        "deskcheck", f"v{__version__}", "Linux desktop health", "command reference", sub_parts, style, width,
    )
    lines.append("")
    _render_usage(lines, style, width)
    _render_options(lines, parser, style, width)
    _render_exit_codes(lines, style, width)
    _render_settings(lines, style, width)
    return "\n".join(lines) + "\n"
