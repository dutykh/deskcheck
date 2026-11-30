# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The cloud services: pCloud's log, Dropbox's socket, plans read by a command, the indexer."""

import os
import socket
import tempfile
import threading
import time

import pytest
from conftest import mount_line, ok
from test_checks import StubProber, add_process, context, vfs

from deskcheck import fmt
from deskcheck.checks import cloud, dropbox, indexer, pcloud
from deskcheck.model import Level, apply_acks

# pCloud ---------------------------------------------------------------------------------------------

def write_log(machine, lines, name="main.log"):
    folder = machine.home / ".config" / "pcloud" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("\n".join(lines) + "\n")


def stamp(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch)) + ".123"


def test_the_log_lines_of_pcloud_are_read_with_their_kinds_and_times(machine):
    now = machine.clock[0]
    write_log(machine, [f"[{stamp(now - 7200)}] [error] Failed to start filesystem, error code: -1",
                        f"[{stamp(now - 3600)}] [warn]  Status: Offline",
                        "    at Object.<anonymous> (main.js:1:1)",
                        f"[{stamp(now - 60)}] [error] No valid token found - showing login screen"])
    write_log(machine, [f"[{stamp(now - 90000)}] [error] Detected stale pCloudDrive mount, attempting cleanup..."],
              name="main.old.log")
    kinds = [kind for _t, kind, _text in pcloud.events(str(machine.home))]
    assert kinds == ["mount", "mount", "offline", "login"]


def test_pcloud_running_with_its_drive_reports_its_plan_and_reads_its_log_since_it_started(machine):
    drive = str(machine.home / "pCloudDrive")
    machine.mounts(mount_line(2, "0:80", drive, "fuse", "pCloud.fs"))
    machine.write("proc/stat", f"btime {int(machine.clock[0] - 10000)}\n")
    add_process(machine, 4242, "pcloud.bin", start=int(5000 * os.sysconf("SC_CLK_TCK")))
    started = machine.clock[0] - 5000
    write_log(machine, [f"[{stamp(started - 600)}] [error] No valid token found",
                        f"[{stamp(started + 100)}] [error] Failed to start filesystem, error code: -1",
                        f"[{stamp(machine.clock[0] - 300)}] [warn]  Status: Offline"])
    ctx = context(machine, prober=StubProber({"/": vfs(900, 300), drive: vfs(2048, 860)}))
    section = cloud.check(ctx)
    row = next(r for r in section.rows if r.label == "pCloud")
    assert "plan 58 % (1.16 TiB of 2 TiB)" in row.text
    keys = {f.key: f.level for f in section.findings}
    assert "cloud.login:pCloud" not in keys            # the login problem came before the client started
    assert keys["cloud.offline:pCloud"] == Level.NOTICE
    assert "cloud.mount:~/pCloudDrive" not in keys     # a failed start while the drive is up is noise


def test_pcloud_without_its_drive_warns_and_names_the_last_failed_start(machine):
    machine.mounts()
    add_process(machine, 4242, "pcloud.bin")
    write_log(machine, [f"[{stamp(machine.clock[0] - 120)}] [error] Failed to start filesystem, error code: -1"])
    section = cloud.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
    finding = next(f for f in section.findings if f.key == "cloud.mount:~/pCloudDrive")
    assert finding.level == Level.WARNING and "last attempt to start the drive failed" in finding.message


def test_a_drive_that_does_not_answer_is_critical(machine):
    drive = str(machine.home / "pCloudDrive")
    machine.mounts(mount_line(2, "0:80", drive, "fuse", "pCloud.fs"))
    add_process(machine, 4242, "pcloud.bin")
    section = cloud.check(context(machine, prober=StubProber({"/": vfs(900, 300)}, hung={drive})))
    finding = next(f for f in section.findings if f.key == "cloud.mount:~/pCloudDrive")
    assert finding.level == Level.CRITICAL


# A request for a login, met or not ----------------------------------------------------------------------

REQUEST = [(8, "Status: Bad Login Token"), (31, "Creating start screen window due to LOGIN_REQUIRED status")]


def pcloud_session(machine, lines, drive_made=None, minor=121):
    """A pCloud client that started 5000 s ago, with its drive mounted and its log written from pairs
    (seconds after the start, text). The control filesystem of FUSE keeps its folder for the drive,
    stamped ``drive_made`` seconds after the start, or none when that is None."""
    drive = str(machine.home / "pCloudDrive")
    machine.mounts(mount_line(2, f"0:{minor}", drive, "fuse", "pCloud.fs"))
    machine.write("proc/stat", f"btime {int(machine.clock[0] - 10000)}\n")
    add_process(machine, 4242, "pcloud.bin", start=int(5000 * os.sysconf("SC_CLK_TCK")))
    started = machine.clock[0] - 5000
    if drive_made is not None:
        folder = machine.root / "sys" / "fs" / "fuse" / "connections" / str(minor)
        folder.mkdir(parents=True)
        (folder / "abort").write_text("")
        os.utime(folder, (started + drive_made, started + drive_made))
    write_log(machine, [f"[{stamp(started + at)}] [error] {text}" for at, text in lines])
    ctx = context(machine, prober=StubProber({"/": vfs(900, 300), drive: vfs(2048, 860)}))
    return ctx, started


def pcloud_info(section):
    return next(c for c in section.data["clients"] if c["name"] == "pCloud")


def test_a_login_request_is_met_when_the_drive_started_after_it(machine):
    lines = REQUEST + [(232, "Failed to start filesystem, error code: -1")]
    ctx, started = pcloud_session(machine, lines, drive_made=231)
    section = cloud.check(ctx)
    assert "cloud.login:pCloud" not in {f.key for f in section.findings}
    row = next(r for r in section.rows if r.label == "pCloud")
    assert "its request for a login at" in row.text and "was met when the drive started at" in row.text
    assert "its log shows no problem" not in row.text
    info = pcloud_info(section)
    assert info["log"]["login_problems"] == 0 and info["log"]["login_met"] == 2
    assert info["mount_started"] == started + 231


def test_a_login_request_stands_when_the_drive_started_before_it(machine):
    ctx, _ = pcloud_session(machine, [(600, "Status: Bad Login Token")], drive_made=5)
    section = cloud.check(ctx)
    finding = next(f for f in section.findings if f.key == "cloud.login:pCloud")
    assert finding.level == Level.WARNING and "asked for a new login" in finding.message
    assert pcloud_info(section)["log"]["login_met"] == 0


def test_a_login_request_stands_when_the_control_filesystem_does_not_tell_when_the_drive_started(machine):
    ctx, _ = pcloud_session(machine, REQUEST, drive_made=None)
    section = cloud.check(ctx)
    assert any(f.key == "cloud.login:pCloud" for f in section.findings)
    assert "mount_started" not in pcloud_info(section)


@pytest.mark.parametrize("after, met", [(0.5, False), (1.0, True), (30.0, True)])
def test_the_whole_second_of_the_log_decides_whether_the_drive_started_after_the_request(machine, after, met):
    ctx, _ = pcloud_session(machine, [(100, "Status: Bad Login Token")], drive_made=100 + after)
    section = cloud.check(ctx)
    assert ("cloud.login:pCloud" not in {f.key for f in section.findings}) is met


def test_a_second_request_after_the_drive_started_is_reported_and_the_first_stays_met(machine):
    ctx, started = pcloud_session(machine, REQUEST + [(900, "Status: Bad Login Token")], drive_made=231)
    section = cloud.check(ctx)
    finding = next(f for f in section.findings if f.key == "cloud.login:pCloud")
    assert fmt.when(started + 900, ctx.now) in finding.message
    info = pcloud_info(section)
    assert info["log"]["login_problems"] == 1 and info["log"]["login_met"] == 2


def test_a_client_that_found_no_valid_token_at_its_start_is_not_blamed_when_the_drive_follows(machine):
    lines = [(6, "Status: Offline"), (6, "No valid token found - showing login screen instead of main window"),
             (22, "Failed to start filesystem, error code: -1")]
    ctx, _ = pcloud_session(machine, lines, drive_made=21)
    section = cloud.check(ctx)
    keys = {f.key for f in section.findings}
    assert "cloud.login:pCloud" not in keys and "cloud.mount:~/pCloudDrive" not in keys


# Dropbox ----------------------------------------------------------------------------------------------

class FakeDropbox:
    """A Unix socket that speaks the protocol of the Dropbox daemon, in one of several moods."""

    def __init__(self, mood="up to date"):
        self.folder = tempfile.mkdtemp(prefix="dc")  # socket paths are limited to 107 characters
        self.path = os.path.join(self.folder, "s")
        self.mood = mood
        self.requests = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(5)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"done\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                self.requests.append(data.decode())
                command = data.decode().split("\n", 1)[0]
                if self.mood == "silent":
                    time.sleep(3)
                    continue
                if command == "get_dropbox_status":
                    replies = {"up to date": "ok\nstatus\tUp to date\ndone\n",
                               "syncing": "ok\nstatus\tSyncing 3 files\tDownloading 2 files\ndone\n",
                               "refused": "notok\nNo command exists by that name\ndone\n"}
                    conn.sendall(replies[self.mood].encode())
                elif command == "needs_link":
                    conn.sendall(b"ok\ndone\n")

    def close(self):
        self.server.close()


def test_the_status_is_read_through_the_socket_with_read_only_questions_only():
    fake = FakeDropbox("syncing")
    try:
        good, reply = dropbox.ask(fake.path, "get_dropbox_status")
        assert good and reply["status"] == ["Syncing 3 files", "Downloading 2 files"]
        assert fake.requests[0] == "get_dropbox_status\ndone\n"
        with pytest.raises(ValueError):
            dropbox.ask(fake.path, "get_public_link")
    finally:
        fake.close()


def test_a_refusal_and_a_silence_of_the_daemon_are_told_apart():
    refused = FakeDropbox("refused")
    silent = FakeDropbox("silent")
    try:
        good, reply = dropbox.ask(refused.path, "get_dropbox_status")
        assert not good and reply["problems"] == ["No command exists by that name"]
        began = time.monotonic()
        with pytest.raises(dropbox.DropboxSilent):
            dropbox.ask(silent.path, "get_dropbox_status", timeout=0.5)
        assert time.monotonic() - began < 1.5
    finally:
        refused.close()
        silent.close()


def test_dropbox_found_by_its_pid_file_reports_its_status(machine, monkeypatch):
    machine.mounts()
    fake = FakeDropbox("up to date")
    real_ask = dropbox.ask
    monkeypatch.setattr(dropbox, "ask", lambda path, *a, **k: real_ask(fake.path, *a, **k))
    try:
        (machine.home / ".dropbox").mkdir()
        (machine.home / ".dropbox" / "dropbox.pid").write_text("5151\n")
        info = '{"personal": {"path": "%s"}}' % (machine.home / "Dropbox")
        (machine.home / ".dropbox" / "info.json").write_text(info)
        (machine.home / "Dropbox").mkdir()
        add_process(machine, 5151, "dropbox")
        section = cloud.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
        row = next(r for r in section.rows if r.label == "Dropbox")
        assert "status: Up to date" in row.text
        assert not [f for f in section.findings if f.key.startswith("cloud.") and "Dropbox" in f.key]
    finally:
        fake.close()


def test_a_client_that_starts_with_the_session_but_does_not_run_warns(machine):
    machine.mounts()
    autostart = machine.home / ".config" / "autostart"
    autostart.mkdir(parents=True)
    (autostart / "dropbox.desktop").write_text("[Desktop Entry]\nExec=dropbox start -i\n")
    section = cloud.check(context(machine, prober=StubProber({"/": vfs(900, 300)})))
    finding = next(f for f in section.findings if f.key == "cloud.running:Dropbox")
    assert finding.level == Level.WARNING


# A plan read by a command ------------------------------------------------------------------------------

def test_a_plan_read_by_a_command_is_judged_even_when_the_command_exits_non_zero(machine):
    machine.mounts()
    machine.runner.table[("drive-quota", "--json")] = ok(
        '{"total": 1099511627776, "used": 1055531162664, "percent": 96.0, "level": "urgent"}', code=1)
    settings = '[[cloud]]\nname = "Koofr"\nkind = "command"\nquota_command = ["drive-quota", "--json"]\n'
    section = cloud.check(context(machine, settings, prober=StubProber({"/": vfs(900, 300)})))
    finding = next(f for f in section.findings if f.key == "cloud.quota:Koofr")
    assert finding.level == Level.WARNING and "96 % full" in finding.message


def test_a_quota_command_without_numbers_gives_a_notice(machine):
    machine.mounts()
    machine.runner.table[("rclone", "about", "x:", "--json")] = ok("not json at all")
    settings = '[[cloud]]\nname = "X"\nkind = "command"\nquota_command = ["rclone", "about", "x:", "--json"]\n'
    section = cloud.check(context(machine, settings, prober=StubProber({"/": vfs(900, 300)})))
    assert next(f for f in section.findings if f.key == "cloud.quota:X").level == Level.NOTICE


# The search indexer -------------------------------------------------------------------------------------

def test_gsettings_arrays_are_read_and_folder_names_exclude_folders():
    assert indexer.parse_strings("['$HOME', '&DOCUMENTS']") == ["$HOME", "&DOCUMENTS"]
    assert indexer.parse_strings("@as []") == []
    assert indexer.parse_strings("['it\\'s']") == ["it's"]
    assert indexer.excluded("/h/u/pCloudDrive", "/h/u", ["po", "pCloudDrive"])
    assert not indexer.excluded("/h/u/pCloudDrive", "/h/u", ["po"])
    assert indexer.excluded("/h/u/.hidden/drive", "/h/u", [])


def test_the_indexer_reading_a_cloud_drive_is_a_notice_with_the_remedy_and_can_be_accepted(machine):
    drive = str(machine.home / "pCloudDrive")
    machine.mounts(mount_line(2, "0:63", drive, "fuse", "pCloud.fs"))
    add_process(machine, 777, "localsearch-3")
    fd = machine.root / "proc/777/fd/9"
    fd.symlink_to("anon_inode:inotify")
    machine.write("proc/777/fdinfo/9", "pos:\t0\ninotify wd:1 ino:2 sdev:3f mask:fce ignored_mask:0\n"
                                      "inotify wd:2 ino:3 sdev:3f mask:fce ignored_mask:0\n")
    machine.runner.table[tuple(indexer.gsettings_argv("index-recursive-directories"))] = ok("['$HOME']\n")
    machine.runner.table[tuple(indexer.gsettings_argv("ignored-directories"))] = ok("['po', 'CVS']\n")
    settings = '[[ack]]\nkey = "indexer.cloud:*"\nreason = "left as it is"\nlevel = "notice"\n'
    ctx = context(machine, settings, prober=StubProber({"/": vfs(900, 300), drive: vfs(2048, 860)}))
    section = cloud.check(ctx)
    finding = next(f for f in section.findings if f.key == "indexer.cloud:~/pCloudDrive")
    assert finding.level == Level.NOTICE and "2 file watches" in finding.message
    assert finding.command.endswith("\"['po', 'CVS', 'pCloudDrive']\"")
    apply_acks(section.findings, ctx.cfg.acks, ctx.now)
    assert finding.acknowledged and finding.reason == "left as it is"


def test_file_watches_aggregate_processes_by_program_name(machine):
    from deskcheck.model import Section

    machine.mounts()
    machine.write("proc/sys/fs/inotify/max_user_instances", "20\n")
    machine.write("proc/sys/fs/inotify/max_user_watches", "1000\n")
    for pid in (101, 102, 103, 104):
        add_process(machine, pid, "agy")
        for fd_num in (3, 4, 5, 6):
            (machine.root / f"proc/{pid}/fd/{fd_num}").symlink_to("anon_inode:inotify")
            machine.write(f"proc/{pid}/fdinfo/{fd_num}", "inotify wd:1 ino:1 sdev:3f\n")
    add_process(machine, 200, "herdr-app")
    for fd_num in (3, 4):
        (machine.root / f"proc/200/fd/{fd_num}").symlink_to("anon_inode:inotify")
        machine.write(f"proc/200/fdinfo/{fd_num}", "inotify wd:1 ino:1 sdev:3f\n")
    section = Section("clouds", "Cloud services")
    cloud.inspect_watches(context(machine, prober=StubProber({"/": vfs(900, 300)})), section)
    finding = next(f for f in section.findings if f.key == "watches.instances")
    assert "agy 16 (4 processes)" in finding.message
    assert "agy 4 and agy 4" not in finding.message


def test_autostart_ignores_commented_hidden_lines_and_parses_real_ones(machine):
    autostart = machine.home / ".config" / "autostart"
    autostart.mkdir(parents=True)
    (autostart / "dropbox.desktop").write_text("[Desktop Entry]\n# Hidden=true\nExec=dropbox start\n")
    (autostart / "pcloud.desktop").write_text("[Desktop Entry]\nHidden = true\nExec=pcloud\n")
    names = cloud._autostart_names(str(machine.home))
    assert "dropbox" in names and "pcloud" not in names


def test_gsettings_unescape_handles_escaped_backslashes_before_quotes():
    assert indexer.parse_strings(r"['a\\b', 'it\'s']") == ["a\\b", "it's"]
