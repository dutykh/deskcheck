# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The mounts of the machine, read from the kernel's own list and sorted into classes.

The list is /proc/self/mountinfo, read as bytes so that any name survives. Each mount gets a
class that decides how deskcheck treats it:

``local``      a disk of the machine (ext4, btrfs, xfs, vfat, ...), measured and forecast;
``removable``  a disk on USB or a card reader, measured, never worse than a notice;
``memory``     /tmp on tmpfs, measured without a forecast;
``network``    NFS, SMB, sshfs and the like, asked whether they answer;
``cloud``      a cloud drive (pCloud, rclone, google-drive-ocamlfuse, ...), whose size is the
               plan of the account, reported among the cloud services;
``fuse``       another FUSE filesystem, asked whether it answers;
``appimage``   the read-only image of a running AppImage, ignored;
``pseudo``     everything else (proc, sysfs, cgroups, snaps, portals, ...), ignored.

The function :func:`locate` finds the mount holding a path from the text of the path alone,
with no system call, so that deskcheck never touches a path on a mount that may hang.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from deskcheck import fmt

PSEUDO_TYPES = {
    "proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "securityfs", "debugfs", "tracefs",
    "pstore", "bpf", "configfs", "fusectl", "mqueue", "hugetlbfs", "autofs", "binfmt_misc",
    "efivarfs", "nsfs", "rpc_pipefs", "nfsd", "selinuxfs", "overlay", "squashfs", "ramfs",
    "fuse.portal", "fuse.gvfsd-fuse", "fuse.snapfuse", "fuse.lxcfs", "iso9660", "udf", "erofs",
    "binder", "devfs", "zonefs", "functionfs", "tmpfs",
}
LOCAL_TYPES = {
    "ext2", "ext3", "ext4", "xfs", "btrfs", "bcachefs", "f2fs", "jfs", "reiserfs", "zfs", "vfat",
    "msdos", "exfat", "ntfs", "ntfs3", "fuseblk", "hfsplus", "apfs", "nilfs2", "jffs2", "ubifs",
}
NETWORK_TYPES = {
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "afs", "coda", "ncpfs", "lustre",
    "fuse.sshfs", "fuse.glusterfs", "fuse.davfs", "davfs", "fuse.curlftpfs", "fuse.s3fs", "gpfs",
}
CLOUD_TYPES = {
    "fuse.rclone": "rclone",
    "fuse.google-drive-ocamlfuse": "google-drive-ocamlfuse",
    "fuse.onedriver": "onedriver",
    "fuse.megafuse": "mega",
    "fuse.dbxfs": "dropbox",
    "fuse.goofys": "s3",
    "fuse.mount-s3": "s3",
}
CLOUD_SOURCES = {
    "pCloud.fs": "pcloud",
    "pcloudfs": "pcloud",
}

_ESCAPE = re.compile(rb"\\([0-7]{3})")
_HEX_ESCAPE = re.compile(rb"\\x([0-9a-fA-F]{2})")


def unescape(field_bytes: bytes) -> bytes:
    """Undo the octal escapes of mountinfo (\\040 space, \\011 tab, \\012 newline, \\134 \\)."""
    return _ESCAPE.sub(lambda m: bytes([int(m.group(1), 8)]), field_bytes)


def unescape_udev(name: str | bytes) -> str:
    """Undo the \\xHH escapes udev writes into /dev/disk/by-label and /dev/disk/by-partlabel."""
    raw = os.fsencode(name) if isinstance(name, str) else name
    decoded = _HEX_ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), raw)
    return decoded.decode("utf-8", "replace")


def device_uuids(host) -> dict[str, str]:
    """Filesystem UUID of each block device basename (e.g. ``nvme0n1p1`` -> UUID)."""
    folder = host.path("dev", "disk", "by-uuid")
    out: dict[str, str] = {}
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    for name in names:
        try:
            target = os.readlink(os.path.join(folder, name))
        except OSError:
            continue
        out[os.path.basename(target)] = name
    return out


def device_labels(host) -> dict[str, str]:
    """Filesystem label of each block device basename (e.g. ``nvme0n1p1`` -> ``work-data``)."""
    folder = host.path("dev", "disk", "by-label")
    out: dict[str, str] = {}
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    for name in names:
        try:
            target = os.readlink(os.path.join(folder, name))
        except OSError:
            continue
        out[os.path.basename(target)] = unescape_udev(name)
    return out


def _device_names(host, mount: Mount) -> list[str]:
    """Candidate block device basenames for a mount, from its source path and major:minor."""
    names: list[str] = []
    if mount.source.startswith("/dev/"):
        try:
            names.append(os.path.basename(os.path.realpath(host.path(mount.source))))
        except OSError:
            pass
        base = os.path.basename(mount.source)
        if base and base not in names:
            names.append(base)
    try:
        by_dev = os.path.basename(os.readlink(host.path("sys", "dev", "block", mount.device)))
        if by_dev and by_dev not in names:
            names.append(by_dev)
    except OSError:
        pass
    return names


def device_name(host, mount: Mount) -> str:
    """Resolved block device basename for a mount, or empty text when none applies."""
    names = _device_names(host, mount)
    return names[0] if names else ""


def norm_mount(path: str) -> str:
    """Normalise a mount point path for comparisons (``/data/`` -> ``/data``, ``/`` stays ``/``)."""
    text = path.strip()
    if not text:
        return ""
    if text == "/":
        return "/"
    return text.rstrip("/") or "/"


def display_label(display: str, fs_label: str, klass: str = "local") -> str:
    """Format a mount row label with its filesystem label and non-local class, avoiding duplicates."""
    clean_label = fs_label.strip()
    base = os.path.basename(display.rstrip("/"))
    if clean_label and base and clean_label.lower() == base.lower():
        clean_label = ""
    tags: list[str] = []
    if clean_label:
        tags.append(clean_label)
    if klass and klass != "local":
        tags.append(klass)
    return f"{display} ({', '.join(tags)})" if tags else display


def matches_disk_spec(spec: str, *, point: str = "", display: str = "", label: str = "",
                      device: str = "", pool: str = "") -> bool:
    """Whether a ``--disk`` selector matches a mounted or unmounted disk."""
    wanted = spec.strip()
    if not wanted:
        return False
    wanted_norm = norm_mount(wanted) if wanted.startswith(("/", "~")) else wanted
    if point and (wanted == point or wanted_norm == norm_mount(point)):
        return True
    if display and (wanted == display or wanted_norm == norm_mount(display)):
        return True
    if label and (wanted == label or wanted.lower() == label.lower()):
        return True
    if device:
        dev_base = os.path.basename(device)
        if wanted in (device, dev_base, f"/dev/{dev_base}"):
            return True
    return bool(pool and wanted in (pool, f"pool {pool}"))


@dataclass
class FstabEntry:
    spec: str
    point: str
    fstype: str
    options: list[str]
    noauto: bool = False
    nofail: bool = False
    automount: bool = False
    device: str = ""
    uuid: str = ""
    label: str = ""
    attached: bool = False


def _resolve_fstab_spec(host, spec: str, uuids: dict[str, str], labels: dict[str, str]) -> tuple[str, str, str, bool]:
    """Resolve an fstab device specifier without touching any mount point.

    Returns ``(device_path, uuid, label, attached)``.
    """
    uuid_by_dev = uuids
    dev_by_uuid = {u: d for d, u in uuids.items()}
    dev_by_uuid_lower = {u.lower(): d for d, u in uuids.items()}
    dev_by_label = {lbl: d for d, lbl in labels.items()}
    dev_by_label_lower = {lbl.lower(): d for d, lbl in labels.items()}

    if spec.startswith("UUID="):
        want = spec[5:].strip().strip('"')
        dev = dev_by_uuid.get(want) or dev_by_uuid_lower.get(want.lower())
        if dev:
            return f"/dev/{dev}", want, labels.get(dev, ""), True
        by_uuid = host.path("dev", "disk", "by-uuid", want)
        if os.path.exists(by_uuid):
            try:
                dev = os.path.basename(os.path.realpath(by_uuid))
            except OSError:
                dev = ""
            return (f"/dev/{dev}" if dev else ""), want, labels.get(dev, ""), True
        return "", want, "", False

    if spec.startswith("LABEL="):
        want = spec[6:].strip().strip('"')
        dev = dev_by_label.get(want) or dev_by_label_lower.get(want.lower())
        if dev:
            return f"/dev/{dev}", uuid_by_dev.get(dev, ""), labels.get(dev, want), True
        return "", "", want, False

    if spec.startswith(("PARTUUID=", "PARTLABEL=")):
        kind, raw = spec.split("=", 1)
        want = raw.strip().strip('"')
        subdir = "by-partuuid" if kind == "PARTUUID" else "by-partlabel"
        folder = host.path("dev", "disk", subdir)
        try:
            for entry in sorted(os.listdir(folder)):
                decoded = unescape_udev(entry) if kind == "PARTLABEL" else entry
                if entry == want or decoded == want or entry.lower() == want.lower():
                    target = os.readlink(os.path.join(folder, entry))
                    dev = os.path.basename(target)
                    return f"/dev/{dev}", uuid_by_dev.get(dev, ""), labels.get(dev, ""), True
        except OSError:
            pass
        return "", "", "", False

    if spec.startswith("/dev/"):
        target_path = host.path(spec)
        if os.path.exists(target_path):
            try:
                dev = os.path.basename(os.path.realpath(target_path))
            except OSError:
                dev = os.path.basename(spec)
            return f"/dev/{dev}", uuid_by_dev.get(dev, ""), labels.get(dev, ""), True
        return spec, "", "", False

    return "", "", "", False


def read_fstab(host) -> list[FstabEntry]:
    """Local filesystem entries of /etc/fstab (skipping swap, pseudo and network filesystems)."""
    text = host.read_text("etc", "fstab", default="") or ""
    if not text.strip():
        return []
    uuids = device_uuids(host)
    labels = device_labels(host)
    entries: list[FstabEntry] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        spec = unescape(os.fsencode(parts[0])).decode("utf-8", "replace")
        point = norm_mount(unescape(os.fsencode(parts[1])).decode("utf-8", "replace"))
        fstype = parts[2]
        opts = [o.strip() for o in parts[3].split(",") if o.strip()]
        if not point or point in ("none", "swap") or fstype in ("swap", "ignore"):
            continue
        if fstype in PSEUDO_TYPES or fstype in NETWORK_TYPES or fstype in CLOUD_TYPES or fstype.startswith("fuse."):
            continue
        if fstype == "auto":
            if not spec.startswith(("/dev/", "UUID=", "LABEL=", "PARTUUID=", "PARTLABEL=")):
                continue
        elif fstype not in LOCAL_TYPES:
            continue
        if "bind" in opts or "rbind" in opts:
            continue
        device, uuid, label, attached = _resolve_fstab_spec(host, spec, uuids, labels)
        entries.append(FstabEntry(
            spec=spec,
            point=point,
            fstype=fstype,
            options=opts,
            noauto="noauto" in opts,
            nofail="nofail" in opts,
            automount=any(o == "x-systemd.automount" or o.startswith("x-systemd.automount") for o in opts),
            device=device,
            uuid=uuid,
            label=label,
            attached=attached,
        ))
    return entries


@dataclass
class Mount:
    mount_id: int
    parent_id: int
    major: int
    minor: int
    root: bytes
    point: bytes
    options: list[str]
    fstype: str
    source: str
    super_options: list[str]
    klass: str = "pseudo"
    provider: str = ""
    removable: bool = False
    label: str = ""
    points: list[bytes] = field(default_factory=list)

    @property
    def path(self) -> str:
        return os.fsdecode(self.point)

    @property
    def readonly(self) -> bool:
        return "ro" in self.options

    @property
    def device(self) -> str:
        return f"{self.major}:{self.minor}"

    @property
    def kernel_dev(self) -> int:
        """The device number as the kernel writes it in fdinfo (``sdev``): major << 20 | minor."""
        return (self.major << 20) | self.minor

    @property
    def may_hang(self) -> bool:
        """Whether a system call on a path of this mount could block for good."""
        return self.klass in ("network", "cloud", "fuse", "removable", "appimage") or (
            self.fstype.startswith("fuse") or self.fstype == "autofs"
        )

    @property
    def measured(self) -> bool:
        return self.klass in ("local", "removable", "memory")


def parse(data: bytes) -> list[Mount]:
    mounts: list[Mount] = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        parts = raw.split(b" ")
        try:
            sep = parts.index(b"-", 6)
            mount_id, parent_id = int(parts[0]), int(parts[1])
            major_text, minor_text = parts[2].split(b":")
            fstype = unescape(parts[sep + 1]).decode("utf-8", "replace")
            source = unescape(parts[sep + 2]).decode("utf-8", "surrogateescape") if len(parts) > sep + 2 else ""
            super_options = parts[sep + 3].decode("utf-8", "replace").split(",") if len(parts) > sep + 3 else []
            mounts.append(Mount(
                mount_id=mount_id,
                parent_id=parent_id,
                major=int(major_text),
                minor=int(minor_text),
                root=unescape(parts[3]),
                point=unescape(parts[4]),
                options=parts[5].decode("utf-8", "replace").split(","),
                fstype=fstype,
                source=source,
                super_options=super_options,
            ))
        except (ValueError, IndexError):
            continue
    return mounts


def _block_removable(host, name: str, depth: int = 0) -> bool:
    """Whether a block device (sda1, nvme0n1p2, dm-0) lies on a removable disk or a USB bus;
    a device mapper (LUKS, LVM) is followed to the devices below it."""
    if depth > 8 or not name:
        return False
    try:
        target = os.readlink(host.path("sys", "class", "block", name))
    except OSError:
        return False
    if "/usb" in target:
        return True
    parts = target.rstrip("/").split("/")
    # A partition's folder sits inside its disk's folder; the disk carries the flag.
    for disk in parts[-2:]:
        flag = host.read_text("sys", "block", disk, "removable", default="")
        if flag and flag.strip() == "1":
            return True
    try:
        slaves = os.listdir(host.path("sys", "class", "block", name, "slaves"))
    except OSError:
        slaves = []
    return any(_block_removable(host, slave, depth + 1) for slave in slaves)


def _is_removable(host, mount: Mount) -> bool:
    """A disk is removable when the kernel says so or when it hangs off a USB bus. The device
    is found from the source of the mount (btrfs gives a device number of its own) and, failing
    that, from the device number."""
    names = []
    if mount.source.startswith("/dev/"):
        try:
            names.append(os.path.basename(os.path.realpath(host.path(mount.source))))
        except OSError:
            pass
    try:
        names.append(os.path.basename(os.readlink(host.path("sys", "dev", "block", mount.device))))
    except OSError:
        pass
    return any(_block_removable(host, name) for name in names)


def classify(mount: Mount, home: str = "", host=None) -> None:
    fstype = mount.fstype
    point = mount.path
    if fstype == "tmpfs":
        mount.klass = "memory" if point in ("/tmp", "/var/tmp") else "pseudo"
        return
    if fstype.startswith("fuse.") and "appimage" in fstype.lower():
        mount.klass = "appimage"
        return
    if point.startswith("/tmp/.mount_") and fstype.startswith("fuse"):
        mount.klass = "appimage"
        return
    if fstype in PSEUDO_TYPES or point.startswith(("/proc/", "/sys/")):
        mount.klass = "pseudo"
        return
    if fstype in CLOUD_TYPES:
        mount.klass, mount.provider = "cloud", CLOUD_TYPES[fstype]
        return
    if mount.source in CLOUD_SOURCES and fstype.startswith("fuse"):
        mount.klass, mount.provider = "cloud", CLOUD_SOURCES[mount.source]
        return
    if fstype in NETWORK_TYPES or (fstype.startswith("fuse") and mount.source.startswith(("http://", "https://"))):
        mount.klass = "network"
        return
    if point.startswith(("/dev/", "/run/user/", "/run/snapd")) and fstype not in LOCAL_TYPES:
        mount.klass = "pseudo"
        return
    if fstype in LOCAL_TYPES:
        mount.klass = "local"
        on_usb = host is not None and _is_removable(host, mount)
        if on_usb or (point.startswith(("/media/", "/run/media/")) and fstype != "zfs"):
            mount.klass, mount.removable = "removable", True
        return
    if fstype.startswith("fuse"):
        mount.klass = "fuse"
        return
    mount.klass = "pseudo"


def dedupe(mounts: list[Mount]) -> list[Mount]:
    """One entry per filesystem: bind mounts and btrfs subvolumes of one device count once.

    The entry kept is the one with the shortest mount point (``/`` rather than ``/home`` on one
    btrfs filesystem), and it lists every mount point of the filesystem.
    """
    groups: dict[tuple, Mount] = {}
    order: list[tuple] = []
    for mount in mounts:
        if mount.source.startswith("/dev/") and mount.fstype not in ("zfs",):
            key: tuple = (mount.fstype, mount.source)
        else:
            key = (mount.fstype, mount.device, mount.source)
        if key not in groups:
            groups[key] = mount
            mount.points = [mount.point]
            order.append(key)
            continue
        kept = groups[key]
        kept.points.append(mount.point)
        if len(mount.point) < len(kept.point):
            mount.points = kept.points
            groups[key] = mount
    return [groups[key] for key in order]


def connection_started(host, mount: Mount) -> float | None:
    """The moment the kernel made the connection of a FUSE mount, or None when it cannot be told.

    The control filesystem of FUSE keeps one folder for each connection, /sys/fs/fuse/connections/N,
    where N is the device number of the mount, and the kernel stamps the folder when it makes the
    connection. The folder belongs to the kernel and not to the program behind the mount, so looking
    at it cannot hang. A mount that is not FUSE, and a machine without the control filesystem, give
    None.
    """
    if not mount.fstype.startswith("fuse"):
        return None
    try:
        return os.stat(host.path("sys", "fs", "fuse", "connections", str(mount.kernel_dev))).st_mtime
    except OSError:
        return None


@dataclass
class MountTable:
    mounts: list[Mount]
    home: str

    @classmethod
    def read(cls, host) -> MountTable:
        data = host.read_bytes("proc", "self", "mountinfo", default=b"") or b""
        mounts = parse(data)
        labels = device_labels(host)
        for mount in mounts:
            classify(mount, host.home, host)
            if mount.klass in ("local", "removable") and labels:
                for name in _device_names(host, mount):
                    if name in labels:
                        mount.label = labels[name]
                        break
        return cls(mounts=mounts, home=host.home)

    def mounted_devices(self, host) -> set[str]:
        """Block device basenames backing any currently visible mount."""
        out: set[str] = set()
        for mount in self.visible():
            if mount.klass in ("local", "removable"):
                out.update(_device_names(host, mount))
        return out

    def visible(self) -> list[Mount]:
        """The mounts a path can reach: of several mounts on one point, the last one."""
        last: dict[bytes, Mount] = {}
        for mount in self.mounts:
            last[mount.point] = mount
        return [m for m in self.mounts if last[m.point] is m]

    def of_class(self, *classes: str) -> list[Mount]:
        return [m for m in self.visible() if m.klass in classes]

    def locate(self, path: str | bytes) -> Mount | None:
        """The mount holding a path, found from its text alone (no system call)."""
        raw = os.fsencode(path) if isinstance(path, str) else path
        raw = os.path.normpath(raw) if raw else b"/"
        best: Mount | None = None
        for mount in self.visible():
            point = mount.point
            if point == b"/" or raw == point or raw.startswith(point.rstrip(b"/") + b"/"):
                if best is None or len(point) >= len(best.point):
                    best = mount
        return best

    def is_safe(self, path: str | bytes) -> bool:
        """Whether deskcheck may touch a path itself: it lies on a local disk, in memory, or
        on the mount of the home folder (if that one hung, nothing on the desktop would run)."""
        if not self.mounts:
            return False
        mount = self.locate(path)
        if mount is None:
            return True
        if mount.klass in ("local", "memory", "pseudo") and not mount.may_hang:
            return True
        home_mount = self.locate(self.home)
        return home_mount is not None and mount is home_mount

    def safe_resolve(self, path: str) -> tuple[str, bool]:
        """Resolve the symbolic links of a path one component at a time, never asking a mount
        that may hang. Returns the path reached and whether it is safe to touch."""
        path = os.path.abspath(fmt.expand_home(path, self.home))
        parts = [p for p in path.split("/") if p]
        resolved = "/"
        hops = 0
        while parts:
            candidate = os.path.join(resolved, parts.pop(0))
            if not self.is_safe(candidate):
                return os.path.join(candidate, *parts) if parts else candidate, False
            try:
                target = os.readlink(candidate)
            except OSError:
                resolved = candidate
                continue
            hops += 1
            if hops > 40:
                return candidate, False
            target = target if target.startswith("/") else os.path.join(os.path.dirname(candidate), target)
            target = os.path.normpath(target)
            parts = [p for p in target.split("/") if p] + parts
            resolved = "/"
        return resolved, self.is_safe(resolved)

    def touchable(self, path: str) -> str | None:
        """The path with its links resolved, when deskcheck may touch it itself; None when the
        path, or anything a listing of it would meet, lies on a mount that may hang."""
        resolved, safe = self.safe_resolve(path)
        if not safe or self.danger_points(resolved):
            return None
        return resolved

    def unsafe_points(self) -> list[str]:
        """The mount points where a system call may hang."""
        return [m.path for m in self.visible() if m.may_hang or m.klass in ("network", "cloud", "fuse")]

    def danger_points(self, under: str) -> list[bytes]:
        """Mount points below a folder that a walk must not enter (anything but local disks)."""
        base = os.fsencode(os.path.abspath(under)).rstrip(b"/") + b"/"
        out = []
        for mount in self.visible():
            if mount.point.startswith(base) and (mount.klass != "local" or mount.may_hang):
                out.append(mount.point)
        return out
