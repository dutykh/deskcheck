# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The settings: one schema, a TOML file, environment variables and machine tables.

Precedence, lowest to highest: the defaults of :data:`SCHEMA`, the file
(``$DESKCHECK_CONFIG``, else ``$XDG_CONFIG_HOME/deskcheck/config.toml``), the table
``[machine."LABEL"]`` of the file for this machine, the environment variables
``DESKCHECK_SECTION__KEY`` and the options of the command. Every key and every value is checked:
an unknown key, a wrong type or a value out of range stops the run with exit status 3 and a
message naming the key.
"""

from __future__ import annotations

import copy
import datetime as dt
import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from deskcheck import fmt
from deskcheck.model import Ack, Level
from deskcheck.theme import THEMES, UNICODE_MODES


class ConfigError(Exception):
    """A setting that cannot be used; the message names it."""


@dataclass(frozen=True)
class Opt:
    kind: str
    default: Any
    help: str
    lo: float | None = None
    hi: float | None = None
    choices: tuple[str, ...] = ()
    optional: bool = False


def _pct(default: float, text: str) -> Opt:
    return Opt("float", default, text, 0, 100)


SCHEMA: dict[str, dict[str, Opt]] = {
    "general": {
        "color": Opt("choice", "auto", "colour: auto, always or never", choices=("auto", "always", "never")),
        "theme": Opt("choice", "auto", "colour palette: auto, dark, light, universal or ansi", choices=THEMES),
        "unicode": Opt("choice", "auto", "Unicode box drawing and gauges: auto, always or never",
                       choices=UNICODE_MODES),
        "probe_timeout": Opt("float", 3.0, "seconds a mount has to answer", 0.2, 120),
        "command_timeout": Opt("float", 10.0, "seconds a program run by a check has to finish", 0.5, 600),
        "state_dir": Opt("str", "", "folder of the history and memories (empty: ~/.local/state/deskcheck)"),
    },
    "disks": {
        "notice_pct": _pct(80, "use that gives a notice"),
        "warning_pct": _pct(90, "use that gives a warning"),
        "critical_pct": _pct(95, "use that is critical"),
        "warning_free_gib": Opt("float", 5.0, "free space below which a large disk gives a warning", 0),
        "critical_free_gib": Opt("float", 1.0, "free space below which a large disk is critical", 0),
        "inode_notice_pct": _pct(80, "inodes in use that give a notice"),
        "inode_warning_pct": _pct(90, "inodes in use that give a warning"),
        "ignore": Opt("strlist", [], "mount points to leave out (shell patterns)"),
        "all_disks": Opt("bool", False, "also inspect unmounted partitions and unmounted fstab entries"),
        "trend_days": Opt("float", 7, "days of history the forecast is fitted over", 1, 365),
        "trend_min_hours": Opt("float", 36, "span of history the forecast needs", 1, 8760),
        "trend_min_growth_gib": Opt("float", 1.0, "growth within the window before a disk counts as filling", 0),
        "fill_notice_days": Opt("float", 30, "days left that give a notice", 0),
        "fill_warning_days": Opt("float", 14, "days left that give a warning", 0),
        "fill_critical_days": Opt("float", 3, "days left that are critical", 0),
        "history_days": Opt("float", 90, "days of measurements kept", 2, 3650),
    },
    "drives": {
        "enabled": Opt("bool", True, "read the health of the drives through UDisks2"),
        "wear_notice_pct": _pct(80, "NVMe wear that gives a notice"),
        "wear_warning_pct": _pct(90, "NVMe wear that gives a warning"),
    },
    "firmware": {
        "enabled": Opt("bool", True, "report the BIOS and the firmware updates the firmware service knows of"),
        "bios_notice_days": Opt("float", 365, "age of the BIOS that gives a notice (0: never)", 0, 36500),
        "fwupd": Opt("bool", True, "ask the firmware service (fwupd) for the updates it knows, without the network"),
        "metadata_notice_days": Opt("float", 30, "age of the list of the firmware service that gives a notice", 1,
                                    3650),
    },
    "sensors": {
        "enabled": Opt("bool", True, "read the temperature sensors"),
        "margin_c": Opt("float", 5.0, "degrees below a sensor's own critical limit that give a warning", 0, 50),
        "fallback_warning_c": Opt("float", 105.0, "temperature that warns on a sensor without limits", 30, 150),
        "ignore": Opt("strlist", [], "sensors to leave out, as chip/label patterns"),
    },
    "clouds": {
        "autodetect": Opt("bool", True, "find the known sync clients by themselves"),
        "quota_notice_pct": _pct(80, "plan use that gives a notice"),
        "quota_warning_pct": _pct(90, "plan use that gives a warning"),
        "quota_critical_pct": _pct(98, "plan use that is critical"),
        "log_hours": Opt("float", 24, "hours of a client's log that are read", 1, 720),
        "timeout": Opt("float", 20.0, "seconds a status or quota command has to answer", 1, 600),
    },
    "indexer": {
        "enabled": Opt("bool", True, "check whether a desktop search indexer reads a cloud drive"),
    },
    "watches": {
        "notice_pct": _pct(75, "file watches or watch instances in use that give a notice"),
        "warning_pct": _pct(90, "file watches or watch instances in use that give a warning"),
    },
    "space": {
        "enabled": Opt("bool", True, "list the space that can be freed"),
        "notice_gib": Opt("float", 5.0, "space freeable without a password that gives a notice", 0),
        "min_mib": Opt("float", 50, "smallest item worth listing", 0),
        "journal_keep_mib": Opt("float", 200, "size the system journal is reduced to", 16),
        "downloads_days": Opt("float", 90, "age of a download worth a look", 1),
        "downloads_min_mib": Opt("float", 100, "size of a download worth a look", 1),
    },
    "scan": {
        "enabled": Opt("bool", True, "survey the folders for the largest and fastest-growing ones"),
        "roots": Opt("paths", [], "folders to survey (empty: the home folder and other local data disks)"),
        "depth": Opt("int", 4, "how deep below each root sizes are recorded", 1, 12),
        "max_age_hours": Opt("float", 12, "age after which the survey is refreshed", 0.1, 720),
        "timeout": Opt("float", 600, "seconds the survey may take", 10, 7200),
        "top": Opt("int", 10, "how many large folders are listed", 1, 100),
        "top_min_mib": Opt("float", 256, "smallest folder worth listing", 1),
        "bigfile_mib": Opt("float", 1024, "size from which a file untouched for long is listed", 1),
        "stale_days": Opt("float", 180, "days without change after which a big file is listed", 1),
        "background": Opt("bool", True, "refresh a stale survey in the background after a report"),
        "skip": Opt("paths", [], "folders the survey never enters"),
    },
    "system": {
        "memory_notice_pct": _pct(85, "memory in use that gives a notice"),
        "memory_warning_pct": _pct(95, "memory in use that gives a warning"),
        "swap_notice_pct": _pct(50, "swap on disk in use that gives a notice"),
        "swap_warning_pct": _pct(80, "swap on disk in use that gives a warning"),
        "load_notice_per_core": Opt("float", 0.0, "load per core that gives a notice (0: off)", 0, 1000),
        "load_warning_per_core": Opt("float", 0.0, "load per core that gives a warning (0: off)", 0, 1000),
        "updates": Opt("bool", True, "count the updates waiting (from the local package lists)"),
        "ignore_units": Opt("strlist", [], "failed services that are known and harmless (shell patterns)"),
        "reboot_warning_days": Opt("float", 7, "days a required restart may wait before a warning", 0),
        "deleted_open_notice_mib": Opt("float", 500, "deleted files still held open that give a notice", 0),
    },
    "battery": {
        "notice_pct": _pct(80, "battery health (full against design charge) that gives a notice"),
        "warning_pct": _pct(60, "battery health that gives a warning"),
    },
    "notify": {
        "preset": Opt("choice", "none", "how alerts are sent: none, tg-ping, notify-send or command",
                      choices=("none", "tg-ping", "notify-send", "command")),
        "command": Opt("argv", [], "the program and its arguments, for the preset command"),
        "min_level": Opt("level", "warning", "lowest level that alerts: notice, warning or critical"),
        "repeat_hours": Opt("float", 22, "hours after which a lasting problem is told again", 1, 8760),
        "recovery": Opt("bool", True, "send an all-clear once the problems are solved"),
        "timeout": Opt("float", 60, "seconds the sending program has to finish", 1, 600),
    },
}

CLOUD_KEYS: dict[str, Opt] = {
    "name": Opt("str", "", "the name shown in the report"),
    "kind": Opt("str", "generic", "pcloud, dropbox, command, generic or a ready-made description"),
    "enabled": Opt("bool", True, "false leaves an automatically found client out"),
    "processes": Opt("strlist", [], "names of the client's processes"),
    "folder": Opt("str", "", "the synchronised folder on this disk"),
    "mount": Opt("str", "", "the mount point of a cloud drive"),
    "status_command": Opt("argv", [], "a command whose exit status and first line give the state"),
    "quota_command": Opt("argv", [], "a command printing JSON with 'used' and 'total' in bytes"),
    "caches": Opt("strlist", [], "folders where the client keeps its cache"),
    "conflicts": Opt("strlist", [], "shell patterns of the names of conflicted copies"),
    "timeout": Opt("float", 0, "seconds its commands have (0: the [clouds] timeout)", 0, 600),
}
BACKUP_KEYS: dict[str, Opt] = {
    "name": Opt("str", "", "the name shown in the report"),
    "path": Opt("str", "", "a file, a folder (its newest entry) or a shell pattern"),
    "command": Opt("argv", [], "a command printing the time of the last backup"),
    "max_age_hours": Opt("float", 36, "age of the newest trace that gives a warning", 0.1),
    "critical_age_hours": Opt("float", 96, "age of the newest trace that is critical", 0.1),
}
ACK_KEYS: dict[str, Opt] = {
    "key": Opt("str", "", "the key of the finding, or a shell pattern of keys"),
    "reason": Opt("str", "", "why it is accepted (required)"),
    "level": Opt("level", "warning", "the highest level accepted; worse breaks through"),
    "until": Opt("date", None, "the date after which it counts again"),
}
KEEP_KEYS: dict[str, Opt] = {
    "path": Opt("str", "", "a folder kept on purpose"),
    "note": Opt("str", "", "why it is kept"),
}
DISK_KEYS: dict[str, Opt] = {
    "mount": Opt("str", "", "mount point or shell pattern, such as /data"),
    "label": Opt("str", "", "filesystem label or shell pattern, such as work-data"),
    "ignore": Opt("bool", None, "true leaves this disk out of the report", optional=True),
    "required": Opt("bool", None, "true warns whenever this disk is not mounted, even with nofail", optional=True),
    "scan": Opt("choice", "auto", "whether the folder survey walks this disk: auto, always or never",
                choices=("auto", "always", "never")),
    "notice_pct": Opt("float", None, "use that gives a notice", 0, 100, optional=True),
    "warning_pct": Opt("float", None, "use that gives a warning", 0, 100, optional=True),
    "critical_pct": Opt("float", None, "use that is critical", 0, 100, optional=True),
    "warning_free_gib": Opt("float", None, "free space below which a large disk gives a warning", 0, optional=True),
    "critical_free_gib": Opt("float", None, "free space below which a large disk is critical", 0, optional=True),
    "inode_notice_pct": Opt("float", None, "inodes in use that give a notice", 0, 100, optional=True),
    "inode_warning_pct": Opt("float", None, "inodes in use that give a warning", 0, 100, optional=True),
    "fill_notice_days": Opt("float", None, "days left that give a notice", 0, optional=True),
    "fill_warning_days": Opt("float", None, "days left that give a warning", 0, optional=True),
    "fill_critical_days": Opt("float", None, "days left that are critical", 0, optional=True),
}
ARRAYS: dict[str, dict[str, Opt]] = {
    "disk": DISK_KEYS, "cloud": CLOUD_KEYS, "backup": BACKUP_KEYS, "ack": ACK_KEYS, "keep": KEEP_KEYS,
}
REQUIRED = {"disk": (), "cloud": ("name",), "backup": ("name",), "ack": ("key", "reason"), "keep": ("path",)}
ENV_PREFIX = "DESKCHECK_"
ENV_FIXED = {"DESKCHECK_CONFIG"}
_LABEL = re.compile(r"[0-9a-f]{16}")


def _check(where: str, opt: Opt, value: Any) -> Any:
    if value is None and opt.optional:
        return None
    kind = opt.kind
    if kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{where}: expected true or false, got {value!r}")
        return value
    if kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{where}: expected a number, got {value!r}")
        try:
            number = float(value)
        except OverflowError:
            raise ConfigError(f"{where}: the number {value} is too large")
        if not math.isfinite(number):
            raise ConfigError(f"{where}: expected a finite number, got {value!r}")
        if kind == "int" and not number.is_integer():
            raise ConfigError(f"{where}: expected a whole number, got {value!r}")
        value = int(value) if kind == "int" else number
        if opt.lo is not None and value < opt.lo:
            raise ConfigError(f"{where}: expected at least {opt.lo:g}, got {value:g}")
        if opt.hi is not None and value > opt.hi:
            raise ConfigError(f"{where}: expected at most {opt.hi:g}, got {value:g}")
        return value
    if kind == "str":
        if not isinstance(value, str):
            raise ConfigError(f"{where}: expected text, got {value!r}")
        return value
    if kind == "choice":
        if value not in opt.choices:
            raise ConfigError(f"{where}: expected one of {', '.join(opt.choices)}, got {value!r}")
        return value
    if kind == "level":
        try:
            level = Level.parse(value)
        except ValueError:
            level = Level.OK
        if level == Level.OK:
            raise ConfigError(f"{where}: expected notice, warning or critical, got {value!r}")
        return str(value).lower()
    if kind in ("strlist", "argv", "paths"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{where}: expected a list of texts, got {value!r}")
        if kind == "paths":
            for item in value:
                if not (item.startswith("/") or item.startswith("~")):
                    raise ConfigError(f"{where}: {item!r} must be a full path, starting with / or ~")
        if kind == "argv" and value and not value[0].strip():
            raise ConfigError(f"{where}: the first word must name a program")
        return list(value)
    if kind == "date":
        if value is None or value == "":
            return None
        if isinstance(value, dt.datetime):
            return value.timestamp()
        if isinstance(value, dt.date):
            return dt.datetime(value.year, value.month, value.day, 23, 59, 59).timestamp()
        if isinstance(value, str):
            try:
                day = dt.date.fromisoformat(value)
            except ValueError:
                raise ConfigError(f"{where}: expected a date such as 2027-06-30, got {value!r}")
            return dt.datetime(day.year, day.month, day.day, 23, 59, 59).timestamp()
        raise ConfigError(f"{where}: expected a date such as 2027-06-30, got {value!r}")
    raise ConfigError(f"{where}: unknown kind {kind}")


def defaults() -> dict[str, Any]:
    out: dict[str, Any] = {name: {key: copy.deepcopy(opt.default) for key, opt in keys.items()}
                           for name, keys in SCHEMA.items()}
    for name in ARRAYS:
        out[name] = []
    return out


def _merge_sections(target: dict[str, Any], given: Mapping[str, Any], where: str, append: bool = False) -> None:
    for name, value in given.items():
        place = f"{where}{name}"
        if name in SCHEMA:
            if not isinstance(value, Mapping):
                raise ConfigError(f"{place}: expected a table")
            for key, item in value.items():
                if key not in SCHEMA[name]:
                    raise ConfigError(f"{place}.{key}: unknown setting")
                target[name][key] = _check(f"{place}.{key}", SCHEMA[name][key], item)
        elif name in ARRAYS:
            if not isinstance(value, list) or not all(isinstance(v, Mapping) for v in value):
                raise ConfigError(f"{place}: expected tables written [[{name}]]")
            entries = []
            for number, entry in enumerate(value, 1):
                checked = {key: copy.deepcopy(opt.default) for key, opt in ARRAYS[name].items()}
                for key, item in entry.items():
                    if key not in ARRAYS[name]:
                        raise ConfigError(f"{place}[{number}].{key}: unknown setting")
                    checked[key] = _check(f"{place}[{number}].{key}", ARRAYS[name][key], item)
                for key in REQUIRED[name]:
                    if not checked.get(key):
                        raise ConfigError(f"{place}[{number}].{key}: required")
                entries.append(checked)
            target[name] = (target[name] + entries) if append else entries
        else:
            raise ConfigError(f"{place}: unknown section")


def _order_checks(values: dict[str, Any]) -> None:
    """Thresholds that must rise (or fall) together."""
    rising = [
        ("disks", ("notice_pct", "warning_pct", "critical_pct")),
        ("disks", ("inode_notice_pct", "inode_warning_pct")),
        ("disks", ("critical_free_gib", "warning_free_gib")),
        ("drives", ("wear_notice_pct", "wear_warning_pct")),
        ("clouds", ("quota_notice_pct", "quota_warning_pct", "quota_critical_pct")),
        ("watches", ("notice_pct", "warning_pct")),
        ("system", ("memory_notice_pct", "memory_warning_pct")),
        ("system", ("swap_notice_pct", "swap_warning_pct")),
        ("disks", ("fill_critical_days", "fill_warning_days", "fill_notice_days")),
    ]
    for section, keys in rising:
        numbers = [values[section][k] for k in keys]
        if numbers != sorted(numbers):
            raise ConfigError(f"{section}: {' ⩽ '.join(keys)} must hold, got "
                              + ", ".join(f"{k} = {values[section][k]:g}" for k in keys))
    if values["battery"]["warning_pct"] > values["battery"]["notice_pct"]:
        raise ConfigError("battery: warning_pct ⩽ notice_pct must hold (a lower health is worse)")
    load_n = values["system"]["load_notice_per_core"]
    load_w = values["system"]["load_warning_per_core"]
    if load_w > 0 and load_n > load_w:
        raise ConfigError(f"system: load_notice_per_core ⩽ load_warning_per_core must hold, got "
                          f"load_notice_per_core = {load_n:g}, load_warning_per_core = {load_w:g}")
    for number, entry in enumerate(values["disk"], 1):
        if not entry["mount"] and not entry["label"]:
            raise ConfigError(f"disk[{number}]: give a mount point or a label")
        merged = {**values["disks"], **{k: v for k, v in entry.items() if k in values["disks"] and v is not None}}
        for keys in (
            ("notice_pct", "warning_pct", "critical_pct"),
            ("inode_notice_pct", "inode_warning_pct"),
            ("critical_free_gib", "warning_free_gib"),
            ("fill_critical_days", "fill_warning_days", "fill_notice_days"),
        ):
            numbers = [merged[k] for k in keys]
            if numbers != sorted(numbers):
                raise ConfigError(f"disk[{number}]: {' ⩽ '.join(keys)} must hold, got "
                                  + ", ".join(f"{k} = {merged[k]:g}" for k in keys))
    for number, entry in enumerate(values["backup"], 1):
        if entry["critical_age_hours"] < entry["max_age_hours"]:
            raise ConfigError(f"backup[{number}]: max_age_hours ⩽ critical_age_hours must hold")
        if not entry["path"] and not entry["command"]:
            raise ConfigError(f"backup[{number}]: give a path or a command")
    if values["notify"]["preset"] == "command" and not values["notify"]["command"]:
        raise ConfigError("notify.command: required when notify.preset is command")


def _env_value(text: str) -> Any:
    """An environment value read as a TOML value, or as plain text when it is not one."""
    try:
        return tomllib.loads(f"v = {text}")["v"]
    except (tomllib.TOMLDecodeError, ValueError, OverflowError):
        return text


@dataclass
class Config:
    values: dict[str, Any]
    file: str | None = None
    machine_label: str | None = None
    machine_name: str = ""
    raw_machine_tables: list[str] = field(default_factory=list)

    def __getitem__(self, section: str) -> Any:
        return self.values[section]

    def get(self, dotted: str) -> Any:
        section, key = dotted.split(".", 1)
        return self.values[section][key]

    @property
    def acks(self) -> list[Ack]:
        return [Ack(key=a["key"], reason=a["reason"], level=Level.parse(a["level"]), until=a["until"])
                for a in self.values["ack"]]


def config_path(env: Mapping[str, str], home: str) -> tuple[str, bool]:
    """The settings file and whether it was named explicitly (then it must exist)."""
    if env.get("DESKCHECK_CONFIG"):
        return fmt.expand_home(env["DESKCHECK_CONFIG"], home), True
    base = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.join(base, "deskcheck", "config.toml"), False


def load(env: Mapping[str, str], home: str, machine_label: str | None,
         explicit: str | None = None, overrides: Mapping[str, Any] | None = None) -> Config:
    values = defaults()
    path, required = (fmt.expand_home(explicit, home), True) if explicit else config_path(env, home)
    used: str | None = None
    data: dict[str, Any] = {}
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
        used = path
    except FileNotFoundError:
        if required:
            raise ConfigError(f"{path}: no such settings file")
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{path}: not valid TOML: {err}")
    except UnicodeDecodeError:
        raise ConfigError(f"{path}: not valid TOML: the file is not UTF-8 text")
    except (ValueError, OverflowError) as err:
        raise ConfigError(f"{path}: not valid TOML: {err}")
    except OSError as err:
        raise ConfigError(f"{path}: {err.strerror}")
    machines = data.pop("machine", {})
    if not isinstance(machines, Mapping):
        raise ConfigError("machine: expected tables written [machine.\"LABEL\"]")
    _merge_sections(values, data, "")
    name = ""
    for label, table in machines.items():
        if not _LABEL.fullmatch(str(label)):
            raise ConfigError(f"machine.{label}: a machine is named by its label of 16 hexadecimal "
                              "digits, which deskcheck --doctor prints")
        if not isinstance(table, Mapping):
            raise ConfigError(f"machine.{label}: expected a table")
        table = dict(table)
        given_name = table.pop("name", "")
        if not isinstance(given_name, str):
            raise ConfigError(f"machine.{label}.name: expected text")
        if label == machine_label:
            _merge_sections(values, table, f"machine.{label}.", append=True)
            name = given_name
        else:
            _merge_sections(defaults(), table, f"machine.{label}.")
    for key, text in env.items():
        if not key.startswith(ENV_PREFIX) or key in ENV_FIXED:
            continue
        rest = key[len(ENV_PREFIX):]
        if "__" not in rest:
            raise ConfigError(f"{key}: unknown variable (settings are DESKCHECK_SECTION__KEY)")
        section, setting = (part.lower() for part in rest.split("__", 1))
        if section not in SCHEMA or setting not in SCHEMA[section]:
            raise ConfigError(f"{key}: unknown setting {section}.{setting}")
        values[section][setting] = _check(key, SCHEMA[section][setting], _env_value(text))
    for dotted, value in (overrides or {}).items():
        section, setting = dotted.split(".", 1)
        values[section][setting] = _check(f"option for {dotted}", SCHEMA[section][setting], value)
    _order_checks(values)
    return Config(values=values, file=used, machine_label=machine_label, machine_name=name,
                  raw_machine_tables=[str(k) for k in machines])


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, str):
        parts = []
        escapes = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
        for ch in value:
            if ch in escapes:
                parts.append(escapes[ch])
            elif ord(ch) < 0x20 or ord(ch) == 0x7F:
                parts.append(f"\\u{ord(ch):04x}")
            else:
                parts.append(ch)
        return '"' + "".join(parts) + '"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if value is None:
        return '""'
    raise TypeError(value)


def dump(values: Mapping[str, Any], comments: bool = True) -> str:
    """The settings as TOML, every key with its value (and its meaning, as a comment)."""
    lines: list[str] = []
    for name, keys in SCHEMA.items():
        lines.append(f"[{name}]")
        for key, opt in keys.items():
            if comments:
                lines.append(f"# {opt.help}")
            lines.append(f"{key} = {_toml_value(values[name][key])}")
        lines.append("")
    for name, keys in ARRAYS.items():
        for entry in values[name]:
            lines.append(f"[[{name}]]")
            for key in keys:
                value = entry.get(key)
                if keys[key].kind == "date":
                    if value:
                        lines.append(f"{key} = {dt.date.fromtimestamp(value).isoformat()}")
                    continue
                if keys[key].optional and value is None:
                    continue
                lines.append(f"{key} = {_toml_value(value)}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _norm_mount_pattern(pattern: str) -> str:
    text = pattern.strip()
    if text == "/":
        return "/"
    return text.rstrip("/") or "/"


def disk_settings(cfg: Config | Mapping[str, Any], *, mount: str = "", display: str = "",
                  label: str = "", allow_unknown_label: bool = False) -> dict[str, Any]:
    """Effective settings for one disk: ``[disks]`` defaults overlaid by matching ``[[disk]]`` rules."""
    import fnmatch

    base = dict(cfg["disks"])
    base.setdefault("ignore_disk", False)
    base.setdefault("required", False)
    base.setdefault("scan", "auto")
    mount_norm = _norm_mount_pattern(mount) if mount else ""
    display_norm = _norm_mount_pattern(display) if display else ""
    for rule in cfg["disk"]:
        want_mount = rule.get("mount") or ""
        want_label = rule.get("label") or ""
        if want_mount:
            pat = _norm_mount_pattern(want_mount)
            mount_ok = bool(
                (mount_norm and fnmatch.fnmatchcase(mount_norm, pat))
                or (display_norm and fnmatch.fnmatchcase(display_norm, pat))
            )
            if not mount_ok:
                continue
        if want_label:
            if label:
                label_ok = fnmatch.fnmatchcase(label, want_label) or fnmatch.fnmatchcase(
                    label.lower(), want_label.lower()
                )
            else:
                label_ok = bool(want_mount and allow_unknown_label)
            if not label_ok:
                continue
        if rule.get("ignore") is not None:
            base["ignore_disk"] = bool(rule["ignore"])
        if rule.get("required") is not None:
            base["required"] = bool(rule["required"])
        if rule.get("scan") and rule["scan"] != "auto":
            base["scan"] = rule["scan"]
        for key, value in rule.items():
            if key in cfg["disks"] and value is not None:
                base[key] = value
    return base
