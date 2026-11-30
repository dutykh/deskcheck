# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The temperature sensors of the kernel, and the battery of a laptop.

A temperature warns only near the sensor's own critical limit: recent processors run at 95 °C
under load by design, and a reading taken once proves little. Readings outside −30 to 150 °C,
and limits outside 0 to 150 °C, come from sensors with no probe fitted and are discarded. The
drives are judged by the drive check, so their sensors here are information only.
"""

from __future__ import annotations

import fnmatch
import os

from deskcheck import fmt
from deskcheck.model import Level, Row, Section, SummaryLine

GROUPS = {
    "processor": ("k10temp", "coretemp", "zenpower", "cpu_thermal", "x86_pkg_temp"),
    "drive": ("nvme", "drivetemp"),
    "graphics": ("amdgpu", "nouveau", "radeon", "i915", "xe", "nvidia"),
    "memory": ("spd5118", "jc42", "ee1004"),
    "network": ("iwlwifi", "iwlwifi_1", "r8169", "igc", "e1000e", "ath10k", "ath11k", "ath12k", "mt7921",
                "mt7925", "rtw89", "atlantic"),
}


def _group(chip: str) -> str:
    for group, chips in GROUPS.items():
        if any(chip == c or chip.startswith((c + "_", c + "-")) for c in chips):
            return group
    return "board"


def _milli(text: str | None) -> float | None:
    try:
        return int((text or "").strip()) / 1000.0
    except ValueError:
        return None


def read_sensors(host) -> list[dict]:
    base = host.path("sys", "class", "hwmon")
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        folder = os.path.join(base, name)
        chip = (host.read_text("sys", "class", "hwmon", name, "name", default="") or name).strip()
        if chip == "drivetemp":
            continue  # reading it may wake a sleeping disk; the drive check judges the drives
        try:
            files = os.listdir(folder)
        except OSError:
            continue
        for entry in sorted(files):
            if not (entry.startswith("temp") and entry.endswith("_input")):
                continue
            stem = entry[: -len("_input")]
            value = _milli(host.read_text("sys", "class", "hwmon", name, entry))
            if value is None or not -30 < value < 150:
                continue
            label = (host.read_text("sys", "class", "hwmon", name, f"{stem}_label", default="") or stem).strip()
            limits = {}
            for kind in ("crit", "max", "emergency"):
                limit = _milli(host.read_text("sys", "class", "hwmon", name, f"{stem}_{kind}", default=None))
                if limit is not None and 0 < limit < 150:
                    limits[kind] = limit
            out.append({"chip": chip, "label": label, "celsius": round(value, 1), "group": _group(chip), **limits})
    return out


def sensors(ctx) -> Section:
    cfg = ctx.cfg["sensors"]
    section = Section("sensors", "Sensors")
    summary = SummaryLine("Temperatures", ("sensors.",), "")
    section.summary = [summary]
    if not cfg["enabled"]:
        summary.state, summary.text = "off", "switched off in the settings"
        return section
    readings = [r for r in read_sensors(ctx.host)
                if not any(fnmatch.fnmatchcase(f"{r['chip']}/{r['label']}", p) for p in cfg["ignore"])]
    section.data = {"sensors": readings}
    if not readings:
        summary.state, summary.text = "n/a", "no temperature sensor readable"
        return section
    hottest: dict[str, dict] = {}
    group_levels: dict[str, Level] = {}
    by_sensor: dict[str, dict] = {}
    for reading in readings:
        group = reading["group"]
        if group not in hottest or reading["celsius"] > hottest[group]["celsius"]:
            hottest[group] = reading
        if group == "drive":
            continue
        sensor_id = f"{reading['chip']}/{reading['label']}"
        # Identical chips (such as two DDR5 memory DIMMs both named spd5118/temp1) share one key;
        # keep the hottest reading so each key produces at most one finding.
        prev = by_sensor.get(sensor_id)
        if prev is None or reading["celsius"] > prev["celsius"]:
            by_sensor[sensor_id] = reading
    for sensor_id, reading in by_sensor.items():
        group = reading["group"]
        key = f"sensors.temperature:{sensor_id}"
        value = reading["celsius"]
        crit = reading.get("crit")
        margin = cfg["margin_c"]
        if crit is not None and group == "processor":
            # A processor at its limit slows itself down to stay there: worth knowing, not an emergency.
            level = ctx.graded(key, value, crit - margin, crit, None, margin=2)
            limit_text = f"its limit is {crit:.0f} °C, where it slows itself down"
        elif crit is not None:
            level = ctx.graded(key, value, None, crit - margin, crit, margin=2)
            limit_text = f"its critical limit is {crit:.0f} °C"
        else:
            level = ctx.graded(key, value, None, cfg["fallback_warning_c"], None, margin=2)
            limit_text = f"deskcheck warns from {cfg['fallback_warning_c']:.0f} °C for a sensor without limits"
        group_levels[group] = max(group_levels.get(group, Level.OK), level)
        if level > Level.OK:
            section.add(key, level, f"The {group} sensor {sensor_id} reads "
                        f"{value:.0f} °C; {limit_text}.",
                        hint="Check the fans and the air flow, and what is running.")
    order = ["processor", "graphics", "drive", "memory", "board", "network"]
    parts = []
    grid = []
    for group in order:
        if group in hottest:
            reading = hottest[group]
            parts.append(f"{group} {reading['celsius']:.0f} °C")
            grid.append((group, reading["celsius"], reading.get("crit"), group_levels.get(group, Level.OK)))
    level = max((f.level for f in section.findings), default=Level.OK)
    section.rows.append(Row(level, "highest", ", ".join(parts), keys=tuple(f.key for f in section.findings),
                            extra={"sensor_grid": grid}))
    summary.text = ", ".join(parts)
    return section


def _int(text: str | None) -> int | None:
    try:
        return int((text or "").strip())
    except ValueError:
        return None


def read_batteries(host) -> list[dict]:
    base = host.path("sys", "class", "power_supply")
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        def get(field, name=name):
            return host.read_text("sys", "class", "power_supply", name, field, default=None)
        if (get("type") or "").strip() != "Battery" or (get("scope") or "").strip() == "Device":
            continue
        full, design = _int(get("energy_full")), _int(get("energy_full_design"))
        if not (full and design and full > 0 and design > 0):
            full, design = _int(get("charge_full")), _int(get("charge_full_design"))
        health = round(100.0 * full / design, 1) if (full and design and full > 0 and design > 0) else None
        if health is not None and not 0 < health <= 150:
            health = None
        info = {
            "name": name,
            "status": (get("status") or "").strip() or None,
            "capacity_pct": _int(get("capacity")),
            "cycles": _int(get("cycle_count")),
            "health_pct": health,
            "model": " ".join(p for p in ((get("manufacturer") or "").strip(), (get("model_name") or "").strip()) if p)
                     or None,
        }
        out.append(info)
    return out


def on_mains(host) -> bool | None:
    """Whether the machine runs on mains power; None when it cannot tell (a desktop has no
    battery and is taken as on mains by the callers)."""
    base = host.path("sys", "class", "power_supply")
    try:
        names = os.listdir(base)
    except OSError:
        return None
    seen = False
    for name in names:
        kind = (host.read_text("sys", "class", "power_supply", name, "type", default="") or "").strip()
        if kind in ("Mains", "USB", "USB_C", "USB_PD"):
            seen = True
            if (host.read_text("sys", "class", "power_supply", name, "online", default="") or "").strip() == "1":
                return True
    return False if seen else None


def battery(ctx) -> Section:
    cfg = ctx.cfg["battery"]
    section = Section("battery", "Battery")
    summary = SummaryLine("Battery", ("battery.",), "")
    batteries = read_batteries(ctx.host)
    section.data = {"batteries": batteries}
    if not batteries:
        summary.state, summary.text = "n/a", "no battery"
        return section
    section.summary = [summary]
    texts = []
    for info in batteries:
        parts = []
        if info["capacity_pct"] is not None:
            status = f" ({info['status'].lower()})" if info["status"] else ""
            parts.append(f"charge {info['capacity_pct']} %{status}")
        level = Level.OK
        if info["health_pct"] is not None:
            parts.append(f"health {fmt.pct(info['health_pct'])} of its design charge")
            key = f"battery.health:{info['name']}"
            level = ctx.graded_low(key, info["health_pct"], cfg["notice_pct"], cfg["warning_pct"], None, margin=1)
            if level > Level.OK:
                section.add(key, level, f"The battery {info['name']} holds {fmt.pct(info['health_pct'])} of the "
                            "charge it was designed for.",
                            hint="It still works; a replacement brings the full running time back.")
        if info["cycles"]:
            parts.append(f"{fmt.plural(info['cycles'], 'cycle')}")
        text = ", ".join(parts) if parts else "present, no charge details"
        meter = (float(info["capacity_pct"]), level) if info["capacity_pct"] is not None else None
        bkey = f"battery.health:{info['name']}"
        section.rows.append(Row(level, info["name"], text, key=bkey, meter=meter))
        section.brief.append(Row(level, info["name"], text, key=bkey, meter=meter))
        texts.append(f"{info['name']} {text}")
    summary.text = "; ".join(texts)
    return section
