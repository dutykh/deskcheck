# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Which machine this is.

Several machines may share one host name, so deskcheck knows a machine by a label of sixteen
hexadecimal digits drawn from its system identifier (/etc/machine-id) with a key of its own,
as systemd recommends for identifiers that applications use, so that the identifier itself
never leaves the machine. People see the maker and model from the firmware tables instead.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import platform

KEY = b"deskcheck machine label"
PLACEHOLDERS = {
    "", "system product name", "system version", "system manufacturer", "to be filled by o.e.m.",
    "default string", "not applicable", "none", "o.e.m.", "oem", "not specified", "type1productconfigid",
    "base board product name", "base board manufacturer", "invalid", "unknown", "x.x",
}
LAPTOPS = {8, 9, 10, 11, 14, 30, 31, 32}
DESKTOPS = {3, 4, 5, 6, 7, 13, 15, 16, 24, 35, 36}
SERVERS = {17, 23, 25, 28, 29}


def label(host) -> str | None:
    for place in (("etc", "machine-id"), ("var", "lib", "dbus", "machine-id")):
        text = (host.read_text(*place, default="") or "").strip()
        if text:
            return hmac.new(text.encode(), KEY, hashlib.sha256).hexdigest()[:16]
    return None


def short_hash(text: str, size: int = 4) -> str:
    """A short code standing for a serial number, so that keys never carry the number itself."""
    return hmac.new(text.encode(), KEY, hashlib.sha256).hexdigest()[:size]


def _dmi(host, name: str) -> str:
    value = (host.read_text("sys", "class", "dmi", "id", name, default="") or "").strip()
    return "" if value.lower() in PLACEHOLDERS else value


def chassis(host) -> str:
    try:
        code = int((host.read_text("sys", "class", "dmi", "id", "chassis_type", default="") or "0").strip())
    except ValueError:
        code = 0
    if code in LAPTOPS:
        return "laptop"
    if code in DESKTOPS:
        return "desktop"
    if code in SERVERS:
        return "server"
    batteries = host.path("sys", "class", "power_supply")
    try:
        for name in os.listdir(batteries):
            kind = (host.read_text("sys", "class", "power_supply", name, "type", default="") or "").strip()
            scope = (host.read_text("sys", "class", "power_supply", name, "scope", default="") or "").strip()
            if kind == "Battery" and scope != "Device":
                return "laptop"
    except OSError:
        pass
    return "computer"


def model(host) -> str:
    vendor = _dmi(host, "sys_vendor") or _dmi(host, "board_vendor")
    product = _dmi(host, "product_name") or _dmi(host, "board_name")
    version = _dmi(host, "product_version")
    if product and version and version.lower() not in product.lower() and len(version) < 24:
        if any(ch.isalpha() for ch in version) and " " in version:
            product = f"{product} {version}"
    short_vendor = vendor.split()[0] if vendor else ""
    if short_vendor.upper() in ("ASUSTEK",):
        short_vendor = "ASUS"
    if short_vendor and product and product.lower().startswith(short_vendor.lower()):
        return product
    return " ".join(part for part in (short_vendor, product) if part) or "unknown model"


def os_name(host) -> str:
    text = host.read_text("etc", "os-release", default="") or host.read_text("usr", "lib", "os-release", default="")
    fallback = ""
    for line in (text or "").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip("\"'")
        if line.startswith("NAME="):
            fallback = line.split("=", 1)[1].strip().strip("\"'")
    return fallback or platform.system()


def kernel_release(host) -> str:
    text = (host.read_text("proc", "sys", "kernel", "osrelease", default="") or "").strip()
    return text or os.uname().release


def uptime(host) -> float | None:
    text = host.read_text("proc", "uptime", default="") or ""
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


def describe(host, name: str = "") -> dict:
    return {
        "hostname": os.uname().nodename,
        "name": name or None,
        "label": label(host),
        "model": model(host),
        "chassis": chassis(host),
        "os": os_name(host),
        "kernel": kernel_release(host),
        "uptime_s": uptime(host),
    }
