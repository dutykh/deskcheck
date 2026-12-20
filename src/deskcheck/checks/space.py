# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The sections Space to free and Folders of the report.

Sizes come from the last survey of the folders when there is one (the survey measures each
item fully, at low priority); without one, each item is measured within a small time budget
and marked as a lower bound when the budget ran out.
"""

from __future__ import annotations

import os

from deskcheck import fmt, savings, scan
from deskcheck.model import Level, Row, Section, SummaryLine
from deskcheck.mounts import device_name, matches_disk_spec

MIB = 1 << 20
GIB = 1 << 30


def _kept(ctx) -> list[tuple[str, str]]:
    return [(fmt.expand_home(k["path"], ctx.host.home), k["note"]) for k in ctx.cfg["keep"]]


def _matches_disk(ctx, path: str | None) -> bool:
    if not ctx.disk_filter:
        return True
    mount = ctx.mounts.locate(path or "/")
    if mount is None:
        return False
    dev = device_name(ctx.host, mount)
    return any(
        matches_disk_spec(
            spec,
            point=mount.path,
            display=ctx.display(mount.point),
            label=mount.label,
            device=f"/dev/{dev}" if dev else "",
        )
        for spec in ctx.disk_filter
    )


def check(ctx) -> Section:
    cfg = ctx.cfg["space"]
    section = Section("space", "Space to free")
    summary = SummaryLine("Reclaimable", ("space.",), "")
    section.summary = [summary]
    if not cfg["enabled"]:
        summary.state, summary.text = "off", "switched off in the settings"
        return section
    kept = [path for path, _note in _kept(ctx)]
    survey = ctx.shared.get("scan")
    known = (survey or {}).get("savings") or {}
    where = ctx.mounts.touchable
    items = [
        i for i in savings.safe_items(ctx.host, where, mounts=ctx.mounts) + savings.review_items(ctx.host, where)
        if not savings.under(i.path, kept)
    ]
    if ctx.disk_filter:
        items = [i for i in items if _matches_disk(ctx, i.path)]
    for item in items:
        entry = known.get(item.id)
        if entry and entry.get("bytes") is not None:
            item.size, item.complete = int(entry["bytes"]), bool(entry.get("complete", True))
    savings.measure([i for i in items if i.size is None], budget=0.6)
    pwd_items = savings.password_items(ctx.host, lambda argv, timeout, **kw: ctx.run(argv, timeout, **kw),
                                       cfg["journal_keep_mib"])
    if ctx.disk_filter:
        pwd_items = [i for i in pwd_items if _matches_disk(ctx, "/var") or _matches_disk(ctx, "/")]
    items += pwd_items
    minimum = cfg["min_mib"] * MIB
    shown = [i for i in items if (i.size is None and i.id == "flatpak") or (i.size or 0) >= minimum]
    order = {"safe": 0, "password": 1, "review": 2}
    shown.sort(key=lambda i: (order[i.kind], -(i.size or 0)))
    safe_total = sum(i.size or 0 for i in shown if i.kind == "safe")
    password_total = sum(i.size or 0 for i in shown if i.kind == "password")
    review_total = sum(i.size or 0 for i in shown if i.kind == "review")
    for item in shown:
        size = "?" if item.size is None else fmt.size(item.size) + ("" if item.complete else " or more")
        more = []
        if item.kind == "safe":
            text = f"{item.title}  (deskcheck --free {item.id})"
        else:
            text = item.title
            if item.command:
                more.append(f"$ {item.command}")
        if item.note:
            more.append(item.note)
        section.rows.append(Row(None, size, text, more, tag=item.kind, align_label="right", group=item.kind))
    downloads = savings.old_downloads(ctx.host.home, cfg["downloads_days"], cfg["downloads_min_mib"], ctx.now,
                                      where=where)
    if ctx.disk_filter:
        downloads = [d for d in downloads if _matches_disk(ctx, d["path"])]
    if downloads:
        total = sum(d["size"] for d in downloads)
        review_total += total
        section.rows.append(Row(None, fmt.size(total), f"large downloads older than {cfg['downloads_days']:g} days",
                                [f"{fmt.size(d['size'])}  {ctx.display(d['path'])}" for d in downloads],
                                tag="review", align_label="right", group="review"))
    for path, note in _kept(ctx):
        if ctx.disk_filter and not _matches_disk(ctx, path):
            continue
        size = ((survey or {}).get("dirs") or {}).get(path)
        if size is not None:
            section.rows.append(Row(None, fmt.size(size * 1024), ctx.display(path) + (f": {note}" if note else ""),
                                    tag="kept", align_label="right", group="kept"))
    totals = []
    if safe_total:
        totals.append(f"{fmt.size(safe_total)} safe")
    if password_total:
        totals.append(f"{fmt.size(password_total)} password")
    if review_total:
        totals.append(f"{fmt.size(review_total)} review")
    section.meta = " · ".join(totals)
    level = Level.OK
    if safe_total >= cfg["notice_gib"] * GIB:
        level = Level.NOTICE
        section.add("space.reclaimable", Level.NOTICE,
                    f"{fmt.size(safe_total)} can be freed without a password.",
                    hint="deskcheck --free list names the items; deskcheck --clean asks before each.",
                    command="deskcheck --free all")
    section.data = {"items": [i.to_json(ctx.host.home) for i in shown],
                    "safe_bytes": safe_total, "password_bytes": password_total,
                    "downloads": [{"path": ctx.display(d["path"]), "bytes": d["size"], "mtime": d["mtime"]}
                                  for d in downloads],
                    "measured_by_survey": bool(known)}
    summary.text = (f"{fmt.size(safe_total)} safe to free, {fmt.size(password_total)} more with your password "
                    f"(notice from {cfg['notice_gib']:g} GiB)")
    if safe_total or password_total:
        brief = f"{fmt.size(safe_total)} can be freed safely"
        if safe_total >= 64 * MIB:
            brief += ": deskcheck --free all"
        if password_total:
            brief += f"; {fmt.size(password_total)} more with your password (deskcheck --clean)"
        section.brief.append(Row(level, "reclaimable", brief, key="space.reclaimable"))
    if not survey:
        section.notes.append("sizes measured quickly; the survey of the folders gives the exact ones")
    return section


def _root_disk_info(ctx, root: str) -> tuple[str, str]:
    """Return ``(disk_display, fs_label)`` for a surveyed root."""
    mount = ctx.mounts.locate(root)
    if mount is not None:
        return ctx.display(mount.point), mount.label
    return ctx.display(root), ""


def _owner_root(path: str, roots: tuple[str, ...]) -> str | None:
    best: str | None = None
    for root in roots:
        clean = root.rstrip("/") or "/"
        if path == clean or (clean == "/" and path.startswith("/")) or path.startswith(clean + "/"):
            if best is None or len(clean) > len(best.rstrip("/") or "/"):
                best = root
    return best


def folders(ctx) -> Section:
    cfg = ctx.cfg["scan"]
    section = Section("folders", "Folders")
    summary = SummaryLine("Folders", ("folders.",), "")
    section.summary = [summary]
    if not cfg["enabled"]:
        summary.state, summary.text = "off", "switched off in the settings"
        return section
    survey = ctx.shared.get("scan")
    if not survey:
        summary.state, summary.text = "n/a", "no survey yet"
        section.notes.append("no survey of the folders yet: deskcheck --scan runs one now "
                             "(a quiet one also starts by itself after a report in a terminal)")
        return section
    finished = survey.get("finished")
    age = scan.age_hours(survey, ctx.now)
    all_roots = tuple(survey.get("roots") or ())
    if ctx.disk_filter:
        active_roots = tuple(r for r in all_roots if _matches_disk(ctx, r))
    else:
        active_roots = all_roots
    raw_dirs = {path: kib * 1024 for path, kib in (survey.get("dirs") or {}).items()}
    if ctx.disk_filter:
        dirs = {p: s for p, s in raw_dirs.items() if _owner_root(p, active_roots) is not None}
    else:
        dirs = raw_dirs
    minimum = cfg["top_min_mib"] * MIB
    kept = dict(_kept(ctx))

    # Group roots and surveyed directories by disk mount so multi-disk systems show each disk cleanly.
    disk_order: list[str] = []
    disk_labels: dict[str, str] = {}
    disk_roots_map: dict[str, list[str]] = {}
    for root in active_roots:
        disk_disp, fs_lbl = _root_disk_info(ctx, root)
        if disk_disp not in disk_roots_map:
            disk_order.append(disk_disp)
            disk_labels[disk_disp] = fs_lbl
            disk_roots_map[disk_disp] = []
        disk_roots_map[disk_disp].append(root)

    disk_dirs_map: dict[str, dict[str, float]] = {d: {} for d in disk_order}
    for path, size in dirs.items():
        owner = _owner_root(path, active_roots)
        if owner is not None:
            d, _lbl = _root_disk_info(ctx, owner)
            disk_dirs_map.setdefault(d, {})[path] = size
        elif disk_order:
            disk_dirs_map[disk_order[0]][path] = size

    when_text = fmt.when(float(finished), ctx.now) if finished else "unknown time"
    section.meta = (f"survey of {when_text}"
                    + ("" if survey.get("status") == "complete" else f" ({survey.get('status')})")
                    + (f" · {fmt.duration(age * 3600)} old" if age and age >= 1 else ""))

    if ctx.disk_filter and not active_roots:
        summary.state = "n/a"
        summary.text = "selected disk not in the last survey"
        section.notes.append("the last survey did not cover the selected disk: run deskcheck --scan --disk "
                             + ",".join(ctx.disk_filter))
        section.data = {"survey": {"finished": finished, "status": survey.get("status"), "roots": []},
                        "largest": [], "by_disk": {}, "grew": [], "old_files": []}
        return section

    largest: list[dict] = []
    by_disk: dict[str, list[dict]] = {}
    multi_disk = len(disk_order) > 1
    per_disk_top = max(min(cfg["top"], 5), cfg["top"] // len(disk_order)) if multi_disk else cfg["top"]

    if multi_disk:
        for disk_disp in disk_order:
            d_dirs = disk_dirs_map.get(disk_disp, {})
            d_roots = tuple(disk_roots_map[disk_disp])
            chosen = select(d_dirs, minimum, per_disk_top, d_roots)
            disk_entries: list[dict] = []
            max_size = max((s for _p, s in chosen), default=0.0)
            fs_lbl = disk_labels.get(disk_disp, "")
            for path, size in chosen:
                note = next((n or "kept on purpose" for k, n in kept.items() if savings.under(path, [k])), None)
                text = ctx.display(path) + (f"  (kept: {note})" if note else "")
                share = 100.0 * size / max_size if max_size > 0 else 0.0
                section.rows.append(Row(
                    None, fmt.size(size), text, tag="largest", align_label="right",
                    group=f"largest:{disk_disp}", meter=(share, None),
                    extra={"kept": bool(note), "disk": disk_disp, "disk_label": fs_lbl},
                ))
                entry = {"path": ctx.display(path), "bytes": size, "kept": note, "disk": disk_disp}
                largest.append(entry)
                disk_entries.append(entry)
            by_disk[disk_disp] = disk_entries
    else:
        chosen = select(dirs, minimum, cfg["top"], active_roots)
        disk_disp = disk_order[0] if disk_order else ""
        max_size = max((s for _p, s in chosen), default=0.0)
        disk_entries = []
        for path, size in chosen:
            note = next((n or "kept on purpose" for k, n in kept.items() if savings.under(path, [k])), None)
            text = ctx.display(path) + (f"  (kept: {note})" if note else "")
            share = 100.0 * size / max_size if max_size > 0 else 0.0
            section.rows.append(Row(None, fmt.size(size), text, tag="largest", align_label="right", group="largest",
                                    meter=(share, None), extra={"kept": bool(note)}))
            entry = {"path": ctx.display(path), "bytes": size, "kept": note}
            if disk_disp:
                entry["disk"] = disk_disp
            largest.append(entry)
            disk_entries.append(entry)
        if disk_disp:
            by_disk[disk_disp] = disk_entries

    before = scan.snapshot_before(ctx.state, ctx.now, ctx.cfg["disks"]["trend_days"])
    growth = []
    if before and before.get("finished"):
        old = {p: kib * 1024 for p, kib in (before.get("dirs") or {}).items()}
        changes = {p: size - old[p] for p, size in dirs.items() if p in old and size > old[p]}
        since = fmt.when(float(before["finished"]), ctx.now)
        if multi_disk:
            grew_picks: list[tuple[str, float]] = []
            for disk_disp in disk_order:
                d_changes = {p: c for p, c in changes.items() if p in disk_dirs_map.get(disk_disp, {})}
                grew_picks.extend(select(d_changes, 256 * MIB, 3, tuple(disk_roots_map[disk_disp])))
            grew_picks.sort(key=lambda x: -x[1])
            grew_picks = grew_picks[: max(5, 3 * len(disk_order))]
        else:
            grew_picks = select(changes, 256 * MIB, 5, active_roots)
        for path, change in grew_picks:
            section.rows.append(Row(None, "+" + fmt.size(change), f"{ctx.display(path)} since {since}",
                                    tag="grew", align_label="right", group="grew"))
            growth.append({"path": ctx.display(path), "bytes": change, "since": before["finished"]})
        fresh = [(p, s) for p, s in dirs.items() if p not in old and os.path.dirname(p) in old and s >= minimum]
        for path, size in sorted(fresh, key=lambda x: -x[1])[:3]:
            section.rows.append(Row(None, fmt.size(size), f"{ctx.display(path)} (new since {since})",
                                    tag="new", align_label="right", group="new"))
    old_files = list(survey.get("bigfiles") or [])
    if ctx.disk_filter:
        old_files = [item for item in old_files if _matches_disk(ctx, item.get("path"))]
    for item in old_files:
        section.rows.append(Row(None, fmt.size(item["size"]), f"{ctx.display(item['path'])}, untouched since "
                                f"{fmt.when(item['mtime'], ctx.now)}",
                                tag="old file", align_label="right", group="old file"))
    section.data = {"survey": {"finished": finished, "status": survey.get("status"),
                               "roots": [ctx.display(r) for r in active_roots]},
                    "largest": largest, "by_disk": by_disk, "grew": growth,
                    "old_files": [{"path": ctx.display(i["path"]), "bytes": i["size"], "mtime": i["mtime"]}
                                  for i in old_files]}
    if multi_disk:
        tops = [f"{entries[0]['path']} {fmt.size(entries[0]['bytes'])} ({d})"
                for d, entries in by_disk.items() if entries]
        summary.text = (f"largest {', '.join(tops)}" if tops else "nothing large") + f"; survey of {when_text}"
    else:
        lead = f"largest {largest[0]['path']} {fmt.size(largest[0]['bytes'])}" if largest else "nothing large"
        summary.text = f"{lead}; survey of {when_text}"
    return section


def select(sizes: dict[str, float], minimum: float, top: int, roots: tuple[str, ...] = (),
           crowd: int = 8, share: float = 0.10) -> list[tuple[str, float]]:
    """The folders worth naming, as a person would name them.

    From the deepest up, a folder is named when it is large enough and less than half of it is
    already named through its subfolders. A folder whose named subfolders are many (``crowd``
    or more) and each small beside it (under ``share`` of it), such as a cache spread over
    hundreds of buckets, is named itself instead of them. A name then climbs to a parent that
    holds hardly anything else (under 1 % and 50 MiB more), so that the list says
    ~/.npm rather than ~/.npm/_cacache/content-v2. The roots of the survey are never named.
    """
    covered: dict[str, float] = {}
    children: dict[str, list[str]] = {}
    shown: set[str] = set()
    for path in sorted(sizes, key=lambda p: (-p.count("/"), p)):
        value = sizes[path]
        mine = children.get(path, [])
        if len(mine) >= crowd and all(sizes[k] < share * value for k in mine) and path not in roots:
            for kid in mine:
                shown.discard(kid)
            visible = value >= minimum
        else:
            visible = value >= minimum and covered.get(path, 0.0) < value / 2 and path not in roots
        if visible:
            shown.add(path)
        parent = os.path.dirname(path)
        if parent != path:
            covered[parent] = covered.get(parent, 0.0) + (value if visible else covered.get(path, 0.0))
            if visible:
                children.setdefault(parent, []).append(path)
    named: dict[str, float] = {}
    for path in shown:
        name = path
        while True:
            parent = os.path.dirname(name)
            if parent == name or parent not in sizes or parent in roots:
                break
            extra = sizes[parent] - sizes[name]
            if extra > 0.01 * sizes[parent] or extra > 50 * MIB:
                break
            name = parent
        named[name] = sizes[name]
    return sorted(named.items(), key=lambda x: -x[1])[:top]
