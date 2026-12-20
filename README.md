<!-- Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology, Abu Dhabi, UAE) -->

# deskcheck

A health report for Linux desktops and laptops. Each time it runs, deskcheck answers five questions: how full is each disk and when will it be full at the present pace; are the cloud sync clients (pCloud, Dropbox, Koofr, Nextcloud and others) running, mounted and in step, and how full are their plans; what can be freed safely, with the exact command for each item; are the drives and the firmware in order; and is anything else wrong with the machine. It is written in Python with its standard library alone, asks for no password, sends nothing over the network unless its settings say so, and never freezes on a cloud drive whose program hangs.

It is the twin, for the machines on a desk, of [vpsusagecheck](https://github.com/dutykh/vpsusagecheck), which watches a server. A brief report, as it prints in a morning routine (this one from a desktop with pCloud and Dropbox, before any setting was written):

```text
deskcheck  ·  ASUS ROG STRIX X870E-H GAMING WIFI7 (desktop)  ·  10:19
────────────────────────────────────────────────────────────────────────────────────────────────
  Disk    /            ━━━━━━━━╸───   72 %  629 GiB / 915 GiB, 239 GiB free
  Disk    /boot/efi    ╸───────────  0.6 %  6.3 MiB / 1.05 GiB, 1.04 GiB free
  Cloud   pCloud       ━━━━━━━─────   58 %  running, drive answers, plan 1.16 TiB / 2 TiB
  Cloud   Dropbox      running, up to date
  Space   reclaimable  8.85 GiB can be freed safely: deskcheck --free all; 4.7 GiB more with
                       your password (deskcheck --clean)
────────────────────────────────────────────────────────────────────────────────────────────────
  ◆ Notice    The desktop search indexer reads the cloud drive ~/pCloudDrive, which can make
              the cloud client download its files (it holds 59,129 file watches on it; 93,740
              files it failed to read are on record).
              $ gsettings set org.freedesktop.Tracker3.Miner.Files ignored-directories "['po', 'CVS', 'core-dumps', 'lost+found', 'pCloudDrive']"
  Overall  NOTICE (exit 0)  ·  2 notices
```

The full report adds the drives, the firmware, the temperatures, every cloud client in detail, the space to free item by item, the largest and fastest-growing folders, the system, the battery of a laptop, the backups, and a summary with one line per check and the thresholds it was held against.

## Contents

[What it checks](#what-it-checks) · [Installation](#installation) · [Usage](#usage) · [Settings](#settings) · [Cloud services](#cloud-services) · [Space to free](#space-to-free) · [Alerts and automation](#alerts-and-automation) · [JSON output](#json-output) · [What deskcheck never does](#what-deskcheck-never-does) · [Troubleshooting](#troubleshooting) · [Development](#development) · [How to cite](#how-to-cite) · [Licence](#licence)

## What it checks

**Disks.** The mounts come from the kernel's own list (`/proc/self/mountinfo`), read as bytes so that any name survives, and each is sorted into a class: a local disk, a removable disk, `/tmp` in memory, a network share, a cloud drive, another FUSE filesystem, the image of a running AppImage, or the pseudo filesystems of the system. Filesystem labels from `/dev/disk/by-label` appear alongside each mount point (such as `/data (work-data)`), and two mounts of one filesystem (btrfs subvolumes, bind mounts) count once. Each mount worth measuring is asked for its size by a small child process with a time limit of 3 seconds, all of them at once; a mount that does not answer is reported as stuck instead of freezing the report, and while the stuck question still waits in the kernel no new one is sent to that mount. Each local disk is held against thresholds of 80, 90 and 95 % (notice, warning, critical), or its own per-disk overrides in `[[disk]]`, with at least a warning below 5 GiB free and a critical verdict below 1 GiB on a large disk; its inodes are judged too, the use of a removable disk is never judged worse than a notice, and the datasets of a ZFS pool, which share its free space, are judged together as the pool. When two or more local data disks are present, the Disks header also summarises their combined free and total space. Expected local mounts listed in `/etc/fstab` (without `noauto` or `x-systemd.automount`) that failed to mount while their device is attached, or disks marked `required = true` in `[[disk]]`, warn immediately; passing `--all-disks` (or setting `[disks] all_disks = true`) also lists attached unmounted partitions and unattached `nofail` entries from `/etc/fstab`. A cloud drive that does not answer is critical; a network share, another FUSE mount or a removable disk that does not answer gives a warning.

**The forecast.** Each run records one measurement per disk (at most one every ten minutes) and fits a straight line by least squares to the measurements of the last seven days, so the runs need no regular spacing:

```text
           k Σ xᵢ yᵢ − Σ xᵢ Σ yᵢ                         F
   b  =  ─────────────────────────,        T_full  =  ───     (when b > 0)
             k Σ xᵢ² − (Σ xᵢ)²                           b
```

Here `xᵢ` is the time of measurement `i` in days, `yᵢ` the bytes in use, `k ⩾ 3` the number of measurements, which must span at least 36 hours and show at least 1 GiB of growth, `F` the free space now and `T_full` the number of days left; fewer than 30, 14 and 3 days give a notice, a warning and a critical verdict. The line is computed in its centred form, Σ (xᵢ − x̄)(yᵢ − ȳ) / Σ (xᵢ − x̄)², which keeps its accuracy whatever the size of the numbers. Working on the bytes in use rather than on the percentage keeps the forecast right when a disk is enlarged. A second test compares the newest measurement with the one nearest to 24 hours before (accepted between 18 and 36 hours) and warns when that pace would fill the disk within three days, a burst the week's line would smooth away. The same history and forecast apply to the plans of the cloud services.

![The forecast on a simulated disk of 500 GiB filling by 3 GiB a day: the measurements of one week, the least-squares line, its continuation to the size of the disk, the free space and the pace of the last day.](docs/forecast.svg)

The figure shows the forecast on a simulated disk of 500 GiB filling by 3 GiB a day, measured at the irregular times of someone who runs deskcheck each morning and now and then in the afternoon; the line fitted by deskcheck's own code gives 2.99 GiB a day and a full disk in about 21 days. It is drawn by [docs/forecast_figure.py](docs/forecast_figure.py).

**Drives and temperatures.** The drives are read through UDisks2, the disk service of the desktop, which needs no password: for an NVMe drive the critical-warning flags, the wear in percent, the spare capacity against its threshold, the media errors, the temperature against the drive's own limits, the hours of power and the data written; for a SATA drive its SMART verdict, bad sectors and temperature, read from its properties so that the drive is never woken. The sensors of the kernel give the temperatures of the processor, the graphics, the memory and the board; absurd readings (a sensor with no probe fitted reads −61 °C) are discarded, and a temperature warns only near the sensor's own critical limit (5 °C below it, critical at it), or from 105 °C for a sensor that states none. A processor at its own limit slows itself down to stay there, so for a processor the approach is a notice and the limit a warning; recent processors run at 95 °C under load by design.

**Firmware.** The version and date of the BIOS come from the firmware tables the kernel shows in `/sys/class/dmi/id`, readable without a password; a BIOS older than a year gives a notice, a reminder to look at the maker's site, since many makers of boards publish their BIOS there and nowhere else. The firmware service of Linux, fwupd, knows the updates that makers publish on the LVFS; deskcheck reads them from its local list (`fwupdmgr get-updates --json`, which needs no network and asks no question), with a warning for an update its maker marks as high or critical or that mends a security fault and a notice for the others, and says when that list has not been refreshed for a month (`fwupdmgr refresh`). Installing the updates stays with `fwupdmgr update`.

**Cloud services.** Each client is checked in the way it allows: whether it runs, whether its drive or folder is there and answers, whether it is in step, and how full its plan is. The section [Cloud services](#cloud-services) says how each one is read.

**The search indexer and file watches.** Since its version 3.11 the GNOME indexer indexes the whole home folder, and with it a cloud drive mounted there: it opens every file to read its text, which makes the cloud client download it, and it holds file watches on the drive. The report says so, with the evidence (its watches on the drive, the files it failed to read) and the one setting that stops it. Sync clients and editors rely on file watches; the report counts the watches and watch instances of the user's programs against the limits of the kernel and names the programs that hold the most.

**Space to free and folders.** What can be freed is listed in three kinds, safe, needing a password, and for a person to judge (see [Space to free](#space-to-free)), including per-disk FreeDesktop Trash folders (`.Trash-<uid>` and sticky `.Trash/<uid>`) on secondary local disks. A survey of the folders, run at the lowest priority with a time limit and kept for twelve hours, names the largest folders as a person would name them (grouped by disk with per-disk bars when several local disks are surveyed), the folders that grew since the survey of a week ago, and big files left untouched for half a year.

**System, battery, backups.** Memory, swap (swap in memory, zram, is not judged), the load (data only unless thresholds are set, since a long computation keeps a desktop busy by design), a restart that an update asks for, services that failed (of the system and of the user), the clock's synchronisation, the updates waiting (counted from the local package lists of Ubuntu, without the network), and large deleted files still held open. A laptop's battery shows its health, the full charge against the charge it was designed for, and its cycles. Backups are described in the settings with the trace each leaves, and each is judged by the age of its newest trace.

## Installation

It needs Linux and Python 3.11 or newer, and nothing else to run; it is tested with Python 3.12 and 3.14 on Ubuntu 26.04. Install it with pipx or uv:

```bash
pipx install git+https://github.com/dutykh/deskcheck
uv tool install git+https://github.com/dutykh/deskcheck
```

From a clone, an editable install makes a `git pull` the whole update:

```bash
git clone https://github.com/dutykh/deskcheck ~/deskcheck
uv tool install --editable ~/deskcheck
```

The checks use the programs of a usual desktop when they are there, and say so when one is missing (`deskcheck --doctor` lists them):

| Program | What it gives |
|---|---|
| `busctl` (systemd) | the health of the drives through UDisks2 |
| `fwupdmgr` (fwupd) | the firmware updates known to the firmware service |
| `systemctl`, `timedatectl` | failed services, the clock's synchronisation |
| `gsettings` | the settings of the GNOME search indexer |
| `du`, `find`, `nice`, `ionice` | the survey of the folders, at the lowest priority |
| `/usr/lib/update-notifier/apt-check` | the updates waiting, on Ubuntu |
| `snap`, `journalctl`, `apt-get`, `flatpak` | the space that needs a password to free |
| `gio`, `uv`, `pnpm`, `npm`, `conda`, `go` | the clean-ups of the safe items |
| `tg-ping`, `notify-send` | alerts on Telegram or on the desktop |

## Usage

| Command | What it does |
|---|---|
| `deskcheck` | the full report |
| `deskcheck --brief` | a dozen lines: each disk, each cloud, the space to free, every problem |
| `deskcheck --problems` | only what needs attention, with the overall verdict (`-p`) |
| `deskcheck --json` | the same facts for other programs |
| `deskcheck --section disks,clouds` | only some sections: disks, drives, firmware, sensors, clouds, space, folders, system, battery, backups |
| `deskcheck --disk /data` | only these disks, by mount point, filesystem label or device (comma-separated or repeated), scoped across disks, drives, space, folders and `--scan` |
| `deskcheck --all-disks` | also inspect unmounted partitions on attached drives and unmounted `/etc/fstab` entries |
| `deskcheck --width 100` | width of the report in columns (default: terminal width) |
| `deskcheck --theme dark` | colour palette: `auto` (default), `dark` (Tokyo Night Moon), `light` (Tokyo Night Day and paper), `universal` or `ansi` |
| `deskcheck --ascii` | pure ASCII borders, gauges and status symbols (`--unicode=auto`, `always` or `never`) |
| `deskcheck --scan` | survey the folders now, before the report |
| `deskcheck --clean` | offer the clean-ups one at a time, asking before each |
| `deskcheck --free list` | the safe items and their names |
| `deskcheck --free all`, `--free NAMES` | free the safe items, or the named ones, without questions |
| `deskcheck --free all --dry-run` | say what would be freed, and free nothing |
| `deskcheck --notify` | send an alert when something new needs attention |
| `deskcheck --notify-test` | send a test message with the state of the machine |
| `deskcheck --doctor` | what this machine offers to the checks, and its label |
| `deskcheck --print-config` | the settings in force, as TOML |
| `deskcheck --init-config` | write a commented example settings file |
| `deskcheck --help` | full styled command reference (adapts to theme, terminal width and pipes) |
| `deskcheck -h` | compact plain-text summary in pure ASCII |

Colour and Unicode box drawing are used automatically only when stdout is an interactive terminal (Unicode also checks for a UTF-8 locale), never under `NO_COLOR` or `TERM=dumb`, unless `--color=always` or `--unicode=always` asks for them; redirecting to a log file or piping produces clean plain ASCII text. Under `--theme=auto`, `COLORFGBG` selects the `light` palette on a light terminal background and the `dark` Tokyo Night Moon palette otherwise, degrading smoothly from 24-bit truecolor to hand-matched 256-colour (SSH and tmux) and 16-colour ANSI. The exit code follows the monitoring convention, so that scripts and timers can act on it without reading the text:

| Code | Meaning |
|---|---|
| 0 | nothing crossed a warning threshold (notices included) |
| 1 | at least one warning |
| 2 | at least one critical problem |
| 3 | a mistake in the command or in the settings |

## Settings

Without settings, deskcheck finds by itself what the machine has. The settings are needed to change a threshold, to describe a service it cannot find, to name the backups, to mark a finding as known, or to send alerts. They live in `~/.config/deskcheck/config.toml` (or the file named by `DESKCHECK_CONFIG`); `deskcheck --init-config` writes a commented example, [src/deskcheck/config.example.toml](src/deskcheck/config.example.toml), where every setting is shown with its default. Precedence, lowest to highest: the defaults, the file, the table of the file for this machine, the environment variables, the options of the command. Every setting of a section can be given as an environment variable `DESKCHECK_SECTION__KEY`:

```bash
DESKCHECK_DISKS__WARNING_PCT=85 deskcheck --brief
```

An unknown key, a wrong type or a value out of range stops the run with exit code 3 and a message naming the key, and thresholds that must rise together are checked to do so. A short file, for instance, describes a cloud drive reached by rclone, a folder kept on purpose, a backup, alerts on Telegram, and a finding accepted:

```toml
[[disk]]
mount = "/data"
label = "work-data"
notice_pct = 85
warning_pct = 92
required = true

[[cloud]]
name = "Koofr"
kind = "command"
quota_command = ["rclone", "about", "koofr:", "--json"]

[[keep]]
path = "~/.cache/huge-dataset"
note = "the working copy of the dataset"

[[backup]]
name = "home to the USB disk"
path = "/media/me/Backup/home"
max_age_hours = 36

[notify]
preset = "tg-ping"

[[ack]]
key = "indexer.cloud:*"
reason = "the indexer may read the cloud drive"
level = "notice"
```

**Machines.** One settings file can serve several machines, even machines that share a host name: settings for one machine alone go in a table named after its label, `[machine."0123456789abcdef"]`, with an optional `name` shown in the reports. Its single settings replace those of the file, and its lists (`[[machine."0123456789abcdef".backup]]`, and likewise `disk`, `cloud`, `keep` and `ack`) are added to those of the file. The label is drawn from the system's machine identifier with a key of deskcheck's own, as systemd recommends for identifiers used by applications, so that the identifier itself is never shown; `deskcheck --doctor` prints it with the header of its table.

**Known findings.** A finding marked `[[ack]]` (its key, or a shell pattern of keys, and a reason) stays in the report as known but changes neither the exit code nor the alerts, until its optional date `until` passes or it grows worse than the `level` accepted. The keys have the form `check.aspect:subject`, such as `disks.usage:/`, `cloud.mount:~/pCloudDrive` or `system.unit:cups.service`; `deskcheck --json` shows them.

## Cloud services

A client is found by itself when its program runs or starts with the session (an entry in `~/.config/autostart`); the settings may add any other with `[[cloud]]`, or switch one off with `enabled = false`.

| Client | How it is read | Tested on a real installation |
|---|---|---|
| pCloud | its program `pcloud.bin`; its drive (the FUSE mount of source `pCloud.fs`, at `~/pCloudDrive` by default) present and answering, the size of that mount being the plan of the account; login problems and offline spells in its log since the client started, a request for a login being met once the drive has started after it; its cache | yes |
| Dropbox | its program, through its pid file; its status asked through its local socket (`~/.dropbox/command_socket`) with read-only questions only; the time of its last synchronised file; the size of its folder on the disk, and the conflicted copies in it | yes |
| A plan reached by a program | `kind = "command"`: a `quota_command` printing JSON with `used` and `total` in bytes, as `rclone about REMOTE: --json` does; its forecast | yes |
| Koofr, Nextcloud, ownCloud, MEGA, OneDrive, Insync, Syncthing, Maestral | ready-made descriptions: the names of their programs, their usual folder, a status command where the client has one (`insync get_status`, `maestral status`), and the names of their conflicted copies, counted when the settings name the folder | no |
| rclone, google-drive-ocamlfuse, onedriver | their mounts, recognised by type, asked whether they answer | no |
| Any other | `kind = "generic"`: `processes`, `folder`, `mount`, `status_command`, `quota_command`, `caches`, `conflicts` | |

A pCloud client fails to start its drive about once a day in its own log even when the drive comes up, so such lines count only while the drive is missing; login problems and offline spells count only after the client last started. The log keeps errors only and says nothing of a good login, so deskcheck reads when the kernel made the connection of the drive (the folder `/sys/fs/fuse/connections/N` of the control filesystem of FUSE, stamped when the connection is made and served by the kernel, so that reading it cannot hang): a client starts its drive only after it has logged in, so a request for a login that the drive started after is met, and the report says so. A machine whose control filesystem does not tell is judged as before. The Dropbox daemon is asked `get_dropbox_status`, `needs_link`, `icon_overlay_file_status` and `get_ignore_set` and nothing else, since some of its commands whose names sound harmless change things on the server. Conflicted copies are counted during the survey of the folders, in the folders that live on the disk, never by walking a cloud drive.

## Space to free

Each item is sized by what freeing it would really give back: a file with several hard links (the caches of uv, pnpm and conda link their files into environments) frees nothing, so only files with a single link count, by the blocks they occupy.

| Kind | Items | What deskcheck does |
|---|---|---|
| safe | the Trash of the home folder and of any secondary local disk, the thumbnails, the caches of pip, uv, pnpm, npm, yarn, node-gyp, Go, Cargo and conda, the Julia files compiled for versions no longer installed | `--free` frees them without questions, `--clean` asks before each |
| needs your password | old snap revisions, the system journal beyond 200 MiB, the packages kept by apt, packages no longer needed | shown with the exact command; only `--clean` runs it, after asking, and sudo asks for the password; `--free` refuses it |
| for you to judge | the caches of the browsers, Chrome's on-device language model, the database of the search indexer, unused Flatpak runtimes, large old downloads | listed, never touched |
| kept | the folders the settings mark with `[[keep]]`, with everything inside them | shown among the largest folders with their note, never offered |

Every clean-up goes through a fixed table of actions; no stored text of a command is ever run. A folder is removed only when its path has one of a few known shapes (such as `~/.cache/pip`), is not a link, and belongs to the user.

## Alerts and automation

With `--notify`, deskcheck sends a message when something new needs attention, at the level set by `[notify] min_level` (warning by default), then a reminder once a day while it lasts, and an all-clear once it is solved. A problem counts as new when it was not told before or when its level rose; a level that falls is remembered silently; and a value that hovers at a threshold does not come and go, since a level is kept until the value falls a margin below its threshold. The memory moves on only when a message was delivered, so that a failed delivery is tried again at the next run, and nothing is sent when the memory cannot be written (a full disk), since every run would then repeat the message. A run limited to some sections with `--section` neither clears nor forgets the problems of the others. Messages go through a preset, `tg-ping` (Telegram, through [tg-ping](https://github.com/dutykh/tg-ping)) or `notify-send` (the desktop), or through any command given as a list of words, run without a shell, with the placeholders `{subject}`, `{level}`, `{kind}`, `{machine}`, `{label}` and `{body}`; the body also arrives on its standard input:

```toml
[notify]
preset = "command"
command = ["ntfy", "publish", "--title", "{subject}", "mytopic", "{body}"]
```

In a morning routine, after the updates, a line such as this one prints the brief report and alerts only on problems:

```bash
command -v deskcheck >/dev/null && nice -n 15 deskcheck --brief --notify
```

For a watch between mornings, [contrib/systemd](contrib/systemd) holds a user service and timer that run `deskcheck --notify --quiet` every hour and catch up after a laptop slept; their header says how to install them. The survey of the folders refreshes itself in the background after a report in a terminal when it is older than twelve hours, on mains power only; `--no-scan` prevents it.

## JSON output

`deskcheck --json` writes one object with a schema number (1), the version, the time, the machine (model, chassis, operating system, kernel, uptime, label), the overall status and exit code, every finding with its key, level, message, hint, command and whether it is accepted, the summary lines, and one object per section with the measured values (`sections.disks.filesystems`, `sections.clouds.clients`, `sections.space.items`, and so on). Every string is valid text and every number finite, so the output always parses; a mistake in the settings still writes an object with `"status": "unknown"` and the error.

## What deskcheck never does

It never asks for a password, except through sudo when you choose a clean-up that needs one in `--clean`. It never sends anything over the network, except the commands its settings name (a quota command, an alert). It never reads credentials, tokens or the databases a client holds locked. It never walks a cloud drive or a network share, and never makes a system call on a path whose mount may hang. It never deletes anything outside its fixed table of actions, and never runs as root: it reports on the desktop of a user.

## Troubleshooting

**A mount is reported as not answering.** The program serving it hangs, or the network is down. While the question deskcheck asked still waits in the kernel, no new one is sent; the report says since when. A dead FUSE mount (its program stopped) is reported with the command that unmounts it, `fusermount3 -uz`, which deskcheck never runs itself.

**The drives show no health data.** UDisks2 is not running, or `busctl` is missing; `deskcheck --doctor` says which. Some USB enclosures pass no SMART data at all.

**The search indexer reads a cloud drive.** The remedy the report gives adds the name of the drive's folder to `ignored-directories` of `org.freedesktop.Tracker3.Miner.Files`; the setting takes folder names, not paths. To keep the indexer as it is, mark the finding as known with `[[ack]]`.

**File watches run short.** Raise the limit of the kernel (this needs your password); the report gives the command, which writes `/etc/sysctl.d/60-inotify.conf`.

**No alert arrives.** Run `deskcheck --notify-test`, which sends a test message and says whether it was delivered. Alerts need a state folder that can be written, since without one they would repeat at every run. Under a systemd user unit, `~/.local/bin` is not on the PATH; deskcheck adds it when it looks for programs.

## Development

```bash
git clone https://github.com/dutykh/deskcheck && cd deskcheck
uv run --group dev pytest            # the tests
ruff check src tests                 # the style
uv run --group figure python docs/forecast_figure.py   # the figure of this README
```

The tests, 170 of them (three read the machine itself and run with `uv run --group dev pytest -m realmachine`), check the mount list read correctly (spaces, escapes, names that are not valid text, btrfs subvolumes, cloud, network, AppImage and duplicate mounts); filesystem labels decoded from `/dev/disk/by-label`, `/etc/fstab` missing-mount warnings, unmounted partition discovery through UDisks2 and sysfs fallback, per-disk `[[disk]]` thresholds and scan policies, `--disk` and `--all-disks` filtering with partial-run alert preservation, per-disk folder grouping, partial survey merging, and per-disk FreeDesktop Trash discovery and symlink refusal; a mount that never answers reported within its time limit while the other answers are kept, a probe that survives its kill written down, and no new question sent to a mount still stuck; the survey split down to a stuck mount however deep it lies, a backup on a share looked at by a child process and multiple remote backups probed in parallel; a sleeping SATA drive raising nothing, the datasets of a ZFS pool judged together, and inode warnings shown on their disk rows; the BIOS judged by its age, and the firmware updates by what their makers say of them; the forecast exact on a disk filling 1 GiB a day, silent before three measurements over 36 hours, and the 24-hour pace taken only from a measurement 18 to 36 hours old; Dropbox's status read from a fake socket that speaks its protocol, with its refusals and silences; pCloud's log read only since the client started, and a request for a login counted only until the drive started after it, to the whole second of the log; file watches aggregated by program name and identical memory sensors deduplicated; the drives, sensors and battery read from sample files; the space to free counting only files that no environment shares, ignoring sparse apparent sizes, and no clean-up following a link; the settings refused with the key named (a file that is not text, out-of-order load thresholds and absurd numbers included), and their precedence; the alerts sent once, reminded after a day, closed by an all-clear, kept when a delivery fails, filled in one pass without double expansion, and untouched by a run of some sections; the JSON valid on awkward names; all four colour palettes across truecolor, 256-colour and 16-colour terminals, automatic light-background detection, width bounds and pure-ASCII fallback when piped; and the exit codes 0, 1, 2 and 3.

The code lives in `src/deskcheck`: `cli.py` (the command), `model.py` (findings and verdicts), `run.py` and `probe.py` (programs and filesystem questions under deadlines), `mounts.py`, `procs.py`, `config.py`, `history.py` (the forecast), `alerts.py`, `theme.py` (palettes, terminal depth and glyphs), `render.py`, `scan.py` (the survey), `savings.py` (the space to free), and one module per check in `checks/`.

## How to cite

The citation file [CITATION.cff](CITATION.cff) lets GitHub show the reference through the button "Cite this repository" of the repository page.

## Licence

GNU Lesser General Public License, version 2.1 or later; see [LICENSE](LICENSE). Written by Dr. Denys Dutykh, Mathematics Department, Khalifa University of Science and Technology, Abu Dhabi, UAE.

https://github.com/dutykh/deskcheck
