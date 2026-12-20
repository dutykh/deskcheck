# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The command ``deskcheck``: options, modes and exit codes.

Exit codes follow the monitoring convention: 0 when nothing crossed a warning threshold, 1 for
a warning, 2 for a critical problem, 3 for a mistake in the command or the settings; 130 after
Ctrl-C.
"""

from __future__ import annotations

import argparse
import os
import sys

from deskcheck import __version__, config, fmt, help_screen, machine, render, scan
from deskcheck import run as runmod
from deskcheck.checks import PREVIOUS, Context, all_checks, disks, guarded, prefetch_all, probe_mounts
from deskcheck.history import History
from deskcheck.host import Host
from deskcheck.model import EXIT_USAGE, Level, Report, apply_acks, section_of, subject_of
from deskcheck.mounts import MountTable, display_label, matches_disk_spec
from deskcheck.probe import Prober
from deskcheck.procs import ProcTable
from deskcheck.state import State, default_dir
from deskcheck.theme import THEMES, UNICODE_MODES

SECTIONS = [ident for ident, _title, _fn in all_checks()]

_VALUE_LONG_OPTS = frozenset({
    "--section", "--disk", "--width", "--color", "--theme", "--unicode", "--free", "--config",
})


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str):  # argparse would exit 2, which means CRITICAL to a monitor
        raise UsageError(message)

    def format_help(self) -> str:
        return help_screen.render_short_help(self)


def build_parser() -> Parser:
    p = Parser(prog="deskcheck", add_help=False,
               description="A health report for Linux desktops and laptops: disks and when they fill, "
                           "cloud sync clients, drive health, space that can be freed, and the rest "
                           "of the machine.")
    out = p.add_argument_group("What to Print")
    out.add_argument("--brief", action="store_true", help="a dozen lines: disks, clouds, space, problems")
    out.add_argument("-p", "--problems", action="store_true",
                     help="only what needs attention, with the overall verdict")
    out.add_argument("-j", "--json", action="store_true", help="JSON instead of text")
    out.add_argument("--section", metavar="NAMES",
                     help="only these sections, separated by commas: " + ", ".join(SECTIONS))
    out.add_argument("--width", metavar="COLS", type=int,
                     help="width of the report in columns (default: terminal width, min 56)")
    out.add_argument("-q", "--quiet", action="store_true", help="print nothing (with --notify)")
    out.add_argument("--debug", action="store_true", help="show the details of a check that failed")
    disk_opts = p.add_argument_group("Disks")
    disk_opts.add_argument("--disk", metavar="NAMES", action="append",
                           help="only these disks, by mount point or label (comma-separated)")
    disk_opts.add_argument("--all-disks", action="store_true",
                           help="also inspect unmounted partitions and unmounted fstab entries")
    look = p.add_argument_group("Appearance")
    look.add_argument("--theme", metavar="NAME", choices=THEMES,
                      help="colour palette: auto (default), dark, light, universal or ansi")
    look.add_argument("--color", metavar="WHEN", choices=("auto", "always", "never"),
                      help="colour: auto (default), always or never")
    look.add_argument("--no-color", action="store_true", help="the same as --color=never")
    look.add_argument("--unicode", metavar="WHEN", choices=UNICODE_MODES,
                      help="box drawing and hairline gauges: auto (default), always or never")
    look.add_argument("--ascii", action="store_true", help="the same as --unicode=never")
    survey = p.add_argument_group("Folder Survey")
    survey.add_argument("--scan", action="store_true", help="survey the folders now, before the report")
    survey.add_argument("--no-scan", action="store_true", help="never start a survey, not even in the background")
    survey.add_argument("--scan-only", action="store_true", help=argparse.SUPPRESS)
    space = p.add_argument_group("Freeing Space")
    space.add_argument("--clean", action="store_true", help="offer the safe clean-ups one at a time")
    space.add_argument("--free", metavar="WHAT",
                       help="free safe items without asking: list, all, or comma-separated names")
    space.add_argument("--dry-run", action="store_true", help="with --clean or --free: say what would be done")
    space.add_argument("-y", "--yes", action="store_true", help="with --clean: no questions (as --free all)")
    alerts = p.add_argument_group("Alerts")
    alerts.add_argument("--notify", action="store_true", help="send an alert when something new needs attention")
    alerts.add_argument("--notify-test", action="store_true", help="send a test message and the current state")
    setup = p.add_argument_group("Settings & Diagnosis")
    setup.add_argument("--config", metavar="FILE", help="read the settings from this file")
    setup.add_argument("--print-config", action="store_true", help="print the settings in force, as TOML")
    setup.add_argument("--init-config", action="store_true", help="write a commented example settings file")
    setup.add_argument("--doctor", action="store_true", help="what this machine offers to the checks")
    setup.add_argument("-V", "--version", action="store_true", help="print the version and exit")
    setup.add_argument("-h", dest="short_help", action="store_true",
                       help="show a compact plain-text summary and exit")
    setup.add_argument("--help", dest="full_help", action="store_true",
                       help="show the full styled help screen and exit")
    return p


def _scan_help_args(argv: list[str]) -> tuple[str | None, dict[str, str], int | None, str | None]:
    """Detect ``-h`` (short) or ``--help`` (full) before ``--`` and pick up display overrides."""
    help_mode: str | None = None
    overrides: dict[str, str] = {}
    width: int | None = None
    explicit_cfg: str | None = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            break
        if arg == "--help":
            help_mode = "full"
        elif arg == "-h" or (arg.startswith("-") and not arg.startswith("--") and "h" in arg[1:]):
            if help_mode != "full":
                help_mode = "short"
        elif arg == "--no-color":
            overrides["general.color"] = "never"
        elif arg == "--ascii":
            overrides["general.unicode"] = "never"
        else:
            opt, eq, val = arg.partition("=")
            if opt in _VALUE_LONG_OPTS:
                if not eq:
                    if i + 1 < len(argv):
                        val = argv[i + 1]
                        i += 1
                    else:
                        val = ""
                if opt == "--color" and val in ("auto", "always", "never"):
                    overrides["general.color"] = val
                elif opt == "--theme" and val in THEMES:
                    overrides["general.theme"] = val
                elif opt == "--unicode" and val in UNICODE_MODES:
                    overrides["general.unicode"] = val
                elif opt == "--config" and val:
                    explicit_cfg = val
                elif opt == "--width" and val:
                    try:
                        width = int(val)
                    except ValueError:
                        pass
        i += 1
    return help_mode, overrides, width, explicit_cfg


def _show_help(parser: Parser, mode: str, overrides: dict[str, str], width: int | None,
               explicit_cfg: str | None) -> int:
    if mode == "short":
        sys.stdout.write(help_screen.render_short_help(parser, width=width))
        sys.stdout.flush()
        return 0
    host = Host()
    color_mode = overrides.get("general.color", "auto")
    theme_mode = overrides.get("general.theme", "auto")
    unicode_mode = overrides.get("general.unicode", "auto")
    try:
        cfg = config.load(host.env, host.home, machine.label(host), explicit=explicit_cfg, overrides=overrides)
        color_mode = cfg["general"]["color"]
        theme_mode = cfg["general"]["theme"]
        unicode_mode = cfg["general"]["unicode"]
    except config.ConfigError:
        pass
    style = render.Style.from_env(color_mode, theme_mode, unicode_mode, sys.stdout, host.env)
    sys.stdout.write(help_screen.render_help(parser, style, width=width))
    sys.stdout.flush()
    return 0


def make_state(cfg: config.Config, host: Host) -> State:
    path = cfg["general"]["state_dir"]
    state = State(fmt.expand_home(path, host.home) if path else default_dir(host.env, host.home))
    state.ensure()
    return state


def build_context(host: Host, cfg: config.Config, state: State, debug: bool = False, *,
                  disk_filter: list[str] | None = None, all_disks: bool | None = None) -> Context:
    now = host.now()
    mounts = MountTable.read(host)
    runmod.UNSAFE_PREFIXES[:] = mounts.unsafe_points()
    procs = ProcTable.read(host, mounts)
    history = History(state, cfg["disks"]["history_days"])
    previous = state.read_json(PREVIOUS, {})
    previous = previous.get("findings", {}) if isinstance(previous, dict) else {}
    effective_all = bool(cfg["disks"]["all_disks"]) if all_disks is None else all_disks
    ctx = Context(host=host, cfg=cfg, state=state, mounts=mounts, procs=procs, history=history,
                  previous=previous if isinstance(previous, dict) else {}, now=now, debug=debug,
                  disk_filter=list(disk_filter or ()), all_disks=effective_all)
    survey = scan.load(state) if cfg["scan"]["enabled"] else None
    if survey:
        ctx.shared["scan"] = survey
        ctx.shared["conflicts"] = survey.get("conflicts") or {}
        ctx.shared["folder_sizes"] = survey.get("folder_sizes") or {}
    return ctx


def validate_disks(ctx: Context) -> None:
    """Verify every ``--disk`` selector names a disk present on or configured for this machine."""
    if not ctx.disk_filter:
        return
    known = disks.available_disks(ctx)
    unknown = [
        spec for spec in ctx.disk_filter
        if not any(
            matches_disk_spec(
                spec,
                point=entry["point"],
                display=entry["display"],
                label=entry["label"],
                device=entry["device"],
                pool=entry["pool"],
            )
            for entry in known
        )
    ]
    if unknown:
        shown = list(dict.fromkeys(
            display_label(e["display"], e["label"], "local") for e in known if e["display"]
        ))
        detail = f" (known: {', '.join(shown)})" if shown else " (no disks found)"
        raise UsageError(f"unknown disk {', '.join(unknown)}{detail}")


def build_report(host: Host, cfg: config.Config, state: State, sections: list[str] | None = None,
                 debug: bool = False, prober: Prober | None = None, *,
                 disk_filter: list[str] | None = None, all_disks: bool | None = None) -> tuple[Report, Context]:
    ctx = build_context(host, cfg, state, debug, disk_filter=disk_filter, all_disks=all_disks)
    if prober is None:
        prober = Prober(state if state.writable else None, timeout=cfg["general"]["probe_timeout"],
                        proc_root=host.path("proc"))
    prefetch_all(ctx, sections)
    if ctx.disk_filter:
        validate_disks(ctx)
    probe_mounts(ctx, prober)
    chosen = []
    for ident, title, function in all_checks():
        if sections and ident not in sections:
            continue
        chosen.append(guarded(ident, title, function, ctx))
    for job in ctx.pending.values():
        job.result()  # a program started in advance and not asked for is ended within its limit
    ctx.pending.clear()
    evaluated = frozenset(ctx.shared.get("evaluated_disks") or ())
    report = Report(version=__version__, generated=ctx.now, machine=machine.describe(host, cfg.machine_name),
                    sections=chosen, config_file=cfg.file, home=host.home,
                    disk_filter=tuple(ctx.disk_filter), evaluated_disks=evaluated)
    if not state.writable:
        report.notes.append(f"the state folder cannot be written ({state.problem}): no history, "
                            "no forecast and no memory of alerts")
    apply_acks(report.findings, cfg.acks, ctx.now)
    remember(report, ctx, sections)
    return report, ctx


def remember(report: Report, ctx: Context, sections: list[str] | None) -> None:
    """Keep the levels of this run for the hysteresis of the next, with the time each began."""
    findings = {}
    for finding in report.findings:
        if finding.level <= Level.OK:
            continue
        before = ctx.previous.get(finding.key) or {}
        raw_since = before.get("since") if isinstance(before, dict) else None
        try:
            finding.since = float(raw_since) if raw_since else ctx.now
        except (TypeError, ValueError):
            finding.since = ctx.now
        findings[finding.key] = {"level": int(finding.level), "since": finding.since}
    if sections:
        # A partial run keeps what the other sections found last time.
        for key, entry in ctx.previous.items():
            if section_of(key) not in sections and key not in findings:
                findings[key] = entry
    if ctx.disk_filter:
        disk_sections = {"disks", "drives", "space", "folders"}
        for key, entry in ctx.previous.items():
            sec = section_of(key)
            if sec not in disk_sections or key in findings:
                continue
            if sec == "disks" and subject_of(key) in report.evaluated_disks:
                continue
            findings[key] = entry
    ctx.state.write_json(PREVIOUS, {"generated": ctx.now, "findings": findings})


def parse_disks(values: list[str] | None) -> list[str]:
    if values is None:
        return []
    chosen: list[str] = []
    for raw in values:
        parts = [part.strip() for part in raw.split(",") if part.strip()]
        if not parts:
            raise UsageError("--disk needs at least one mount point or label")
        chosen.extend(parts)
    return list(dict.fromkeys(chosen))


def parse_sections(text: str | None) -> list[str] | None:
    if text is None:
        return None
    chosen = list(dict.fromkeys(part.strip().lower() for part in text.split(",") if part.strip()))
    if not chosen:
        raise UsageError(f"--section needs at least one section name (known: {', '.join(SECTIONS)})")
    unknown = [part for part in chosen if part not in SECTIONS]
    if unknown:
        raise UsageError(f"unknown section {', '.join(unknown)} (known: {', '.join(SECTIONS)})")
    return chosen


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except KeyboardInterrupt:
        runmod.kill_all()
        sys.stderr.write("\ndeskcheck: interrupted\n")
        return 130
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, sys.stdout.fileno())
            finally:
                os.close(devnull)
        except OSError:
            pass
        return 0
    except Exception as err:  # an unexpected fault must not read as a warning (exit 1)
        runmod.kill_all()
        message = f"internal error: {type(err).__name__}: {err}"
        if "--debug" in (argv if argv is not None else sys.argv[1:]):
            import traceback
            traceback.print_exc()
        wants_json = any(a in ("--json", "-j") for a in (argv if argv is not None else sys.argv[1:]))
        return usage(message + " (run with --debug for the details)", wants_json)


def _main(argv: list[str] | None) -> int:
    parser = build_parser()
    given = list(argv) if argv is not None else sys.argv[1:]
    help_mode, help_overrides, help_width, help_cfg = _scan_help_args(given)
    if help_mode:
        return _show_help(parser, help_mode, help_overrides, help_width, help_cfg)
    wants_json = "--json" in given or "-j" in given
    try:
        args = parser.parse_args(argv)
        sections = parse_sections(args.section)
        disk_filter = parse_disks(args.disk)
    except UsageError as err:
        return usage(str(err), wants_json)
    if args.version:
        print(f"deskcheck {__version__}")
        return 0
    if args.width is not None and args.width < 56:
        return usage("--width must be at least 56 columns", args.json)
    if args.clean and args.free is not None:
        return usage("--clean and --free go one at a time", args.json)
    if args.brief and args.problems:
        return usage("--brief and --problems go one at a time", args.json)
    if os.geteuid() == 0:
        return usage("deskcheck reports on the desktop of a user: run it as that user, not as root", args.json)
    host = Host()
    overrides = {}
    if args.color:
        overrides["general.color"] = args.color
    if args.no_color:
        overrides["general.color"] = "never"
    if args.theme:
        overrides["general.theme"] = args.theme
    if args.unicode:
        overrides["general.unicode"] = args.unicode
    if args.ascii:
        overrides["general.unicode"] = "never"
    if args.all_disks:
        overrides["disks.all_disks"] = True
    try:
        cfg = config.load(host.env, host.home, machine.label(host), explicit=args.config, overrides=overrides)
    except config.ConfigError as err:
        return usage(f"settings: {err}", args.json)
    if args.print_config:
        sys.stdout.write(config.dump(cfg.values))
        return 0
    if args.init_config:
        from deskcheck import doctor
        return doctor.init_config(host)
    style = render.Style.from_env(cfg["general"]["color"], cfg["general"]["theme"], cfg["general"]["unicode"],
                                  sys.stdout, host.env)
    state = make_state(cfg, host)
    if args.doctor:
        from deskcheck import doctor
        return doctor.run(host, cfg, state, style, width=args.width)
    if args.scan_only:
        return scan.refresh(host, cfg, state, quiet=True)
    if disk_filter and (args.clean or args.free is not None or (args.scan and not args.no_scan)):
        try:
            validate_disks(build_context(host, cfg, state, debug=args.debug, disk_filter=disk_filter))
        except UsageError as err:
            return usage(str(err), args.json)
    if args.clean or args.free is not None:
        from deskcheck import savings
        if args.clean and args.yes:
            args.free, args.clean = "all", False
        return savings.act(host, cfg, state, style, clean=args.clean, free=args.free, dry_run=args.dry_run,
                           width=args.width, disk_filter=disk_filter)
    if args.scan and not args.no_scan:
        if not args.quiet and not args.json:
            sys.stderr.write("deskcheck: surveying the folders (this may take a few minutes)...\n")
        scan.refresh(host, cfg, state, quiet=True, wait=600, disk_filter=disk_filter)
    try:
        report, ctx = build_report(host, cfg, state, sections, debug=args.debug, disk_filter=disk_filter)
    except UsageError as err:
        return usage(str(err), args.json)
    if args.notify_test:
        from deskcheck import alerts
        return alerts.test(report, cfg, state, host)
    if not args.quiet:
        if args.json:
            sys.stdout.write(render.json_report(report))
        elif args.problems:
            sys.stdout.write(render.problems_report(report, style, width=args.width))
        elif args.brief:
            sys.stdout.write(render.brief_report(report, style, width=args.width))
        else:
            sys.stdout.write(render.text_report(report, style, width=args.width))
        sys.stdout.flush()
    if args.notify:
        from deskcheck import alerts
        alerts.notify(report, cfg, state, host)
    if not args.no_scan and not args.scan:
        scan.maybe_background(host, cfg, state, interactive=sys.stdout.isatty() and not args.quiet)
    return report.exit_code


def usage(message: str, as_json: bool = False) -> int:
    if as_json:
        sys.stdout.write(render.error_json(message))
    sys.stderr.write(f"deskcheck: {fmt.safe(message)}\n")
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["main", "build_report", "build_context"]
