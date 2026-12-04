"""Filesystem truth: free blocks, real occupancy, and APFS snapshot facts.

This module exists because three different measurements of "how big is it"
disagree, and picking the wrong one has produced wrong conclusions every time:

  1. `st_size` -- what the file claims. A sparse file lies enormously.
  2. `st_blocks * 512` -- what it occupies. Correct per inode, but summing it
     over a tree double-counts hardlinked content.
  3. The free-space delta from `statvfs` -- the only number that answers "did
     deleting that actually give me space back".

Everything above this layer reports (2) as an estimate and (3) as the result,
and never conflates them.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

# st_blocks is reported in 512-byte units by POSIX, independent of the
# filesystem's own block size in f_frsize. Do not substitute f_frsize here.
STAT_BLOCK = 512

DATA_VOLUME = "/System/Volumes/Data"


def free_bytes(path: str = "/") -> int:
    """Bytes available to an unprivileged process on the volume holding path."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def total_bytes(path: str = "/") -> int:
    st = os.statvfs(path)
    return st.f_blocks * st.f_frsize


def used_fraction(path: str = "/") -> float:
    st = os.statvfs(path)
    if st.f_blocks == 0:
        return 0.0
    return 1.0 - (float(st.f_bavail) / float(st.f_blocks))


class Bracket:
    """Measure the ACTUAL free-space change around an operation.

    A package manager's self-reported reclaim is not disk space. `uv cache
    clean` printed "Removed 330745 files (12.4GiB)" while df moved only 3 GB,
    because uv hardlinks cached wheels into every venv that references them.
    The blocks stay alive until the last reference is gone.

    Usage:

        with Bracket() as b:
            do_the_deletion()
        print(b.freed)        # may be far below the sum of file sizes

    `freed` can legitimately be negative: another process may write during the
    operation. Callers report the number they measured rather than clamping it,
    because a negative result is itself information.
    """

    def __init__(self, path: str = "/") -> None:
        self.path = path
        self.before = 0
        self.after = 0

    def __enter__(self) -> "Bracket":
        self.before = free_bytes(self.path)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.after = free_bytes(self.path)
        # Never swallow an exception. A failed delete must surface.
        return False

    @property
    def freed(self) -> int:
        return self.after - self.before

    def divergence(self, claimed: int) -> Optional[str]:
        """Explain a gap between a claimed reclaim and the measured one.

        Returns None when the two agree within 10%, otherwise a sentence naming
        the likely cause. Reported rather than hidden: the gap is the single
        most common way a cleanup tool overstates its own value.
        """
        if claimed <= 0:
            return None
        gap = abs(claimed - self.freed)
        if gap <= claimed * 0.10:
            return None
        if self.freed < claimed:
            return (
                "claimed %d bytes but the volume only gained %d. The remainder is "
                "still referenced -- hardlinks into another directory, an open "
                "file handle, or a snapshot pinning the blocks." % (claimed, self.freed)
            )
        return (
            "claimed %d bytes and the volume gained %d. Something else freed "
            "space at the same time, so this number is not attributable."
            % (claimed, self.freed)
        )


@dataclass
class Usage:
    """Accumulated occupancy for a tree, with the misleading cases counted."""

    apparent: int = 0
    real: int = 0
    files: int = 0
    dirs: int = 0
    symlinks: int = 0
    # Inodes reached a second time inside this walk. Their blocks are counted
    # exactly once in `real`; these are the extra paths to the same content.
    hardlinked: int = 0
    # Files whose st_nlink > 1, i.e. another path to this content exists
    # somewhere -- possibly outside the tree being measured. Deleting this
    # tree alone will not return their blocks. This is the uv-cache case.
    multilinked: int = 0
    # Files whose block count is below their claimed size.
    sparse: int = 0
    errors: int = 0
    oldest_mtime: Optional[float] = None
    newest_mtime: Optional[float] = None

    def note_mtime(self, mtime: float) -> None:
        if self.oldest_mtime is None or mtime < self.oldest_mtime:
            self.oldest_mtime = mtime
        if self.newest_mtime is None or mtime > self.newest_mtime:
            self.newest_mtime = mtime

    def merge(self, other: "Usage") -> None:
        self.apparent += other.apparent
        self.real += other.real
        self.files += other.files
        self.dirs += other.dirs
        self.symlinks += other.symlinks
        self.hardlinked += other.hardlinked
        self.multilinked += other.multilinked
        self.sparse += other.sparse
        self.errors += other.errors
        if other.oldest_mtime is not None:
            self.note_mtime(other.oldest_mtime)
        if other.newest_mtime is not None:
            self.note_mtime(other.newest_mtime)


def measure(
    path: str,
    seen: Optional[Set[Tuple[int, int]]] = None,
    cross_devices: bool = False,
) -> Usage:
    """Walk `path` and report occupancy honestly.

    `seen` carries (st_dev, st_ino) pairs across calls so that a file reached
    from two directories is counted once. Pass the same set to every measure()
    in one scan, or sibling totals will sum to more than the parent.

    Symlinks are never followed. A cleanup tool that follows symlinks can be
    led out of the tree it was asked about.
    """
    if seen is None:
        seen = set()
    usage = Usage()

    try:
        root_st = os.lstat(path)
    except OSError:
        usage.errors += 1
        return usage

    root_dev = root_st.st_dev

    if not os.path.isdir(path) or os.path.islink(path):
        _account(path, root_st, usage, seen)
        return usage

    stack = [path]
    while stack:
        current = stack.pop()
        usage.dirs += 1
        try:
            entries = list(os.scandir(current))
        except OSError:
            usage.errors += 1
            continue
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                usage.errors += 1
                continue
            if entry.is_symlink():
                usage.symlinks += 1
                # A symlink's own blocks are usually zero (stored in the inode),
                # but account for it so the count is not silently wrong.
                _account(entry.path, st, usage, seen, is_file=False)
                continue
            if entry.is_dir(follow_symlinks=False):
                if not cross_devices and st.st_dev != root_dev:
                    # A different device is a different volume. Deleting inside
                    # it does not free space on the volume we are measuring.
                    continue
                stack.append(entry.path)
                continue
            _account(entry.path, st, usage, seen)

    return usage


def _account(
    path: str,
    st: os.stat_result,
    usage: Usage,
    seen: Set[Tuple[int, int]],
    is_file: bool = True,
) -> None:
    key = (st.st_dev, st.st_ino)
    first_time = key not in seen
    if first_time:
        seen.add(key)
    else:
        usage.hardlinked += 1

    blocks = getattr(st, "st_blocks", None)
    real = int(blocks) * STAT_BLOCK if blocks is not None else st.st_size

    # apparent is the naive per-path sum -- what someone adding up file sizes
    # would get. real counts each inode's blocks exactly once. The two numbers
    # are kept separate precisely so the report can show the gap instead of
    # picking one and being wrong in one of the two directions.
    usage.apparent += st.st_size
    if first_time:
        usage.real += real

    if is_file:
        usage.files += 1
        if first_time:
            if st.st_nlink > 1:
                # Another path to the same blocks exists. It may be outside
                # this tree, so deleting this tree is not enough to return the
                # space. This is the uv-cache case, surfaced rather than hidden.
                usage.multilinked += 1
            if real < st.st_size:
                usage.sparse += 1
    usage.note_mtime(st.st_mtime)


# ---------------------------------------------------------------------------
# APFS snapshots
# ---------------------------------------------------------------------------


@dataclass
class Snapshot:
    """One APFS snapshot, with the two fields tmutil does not show.

    `tmutil listlocalsnapshots /` lists names only. It shows neither which
    volume owns the snapshot nor whether the space is reclaimable, and both
    matter. Measured 2026-12-03: three com.apple.os.update-* snapshots looked
    like several GB of leftovers. All three sat on the sealed System volume
    disk3s1s1 with Purgeable: No, and one was the booted root filesystem.
    `tmutil deletelocalsnapshots` on any of them returns "is not a valid disk".
    """

    uuid: str
    name: str
    xid: str = ""
    purgeable: bool = False
    disk: str = ""
    limits_container: bool = False

    @property
    def is_os_update(self) -> bool:
        return self.name.startswith("com.apple.os.update")


_SNAP_HEADER = re.compile(r"Snapshots for (\S+)")
_SNAP_UUID = re.compile(r"^\+--\s+(\S+)")
_SNAP_FIELD = re.compile(r"^\s*\|?\s*(Name|XID|Purgeable|NOTE):\s*(.*)$")


def list_snapshots(mount: str = "/", runner=None) -> List[Snapshot]:
    """Parse `diskutil apfs listSnapshots <mount>`.

    `runner` is injected by the tests so the parser can be exercised against
    captured real output without a live disk.
    """
    run = runner or _run
    out = run(["diskutil", "apfs", "listSnapshots", mount])
    if out is None:
        return []

    disk = ""
    header = _SNAP_HEADER.search(out)
    if header:
        disk = header.group(1)

    snapshots = []  # type: List[Snapshot]
    current = None  # type: Optional[Snapshot]
    for line in out.splitlines():
        stripped = line.strip()
        uuid_match = _SNAP_UUID.match(stripped)
        if uuid_match:
            if current is not None:
                snapshots.append(current)
            current = Snapshot(uuid=uuid_match.group(1), name="", disk=disk)
            continue
        if current is None:
            continue
        field_match = _SNAP_FIELD.match(line)
        if not field_match:
            continue
        key, value = field_match.group(1), field_match.group(2).strip()
        if key == "Name":
            current.name = value
        elif key == "XID":
            current.xid = value
        elif key == "Purgeable":
            current.purgeable = value.lower().startswith("y")
        elif key == "NOTE":
            if "limits the minimum size" in value:
                current.limits_container = True
    if current is not None:
        snapshots.append(current)
    return snapshots


def device_for(mount: str, runner=None) -> str:
    """The device identifier backing a mount point, e.g. 'disk3s5'."""
    run = runner or _run
    out = run(["df", "-P", mount])
    if not out:
        return ""
    lines = out.strip().splitlines()
    if len(lines) < 2:
        return ""
    dev = lines[1].split()[0]
    if dev.startswith("/dev/"):
        dev = dev[len("/dev/") :]
    return dev


def data_device(runner=None) -> str:
    return device_for(DATA_VOLUME, runner=runner)


def booted_device(runner=None) -> str:
    """The device behind `/`.

    On a sealed system this is the system snapshot mount, e.g. disk3s1s1. Any
    snapshot owned by this device is on the sealed volume, not on user data.
    """
    return device_for("/", runner=runner)


def _run(cmd: List[str]) -> Optional[str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")
