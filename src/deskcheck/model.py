# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Verdicts, findings and the report they make.

Every check says what it found as findings. A finding has a stable key of the form
``check.aspect:subject`` (``disks.usage:/``, ``cloud.mount:~/pCloudDrive``), a level, one
sentence, and optionally a hint and the exact command that would help. The keys are what the
alert memory, the acknowledgements of the settings and the JSON output rely on, so they never
contain device names, serial numbers or anything that changes from one start of the machine to
the next.
"""

from __future__ import annotations

import enum
import fnmatch
import time
from dataclasses import dataclass, field
from typing import Any


class Level(enum.IntEnum):
    """The verdict of a check. The exit code follows the worst unacknowledged one."""

    OK = 0
    NOTICE = 1
    WARNING = 2
    CRITICAL = 3

    @property
    def word(self) -> str:
        return self.name

    @property
    def lower(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, text: str) -> Level:
        try:
            return cls[str(text).strip().upper()]
        except KeyError:
            raise ValueError(f"unknown level {text!r} (expected ok, notice, warning or critical)")


EXIT_OK = 0
EXIT_WARNING = 1
EXIT_CRITICAL = 2
EXIT_USAGE = 3


def exit_code_for(level: Level) -> int:
    if level >= Level.CRITICAL:
        return EXIT_CRITICAL
    if level >= Level.WARNING:
        return EXIT_WARNING
    return EXIT_OK


SECTION_OF_CHECK = {"disks": "disks", "drives": "drives", "firmware": "firmware", "sensors": "sensors",
                    "cloud": "clouds", "indexer": "clouds", "watches": "clouds", "space": "space", "folders": "folders",
                    "system": "system", "battery": "battery", "backups": "backups"}


def section_of(key: str) -> str:
    """The section of the report a finding belongs to, read from its key."""
    check = key.split(".", 1)[0]
    if check == "deskcheck":
        return key.split(":", 1)[-1]
    return SECTION_OF_CHECK.get(check, check)


def subject_of(key: str) -> str:
    """The subject part of a finding key ``check.aspect:subject``, or empty text."""
    return key.split(":", 1)[1] if ":" in key else ""


def clean_key(key: str) -> str:
    """A key without control characters, so that it survives every output."""
    return "".join(ch if ch.isprintable() else "_" for ch in key)


@dataclass
class Finding:
    key: str
    level: Level
    message: str
    hint: str = ""
    command: str = ""
    acknowledged: bool = False
    reason: str = ""
    since: float | None = None

    def __post_init__(self) -> None:
        self.key = clean_key(self.key)

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "level": self.level.lower,
            "message": self.message,
            "hint": self.hint or None,
            "command": self.command or None,
            "acknowledged": self.acknowledged,
            "reason": self.reason or None,
            "since": self.since,
        }


@dataclass
class Row:
    """One line of a section of the text report.

    ``level`` is None for a line of plain information. ``more`` holds the lines printed below
    it, indented under the text. ``key`` (and ``keys``) name the findings the line stands for,
    so that a line whose findings the settings accept is shown as known. ``tag`` replaces the
    level word in the first column (the kind of a space item: safe, password, review, kept).
    ``meter`` carries an optional ``(percent, level)`` gauge drawn inline by the text renderer.
    """

    level: Level | None
    label: str
    text: str
    more: list[str] = field(default_factory=list)
    key: str = ""
    tag: str = ""
    keys: tuple[str, ...] = ()
    meter: tuple[float, Level | None] | None = None
    align_label: str = "left"
    group: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def all_keys(self) -> tuple[str, ...]:
        if self.key and self.key not in self.keys:
            return (self.key, *self.keys)
        return self.keys


@dataclass
class SummaryLine:
    """One line of the closing summary.

    Its verdict is read from the findings whose keys start with one of ``prefixes``, so that
    the summary can never disagree with the exit code or the alerts. ``state`` replaces the
    verdict when the check did not run ("off") or had nothing to look at ("n/a").
    """

    name: str
    prefixes: tuple[str, ...]
    text: str
    state: str = ""


@dataclass
class Section:
    id: str
    title: str
    rows: list[Row] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    summary: list[SummaryLine] = field(default_factory=list)
    brief: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    meta: str = ""
    data: Any = None

    def add(self, key: str, level: Level, message: str, hint: str = "", command: str = "") -> Finding:
        finding = Finding(key=key, level=level, message=message, hint=hint, command=command)
        self.findings.append(finding)
        return finding

    def worst(self, prefix: str = "") -> Level:
        """The worst unacknowledged level among this section's findings under a key prefix."""
        levels = [f.level for f in self.findings if f.key.startswith(prefix) and not f.acknowledged]
        return max(levels, default=Level.OK)


@dataclass
class Ack:
    """A finding the settings mark as known: it stays visible but no longer counts."""

    key: str
    reason: str
    level: Level = Level.WARNING
    until: float | None = None

    def matches(self, finding: Finding, now: float) -> bool:
        if self.until is not None and now > self.until:
            return False
        if finding.level > self.level:
            return False
        return fnmatch.fnmatchcase(finding.key, self.key)


def apply_acks(findings: list[Finding], acks: list[Ack], now: float | None = None) -> None:
    now = time.time() if now is None else now
    for finding in findings:
        if finding.level == Level.OK:
            continue
        for ack in acks:
            if ack.matches(finding, now):
                finding.acknowledged = True
                finding.reason = ack.reason
                break


@dataclass
class Report:
    version: str
    generated: float
    machine: dict[str, Any]
    sections: list[Section]
    config_file: str | None = None
    notes: list[str] = field(default_factory=list)
    home: str = ""
    disk_filter: tuple[str, ...] = ()
    evaluated_disks: frozenset[str] = frozenset()

    @property
    def findings(self) -> list[Finding]:
        return [f for section in self.sections for f in section.findings]

    def counted(self) -> list[Finding]:
        return [f for f in self.findings if not f.acknowledged and f.level > Level.OK]

    @property
    def status(self) -> Level:
        return max((f.level for f in self.counted()), default=Level.OK)

    @property
    def exit_code(self) -> int:
        return exit_code_for(self.status)

    def section(self, ident: str) -> Section | None:
        for section in self.sections:
            if section.id == ident:
                return section
        return None
