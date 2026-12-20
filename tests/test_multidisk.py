# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""Multi-disk support: labels, --disk, --all-disks, fstab and unmounted checks, per-disk
settings, per-disk folder grouping, and per-disk Trash clean-ups."""

from __future__ import annotations

import json
import os
import stat

import pytest
from conftest import DATA, mount_line, ok
from test_checks import StubProber, vfs
from test_space_alerts import deskcheck

from deskcheck import alerts, cli, config, doctor, fmt, mounts, render, savings, scan
from deskcheck.checks import disks, drives, probe_mounts, space
from deskcheck.config import ConfigError
from deskcheck.model import Level, Report

GIB = 2**30
MIB = 2**20


def _add_label(machine, device: str, label: str) -> None:
    folder = machine.root / "dev" / "disk" / "by-label"
    folder.mkdir(parents=True, exist_ok=True)
    escaped = label.replace(" ", r"\x20")
    (folder / escaped).symlink_to(f"../../{device}")


def _add_uuid(machine, device: str, uuid: str) -> None:
    folder = machine.root / "dev" / "disk" / "by-uuid"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / uuid).symlink_to(f"../../{device}")


def _two_drive_udisks(*, second_mounted: bool = True, extra_unmounted: bool = False) -> dict:
    """Two NVMe drives in UDisks2: Samsung holding / and Crucial holding /data (work-data)."""
    managed = json.loads((DATA / "udisks-managed.json").read_text())
    objs = managed["data"][0]
    drive2_path = "/org/freedesktop/UDisks2/drives/CT2000P310SSD8_TEST"
    objs[drive2_path] = {
        "org.freedesktop.UDisks2.Drive": {
            "Model": {"type": "s", "data": "CT2000P310SSD8"},
            "Vendor": {"type": "s", "data": ""},
            "Serial": {"type": "s", "data": "CRUCIAL0001"},
            "Size": {"type": "t", "data": 2000 * GIB},
            "ConnectionBus": {"type": "s", "data": ""},
            "Removable": {"type": "b", "data": False},
        },
        "org.freedesktop.UDisks2.NVMe.Controller": {
            "SmartCriticalWarning": {"type": "as", "data": []},
            "SmartTemperature": {"type": "q", "data": 306},
            "SmartPowerOnHours": {"type": "t", "data": 10},
            "SmartSelftestStatus": {"type": "s", "data": "success"},
        },
    }
    objs["/org/freedesktop/UDisks2/block_devices/nvme1n1p1"] = {
        "org.freedesktop.UDisks2.Block": {
            "Device": {"type": "ay", "data": list(b"/dev/nvme1n1p1\0")},
            "IdUsage": {"type": "s", "data": "filesystem"},
            "IdType": {"type": "s", "data": "ext4"},
            "IdLabel": {"type": "s", "data": "work-data"},
            "IdUUID": {"type": "s", "data": "11111111-2222-3333-4444-555555555555"},
            "Size": {"type": "t", "data": 1800 * GIB},
            "Drive": {"type": "o", "data": drive2_path},
            "CryptoBackingDevice": {"type": "o", "data": "/"},
        },
        "org.freedesktop.UDisks2.Filesystem": {
            "MountPoints": {"type": "aay", "data": [list(b"/data\0")] if second_mounted else []},
        },
    }
    if extra_unmounted:
        drive3_path = "/org/freedesktop/UDisks2/drives/USB_BACKUP_NO_SMART"
        objs[drive3_path] = {
            "org.freedesktop.UDisks2.Drive": {
                "Model": {"type": "s", "data": "External USB Enclosure"},
                "Vendor": {"type": "s", "data": ""},
                "Serial": {"type": "s", "data": "USB0001"},
                "Size": {"type": "t", "data": 4000 * GIB},
                "ConnectionBus": {"type": "s", "data": "usb"},
                "Removable": {"type": "b", "data": True},
            },
        }
        objs["/org/freedesktop/UDisks2/block_devices/sda1"] = {
            "org.freedesktop.UDisks2.Block": {
                "Device": {"type": "ay", "data": list(b"/dev/sda1\0")},
                "IdUsage": {"type": "s", "data": "filesystem"},
                "IdType": {"type": "s", "data": "ext4"},
                "IdLabel": {"type": "s", "data": "cold-archive"},
                "IdUUID": {"type": "s", "data": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
                "Size": {"type": "t", "data": 3600 * GIB},
                "Drive": {"type": "o", "data": drive3_path},
                "CryptoBackingDevice": {"type": "o", "data": "/"},
            },
            "org.freedesktop.UDisks2.Filesystem": {
                "MountPoints": {"type": "aay", "data": []},
            },
        }
    return managed


def _setup_udisks(machine, monkeypatch, managed: dict) -> None:
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")
    smart = json.loads((DATA / "udisks-smart.json").read_text())
    machine.runner.table[tuple(drives.MANAGED)] = ok(json.dumps(managed))
    machine.runner.table[("busctl", "--system", "--allow-interactive-authorization=no")] = ok(json.dumps(smart))


def _ctx(machine, settings: str = "", prober=None, *, disk_filter=None, all_disks=None):
    host = machine.host()
    cfg = machine.config(settings)
    state = machine.state()
    ctx = cli.build_context(host, cfg, state, disk_filter=disk_filter, all_disks=all_disks)
    probe_mounts(ctx, prober or StubProber({"/": vfs(900, 300)}))
    return ctx


# Labels, matching and fstab parsing ------------------------------------------------------------------------

def test_udev_labels_decode_spaces_and_attach_to_mounts(machine):
    machine.mounts(
        mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"),
        mount_line(3, "8:1", "/media/user/My Disk", "ext4", "/dev/sda1"),
    )
    _add_label(machine, "nvme1n1p1", "work-data")
    _add_label(machine, "sda1", "My Disk")
    table = mounts.MountTable.read(machine.host())
    by_point = {m.path: m for m in table.visible()}
    assert by_point["/data"].label == "work-data"
    assert by_point["/media/user/My Disk"].label == "My Disk"
    # Label equal to the mount folder basename is not repeated redundantly.
    assert mounts.display_label("/data", "work-data", "local") == "/data (work-data)"
    assert mounts.display_label("/media/user/My Disk", "My Disk", "removable") == "/media/user/My Disk (removable)"
    assert mounts.display_label("/mnt/usb", "USB_DATA", "removable") == "/mnt/usb (USB_DATA, removable)"


def test_fstab_parses_local_entries_and_resolves_attached_devices(machine):
    _add_uuid(machine, "nvme1n1p1", "11111111-2222-3333-4444-555555555555")
    _add_label(machine, "nvme1n1p1", "work-data")
    machine.write("etc/fstab", (
        "# local and remote mounts\n"
        "UUID=11111111-2222-3333-4444-555555555555 /data ext4 defaults,noatime,nofail 0 2\n"
        "LABEL=offline-bak /mnt/bak ext4 defaults,nofail 0 2\n"
        "UUID=99999999-0000-0000-0000-000000000000 /mnt/manual ext4 defaults,noauto 0 0\n"
        "/swap.img none swap sw 0 0\n"
        "nas:/export /mnt/nas nfs4 defaults 0 0\n"
    ))
    entries = mounts.read_fstab(machine.host())
    assert [e.point for e in entries] == ["/data", "/mnt/bak", "/mnt/manual"]
    assert entries[0].attached and entries[0].label == "work-data" and entries[0].device == "/dev/nvme1n1p1"
    assert entries[0].nofail and not entries[0].noauto
    assert not entries[1].attached and entries[1].label == "offline-bak" and entries[1].nofail
    assert entries[2].noauto


# Per-disk [[disk]] settings --------------------------------------------------------------------------------

def test_per_disk_settings_override_thresholds_and_validate_order(machine, tmp_path):
    settings = (
        "[disks]\nnotice_pct = 80\nwarning_pct = 90\ncritical_pct = 95\n"
        '[[disk]]\nlabel = "work-data"\nnotice_pct = 92\nwarning_pct = 96\ncritical_pct = 99\n'
        'required = true\nscan = "never"\n'
    )
    cfg = machine.config(settings)
    dcfg = config.disk_settings(cfg, mount="/data", display="/data", label="work-data")
    assert (dcfg["notice_pct"], dcfg["warning_pct"], dcfg["critical_pct"]) == (92, 96, 99)
    assert dcfg["required"] is True and dcfg["scan"] == "never"
    rcfg = config.disk_settings(cfg, mount="/", display="/", label="")
    assert (rcfg["notice_pct"], rcfg["warning_pct"], rcfg["critical_pct"]) == (80, 90, 95)

    # Round-trip through config.dump preserves [[disk]] cleanly without emitting unset optional keys.
    dumped = config.dump(cfg.values)
    assert "warning_free_gib" not in dumped.split("[[disk]]", 1)[1]
    assert machine.config(dumped).values == cfg.values

    # Out-of-order thresholds and missing selector are refused with exit-3 ConfigError.
    with pytest.raises(ConfigError, match="disk\\[1\\]: give a mount point or a label"):
        machine.config("[[disk]]\nnotice_pct = 85\n")
    with pytest.raises(ConfigError, match="disk\\[1\\]: notice_pct ⩽ warning_pct ⩽ critical_pct"):
        machine.config('[[disk]]\nmount = "/data"\nnotice_pct = 95\n')


def test_per_disk_thresholds_and_data_disk_hint_apply_in_disks_check(machine):
    machine.mounts(mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    prober = StubProber({"/": vfs(900, 135), "/data": vfs(1800, 270)})  # both 85 % full
    settings = '[[disk]]\nlabel = "work-data"\nnotice_pct = 90\nwarning_pct = 95\ncritical_pct = 98\n'
    section = disks.check(_ctx(machine, settings, prober=prober))
    keys = {f.key: f for f in section.findings}
    assert "disks.usage:/" in keys and keys["disks.usage:/"].level == Level.NOTICE
    assert "deskcheck --free list" in keys["disks.usage:/"].hint
    assert "disks.usage:/data" not in keys  # work-data has notice_pct = 90
    assert "2 disks" in section.meta
    data_row = next(r for r in section.rows if "/data" in r.label)
    assert data_row.label == "/data (work-data)"
    assert next(i for i in section.data["filesystems"] if i["mount"] == "/data")["label"] == "work-data"

    # When /data crosses its own threshold, its hint points to folders on work-data, not home caches.
    full_prober = StubProber({"/": vfs(900, 500), "/data": vfs(1800, 50)})  # /data 97 % full
    section2 = disks.check(_ctx(machine, settings, prober=full_prober))
    data_finding = next(f for f in section2.findings if f.key == "disks.usage:/data")
    assert data_finding.level == Level.WARNING
    assert "--disk work-data --section folders" in data_finding.hint
    assert "--free list" not in data_finding.hint


# Missing fstab mounts, --all-disks and --disk filtering ---------------------------------------------------

def test_attached_unmounted_fstab_disk_warns_always_and_all_disks_lists_unmounted_partitions(machine, monkeypatch):
    machine.mounts()  # /data is NOT mounted
    _add_uuid(machine, "nvme1n1p1", "11111111-2222-3333-4444-555555555555")
    _add_label(machine, "nvme1n1p1", "work-data")
    machine.write("etc/fstab", (
        "UUID=11111111-2222-3333-4444-555555555555 /data ext4 defaults,nofail 0 2\n"
        "LABEL=offline-usb /mnt/usb ext4 defaults,nofail 0 2\n"
    ))
    _setup_udisks(machine, monkeypatch, _two_drive_udisks(second_mounted=False, extra_unmounted=True))

    # Default run: /data is physically attached yet unmounted -> WARNING; unplugged nofail USB & spare partition hidden.
    ctx = _ctx(machine)
    sec = disks.check(ctx)
    unm_keys = {f.key: f for f in sec.findings}
    assert "disks.unmounted:/data" in unm_keys and unm_keys["disks.unmounted:/data"].level == Level.WARNING
    assert "attached" in unm_keys["disks.unmounted:/data"].message
    assert "disks.unmounted:/mnt/usb" not in unm_keys
    assert [u["mount"] for u in sec.data["unmounted"]] == ["/data"]

    # With --all-disks: unplugged nofail fstab disk gives NOTICE, spare unmounted partition is plain info.
    ctx_all = _ctx(machine, all_disks=True)
    sec_all = disks.check(ctx_all)
    all_keys = {f.key: f.level for f in sec_all.findings}
    assert all_keys["disks.unmounted:/data"] == Level.WARNING
    assert all_keys["disks.unmounted:/mnt/usb"] == Level.NOTICE
    assert all("sda1" not in k for k in all_keys)  # plain unmounted partition raises no finding
    labels = [r.label for r in sec_all.rows]
    assert any("/data (work-data)" in lbl for lbl in labels)
    assert any("/mnt/usb (offline-usb)" in lbl for lbl in labels)
    assert any("/dev/sda1 (cold-archive)" in lbl for lbl in labels)

    # Drives under --all-disks includes the USB drive without SMART that holds cold-archive.
    drv = drives.check(ctx_all)
    models = {r.label: r.text for r in drv.rows}
    assert "External USB Enclosure" in models
    assert "cold-archive" in models["External USB Enclosure"]
    assert "unmounted: /data" in models["CT2000P310SSD8"]

    # Rendering unmounted rows respects narrow width and pure ASCII fallback.
    report = Report(version="t", generated=ctx_all.now, machine={"model": "m"}, sections=[sec_all, drv])
    for uni in (True, False):
        out = render.text_report(report, render.Style(False, unicode=uni), width=72)
        if not uni:
            assert out.isascii()
        for line in out.splitlines():
            if "$ " in line:
                continue
            assert fmt.display_width(line) <= 72, f"overflow: {line!r}"


def test_required_disk_setting_warns_even_when_unattached_and_absent_from_fstab(machine):
    machine.mounts()
    settings = '[[disk]]\nmount = "/archive"\nlabel = "cold"\nrequired = true\n'
    sec = disks.check(_ctx(machine, settings))
    [finding] = sec.findings
    assert finding.key == "disks.unmounted:/archive" and finding.level == Level.WARNING
    assert "required" in finding.message


def test_disk_filter_matches_by_label_and_scopes_disks_drives_and_alerts(machine, monkeypatch):
    machine.mounts(mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    _setup_udisks(machine, monkeypatch, _two_drive_udisks(second_mounted=True))
    prober = StubProber({"/": vfs(900, 40), "/data": vfs(1800, 1500)})  # / is 96 % CRITICAL, /data is 17 % OK

    host = machine.host()
    cfg = machine.config('[notify]\npreset = "tg-ping"\n')
    state = machine.state()
    machine.runner.table[("tg-ping",)] = ok("sent")

    # Full run alerts on /.
    full_report, _ = cli.build_report(host, cfg, state, sections=["disks", "drives"], prober=prober)
    assert full_report.status == Level.CRITICAL
    assert alerts.notify(full_report, cfg, state, host)
    assert "disks.usage:/" in state.read_json(alerts.MEMORY, {})["told"]

    # Filtered run on work-data sees only /data and its drive, and does NOT clear the / alert.
    sub_report, _ = cli.build_report(host, cfg, state, sections=["disks", "drives"], prober=prober,
                                     disk_filter=["work-data"])
    assert sub_report.status == Level.OK
    assert [i["mount"] for i in sub_report.section("disks").data["filesystems"]] == ["/data"]
    assert [d["model"] for d in sub_report.section("drives").data["drives"]] == ["CT2000P310SSD8"]
    assert not alerts.notify(sub_report, cfg, state, host)
    assert "disks.usage:/" in state.read_json(alerts.MEMORY, {})["told"]
    assert "disks.usage:/" in state.read_json("last-report.json", {})["findings"]

    # Filtered report renders its filter in the header and in JSON.
    rendered = render.text_report(sub_report, render.Style(False), width=96)
    assert "disk work-data" in rendered
    payload = json.loads(render.json_report(sub_report))
    assert payload["disk_filter"] == ["work-data"]


def test_unknown_or_empty_disk_cli_exits_3(tmp_path):
    empty = deskcheck("--disk", ",", tmp_path=tmp_path)
    assert empty.returncode == 3 and "--disk needs" in empty.stderr
    bogus = deskcheck("--disk", "definitely-not-a-disk-xyz", "--no-scan", tmp_path=tmp_path)
    assert bogus.returncode == 3 and "unknown disk definitely-not-a-disk-xyz" in bogus.stderr
    bogus_json = deskcheck("--disk", "definitely-not-a-disk-xyz", "--no-scan", "--json", tmp_path=tmp_path)
    assert bogus_json.returncode == 3
    assert json.loads(bogus_json.stdout)["exit_code"] == 3


# Per-disk Folders grouping and partial scan merge ---------------------------------------------------------

def test_folders_group_per_disk_with_independent_bars_and_respect_disk_filter(machine):
    machine.mounts(mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    home = str(machine.home)
    survey_data = {
        "version": 1,
        "started": machine.clock[0] - 60,
        "finished": machine.clock[0] - 30,
        "status": "complete",
        "roots": [home, "/data"],
        "dirs": {
            home: 250 * 1024 * 1024,
            f"{home}/work": 200 * 1024 * 1024,
            f"{home}/notes": 20 * 1024 * 1024,
            "/data": 60 * 1024 * 1024,
            "/data/runs": 40 * 1024 * 1024,
            "/data/raw": 10 * 1024 * 1024,
        },
        "bigfiles": [
            {"path": f"{home}/old.tar", "size": 2 * GIB, "mtime": machine.clock[0] - 200 * 86400},
            {"path": "/data/big.h5", "size": 5 * GIB, "mtime": machine.clock[0] - 200 * 86400},
        ],
    }
    state = machine.state()
    state.write_json(scan.SCAN, survey_data)

    # Full view groups largest folders per disk, scaling /data's largest bar to 100 % on its disk.
    ctx = cli.build_context(machine.host(), machine.config(), state)
    sec = space.folders(ctx)
    assert set(sec.data["by_disk"]) == {"/", "/data"}
    data_rows = [r for r in sec.rows if r.group == "largest:/data"]
    assert len(data_rows) == 2
    assert data_rows[0].meter[0] == 100.0
    rendered = render.text_report(
        Report(version="t", generated=ctx.now, machine={"model": "m"}, sections=[sec], home=home),
        render.Style(False), width=96,
    )
    assert "Largest folders  (/)" in rendered
    assert "Largest folders  (/data · work-data)" in rendered

    # Filtered view on work-data shows only /data folders and /data big files.
    ctx_data = cli.build_context(machine.host(), machine.config(), state, disk_filter=["work-data"])
    sec_data = space.folders(ctx_data)
    assert [e["path"] for e in sec_data.data["largest"]] == ["/data/runs", "/data/raw"]
    assert [f["path"] for f in sec_data.data["old_files"]] == ["/data/big.h5"]


def test_merge_survey_preserves_other_disks_when_scanning_one_disk():
    existing = {
        "version": 1, "started": 100, "finished": 110, "status": "complete",
        "roots": ["/home/u", "/data"],
        "dirs": {"/home/u/work": 1000, "/data/old": 2000},
        "bigfiles": [{"path": "/home/u/a.iso", "size": 2 * GIB}, {"path": "/data/old.iso", "size": 3 * GIB}],
        "savings": {"pip-cache": {"bytes": 500, "complete": True}, "trash:data": {"bytes": 900, "complete": True}},
        "folder_sizes": {"/home/u/Dropbox": 123},
        "conflicts": {"Dropbox": {"count": 0, "examples": []}},
    }
    fresh = {
        "version": 1, "started": 200, "finished": 210, "status": "complete",
        "roots": ["/data"],
        "dirs": {"/data/new": 4000},
        "bigfiles": [{"path": "/data/new.iso", "size": 4 * GIB}],
        "savings": {"trash:data": {"bytes": 100, "complete": True}},
        "folder_sizes": {},
        "conflicts": {},
    }
    merged = scan._merge_survey(existing, fresh)
    assert merged["roots"] == ["/home/u", "/data"]
    assert merged["dirs"] == {"/home/u/work": 1000, "/data/new": 4000}
    assert {f["path"] for f in merged["bigfiles"]} == {"/home/u/a.iso", "/data/new.iso"}
    assert merged["savings"] == {
        "pip-cache": {"bytes": 500, "complete": True},
        "trash:data": {"bytes": 100, "complete": True},
    }


def test_default_roots_respects_disk_scan_policy_and_ignore(machine):
    machine.mounts(
        mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"),
        mount_line(3, "259:4", "/archive", "ext4", "/dev/nvme2n1p1"),
        mount_line(4, "8:1", "/media/user/usb", "ext4", "/dev/sda1"),
    )
    _add_label(machine, "nvme1n1p1", "work-data")
    _add_label(machine, "sda1", "fast-usb")
    cfg = machine.config(
        '[[disk]]\nmount = "/archive"\nscan = "never"\n'
        '[[disk]]\nlabel = "fast-usb"\nscan = "always"\n'
    )
    table = mounts.MountTable.read(machine.host())
    roots = scan.default_roots(machine.host(), table, cfg)
    assert str(machine.home) in roots
    assert "/data" in roots
    assert "/archive" not in roots
    assert "/media/user/usb" in roots


# Per-disk Trash discovery, safety and clean-up ------------------------------------------------------------

def test_per_disk_trash_is_discovered_measured_and_cleaned_safely(machine, tmp_path):
    data_disk = tmp_path / "data"
    data_disk.mkdir()
    uid = os.getuid()
    trash_dir = data_disk / f".Trash-{uid}"
    (trash_dir / "files").mkdir(parents=True)
    (trash_dir / "info").mkdir(parents=True)
    payload = trash_dir / "files" / "junk.bin"
    payload.write_bytes(b"x" * 200_000)
    (trash_dir / "info" / "junk.bin.trashinfo").write_text("[Trash Info]\nPath=junk.bin\n")

    # Separate fake mount table pointing at tmp_path/data so MountTable.locate separates it from home.
    machine.mounts(mount_line(2, "259:3", str(data_disk), "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    host = machine.host()
    table = mounts.MountTable.read(host)

    items = {i.id: i for i in savings.safe_items(host, table.touchable, mounts=table)}
    trash_item = next(i for ident, i in items.items() if ident.startswith("trash:"))
    assert "work-data" in trash_item.title
    savings.measure([trash_item], budget=5)
    assert trash_item.size >= 200_000 and trash_item.complete

    # path_allowed allows only the current user's .Trash-<uid>/(files|info|expunged) on a known mount.
    assert savings.path_allowed(str(trash_dir / "files"), str(machine.home), uid=uid, trash_mounts=[str(data_disk)])
    assert not savings.path_allowed(str(trash_dir / "files"), str(machine.home), uid=uid)
    assert not savings.path_allowed(str(data_disk / f".Trash-{uid + 1}" / "files"), str(machine.home),
                                    uid=uid, trash_mounts=[str(data_disk)])
    assert not savings.path_allowed(str(data_disk / "precious"), str(machine.home),
                                    uid=uid, trash_mounts=[str(data_disk)])

    # Non-sticky shared .Trash/<uid> is refused per FreeDesktop Trash specification.
    non_sticky = data_disk / ".Trash" / str(uid) / "files"
    non_sticky.mkdir(parents=True)
    os.chmod(data_disk / ".Trash", 0o755)
    assert not savings.path_allowed(str(non_sticky), str(machine.home), uid=uid, trash_mounts=[str(data_disk)])
    os.chmod(data_disk / ".Trash", 0o755 | stat.S_ISVTX)
    assert savings.path_allowed(str(non_sticky), str(machine.home), uid=uid, trash_mounts=[str(data_disk)])

    # Cleaning empties files and info while leaving the .Trash-<uid> structure intact.
    assert savings.do(trash_item, str(machine.home), interactive=False, uid=uid, trash_mounts=[str(data_disk)])
    assert not payload.exists() and (trash_dir / "files").is_dir()


def test_per_disk_trash_refuses_symlinks(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    data_disk = tmp_path / "data"
    data_disk.mkdir()
    precious = data_disk / "precious"
    precious.mkdir()
    (precious / "paper.tex").write_text("keep")
    uid = os.getuid()
    trash_dir = data_disk / f".Trash-{uid}"
    trash_dir.mkdir()
    (trash_dir / "files").symlink_to(precious)
    assert not savings.safe_remove(str(trash_dir / "files"), str(home), contents_only=True,
                                   uid=uid, trash_mounts=[str(data_disk)])
    assert (precious / "paper.tex").exists()


def test_doctor_shows_labels_survey_roots_and_unmounted_fstab(machine, monkeypatch):
    import io
    import sys

    machine.mounts(mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    machine.write("etc/fstab", "LABEL=offline-bak /mnt/bak ext4 defaults,nofail 0 2\n")
    state = machine.state()
    state.write_json(scan.SCAN, {"version": 1, "finished": machine.clock[0], "status": "complete",
                                 "roots": [str(machine.home), "/data"], "dirs": {}})
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    assert doctor.run(machine.host(), machine.config(), state, render.Style(False, unicode=False), width=96) == 0
    out = buf.getvalue()
    assert "(ext4, work-data)" in out
    assert "unmounted" in out and "/mnt/bak" in out and "offline-bak" in out
    assert "~, /data" in out


def test_sysfs_fallback_finds_unmounted_partitions_and_skips_swap(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: None)  # no busctl / UDisks2
    _add_uuid(machine, "sdb1", "22222222-3333-4444-5555-666666666666")
    _add_label(machine, "sdb1", "spare-ssd")
    machine.write("sys/class/block/sdb1/size", str(500 * GIB // 512) + "\n")
    _add_uuid(machine, "sdb2", "33333333-4444-5555-6666-777777777777")
    machine.write("sys/class/block/sdb2/size", str(16 * GIB // 512) + "\n")
    machine.write("proc/swaps", "Filename Type Size Used Priority\n/dev/sdb2 partition 16777216 0 -2\n")

    sec = disks.check(_ctx(machine, all_disks=True))
    assert sec.findings == []
    assert [u["device"] for u in sec.data["unmounted"]] == ["/dev/sdb1"]
    assert sec.data["unmounted"][0]["label"] == "spare-ssd"
    assert sec.data["unmounted"][0]["size"] == 500 * GIB


def test_noauto_fstab_never_warns_and_explicit_disk_overrides_ignore(machine):
    machine.mounts(mount_line(2, "259:3", "/data", "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    _add_label(machine, "sdb1", "manual-bak")
    machine.write("etc/fstab", "LABEL=manual-bak /mnt/manual ext4 defaults,noauto 0 0\n")
    settings = '[disks]\nignore = ["/data"]\n'
    prober = StubProber({"/": vfs(900, 500), "/data": vfs(1800, 1500)})

    # Default run ignores /data (via [disks] ignore) and does not warn about noauto /mnt/manual.
    sec_default = disks.check(_ctx(machine, settings, prober=prober))
    assert sec_default.findings == []
    assert [i["mount"] for i in sec_default.data["filesystems"]] == ["/"]
    assert sec_default.data["unmounted"] == []

    # --all-disks shows noauto /mnt/manual as plain info without any finding.
    sec_all = disks.check(_ctx(machine, settings, prober=prober, all_disks=True))
    assert sec_all.findings == []
    assert [u["mount"] for u in sec_all.data["unmounted"]] == ["/mnt/manual"]

    # Explicit --disk work-data overrides [disks] ignore.
    sec_explicit = disks.check(_ctx(machine, settings, prober=prober, disk_filter=["work-data"]))
    assert [i["mount"] for i in sec_explicit.data["filesystems"]] == ["/data"]


def test_free_list_with_disk_filter_shows_only_items_on_that_disk(machine, tmp_path, capsys):
    data_disk = tmp_path / "data"
    data_disk.mkdir()
    uid = os.getuid()
    data_trash = data_disk / f".Trash-{uid}" / "files"
    data_trash.mkdir(parents=True)
    (data_trash / "old.bin").write_bytes(b"z" * 200_000)
    (machine.home / ".cache" / "pip").mkdir(parents=True)
    (machine.home / ".cache" / "pip" / "pkg.whl").write_bytes(b"p" * 200_000)

    machine.mounts(mount_line(2, "259:3", str(data_disk), "ext4", "/dev/nvme1n1p1"))
    _add_label(machine, "nvme1n1p1", "work-data")
    cfg = machine.config("[space]\nmin_mib = 0.01\n")
    code = savings.act(machine.host(), cfg, machine.state(), render.Style(False),
                       clean=False, free="list", dry_run=False, disk_filter=["work-data"])
    assert code == 0
    out = capsys.readouterr().out
    assert "work-data" in out and "pip-cache" not in out

