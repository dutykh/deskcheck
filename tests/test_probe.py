# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The runner and the probes keep their deadlines, whatever the child does."""

import os
import subprocess
import sys
import time

from deskcheck import run
from deskcheck.probe import Job, Prober, process_start
from deskcheck.state import State


def test_a_program_that_never_ends_is_stopped_at_its_deadline():
    began = time.monotonic()
    result = run.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert result.timed_out
    assert time.monotonic() - began < 1.5


def test_a_missing_program_is_reported_without_raising():
    result = run.run(["no-such-program-anywhere"], timeout=1)
    assert not result.ok and "not found" in result.error


def test_input_reaches_the_program_and_its_output_comes_back():
    result = run.run([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"], timeout=5,
                     input=b"hello")
    assert result.ok and result.text.strip() == "HELLO"


def test_the_child_inherits_no_stream_of_the_parent(tmp_path):
    code = "import os; print(sorted(int(f) for f in os.listdir('/proc/self/fd')))"
    result = run.run([sys.executable, "-c", code], timeout=5)
    descriptors = eval(result.text)
    assert descriptors[:3] == [0, 1, 2] and len(descriptors) <= 4


def test_a_probe_answers_for_a_real_folder(tmp_path):
    job = Job(tag="t", op="statvfs", paths=[os.fsencode(tmp_path)])
    Prober(None, timeout=5).run([job])
    answer = job.answer(0)
    assert answer is not None and answer["blocks"] > 0


def test_a_probe_on_a_missing_path_reports_its_error_number(tmp_path):
    job = Job(tag="t", op="stat", paths=[os.fsencode(tmp_path / "missing")])
    Prober(None, timeout=5).run([job])
    assert job.answer(0)["errno"] == 2


class SilentProber(Prober):
    """A prober whose child for the tag 'hung' never answers, like a mount whose daemon hangs."""

    def spawn(self, job):
        if job.tag == "hung":
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                    start_new_session=True)
        return super().spawn(job)


def test_a_mount_that_never_answers_costs_only_the_deadline_and_the_others_are_kept(tmp_path):
    good = Job(tag="local", op="statvfs", paths=[os.fsencode(tmp_path)])
    hung = Job(tag="hung", op="statvfs", paths=[b"/nowhere"])
    began = time.monotonic()
    SilentProber(None, timeout=0.8).run([good, hung])
    took = time.monotonic() - began
    assert took < 0.8 + 0.5
    assert good.answer(0) is not None
    assert hung.answer(0) is None


def test_no_new_probe_goes_to_a_mount_whose_last_probe_is_still_stuck(tmp_path):
    state = State(tmp_path / "state")
    state.ensure()
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        start = process_start(sleeper.pid)
        state.write_json("stuck.json", {"/home/u/pCloudDrive": {"pid": sleeper.pid, "start": start,
                                                                "since": 1000.0}})
        spawned = []

        class Counting(Prober):
            def spawn(self, job):
                spawned.append(job.tag)
                return super().spawn(job)

        job = Job(tag="/home/u/pCloudDrive", op="statvfs", paths=[b"/home/u/pCloudDrive"])
        Counting(state, timeout=1).run([job])
        assert spawned == []
        assert job.stuck_since == 1000.0
        assert "/home/u/pCloudDrive" in state.read_json("stuck.json", {})
    finally:
        sleeper.kill()
        sleeper.wait()


def test_the_record_of_a_stuck_probe_is_dropped_once_its_process_has_gone(tmp_path):
    state = State(tmp_path / "state")
    state.ensure()
    state.write_json("stuck.json", {"/mnt/x": {"pid": 2**22 - 1, "start": 1, "since": 5.0}})
    job = Job(tag="/mnt/x", op="statvfs", paths=[os.fsencode(tmp_path)])
    Prober(state, timeout=5).run([job])
    assert job.answer(0) is not None
    assert state.read_json("stuck.json", {}) == {}


def test_newest_probe_tolerates_a_broken_symlink_among_valid_files(tmp_path):
    good = tmp_path / "backup-2026.tar"
    good.write_text("ok")
    os.utime(good, (1_795_000_000, 1_795_000_000))
    (tmp_path / "backup-broken.tar").symlink_to(tmp_path / "missing-target")
    job = Job(tag="b", op="newest", paths=[os.fsencode(str(tmp_path / "backup-*.tar"))])
    Prober(None, timeout=5).run([job])
    answer = job.answer(0)
    assert answer is not None and answer["mtime"] == 1_795_000_000 and answer["path"] == str(good)


def test_find_program_rejects_directories_and_unsafe_paths(tmp_path, monkeypatch):
    assert run.find_program(str(tmp_path)) is None
    script = tmp_path / "tool"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    assert run.find_program(str(script)) == str(script)
    monkeypatch.setattr(run, "UNSAFE_PREFIXES", [str(tmp_path)])
    assert run.find_program(str(script)) is None


def test_state_write_bytes_returns_false_when_mkstemp_fails(tmp_path, monkeypatch):
    state = State(tmp_path / "state")
    state.ensure()
    monkeypatch.setattr("tempfile.mkstemp", lambda **kw: (_ for _ in ()).throw(OSError(28, "No space left")))
    assert state.write_bytes("alerts.json", b"{}") is False
