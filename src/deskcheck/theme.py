# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Colour palettes, terminal capability detection and Unicode/ASCII glyph sets.

Four selectable palettes (``dark``, ``light``, ``universal`` and ``ansi``) plus ``auto`` background
detection adapt cleanly across 24-bit truecolor, hand-matched 256-colour (SSH and tmux) and basic
16-colour terminals. The ``dark`` palette is calibrated directly to Tokyo Night Moon (``#222436``)
and the ``light`` palette to Tokyo Night Day (``#E1E2E7``) and light paper backgrounds, keeping
every text role at or above WCAG AA contrast and separating severity hues cleanly.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

THEMES = ("auto", "dark", "light", "universal", "ansi")
UNICODE_MODES = ("auto", "always", "never")

_TRUECOLOR_PROGRAMS = {
    "ghostty", "wezterm", "iterm.app", "vscode", "alacritty", "kitty", "hyper", "tabby", "zed", "herdr",
}


@dataclass(frozen=True)
class Palette:
    """SGR parameter sequences (without ESC[ and m) for every semantic role."""

    accent: str
    teal: str
    known: str
    ok: str
    notice: str
    warn: str
    crit: str
    muted: str
    dim: str
    rule: str
    pill_ok: str
    pill_notice: str
    pill_warn: str
    pill_crit: str


@dataclass(frozen=True)
class Glyphs:
    """Single-width box-drawing, gauge and status symbols."""

    tl: str
    tr: str
    bl: str
    br: str
    h: str
    v: str
    bar_full: str
    bar_half: str
    bar_empty: str
    ok: str
    notice: str
    warn: str
    crit: str
    known: str
    off: str
    na: str
    sub: str
    sep: str
    arrow: str
    ellipsis: str


UNICODE_GLYPHS = Glyphs(
    tl="╭", tr="╮", bl="╰", br="╯", h="─", v="│",
    bar_full="━", bar_half="╸", bar_empty="─",
    ok="●", notice="◆", warn="▲", crit="■", known="○", off="·", na="·",
    sub="▸", sep="·", arrow="→", ellipsis="…",
)

ASCII_GLYPHS = Glyphs(
    tl="+", tr="+", bl="+", br="+", h="-", v="|",
    bar_full="#", bar_half="=", bar_empty=".",
    ok="*", notice="~", warn="!", crit="X", known="o", off="-", na=".",
    sub=">", sep="|", arrow="->", ellipsis="...",
)

PALETTES: dict[tuple[str, str], Palette] = {
    # Tokyo Night Moon (#222436 background, #C8D3F5 foreground, #82AAFF accent)
    ("dark", "truecolor"): Palette(
        accent="38;2;130;170;255",      # #82AAFF Moon blue
        teal="38;2;79;214;190",         # #4FD6BE Moon teal
        known="38;2;134;225;252",       # #86E1FC Moon cyan
        ok="38;2;107;203;155",          # #6BCB9B calm emerald
        notice="38;2;255;199;119",      # #FFC777 Moon yellow
        warn="38;2;255;150;108",        # #FF966C Moon orange
        crit="38;2;255;117;127",        # #FF757F Moon red
        muted="38;2;130;139;184",       # #828BB8 Moon fg_dark
        dim="38;2;99;109;166",          # #636DA6 Moon comment
        rule="38;2;70;77;115",          # #464D73 Moon border/gutter
        pill_ok="1;38;2;30;32;48;48;2;107;203;155",       # #1E2030 on #6BCB9B
        pill_notice="1;38;2;30;32;48;48;2;255;199;119",   # #1E2030 on #FFC777
        pill_warn="1;38;2;30;32;48;48;2;255;150;108",     # #1E2030 on #FF966C
        pill_crit="1;38;2;255;255;255;48;2;197;59;83",    # #FFFFFF on #C53B53
    ),
    ("dark", "256"): Palette(
        accent="38;5;111",
        teal="38;5;80",
        known="38;5;117",
        ok="38;5;78",
        notice="38;5;221",
        warn="38;5;209",
        crit="38;5;204",
        muted="38;5;103",
        dim="38;5;61",
        rule="38;5;60",
        pill_ok="1;38;5;234;48;5;78",
        pill_notice="1;38;5;234;48;5;221",
        pill_warn="1;38;5;234;48;5;209",
        pill_crit="1;38;5;231;48;5;161",
    ),
    # Tokyo Night Day (#E1E2E7) and light paper (#FFFFFF / #FBF9F4)
    ("light", "truecolor"): Palette(
        accent="38;2;29;78;137",        # #1D4E89 deep blue
        teal="38;2;0;102;122",          # #00667A deep teal
        known="38;2;46;95;163",         # #2E5FA3 slate cobalt
        ok="38;2;30;113;81",            # #1E7151 deep pine
        notice="38;2;140;83;8",         # #8C5308 deep ochre
        warn="38;2;168;59;20",          # #A83B14 burnt sienna
        crit="38;2;168;28;62",          # #A81C3E deep crimson
        muted="38;2;77;91;138",         # #4D5B8A Day slate
        dim="38;2;107;117;156",         # #6B759C muted comment
        rule="38;2;158;166;194",        # #9EA6C2 Day border
        pill_ok="1;38;2;255;255;255;48;2;30;113;81",
        pill_notice="1;38;2;255;255;255;48;2;140;83;8",
        pill_warn="1;38;2;255;255;255;48;2;168;59;20",
        pill_crit="1;38;2;255;255;255;48;2;168;28;62",
    ),
    ("light", "256"): Palette(
        accent="38;5;24",
        teal="38;5;30",
        known="38;5;25",
        ok="38;5;29",
        notice="38;5;130",
        warn="38;5;166",
        crit="38;5;125",
        muted="38;5;60",
        dim="38;5;103",
        rule="38;5;146",
        pill_ok="1;38;5;231;48;5;29",
        pill_notice="1;38;5;231;48;5;130",
        pill_warn="1;38;5;231;48;5;166",
        pill_crit="1;38;5;231;48;5;125",
    ),
    # Mid-tone universal palette readable on both dark and light backgrounds
    ("universal", "truecolor"): Palette(
        accent="38;2;74;127;212",
        teal="38;2;31;157;151",
        known="38;2;59;130;196",
        ok="38;2;46;158;110",
        notice="38;2;200;138;36",
        warn="38;2;217;100;58",
        crit="38;2;204;59;86",
        muted="2",
        dim="2",
        rule="2",
        pill_ok="1;38;2;255;255;255;48;2;36;128;88",
        pill_notice="1;38;2;255;255;255;48;2;166;104;20",
        pill_warn="1;38;2;255;255;255;48;2;198;82;44",
        pill_crit="1;38;2;255;255;255;48;2;186;42;68",
    ),
    ("universal", "256"): Palette(
        accent="38;5;68",
        teal="38;5;37",
        known="38;5;74",
        ok="38;5;36",
        notice="38;5;172",
        warn="38;5;167",
        crit="38;5;161",
        muted="2",
        dim="2",
        rule="2",
        pill_ok="1;38;5;231;48;5;29",
        pill_notice="1;38;5;231;48;5;130",
        pill_warn="1;38;5;231;48;5;166",
        pill_crit="1;38;5;231;48;5;161",
    ),
}

ANSI_PALETTE = Palette(
    accent="34",
    teal="36",
    known="36",
    ok="32",
    notice="33",
    warn="31",
    crit="1;31",
    muted="2",
    dim="2",
    rule="2",
    pill_ok="1;30;42",
    pill_notice="1;30;43",
    pill_warn="1;37;41",
    pill_crit="1;37;41",
)


def _is_tty(stream) -> bool:
    stream = sys.stdout if stream is None else stream
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def detect_color_depth(env: Mapping[str, str] | None = None) -> str:
    """Detect whether the terminal supports 24-bit truecolor, 256 colours or 16 colours."""
    env = os.environ if env is None else env
    colorterm = (env.get("COLORTERM") or "").strip().lower()
    if colorterm in ("truecolor", "24bit"):
        return "truecolor"
    term_program = (env.get("TERM_PROGRAM") or "").strip().lower()
    if term_program in _TRUECOLOR_PROGRAMS:
        return "truecolor"
    if term_program == "apple_terminal":
        return "256"
    term = (env.get("TERM") or "").strip().lower()
    if term != "dumb" and (env.get("HERDR_APP_HOME") or env.get("HERDR_TERMINAL")):
        return "truecolor"
    if term.endswith(("-direct", "-truecolor")):
        return "truecolor"
    if "256color" in term or term.startswith(("xterm-ghostty", "xterm-kitty", "alacritty", "wezterm", "tmux")):
        return "256"
    return "16"


def detect_bg_lightness(env: Mapping[str, str] | None = None) -> str:
    """Return ``light`` when ``COLORFGBG`` reports a light background, else ``dark``."""
    env = os.environ if env is None else env
    raw = (env.get("COLORFGBG") or "").strip()
    if raw:
        bg = raw.rsplit(";", 1)[-1].strip()
        if bg.isdigit():
            code = int(bg)
            if code >= 7 and code != 8:
                return "light"
    return "dark"


def resolve_theme(theme_mode: str, env: Mapping[str, str] | None = None) -> str:
    """Resolve ``auto`` against ``COLORFGBG``; pass explicit themes through."""
    if theme_mode == "auto":
        return detect_bg_lightness(env)
    return theme_mode if theme_mode in ("dark", "light", "universal", "ansi") else "dark"


def palette_for(theme: str, depth: str) -> tuple[Palette, str]:
    """Return ``(palette, effective_depth)`` for a resolved theme and terminal colour depth."""
    if theme == "ansi" or depth == "16":
        return ANSI_PALETTE, "16"
    found = PALETTES.get((theme, depth))
    if found is not None:
        return found, depth
    return ANSI_PALETTE, "16"


def use_color(mode: str, stream=None, env: Mapping[str, str] | None = None) -> bool:
    """Whether ANSI colour codes should be emitted."""
    env = os.environ if env is None else env
    if mode == "always":
        return True
    if mode == "never":
        return False
    if env.get("NO_COLOR"):
        return False
    if env.get("TERM") == "dumb":
        return False
    return _is_tty(stream)


def use_unicode(mode: str, stream=None, env: Mapping[str, str] | None = None) -> bool:
    """Whether Unicode box-drawing and geometric glyphs should be used."""
    env = os.environ if env is None else env
    if mode == "always":
        return True
    if mode == "never":
        return False
    if not _is_tty(stream):
        return False
    loc = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    low = loc.lower()
    return "utf-8" in low or "utf8" in low
