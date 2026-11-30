# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The edges: settings that are not text, mounts deep below, sleeping disks, pools, partial runs."""

import json
import os
import subprocess
import sys

import pytest
from conftest import DATA, mount_line, ok
from test_checks import StubProber, add_process, context, vfs

from deskcheck import alerts, fmt, render, savings, scan
from deskcheck.checks import backups, cloud, disks, drives, system
from deskcheck.config import ConfigError
from deskcheck.model import Finding, Level, Report, Section
from deskcheck.probe import Job, Prober

# Settings ----------------------------------------------------------------------------------------------

def test_a_settings_file_that_is_not_text_or_holds_absurd_numbers_is_named_not_a_crash(machine, tmp_path):
    bad = tmp_path / "latin.toml"
    bad.write_bytes(b'[[keep]]\npath = "~/x"\nnote = "caf\xe9"\n')
    from deskcheck import config
    with pytest.raises(ConfigError, match="not UTF-8"):
        config.load({}, str(tmp_path), None, explicit=str(bad))
    with pytest.raises(ConfigError, match="too large"):
        machine.config("[disks]\nhistory_days = " + "9" * 400 + "\n")
    with pytest.raises(ConfigError, match="finite"):
        machine.config('[[backup]]\nname = "b"\npath = "/x"\nmax_age_hours = inf\ncritical_age_hours = inf\n')
    with pytest.raises(ConfigError, match="notice, warning or critical"):
        machine.config('[notify]\nmin_level = "ok"\n')
    with pytest.raises(ConfigError, match="must be a full path"):
        machine.config('[scan]\nroots = ["-delete"]\n')


def test_the_lists_of_a_machine_table_are_added_to_those_of_the_file(machine):
    label = "0123456789abcdef"
    cfg = machine.config(f'[[ack]]\nkey = "a"\nreason = "everywhere"\n'
                         f'[[machine."{label}".ack]]\nkey = "b"\nreason = "here"\n', label=label)
    assert [a.key for a in cfg.acks] == ["a", "b"]


def test_a_mistake_written_as_json_survives_a_name_that_is_not_text():
    data = json.loads(render.error_json("settings: /x/\udcff.toml and \ud800"))
    assert data["exit_code"] == 3 and data["error"].startswith("settings: /x/")
    assert fmt.text("\ud800") == "?" and fmt.text("caf\udce9") == "caf\ufffd"


# Mounts that may hang -----------------------------------------------------------------------------------

def test_the_survey_splits_down_to_a_mount_deep_below_and_never_enters_a_skipped_folder(tmp_path):
    home = tmp_path / "home"
    deep = home / "a" / "b" / "c" / "d" / "e" / "merged"
    deep.mkdir(parents=True)
    (home / "big").mkdir()
    (home / "work").mkdir()
    folders, _files = scan.split_roots(str(home), [os.fsencode(deep)], [str(home / "big")], 4)
    handed = [f for f, _depth in folders]
    assert all(not str(deep).startswith(f + "/") and f != str(deep) for f in handed)
    assert str(home / "big") not in handed and str(home / "work") in handed
    assert all(depth >= 0 for _f, depth in folders)


def test_a_backup_on_a_mount_that_may_hang_is_looked_at_by_a_child_and_a_pattern_too(machine, tmp_path):
    share = str(tmp_path / "nas")
    machine.mounts(mount_line(2, "0:90", share, "nfs4", "nas:/export"))
    ctx = context(machine, prober=StubProber({"/": vfs(900, 300)}))
    assert backups.local_place(ctx, share) is None
    assert backups.local_place(ctx, share + "/home/*.tar") is None
    assert backups.local_place(ctx, str(tmp_path / "*")) is None          # the pattern could match the share
    assert backups.local_place(ctx, str(machine.home / "logs" / "*.log")) == str(machine.home / "logs" / "*.log")


def test_multiple_remote_backups_are_probed_in_one_parallel_batch(machine, tmp_path, monkeypatch):
    share = str(tmp_path / "nas")
    machine.mounts(mount_line(2, "0:90", share, "nfs4", "nas:/export"))
    batches = []

    def fake_run(self, jobs):
        batches.append(len(jobs))
        for job in jobs:
            job.answers[0] = {"i": 0, "matches": 1, "mtime": machine.clock[0] - 3600, "path": share + "/ok"}
        return jobs

    monkeypatch.setattr(Prober, "run", fake_run)
    settings = (f'[[backup]]\nname = "a"\npath = "{share}/a"\n'
                f'[[backup]]\nname = "b"\npath = "{share}/b"\n'
                f'[[backup]]\nname = "c"\npath = "{share}/c"\n')
    ctx = context(machine, settings, prober=StubProber({"/": vfs(900, 300)}))
    batches.clear()
    section = backups.check(ctx)
    assert batches == [3] and section.findings == []


def test_a_probe_that_survives_its_kill_is_written_down(tmp_path, monkeypatch):
    from deskcheck.state import State
    state = State(tmp_path / "state")
    state.ensure()

    class Stubborn(Prober):
        def spawn(self, job):
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, start_new_session=True)

    real_wait = subprocess.Popen.wait

    def wait(self, timeout=None):
        if timeout is not None and timeout <= 0.25:
            raise subprocess.TimeoutExpired(self.args, timeout)  # as for a child stuck in the kernel
        return real_wait(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    job = Job(tag="/mnt/stuck", op="statvfs", paths=[b"/mnt/stuck"])
    Stubborn(state, timeout=0.3).run([job])
    record = state.read_json("stuck.json", {})
    assert record["/mnt/stuck"]["pid"] > 0 and job.stuck_since is not None
    os.killpg(record["/mnt/stuck"]["pid"], 9)


def test_kept_folders_and_unsafe_places_keep_their_items_out(machine):
    assert savings.under("/h/.cache/big-dataset/files", ["/h/.cache/big-dataset"])
    assert not savings.under("/h/.cache/big-dataset-old", ["/h/.cache/big-dataset"])
    (machine.home / ".cache" / "pip").mkdir(parents=True)
    assert [i.id for i in savings.safe_items(machine.host())] == ["pip-cache"]
    assert savings.safe_items(machine.host(), where=lambda path: None) == []


def test_password_items_are_refused_by_free_and_left_to_clean(machine, monkeypatch, capsys):
    snaps = savings.Item("snaps", "old snaps", "password", None, 5 * 2**30, command="sudo snap remove ...",
                         action="snap-remove")
    monkeypatch.setattr(savings, "password_items", lambda *a, **k: [snaps])
    monkeypatch.setattr(savings, "do", lambda *a, **k: pytest.fail("nothing may run"))
    style = render.Style(False)
    code = savings.act(machine.host(), machine.config(), machine.state(), style, clean=False, free="snaps",
                       dry_run=False)
    assert code == 3 and "deskcheck --clean offers it" in capsys.readouterr().err


# Drives, sensors, kernels ---------------------------------------------------------------------------------

def _sata(machine, updated, bad, failing=False):
    managed = json.loads((DATA / "udisks-managed.json").read_text())
    objects = managed["data"][0]
    for path, ifaces in objects.items():
        if "/drives/" in path:
            ifaces.pop("org.freedesktop.UDisks2.NVMe.Controller", None)
            ifaces["org.freedesktop.UDisks2.Drive"]["Model"]["data"] = "WDC WD40EFRX"
            ifaces["org.freedesktop.UDisks2.Drive.Ata"] = {
                "SmartSupported": {"type": "b", "data": True}, "SmartEnabled": {"type": "b", "data": True},
                "SmartUpdated": {"type": "t", "data": updated}, "SmartFailing": {"type": "b", "data": failing},
                "SmartNumBadSectors": {"type": "x", "data": bad},
                "SmartNumAttributesFailing": {"type": "i", "data": -1 if not updated else 0},
                "SmartTemperature": {"type": "d", "data": 0.0}, "SmartPowerOnSeconds": {"type": "t", "data": 0}}
    machine.runner.table[tuple(drives.MANAGED)] = ok(json.dumps(managed))


def test_a_sleeping_sata_disk_with_unknown_counts_raises_nothing(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    _sata(machine, updated=0, bad=-1)
    section = drives.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
    assert section.findings == [] and "not read yet" in section.rows[0].text
    _sata(machine, updated=1795786194, bad=3)
    section = drives.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
    assert [f.level for f in section.findings] == [Level.WARNING]


def test_an_aborted_self_test_is_no_failure(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    managed = json.loads((DATA / "udisks-managed.json").read_text())
    for _path, ifaces in managed["data"][0].items():
        nvme = ifaces.get("org.freedesktop.UDisks2.NVMe.Controller")
        if nvme:
            nvme["SmartSelftestStatus"]["data"] = "ctrl_reset"
    machine.runner.table[tuple(drives.MANAGED)] = ok(json.dumps(managed))
    machine.runner.table[("busctl", "--system", "--allow-interactive-authorization=no")] = ok(
        (DATA / "udisks-smart.json").read_text())
    assert drives.check(context(machine, prober=StubProber({"/": vfs(900, 300)}))).findings == []


def test_unversioned_kernel_names_are_not_compared(machine):
    machine.write("boot/vmlinuz-linux", "")
    machine.write("boot/vmlinuz-linux-lts", "")
    assert system.newest_kernel(machine.host()) is None


# Pools, clients, watches, partial runs ---------------------------------------------------------------------

def test_the_datasets_of_a_zfs_pool_are_judged_together(machine):
    machine.mounts(mount_line(2, "0:91", "/tank/a", "zfs", "tank/a"), mount_line(3, "0:92", "/tank/b", "zfs", "tank/b"))
    gib = 2**30
    answers = {"/": vfs(900, 300),
               "/tank/a": {"frsize": 1, "blocks": 400 * gib + 100 * gib, "bfree": 100 * gib, "bavail": 100 * gib,
                           "files": 10, "ffree": 5, "flag": 0},
               "/tank/b": {"frsize": 1, "blocks": 500 * gib + 100 * gib, "bfree": 100 * gib, "bavail": 100 * gib,
                           "files": 10, "ffree": 5, "flag": 0}}
    section = disks.check(context(machine, prober=StubProber(answers)))
    pool = next(r for r in section.rows if r.label.startswith("pool tank"))
    assert "900 GiB of 1000 GiB used (90 %)" in pool.text
    assert any(f.key == "disks.usage:pool tank" and f.level == Level.WARNING for f in section.findings)


def test_a_client_switched_off_by_name_leaves_the_others(machine):
    machine.mounts()
    add_process(machine, 99, "rclone")
    settings = ('[[cloud]]\nname = "MyRclone"\nprocesses = ["rclone"]\n'
                '[[cloud]]\nname = "Dropbox"\nenabled = false\n')
    names = [s["name"] for s in cloud.specs(context(machine, settings, prober=StubProber({"/": vfs(900, 300)})))]
    assert names == ["MyRclone"]


def test_one_command_raises_both_limits_of_the_file_watches(machine):
    machine.mounts()
    machine.write("proc/sys/fs/inotify/max_user_instances", "4\n")
    machine.write("proc/sys/fs/inotify/max_user_watches", "100\n")
    for pid in (11, 12, 13, 14):
        add_process(machine, pid, f"editor{pid}")
        (machine.root / f"proc/{pid}/fd/3").symlink_to("anon_inode:inotify")
        machine.write(f"proc/{pid}/fdinfo/3", "".join(f"inotify wd:{i} ino:1 sdev:3f\n" for i in range(24)))
    section = Section("clouds", "Cloud services")
    cloud.inspect_watches(context(machine, prober=StubProber({"/": vfs(900, 300)})), section)
    commands = {f.command for f in section.findings}
    assert len(section.findings) == 2 and len(commands) == 1
    assert "max_user_instances = 16" in next(iter(commands)) and "max_user_watches = 400" in next(iter(commands))


def test_a_run_of_some_sections_neither_clears_nor_forgets_the_problems_of_the_others(machine):
    state = machine.state()
    cfg = machine.config('[notify]\npreset = "tg-ping"\n')
    machine.runner.table[("tg-ping",)] = ok("sent")
    both = Report(version="t", generated=1000.0, machine={"model": "m"}, sections=[
        Section("disks", "Disks", findings=[Finding("disks.usage:/", Level.WARNING, "/ is 93 % full.")]),
        Section("system", "System", findings=[Finding("system.unit:x.service", Level.WARNING, "x failed.")])])
    assert alerts.notify(both, cfg, state, machine.host())
    only_disks = Report(version="t", generated=2000.0, machine={"model": "m"}, sections=[
        Section("disks", "Disks", findings=[Finding("disks.usage:/", Level.WARNING, "/ is 93 % full.")])])
    assert not alerts.notify(only_disks, cfg, state, machine.host())
    assert set(state.read_json(alerts.MEMORY, {})["told"]) == {"disks.usage:/", "system.unit:x.service"}
