# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""What can be freed, the survey of the folders, the alerts, the outputs and the command."""

import json
import os
import subprocess
import sys

import pytest
from conftest import ok

from deskcheck import alerts, render, savings, scan
from deskcheck.checks.space import select
from deskcheck.model import Finding, Level, Report, Section

GIB = 2**30
MIB = 2**20
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# What can be freed ------------------------------------------------------------------------------------

def test_files_shared_with_an_environment_free_nothing_and_are_not_counted(tmp_path):
    cache = tmp_path / "cache"
    env = tmp_path / "env"
    cache.mkdir()
    env.mkdir()
    (cache / "alone").write_bytes(b"x" * 100_000)
    (cache / "shared").write_bytes(b"y" * 300_000)
    os.link(cache / "shared", env / "shared")
    everything, _ = savings.tree_size(str(cache))
    freed, complete = savings.tree_size(str(cache), single_link=True)
    assert complete
    assert freed < everything
    assert 100_000 <= freed < 300_000  # the file alone counts, the shared one does not


def test_only_folders_of_known_shapes_may_be_removed():
    home = "/home/u"
    assert savings.path_allowed("/home/u/.cache/pip", home)
    assert savings.path_allowed("/home/u/.julia/compiled/v1.10", home)
    assert not savings.path_allowed("/home/u/.cache", home)
    assert not savings.path_allowed("/home/u/.cache/big-dataset", home)
    assert not savings.path_allowed("/home/u/Documents", home)
    assert not savings.path_allowed("/home/other/.cache/pip", home)


def test_a_link_is_never_followed_by_a_clean_up(tmp_path):
    home = tmp_path
    target = tmp_path / "precious"
    target.mkdir()
    (target / "thesis.pdf").write_text("keep")
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / "pip").symlink_to(target)
    assert not savings.safe_remove(str(tmp_path / ".cache" / "pip"), str(home))
    assert (target / "thesis.pdf").exists()


def test_julia_files_compiled_for_a_version_no_longer_installed_are_offered(machine):
    julia = machine.home / ".julia"
    (julia / "juliaup").mkdir(parents=True)
    (julia / "juliaup" / "juliaup.json").write_text('{"InstalledVersions": {"1.13.4+0.x64.linux.gnu": {}}}')
    for version in ("v1.10", "v1.13"):
        (julia / "compiled" / version).mkdir(parents=True)
    items = {i.id for i in savings.safe_items(machine.host())}
    assert "julia-compiled:v1.10" in items and "julia-compiled:v1.13" not in items


def test_the_password_items_are_sized_from_the_system_commands(machine, monkeypatch):
    monkeypatch.setattr(savings, "find_program", lambda name, env=None: f"/usr/bin/{name}")
    answers = {
        tuple(savings.SNAP_LIST): ok("Name Version Rev Tracking Publisher Notes\n"
                                     "firefox 1 9228 latest/stable mozilla disabled\n"
                                     "firefox 2 9269 latest/stable mozilla -\n"),
        tuple(savings.JOURNAL_USAGE): ok("Archived and active journals take up 1.0G in the file system.\n"),
        tuple(savings.AUTOREMOVE): ok("Purg linux-image-7.0.0-43-generic [7.0.0-43.43]\n"),
        ("dpkg-query",): ok("235000\n"),
        tuple(savings.FLATPAK_RUNTIMES): ok(""),
    }

    def run(argv, timeout, **kwargs):
        for prefix, answer in answers.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return answer
        return ok("", code=1)

    items = {i.id: i for i in savings.password_items(machine.host(), run, 200)}
    assert items["snaps"].extra["revisions"] == [("firefox", "9228")]
    assert items["journal"].size == int(GIB - 200 * MIB)
    assert items["journal"].command == "sudo journalctl --vacuum-size 200M"
    assert items["autoremove"].size == 235000 * 1024 and items["autoremove"].action == "apt-autoremove"


# The survey ----------------------------------------------------------------------------------------------

def test_the_survey_never_hands_du_a_folder_holding_a_mount_that_may_hang(tmp_path):
    home = tmp_path / "home"
    (home / "work" / "data").mkdir(parents=True)
    (home / "Cloud").mkdir()
    (home / "note.txt").write_text("x")
    danger = [os.fsencode(home / "Cloud")]
    folders, files = scan.split_roots(str(home), danger, [], 4)
    assert (str(home / "work"), 3) in folders
    assert all(not f.startswith(str(home / "Cloud")) for f, _depth in folders)
    assert files == [str(home / "note.txt")]
    whole, _ = scan.split_roots(str(home / "work"), danger, [], 4)
    assert whole == [(str(home / "work"), 4)]


def test_the_largest_folders_are_named_as_a_person_would_name_them():
    sizes = {"/h": 300 * GIB, "/h/.npm": 10 * GIB, "/h/.npm/_cacache": 10 * GIB - 10 * MIB,
             "/h/.npm/_cacache/content-v2": 10 * GIB - 20 * MIB, "/h/lib": 200 * GIB,
             "/h/work": 60 * GIB, "/h/work/a": 30 * GIB, "/h/work/b": 29 * GIB}
    for index in range(100):
        sizes[f"/h/lib/{index:02x}"] = 2 * GIB
    named = dict(select(sizes, 256 * MIB, 10, roots=("/h",)))
    assert "/h/lib" in named and not any(p.startswith("/h/lib/") for p in named)  # a crowd of buckets
    assert "/h/.npm" in named and "/h/.npm/_cacache/content-v2" not in named       # the name climbs
    assert "/h/work/a" in named and "/h/work/b" in named and "/h/work" not in named
    assert "/h" not in named


# Alerts -----------------------------------------------------------------------------------------------------

def report_with(*findings):
    return Report(version="t", generated=100_000.0, machine={"model": "Test machine", "label": "ab"},
                  sections=[Section("x", "X", findings=list(findings))])


def test_an_alert_once_a_reminder_after_a_day_and_an_all_clear_after_an_alert():
    now = 100_000.0
    problems = {"disks.usage:/": 2}
    assert alerts.decide(now, problems, {}, 22, True) == ("alert", ["disks.usage:/"])
    memory = {"sent": now, "told": problems, "alerted": True}
    assert alerts.decide(now + 3600, problems, memory, 22, True) == (None, [])
    assert alerts.decide(now + 22 * 3600, problems, memory, 22, True) == ("reminder", [])
    assert alerts.decide(now + 7200, {}, memory, 22, True) == ("all-clear", [])
    assert alerts.decide(now + 7200, {}, {"sent": now, "told": {}, "alerted": False}, 22, True) == (None, [])


def test_a_level_that_rises_is_new_and_one_that_falls_is_not():
    memory = {"sent": 0, "told": {"k": 2}, "alerted": True}
    assert alerts.decide(10, {"k": 3}, memory, 22, True) == ("alert", ["k"])
    assert alerts.decide(10, {"k": 2}, {"sent": 10, "told": {"k": 3}, "alerted": True}, 22, True) == (None, [])


def test_the_memory_does_not_move_when_the_delivery_fails(machine):
    state = machine.state()
    cfg = machine.config('[notify]\npreset = "tg-ping"\n')
    machine.runner.table[("tg-ping",)] = ok("", "network down", code=4)
    report = report_with(Finding("disks.usage:/", Level.WARNING, "/ is 93 % full."))
    assert not alerts.notify(report, cfg, state, machine.host())
    assert state.read_json(alerts.MEMORY, {}) == {}
    machine.runner.table[("tg-ping",)] = ok("sent")
    assert alerts.notify(report, cfg, state, machine.host())
    assert state.read_json(alerts.MEMORY, {})["told"] == {"disks.usage:/": 2}
    assert not alerts.notify(report, cfg, state, machine.host())  # told already


def test_the_message_names_the_problems_and_tg_ping_gets_the_body_on_its_input(machine):
    cfg = machine.config('[notify]\npreset = "tg-ping"\n')
    report = report_with(Finding("cloud.mount:~/pCloudDrive", Level.CRITICAL, "~/pCloudDrive did not answer.",
                                 command="fusermount3 -uz ~/pCloudDrive"),
                         Finding("space.reclaimable", Level.NOTICE, "9 GiB can be freed."))
    subject, body, level = alerts.compose(report, "alert", ["cloud.mount:~/pCloudDrive"])
    assert subject.startswith("deskcheck: CRITICAL, ~/pCloudDrive did not answer")
    assert "(new)" in body and "$ fusermount3 -uz ~/pCloudDrive" in body
    argv = alerts.argv_for(cfg, subject, body, level, "alert", report)
    assert argv[:3] == ["tg-ping", "--level", "error"] and argv[-2:] == ["--message", "-"]


def test_a_command_template_is_filled_without_a_shell(machine):
    cfg = machine.config('[notify]\npreset = "command"\ncommand = ["ntfy", "publish", "t", "{subject}; {level}"]\n')
    report = report_with(Finding("k", Level.WARNING, "x; rm -rf ~; {body}"))
    subject, body, level = alerts.compose(report, "alert", ["k"])
    argv = alerts.argv_for(cfg, subject, body, level, "alert", report)
    assert argv == ["ntfy", "publish", "t", "deskcheck: WARNING, x; rm -rf ~; {body}; warning"]


def test_sparse_downloads_are_judged_by_actual_blocks_and_multiple_pnpm_stores_are_summed(machine):
    downloads = machine.home / "Downloads"
    downloads.mkdir()
    sparse = downloads / "sparse.img"
    with open(sparse, "wb") as handle:
        handle.truncate(500 * MIB)
    old = machine.clock[0] - 200 * 86400
    os.utime(sparse, (old, old))
    assert savings.old_downloads(str(machine.home), 90, 100, machine.clock[0]) == []

    for ver in ("v3", "v10"):
        folder = machine.home / ".local" / "share" / "pnpm" / "store" / ver
        folder.mkdir(parents=True)
        (folder / "pkg.bin").write_bytes(b"z" * 100_000)
    (machine.home / ".cargo" / "registry" / "cache").mkdir(parents=True)
    items = {i.id: i for i in savings.safe_items(machine.host())}
    assert "pnpm-store" in items and "cargo-cache" in items
    assert len(items["pnpm-store"].extra["paths"]) == 2
    savings.measure([items["pnpm-store"]], budget=5)
    assert items["pnpm-store"].size >= 200_000


def test_fill_parents_does_not_bleed_across_sibling_prefixes():
    sizes = {"/mnt/data/a": 100, "/mnt/data2/b": 500}
    scan._fill_parents(sizes, "/mnt/data")
    assert sizes["/mnt/data"] == 100
    assert "/mnt/data2" not in sizes


def test_problems_report_and_strict_section_and_free_parsing(tmp_path):
    report = report_with(Finding("disks.usage:/", Level.WARNING, "/ is 92 % full.", command="deskcheck --free all"))
    out = render.problems_report(report, render.Style(False), width=88)
    assert "What Needs Attention" in out and "/ is 92 % full." in out and "$ deskcheck --free all" in out
    clean = report_with()
    assert "Everything checked is in order." in render.problems_report(clean, render.Style(False), width=88)
    assert deskcheck("--section", ",", tmp_path=tmp_path).returncode == 3
    assert deskcheck("--free", "", tmp_path=tmp_path).returncode == 3
    assert deskcheck("--width", "20", tmp_path=tmp_path).returncode == 3


# Outputs and the command -----------------------------------------------------------------------------------

def test_the_json_output_parses_whatever_the_names_hold():
    report = report_with(Finding("disks.usage:/mnt/caf\udce9", Level.WARNING, "a\nb \u0007 \udcff"))
    report.sections[0].data = {"path": "/mnt/\udce9", "value": float("nan"), "raw": b"\xff\xfe"}
    data = json.loads(render.json_report(report))
    assert data["schema"] == 1 and data["exit_code"] == 1
    assert data["sections"]["x"]["value"] is None


def test_colour_only_on_a_terminal_and_never_under_no_color():
    class Pipe:
        def isatty(self):
            return False

    class Terminal:
        def isatty(self):
            return True

    assert not render.use_color("auto", Pipe(), {})
    assert render.use_color("auto", Terminal(), {})
    assert not render.use_color("auto", Terminal(), {"NO_COLOR": "1"})
    assert not render.use_color("auto", Terminal(), {"TERM": "dumb"})
    assert render.use_color("always", Pipe(), {"NO_COLOR": "1"})


def deskcheck(*args, env=None, tmp_path=None):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("DESKCHECK_")}
    environment.update({"PYTHONPATH": os.path.join(ROOT, "src"), "DESKCHECK_CONFIG": str(tmp_path / "none.toml"),
                        "XDG_STATE_HOME": str(tmp_path / "state")})
    environment.pop("NO_COLOR", None)
    (tmp_path / "none.toml").write_text("")
    environment.update(env or {})
    return subprocess.run([sys.executable, "-m", "deskcheck", *args], capture_output=True, text=True,
                          env=environment, timeout=120)


def test_the_command_answers_with_the_exit_codes_of_its_contract(tmp_path):
    assert deskcheck("--version", tmp_path=tmp_path).returncode == 0
    wrong = deskcheck("--no-such-option", tmp_path=tmp_path)
    assert wrong.returncode == 3 and "unrecognized arguments" in wrong.stderr
    bad = deskcheck("--brief", env={"DESKCHECK_DISKS__WARNING_PCT": "200"}, tmp_path=tmp_path)
    assert bad.returncode == 3 and "DESKCHECK_DISKS__WARNING_PCT" in bad.stderr
    unknown = deskcheck("--brief", env={"DESKCHECK_DISKZ__X": "1"}, tmp_path=tmp_path)
    assert unknown.returncode == 3


@pytest.mark.realmachine
def test_a_report_piped_has_no_colour_and_its_json_parses(tmp_path):
    brief = deskcheck("--brief", "--no-scan", tmp_path=tmp_path)
    assert brief.returncode in (0, 1, 2)
    assert "\x1b[" not in brief.stdout and brief.stdout.startswith("deskcheck")
    data = json.loads(deskcheck("--json", "--no-scan", tmp_path=tmp_path).stdout)
    assert data["program"] == "deskcheck" and data["exit_code"] in (0, 1, 2)


@pytest.mark.realmachine
def test_a_threshold_set_to_zero_makes_the_report_critical(tmp_path):
    env = {"DESKCHECK_DISKS__NOTICE_PCT": "0", "DESKCHECK_DISKS__WARNING_PCT": "0",
           "DESKCHECK_DISKS__CRITICAL_PCT": "0"}
    result = deskcheck("--brief", "--no-scan", "--section", "disks", env=env, tmp_path=tmp_path)
    assert result.returncode == 2
