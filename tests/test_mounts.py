# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The mount list: escapes, classes, one entry per filesystem, and paths located without a touch."""

import os
import time

import pytest
from conftest import DATA, mount_line

from deskcheck import mounts
from deskcheck.host import Host
from deskcheck.mounts import MountTable


def _table(home="/home/user"):
    found = mounts.parse((DATA / "mountinfo.txt").read_bytes())
    for mount in found:
        mounts.classify(mount, home)
    return MountTable(mounts=found, home=home)


def _by_point(table):
    return {m.point: m for m in table.mounts}


def test_octal_escapes_give_back_spaces_tabs_newlines_and_backslashes():
    points = set(_by_point(_table()))
    assert b"/media/user/My Disk" in points
    assert b"/mnt/odd\tname\\x" in points
    assert b"/mnt/new\nline" in points
    assert b"/mnt/caf\xe9" in points


def test_every_mount_gets_the_class_that_decides_how_it_is_treated():
    by = _by_point(_table())
    assert by[b"/"].klass == "local"
    assert by[b"/boot/efi"].klass == "local"
    assert by[b"/tmp"].klass == "memory"
    assert by[b"/run/snapd/ns"].klass == "pseudo"
    assert by[b"/snap/firefox/9228"].klass == "pseudo"
    assert by[b"/run/user/1000/doc"].klass == "pseudo"
    assert by[b"/run/user/1000/gvfs"].klass == "pseudo"
    assert by[b"/tmp/.mount_pCloudgBNdFK"].klass == "appimage"
    assert (by[b"/home/user/pCloudDrive"].klass, by[b"/home/user/pCloudDrive"].provider) == ("cloud", "pcloud")
    assert (by[b"/home/user/koofr"].klass, by[b"/home/user/koofr"].provider) == ("cloud", "rclone")
    assert by[b"/mnt/nas"].klass == "network"
    assert by[b"/home/user/remote"].klass == "network"
    assert by[b"/media/user/My Disk"].klass == "removable"
    assert by[b"/tank"].klass == "local"
    assert by[b"/mnt/thing"].klass == "fuse"


def test_a_local_disk_served_through_fuse_may_hang_and_is_never_touched_directly():
    by = _by_point(_table())
    assert by[b"/mnt/ntfs"].klass == "local" and by[b"/mnt/ntfs"].may_hang
    assert not by[b"/"].may_hang
    autofs = next(m for m in _table().mounts if m.fstype == "autofs")
    assert autofs.may_hang  # touching an automount point may mount a share


def test_btrfs_subvolumes_of_one_device_count_once_under_the_shortest_point():
    table = _table()
    local = mounts.dedupe(table.of_class("local"))
    btrfs = [m for m in local if m.fstype == "btrfs"]
    assert len(btrfs) == 1
    assert btrfs[0].point == b"/data"  # the later, shorter point replaces the first one
    assert set(btrfs[0].points) == {b"/home/btr", b"/data"}


def test_paths_are_located_from_their_text_and_cloud_paths_are_unsafe():
    table = _table()
    assert table.locate("/home/user/pCloudDrive/Books/a.pdf").point == b"/home/user/pCloudDrive"
    assert table.locate("/home/user/pCloudDriveX").point == b"/"
    assert table.locate("/home/user/.cache").point == b"/"
    assert not table.is_safe("/home/user/pCloudDrive/Books")
    assert not table.is_safe("/mnt/nas/share")
    assert table.is_safe("/home/user/.cache/uv")
    assert table.is_safe("/proc/meminfo")


def test_the_mount_hidden_under_another_on_the_same_point_is_not_used():
    data = (b"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
            b"2 1 0:40 / /data rw - ext4 /dev/sdb1 rw\n"
            b"3 1 0:41 / /data rw - fuse.sshfs h:/ rw\n")
    found = mounts.parse(data)
    for mount in found:
        mounts.classify(mount)
    table = MountTable(mounts=found, home="/home/u")
    assert table.locate("/data/x").klass == "network"


def test_a_link_into_a_cloud_drive_is_caught_without_entering_the_drive(tmp_path):
    home = tmp_path / "home"
    cloud = home / "Cloud"
    home.mkdir()
    (home / "Books").symlink_to(cloud / "Books")
    data = (f"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
            f"2 1 0:40 / {cloud} rw - fuse pCloud.fs rw\n").encode()
    found = mounts.parse(data)
    for mount in found:
        mounts.classify(mount, str(home))
    table = MountTable(mounts=found, home=str(home))
    resolved, safe = table.safe_resolve(str(home / "Books" / "x.pdf"))
    assert resolved == os.path.join(str(cloud), "Books", "x.pdf")
    assert safe is False
    plain, safe_plain = table.safe_resolve(str(home / "notes.txt"))
    assert plain == str(home / "notes.txt") and safe_plain


def test_the_folder_survey_knows_which_mount_points_below_home_it_must_not_enter():
    points = _table().danger_points("/home/user")
    assert b"/home/user/pCloudDrive" in points
    assert b"/home/user/remote" in points
    assert b"/home/user/koofr" in points


def _mount(line):
    found = mounts.parse(line.encode() + b"\n")
    mounts.classify(found[0], "/home/user")
    return found[0]


def _stamped(root, name, epoch):
    folder = root / "sys" / "fs" / "fuse" / "connections" / str(name)
    folder.mkdir(parents=True)
    os.utime(folder, (epoch, epoch))


def test_network_or_cloud_mounts_under_run_user_are_never_treated_as_safe_pseudo():
    data = (b"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
            b"2 1 0:42 / /run/user/1000/nas rw - nfs4 nas:/export rw\n"
            b"3 1 0:43 / /run/user/1000/cloud rw - fuse.rclone koofr: rw\n")
    found = mounts.parse(data)
    for mount in found:
        mounts.classify(mount, "/home/user")
    by = {m.point: m for m in found}
    assert by[b"/run/user/1000/nas"].klass == "network" and by[b"/run/user/1000/nas"].may_hang
    assert by[b"/run/user/1000/cloud"].klass == "cloud" and by[b"/run/user/1000/cloud"].may_hang


def test_the_making_of_a_fuse_connection_is_read_from_the_folder_the_kernel_keeps_for_it(tmp_path):
    host = Host(root=str(tmp_path))
    drive = _mount(mount_line(7, "0:121", "/home/user/pCloudDrive", "fuse", "pCloud.fs"))
    assert mounts.connection_started(host, drive) is None           # a machine without the control filesystem
    _stamped(tmp_path, 121, 1_795_000_000)
    assert mounts.connection_started(host, drive) == 1_795_000_000
    disk = _mount(mount_line(8, "259:2", "/", "ext4", "/dev/nvme0n1p2"))
    _stamped(tmp_path, (259 << 20) | 2, 1_795_000_100)
    assert mounts.connection_started(host, disk) is None            # a disk is no FUSE mount
    fuse_disk = _mount(mount_line(9, "8:17", "/media/user/disk", "fuseblk", "/dev/sdb1"))
    _stamped(tmp_path, (8 << 20) | 17, 1_795_000_200)
    assert mounts.connection_started(host, fuse_disk) == 1_795_000_200   # its folder carries the whole number


@pytest.mark.realmachine
def test_the_fuse_connections_of_this_machine_were_made_since_it_started():
    host = Host()
    for mount in MountTable.read(host).mounts:
        made = mounts.connection_started(host, mount)
        if made is not None:
            assert host.boot() - 5 <= made <= time.time() + 5
