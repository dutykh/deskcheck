# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""Themes, terminal capabilities, pure-ASCII fallback, width bounds and check/render edge fixes."""

import io
import sys

import pytest
from conftest import mount_line, ok
from test_checks import StubProber, context, vfs
from test_space_alerts import deskcheck

from deskcheck import cli, doctor, fmt, help_screen, render, savings, theme
from deskcheck.checks import cloud, disks, system
from deskcheck.model import Finding, Level, Report, Row, Section, SummaryLine, apply_acks


class _Pipe:
    def isatty(self):
        return False


class _Terminal:
    def isatty(self):
        return True


def _sample_report() -> Report:
    disks_sec = Section(
        "disks", "Disks",
        rows=[
            Row(Level.OK, "/", "ext4 623 GiB of 915 GiB",
                more=["shrinking 1.24 GiB a day over the last 7 days"],
                key="disks.usage:/", meter=(72.0, Level.OK),
                extra={"fstype": "ext4", "used": 623 * 2**30, "size": 915 * 2**30,
                       "avail": 245 * 2**30, "pct": 72.0, "readonly": False, "inodes_text": ""}),
            Row(Level.OK, "/very/long/mount/point/on/an/external/usb/enclosure (removable)",
                "ext4 10 GiB of 100 GiB", key="disks.usage:/very/long", meter=(10.0, Level.OK),
                extra={"fstype": "ext4", "used": 10 * 2**30, "size": 100 * 2**30,
                       "avail": 90 * 2**30, "pct": 10.0, "readonly": False, "inodes_text": ""}),
        ],
        summary=[
            SummaryLine("Disk space", ("disks.usage",), "/ 72 % (notice 80, warning 90, critical 95 %)"),
            SummaryLine("Inodes", ("disks.inodes",), "n/a", state="n/a"),
        ],
        brief=[
            Row(Level.OK, "/", "623 GiB of 915 GiB, 245 GiB free; shrinking", key="disks.usage:/",
                meter=(72.0, Level.OK)),
        ],
    )
    fw_sec = Section(
        "firmware", "Firmware",
        rows=[Row(Level.OK, "BIOS", "version 2604 (AMI), dated 22 Nov 2026", key="firmware.bios-age")],
        brief=[Row(Level.WARNING, "System Firmware", "update 1.22 waiting", key="firmware.update:sys")],
        findings=[Finding("firmware.update:sys", Level.WARNING, "A firmware update waits.",
                          hint="Install when convenient.", command="fwupdmgr update")],
        summary=[SummaryLine("Firmware", ("firmware.",), "1 firmware update waiting")],
    )
    clouds_sec = Section(
        "clouds", "Cloud services",
        rows=[
            Row(Level.OK, "pCloud", "running",
                keys=("cloud.quota:pCloud",),
                extra={"parts": ["running since 09:00", "drive ~/pCloudDrive answers",
                                 "plan 58 % (1.16 TiB of 2 TiB)", "its log shows no problem"],
                       "plan_meter": (58.0, Level.OK, "plan 1.16 TiB of 2 TiB")}),
            Row(Level.NOTICE, "search indexer", "reads ~/pCloudDrive (2,096 watches on it)",
                key="indexer.cloud:~/pCloudDrive"),
            Row(Level.WARNING, "file watches", "watch instances 120 of 128",
                keys=("watches.instances", "watches.watches"),
                extra={"watch_meters": [
                    ("watch instances", 93.8, Level.WARNING, "120 of 128", "watches.instances"),
                    ("file watches", 3.1, Level.OK, "16,024 of 524,288", "watches.watches"),
                ]}),
        ],
        findings=[
            Finding("indexer.cloud:~/pCloudDrive", Level.NOTICE,
                    "The desktop search indexer reads ~/pCloudDrive.",
                    acknowledged=True, reason="left as it is on purpose"),
            Finding("watches.instances", Level.WARNING, "Your programs use 120 of 128 watch instances.",
                    acknowledged=True, reason="expected during large builds"),
        ],
        brief=[
            Row(Level.OK, "pCloud", "running (since 09:00), plan 58 % (1.16 TiB of 2 TiB)",
                keys=("cloud.quota:pCloud",), meter=(58.0, Level.OK)),
        ],
        summary=[
            SummaryLine("Cloud services", ("cloud.",), "pCloud running, plan 58 %"),
            SummaryLine("Search indexer", ("indexer.",), "reads a cloud drive"),
            SummaryLine("Disabled check", ("disabled.",),
                        "switched off in the settings with a long explanation that wraps across lines",
                        state="off"),
        ],
    )
    space_sec = Section(
        "space", "Space to free", meta="366 MiB safe · 1.77 GiB review",
        rows=[
            Row(None, "276 MiB", "conda packages no environment uses  (deskcheck --free conda-pkgs:miniconda3)",
                tag="safe", align_label="right", group="safe"),
            Row(None, "1.77 GiB", "Chrome's cache",
                more=["$ du -sh ~/.cache/google-chrome", "close the browser before clearing it"],
                tag="review", align_label="right", group="review"),
            Row(None, "306 GiB", "~/.cache/big-dataset: working copy",
                tag="kept", align_label="right", group="kept"),
        ],
        summary=[SummaryLine("Reclaimable", ("space.",), "366 MiB safe to free (notice from 5 GiB)")],
    )
    folders_sec = Section(
        "folders", "Folders", meta="survey of 14:25",
        rows=[
            Row(None, "186 GiB", "~/.cache/big-dataset/files  (kept: working copy)",
                tag="largest", align_label="right", group="largest", meter=(100.0, None), extra={"kept": True}),
            Row(None, "21.4 GiB", "~/work/results",
                tag="largest", align_label="right", group="largest", meter=(11.5, None), extra={"kept": False}),
            Row(None, "+3.17 GiB", "~/work/builds since 28 Nov 10:11",
                tag="grew", align_label="right", group="grew"),
            Row(None, "1.97 GiB", "~/scratch/export (new since 28 Nov 10:11)",
                tag="new", align_label="right", group="new"),
        ],
        summary=[SummaryLine("Folders", ("folders.",), "largest ~/.cache/big-dataset/files 186 GiB")],
    )
    return Report(
        version="1.3.0",
        generated=1_796_121_600.0,
        machine={"name": "workstation", "hostname": "desk", "model": "Example Workstation Board",
                 "chassis": "desktop", "os": "Ubuntu 26.04.1 LTS", "kernel": "7.0.0-44-generic", "uptime_s": 1400},
        sections=[disks_sec, fw_sec, clouds_sec, space_sec, folders_sec],
        config_file="/home/u/.config/deskcheck/config.toml",
        home="/home/u",
    )


# Capabilities, palettes and gauges -------------------------------------------------------------------------

def test_color_depth_and_background_lightness_detection():
    assert theme.detect_color_depth({"COLORTERM": "truecolor"}) == "truecolor"
    assert theme.detect_color_depth({"TERM_PROGRAM": "ghostty"}) == "truecolor"
    assert theme.detect_color_depth({"HERDR_APP_HOME": "/h/.config/herdr-app", "TERM": "xterm-256color"}) == "truecolor"
    assert theme.detect_color_depth({"TERM_PROGRAM": "Apple_Terminal"}) == "256"
    assert theme.detect_color_depth({"TERM": "xterm-256color"}) == "256"
    assert theme.detect_color_depth({"TERM": "tmux-256color"}) == "256"
    assert theme.detect_color_depth({"TERM": "vt100"}) == "16"

    assert theme.detect_bg_lightness({"COLORFGBG": "0;15"}) == "light"
    assert theme.detect_bg_lightness({"COLORFGBG": "15;0"}) == "dark"
    assert theme.detect_bg_lightness({"COLORFGBG": "15;8"}) == "dark"
    assert theme.detect_bg_lightness({}) == "dark"


def test_unicode_auto_follows_tty_and_utf8_locale():
    assert theme.use_unicode("auto", _Terminal(), {"LANG": "en_US.UTF-8"})
    assert not theme.use_unicode("auto", _Terminal(), {"LC_ALL": "C"})
    assert not theme.use_unicode("auto", _Pipe(), {"LANG": "en_US.UTF-8"})
    assert theme.use_unicode("always", _Pipe(), {"LC_ALL": "C"})
    assert not theme.use_unicode("never", _Terminal(), {"LANG": "en_US.UTF-8"})


def test_hairline_and_ascii_gauges_have_exact_width_and_show_small_nonzero_ticks():
    for pct in (0.0, 0.01, 0.1, 0.6, 50.0, 100.0, 140.0, float("nan")):
        for uni in (True, False):
            prefix, filled, empty, suffix = fmt.gauge(pct, width=16, unicode=uni)
            full = prefix + filled + empty + suffix
            assert fmt.display_width(full) == 16
            if uni:
                assert prefix == "" and suffix == ""
            else:
                assert full.isascii() and prefix == "[" and suffix == "]"
    assert fmt.gauge(0.1, width=16, unicode=True)[1] == "╸"
    assert fmt.gauge(0.1, width=16, unicode=False)[1] == "#"
    assert fmt.gauge(0.0, width=16, unicode=True)[1] == ""


def test_all_four_themes_and_ssh_256_fallback_emit_expected_codes():
    report = _sample_report()
    dark = render.text_report(report, render.Style(True, theme="dark", depth="truecolor", unicode=True), width=96)
    assert "\x1b[1;38;2;130;170;255mDisks\x1b[0m" in dark
    assert "\x1b[38;2;79;214;190mdu -sh ~/.cache/google-chrome\x1b[0m" in dark
    assert "\x1b[38;2;79;214;190m[conda-pkgs:miniconda3]\x1b[0m" in dark
    assert "\x1b[1;38;2;30;32;48;48;2;255;150;108m ▲ WARNING \x1b[0m" in dark

    light = render.text_report(report, render.Style(True, theme="light", depth="truecolor", unicode=True), width=96)
    assert "\x1b[1;38;2;29;78;137mDisks\x1b[0m" in light

    ssh = render.text_report(report, render.Style(True, theme="dark", depth="256", unicode=True), width=96)
    assert "\x1b[1;38;5;111mDisks\x1b[0m" in ssh and "\x1b[38;2;" not in ssh

    ansi = render.text_report(report, render.Style(True, theme="ansi", depth="truecolor", unicode=True), width=96)
    assert "\x1b[1;34mDisks\x1b[0m" in ansi and "\x1b[38;2;" not in ansi and "\x1b[38;5;" not in ansi

    univ = render.text_report(report, render.Style(True, theme="universal", depth="truecolor", unicode=True), width=96)
    assert "\x1b[1;38;2;74;127;212mDisks\x1b[0m" in univ


# Width bounds, pure ASCII and rendering bug fixes ----------------------------------------------------------

@pytest.mark.parametrize("width", [72, 96, 112])
def test_text_brief_and_problems_respect_width_and_pure_ascii_when_disabled(width):
    report = _sample_report()
    for unicode_on in (True, False):
        style = render.Style(False, unicode=unicode_on)
        for rendered in (
            render.text_report(report, style, width=width),
            render.brief_report(report, style, width=width),
            render.problems_report(report, style, width=width),
        ):
            assert "\x1b[" not in rendered
            if not unicode_on:
                assert rendered.isascii()
            for line in rendered.splitlines():
                if "$ " in line:
                    continue  # copy-pasteable shell commands intentionally stay unbroken
                assert fmt.display_width(line) <= width, f"overflow ({fmt.display_width(line)} > {width}): {line!r}"


def test_brief_preserves_earlier_parentheses_and_aligns_eight_char_category():
    report = _sample_report()
    out = render.brief_report(report, render.Style(False), width=96)
    assert "running (since 09:00), plan 1.16 TiB / 2 TiB" in out
    assert "Firmware" in out
    assert out.startswith("deskcheck")


def test_summary_dims_continuation_lines_of_inactive_checks_and_mutes_acked_watches():
    report = _sample_report()
    style = render.Style(True, theme="dark", depth="truecolor", unicode=True)
    out = render.text_report(report, style, width=72)
    lines = out.splitlines()
    # Find the wrapped continuation line of the "Disabled check" summary row.
    idx = next(i for i, line in enumerate(lines) if "Disabled check" in fmt.strip_ansi(line))
    assert "\x1b[38;2;99;109;166m" in lines[idx + 1]
    # Acknowledged watch instances meter uses known cyan (#86E1FC), not warning orange (#FF966C).
    watch_line = next(line for line in lines if "watch instances" in fmt.strip_ansi(line))
    assert "38;2;134;225;252" in watch_line and "38;2;255;150;108" not in watch_line


def test_doctor_wraps_long_state_path_and_shows_display_info(machine, tmp_path, monkeypatch):
    machine.mounts()
    long_state = machine.state()
    long_state.path = tmp_path / ("very_long_directory_segment_" * 4)
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    style = render.Style(False, unicode=False)
    assert doctor.run(machine.host(), machine.config(), long_state, style, width=72) == 0
    out = buf.getvalue()
    assert out.isascii()
    assert "display" in out and "colour off, ASCII" in out
    assert "              * writable" in out  # long state path pushes writable badge cleanly onto next line
    for line in out.splitlines():
        if str(tmp_path) in line:
            continue  # unbroken filesystem paths stay copy-pasteable
        assert fmt.display_width(line) <= 72, f"doctor overflow: {line!r}"


# Validation and check logic bug fixes ----------------------------------------------------------------------

def test_invalid_cli_options_exit_3_before_touching_state_or_measuring(tmp_path, machine, monkeypatch, capsys):
    state_dir = tmp_path / "should_not_exist"
    res = deskcheck("--width", "20", env={"XDG_STATE_HOME": str(state_dir)}, tmp_path=tmp_path)
    assert res.returncode == 3 and not state_dir.exists()
    assert deskcheck("--brief", "--problems", tmp_path=tmp_path).returncode == 3
    assert deskcheck("--clean", "--free", "all", tmp_path=tmp_path).returncode == 3
    assert deskcheck("--theme", "neon", tmp_path=tmp_path).returncode == 3
    assert deskcheck("--unicode", "maybe", tmp_path=tmp_path).returncode == 3

    # Empty --free and non-TTY --clean must fail before calling measure().
    monkeypatch.setattr(savings, "measure", lambda *a, **k: pytest.fail("measure() should not run"))
    monkeypatch.setattr(savings, "password_items", lambda *a, **k: pytest.fail("password_items() should not run"))
    code_free = savings.act(machine.host(), machine.config(), machine.state(), render.Style(False),
                            clean=False, free=" , ", dry_run=False)
    assert code_free == 3 and "--free needs" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", _Pipe())
    monkeypatch.setattr(sys, "stdout", _Pipe())
    code_clean = savings.act(machine.host(), machine.config(), machine.state(), render.Style(False),
                             clean=True, free=None, dry_run=False)
    assert code_clean == 3 and "needs a terminal" in capsys.readouterr().err


def test_services_na_when_systemctl_fails_and_exact_apt_check_line(machine):
    machine.mounts()
    machine.write("proc/meminfo", "")
    machine.write("usr/lib/update-notifier/apt-check", "")
    machine.runner.table[tuple(system.failed_argv(False))] = ok("", "no dbus", code=1)
    machine.runner.table[tuple(system.failed_argv(True))] = ok("", "no dbus", code=1)
    machine.runner.table[(str(machine.root / "usr/lib/update-notifier/apt-check"),)] = ok(
        "", "WARNING: something 99;88 happened\n5;2\n")
    section = system.check(context(machine))
    by_name = {s.name: s for s in section.summary}
    assert by_name["Services"].state == "n/a"
    assert by_name["Memory"].state == "n/a"
    assert section.data["updates"] == {"pending": 5, "security": 2}


def test_cloud_quota_rejects_nonfinite_and_negative_values(machine):
    machine.mounts()
    for payload in ('{"used": -5, "total": 100}', '{"used": 50, "total": 0}', '{"used": 1e400, "total": 100}'):
        machine.runner.table[("qcmd",)] = ok(payload)
        settings = '[[cloud]]\nname = "BadQuota"\nkind = "command"\nquota_command = ["qcmd"]\n'
        section = cloud.check(context(machine, settings, prober=StubProber({"/": vfs(900, 300)})))
        assert any(f.key == "cloud.quota:BadQuota" and f.level == Level.NOTICE for f in section.findings)


def test_zero_free_gib_floor_is_disabled_and_network_mount_carries_fstype_extra(machine):
    machine.mounts(mount_line(2, "0:90", "/mnt/nas", "nfs4", "nas:/export"))
    settings = (
        "[disks]\nnotice_pct = 99\nwarning_pct = 99.5\ncritical_pct = 100\n"
        "warning_free_gib = 0\ncritical_free_gib = 0\n"
    )
    prober = StubProber({"/": vfs(100, 0.2), "/mnt/nas": vfs(500, 200)})
    section = disks.check(context(machine, settings, prober=prober))
    # 99.8 % used crosses warning_pct (99.5), but NOT critical_free_gib because 0 disables the floor.
    usage = next(f for f in section.findings if f.key == "disks.usage:/")
    assert usage.level == Level.WARNING
    nas = next(r for r in section.rows if "/mnt/nas" in r.label)
    assert nas.extra.get("fstype") == "nfs4" and nas.extra.get("size") == 500 * 2**30
    report = Report(version="t", generated=0, machine={"model": "m"}, sections=[section])
    apply_acks(report.findings, [], now=0)
    rendered = render.text_report(report, render.Style(False), width=96)
    assert "/mnt/nas (network)" in rendered and "nfs4" in rendered


def test_help_screen_themes_ascii_and_width_bounds(tmp_path):
    parser = cli.build_parser()
    for unicode_on in (True, False):
        style = render.Style(True, theme="dark", depth="truecolor", unicode=unicode_on)
        for width in (56, 64, 72, 96, 112):
            text = help_screen.render_help(parser, style, width=width)
            for line in text.splitlines():
                assert fmt.display_width(line) <= width, (
                    f"help overflow (unicode={unicode_on}, w={width}): {fmt.strip_ansi(line)!r}"
                )
            if not unicode_on:
                assert fmt.strip_ansi(text).isascii()

    for width in (56, 64, 72, 96, 112):
        short_text = help_screen.render_short_help(parser, width=width)
        assert "\x1b[" not in short_text and short_text.isascii()
        for line in short_text.splitlines():
            assert fmt.display_width(line) <= width, f"short help overflow (w={width}): {line!r}"

    dark = deskcheck("--help", "--color", "always", "--unicode", "always", "--theme", "dark",
                     env={"COLORTERM": "truecolor", "LANG": "en_US.UTF-8"}, tmp_path=tmp_path)
    assert dark.returncode == 0
    assert "\x1b[1;38;2;130;170;255m" in dark.stdout  # Moon blue bold heading
    assert "\x1b[38;2;79;214;190m" in dark.stdout     # Moon teal flags & commands
    assert "╭" in dark.stdout and "● OK" in dark.stdout and "▲ WARNING" in dark.stdout and "■ CRITICAL" in dark.stdout
    assert "--scan-only" not in dark.stdout
    for group in parser._action_groups:
        for action in group._group_actions:
            if action.option_strings and action.help != cli.argparse.SUPPRESS:
                for opt in action.option_strings:
                    assert opt in fmt.strip_ansi(dark.stdout)

    light = deskcheck("--theme", "light", "--help", "--color", "always", "--unicode", "always",
                      env={"COLORTERM": "truecolor", "LANG": "en_US.UTF-8"}, tmp_path=tmp_path)
    assert light.returncode == 0
    assert "\x1b[1;38;2;29;78;137m" in light.stdout   # Tokyo Night Day deep blue heading
    assert "\x1b[38;2;0;102;122m" in light.stdout     # Tokyo Night Day deep teal flags

    # `-h` is always a compact plain-text ASCII summary, even when `--color always` is passed.
    short = deskcheck("-h", "--color", "always", "--unicode", "always", tmp_path=tmp_path)
    assert short.returncode == 0
    assert "\x1b[" not in short.stdout and short.stdout.isascii()
    assert "Usage: deskcheck [options]" in short.stdout
    assert "Run 'deskcheck --help'" in short.stdout
    assert "Exit Codes" not in short.stdout
    assert "--scan-only" not in short.stdout
    assert len(short.stdout.splitlines()) < len(dark.stdout.splitlines())
    for group in parser._action_groups:
        for action in group._group_actions:
            if action.option_strings and action.help != cli.argparse.SUPPRESS:
                for opt in action.option_strings:
                    assert opt in short.stdout

    # When both `-h` and `--help` are passed, `--help` wins.
    both = deskcheck("-h", "--help", "--color", "always", "--unicode", "always", "--theme", "dark",
                     env={"COLORTERM": "truecolor", "LANG": "en_US.UTF-8"}, tmp_path=tmp_path)
    assert both.returncode == 0 and "╭" in both.stdout and "Exit Codes" in both.stdout

    piped = deskcheck("--help", tmp_path=tmp_path)
    assert piped.returncode == 0
    assert "\x1b[" not in piped.stdout
    assert piped.stdout.isascii()
    assert "+---" in piped.stdout and "* OK" in piped.stdout
    assert "! WARNING" in piped.stdout and "X CRITICAL" in piped.stdout

    # Broken config or unknown flags alongside --help must still show help cleanly; `-- --help` must not.
    bad_cfg = tmp_path / "broken.toml"
    bad_cfg.write_text("[disks\nnot valid toml\n", encoding="utf-8")
    still_ok = deskcheck("--help", "--config", str(bad_cfg), "--unknown-flag", tmp_path=tmp_path)
    assert still_ok.returncode == 0 and "What to Print" in still_ok.stdout
    after_sep = deskcheck("--", "--help", tmp_path=tmp_path)
    assert after_sep.returncode == 3
