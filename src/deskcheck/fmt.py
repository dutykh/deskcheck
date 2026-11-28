# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""How numbers, sizes, times and paths are written in the reports.

Sizes use the binary multiples (KiB, MiB, GiB, TiB), the units in which ``df -h`` and ``du -h``
count, so that the figures agree with what those commands print.
"""

from __future__ import annotations

import os
import time

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def size(n: float | int | None) -> str:
    """A size in bytes, written with three significant digits: 629 GiB, 5.6 GiB, 508 KiB."""
    if n is None:
        return "?"
    value = float(n)
    sign = "-" if value < 0 else ""
    value = abs(value)
    unit = 0
    while value >= 1024 and unit < len(_UNITS) - 1:
        value /= 1024
        unit += 1
    if unit == 0:
        return f"{sign}{int(value)} B"
    if value >= 100:
        text = f"{value:.0f}"
    elif value >= 10:
        text = f"{value:.1f}".rstrip("0").rstrip(".")
    else:
        text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{sign}{text} {_UNITS[unit]}"


def pct(x: float | None) -> str:
    """A percentage: 73 %, 0.4 %."""
    if x is None:
        return "?"
    if 0 < x < 10:
        text = f"{x:.1f}".rstrip("0").rstrip(".")
    else:
        text = f"{x:.0f}"
    return f"{text} %"


def count(n: int) -> str:
    """A whole number with thousands separated by commas: 854,243."""
    return f"{n:,}"


def plural(n: int, word: str, words: str | None = None) -> str:
    return f"{count(n)} {word if n == 1 else (words or word + 's')}"


def duration(seconds: float) -> str:
    """A length of time: 45 s, 5 min, 3 h 42 min, 2 days 4 h, 3 weeks."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    if d < 14:
        if h and d < 3:
            return f"{plural(d, 'day')} {h} h"
        return plural(d, "day")
    if d < 60:
        return plural(round(d / 7), "week")
    if d < 730:
        return plural(round(d / 30.44), "month")
    return plural(round(d / 365.25), "year")


def days_phrase(days: float) -> str:
    """How long until something happens, said as a person would: about 5 days, about 7 months."""
    if days < 1:
        hours = max(1, round(days * 24))
        return f"about {plural(hours, 'hour')}"
    if days < 60:
        return f"about {plural(round(days), 'day')}"
    if days < 730:
        return f"about {plural(round(days / 30.44), 'month')}"
    return f"about {plural(round(days / 365.25), 'year')}"


def rate(bytes_per_day: float) -> str:
    """A pace of growth: 1.1 GiB a day."""
    return f"{size(bytes_per_day)} a day"


def when(epoch: float, now: float | None = None) -> str:
    """A moment in local time: 09:12 today, yesterday 17:33, 27 Nov 17:33, 27 Nov 2025."""
    now = time.time() if now is None else now
    moment = time.localtime(epoch)
    today = time.localtime(now)
    clock = time.strftime("%H:%M", moment)
    if moment.tm_year == today.tm_year and moment.tm_yday == today.tm_yday:
        return clock
    yesterday = time.localtime(now - 86400)
    if moment.tm_year == yesterday.tm_year and moment.tm_yday == yesterday.tm_yday:
        return f"yesterday {clock}"
    day = str(moment.tm_mday)
    if moment.tm_year == today.tm_year:
        return f"{day} {time.strftime('%b', moment)} {clock}"
    return f"{day} {time.strftime('%b %Y', moment)}"


def day(epoch: float) -> str:
    """A date without its hour: 22 Nov 2026."""
    moment = time.localtime(epoch)
    return f"{moment.tm_mday} {time.strftime('%b %Y', moment)}"


def stamp(epoch: float) -> str:
    """A full date and time for the header of the report: 28 November 2026, 09:12."""
    moment = time.localtime(epoch)
    return f"{moment.tm_mday} {time.strftime('%B %Y, %H:%M', moment)}"


def iso(epoch: float) -> str:
    """An ISO 8601 time with the local offset, for the JSON output."""
    moment = time.localtime(epoch)
    offset = time.strftime("%z", moment)
    return time.strftime("%Y-%m-%dT%H:%M:%S", moment) + offset[:3] + ":" + offset[3:]


def text(value: str | bytes) -> str:
    """Valid text: undecodable bytes (kept by Python as lone surrogates) become replacement marks."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    try:
        return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeEncodeError:
        return value.encode("utf-8", "replace").decode("utf-8", "replace")


def safe(value: str | bytes) -> str:
    """Text fit for a terminal: undecodable bytes and control characters replaced."""
    return "".join(ch if ch.isprintable() else "?" for ch in text(value))


def home_path(path: str | bytes, home: str | bytes) -> str:
    """A path for people, with the home folder written as ~."""
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if isinstance(home, bytes):
        home = os.fsdecode(home)
    home = home.rstrip("/")
    if home and (path == home or path.startswith(home + "/")):
        path = "~" + path[len(home):]
    return safe(path)


def shell_path(path: str | bytes, home: str | bytes) -> str:
    """A path written for a shell: quoted where needed, with the home folder as ~ outside the quotes."""
    import shlex

    shown = home_path(path, home) if not isinstance(path, bytes) else home_path(os.fsdecode(path), home)
    if shown == "~":
        return "~"
    if shown.startswith("~/"):
        return "~/" + shlex.quote(shown[2:])
    return shlex.quote(shown)


def join_words(items: list[str], last: str = "and") -> str:
    """Several items inside a sentence: a, b and c."""
    items = [item for item in items if item]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" {last} " + items[-1]
