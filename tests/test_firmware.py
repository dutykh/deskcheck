# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The firmware: the age of the BIOS and the updates the firmware service knows of."""

import json
import time
from types import SimpleNamespace

import pytest
from conftest import ok
from test_checks import StubProber, context, vfs

from deskcheck.checks import firmware
from deskcheck.model import Level

DAY = 86400


@pytest.fixture
def board(machine, monkeypatch):
    machine.mounts()
    monkeypatch.setattr("deskcheck.host.Host.program", lambda self, name: f"/usr/bin/{name}")

    def write_bios(days_old: float, version: str = "2604", vendor: str = "American Megatrends Inc."):
        moment = time.localtime(machine.clock[0] - days_old * DAY)
        machine.write("sys/class/dmi/id/bios_date", time.strftime("%m/%d/%Y", moment) + "\n")
        machine.write("sys/class/dmi/id/bios_version", version + "\n")
        machine.write("sys/class/dmi/id/bios_vendor", vendor + "\n")

    def fwupd(devices=None, mtime_days_old: float = 0.5, raw: str | None = None):
        body = raw if raw is not None else json.dumps({"Devices": devices or []})
        machine.runner.table[tuple(firmware.GET_UPDATES)] = ok(body)
        remotes = {"Remotes": [{"Id": "lvfs", "Enabled": True, "Kind": "download",
                                "Mtime": int(machine.clock[0] - mtime_days_old * DAY)},
                               {"Id": "lvfs-testing", "Enabled": False, "Kind": "download", "Mtime": 0}]}
        machine.runner.table[tuple(firmware.GET_REMOTES)] = ok(json.dumps(remotes))

    def run(settings: str = ""):
        return firmware.check(context(machine, settings, prober=StubProber({"/": vfs(900, 300)})))

    return SimpleNamespace(write_bios=write_bios, fwupd=fwupd, run=run)


def test_a_recent_bios_and_no_update_waiting_give_nothing_to_report(board):
    board.write_bios(6)
    board.fwupd()
    section = board.run()
    assert section.findings == []
    texts = {row.label: row.text for row in section.rows}
    assert texts["BIOS"].startswith("version 2604 (American Megatrends Inc.), dated ")
    assert texts["fwupd"].startswith("no firmware update waiting (list of 12 h ago")


def test_a_bios_older_than_a_year_gives_a_notice_unless_switched_off(board):
    board.write_bios(500)
    board.fwupd()
    [finding] = board.run().findings
    assert finding.key == "firmware.bios-age" and finding.level == Level.NOTICE
    assert "its maker may offer a newer one" in finding.message
    assert board.run("[firmware]\nbios_notice_days = 0\n").findings == []


def test_an_update_marked_high_or_mending_a_security_fault_warns_and_others_are_notices(board):
    board.write_bios(6)
    board.fwupd([
        {"Name": "System Firmware", "Vendor": "LENOVO", "Version": "1.20",
         "Releases": [{"Version": "1.22", "Urgency": "high"}]},
        {"Name": "SSD 9100 PRO 1TB", "Vendor": "Samsung", "Version": "0B2QNXH7",
         "Releases": [{"Version": "0B2QNXH8", "Issues": ["CVE-2026-0001", "CVE-2026-0002"]}]},
        {"Name": "Touchpad", "Vendor": "Synaptics", "Version": "1.0",
         "Releases": [{"Version": "1.1", "Urgency": "low"}]},
        {"Name": "Webcam", "Vendor": "Acme", "Version": "3", "Releases": []},
    ])
    found = {f.key: f for f in board.run().findings}
    lenovo = found["firmware.update:lenovo-system-firmware"]
    assert lenovo.level == Level.WARNING and "from version 1.20 to 1.22, marked high by its maker" in lenovo.message
    samsung = found["firmware.update:samsung-ssd-9100-pro-1tb"]
    assert samsung.level == Level.WARNING and "mends 2 security faults" in samsung.message
    assert found["firmware.update:synaptics-touchpad"].level == Level.NOTICE
    assert not any("webcam" in key for key in found)
    assert all(f.command == "fwupdmgr update" for f in found.values())


def test_an_old_list_of_updates_is_a_notice_and_a_service_that_does_not_answer_is_said(board):
    board.write_bios(6)
    board.fwupd(mtime_days_old=45)
    [finding] = board.run().findings
    assert finding.key == "firmware.metadata" and finding.command == "fwupdmgr refresh"
    board.fwupd(raw="Failed to connect to daemon")
    section = board.run()
    assert section.findings == [] and "did not answer" in next(r.text for r in section.rows if r.label == "fwupd")


def test_the_service_is_not_asked_when_the_settings_say_so(board, machine):
    board.write_bios(6)
    board.fwupd()
    board.run("[firmware]\nfwupd = false\n")
    assert not any(call[:1] == ["fwupdmgr"] for call in machine.runner.calls)


def test_a_remote_never_refreshed_says_so_instead_of_counting_from_1970(board, machine):
    board.write_bios(6)
    machine.runner.table[tuple(firmware.GET_UPDATES)] = ok(json.dumps({"Devices": []}))
    remotes = {"Remotes": [{"Id": "lvfs", "Enabled": True, "Kind": "download", "Mtime": 0}]}
    machine.runner.table[tuple(firmware.GET_REMOTES)] = ok(json.dumps(remotes))
    section = board.run()
    [finding] = section.findings
    assert finding.key == "firmware.metadata" and "never been refreshed" in finding.message
    assert "list never refreshed" in next(r.text for r in section.rows if r.label == "fwupd")
