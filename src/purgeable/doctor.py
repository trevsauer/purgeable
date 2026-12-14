"""Preflight checks, run before anything else and safe to run at any time.

The point is to turn a confusing failure into a readable one. Two of these
checks exist because of specific wasted hours:

  - On a volume with almost no free space, tools fail while creating their own
    scratch directories. The error names a temporary path and looks unrelated
    to the disk being full.
  - Without Full Disk Access, a scan silently sees less than it should and
    reports a smaller problem than you have. A quiet undercount is worse than
    a refusal.
"""

from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass, field
from typing import List, Optional

from .types import human, state_dir
from .volume import DATA_VOLUME, free_bytes, list_snapshots, total_bytes, used_fraction

OK = "ok"
WARN = "warn"
FAIL = "fail"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""

    @property
    def symbol(self) -> str:
        return {OK: "ok  ", WARN: "warn", FAIL: "FAIL"}[self.status]


@dataclass
class Report:
    checks: List[Check] = field(default_factory=list)

    @property
    def failed(self) -> List[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warned(self) -> List[Check]:
        return [c for c in self.checks if c.status == WARN]

    @property
    def usable(self) -> bool:
        return not self.failed

    def to_dict(self):
        return {
            "usable": self.usable,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "detail": c.detail,
                    "fix": c.fix,
                }
                for c in self.checks
            ],
        }


def run_checks(home: Optional[str] = None) -> Report:
    report = Report()
    report.checks.append(_platform_check())
    report.checks.append(_python_check())
    report.checks.append(_free_space_check())
    report.checks.append(_full_disk_access_check(home))
    report.checks.append(_state_dir_check())
    report.checks.append(_trash_check(home))
    report.checks.append(_snapshot_tooling_check())
    return report


def _platform_check() -> Check:
    system = platform.system()
    if system != "Darwin":
        return Check(
            "platform",
            FAIL,
            "this is %s, and purgeable is macOS-only" % system,
            "several guards depend on APFS and on diskutil. There is no safe "
            "fallback, so the tool refuses rather than guessing.",
        )
    return Check("platform", OK, "macOS %s" % platform.mac_ver()[0])


def _python_check() -> Check:
    version = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info < (3, 9):
        return Check(
            "python",
            FAIL,
            "python %s is too old; 3.9 or newer is required" % version,
            "run with /usr/bin/python3, which macOS ships.",
        )
    return Check("python", OK, "python %s, no third-party packages needed" % version)


def _free_space_check() -> Check:
    try:
        free = free_bytes("/")
        total = total_bytes("/")
        used = used_fraction("/")
    except OSError as exc:
        return Check("free space", WARN, "cannot read the volume: %s" % exc)

    detail = "%s free of %s (%.0f%% used)" % (human(free), human(total), used * 100)

    if free < 200 * 1024 * 1024:
        return Check(
            "free space",
            WARN,
            detail + " -- this is low enough to break other tools",
            "purgeable itself needs almost no scratch space and will still "
            "run. But programs that create temporary directories will fail "
            "with errors that look unrelated to the disk. Start with "
            "`purgeable safe --apply --purge`, which needs no plan file.",
        )
    if used >= 0.95:
        return Check("free space", WARN, detail + " -- running low")
    return Check("free space", OK, detail)


def _full_disk_access_check(home: Optional[str] = None) -> Check:
    """A silent undercount is the failure mode worth catching.

    Reading ~/Library/Messages is blocked without Full Disk Access. The tool
    never deletes that directory, but if it cannot be listed then other
    protected locations cannot be measured either, and the scan quietly
    reports a smaller problem than exists.
    """
    base = home or os.path.expanduser("~")
    probe = os.path.join(base, "Library", "Messages")
    if not os.path.isdir(probe):
        return Check("full disk access", OK, "nothing protected to probe")
    try:
        os.listdir(probe)
    except PermissionError:
        return Check(
            "full disk access",
            WARN,
            "protected folders cannot be read, so a scan will under-report",
            "grant your terminal Full Disk Access in System Settings > "
            "Privacy & Security > Full Disk Access, then restart the "
            "terminal. Without it the numbers are a lower bound, not a total.",
        )
    except OSError as exc:
        return Check("full disk access", WARN, "probe failed: %s" % exc)
    return Check("full disk access", OK, "protected folders are readable")


def _state_dir_check() -> Check:
    target = state_dir()
    try:
        os.makedirs(target, exist_ok=True)
        probe = os.path.join(target, ".write-probe")
        with open(probe, "w") as handle:
            handle.write("ok")
        os.remove(probe)
    except OSError as exc:
        return Check(
            "state directory",
            FAIL,
            "cannot write to %s: %s" % (target, exc),
            "the ledger and the surveys live there. Without it the tool "
            "cannot record what it did, and a later run would not know.",
        )
    return Check("state directory", OK, target)


def _trash_check(home: Optional[str] = None) -> Check:
    base = home or os.path.expanduser("~")
    trash = os.path.join(base, ".Trash")
    if not os.path.isdir(trash):
        return Check("trash", OK, "%s will be created when first needed" % trash)
    try:
        staged = len(os.listdir(trash))
    except OSError as exc:
        return Check("trash", WARN, "cannot read %s: %s" % (trash, exc))
    if staged:
        return Check(
            "trash",
            OK,
            "%d items already in the Trash, holding space until it is emptied"
            % staged,
        )
    return Check("trash", OK, "empty")


def _snapshot_tooling_check() -> Check:
    snaps = list_snapshots("/")
    if not snaps:
        return Check(
            "snapshot tooling",
            OK,
            "diskutil returned no snapshots for this volume",
        )
    return Check(
        "snapshot tooling",
        OK,
        "diskutil reports %d snapshot(s) with owning disk and purgeable state"
        % len(snaps),
    )


def format_report(report: Report) -> str:
    lines = ["purgeable doctor", ""]
    for check in report.checks:
        lines.append("  [%s] %-18s %s" % (check.symbol, check.name, check.detail))
        if check.fix:
            for wrapped in _wrap(check.fix, 68):
                lines.append("                            %s" % wrapped)
    lines.append("")
    if report.failed:
        lines.append(
            "%d check(s) failed. The tool will not run correctly like this."
            % len(report.failed)
        )
    elif report.warned:
        lines.append(
            "Ready, with %d warning(s) above. Read them -- each one changes "
            "what the numbers mean." % len(report.warned)
        )
    else:
        lines.append("Everything checks out. Run `purgeable walkthrough` to begin.")
    return "\n".join(lines)


def _wrap(text: str, width: int) -> List[str]:
    words = text.split()
    lines = []  # type: List[str]
    current = ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = (current + " " + word) if current else word
    if current:
        lines.append(current)
    return lines
