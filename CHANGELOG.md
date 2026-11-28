<!-- Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology, Abu Dhabi, UAE) -->

# Changelog

## 1.1.0, 28 November 2026

A section Firmware joins the report. It gives the version and date of the BIOS, read from the firmware tables without a password, with a notice when the BIOS is older than a year (setting `bios_notice_days`), a reminder to look at the maker's site, which deskcheck cannot see. It reads the updates that the firmware service fwupd knows of from its local list, without the network: an update its maker marks as high or critical, or one that mends a security fault, gives a warning, any other a notice, each with the command `fwupdmgr update`, and a list not refreshed for a month gives a notice with `fwupdmgr refresh`. The settings of the new section `[firmware]` switch each part off, and 110 tests check the program.

## 1.0.0, 28 November 2026

The first release. deskcheck reports on a Linux desktop or laptop: the use of each disk against its thresholds, with a least-squares forecast of the day it fills and a test of the last 24 hours; the health of the drives through UDisks2, without a password; the temperatures, with absurd readings discarded; the cloud services, pCloud judged by its drive and its own log, Dropbox asked through its local socket with read-only questions only, plans read by a command such as `rclone about`, and ready-made descriptions of Koofr, Nextcloud, ownCloud, MEGA, OneDrive, Insync, Syncthing and Maestral; the GNOME search indexer when it reads a cloud drive; the file watches against the kernel's limits; the space that can be freed, sized by what freeing it really gives back, with the clean-ups `--clean` and `--free`; the largest and fastest-growing folders from a survey at the lowest priority; memory, swap, restarts, failed services, the clock, the updates waiting, large deleted files still held open; the battery of a laptop; and the age of the backups described in the settings.

Every question to a mount goes to a child process under a deadline of 3 seconds, so that a cloud drive whose program hangs is reported instead of freezing the report, and the survey of the folders never reaches such a mount. The settings are a TOML file checked key by key, with tables for single machines and findings marked as known; the outputs are a full report, a brief one and JSON; alerts go through tg-ping, notify-send or any command, once per new problem, with a reminder a day and an all-clear. It needs Python 3.11 or newer and nothing else, and 105 tests check it.
