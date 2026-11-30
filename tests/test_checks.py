# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""Each check against sample files: drives, sensors, battery, system, backups, disks."""

import json
import os
import subprocess
import sys
import time

from conftest import DATA, mount_line, ok

from deskcheck import cli
from deskcheck.checks import Context, disks, drives, hardware, probe_mounts, system
from deskcheck.checks import backups as backups_check
from deskcheck.model import Level
from deskcheck.probe import Prober


def context(machine, settings: str = "", prober=None) -> Context:
    host = machine.host()
    cfg = machine.config(settings)
    state = machine.state()
    ctx = cli.build_context(host, cfg, state)
    probe_mounts(ctx, prober or Prober(state, timeout=3, proc_root=host.path("proc")))
    return ctx


def add_process(machine, pid: int, comm: str, start: int = 1000) -> None:
    machine.write(f"proc/{pid}/comm", comm + "\n")
    machine.write(f"proc/{pid}/stat", f"{pid} ({comm}) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0\n")
    (machine.root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)


# Drives ---------------------------------------------------------------------------------------

def _udisks_runner(machine, smart_overrides=None, warnings=None):
    managed = json.loads((DATA / "udisks-managed.json").read_text())
    if warnings is not None:
        for _path, ifaces in managed["data"][0].items():
            nvme = ifaces.get("org.freedesktop.UDisks2.NVMe.Controller")
            if nvme:
                nvme["SmartCriticalWarning"]["data"] = warnings
    smart = json.loads((DATA / "udisks-smart.json").read_text())
    for key, value in (smart_overrides or {}).items():
        smart["data"][0][key]["data"] = value
    machine.runner.table[tuple(drives.MANAGED)] = ok(json.dumps(managed))
    machine.runner.table[("busctl", "--system", "--allow-interactive-authorization=no")] = ok(json.dumps(smart))


def test_a_healthy_nvme_drive_shows_its_wear_spare_temperature_and_data_written(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    _udisks_runner(machine)
    section = drives.check(context(machine))
    assert section.findings == []
    [row] = section.rows
    assert row.label == "Samsung SSD 9100 PRO 1TB"
    assert "wear 1 %" in row.text and "spare 100 % (threshold 10 %)" in row.text and "written" in row.text
    assert "S0000000000000X" not in json.dumps(section.data)


def test_a_critical_warning_or_exhausted_spare_is_critical_and_wear_warns(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    _udisks_runner(machine, {"percent_used": 93, "avail_spare": 9, "media_errors": 2}, warnings=["spare"])
    section = drives.check(context(machine))
    levels = {f.key.split(":")[0]: f.level for f in section.findings}
    assert levels["drives.health"] == Level.CRITICAL
    assert levels["drives.spare"] == Level.CRITICAL
    assert levels["drives.wear"] == Level.WARNING
    assert levels["drives.media"] == Level.WARNING


def test_without_udisks_the_drives_are_said_to_be_unreadable_without_a_verdict(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    section = drives.check(context(machine))
    assert section.findings == [] and section.summary[0].state == "n/a"


# Sensors and battery --------------------------------------------------------------------------

def _hwmon(machine, number, name, temps):
    base = f"sys/class/hwmon/hwmon{number}"
    machine.write(f"{base}/name", name + "\n")
    for index, (label, value, crit) in enumerate(temps, 1):
        machine.write(f"{base}/temp{index}_input", f"{int(value * 1000)}\n")
        machine.write(f"{base}/temp{index}_label", label + "\n")
        if crit is not None:
            machine.write(f"{base}/temp{index}_crit", f"{int(crit * 1000)}\n")


def test_absurd_readings_are_dropped_and_a_hot_sensor_warns_near_its_own_limit(machine):
    machine.mounts()
    _hwmon(machine, 0, "k10temp", [("Tctl", 95.0, None)])
    _hwmon(machine, 1, "asusec", [("T_Sensor", -61.0, None), ("VRM", 108.0, 110.0)])
    _hwmon(machine, 2, "nvme", [("Composite", 39.0, 65261.85)])
    section = hardware.sensors(context(machine))
    labels = [r["label"] for r in section.data["sensors"]]
    assert "T_Sensor" not in labels
    assert "crit" not in next(r for r in section.data["sensors"] if r["chip"] == "nvme")
    [finding] = section.findings
    assert finding.key == "sensors.temperature:asusec/VRM" and finding.level == Level.WARNING
    assert "processor 95 °C" in section.rows[0].text  # 95 °C without a limit is a normal load


def test_a_worn_battery_gives_a_notice_and_a_desktop_has_no_battery_section(machine):
    machine.mounts()
    assert hardware.battery(context(machine)).summary == []
    base = "sys/class/power_supply/BAT0"
    for name, value in (("type", "Battery"), ("status", "Discharging"), ("capacity", "64"),
                        ("energy_full", "45000000"), ("energy_full_design", "60000000"), ("cycle_count", "412")):
        machine.write(f"{base}/{name}", value + "\n")
    machine.write("sys/class/power_supply/hid-mouse/type", "Battery\n")
    machine.write("sys/class/power_supply/hid-mouse/scope", "Device\n")
    section = hardware.battery(context(machine))
    [finding] = section.findings
    assert finding.key == "battery.health:BAT0" and finding.level == Level.NOTICE
    assert "health 75 % of its design charge" in section.rows[0].text and "412 cycles" in section.rows[0].text
    assert len(section.data["batteries"]) == 1


# System -------------------------------------------------------------------------------------------

def test_memory_swap_on_disk_failed_services_and_updates(machine):
    machine.mounts()
    machine.write("proc/meminfo", "MemTotal: 1000000 kB\nMemAvailable: 30000 kB\n")
    machine.write("proc/swaps", "Filename Type Size Used Priority\n/swap.img file 1000 900 -2\n"
                                "/dev/zram0 partition 1000 999 100\n")
    machine.write("proc/loadavg", "40.0 30.0 20.0 2/100 1\n")
    machine.write("usr/lib/update-notifier/apt-check", "")
    machine.runner.table[tuple(system.failed_argv(False))] = ok('[{"unit":"cups.service","load":"loaded"}]')
    machine.runner.table[tuple(system.failed_argv(True))] = ok('[{"unit":"foo.service"}]')
    machine.runner.table[tuple(system.CLOCK)] = ok("no\n")
    machine.runner.table[(str(machine.root / "usr/lib/update-notifier/apt-check"),)] = ok("", "12;3")
    section = system.check(context(machine, "[system]\nignore_units = [\"cups*\"]\n"))
    keys = {f.key: f.level for f in section.findings}
    assert keys["system.memory"] == Level.WARNING          # 97 % in use
    assert keys["system.swap"] == Level.WARNING            # swap on disk 90 %; zram is not judged
    assert "system.unit:cups.service" not in keys          # known and ignored
    assert keys["system.unit:foo.service"] == Level.NOTICE  # a service of the user
    assert keys["system.time"] == Level.NOTICE
    assert keys["system.security"] == Level.WARNING
    assert "system.load" not in keys                       # the load has no verdict by default


def test_a_restart_asked_for_a_week_ago_warns(machine):
    machine.mounts()
    flag = machine.write("run/reboot-required", "*** System restart required ***\n")
    machine.write("run/reboot-required.pkgs", "linux-image-7.0.0-45-generic\n")
    old = machine.clock[0] - 8 * 86400
    os.utime(flag, (old, old))
    section = system.check(context(machine))
    reboot = next(f for f in section.findings if f.key == "system.reboot")
    assert reboot.level == Level.WARNING and "linux-image-7.0.0-45-generic" in reboot.message


# Backups -------------------------------------------------------------------------------------------

def test_a_backup_is_judged_by_the_age_of_its_newest_trace(machine, tmp_path):
    machine.mounts()
    logs = tmp_path / "logs"
    logs.mkdir()
    for day, age in (("2026-11-26", 50), ("2026-11-27", 26)):
        path = logs / f"health-{day}.log"
        path.write_text("ok\n")
        moment = machine.clock[0] - age * 3600
        os.utime(path, (moment, moment))
    settings = f'[[backup]]\nname = "library check"\npath = "{logs}/health-*.log"\n'
    section = backups_check.check(context(machine, settings))
    assert section.findings == []
    assert "1 day 2 h ago" in section.rows[0].text
    machine.clock[0] += 20 * 3600
    section = backups_check.check(context(machine, settings))
    assert section.findings[0].level == Level.WARNING


def test_a_backup_whose_command_fails_has_no_trace(machine):
    machine.mounts()
    machine.runner.table[("restic-last",)] = ok("", "repository locked", code=1)
    section = backups_check.check(context(machine, '[[backup]]\nname = "restic"\ncommand = ["restic-last"]\n'))
    assert section.findings[0].level == Level.WARNING and "its command failed" in section.findings[0].message


# Disks ------------------------------------------------------------------------------------------------

class StubProber(Prober):
    """Answers statvfs from a table, and never answers for the tags it is told are hung."""

    def __init__(self, answers, hung=()):
        super().__init__(None, timeout=0.6)
        self.answers, self.hung = answers, set(hung)

    def spawn(self, job):
        if job.tag in self.hung:
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, start_new_session=True)
        lines = []
        for index, path in enumerate(job.paths):
            answer = dict(self.answers.get(os.fsdecode(path), {"errno": 2}))
            answer["i"] = index
            lines.append(json.dumps(answer))
        code = "import sys; sys.stdout.write(sys.argv[1])"
        return subprocess.Popen([sys.executable, "-c", code, "\n".join(lines) + "\n"],
                                stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, start_new_session=True)


def vfs(size_gib, free_gib, files=1000, ffree=900):
    block = 4096
    return {"frsize": block, "blocks": int(size_gib * 2**30 / block), "bfree": int(free_gib * 2**30 / block),
            "bavail": int(free_gib * 2**30 / block), "files": files, "ffree": ffree, "flag": 0}


def test_a_disk_nearly_full_and_a_cloud_drive_that_hangs(machine):
    cloud = str(machine.home / "pCloudDrive")
    machine.mounts(mount_line(2, "0:80", cloud, "fuse", "pCloud.fs"),
                   mount_line(3, "0:81", "/tmp/.mount_pCloudXYZ", "fuse.pCloud.AppImage", "pCloud.AppImage", "ro"))
    prober = StubProber({"/": vfs(900, 60)}, hung={cloud})
    began = time.monotonic()
    ctx = context(machine, prober=prober)
    assert time.monotonic() - began < 2.5
    section = disks.check(ctx)
    usage = next(f for f in section.findings if f.key == "disks.usage:/")
    assert usage.level == Level.WARNING and "93 % full" in usage.message
    assert all("AppImage" not in r.label and ".mount_" not in r.label for r in section.rows)
    answer, status = ctx.statvfs(next(m for m in ctx.mounts.mounts if m.path == cloud))
    assert answer is None and status == "silent"


def test_hysteresis_keeps_a_level_until_the_value_falls_a_margin_below_its_threshold(machine):
    machine.mounts()
    ctx = context(machine, prober=StubProber({"/": vfs(100, 9.5)}))
    assert ctx.graded("k", 90.5, 80, 90, 95, margin=2) == Level.WARNING
    ctx.previous = {"disks.usage:/": {"level": int(Level.WARNING)}}
    assert ctx.graded("disks.usage:/", 89.0, 80, 90, 95, margin=2) == Level.WARNING
    assert ctx.graded("disks.usage:/", 87.5, 80, 90, 95, margin=2) == Level.NOTICE


def test_inode_warning_raises_the_disk_row_level_and_acknowledging_marks_it_known(machine):
    from deskcheck import render
    from deskcheck.model import Report, apply_acks

    machine.mounts()
    settings = '[[ack]]\nkey = "disks.inodes:/"\nreason = "many tiny build files"\nlevel = "warning"\n'
    ctx = context(machine, settings, prober=StubProber({"/": vfs(100, 70, files=1000, ffree=50)}))
    section = disks.check(ctx)
    assert section.rows[0].level == Level.WARNING
    assert "disks.inodes:/" in section.rows[0].all_keys()
    report = Report(version="t", generated=ctx.now, machine={"model": "m"}, sections=[section])
    apply_acks(report.findings, ctx.cfg.acks, ctx.now)
    rendered = render.text_report(report, render.Style(False), width=96)
    assert "○ known" in rendered and "○ KNOWN" in rendered


def test_identical_dimm_sensors_produce_one_finding_and_battery_pairs_units(machine):
    machine.mounts()
    _hwmon(machine, 0, "spd5118", [("temp1", 86.0, 85.0)])
    _hwmon(machine, 1, "spd5118", [("temp1", 89.0, 85.0)])
    section = hardware.sensors(context(machine))
    assert len(section.findings) == 1
    assert "89 °C" in section.findings[0].message
    assert hardware._group("xen_something") == "board"

    base = "sys/class/power_supply/BAT0"
    for name, value in (("type", "Battery"), ("charge_full", "4000000"), ("charge_full_design", "5000000"),
                        ("energy_full_design", "60000000")):
        machine.write(f"{base}/{name}", value + "\n")
    bats = hardware.read_batteries(machine.host())
    assert bats[0]["health_pct"] == 80.0


def test_high_memory_names_top_processes_and_ata_unknown_hours_are_omitted(machine, monkeypatch):
    machine.mounts()
    machine.write("proc/meminfo", "MemTotal: 1000000 kB\nMemAvailable: 20000 kB\n")
    # Field 22 (0-based 19 after ') ') is start_ticks, field 24 (21 after ') ') is rss in pages
    for pid in (101, 102):
        machine.write(f"proc/{pid}/comm", "julia\n")
        machine.write(f"proc/{pid}/stat", f"{pid} (julia) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 1000 0 100000\n")
        (machine.root / f"proc/{pid}/fd").mkdir(parents=True, exist_ok=True)
    section = system.check(context(machine))
    mem_finding = next(f for f in section.findings if f.key == "system.memory")
    assert "julia" in mem_finding.message and "2 processes" in mem_finding.message

    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    managed = json.loads((DATA / "udisks-managed.json").read_text())
    for path, ifaces in managed["data"][0].items():
        if "/drives/" in path:
            ifaces.pop("org.freedesktop.UDisks2.NVMe.Controller", None)
            ifaces["org.freedesktop.UDisks2.Drive"]["Model"]["data"] = "WDC WD40EFRX"
            ifaces["org.freedesktop.UDisks2.Drive.Ata"] = {
                "SmartSupported": {"type": "b", "data": True}, "SmartEnabled": {"type": "b", "data": True},
                "SmartUpdated": {"type": "t", "data": 1795786194}, "SmartFailing": {"type": "b", "data": False},
                "SmartNumBadSectors": {"type": "x", "data": 0}, "SmartNumAttributesFailing": {"type": "i", "data": 0},
                "SmartTemperature": {"type": "d", "data": 308.15}, "SmartPowerOnSeconds": {"type": "x", "data": -1}}
    machine.runner.table[tuple(drives.MANAGED)] = ok(json.dumps(managed))
    drive_section = drives.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
    assert "-1 h of power" not in drive_section.rows[0].text
    assert drive_section.data["drives"][0]["power_on_hours"] is None
