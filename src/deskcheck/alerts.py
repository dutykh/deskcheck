# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Alerts: a message when something new needs attention, a reminder while it lasts, and an
all-clear once it is solved.

The memory of alerts keeps the problems last told and their levels. A problem is new when its
key was not told before or when its level rose; a level that falls is remembered silently. A
reminder goes out when the problems last longer than ``repeat_hours``, and the all-clear only
after an alert. The memory moves on only when a message was delivered, so that a failed
delivery is tried again at the next run. Messages go through a preset (tg-ping, notify-send) or
through a command given as a list of words, run without a shell, with the placeholders
{subject}, {level}, {kind}, {machine}, {label} and {body}; the body is also given on its
standard input.
"""

from __future__ import annotations

import re
import sys

from deskcheck import fmt
from deskcheck.model import Level, Report, section_of, subject_of

MEMORY = "alerts.json"
LOCK = "alerts.lock"
MAX_BODY = 3500
TG_LEVELS = {"alert-warning": "warn", "alert-critical": "error", "reminder-warning": "warn",
             "reminder-critical": "error", "all-clear": "success", "test": "info", "alert-notice": "info",
             "reminder-notice": "info"}


def current(report: Report, min_level: Level) -> dict[str, int]:
    return {f.key: int(f.level) for f in report.findings if not f.acknowledged and f.level >= min_level}


def _told_map(raw) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def decide(now: float, problems: dict[str, int], memory: dict, repeat_hours: float,
           recovery: bool) -> tuple[str | None, list[str]]:
    """What to send (alert, reminder, all-clear or nothing) and the keys that are new."""
    told = _told_map(memory.get("told"))
    new = sorted(k for k, level in problems.items() if k not in told or level > told[k])
    if new:
        return "alert", new
    try:
        last_sent = float(memory.get("sent") or 0)
    except (TypeError, ValueError):
        last_sent = 0.0
    if problems and now - last_sent >= repeat_hours * 3600 - 900:
        return "reminder", []
    if not problems and told and memory.get("alerted") and recovery:
        return "all-clear", []
    return None, []


def machine_name(report: Report) -> str:
    machine = report.machine
    return machine.get("name") or machine.get("model") or machine.get("hostname") or "this machine"


def compose(report: Report, kind: str, new: list[str]) -> tuple[str, str, Level]:
    findings = {f.key: f for f in report.findings}
    counted = sorted(report.counted(), key=lambda f: -f.level)
    level = report.status if kind != "all-clear" else Level.OK
    if kind == "all-clear":
        subject = "deskcheck: all clear"
        body = f"The problems reported earlier on {machine_name(report)} are solved."
        return subject, body, level
    if kind == "test":
        subject = "deskcheck: test message"
        lines = [f"This is a test from deskcheck on {machine_name(report)}; alerts will arrive like this.",
                 f"The state now: {report.status.word}."]
        for finding in counted[:8]:
            lines.append(f"- {finding.level.word}: {finding.message}")
        return subject, "\n".join(lines), Level.OK
    worst_new = sorted((findings[k] for k in new if k in findings), key=lambda f: -f.level)
    first = worst_new[0] if worst_new else (counted[0] if counted else None)
    prefix = "" if kind == "alert" else "still "
    subject = f"deskcheck: {prefix}{level.word}" + (f", {first.message}" if first else "")
    if len(subject) > 160:
        subject = subject[:157].rstrip() + "..."
    lines = [f"What needs attention on {machine_name(report)}:"]
    for finding in counted:
        mark = " (new)" if finding.key in new else ""
        lines.append(f"- {finding.level.word}: {finding.message}{mark}")
        if finding.command and finding.level >= Level.WARNING:
            lines.append(f"  $ {finding.command}")
    lines.append("Run deskcheck for the full report.")
    body = "\n".join(lines)
    if len(body) > MAX_BODY:
        body = body[: MAX_BODY - 40].rsplit("\n", 1)[0] + "\n(shortened; run deskcheck for the full report)"
    return subject, body, level


def argv_for(cfg, subject: str, body: str, level: Level, kind: str, report: Report) -> list[str] | None:
    preset = cfg["notify"]["preset"]
    key = f"{kind}-{level.lower}" if kind in ("alert", "reminder") else kind
    if preset == "tg-ping":
        return ["tg-ping", "--level", TG_LEVELS.get(key, "info"), "--title", subject.removeprefix("deskcheck: "),
                "--message", "-"]
    if preset == "notify-send":
        escaped = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        urgency = "critical" if level >= Level.CRITICAL else "normal"
        return ["notify-send", "--app-name=deskcheck", f"--urgency={urgency}", subject, escaped]
    if preset == "command":
        values = {"subject": subject, "level": level.lower, "kind": kind, "machine": machine_name(report),
                  "label": report.machine.get("label") or "", "body": body}
        pattern = re.compile(r"\{(" + "|".join(re.escape(name) for name in values) + r")\}")
        return [pattern.sub(lambda m: values[m.group(1)], word) for word in cfg["notify"]["command"]]
    return None


def send(host, cfg, report: Report, kind: str, new: list[str]) -> bool:
    subject, body, level = compose(report, kind, new)
    argv = argv_for(cfg, subject, body, level, kind, report)
    if argv is None:
        return False
    result = host.run(argv, cfg["notify"]["timeout"], input=body.encode("utf-8"))
    if not result.ok:
        sys.stderr.write(f"deskcheck: the alert was not delivered ({fmt.safe(result.describe())})\n")
    return result.ok


def notify(report: Report, cfg, state, host) -> bool:
    """Send what the memory of alerts says is due; returns whether a message went out."""
    if cfg["notify"]["preset"] == "none":
        sys.stderr.write("deskcheck: --notify: no way of sending alerts is set ([notify] preset)\n")
        return False
    if not state.writable:
        sys.stderr.write("deskcheck: --notify: the state folder cannot be written, so alerts are not sent "
                         "(they would repeat at every run)\n")
        return False
    with state.lock(LOCK, wait=10) as got:
        if not got:
            sys.stderr.write("deskcheck: --notify: another deskcheck holds the memory of alerts; nothing sent\n")
            return False
        memory = state.read_json(MEMORY, {})
        memory = memory if isinstance(memory, dict) else {}
        if not state.write_json(MEMORY, memory):
            sys.stderr.write("deskcheck: --notify: the memory of alerts cannot be written (is the disk full?), "
                             "so nothing is sent; it would repeat at every run\n")
            return False
        ran = {section.id for section in report.sections} | {section_of(f.key) for f in report.findings}
        told_all = _told_map(memory.get("told"))
        problems = current(report, Level.parse(cfg["notify"]["min_level"]))
        disk_sections = {"disks", "drives", "space", "folders"}
        # Problems of sections (or disks, when --disk filtered the run) that did not run this
        # time stay as they were remembered.
        elsewhere: dict[str, int] = {}
        in_scope: dict[str, int] = {}
        for k, v in told_all.items():
            sec = section_of(k)
            if sec not in ran:
                elsewhere[k] = v
            elif report.disk_filter and sec in disk_sections:
                if k in problems or (sec == "disks" and subject_of(k) in report.evaluated_disks):
                    in_scope[k] = v
                else:
                    elsewhere[k] = v
            else:
                in_scope[k] = v
        judged = dict(memory, told=in_scope)
        kind, new = decide(report.generated, problems, judged, cfg["notify"]["repeat_hours"],
                           cfg["notify"]["recovery"])
        if kind == "all-clear" and elsewhere:
            kind = None
        if kind is None:
            told = judged["told"]
            # A problem that went away is forgotten, so that it counts as new if it comes back;
            # a level that fell is remembered at its new value.
            kept = {k: min(v, problems[k]) for k, v in told.items() if k in problems}
            if kept != told:
                memory["told"] = {**elsewhere, **kept}
                state.write_json(MEMORY, memory)
            return False
        if not send(host, cfg, report, kind, new):
            return False
        everything = {**elsewhere, **problems}
        memory = {"sent": report.generated, "told": everything, "alerted": bool(everything), "kind": kind}
        state.write_json(MEMORY, memory)
        return True


def test(report: Report, cfg, state, host) -> int:
    if cfg["notify"]["preset"] == "none":
        sys.stderr.write("deskcheck: --notify-test: no way of sending alerts is set ([notify] preset)\n")
        return 3
    if send(host, cfg, report, "test", []):
        print("deskcheck: the test message was delivered")
        return 0
    return 1

