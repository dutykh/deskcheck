# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The formatting rules, the verdicts with their acknowledgements, and the exit codes."""

import time

from deskcheck import fmt
from deskcheck.model import Ack, Finding, Level, Report, Section, apply_acks, exit_code_for


def test_sizes_are_written_in_binary_units_with_three_digits():
    assert fmt.size(0) == "0 B"
    assert fmt.size(1023) == "1023 B"
    assert fmt.size(1024) == "1 KiB"
    assert fmt.size(629 * 2**30) == "629 GiB"
    assert fmt.size(5.6 * 2**30) == "5.6 GiB"
    assert fmt.size(12.34 * 2**40) == "12.3 TiB"
    assert fmt.size(-3 * 2**20) == "-3 MiB"
    assert fmt.size(1023.9 * 2**30) == "1 TiB"
    assert fmt.size(float("nan")) == "?"
    assert fmt.size(float("inf")) == "?"


def test_percentages_keep_one_decimal_only_below_ten():
    assert fmt.pct(73.4) == "73 %"
    assert fmt.pct(0.44) == "0.4 %"
    assert fmt.pct(0) == "0 %"
    assert fmt.pct(float("nan")) == "?"


def test_bars_wrapping_and_home_expansion():
    filled, track = fmt.bar(50.0, width=10)
    assert len(filled) + len(track) == 10 and filled == "█████" and track == "░░░░░"
    filled0, track0 = fmt.bar(0.0, width=8)
    assert filled0 == "" and track0 == "░░░░░░░░"
    assert fmt.expand_home("~/docs", "/tmp/fakehome") == "/tmp/fakehome/docs"
    assert fmt.display_width("\x1b[1;32m✓ ok\x1b[0m") == 4
    assert fmt.wrap_lines("one two three four", 9) == ["one two", "three", "four"]


def test_asus_model_name_never_repeats_vendor(machine):
    machine.write("sys/class/dmi/id/sys_vendor", "ASUSTeK COMPUTER INC.\n")
    machine.write("sys/class/dmi/id/product_name", "ASUS ZenBook 14\n")
    from deskcheck import machine as mach
    assert mach.model(machine.host()) == "ASUS ZenBook 14"


def test_durations_and_forecasts_read_as_a_person_would_say_them():
    assert fmt.duration(45) == "45 s"
    assert fmt.duration(3 * 3600 + 42 * 60) == "3 h 42 min"
    assert fmt.duration(2 * 86400 + 4 * 3600) == "2 days 4 h"
    assert fmt.days_phrase(0.4) == "about 10 hours"
    assert fmt.days_phrase(5.2) == "about 5 days"
    assert fmt.days_phrase(210) == "about 7 months"
    assert fmt.days_phrase(1000) == "about 3 years"


def test_paths_show_the_home_folder_as_a_tilde_and_never_control_characters():
    assert fmt.home_path("/home/u/pCloudDrive", "/home/u") == "~/pCloudDrive"
    assert fmt.home_path("/home/user2/x", "/home/user") == "/home/user2/x"
    assert fmt.home_path(b"/mnt/caf\xe9", "/home/u") == "/mnt/caf�"
    assert fmt.safe("a\nb\tc") == "a?b?c"


def test_moments_are_written_relative_to_today():
    now = time.mktime((2026, 11, 28, 9, 12, 0, 0, 0, -1))
    assert fmt.when(now - 3600, now) == "08:12"
    assert fmt.when(now - 86400, now).startswith("yesterday")
    assert fmt.when(now - 3 * 86400, now) == "25 Nov 09:12"


def test_exit_codes_follow_the_worst_counted_level():
    assert exit_code_for(Level.OK) == 0
    assert exit_code_for(Level.NOTICE) == 0
    assert exit_code_for(Level.WARNING) == 1
    assert exit_code_for(Level.CRITICAL) == 2


def _report(*findings):
    section = Section("x", "X", findings=list(findings))
    return Report(version="t", generated=0, machine={}, sections=[section])


def test_an_acknowledged_finding_stays_visible_but_does_not_count():
    finding = Finding("indexer.cloud:~/pCloudDrive", Level.WARNING, "The indexer reads the cloud drive.")
    report = _report(finding)
    apply_acks(report.findings, [Ack("indexer.cloud:*", "left on purpose", Level.WARNING)], now=0)
    assert finding.acknowledged and finding.reason == "left on purpose"
    assert report.exit_code == 0
    assert report.findings == [finding]


def test_a_finding_worse_than_the_accepted_level_breaks_through():
    finding = Finding("disks.usage:/", Level.CRITICAL, "/ is 97 % full.")
    report = _report(finding)
    apply_acks(report.findings, [Ack("disks.usage:/", "known", Level.WARNING)], now=0)
    assert not finding.acknowledged
    assert report.exit_code == 2


def test_an_acknowledgement_ends_on_its_date():
    finding = Finding("system.unit:foo.service", Level.WARNING, "foo failed.")
    apply_acks([finding], [Ack("system.unit:*", "known", Level.WARNING, until=100.0)], now=200.0)
    assert not finding.acknowledged


def test_keys_lose_their_control_characters():
    assert Finding("disks.usage:/mnt/a\nb", Level.OK, "").key == "disks.usage:/mnt/a_b"
